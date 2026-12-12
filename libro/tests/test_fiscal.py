"""F09 · Papeles fiscales (M14 · A10 · A51 · DEC-11 · DEC-24 · DEC-25 · DEC-35 · RQ-36 · RQ-37 · RQ-41 · V-43 · V-45).

Cifras de aceptación, al centavo y por el camino real (cada póliza con su decisión):
  · MX-01: IVA en documentos 3,310.34; cobrado 1,600.00; pendiente de cobro 1,710.34; pagado 416.00; pendiente de pago
    400.00; a cargo 1,184.00.
  · DIC-V4: 3,947.59 − 1,591.45 = 2,356.14.
  · V-43: ingresos de 48.5 millones → alerta al 95 %, papel de ISR con y sin factor y decisión documentada.
  · Falla F10 de GEN-VOL: el layout aplica 5,800.00 y el REP ampara 5,000.00 → 110.34 de IVA en disputa y papel preliminar.
  · RQ-41 · GEN-VOL: IVA de compras 343,999.94 sumado por documento (344,000.00 sobre el subtotal global).

Los valores de los parámetros son datos sintéticos de prueba con su fuente declarada como tal: ninguna tasa vive en el código.
"""
from datetime import date
from decimal import Decimal as D

from django.db import transaction
from django.db.utils import DatabaseError
from django.test import TestCase, override_settings

from despacho.contexto import contexto_empresa
from despacho.respaldo import TABLAS
from despacho.servicios import asignar
from libro import catalogo, cierre, fiscal, informe, preparacion
from libro.fiscal import ErrorFiscal
from libro.ingesta import registrar_cfdi
from libro.models import AcuseFiscal, Bitacora, EfectoExterno, PapelFiscal, ParametroFiscal, Poliza, ResolucionFiscal
from libro.sintetico import NOMBRES, OPERADORA_SASB, SERVICIOS_REGIO, concepto, gen_vol, p1, uuid_sintetico, xml_cfdi

from .base import BANCO, MIC, PER, SNO, VENTAS, Nucleo, ajustes, cliente, nucleo, sql_dueno
from .test_bancos import identifica, importa, mx01_bancos, mx01_completo, publica
from .test_bancos_dicv4 import dicv4
from .test_cartera import _ctx, entra, valida
from .test_cierre import libera
from .test_clasificacion import f02

ENE = "2027-01"
HOY = override_settings(FECHA_OPERATIVA="2027-01-08")
A, B = f"/e/{SNO}/{PER}", f"/e/{MIC}/{PER}"
FUENTE = "Dato sintético de prueba · no es una fuente oficial"
VALORES = {"perfil.regimen": "601", "iva.tasa_general": "16", "iva.ppd_sin_rep_acredita": "0", "iva.tarjeta_y_cheque": "1", "isr.tasa": "30",
           "isr.coeficiente_utilidad": "0.2", "isr.perdidas_pendientes": "0", "isr.fuente_ingresos": "1", "lisr.capx.umbral": "50000000",
           "lisr.capx.alerta_1": "80", "lisr.capx.alerta_2": "95", "lisr.capx.factor": "1.25"}


def propone(obj, clave, valor, anio=2026, empresa=None, rol="contador", **k):
    with _ctx(obj, rol, PER, empresa):
        return fiscal.proponer_parametro(clave, valor, k.pop("fuente", FUENTE), date(anio, 1, 5), k.pop("desde", date(anio, 1, 1)), **k)


def firma(obj, p, empresa=None, rol="fiscalista"):
    with _ctx(obj, rol, PER, empresa):
        return fiscal.firmar_parametro(p.id)


def firmar_todo(obj, anio=2026, empresa=None, **cambios):
    """El contador propone cada parámetro con su fuente y el fiscalista lo firma, uno por uno."""
    for clave, v in {**VALORES, **cambios}.items():
        if v is not None:
            firma(obj, propone(obj, clave, v, anio, empresa), empresa)


def claves(p, bloquean=None):
    return sorted(f["clave"] for f in p["faltantes"] if bloquean is None or f["bloquea"] == bloquean)


class Base(Nucleo):
    def fis(self, periodo=PER, empresa=None):
        return _ctx(self, "fiscalista", periodo, empresa)

    def papel(self, clase="iva", periodo=PER, empresa=None):
        with self.fis(periodo, empresa):
            return fiscal.papel(clase, periodo)

    def assertError(self, codigo, fn, *a, **k):
        with self.assertRaises(ErrorFiscal) as cm:
            fn(*a, **k)
        self.assertEqual(cm.exception.codigo, codigo, cm.exception.mensaje)
        return cm.exception

    def barrera(self, empresa, sql, params=None):
        with self.assertRaises(DatabaseError), transaction.atomic():
            sql_dueno(empresa, sql, params)


