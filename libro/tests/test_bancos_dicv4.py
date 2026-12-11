"""F04 · Diciembre de la V4, corregido (biblia §15.4 · laboratorio DIC-V4), por el camino real: dos estados bancarios, una
tarjeta, caja chica, préstamo del socio, anticipo, traspaso, depósito sin identificar y un cheque en tránsito.

Aceptación de la ficha: BBVA 16,334 − 4,640 en tránsito = 11,694.00 y caja chica en 3,000.00. Además, las cifras del
laboratorio: 30 pólizas, movimientos 179,077.04, balanza 134,180.00, CxC 17,200.00, CxP 4,760.00, A-101 5,600.00,
A-105 11,600.00, R-322 1,280.00, Banorte 57,660.00, tarjeta 0.00, anticipo 0.00, IVA cobrado del mes 3,947.59, IVA
acreditable pagado del mes 1,591.45 y el IVA del cheque en tránsito, 640.00, todavía en 119 (DEC-25).
"""
from datetime import date
from decimal import Decimal as D

from django.core.cache import cache
from django.test import TestCase

from despacho import reloj
from libro import bancos, caja, cartera, catalogo, clasificacion, consultas, terceros
from libro.bancos import ErrorBanco
from libro.contabilidad import clave_idempotente, contabilizar, huella_propuesta, linea, propuesta
from libro.models import (AclaracionBancaria, Aplicacion, CuentaBancaria, DocumentoCartera, FondoCaja, MovimientoBancario, PartidaTransito,
                          Poliza, PolizaLinea, Prestamo, Propuesta, Tercero)
from libro.sintetico import CLAVE_ANTICIPO, NOMBRES, concepto, uuid_sintetico, xml_cfdi

from .base import MIC, PER, Nucleo, ajustes
from .test_bancos import identifica, importa, mov, publica
from .test_cartera import _control, _ctx, doc, entra, valida
from .test_primera_factura import mx01

ENE = "2027-01"
BB, BN, CJ, TDC = "102-01-001", "102-01-002", "101-01-000", "205-06-001"
G, E, T, S, R, F = "105-01-001", "105-01-002", "105-01-003", "201-01-001", "201-01-002", "201-01-003"
V, NC, I9, I8, A8, A9, ANT, SOCIO = "401-01-000", "402-01-000", "209-01-000", "208-01-000", "118-01-000", "119-01-000", "206-01-001", "205-02-001"
TES = ("TES120417QA8", "TALLERES ESCOBEDO")
YO = (MIC, NOMBRES[MIC])
u = lambda ref: uuid_sintetico(f"DIC-V4/{ref}")                                                      # noqa: E731
CFDI = {
    "AN-01": ("AN-01.xml", xml_cfdi(uuid=u("AN-01"), emisor=YO, receptor=TES, fecha="2026-12-09T10:00:00", serie="AN", folio="01", metodo="PUE",
                                    forma="03", conceptos=[concepto("Anticipo del bien o servicio", "10000.00", clave=CLAVE_ANTICIPO, unidad="ACT")])),
    "A-105": ("A-105.xml", xml_cfdi(uuid=u("A-105"), emisor=YO, receptor=TES, fecha="2026-12-18T10:00:00", serie="A", folio="105",
                                    relacionados=[("07", u("AN-01"))], conceptos=[concepto("Mantenimiento mayor a prensas", "20000.00")])),
    "EG-01": ("EG-01.xml", xml_cfdi(uuid=u("EG-01"), emisor=YO, receptor=TES, fecha="2026-12-18T10:05:00", serie="EG", folio="01", tipo="E",
                                    metodo="PUE", forma="30", relacionados=[("07", u("A-105"))],
                                    conceptos=[concepto("Aplicación de anticipo", "10000.00", clave=CLAVE_ANTICIPO, unidad="ACT")])),
}
BBVA = [("M-0101", "2026-12-02", "RETIRO FONDO FIJO DE CAJA", "3000.00", "0"), ("M-0102", "2026-12-04", "SPEI RECIBIDO ENVASES PLASTICOS", "0", "8700.00"),
        ("M-0104", "2026-12-09", "SPEI RECIBIDO TALLERES ESCOBEDO ANTICIPO", "0", "11600.00"),
        ("M-0105", "2026-12-10", "SPEI RECIBIDO GRUPO ACERERO", "0", "6000.00"), ("M-0203", "2026-12-12", "SPEI ENVIADO REFACCIONES IND", "8000.00", "0"),
        ("M-0204", "2026-12-15", "TRASPASO A BANORTE 8830", "5000.00", "0"), ("M-0205", "2026-12-17", "PAGO REFERENCIADO SAT", "3100.00", "0"),
        ("M-0206", "2026-12-22", "RETIRO REPOSICION CAJA", "698.00", "0"), ("M-0207", "2026-12-26", "PAGO TARJETA 9015", "2190.00", "0"),
        ("M-0209", "2026-12-31", "COMISION MAS IVA", "290.00", "0")]
