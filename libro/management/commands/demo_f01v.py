"""make demo-f01v · La primera factura de punta a punta (biblia §16.3) con datos sintéticos.

Parte A · recorre los seis pasos por las mismas pantallas que usa la persona e imprime ✓ o ✗ por comprobación:
abrir → cargar V-001.xml → revisar → «Validar esta póliza» → comprobar → repetir («duplicado, 0 efectos»),
más H-66, C12, C05, ING-RFC, tercero nuevo y las barreras de la base.

Parte B · reinicia y deja Servicios Norte con su apertura AP-00 y la propuesta de V-001 lista en
/e/SNO2001019X1/2026-12/bandeja/ para recorrerla a mano. Reinicia los datos de demostración.
"""
import hashlib
import html
import re
from datetime import date
from decimal import Decimal as D
from pathlib import Path

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management.base import BaseCommand
from django.db import connection, transaction
from django.db.utils import DatabaseError
from django.test import Client

from despacho import bitacora as bit
from despacho.contexto import contexto_empresa
from despacho.esquemas import reiniciar_datos_de_demostracion, esquema_al_dia
from despacho.models import PerfilUsuario
from despacho.servicios import confirmar_perfil, crear_empresa
from libro import catalogo, consultas, preparacion, terceros
from libro.contabilidad import Rechazo, clave_idempotente, contabilizar, fm, huella_propuesta, linea, propuesta
from libro.models import (Bitacora, CuentaFuncion, DocumentoCartera, DocumentoFiscal, FuenteArchivo, IngestaRechazo, Poliza, PolizaLinea,
                          Propuesta, Tercero)
from libro.sintetico import NOMBRES, OPERADORA_SASB, SERVICIOS_REGIO, concepto, uuid_sintetico, xml_cfdi

SNO, MIC = "SNO2001019X1", "MIC180522AB3"
PER = "2026-12"
CLAVE = "demo1234"
BASE = f"/e/{SNO}/{PER}"
BANCO, CAPITAL, CLIENTE, VENTAS, VENTAS_0, IVA_NC = "102-01-001", "301-01-000", "105-01-001", "401-01-000", "401-04-000", "209-01-000"
FIXTURE = Path(settings.BASE_DIR) / "docs" / "anexos" / "casos" / "MX-01" / "V-001.xml"
TECNOLOGIA = ("TEC2103087Q2", "TECNOLOGIA REGIA")
CERO = D("0.00")


def venta(n, importe, receptor=OPERADORA_SASB, emisor=None, fecha=None):
    return xml_cfdi(uuid=uuid_sintetico(f"demo-f01v/V-{n:03d}/{receptor[0]}"), emisor=emisor or (SNO, NOMBRES[SNO]), receptor=receptor,
                    fecha=fecha or f"2026-12-{min(n + 1, 28):02d}T09:00:00", serie="V", folio=f"{n:03d}", metodo="PPD",
                    conceptos=[concepto("Servicio de mantenimiento", importe)])


