"""F04FX · Dólares (M34 · biblia §9 · A07 · A54 · prototipo B-26 · DEC-37 · RQ-35).

Aceptación del laboratorio, al centavo y por el camino real (cada póliza con su decisión):
  · USD-01: pago parcial 240.00 de pérdida; valuación 280.00 (pasivo 7,080.00); enero +60.00 y pasivo 0.00; invariante 460.00.
  · P3: banco en dólares USD 9,408 → 166,521.60; resultado de enero 204,974.53; flujo 115,050.40 / (20,000.00) / 4,103.20.
  · F3: compra en dólares fechada el 01/01 sin tipo → la propuesta espera con C08.
"""
from datetime import date
from decimal import Decimal as D

from django.db import transaction
from django.db.utils import DatabaseError
from django.test import TestCase, override_settings

from libro import bancos, cartera, clasificacion, consultas, dolares, preparacion, terceros
from libro.contabilidad import Rechazo, clave_idempotente, contabilizar, linea, propuesta
from libro.dolares import ErrorDolares
from libro.escenario_fx import (A8, ANTICIPADOS, BM, BU, CLOUD, CXC_USD, CXC_USD_2, CXP_USD, DIC, ENE, FEB, I8, I9, PERDIDA, SOFTWARE, UTILIDAD, V, A9,
                                p3, usd01, valuaciones)
from libro.ingesta import registrar_cfdi
from libro.models import (Aplicacion, Bitacora, CuentaBancaria, DocumentoCartera, Poliza, PolizaLinea, Propuesta, Tercero, TipoCambio,
                          Valuacion)
from libro.sintetico import NOMBRES, concepto, uuid_sintetico, xml_cfdi

from .base import MIC, SNO, Nucleo, ajustes, cliente, nucleo, sql_dueno

HOY = override_settings(FECHA_OPERATIVA="2027-03-01")
A_DIC, A_ENE, B_ENE = f"/e/{SNO}/{DIC}", f"/e/{SNO}/{ENE}", f"/e/{MIC}/{ENE}"


def lineas(r):
    return [(l.cuenta_id, f"{l.debe:.2f}", f"{l.haber:.2f}") for l in PolizaLinea.objects.filter(poliza_id=r.poliza_id).order_by("renglon")]


def resultado(hasta, desde=None):
    """Utilidad del periodo: ingresos − gastos ± resultado cambiario, desde las líneas."""
    return -sum((consultas.saldo(m, hasta=hasta, desde=desde) for m in ("401-00-000", "402-00-000", "601-00-000", "701-00-000", "702-00-000")), D(0))


class Base(Nucleo):
    def control(self):
        """RQ-19 · ninguna subcuenta de tercero difiere de la suma de sus documentos (en pesos)."""
        malas = [c for c in cartera.verificar_control() if not c["coincide"]]
        assert not malas, malas

    def doc(self, folio="USD-01"):
        return DocumentoCartera.objects.get(folio=folio)

    def saldos_doc(self, folio="USD-01"):
        d = self.doc(folio)
        return f"{d.insoluto:.2f}", f"{d.insoluto_original:.2f}"

    def partida(self, periodo, referencia):
        return next(p for p in dolares.partidas(periodo) if p.referencia == referencia)

    def tipo(self, fecha, valor, **kw):
        kw.setdefault("referencia", "DOF del día hábil siguiente")
        return dolares.registrar_tipo("USD", fecha, valor, **kw)


