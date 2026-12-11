"""F03A · Cartera: cuentas por cobrar y por pagar (M21, M22, M24, M25 · A18, A19, A45, A46 · B-22).

Pruebas obligatorias de la ficha:
  · Σ documentos = cuenta de control por tercero y moneda (RQ-19) en cada validación.
  · P1: anticipo 800 + 1,600 − 800 = 1,600; V-004 queda en 5,800.00; NC-02 de 580 deja A-103 en 2,900.
  · F7: dos operadores aplican 8,000 a una factura de 10,000 → C10 «Saldo 2,000.00 < 8,000.00» (hilos reales en
    test_concurrencia.py; aquí, en secuencia).
  · Egreso de aplicación contra 402 → rechazo (V-29).
Y las de aceptación de los módulos: M21 «V-001 = 12,000 y V-002 = 400; un cobro de enero no cambia el estado de cuenta
al 31/12», M22 «G-001 = 2,900», M24 «segunda carga: 0 efectos», DEC-41/RQ-41 (IVA proporcional y remanente, V-44).
"""
from datetime import date
from decimal import Decimal as D

from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection, transaction
from django.db.utils import DatabaseError
from django.test import TestCase

from despacho.contexto import contexto_empresa
from libro import cartera, clasificacion, consultas, parametros, preparacion, terceros
from libro.catalogo import ErrorCatalogo
from libro.contabilidad import Rechazo, clave_idempotente, contabilizar, huella_propuesta, linea, proponer_contrapartida, propuesta
from libro.ingesta import registrar_cfdi
from libro.layout import confirmar_layout
from libro.models import (Aplicacion, Bitacora, CarteraMarca, ComparacionExterna, DocumentoCartera, DocumentoFiscal, FuenteArchivo,
                          Parametro, Poliza, PolizaLinea, Propuesta, Tercero, TerceroRol)
from libro.sintetico import MERCADOS_DEL_VALLE, NOMBRES, OPERADORA_SASB, SERVICIOS_REGIO, concepto, nc02, p1, uuid_sintetico, xml_cfdi

from .base import MIC, PER, SNO, Nucleo, ajustes, cliente, sql_dueno
from .test_primera_factura import mx01, oculto

ENE = "2027-01"
A, A_ENE, B = f"/e/{SNO}/{PER}", f"/e/{SNO}/{ENE}", f"/e/{MIC}/{PER}"
YO = (SNO, NOMBRES[SNO])
BANCO, BANCO_2 = "102-01-001", "102-01-002"
SASB, VALLE, REGIO, ANT = "105-01-001", "105-01-002", "201-01-001", "206-01-001"
VENTAS, DEV, IVA_NC, IVA_C, IVA_PEND, IVA_PAG = "401-01-000", "402-01-000", "209-01-000", "208-01-000", "119-01-000", "118-01-000"
P1 = p1()


def _ctx(obj, rol="auxiliar", periodo=PER, empresa=None):
    empresa = empresa or obj.a
    usuario = {"auxiliar": obj.aux_a if empresa == obj.a else obj.aux_b, "contador": obj.contador, "socio": obj.socio, "fiscalista": obj.fiscal}[rol]
    return contexto_empresa(empresa, usuario, rol, periodo)


def entra(obj, clave, periodo=PER, docs=P1, empresa=None):
    """Registra el CFDI como auxiliar y devuelve su propuesta viva (o None)."""
    nombre, xml = docs[clave]
    with _ctx(obj, periodo=periodo, empresa=empresa):
        r = registrar_cfdi(nombre, xml)
        return r.propuesta


def valida(obj, referencia, periodo=PER, empresa=None):
    """Lo que hace «Validar esta póliza»: una propuesta, su huella, contabilizar() y lo que sigue en la cola del tercero."""
    with _ctx(obj, periodo=periodo, empresa=empresa):
        prop = Propuesta.objects.exclude(estado="obsoleta").select_related("documento", "documento__tercero").get(referencia=referencia)
        prop = preparacion.preparar(prop.documento) or prop
        assert not prop.pendiente, f"{referencia}: {prop.pendiente}"
        r = contabilizar(prop.contenido, clave_idem=prop.clave_idem, huella_vista=prop.hash, rfc_ruta=(empresa or obj.a).rfc, periodo=periodo)
        preparacion.actualizar_relacionados(prop.documento)
        _control(obj)
        return r


def _control(obj):
    """RQ-19 en cada validación: ninguna subcuenta de tercero difiere de la suma de sus documentos."""
    malas = [c for c in cartera.verificar_control() if not c["coincide"]]
    assert not malas, malas
    obj.controles = getattr(obj, "controles", 0) + 1


def aplica(obj, mov, fecha, banco, aplicaciones, periodo=PER, rol="auxiliar", empresa=None, concepto_=None):
    """Cobro o pago identificado: layout confirmado + propuesta con IVA proporcional + contabilizar()."""
    with _ctx(obj, rol=rol, periodo=periodo, empresa=empresa):
        pares = [(DocumentoCartera.objects.get(folio=f), D(i)) for f, i in aplicaciones]
        confirmar_layout(mov, [(d.id, i) for d, i in pares], "Layout de identificación bancaria del cliente")
        p = cartera.propuesta_de_aplicacion(mov, fecha, banco, pares, concepto_)
        rfc = (empresa or obj.a).rfc
        r = contabilizar(p, clave_idem=clave_idempotente(rfc, p["evento"]["tipo"], mov, 1), huella_vista=huella_propuesta(p), rfc_ruta=rfc,
                         periodo=periodo)
        _control(obj)
        return r


def diciembre(obj):
    """MX-01 al 31/12/2026: V-001 y V-002 de Operadora SASB, G-001 de Servicios Regio, una parcialidad y un pago."""
    mx01(obj)
    with _ctx(obj, "contador"):
        clasificacion.cargar_criterios_del_despacho()
        obj.regio_id = terceros.alta_tercero(rfc=SERVICIOS_REGIO[0], nombre="Servicios Regio", roles=("proveedor",)).id
    obj.pz = {}
    for clave in ("V-001", "V-002", "G-001"):
        entra(obj, clave)
        obj.pz[clave] = valida(obj, clave)
    obj.pz["MB-01"] = aplica(obj, "MB-01", date(2026, 12, 5), BANCO, [("V-002", "11600.00")])
    obj.pz["MB-02"] = aplica(obj, "MB-02", date(2026, 12, 10), BANCO, [("G-001", "2900.00")])


def enero(obj):
    """P1 · enero de 2027: V-003, cobros de V-001 y V-002, pago de G-001, anticipo, factura por el total, egreso, NC y parcialidad."""
    with _ctx(obj, "auxiliar", ENE):
        valle = Tercero.objects.filter(rfc=MERCADOS_DEL_VALLE[0]).first()
    assert valle is None
    entra(obj, "V-003", ENE)
    with _ctx(obj, "auxiliar", ENE):
        valle = Tercero.objects.get(rfc=MERCADOS_DEL_VALLE[0])
        terceros.confirmar_tercero(valle, "cliente")
        preparacion.actualizar_del_tercero(valle)
        obj.valle_id = valle.id
    obj.pz["V-003"] = valida(obj, "V-003", ENE)
    obj.pz["MB-11"] = aplica(obj, "MB-11", date(2027, 1, 8), BANCO, [("V-001", "12000.00")], ENE)
    obj.pz["MB-12"] = aplica(obj, "MB-12", date(2027, 1, 8), BANCO, [("V-002", "400.00")], ENE)
    obj.pz["MB-14"] = aplica(obj, "MB-14", date(2027, 1, 12), BANCO, [("G-001", "2900.00")], ENE)
    for clave in ("AN-01", "V-004", "EG-01", "NC-01"):
        entra(obj, clave, ENE)
        obj.pz[clave] = valida(obj, clave, ENE)
    obj.pz["MB-21"] = aplica(obj, "MB-21", date(2027, 1, 18), BANCO_2, [("V-003", "10000.00")], ENE)


def doc(folio):
    return DocumentoCartera.objects.get(folio=folio)


def lineas_de(resultado):
    """[(cuenta, debe, haber)] de la póliza publicada, como texto para comparar al centavo."""
    return [(l.cuenta_id, f"{l.debe:.2f}", f"{l.haber:.2f}") for l in PolizaLinea.objects.filter(poliza_id=resultado.poliza_id).order_by("renglon")]


def csv_agente(*renglones, cabecera="uuid,folio,saldo"):
    return ("\n".join([cabecera] + [",".join(str(x) for x in r) for r in renglones]) + "\n").encode()




class Base(Nucleo):
    def setUp(self):
        cache.clear()
        self.aux, self.con, self.fis, self.soc = cliente(self.aux_a), cliente(self.contador), cliente(self.fiscal), cliente(self.socio)

    def estado(self, tercero_id, corte, tipo="CXC", periodo=ENE):
        with self.ctx(periodo=periodo):
            return cartera.estado_de_cuenta(Tercero.objects.get(pk=tercero_id), tipo, corte)

    def saldos(self, e):
        return {f.doc.folio: (f.saldo, f.estado_financiero) for f in e["filas"]}

    def valida(self, referencia, periodo=ENE, empresa=None):
        return valida(self, referencia, periodo, empresa)