# ════════════════════════════════════════════════════════════════════════════ MX-01 · IVA 1,184.00
@ajustes
@HOY
class MX01Fiscal(Base, TestCase):
    @classmethod
    def setUpTestData(cls):
        mx01_bancos(cls)
        mx01_completo(cls)

    def test_mx01_iva_por_flujo_1184(self):
        p = self.papel()
        c = p["cifras"]
        self.assertEqual((c["trasladado_documentos"], c["cobrado"], c["no_cobrado"], c["pagado"], c["pendiente_de_pago"], c["a_cargo"]),
                         ("3310.34", "1600.00", "1710.34", "416.00", "400.00", "1184.00"))
        self.assertEqual(sorted((f["folio"], f["lado"], f["origen"], f["documento"], f["importe"], f["iva"]) for f in p["filas"]),
                         [("E-01", "acreditable", "Pago", "G-001", "2900.00", "400.00"), ("E-02", "acreditable", "Comisión bancaria", "", None, "16.00"),
                          ("I-01", "trasladado", "Cobro", "V-002", "11600.00", "1600.00")])
        self.assertEqual([(x["papel"], x["libros"], x["cuadra"]) for x in p["puente"]],
                         [("1600.00", "1600.00", True), ("416.00", "416.00", True), ("1710.34", "1710.34", True), ("400.00", "400.00", True)],
                         "puente a libros: 208, 118, 209 y 119")
        v = p["control"]["ventas"]
        self.assertEqual((v["n"], v["subtotal"], v["iva"], v["total"], v["sin_poliza"]), (2, "20689.66", "3310.34", "24000.00", 0))
        self.assertEqual((p["control"]["compras"]["n"], p["control"]["compras"]["iva"]), (1, "800.00"))
        # RQ-36 · sin regla publicada y firmada para el ejercicio, el papel es «preliminar» y lo dice en su lista de faltantes.
        self.assertEqual((p["marca"], claves(p, True)), ("preliminar", ["parametro|iva.ppd_sin_rep_acredita", "parametro|iva.tasa_general", "perfil"]))
        firmar_todo(self)
        p = self.papel()
        c = p["cifras"]
        self.assertEqual((p["marca"], claves(p, True), claves(p, False)), ("listo", [], ["dec11", "sin_comprobante", "sin_rep|V-002"]))
        self.assertEqual(c["a_cargo"], "1184.00")
        # Decisión 3 (DEC-11): G-001 se pagó a plazo y su REP no ha llegado; con la política firmada «se difiere», el papel lo separa.
        self.assertEqual((c["sin_rep"], c["diferido"], c["acreditable"], c["a_cargo_con_diferido"]), ("400.00", "400.00", "16.00", "1584.00"))
        por = {f["clave"]: f for f in p["faltantes"]}
        self.assertEqual((por["sin_rep|V-002"]["importe"], por["sin_comprobante"]["importe"]), ("1600.00", "16.00"))
        self.assertEqual({x["clave"]: (x["valor"], x["fuente"], x["firmado_por"]) for x in p["parametros"]},
                         {"perfil.regimen": ("601", FUENTE, "fiscal"), "iva.tasa_general": ("16", FUENTE, "fiscal"),
                          "iva.ppd_sin_rep_acredita": ("0", FUENTE, "fiscal")})
        self.assertEqual(self.papel()["hash"], p["hash"], "con las mismas entradas, la misma huella")

    def test_rq36_parametros_con_fuente_vigencia_y_firma(self):
        with self.fis():
            self.assertEqual({x["estado"] for x in fiscal.parametros(date(2026, 12, 31))}, {"falta"})
            self.assertIn("no tiene la firma del fiscalista", fiscal.perfil_preliminar(date(2026, 12, 31)))
        with _ctx(self, "auxiliar"):
            self.assertError("FIS-PERMISO", fiscal.proponer_parametro, "iva.tasa_general", "16", FUENTE, date(2026, 1, 5), date(2026, 1, 1))
        with _ctx(self, "contador"):
            for malo in (dict(clave="iva.tasa_inventada"), dict(valor="dieciséis"), dict(valor="-1"), dict(fuente="x"),
                         dict(hasta=date(2027, 6, 30)), dict(desde=None)):
                k = dict(dict(clave="iva.tasa_general", valor="16", fuente=FUENTE, desde=date(2026, 1, 1), hasta=None), **malo)
                self.assertError("FIS-PAR", fiscal.proponer_parametro, k["clave"], k["valor"], k["fuente"], date(2026, 1, 5), k["desde"], k["hasta"])
        self.assertEqual(self.cuenta_parametros(), 0, "un rechazo no deja nada")
        tasa = propone(self, "iva.tasa_general", "16")
        self.assertEqual((tasa.vigente_desde, tasa.vigente_hasta, tasa.propuesto_por, tasa.firmado_por, tasa.unidad),
                         (date(2026, 1, 1), date(2026, 12, 31), "contador", None, "porciento"))
        p = self.papel()
        self.assertIn("no tiene la firma del fiscalista", next(f["texto"] for f in p["faltantes"] if f["clave"] == "parametro|iva.tasa_general"))
        with _ctx(self, "contador"):
            self.assertError("FIS-PERMISO", fiscal.firmar_parametro, tasa.id)                 # el contador propone; no firma
            self.assertError("FIS-PAR", fiscal.proponer_parametro, "iva.tasa_general", "17", FUENTE, date(2026, 1, 5), date(2026, 1, 1))
        firmada = firma(self, tasa)
        self.assertEqual((firmada.firmado_por, firma(self, tasa).firmado_en), ("fiscal", firmada.firmado_en), "firmar dos veces no cambia nada")
        with _ctx(self, "contador"):
            # F9 (auditoría 4) · Un valor firmado sí se sustituye dentro del ejercicio, pero el que lo releva empieza después y
            # llega al menos hasta donde llegaba: no desde la misma fecha ni dejando días sin valor.
            self.assertError("FIS-PAR", fiscal.proponer_parametro, "iva.tasa_general", "17", FUENTE, date(2026, 6, 1), date(2026, 1, 1))
            self.assertError("FIS-PAR", fiscal.proponer_parametro, "iva.tasa_general", "17", FUENTE, date(2026, 6, 1), date(2026, 7, 1), date(2026, 9, 30))
        firmar_todo(self, **{"iva.tasa_general": None})
        self.assertEqual(self.papel()["marca"], "listo")
        # El perfil 2027 nace «preliminar»: nada de lo firmado para 2026 vale en enero de 2027.
        enero = self.papel(periodo=ENE)
        self.assertEqual((enero["marca"], "perfil" in claves(enero, True), "parametro|iva.tasa_general" in claves(enero, True)), ("preliminar", True, True))
        self.assertIn("2027", next(f["texto"] for f in enero["faltantes"] if f["clave"] == "perfil"))
        with self.fis(ENE):
            self.assertEqual(fiscal.valor("iva.tasa_general", date(2027, 1, 31)), None)
            self.assertEqual(fiscal.valor("iva.tasa_general", date(2026, 12, 31)), D("16"))
        with _ctx(self, "contador"):
            eventos = list(Bitacora.objects.filter(evento__startswith="PARAMETRO_FISCAL").values_list("evento", flat=True))
            self.assertEqual((eventos.count("PARAMETRO_FISCAL_PROPUESTO"), eventos.count("PARAMETRO_FISCAL_FIRMADO")), (12, 12))
        # La base misma lo sostiene: lo firmado no se edita, no se le retira la firma y no se borra.
        self.barrera(self.a, "UPDATE @.parametro_fiscal SET valor = 17 WHERE clave = 'iva.tasa_general'")
        self.barrera(self.a, "UPDATE @.parametro_fiscal SET firmado_por = NULL, firmado_en = NULL WHERE clave = 'iva.tasa_general'")
        self.barrera(self.a, "UPDATE @.parametro_fiscal SET vigente_hasta = '2027-12-31' WHERE clave = 'iva.tasa_general'")
        self.barrera(self.a, "DELETE FROM @.parametro_fiscal")
        self.barrera(self.a, "TRUNCATE @.parametro_fiscal CASCADE")
        with contexto_empresa(self.b, self.contador, "contador", PER):
            self.assertEqual(ParametroFiscal.objects.count(), 0, "DEC-19: los parámetros de un RFC no existen en otro")

    def cuenta_parametros(self):
        with _ctx(self, "contador"):
            return ParametroFiscal.objects.count()

    def cobro_de_v001(self):
        """Segundo corte: Operadora SASB paga 5,800.00 y el layout los aplica a V-001."""
        importa(self, movs=[("MB-21", "2026-12-10", "SPEI RECIBIDO OPERADORA SASB OSA190312AB1", "0", "5800.00")], saldo_ini="37584.00",
                nombre="bbva_2026-12-14.csv", fecha_ini="2026-12-08", fecha_fin="2026-12-14")
        return publica(self, identifica(self, "MB-21", "cobro", [("V-001", "5800.00")], origen="cliente").propuesta)

    def rep(self, folio, pagado, anterior):
        xml = xml_cfdi(uuid=uuid_sintetico(f"F09/P-{folio}"), emisor=(SNO, NOMBRES[SNO]), receptor=OPERADORA_SASB, fecha="2026-12-11T12:00:00",
                       serie="P", folio=folio, tipo="P", pagos=[dict(fecha="2026-12-10T11:00:00", monto=pagado, forma="03", documentos=[dict(
                           uuid=p1()["uuid"]["V-001"], serie="V", folio="001", parcialidad=1, saldo_anterior=anterior, pagado=pagado,
                           saldo_insoluto=f"{D(anterior) - D(pagado):.2f}")])])
        with _ctx(self):
            self.assertIsNone(registrar_cfdi(f"P-{folio}.xml", xml).propuesta, "un REP no genera póliza")

    def test_f10_rep_en_conflicto_110_34_en_disputa_y_papel_preliminar(self):
        """A10 · El layout gobierna cartera y banco; el REP, el efecto fiscal. Layout 5,800.00 y REP 5,000.00 en el mismo documento."""
        firmar_todo(self)
        self.cobro_de_v001()
        self.rep("090", "5000.00", "12000.00")
        p = self.papel()
        c = p["cifras"]
        self.assertEqual((c["cobrado"], c["en_disputa"], p["marca"], claves(p, True)), ("2400.00", "110.34", "preliminar", ["rep|V-001"]))
        f = next(x for x in p["faltantes"] if x["clave"] == "rep|V-001")
        self.assertEqual((f["importe"], [o[0] for o in f["opciones"]]), ("110.34", ["falta_rep", "sobra_aplicacion"]))
        self.assertIn("el layout aplica 5,800.00 y el REP ampara 5,000.00", f["texto"])
        self.assertEqual(next(x["rep"] for x in p["filas"] if x["documento"] == "V-001"), "REP en conflicto")
        self.assertTrue(all(x["cuadra"] for x in p["puente"]), "cartera y banco siguen correctos: se publicó la aplicación del layout")
        with _ctx(self, "contador"):
            L = cierre.lista(PER)
            control = next(x for x in L.controles if x.clave == "fiscal|rep_conflicto")
            self.assertEqual((control.categoria, "110.34" in control.resultado), ("fiscal", True))       # no detiene el cierre contable (§10.6)
            self.assertError("FIS-PERMISO", fiscal.resolver, "iva", PER, "rep|V-001", "falta_rep", "Lo confirmó el cliente")
        with self.fis():
            self.assertError("FIS-PRELIMINAR", fiscal.revisar, "iva", PER, p["hash"])
            self.assertError("FIS-FALTANTE", fiscal.resolver, "iva", PER, "rep|V-001", "ignorar", "Lo confirmó el cliente")
            self.assertError("FIS-FALTANTE", fiscal.resolver, "iva", PER, "sin_comprobante", "falta_rep", "Lo confirmó el cliente")
            self.assertError("FIS-MOTIVO", fiscal.resolver, "iva", PER, "rep|V-001", "falta_rep", "ok")
            r = fiscal.resolver("iva", PER, "rep|V-001", "falta_rep", "El cliente confirma que falta un REP por 800.00; lo emite el 12/01")
            self.assertEqual((r.por, r.rol, ResolucionFiscal.objects.count()), ("fiscal", "fiscalista", 1))
            p = fiscal.papel("iva", PER)
            f = next(x for x in p["faltantes"] if x["clave"] == "rep|V-001")
            self.assertEqual((p["marca"], p["cifras"]["en_disputa"], f["bloquea"], f["resolucion"]["decision"], f["resolucion"]["por"]),
                             ("listo", "0.00", False, "falta_rep", "fiscal"))
            v1 = fiscal.revisar("iva", PER, p["hash"], nota="Conflicto documentado con el cliente")
            self.assertEqual((v1.version, v1.estado, fiscal.integro(v1)), (1, "revisado", True))
        with _ctx(self, "contador"):
            self.assertFalse(any(x.clave == "fiscal|rep_conflicto" for x in cierre.lista(PER).controles))
        # Llega el REP que faltaba: el conflicto desaparece, el papel de hoy ya no es el revisado y se revisa una versión nueva.
        self.rep("091", "800.00", "7000.00")
        with self.fis():
            e = fiscal.estado("iva", PER)
            self.assertEqual((e["marca"], e["al_dia"], claves(e["papel"], True), "rep|V-001" in claves(e["papel"])),
                             ("Revisado v1 · el libro cambió", False, [], False))
            self.assertError("FIS-MOTIVO", fiscal.revisar, "iva", PER, e["papel"]["hash"])
            v2 = fiscal.revisar("iva", PER, e["papel"]["hash"], motivo="Llegó el REP P-091 por 800.00")
            self.assertEqual((v2.version, v2.motivo, PapelFiscal.objects.get(pk=v1.pk).estado, fiscal.vigente("iva", PER).id),
                             (2, "Llegó el REP P-091 por 800.00", "sustituido", v2.id))
            self.assertTrue(fiscal.integro(PapelFiscal.objects.get(pk=v1.pk)), "la versión sustituida se conserva íntegra")

    def test_retenciones_practicadas_y_sufridas_sin_compensar(self):
        firmar_todo(self)
        p = self.papel("retenciones")
        self.assertEqual((p["marca"], p["cifras"]["practicadas_del_mes"], p["cifras"]["sufridas_del_mes"], p["filas"]), ("listo", "0.00", "0.00", []))
        yo = (SNO, NOMBRES[SNO])
        with _ctx(self, "contador"):
            catalogo.crear_cuenta(codigo="113-02-000", nombre="ISR retenido por clientes")
            preparacion.definir_funcion("venta.isr_retenido", "113-02-000", "Decisión del contador del 05/12/2026")
        docs = {"H-010": ("H-010.xml", xml_cfdi(uuid=uuid_sintetico("F09/H-010"), emisor=SERVICIOS_REGIO, receptor=yo, fecha="2026-12-09T10:00:00",
                                                 serie="H", folio="010", conceptos=[concepto("Honorarios de mantenimiento", "10000.00", clave="72102900",
                                                                                             ret_isr="1000.00", ret_iva="1066.67")])),
                "V-050": ("V-050.xml", xml_cfdi(uuid=uuid_sintetico("F09/V-050"), emisor=yo, receptor=OPERADORA_SASB, fecha="2026-12-10T10:00:00",
                                                 serie="V", folio="050", conceptos=[concepto("Servicio profesional", "5000.00", ret_isr="500.00")]))}
        for ref in docs:
            entra(self, ref, docs=docs)
            valida(self, ref)
        p = self.papel("retenciones")
        c = p["cifras"]
        self.assertEqual((c["practicadas_del_mes"], c["enterado"], c["por_enterar"], c["sufridas_del_mes"], c["por_acreditar"]),
                         ("2066.67", "0.00", "2066.67", "500.00", "500.00"), "por enterar y por acreditar se muestran aparte: no se compensan")
        self.assertEqual({k: (v["cuenta"], v["del_mes"], v["final"]) for k, v in c["cuentas"].items()},
                         {"practicadas_isr": ("216-04-000", "1000.00", "1000.00"), "practicadas_iva": ("216-10-000", "1066.67", "1066.67"),
                          "sufridas_isr": ("113-02-000", "500.00", "500.00")})
        self.assertEqual(sorted((f["grupo"], f["impuesto"], f["documento"], f["importe"], f["en_cfdi"]) for f in p["filas"]),
                         [("practicadas", "ISR", "H-010", "1000.00", "1000.00"), ("practicadas", "IVA", "H-010", "1066.67", "1066.67"),
                          ("sufridas", "ISR", "V-050", "500.00", "500.00")])
        self.assertTrue(all(x["cuadra"] for x in p["puente"]) and len(p["puente"]) == 3)
        (constancia,) = [f for f in p["faltantes"] if f["clave"].startswith("constancia|")]
        self.assertEqual((constancia["bloquea"], constancia["importe"], p["marca"]), (False, "500.00", "listo"))
        with _ctx(self, "contador"):
            control = next(x for x in cierre.lista(PER).controles if x.clave == "fiscal|constancias")
            self.assertEqual((control.categoria, "500.00" in control.resultado), ("fiscal", True))
        with self.fis():
            fiscal.resolver("retenciones", PER, constancia["clave"], "recibida", "Constancia recibida por correo el 07/01/2027")
            self.assertEqual(next(f for f in fiscal.papel("retenciones", PER)["faltantes"] if f["clave"] == constancia["clave"])["resolucion"]["decision"],
                             "recibida")
        with _ctx(self, "contador"):
            self.assertFalse(any(x.clave == "fiscal|constancias" for x in cierre.lista(PER).controles))
        # Enero: lo retenido en diciembre sigue por enterar y el papel lo dice.
        enero = self.papel("retenciones", ENE)
        self.assertEqual(sorted(f["clave"] for f in enero["faltantes"] if f["clave"].startswith("entero|")), ["entero|216-04-000", "entero|216-10-000"])
        self.assertEqual(enero["cifras"]["por_enterar"], "2066.67")

    def test_devolver_abre_un_hallazgo_que_el_informe_determinista_no_ve(self):
        with _ctx(self, "contador"):
            _, antes = informe.calcular()
            self.assertError("FIS-PERMISO", fiscal.devolver, "iva", PER, "Falta el REP de V-002")
        with self.fis():
            self.assertError("FIS-MOTIVO", fiscal.devolver, "iva", PER, "no")
            self.assertError("FIS-CLASE", fiscal.devolver, "diot", PER, "Falta el REP de V-002")
            h = fiscal.devolver("iva", PER, "Falta el REP de V-002 antes de revisar")
            self.assertEqual(fiscal.devolver("iva", PER, "Falta el REP de V-002 antes de revisar").id, h.id, "repetir no duplica")
            self.assertEqual((h.tipo, h.estado, h.creado_por, h.detalle["evidencia"], h.clave.startswith("FIS|iva|2026-12|")),
                             ("FIS", "abierto", "fiscal", "Falta el REP de V-002 antes de revisar", True))
            self.assertEqual(Bitacora.objects.filter(evento="PAPEL_FISCAL_DEVUELTO").count(), 1)
        with _ctx(self, "contador"):
            self.assertEqual(informe.calcular()[1], antes, "RQ-39: el informe determinista es el mismo")
        r = cliente(self.contador).get(f"{A}/hallazgos/")
        self.assertContains(r, "papel fiscal devuelto por el fiscalista fiscal")
        self.assertContains(r, "Falta el REP de V-002 antes de revisar")

    def test_pantallas_del_fiscalista_y_del_contador(self):
        con, fis, aux = cliente(self.contador), cliente(self.fiscal), cliente(self.aux_a)
        r = con.get(f"{A}/fiscal/")
        self.assertEqual(r.status_code, 200)
        t = " ".join(r.content.decode().split())
        for esperado in ("Nada se presenta desde la aplicación", 'id="estado_iva">Preliminar', "1,184.00", "Perfil fiscal preliminar", "Sin vigilar",
                         'id="sin_acuses"', "Proponer un valor con su fuente"):
            self.assertIn(esperado, t)
        self.assertNotIn('value="firmar"', t, "el contador no firma parámetros")
        self.assertIn(f'href="{A}/fiscal/"', con.get(f"{A}/").content.decode(), "el menú lleva a «Fiscal»")
        self.assertEqual(cliente(self.aux_b).get(f"{A}/fiscal/").status_code, 404, "DEC-19: quien no tiene la empresa no la ve")
        self.assertEqual(con.get(f"{A}/fiscal/diot/").status_code, 404)
        # El auxiliar consulta; proponer se le niega y no queda nada.
        r = aux.post(f"{A}/fiscal/accion/", dict(accion="proponer", clave="iva.tasa_general", valor="16", fuente=FUENTE, consultado_el="2026-01-05",
                                                 desde="2026-01-01"), follow=True)
        self.assertContains(r, "FIS-PERMISO")
        self.assertEqual(self.cuenta_parametros(), 0)
        for clave, v in VALORES.items():
            r = con.post(f"{A}/fiscal/accion/", dict(accion="proponer", clave=clave, valor=v, fuente=FUENTE, consultado_el="2026-01-05", desde="2026-01-01"),
                         follow=True)
            self.assertContains(r, "No cuenta para ningún papel hasta que lo firme el fiscalista")
        self.assertIn('id="estado_iva">Preliminar', con.get(f"{A}/fiscal/").content.decode(), "propuesto sin firma sigue preliminar")
        with _ctx(self, "contador"):
            ids = list(ParametroFiscal.objects.values_list("id", flat=True))
        self.assertContains(con.post(f"{A}/fiscal/accion/", dict(accion="firmar", parametro=ids[0]), follow=True), "FIS-PERMISO")
        for i in ids:
            self.assertContains(fis.post(f"{A}/fiscal/accion/", dict(accion="firmar", parametro=i), follow=True), "firmado por fiscal")
        r = fis.get(f"{A}/fiscal/iva/")
        t = " ".join(r.content.decode().split())
        for esperado in ('id="iva_cobrado">1,600.00', 'id="iva_pagado">416.00', 'id="iva_a_cargo">1,184.00', 'id="iva_no_cobrado">1,710.34',
                         'id="iva_pendiente">400.00', 'id="t_trasladado_total">1,600.00', 'id="t_acreditable_total">416.00', "✓ cuadra", "3,310.34",
                         "Marcar revisado", "Devolver al contador"):
            self.assertIn(esperado, t)
        self.assertNotIn('id="preliminar"', t)
        huella = self.papel()["hash"]
        self.assertContains(con.post(f"{A}/fiscal/accion/", dict(accion="revisar", clase="iva", huella_vista=huella), follow=True), "FIS-PERMISO")
        self.assertContains(fis.post(f"{A}/fiscal/accion/", dict(accion="revisar", clase="iva", huella_vista="0" * 64), follow=True), "FIS-HUELLA")
        r = fis.post(f"{A}/fiscal/accion/", dict(accion="revisar", clase="iva", huella_vista=huella, nota="Revisado con el cliente"), follow=True)
        self.assertContains(r, "versión 1 congelada con su huella")
        t = " ".join(r.content.decode().split())
        self.assertIn('id="estado_papel">Revisado', t)
        self.assertIn('id="acuse_espera_cierre"', t, "sin cierre liberado no se registra el acuse")
        r = con.post(f"{A}/fiscal/accion/", dict(accion="acuse", clase="iva", numero_operacion="2701-000111", fecha="2027-01-17", presento="Lic. Robles",
                                                 importe="1184.00"), follow=True)
        self.assertContains(r, "no tiene un cierre liberado")
        r = fis.get(f"{A}/fiscal/iva/?v=1")
        self.assertContains(r, "Estás viendo la versión 1 tal como la revisó fiscal")
        self.assertContains(r, 'id="integro"')
        self.assertEqual(fis.get(f"{A}/fiscal/iva/?v=9").status_code, 404)
        for clase in ("retenciones", "isr"):
            self.assertEqual(fis.get(f"{A}/fiscal/{clase}/").status_code, 200)
        self.assertContains(fis.get(f"{A}/fiscal/isr/"), "Coeficiente de utilidad")


