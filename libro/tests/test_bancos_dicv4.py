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
from libro import bancos, caja, cartera, clasificacion, consultas
from libro.bancos import ErrorBanco
from libro.escenario_v4 import A8, A9, ANT, BB, BN, CJ, I8, S, SOCIO, TDC, diciembre_v4
from libro.models import (AclaracionBancaria, Aplicacion, CuentaBancaria, DocumentoCartera, FondoCaja, PartidaTransito,
                          Poliza, PolizaLinea, Prestamo, Propuesta, Tercero)

from .base import PER, Nucleo, ajustes
from .test_bancos import importa, mov, publica
from .test_cartera import _control, _ctx, doc
from .test_primera_factura import mx01

ENE = "2027-01"


def dicv4(obj):
    mx01(obj)
    with _ctx(obj, "contador", PER, obj.b):
        clasificacion.cargar_criterios_del_despacho()
    r = diciembre_v4(obj.b, obj.contador, obj.aux_b, tras_validar=lambda: _control(obj))
    obj.t, obj.prop_anticipo, obj.partida = r["t"], r["prop_anticipo"], r["partida"]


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