# ════════════════════════════════════════════════════════════════════════════════ M21 · diciembre (B-22)
@ajustes
class Diciembre(Base, TestCase):
    @classmethod
    def setUpTestData(cls):
        diciembre(cls)

    def test_b22_estado_de_cuenta_al_31_de_diciembre(self):
        """M21 · Aceptación: V-001 = 12,000 y V-002 = 400. B-22: 12,400.00 = cuenta 105-01-001, vencido 0.00, 2 abiertos, coincide."""
        e = self.estado(self.sasb_id, date(2026, 12, 31), periodo=PER)
        self.assertEqual((e["saldo"], e["vencido"], len(e["abiertas"]), e["cuenta"], e["mayor"]), (D("12400.00"), D("0.00"), 2, SASB, D("12400.00")))
        self.assertTrue(e["coincide"] and e["coincide_mayor"] and e["coincide_layout"])
        v1, v2 = e["filas"]
        self.assertEqual((v1.doc.folio, v1.doc.fecha, v1.doc.vence, v1.doc.total, v1.aplicado, v1.saldo, v1.estado_financiero, v1.estado_fiscal),
                         ("V-001", date(2026, 12, 2), date(2027, 1, 1), D("12000.00"), D("0.00"), D("12000.00"), "Pendiente", "—"))
        self.assertEqual((v2.doc.folio, v2.doc.fecha, v2.doc.vence, v2.doc.total, v2.aplicado, v2.saldo, v2.estado_financiero),
                         ("V-002", date(2026, 12, 3), date(2027, 1, 2), D("12000.00"), D("11600.00"), D("400.00"), "Parcial"))
        self.assertEqual(v2.estado_fiscal, "Falta · vence 05/01")                       # PPD cobrada: su REP vence el día 5 del mes siguiente
        (par,) = v2.efectos
        self.assertEqual((par.descripcion, par.aplicacion.mov_id, par.aplicacion.fecha_efecto, par.aplicacion.poliza.folio, par.aplicacion.importe,
                          par.aplicacion.iva_trasladado, par.leyenda_iva),
                         ("parcialidad 1", "MB-01", date(2026, 12, 5), "I-01", D("11600.00"), D("1600.00"), "IVA trasladado a cobrado"))

    def test_b22_pantalla_del_socio_con_las_cifras_del_prototipo(self):
        r = self.soc.get(f"{A}/cartera/clientes/{self.sasb_id}/?corte=2026-12-31")
        self.assertEqual(r.status_code, 200)
        t = " ".join(r.content.decode().split())
        for esperado in ("Operadora SASB · estado de cuenta", "Saldo al 31/12/2026 · MXN", '<b id="saldo_total">12,400.00</b>', "= cuenta", SASB,
                         '<b id="vencido">0.00</b>', '<b id="abiertos">2</b>', "Coincide con el layout y con el mayor",
                         "V-002 · parcialidad 1 · MB-01 · 05/12 · póliza", ">I-01</a>", "(IVA trasladado a cobrado: 1,600.00)", "Falta · vence 05/01",
                         "Exportar estado de cuenta", "Cambiar fecha de corte", "Comparar con agente de cobranza", ">Pendiente<", ">Parcial<"):
            self.assertIn(esperado, t)
        self.assertNotIn('id="comparar"', t, "El socio consulta: no carga la relación externa")
        self.assertNotIn("Marcar en disputa", t)

    def test_cxp_g001_queda_en_2_900_y_su_iva_pasa_de_119_a_118(self):
        """M22 · Aceptación: G-001 = 2,900. El pago del layout traslada el IVA proporcional de 119 a 118."""
        e = self.estado(self.regio_id, date(2026, 12, 31), "CXP", PER)
        (g,) = e["filas"]
        self.assertEqual((g.doc.folio, g.doc.total, g.aplicado, g.saldo, g.iva_pendiente, g.estado_financiero, e["cuenta"], e["mayor"]),
                         ("G-001", D("5800.00"), D("2900.00"), D("2900.00"), D("400.00"), "Parcial", REGIO, D("2900.00")))
        with self.ctx():
            self.assertEqual(lineas_de(self.pz["MB-02"]), [(REGIO, "2900.00", "0.00"), (IVA_PAG, "400.00", "0.00"), (BANCO, "0.00", "2900.00"),
                                                            (IVA_PEND, "0.00", "400.00")])
            self.assertEqual((consultas.saldo(IVA_PEND), consultas.saldo(IVA_PAG)), (D("400.00"), D("400.00")))

    def test_vencimiento_sale_del_parametro_con_fuente_y_vigencia(self):
        """Regla 9 · El plazo vive en la tabla `parametro`: 30 días para PPD; lo cambia el contador desde una fecha."""
        with self.ctx(rol="contador"):
            p = parametros.vigente("cartera.dias_credito", date(2026, 12, 2))
            self.assertEqual((p.valor, p.definido_por, bool(p.fuente)), ("30", "plantilla", True))
            self.assertEqual(doc("V-001").vence, date(2027, 1, 1))
            nuevo = parametros.definir("cartera.dias_credito", "45", "Contrato marco con clientes, cláusula 4", date(2027, 2, 1))
            self.assertEqual((nuevo.valor, parametros.entero("cartera.dias_credito", date(2027, 1, 31)), parametros.entero("cartera.dias_credito", date(2027, 2, 1))),
                             ("45", 30, 45))
            self.assertEqual(Parametro.objects.filter(clave="cartera.dias_credito").count(), 2, "El valor anterior conserva su vigencia")
            with self.assertRaises(ErrorCatalogo) as cm:
                parametros.definir("cartera.dias_credito", "60", "Otra", date(2027, 2, 1))
            self.assertEqual(cm.exception.codigo, "PAR-4")
        febrero = xml_cfdi(uuid=uuid_sintetico("F03A/V-050"), emisor=YO, receptor=OPERADORA_SASB, fecha="2027-02-10T10:00:00", serie="V", folio="050",
                           conceptos=[concepto("Servicio de febrero", "1000.00")])
        with self.ctx(periodo="2027-02"):
            prop = registrar_cfdi("V-050.xml", febrero).propuesta
            self.assertEqual(prop.contenido["altas"][0]["vence"], "2027-03-27")            # 10/02 + 45 días
            self.assertEqual(doc("V-001").vence, date(2027, 1, 1), "Lo publicado no cambia su vencimiento")
            with self.assertRaises(ErrorCatalogo) as cm:
                parametros.definir("cartera.dias_credito", "10", "Yo digo", date(2027, 3, 1))
            self.assertEqual(cm.exception.codigo, "PAR-1")
        r = self.aux.post(f"{A}/cartera/clientes/parametro/", {"parametro": "cartera.dias_credito", "valor": "10", "desde": "2027-03-01", "fuente": "Yo digo"})
        self.assertEqual(r.status_code, 403)

    def test_pue_vence_el_mismo_dia_y_aparece_como_alerta_al_cierre_de_su_mes(self):
        contado = xml_cfdi(uuid=uuid_sintetico("F03A/V-060"), emisor=YO, receptor=OPERADORA_SASB, fecha="2026-12-15T10:00:00", serie="V", folio="060",
                           metodo="PUE", forma="03", conceptos=[concepto("Servicio de contado", "1000.00")])
        with self.ctx():
            registrar_cfdi("V-060.xml", contado)
        self.valida("V-060", PER)
        with self.ctx():
            d = doc("V-060")
            self.assertEqual((d.metodo, d.vence, d.iva, d.iva_pendiente), ("PUE", date(2026, 12, 15), D("160.00"), D("160.00")))
            antes = cartera.antiguedad("CXC", date(2026, 12, 30))
            al_cierre = cartera.antiguedad("CXC", date(2026, 12, 31))
            self.assertEqual(([f.doc.folio for f in antes["pue_abiertas"]], [f.doc.folio for f in al_cierre["pue_abiertas"]]), ([], ["V-060"]))
            self.assertEqual((al_cierre["vencido"], al_cierre["tramos"][0]), (D("1160.00"), D("1160.00")))      # 16 días vencida: tramo 0–30