# ════════════════════════════════════════════════════════════════════════════════ USD-01
@HOY
@ajustes
class USD01(Base, TestCase):
    """Reconocimiento, pago parcial, valuación de cierre y liquidación en enero, sin reversión (DEC-37 por omisión)."""

    @classmethod
    def setUpTestData(cls):
        nucleo(cls)
        cls.k = usd01(cls.a, cls.contador, cls.aux_a, hasta="pago")

    def seguir(self, hasta="enero"):
        """Continúa USD-01 desde el pago parcial: tipo de cierre, valuación y, si se pide, la liquidación de enero."""
        k = self.k
        k.tipo(date(2026, 12, 31), "17.7000", DIC)
        k.valua("valuacion", DIC, "USD-01")
        if hasta == "enero":
            k.importa(BM, "bbva_2027-01.csv", [("FX-0201", "2027-01-20", "SPEI ENVIADO HOSTING GLOBAL USD 400.00", "7020.00", "0")], "39560.00", ENE,
                      fecha_ini="2027-01-01", fecha_fin="2027-01-31")
            k.banco("liquidacion", "FX-0201", "pago", ENE, aplicaciones=[("USD-01", "400.00")])
        return k

    def test_reconocimiento_al_tipo_de_la_fecha(self):
        """M34 · el pasivo nace con sus unidades, el tipo del día y su fuente: USD 1,000 × 17.00 = 17,000.00."""
        with self.ctx(rol="contador"):
            l = PolizaLinea.objects.get(poliza_id=self.k.polizas["pasivo"].poliza_id, cuenta_id=CXP_USD)
            self.assertEqual((l.moneda, l.importe_original, l.tipo_cambio, l.tc_fuente, l.haber), ("USD", D("1000.00"), D("17.000000"), "FIX", D("17000.00")))
            d = self.doc()
            self.assertEqual((d.moneda, d.total, d.total_original), ("USD", D("17000.00"), D("1000.00")))
            t = dolares.tipo("USD", date(2026, 12, 5))
            # El 05/12/2026 es sábado: el tipo que se usa es el determinado el viernes 4 y publicado el lunes 7 (tres fechas, RQ-35).
            self.assertEqual((t.fecha_determinacion, t.fecha_publicacion, t.fecha, t.fuente, t.finalidad),
                             (date(2026, 12, 4), date(2026, 12, 7), date(2026, 12, 5), "FIX", "contable"))

    def test_usd01_pago_parcial_perdida_realizada_240(self):
        """USD-01 · pagar USD 600 con 10,440.00: salen 10,200.00 del pasivo (valor en libros) y 240.00 son pérdida realizada."""
        with self.ctx(rol="contador"):
            self.assertEqual(lineas(self.k.polizas["pago"]), [(CXP_USD, "10200.00", "0.00"), (PERDIDA, "240.00", "0.00"), (BM, "0.00", "10440.00")])
            self.assertEqual(self.saldos_doc(), ("6800.00", "400.00"))
            self.assertEqual(consultas.saldo(CXP_USD), D("-6800.00"))
            pasivo, banco = (PolizaLinea.objects.get(poliza_id=self.k.polizas["pago"].poliza_id, cuenta_id=c) for c in (CXP_USD, BM))
            self.assertEqual((pasivo.importe_original, pasivo.tipo_cambio, pasivo.tc_fuente), (D("600.00"), D("17.000000"), "libros"))
            # El banco en pesos dice a cuántos dólares equivale y con qué tipo los vendió: 10,440 ÷ 600 = 17.40.
            self.assertEqual((banco.moneda, banco.importe_original, banco.tipo_cambio, banco.tc_fuente), ("USD", D("600.00"), D("17.400000"), "banco"))
            a = Aplicacion.objects.get(documento=self.doc())
            self.assertEqual((a.importe, a.importe_original), (D("10200.00"), D("600.00")))
            self.control()

    def test_valuacion_de_cierre_280_reservada_al_contador_y_unica(self):
        """USD-01 · USD 400 × 17.70 = 7,080.00; pérdida 280.00. La valida el contador (C12) y repetirla son 0 pólizas."""
        k = self.k
        with self.ctx(rol="contador"):
            p = self.partida(DIC, "USD-01")
            self.assertEqual((p.estado, p.unidades, p.libros, p.tipo), ("sin_tipo", D("400.00"), D("6800.00"), None))    # lo que falta se ve
            with self.assertRaises(ErrorDolares) as cm:
                dolares.validar_valuacion(DIC, p.clave, "", SNO)
            self.assertEqual(cm.exception.codigo, "VAL-PARTIDA")
        k.tipo(date(2026, 12, 31), "17.7000", DIC)
        with self.ctx(rol="contador"):
            p = self.partida(DIC, "USD-01")
            self.assertEqual((p.estado, p.valuado, p.diferencia, p.efecto, p.es_perdida), ("por_validar", D("7080.00"), D("280.00"), D("-280.00"), True))
        # C12 · el auxiliar no valida una valuación
        with self.ctx():
            antes = self.conteos()
            with self.assertRaises(Rechazo) as cm:
                dolares.validar_valuacion(DIC, p.clave, p.huella, SNO)
            self.assertEqual((cm.exception.codigo, cm.exception.mensaje), ("C12", "La póliza de valuación está reservada al contador."))
            self.assertEqual(self.conteos(), antes)
        # La huella de lo que vio: si la partida cambió, no se publica
        with self.ctx(rol="contador"):
            with self.assertRaises(Rechazo) as cm:
                dolares.validar_valuacion(DIC, p.clave, "0" * 64, SNO)
            self.assertEqual((cm.exception.codigo, cm.exception.mensaje), ("C12", "La propuesta cambió desde que la viste. Recarga."))
            self.assertEqual(self.conteos(), antes)
        r = k.valua("valuacion", DIC, "USD-01")
        with self.ctx(rol="contador"):
            self.assertTrue(r.nuevo)
            self.assertEqual(r.folio, "VA-01")
            self.assertEqual(lineas(r), [(PERDIDA, "280.00", "0.00"), (CXP_USD, "0.00", "280.00")])
            pz = Poliza.objects.get(pk=r.poliza_id)
            self.assertEqual((pz.tipo, pz.fecha_economica), ("valuacion", date(2026, 12, 31)))
            self.assertEqual(self.saldos_doc(), ("7080.00", "400.00"))                  # las unidades no cambian
            self.assertEqual(consultas.saldo(CXP_USD), D("-7080.00"))
            v = Valuacion.objects.get()
            self.assertEqual((v.periodo, v.unidades, v.valor_libros, v.tipo_cambio, v.valor_valuado, v.diferencia, v.politica),
                             (DIC, D("400.00"), D("6800.00"), D("17.700000"), D("7080.00"), D("280.00"), "sin_reversion"))
            self.assertEqual(v.tipo_cambio_ref.fuente, "FIX")
            self.control()
            n = Poliza.objects.count()
        # Repetir la valuación en el mismo mes: 0 pólizas
        r2 = k.valua("otra_vez", DIC, "USD-01")
        with self.ctx(rol="contador"):
            self.assertFalse(r2.nuevo)
            self.assertEqual((r2.folio, Poliza.objects.count(), Valuacion.objects.count()), ("VA-01", n, 1))
            self.assertEqual(self.partida(DIC, "USD-01").estado, "valuada")
            # Ni con otra clave: la partida ya está valuada en el mes (C05)
            p = self.partida(DIC, "USD-01")
            with self.assertRaises(Rechazo) as cm:
                contabilizar(p.contenido, clave_idem=clave_idempotente(SNO, "VALUACION", "otra", 1), huella_vista=p.huella, rfc_ruta=SNO, periodo=DIC)
            self.assertIn(cm.exception.codigo, ("C05", "C06"))
            self.assertEqual(Poliza.objects.count(), n)

    def test_enero_parte_del_valor_valuado_utilidad_60_y_pasivo_en_cero(self):
        """USD-01 · enero: USD 400 por 7,020.00 contra 7,080.00 en libros → utilidad 60.00; pasivo 0.00 en pesos y en dólares."""
        k = self.seguir("enero")
        with self.ctx(rol="contador", periodo=ENE):
            self.assertEqual(lineas(k.polizas["liquidacion"]), [(CXP_USD, "7080.00", "0.00"), (BM, "0.00", "7020.00"), (UTILIDAD, "0.00", "60.00")])
            self.assertEqual(self.saldos_doc(), ("0.00", "0.00"))
            self.assertEqual(consultas.saldo(CXP_USD), D("0.00"))
            # Invariante: el resultado cambiario acumulado es lo que se pagó de más contra el valor original.
            cambiario = consultas.saldo(PERDIDA) + consultas.saldo(UTILIDAD)
            self.assertEqual(cambiario, D("460.00"))
            self.assertEqual(cambiario, (D("10440.00") + D("7020.00")) - D("17000.00"))
            self.assertEqual((consultas.saldo(PERDIDA, hasta=date(2026, 12, 31)), consultas.saldo(UTILIDAD, desde=date(2027, 1, 1))), (D("520.00"), D("-60.00")))
            self.assertEqual(consultas.saldo(BM), D("32540.00"))
            self.control()

    def test_enero_no_liquida_una_partida_sin_valuar(self):
        """DEC-37 · enero parte del valor valuado: sin tipo de cierre es C08; con tipo y sin valuación, C10."""
        k = self.k
        k.importa(BM, "bbva_2027-01.csv", [("FX-0201", "2027-01-20", "SPEI ENVIADO HOSTING GLOBAL USD 400.00", "7020.00", "0")], "39560.00", ENE,
                  fecha_ini="2027-01-01", fecha_fin="2027-01-31")
        prop = k.identifica("FX-0201", "pago", aplicaciones=[("USD-01", "400.00")], periodo=ENE).propuesta
        with self.ctx(periodo=ENE):
            prop = Propuesta.objects.get(pk=prop.pk)
            with self.assertRaises(Rechazo) as cm:
                contabilizar(prop.contenido, clave_idem=prop.clave_idem, huella_vista=prop.hash, rfc_ruta=SNO, periodo=ENE)
            self.assertEqual(cm.exception.codigo, "C08")
            self.assertIn("no hay tipo de cierre de USD registrado para el 31/12/2026", cm.exception.mensaje)
        k.tipo(date(2026, 12, 31), "17.7000", DIC)
        with self.ctx(periodo=ENE):
            with self.assertRaises(Rechazo) as cm:
                contabilizar(prop.contenido, clave_idem=prop.clave_idem, huella_vista=prop.hash, rfc_ruta=SNO, periodo=ENE)
            self.assertEqual(cm.exception.codigo, "C10")
            self.assertIn("no se ha valuado al cierre de diciembre", cm.exception.mensaje)
            self.assertEqual(self.saldos_doc(), ("6800.00", "400.00"))

    def test_c08_tipo_de_la_linea_contra_el_registrado(self):
        """RQ-35 · una línea «FIX» lleva el tipo registrado para su fecha: sin registro o con otro valor, C08. Banco y pactado llevan el suyo."""
        def pasivo(fecha, tc, fuente, folio):
            pesos = f"{D('100.00') * D(tc):.2f}"
            fx = dict(moneda="USD", importe_original="100.00", tipo_cambio=tc, tc_fuente=fuente)
            return propuesta("diario", fecha, f"Compra {folio}", ("PROVISION", f"c08-{folio}", 1, folio),
                             [linea(SOFTWARE, debe=pesos, **fx), linea(CXP_USD, haber=pesos, documento=folio, **fx)], evidencia="Invoice",
                             altas=[dict(tipo="CXP", folio=folio, tercero_id=self.k.tercero_id, cuenta=CXP_USD, total=pesos, total_original="100.00")])
        with self.ctx():
            e = self.assertRechazo("C08", "Línea en USD sin tipo de cambio: no hay tipo contable registrado para el 10/12/2026.",
                                   pasivo(date(2026, 12, 10), "17.100000", "FIX", "X-1"))
            self.assertIn("contador registra el tipo", e.accion)
            self.assertRechazo("C08", None, pasivo(date(2026, 12, 5), "17.100000", "FIX", "X-2"))     # registrado: 17.00
            r = self.val(pasivo(date(2026, 12, 10), "17.100000", "pactado", "X-3"))                   # pactado: con su evidencia
            self.assertTrue(r.nuevo)
            sin_tipo = pasivo(date(2026, 12, 10), "17.100000", "FIX", "X-4")
            for l in sin_tipo["lineas"]:
                l.pop("tipo_cambio"), l.pop("tc_fuente")
            self.assertRechazo("C08", "Línea en USD sin tipo de cambio o sin fuente.", sin_tipo)

    def test_documento_en_dolares_exige_unidades(self):
        """C10 · a un documento en dólares se le aplica en dólares, a su valor en libros; y no admite notas ni anticipos automáticos."""
        with self.ctx():
            d = self.doc()
            def pago(importe, original, lado_extra=None):
                apl = dict(documento_id=d.id, importe=importe, tercero_id=d.tercero_id, clase="pago")
                if original:
                    apl["importe_original"] = original
                ls = [linea(CXP_USD, debe=importe, documento=d.folio, moneda="USD", importe_original=original or "100.00",
                            tipo_cambio=f"{(D(importe) / D(original or '100.00')).quantize(D('0.000001'))}", tc_fuente="libros"),
                      linea(BM, haber=importe)]
                return self.pol(ls, tipo="egreso", fecha=date(2026, 12, 20), evento=("PAGO", f"x-{importe}-{original}", 1, "x"), aplicaciones=[apl])
            self.assertRechazo("C10", None, pago("1700.00", None))                # sin unidades
            self.assertRechazo("C10", None, pago("1750.00", "100.00"))            # no es su valor en libros (17.00)
            self.assertEqual(self.saldos_doc(), ("6800.00", "400.00"))