class Command(BaseCommand):
    help = "Demostración de F01V: un XML de venta → propuesta → validar sólo esa póliza → mayor y balanza → recarga sin efecto."

    def ok(self, cond, texto, detalle=""):
        self.resultados.append(bool(cond))
        marca = self.style.SUCCESS("✓") if cond else self.style.ERROR("✗")
        self.stdout.write(f"  {marca} {texto}" + (f"  · {detalle}" if detalle else ""))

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
    def cargar(c, contenido, nombre, seguir=True, base=BASE):
        return c.post(f"{base}/facturas/", {"archivo": SimpleUploadedFile(nombre, contenido, content_type="text/xml")}, follow=seguir)

    def validar(self, c, ficha):
        return c.post(f"{BASE}/bandeja/validar/", {"propuesta_id": self.oculto(ficha, "propuesta_id"),
                                                   "huella_vista": self.oculto(ficha, "huella_vista")})

    def escenario(self):
        """Servicios Norte como en el laboratorio MX-01: catálogo, mapa, Operadora SASB en 105-01-001 y apertura de $30,000."""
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
        for empresa in (self.sno, self.mic):
            confirmar_perfil(empresa, u["contador"])
            with contexto_empresa(empresa, u["contador"], "contador", PER):
                catalogo.aplicar_plantilla("base")
                catalogo.aprobar_mapa()
        with contexto_empresa(self.sno, u["contador"], "contador", PER):
            sasb = terceros.alta_tercero(rfc=OPERADORA_SASB[0], nombre="Operadora SASB", roles=("cliente",))
            p = propuesta("apertura", date(2026, 11, 30), "Apertura", ("APERTURA", PER, 1, "Apertura"),
                          [linea(BANCO, debe="30000.00"), linea(CAPITAL, haber="30000.00")], evidencia="Balanza inicial firmada")
            r = contabilizar(p, clave_idem=clave_idempotente(SNO, "APERTURA", PER, 1), huella_vista=huella_propuesta(p), rfc_ruta=SNO, periodo=PER)
            self.subcuenta_sasb = sasb.roles.get(rol="cliente").subcuenta_id
            self.apertura = r.folio
        self.u = u
        return u

    def como(self, nombre, rol, empresa=None):
        return contexto_empresa(empresa or self.sno, self.u[nombre], rol, PER)

    def saldos(self):
        """Clientes (105), Ventas (401) e IVA trasladado no cobrado (209) como los lee la balanza, y el número de pólizas."""
        with self.como("aux_norte", "auxiliar"):
            return (consultas.saldo("105-00-000"), -consultas.saldo("401-00-000"), -consultas.saldo("209-00-000"), Poliza.objects.count())

    def conteo(self):
        with self.como("aux_norte", "auxiliar"):
            return (DocumentoFiscal.objects.count(), Propuesta.objects.count(), Poliza.objects.count(), PolizaLinea.objects.count(),
                    DocumentoCartera.objects.count(), FuenteArchivo.objects.count())

    def imprimir_balanza(self, b):
        sal = lambda x: f"{fm(abs(x))} {'D' if x > 0 else 'A'}" if x else "0.00"
        fila = "      {:<34}{:>16}{:>13}{:>13}{:>24}"
        self.stdout.write(fila.format("Cuenta", "Inicial", "Debe", "Haber", "Final"))
        for r in b.renglones:
            self.stdout.write(fila.format(f"{r.corto} {r.nombre}"[:33], sal(r.inicial), fm(r.debe), fm(r.haber), sal(r.final)))
        self.stdout.write(fila.format("Totales", "", fm(b.debe), fm(b.haber), f"{fm(b.final_d)} = {fm(b.final_a)}"))

    def handle(self, *a, **o):
        import logging
        logging.getLogger("django.request").setLevel(logging.ERROR)  # los 403/404/422 son parte de la demostración
        self.resultados = []
        xml = FIXTURE.read_bytes()

        # ═══════════════════════════════════════════════════════════════════════════════ Parte A
        self.titulo("1 · Abrir: Servicios Norte y su apertura de $30,000")
        u = self.escenario()
        can, cco, cfi, cso = (self.cliente(u[k]) for k in ("aux_norte", "contador", "fiscal", "francisco"))
        self.ok(esquema_al_dia(self.sno) and esquema_al_dia(self.mic), "Dos empresas activas con su esquema al día",
                "0001_base + 0002_nucleo + 0003_documentos")
        with self.como("aux_norte", "auxiliar"):
            b = consultas.balanza(PER, 1)
            finales = {r.corto: r.final for r in b.renglones}
            self.ok(self.apertura == "AP-00" and finales == {"102": D("30000.00"), "301": D("-30000.00")} and b.cuadra,
                    "La balanza muestra banco y capital", f"{self.apertura} · 102 Bancos 30,000.00 D · 301 Capital 30,000.00 A")
            n_fun = CuentaFuncion.objects.count()
        self.ok(self.saldos() == (CERO, CERO, CERO, 1), "Antes de validar: Clientes 0.00 · Ventas 0.00 · IVA no cobrado 0.00", "1 póliza (AP-00)")
        self.ok(self.subcuenta_sasb == CLIENTE and n_fun == 15, "Operadora SASB es cliente con su subcuenta; la plantilla trae las cuentas de función",
                f"{CLIENTE} · {n_fun} funciones (ventas 16 %, 0 %, exentas e IVA no cobrado; desde F03, IVA pendiente y retenciones; desde F03A, devoluciones, IVA cobrado y pagado, y banco de anticipos)")
        r = can.get(f"{BASE}/bandeja/")
        self.ok("No hay facturas por validar." in r.content.decode(), "La bandeja «Por validar» está vacía y lo dice")

        self.titulo("2 · Cargar: el XML sintético de V-001 (F01V.1 · M04)")
        ficha = self.cargar(can, xml, "V-001.xml")
        t = ficha.content.decode()
        self.ok("V-001.xml: V-001 registrado · propuesta preparada." in t and ficha.redirect_chain[-1][0].split("?")[0] == f"{BASE}/bandeja/",
                "El auxiliar sube V-001.xml y cae en la ficha de su propuesta", f"{BASE}/bandeja/")
        with self.como("aux_norte", "auxiliar"):
            d = DocumentoFiscal.objects.get()
            p = Propuesta.objects.get()
            self.ok((d.rol, d.tipo, d.version, d.metodo_pago, d.estado_sat) == ("emitido", "I", "4.0", "PPD", "vigente")
                    and (d.subtotal, d.iva_trasladado, d.total) == (D("10344.83"), D("1655.17"), D("12000.00")),
                    "Documento fiscal registrado con las cifras del XML",
                    f"CFDI 4.0 · emitido · PPD · {fm(d.subtotal)} + {fm(d.iva_trasladado)} = {fm(d.total)} · UUID {d.uuid}")
            self.ok(d.fuente.huella == hashlib.sha256(xml).hexdigest(), "El original queda guardado con su huella (inmutable)",
                    f"SHA-256 {d.fuente.huella[:16]}…")
            self.ok((p.estado, p.version, p.pendiente) == ("preparada", 1, "") and p.clave_idem == f"{SNO}|PROVISION|{d.uuid}|1"
                    and p.hash == huella_propuesta(p.contenido),
                    "Una propuesta v1 preparada, con clave de idempotencia del evento", p.clave_idem)
            self.stdout.write(f"      regla: {p.regla_version}")
        self.ok("Origen (XML) y asiento propuesto" in t and "Efecto esperado en balanza" in t, "La ficha trae origen (XML), asiento y efecto esperado (B-16)")
        self.ok(self.saldos() == (CERO, CERO, CERO, 1), "Preparar no autoriza: la balanza no cambió", "105 = 0.00 · 401 = 0.00 · 209 = 0.00 · 1 póliza")

        self.titulo("3 · Revisar: cuentas e importes (F01V.2 · M06 · B-16)")
        asiento = all(x in t for x in (f'<span class="mono">{CLIENTE}</span> Clientes · Operadora SASB', f'<span class="mono">{VENTAS}</span> Ventas 16 %',
                                       f'<span class="mono">{IVA_NC}</span> IVA trasladado no cobrado'))
        self.ok(asiento and "10,344.83 · 1,655.17 · <b>12,000.00</b>" in t and "PPD · G03" in t,
                "Clientes 12,000.00 · Ventas 10,344.83 · IVA trasladado no cobrado 1,655.17", f"{CLIENTE} / {VENTAS} / {IVA_NC}")
        self.ok(t.count('id="btn_validar"') == 1 and "No existe «validar todas»" in t and not re.search(r'id="btn_validar"\s+disabled', t),
                "Un solo botón: «Validar esta póliza» (Alt+V)")
        r404 = [can.post(f"{BASE}/{ruta}", {"propuesta_id": p.id}).status_code for ruta in ("bandeja/validar-todas/", "bandeja/validar/todas/")]
        self.ok(r404 == [404, 404], "No existe «validar todas»: esas rutas no están", "HTTP 404")
        for c, quien in ((cfi, "El fiscalista"), (cso, "El socio (Francisco)")):
            b = c.get(f"{BASE}/bandeja/").content.decode()
            denegado = self.validar(c, ficha).status_code == 403 and self.cargar(c, venta(90, "100.00"), "V-090.xml", seguir=False).status_code == 403
            self.ok("Origen (XML) y asiento propuesto" in b and re.search(r'id="btn_validar"\s+disabled', b) and denegado,
                    f"{quien} consulta la propuesta pero no carga ni valida", "HTTP 403 · valida el auxiliar o el contador")

        self.titulo("4 · Validar: «Validar esta póliza». Sólo esa (F01V.3)")
        r = self.validar(can, ficha)
        pagina = can.get(r["Location"]).content.decode() if r.status_code == 302 else ""
        self.ok(r.status_code == 302 and "Póliza D-01 publicada: V-001. Sólo esa." in pagina, "El auxiliar valida y se crea D-01", "Póliza D-01 publicada: V-001. Sólo esa.")
        self.ok(self.saldos() == (D("12000.00"), D("10344.83"), D("1655.17"), 2),
                "Después de validar sólo V-001: 105 = 12,000.00 · 401 = 10,344.83 · 209 = 1,655.17", "2 pólizas (AP-00 + D-01)")
        with self.como("aux_norte", "auxiliar"):
            pol = Poliza.objects.get(tipo="diario")
            lineas = [(l.cuenta_id, l.debe, l.haber) for l in pol.lineas.all()]
            self.ok((pol.folio, pol.concepto, pol.fecha_economica, pol.validado_por) == ("D-01", "V-001 Operadora SASB (PPD)", date(2026, 12, 2), "aux_norte")
                    and lineas == [(CLIENTE, D("12000.00"), CERO), (VENTAS, CERO, D("10344.83")), (IVA_NC, CERO, D("1655.17"))],
                    "D-01 · «V-001 Operadora SASB (PPD)» · fecha económica 02/12/2026", "validó aux_norte (auxiliar)")
            for cta, debe, haber in lineas:
                self.stdout.write(f"      {cta}  {fm(debe):>12}  {fm(haber):>12}")
            prop = Propuesta.objects.get()
            cxc = DocumentoCartera.objects.get()
            self.ok((prop.estado, prop.poliza_id, prop.decidida_por) == ("validada", pol.id, "aux_norte") and pol.huella_propuesta == prop.hash
                    and pol.fuente_id == d.fuente_id,
                    "La decisión queda identificada: usuario, hora, huella de lo que vio y el original", f"huella {prop.hash[:16]}…")
            self.ok((cxc.tipo, cxc.folio, cxc.total, cxc.insoluto, cxc.uuid_cfdi) == ("CXC", "V-001", D("12000.00"), D("12000.00"), d.uuid),
                    "Nace la cuenta por cobrar V-001 con su UUID", "insoluto 12,000.00")
        r2 = self.validar(can, ficha)
        pagina = can.get(r2["Location"]).content.decode() if r2.status_code == 302 else ""
        self.ok("D-01: V-001 ya estaba publicada; 0 efectos." in pagina and self.saldos()[3] == 2, "Doble clic: no se crea un segundo folio",
                "D-01: V-001 ya estaba publicada; 0 efectos.")

        self.titulo("5 · Comprobar: auxiliar de Clientes y balanza")
        aux = can.get(f"{BASE}/auxiliares/?cuenta={CLIENTE}").content.decode()
        bal = can.get(f"{BASE}/balanza/?nivel=1").content.decode()
        self.ok("12,000.00" in aux and "V-001" in aux, f"El auxiliar de {CLIENTE} Operadora SASB trae V-001 por 12,000.00")
        self.ok(all(x in bal for x in ("12,000.00", "10,344.83", "1,655.17")), "La balanza trae las tres cifras")
        with self.como("contador", "contador"):
            cargos, abonos = consultas.totales_diario(consultas.diario(PER))
            b = consultas.balanza(PER, 1)
            self.ok((cargos, abonos) == (D("42000.00"), D("42000.00")) and b.cuadra and consultas.verificar_saldos() == [],
                    "El contador revisa: diario y balanza cuadran", f"diario {fm(cargos)} = {fm(abonos)} · balanza {fm(b.final_d)} = {fm(b.final_a)}")
            self.imprimir_balanza(b)
        iva = cfi.get(f"{BASE}/auxiliares/?cuenta={IVA_NC}").content.decode()
        with self.como("fiscal", "fiscalista"):
            cobrado = -consultas.saldo("208-00-000")
        self.ok("1,655.17" in iva and cobrado == CERO, "El fiscalista confirma: el IVA de una venta PPD queda en 209 (no cobrado), nada en 208",
                "209 = 1,655.17 · 208 = 0.00")

        self.titulo("6 · Repetir: el mismo XML otra vez (F01V.4)")
        antes, saldos = self.conteo(), self.saldos()
        r = self.cargar(can, xml, "V-001.xml")
        self.ok("V-001.xml: V-001: duplicado, 0 efectos." in r.content.decode(), "Segunda carga", "V-001: duplicado, 0 efectos.")
        self.ok(self.conteo() == antes and self.saldos() == saldos == (D("12000.00"), D("10344.83"), D("1655.17"), 2),
                "La balanza no cambia: siguen 2 pólizas y las mismas tres cifras",
                "documentos, propuestas, pólizas, líneas, cartera y originales: " + " · ".join(str(x) for x in antes))

        # ───────────────────────────────────────────────────────────────────────────────────────────
        self.titulo("7 · Una póliza a la vez: diez propuestas, una decisión (H-66)")
        with self.como("aux_norte", "auxiliar"):
            foto = [(x.codigo, x.inicial, x.debe, x.haber, x.final) for x in consultas.balanza(PER, 3).renglones]
        for n in range(2, 12):
            self.cargar(can, venta(n, f"{1000 * n}.00"), f"V-{n:03d}.xml", seguir=False)
        with self.como("aux_norte", "auxiliar"):
            igual = [(x.codigo, x.inicial, x.debe, x.haber, x.final) for x in consultas.balanza(PER, 3).renglones] == foto
            n_prep = Propuesta.objects.filter(estado="preparada").count()
            quinta = Propuesta.objects.get(referencia="V-005")
            sexta = Propuesta.objects.get(referencia="V-006")
        bandeja = can.get(f"{BASE}/bandeja/").content.decode()
        self.ok(n_prep == 10 and igual and '<b id="n_pendientes">10</b> pendientes' in bandeja and bandeja.count('id="btn_validar"') == 1,
                "Diez propuestas preparadas (V-002 a V-011) no cambian la balanza", "10 pendientes · un solo botón")
        r = self.validar(can, can.get(f"{BASE}/bandeja/?p={quinta.id}"))
        with self.como("aux_norte", "auxiliar"):
            hechas = list(Poliza.objects.filter(tipo="diario").order_by("id").values_list("folio", "concepto"))
            n_prep = Propuesta.objects.filter(estado="preparada").count()
        self.ok(r.status_code == 302 and hechas == [("D-01", "V-001 Operadora SASB (PPD)"), ("D-02", "V-005 Operadora SASB (PPD)")] and n_prep == 9
                and self.saldos() == (D("17800.00"), D("15344.83"), D("2455.17"), 3),
                "Validar una (V-005) cambia la balanza por una sola póliza", "D-02 · 9 siguen pendientes · 105 = 17,800.00")

        self.titulo("8 · La propuesta cambió después de verla (C12) y evento ya contabilizado (C05)")
        vista = can.get(f"{BASE}/bandeja/?p={sexta.id}")                       # el auxiliar abre V-006 (v1) …
        with self.como("contador", "contador"):                                # … y el contador cambia el criterio
            f = preparacion.definir_funcion("venta.tasa.0.160000", VENTAS_0, "Demostración de C12: criterio cambiado por el contador")
            v = dict(Propuesta.objects.filter(referencia="V-006").values_list("version", "estado"))
        self.ok(f.version == 2 and v == {1: "obsoleta", 2: "preparada"}, "El contador redefine la cuenta de ventas 16 %: las propuestas vivas se preparan de nuevo",
                "cuenta de función v2 · V-006 v1 obsoleta, v2 preparada")
        r = self.validar(can, vista)
        self.ok(r.status_code == 422 and "C12 · La propuesta v2 difiere de la que viste (v1). Recarga." in r.content.decode()
                and "No se escribió nada." in r.content.decode() and self.saldos()[3] == 3,
                "Validar la ficha vieja → rechazo C12 y cero efectos", "La propuesta v2 difiere de la que viste (v1). Recarga.")
        with self.como("contador", "contador"):
            f = preparacion.definir_funcion("venta.tasa.0.160000", VENTAS, "Plantilla base (se restituye tras la demostración)")
        nueva = can.get(f"{BASE}/bandeja/?p={sexta.id}", follow=True)
        r = self.validar(can, nueva)
        with self.como("aux_norte", "auxiliar"):
            v = list(Propuesta.objects.filter(referencia="V-006").order_by("version").values_list("version", "estado"))
            en_ventas = -consultas.saldo(VENTAS_0)
        self.ok("se preparó de nuevo (v3)" in nueva.content.decode() and r.status_code == 302 and v == [(1, "obsoleta"), (2, "obsoleta"), (3, "validada")]
                and en_ventas == CERO and self.saldos()[3] == 4,
                "Recargada y revisada de nuevo (v3, otra vez en 401-01), se valida", "D-03 · nada quedó en 401-04")
        with self.como("aux_norte", "auxiliar"):
            hecha = Propuesta.objects.get(referencia="V-001")
            try:
                contabilizar(hecha.contenido, clave_idem=f"{SNO}|PROVISION|otra-clave|1", huella_vista=hecha.hash, rfc_ruta=SNO, periodo=PER)
                e = None
            except Rechazo as exc:
                e = exc
        self.ok(e is not None and e.codigo == "C05" and e.mensaje == "V-001 ya tiene provisión: D-01.",
                "Provisionar V-001 otra vez con otra clave → rechazo C05", e.mensaje if e else "")

        self.titulo("9 · Controles de la carga: RFC ajeno, tercero nuevo, recibidos y archivos ilegibles")
        antes = self.conteo()
        ajeno = venta(88, "500.00", receptor=SERVICIOS_REGIO, emisor=(MIC, NOMBRES[MIC]))
        r = self.cargar(can, ajeno, "C-088.xml").content.decode()
        with self.como("aux_norte", "auxiliar"):
            rech = list(IngestaRechazo.objects.values_list("codigo", "nombre"))
        self.ok("C-088.xml: ING-RFC · " in r and f"no es de {SNO} ni para {SNO}: no pertenece a esta empresa" in r and self.conteo() == antes and rech == [("ING-RFC", "C-088.xml")],
                "Un XML de otra empresa se aísla: ni documento, ni propuesta, ni original en el almacén de SNO", "ING-RFC · queda el registro del rechazo")
        r = self.cargar(can, b"<cfdi:Comprobante", "roto.xml").content.decode()
        self.ok("roto.xml: ING-XML · " in r and self.conteo() == antes, "Un archivo ilegible se aísla con su código", "ING-XML")
        ficha = self.cargar(can, venta(12, "2000.00", receptor=TECNOLOGIA), "V-012.xml")
        t = ficha.content.decode()
        with self.como("aux_norte", "auxiliar"):
            nuevo = Tercero.objects.get(rfc=TECNOLOGIA[0])
            p12 = Propuesta.objects.get(referencia="V-012")
            propuesto = (nuevo.estado, nuevo.roles.count())
        self.ok(propuesto == ("propuesto", 0) and "Requiere dato." in t and re.search(r'id="btn_validar"\s+disabled', t)
                and "Confirmar a TECNOLOGIA REGIA como cliente · subcuenta 105-01-002" in t,
                "RFC nuevo en una factura: el tercero queda «propuesto» y la propuesta «requiere dato»", p12.pendiente)
        r = can.post(f"{BASE}/bandeja/confirmar-tercero/", {"propuesta_id": p12.id}, follow=True)
        ok_conf = "TECNOLOGIA REGIA confirmado como cliente con la subcuenta 105-01-002." in r.content.decode()
        r = self.validar(can, r)
        with self.como("aux_norte", "auxiliar"):
            s = consultas.saldo("105-01-002")
        self.ok(ok_conf and r.status_code == 302 and s == D("2320.00"), "Confirmado con un clic, la propuesta queda lista (v2) y se valida",
                "105-01-002 = 2,320.00")
        compra = xml_cfdi(uuid=uuid_sintetico("demo-f01v/G-001"), emisor=SERVICIOS_REGIO, receptor=(SNO, NOMBRES[SNO]), fecha="2026-12-03T12:00:00",
                          serie="G", folio="001", conceptos=[concepto("Servicio de limpieza", "5000.00")])
        r = self.cargar(can, compra, "G-001.xml").content.decode()
        with self.como("aux_norte", "auxiliar"):
            g = DocumentoFiscal.objects.get(referencia="G-001")
            borrador = Propuesta.objects.get(evento_origen=g.uuid)
            sin_poliza = borrador.poliza_id is None
        self.ok("G-001.xml: G-001 registrado · propuesta preparada." in r and g.rol == "recibido" and sin_poliza
                and (borrador.nivel, borrador.estado) == ("N6", "preparada") and "Por clasificar: concepto 1" in borrador.pendiente,
                "Una factura recibida se registra con su borrador «por clasificar»: no se puede validar sin cuenta (F03)", borrador.pendiente)

        self.titulo("10 · Aislamiento y barreras")
        cmi = self.cliente(u["aux_cumbres"])
        otra = cmi.get(f"/e/{MIC}/{PER}/facturas/").content.decode()
        with self.como("aux_cumbres", "auxiliar", self.mic):
            vacio = (DocumentoFiscal.objects.count(), Propuesta.objects.count(), Poliza.objects.count()) == (0, 0, 0)
        self.ok(vacio and "V-001" not in otra and "Sin datos:" in otra and cmi.get(f"/e/{MIC}/{PER}/bandeja/?p={p12.id}").status_code == 404,
                "MIC no ve ninguna factura ni propuesta de SNO", "«Sin datos», y la ficha de SNO responde 404 desde MIC")
        self.ok("ING-RFC" in self.cargar(cmi, xml, "V-001.xml", base=f"/e/{MIC}/{PER}").content.decode(), "V-001.xml cargado en MIC es ajeno a MIC", "ING-RFC")
        negados = 0
        intentos = ("DELETE FROM documento_fiscal", "UPDATE documento_fiscal SET total = 1", "DELETE FROM propuesta",
                    "UPDATE propuesta SET contenido = '{}'::jsonb", "UPDATE propuesta SET estado = 'validada', poliza_id = 1 WHERE estado = 'preparada'",
                    "INSERT INTO poliza (clave_idem, tipo, folio, fecha_economica, concepto, validado_por) VALUES ('x','diario','D-99','2026-12-02','x','x')")
        with self.como("aux_norte", "auxiliar"):
            for sql in intentos:
                try:
                    with transaction.atomic():
                        with connection.cursor() as c:
                            c.execute(sql)
                except DatabaseError:
                    negados += 1
        self.ok(negados == len(intentos), "La base impide borrar o editar documentos y propuestas, marcar «validada» sin póliza y escribir el diario desde la web",
                f"{negados} de {len(intentos)} intentos rechazados por PostgreSQL")
        with self.como("contador", "contador"):
            v = bit.verificar()
            ev = {e: Bitacora.objects.filter(evento=e).count() for e in ("CFDI_REGISTRADO", "CFDI_DUPLICADO", "CFDI_AISLADO", "POLIZA_CONTABILIZADA")}
            b = consultas.balanza(PER, 1)
            self.ok(v["ok"] and ev == {"CFDI_REGISTRADO": 13, "CFDI_DUPLICADO": 1, "CFDI_AISLADO": 2, "POLIZA_CONTABILIZADA": 5},
                    f"Bitácora de SNO íntegra ({v['total']} registros)", "13 CFDI registrados · 1 duplicado · 2 aislados · 5 pólizas")
            self.ok(b.cuadra and consultas.verificar_saldos() == [], "Balanza final cuadrada y saldos verificados contra el diario", f"{fm(b.final_d)} = {fm(b.final_a)}")

        # ═══════════════════════════════════════════════════════════════════════════════ Parte B
        self.titulo("11 · Listo para recorrerlo a mano: se reinicia y se deja V-001 por validar")
        u = self.escenario()
        can = self.cliente(u["aux_norte"])
        ficha = self.cargar(can, xml, "V-001.xml")
        with self.como("aux_norte", "auxiliar"):
            estado = list(Propuesta.objects.values_list("referencia", "estado", "version"))
        self.ok(estado == [("V-001", "preparada", 1)] and "Validar esta póliza" in ficha.content.decode() and self.saldos() == (CERO, CERO, CERO, 1),
                f"Servicios Norte con AP-00 y la propuesta de V-001 en {BASE}/bandeja/", "105 = 0.00 · 401 = 0.00 · 209 = 0.00 · 1 póliza")

        total, buenos = len(self.resultados), sum(self.resultados)
        self.stdout.write("\n" + "─" * 72)
        estilo = self.style.SUCCESS if total == buenos else self.style.ERROR
        self.stdout.write(estilo(f"F01V · {buenos} de {total} comprobaciones correctas"))
        self.stdout.write(f"\nPara recorrer los seis pasos en el navegador: make run → http://127.0.0.1:8000{BASE}/bandeja/  (contraseña de todos: {CLAVE})")
        self.stdout.write("  1 Abrir      aux_norte · Balanza: 102 Bancos 30,000.00 y 301 Capital 30,000.00")
        self.stdout.write("  2 Cargar     ya está cargado V-001.xml (docs/anexos/casos/MX-01/V-001.xml); la propuesta espera en «Por validar»")
        self.stdout.write("  3 Revisar    Clientes 12,000.00 · Ventas 10,344.83 · IVA trasladado no cobrado 1,655.17")
        self.stdout.write("  4 Validar    «Validar esta póliza» (Alt+V) → D-01. Sólo esa")
        self.stdout.write("  5 Comprobar  Auxiliares → 105-01-001 y Balanza: las tres cifras")
        self.stdout.write("  6 Repetir    Facturas → subir otra vez V-001.xml → «duplicado, 0 efectos»")
        self.stdout.write("  aux_norte valida · contador revisa cuentas (Cuentas → «Cuentas de función») · fiscal confirma el IVA en 209 · francisco (socio) consulta")
        if total != buenos:
            raise SystemExit(1)
