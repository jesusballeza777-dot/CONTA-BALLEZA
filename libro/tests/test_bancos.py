"""F04 · Bancos, layout, rectificación y conciliación (M07, M23, M27, M28, M29 · A36 · B-18, B-21, B-24).

Pruebas obligatorias de la ficha:
  · MX-01 completo: banco 37,584.00; V-001 12,000.00; V-002 400.00; G-001 2,900.00; movimientos 47,416.00; saldos 56,900.00.
  · Cobro a V-001 con layout que dice V-002 → C11. Rectificación con layout v2 → 0 pólizas; banco, ventas y 105 sin
    cambio; V-002 → 12,000.00 y V-001 → 400.00. Un auxiliar que intenta aprobarla → R01.
  · F4: dos pagos iguales se conservan; corte repetido, 0 efectos. F5 y F6 de GEN-VOL.
(BBVA 16,334 − 4,640 = 11,694.00 y caja de diciembre V4 en 3,000.00 están en test_bancos_dicv4.py.)
"""
from datetime import date
from decimal import Decimal as D

from django.core.cache import cache
from django.test import TestCase

from libro import bancos, caja, cartera, clasificacion, consultas, periodos, terceros
from libro.bancos import ErrorBanco
from libro.contabilidad import Rechazo, clave_idempotente, contabilizar, huella_propuesta, linea, propuesta
from libro.models import (AclaracionBancaria, Aplicacion, Bitacora, Conciliacion, CorteBancario, CuentaBancaria, DocumentoCartera, FondoCaja,
                          LayoutVersion, MovimientoBancario, Poliza, PolizaLinea, Propuesta, Rectificacion)
from libro.sintetico import MX01_BANCO, SERVICIOS_REGIO, estado_csv, estado_pdf, estado_xlsx

from .base import MIC, PER, SNO, Nucleo, ajustes
from .test_cartera import _control, _ctx, doc, entra, valida
from .test_primera_factura import mx01

BANCO, BANCO_2, CAJA = "102-01-001", "102-01-002", "101-01-000"
SASB, REGIO = "105-01-001", "201-01-001"
VENTAS, IVA_NC, IVA_C, IVA_PEND, IVA_PAG, COMISION, POR_IDENT = ("401-01-000", "209-01-000", "208-01-000", "119-01-000", "118-01-000",
                                                               "601-20-000", "205-99-000")
CORTE = dict(fecha_ini="2026-12-01", fecha_fin="2026-12-07")


def bbva():
    return CuentaBancaria.objects.get(cuenta_id=BANCO)


def mov(mov_id):
    return MovimientoBancario.objects.get(mov_id=mov_id)


def importa(obj, movs=MX01_BANCO, saldo_ini="30000.00", rol="auxiliar", nombre="bbva_2026-12-07.csv", cuenta=BANCO, periodo=PER, empresa=None,
            contenido=None, **kw):
    with _ctx(obj, rol, periodo, empresa):
        cb = CuentaBancaria.objects.get(cuenta_id=cuenta)
        fechas = {k: kw.pop(k) for k in ("fecha_ini", "fecha_fin") if k in kw} or (CORTE if movs is MX01_BANCO else {})
        return bancos.importar_corte(cb, nombre, contenido if contenido is not None else estado_csv(movs, saldo_ini, **fechas, **kw))


def identifica(obj, mov_id, naturaleza, aplicaciones=(), desglose=(), rol="auxiliar", evidencia="Correo del cliente con la relación de pagos",
               periodo=PER, empresa=None, **kw):
    with _ctx(obj, rol, periodo, empresa):
        pares = [(DocumentoCartera.objects.get(folio=f), D(i)) for f, i in aplicaciones]
        return bancos.identificar(mov(mov_id), naturaleza, aplicaciones=pares, desglose=desglose, evidencia=evidencia, **kw)


def publica(obj, prop, rol="auxiliar", periodo=PER, empresa=None):
    """Una propuesta, su huella, una decisión: lo que hace «Validar esta póliza»."""
    with _ctx(obj, rol, periodo, empresa):
        prop = Propuesta.objects.get(pk=prop.pk)
        assert not prop.pendiente, prop.pendiente
        r = contabilizar(prop.contenido, clave_idem=prop.clave_idem, huella_vista=prop.hash, rfc_ruta=(empresa or obj.a).rfc, periodo=periodo)
        _control(obj)
        return r


def saldo(cuenta):
    return consultas.saldo(cuenta)


def mx01_bancos(obj):
    """MX-01 hasta antes del banco: apertura 30,000, V-001 y V-002 de Operadora SASB (12,000 c/u), G-001 de Servicios Regio (5,800)."""
    mx01(obj)
    with _ctx(obj, "contador"):
        clasificacion.cargar_criterios_del_despacho()
        obj.regio_id = terceros.alta_tercero(rfc=SERVICIOS_REGIO[0], nombre="Servicios Regio", roles=("proveedor",)).id
        bancos.alta_cuenta_bancaria(BANCO, "BBVA", "BBVA ···4471", "4471")
        caja.abrir_fondo("CAJA-01", CAJA, "Recepción", "1000.00")
    obj.pz = {}
    for clave in ("V-001", "V-002", "G-001"):
        entra(obj, clave)
        obj.pz[clave] = valida(obj, clave)


