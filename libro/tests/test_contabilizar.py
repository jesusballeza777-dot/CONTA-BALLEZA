"""F01.3 · contabilizar(): una prueba por comprobación C01–C12 con el mensaje de la tabla 6.2 (biblia §6.2).

Cada rechazo se verifica con su código, su mensaje exacto y que no dejó nada escrito.
"""
from datetime import date
from decimal import Decimal as D

from django.db import connection
from django.test import TestCase

from despacho.contexto import contexto_empresa
from despacho.models import Asignacion
from libro import catalogo
from libro.contabilidad import Rechazo, clave_idempotente, huella_propuesta, linea
from libro.layout import confirmar_layout
from libro.models import Aplicacion, Bitacora, Cuenta, DocumentoCartera, Poliza, PolizaLinea, SaldoCuenta, Sucursal
from libro.periodos import ErrorPeriodo, cerrar_periodo, reabrir_periodo

from .base import BANCO, BANCO_USD, CAPITAL, MIC, PER, RENTA, SNO, VENTAS, Nucleo, ajustes, nucleo


@ajustes
class Comprobaciones(Nucleo, TestCase):
    @classmethod
    def setUpTestData(cls):
        nucleo(cls)

    # ── C01 ─────────────────────────────────────────────────────────────────────────────────────────
    def test_c01_usuario_rol_y_rfc_autorizados(self):
        msg = "No tienes permiso en esta empresa."
        with self.ctx(rol="fiscalista"):                                   # rol sin permiso de contabilizar
            self.assertRechazo("C01", msg, self.simple())
        with self.ctx(rol="socio"):
            self.assertRechazo("C01", msg, self.simple())
        with self.ctx(usuario_=self.aux_b, rol="auxiliar"):                # auxiliar de OTRA empresa con rol «declarado»
            self.assertRechazo("C01", msg, self.simple())
        with self.ctx(usuario_=self.aux_a, rol="contador"):                # rol del contexto ≠ rol vigente
            self.assertRechazo("C01", msg, self.simple())
        with self.ctx():                                                   # la empresa no coincide con la de la ruta
            self.assertRechazo("C01", msg, self.simple(), rfc=MIC)
            self.assertEqual(Bitacora.objects.filter(evento="CONTABILIZAR_DENEGADO").count(), 5)

    def test_c01_asignacion_revocada_surte_efecto_de_inmediato(self):
        with self.ctx():
            self.assertTrue(self.val(self.simple()).nuevo)
        Asignacion.objects.filter(usuario=self.aux_a, empresa=self.a).update(vigente_hasta=date(2026, 1, 1))
        with self.ctx():
            self.assertRechazo("C01", "No tienes permiso en esta empresa.", self.simple())

    # ── C02 ─────────────────────────────────────────────────────────────────────────────────────────
    def test_c02_clave_de_otra_empresa_no_revela_el_folio(self):
        clave_mic = clave_idempotente(MIC, "PROVISION", "uuid-1", 1)
        with self.ctx(self.b):
            folio_mic = self.val(self.simple(), clave=clave_mic, empresa=self.b).folio
        with self.ctx(self.a):
            e = self.assertRechazo("C02", "La clave pertenece a otra empresa.", self.simple(), clave=clave_mic)
            self.assertNotIn(folio_mic, e.mensaje + e.accion)
            self.assertEqual(Poliza.objects.count(), 0)
            for mala in ("", "sin-dueño", "|x", "no_es_rfc|x"):
                self.assertRechazo("C02", None, self.simple(), clave=mala)

    def test_c02_reintento_devuelve_el_mismo_folio_con_0_efectos(self):
        """V-36 · Reintento con la misma clave → mismo folio, 0 efectos."""
        clave = clave_idempotente(SNO, "MANUAL", "doble-clic")
        with self.ctx():
            p = self.simple("11600.00")
            r1 = self.val(p, clave=clave)
            antes = self.conteos(), list(SaldoCuenta.objects.values_list("cuenta_id", "debe", "haber").order_by("cuenta_id"))
            r2 = self.val(p, clave=clave)
            r3 = self.val(self.simple("99.00"), clave=clave)             # aunque la propuesta llegue distinta
            self.assertEqual((r2.identica, r3.identica), (True, False), "Auditoría: si lo enviado no es lo publicado, se dice")
            self.assertEqual((r1.folio, r1.nuevo), ("D-01", True))
            self.assertEqual([(r.folio, r.poliza_id, r.nuevo) for r in (r2, r3)], [("D-01", r1.poliza_id, False)] * 2)
            self.assertEqual((self.conteos(), list(SaldoCuenta.objects.values_list("cuenta_id", "debe", "haber").order_by("cuenta_id"))), antes)
            self.assertEqual(Bitacora.objects.filter(evento="POLIZA_REPETIDA").count(), 2)
            self.assertEqual(Bitacora.objects.filter(evento="POLIZA_CONTABILIZADA").count(), 1)

    # ── C03 ─────────────────────────────────────────────────────────────────────────────────────────
    def test_c03_periodo_cerrado(self):
        with self.ctx(rol="contador"):
            cerrar_periodo(PER, "Cierre de prueba")
        with self.ctx():
            e = self.assertRechazo("C03", "Diciembre 2026 está cerrado. Solicita reapertura.", self.simple())
            self.assertIn("reapertura", e.accion)
            with self.assertRaises(ErrorPeriodo):                          # el auxiliar no reabre
                reabrir_periodo(PER, "No me toca")
        with self.ctx(rol="contador"):
            reabrir_periodo(PER, "Faltó una póliza")
            self.assertEqual(list(Bitacora.objects.filter(evento__startswith="PERIODO_").values_list("evento", flat=True)),
                             ["PERIODO_REABIERTO", "PERIODO_CERRADO"])
        with self.ctx():
            self.assertEqual(self.val(self.simple()).folio, "D-01")

    def test_c03_periodo_en_cierre_tampoco_recibe(self):
        from .base import sql_dueno
        sql_dueno(self.a, "UPDATE @.periodo SET estado = 'en_cierre' WHERE anio_mes = %s", [PER])
        with self.ctx():
            self.assertRechazo("C03", "Diciembre 2026 está en proceso de cierre.", self.simple())

    # ── C04 ─────────────────────────────────────────────────────────────────────────────────────────
    def test_c04_fecha_fuera_del_periodo(self):
        with self.ctx():
            self.assertRechazo("C04", "La fecha 02/01 no pertenece a diciembre.", self.simple(fecha=date(2027, 1, 2)))
            self.assertRechazo("C04", "La fecha 30/11 no pertenece a diciembre.", self.simple(fecha=date(2026, 11, 30)))
            self.assertRechazo("C04", None, self.simple(fecha="no-es-fecha"))
            self.assertRechazo("C04", None, self.simple(tipo="traspaso"))
            self.assertRechazo("C04", None, self.simple(fecha=date(2031, 5, 1)), periodo="2031-05")     # periodo que no existe
            self.assertTrue(self.val(self.simple(fecha=date(2026, 12, 31))).nuevo)

    def test_c04_regla_de_fecha_por_tipo(self):
        with self.ctx(rol="contador"):
            e = self.assertRechazo("C04", None, self.simple(tipo="cierre", fecha=date(2026, 12, 15)))
            self.assertIn("último día", e.mensaje)
            self.assertRechazo("C04", None, self.simple(tipo="valuacion", fecha=date(2026, 12, 30)))
            # Auditoría F03–F04FX · la valuación no se captura a mano: pasa la regla de fecha y la detiene C10 (DEC-37).
            e = self.assertRechazo("C10", None, self.simple(tipo="valuacion", fecha=date(2026, 12, 31)))
            self.assertIn("no se captura a mano", e.mensaje)
            self.assertEqual(self.val(self.simple(tipo="cierre", fecha=date(2026, 12, 31))).folio, "CI-01")

    # ── C05 ─────────────────────────────────────────────────────────────────────────────────────────
    def test_c05_evento_economico_unico(self):
        with self.ctx():
            r, _ = self.provision("V-001", "11600.00", "10000.00", "1600.00")
            self.assertEqual(r.folio, "D-01")
            p = self.pol([linea(self.CXC, debe="11600.00", documento="V-001"), linea(VENTAS, haber="10000.00"), linea("209-01-000", haber="1600.00")],
                         evento=("PROVISION", "uuid-V-001", 1, "V-001"))
            self.assertRechazo("C05", "V-001 ya tiene provisión: D-01.", p)             # otra clave, mismo evento
            # Otra versión del mismo origen sí es otro evento (lo decide quien arma la propuesta).
            p2 = self.pol([linea(RENTA, debe="1.00"), linea(BANCO, haber="1.00")], evento=("PROVISION", "uuid-V-001", 2, "V-001"))
            self.assertTrue(self.val(p2).nuevo)
            self.assertRechazo("C05", None, self.pol([linea(RENTA, debe="1.00"), linea(BANCO, haber="1.00")], evento=("", "", 1)))

    def test_c05_una_sola_apertura(self):
        ap = lambda n: self.pol([linea(BANCO, debe="30000.00"), linea(CAPITAL, haber="30000.00")], tipo="apertura",
                                fecha=date(2026, 11, 30), evento=("APERTURA", n, 1, "Apertura"), evidencia="Acta constitutiva")
        with self.ctx():
            self.assertEqual(self.val(ap("2026-12")).folio, "AP-00")
            self.assertRechazo("C05", "Apertura ya está contabilizado (apertura): AP-00.", ap("2026-12"))
            self.assertRechazo("C05", "La empresa ya tiene apertura: AP-00.", ap("otra"))

    # ── C06 ─────────────────────────────────────────────────────────────────────────────────────────
    def test_c06_cuenta_inexistente_acumulativa_inactiva_o_sin_rubro(self):
        with self.ctx():
            self.assertRechazo("C06", "La cuenta 601-55 no existe o es acumulativa.", self.simple(cargo="601-55"))
            self.assertRechazo("C06", "La cuenta 102-01 no existe o es acumulativa.", self.simple(cargo="102-01"))
            self.assertRechazo("C06", "La cuenta 102 no existe o es acumulativa.", self.simple(abono="102"))
            self.assertRechazo("C06", None, self.simple(cargo="no es cuenta"))
            self.assertRechazo("C06", None, self.simple(cargo=""))
        with self.ctx(rol="contador"):
            catalogo.cambiar_estado_cuenta("601-07-000", False)
            nueva = catalogo.crear_cuenta(codigo="610", nombre="Otros gastos", tipo="resultados", naturaleza="deudora",
                                          agrupador_sat="610", clase_flujo="operacion")
            self.assertTrue(nueva.pendiente_mapeo)
        with self.ctx():
            self.assertRechazo("C06", "La cuenta 601-07-000 está inactiva.", self.simple(cargo="601-07-000"))
            self.assertTrue(self.val(self.simple(cargo="610-00-000")).nuevo)             # pendiente de mapeo permitido
            Cuenta.objects.filter(codigo="610-00-000").update(pendiente_mapeo=False)     # sin rubro y sin registro de pendiente
            self.assertRechazo("C06", "La cuenta 610-00-000 no tiene rubro ni está registrada como pendiente de mapeo.",
                               self.simple(cargo="610-00-000"))
            # La subcuenta de un tercero no admite otro tercero en la línea.
            p = self.pol([linea(self.CXC, debe="10.00", tercero_id=self.prov_id), linea(VENTAS, haber="10.00")])
            self.assertRechazo("C06", None, p)

    # ── C07 ─────────────────────────────────────────────────────────────────────────────────────────
    def test_c07_cuadre_por_un_centavo(self):
        with self.ctx():
            p = self.pol([linea(RENTA, debe="12000.00"), linea(BANCO, haber="11999.99")])
            self.assertRechazo("C07", "Cargos 12,000.00 ≠ abonos 11,999.99 (diferencia 0.01).", p)
            p = self.pol([linea(RENTA, debe=D("0.01")), linea(BANCO, haber=D("0.02"))])
            self.assertRechazo("C07", "Cargos 0.01 ≠ abonos 0.02 (diferencia 0.01).", p)

    def test_c07_importes_decimales_y_un_solo_lado(self):
        casos = {
            "ambos lados": [linea(RENTA, debe="100.00", haber="100.00"), linea(BANCO, haber="0.00", debe="0.00")],
            "ambos lados aunque cuadre": [linea(RENTA, debe="100.00", haber="50.00"), linea(BANCO, haber="50.00")],
            "línea en cero": [linea(RENTA, debe="100.00"), linea(BANCO, haber="100.00"), linea(VENTAS)],
            "float": [linea(RENTA, debe=100.10), linea(BANCO, haber="100.10")],
            "tres decimales": [linea(RENTA, debe="100.105"), linea(BANCO, haber="100.105")],
            "negativo": [linea(RENTA, debe="-100.00"), linea(BANCO, haber="-100.00")],
            "ilegible": [linea(RENTA, debe="cien"), linea(BANCO, haber="100.00")],
            "NaN": [linea(RENTA, debe="NaN"), linea(BANCO, haber="NaN")],
            "una sola línea": [linea(RENTA, debe="100.00")],
            "sin líneas": [],
        }
        with self.ctx():
            for nombre, lineas in casos.items():
                with self.subTest(nombre):
                    self.assertRechazo("C07", None, self.pol(lineas))
            self.assertTrue(self.val(self.pol([linea(RENTA, debe="1,250.50"), linea(BANCO, haber=D("1250.5"))])).nuevo)
            self.assertEqual(PolizaLinea.objects.get(cuenta_id=RENTA).debe, D("1250.50"))

    # ── C08 ─────────────────────────────────────────────────────────────────────────────────────────
    def test_c08_moneda_extranjera_con_tipo_de_cambio_y_fuente(self):
        usd = lambda **k: [linea(BANCO_USD, debe="1725.00", moneda="USD", **k), linea(CAPITAL, haber="1725.00")]
        msg = "Línea en USD sin tipo de cambio o sin fuente."
        with self.ctx():
            self.assertRechazo("C08", msg, self.pol(usd()))
            self.assertRechazo("C08", msg, self.pol(usd(importe_original="100.00", tipo_cambio="17.25")))                    # sin fuente
            self.assertRechazo("C08", msg, self.pol(usd(importe_original="100.00", tc_fuente="FIX")))                          # sin tipo
            self.assertRechazo("C08", msg, self.pol(usd(importe_original="100.00", tipo_cambio="17.25", tc_fuente="internet")))
            self.assertRechazo("C08", msg, self.pol(usd(importe_original="100.00", tipo_cambio="0", tc_fuente="FIX")))
            e = self.assertRechazo("C08", None, self.pol(usd(importe_original="100.00", tipo_cambio="17.30", tc_fuente="FIX")))
            self.assertIn("1,730.00", e.mensaje)                                                                               # equivalente ≠ original × tipo
            self.assertRechazo("C08", None, self.pol(usd(importe_original="100.00", tipo_cambio=17.25, tc_fuente="FIX")))      # float
            self.assertRechazo("C08", None, self.pol(usd(importe_original="100.00", tipo_cambio="17.1234567", tc_fuente="FIX")))
            self.assertRechazo("C08", None, self.pol([linea(RENTA, debe="10.00", moneda="EUR"), linea(BANCO, haber="10.00")]))
            self.assertRechazo("C08", None, self.pol([linea(RENTA, debe="10.00", tipo_cambio="1"), linea(BANCO, haber="10.00")]))  # MXN con tipo
            # F04FX · «FIX» es el tipo publicado y vive en la tabla con su fuente y sus fechas (RQ-35): sin registro, la línea espera.
            self.assertRechazo("C08", "Línea en USD sin tipo de cambio: no hay tipo contable registrado para el 05/12/2026.",
                               self.pol(usd(importe_original="100.00", tipo_cambio="17.250000", tc_fuente="FIX")))
            r = self.val(self.pol(usd(importe_original="100.00", tipo_cambio="17.250000", tc_fuente="pactado")))
            l = PolizaLinea.objects.get(poliza_id=r.poliza_id, cuenta_id=BANCO_USD)
            self.assertEqual((l.moneda, l.importe_original, l.tipo_cambio, l.tc_fuente, l.debe), ("USD", D("100.00"), D("17.250000"), "pactado", D("1725.00")))
            # Redondeo a dos decimales: 33.33 × 17.123456 = 570.7248… → 570.72
            p = self.pol([linea(BANCO_USD, debe="570.72", moneda="USD", importe_original="33.33", tipo_cambio="17.123456", tc_fuente="banco"),
                          linea(CAPITAL, haber="570.72")])
            self.assertTrue(self.val(p).nuevo)

    # ── C09 ─────────────────────────────────────────────────────────────────────────────────────────
    def test_c09_sucursal_vigente(self):
        con = lambda suc, f=date(2026, 12, 5): self.pol([linea(RENTA, debe="10.00", sucursal=suc), linea(BANCO, haber="10.00")], fecha=f)
        with self.ctx():
            self.assertRechazo("C09", "La sucursal C no está vigente.", con("C"))                 # no existe
            Sucursal.objects.create(codigo="C", nombre="Centro", vigente_desde=date(2026, 1, 1), vigente_hasta=date(2026, 7, 1))
            Sucursal.objects.create(codigo="F", nombre="Futura", vigente_desde=date(2027, 1, 1))
            self.assertRechazo("C09", "La sucursal C no está vigente.", con("C"))                 # dada de baja antes de la fecha
            self.assertRechazo("C09", "La sucursal F no está vigente.", con("F"))                 # aún no inicia
            r = self.val(con("mtz"))
            self.assertEqual(PolizaLinea.objects.filter(poliza_id=r.poliza_id, sucursal="MTZ").count(), 1)

    # ── C10 ─────────────────────────────────────────────────────────────────────────────────────────
    def test_c10_aplicacion_no_rebasa_el_insoluto(self):
        with self.ctx():
            _, v080 = self.provision("V-080", "2000.00", "1724.14", "275.86")
            self.assertEqual((v080.total, v080.insoluto), (D("2000.00"), D("2000.00")))
            self.assertRechazo("C10", "Saldo 2,000.00 < 8,000.00; partida V-080.", self.cobro(v080, "8000.00"))
            self.assertRechazo("C10", "V-080 pertenece a otro tercero.", self.cobro(v080, "500.00", tercero_id=self.prov_id))
            # La aplicación debe ser la línea de la cuenta de control.
            p = self.cobro(v080, "500.00")
            p["aplicaciones"][0]["importe"] = "400.00"
            self.assertRechazo("C10", None, p)
            p = self.cobro(v080, "500.00")
            p["aplicaciones"][0]["documento_id"] = 99999
            self.assertRechazo("C10", None, p)
            r = self.val(self.cobro(v080, "1500.00"))
            self.assertEqual(r.folio, "I-01")
            v080.refresh_from_db()
            self.assertEqual(v080.insoluto, D("500.00"))
            self.assertRechazo("C10", "Saldo 500.00 < 500.01; partida V-080.", self.cobro(v080, "500.01"))
            self.val(self.cobro(v080, "500.00"))
            v080.refresh_from_db()
            self.assertEqual(v080.insoluto, D("0.00"))
            self.assertEqual(list(Aplicacion.objects.values_list("importe", flat=True)), [D("1500.00"), D("500.00")])

    def test_c10_documento_que_nace_coincide_con_su_linea(self):
        with self.ctx():
            mal = self.pol([linea(self.CXC, debe="100.00", documento="V-9"), linea(VENTAS, haber="100.00")],
                           altas=[dict(tipo="CXC", folio="V-9", tercero_id=self.cli_id, cuenta=self.CXC, total="116.00")])
            self.assertRechazo("C10", None, mal)
            ajeno = self.pol([linea(self.CXC, debe="100.00", documento="V-9"), linea(VENTAS, haber="100.00")],
                             altas=[dict(tipo="CXC", folio="V-9", tercero_id=self.prov_id, cuenta=self.CXC, total="100.00")])
            self.assertRechazo("C10", None, ajeno)
            self.provision("V-9", "116.00", "100.00", "16.00")
            repetido = self.pol([linea(self.CXC, debe="116.00", documento="V-9"), linea(VENTAS, haber="116.00")],
                                altas=[dict(tipo="CXC", folio="V-9", tercero_id=self.cli_id, cuenta=self.CXC, total="116.00")])
            self.assertRechazo("C10", None, repetido)
            _, cxp = self.provision("C-001", "2900.00", "2500.00", "400.00", tipo="CXP")
            self.assertEqual((cxp.tipo, cxp.cuenta_id, cxp.insoluto), ("CXP", self.CXP, D("2900.00")))

    # ── C11 ─────────────────────────────────────────────────────────────────────────────────────────
    def test_c11_aplicacion_identica_al_layout_confirmado(self):
        with self.ctx():
            _, v001 = self.provision("V-001", "11600.00", "10000.00", "1600.00")
            _, v002 = self.provision("V-002", "11600.00", "10000.00", "1600.00")
            e = self.assertRechazo("C11", "El movimiento MB-01 no tiene layout confirmado.", self.cobro(v002, "11600.00", mov="MB-01"))
            self.assertIn("layout", e.accion)
            lay = confirmar_layout("MB-01", [(v002.id, D("11600.00"))], evidencia="Correo del cliente 04/12", origen="cliente")
            self.assertEqual(lay.version, 1)
            self.assertRechazo("C11", "No coincide con el layout v1: V-002 por 11,600.00.", self.cobro(v001, "11600.00", mov="MB-01"))
            self.assertRechazo("C11", "No coincide con el layout v1: V-002 por 11,600.00.", self.cobro(v002, "11000.00", mov="MB-01"))
            r = self.val(self.cobro(v002, "11600.00", mov="MB-01"))
            a = Aplicacion.objects.get(poliza_id=r.poliza_id)
            self.assertEqual((a.mov_id, a.layout_version, a.importe, a.fecha_efecto), ("MB-01", 1, D("11600.00"), date(2026, 12, 5)))

    def test_c11_solo_la_version_mayor_confirmada_es_vigente(self):
        """V-46 · Una versión nueva del layout sustituye a la anterior."""
        with self.ctx():
            _, v001 = self.provision("V-001", "11600.00", "10000.00", "1600.00")
            _, v002 = self.provision("V-002", "11600.00", "10000.00", "1600.00")
            confirmar_layout("MB-02", [(v002.id, "11600.00")], evidencia="Layout del cliente")
            confirmar_layout("MB-02", [(v001.id, "6000.00"), (v002.id, "5600.00")], evidencia="Corrección del cliente")
            self.assertRechazo("C11", "No coincide con el layout v2: V-001 por 6,000.00 · V-002 por 5,600.00.", self.cobro(v002, "11600.00", mov="MB-02"))
            p = self.pol([linea(BANCO, debe="11600.00"), linea(self.CXC, haber="6000.00", documento="V-001"),
                          linea(self.CXC, haber="5600.00", documento="V-002")], tipo="ingreso", evento=("COBRO", "MB-02", 1, "MB-02"),
                         aplicaciones=[dict(documento_id=v001.id, importe="6000.00", mov_id="MB-02"),
                                       dict(documento_id=v002.id, importe="5600.00", mov_id="MB-02")])
            r = self.val(p)
            self.assertEqual(sorted(Aplicacion.objects.filter(poliza_id=r.poliza_id).values_list("layout_version", "importe")),
                             [(2, D("5600.00")), (2, D("6000.00"))])

    # ── C12 ─────────────────────────────────────────────────────────────────────────────────────────
    def test_c12_huella_vigente_evidencia_y_tipo_permitido(self):
        with self.ctx():
            vista = self.simple("1000.00")
            cambiada = dict(vista, lineas=[linea(RENTA, debe="1500.00"), linea(BANCO, haber="1500.00")])
            self.assertRechazo("C12", "La propuesta cambió desde que la viste. Recarga.", cambiada, huella=huella_propuesta(vista))
            self.assertRechazo("C12", "Falta la huella de la propuesta que revisaste.", vista, huella="")
            self.assertRechazo("C12", "Falta la evidencia mínima de la póliza.", self.simple(evidencia=""))
            self.assertRechazo("C12", "Falta la evidencia mínima de la póliza.", self.simple(evidencia="   "))
            self.assertRechazo("C12", None, self.simple(concepto="  "))
            self.assertRechazo("C12", None, self.simple(evidencia="", fuente_id=424242))                       # original que no existe
            self.assertRechazo("C12", "La póliza de ajuste está reservada al contador.", self.simple(tipo="ajuste"))
            self.assertRechazo("C12", "La póliza de valuación está reservada al contador.", self.simple(tipo="valuacion", fecha=date(2026, 12, 31)))
            self.assertRechazo("C12", "La póliza de cierre está reservada al contador.", self.simple(tipo="cierre", fecha=date(2026, 12, 31)))
        with self.ctx(rol="contador"):
            r = self.val(self.simple(tipo="ajuste"))
            self.assertEqual(r.folio, "AJ-01")
            p = Poliza.objects.get(pk=r.poliza_id)
            self.assertEqual((p.validado_por, p.validado_rol, len(p.huella_propuesta)), ("contador", "contador", 64))

    def test_c12_la_huella_cubre_todo_lo_que_la_persona_ve(self):
        base = self.simple("1000.00")
        h = huella_propuesta(base)
        self.assertEqual(h, huella_propuesta(dict(base, lineas=[linea(RENTA, debe=D("1000")), linea(BANCO, haber="1,000.00")])))  # misma cifra
        for cambio in (dict(fecha=date(2026, 12, 6)), dict(concepto="Otro"), dict(evidencia="Otra"), dict(tipo="egreso"),
                       dict(lineas=[linea(RENTA, debe="1000.01"), linea(BANCO, haber="1000.01")]),
                       dict(lineas=[linea("601-03-000", debe="1000.00"), linea(BANCO, haber="1000.00")]),
                       dict(lineas=[linea(RENTA, debe="1000.00", sucursal="MTZ"), linea(BANCO, haber="1000.00")])):
            self.assertNotEqual(h, huella_propuesta(dict(base, **cambio)), cambio)

    # ── Todas pasan ─────────────────────────────────────────────────────────────────────────────────
    def test_poliza_valida_queda_completa_y_en_bitacora(self):
        with self.ctx():
            p = self.simple("12000.00", concepto="Renta de diciembre", evidencia="Contrato de arrendamiento")
            r = self.val(p)
            pol = Poliza.objects.get(pk=r.poliza_id)
            self.assertEqual((pol.folio, pol.tipo, pol.ejercicio, pol.numero, pol.periodo, pol.fecha_economica, pol.validado_por, pol.validado_rol),
                             ("D-01", "diario", 2026, 1, PER, date(2026, 12, 5), "aux_a", "auxiliar"))
            self.assertEqual(pol.huella_propuesta, huella_propuesta(p))
            self.assertEqual(pol.evento.tipo, "MANUAL")
            self.assertEqual(list(pol.lineas.values_list("renglon", "cuenta_id", "debe", "haber")),
                             [(1, RENTA, D("12000.00"), D("0.00")), (2, BANCO, D("0.00"), D("12000.00"))])
            ev = Bitacora.objects.filter(evento="POLIZA_CONTABILIZADA").first()
            self.assertEqual((ev.usuario, ev.rol, ev.detalle["folio"], ev.detalle["cargos"], ev.detalle["huella"]),
                             ("aux_a", "auxiliar", "D-01", "12000.00", pol.huella_propuesta))
            with connection.cursor() as c:
                c.execute("SELECT current_user")
                self.assertFalse(c.fetchone()[0].endswith("_svc"), "Al terminar, la sesión vuelve al rol web")

    def test_el_tercero_sale_de_su_subcuenta(self):
        with self.ctx():
            alta = dict(tipo="CXC", folio="V-9", tercero_id=self.cli_id, cuenta=self.CXC, total="100.00")
            r = self.val(self.pol([linea(self.CXC, debe="100.00", documento="V-9"), linea(VENTAS, haber="100.00")], altas=[alta]))
            self.assertEqual(PolizaLinea.objects.get(poliza_id=r.poliza_id, cuenta_id=self.CXC).tercero_id, self.cli_id)
            # F03A · RQ-19: la subcuenta de un tercero no se mueve sin documento.
            self.assertRechazo("C10", "La subcuenta 105-01-001 quedaría en 150.00 y sus documentos suman 100.00 (RQ-19).",
                               self.pol([linea(self.CXC, debe="50.00"), linea(VENTAS, haber="50.00")]))
