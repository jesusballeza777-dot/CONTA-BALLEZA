"""make demo-f12 · Paralelo con CONTPAQi, migración y nómina externa (M17 · M18 · M33 · A27 · A30 · A52 · V-40 · RQ-38 · DEC-01),
con datos sintéticos. El contador firma cada cierre del paralelo; el socio decide la transición tras seis cierres conciliados.

  1 Apertura: 300 partidas exportadas de CONTPAQi. Un centavo de diferencia → acta de diferencias; corregida, Σ partidas = control.
  2 El contador firma el acta: póliza de apertura con 300 documentos de cartera, cada uno con su UUID (V-40).
  3 Paralelo: seis cierres, de diciembre a mayo. Cada diferencia se clasifica; un mes con error conocido no se firma.
  4 Transición: seis cierres conciliados y respaldo restaurado con éxito; propone el contador, decide el socio. Acta firmada.
  5 Partida migrada: su cobro baja el saldo sin crear venta y su CFDI, si vuelve a entrar, no se provisiona de nuevo.
  6 Nómina externa: sólo totales; el contador aprueba la provisión y una dispersión de 25,000 liquida el pasivo una sola vez.
  7 Expediente de salida de un RFC, verificable por manifiesto y huellas; un archivo alterado se detecta.
  8 Barreras de la base, aislamiento por empresa y bitácoras.
"""
import logging
import zipfile
from datetime import date
from decimal import Decimal as D
from pathlib import Path

from django.conf import settings
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings

from despacho import bitacora as bit
from despacho.models import BitacoraDespacho, PruebaRestauracion
from libro import activos, bancos, cartera, catalogo, cierre, consultas, migracion, nomina, paralelo, preparacion, salida
from libro.bancos import ErrorBanco
from libro.contabilidad import clave_idempotente, contabilizar, fm, huella_propuesta, linea, propuesta
from libro.escenario_contpaqi import balanza_contpaqi, documentos_contpaqi, exportado
from libro.ingesta import registrar_cfdi
from libro.migracion import ErrorMigracion
from libro.models import (ActaApertura, Bitacora, Comparacion, CuentaBancaria, DocumentoCartera, EventoEconomico, MovimientoBancario,
                          NominaExterna, Poliza, PolizaLinea, Propuesta, Tercero, TerceroRol)
from libro.nomina import ErrorNomina
from libro.sintetico import NOMBRES, concepto, estado_csv, uuid_sintetico, xml_cfdi

from .demo_f02 import CLAVE
from .demo_f03a import plano
from .demo_f06 import DIC, MIC, RCN, SNO
from .demo_f06 import Command as F06

HOY = "2027-06-15"                                # el paralelo va de diciembre de 2026 a mayo de 2027; en junio se decide la transición
MESES = ["2026-12", "2027-01", "2027-02", "2027-03", "2027-04", "2027-05"]
JUN = "2027-06"
S, SJ, M = f"/e/{SNO}/{DIC}", f"/e/{SNO}/{JUN}", f"/e/{MIC}/{DIC}"
BANCO, CAPITAL, RENTA, VENTAS, IVA_NC, IVA_C, CLIENTES, PROVEEDORES = ("102-01-001", "301-01-000", "601-02-000", "401-01-000", "209-01-000",
                                                                       "208-01-000", "105-01-000", "201-01-000")
SUELDOS, PATRONALES, ISR_SAL, CUOTAS, POR_PAGAR = "601-21-000", "601-22-000", "216-01-000", "205-10-000", "205-11-000"
NOM = "NOM-2027-06-Q1"
RESUMEN = ("concepto,importe\r\nPercepciones,30000.00\r\nCuotas patronales,6000.00\r\nISR retenido,3200.00\r\nCuotas obreras,1800.00\r\n"
           "Neto a pagar,25000.00\r\n").encode("utf8")
POR_PERSONA = "nombre,rfc,concepto,importe\r\nJuan Pérez López,PELJ800101AB1,Percepciones,15000.00\r\n".encode("utf8")
JUNIO = [("M-0601", "2027-06-04", "SPEI RECIBIDO REFACCIONES DEL CENTRO", "0", "580.00"),
         ("M-0602", "2027-06-15", "DISPERSION DE NOMINA Q1", "25000.00", "0"),
         ("M-0603", "2027-06-15", "DISPERSION DE NOMINA", "25000.00", "0")]


def csv(nombre, contenido):
    return SimpleUploadedFile(nombre, contenido, content_type="text/csv")