@HOY
@ajustes
class USD01ConReversion(Base, TestCase):
    """DEC-37 · la política con reversión el día 1 da el mismo resultado acumulado."""

    @classmethod
    def setUpTestData(cls):
        nucleo(cls)
        cls.k = usd01(cls.a, cls.contador, cls.aux_a, hasta="enero", con_reversion=True)

    def test_reversion_el_dia_1_mismo_neto(self):
        k = self.k
        with self.ctx(rol="contador", periodo=ENE):
            v = Valuacion.objects.get()
            self.assertEqual((v.politica, v.diferencia), ("con_reversion", D("280.00")))
            rev = Poliza.objects.get(pk=k.polizas["reversion"].poliza_id)
            self.assertEqual((rev.tipo, rev.fecha_economica, rev.revierte_a_id), ("valuacion", date(2027, 1, 1), v.poliza_id))
            self.assertEqual(lineas(k.polizas["reversion"]), [(PERDIDA, "0.00", "280.00"), (CXP_USD, "280.00", "0.00")])
            self.assertEqual(v.revertida_por_id, rev.id)
            # Tras la reversión la partida vuelve a 6,800.00; el pago de 7,020.00 deja 220.00 de pérdida: 280 − 220 = 60 de utilidad neta en enero.
            self.assertEqual(lineas(k.polizas["liquidacion"]), [(CXP_USD, "6800.00", "0.00"), (PERDIDA, "220.00", "0.00"), (BM, "0.00", "7020.00")])
            enero = consultas.saldo(PERDIDA, desde=date(2027, 1, 1)) + consultas.saldo(UTILIDAD, desde=date(2027, 1, 1))
            self.assertEqual(enero, D("-60.00"))
            self.assertEqual(consultas.saldo(PERDIDA) + consultas.saldo(UTILIDAD), D("460.00"))
            self.assertEqual(self.saldos_doc(), ("0.00", "0.00"))
            self.assertEqual(dolares.politica(date(2026, 12, 31)), "con_reversion")
            self.assertEqual(dolares.politica(date(2026, 11, 30)), "sin_reversion")
            self.control()
            # Repetir la reversión: 0 pólizas
            n = Poliza.objects.count()
            x = next(r for r in dolares.reversiones(ENE) if r["referencia"] == "USD-01")
            self.assertEqual(x["hecha"].id, rev.id)
            r = dolares.revertir_valuacion(ENE, v.id, x["huella"], SNO)
            self.assertFalse(r.nuevo)
            self.assertEqual(Poliza.objects.count(), n)

    def test_sin_politica_de_reversion_no_hay_reversion(self):
        with self.ctx(rol="contador", periodo=FEB):
            self.assertEqual(dolares.reversiones(FEB), [])
            with self.assertRaises(ErrorDolares) as cm:
                dolares.revertir_valuacion(FEB, Valuacion.objects.get().id, "", SNO)
            self.assertEqual(cm.exception.codigo, "VAL-POLITICA")