# ════════════════════════════════════════════════════════════════════════════════ P1 · enero de 2027
@ajustes
class EneroP1(Base, TestCase):
    @classmethod
    def setUpTestData(cls):
        diciembre(cls)
        enero(cls)

    # ── cifras de aceptación del laboratorio ────────────────────────────────────────────────────────
    def test_p1_v003_12_040_v004_5_800_y_cxc_17_840(self):
        with self.ctx(periodo=ENE):
            v3, v4, an = doc("V-003"), doc("V-004"), doc("AN-01")
            self.assertEqual((v3.insoluto, v3.iva_pendiente), (D("12040.00"), D("1660.69")))
            self.assertEqual((v4.total, v4.insoluto, v4.iva, v4.iva_pendiente), (D("11600.00"), D("5800.00"), D("1600.00"), D("800.00")))
            self.assertEqual((an.tipo, an.total, an.insoluto, an.cuenta_id), ("ANT_C", D("5000.00"), D("0.00"), ANT))
            self.assertEqual(consultas.saldo("105-00-000"), D("17840.00"))                                        # CxC total del laboratorio
            self.assertEqual((consultas.saldo(SASB), consultas.saldo(VALLE), consultas.saldo(ANT), consultas.saldo("201-00-000")),
                             (D("0.00"), D("17840.00"), D("0.00"), D("0.00")))
            self.assertEqual(-consultas.saldo(IVA_C, desde=date(2027, 1, 1), hasta=date(2027, 1, 31)), D("3889.65"))  # IVA cobrado en enero
            self.assertEqual(-consultas.saldo(IVA_NC), D("2460.69"))
            pendiente = lambda tipo: sum((d.iva_pendiente for d in DocumentoCartera.objects.filter(tipo=tipo)), D("0.00"))
            self.assertEqual(pendiente("CXC"), -consultas.saldo(IVA_NC))                                          # RQ-41: 209 = Σ IVA pendiente de los documentos
            self.assertEqual(pendiente("CXP"), consultas.saldo("119-01-000"))                                     # y 119 = Σ IVA pendiente de pago
            self.assertTrue(consultas.balanza(ENE, 1).cuadra)
            self.assertEqual(consultas.verificar_saldos(), [])
        self.assertEqual({k: r.folio for k, r in self.pz.items()},
                         {"V-001": "D-01", "V-002": "D-02", "G-001": "D-03", "MB-01": "I-01", "MB-02": "E-01", "V-003": "D-01", "MB-11": "I-01",
                          "MB-12": "I-02", "MB-14": "E-01", "AN-01": "I-03", "V-004": "D-02", "EG-01": "D-03", "NC-01": "D-04", "MB-21": "I-04"})

    def test_p1_anticipo_800_mas_1_600_menos_800_igual_1_600(self):
        """RQ-28 · A46: IVA del anticipo + IVA del total − IVA del egreso = IVA de la operación, una sola vez."""
        with self.ctx(periodo=ENE):
            self.assertEqual(lineas_de(self.pz["AN-01"]), [(BANCO, "5800.00", "0.00"), (ANT, "0.00", "5000.00"), (IVA_C, "0.00", "800.00")])
            self.assertEqual(lineas_de(self.pz["V-004"]), [(VALLE, "11600.00", "0.00"), (VENTAS, "0.00", "10000.00"), (IVA_NC, "0.00", "1600.00")])
            self.assertEqual(lineas_de(self.pz["EG-01"]), [(ANT, "5000.00", "0.00"), (IVA_NC, "800.00", "0.00"), (VALLE, "0.00", "5800.00")])
            iva = {k: sum(l.haber - l.debe for l in PolizaLinea.objects.filter(poliza_id=self.pz[k].poliza_id, cuenta_id__in=(IVA_C, IVA_NC)))
                   for k in ("AN-01", "V-004", "EG-01")}
            self.assertEqual((iva["AN-01"], iva["V-004"], iva["EG-01"]), (D("800.00"), D("1600.00"), D("-800.00")))
            self.assertEqual(sum(iva.values()), D("1600.00"))
            self.assertEqual(Poliza.objects.get(pk=self.pz["AN-01"].poliza_id).tipo, "ingreso")
            a_ant, a_fac = Aplicacion.objects.filter(poliza_id=self.pz["EG-01"].poliza_id).order_by("id")
            self.assertEqual((a_ant.documento.folio, a_ant.clase, a_ant.importe, a_ant.iva_trasladado), ("AN-01", "anticipo", D("5000.00"), D("0.00")))
            self.assertEqual((a_fac.documento.folio, a_fac.clase, a_fac.importe, a_fac.iva_trasladado, a_fac.uuid_cfdi),
                             ("V-004", "anticipo", D("5800.00"), D("800.00"), P1["uuid"]["EG-01"]))
            ant = TerceroRol.objects.get(tercero_id=self.valle_id, rol="anticipo_cliente")
            self.assertEqual((ant.subcuenta_id, ant.subcuenta.nombre), (ANT, "Anticipo de clientes · MERCADOS DEL VALLE"))
            self.assertEqual(-consultas.saldo("401-00-000", desde=date(2027, 1, 1)), D("30000.00"), "El anticipo no es ingreso dos veces")
        e = self.estado(self.valle_id, date(2027, 1, 31))
        (a,) = e["anticipos"]
        self.assertEqual((a.estado_financiero, a.saldo, e["anticipos_saldo"], e["anticipos_mayor"], e["anticipos_coinciden"]),
                         ("Aplicado total", D("0.00"), D("0.00"), D("0.00"), True))
        self.assertEqual(self.saldos(e), {"V-003": (D("12040.00"), "Parcial"), "V-004": (D("5800.00"), "Parcial")})

    def test_nota_de_credito_402_mas_209_contra_clientes_y_recarga_sin_efecto(self):
        """M24 · NC ≤ saldo: reduce cartera 402 + 209 / Clientes. «Recargar el XML no repite el ajuste»."""
        with self.ctx(periodo=ENE):
            self.assertEqual(lineas_de(self.pz["NC-01"]), [(DEV, "1000.00", "0.00"), (IVA_NC, "160.00", "0.00"), (VALLE, "0.00", "1160.00")])
            (a,) = Aplicacion.objects.filter(poliza_id=self.pz["NC-01"].poliza_id)
            self.assertEqual((a.documento.folio, a.clase, a.importe, a.iva_trasladado, a.mov_id, a.uuid_cfdi, a.fecha_efecto),
                             ("V-003", "nota", D("1160.00"), D("160.00"), None, P1["uuid"]["NC-01"], date(2027, 1, 16)))
            antes = self.conteos()
            r = registrar_cfdi(*P1["NC-01"])
            self.assertEqual((r.estado, self.conteos(), doc("V-003").insoluto), ("duplicado", antes, D("12040.00")))
            prop = Propuesta.objects.get(referencia="NC-01", estado="validada")
            otra = contabilizar(prop.contenido, clave_idem=prop.clave_idem, huella_vista=prop.hash, rfc_ruta=SNO, periodo=ENE)
            self.assertEqual((otra.nuevo, otra.folio, self.conteos()), (False, "D-04", antes))

    def test_dec41_iva_proporcional_y_la_que_liquida_traslada_el_remanente(self):
        """DEC-41 · RQ-41 · V-44: 1,600.00 + 55.17 = 1,655.17; ningún centavo se queda en 209 al liquidar."""
        with self.ctx(periodo=ENE):
            ivas = {(a.documento.folio, a.mov_id): a.iva_trasladado for a in Aplicacion.objects.filter(clase="cobro")}
            self.assertEqual(ivas, {("V-002", "MB-01"): D("1600.00"), ("V-002", "MB-12"): D("55.17"), ("V-001", "MB-11"): D("1655.17"),
                                    ("V-003", "MB-21"): D("1379.31")})
            self.assertEqual(lineas_de(self.pz["MB-12"]), [(BANCO, "400.00", "0.00"), (IVA_NC, "55.17", "0.00"), (SASB, "0.00", "400.00"),
                                                            (IVA_C, "0.00", "55.17")])
            self.assertEqual(lineas_de(self.pz["MB-21"]), [(BANCO_2, "10000.00", "0.00"), (IVA_NC, "1379.31", "0.00"), (VALLE, "0.00", "10000.00"),
                                                            (IVA_C, "0.00", "1379.31")])
            self.assertEqual((doc("V-001").iva_pendiente, doc("V-002").iva_pendiente), (D("0.00"), D("0.00")))
            # Quien arma la propuesta no decide el IVA: contabilizar() lo recalcula y rechaza el que no corresponde.
            v3 = doc("V-003")
            confirmar_layout("MB-30", [(v3.id, D("2000.00"))], "Layout del cliente")
            buena = cartera.propuesta_de_aplicacion("MB-30", date(2027, 1, 25), BANCO, [(v3, "2000.00")])
            self.assertEqual(buena["aplicaciones"][0]["iva"], "275.86")                                           # 2,000 × 3,200 / 23,200
            mala = propuesta("ingreso", "2027-01-25", "Cobro con IVA inventado", ("COBRO", "MB-30", 1, "MB-30"),
                             [linea(BANCO, debe="2000.00"), linea(IVA_NC, debe="300.00"), linea(VALLE, haber="2000.00", documento="V-003"),
                              linea(IVA_C, haber="300.00")], evidencia="Movimiento MB-30",
                             aplicaciones=[dict(documento_id=v3.id, importe="2000.00", tercero_id=v3.tercero_id, mov_id="MB-30", clase="cobro", iva="300.00")])
            self.assertRechazo("C10", "IVA de la aplicación a V-003: corresponde 275.86, no 300.00 (DEC-41).", mala, periodo=ENE)
            sin_lineas = propuesta("ingreso", "2027-01-25", "Cobro sin trasladar el IVA", ("COBRO", "MB-30", 1, "MB-30"),
                                   [linea(BANCO, debe="2000.00"), linea(VALLE, haber="2000.00", documento="V-003")], evidencia="Movimiento MB-30",
                                   aplicaciones=[dict(documento_id=v3.id, importe="2000.00", tercero_id=v3.tercero_id, mov_id="MB-30")])
            self.assertRechazo("C10", "El IVA de las aplicaciones (275.86) no coincide con el movimiento en 209-01-000: 0.00 (DEC-41).", sin_lineas,
                               periodo=ENE)

    def test_v44_tres_parcialidades_no_dejan_un_centavo(self):
        tercios = xml_cfdi(uuid=uuid_sintetico("F03A/V-070"), emisor=YO, receptor=MERCADOS_DEL_VALLE, fecha="2027-01-20T10:00:00", serie="V", folio="070",
                           conceptos=[concepto("Servicio en tres pagos", "86.21", iva="13.79")])
        with self.ctx(periodo=ENE):
            registrar_cfdi("V-070.xml", tercios)
        self.valida("V-070")
        for n, importe in enumerate(("33.33", "33.33", "33.34"), start=1):
            aplica(self, f"MB-7{n}", date(2027, 1, 20 + n), BANCO, [("V-070", importe)], ENE)
        with self.ctx(periodo=ENE):
            d = doc("V-070")
            ivas = [a.iva_trasladado for a in Aplicacion.objects.filter(documento=d).order_by("id")]
            self.assertEqual((d.total, d.iva, d.insoluto, d.iva_pendiente, ivas), (D("100.00"), D("13.79"), D("0.00"), D("0.00"),
                                                                                    [D("4.60"), D("4.60"), D("4.59")]))
            self.assertEqual(sum(ivas), D("13.79"))

    # ── saldo a fecha ───────────────────────────────────────────────────────────────────────────────
    def test_un_cobro_de_enero_no_cambia_el_estado_de_cuenta_al_31_de_diciembre(self):
        """M21 · Aceptación (RQ-32): el estado de cuenta al 31/12 usa efectos fechados hasta el 31/12."""
        dic = self.estado(self.sasb_id, date(2026, 12, 31))
        self.assertEqual((dic["saldo"], dic["mayor"], dic["coincide"], self.saldos(dic)),
                         (D("12400.00"), D("12400.00"), True, {"V-001": (D("12000.00"), "Pendiente"), "V-002": (D("400.00"), "Parcial")}))
        self.assertEqual([len(f.efectos) for f in dic["filas"]], [0, 1], "Al 31/12 sólo existe la parcialidad de diciembre")
        self.assertEqual(self.estado(self.sasb_id, date(2027, 1, 7))["saldo"], D("12400.00"))
        ene = self.estado(self.sasb_id, date(2027, 1, 8))
        self.assertEqual((ene["saldo"], ene["mayor"], ene["coincide"], len(ene["abiertas"]), self.saldos(ene)),
                         (D("0.00"), D("0.00"), True, 0, {"V-001": (D("0.00"), "Pagada"), "V-002": (D("0.00"), "Pagada")}))
        self.assertEqual([e.numero for e in ene["filas"][1].efectos], [1, 2])
        with self.ctx(periodo=ENE):
            self.assertEqual((cartera.saldo_a(doc("V-001"), date(2026, 12, 1)), cartera.saldo_a(doc("V-001"), date(2026, 12, 2)),
                              cartera.saldo_a(doc("V-002"), date(2026, 12, 4)), cartera.saldo_a(doc("V-002"), date(2026, 12, 5))),
                             (None, D("12000.00"), D("12000.00"), D("400.00")))
        valle = {c: self.estado(self.valle_id, date(2027, 1, c)) for c in (4, 5, 14, 15, 16, 17, 18)}
        self.assertEqual([(c, e["saldo"], e["anticipos_saldo"], e["coincide"]) for c, e in valle.items()],
                         [(4, D("0.00"), D("0.00"), True), (5, D("23200.00"), D("0.00"), True), (14, D("23200.00"), D("5000.00"), True),
                          (15, D("29000.00"), D("0.00"), True), (16, D("27840.00"), D("0.00"), True), (17, D("27840.00"), D("0.00"), True),
                          (18, D("17840.00"), D("0.00"), True)])
        self.assertEqual(valle[4]["filas"], [], "El 04/01 Mercados del Valle todavía no tenía documentos")
        prov = self.estado(self.regio_id, date(2026, 12, 31), "CXP")
        self.assertEqual((prov["saldo"], self.estado(self.regio_id, date(2027, 1, 12), "CXP")["saldo"]), (D("2900.00"), D("0.00")))

    def test_antiguedad_por_vencimiento_y_concentracion(self):
        with self.ctx(periodo=ENE):
            a = cartera.antiguedad("CXC", date(2027, 1, 31))
            self.assertEqual((a["total"], a["por_vencer"], a["vencido"], a["abiertos"], a["diferencias"]), (D("17840.00"), D("17840.00"), D("0.00"), 2, []))
            b = cartera.antiguedad("CXC", date(2027, 3, 10))            # V-003 venció el 04/02 (34 días) y V-004 el 14/02 (24 días)
            self.assertEqual((b["vencido"], b["tramos"]), (D("17840.00"), [D("5800.00"), D("12040.00"), D("0.00"), D("0.00")]))
            (r,) = [x for x in b["renglones"] if x["saldo"]]
            self.assertEqual((r["tercero"].id, r["concentracion"], r["abiertos"]), (self.valle_id, D("100.0"), 2))
            dic = cartera.antiguedad("CXC", date(2026, 12, 31))
            self.assertEqual((dic["total"], [x["tercero"].id for x in dic["renglones"]]), (D("12400.00"), [self.sasb_id]))
            self.assertEqual(cartera.antiguedad("CXP", date(2027, 1, 31))["total"], D("0.00"))
            self.assertEqual(cartera.antiguedad("CXC", date(2027, 1, 14))["anticipos"], D("5000.00"))
            control = cartera.verificar_control()
            self.assertEqual(sorted((c["cuenta"], c["mayor"], c["documentos"]) for c in control),
                             [(SASB, D("0.00"), D("0.00")), (VALLE, D("17840.00"), D("17840.00")), (REGIO, D("0.00"), D("0.00")),
                              (ANT, D("0.00"), D("0.00"))])
        self.assertEqual(self.controles, 14, "RQ-19 se verificó después de cada una de las 14 validaciones del escenario")

    # ── RQ-19 ───────────────────────────────────────────────────────────────────────────────────────
    def test_rq19_la_subcuenta_de_un_tercero_no_se_mueve_sin_documento(self):
        """RQ-19 en cada validación: contabilizar() rechaza lo que dejaría el mayor distinto de la suma de documentos."""
        with self.ctx(periodo=ENE):
            suelto = self.pol([linea(BANCO, debe="500.00"), linea(VALLE, haber="500.00")], tipo="ingreso", fecha=date(2027, 1, 20))
            self.assertRechazo("C10", "La subcuenta 105-01-002 quedaría en 17,340.00 y sus documentos suman 17,840.00 (RQ-19).", suelto, periodo=ENE)
            anticipo = self.pol([linea(BANCO, debe="500.00"), linea(ANT, haber="500.00")], tipo="ingreso", fecha=date(2027, 1, 20))
            self.assertRechazo("C10", "La subcuenta 206-01-001 quedaría en 500.00 y sus documentos suman 0.00 (RQ-19).", anticipo, periodo=ENE)

    def test_f7_el_segundo_operador_recibe_c10_saldo_2_000_menor_que_8_000(self):
        """F7 · Dos operadores aplican 8,000 a una factura de 10,000: gana el primero; el segundo ve el saldo que queda."""
        f7 = xml_cfdi(uuid=uuid_sintetico("F03A/V-080"), emisor=YO, receptor=MERCADOS_DEL_VALLE, fecha="2027-01-22T10:00:00", serie="V", folio="080",
                      conceptos=[concepto("Servicio del caso F7", "8620.69", iva="1379.31")])
        with self.ctx(periodo=ENE):
            registrar_cfdi("V-080.xml", f7)
        self.valida("V-080")
        with self.ctx(periodo=ENE):
            v80 = doc("V-080")
            self.assertEqual(v80.total, D("10000.00"))
            props = {}
            for mov in ("MB-0230", "MB-0231"):                                                  # ambos operadores preparan con el saldo completo
                confirmar_layout(mov, [(v80.id, D("8000.00"))], "Layout del cliente")
                props[mov] = cartera.propuesta_de_aplicacion(mov, date(2027, 1, 26), BANCO, [(v80, "8000.00")])
            self.val(props["MB-0230"], periodo=ENE)
            self.assertRechazo("C10", "Saldo 2,000.00 < 8,000.00; partida V-080.", props["MB-0231"], periodo=ENE)
            self.assertEqual((doc("V-080").insoluto, Aplicacion.objects.filter(documento=v80).count()), (D("2000.00"), 1))

    def test_v29_egreso_de_aplicacion_contra_402_se_rechaza(self):
        """V-29 · M25: «Aplicación enviada a 402 → rechazo: duplicaría la reducción del ingreso»."""
        with self.ctx(periodo=ENE):
            v4 = doc("V-004")
            contra_402 = propuesta("diario", "2027-01-20", "Aplicación de anticipo mal registrada", ("APLICACION_ANTICIPO", "uuid-malo", 1, "EG-99"),
                                   [linea(DEV, debe="1000.00"), linea(IVA_NC, debe="160.00"), linea(VALLE, haber="1160.00", documento="V-004")],
                                   evidencia="CFDI de egreso",
                                   aplicaciones=[dict(documento_id=v4.id, importe="1160.00", tercero_id=v4.tercero_id, clase="anticipo", iva="160.00")])
            self.assertRechazo("C10", "La aplicación de un anticipo no se registra contra devoluciones y descuentos (402): reduciría el ingreso "
                                      "dos veces (V-29).", contra_402, periodo=ENE)
            self.assertEqual(doc("V-004").insoluto, D("5800.00"))
            # La propuesta que prepara el sistema para un egreso con forma de pago 30 nunca toca 402.
            eg = Propuesta.objects.get(referencia="EG-01")
            self.assertEqual((eg.evento_tipo, [l["cuenta"] for l in eg.contenido["lineas"]]), ("APLICACION_ANTICIPO", [ANT, IVA_NC, VALLE]))

    # ── decisiones de M24 y M25 ─────────────────────────────────────────────────────────────────────
    def test_nc_mayor_que_el_saldo_queda_en_aclaracion_y_no_se_valida(self):
        grande = xml_cfdi(uuid=uuid_sintetico("F03A/NC-09"), emisor=YO, receptor=MERCADOS_DEL_VALLE, fecha="2027-01-27T10:00:00", serie="NC", folio="09",
                          tipo="E", metodo="PUE", forma="15", relacionados=[("01", P1["uuid"]["V-004"])],
                          conceptos=[concepto("Bonificación mayor al saldo", "6000.00")])
        with self.ctx(periodo=ENE):
            prop = registrar_cfdi("NC-09.xml", grande).propuesta
            self.assertEqual((prop.evento_tipo, prop.contenido["lineas"]), ("NOTA_CREDITO", []))
            self.assertEqual(prop.pendiente, "NC-09 por 6,960.00 excede el saldo de V-004 (5,800.00): aclaración — saldo a favor o devolución "
                                             "con soporte (M24).")
            with self.assertRaises(Rechazo) as cm:
                contabilizar(prop.contenido, clave_idem=prop.clave_idem, huella_vista=prop.hash, rfc_ruta=SNO, periodo=ENE)
            self.assertEqual((cm.exception.codigo, cm.exception.mensaje), ("C12", "A la propuesta de NC-09 le falta: " + prop.pendiente))
            self.assertEqual(doc("V-004").insoluto, D("5800.00"))
        r = self.aux.get(f"{A_ENE}/bandeja/?p={prop.id}")
        self.assertContains(r, "excede el saldo de V-004")
        self.assertRegex(r.content.decode(), r'id="btn_validar"[^>]*disabled')

    def test_nota_que_llega_antes_que_su_factura_espera_y_despues_se_propone(self):
        """M24 · Caso especial: NC que llega antes que la factura. No se inventa el documento: se dice qué falta."""
        u = lambda ref: uuid_sintetico(f"F03A/orden/{ref}")
        nota = xml_cfdi(uuid=u("NC-20"), emisor=YO, receptor=MERCADOS_DEL_VALLE, fecha="2027-01-28T12:00:00", serie="NC", folio="20", tipo="E",
                        metodo="PUE", forma="15", relacionados=[("01", u("V-090"))], conceptos=[concepto("Descuento sobre V-090", "100.00")])
        factura = xml_cfdi(uuid=u("V-090"), emisor=YO, receptor=MERCADOS_DEL_VALLE, fecha="2027-01-28T10:00:00", serie="V", folio="090",
                           conceptos=[concepto("Servicio", "1000.00")])
        with self.ctx(periodo=ENE):
            prop = registrar_cfdi("NC-20.xml", nota).propuesta
            self.assertIn("todavía no llega", prop.pendiente)
            registrar_cfdi("V-090.xml", factura)
            prop = preparacion.preparar(DocumentoFiscal.objects.get(referencia="NC-20"))
            self.assertEqual(prop.pendiente, "V-090 todavía no tiene póliza: valida primero su provisión; la nota reduce ese documento.")
        self.valida("V-090")                                           # al validar la factura, su nota se prepara de nuevo
        with self.ctx(periodo=ENE):
            prop = Propuesta.objects.exclude(estado="obsoleta").get(referencia="NC-20")
            self.assertEqual((prop.pendiente, prop.total, prop.contenido["aplicaciones"][0]["importe"]), ("", D("116.00"), "116.00"))
        self.valida("NC-20")
        with self.ctx(periodo=ENE):
            self.assertEqual((doc("V-090").insoluto, doc("V-090").iva_pendiente), (D("1044.00"), D("144.00")))

    def test_egreso_de_aplicacion_sin_anticipo_validado_no_se_propone(self):
        u = lambda ref: uuid_sintetico(f"F03A/ant/{ref}")
        anticipo = xml_cfdi(uuid=u("AN-05"), emisor=YO, receptor=MERCADOS_DEL_VALLE, fecha="2027-01-20T09:00:00", serie="AN", folio="05", metodo="PUE",
                            forma="03", conceptos=[concepto("Anticipo del bien o servicio", "1000.00", clave="84111506")])
        total = xml_cfdi(uuid=u("V-095"), emisor=YO, receptor=MERCADOS_DEL_VALLE, fecha="2027-01-21T09:00:00", serie="V", folio="095",
                         relacionados=[("07", u("AN-05"))], conceptos=[concepto("Proyecto", "3000.00")])
        egreso = xml_cfdi(uuid=u("EG-05"), emisor=YO, receptor=MERCADOS_DEL_VALLE, fecha="2027-01-21T09:05:00", serie="EG", folio="05", tipo="E",
                          metodo="PUE", forma="30", relacionados=[("07", u("V-095"))], conceptos=[concepto("Aplicación de anticipo", "1000.00", clave="84111506")])
        with self.ctx(periodo=ENE):
            p_an = registrar_cfdi("AN-05.xml", anticipo).propuesta
            self.assertEqual((p_an.evento_tipo, p_an.pendiente, p_an.contenido["tipo"], p_an.contenido["altas"][0]["tipo"]), ("ANTICIPO", "", "ingreso", "ANT_C"))
            registrar_cfdi("V-095.xml", total)
            p_eg = registrar_cfdi("EG-05.xml", egreso).propuesta
            self.assertEqual((p_eg.evento_tipo, p_eg.pendiente), ("APLICACION_ANTICIPO", "V-095 todavía no tiene póliza: valida primero su provisión; "
                                                                                         "la aplicación del anticipo reduce ese documento."))
        self.valida("V-095")
        with self.ctx(periodo=ENE):
            p_eg = Propuesta.objects.exclude(estado="obsoleta").get(referencia="EG-05")
            self.assertEqual(p_eg.pendiente, "El anticipo relacionado con V-095 todavía no tiene póliza: valida primero su cobro.")
        self.valida("AN-05")
        self.valida("EG-05")
        with self.ctx(periodo=ENE):
            self.assertEqual((doc("AN-05").insoluto, doc("V-095").insoluto, doc("V-095").iva_pendiente), (D("0.00"), D("2320.00"), D("320.00")))
            self.assertEqual(consultas.saldo(ANT), D("0.00"))

    def test_anticipo_a_proveedor_no_genera_propuesta_y_lo_dice(self):
        recibido = xml_cfdi(uuid=uuid_sintetico("F03A/AP-01"), emisor=SERVICIOS_REGIO, receptor=YO, fecha="2027-01-20T09:00:00", serie="AP", folio="01",
                            metodo="PUE", forma="03", conceptos=[concepto("Anticipo del bien o servicio", "1000.00", clave="84111506")])
        with self.ctx(periodo=ENE):
            r = registrar_cfdi("AP-01.xml", recibido)
            self.assertIsNone(r.propuesta)
            self.assertEqual(preparacion.por_que_sin_propuesta(r.documento), "Anticipo a proveedor: se registra al identificar su pago en el banco (F04).")

    def test_nota_de_credito_de_un_proveedor_reduce_su_documento_y_el_gasto_original(self):
        u = lambda ref: uuid_sintetico(f"F03A/cxp/{ref}")
        compra = xml_cfdi(uuid=u("G-050"), emisor=SERVICIOS_REGIO, receptor=YO, fecha="2027-01-20T09:00:00", serie="G", folio="050",
                          conceptos=[concepto("Servicio de mantenimiento a instalaciones", "2000.00", clave="72102900")])
        nota = xml_cfdi(uuid=u("NCP-01"), emisor=SERVICIOS_REGIO, receptor=YO, fecha="2027-01-22T09:00:00", serie="NCP", folio="01", tipo="E", metodo="PUE",
                        forma="15", relacionados=[("01", u("G-050"))], conceptos=[concepto("Bonificación", "500.00", clave="72102900")])
        with self.ctx(periodo=ENE):
            registrar_cfdi("G-050.xml", compra)
            registrar_cfdi("NCP-01.xml", nota)
        self.valida("G-050")
        r = self.valida("NCP-01")
        with self.ctx(periodo=ENE):
            self.assertEqual(lineas_de(r), [(REGIO, "580.00", "0.00"), ("601-03-000", "0.00", "500.00"), (IVA_PEND, "0.00", "80.00")])
            self.assertEqual((doc("G-050").insoluto, doc("G-050").iva_pendiente), (D("1740.00"), D("240.00")))

    # ── reversión ───────────────────────────────────────────────────────────────────────────────────
    def test_la_contrapartida_de_una_nota_devuelve_el_saldo_con_su_fecha(self):
        """A16 · Lo publicado no se edita: la contrapartida de NC-01 devuelve 1,160.00 a V-003 el día en que se revierte."""
        with self.ctx(rol="contador", periodo=ENE):
            original = Poliza.objects.get(pk=self.pz["NC-01"].poliza_id)
            p = proponer_contrapartida(original, date(2027, 1, 30), "La nota se emitió por error")
            self.val(p, periodo=ENE)
            v3 = doc("V-003")
            self.assertEqual((v3.insoluto, v3.iva_pendiente), (D("13200.00"), D("1820.69")))
            rev = Aplicacion.objects.get(clase="reversion")
            self.assertEqual((rev.documento_id, rev.importe, rev.iva_trasladado, rev.fecha_efecto, rev.revierte_a.clase),
                             (v3.id, D("-1160.00"), D("-160.00"), date(2027, 1, 30), "nota"))
            self.assertEqual((cartera.saldo_a(v3, date(2027, 1, 29)), cartera.saldo_a(v3, date(2027, 1, 30))), (D("12040.00"), D("13200.00")))
            self.assertEqual([c for c in cartera.verificar_control() if not c["coincide"]], [])
            # La provisión de V-003 no se revierte mientras tenga un cobro vigente.
            provision = Poliza.objects.get(pk=self.pz["V-003"].poliza_id)
            self.assertRechazo("C10", "V-003 tiene aplicaciones vigentes (saldo 13,200.00 de 23,200.00): D-01 no se revierte mientras existan.",
                               proponer_contrapartida(provision, date(2027, 1, 30), "Factura mal emitida"), periodo=ENE)
        e = self.estado(self.valle_id, date(2027, 1, 31))
        v3 = e["filas"][0]
        self.assertEqual([(x.aplicacion.clase, x.revertida) for x in v3.efectos], [("nota", True), ("cobro", False), ("reversion", False)])

    # ── ejes comercial y fiscal ─────────────────────────────────────────────────────────────────────
    def test_tres_ejes_independientes_disputa_no_cambia_el_saldo(self):
        """A45 · Comercial (vencimiento, disputa), financiero (insoluto) y fiscal (IVA, REP) no se mezclan."""
        with self.ctx(periodo=ENE):
            v4 = doc("V-004")
            antes = (v4.insoluto, v4.iva_pendiente, consultas.saldo(VALLE))
            with self.assertRaises(cartera.ErrorCartera) as cm:
                cartera.marcar_disputa(v4, "no")
            self.assertEqual(cm.exception.codigo, "CAR-5")
            cartera.marcar_disputa(v4, "El cliente reclama el alcance del proyecto")
            with self.assertRaises(cartera.ErrorCartera):
                cartera.marcar_disputa(v4, "Otra vez la misma disputa")
            v4 = doc("V-004")
            self.assertEqual((v4.insoluto, v4.iva_pendiente, consultas.saldo(VALLE)), antes)
        e = self.estado(self.valle_id, date(2027, 3, 10))
        f = e["filas"][1]
        self.assertEqual((f.estado_financiero, f.estado_comercial, f.dias_vencido, e["en_disputa"], e["vencido"]),
                         ("Parcial", "En disputa", 24, D("5800.00"), D("17840.00")))
        self.assertEqual(e["filas"][0].estado_comercial, "Vencida · 34 días")
        with self.ctx(rol="socio", periodo=ENE):
            with self.assertRaises(cartera.ErrorCartera) as cm:
                cartera.retirar_disputa(doc("V-004"), "Yo la quito")
            self.assertEqual(cm.exception.codigo, "CAR-4")
        with self.ctx(rol="contador", periodo=ENE):
            cartera.retirar_disputa(doc("V-004"), "El cliente aceptó el alcance")
            m = CarteraMarca.objects.get()
            self.assertEqual((m.retirada_por, m.retiro_motivo), ("contador", "El cliente aceptó el alcance"))
            self.assertEqual(list(Bitacora.objects.filter(evento__startswith="CARTERA_").values_list("evento", flat=True).order_by("id")),
                             ["CARTERA_DISPUTA", "CARTERA_DISPUTA_RETIRADA"])
        self.assertEqual(self.estado(self.valle_id, date(2027, 3, 10))["filas"][1].estado_comercial, "Vencida · 24 días")

    def test_ppd_cobrada_sin_rep_al_dia_5_y_completa_cuando_llega(self):
        """M21 · «PPD cobrada sin REP al día 5 → aparece en PPD sin REP». El plazo sale del parámetro rep.dia_limite."""
        v2 = lambda corte: self.estado(self.sasb_id, corte)["filas"][1]
        self.assertEqual((v2(date(2026, 12, 31)).estado_fiscal, v2(date(2027, 1, 5)).estado_fiscal, v2(date(2027, 1, 6)).estado_fiscal),
                         ("Falta · vence 05/01", "Falta · vence 05/01", "Falta · venció 05/01"))
        with self.ctx(periodo=ENE):
            sin_rep = lambda corte: sorted(f.doc.folio for f in cartera.antiguedad("CXC", corte)["sin_rep"])
            self.assertEqual((sin_rep(date(2027, 1, 5)), sin_rep(date(2027, 1, 6)), sin_rep(date(2027, 2, 6))), ([], ["V-002"], ["V-001", "V-002", "V-003"]))
            self.assertIsNone(registrar_cfdi(*P1["P-002"]).propuesta, "Un REP no genera póliza")
        f = v2(date(2027, 1, 6))
        self.assertEqual((f.estado_fiscal, f.rep["en_rep"], f.rep["reps"][0]["referencia"]), ("Completo", D("11600.00"), "P-002"))
        self.assertEqual(v2(date(2027, 1, 8)).estado_fiscal, "Falta · vence 05/02")              # el cobro de 400 del 08/01 todavía no tiene REP
        self.assertEqual(self.estado(self.valle_id, date(2027, 1, 31))["filas"][1].estado_fiscal, "—")   # V-004: sin cobros, sólo anticipo aplicado

    # ── F03A.5 · comparación externa ────────────────────────────────────────────────────────────────
    def test_comparacion_externa_por_uuid_clasifica_las_diferencias(self):
        u = P1["uuid"]
        desconocido = uuid_sintetico("F03A/agente/no-existe")
        relacion = csv_agente((u["V-003"], "V-003", "12040.00"), (u["V-004"], "V-004", "11600.00"), (desconocido, "V-999", "2500.00"))
        with self.ctx(periodo=ENE):
            valle = Tercero.objects.get(pk=self.valle_id)
            antes = (Poliza.objects.count(), Aplicacion.objects.count(), consultas.saldo("105-00-000"))
            comp, nueva = cartera.comparar_externa("agente_enero.csv", relacion, "CXC", date(2027, 1, 31), valle)
            self.assertTrue(nueva)
            self.assertEqual((comp.renglones, comp.coinciden, comp.diferentes, comp.solo_despacho, comp.solo_externo, comp.saldo_despacho, comp.saldo_externo),
                             (3, 1, 1, 0, 1, D("17840.00"), D("26140.00")))
            self.assertEqual([(d["folio"] or d["folio_externo"], d["clase"]) for d in comp.detalle],
                             [("V-003", "coincide"), ("V-004", "importe_distinto"), ("V-999", "no_registrada_por_nosotros")])
            self.assertEqual((comp.detalle[1]["nota"], comp.detalle[1]["tratamiento"]),
                             ("Ellos 11,600.00; nosotros 5,800.00.", "Aclaración; se conservan las tres evidencias."))
            self.assertEqual((Poliza.objects.count(), Aplicacion.objects.count(), consultas.saldo("105-00-000")), antes, "Comparar no toca el libro")
            self.assertEqual((comp.fuente.origen, comp.fuente.nombre), ("comparacion_cartera", "agente_enero.csv"))
            otra, nueva = cartera.comparar_externa("agente_enero.csv", relacion, "CXC", date(2027, 1, 31), valle)
            self.assertEqual((otra.id, nueva, ComparacionExterna.objects.count()), (comp.id, False, 1))
            # En tránsito: el agente registró el cobro el 17; el despacho lo tiene el 18 (ambas fechas quedan a la vista).
            transito, _ = cartera.comparar_externa("agente_17.csv", csv_agente((u["V-003"], "V-003", "12040.00"), cabecera="UUID;Factura;Saldo insoluto")
                                                   .replace(b",", b";"), "CXC", date(2027, 1, 17), valle)
            self.assertEqual([(d["folio"], d["clase"], d["saldo_despacho"]) for d in transito.detalle],
                             [("V-003", "en_transito", "22040.00"), ("V-004", "no_registrada_por_ellos", "5800.00")])
            self.assertIn("Cobro de 10,000.00 el 18/01/2027 (póliza I-04)", transito.detalle[0]["nota"])
            self.assertEqual((transito.diferentes, transito.solo_despacho), (1, 1))
            self.assertEqual(Bitacora.objects.filter(evento="COMPARACION_EXTERNA").count(), 2)

    def test_la_relacion_externa_es_dato_y_se_valida(self):
        u = P1["uuid"]["V-003"]
        casos = [(b"", "CMP-1"), (b"folio,saldo\nV-003,1\n", "CMP-2"), (csv_agente(("no-es-uuid", "V-003", "1.00")), "CMP-4"),
                 (csv_agente((u, "V-003", "=1+1")), "CMP-4"), (csv_agente((u, "V-003", "-5.00")), "CMP-4"), (csv_agente((u, "V-003", "1.005")), "CMP-4"),
                 (csv_agente((u, "V-003", "1.00"), (u, "V-003", "1.00")), "CMP-4"), (csv_agente(), "CMP-1"), (b"\xff\xfe\x00\x01uuid,saldo", "CMP-2")]
        with self.ctx(periodo=ENE):
            n = FuenteArchivo.objects.count()
            for contenido, codigo in casos:
                with self.subTest(codigo=codigo, contenido=contenido[:30]):
                    with self.assertRaises(cartera.ErrorCartera) as cm:
                        cartera.comparar_externa("mala.csv", contenido, "CXC", date(2027, 1, 31))
                    self.assertEqual(cm.exception.codigo, codigo)
            self.assertEqual((FuenteArchivo.objects.count(), ComparacionExterna.objects.count()), (n, 0), "Una relación rechazada no deja nada")
        with self.ctx(rol="socio", periodo=ENE):
            with self.assertRaises(cartera.ErrorCartera) as cm:
                cartera.comparar_externa("a.csv", csv_agente((u, "V-003", "1.00")), "CXC", date(2027, 1, 31))
            self.assertEqual(cm.exception.codigo, "CAR-4")

    # ── pantallas ───────────────────────────────────────────────────────────────────────────────────
    def test_francisco_consulta_el_estado_de_cuenta_a_dos_fechas(self):
        """Demostración de la ficha: el socio ve 12,400.00 al 31/12 y 0.00 al 31/01; el corte sale de lo que pide, no de hoy."""
        dic = " ".join(self.soc.get(f"{A_ENE}/cartera/clientes/{self.sasb_id}/?corte=2026-12-31").content.decode().split())
        ene = " ".join(self.soc.get(f"{A_ENE}/cartera/clientes/{self.sasb_id}/?corte=2027-01-31").content.decode().split())
        self.assertIn('<b id="saldo_total">12,400.00</b>', dic)
        self.assertIn("Saldo al 31/12/2026", dic)
        self.assertNotIn("MB-11", dic, "El cobro de enero no aparece en el estado de cuenta de diciembre")
        self.assertIn('<b id="saldo_total">0.00</b>', ene)
        for esperado in ("Saldo al 31/01/2027", "V-001 · parcialidad 1 · MB-11 · 08/01", "(IVA trasladado a cobrado: 1,655.17)",
                         "V-002 · parcialidad 2 · MB-12 · 08/01", "(IVA trasladado a cobrado: 55.17)", "Documentos sin saldo al corte (2)", ">Pagada<"):
            self.assertIn(esperado, ene)
        valle = " ".join(self.con.get(f"{A_ENE}/cartera/clientes/{self.valle_id}/?corte=2027-01-31").content.decode().split())
        for esperado in ('<b id="saldo_total">17,840.00</b>', "V-003 · nota de crédito · 16/01", "(IVA disminuido (art. 7 LIVA): 160.00)",
                         "V-003 · parcialidad 1 · MB-21 · 18/01", "(IVA trasladado a cobrado: 1,379.31)", "V-004 · anticipo aplicado · 15/01",
                         "(IVA ya cobrado con el anticipo: 800.00)", "Anticipos del cliente", ">Aplicado total<", 'id="comparar"', "Marcar en disputa"):
            self.assertIn(esperado, valle)
        general = " ".join(self.fis.get(f"{A_ENE}/cartera/clientes/?corte=2027-01-31").content.decode().split())
        for esperado in ('<b id="total">17,840.00</b>', "Submayor = mayor en 3 subcuentas (RQ-19)", "MERCADOS DEL VALLE", "100.0 %", "Plazos de la cartera"):
            self.assertIn(esperado, general)
        self.assertEqual(self.soc.get(f"{A_ENE}/cartera/proveedores/?corte=2027-01-31").status_code, 200)
        self.assertEqual(self.soc.get(f"{A_ENE}/cartera/otros/").status_code, 404)
        r = self.soc.get(f"{A_ENE}/cartera/clientes/{self.sasb_id}/?corte=31-12-2026", follow=True)
        self.assertContains(r, "no es una fecha válida")

    def test_exportacion_con_rfc_corte_y_bitacora(self):
        r = self.soc.get(f"{A_ENE}/cartera/clientes/{self.valle_id}/exportar.csv?corte=2027-01-31")
        self.assertEqual(r.status_code, 200)
        self.assertRegex(r["Content-Disposition"], rf'estado_de_cuenta_{SNO}_{MERCADOS_DEL_VALLE[0]}_20270131_\d{{8}}_\d{{4}}\.csv')
        texto = r.content.decode("utf-8-sig")
        for esperado in (SNO, "MERCADOS DEL VALLE", "2027-01-31", "V-003", "12040.00", "V-004", "5800.00", "Anticipo AN-01", "V-003 · parcialidad 1", "1379.31"):
            self.assertIn(esperado, texto)
        with self.ctx(periodo=ENE):
            ev = Bitacora.objects.filter(evento="EXPORTACION").order_by("-id").first()
            self.assertEqual((ev.detalle["reporte"], ev.detalle["filtros"]["corte"], ev.usuario), ("estado_de_cuenta", "2027-01-31", "socio"))

    def test_quien_consulta_no_marca_ni_compara_y_cada_empresa_ve_su_cartera(self):
        with self.ctx(periodo=ENE):
            v4 = doc("V-004").id
        for c in (self.soc, self.fis):
            self.assertEqual(c.post(f"{A_ENE}/cartera/documento/{v4}/disputa/", {"accion": "poner", "motivo": "No me corresponde"}).status_code, 403)
            self.assertEqual(c.post(f"{A_ENE}/cartera/clientes/comparar/", {"archivo": SimpleUploadedFile("a.csv", b"uuid,saldo\n")}).status_code, 403)
        r = self.aux.post(f"{A_ENE}/cartera/documento/{v4}/disputa/", {"accion": "poner", "motivo": "El cliente reclama el alcance", "corte": "2027-01-31"},
                          follow=True)
        self.assertContains(r, "V-004 quedó en disputa. Su saldo no cambia.")
        self.assertContains(r, "En disputa")
        # La otra empresa no tiene esos documentos: ni por URL directa ni por identificador.
        otra = cliente(self.aux_b)
        self.assertEqual(otra.get(f"{B}/cartera/clientes/{self.valle_id}/").status_code, 404)
        self.assertEqual(otra.post(f"{B}/cartera/documento/{v4}/disputa/", {"accion": "poner", "motivo": "Desde otra empresa"}).status_code, 404)
        self.assertEqual(otra.get(f"{A_ENE}/cartera/clientes/").status_code, 404)
        self.assertContains(otra.get(f"{B}/cartera/clientes/?corte=2027-01-31"), '<b id="total">0.00</b>')
        with self.ctx(empresa=self.b):
            self.assertEqual((DocumentoCartera.objects.count(), CarteraMarca.objects.count()), (0, 0))

    def test_la_ficha_muestra_saldo_antes_y_despues_y_la_factura_sus_notas(self):
        """M24 · M25: «la propuesta muestra saldo antes y después»; «desde la factura: Notas relacionadas»."""
        nota = xml_cfdi(uuid=uuid_sintetico("F03A/NC-30"), emisor=YO, receptor=MERCADOS_DEL_VALLE, fecha="2027-01-29T10:00:00", serie="NC", folio="30",
                        tipo="E", metodo="PUE", forma="15", relacionados=[("01", P1["uuid"]["V-004"])], conceptos=[concepto("Descuento", "500.00")])
        with self.ctx(periodo=ENE):
            prop = registrar_cfdi("NC-30.xml", nota).propuesta
            v3 = DocumentoFiscal.objects.get(referencia="V-003")
        r = self.aux.get(f"{A_ENE}/bandeja/?p={prop.id}")
        t = " ".join(r.content.decode().split())
        for esperado in ('id="clase_evento">Nota de crédito<', "Efecto en cartera", "<b>V-004</b>", ">5,800.00<", ">580.00<", "<b>5,220.00</b>", ">80.00<"):
            self.assertIn(esperado, t)
        r = self.aux.post(f"{A_ENE}/bandeja/validar/", {"propuesta_id": oculto(r, "propuesta_id"), "huella_vista": oculto(r, "huella_vista")}, follow=True)
        self.assertContains(r, "publicada: NC-30. Sólo esa.")
        with self.ctx(periodo=ENE):
            self.assertEqual((doc("V-004").insoluto, doc("V-004").iva_pendiente), (D("5220.00"), D("720.00")))
        f = " ".join(self.soc.get(f"{A_ENE}/facturas/{v3.id}/").content.decode().split())
        for esperado in ("Cartera · V-003", '<b class="mono" id="saldo_cartera">12,040.00</b>', "Nota de crédito", ">NC-01</a>", "Cobro · parcialidad 1", "MB-21",
                         "IVA pendiente 1,660.69 de 3,200.00"):
            self.assertIn(esperado, f)

    # ── barreras de la base ─────────────────────────────────────────────────────────────────────────
    def test_la_base_protege_la_cartera_aunque_el_codigo_falle(self):
        casos = [
            ("UPDATE @.documento_cartera SET insoluto = -1 WHERE folio = 'V-003'", "insoluto"),
            ("UPDATE @.documento_cartera SET iva_pendiente = iva + 1 WHERE folio = 'V-003'", "documento_cartera_iva"),
            ("UPDATE @.documento_cartera SET insoluto = 0 WHERE folio = 'V-003'", "documento_cartera_liquidado"),
            ("UPDATE @.aplicacion SET importe = 1 WHERE clase = 'nota'", "inmutable"),
            ("DELETE FROM @.aplicacion WHERE clase = 'nota'", "inmutable"),
            ("INSERT INTO @.aplicacion (documento_id, poliza_id, importe, fecha_efecto, clase) SELECT documento_id, poliza_id, -1, fecha_efecto, 'cobro' "
             "FROM @.aplicacion LIMIT 1", "aplicacion"),
            ("INSERT INTO @.aplicacion (documento_id, poliza_id, importe, fecha_efecto, clase) SELECT documento_id, poliza_id, -1, fecha_efecto, 'reversion' "
             "FROM @.aplicacion LIMIT 1", "aplicacion"),
            ("DELETE FROM @.parametro", "inmutable"),
        ]
        for sql, pista in casos:
            with self.subTest(sql=sql[:60]):
                with self.assertRaises(DatabaseError) as cm, transaction.atomic():
                    sql_dueno(self.a, sql)
                self.assertIn(pista, str(cm.exception).lower())
        # El rol web no escribe la cartera: sólo el servicio contable (regla 1).
        with self.ctx(periodo=ENE):
            for sql in ("UPDATE documento_cartera SET insoluto = 0", "INSERT INTO aplicacion (documento_id, poliza_id, importe, fecha_efecto) VALUES (1, 1, 1, now())",
                        "DELETE FROM cartera_marca", "UPDATE comparacion_externa SET coinciden = 99", "DELETE FROM comparacion_externa"):
                with self.subTest(sql=sql[:50]):
                    with self.assertRaises(DatabaseError), transaction.atomic(), connection.cursor() as c:
                        c.execute(sql)