class Command(F06):
    help = "Demostración de F12: apertura desde CONTPAQi, seis cierres de paralelo, transición, nómina externa y expediente de salida."

    def handle(self, *a, **o):
        logging.getLogger("django.request").setLevel(logging.ERROR)      # los 403/404 son parte de la demostración
        self.resultados = []
        with override_settings(FECHA_OPERATIVA=HOY, IA_PROVEEDOR="ninguno"):
            self.recorrido()
        total, buenos = len(self.resultados), sum(self.resultados)
        w = self.stdout.write
        w("\n" + "─" * 72)
        w((self.style.SUCCESS if total == buenos else self.style.ERROR)(f"F12 · {buenos} de {total} comprobaciones correctas"))
        w("\nEl contador firma cada cierre del paralelo; el socio decide la transición tras seis cierres conciliados.")
        w("Hasta el acta de transición, el libro oficial sigue en CONTPAQi (DEC-01). El sistema no calcula nómina ni recibe nómina por persona.")
        w("\nPara verlo en el navegador (la demostración ocurre el 15/06/2027, por eso se fija la fecha operativa):")
        w(f"  DESPACHO_HOY={HOY} make run → http://127.0.0.1:8000{SJ}/paralelo/   (contraseña de todos: {CLAVE})")
        w("  1 contador · «Paralelo»: etapa «Transición», acta de apertura v2 firmada con su conciliación, seis meses conciliados y el acta de transición.")
        w(f"  2 contador · http://127.0.0.1:8000/e/{SNO}/2027-02/paralelo/mes/ : febrero v2; en «Versiones», la v1 con el error que se corrigió.")
        w(f"    http://127.0.0.1:8000/e/{SNO}/2027-03/paralelo/mes/ : marzo, dos diferencias con «criterio aprobado» por el contador.")
        w(f"  3 contador · http://127.0.0.1:8000{SJ}/nomina/ : {NOM} «Liquidada», con su provisión y su única dispersión.")
        w(f"    http://127.0.0.1:8000{SJ}/bancos/ : M-0603 (25,000.00) sigue sin identificar: la nómina ya se liquidó una vez.")
        w("  4 francisco (socio) · http://127.0.0.1:8000/despacho/respaldos/ : restauración de prueba exitosa y el expediente de salida para descargar.")
        w(f"  5 aux_norte · http://127.0.0.1:8000{SJ}/paralelo/ : ve el paralelo, no firma; «Nómina» no aparece en su menú (403 si la pide).")
        w(f"  6 contador · http://127.0.0.1:8000{M}/paralelo/ : Cumbres no viene de una migración: «Sin migración».")
        if total != buenos:
            raise SystemExit(1)

    # ───────────────────────────────────────────────────────────────── utilidades
    def niega(self, fn, *a, **k):
        try:
            fn(*a, **k)
        except (ErrorMigracion, ErrorNomina, ErrorBanco) as e:
            return f"{e.codigo} · {e.mensaje}"
        return None

    def aux(self, periodo=DIC):
        return self.con(self.sno, periodo, "auxiliar", "aux_norte")

    def venta(self, folio, periodo, total, base, iva):
        """Una venta a crédito del mes a Refacciones del Centro (la provisión directa: el camino del CFDI se demostró en F03)."""
        with self.aux(periodo):
            t = Tercero.objects.get(rfc=RCN)
            cuenta = TerceroRol.objects.get(tercero=t, rol="cliente", moneda="MXN").subcuenta_id
            p = propuesta("diario", date(int(periodo[:4]), int(periodo[5:]), 12), f"Venta {folio} a crédito", ("PROVISION", f"uuid-{folio}", 1, folio),
                          [linea(cuenta, debe=total, documento=folio), linea(VENTAS, haber=base), linea(IVA_NC, haber=iva)],
                          evidencia=f"CFDI {folio}",
                          altas=[dict(tipo="CXC", folio=folio, tercero_id=t.id, cuenta=cuenta, total=total, iva=iva, metodo="PPD")])
            return contabilizar(p, clave_idem=clave_idempotente(SNO, "PROVISION", folio, 1), huella_vista=huella_propuesta(p), rfc_ruta=SNO,
                                periodo=periodo)

    def cerrar(self, periodo):
        """El contador declara, documenta cada seguimiento y libera el cierre del mes (F07)."""
        with self.con(self.sno, periodo):
            L = cierre.lista(periodo)
            if any(c.clave == "activos" and c.bloquea for c in L.controles):
                activos.declarar(periodo, "sin_activos", "La empresa no tiene activos fijos")
            for c in cierre.lista(periodo).bloqueos:
                if c.sustentable:
                    cierre.documentar(periodo, c.clave, f"Fuente ausente con sustento: {c.control}", "Correo del cliente")
            for c in cierre.lista(periodo).por_documentar:
                cierre.documentar(periodo, c.clave, f"Revisado con el cliente: {c.control}")
            return cierre.liberar(periodo, periodo, cierre.lista(periodo).huella)

    def contpaqi(self, periodo, cambios=None, sin=(), saldos=None):
        with self.aux(periodo):
            return balanza_contpaqi(periodo, cambios), documentos_contpaqi(periodo, sin, saldos)

    def compara(self, c, periodo, **kw):
        b, d = self.contpaqi(periodo, **kw)
        return c.post(f"/e/{SNO}/{periodo}/paralelo/accion/", {"accion": "comparar", "balanza": csv(f"balanza_{periodo}.csv", b),
                                                               "documentos": csv(f"documentos_{periodo}.csv", d)}, follow=True)

    def clasifica(self, c, periodo, clave, clase, nota):
        with self.aux(periodo):
            comp = paralelo.vigente(periodo)
        return c.post(f"/e/{SNO}/{periodo}/paralelo/accion/", {"accion": "clasificar", "comparacion": comp.id, "clave": clave, "clase": clase,
                                                               "nota": nota}, follow=True)

    def firma_mes(self, c, periodo):
        with self.aux(periodo):
            comp = paralelo.vigente(periodo)
            huella = paralelo.estado_de(comp)["huella"]
        return c.post(f"/e/{SNO}/{periodo}/paralelo/accion/", {"accion": "firmar_mes", "comparacion": comp.id, "huella": huella}, follow=True)

    def foto(self, empresa):
        with self.con(empresa, DIC):
            return (Poliza.objects.count(), PolizaLinea.objects.count(), DocumentoCartera.objects.count(), Bitacora.objects.latest("id").hash)

    # ════════════════════════════════════════════════════════════════════════════
    def recorrido(self):
        u = self.escenario()
        con, aux, fran = self.cliente(u["contador"]), self.cliente(u["aux_norte"]), self.cliente(u["francisco"])
        w = self.stdout.write
        foto_cumbres = self.foto(self.mic)

        # ───────────────────────────────────────────────────────────── 1 · Apertura
        self.titulo("1 · Apertura de Servicios Norte: lo exportado de CONTPAQi al 30/11/2026 (300 partidas abiertas)")
        r = aux.get(f"{S}/paralelo/")
        self.ok('id="etapa_sin_migracion"' in r.content.decode() and 'id="form_apertura"' in r.content.decode(),
                "«Paralelo» antes de empezar: sin migración; el auxiliar puede cargar la balanza y las partidas abiertas")
        grande = dict(n_cxc=180, n_cxp=120, clientes=12, proveedores=8, banco="250000.00")
        balanza, partidas, _ = exportado(descuadre="0.01", **grande)
        r = aux.post(f"{S}/paralelo/accion/", {"accion": "cargar_apertura", "corte": "2026-11-30", "balanza": csv("balanza_nov.csv", balanza),
                                               "partidas": csv("partidas_nov.csv", partidas)}, follow=True)
        with self.aux():
            acta1 = migracion.acta_en_curso()
            polizas = Poliza.objects.count()
        dif = next(x for x in acta1.conciliacion if x["cuenta"] == CLIENTES)
        self.ok(acta1.estado == "con_diferencias" and [d["codigo"] for d in acta1.diferencias] == ["MIG-CONTROL"] and dif["diferencia"] == "0.01"
                and "Acta de diferencias v1" in plano(r) and polizas == 0,
                "A52 · Un centavo entre la balanza y las partidas → acta de diferencias (no mueve saldos)", acta1.diferencias[0]["texto"])
        self.ok((self.niega(self._firmar, acta1) or "").startswith("MIG-DIFERENCIAS") and 'id="form_firmar_apertura"' not in con.get(f"{S}/paralelo/").content.decode(),
                "Un acta de diferencias no se firma: ni el servicio ni la pantalla del contador lo ofrecen")
        balanza, partidas, datos = exportado(**grande)
        r = aux.post(f"{S}/paralelo/accion/", {"accion": "cargar_apertura", "corte": "2026-11-30", "balanza": csv("balanza_nov_v2.csv", balanza),
                                               "partidas": csv("partidas_nov_v2.csv", partidas)}, follow=True)
        with self.aux():
            acta = migracion.acta_en_curso()
        w("      CONCILIACIÓN DEL ACTA v2                         Balanza CONTPAQi      Σ partidas   Partidas")
        for x in acta.conciliacion:
            w(f"        {x['control']:<28}{x['cuenta']:<14}{fm(x['balanza']):>16}{fm(x['partidas']):>16}{x['n']:>9}  {'✓' if x['cuadra'] else '✗'}")
        self.ok(acta.estado == "borrador" and acta.version == 2 and all(x["cuadra"] for x in acta.conciliacion) and len(acta.partidas) == 300
                and "Σ partidas = saldo de control, al centavo" in plano(r),
                f"Corregido en CONTPAQi y cargado de nuevo: Σ partidas = saldo de control al centavo (clientes {fm(datos['CXC'])}, "
                f"proveedores {fm(datos['CXP'])})")
        self.ok('id="firma_del_contador"' in r.content.decode() and (self.niega(self._firmar, acta, rol="auxiliar") or "").startswith("MIG-PERMISO"),
                "El auxiliar carga; la firma es del contador")

        # ───────────────────────────────────────────────────────────── 2 · Firma del acta
        self.titulo("2 · El contador firma el acta de apertura: 300 documentos con su UUID (V-40)")
        r = con.post(f"{S}/paralelo/accion/", {"accion": "firmar_apertura", "acta": acta.id, "huella": acta.hash}, follow=True)
        with self.aux():
            acta = ActaApertura.objects.get(pk=acta.pk)
            docs = list(DocumentoCartera.objects.all())
            control = cartera.verificar_control()
            b = consultas.balanza(DIC)
            saldos = (consultas.saldo(CLIENTES, hasta=date(2026, 11, 30)), consultas.saldo(PROVEEDORES, hasta=date(2026, 11, 30)))
            terceros_n = Tercero.objects.count()
            e = paralelo.etapa()
        self.ok(acta.estado == "firmada" and acta.firmada_por == "contador" and "firmada: póliza AP-00 con 300 partidas" in plano(r),
                "Acta de apertura v2 firmada por el contador: póliza AP-00 al 30/11/2026")
        self.ok(len(docs) == 300 and {str(d.uuid_cfdi) for d in docs} == set(datos["uuids"]),
                "V-40 · Apertura de 300 partidas sin perder UUID: 300 documentos de cartera, 300 UUID distintos, los mismos del archivo")
        self.ok(saldos == (datos["CXC"], -datos["CXP"]) and all(x["coincide"] for x in control) and len(control) == 20 and b.cuadra and terceros_n == 20,
                f"Apertura por UUID = balanza de CONTPAQi: clientes {fm(saldos[0])}, proveedores {fm(-saldos[1])}; 20 subcuentas de tercero = Σ documentos")
        self.ok(e["clave"] == "paralelo" and "CONTPAQi" in e["oficial"] and "El libro oficial sigue en CONTPAQi" in plano(con.get(f"{S}/paralelo/")),
                "DEC-01 · Empieza el paralelo: el libro oficial sigue en CONTPAQi")
        self.ok((self.niega(self._cargar, balanza, partidas) or "").startswith("MIG-APERTURA"), "No hay segunda apertura: MIG-APERTURA")

        # ───────────────────────────────────────────────────────────── 3 · Paralelo
        self.titulo("3 · Paralelo: seis cierres, de diciembre de 2026 a mayo de 2027")
        r = aux.get(f"{S}/paralelo/mes/")
        self.ok('id="sin_cierre"' in r.content.decode(), "A27 · Sin cierre liberado en el sistema no hay comparación: el paralelo compara dos cierres")
        for i, p in enumerate(MESES):
            self.venta(f"V-{p}", p, f"{D(2320) + 116 * i:.2f}", f"{D(2000) + 100 * i:.2f}", f"{D(320) + 16 * i:.2f}")
            self.cerrar(p)
        # Diciembre: idéntico.
        r = self.compara(aux, MESES[0])
        self.ok("sin diferencias. Falta la firma del contador." in plano(r) and 'id="firma_el_contador"' in r.content.decode(),
                "Diciembre: los dos cierres coinciden por cuenta y por documento (301 documentos). El auxiliar no firma")
        r = self.firma_mes(con, MESES[0])
        self.ok("conciliado y firmado por contador: van 1 cierre(s) del paralelo" in plano(r), "El contador firma diciembre: 1 de 6")
        # Enero: CONTPAQi registró en enero la renta de febrero → «fecha».
        r = self.compara(aux, MESES[1], cambios={RENTA: "4000.00", BANCO: "-4000.00"})
        self.ok("2 diferencia(s); cada una se clasifica con su nota" in plano(r), "Enero: CONTPAQi trae 4,000.00 de renta que el sistema no tiene (dos cuentas difieren)")
        r = self.firma_mes(con, MESES[1])
        self.ok("PAR-SIN-CLASIFICAR" in plano(r), "Con diferencias sin clasificar el mes no se firma", "PAR-SIN-CLASIFICAR")
        for cuenta in (RENTA, BANCO):
            r = self.clasifica(aux, MESES[1], f"C|{cuenta}", "fecha", "CONTPAQi registró el 31/01 la renta de febrero; aquí entra con su CFDI en febrero")
        self.ok("Diferencia clasificada como «fecha»" in plano(r) and "conciliado y firmado" in plano(self.firma_mes(con, MESES[1])),
                "El auxiliar clasifica las dos como «fecha», con su nota; el contador firma enero: 2 de 6")
        # Febrero: error conocido → no se firma; corregido → v2.
        folio_feb = f"V-{MESES[2]}"
        r = self.compara(aux, MESES[2], saldos={folio_feb: "0.00"}, cambios={CLIENTES: "-2552.00", BANCO: "2552.00"})
        self.clasifica(aux, MESES[2], f"C|{CLIENTES}", "error_propio", "CONTPAQi aplicó a esta factura un cobro que es de otro cliente")
        self.clasifica(aux, MESES[2], f"C|{BANCO}", "error_propio", "El mismo cobro mal aplicado en CONTPAQi")
        self.clasifica(aux, MESES[2], f"D|CXC|{RCN}|{folio_feb}", "error_propio", "En CONTPAQi quedó en cero; el cliente no la ha pagado")
        r = self.firma_mes(con, MESES[2])
        self.ok("PAR-PENDIENTE" in plano(r) and "no se firma un mes con un error conocido" in plano(r),
                "Febrero: tres diferencias por un cobro mal aplicado, clasificadas «error propio» → el contador no puede firmar", "PAR-PENDIENTE")
        r = self.compara(aux, MESES[2])
        with self.aux(MESES[2]):
            v_feb = [(x.version, x.estado, x.resumen["diferencias"]) for x in paralelo.historial(MESES[2])]
        self.ok(v_feb == [(2, "en_revision", 0), (1, "sustituida", 3)] and "conciliado y firmado" in plano(self.firma_mes(con, MESES[2])),
                "Corregido en CONTPAQi y comparado de nuevo: v2 sin diferencias (la v1 queda «sustituida»); el contador firma febrero: 3 de 6")
        # Marzo: criterio aprobado, sólo del contador.
        r = self.compara(aux, MESES[3], cambios={IVA_NC: "-480.00", IVA_C: "480.00"})
        r = self.clasifica(aux, MESES[3], f"C|{IVA_NC}", "criterio_aprobado", "CONTPAQi no separa el IVA no cobrado")
        self.ok("PAR-CRITERIO" in plano(r) and '<option value="criterio_aprobado"' not in aux.get(f"/e/{SNO}/{MESES[3]}/paralelo/mes/").content.decode(),
                "Marzo: CONTPAQi lleva 480.00 de IVA como cobrado. «Criterio aprobado» no lo puede decir el auxiliar", "PAR-CRITERIO")
        for cuenta in (IVA_NC, IVA_C):
            r = self.clasifica(con, MESES[3], f"C|{cuenta}", "criterio_aprobado", "El sistema separa el IVA trasladado no cobrado (flujo); CONTPAQi no")
        self.ok("conciliado y firmado" in plano(self.firma_mes(con, MESES[3])), "El contador aprueba el criterio en las dos cuentas y firma marzo: 4 de 6")
        # Abril: el 5.º cierre; todavía no alcanza.
        self.compara(aux, MESES[4])
        self.firma_mes(con, MESES[4])
        r = con.post(f"{SJ}/paralelo/accion/", {"accion": "proponer"}, follow=True)
        self.ok("PAR-REQUISITOS" in plano(r) and "Van 5 de 6 cierres conciliados" in plano(r), "Con cinco cierres no hay transición", "Van 5 de 6")
        self.compara(aux, MESES[5])
        self.firma_mes(con, MESES[5])
        with self.con(self.sno, JUN):
            meses = paralelo.meses()
            req = paralelo.requisitos()
        w("      MES              CIERRE   COMPARACIÓN   DIFERENCIAS   ESTADO                    FIRMÓ")
        for m in meses:
            if m["comparacion"] is None:
                w(f"        {m['nombre']:<16}{'—':<9}{'—':<14}{'—':<14}{m['marca']}")
                continue
            w(f"        {m['nombre']:<16}v{m['cierre'].version:<8}v{m['comparacion'].version:<13}{m['estado']['total']:<14}{m['marca']:<26}{m['comparacion'].firmada_por}")
        self.ok([m["periodo"] for m in meses] == MESES + [JUN] and all(m["conciliado"] and m["comparacion"].firmada_por == "contador" for m in meses[:6])
                and req["van"] == 6,
                "Seis cierres conciliados, consecutivos desde el inicio del paralelo; cada uno con la firma del contador")

        # ───────────────────────────────────────────────────────────── 4 · Transición
        self.titulo("4 · Transición: respaldo restaurado con éxito, firma del contador y decisión del socio (§17.2)")
        r = con.post(f"{SJ}/paralelo/accion/", {"accion": "proponer"}, follow=True)
        self.ok("PAR-REQUISITOS" in plano(r) and "restaurado con éxito" in plano(r),
                "Seis cierres no bastan: falta un respaldo de la empresa restaurado con éxito después del último cierre conciliado")
        self.ok(con.get("/despacho/respaldos/").status_code == 403 and "sin probar" in plano(fran.get("/despacho/respaldos/")),
                "M18 · El panel de respaldos es del socio (403 para el contador). Servicios Norte: «sin probar»")
        antes = self.foto(self.sno)
        r = fran.post("/despacho/respaldos/", {"rfc": SNO, "accion": "probar"}, follow=True)
        prueba = PruebaRestauracion.objects.filter(empresa=self.sno).first()
        self.ok(prueba is not None and prueba.ok and prueba.firma == "valida" and prueba.conteos["poliza"] == antes[0]
                and prueba.conteos["documento_cartera"] == antes[2] and prueba.bitacora_cabeza == antes[3] and "exitosa" in plano(r),
                f"Restauración de prueba exitosa: el respaldo de {SNO} se restauró en una base aislada y cuadran {antes[0]} pólizas, "
                f"{antes[2]} documentos, {prueba.originales if prueba else '—'} originales y la bitácora")
        self.ok(self.foto(self.sno) == antes and self.foto(self.mic) == foto_cumbres, "…sin tocar la base de trabajo ni a Mantenimiento Industrial Cumbres")
        r = aux.post(f"{SJ}/paralelo/accion/", {"accion": "proponer"}, follow=True)
        self.ok("PAR-PERMISO" in plano(r), "El auxiliar no propone la transición")
        r = con.post(f"{SJ}/paralelo/accion/", {"accion": "proponer"}, follow=True)
        with self.con(self.sno, JUN):
            t = paralelo.transicion_pendiente()
        self.ok(t is not None and t.oficial_desde == JUN and [c["periodo"] for c in t.cierres] == MESES and t.propuesta_por == "contador"
                and "La decide el socio" in plano(r), "El contador propone el acta de transición con su firma: libro oficial en el sistema desde junio 2027")
        r = con.post(f"{SJ}/paralelo/accion/", {"accion": "decidir", "acta": t.id, "huella": t.hash, "decision": "aprobar"}, follow=True)
        self.ok("PAR-PERMISO" in plano(r) and 'id="form_decidir"' not in con.get(f"{SJ}/paralelo/").content.decode(),
                "Quien propone no decide: el contador no ve el botón y el servicio lo niega")
        r = fran.post(f"{SJ}/paralelo/accion/", {"accion": "decidir", "acta": t.id, "huella": t.hash, "decision": "aprobar"}, follow=True)
        with self.con(self.sno, JUN):
            e = paralelo.etapa()
            texto = paralelo.texto_acta(e["transicion"]) if e["transicion"] else ""
        for renglon in texto.splitlines():
            w("      " + renglon)
        self.ok(e["clave"] == "transicion" and e["transicion"].decidida_por == "francisco" and "aprobada: desde junio 2027 el libro oficial es este sistema" in plano(r),
                "ACTA DE TRANSICIÓN FIRMADA: propone el contador, aprueba el socio. Desde junio de 2027 el libro oficial es este sistema")
        d = fran.get(f"{SJ}/paralelo/transicion/{t.id}/acta.txt")
        self.ok(d.status_code == 200 and d["X-Huella"] == t.hash and "Cierres conciliados y firmados (6):" in d.content.decode(),
                "El acta se descarga en texto con sus seis cierres, el respaldo restaurado, las dos firmas y su huella")
        b, dd = self.contpaqi(MESES[5])
        self.ok((self.niega(self._comparar, JUN, b, dd) or "").startswith("PAR-ETAPA"), "Desde junio ya no hay paralelo: PAR-ETAPA")

        # ───────────────────────────────────────────────────────────── 5 · Partida migrada
        self.titulo("5 · Una partida migrada: su cobro no crea venta y su CFDI no se provisiona de nuevo (M17)")
        with self.con(self.sno, JUN):
            bancos.alta_cuenta_bancaria(BANCO, "BBVA", "BBVA ···4471", "4471")
        with self.aux(JUN):
            bancos.importar_corte(CuentaBancaria.objects.get(cuenta_id=BANCO), "bbva_junio.csv",
                                  estado_csv(JUNIO, "250000.00", fecha_ini="2027-06-01", fecha_fin="2027-06-30"))
            doc = DocumentoCartera.objects.get(folio="A-1000")
            antes_doc = (doc.total, doc.insoluto, doc.iva_pendiente)
            ventas = consultas.saldo(VENTAS)
            provisiones = EventoEconomico.objects.filter(tipo="PROVISION").count()
            r_lay = bancos.identificar(MovimientoBancario.objects.get(mov_id="M-0601"), "cobro", aplicaciones=[(doc, D("580.00"))],
                                       evidencia="Layout del cliente del 04/06/2027", origen="cliente")
            prop = Propuesta.objects.get(pk=r_lay.propuesta.pk)
            pago = contabilizar(prop.contenido, clave_idem=prop.clave_idem, huella_vista=prop.hash, rfc_ruta=SNO, periodo=JUN)
            doc.refresh_from_db()
            lineas = sorted((l.cuenta_id, l.debe, l.haber) for l in PolizaLinea.objects.filter(poliza_id=pago.poliza_id))
            despues = (consultas.saldo(VENTAS), EventoEconomico.objects.filter(tipo="PROVISION").count())
        self.ok(antes_doc == (D("1160.00"), D("1160.00"), D("160.00")) and (doc.insoluto, doc.iva_pendiente) == (D("580.00"), D("80.00")),
                "A-1000 nació en la apertura con saldo 1,160.00. Cobro de 580.00 identificado por el layout: su saldo baja a 580.00")
        self.ok(despues == (ventas, provisiones) and all(not c.startswith("401") for c, _, _ in lineas)
                and (IVA_NC, D("80.00"), D("0.00")) in lineas and (IVA_C, D("0.00"), D("80.00")) in lineas,
                "El cobro de una partida migrada no crea venta: banco contra cliente y 80.00 de IVA de «no cobrado» a «cobrado»", pago.folio)
        xml = xml_cfdi(uuid=uuid_sintetico("MIG/A-1000"), emisor=(SNO, NOMBRES[SNO]), receptor=(RCN, NOMBRES[RCN]), fecha="2026-09-01T10:00:00",
                       serie="A", folio="1000", conceptos=[concepto("Servicio de mantenimiento", "1000.00")])
        with self.aux(JUN):
            reg = registrar_cfdi("A-1000.xml", xml)
            porque = preparacion.por_que_sin_propuesta(reg.documento)
            n_docs = DocumentoCartera.objects.count()
        self.ok(reg.propuesta is None and "No se provisiona de nuevo (M17)" in porque and n_docs == 306,
                "El CFDI de A-1000 vuelve a entrar en una descarga: se guarda, pero no se provisiona de nuevo", porque)

        # ───────────────────────────────────────────────────────────── 6 · Nómina externa
        self.titulo("6 · Nómina externa: sólo totales; una dispersión de 25,000 liquida el pasivo una sola vez (M33 · A30)")
        self.ok(aux.get(f"{SJ}/nomina/").status_code == 403 and f"{SJ}/nomina/" not in aux.get(f"{SJ}/").content.decode()
                and con.get(f"{SJ}/nomina/").status_code == 200 and fran.get(f"{SJ}/nomina/").status_code == 200,
                "V-16 · Acceso por rol: «Nómina» sólo la ven el contador y el socio (403 para el auxiliar; ni aparece en su menú)")
        with self.con(self.sno, JUN):
            for codigo, nombre in ((SUELDOS, "Sueldos y salarios"), (PATRONALES, "Cuotas patronales"), (ISR_SAL, "ISR retenido por salarios"),
                                   (CUOTAS, "Cuotas de seguridad social por pagar"), (POR_PAGAR, "Sueldos por pagar")):
                catalogo.crear_cuenta(codigo=codigo, nombre=nombre)
            for funcion, cuenta in (("nomina.sueldos", SUELDOS), ("nomina.cuotas_patronales", PATRONALES), ("nomina.isr_retenido", ISR_SAL),
                                    ("nomina.cuotas_por_pagar", CUOTAS), ("nomina.por_pagar", POR_PAGAR)):
                preparacion.definir_funcion(funcion, cuenta, "Criterio del contador, 01/06/2027")
        datos_n = {"accion": "registrar", "clave": NOM, "fecha": "2027-06-15", "descripcion": "Primera quincena de junio 2027"}
        r = con.post(f"{SJ}/nomina/accion/", dict(datos_n, resumen=csv("nomina_q1_detalle.csv", POR_PERSONA)), follow=True)
        with self.con(self.sno, JUN):
            guardados = NominaExterna.objects.count()
        self.ok("NOM-PERSONA" in plano(r) and guardados == 0, "Un archivo con nombre y RFC por persona se rechaza y no se guarda: sólo totales", "NOM-PERSONA")
        with self.aux(JUN):
            sin = self.niega(bancos.identificar, MovimientoBancario.objects.get(mov_id="M-0602"), "nomina", clave=NOM, evidencia="Layout de dispersión")
            sueldos0 = consultas.saldo(SUELDOS)
        self.ok((sin or "").startswith("NOM-SIN-PROVISION") and sueldos0 == 0,
                "Sin provisión, el egreso de 25,000.00 queda en conciliación; no se duplica gasto", (sin or "")[:118])
        r = con.post(f"{SJ}/nomina/accion/", dict(datos_n, resumen=csv("nomina_q1.csv", RESUMEN)), follow=True)
        with self.con(self.sno, JUN):
            n = NominaExterna.objects.get()
            ficha = nomina.ficha(n)
        w("      PÓLIZA DE PROVISIÓN PROPUESTA                                         DEBE          HABER")
        for l in ficha["contenido"]["lineas"]:
            w(f"        {l['cuenta']:<12}{l['concepto'][:48]:<48}{fm(l.get('debe') or 0) if l.get('debe') else '':>14}{fm(l.get('haber') or 0) if l.get('haber') else '':>15}")
        self.ok("registrado: sólo totales" in plano(r) and f'id="propuesta_{NOM}"' in r.content.decode(),
                "El contador registra el resumen (percepciones 30,000.00, neto 25,000.00): póliza respaldada por totales, a la vista antes de aprobar")
        r = con.post(f"{SJ}/nomina/accion/", {"accion": "aprobar", "nomina": n.id, "huella": ficha["huella"]}, follow=True)
        r2 = con.post(f"{SJ}/nomina/accion/", {"accion": "aprobar", "nomina": n.id, "huella": ficha["huella"]}, follow=True)
        with self.con(self.sno, JUN):
            est = nomina.estado_de(n)
        self.ok(est["clave"] == "provisionada" and est["por_pagar"] == D("25000.00") and "publicada con la póliza" in plano(r) and "ya estaba publicada" in plano(r2),
                "El contador aprueba la provisión: pasivo de 25,000.00 por dispersar. Aprobar dos veces no provisiona dos veces", est["provision"].folio)
        with self.aux(JUN):
            r_lay = bancos.identificar(MovimientoBancario.objects.get(mov_id="M-0602"), "nomina", clave=NOM, evidencia="Layout de dispersión del cliente",
                                       origen="cliente")
            comprometida = self.niega(bancos.identificar, MovimientoBancario.objects.get(mov_id="M-0603"), "nomina", clave=NOM, evidencia="Layout")
            prop = Propuesta.objects.get(pk=r_lay.propuesta.pk)
            pago = contabilizar(prop.contenido, clave_idem=prop.clave_idem, huella_vista=prop.hash, rfc_ruta=SNO, periodo=JUN)
            otra = self.niega(bancos.identificar, MovimientoBancario.objects.get(mov_id="M-0603"), "nomina", clave=NOM, evidencia="Layout")
        with self.con(self.sno, JUN):
            est = nomina.estado_de(n)
            cifras = (consultas.saldo(POR_PAGAR), consultas.saldo(SUELDOS), len(est["dispersiones"]))
            p = propuesta("egreso", date(2027, 6, 16), "Segunda dispersión de la misma nómina", ("MANUAL", "nomina-doble", 1),
                          [linea(POR_PAGAR, debe="25000.00", documento=NOM), linea(BANCO, haber="25000.00")], evidencia="Captura manual")
            try:
                contabilizar(p, clave_idem=clave_idempotente(SNO, "MANUAL", "nomina-doble", 1), huella_vista=huella_propuesta(p), rfc_ruta=SNO, periodo=JUN)
                c10 = None
            except Exception as x:
                c10 = f"{getattr(x, 'codigo', '')} · {getattr(x, 'mensaje', x)}"
        self.ok(est["clave"] == "liquidada" and cifras == (D("0.00"), D("30000.00"), 1),
                "El layout identifica la dispersión M-0602 y el egreso liquida el pasivo: por pagar 0.00; el gasto sigue en 30,000.00 (una vez)", pago.folio)
        self.ok((comprometida or "").startswith("NOM-LIQUIDADA") and (otra or "").startswith("NOM-LIQUIDADA"),
                "Una dispersión de 25,000 liquida el pasivo una sola vez: M-0603, otro egreso igual con la misma clave, no entra", (otra or "")[:96])
        self.ok((c10 or "").startswith("C10") and "quedaría pagada de más por 25,000.00" in c10,
                "…y aunque se capture a mano, contabilizar() no deja pagar de más la nómina", "C10")
        self.ok("Liquidada" in plano(con.get(f"{SJ}/nomina/")), "«Nómina» muestra NOM-2027-06-Q1 «Liquidada», con su provisión y su única dispersión")

        # ───────────────────────────────────────────────────────────── 7 · Expediente de salida
        self.titulo("7 · Expediente de salida de un RFC (M18 · RQ-38)")
        r = fran.post("/despacho/respaldos/", {"rfc": SNO, "accion": "expediente"}, follow=True)
        archivos = [a for a in salida.archivos_de(self.sno) if a["clase"] == "expediente"]
        ruta = Path(settings.RESPALDOS_DIR) / archivos[0]["nombre"] if archivos else None
        v = salida.verificar_expediente(ruta) if ruta else dict(ok=False, errores=["no se generó"], conteos={}, firma="", archivos=0, rfc="")
        with self.con(self.sno, JUN):
            en_libro = (Poliza.objects.count(), DocumentoCartera.objects.count())
        self.ok(v["ok"] and v["firma"] == "valida" and v["rfc"] == SNO and (v["conteos"].get("polizas"), v["conteos"].get("documentos_cartera")) == en_libro
                and "armado y verificado" in plano(r),
                f"El socio arma el expediente de salida de {SNO}: {v['archivos']} archivos con manifiesto y huellas; verificado ({en_libro[0]} pólizas, "
                f"{en_libro[1]} documentos, {v['conteos'].get('originales')} originales)", "; ".join(v["errores"]))
        with zipfile.ZipFile(ruta) as z:
            nombres = set(z.namelist())
            ajeno = any(MIC.encode() in z.read(x) for x in nombres if x.endswith((".csv", ".txt", ".json")))
        self.ok({"LEEME.txt", "manifiesto.json", "firma.txt", "contabilidad/polizas.csv", "contabilidad/polizas_lineas.csv", "cartera/documentos.csv",
                 "fiscal/comprobantes.csv", "bitacora.csv", "permisos.csv", "originales/indice.csv"} <= nombres
                and any(x.startswith("respaldo/respaldo_") for x in nombres) and not ajeno,
                "Trae el libro en CSV, la cartera, los comprobantes, la bitácora, los permisos, los originales y su respaldo técnico; nada de otra empresa")
        alterado = ruta.with_name("alterado.zip")
        with zipfile.ZipFile(ruta) as z, zipfile.ZipFile(alterado, "w") as z2:
            for x in z.namelist():
                dato = z.read(x)
                z2.writestr(x, dato.replace(b"25000.00", b"52000.00", 1) if x == "contabilidad/polizas_lineas.csv" else dato)
        va = salida.verificar_expediente(alterado)
        alterado.unlink()
        self.ok(not va["ok"] and "La huella de contabilidad/polizas_lineas.csv no coincide con el manifiesto." in va["errores"],
                "Un expediente con un importe cambiado se detecta: su huella ya no es la del manifiesto")
        d = fran.get(f"/despacho/respaldos/{ruta.name}/descargar/")
        ok_descarga = d.status_code == 200
        d.close()
        self.ok(ok_descarga and con.get(f"/despacho/respaldos/{ruta.name}/descargar/").status_code == 403,
                "El socio lo descarga desde el panel (queda en la bitácora del despacho); el contador no")

        # ───────────────────────────────────────────────────────────── 8 · Barreras
        self.titulo("8 · Aislamiento por empresa, barreras de la base y bitácoras")
        with self.con(self.mic, DIC):
            ajenas = (ActaApertura.objects.count(), Comparacion.objects.count(), NominaExterna.objects.count(), paralelo.etapa()["clave"])
        self.ok(ajenas == (0, 0, 0, "sin_migracion") and self.foto(self.mic) == foto_cumbres
                and 'id="etapa_sin_migracion"' in con.get(f"{M}/paralelo/").content.decode() and aux.get(f"{M}/paralelo/").status_code == 404,
                "DEC-19 · Nada de esto existe en Cumbres, que no cambió en toda la demostración; el auxiliar de Norte no entra ahí (404)")
        fallas = [self.sql_dueno(self.sno, s) for s in (
            "UPDATE @.acta_apertura SET partidas = '[]'::jsonb WHERE estado = 'firmada'",
            "UPDATE @.comparacion SET clasificaciones = '{}'::jsonb WHERE estado = 'firmada'",
            "UPDATE @.acta_transicion SET oficial_desde = '2027-01'",
            f"UPDATE @.nomina_externa SET estado = 'retirada', motivo_retiro = 'por fuera' WHERE clave = '{NOM}'",
            "DELETE FROM @.comparacion")]
        self.ok(all(fallas), "La base no deja cambiar un acta firmada, las clasificaciones de un mes firmado, un acta de transición decidida, "
                             "retirar una nómina provisionada ni borrar comparaciones", (fallas[0] or "")[:80])
        with self.con(self.sno, JUN):
            vs = bit.verificar()
            eventos = {x: Bitacora.objects.filter(evento=x).count() for x in (
                "APERTURA_CARGADA", "APERTURA_FIRMADA", "PARALELO_COMPARADO", "DIFERENCIA_CLASIFICADA", "PARALELO_FIRMADO", "TRANSICION_PROPUESTA",
                "TRANSICION_APROBADA", "NOMINA_REGISTRADA")}
        with self.con(self.mic, DIC):
            vm = bit.verificar()
        del_despacho = {x: BitacoraDespacho.objects.filter(evento=x).count() for x in ("RESTAURACION_PROBADA", "EXPEDIENTE_SALIDA", "RESPALDO_DESCARGADO")}
        w("      " + " · ".join(f"{k} {n}" for k, n in {**eventos, **del_despacho}.items()))
        self.ok(vs["ok"] and vm["ok"] and bit.verificar(bit.TABLA_DESPACHO)["ok"] and eventos["PARALELO_FIRMADO"] == 6 and eventos["APERTURA_FIRMADA"] == 1
                and eventos["TRANSICION_APROBADA"] == 1 and del_despacho == {"RESTAURACION_PROBADA": 1, "EXPEDIENTE_SALIDA": 1, "RESPALDO_DESCARGADO": 1},
                f"Bitácoras íntegras: Servicios Norte ({vs['total']} registros), Cumbres ({vm['total']}) y la del despacho; seis firmas de mes, "
                "una de apertura y una transición")

    # ───────────────────────────────────────────────────────────────── servicios con su contexto
    def _firmar(self, acta, rol="contador"):
        with self.con(self.sno, DIC, rol, "contador" if rol == "contador" else "aux_norte"):
            return migracion.firmar(acta.id, acta.hash)

    def _cargar(self, balanza, partidas):
        with self.aux():
            return migracion.cargar("b.csv", balanza, "p.csv", partidas, date(2026, 11, 30))

    def _comparar(self, periodo, balanza, documentos):
        with self.aux(periodo):
            return paralelo.comparar(periodo, "b.csv", balanza, "d.csv", documentos)