# ════════════════════════════════════════════════════════════════════════════════ F04FX.1 · tipos de cambio (RQ-35)
@HOY
@ajustes
class Tipos(Base, TestCase):
    @classmethod
    def setUpTestData(cls):
        nucleo(cls)
        with cls.ctx(cls, rol="contador"):
            cls.hecho = dolares.habilitar_moneda("USD")

    def test_habilitar_moneda_es_del_contador_e_idempotente(self):
        self.assertEqual(self.hecho, ["105-02-000 Clientes USD", "201-02-000 Proveedores USD", "cambiaria.perdida → 701-01-000",
                                      "cambiaria.utilidad → 702-01-000"])
        with self.ctx(rol="contador"):
            self.assertTrue(dolares.moneda_habilitada())
            self.assertEqual(dolares.habilitar_moneda("USD"), [])                       # 0 efectos
            with self.assertRaises(ErrorDolares) as cm:
                dolares.habilitar_moneda("MXN")
            self.assertEqual(cm.exception.codigo, "FX-MONEDA")
        with self.ctx():
            with self.assertRaises(ErrorDolares) as cm:
                dolares.habilitar_moneda("USD")
            self.assertEqual(cm.exception.codigo, "FX-PERMISO")
        with self.ctx(self.b, rol="contador"):
            self.assertFalse(dolares.moneda_habilitada())                               # cada empresa habilita la suya (DEC-19)

    def test_tres_fechas_fuente_y_finalidad(self):
        """RQ-35 · cada tipo guarda determinación, publicación y uso, su fuente y su finalidad; el contable y el fiscal conviven."""
        with self.ctx(rol="contador"):
            r = self.tipo(date(2026, 12, 15), "17.4000")
            t = r.tipo
            self.assertTrue(r.nuevo)
            self.assertEqual((t.valor, t.fuente, t.finalidad, t.fecha_determinacion, t.fecha_publicacion, t.fecha, t.registrado_por),
                             (D("17.400000"), "FIX", "contable", date(2026, 12, 15), date(2026, 12, 16), date(2026, 12, 15), "contador"))
            self.assertFalse(self.tipo(date(2026, 12, 15), "17.40").nuevo)              # repetirlo: 0 efectos
            self.assertEqual(TipoCambio.objects.count(), 1)
        with self.ctx(rol="fiscalista"):
            f = self.tipo(date(2026, 12, 15), "17.3500", finalidad="fiscal", referencia="DOF del 14/12/2026").tipo
            # Fiscal (art. 20 CFF): el publicado en el DOF el día hábil anterior al de la operación.
            self.assertEqual((f.fuente, f.fecha_publicacion, f.fecha_determinacion), ("DOF", date(2026, 12, 14), date(2026, 12, 11)))
            with self.assertRaises(ErrorDolares) as cm:
                self.tipo(date(2026, 12, 16), "17.4000")                               # el contable no es del fiscalista
            self.assertEqual(cm.exception.codigo, "TC-PERMISO")
            self.assertEqual(dolares.tipo("USD", date(2026, 12, 15)).valor, D("17.400000"))
            self.assertEqual(dolares.tipo("USD", date(2026, 12, 15), "fiscal").valor, D("17.350000"))
            self.assertIsNone(dolares.tipo("USD", date(2026, 12, 16)))
        with self.ctx():
            with self.assertRaises(ErrorDolares) as cm:
                self.tipo(date(2026, 12, 16), "17.4000")
            self.assertEqual(cm.exception.codigo, "TC-PERMISO")

    def test_fechas_y_datos_invalidos(self):
        with self.ctx(rol="contador"):
            for fecha, valor, kw, codigo in (
                    (date(2027, 3, 2), "17.5", {}, "TC-FECHA"),                                         # futuro: todavía no existe
                    (date(2026, 12, 12), "17.5", {}, "TC-FECHA"),                                       # sábado sin decir de qué día hábil
                    (date(2026, 12, 12), "17.5", dict(determinacion=date(2026, 12, 13)), "TC-FECHA"),   # determinado en domingo
                    (date(2026, 12, 14), "17.5", dict(determinacion=date(2026, 12, 15)), "TC-FECHA"),   # se usa antes de determinarse
                    (date(2026, 12, 14), "0", {}, "TC-DATOS"), (date(2026, 12, 14), "17.1234567", {}, "TC-DATOS"),
                    (date(2026, 12, 14), "17,5", {}, "TC-DATOS"), (date(2026, 12, 14), 17.5, {}, "TC-DATOS"),   # nunca float
                    (date(2026, 12, 14), "17.5", dict(referencia=" "), "TC-DATOS"), (date(2026, 12, 14), "17.5", dict(finalidad="otra"), "TC-DATOS")):
                with self.assertRaises(ErrorDolares, msg=f"{fecha} {valor} {kw}") as cm:
                    self.tipo(fecha, valor, **kw)
                self.assertEqual(cm.exception.codigo, codigo, cm.exception.mensaje)
            with self.assertRaises(ErrorDolares) as cm:
                dolares.registrar_tipo("EUR", date(2026, 12, 14), "19.5", referencia="DOF")
            self.assertEqual(cm.exception.codigo, "TC-DATOS")
            self.assertEqual(TipoCambio.objects.count(), 0)
            sab = self.tipo(date(2026, 12, 12), "17.5", determinacion=date(2026, 12, 11)).tipo
            self.assertEqual((sab.fecha_determinacion, sab.fecha_publicacion), (date(2026, 12, 11), date(2026, 12, 14)))

    def test_no_se_edita_se_sustituye_con_motivo(self):
        """Inmutabilidad · un tipo registrado no se corrige encima: el nuevo sustituye al anterior y dice por qué; la base lo impide."""
        with self.ctx(rol="contador"):
            uno = self.tipo(date(2026, 12, 15), "17.4000").tipo
            with self.assertRaises(ErrorDolares) as cm:
                self.tipo(date(2026, 12, 15), "17.4100")
            self.assertEqual(cm.exception.codigo, "TC-MOTIVO")
            dos = self.tipo(date(2026, 12, 15), "17.4100", motivo="Error de captura: el DOF dice 17.4100").tipo
            uno.refresh_from_db()
            self.assertEqual((uno.estado, dos.estado, dos.sustituye_a_id, dos.motivo), ("sustituido", "vigente", uno.id, "Error de captura: el DOF dice 17.4100"))
            self.assertEqual(dolares.tipo("USD", date(2026, 12, 15)).id, dos.id)
            self.assertEqual(Bitacora.objects.filter(evento="TIPO_CAMBIO_REGISTRADO").count(), 2)
            for sql in ("UPDATE tipo_cambio SET valor = 18 WHERE id = %s", "UPDATE tipo_cambio SET estado = 'vigente' WHERE id = %s",
                        "DELETE FROM tipo_cambio WHERE id = %s"):
                with self.assertRaises(DatabaseError, msg=sql), transaction.atomic():
                    from django.db import connection
                    with connection.cursor() as c:
                        c.execute(sql, [uno.id])
        for sql in ("UPDATE @.tipo_cambio SET valor = 18 WHERE id = %s", "DELETE FROM @.tipo_cambio WHERE id = %s"):
            with self.assertRaises(DatabaseError, msg=sql), transaction.atomic():
                sql_dueno(self.a, sql, [dos.id])                                         # ni el dueño de la base