# ════════════════════════════════════════════════════════════════════════════ DIC-V4 · 3,947.59 − 1,591.45 = 2,356.14
@ajustes
@HOY
class DicV4Fiscal(Base, TestCase):
    @classmethod
    def setUpTestData(cls):
        dicv4(cls)
        asignar(cls.fiscal, cls.b, "fiscalista", cls.socio, desde=date(2025, 1, 1))

    def test_dicv4_iva_2356_14(self):
        p = self.papel(empresa=self.b)
        c = p["cifras"]
        self.assertEqual((c["cobrado"], c["pagado"], c["a_cargo"]), ("3947.59", "1591.45", "2356.14"))
        suma = lambda lado: sum((D(f["iva"]) for f in p["filas"] if f["lado"] == lado), D("0.00"))
        self.assertEqual((suma("trasladado"), suma("acreditable")), (D("3947.59"), D("1591.45")), "los totales son la suma de sus renglones")
        self.assertEqual(sorted((f["folio"], f["iva"]) for f in p["filas"] if f["lado"] == "acreditable"),
                         [("D-13", "160.00"), ("D-14", "80.00"), ("D-16", "48.00"), ("E-01", "160.00"), ("E-02", "480.00"), ("E-02", "623.45"), ("E-07", "40.00")])
        self.assertTrue(all(x["cuadra"] for x in p["puente"]) and len(p["puente"]) == 4)
        self.assertEqual((c["no_cobrado"], c["pendiente_de_pago"], c["tarjeta"], c["cheques_en_transito"], c["sin_rep"]),
                         ("2372.41", "1296.55", "240.00", "640.00", "1103.45"))
        self.assertEqual(claves(p, True), ["parametro|iva.ppd_sin_rep_acredita", "parametro|iva.tarjeta_y_cheque", "parametro|iva.tasa_general", "perfil"])
        # Decisión 4 (DEC-24 y DEC-25): mientras el fiscalista no la firme, el papel lo dice con las cifras del caso.
        d4 = next(f["texto"] for f in p["faltantes"] if f["clave"] == "parametro|iva.tarjeta_y_cheque")
        self.assertIn("240.00 de IVA de tarjeta", d4)
        self.assertIn("640.00 de IVA de cheques en tránsito", d4)
        firmar_todo(self, empresa=self.b)
        p = self.papel(empresa=self.b)
        self.assertEqual((p["marca"], p["cifras"]["a_cargo"], p["cifras"]["diferido"], p["cifras"]["a_cargo_con_diferido"]),
                         ("listo", "2356.14", "1103.45", "3459.59"))
        self.assertEqual(claves(p, False), ["dec11", "sin_comprobante", "sin_rep|A-102", "sin_rep|A-103"])
        # La lista de cierre de diciembre V4 sigue siendo la aceptada en F07: dos pendientes fiscales.
        with _ctx(self, "contador", PER, self.b):
            self.assertEqual({x.clave for x in cierre.lista(PER).fiscales}, {"rep"}, "con el régimen firmado ya no hay perfil preliminar")
        r = self.papel("retenciones", empresa=self.b)
        self.assertEqual((r["cifras"]["enterado"], r["cifras"]["por_enterar"], [(f["movimiento"], f["importe"]) for f in r["filas"]]),
                         ("3100.00", "0.00", [("entero", "1500.00"), ("entero", "1600.00")]))

    def test_lista_de_cierre_de_f07_intacta_sin_parametros(self):
        with _ctx(self, "contador", PER, self.b):
            L = cierre.lista(PER)
            self.assertEqual(({x.clave for x in L.fiscales}, L.fiscal), ({"rep", "perfil"}, "preliminar"))

    def test_revisado_no_es_presentado_el_acuse_lo_registra_una_persona(self):
        firmar_todo(self, empresa=self.b)
        b = self.b
        with self.fis(empresa=b):
            p = fiscal.papel("iva", PER)
            self.assertError("FIS-ACUSE", fiscal.registrar_acuse, "iva", PER, "2701-000123", date(2027, 1, 17), "Lic. Robles", "2356.14")
            self.assertError("FIS-HUELLA", fiscal.revisar, "iva", PER, "f" * 64)
        with _ctx(self, "contador", PER, b):
            self.assertError("FIS-PERMISO", fiscal.revisar, "iva", PER, p["hash"])
            self.assertEqual(Bitacora.objects.filter(evento="PERMISO_DENEGADO", detalle__permiso="revisar_papel").count(), 1)
        with self.fis(empresa=b):
            v1 = fiscal.revisar("iva", PER, p["hash"], nota="Cotejado contra el auxiliar de 208 y 118")
            self.assertEqual(fiscal.revisar("iva", PER, p["hash"]).id, v1.id, "revisar otra vez lo mismo no crea otra versión")
            self.assertEqual((PapelFiscal.objects.count(), v1.estado, v1.revisado_por, v1.revisado_rol, v1.cifras["a_cargo"], v1.hash),
                             (1, "revisado", "fiscal", "fiscalista", "2356.14", p["hash"]))
            e = fiscal.estado("iva", PER)
            self.assertEqual((e["marca"], e["al_dia"]), ("Revisado", True))
            x = self.assertError("FIS-ACUSE", fiscal.registrar_acuse, "iva", PER, "2701-000123", date(2027, 1, 17), "Lic. Robles", "2356.14")
            self.assertIn("no tiene un cierre liberado", x.mensaje)
        libera(self)
        with _ctx(self, "auxiliar", PER, b):
            self.assertError("FIS-PERMISO", fiscal.registrar_acuse, "iva", PER, "2701-000123", date(2027, 1, 17), "Lic. Robles", "2356.14")
        with _ctx(self, "contador", PER, b):
            for malo in (("", date(2027, 1, 17), "Lic. Robles", "2356.14"), ("2701-000123", None, "Lic. Robles", "2356.14"),
                         ("2701-000123", date(2027, 1, 17), "", "2356.14"), ("2701-000123", date(2027, 1, 17), "Lic. Robles", "mucho"),
                         ("2701-000123", date(2027, 1, 17), "Lic. Robles", "-1")):
                self.assertError("FIS-ACUSE", fiscal.registrar_acuse, "iva", PER, *malo)
            a = fiscal.registrar_acuse("iva", PER, "2701-000123", date(2027, 1, 17), "Lic. Robles", "2,356.14")
            self.assertEqual(fiscal.registrar_acuse("iva", PER, "2701-000123", date(2027, 1, 17), "Lic. Robles", "2356.14").id, a.id, "repetir no duplica")
            self.assertError("FIS-ACUSE", fiscal.registrar_acuse, "iva", PER, "2701-000999", date(2027, 1, 18), "Lic. Robles", "2356.14")
            self.assertEqual((a.importe, a.registrado_por, AcuseFiscal.objects.count(), PapelFiscal.objects.get(pk=v1.pk).estado),
                             (D("2356.14"), "contador", 1, "presentado"))
            self.assertEqual(fiscal.estado("iva", PER)["marca"], "Presentado")
            # DEC-40 · lo presentado es un efecto externo: reabrir diciembre pedirá la firma del socio.
            ef = EfectoExterno.objects.get()
            self.assertEqual((ef.clase, ef.periodo, "2701-000123" in ef.referencia), ("declaracion_presentada", PER, True))
            self.assertEqual(Bitacora.objects.get(evento="ACUSE_FISCAL").detalle["hash_papel"], v1.hash)
            self.assertEqual(Poliza.objects.filter(tipo="egreso", concepto__icontains="2701-000123").count(), 0, "registrar el acuse no paga ni contabiliza")
        with _ctx(self, "auxiliar", PER, b):
            r = cierre.solicitar_reapertura(PER, "Llegó un documento tardío", "CFDI F-9001", "Resultado −2,000.00")
            self.assertEqual((r.requiere_socio, [x["clase"] for x in r.efectos]), (True, ["declaracion_presentada"]))
        # Barreras de la base: lo revisado no se edita ni se borra; «presentado» exige acuse; el acuse no se toca.
        self.barrera(b, "UPDATE @.papel_fiscal SET cifras = '{}'::jsonb")
        self.barrera(b, "UPDATE @.papel_fiscal SET estado = 'revisado'")
        self.barrera(b, "DELETE FROM @.papel_fiscal")
        self.barrera(b, "UPDATE @.acuse_fiscal SET importe = 0")
        self.barrera(b, "DELETE FROM @.acuse_fiscal")
        self.barrera(b, "INSERT INTO @.papel_fiscal (periodo, clase, version, estado, contenido, cifras, hash, revisado_por, revisado_rol) "
                        "VALUES ('2026-12', 'isr', 1, 'presentado', '{}', '{}', %s, 'x', 'fiscalista')", ["a" * 64])
        self.barrera(b, "INSERT INTO @.papel_fiscal (periodo, clase, version, contenido, cifras, hash, revisado_por, revisado_rol) "
                        "VALUES ('2026-12', 'isr', 1, '{}', '{}', %s, 'x', 'contador')", ["a" * 64])
        sql_dueno(b, "INSERT INTO @.papel_fiscal (periodo, clase, version, contenido, cifras, hash, revisado_por, revisado_rol) "
                     "VALUES ('2026-12', 'isr', 1, '{}', '{}', %s, 'x', 'fiscalista')", ["a" * 64])
        self.barrera(b, "UPDATE @.papel_fiscal SET estado = 'presentado' WHERE clase = 'isr'")
        self.barrera(b, "INSERT INTO @.papel_fiscal (periodo, clase, version, contenido, cifras, hash, revisado_por, revisado_rol, motivo) "
                        "VALUES ('2026-12', 'isr', 2, '{}', '{}', %s, 'x', 'fiscalista', 'otra vigente')", ["b" * 64])
        self.barrera(b, "UPDATE @.resolucion_fiscal SET motivo = 'otro motivo'; DELETE FROM @.resolucion_fiscal; TRUNCATE @.acuse_fiscal CASCADE")
        self.assertTrue({"parametro_fiscal", "papel_fiscal", "acuse_fiscal", "resolucion_fiscal"} <= set(TABLAS), "el respaldo del RFC los lleva")

    def test_pantalla_del_acuse_y_vista_madre(self):
        firmar_todo(self, empresa=self.b)
        fis, con = cliente(self.fiscal), cliente(self.contador)
        huella = self.papel(empresa=self.b)["hash"]
        fis.post(f"{B}/fiscal/accion/", dict(accion="revisar", clase="iva", huella_vista=huella))
        libera(self)
        r = con.get(f"{B}/fiscal/iva/")
        self.assertContains(r, 'id="form_acuse"')
        r = con.post(f"{B}/fiscal/accion/", dict(accion="acuse", clase="iva", numero_operacion="2701-000123", fecha="2027-01-17", presento="Lic. Robles",
                                                 importe="2356.14"), follow=True)
        self.assertContains(r, "La aplicación no presentó nada")
        t = " ".join(r.content.decode().split())
        self.assertIn('id="estado_papel">Presentado', t)
        self.assertIn('id="acuse"', t)
        r = con.get(f"{B}/fiscal/")
        self.assertContains(r, "2701-000123")
        self.assertContains(r, 'id="estado_iva">Presentado')
        self.assertContains(con.get(f"{B}/cierre/"), "2701-000123")