BANORTE = [("N-0101", "2026-12-03", "DEPOSITO SOCIO CONTRATO P-01", "0", "50000.00"), ("N-0103", "2026-12-05", "SPEI RECIBIDO TALLERES ESCOBEDO", "0", "2320.00"),
           ("N-0202", "2026-12-11", "SPEI ENVIADO FERRETERIA LINCOLN", "1160.00", "0"), ("N-0204", "2026-12-15", "TRASPASO DE BBVA 4471", "0", "5000.00"),
           ("N-0106", "2026-12-29", "DEPOSITO EN EFECTIVO SIN REFERENCIA", "0", "1500.00")]
TARJETA = [("T-01", "2026-12-05", "GASOLINERA G-5521", "1160.00", "0"), ("T-02", "2026-12-12", "SOFTWARE SW-901", "580.00", "0"),
           ("T-03", "2026-12-19", "RESTAURANTE", "450.00", "0"), ("T-04", "2026-12-26", "SU PAGO GRACIAS", "0", "2190.00")]
DIC = dict(fecha_ini="2026-12-01", fecha_fin="2026-12-31")


def _directa(obj, fecha, concepto_, evento, lineas, rol="auxiliar", **extra):
    """Una póliza con su decisión (para las provisiones: el camino del CFDI ya se probó en F03 y F03A)."""
    with _ctx(obj, rol, PER, obj.b):
        p = propuesta("diario" if evento[0] != "APERTURA" else "apertura", fecha, concepto_, evento, lineas, evidencia="CFDI o balanza firmada", **extra)
        r = contabilizar(p, clave_idem=clave_idempotente(MIC, evento[0], evento[1], 1), huella_vista=huella_propuesta(p), rfc_ruta=MIC, periodo=PER)
        _control(obj)
        return r


def _venta(obj, folio, tercero_id, cuenta, total, iva, dia, metodo="PPD"):
    base = D(total) - D(iva)
    return _directa(obj, date(2026, 12, dia), f"{folio} {metodo}", ("PROVISION", f"uuid-{folio}", 1, folio),
                    [linea(cuenta, debe=total, documento=folio), linea(V, haber=f"{base:.2f}"), linea(I9, haber=iva)],
                    altas=[dict(tipo="CXC", folio=folio, tercero_id=tercero_id, cuenta=cuenta, total=total, iva=iva, metodo=metodo)])


def _compra(obj, folio, tercero_id, cuenta, gasto, total, iva, dia, metodo="PPD"):
    base = D(total) - D(iva)
    return _directa(obj, date(2026, 12, dia), f"{folio} {metodo}", ("PROVISION", f"uuid-{folio}", 1, folio),
                    [linea(gasto, debe=f"{base:.2f}"), linea(A9, debe=iva), linea(cuenta, haber=total, documento=folio)],
                    altas=[dict(tipo="CXP", folio=folio, tercero_id=tercero_id, cuenta=cuenta, total=total, iva=iva, metodo=metodo)])