# ════════════════════════════════════════════════════════════════════════════════ F3 · sin tipo, la propuesta espera (C08)
@HOY
@ajustes
class F3(Base, TestCase):
    @classmethod
    def setUpTestData(cls):
        nucleo(cls)
        with cls.ctx(cls, rol="contador", periodo=ENE):
            dolares.habilitar_moneda("USD")
            clasificacion.cargar_criterios_del_despacho()
        cls.xml = xml_cfdi(uuid=uuid_sintetico("F3/C-900"), emisor=CLOUD, receptor=(SNO, NOMBRES[SNO]), fecha="2027-01-01T10:00:00", serie="C", folio="900",
                           moneda="USD", conceptos=[concepto("Suscripción de servicios en la nube", "500.00", clave="43231500")])

    def test_f3_compra_en_dolares_del_1_de_enero_sin_tipo(self):
        """F3 · compra en USD fechada el 01/01 sin tipo registrado: propuesta pendiente («falta tipo de cambio»), C08 si se intenta,
        y deja de esperar cuando el contador registra el tipo que corresponde usar en un día inhábil."""
        with self.ctx(periodo=ENE):
            r = registrar_cfdi("C-900.xml", self.xml)
            self.assertEqual((r.estado, r.documento.moneda), ("nuevo", "USD"))
            t = Tercero.objects.get(rfc=CLOUD[0])
            terceros.confirmar_tercero(t, "proveedor", "USD")
            preparacion.actualizar_del_tercero(t)
            prop = preparacion.propuesta_viva(r.documento)
            self.assertTrue(prop.pendiente.startswith(dolares.FALTA_TIPO), prop.pendiente)
            self.assertIn("USD del 01/01/2027", prop.pendiente)
            self.assertIn("(C08)", prop.pendiente)
            # Sin tipo no hay pesos: cada línea guarda sus dólares y 0.00
            cxp = next(l for l in prop.contenido["lineas"] if l.get("documento"))
            self.assertEqual((cxp["importe_original"], cxp["haber"], cxp.get("tipo_cambio")), ("580.00", "0.00", None))
            antes = self.conteos()
            with self.assertRaises(Rechazo) as cm:
                contabilizar(prop.contenido, clave_idem=prop.clave_idem, huella_vista=prop.hash, rfc_ruta=SNO, periodo=ENE)
            self.assertEqual((cm.exception.codigo, cm.exception.mensaje), ("C08", "Línea en USD sin tipo de cambio o sin fuente."))
            self.assertEqual(self.conteos(), antes)
        aux = cliente(self.aux_a)
        ficha = aux.get(f"{A_ENE}/bandeja/", {"p": prop.id})
        self.assertContains(ficha, "Pendiente: falta tipo de cambio de USD del 01/01/2027")
        self.assertContains(ficha, "USD 580.00 · <span class=\"st blq\">sin tipo de cambio</span>")     # unidades a la vista; pesos, no
        with self.ctx(rol="contador", periodo=ENE):
            with self.assertRaises(ErrorDolares) as cm:
                self.tipo(date(2027, 1, 1), "17.1000")                                  # Año Nuevo: ¿de qué día hábil?
            self.assertEqual(cm.exception.codigo, "TC-FECHA")
            rt = self.tipo(date(2027, 1, 1), "17.1000", determinacion=date(2026, 12, 31))
            self.assertEqual((rt.nuevo, rt.repreparadas), (True, 1))
        with self.ctx(periodo=ENE):
            prop = preparacion.propuesta_viva(r.documento)
            self.assertEqual(prop.pendiente, "")
            self.assertIn("USD a 17.10 (FIX publicado)", prop.contenido["concepto"])
        ficha = aux.get(f"{A_ENE}/bandeja/", {"p": prop.id})
        self.assertContains(ficha, "USD 580.00 × 17.10 (FIX publicado)")                # unidades, tipo con su fuente y pesos
        self.assertContains(ficha, "9,918.00")
        with self.ctx(periodo=ENE):
            res = contabilizar(prop.contenido, clave_idem=prop.clave_idem, huella_vista=prop.hash, rfc_ruta=SNO, periodo=ENE)
            self.assertEqual(lineas(res), [(SOFTWARE, "8550.00", "0.00"), (A9, "1368.00", "0.00"), (CXP_USD, "0.00", "9918.00")])
            d = self.doc("C-900")
            self.assertEqual((d.moneda, d.total, d.total_original, d.insoluto_original, d.iva), ("USD", D("9918.00"), D("580.00"), D("580.00"), D("1368.00")))
            self.control()

    def test_tercero_con_subcuenta_en_pesos_se_confirma_aparte_en_dolares(self):
        """Cuenta de control por tercero y moneda: el proveedor que ya existe en pesos recibe otra subcuenta para sus dólares."""
        from .base import TEC
        xml = xml_cfdi(uuid=uuid_sintetico("F3/T-77"), emisor=(TEC, NOMBRES[TEC]), receptor=(SNO, NOMBRES[SNO]), fecha="2027-01-05T10:00:00", serie="T",
                       folio="77", moneda="USD", conceptos=[concepto("Licencias", "100.00", clave="43231500")])
        with self.ctx(periodo=ENE):
            r = registrar_cfdi("T-77.xml", xml)
            self.assertIn("como proveedor para asignarle su subcuenta", r.propuesta.pendiente)
        aux = cliente(self.aux_a)
        ficha = aux.get(f"{A_ENE}/bandeja/", {"p": r.propuesta.id})
        self.assertContains(ficha, 'id="btn_confirmar"')
        self.assertContains(ficha, "subcuenta 201-02-001")
        r2 = aux.post(f"{A_ENE}/bandeja/confirmar-tercero/", {"propuesta_id": r.propuesta.id}, follow=True)
        self.assertContains(r2, "confirmado como proveedor con la subcuenta 201-02-001")
        with self.ctx(periodo=ENE):
            t = Tercero.objects.get(rfc=TEC)
            self.assertEqual(sorted(t.roles.values_list("moneda", "subcuenta_id")), [("MXN", "201-01-001"), ("USD", "201-02-001")])

    def test_sin_habilitar_la_moneda_la_propuesta_espera(self):
        """Empresa sin dólares habilitados: el tercero no tiene dónde vivir en USD y la propuesta lo dice."""
        xml = xml_cfdi(uuid=uuid_sintetico("F3/C-901"), emisor=CLOUD, receptor=(MIC, NOMBRES[MIC]), fecha="2027-01-05T10:00:00", serie="C", folio="901",
                       moneda="USD", conceptos=[concepto("Suscripción", "500.00", clave="43231500")])
        with self.ctx(self.b, periodo=ENE):
            r = registrar_cfdi("C-901.xml", xml)
            self.assertTrue(r.propuesta.pendiente)
            with self.assertRaises(terceros.ErrorTercero) as cm:
                terceros.confirmar_tercero(Tercero.objects.get(rfc=CLOUD[0]), "proveedor", "USD")
            self.assertEqual(cm.exception.codigo, "TER-SUBCUENTA")