# ════════════════════════════════════════════════════════════════════════════ V-43 · Umbral de $50 millones
@ajustes
@HOY
class Umbral(Base, TestCase):
    @classmethod
    def setUpTestData(cls):
        nucleo(cls)

    def vende(self, importe):
        with _ctx(self):
            self.val(self.simple(importe, cargo=BANCO, abono=VENTAS, tipo="ingreso", concepto=f"Ventas del mes por {importe}"))

    def nivel(self, periodo=PER):
        with self.fis(periodo):
            u = fiscal.umbral(periodo)
            return u["nivel"], u["avance"], u["doce"]

    def test_v43_48_5_millones_alerta_al_95_con_y_sin_factor(self):
        self.vende("36000000.00")
        self.assertEqual(self.nivel(), ("sin_parametro", None, "36000000.00"), "sin umbral firmado no hay vigilancia, y se dice")
        p = self.papel("isr")
        self.assertTrue({"parametro|lisr.capx.umbral", "parametro|isr.tasa", "perfil"} <= set(claves(p, True)))
        self.assertEqual((p["cifras"]["a_pagar"], p["cifras"]["calculos"]), (None, []), "sin tasa firmada no hay cifra: «sin dato» ≠ cero")
        firmar_todo(self, **{"lisr.capx.factor": None, "isr.fuente_ingresos": None, "isr.perdidas_pendientes": None})
        self.assertEqual(self.nivel(), ("sin_alerta", "72.0", "36000000.00"))                          # empresa A de §10.2
        p = self.papel("isr")
        self.assertEqual((p["marca"], p["cifras"]["a_pagar"], claves(p, False)), ("listo", "2160000.00", ["fuente_ingresos", "perdidas"]))
        self.vende("5500000.00")
        self.assertEqual(self.nivel(), ("alerta_1", "83.0", "41500000.00"))                            # empresa B: alerta al 80 %
        p = self.papel("isr")
        capx = next(f for f in p["faltantes"] if f["clave"] == "capx")
        self.assertEqual((p["marca"], capx["bloquea"], "Alerta al 80 %" in capx["texto"]), ("listo", False, True))
        self.vende("7000000.00")
        self.assertEqual(self.nivel(), ("alerta_2", "97.0", "48500000.00"))                            # empresa C: alerta al 95 %
        p = self.papel("isr")
        c = p["cifras"]
        self.assertEqual((p["marca"], claves(p, True)), ("preliminar", ["capx"]), "la decisión se documenta antes de revisar")
        self.assertIn("48,500,000.00 de 50,000,000.00 (97.0 %). Alerta al 95 %: papel de ISR con y sin factor; decisión documentada.", c["umbral"]["texto"])
        self.assertEqual([(x["etiqueta"], x["a_pagar"]) for x in c["calculos"]], [("Sin factor del Capítulo X", "2910000.00")],
                         "el factor no está firmado: no se inventa")
        firma(self, propone(self, "lisr.capx.factor", "1.25"))
        p = self.papel("isr")
        self.assertEqual([(x["etiqueta"], x["coeficiente"], x["base"], x["a_pagar"]) for x in p["cifras"]["calculos"]],
                         [("Sin factor del Capítulo X", "0.2", "9700000.00", "2910000.00"),
                          ("Con factor del Capítulo X (1.25)", "0.25", "12125000.00", "3637500.00")])
        self.assertTrue(p["puente"][0]["cuadra"] and p["puente"][0]["libros"] == "48500000.00")
        with _ctx(self, "contador"):
            self.assertError("FIS-PERMISO", fiscal.resolver, "isr", PER, "capx", "aplica", "Los ingresos acumulables rebasan")
            control = next(x for x in cierre.lista(PER).controles if x.clave == "fiscal|umbral")
            self.assertEqual((control.categoria, "97.0 %" in control.resultado), ("fiscal", True))
        with self.fis():
            self.assertError("FIS-PRELIMINAR", fiscal.revisar, "isr", PER, p["hash"])
            fiscal.resolver("isr", PER, "capx", "excepcion", "Excepción del art. 78-E documentada en el expediente")
            p = fiscal.papel("isr", PER)
            self.assertEqual((p["marca"], p["cifras"]["decision_capx"], p["cifras"]["a_pagar"]), ("listo", "excepcion", "2910000.00"))
            fiscal.resolver("isr", PER, "capx", "aplica", "Se rebasará en enero: se aplica el factor desde diciembre")
            p = fiscal.papel("isr", PER)
            self.assertEqual((p["marca"], p["cifras"]["decision_capx"], p["cifras"]["a_pagar"], ResolucionFiscal.objects.count()),
                             ("listo", "aplica", "3637500.00", 2), "la última decisión vale y la anterior queda en el historial")
            v = fiscal.revisar("isr", PER, p["hash"])
            self.assertEqual((v.cifras["a_pagar"], v.cifras["decision_capx"]), ("3637500.00", "aplica"))
        self.vende("2000000.00")
        self.assertEqual(self.nivel(), ("rebasado", "101.0", "50500000.00"))
        # Enero de 2027: el ejercicio empieza en cero, pero los últimos 12 meses siguen arriba del umbral.
        for clave in ("perfil.regimen", "lisr.capx.umbral", "lisr.capx.alerta_1", "lisr.capx.alerta_2"):
            firma(self, propone(self, clave, VALORES[clave], 2027))
        with self.fis(ENE):
            u = fiscal.umbral(ENE)
            self.assertEqual((u["nivel"], u["doce"], u["ejercicio"]), ("rebasado", "50500000.00", "0.00"))
        r = cliente(self.contador).get(f"{A}/madre/")
        self.assertContains(r, 'id="umbral_madre"')
        self.assertContains(cliente(self.fiscal).get(f"{A}/fiscal/isr/"), "Con factor del Capítulo X (1.25)")

    def test_isr_resta_los_pagos_provisionales_ya_presentados(self):
        firmar_todo(self)
        with _ctx(self, "auxiliar", "2026-11"):
            self.val(self.simple("100000.00", cargo=BANCO, abono=VENTAS, tipo="ingreso", fecha=date(2026, 11, 10), concepto="Ventas de noviembre"),
                     periodo="2026-11")
        self.vende("50000.00")
        with self.fis("2026-11"):
            p = fiscal.papel("isr", "2026-11")
            self.assertEqual((p["cifras"]["ingresos"], p["cifras"]["causado"], p["cifras"]["a_pagar"]), ("100000.00", "6000.00", "6000.00"))
            fiscal.revisar("isr", "2026-11", p["hash"])
        libera(self, "2026-11", self.a)
        with _ctx(self, "contador", "2026-11"):
            fiscal.registrar_acuse("isr", "2026-11", "2612-000045", date(2026, 12, 17), "Lic. Robles", "6000.00")
        c = self.papel("isr")["cifras"]
        self.assertEqual((c["ingresos_mes"], c["ingresos"], c["causado"], c["pagos_anteriores"], c["a_pagar"]),
                         ("50000.00", "150000.00", "9000.00", "6000.00", "3000.00"), "acumulado del ejercicio menos lo ya presentado con acuse")
        self.assertEqual(c["pagos_detalle"], [dict(periodo="2026-11", importe="6000.00", operacion="2612-000045")])

    def test_regimen_firmado_distinto_del_perfil_y_regimen_sin_regla(self):
        firmar_todo(self, **{"perfil.regimen": "626"})
        with self.fis():
            self.assertIn("no es el del perfil vigente (601)", fiscal.perfil_preliminar(date(2026, 12, 31)))
            self.assertEqual(fiscal.papel("isr", PER)["marca"], "preliminar")