def dicv4(obj):
    mx01(obj)
    b = obj.b
    with _ctx(obj, "contador", PER, b):
        clasificacion.cargar_criterios_del_despacho()
        t = {}
        for clave, rfc, nombre, rol in (("GAN", "GAN100101AA1", "Grupo Acerero del Norte", "cliente"), ("EPA", "EPA110202BB2", "Envases Plásticos Apodaca", "cliente"),
                                        ("TES", TES[0], "Talleres Escobedo", "cliente"), ("STM", "STM120303CC3", "Suministros Técnicos Mitras", "proveedor"),
                                        ("RIG", "RIG130404DD4", "Refacciones Ind. Guadalupe", "proveedor"), ("FLI", "FLI140505EE5", "Ferretería Lincoln", "proveedor")):
            t[clave] = terceros.alta_tercero(rfc=rfc, nombre=nombre, roles=(rol,)).id
        socio = terceros.alta_tercero(rfc="XAXX010101000", nombre="Socio Francisco B.", roles=("socio",))
        obj.t = t
        catalogo.crear_cuenta(codigo=TDC, nombre="Tarjeta de crédito ···9015", moneda="MXN", afectable=True)
        bancos.alta_cuenta_bancaria(BB, "BBVA", "BBVA ···4471", "4471")
        bancos.alta_cuenta_bancaria(BN, "Banorte", "Banorte ···8830", "8830")
        bancos.alta_cuenta_bancaria(TDC, "BBVA", "Tarjeta ···9015", "9015", tipo="tarjeta")
        caja.abrir_fondo("CAJA-01", CJ, "Recepción", "3000.00")
        caja.registrar_prestamo("P-01", socio, "50000.00", date(2026, 12, 3), "Contrato de mutuo P-01 del 03/12/2026", condiciones="Sin intereses, a 12 meses")
    # Apertura: saldos de noviembre, con A-101 migrada con saldo insoluto (23,200 de total, 11,600 por cobrar) y F-8790 por pagar.
    _directa(obj, date(2026, 11, 30), "Saldos de noviembre v2", ("APERTURA", PER, 1), [
        linea(BB, debe="12312.00"), linea(G, debe="11600.00", documento="A-101"), linea(A8, debe="3088.00"), linea(A9, debe="160.00"),
        linea("601-03-000", debe="5000.00"), linea("601-10-000", debe="15000.00"), linea("601-20-000", debe="300.00"),
        linea(S, haber="1160.00", documento="F-8790"), linea("216-04-000", haber="1500.00"), linea("216-10-000", haber="1600.00"),
        linea(I9, haber="1600.00"), linea(I8, haber="1600.00"), linea("301-01-000", haber="20000.00"), linea(V, haber="20000.00")], rol="contador",
        altas=[dict(tipo="CXC", folio="A-101", tercero_id=t["GAN"], cuenta=G, total="23200.00", insoluto="11600.00", iva="3200.00", iva_pendiente="1600.00",
                    fecha="2026-11-10"),
               dict(tipo="CXP", folio="F-8790", tercero_id=t["STM"], cuenta=S, total="1160.00", iva="160.00", fecha="2026-11-20")])
    # Provisiones del mes
    _venta(obj, "A-102", t["EPA"], E, "5800.00", "800.00", 1)
    _venta(obj, "A-103", t["EPA"], E, "3480.00", "480.00", 2)
    with _ctx(obj, "auxiliar", PER, b):
        a103 = doc("A-103")
    _directa(obj, date(2026, 12, 3), "NC-02 descuento sobre A-103", ("NOTA_CREDITO", "uuid-NC-02", 1, "NC-02"),
             [linea(NC, debe="500.00"), linea(I9, debe="80.00"), linea(E, haber="580.00", documento="A-103")],
             aplicaciones=[dict(documento_id=a103.id, importe="580.00", tercero_id=t["EPA"], clase="nota", iva="80.00")])
    _venta(obj, "A-104", t["TES"], T, "2320.00", "320.00", 5, "PUE")
    _compra(obj, "F-8840", t["STM"], S, "601-03-000", "4640.00", "640.00", 1)
    _compra(obj, "R-310", t["RIG"], R, "601-04-000", "3480.00", "480.00", 6)
    _compra(obj, "R-322", t["RIG"], R, "601-04-000", "5800.00", "800.00", 7)
    _compra(obj, "FL-77", t["FLI"], F, "601-05-000", "1160.00", "160.00", 11, "PUE")
    _compra(obj, "F-8851", t["STM"], S, "601-03-000", "2320.00", "320.00", 20)
    # Los tres estados del mes
    importa(obj, BBVA, "12312.00", cuenta=BB, empresa=b, nombre="bbva_dic.csv", **DIC)
    importa(obj, BANORTE, "0.00", cuenta=BN, empresa=b, nombre="banorte_dic.csv", **DIC)
    importa(obj, TARJETA, "0.00", cuenta=TDC, empresa=b, nombre="tarjeta_dic.csv", signo=-1, **DIC)
    kw = dict(empresa=b)
    pub = lambda r: publica(obj, r.propuesta, empresa=b)                                             # noqa: E731
    with _ctx(obj, "auxiliar", PER, b):
        fondo = FondoCaja.objects.get(clave="CAJA-01")
        r = caja.fondear(fondo, mov("M-0101"), "Vale de fondo fijo firmado")
    pub(r)                                                                                           # fondo de caja 3,000
    pub(identifica(obj, "N-0101", "prestamo", clave="P-01", evidencia="Contrato de mutuo P-01", **kw))   # préstamo del socio 50,000
    pub(identifica(obj, "M-0102", "cobro", [("A-102", "5800.00"), ("A-103", "2900.00")], **kw))      # cobro EPA 8,700
    pub(identifica(obj, "N-0103", "cobro", [("A-104", "2320.00")], **kw))                            # cobro de contado
    # Anticipo de Talleres Escobedo: su CFDI y el renglón del banco que lo respalda
    entra(obj, "AN-01", docs=CFDI, empresa=b)
    r = identifica(obj, "M-0104", "anticipo", clave=str(u("AN-01")), evidencia="CFDI AN-01 y ficha de depósito", **kw)
    obj.prop_anticipo = r.propuesta
    pub(r)
    pub(identifica(obj, "M-0105", "cobro", [("A-101", "6000.00")], **kw))                            # parcialidad 2 de A-101
    pub(identifica(obj, "N-0202", "pago", [("FL-77", "1160.00")], **kw))
    pub(identifica(obj, "M-0203", "pago", [("R-310", "3480.00"), ("R-322", "4520.00")], **kw))
    pub(identifica(obj, "M-0204", "traspaso", desglose=[(BN, "5000.00", "Traspaso a Banorte")], clave="TR-01", evidencia="Instrucción del cliente", **kw))
    identifica(obj, "N-0204", "traspaso", desglose=[(BB, "5000.00", "Traspaso de BBVA")], clave="TR-01", evidencia="Instrucción del cliente", **kw)
    pub(identifica(obj, "M-0205", "impuestos", desglose=[("216-04-000", "1500.00", "ISR retenido de noviembre"), ("216-10-000", "1600.00", "IVA retenido de noviembre")],
                   evidencia="Acuse de la declaración de noviembre", **kw))
    for folio in ("A-105", "EG-01"):                                                                 # factura por el total y aplicación del anticipo
        entra(obj, folio, docs=CFDI, empresa=b)
        valida(obj, folio, empresa=b)
    # Tarjeta: tres cargos (uno sin CFDI → no deducible) y su pago desde BBVA
    pub(identifica(obj, "T-01", "tarjeta", desglose=[("601-06-000", "1000.00", "Gasolina G-5521"), (A8, "160.00", "IVA")], evidencia="CFDI G-5521", **kw))
    pub(identifica(obj, "T-02", "tarjeta", desglose=[("601-08-000", "500.00", "Software SW-901"), (A8, "80.00", "IVA")], evidencia="CFDI SW-901", **kw))
    pub(identifica(obj, "T-03", "tarjeta", desglose=[("601-99-000", "450.00", "Restaurante sin CFDI")], evidencia="Voucher; sin CFDI", **kw))
    pub(identifica(obj, "M-0207", "traspaso", desglose=[(TDC, "2190.00", "Pago de la tarjeta ···9015")], clave="TDC-DIC", evidencia="Estado de la tarjeta", **kw))
    identifica(obj, "T-04", "traspaso", desglose=[(BB, "2190.00", "Pago recibido de BBVA")], clave="TDC-DIC", evidencia="Estado de la tarjeta", **kw)
    # Caja chica: consumo con vales (uno sin comprobante) y reposición
    with _ctx(obj, "auxiliar", PER, b):
        caja.capturar_vale(fondo, "V-01", date(2026, 12, 18), "Papelería", "601-07-000", "348.00", iva="48.00", comprobante="CFDI P-881")
        caja.capturar_vale(fondo, "V-02", date(2026, 12, 19), "Comida del personal", "601-07-000", "350.00")
        consumo = caja.proponer_consumo(fondo, date(2026, 12, 20), "DC-01")
    publica(obj, consumo, rol="contador", empresa=b)
    with _ctx(obj, "auxiliar", PER, b):
        r = caja.reponer(fondo, mov("M-0206"), "Vales V-01 y V-02")
    pub(r)
    # Depósito sin identificar: aclaración y, con la aprobación del contador, a 205-99
    with _ctx(obj, "auxiliar", PER, b):
        acl = bancos.pedir_aclaracion(mov("N-0106"), "Depósito en efectivo sin referencia: ¿de qué cliente es?")
    with _ctx(obj, "contador", PER, b):
        r = bancos.aprobar_por_identificar(acl, "El cliente no respondió antes del cierre")
    pub(r)
    # Cheque 0012 a STM por F-8840, entregado el 30/12: el banco aún no lo refleja
    with _ctx(obj, "auxiliar", PER, b):
        obj.partida, r = bancos.emitir_cheque(CuentaBancaria.objects.get(cuenta_id=BB), "0012", date(2026, 12, 30), "4640.00",
                                              [(doc("F-8840"), D("4640.00"))], "Póliza cheque 0012 firmada de recibido")
    pub(r)
    pub(identifica(obj, "M-0209", "comision", desglose=[("601-20-000", "250.00", "Comisión"), (A8, "40.00", "IVA")], evidencia="CFDI del banco", **kw))