# ════════════════════════════════════════════════════════════════════════════════ P3 · enero con banco en dólares
@HOY
@ajustes
class P3Enero(Base, TestCase):
    @classmethod
    def setUpTestData(cls):
        nucleo(cls)

        def rq19():
            malas = [c for c in cartera.verificar_control() if not c["coincide"]]
            assert not malas, malas
        cls.k = p3(cls.a, cls.contador, cls.aux_a, cls.fiscal, hasta="valuacion", tras_validar=rq19)
        cls.con, cls.aux, cls.fis, cls.soc = (cliente(u) for u in (cls.contador, cls.aux_a, cls.fiscal, cls.socio))

    def L(self, nombre):
        return lineas(self.k.polizas[nombre])

    def test_reconocimiento_cada_cfdi_al_tipo_de_su_fecha(self):
        with self.ctx(rol="contador", periodo=ENE):
            self.assertEqual(self.L("D-01"), [(CXC_USD, "199520.00", "0.00"), (V, "0.00", "172000.00"), (I9, "0.00", "27520.00")])
            self.assertEqual(self.L("D-02"), [(SOFTWARE, "8625.00", "0.00"), (A9, "1380.00", "0.00"), (CXP_USD, "0.00", "10005.00")])
            self.assertEqual(self.L("D-03"), [(CXC_USD_2, "40368.00", "0.00"), (V, "0.00", "34800.00"), (I9, "0.00", "5568.00")])
            l = PolizaLinea.objects.get(poliza_id=self.k.polizas["D-01"].poliza_id, cuenta_id=CXC_USD)
            self.assertEqual((l.moneda, l.importe_original, l.tipo_cambio, l.tc_fuente), ("USD", D("11600.00"), D("17.200000"), "FIX"))
            d = self.doc("V-301")
            self.assertEqual((d.total, d.total_original, d.iva), (D("199520.00"), D("11600.00"), D("27520.00")))

    def test_banco_en_dolares_pago_directo_y_compra_en_pesos(self):
        with self.ctx(rol="contador", periodo=ENE):
            self.assertEqual(self.L("E-01"), [(ANTICIPADOS, "20760.00", "0.00"), (A8, "3321.60", "0.00"), (BU, "0.00", "24081.60")])
            self.assertEqual(self.L("E-02"), [("156-01-000", "20000.00", "0.00"), (A8, "3200.00", "0.00"), (BM, "0.00", "23200.00")])
            b = PolizaLinea.objects.get(poliza_id=self.k.polizas["E-01"].poliza_id, cuenta_id=BU)
            self.assertEqual((b.moneda, b.importe_original, b.tipo_cambio, b.tc_fuente), ("USD", D("1392.00"), D("17.300000"), "FIX"))

    def test_cobros_a_valor_en_libros_con_iva_historico(self):
        """I-01 · USD 5,800 a 17.50 en el banco en dólares: el cliente sale a 17.20 (99,760.00) y la utilidad realizada es 1,740.00.
        I-02 · V-302 completa cobrada en pesos (40,832.00 = USD 2,320 a 17.60): utilidad 464.00."""
        with self.ctx(rol="contador", periodo=ENE):
            self.assertEqual(self.L("I-01"), [(BU, "101500.00", "0.00"), (I9, "13760.00", "0.00"), (CXC_USD, "0.00", "99760.00"),
                                              (I8, "0.00", "13760.00"), (UTILIDAD, "0.00", "1740.00")])
            self.assertEqual(self.L("I-02"), [(BM, "40832.00", "0.00"), (I9, "5568.00", "0.00"), (CXC_USD_2, "0.00", "40368.00"),
                                              (I8, "0.00", "5568.00"), (UTILIDAD, "0.00", "464.00")])
            c = PolizaLinea.objects.get(poliza_id=self.k.polizas["I-01"].poliza_id, cuenta_id=CXC_USD)
            self.assertEqual((c.importe_original, c.tipo_cambio, c.tc_fuente), (D("5800.00"), D("17.200000"), "libros"))
            self.assertEqual(self.saldos_doc("V-302"), ("0.00", "0.00"))
            a = Aplicacion.objects.get(documento=self.doc("V-301"))
            self.assertEqual((a.importe, a.importe_original, a.iva_trasladado), (D("99760.00"), D("5800.00"), D("13760.00")))

    def test_valuacion_al_cierre_tres_partidas_tres_decisiones(self):
        with self.ctx(rol="contador", periodo=ENE):
            self.assertEqual(self.L("VA-01"), [(CXC_USD, "2900.00", "0.00"), (UTILIDAD, "0.00", "2900.00")])
            self.assertEqual(self.L("VA-02"), [(PERDIDA, "261.00", "0.00"), (CXP_USD, "0.00", "261.00")])
            self.assertEqual(self.L("VA-03"), [(BU, "4103.20", "0.00"), (UTILIDAD, "0.00", "4103.20")])
            self.assertEqual([p.folio for p in Poliza.objects.filter(tipo="valuacion").order_by("id")], ["VA-01", "VA-02", "VA-03"])
            self.assertEqual(self.saldos_doc("V-301"), ("102660.00", "5800.00"))
            self.assertEqual(self.saldos_doc("C-301"), ("10266.00", "580.00"))
            vs = valuaciones(ENE)
            self.assertEqual([(v.documento_id and v.documento.folio, v.cuenta_id, f"{v.unidades:.2f}", f"{v.valor_valuado:.2f}", f"{v.diferencia:.2f}") for v in vs],
                             [("V-301", CXC_USD, "5800.00", "102660.00", "2900.00"), ("C-301", CXP_USD, "580.00", "10266.00", "261.00"),
                              (None, BU, "9408.00", "166521.60", "4103.20")])
            # El 31/01/2027 es domingo: el tipo de cierre es el determinado el viernes 29.
            self.assertEqual(vs[0].tipo_cambio_ref.fecha_determinacion, date(2027, 1, 29))
            estados = {p.referencia: p.estado for p in dolares.partidas(ENE)}
            self.assertEqual(estados, {"V-301": "valuada", "C-301": "valuada", BU: "valuada"})
            n = Poliza.objects.count()
        for ref in ("V-301", "C-301", BU):                                               # repetir: 0 pólizas
            self.assertFalse(self.k.valua("x", ENE, ref).nuevo)
        with self.ctx(rol="contador", periodo=ENE):
            self.assertEqual((Poliza.objects.count(), Valuacion.objects.count()), (n, 3))

    def test_p3_cifras_de_enero(self):
        """P3 · banco USD 9,408 valuado en 166,521.60; banco MXN 217,632.00; resultado de enero 204,974.53."""
        fin = date(2027, 1, 31)
        with self.ctx(rol="contador", periodo=ENE):
            from libro.contabilidad import unidades_y_libros
            self.assertEqual(unidades_y_libros(BU, fin), (D("9408.00"), D("166521.60")))
            self.assertEqual(consultas.saldo(BM, hasta=fin), D("217632.00"))
            self.assertEqual(resultado(fin, desde=date(2027, 1, 1)), D("204974.53"))
            self.assertEqual(consultas.saldo(PERDIDA, hasta=fin) + consultas.saldo(UTILIDAD, hasta=fin), D("-8946.20"))
            self.assertEqual(consultas.verificar_saldos(), [])
            self.control()

    def test_flujo_con_efecto_cambiario_en_renglon_aparte(self):
        """NIF B-2 · operación 115,050.40, inversión (20,000.00) y efecto por cambios en el valor del efectivo 4,103.20."""
        with self.ctx(rol="contador", periodo=ENE):
            f = dolares.flujo_de_efectivo(date(2027, 1, 1), date(2027, 1, 31))
            self.assertEqual((f["operacion"], f["inversion"], f["financiamiento"], f["efecto_cambiario"]),
                             (D("115050.40"), D("-20000.00"), D("0.00"), D("4103.20")))
            self.assertEqual((f["inicial"], f["final"], f["libros"]), (D("285000.00"), D("384153.60"), D("384153.60")))

    def test_conciliacion_del_banco_en_dolares_en_unidades(self):
        with self.ctx(rol="contador", periodo=ENE):
            cb = CuentaBancaria.objects.get(cuenta_id=BU)
            self.assertEqual(cb.moneda, "USD")
            c = bancos.conciliar(cb, ENE)
            self.assertEqual((c["saldo_banco"], c["libros"], c["diferencia"], c["sin_poliza"], c["transito"]), (D("9408.00"), D("9408.00"), D("0.00"), [], []))
            c = bancos.conciliar(CuentaBancaria.objects.get(cuenta_id=BM), ENE)
            self.assertEqual((c["saldo_banco"], c["libros"], c["diferencia"]), (D("217632.00"), D("217632.00"), D("0.00")))

    def test_papel_fiscal_iva_al_tipo_del_dof(self):
        """N-12 · el IVA cobrado en libros (13,760.00) y el que resulta con el tipo fiscal del día (USD 800 × 17.50 = 14,000.00): 240.00
        de diferencia, en papel aparte. Donde falta el tipo fiscal, se dice."""
        with self.ctx(rol="fiscalista", periodo=ENE):
            papel = {f["documento"].folio: f for f in dolares.papel_fiscal(ENE)}
            uno = papel["V-301"]
            self.assertEqual((uno["iva_unidades"], uno["iva_libros"], uno["fiscal"].valor, uno["iva_fiscal"], uno["diferencia"]),
                             (D("800.00"), D("13760.00"), D("17.500000"), D("14000.00"), D("240.00")))
            self.assertEqual(uno["fiscal"].fuente, "DOF")
            dos = papel["V-302"]
            self.assertEqual((dos["iva_unidades"], dos["iva_libros"], dos["fiscal"], dos["iva_fiscal"], dos["diferencia"]),
                             (D("320.00"), D("5568.00"), None, None, None))
            # El tipo fiscal no toca los libros: no hay póliza por él.
            self.assertFalse(PolizaLinea.objects.filter(tc_fuente="DOF").exists())

    def test_layout_en_moneda_extranjera_reglas(self):
        k = self.k
        k.importa(BU, "bbva_usd_2027-02.csv", [("U-0901", "2027-02-03", "WIRE IN", "0", "1000.00"), ("U-0902", "2027-02-04", "WIRE OUT", "100.00", "0")],
                  "9408.00", FEB, fecha_ini="2027-02-01", fecha_fin="2027-02-05")
        for args, kw, codigo in ((("U-0901", "cobro"), dict(aplicaciones=[("V-301", "1000.00")]), "LAY-TC"),                 # sin tipo del 03/02
                                 (("U-0901", "cobro"), dict(aplicaciones=[("V-301", "1000.00")], tc="17.45", tc_fuente="FIX"), "LAY-TC"),
                                 (("U-0902", "pago"), dict(aplicaciones=[("C-301", "100.00")], tc="17,45", tc_fuente="banco"), "LAY-TC"),
                                 (("U-0902", "traspaso"), dict(desglose=[(BM, "100.00", "")], clave="TR-1", tc="17.45", tc_fuente="banco"), "LAY-MONEDA")):
            with self.assertRaises(bancos.ErrorBanco, msg=str(args)) as cm:
                k.identifica(*args, periodo=FEB, **kw)
            self.assertEqual(cm.exception.codigo, codigo, cm.exception.mensaje)
        r = k.identifica("U-0901", "cobro", aplicaciones=[("V-301", "1000.00")], periodo=FEB, tc="17.4500", tc_fuente="banco",
                         evidencia="Comprobante del banco con el tipo aplicado")
        with self.ctx(periodo=FEB):
            lay = r.layout
            self.assertEqual((lay.tipo_cambio, lay.tc_fuente), (D("17.450000"), "banco"))
            self.assertEqual(r.propuesta.pendiente, "")

    def test_pantalla_movimiento_del_banco_en_dolares(self):
        """El movimiento de una cuenta en dólares pide su tipo: el registrado del día o el que aplicó el banco, con su fuente."""
        from libro.models import MovimientoBancario
        self.k.importa(BU, "bbva_usd_2027-02.csv", [("U-0901", "2027-02-03", "WIRE IN NORTHWIND", "0", "1000.00")], "9408.00", FEB,
                       fecha_ini="2027-02-01", fecha_fin="2027-02-05")
        with self.ctx(periodo=FEB):
            m, d = MovimientoBancario.objects.get(mov_id="U-0901"), self.doc("V-301")
        base = f"/e/{SNO}/{FEB}/bancos/movimiento/{m.id}"
        pagina = self.aux.get(f"{base}/")
        self.assertContains(pagina, 'id="fx_tc"')
        self.assertContains(pagina, "V-301")
        datos = {"naturaleza": "cobro", f"ap_{d.id}": "1000.00", "evidencia": "Aviso de pago del cliente"}
        self.assertContains(self.aux.post(f"{base}/identificar/", datos, follow=True), "LAY-TC")          # el 03/02 no tiene tipo registrado
        r = self.aux.post(f"{base}/identificar/", {**datos, "tc": "17.4500", "tc_fuente": "banco"}, follow=True)
        self.assertContains(r, "Layout v1 confirmado")
        with self.ctx(periodo=FEB):
            prop = Propuesta.objects.get(evento_origen="U-0901", estado="preparada")
        ficha = self.aux.get(f"/e/{SNO}/{FEB}/bandeja/", {"p": prop.id})
        for texto in ("USD 1,000.00 × 17.45 (banco)", "USD 1,000.00 × 17.70 (valor en libros)", "17,450.00", "17,700.00", "250.00"):
            self.assertContains(ficha, texto)                                            # pérdida realizada: 17,450.00 − 17,700.00

    # ── Pantalla
    def test_pantalla_dolares(self):
        r = self.con.get(f"{A_ENE}/dolares/")
        self.assertEqual(r.status_code, 200)
        html = r.content.decode()
        for texto in ("Valuación al 31/01", "9,408.00", "166,521.60", "4,103.20", "102,660.00", "10,266.00", "VA-01", "VA-02", "VA-03",
                      "sin reversión", "115,050.40", "(20,000.00)", "Efecto por cambios en el valor del efectivo", "14,000.00", "240.00",
                      "FIX publicado", "DOF"):
            self.assertIn(texto, html, texto)
        self.assertNotIn("btn_valuar", html)                                             # todo valuado: no hay nada que validar
        self.assertContains(self.aux.get(f"{A_ENE}/dolares/"), "Valuación al 31/01")
        self.assertContains(self.con.get(f"{A_ENE}/bancos/"), f'href="{A_ENE}/dolares/"')
        # Otra empresa no ve nada de ésta (DEC-19)
        otra = self.con.get(f"{B_ENE}/dolares/")
        self.assertContains(otra, "no tiene habilitados los dólares")
        self.assertNotContains(otra, "166,521.60")
        self.assertEqual(self.aux.get(f"{B_ENE}/dolares/").status_code, 404)

    def test_pantalla_permisos(self):
        """El auxiliar no valúa, no registra tipos ni cambia la política; el fiscalista registra sólo el tipo fiscal."""
        for ruta, datos in (("valuar", {"partida": BU, "huella": "x"}), ("politica", {"con_reversion": "1", "fuente": "x", "desde": "2027-02-01"}),
                            ("habilitar", {}), ("tipo", {"fecha": "2027-02-02", "valor": "17.5", "referencia": "DOF del día"})):
            self.assertEqual(self.aux.post(f"{A_ENE}/dolares/{ruta}/", datos).status_code, 403, ruta)
            self.assertEqual(self.soc.post(f"{A_ENE}/dolares/{ruta}/", datos).status_code, 403, ruta)
        self.assertEqual(self.fis.post(f"{A_ENE}/dolares/valuar/", {"partida": BU, "huella": "x"}).status_code, 403)
        r = self.fis.post(f"{A_ENE}/dolares/tipo/", {"fecha": "2027-02-02", "valor": "17.5", "referencia": "DOF del día", "finalidad": "contable"}, follow=True)
        self.assertContains(r, "TC-PERMISO")
        r = self.fis.post(f"{A_ENE}/dolares/tipo/", {"fecha": "2027-01-25", "valor": "17.6100", "referencia": "DOF del 22/01/2027", "finalidad": "fiscal"},
                          follow=True)
        self.assertContains(r, "Tipo fiscal de USD del 25/01/2027: 17.61")
        self.assertEqual(self.con.get(f"{A_ENE}/dolares/valuar/").status_code, 405)

    def test_pantalla_valuar_una_partida(self):
        """En febrero el contador registra el tipo de cierre y valida UNA partida: la que ve, con su huella."""
        r = self.con.get(f"{A_ENE.replace(ENE, FEB)}/dolares/")
        self.assertContains(r, "Falta el tipo de cierre del 28/02/2027")
        self.assertNotContains(r, "btn_valuar")
        base = f"/e/{SNO}/{FEB}/dolares"
        r = self.con.post(f"{base}/tipo/", {"fecha": "2027-02-28", "valor": "17.9000", "referencia": "DOF del 01/03/2027", "finalidad": "contable"}, follow=True)
        self.assertContains(r, "TC-FECHA")                                               # domingo: ¿de qué día hábil?
        r = self.con.post(f"{base}/tipo/", {"fecha": "2027-02-28", "valor": "17.9000", "referencia": "DOF del 01/03/2027", "finalidad": "contable",
                                            "determinacion": "2027-02-26"}, follow=True)
        self.assertContains(r, "Tipo contable de USD del 28/02/2027: 17.90")
        self.assertEqual(r.content.decode().count('class="btn_valuar'), 3)
        with self.ctx(rol="contador", periodo=FEB):
            p = self.partida(FEB, BU)
            self.assertEqual((p.unidades, p.libros, p.valuado, p.diferencia), (D("9408.00"), D("166521.60"), D("168403.20"), D("1881.60")))
            n = Poliza.objects.count()
        r = self.aux.post(f"{base}/valuar/", {"partida": BU, "huella": p.huella})
        self.assertEqual(r.status_code, 403)
        r = self.con.post(f"{base}/valuar/", {"partida": BU, "huella": "0" * 64}, follow=True)
        self.assertContains(r, "C12 · La propuesta cambió desde que la viste.")
        r = self.con.post(f"{base}/valuar/", {"partida": BU, "huella": p.huella}, follow=True)
        self.assertContains(r, "Valuación publicada: VA-04. Sólo esa partida.")
        self.assertEqual(r.content.decode().count('class="btn_valuar'), 2)               # las otras dos siguen esperando su decisión
        r = self.con.post(f"{base}/valuar/", {"partida": BU, "huella": p.huella}, follow=True)
        self.assertContains(r, "0 pólizas nuevas")
        with self.ctx(rol="contador", periodo=FEB):
            self.assertEqual(Poliza.objects.count(), n + 1)

    def test_barreras_de_la_base(self):
        """Un solo escritor: la valuación sólo la escribe el servicio; ni la empresa ni el dueño la editan o la borran."""
        with self.ctx(rol="contador", periodo=ENE):
            v = Valuacion.objects.first()
            from django.db import connection
            for sql in ("UPDATE valuacion SET diferencia = 1 WHERE id = %s", "DELETE FROM valuacion WHERE id = %s",
                        "INSERT INTO valuacion (periodo, fecha, cuenta, moneda, unidades, valor_libros, tipo_cambio, tipo_cambio_id, valor_valuado, "
                        "diferencia, politica, poliza_id) SELECT periodo, fecha, cuenta, moneda, unidades, valor_libros, tipo_cambio, tipo_cambio_id, "
                        "valor_valuado, diferencia, politica, poliza_id FROM valuacion WHERE id = %s"):
                with self.assertRaises(DatabaseError, msg=sql) as cm, transaction.atomic():
                    with connection.cursor() as c:
                        c.execute(sql, [v.id])
                self.assertIn("permission denied", str(cm.exception))
            with self.assertRaises(DatabaseError) as cm, transaction.atomic():
                with connection.cursor() as c:
                    c.execute("UPDATE documento_cartera SET insoluto_original = 1 WHERE total_original IS NOT NULL")
            self.assertIn("permission denied", str(cm.exception))
        # Ni el dueño de la base: la valuación no se edita ni se borra, y un documento no queda con pesos sin dólares (o al revés).
        for sql in ("UPDATE @.valuacion SET diferencia = 1 WHERE id = %s", "DELETE FROM @.valuacion WHERE id = %s",
                    "UPDATE @.documento_cartera SET insoluto_original = 0 WHERE total_original IS NOT NULL AND id <> %s AND insoluto > 0",
                    "UPDATE @.documento_cartera SET insoluto_original = NULL WHERE total_original IS NOT NULL AND id <> %s"):
            with self.assertRaises(DatabaseError, msg=sql), transaction.atomic():
                sql_dueno(self.a, sql, [v.id])


