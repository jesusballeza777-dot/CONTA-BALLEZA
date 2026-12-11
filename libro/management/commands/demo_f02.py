"""make demo-f02 · CFDI en lote y cobertura diaria (M04, A42, A15, prototipo B-20) con datos sintéticos.

Parte A · Servicios Norte, del 07 al 09 de diciembre de 2026 con fecha operativa 10/12: se cargan los ZIP y los
metadatos por la pantalla «Facturas y cobertura» y se comprueba, con ✓ o ✗, que la tabla es la del prototipo B-20;
el mismo ZIP cargado dos veces no duplica; un REP que llega antes que su factura queda «pendiente de vinculación»;
una cancelación antes de validar detiene la propuesta y una cancelación posterior abre un hallazgo para el contador.

Parte B · Refacciones del Centro Norte con el mes a volumen del laboratorio (GEN-VOL): fallas F9 (lote de 40
interrumpido en 23), F2 (RFC ajeno) y F1 (V-037 reimportada) y totales de control al centavo.

Parte C · deja Servicios Norte con la tabla del prototipo y los archivos en almacen/demo_f02/ para repetirlo a mano.
Reinicia los datos de demostración.
"""
import html
import logging
import re
import shutil
from datetime import date
from decimal import Decimal as D
from pathlib import Path
from unittest import mock

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management.base import BaseCommand
from django.db import connection, transaction
from django.db.models import Sum
from django.db.utils import DatabaseError
from django.test import Client, override_settings

from despacho import bitacora as bit
from despacho import calendario
from despacho.contexto import contexto_empresa
from despacho.esquemas import reiniciar_datos_de_demostracion, esquema_al_dia
from despacho.models import DiaInhabil, PerfilUsuario
from despacho.servicios import confirmar_perfil, crear_empresa
from libro import catalogo, cobertura, consultas, lotes, metadatos, preparacion, relaciones, terceros
from libro.contabilidad import clave_idempotente, contabilizar, fm, huella_propuesta, linea, propuesta
from libro.ingesta import registrar_cfdi
from libro.models import (Bitacora, CfdiMetadato, CoberturaDia, DocumentoCartera, DocumentoFiscal, DocumentoRecarga, DocumentoRelacion,
                          FuenteArchivo, Hallazgo, IngestaLote, IngestaLoteItem, IngestaRechazo, Poliza, Propuesta)
from libro.sintetico import (COMERCIAL_DEL_VALLE, NOMBRES, OPERADORA_SASB, RCN, b20, concepto, gen_vol, metadatos_sat, uuid_sintetico,
                             xml_cfdi, zip_de)

SNO, MIC = "SNO2001019X1", "MIC180522AB3"
PER, PER_VOL = "2026-12", "2027-01"
HOY = "2026-12-10"                              # fecha operativa D de la demostración: se procesa el 09/12 (D−1 hábil)
HOY_VOL = "2027-02-02"                          # para GEN-VOL: enero de 2027 ya terminó
CLAVE = "demo1234"
BASE = f"/e/{SNO}/{PER}"
BANCO, CAPITAL = "102-01-001", "301-01-000"
CARPETA = Path(settings.BASE_DIR) / "almacen" / "demo_f02"
D1, D9 = date(2026, 12, 1), date(2026, 12, 9)


def texto(pagina):
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", pagina))).strip()


def fila(pagina, dia):
    """Celdas de texto del renglón de cobertura de un día."""
    tr = re.search(rf'<tr id="dia-{dia:02d}".*?</tr>', pagina, re.S).group(0)
    return [texto(td) for td in re.findall(r"<td.*?</td>", tr, re.S)]