@ajustes
class DiciembreV4(Nucleo, TestCase):
    @classmethod
    def setUpTestData(cls):
        dicv4(cls)

    def setUp(self):
        cache.clear()

    def ctx(self, rol="auxiliar", periodo=PER):
        return _ctx(self, rol, periodo, self.b)

    def test_cifras_de_diciembre_v4(self):
        with self.ctx():
            s = consultas.saldo
            self.assertEqual(Poliza.objects.exclude(tipo="apertura").count(), 30, "29 pólizas + 1 por separar el consumo de caja")
            b = consultas.balanza(PER)
            self.assertEqual((b.debe, b.haber), (D("179077.04"), D("179077.04")))
            self.assertEqual((b.final_d, b.final_a, b.cuadra), (D("134180.00"), D("134180.00"), True))
            control = {c["cuenta"]: c for c in cartera.verificar_control()}
            self.assertTrue(all(c["coincide"] for c in control.values()))
            self.assertEqual(sum(c["documentos"] for c in control.values() if c["tipo"] == "CXC"), D("17200.00"))
            self.assertEqual(sum(c["documentos"] for c in control.values() if c["tipo"] == "CXP"), D("4760.00"))
            self.assertEqual((doc("A-101").insoluto, doc("A-105").insoluto, doc("R-322").insoluto), (D("5600.00"), D("11600.00"), D("1280.00")))
            self.assertEqual((s(BB), s(BN), s(CJ), s(TDC), s(ANT), -s(SOCIO), -s("205-99-000")),
                             (D("11694.00"), D("57660.00"), D("3000.00"), D("0.00"), D("0.00"), D("50000.00"), D("1500.00")))
            ini, fin = consultas.limites(PER)
            i8 = sum((l.haber for l in PolizaLinea.objects.filter(cuenta_id=I8, poliza__fecha_economica__range=(ini, fin))), D("0"))
            a8 = sum((l.debe for l in PolizaLinea.objects.filter(cuenta_id=A8, poliza__fecha_economica__range=(ini, fin))), D("0"))
            self.assertEqual((i8, a8, i8 - a8), (D("3947.59"), D("1591.45"), D("2356.14")))
            self.assertEqual(self.controles, 31, "RQ-19 en cada validación: la apertura y las 30 pólizas")

    def test_bbva_16334_menos_4640_en_transito_igual_a_11694(self):
        """B-24 · Banco 16,334.00 − cheque 0012 en tránsito 4,640.00 = libros 11,694.00. La revisa el contador."""
        with self.ctx():
            c = bancos.conciliar(CuentaBancaria.objects.get(cuenta_id=BB), PER)
            self.assertEqual((c["saldo_banco"], c["cheques"], c["depositos"], c["conciliado"], c["libros"], c["diferencia"], c["cuadra"], c["completo"]),
                             (D("16334.00"), D("4640.00"), D("0.00"), D("11694.00"), D("11694.00"), D("0.00"), True, True))
            self.assertEqual([(x["ref"], x["poliza"].folio, x["importe"], x["fecha"], x["dias"], x["partida"].tipo) for x in c["transito"]],
                             [("CH-0012", "E-06", D("4640.00"), date(2026, 12, 30), 1, "cheque")])
            self.assertEqual((c["n_conciliados"], c["sin_poliza"]), (10, []))
        with self.ctx("contador"):
            r = bancos.marcar_revisada(CuentaBancaria.objects.get(cuenta_id=BB), PER)
            self.assertEqual((r.saldo_banco, r.cheques_transito, r.saldo_conciliado, r.saldo_libros), (D("16334.00"), D("4640.00"), D("11694.00"), D("11694.00")))
            self.assertEqual(r.detalle["transito"], [dict(ref="CH-0012", poliza="E-06", fecha="2026-12-30", importe="4640.00", efecto="-4640.00")])

    def test_banorte_tarjeta_y_caja(self):
        with self.ctx("contador"):
            bn = bancos.conciliar(CuentaBancaria.objects.get(cuenta_id=BN), PER)
            self.assertEqual((bn["saldo_banco"], bn["libros"], bn["cheques"], bn["depositos"], bn["cuadra"], bn["n_conciliados"]),
                             (D("57660.00"), D("57660.00"), D("0.00"), D("0.00"), True, 5))
            tj = bancos.conciliar(CuentaBancaria.objects.get(cuenta_id=TDC), PER)
            self.assertEqual((tj["saldo_banco"], tj["libros"], tj["cuadra"], tj["n_conciliados"]), (D("0.00"), D("0.00"), True, 4))
            fondo = FondoCaja.objects.get(clave="CAJA-01")
            self.assertEqual(consultas.saldo(CJ), D("3000.00"), "Caja chica: fondo íntegro tras la reposición")
            a = caja.arqueo(fondo, date(2026, 12, 31), "3000.00")
            self.assertEqual((a.efectivo, a.vales, a.diferencia), (D("3000.00"), D("0.00"), D("0.00")))
            pol = Poliza.objects.get(propuestas__evento_tipo="CONSUMO_CAJA")
            self.assertEqual([(l.cuenta_id, l.debe, l.haber) for l in pol.lineas.order_by("renglon")],
                             [("601-07-000", D("300.00"), D("0.00")), (A8, D("48.00"), D("0.00")), ("601-99-000", D("350.00"), D("0.00")),
                              (CJ, D("0.00"), D("698.00"))])
            self.assertEqual((pol.tipo, pol.validado_rol), ("diario", "contador"))

    def test_iva_del_cheque_en_transito_sigue_en_119(self):
        """DEC-25 · El pasivo con STM se canceló al entregar el cheque; su IVA (640.00) sigue pendiente hasta que el banco lo refleje."""
        with self.ctx():
            d = doc("F-8840")
            self.assertEqual((d.insoluto, d.iva_pendiente, d.iva_en_transito), (D("0.00"), D("640.00"), D("640.00")))
            self.assertEqual(consultas.saldo(A9) - D("160.00") - D("320.00") - D("176.55"), D("640.00"))
            a = Aplicacion.objects.get(mov_id="CH-0012")
            self.assertEqual((a.clase, a.importe, a.iva_trasladado, a.iva_transito, a.layout_version), ("cheque", D("4640.00"), D("0.00"), D("640.00"), 1))
            pol = a.poliza
            self.assertEqual([(l.cuenta_id, l.debe, l.haber, l.documento) for l in pol.lineas.order_by("renglon")],
                             [(S, D("4640.00"), D("0.00"), "F-8840"), (BB, D("0.00"), D("4640.00"), "CH-0012")])
            f = next(x for x in cartera.filas("CXP", date(2026, 12, 31)) if x.doc.folio == "F-8840")
            self.assertEqual((f.saldo, f.iva_pendiente, f.estado_financiero), (D("0.00"), D("640.00"), "Pagada"))
            self.assertEqual(bancos.verificar_layout(PER), [])

    def test_en_enero_el_banco_refleja_el_cheque_y_el_iva_se_acredita(self):
        importa(self, [("M-0301", "2027-01-05", "CHEQUE PAGADO 0012", "4640.00", "0")], "16334.00", cuenta=BB, empresa=self.b, periodo=ENE,
                nombre="bbva_ene.csv", fecha_ini="2027-01-01", fecha_fin="2027-01-31")
        with self.ctx(periodo=ENE):
            cb = CuentaBancaria.objects.get(cuenta_id=BB)
            c = bancos.conciliar(cb, ENE)
            self.assertEqual((c["saldo_banco"], c["libros"], c["diferencia"], [x["mov"].mov_id for x in c["sin_poliza"]], c["cuadra"]),
                             (D("11694.00"), D("11694.00"), D("-4640.00"), ["M-0301"], False))
            with self.assertRaises(ErrorBanco) as cm:
                bancos.ligar_partida(PartidaTransito.objects.get(clave="CH-0012"), mov("M-0102"))
            self.assertEqual(cm.exception.codigo, "TRA-LIGA")
            prop = bancos.ligar_partida(PartidaTransito.objects.get(clave="CH-0012"), mov("M-0301"))
            self.assertEqual((prop.evento_tipo, prop.total, prop.fecha), ("IVA_CHEQUE", D("640.00"), date(2027, 1, 5)))
            self.assertIs(bancos.ligar_partida(PartidaTransito.objects.get(clave="CH-0012"), mov("M-0301")).id, prop.id)
            c = bancos.conciliar(cb, ENE)
            self.assertEqual((c["cheques"], c["diferencia"], c["cuadra"], c["transito"]), (D("0.00"), D("0.00"), True, []))
        r = publica(self, prop, empresa=self.b, periodo=ENE)
        with self.ctx(periodo=ENE):
            self.assertEqual([(l.cuenta_id, l.debe, l.haber) for l in PolizaLinea.objects.filter(poliza_id=r.poliza_id).order_by("renglon")],
                             [(A8, D("640.00"), D("0.00")), (A9, D("0.00"), D("640.00"))])
            d = doc("F-8840")
            self.assertEqual((d.insoluto, d.iva_pendiente, d.iva_en_transito), (D("0.00"), D("0.00"), D("0.00")))
            self.assertEqual(consultas.saldo(A9), D("656.55"))
            # y en diciembre nada cambió: el cheque seguía en tránsito al 31/12
            c = bancos.conciliar(cb, PER)
            self.assertEqual((c["saldo_banco"], c["cheques"], c["libros"], c["cuadra"]), (D("16334.00"), D("4640.00"), D("11694.00"), True))

    def test_anticipo_ligado_a_su_renglon_del_banco(self):
        with self.ctx():
            p = Propuesta.objects.get(pk=self.prop_anticipo.pk)
            self.assertEqual((p.evento_tipo, p.estado, p.poliza.folio), ("ANTICIPO", "validada", "I-04"))
            self.assertEqual([(l.cuenta_id, l.debe, l.haber, l.documento) for l in p.poliza.lineas.order_by("renglon")],
                             [(BB, D("11600.00"), D("0.00"), "M-0104"), (ANT, D("0.00"), D("10000.00"), "AN-01"), (I8, D("0.00"), D("1600.00"), None)])
            self.assertEqual(DocumentoCartera.objects.get(tipo="ANT_C").insoluto, D("0.00"))

    def test_traspaso_dos_piernas_una_poliza(self):
        with self.ctx():
            pol = Poliza.objects.get(propuestas__evento_tipo="TRASPASO", propuestas__evento_origen="TR-01")
            self.assertEqual([(l.cuenta_id, l.debe, l.haber, l.documento) for l in pol.lineas.order_by("renglon")],
                             [(BN, D("5000.00"), D("0.00"), "TR-01"), (BB, D("0.00"), D("5000.00"), "M-0204")])
            self.assertEqual(Poliza.objects.filter(propuestas__evento_tipo="TRASPASO").count(), 2, "TR-01 y el pago de la tarjeta: una póliza por traspaso")
            estados = {f["mov"].mov_id: f["estado"] for f in bancos.movimientos(CuentaBancaria.objects.get(cuenta_id=BN), PER)}
            self.assertEqual(estados, {"N-0101": "contabilizado", "N-0103": "contabilizado", "N-0202": "contabilizado", "N-0204": "contabilizado",
                                       "N-0106": "contabilizado"})

    def test_prestamo_y_deposito_por_identificar(self):
        with self.ctx("contador"):
            self.assertEqual((Prestamo.objects.get(clave="P-01").cuenta_id, caja.alertas_prestamos(date(2026, 12, 31))), (SOCIO, []))
            acl = AclaracionBancaria.objects.get()
            self.assertEqual((acl.clave, acl.estado, acl.vence, acl.respondida_por), ("ACL-0001", "por_identificar", bancos._habiles_despues(reloj.hoy(), 2), self.contador.username))
            with self.assertRaises(ErrorBanco) as cm:
                caja.registrar_prestamo("P-02", Tercero.objects.get(rfc="XAXX010101000"), "10000.00", date(2026, 12, 20), " ")
            self.assertEqual(cm.exception.codigo, "PRE-CONTRATO")
            p = caja.registrar_prestamo("P-03", Tercero.objects.get(rfc="XAXX010101000"), "600000.01", date(2026, 12, 21), "Contrato P-03", en_efectivo=True)
            caja.registrar_prestamo("P-04", Tercero.objects.get(rfc="XAXX010101000"), "600000.00", date(2026, 12, 21), "Contrato P-04", en_efectivo=True)
            al = caja.alertas_prestamos(date(2026, 12, 31))
            self.assertEqual([(a["prestamo"].clave, a["limite"], a["vencida"]) for a in al], [(p.clave, date(2027, 1, 13), False)])
            self.assertTrue(caja.alertas_prestamos(date(2027, 1, 14))[0]["vencida"])