# ════════════════════════════════════════════════════════════════════════════════ P3 · febrero liquida lo valuado
@HOY
@ajustes
class P3Febrero(Base, TestCase):
    @classmethod
    def setUpTestData(cls):
        nucleo(cls)
        cls.k = p3(cls.a, cls.contador, cls.aux_a, cls.fiscal, hasta="febrero")

    def test_febrero_liquida_desde_el_valor_valuado(self):
        """I-03 · USD 5,800 a 17.45 = 101,210.00 contra 102,660.00 en libros: pérdida 1,450.00.
        E-03 · USD 580 pagados con 10,208.00 contra 10,266.00: utilidad 58.00. Las dos partidas quedan en cero."""
        with self.ctx(rol="contador", periodo=FEB):
            self.assertEqual(lineas(self.k.polizas["I-03"]), [(BU, "101210.00", "0.00"), (I9, "13760.00", "0.00"), (PERDIDA, "1450.00", "0.00"),
                                                              (CXC_USD, "0.00", "102660.00"), (I8, "0.00", "13760.00")])
            self.assertEqual(lineas(self.k.polizas["E-03"]), [(CXP_USD, "10266.00", "0.00"), (A8, "1380.00", "0.00"), (BM, "0.00", "10208.00"),
                                                              (A9, "0.00", "1380.00"), (UTILIDAD, "0.00", "58.00")])
            for folio in ("V-301", "V-302", "C-301"):
                self.assertEqual(self.saldos_doc(folio), ("0.00", "0.00"), folio)
            for cuenta in (CXC_USD, CXC_USD_2, CXP_USD, I9, A9):
                self.assertEqual(consultas.saldo(cuenta), D("0.00"), cuenta)
            self.control()                                                               # submayores = mayor
            self.assertEqual(consultas.verificar_saldos(), [])
            from libro.contabilidad import unidades_y_libros
            self.assertEqual(unidades_y_libros(BU, date(2027, 2, 28)), (D("15208.00"), D("267731.60")))
            self.assertEqual(consultas.saldo(BM), D("207424.00"))
            f = dolares.flujo_de_efectivo(date(2027, 2, 1), date(2027, 2, 28))
            self.assertEqual((f["operacion"], f["efecto_cambiario"], f["final"]), (D("91002.00"), D("0.00"), f["libros"]))
            # Las valuaciones de enero siguen ahí: lo publicado no se edita.
            self.assertEqual(len(valuaciones(ENE)), 3)
            self.assertEqual([p.estado for p in dolares.partidas(ENE)], ["valuada", "valuada", "valuada"])