class Command(BaseCommand):
    help = "Demostración de F02: ZIP y metadatos → cobertura por día, relaciones, cancelación posterior e idempotencia de lotes."

    def ok(self, cond, texto_, detalle=""):
        self.resultados.append(bool(cond))
        marca = self.style.SUCCESS("✓") if cond else self.style.ERROR("✗")
        self.stdout.write(f"  {marca} {texto_}" + (f"  · {detalle}" if detalle else ""))

    def titulo(self, t):
        self.stdout.write("\n" + self.style.MIGRATE_HEADING(t))

    def cliente(self, usuario):
        c = Client()
        c.force_login(usuario)
        return c

    @staticmethod
    def oculto(r, nombre):
        return html.unescape(re.search(rf'name="{nombre}" value="([^"]*)"', r.content.decode()).group(1))

    @staticmethod
    def subir(c, archivos=(), meta=None, sentido="", desde="2026-12-01", hasta="2026-12-09", base=BASE, seguir=True):
        """Lo que hace la persona en «Facturas y cobertura»: elegir XML o ZIP y, si trae metadatos, decir sentido y rango."""
        datos = {"archivo": [SimpleUploadedFile(n, x) for n, x in archivos], "sentido": sentido, "desde": desde, "hasta": hasta}
        if meta is not None:
            datos["metadatos"] = SimpleUploadedFile(*meta)
        return c.post(f"{base}/facturas/", datos, follow=seguir)

    def escenario(self):
        """SNO como en MX-01 (Operadora SASB, AP-00) + Comercial del Valle; MIC; y RCN, la empresa del caso GEN-VOL."""
        U = get_user_model()
        reiniciar_datos_de_demostracion()
        u = {}
        for nombre, socio in [("francisco", True), ("contador", False), ("aux_norte", False), ("aux_cumbres", False), ("fiscal", False)]:
            u[nombre] = U.objects.create_user(nombre, password=CLAVE)
            PerfilUsuario.objects.create(usuario=u[nombre], es_socio=socio)
        self.sno = crear_empresa(rfc=SNO, razon_social="Servicios Norte, S.A. de C.V.", regimen="601", vigente_desde=date(2026, 12, 1),
                                 creada_por=u["francisco"], contador=u["contador"], auxiliares=[u["aux_norte"]], fiscalista=u["fiscal"])
        self.mic = crear_empresa(rfc=MIC, razon_social="Mantenimiento Industrial Cumbres, S.A. de C.V.", regimen="601",
                                 vigente_desde=date(2025, 1, 1), creada_por=u["francisco"], contador=u["contador"], auxiliares=[u["aux_cumbres"]])
        self.rcn = crear_empresa(rfc=RCN, razon_social="Refacciones del Centro Norte, S.A. de C.V.", regimen="601", vigente_desde=date(2027, 1, 1),
                                 creada_por=u["francisco"], contador=u["contador"], auxiliares=[u["aux_norte"]], fiscalista=u["fiscal"])
        for empresa, per in ((self.sno, PER), (self.mic, PER), (self.rcn, PER_VOL)):
            confirmar_perfil(empresa, u["contador"])
            with contexto_empresa(empresa, u["contador"], "contador", per):
                catalogo.aplicar_plantilla("base")
                catalogo.aprobar_mapa()
        with contexto_empresa(self.sno, u["contador"], "contador", PER):
            terceros.alta_tercero(rfc=OPERADORA_SASB[0], nombre="Operadora SASB", roles=("cliente",))
            terceros.alta_tercero(rfc=COMERCIAL_DEL_VALLE[0], nombre="Comercial del Valle", roles=("cliente",))
            p = propuesta("apertura", date(2026, 11, 30), "Apertura", ("APERTURA", PER, 1, "Apertura"),
                          [linea(BANCO, debe="30000.00"), linea(CAPITAL, haber="30000.00")], evidencia="Balanza inicial firmada")
            self.apertura = contabilizar(p, clave_idem=clave_idempotente(SNO, "APERTURA", PER, 1), huella_vista=huella_propuesta(p),
                                         rfc_ruta=SNO, periodo=PER).folio
        self.u = u
        return u

    def como(self, nombre="aux_norte", rol="auxiliar", empresa=None, periodo=PER):
        return contexto_empresa(empresa or self.sno, self.u[nombre], rol, periodo)

    def vol(self, nombre="aux_norte", rol="auxiliar"):
        return contexto_empresa(self.rcn, self.u[nombre], rol, PER_VOL)

    def conteo(self):
        with self.como():
            return (DocumentoFiscal.objects.count(), Propuesta.objects.count(), Poliza.objects.count(), DocumentoCartera.objects.count(),
                    CfdiMetadato.objects.count(), DocumentoRelacion.objects.count())

    def dias(self):
        with self.como():
            return {x.fecha.day: x for x in cobertura.mes(PER)}

    def imprimir_cobertura(self, hasta=11):
        par = lambda a, b, hay: f"{a} · {b}" if hay else "— · —"
        renglon = "      {:<7}{:<12}{:<12}{:>10}{:>11}{:>11}   {}"
        self.stdout.write(renglon.format("Día", "Esperados", "Encontrados", "Faltantes", "Cancelados", "Duplicados", "Estado"))
        for n, d in sorted(self.dias().items()):
            if n > hasta:
                break
            if not d.con_datos:
                self.stdout.write(renglon.format(f"{n:02d}/12", "—", "—", "—", "—", "—", d.nombre + (f" · {d.emitido.motivo}" if d.estado == "inhabil" else "")))
                continue
            hay_meta = d.emitido.con_metadatos or d.recibido.con_metadatos
            estado = d.nombre + (f"  (emitidos: {d.emitido.nombre} · recibidos: {d.recibido.nombre})" if d.distintos else "")
            estado += f" · {d.emitido.motivo}" if d.estado == "inhabil" else ""
            self.stdout.write(renglon.format(f"{n:02d}/12", par(d.emitido.esperados, d.recibido.esperados, hay_meta),
                                             par(d.emitido.encontrados, d.recibido.encontrados, True), d.faltantes, d.cancelados, d.duplicados, estado))

    def avance(self):
        with self.como():
            e, r = cobertura.avance()
        f = lambda x: x.strftime("%d/%m") if x else "—"
        return ((f(e.esperada), f(e.continua), e.al_dia), (f(r.esperada), f(r.continua), r.al_dia))

    # ──────────────────────────────────────────────────────────────────────────────────────────────
    def handle(self, *a, **o):
        logging.getLogger("django.request").setLevel(logging.ERROR)      # los 403/404 son parte de la demostración
        self.resultados = []
        with override_settings(FECHA_OPERATIVA=HOY):
            self.parte_a()
            self.parte_b_y_c()
        total, buenos = len(self.resultados), sum(self.resultados)
        self.stdout.write("\n" + "─" * 72)
        estilo = self.style.SUCCESS if total == buenos else self.style.ERROR
        self.stdout.write(estilo(f"F02 · {buenos} de {total} comprobaciones correctas"))
        self.stdout.write("\nPara verlo en el navegador (la demostración ocurre el 10/12/2026, por eso se fija la fecha operativa):")
        self.stdout.write(f"  DESPACHO_HOY={HOY} make run → http://127.0.0.1:8000{BASE}/facturas/   (contraseña de todos: {CLAVE})")
        self.stdout.write(f"  Archivos para repetirlo a mano: {CARPETA.relative_to(settings.BASE_DIR)}/")
        self.stdout.write("  1 aux_norte · «Facturas y cobertura»: 07/12 6 · 9 Completo · 08/12 4 · 11 Completo (1 cancelado, 2 duplicados) · 09/12 Parcial")
        self.stdout.write("  2 Sube otra vez cfdi_2026-12-07.zip → «15 reconocidos, 0 efectos»; nada cambia salvo el contador de duplicados")
        self.stdout.write("  3 Sube G-033.xml (el faltante …4C7E) → el 09/12 pasa a Completo y la fecha continua de recibidos avanza al 09/12")
        self.stdout.write("  4 «Por validar»: valida V-004 (sólo esa). Luego sube metadatos_emitidos_…_corte2.txt como emitidos, del 01 al 09/12")
        self.stdout.write("  5 contador · «Hallazgos»: V-004 cancelado en el SAT con póliza, con sus periodos afectados. Nada se revierte solo")
        self.stdout.write(f"  GEN-VOL: DESPACHO_HOY={HOY_VOL} make run → http://127.0.0.1:8000/e/{RCN}/{PER_VOL}/facturas/")
        if total != buenos:
            raise SystemExit(1)

    # ═══════════════════════════════════════════════════════════════════════════════════ Parte A
    def parte_a(self):
        p = b20()
        self.titulo("1 · Antes de cargar: «Sin datos» no es «Sin movimientos» ni cero")
        u = self.escenario()
        can, cco, cfi, cso = (self.cliente(u[k]) for k in ("aux_norte", "contador", "fiscal", "francisco"))
        self.ok(all(esquema_al_dia(e) for e in (self.sno, self.mic, self.rcn)), "Tres empresas activas con su esquema al día",
                "0001_base … 0004_lotes_cobertura")
        prelim = DiaInhabil.objects.filter(fecha__year=2026, estado="preliminar").count()
        self.ok(calendario.anio_cargado(2026) and prelim == DiaInhabil.objects.filter(fecha__year=2026).count() and calendario.habil_anterior(date(2026, 12, 10)) == D9,
                "Calendario de días inhábiles cargado como tabla, con fuente y marcado «preliminar»",
                f"{prelim} fechas de 2026 · D = 10/12/2026 → se espera el 09/12 (D−1 hábil)")
        t = can.get(f"{BASE}/facturas/").content.decode()
        self.ok("Sin datos:</b> no se han cargado comprobantes ni metadatos de 2026-12." in t and fila(t, 9)[-1] == "Sin datos"
                and fila(t, 5)[-1] == "Día inhábil Sábado" and fila(t, 11)[-1] == "—" and self.conteo() == (0, 0, 1, 0, 0, 0),
                "La pantalla dice «Sin datos» en los días hábiles, «Día inhábil» el fin de semana y nada para mañana",
                "09/12 Sin datos · 05/12 Día inhábil (Sábado) · 11/12 —")
        self.ok(self.avance() == (("09/12", "—", False), ("09/12", "—", False)), "Fecha esperada 09/12 y fecha continua completa «—» en ambos sentidos",
                "el primer hueco es el 01/12, sin datos")

        self.titulo("2 · Llegan primero los ZIP del 08 y del 09: el hueco del 07 sigue a la vista y el REP espera a su factura")
        r = self.subir(can, [p["zips"][8], p["zips"][9]])
        t = r.content.decode()
        with self.como():
            pend = sorted((x.origen.referencia, x.tipo, x.datos.get("pagado"), x.datos.get("saldo_insoluto")) for x in relaciones.pendientes())
            rep = DocumentoFiscal.objects.get(referencia="P-001")
            sin_prop = not Propuesta.objects.filter(evento_origen=rep.uuid).exists()
            lote9 = IngestaLote.objects.get(nombre="cfdi_2026-12-09.zip")
        self.ok("cfdi_2026-12-08.zip: lote de 16 archivos: 16 nuevos · 0 reconocidos sin efecto · 0 aislados." in t
                and "cfdi_2026-12-09.zip: lote de 19 archivos: 17 nuevos · 2 reconocidos sin efecto · 0 aislados." in t
                and (lote9.total, lote9.nuevos, lote9.duplicados, lote9.estado) == (19, 17, 2, "completo"),
                "Dos ZIP en una sola carga: cada XML se procesa por separado y el lote deja su cuenta",
                "08/12: 16 nuevos · 09/12: 17 nuevos y 2 reconocidos (V-008 y G-010 venían repetidos)")
        self.ok(pend == [("NC-001", "nota", None, None), ("P-001", "pago", "5000.00", "5440.00")] and "Pendiente de vinculación." in texto(t) and sin_prop,
                "El REP P-001 paga a V-002 y la nota NC-001 disminuye a V-003, que aún no llegan: «pendiente de vinculación», sin propuesta",
                "P-001: pagado 5,000.00 · insoluto según el REP 5,440.00")
        d = self.dias()
        self.ok((d[7].nombre, d[8].nombre, d[9].nombre) == ("Sin datos", "Parcial", "Parcial") and "faltan los metadatos del día" in d[8].emitido.motivo,
                "El 07/12 sigue «Sin datos» aunque ya haya días posteriores; con XML y sin metadatos el día es «Parcial»",
                "un día no se da por bueno sin el cruce contra metadatos")

        self.titulo("3 · Llega el ZIP del 07 (y V-001 suelto): las relaciones se vinculan solas")
        r = self.subir(can, [p["zips"][7], p["v001"]])
        t = r.content.decode()
        with self.como():
            rels = sorted(DocumentoRelacion.objects.values_list("tipo", "origen__referencia", "destino__referencia"))
            n_prop = Propuesta.objects.filter(estado="preparada", documento__rol="emitido", evento_tipo="PROVISION").count()
            compras = sorted(set(Propuesta.objects.filter(documento__rol="recibido").values_list("estado", "nivel")))
            n_compras = Propuesta.objects.filter(documento__rol="recibido").count()
            sin_rep = not Propuesta.objects.filter(referencia="P-001").exists()
            nota = list(Propuesta.objects.filter(referencia="NC-001", estado="preparada").values_list("evento_tipo", "pendiente"))
            vinc = Bitacora.objects.filter(evento="RELACION_VINCULADA").count()
        self.ok("cfdi_2026-12-07.zip: lote de 15 archivos: 15 nuevos · 0 reconocidos sin efecto · 0 aislados." in t
                and rels == [("nota", "NC-001", "V-003"), ("pago", "P-001", "V-002"), ("sustitucion", "V-012", "V-011")] and vinc == 2,
                "REP, nota de crédito y sustitución quedan enlazados a su comprobante", "P-001 → V-002 · NC-001 → V-003 · V-012 sustituye a V-011")
        self.ok(self.conteo()[:3] == (49, 49, 1) and n_prop == 15 and sin_rep and n_compras == 32 and compras == [("preparada", "N6")]
                and nota == [("NOTA_CREDITO", "V-003 todavía no tiene póliza: valida primero su provisión; la nota reduce ese documento.")],
                "49 comprobantes registrados; 15 propuestas de venta listas, cada una para validarse por separado",
                "El REP no genera póliza; la nota de crédito NC-001 espera a que V-003 tenga póliza (F03A); las 32 compras tienen borrador «por clasificar» (F03) "
                "y nada se publica solo")

        self.titulo("4 · Metadatos del SAT del 01 al 09/12: la tabla del prototipo B-20")
        r = self.subir(can, meta=p["meta_emitidos"], sentido="emitido")
        te = texto(r.content.decode())
        r = self.subir(can, meta=p["meta_recibidos"], sentido="recibido")
        t = r.content.decode()
        self.ok("17 comprobantes emitidos según metadatos del 01/12/2026 al 09/12/2026 · 17 nuevos · 1 cancelación." in te
                and "33 comprobantes recibidos según metadatos del 01/12/2026 al 09/12/2026 · 33 nuevos." in texto(t),
                "Cada archivo de metadatos entra con su sentido y su rango declarados", "17 emitidos (1 cancelado) · 33 recibidos")
        self.imprimir_cobertura()
        self.ok(fila(t, 7) == ["07/12", "Emitidos · Recibidos", "6 · 9", "6 · 9", "0", "0", "0", "✓ Completo"], "07/12 · 6 · 9 esperados y encontrados", "Completo")
        self.ok(fila(t, 8) == ["08/12", "Emitidos · Recibidos", "4 · 11", "4 · 11", "0", "1", "2", "✓ Completo"],
                "08/12 · 4 · 11 con 1 cancelado y 2 duplicados", "Completo: el cancelado no se espera y los duplicados no cuentan dos veces")
        self.ok(fila(t, 9) == ["09/12", "Emitidos · Recibidos", "5 · 13", "5 · 12", "1", "0", "0", "! Parcial Emitidos: Completo · Recibidos: Parcial"],
                "09/12 · 5 · 13 esperados, 5 · 12 encontrados, 1 faltante", "Parcial")
        aviso = ("Falta 1 recibido del 09/12: UUID …4C7E de Servicios Regio por 2,320.00, vigente en metadatos. "
                 "Descárgalo del SAT y vuelve a cargar.")
        self.ok(aviso in texto(t), "El faltante se nombra, no sólo se cuenta", aviso)
        self.ok(fila(t, 10)[-1] == "Sin datos" and fila(t, 4)[-1] == "✓ Sin movimientos" and fila(t, 5)[-1] == "Día inhábil Sábado"
                and fila(t, 2)[-1] == "✓ Completo Emitidos: Completo · Recibidos: Sin movimientos",
                "Cuatro respuestas distintas: Sin datos (10/12) · Sin movimientos (04/12) · Día inhábil (05/12) · Completo (02/12, V-001)",
                "«Sin movimientos» sólo existe cuando los metadatos del día llegaron y vienen en cero")
        self.ok(self.avance() == (("09/12", "09/12", True), ("09/12", "08/12", False)),
                "Avance por fuente (§5.3): emitidos al día; recibidos con fecha continua completa detenida en el 08/12",
                "esperada 09/12 · emitidos 09/12 ✓ · recibidos 08/12, parcial el 09/12")
        with self.como():
            self.ok(cobertura.verificar(D1, date(2026, 12, 31)) == [] and CoberturaDia.objects.count() == 18,
                    "cobertura_dia coincide con el cruce recalculado desde metadatos y documentos", "9 días × 2 sentidos guardados")

        self.titulo("5 · Cargar dos veces el mismo ZIP: 0 efectos")
        antes = self.conteo()
        r = self.subir(can, [p["zips"][7]])
        t = r.content.decode()
        with self.como():
            intentos = list(IngestaLote.objects.filter(nombre="cfdi_2026-12-07.zip").order_by("intento").values_list("intento", "nuevos", "duplicados"))
            zips = FuenteArchivo.objects.filter(origen="cfdi_zip").count()
            recargas = DocumentoRecarga.objects.count()
        self.ok("cfdi_2026-12-07.zip: lote de 15 archivos (intento 2): 15 reconocidos, 0 efectos." in t and self.conteo() == antes
                and intentos == [(1, 15, 0), (2, 0, 15)] and zips == 3,
                "El ZIP del 07 otra vez → «15 reconocidos, 0 efectos»", "mismos 49 documentos, 47 propuestas, 1 póliza; el original no se guarda dos veces")
        self.ok(fila(t, 7) == ["07/12", "Emitidos · Recibidos", "6 · 9", "6 · 9", "0", "0", "15", "✓ Completo"] and recargas == 17,
                "La recarga se ve en la columna «Duplicados» y el día sigue Completo", "07/12 · 6 · 9 · duplicados 15")
        r = self.subir(can, meta=p["meta_recibidos"], sentido="recibido")
        self.ok("duplicado, 0 efectos." in texto(r.content.decode()) and self.conteo() == antes, "Los mismos metadatos otra vez → «duplicado, 0 efectos»",
                "50 renglones de metadatos, ni uno más")

        self.titulo("6 · Cancelación antes de validar: la propuesta se detiene")
        with self.como():
            v11, v12 = (DocumentoFiscal.objects.get(referencia=x) for x in ("V-011", "V-012"))
            det = Propuesta.objects.get(referencia="V-011")
            n_h = Hallazgo.objects.count()
        f = texto(can.get(f"{BASE}/facturas/{v11.id}/").content.decode())
        self.ok((v11.estado_sat, v11.cancelado_en.isoformat(), det.estado) == ("cancelado", "2026-12-09T12:30:00", "obsoleta") and n_h == 0
                and det.motivo == "CFDI cancelado en el SAT el 09/12/2026 (V-011).",
                "V-011 llegó cancelado en los metadatos y no tenía póliza: su propuesta se detuvo, sin hallazgo", det.motivo)
        self.ok("Cancelado en el SAT el 09/12/2026 12:30." in f and "Lo sustituye V-012" in f and "Su propuesta se detuvo y ya no se puede validar." in f,
                "La ficha del comprobante lo explica y enlaza al sustituto", "V-012 sustituye a V-011 (TipoRelacion 04)")
        r = can.get(f"{BASE}/bandeja/?p={det.id}", follow=True)
        lista = can.get(f"{BASE}/bandeja/").content.decode()
        self.ok("La propuesta de V-011 está detenida y no se puede validar" in texto(r.content.decode()) and ">V-011<" not in lista and ">V-012<" in lista,
                "En «Por validar» ya no aparece V-011; sí V-012, que espera su propia decisión", "14 propuestas de venta por validar")

        self.titulo("7 · Cancelación posterior: V-004 ya tiene póliza cuando el SAT la cancela")
        with self.como():
            p4 = Propuesta.objects.get(referencia="V-004", estado="preparada")
        ficha = can.get(f"{BASE}/bandeja/?p={p4.id}")
        r = can.post(f"{BASE}/bandeja/validar/", {"propuesta_id": self.oculto(ficha, "propuesta_id"), "huella_vista": self.oculto(ficha, "huella_vista")})
        with self.como():
            pol = Poliza.objects.exclude(folio=self.apertura).get()
            saldo_antes = (consultas.saldo("105-00-000"), -consultas.saldo("401-00-000"), -consultas.saldo("209-00-000"))
            por_validar = Propuesta.objects.filter(estado="preparada", documento__rol="emitido", evento_tipo="PROVISION").count()
        self.ok(r.status_code == 302 and pol.folio == "D-01" and saldo_antes == (D("11600.00"), D("10000.00"), D("1600.00")) and por_validar == 13,
                "aux_norte valida V-004 — sólo esa póliza", "D-01 · Clientes 11,600.00 · Ventas 10,000.00 · IVA trasladado no cobrado 1,600.00")
        r = self.subir(can, meta=p["meta_emitidos_corte2"], sentido="emitido")
        t = r.content.decode()
        with self.como("contador", "contador"):
            h = Hallazgo.objects.get()
            v4 = DocumentoFiscal.objects.get(referencia="V-004")
            saldo_despues = (consultas.saldo("105-00-000"), -consultas.saldo("401-00-000"), -consultas.saldo("209-00-000"))
            n_pol = Poliza.objects.count()
        self.ok("V-004 cancelado con póliza: se abrió un hallazgo." in texto(t) and "1 hallazgo abierto." in texto(t) and fila(t, 7)[5] == "1"
                and (h.tipo, h.estado, h.poliza_id, h.documento_id) == ("CFDI-CANCELADO", "abierto", pol.id, v4.id),
                "Un segundo corte de metadatos trae V-004 cancelado el 10/12: se abre un hallazgo que enlaza UUID y póliza", h.titulo)
        self.ok(h.detalle["periodos_afectados"] == [{"periodo": PER, "estado": "abierto", "polizas": ["D-01"]}] and h.detalle["periodos_cerrados"] == []
                and saldo_despues == saldo_antes and n_pol == 2 and v4.estado_sat == "cancelado",
                "El hallazgo lista los periodos afectados; la póliza y los saldos no se tocan", "2026-12 (abierto): D-01 · nada se revierte solo")
        hc = texto(cco.get(f"{BASE}/hallazgos/").content.decode())
        self.ok("1 abierto" in hc and "V-004 fue cancelado en el SAT el 10/12/2026 y ya tiene póliza D-01." in hc
                and "La reversión la decide una persona: contrapartida enlazada a la póliza (A16)." in hc,
                "El contador lo revisa en «Hallazgos»", "la reversión es una contrapartida enlazada que decide una persona (A16)")
        r = self.subir(can, meta=p["meta_emitidos_corte2"], sentido="emitido")
        with self.como():
            self.ok("duplicado, 0 efectos." in texto(r.content.decode()) and Hallazgo.objects.count() == 1 and Bitacora.objects.filter(evento="CFDI_CANCELADO").count() == 2,
                    "Repetir ese corte no abre otro hallazgo", "1 hallazgo · 2 cancelaciones en bitácora (V-011 y V-004)")

        self.titulo("8 · Llega el XML que faltaba: el 09/12 queda completo")
        r = self.subir(can, [p["faltante"]])
        t = can.get(f"{BASE}/facturas/").content.decode()
        self.ok(fila(t, 9) == ["09/12", "Emitidos · Recibidos", "5 · 13", "5 · 13", "0", "0", "0", "✓ Completo"] and 'id="faltantes"' not in t
                and self.avance() == (("09/12", "09/12", True), ("09/12", "09/12", True)),
                "G-033 (…4C7E) cargado: 5 · 13 encontrados y la fecha continua de recibidos avanza al 09/12", "ambas fuentes al día")
        self.imprimir_cobertura()

        self.titulo("9 · Aislamiento: RFC ajeno, ZIP con dos empresas, archivos ilegibles y permisos")
        antes = self.conteo()
        de_mic = [(f"M-{n}.xml", xml_cfdi(uuid=uuid_sintetico(f"demo-f02/M-{n}"), emisor=(MIC, NOMBRES[MIC]), receptor=COMERCIAL_DEL_VALLE,
                                         fecha=f"2026-12-07T1{n}:00:00", serie="M", folio=str(n), conceptos=[concepto("Mantenimiento", "1000.00")]))
                  for n in (1, 2)]
        mezcla = ("mezcla.zip", zip_de(p["archivos"][8][:3] + de_mic + [("roto.xml", b"<cfdi:Comprobante Version=\"4.0\""), ("leeme.txt", b"hola")]))
        r = self.subir(can, [mezcla])
        with self.como():
            lote = IngestaLote.objects.get(nombre="mezcla.zip")
            cod = list(IngestaLoteItem.objects.filter(lote=lote, resultado="rechazado").order_by("orden").values_list("nombre", "codigo"))
            zips = FuenteArchivo.objects.filter(nombre="mezcla.zip").count()
        self.ok((lote.total, lote.nuevos, lote.duplicados, lote.rechazados, lote.fuente_id) == (7, 0, 3, 4, None) and zips == 0 and self.conteo() == antes
                and cod == [("M-1.xml", "ING-RFC"), ("M-2.xml", "ING-RFC"), ("roto.xml", "ING-XML"), ("leeme.txt", "ING-TIPO")],
                "ZIP con XML de SNO y de MIC cargado en SNO: lo ajeno y lo ilegible se aíslan con su código; nada entra de más",
                "3 reconocidos · 2 ING-RFC · 1 ING-XML · 1 ING-TIPO · el ZIP no se guarda en el almacén de SNO")
        cmi = self.cliente(self.u["aux_cumbres"])
        base_mic = f"/e/{MIC}/{PER}"
        r = self.subir(cmi, [mezcla], base=base_mic)
        with self.como("aux_cumbres", "auxiliar", self.mic):
            de_mic_ok = (sorted(DocumentoFiscal.objects.values_list("referencia", flat=True)), set(DocumentoFiscal.objects.values_list("emisor_rfc", flat=True)))
            ajenos = IngestaRechazo.objects.filter(codigo="ING-RFC").count()
        self.ok(de_mic_ok == (["M-1", "M-2"], {MIC}) and ajenos == 3 and self.conteo() == antes,
                "El mismo ZIP cargado en MIC: MIC registra sólo sus 2 XML y aísla los 3 de SNO", "cada empresa ve sólo lo suyo")
        r = self.subir(cmi, meta=p["meta_emitidos"], sentido="emitido", base=base_mic)
        self.ok("Estos metadatos no pertenecen a esta empresa." in texto(r.content.decode()), "Los metadatos de SNO cargados en MIC se rechazan completos", "ING-RFC")
        ficha_ajena = cmi.get(f"{base_mic}/facturas/{v11.id}/").status_code
        self.ok(ficha_ajena == 404 and "V-011" not in cmi.get(f"{base_mic}/facturas/").content.decode()
                and cmi.get(f"{base_mic}/hallazgos/").content.decode().count('class="box err"') == 0,
                "Desde MIC no se ve ni la ficha de V-011, ni la cobertura, ni el hallazgo de SNO", "404 y «Sin hallazgos»")
        negados = [self.subir(c, [p["zips"][7]], seguir=False).status_code for c in (cfi, cso)]
        lectura = [fila(c.get(f"{BASE}/facturas/").content.decode(), 8)[2:7] for c in (cfi, cso)]
        self.ok(negados == [403, 403] and lectura == [["4 · 11", "4 · 11", "0", "1", "5"]] * 2 and self.conteo() == antes,
                "Fiscalista y socio consultan la cobertura pero no cargan",
                "403 al cargar · francisco (socio) sólo consulta · 08/12 ya suma 5 duplicados por la recarga del paso anterior")

        self.titulo("10 · Barreras de la base y bitácora")
        intentos = ("DELETE FROM ingesta_lote", "UPDATE ingesta_lote SET nuevos = 0 WHERE estado = 'completo'", "DELETE FROM ingesta_lote_item",
                    "UPDATE ingesta_lote_item SET resultado = 'nuevo'", "DELETE FROM metadato_carga", "UPDATE metadato_carga SET filas = 0",
                    "DELETE FROM cfdi_metadato", "UPDATE cfdi_metadato SET estatus = 'vigente' WHERE estatus = 'cancelado'",
                    "UPDATE cfdi_metadato SET monto = 1", "UPDATE documento_fiscal SET estado_sat = 'vigente' WHERE estado_sat = 'cancelado'",
                    "DELETE FROM documento_relacion", "UPDATE documento_relacion SET destino_id = NULL WHERE destino_id IS NOT NULL",
                    "DELETE FROM hallazgo", "UPDATE hallazgo SET titulo = 'x'", "DELETE FROM documento_recarga", "DELETE FROM cobertura_dia")
        fallaron = []
        with self.como():
            for sql in intentos:
                try:
                    with transaction.atomic():
                        with connection.cursor() as c:
                            c.execute(sql)
                    fallaron.append(sql)
                except DatabaseError:
                    pass
        self.ok(not fallaron, "La base impide borrar o reescribir lotes, metadatos, relaciones, hallazgos y «descancelar» un CFDI",
                f"{len(intentos) - len(fallaron)} de {len(intentos)} intentos rechazados por PostgreSQL" + (f" · pasaron: {fallaron}" if fallaron else ""))
        with self.como("contador", "contador"):
            v = bit.verificar()
            ev = {e: Bitacora.objects.filter(evento=e).count() for e in ("LOTE_PROCESADO", "METADATOS_CARGADOS", "METADATOS_DUPLICADOS",
                                                                         "CFDI_REGISTRADO", "CFDI_CANCELADO", "RELACION_VINCULADA")}
            b = consultas.balanza(PER, 1)
            self.ok(v["ok"] and ev == {"LOTE_PROCESADO": 5, "METADATOS_CARGADOS": 3, "METADATOS_DUPLICADOS": 2, "CFDI_REGISTRADO": 50,
                                       "CFDI_CANCELADO": 2, "RELACION_VINCULADA": 2},
                    f"Bitácora de SNO íntegra ({v['total']} registros)", "5 lotes · 3 cargas de metadatos y 2 repetidas · 50 CFDI · 2 cancelaciones")
            self.ok(b.cuadra and consultas.verificar_saldos() == [] and cobertura.verificar(D1, date(2026, 12, 31)) == [],
                    "Balanza cuadrada, saldos verificados contra el diario y cobertura verificada contra su origen", f"{fm(b.final_d)} = {fm(b.final_a)}")

    # ═══════════════════════════════════════════════════════════════════════════ Partes B y C
    def parte_b_y_c(self):
        gv, p = gen_vol(), b20()
        u = self.escenario()
        self.titulo("11 · GEN-VOL · F9: un lote de 40 recibidos se interrumpe en el 24 y se reintenta completo")
        zip40 = zip_de([(f"{folio}.xml", xml) for folio, _, xml in gv["compras"][:40]])
        real, llamadas = registrar_cfdi, []

        def se_cae_en_el_24(*a, **k):
            llamadas.append(a[0])
            if len(llamadas) == 24:
                raise KeyboardInterrupt("caída del importador")              # el proceso muere: nadie alcanza a marcar el lote
            return real(*a, **k)

        with override_settings(FECHA_OPERATIVA=HOY_VOL), self.vol():
            try:
                with mock.patch("libro.lotes.ingesta.registrar_cfdi", se_cae_en_el_24):
                    lotes.procesar_zip("recibidos_enero_1.zip", zip40)
                murio = False
            except KeyboardInterrupt:
                murio = True
            cortado = IngestaLote.objects.get()
            self.ok(murio and (cortado.estado, cortado.total, cortado.procesados) == ("en_proceso", 40, 23) and DocumentoFiscal.objects.count() == 23,
                    "El importador se cae en el archivo 24: lo hecho queda hecho", "23 de 40 registrados; el 24 no dejó nada a medias")
            r = lotes.procesar_zip("recibidos_enero_1.zip", zip40)
            cortado.refresh_from_db()
            self.ok(r.texto == "lote de 40 archivos (intento 2): 17 nuevos · 23 reconocidos sin efecto · 0 aislados." and cortado.estado == "interrumpido"
                    and DocumentoFiscal.objects.count() == 40, "Reintento del lote completo", r.texto)
            r = lotes.procesar_zip("recibidos_enero_1.zip", zip40)
            self.ok(r.texto == "lote de 40 archivos (intento 3): 40 reconocidos, 0 efectos." and DocumentoFiscal.objects.count() == 40,
                    "Tercera carga del mismo ZIP", r.texto)

            self.titulo("12 · GEN-VOL · F2: un XML con RFC receptor ajeno dentro del lote de recibidos")
            prov = gv["proveedores"]["P-04"]
            ajeno = xml_cfdi(uuid=uuid_sintetico("demo-f02/F2"), emisor=prov, receptor=(MIC, NOMBRES[MIC]), fecha="2027-01-08T10:00:00", serie="C",
                             folio="999", conceptos=[concepto("Mercancía", "1500.00")])
            resto = [(f"{folio}.xml", xml) for folio, _, xml in gv["compras"][40:]]
            resto.insert(2, ("C-999.xml", ajeno))
            r = lotes.procesar_zip("recibidos_enero_2.zip", zip_de(resto))
            item = IngestaLoteItem.objects.get(resultado="rechazado")
            self.ok((r.lote.total, r.lote.nuevos, r.lote.rechazados, r.lote.fuente_id) == (111, 110, 1, None) and (item.orden, item.codigo) == (3, "ING-RFC")
                    and not DocumentoFiscal.objects.filter(uuid=uuid_sintetico("demo-f02/F2")).exists() and Propuesta.objects.count() == DocumentoFiscal.objects.count() == 150,
                    "El tercer archivo del lote es de otra empresa: se aísla y el resto entra", f"ING-RFC · {item.mensaje}")
        with self.como("aux_cumbres", "auxiliar", self.mic):
            self.ok((DocumentoFiscal.objects.count(), IngestaRechazo.objects.count()) == (0, 0), "A MIC no le llega nada por esa carga", "0 documentos")

        with override_settings(FECHA_OPERATIVA=HOY_VOL):
            self.titulo("13 · GEN-VOL · totales de control y F1: V-037 se reimporta después de validada")
            with self.vol():
                r = lotes.procesar_zip("emitidos_enero.zip", zip_de([(f"{folio}.xml", xml) for folio, _, xml in gv["ventas"]]))
                e = DocumentoFiscal.objects.filter(rol="emitido").aggregate(n=Sum(1), s=Sum("subtotal"), i=Sum("iva_trasladado"), t=Sum("total"))
                c = DocumentoFiscal.objects.filter(rol="recibido").aggregate(s=Sum("subtotal"), i=Sum("iva_trasladado"), t=Sum("total"))
                n = (DocumentoFiscal.objects.filter(rol="emitido").count(), DocumentoFiscal.objects.filter(rol="recibido").count(), Propuesta.objects.count())
                self.ok(r.texto == "lote de 100 archivos: 100 nuevos · 0 reconocidos sin efecto · 0 aislados." and n == (100, 150, 250),
                        "100 ventas y 150 compras registradas; 250 propuestas, una por factura", "ninguna póliza se publica sola")
                self.ok((e["s"], e["i"], e["t"]) == (D("3200000.00"), D("480000.00"), D("3680000.00")),
                        "Ventas: control del laboratorio al centavo", f"subtotal {fm(e['s'])} · IVA {fm(e['i'])} · total {fm(e['t'])}")
                self.ok((c["s"], c["i"], c["t"]) == (D("2150000.00"), D("343999.94"), D("2471333.27")),
                        "Compras: control del laboratorio al centavo", f"subtotal {fm(c['s'])} · IVA {fm(c['i'])} · neto {fm(c['t'])} (retenciones 22,666.67)")
                doc = DocumentoFiscal.objects.get(referencia="V-037")
                terceros.confirmar_tercero(doc.tercero, "cliente", "MXN")
            with self.vol():
                prop = preparacion.preparar(DocumentoFiscal.objects.get(referencia="V-037"))
                hecha = contabilizar(prop.contenido, clave_idem=prop.clave_idem, huella_vista=prop.hash, rfc_ruta=RCN, periodo=PER_VOL)
                antes = (DocumentoFiscal.objects.count(), Propuesta.objects.count(), Poliza.objects.count(), DocumentoCartera.objects.count())
                v037 = next(xml for folio, _, xml in gv["ventas"] if folio == "V-037")
                r = registrar_cfdi("V-037.xml", v037)
                otra = contabilizar(prop.contenido, clave_idem=prop.clave_idem, huella_vista=prop.hash, rfc_ruta=RCN, periodo=PER_VOL)
                ahora = (DocumentoFiscal.objects.count(), Propuesta.objects.count(), Poliza.objects.count(), DocumentoCartera.objects.count())
                self.ok(r.texto == "V-037: duplicado, 0 efectos." and ahora == antes and (otra.folio, otra.nuevo) == (hecha.folio, False)
                        and Poliza.objects.count() == 1,
                        "V-037 validada y reimportada «el día 12» → duplicado, 0 efectos", f"contabilizar() devuelve el folio existente {hecha.folio} · 1 póliza")

                self.titulo("14 · GEN-VOL · cobertura de enero de 2027 contra metadatos")
                me = metadatos.cargar_metadatos("metadatos_emitidos_2027-01.txt", metadatos_sat([x for _, _, x in gv["ventas"]]), sentido="emitido",
                                                desde=date(2027, 1, 1), hasta=date(2027, 1, 31))
                mr = metadatos.cargar_metadatos("metadatos_recibidos_2027-01.txt", metadatos_sat([x for _, _, x in gv["compras"]]), sentido="recibido",
                                                desde=date(2027, 1, 1), hasta=date(2027, 1, 31))
                dias = cobertura.mes(PER_VOL)
                tot = (sum(d.emitido.esperados for d in dias), sum(d.emitido.encontrados for d in dias), sum(d.recibido.esperados for d in dias),
                       sum(d.recibido.encontrados for d in dias), sum(d.faltantes for d in dias))
                estados = sorted({d.estado for d in dias})
                av = cobertura.avance()
                self.ok((me.estado, mr.estado) == ("nuevo", "nuevo") and tot == (100, 100, 150, 150, 0) and set(estados) <= {"completo", "sin_movimientos", "inhabil"},
                        "Enero: 100 · 150 esperados y 100 · 150 encontrados, 0 faltantes", "ningún día Parcial ni Sin datos")
                self.ok(all(x.al_dia and x.continua == x.esperada == date(2027, 1, 29) for x in av) and cobertura.verificar(date(2027, 1, 1), date(2027, 1, 31)) == [],
                        "Fecha continua completa = fecha esperada en ambos sentidos", "29/01/2027 (D = 02/02; el 01/02 es inhábil) · cobertura verificada")
            with self.vol("contador", "contador"):
                v = bit.verificar()
                self.ok(v["ok"], f"Bitácora de RCN íntegra ({v['total']} registros)", "")

        # ═══════════════════════════════════════════════════════════════════════════════ Parte C
        self.titulo("15 · Listo para recorrerlo a mano: Servicios Norte queda con la tabla del prototipo B-20")
        can = self.cliente(u["aux_norte"])
        self.subir(can, [p["zips"][7], p["zips"][8]])
        self.subir(can, [p["zips"][9], p["v001"]])
        self.subir(can, meta=p["meta_emitidos"], sentido="emitido")
        t = self.subir(can, meta=p["meta_recibidos"], sentido="recibido").content.decode()
        self.ok([fila(t, n)[2:] for n in (7, 8, 9)] == [["6 · 9", "6 · 9", "0", "0", "0", "✓ Completo"], ["4 · 11", "4 · 11", "0", "1", "2", "✓ Completo"],
                                                        ["5 · 13", "5 · 12", "1", "0", "0", "! Parcial Emitidos: Completo · Recibidos: Parcial"]]
                and self.conteo() == (49, 48, 1, 0, 50, 3),
                f"{BASE}/facturas/ muestra 07/12 Completo · 08/12 Completo · 09/12 Parcial (falta …4C7E)",
                "49 comprobantes · 14 ventas por validar · 1 detenida · 1 nota de crédito en espera de V-003 · 32 compras por clasificar")
        self.imprimir_cobertura()
        shutil.rmtree(CARPETA, ignore_errors=True)
        CARPETA.mkdir(parents=True)
        archivos = [p["zips"][7], p["zips"][8], p["zips"][9], p["meta_emitidos"], p["meta_recibidos"], p["meta_emitidos_corte2"], p["faltante"], p["v001"]]
        for nombre, contenido in archivos:
            (CARPETA / nombre).write_bytes(contenido)
        self.ok(len(list(CARPETA.iterdir())) == len(archivos), f"Archivos sintéticos de la jornada en {CARPETA.relative_to(settings.BASE_DIR)}/",
                " · ".join(n for n, _ in archivos[:3]) + " · metadatos · G-033.xml")