# ════════════════════════════════════════════════════════════════════════════════ Diciembre V4 · NC-02
@ajustes
class NotaNC02(Base, TestCase):
    @classmethod
    def setUpTestData(cls):
        mx01(cls)
        cls.docs = nc02()

    def test_nc02_de_580_deja_a103_en_2_900_y_la_segunda_carga_no_tiene_efectos(self):
        """M24 · Aceptación: NC-02 por 580 deja A-103 en 2,900; segunda carga: 0 efectos. Después, el cobro traslada 400 de IVA."""
        b = self.b
        entra(self, "A-103", docs=self.docs, empresa=b)
        with _ctx(self, empresa=b):
            epa = Tercero.objects.get(rfc="EPA140203RT5")
            terceros.confirmar_tercero(epa, "cliente")
            preparacion.actualizar_del_tercero(epa)
        valida(self, "A-103", empresa=b)
        entra(self, "NC-02", docs=self.docs, empresa=b)
        r = valida(self, "NC-02", empresa=b)
        with _ctx(self, empresa=b):
            a103 = doc("A-103")
            self.assertEqual((a103.total, a103.insoluto, a103.iva, a103.iva_pendiente), (D("3480.00"), D("2900.00"), D("480.00"), D("400.00")))
            self.assertEqual(lineas_de(r), [(DEV, "500.00", "0.00"), (IVA_NC, "80.00", "0.00"), ("105-01-001", "0.00", "580.00")])
            antes = self.conteos()
            self.assertEqual(registrar_cfdi(*self.docs["NC-02"]).estado, "duplicado")
            prop = Propuesta.objects.get(referencia="NC-02")
            otra = contabilizar(prop.contenido, clave_idem=prop.clave_idem, huella_vista=prop.hash, rfc_ruta=MIC, periodo=PER)
            self.assertEqual((otra.nuevo, self.conteos(), doc("A-103").insoluto), (False, antes, D("2900.00")))
            e = cartera.estado_de_cuenta(epa, "CXC", date(2026, 12, 31))
            self.assertEqual((e["saldo"], e["coincide"], e["filas"][0].estado_financiero), (D("2900.00"), True, "Parcial"))
        r = aplica(self, "M-0102", date(2026, 12, 4), BANCO, [("A-103", "2900.00")], empresa=b)
        with _ctx(self, empresa=b):
            self.assertEqual(lineas_de(r), [(BANCO, "2900.00", "0.00"), (IVA_NC, "400.00", "0.00"), ("105-01-001", "0.00", "2900.00"), (IVA_C, "0.00", "400.00")])
            self.assertEqual(cartera.estado_de_cuenta(epa, "CXC", date(2026, 12, 31))["filas"][0].estado_financiero, "Pagada")
            self.assertEqual(cartera.estado_de_cuenta(epa, "CXC", date(2026, 12, 3))["filas"][0].estado_financiero, "Parcial")
        with _ctx(self):
            self.assertEqual(DocumentoCartera.objects.count(), 0, "La cartera de Cumbres no aparece en Servicios Norte")

    def test_documento_saldado_solo_con_nota_y_cancelado_por_contrapartida(self):
        b = self.b
        entra(self, "A-103", docs=self.docs, empresa=b)
        with _ctx(self, empresa=b):
            epa = Tercero.objects.get(rfc="EPA140203RT5")
            terceros.confirmar_tercero(epa, "cliente")
            preparacion.actualizar_del_tercero(epa)
        provision = valida(self, "A-103", empresa=b)
        total = xml_cfdi(uuid=uuid_sintetico("DIC-V4/NC-03"), emisor=(MIC, NOMBRES[MIC]), receptor=("EPA140203RT5", "EMPACADORA PALMAS"),
                         fecha="2026-12-04T10:00:00", serie="NC", folio="03", tipo="E", metodo="PUE", forma="15",
                         relacionados=[("01", self.docs["uuid"]["A-103"])], conceptos=[concepto("Bonificación total", "3000.00")])
        with _ctx(self, empresa=b):
            registrar_cfdi("NC-03.xml", total)
        nota = valida(self, "NC-03", empresa=b)
        with _ctx(self, rol="contador", empresa=b):
            f = cartera.filas("CXC", date(2026, 12, 31))[0]
            self.assertEqual((f.saldo, f.iva_pendiente, f.estado_financiero, f.estado), (D("0.00"), D("0.00"), "Saldada con NC", "Saldada con NC"))
            # Se revierte la nota y después la provisión: el documento queda cancelado, con sus efectos fechados.
            for original, dia in ((nota, 10), (provision, 11)):
                p = proponer_contrapartida(Poliza.objects.get(pk=original.poliza_id), date(2026, 12, dia), "Operación cancelada con el cliente")
                contabilizar(p, clave_idem=clave_idempotente(MIC, "REV", dia), huella_vista=huella_propuesta(p), rfc_ruta=MIC, periodo=PER)
            _control(self)
            estados = [cartera.filas("CXC", date(2026, 12, d))[0] for d in (3, 9, 10, 11)]
            self.assertEqual([(x.saldo, x.estado_financiero) for x in estados],
                             [(D("3480.00"), "Pendiente"), (D("0.00"), "Saldada con NC"), (D("3480.00"), "Pendiente"), (D("0.00"), "Cancelada")])
            self.assertEqual((estados[3].aplicado, consultas.saldo("105-01-001"), consultas.saldo(IVA_NC)), (D("0.00"), D("0.00"), D("0.00")))