def mx01_completo(obj):
    """El corte del 01 al 07/12 y sus cuatro movimientos, cada uno con su layout y su póliza: I-01, E-01, D-04 y E-02."""
    obj.corte = importa(obj)
    obj.pz["MB-01"] = publica(obj, identifica(obj, "MB-01", "cobro", [("V-002", "11600.00")], origen="cliente").propuesta)
    obj.pz["MB-02"] = publica(obj, identifica(obj, "MB-02", "pago", [("G-001", "2900.00")]).propuesta)
    with _ctx(obj):
        r = caja.fondear(FondoCaja.objects.get(clave="CAJA-01"), mov("MB-03"), "Vale de fondo fijo firmado por Recepción")
    obj.pz["MB-03"] = publica(obj, r.propuesta)
    obj.pz["MB-04"] = publica(obj, identifica(obj, "MB-04", "comision", desglose=[(COMISION, "100.00", "Comisión por manejo de cuenta"),
                                                                                 (IVA_PAG, "16.00", "IVA de la comisión")],
                                              evidencia="CFDI de la comisión del banco").propuesta)


def lineas_de(resultado):
    return [(l.cuenta_id, f"{l.debe:.2f}", f"{l.haber:.2f}", l.documento) for l in PolizaLinea.objects.filter(poliza_id=resultado.poliza_id).order_by("renglon")]