# ════════════════════════════════════════════════════════════════════════════ RQ-41 · Totales de control por documento
@ajustes
class TotalesGenVol(Base, TestCase):
    @classmethod
    def setUpTestData(cls):
        f02(cls)
        cls.gv = gen_vol()

    def test_rq41_gen_vol_iva_de_compras_343_999_94_por_documento(self):
        with contexto_empresa(self.c, self.aux_a, "auxiliar", ENE):
            for grupo in ("ventas", "compras"):
                for folio, _, xml in self.gv[grupo]:
                    registrar_cfdi(f"{folio}.xml", xml, preparar=False)
            t = fiscal.documentos_del_mes(date(2027, 1, 1), date(2027, 1, 31), D("16"))
        v, c = t["ventas"], t["compras"]
        self.assertEqual((v["subtotal"], v["iva"], c["subtotal"], c["iva"], c["isr_retenido"], c["iva_retenido"]),
                         ("3200000.00", "480000.00", "2150000.00", "343999.94", "10000.00", "12666.67"))
        self.assertEqual((c["n"], D("2150000.00") * D("0.16")), (150, D("344000.00")),
                         "HZ-25: el 16 % del subtotal global daría 344,000.00; el papel suma el IVA de cada comprobante")
        self.assertEqual((v["sin_poliza"], c["sin_poliza"], c["iva_sin_poliza"]), (v["n"], 150, "343999.94"), "lo que el libro aún no trae se dice")
        self.assertEqual((v["otra_tasa"], c["otra_tasa"]), ([], []))


class Guardas(TestCase):
    def test_ninguna_tasa_vive_en_el_codigo(self):
        """Regla 9 · `libro/fiscal.py` no trae valores de tasas, umbrales ni factores: sólo las claves que una persona llena y firma."""
        import inspect
        import re
        fuente = inspect.getsource(fiscal)
        for prohibido in (r"0\.16\b", r"\b50[_,]?000[_,]?000\b", r"0\.30\b", r"Decimal\(\"(16|30|80|95)\"\)"):
            self.assertIsNone(re.search(prohibido, fuente), prohibido)
        self.assertNotIn("contabilizar(", fuente, "el papel fiscal no escribe en el diario")
        self.assertNotIn("como_servicio_contable", fuente)