@ajustes
class MX01(Nucleo, TestCase):
    """MX-01 completo, del estado original al saldo en libros y al saldo de cada factura."""

    @classmethod
    def setUpTestData(cls):
        mx01_bancos(cls)
        mx01_completo(cls)

    def setUp(self):
        cache.clear()

    def test_mx01_cifras_de_aceptacion(self):
        """Banco 37,584.00; V-001 12,000.00; V-002 400.00; G-001 2,900.00; movimientos 47,416.00; saldos 56,900.00; caja 1,000.00."""
        with _ctx(self):
            self.assertEqual((saldo(BANCO), saldo(CAJA)), (D("37584.00"), D("1000.00")))
            self.assertEqual((doc("V-001").insoluto, doc("V-002").insoluto, doc("G-001").insoluto), (D("12000.00"), D("400.00"), D("2900.00")))
            b = consultas.balanza(PER)
            self.assertEqual((b.debe, b.haber), (D("47416.00"), D("47416.00")))
            self.assertEqual((b.final_d, b.final_a, b.cuadra), (D("56900.00"), D("56900.00"), True))
            self.assertEqual({k: Poliza.objects.get(pk=r.poliza_id).folio for k, r in self.pz.items()},
                             {"V-001": "D-01", "V-002": "D-02", "G-001": "D-03", "MB-01": "I-01", "MB-02": "E-01", "MB-03": "D-04", "MB-04": "E-02"})
            self.assertEqual(lineas_de(self.pz["MB-01"]), [(BANCO, "11600.00", "0.00", "MB-01"), (IVA_NC, "1600.00", "0.00", None),
                                                           (SASB, "0.00", "11600.00", "V-002"), (IVA_C, "0.00", "1600.00", None)])
            self.assertEqual(lineas_de(self.pz["MB-02"]), [(REGIO, "2900.00", "0.00", "G-001"), (IVA_PAG, "400.00", "0.00", None),
                                                           (BANCO, "0.00", "2900.00", "MB-02"), (IVA_PEND, "0.00", "400.00", None)])
            self.assertEqual(lineas_de(self.pz["MB-03"]), [(CAJA, "1000.00", "0.00", None), (BANCO, "0.00", "1000.00", "MB-03")])
            self.assertEqual(lineas_de(self.pz["MB-04"]), [(COMISION, "100.00", "0.00", None), (IVA_PAG, "16.00", "0.00", None),
                                                           (BANCO, "0.00", "116.00", "MB-04")])
            self.assertEqual(self.controles, 7, "RQ-19 se verificó en cada validación")

    def test_corte_guardado_con_su_original_y_su_mapeo(self):
        with _ctx(self):
            c = self.corte.corte
            self.assertEqual((c.corte_id, c.saldo_ini, c.abonos, c.cargos, c.saldo_fin, c.renglones, c.nuevos, c.reconocidos, c.origen),
                             (f"{SNO}|{BANCO}|2026-12-01|2026-12-07", D("30000.00"), D("11600.00"), D("4016.00"), D("37584.00"), 4, 4, 0, "CSV"))
            self.assertEqual((c.mapeo_clave, c.mapeo_version, c.hash_archivo, c.preparo, c.confirmo),
                             ("contrato", 1, c.fuente.huella, self.aux_a.username, self.aux_a.username))
            self.assertEqual(Poliza.objects.get(pk=self.pz["MB-01"].poliza_id).fuente_id, c.fuente_id, "La póliza cita el original bancario")

    def test_conciliacion_de_mx01_sin_partidas(self):
        """B-24 · Banco 37,584.00 − 0.00 + 0.00 = libros 37,584.00; la revisa el contador y queda la fotografía."""
        with _ctx(self):
            c = bancos.conciliar(bbva(), PER)
            self.assertEqual((c["saldo_banco"], c["cheques"], c["depositos"], c["conciliado"], c["libros"], c["diferencia"], c["cuadra"]),
                             (D("37584.00"), D("0.00"), D("0.00"), D("37584.00"), D("37584.00"), D("0.00"), True))
            self.assertEqual((c["n_conciliados"], c["transito"], c["sin_poliza"], c["completo"]), (4, [], [], False))
            with self.assertRaises(ErrorBanco) as cm:
                bancos.marcar_revisada(bbva(), PER)
            self.assertEqual(cm.exception.codigo, "BAN-PERMISO")
        with _ctx(self, "contador"):
            with self.assertRaises(ErrorBanco) as cm:
                bancos.marcar_revisada(bbva(), PER)
            self.assertEqual((cm.exception.codigo, cm.exception.mensaje),
                             ("CON-SALDO", "El último estado de BBVA ···4471 llega al 07/12/2026: falta el estado al 31/12/2026."))
        importa(self, [], "37584.00", fecha_ini="2026-12-08", fecha_fin="2026-12-31", nombre="bbva_sin_movimientos.csv")
        with _ctx(self, "contador"):
            r = bancos.marcar_revisada(bbva(), PER)
            self.assertEqual((r.saldo_banco, r.saldo_libros, r.diferencia, r.revisada_por), (D("37584.00"), D("37584.00"), D("0.00"), self.contador.username))
            self.assertTrue(bancos.conciliar(bbva(), PER)["vigente"])
            self.assertEqual(Bitacora.objects.filter(evento="CONCILIACION_REVISADA").count(), 1)

    # ── C11 · RQ-29 y DEC-32
    def test_cobro_a_v001_cuando_el_layout_dice_v002_es_c11(self):
        """HZ-14 · El folio equivocado cuadraría la balanza y la cuenta 105: sólo el layout lo detiene, antes de publicar."""
        nuevo = [("MB-05", "2026-12-08", "SPEI RECIBIDO OPERADORA SASB", "0", "400.00")]
        importa(self, nuevo, "37584.00", fecha_ini="2026-12-08", fecha_fin="2026-12-08", nombre="bbva_08.csv")
        prop = identifica(self, "MB-05", "cobro", [("V-002", "400.00")]).propuesta
        with _ctx(self):
            d1 = doc("V-001")
            p = cartera.propuesta_de_aplicacion("MB-05", date(2026, 12, 8), BANCO, [(d1, D("400.00"))])
            p["lineas"][0]["documento"] = "MB-05"
            antes = self.conteos()
            with self.assertRaises(Rechazo) as cm:
                contabilizar(p, clave_idem=clave_idempotente(SNO, "COBRO", "otro-intento", 1), huella_vista=huella_propuesta(p), rfc_ruta=SNO, periodo=PER)
            self.assertEqual((cm.exception.codigo, cm.exception.mensaje), ("C05", "MB-05 ya tiene una propuesta preparada (v1): se valida desde su ficha."))
            p["evento"]["origen"] = "MB-05-bis"
            with self.assertRaises(Rechazo) as cm:
                contabilizar(p, clave_idem=clave_idempotente(SNO, "COBRO", "MB-05-bis", 1), huella_vista=huella_propuesta(p), rfc_ruta=SNO, periodo=PER)
            self.assertEqual((cm.exception.codigo, cm.exception.mensaje), ("C11", "No coincide con el layout v1: V-002 por 400.00."))
            self.assertEqual(self.conteos(), antes)
        r = publica(self, prop)
        with _ctx(self):
            self.assertEqual((Poliza.objects.get(pk=r.poliza_id).folio, doc("V-002").insoluto, doc("V-001").insoluto), ("I-02", D("0.00"), D("12000.00")))

    def test_la_poliza_no_puede_contradecir_al_original_bancario(self):
        """DEC-32 · El importe, el sentido y la cuenta del hecho bancario los dice el estado: una póliza distinta es C11."""
        nuevo = [("MB-06", "2026-12-09", "SPEI RECIBIDO OPERADORA SASB", "0", "400.00")]
        importa(self, nuevo, "37584.00", fecha_ini="2026-12-09", fecha_fin="2026-12-09", nombre="bbva_09.csv")
        with _ctx(self):
            p = propuesta("ingreso", date(2026, 12, 9), "Depósito", ("BANCO", "MB-06", 1), [linea(BANCO, debe="500.00", documento="MB-06"),
                                                                                          linea(POR_IDENT, haber="500.00")], evidencia="estado")
            with self.assertRaises(Rechazo) as cm:
                contabilizar(p, clave_idem=clave_idempotente(SNO, "BANCO", "MB-06", 1), huella_vista=huella_propuesta(p), rfc_ruta=SNO, periodo=PER)
            self.assertEqual((cm.exception.codigo, cm.exception.mensaje),
                             ("C11", "No coincide con el original bancario: MB-06 es un abono de 400.00 en BBVA ···4471 y la póliza registra "
                                     "500.00 en 102-01-001 (DEC-32)."))
            # y un movimiento del banco se contabiliza una sola vez, aunque el evento se llame distinto
            p = propuesta("ingreso", date(2026, 12, 4), "Otra vez MB-01", ("BANCO", "MB-01-bis", 1),
                          [linea(BANCO, debe="11600.00", documento="MB-01"), linea(POR_IDENT, haber="11600.00")], evidencia="estado")
            with self.assertRaises(Rechazo) as cm:
                contabilizar(p, clave_idem=clave_idempotente(SNO, "BANCO", "MB-01-bis", 1), huella_vista=huella_propuesta(p), rfc_ruta=SNO, periodo=PER)
            self.assertEqual((cm.exception.codigo, cm.exception.mensaje), ("C11", "MB-01 ya está en libros: I-01."))

    def test_layout_que_contradice_al_original_se_rechaza(self):
        """M23 · Σ aplicaciones ≠ importe → rechazo con la diferencia; un abono no es un pago; sin evidencia no hay confirmación."""
        nuevo = [("MB-07", "2026-12-10", "DEPOSITO EN EFECTIVO", "0", "500.00")]
        importa(self, nuevo, "37584.00", fecha_ini="2026-12-10", fecha_fin="2026-12-10", nombre="bbva_10.csv")
        casos = [
            (dict(naturaleza="cobro", aplicaciones=[("V-002", "300.00")]), "LAY-SUMA",
             "Las aplicaciones suman 300.00 y el movimiento MB-07 es de 500.00 (diferencia 200.00)."),
            (dict(naturaleza="pago", aplicaciones=[("G-001", "500.00")]), "LAY-NATURALEZA",
             "MB-07 es un abono de 500.00: no puede ser «pago a proveedores». El original gobierna el hecho bancario (DEC-32)."),
            (dict(naturaleza="cobro", aplicaciones=[("V-002", "500.00")]), "LAY-SALDO",
             "V-002 tiene saldo 400.00: no alcanza para 500.00. El excedente se identifica aparte (anticipo o saldo a favor), con soporte."),
            (dict(naturaleza="cobro", aplicaciones=[("V-002", "400.00")], evidencia=" "), "LAY-DATOS",
             "El layout necesita la evidencia de quién lo indicó (correo, ficha, contrato, CFDI)."),
            (dict(naturaleza="cobro", aplicaciones=[("G-001", "500.00")]), "LAY-DOCUMENTO", "Un cobro se aplica a facturas de clientes."),
            (dict(naturaleza="pendiente"), "LAY-PERMISO", "Llevar un movimiento a «por identificar» (205-99) lo aprueba el contador."),
        ]
        for kw, codigo, mensaje in casos:
            with self.subTest(codigo=codigo):
                nat = kw.pop("naturaleza")
                with self.assertRaises(ErrorBanco) as cm:
                    identifica(self, "MB-07", nat, **kw)
                self.assertEqual((cm.exception.codigo, cm.exception.mensaje), (codigo, mensaje))
        with _ctx(self, "socio"):
            with self.assertRaises(ErrorBanco) as cm:
                bancos.identificar(mov("MB-07"), "otro", desglose=[(POR_IDENT, "500.00", "")], evidencia="x")
            self.assertEqual(cm.exception.codigo, "BAN-PERMISO")
            self.assertEqual(LayoutVersion.objects.filter(mov_id="MB-07").count(), 0)
            self.assertEqual(Propuesta.objects.filter(evento_origen="MB-07").count(), 0)

    # ── F04.4 · Rectificación (DEC-31 · RQ-30 · A36) y F5 de GEN-VOL
    def _v2(self, folio="V-001"):
        return identifica(self, "MB-01", "cobro", [(folio, "11600.00")], evidencia="El cliente corrige el folio en el layout v2", origen="cliente")

    def _foto(self):
        return (Poliza.objects.count(), PolizaLinea.objects.count(), saldo(BANCO), saldo(VENTAS), saldo(SASB), saldo(IVA_C), saldo(IVA_NC))

    def test_rectificacion_con_layout_v2_sin_poliza(self):
        """A36 · Tras rectificar con el layout v2: 0 pólizas nuevas; banco 37,584.00, ventas 20,689.66 y cuenta 105 en 12,400.00
        sin cambio; V-002 vuelve a 12,000.00 y V-001 queda en 400.00. El evento guarda quién, motivo, versiones y huella."""
        r = self._v2()
        rect = r.rectificacion
        self.assertIsNone(r.propuesta)
        self.assertEqual((rect.clase, rect.estado, rect.layout_anterior, rect.layout_nuevo, rect.mov_id), ("evento", "pendiente", 1, 2, "MB-01"))
        with _ctx(self):
            sasb = doc("V-001").tercero
            self.assertEqual(rect.poliza.folio, "I-01")
            self.assertEqual(rect.detalle["de"], [dict(documento_id=doc("V-002").id, folio="V-002", importe="11600.00", iva="1600.00")])
            self.assertEqual(rect.detalle["a"], [dict(documento_id=doc("V-001").id, folio="V-001", importe="11600.00")])
            # mientras no se apruebe, la diferencia está a la vista (regla 7) y el periodo no se cierra (RQ-29 al cerrar)
            e = cartera.estado_de_cuenta(sasb, "CXC", date(2026, 12, 31))
            self.assertEqual((e["coincide_layout"], e["layout"]), (False, ["MB-01: la póliza I-01 usó el layout v1 y el vigente es v2"]))
            self.assertEqual(bancos.verificar_layout(PER), ["MB-01: I-01 aplicó a V-002 11,600.00 y el layout v2 dice V-001 11,600.00"])
            ficha = bancos.ficha_rectificacion(rect)
            self.assertEqual([(x["doc"].folio, x["antes"], x["despues"]) for x in ficha["efecto"]],
                             [("V-002", D("400.00"), D("12000.00")), ("V-001", D("12000.00"), D("400.00"))])
            self.assertIsNone(ficha["contenido"])
            antes = self._foto()
            n_apl = Aplicacion.objects.count()
            with self.assertRaises(Rechazo) as cm:                                  # R01 · la aprueba el contador
                bancos.aprobar_rectificacion(rect, "x", ficha["huella"], SNO)
            self.assertEqual((cm.exception.codigo, cm.exception.mensaje),
                             ("R01", "La rectificación de una aplicación publicada la aprueba el contador."))
            self.assertEqual((self._foto(), Aplicacion.objects.count(), doc("V-002").insoluto), (antes, n_apl, D("400.00")))
        with _ctx(self, "contador"):
            with self.assertRaises(periodos.ErrorPeriodo) as cm:
                periodos.cerrar_periodo(PER, "Cierre de diciembre")
            self.assertEqual(cm.exception.codigo, "C11")
            self.assertIn("MB-01: I-01 aplicó a V-002 11,600.00 y el layout v2 dice V-001 11,600.00", cm.exception.mensaje)
            with self.assertRaises(Rechazo) as cm:
                bancos.aprobar_rectificacion(rect, "El cliente corrige el folio", "0" * 64, SNO)
            self.assertEqual(cm.exception.codigo, "C12")
            with self.assertRaises(Rechazo) as cm:
                bancos.aprobar_rectificacion(rect, "  ", ficha["huella"], SNO)
            self.assertEqual(cm.exception.codigo, "C12")
            rect, pol = bancos.aprobar_rectificacion(rect, "El cliente corrige el folio en layout v2", ficha["huella"], SNO)
            self.assertIsNone(pol)
            self.assertEqual(self._foto(), antes, "0 pólizas nuevas: banco, ventas y cuenta 105 sin cambio")
            self.assertEqual((saldo(BANCO), -saldo(VENTAS), saldo(SASB)), (D("37584.00"), D("20689.66"), D("12400.00")))
            self.assertEqual((doc("V-002").insoluto, doc("V-001").insoluto), (D("12000.00"), D("400.00")))
            self.assertEqual((doc("V-002").iva_pendiente, doc("V-001").iva_pendiente), (D("1655.17"), D("55.17")))
            self.assertEqual((rect.estado, rect.aprobada_por, rect.motivo, rect.huella, rect.poliza_ajuste_id),
                             ("aprobada", self.contador.username, "El cliente corrige el folio en layout v2", ficha["huella"], None))
            b = Bitacora.objects.filter(evento="RECTIFICA_APLICACION").get()
            self.assertEqual((b.usuario, b.detalle["mov"], b.detalle["layout_anterior"], b.detalle["layout_nuevo"], b.detalle["polizas_nuevas"],
                              b.detalle["de"], b.detalle["a"], b.detalle["huella"], b.detalle["motivo"]),
                             (self.contador.username, "MB-01", 1, 2, 0, [["V-002", "11600.00"]], [["V-001", "11600.00"]], ficha["huella"],
                              "El cliente corrige el folio en layout v2"))
            # el submayor quedó como si el cobro siempre hubiera sido de V-001: la v1 se conserva, revertida
            filas = [(a.documento.folio, a.clase, a.importe, a.iva_trasladado, a.layout_version, a.poliza.folio, a.fecha_efecto)
                     for a in Aplicacion.objects.filter(rectificacion=rect).select_related("documento", "poliza").order_by("id")]
            self.assertEqual(filas, [("V-002", "rectificacion", D("-11600.00"), D("-1600.00"), None, "I-01", date(2026, 12, 4)),
                                     ("V-001", "cobro", D("11600.00"), D("1600.00"), 2, "I-01", date(2026, 12, 4))])
            self.assertEqual((cartera.saldo_a(doc("V-001"), date(2026, 12, 4)), cartera.saldo_a(doc("V-002"), date(2026, 12, 31))),
                             (D("400.00"), D("12000.00")))
            e = cartera.estado_de_cuenta(sasb, "CXC", date(2026, 12, 31))
            self.assertEqual((e["coincide"], e["saldo"], bancos.verificar_layout(PER)), (True, D("12400.00"), []))
            _control(self)
            # repetir la aprobación no duplica el efecto (V-36)
            n_apl = Aplicacion.objects.count()
            bancos.aprobar_rectificacion(rect, "otra vez", ficha["huella"], SNO)
            self.assertEqual((Aplicacion.objects.count(), Bitacora.objects.filter(evento="RECTIFICA_APLICACION").count()), (n_apl, 1))
            self.assertEqual(periodos.cerrar_periodo(PER, "Cierre de diciembre"), 7)

    def _otra_factura(self, folio, total, iva, tercero=None):
        """Otra factura de venta (provisión directa): del mismo cliente o de uno nuevo con su propia subcuenta."""
        with _ctx(self, "contador"):
            if tercero is None:
                t, cuenta = doc("V-001").tercero, SASB
            else:
                t = terceros.alta_tercero(rfc=tercero[0], nombre=tercero[1], roles=("cliente",))
                cuenta = t.roles.get(rol="cliente").subcuenta_id
            base = D(total) - D(iva)
            p = propuesta("diario", date(2026, 12, 3), f"{folio} (PPD)", ("PROVISION", f"uuid-{folio}", 1, folio),
                          [linea(cuenta, debe=total, documento=folio), linea(VENTAS, haber=f"{base:.2f}")] + ([linea(IVA_NC, haber=iva)] if D(iva) else []),
                          evidencia="CFDI de la venta", altas=[dict(tipo="CXC", folio=folio, tercero_id=t.id, cuenta=cuenta, total=total, iva=iva)])
            contabilizar(p, clave_idem=clave_idempotente(SNO, "PROVISION", folio, 1), huella_vista=huella_propuesta(p), rfc_ruta=SNO, periodo=PER)
            return cuenta

    def test_rectificacion_a_otro_tercero_es_poliza_de_reclasificacion(self):
        """A36 · Otro tercero o subcuenta → póliza de reclasificación del contador: 105-01-B / 105-01-A. El banco no se toca (RQ-30)."""
        otra = self._otra_factura("V-900", "12000.00", "1655.17", ("MVA150909HJ2", "Mercados del Valle"))
        rect = self._v2("V-900").rectificacion
        self.assertEqual((rect.clase, otra), ("reclasificacion", "105-01-002"))
        with _ctx(self):
            ficha = bancos.ficha_rectificacion(rect)
            self.assertEqual([(l["cuenta"], str(l.get("debe") or "0.00"), str(l.get("haber") or "0.00"), l.get("documento")) for l in ficha["contenido"]["lineas"]],
                             [(SASB, "11600.00", "0.00", "V-002"), (otra, "0.00", "11600.00", "V-900")])
            with self.assertRaises(Rechazo) as cm:
                bancos.aprobar_rectificacion(rect, "El cliente corrige", ficha["huella"], SNO)
            self.assertEqual(cm.exception.codigo, "R01")
        with _ctx(self, "contador"):
            antes = (saldo(BANCO), saldo(VENTAS), Poliza.objects.count())
            rect, res = bancos.aprobar_rectificacion(rect, "El depósito era de Mercados del Valle (correo del 12/12)", ficha["huella"], SNO)
            pol = Poliza.objects.get(pk=res.poliza_id)
            self.assertEqual((pol.folio, pol.tipo, pol.fecha_economica, pol.evidencia, rect.estado, rect.poliza_ajuste_id),
                             ("D-06", "diario", date(2026, 12, 4), "El depósito era de Mercados del Valle (correo del 12/12)", "aprobada", pol.id))
            self.assertEqual((saldo(BANCO), saldo(VENTAS), Poliza.objects.count()), (antes[0], antes[1], antes[2] + 1))
            self.assertEqual((saldo(SASB), saldo(otra), doc("V-002").insoluto, doc("V-900").insoluto, doc("V-900").iva_pendiente),
                             (D("24000.00"), D("400.00"), D("12000.00"), D("400.00"), D("55.17")))
            self.assertFalse(PolizaLinea.objects.filter(poliza=pol, cuenta_id=BANCO).exists())
            self.assertEqual(bancos.verificar_layout(PER), [])
            _control(self)
            b = Bitacora.objects.filter(evento="RECTIFICA_APLICACION").get()
            self.assertEqual((b.detalle["clase"], b.detalle["poliza"], b.detalle["de"], b.detalle["a"]),
                             ("reclasificacion", "D-06", [["V-002", "11600.00"]], [["V-900", "11600.00"]]))
            # y la póliza de una rectificación aprobada no se revierte: la siguiente versión del layout la corrige
            from libro.contabilidad import proponer_contrapartida
            p = proponer_contrapartida(pol, date(2026, 12, 20), "prueba")
            with self.assertRaises(Rechazo) as cm:
                contabilizar(p, clave_idem=clave_idempotente(SNO, "REVERSION", pol.id, 1), huella_vista=huella_propuesta(p), rfc_ruta=SNO, periodo=PER)
            self.assertEqual(cm.exception.codigo, "C10")

    def test_rectificacion_que_cambia_el_iva_es_poliza_de_ajuste(self):
        """A36 · Mismo tercero y cuenta, otra proporción de IVA → póliza del contador: 208 y 209 por la diferencia."""
        self._otra_factura("V-901", "11600.00", "0.00")
        rect = self._v2("V-901").rectificacion
        self.assertEqual(rect.clase, "reclasificacion")
        with _ctx(self, "contador"):
            ficha = bancos.ficha_rectificacion(rect)
            self.assertEqual(sorted((l["cuenta"], str(l.get("debe") or "0.00"), str(l.get("haber") or "0.00"), l.get("documento")) for l in ficha["contenido"]["lineas"]),
                             sorted([(SASB, "11600.00", "0.00", "V-002"), (IVA_C, "1600.00", "0.00", None), (SASB, "0.00", "11600.00", "V-901"),
                                     (IVA_NC, "0.00", "1600.00", None)]))
            antes = (saldo(BANCO), saldo(VENTAS), saldo(SASB))
            bancos.aprobar_rectificacion(rect, "El cobro era de la venta a tasa 0%", ficha["huella"], SNO)
            self.assertEqual((saldo(BANCO), saldo(VENTAS), saldo(SASB)), antes)
            self.assertEqual((doc("V-002").insoluto, doc("V-002").iva_pendiente, doc("V-901").insoluto, -saldo(IVA_C), -saldo(IVA_NC)),
                             (D("12000.00"), D("1655.17"), D("0.00"), D("0.00"), D("3310.34")))
            _control(self)

    def test_rectificacion_sin_saldo_en_el_destino_es_r03(self):
        rect = self._v2().rectificacion
        nuevo = [("MB-05", "2026-12-08", "SPEI RECIBIDO OPERADORA SASB", "0", "12000.00")]
        importa(self, nuevo, "37584.00", fecha_ini="2026-12-08", fecha_fin="2026-12-08", nombre="bbva_08.csv")
        publica(self, identifica(self, "MB-05", "cobro", [("V-001", "12000.00")]).propuesta)
        with _ctx(self, "contador"):
            ficha = bancos.ficha_rectificacion(rect)
            antes = Aplicacion.objects.count()
            with self.assertRaises(Rechazo) as cm:
                bancos.aprobar_rectificacion(rect, "El cliente corrige el folio", ficha["huella"], SNO)
            self.assertEqual((cm.exception.codigo, cm.exception.mensaje), ("R03", "V-001 no tiene saldo suficiente: 0.00 < 11,600.00."))
            self.assertEqual((Aplicacion.objects.count(), Rectificacion.objects.get(pk=rect.pk).estado), (antes, "pendiente"))
        # una versión más reciente del layout sustituye a la rectificación pendiente
        r3 = identifica(self, "MB-01", "cobro", [("V-002", "11600.00")], evidencia="El cliente confirma que sí era V-002")
        with _ctx(self):
            self.assertIsNone(r3.rectificacion, "v3 dice lo mismo que lo publicado: nada que rectificar")
            self.assertEqual(Rectificacion.objects.get(pk=rect.pk).estado, "sustituida")

    def test_rectificacion_en_periodo_cerrado(self):
        """A36 · Periodo cerrado: reapertura (DEC-40) o efecto en el periodo actual, que decide el contador."""
        with _ctx(self, "contador"):
            periodos.cerrar_periodo(PER, "Cierre de diciembre")
        rect = self._v2().rectificacion
        with _ctx(self, "contador", "2027-01"):
            ficha = bancos.ficha_rectificacion(rect)
            with self.assertRaises(Rechazo) as cm:
                bancos.aprobar_rectificacion(rect, "Layout v2 del cliente", ficha["huella"], SNO)
            self.assertEqual(cm.exception.codigo, "C03")
            rect, _ = bancos.aprobar_rectificacion(rect, "Layout v2 del cliente", ficha["huella"], SNO, en_periodo_actual=date(2027, 1, 12))
            self.assertEqual(rect.estado, "aprobada")
            # el estado de cuenta al 31/12 conserva lo que se publicó; el efecto es de enero (v1 preservada, trazable)
            self.assertEqual((cartera.saldo_a(doc("V-002"), date(2026, 12, 31)), cartera.saldo_a(doc("V-002"), date(2027, 1, 12)),
                              cartera.saldo_a(doc("V-001"), date(2026, 12, 31)), cartera.saldo_a(doc("V-001"), date(2027, 1, 12))),
                             (D("400.00"), D("12000.00"), D("12000.00"), D("400.00")))

    # ── F04.2 · Cotejo y deduplicación (V-38 · F4 de GEN-VOL)
    def test_corte_repetido_cero_efectos(self):
        with _ctx(self):
            antes = (CorteBancario.objects.count(), MovimientoBancario.objects.count(), Propuesta.objects.count(), Poliza.objects.count())
        r = importa(self)
        with _ctx(self):
            self.assertEqual((r.nuevo, r.nuevos, r.corte.id), (False, 0, self.corte.corte.id))
            self.assertEqual((CorteBancario.objects.count(), MovimientoBancario.objects.count(), Propuesta.objects.count(), Poliza.objects.count()), antes)
            self.assertEqual(Bitacora.objects.filter(evento="CORTE_REPETIDO").latest("id").detalle["efectos"], 0)

    def test_corte_traslapado_reconoce_por_id(self):
        """El mismo renglón en un segundo corte se reconoce por su ID: no nace otro movimiento ni otra póliza."""
        movs = MX01_BANCO + [("MB-05", "2026-12-09", "SPEI RECIBIDO OPERADORA SASB", "0", "400.00")]
        r = importa(self, movs, "30000.00", fecha_ini="2026-12-01", fecha_fin="2026-12-10", nombre="bbva_al_10.csv")
        with _ctx(self):
            self.assertEqual((r.nuevo, r.nuevos, r.reconocidos, r.corte.saldo_fin), (True, 1, 4, D("37984.00")))
            self.assertEqual((MovimientoBancario.objects.count(), mov("MB-01").corte_id), (5, self.corte.corte.id))
            self.assertEqual([f["estado"] for f in bancos.movimientos(bbva(), PER)], ["contabilizado"] * 4 + ["sin_identificar"])
            c = bancos.conciliar(bbva(), PER)
            self.assertEqual((c["diferencia"], [x["mov"].mov_id for x in c["sin_poliza"]], c["cuadra"]), (D("400.00"), ["MB-05"], False))
        # un ID conocido con otros datos contradice al original: no entra nada
        malos = [("MB-01", "2026-12-04", "SPEI RECIBIDO", "0", "11000.00")]
        with self.assertRaises(ErrorBanco) as cm:
            importa(self, malos, "0.00", fecha_ini="2026-12-04", fecha_fin="2026-12-04", nombre="otro.csv")
        self.assertEqual(cm.exception.codigo, "BAN-DUP")

    def test_renglon_faltante_rechaza_todo_el_corte(self):
        """V-38 · saldo inicial + abonos − cargos ≠ saldo final: el corte no entra y el rechazo queda a la vista."""
        movs = [("MB-10", "2026-12-08", "DEPOSITO", "0", "1000.00"), ("MB-11", "2026-12-08", "RETIRO", "250.00", "0")]
        contenido = estado_csv(movs, "37584.00", saldo_fin="38534.00", fecha_ini="2026-12-08", fecha_fin="2026-12-08", saldos=False)
        with self.assertRaises(ErrorBanco) as cm:
            importa(self, contenido=contenido, nombre="incompleto.csv")
        self.assertEqual((cm.exception.codigo, cm.exception.mensaje),
                         ("BAN-SALDO", "El corte no cuadra: saldo inicial 37,584.00 + abonos − cargos = 38,334.00; el estado dice 38,534.00 "
                                       "(diferencia 200.00). Falta o sobra un renglón: no se importó nada (V-38)."))
        with _ctx(self):
            self.assertEqual((MovimientoBancario.objects.filter(mov_id__in=["MB-10", "MB-11"]).count(), CorteBancario.objects.count()), (0, 1))
            b = Bitacora.objects.filter(evento="CORTE_RECHAZADO").latest("id")
            self.assertEqual((b.detalle["codigo"], b.detalle["archivo"]), ("BAN-SALDO", "incompleto.csv"))
        # con saldo corrido, el rechazo dice dónde se rompe
        lineas = estado_csv(movs, "37584.00", fecha_ini="2026-12-08", fecha_fin="2026-12-08").decode().splitlines()
        del lineas[-1]                                                               # falta el retiro de 250.00
        with self.assertRaises(ErrorBanco) as cm:
            importa(self, contenido=("\n".join(lineas) + "\n").encode(), nombre="incompleto2.csv")
        self.assertEqual(cm.exception.codigo, "BAN-SALDO")
        self.assertIn("(diferencia 250.00)", cm.exception.mensaje)

    def test_f4_dos_pagos_iguales_se_conservan(self):
        """F4 · Dos pagos idénticos el mismo día son dos movimientos; el corte traslapado los reconoce, con o sin ID del banco."""
        iguales = [("", "2026-12-08", "SPEI ENVIADO P-17", "5800.00", "0"), ("", "2026-12-08", "SPEI ENVIADO P-17", "5800.00", "0")]
        r = importa(self, iguales, "37584.00", fecha_ini="2026-12-08", fecha_fin="2026-12-08", nombre="bbva_08.csv", ids=False, saldos=False)
        with _ctx(self):
            ids = list(MovimientoBancario.objects.filter(fecha_op=date(2026, 12, 8)).values_list("mov_id", flat=True))
            self.assertEqual((r.nuevos, len(ids), len(set(ids)), all(i.startswith("H-") for i in ids)), (2, 2, 2, True))
        mas = iguales + [("", "2026-12-09", "COMISION", "10.00", "0")]
        r = importa(self, mas, "37584.00", fecha_ini="2026-12-08", fecha_fin="2026-12-09", nombre="bbva_08_09.csv", ids=False, saldos=False)
        with _ctx(self):
            self.assertEqual((r.nuevos, r.reconocidos, MovimientoBancario.objects.filter(fecha_op=date(2026, 12, 8)).count()), (1, 2, 2))
        # con ID del banco: MB-0142 y MB-0143 son dos pagos y cada uno liquida su factura
        with _ctx(self, "contador"):
            for folio in ("C-141", "C-142"):
                p = propuesta("diario", date(2026, 12, 3), f"{folio} (PPD)", ("PROVISION", f"uuid-{folio}", 1, folio),
                              [linea("601-09-000", debe="5000.00"), linea(IVA_PEND, debe="800.00"), linea(REGIO, haber="5800.00", documento=folio)],
                              evidencia="CFDI", altas=[dict(tipo="CXP", folio=folio, tercero_id=self.regio_id, cuenta=REGIO, total="5800.00", iva="800.00")])
                contabilizar(p, clave_idem=clave_idempotente(SNO, "PROVISION", folio, 1), huella_vista=huella_propuesta(p), rfc_ruta=SNO, periodo=PER)
            n = Poliza.objects.count()
        pagos = [("MB-0142", "2026-12-10", "SPEI ENVIADO SERVICIOS REGIO", "5800.00", "0"), ("MB-0143", "2026-12-10", "SPEI ENVIADO SERVICIOS REGIO", "5800.00", "0")]
        importa(self, pagos, "25974.00", fecha_ini="2026-12-10", fecha_fin="2026-12-10", nombre="bbva_10.csv")
        publica(self, identifica(self, "MB-0142", "pago", [("C-141", "5800.00")]).propuesta)
        publica(self, identifica(self, "MB-0143", "pago", [("C-142", "5800.00")]).propuesta)
        r = importa(self, pagos, "25974.00", fecha_ini="2026-12-10", fecha_fin="2026-12-11", nombre="bbva_10_11.csv")
        with _ctx(self):
            self.assertEqual((doc("C-141").insoluto + doc("C-142").insoluto, Poliza.objects.count() - n, r.nuevos, r.reconocidos),
                             (D("0.00"), 2, 0, 2))

    def test_f6_residual_de_un_centavo_visible(self):
        """F6 · V-073 por 11,600.01 y cobro de 11,600.00: se aplica lo cobrado y el centavo queda a la vista; no se cancela solo."""
        self._otra_factura("V-073", "11600.01", "1600.00")
        importa(self, [("MB-0250", "2026-12-09", "SPEI RECIBIDO OPERADORA SASB", "0", "11600.00")], "37584.00", fecha_ini="2026-12-09",
                fecha_fin="2026-12-09", nombre="bbva_09.csv")
        with self.assertRaises(ErrorBanco) as cm:
            identifica(self, "MB-0250", "cobro", [("V-073", "11600.01")])
        self.assertEqual(cm.exception.codigo, "LAY-SUMA")
        publica(self, identifica(self, "MB-0250", "cobro", [("V-073", "11600.00")]).propuesta)
        with _ctx(self):
            d = doc("V-073")
            self.assertEqual((d.insoluto, d.iva_pendiente), (D("0.01"), D("0.00")))
            f = next(x for x in cartera.filas("CXC", date(2026, 12, 31)) if x.doc.folio == "V-073")
            self.assertEqual((f.saldo, f.abierto, f.estado_financiero), (D("0.01"), True, "Parcial"))

    def test_corte_sin_movimientos_solo_si_el_saldo_no_cambia(self):
        with self.assertRaises(ErrorBanco) as cm:
            importa(self, [], "37584.00", saldo_fin="37000.00", fecha_ini="2026-12-08", fecha_fin="2026-12-08", nombre="vacio.csv")
        self.assertEqual((cm.exception.codigo, cm.exception.mensaje),
                         ("BAN-SALDO", "Un corte sin movimientos sólo se acepta si su saldo no cambia: inicial 37,584.00, final 37,000.00."))
        r = importa(self, [], "37584.00", fecha_ini="2026-12-08", fecha_fin="2026-12-08", nombre="vacio.csv")
        with _ctx(self):
            self.assertEqual((r.nuevo, r.corte.renglones, r.corte.fuente.nombre), (True, 0, "vacio.csv"))

    def test_estado_de_otra_empresa_o_de_otra_cuenta_no_entra(self):
        for meta, codigo in (((("rfc", MIC),), "BAN-RFC"), ((("cuenta", "9999"),), "BAN-CUENTA")):
            with self.assertRaises(ErrorBanco) as cm:
                importa(self, [("X-1", "2026-12-08", "DEPOSITO", "0", "1.00")], "37584.00", fecha_ini="2026-12-08", fecha_fin="2026-12-08",
                        nombre="ajeno.csv", meta=meta)
            self.assertEqual(cm.exception.codigo, codigo)
        with self.assertRaises(ErrorBanco) as cm:
            importa(self, rol="socio")
        self.assertEqual(cm.exception.codigo, "BAN-PERMISO")
        with _ctx(self, empresa=self.b):
            self.assertEqual((MovimientoBancario.objects.count(), CuentaBancaria.objects.count()), (0, 0), "DEC-19: la otra empresa no ve nada")
