"""Auditoría F03–F04FX · Una prueba de regresión por hallazgo corregido (ver docs/fases/ESTADO.md).

Bancos y caja (B1–B12), clasificación (C1–C9), núcleo, dólares y cartera (A1–A8) y barreras de la base (A7, A10).
"""
from datetime import date
from decimal import Decimal as D

from django.core.cache import cache
from django.db import connection, transaction
from django.db.utils import DatabaseError
from django.test import TestCase

from libro import bancos, caja, terceros
from libro.bancos import ErrorBanco
from libro.contabilidad import Rechazo, contabilizar
from libro.models import (AclaracionBancaria, ArqueoCaja, Bitacora, Conciliacion, CorteBancario, CuentaBancaria, FondoCaja, LayoutVersion,
                          PartidaTransito, Poliza, Propuesta, Rectificacion, ValeCaja)
from libro.sintetico import MX01_BANCO, estado_csv

from .base import PER, SNO, Nucleo, ajustes
from .test_bancos import (BANCO, BANCO_2, CAJA, COMISION, CORTE, IVA_C, IVA_NC, POR_IDENT, SASB, bbva, identifica, importa, lineas_de, mov,
                          mx01_bancos, publica, saldo)
from .test_bancos_mas import PAPELERIA, _lineas
from .test_cartera import _control, _ctx, doc

VIVAS = ("preparada", "en_revision", "devuelta")


def vivas():
    return sorted((p.evento_tipo, p.evento_origen) for p in Propuesta.objects.filter(estado__in=VIVAS, evento_tipo__in=bancos.EVENTOS_BANCO))


@ajustes
class Bancos(Nucleo, TestCase):
    """Antes de cualquier estado bancario: apertura 30,000.00, V-001 y V-002 (12,000.00 c/u) y G-001 (5,800.00) provisionadas."""

    @classmethod
    def setUpTestData(cls):
        mx01_bancos(cls)

    def setUp(self):
        cache.clear()

    def banorte(self):
        with _ctx(self, "contador"):
            bancos.alta_cuenta_bancaria(BANCO_2, "Banorte", "Banorte ···8830", "8830")

    def fondea(self):
        """El corte del 01 al 07/12 y el fondeo de la caja (MB-03, 1,000.00), ya en libros."""
        importa(self)
        with _ctx(self):
            fondo = FondoCaja.objects.get(clave="CAJA-01")
            r = caja.fondear(fondo, mov("MB-03"), "Vale de fondo fijo firmado por Recepción")
        publica(self, r.propuesta)
        return fondo

    # ── B1 · V-46: sólo el layout vigente genera propuesta
    def test_b1_la_propuesta_del_traspaso_no_sobrevive_al_cambio_de_layout(self):
        self.banorte()
        importa(self, movs=[("MB-21", "2026-12-09", "TRASPASO A BANORTE", "5000.00", "0")], fecha_ini="2026-12-09", fecha_fin="2026-12-09")
        importa(self, movs=[("N-01", "2026-12-09", "TRASPASO RECIBIDO DE BBVA", "0", "5000.00")], saldo_ini="0.00", cuenta=BANCO_2, nombre="banorte.csv",
                fecha_ini="2026-12-09", fecha_fin="2026-12-09")
        identifica(self, "MB-21", "traspaso", desglose=[(BANCO_2, "5000.00", "")], clave="TR-01", evidencia="Comprobante del traspaso")
        identifica(self, "N-01", "traspaso", desglose=[(BANCO, "5000.00", "")], clave="TR-01", evidencia="Comprobante del traspaso")
        with _ctx(self):
            self.assertEqual(vivas(), [("TRASPASO", "TR-01")])
            dos = Propuesta.objects.get(estado__in=VIVAS, evento_tipo="TRASPASO")
            self.assertEqual(_lineas(dos.contenido), sorted([(BANCO_2, "5000.00", "0.00", "N-01"), (BANCO, "0.00", "5000.00", "MB-21")]))
        # El cargo de BBVA no era un traspaso: su layout v2 lo dice. La propuesta del traspaso ya no puede llevar ese renglón.
        r = identifica(self, "MB-21", "otro", desglose=[(COMISION, "5000.00", "Cargo del banco")], evidencia="Estado de cuenta: no fue traspaso")
        with _ctx(self):
            dos.refresh_from_db()
            self.assertEqual((dos.estado, r.propuesta.evento_tipo, r.propuesta.evento_origen), ("obsoleta", "BANCO", "MB-21"))
            self.assertEqual(vivas(), [("BANCO", "MB-21"), ("TRASPASO", "TR-01")])
            una = Propuesta.objects.get(estado__in=VIVAS, evento_tipo="TRASPASO")                  # la otra pierna recupera la suya, sin MB-21
            self.assertEqual(_lineas(una.contenido), sorted([(BANCO_2, "5000.00", "0.00", "N-01"), (BANCO, "0.00", "5000.00", "TR-01")]))
            self.assertEqual(Propuesta.objects.filter(estado__in=VIVAS, contenido__lineas__contains=[{"cuenta": BANCO, "documento": "MB-21"}]).count(), 1)

    # ── B2 · DEC-32: el original gobierna
    def test_b2_lo_tecleado_no_sustituye_al_saldo_del_archivo(self):
        contenido = estado_csv(MX01_BANCO, "30000.00", **CORTE)
        with _ctx(self):
            for extra, codigo in ((dict(saldo_ini="29000.00"), "BAN-SALDO"), (dict(saldo_fin="40000.00"), "BAN-SALDO"), (dict(fecha_fin="2026-12-08"), "BAN-FECHA")):
                with self.assertRaises(ErrorBanco) as cm:
                    bancos.importar_corte(bbva(), "bbva.csv", contenido, **extra)
                self.assertEqual(cm.exception.codigo, codigo)
                self.assertIn("El original gobierna", cm.exception.mensaje)
            self.assertEqual((CorteBancario.objects.count(), Bitacora.objects.filter(evento="CORTE_RECHAZADO").count()), (0, 3))
            r = bancos.importar_corte(bbva(), "bbva.csv", contenido, saldo_ini="30000.00", fecha_ini="2026-12-01")     # si coincide, entra
            self.assertEqual((r.nuevo, r.corte.saldo_ini, r.corte.saldo_fin), (True, D("30000.00"), D("37584.00")))

    # ── B3 · el renglón que refleja un cheque en tránsito no se reidentifica
    def test_b3_el_renglon_de_un_cheque_ligado_no_abre_rectificacion(self):
        importa(self)
        with _ctx(self):
            partida, r = bancos.emitir_cheque(bbva(), "0012", date(2026, 12, 10), "5800.00", [(doc("G-001"), "5800.00")], "Póliza de cheque 0012")
        publica(self, r.propuesta)
        importa(self, movs=[("MB-50", "2026-12-12", "CHEQUE PAGADO 0012", "5800.00", "0")], saldo_ini="37584.00", nombre="bbva_2.csv",
                fecha_ini="2026-12-08", fecha_fin="2026-12-12")
        with _ctx(self):
            bancos.ligar_partida(PartidaTransito.objects.get(pk=partida.pk), mov("MB-50"))
            with self.assertRaises(ErrorBanco) as cm:
                bancos.identificar(mov("MB-50"), "pago", aplicaciones=[(doc("G-001"), D("5800.00"))], evidencia="Corrección sobre el renglón")
            self.assertEqual(cm.exception.codigo, "LAY-LIGADO")
            self.assertIn(partida.clave, cm.exception.mensaje)
            self.assertEqual((Rectificacion.objects.count(), LayoutVersion.objects.filter(mov_id="MB-50").count()), (0, 0))

    # ── B4 · una segunda reclasificación del mismo movimiento
    def test_b4_segunda_reclasificacion_del_mismo_movimiento(self):
        importa(self, movs=[("MB-11", "2026-12-08", "DEPOSITO EN EFECTIVO SIN REFERENCIA", "0", "12000.00")], fecha_ini="2026-12-08", fecha_fin="2026-12-08")
        with _ctx(self, "contador"):
            r = bancos.identificar(mov("MB-11"), "pendiente", evidencia="Sin respuesta del cliente en el plazo")
        publica(self, r.propuesta)
        rect = identifica(self, "MB-11", "cobro", [("V-001", "12000.00")], evidencia="Correo del 15/12: el depósito paga V-001").rectificacion
        with _ctx(self, "contador"):
            ficha = bancos.ficha_rectificacion(rect)
            bancos.aprobar_rectificacion(rect, "El cliente confirmó que el depósito paga V-001", ficha["huella"], SNO)
            self.assertEqual((saldo(POR_IDENT), doc("V-001").insoluto), (D("0.00"), D("0.00")))
            # El cliente se desdice: el depósito no era suyo. Vuelve a «por identificar» con una segunda reclasificación.
            r3 = bancos.identificar(mov("MB-11"), "pendiente", evidencia="Correo del 18/12: el depósito no era de SASB")
            rect2 = r3.rectificacion
            self.assertEqual((rect2.clase, rect2.layout_anterior, rect2.layout_nuevo), ("reclasificacion", 2, 3))
            ficha = bancos.ficha_rectificacion(rect2)
            self.assertEqual(_lineas(ficha["contenido"]), sorted([(SASB, "12000.00", "0.00", "V-001"), (POR_IDENT, "0.00", "12000.00", None),
                                                                 (IVA_C, "1655.17", "0.00", None), (IVA_NC, "0.00", "1655.17", None)]))
            antes = (saldo(BANCO), Poliza.objects.count())
            rect2, res = bancos.aprobar_rectificacion(rect2, "El cliente aclaró que el depósito no era suyo", ficha["huella"], SNO)
            self.assertEqual((rect2.estado, saldo(BANCO), Poliza.objects.count()), ("aprobada", antes[0], antes[1] + 1))
            v1 = doc("V-001")
            self.assertEqual((saldo(POR_IDENT), v1.insoluto, v1.iva_pendiente, saldo(IVA_C)), (D("-12000.00"), D("12000.00"), D("1655.17"), D("0.00")))
            self.assertEqual(bancos.verificar_layout(PER), [])
            _control(self)

    # ── B5 · continuidad entre cortes
    def test_b5_cortes_contiguos_que_se_contradicen_y_huecos_a_la_vista(self):
        importa(self)                                                                           # 01–07/12 · saldo final 37,584.00
        with self.assertRaises(ErrorBanco) as cm:
            importa(self, movs=[("MB-60", "2026-12-08", "DEPOSITO", "0", "100.00")], saldo_ini="37000.00", nombre="bbva_08.csv",
                    fecha_ini="2026-12-08", fecha_fin="2026-12-08")
        self.assertEqual(cm.exception.codigo, "BAN-CONTINUIDAD")
        self.assertIn("584.00", cm.exception.mensaje)
        # No contiguo (faltan el 08 y el 09): entra, pero el hueco se ve y la conciliación no se puede marcar revisada.
        importa(self, movs=[], saldo_ini="38000.00", nombre="bbva_10_31.csv", fecha_ini="2026-12-10", fecha_fin="2026-12-31")
        with _ctx(self, "contador"):
            c = bancos.conciliar(bbva(), PER)
            self.assertEqual([(x["desde"], x["hasta"], x["saldo_fin"], x["saldo_ini"], x["diferencia"]) for x in c["huecos"]],
                             [(date(2026, 12, 7), date(2026, 12, 10), D("37584.00"), D("38000.00"), D("416.00"))])
            self.assertFalse(c["cuadra"])
            with self.assertRaises(ErrorBanco) as cm:
                bancos.marcar_revisada(bbva(), PER)
            self.assertEqual(cm.exception.codigo, "CON-HUECO")
        # Llega el tramo que faltaba: la cadena queda continua.
        importa(self, movs=[("MB-61", "2026-12-09", "DEPOSITO", "0", "416.00")], saldo_ini="37584.00", nombre="bbva_08_09.csv",
                fecha_ini="2026-12-08", fecha_fin="2026-12-09")
        with _ctx(self, "contador"):
            self.assertEqual(bancos.conciliar(bbva(), PER)["huecos"], [])

    # ── B6 · préstamos contra su contrato
    def test_b6_prestamo_no_dispone_ni_paga_mas_que_su_contrato(self):
        importa(self, movs=[("MB-41", "2026-12-08", "DEPOSITO SOCIO", "0", "500000.00"), ("MB-42", "2026-12-08", "DEPOSITO SOCIO 2", "0", "300000.00"),
                            ("MB-43", "2026-12-08", "PAGO A SOCIO", "600000.00", "0")], fecha_ini="2026-12-08", fecha_fin="2026-12-08")
        with _ctx(self, "contador"):
            socio = terceros.alta_tercero(rfc="XAXX010101000", nombre="Socio Francisco B.", roles=("socio",))
            p = caja.registrar_prestamo("P-01", socio, "500000.00", date(2026, 12, 8), "Contrato de mutuo del 08/12/2026")

            def rechaza(mov_id, **kw):
                with self.assertRaises(ErrorBanco) as cm:
                    bancos.identificar(mov(mov_id), "prestamo", clave="P-01", evidencia="Contrato de mutuo del 08/12/2026", **kw)
                self.assertEqual(cm.exception.codigo, "LAY-PRESTAMO")
                return cm.exception.mensaje

            self.assertIn("entra completa a su cuenta", rechaza("MB-41", desglose=[(POR_IDENT, "500000.00", "A otra cuenta")]))
            self.assertIn("lo rebasa por 600,000.00", rechaza("MB-43"))                                    # nada dispuesto todavía: no hay capital que pagar
            bancos.identificar(mov("MB-41"), "prestamo", clave="P-01", evidencia="Contrato de mutuo del 08/12/2026")
            self.assertIn("lo rebasa por 300,000.00", rechaza("MB-42"))                         # 500,000 + 300,000 > contrato de 500,000
            self.assertIn("lo rebasa por 100,000.00", rechaza("MB-43"))                         # 600,000 de capital > 500,000 dispuestos
            r = bancos.identificar(mov("MB-43"), "prestamo", clave="P-01", evidencia="Tabla de pagos del contrato",
                                   desglose=[(p.cuenta_id, "500000.00", "Capital"), (COMISION, "100000.00", "Intereses")])
            self.assertEqual(r.propuesta.evento_tipo, "PRESTAMO")

    # ── B7 · caja chica: fondo fijo y reposición
    def test_b7_fondeo_no_rebasa_el_fondo(self):
        fondo = self.fondea()
        importa(self, movs=[("MB-70", "2026-12-08", "RETIRO EN VENTANILLA", "1000.00", "0")], saldo_ini="37584.00", nombre="bbva_08.csv",
                fecha_ini="2026-12-08", fecha_fin="2026-12-08")
        with _ctx(self):
            with self.assertRaises(ErrorBanco) as cm:
                caja.fondear(fondo, mov("MB-70"), "Otro retiro para la caja")
            self.assertEqual(cm.exception.codigo, "CAJ-FONDO")
            self.assertFalse(LayoutVersion.objects.filter(mov_id="MB-70").exists())
            r = caja.fondear(fondo, mov("MB-03"), "Vale de fondo fijo firmado por Recepción")       # repetir el fondeo ya hecho: 0 efectos
            self.assertFalse(r.nuevo)

    def test_b7_reposicion_solo_de_lo_consumido_y_se_libera_si_el_retiro_se_reidentifica(self):
        fondo = self.fondea()
        with _ctx(self):
            caja.capturar_vale(fondo, "VC-01", date(2026, 12, 9), "Papelería", PAPELERIA, "232.00", "32.00", "uuid-papeleria")
            caja.capturar_vale(fondo, "VC-02", date(2026, 12, 10), "Propinas", PAPELERIA, "500.00")
            with self.assertRaises(ErrorBanco) as cm:
                caja.capturar_vale(fondo, "VC-03", date(2026, 12, 11), "Mensajería", PAPELERIA, "300.00")     # 732 + 300 > fondo de 1,000
            self.assertEqual(cm.exception.codigo, "CAJ-FONDO")
            consumo = caja.proponer_consumo(fondo, date(2026, 12, 15))
        importa(self, movs=[("MB-71", "2026-12-16", "RETIRO REPOSICION FONDO", "732.00", "0"), ("MB-72", "2026-12-16", "RETIRO REPOSICION FONDO", "732.00", "0")],
                saldo_ini="37584.00", nombre="bbva_2.csv", fecha_ini="2026-12-08", fecha_fin="2026-12-16")
        with _ctx(self):
            with self.assertRaises(ErrorBanco) as cm:
                caja.reponer(fondo, mov("MB-71"), "Vales VC-01 y VC-02")                        # el consumo aún no tiene póliza
            self.assertEqual(cm.exception.codigo, "CAJ-REPOSICION")
        publica(self, consumo)
        with _ctx(self):
            r = caja.reponer(fondo, mov("MB-71"), "Vales VC-01 y VC-02")
            self.assertEqual(set(ValeCaja.objects.filter(reposicion="MB-71").values_list("folio", flat=True)), {"VC-01", "VC-02"})
            self.assertFalse(caja.reponer(fondo, mov("MB-71"), "Vales VC-01 y VC-02").nuevo)    # repetir: 0 efectos
            # El retiro no era la reposición: al reidentificarlo, los vales vuelven a estar por reponer.
            bancos.identificar(mov("MB-71"), "otro", desglose=[(COMISION, "732.00", "Cargo del banco")], evidencia="Estado de cuenta")
            r.propuesta.refresh_from_db()
            self.assertEqual((r.propuesta.estado, ValeCaja.objects.filter(reposicion__isnull=False).count()), ("obsoleta", 0))
            self.assertTrue(Bitacora.objects.filter(evento="REPOSICION_LIBERADA").exists())
            r2 = caja.reponer(fondo, mov("MB-72"), "Vales VC-01 y VC-02")
        publica(self, r2.propuesta)
        with _ctx(self):
            self.assertEqual((saldo(CAJA), set(ValeCaja.objects.filter(reposicion="MB-72").values_list("folio", flat=True))), (D("1000.00"), {"VC-01", "VC-02"}))
            with self.assertRaises(ErrorBanco) as cm:                                           # ya contabilizada: no se reidentifica
                bancos.identificar(mov("MB-72"), "otro", desglose=[(COMISION, "732.00", "Cargo del banco")], evidencia="Estado de cuenta")
            self.assertEqual(cm.exception.codigo, "LAY-REPOSICION")

    # ── B8 · A39: con la aclaración abierta no hay propuesta
    def test_b8_pedir_aclaracion_detiene_la_propuesta_viva(self):
        importa(self)
        prop = identifica(self, "MB-01", "cobro", [("V-002", "11600.00")]).propuesta
        with _ctx(self):
            acl = bancos.pedir_aclaracion(mov("MB-01"), "¿El depósito paga V-001 o V-002?")
            prop.refresh_from_db()
            self.assertEqual((prop.estado, vivas()), ("obsoleta", []))
            self.assertIn(acl.clave, prop.motivo)
            n = Poliza.objects.count()
            with self.assertRaises(Rechazo):
                contabilizar(prop.contenido, clave_idem=prop.clave_idem, huella_vista=prop.hash, rfc_ruta=SNO, periodo=PER)
            self.assertEqual(Poliza.objects.count(), n)
            # La respuesta confirma el layout como estaba: la aclaración se cierra y el movimiento recupera su propuesta.
            r = bancos.identificar(mov("MB-01"), "cobro", aplicaciones=[(doc("V-002"), D("11600.00"))], evidencia="Lucía confirma por correo: paga V-002")
            self.assertEqual((r.nuevo, r.layout.version, AclaracionBancaria.objects.get().estado), (False, 1, "respondida"))
            self.assertEqual((r.propuesta.estado, r.propuesta.version, vivas()), ("preparada", 2, [("COBRO", "MB-01")]))
        publica(self, r.propuesta)

    # ── C1 · la aclaración pedida en la bandeja sobrevive a la versión nueva de una propuesta bancaria
    def test_c1_la_aclaracion_de_la_bandeja_sobrevive_a_un_layout_nuevo(self):
        from libro import clasificacion
        importa(self)
        prop = identifica(self, "MB-01", "cobro", [("V-002", "11600.00")]).propuesta
        with _ctx(self):
            clasificacion.pedir_aclaracion(prop, "¿Seguro que este depósito paga V-002?")
            prop.refresh_from_db()
            self.assertEqual(prop.estado, "en_revision")
        r = identifica(self, "MB-01", "cobro", [("V-001", "11600.00")], evidencia="El cliente corrige el folio")
        with _ctx(self):
            prop.refresh_from_db()
            self.assertEqual((prop.estado, r.propuesta.version, r.propuesta.estado), ("obsoleta", 2, "en_revision"))
            with self.assertRaises(Rechazo) as cm:                                              # sigue esperando la respuesta del contador
                contabilizar(r.propuesta.contenido, clave_idem=r.propuesta.clave_idem, huella_vista=r.propuesta.hash, rfc_ruta=SNO, periodo=PER)
            self.assertEqual(cm.exception.codigo, "C12")

    # ── B9 · una clave de traspaso nombra un solo traspaso
    def test_b9_clave_de_traspaso_no_se_reutiliza(self):
        self.banorte()
        importa(self, movs=[("MB-21", "2026-12-09", "TRASPASO A BANORTE", "5000.00", "0"), ("MB-22", "2026-12-09", "TRASPASO A BANORTE", "5000.00", "0"),
                            ("MB-23", "2026-12-09", "TRASPASO A BANORTE", "700.00", "0")], fecha_ini="2026-12-09", fecha_fin="2026-12-09")
        importa(self, movs=[("N-01", "2026-12-09", "TRASPASO RECIBIDO DE BBVA", "0", "5000.00")], saldo_ini="0.00", cuenta=BANCO_2, nombre="banorte.csv",
                fecha_ini="2026-12-09", fecha_fin="2026-12-09")
        r = identifica(self, "MB-21", "traspaso", desglose=[(BANCO_2, "5000.00", "")], clave="TR-01", evidencia="Comprobante del traspaso")
        p = publica(self, r.propuesta)
        with _ctx(self):
            for mov_id, importe in (("MB-22", "5000.00"), ("MB-23", "700.00")):                 # otro cargo de BBVA con la misma clave
                with self.assertRaises(ErrorBanco) as cm:
                    bancos.identificar(mov(mov_id), "traspaso", desglose=[(BANCO_2, importe, "")], clave="TR-01", evidencia="Comprobante")
                self.assertEqual(cm.exception.codigo, "LAY-TRASPASO")
                self.assertIn("ya está contabilizado", cm.exception.mensaje)
            # Su otra pierna sí: mismo importe, sentido contrario, la cuenta que la póliza espera.
            r2 = bancos.identificar(mov("N-01"), "traspaso", desglose=[(BANCO, "5000.00", "")], clave="TR-01", evidencia="Comprobante del traspaso")
            self.assertEqual((r2.propuesta.estado, r2.propuesta.poliza_id), ("validada", p.poliza_id))
            with self.assertRaises(ErrorBanco) as cm:                                           # y ya con dos piernas, ninguna tercera
                bancos.identificar(mov("MB-22"), "traspaso", desglose=[(BANCO_2, "5000.00", "")], clave="TR-01", evidencia="Comprobante")
            self.assertEqual(cm.exception.codigo, "LAY-TRASPASO")
            self.assertEqual(lineas_de(p), [(BANCO_2, "5000.00", "0.00", "TR-01"), (BANCO, "0.00", "5000.00", "MB-21")])

    # ── B11 · el archivo es dato: si no se deja leer, es un rechazo con código
    def test_b11_archivo_ilegible_es_rechazo_con_codigo_y_una_partida_por_renglon(self):
        roto = b'fecha,descripcion,cargo,abono\r\n2026-12-08,"comilla sin cerrar' + b"x" * 140000 + b"\r\n"
        with _ctx(self):
            with self.assertRaises(ErrorBanco) as cm:
                bancos.importar_corte(bbva(), "roto.csv", roto)
            self.assertEqual(cm.exception.codigo, "BAN-FORMATO")
            self.assertEqual(Bitacora.objects.filter(evento="CORTE_RECHAZADO").count(), 1)
            with self.assertRaises(ErrorBanco) as cm:
                bancos.leer_layout("layout.csv", b'mov_id,importe_aplicado\r\n"MB-01' + b"x" * 140000)
            self.assertEqual(cm.exception.codigo, "BAN-FORMATO")
        importa(self, movs=[("MB-80", "2026-12-08", "CHEQUE PAGADO", "800.00", "0")], fecha_ini="2026-12-08", fecha_fin="2026-12-08")
        with _ctx(self):
            t1 = bancos.registrar_partida(bbva(), "cheque", "CH-0020", date(2026, 12, 5), "800.00", "Cheque 0020", "Talonario")
            t2 = bancos.registrar_partida(bbva(), "cheque", "CH-0021", date(2026, 12, 6), "800.00", "Cheque 0021", "Talonario")
            bancos.ligar_partida(t1, mov("MB-80"))
            with self.assertRaises(ErrorBanco) as cm:
                bancos.ligar_partida(t2, mov("MB-80"))
            self.assertEqual(cm.exception.codigo, "TRA-LIGA")
            self.assertIn("CH-0020", cm.exception.mensaje)

    # ── B12 · repetir un clic no duplica
    def test_b12_revisar_dos_veces_y_arqueo_repetido_no_duplican(self):
        fondo = self.fondea()
        publica(self, identifica(self, "MB-01", "cobro", [("V-002", "11600.00")]).propuesta)
        publica(self, identifica(self, "MB-02", "pago", [("G-001", "2900.00")]).propuesta)
        publica(self, identifica(self, "MB-04", "comision", desglose=[(COMISION, "116.00", "Comisión")], evidencia="CFDI de la comisión").propuesta)
        importa(self, movs=[], saldo_ini="37584.00", nombre="bbva_resto.csv", fecha_ini="2026-12-08", fecha_fin="2026-12-31")
        with _ctx(self, "contador"):
            a = bancos.marcar_revisada(bbva(), PER)
            b = bancos.marcar_revisada(bbva(), PER)
            self.assertEqual((a.id, Conciliacion.objects.count(), Bitacora.objects.filter(evento="CONCILIACION_REVISADA").count()), (b.id, 1, 1))
            x = caja.arqueo(fondo, date(2026, 12, 15), "1000.00")
            y = caja.arqueo(fondo, date(2026, 12, 15), "1000.00")
            self.assertEqual((x.id, ArqueoCaja.objects.count()), (y.id, 1))
            z = caja.arqueo(fondo, date(2026, 12, 15), "990.00", "Faltante por aclarar")           # otro conteo sí es otro arqueo
            self.assertEqual((z.diferencia, ArqueoCaja.objects.count()), (D("-10.00"), 2))


@ajustes
class Barreras(Nucleo, TestCase):
    """A7 · A10 · Lo que el servicio cuida, la base también lo impide (migración 0010)."""

    @classmethod
    def setUpTestData(cls):
        mx01_bancos(cls)

    def test_a7_la_base_no_deja_editar_lo_confirmado(self):
        importa(self)
        publica(self, identifica(self, "MB-01", "cobro", [("V-002", "11600.00")]).propuesta)
        with _ctx(self, "contador"):
            lay = LayoutVersion.objects.get(mov_id="MB-01")
            malas = (
                f"UPDATE layout_version SET naturaleza = 'pago' WHERE id = {lay.id}",
                f"UPDATE layout_version SET evidencia = 'otra' WHERE id = {lay.id}",
                f"UPDATE layout_version SET estado = 'borrador' WHERE id = {lay.id}",
                f"INSERT INTO layout_aplicacion (layout_version_id, linea, documento_id, importe) VALUES ({lay.id}, 9, {doc('V-001').id}, 1)",
                f"UPDATE layout_aplicacion SET importe = 1 WHERE layout_version_id = {lay.id}",
                "UPDATE parametro SET valor = '45' WHERE clave = 'cartera.dias_credito'",
                "UPDATE parametro SET fuente = 'otra' WHERE clave = 'cartera.dias_credito'",
                "UPDATE cuenta_bancaria SET moneda = 'USD'",
                f"UPDATE cuenta_bancaria SET cuenta = '{CAJA}'",
                "DELETE FROM cuenta_bancaria",
            )
            for sql in malas:
                with self.assertRaises(DatabaseError, msg=sql):
                    with transaction.atomic(), connection.cursor() as c:
                        c.execute(sql)
            with connection.cursor() as c:                                                      # lo permitido sigue permitido
                c.execute("UPDATE cuenta_bancaria SET alias = 'BBVA nómina ···4471'")
            self.assertEqual(CuentaBancaria.objects.get().alias, "BBVA nómina ···4471")


# ════════════════════════════════════════════════════════════════════════════════ Clasificación (C2–C9)
from libro import clasificacion, confianza, parametros, preparacion  # noqa: E402
from libro.contabilidad import clave_idempotente, huella_propuesta, linea, proponer_contrapartida  # noqa: E402
from libro.models import CorreccionClasificacion, ReglaClasificacion  # noqa: E402
from libro.sintetico import concepto  # noqa: E402

from .test_clasificacion import A as RUTA_A, MATERIAL, PAPEL  # noqa: E402
from .test_clasificacion import Base as BaseClasificacion, f03  # noqa: E402


@ajustes
class Clasificacion(BaseClasificacion, TestCase):
    @classmethod
    def setUpTestData(cls):
        f03(cls)

    def test_c2_una_factura_con_tres_conceptos_corregidos_es_una_correccion(self):
        """V-24 · DEC-33 · Las correcciones se cuentan por factura: tres conceptos de la misma factura no suspenden la regla."""
        self.criterios()
        self.registrar(1, conceptos=[concepto("Papel bond", "100.00", clave="44121600"), concepto("Plumas", "200.00", clave="44121600"),
                                     concepto("Folders", "300.00", clave="44121600")])
        with self.ctx():
            regla = ReglaClasificacion.objects.get(alcance="clave", clave_prod_serv="44121600")
            for renglon in (0, 1, 2):
                r = clasificacion.corregir(self.viva("G-001"), renglon, MATERIAL, "factura")
                self.assertIsNone(r.regla_suspendida)
            regla.refresh_from_db()
            self.assertEqual((CorreccionClasificacion.objects.filter(regla_antes=regla).count(), regla.estado), (3, "aprobada"))
            self.assertEqual((clasificacion.correcciones_seguidas(regla), clasificacion.marcador(regla)), (1, (0, 1)))
            self.assertEqual(clasificacion.marcadores()[regla.id], (0, 1))

    def test_c3_cambiar_el_plazo_prepara_de_nuevo_las_propuestas_vivas(self):
        """Regla 9 · El vencimiento entra en lo que se valida: al cambiar el plazo, la propuesta viva queda obsoleta y nace la siguiente."""
        self.criterios()
        v1 = self.registrar(1)                                                              # PPD del 03/12/2026
        self.assertEqual(v1.contenido["altas"][0]["vence"], "2027-01-02")
        with self.ctx(rol="contador"):
            parametros.definir("cartera.dias_credito", "60", "Contrato marco con proveedores, cláusula 7", date(2026, 12, 1))
            v2 = self.viva("G-001")
            v1.refresh_from_db()
            self.assertEqual((v1.estado, v2.version, v2.contenido["altas"][0]["vence"]), ("obsoleta", 2, "2027-02-01"))
            with self.assertRaises(Rechazo):                                                    # la que se veía ya no se valida
                contabilizar(v1.contenido, clave_idem=v1.clave_idem, huella_vista=v1.hash, rfc_ruta=SNO, periodo=PER)
        # La ficha que la bandeja abre por omisión (sin ?p=) también es la vigente.
        r = self.aux.get(f"{RUTA_A}/bandeja/")
        self.assertContains(r, v2.hash)
        self.assertNotContains(r, v1.hash)

    def test_c4_refrescar_el_orden_no_regresa_el_marcador_del_historial(self):
        """DEC-33 · Tras validar otra factura del mismo RFC, la cola usa el historial de hoy (4 de 4), no el guardado (3 de 3)."""
        self.criterios()
        for n in range(1, 6):
            self.registrar(n)
        for n in (1, 2, 3):
            self.publicar(self.viva(f"G-{n:03d}"))
        with self.ctx():
            self.assertEqual([(self.viva(f"G-{n:03d}").evidencia_k, self.viva(f"G-{n:03d}").evidencia_n) for n in (4, 5)], [(3, 3), (3, 3)])
        self.publicar(self.viva("G-004"))                                                   # prepara las del tercero y refresca el orden
        with self.ctx():
            p = self.viva("G-005")
            self.assertEqual((p.nivel, p.evidencia_k, p.evidencia_n), ("N2", 4, 4))
            self.assertEqual(p.exposicion, confianza.exposicion("1160.00", confianza.wilson_inferior(4, 4)))
            clasificacion.refrescar_orden()                                                 # repetirlo no lo mueve
            p = self.viva("G-005")
            self.assertEqual((p.evidencia_k, p.evidencia_n), (4, 4))

    def test_c5_lo_revertido_no_cuenta_como_evidencia(self):
        """DEC-33 · Una factura validada y luego revertida con contrapartida deja de contar en el historial y en el marcador."""
        self.criterios()
        for n in range(1, 5):
            self.registrar(n)
        res = [self.publicar(self.viva(f"G-{n:03d}")) for n in (1, 2, 3)]
        with self.ctx(rol="contador"):
            regla = ReglaClasificacion.objects.get(alcance="clave", clave_prod_serv="44121600")
            self.assertEqual((self.viva("G-004").nivel, clasificacion.marcador(regla)), ("N2", (3, 3)))
            pz = Poliza.objects.get(pk=res[2].poliza_id)
            p = proponer_contrapartida(pz, date(2026, 12, 20), "Era inventario, no papelería")
            contabilizar(p, clave_idem=clave_idempotente(SNO, "REVERSION", pz.id, 1), huella_vista=huella_propuesta(p), rfc_ruta=SNO, periodo=PER)
            self.assertEqual(clasificacion.marcador(regla), (2, 2))
            h = clasificacion.historial(self.viva("G-004").documento.emisor_rfc, date(2026, 12, 3))
            self.assertEqual((h["n"], h["k"], h["comparables"]), (2, 2, ["G-001", "G-002"]))
            preparacion.actualizar_propuestas()
            self.assertEqual(self.viva("G-004").nivel, "N3")                                    # con 2 facturas el historial no alcanza

    def test_c7_repetir_la_correccion_con_regla_no_duplica(self):
        """Regla 6 · La misma corrección «siempre este RFC» enviada dos veces: una corrección, un borrador, una versión."""
        self.criterios()
        p = self.registrar(1)
        with self.ctx():
            r1 = clasificacion.corregir(p, 0, MATERIAL, "rfc")
            v2 = self.viva("G-001")
            r2 = clasificacion.corregir(v2, 0, MATERIAL, "rfc")
            self.assertEqual((CorreccionClasificacion.objects.count(), ReglaClasificacion.objects.filter(estado="borrador").count()), (1, 1))
            self.assertEqual((r2.propuesta.id, r2.regla_propuesta.id, self.viva("G-001").version), (v2.id, r1.regla_propuesta.id, 2))
            self.assertEqual(Bitacora.objects.filter(evento="CLASIFICACION_CORREGIDA").count(), 1)
            self.assertEqual(self.linea(v2).cuenta_id, MATERIAL)
            self.assertNotEqual(PAPEL, MATERIAL)

    def test_c9_sin_borrador_cuenta_solo_lo_preparable_y_lo_ve_quien_consulta(self):
        """Regla 7 · El aviso «sin borrador» no cuenta lo que nunca tendrá póliza, y también lo ve quien sólo consulta."""
        self.criterios()
        p = self.registrar(1)
        with self.ctx():
            preparacion.detener(p, "Prueba: se detuvo el borrador")
            faltan, no_generan = clasificacion.sin_borrador(date(2026, 12, 1), date(2026, 12, 31))
            self.assertEqual([d.referencia for d in faltan], ["G-001"])
            self.assertTrue(all(not preparacion.preparable(d) for d in no_generan))
        r = self.soc.get(f"{RUTA_A}/bandeja/")
        self.assertContains(r, 'id="sin_borrador"')
        self.assertContains(r, "1 documento del periodo sin borrador")
        self.assertNotContains(r, 'id="btn_preparar"')
        self.assertContains(self.aux.get(f"{RUTA_A}/bandeja/"), 'id="btn_preparar"')

    def test_a10_un_parametro_no_cambia_hacia_atras_un_periodo_cerrado(self):
        """Regla 9 · PAR-5: el valor nuevo rige desde un periodo abierto; lo cerrado se calculó con el valor anterior."""
        from libro import periodos
        from libro.catalogo import ErrorCatalogo
        from libro.models import Parametro
        with self.ctx(rol="contador"):
            periodos.cerrar_periodo(PER, "Cierre de diciembre para la prueba")
            for desde in (date(2026, 12, 15), date(2026, 11, 1)):
                with self.assertRaises(ErrorCatalogo) as cm:
                    parametros.definir("cartera.dias_credito", "45", "Contrato marco", desde)
                self.assertEqual(cm.exception.codigo, "PAR-5")
            self.assertEqual(Parametro.objects.filter(clave="cartera.dias_credito").count(), 1)
            nuevo = parametros.definir("cartera.dias_credito", "45", "Contrato marco", date(2027, 1, 1))      # desde un periodo abierto, sí
            self.assertEqual((nuevo.valor, parametros.entero("cartera.dias_credito", date(2026, 12, 31))), ("45", 30))


# ════════════════════════════════════════════════════════════════════════════════ Núcleo, dólares y cartera (A1–A8)
from django.test import override_settings  # noqa: E402

from libro import cartera, dolares  # noqa: E402
from libro.escenario_fx import BM, CXP_USD, DIC, ENE, SOFTWARE, usd01  # noqa: E402
from libro.models import Tercero, Valuacion  # noqa: E402

from .base import nucleo  # noqa: E402
from .test_dolares import Base as BaseFX  # noqa: E402


@override_settings(FECHA_OPERATIVA="2027-03-01")
@ajustes
class Dolares(BaseFX, TestCase):
    """USD-01 hasta el pago parcial: USD 1,000 a 17.00; pagados USD 600; quedan USD 400 = 6,800.00 en libros."""

    @classmethod
    def setUpTestData(cls):
        nucleo(cls)
        cls.k = usd01(cls.a, cls.contador, cls.aux_a, hasta="pago")

    def valua(self):
        self.k.tipo(date(2026, 12, 31), "17.7000", DIC)
        return self.k.valua("valuacion", DIC, "USD-01")

    def revierte(self, r, fecha, periodo=DIC):
        with self.ctx(rol="contador", periodo=periodo):
            pz = Poliza.objects.get(pk=r.poliza_id)
            p = proponer_contrapartida(pz, fecha, "Tipo de cierre mal capturado")
            return contabilizar(p, clave_idem=clave_idempotente(SNO, "REVERSION", pz.id, 1), huella_vista=huella_propuesta(p), rfc_ruta=SNO,
                                periodo=periodo)

    def test_a1_el_saldo_a_una_fecha_incluye_la_valuacion_desde_su_fecha(self):
        """RQ-32 · El saldo por documento a una fecha parte de lo que valía ese día: 6,800.00 el 30/12 y 7,080.00 el 31/12."""
        self.valua()
        with self.ctx(rol="contador", periodo=DIC):
            d = self.doc()
            self.assertEqual([cartera.saldo_a(d, f) for f in (date(2026, 12, 10), date(2026, 12, 30), date(2026, 12, 31), date(2027, 1, 15))],
                             [D("17000.00"), D("6800.00"), D("7080.00"), D("7080.00")])
            for corte in (date(2026, 12, 30), date(2026, 12, 31)):
                self.assertEqual([c for c in cartera.verificar_control(corte) if not c["coincide"]], [], corte)
            f = cartera.filas("CXP", date(2026, 12, 31))[0]
            self.assertEqual((f.valuacion, f.valor, f.saldo, f.estado_financiero), (D("280.00"), D("17280.00"), D("7080.00"), "Parcial"))

    def test_a2_estado_de_cuenta_de_un_tercero_con_pesos_y_dolares(self):
        """B-22 · RQ-19 · El control se prueba subcuenta por subcuenta: un proveedor con pesos y dólares coincide con su mayor."""
        with self.ctx(rol="contador", periodo=DIC):
            t = Tercero.objects.get(pk=self.k.tercero_id)
            mxn = terceros.agregar_rol(t, "proveedor", "MXN").subcuenta_id
            self.val(self.pol([linea(SOFTWARE, debe="1160.00"), linea(mxn, haber="1160.00", documento="MX-9")], fecha=date(2026, 12, 12),
                              evento=("PROVISION", "mx-9", 1, "MX-9"),
                              altas=[dict(tipo="CXP", folio="MX-9", tercero_id=t.id, cuenta=mxn, total="1160.00")]))
            e = cartera.estado_de_cuenta(t, "CXP", date(2026, 12, 31))
            self.assertEqual(sorted((s["cuenta"], s["moneda"], s["mayor"], s["coincide"]) for s in e["subcuentas"]),
                             sorted([(mxn, "MXN", D("1160.00"), True), (CXP_USD, "USD", D("6800.00"), True)]))
            self.assertEqual((e["saldo"], e["mayor"], e["coincide_mayor"]), (D("7960.00"), D("7960.00"), True))

    def test_a3_una_valuacion_revertida_en_su_mes_se_puede_valuar_de_nuevo(self):
        """DEC-37 · Revertida con contrapartida dentro del mismo mes, la partida vuelve a «por validar» y admite otra valuación."""
        r = self.valua()
        self.revierte(r, date(2026, 12, 31))
        with self.ctx(rol="contador", periodo=DIC):
            p = self.partida(DIC, "USD-01")
            self.assertEqual((p.estado, p.version, self.saldos_doc()), ("por_validar", 2, ("6800.00", "400.00")))
            r2 = dolares.validar_valuacion(DIC, p.clave, p.huella, SNO)
            self.assertTrue(r2.nuevo)
            self.assertEqual((Valuacion.objects.count(), Valuacion.objects.filter(revertida_por__isnull=True).count(), self.saldos_doc()),
                             (2, 1, ("7080.00", "400.00")))
            self.assertFalse(dolares.validar_valuacion(DIC, p.clave, p.huella, SNO).nuevo)          # repetir: 0 pólizas
            self.assertEqual(self.partida(DIC, "USD-01").estado, "valuada")
            self.control()

    def test_a3_una_valuacion_revertida_no_cuenta_como_valuacion_de_cierre(self):
        """DEC-37 · Enero parte del valor valuado: si la valuación de diciembre se revirtió en diciembre, enero no liquida (C10)."""
        k = self.k
        self.revierte(self.valua(), date(2026, 12, 31))
        k.importa(BM, "bbva_2027-01.csv", [("FX-0201", "2027-01-20", "SPEI ENVIADO HOSTING GLOBAL USD 400.00", "7020.00", "0")], "39560.00", ENE,
                  fecha_ini="2027-01-01", fecha_fin="2027-01-31")
        prop = k.identifica("FX-0201", "pago", aplicaciones=[("USD-01", "400.00")], periodo=ENE).propuesta
        with self.ctx(periodo=ENE):
            prop = Propuesta.objects.get(pk=prop.pk)
            with self.assertRaises(Rechazo) as cm:
                contabilizar(prop.contenido, clave_idem=prop.clave_idem, huella_vista=prop.hash, rfc_ruta=SNO, periodo=ENE)
            self.assertEqual(cm.exception.codigo, "C10")
            self.assertIn("no se ha valuado al cierre de diciembre", cm.exception.mensaje)

    def test_a4_la_contrapartida_es_espejo_tambien_en_documento_y_fuente_del_tipo(self):
        """Regla 5 · Una contrapartida que no nombra el mismo documento (o la misma fuente del tipo) no es el espejo: C12."""
        with self.ctx(rol="contador", periodo=DIC):
            pz = Poliza.objects.get(pk=self.k.polizas["pasivo"].poliza_id)
            for campo, valor in (("documento", None), ("documento", "USD-99"), ("tc_fuente", "pactado")):
                p = proponer_contrapartida(pz, date(2026, 12, 6), "Prueba")
                for l in p["lineas"]:
                    if l["cuenta"] == CXP_USD:
                        l[campo] = valor
                with self.assertRaises(Rechazo, msg=campo) as cm:
                    contabilizar(p, clave_idem=clave_idempotente(SNO, "REVERSION", pz.id, 1), huella_vista=huella_propuesta(p), rfc_ruta=SNO, periodo=DIC)
                self.assertEqual((cm.exception.codigo, "espejo exacto" in cm.exception.mensaje), ("C12", True), campo)

    def test_a6_un_movimiento_fechado_antes_de_la_valuacion_vigente_no_entra(self):
        """DEC-37 · USD-01 valuada al 31/12: un pago fechado el 20/12 cambiaría las unidades que se valuaron (C10)."""
        self.valua()
        with self.ctx(periodo=DIC):
            d = self.doc()
            apl = dict(documento_id=d.id, importe="1770.00", tercero_id=d.tercero_id, clase="pago", importe_original="100.00")
            ls = [linea(CXP_USD, debe="1770.00", documento=d.folio, moneda="USD", importe_original="100.00", tipo_cambio="17.700000", tc_fuente="libros"),
                  linea(BM, haber="1770.00")]
            e = self.assertRechazo("C10", None, self.pol(ls, tipo="egreso", fecha=date(2026, 12, 20), evento=("PAGO", "a6", 1, "a6"), aplicaciones=[apl]))
            self.assertIn("ya está valuada al 31/12/2026", e.mensaje)
            self.assertEqual(self.saldos_doc(), ("7080.00", "400.00"))

    def test_a8_valor_en_libros_solo_al_liquidar_un_documento(self):
        """RQ-35 · «libros» no es una fuente de tipo de cambio: sólo la lleva la línea que liquida un documento, por sus unidades."""
        with self.ctx(periodo=DIC):
            d = self.doc()
            fx = dict(moneda="USD", tipo_cambio="17.000000", tc_fuente="libros")
            suelta = [linea(CXP_USD, debe="1700.00", documento=d.folio, importe_original="100.00", **fx), linea(BM, haber="1700.00")]
            e = self.assertRechazo("C08", None, self.pol(suelta, tipo="egreso", fecha=date(2026, 12, 20), evento=("PAGO", "a8", 1, "a8")))
            self.assertIn("valor en libros", e.mensaje)
            apl = dict(documento_id=d.id, importe="1530.00", tercero_id=d.tercero_id, clase="pago", importe_original="100.00")
            otras = [linea(CXP_USD, debe="1530.00", documento=d.folio, importe_original="90.00", **fx), linea(BM, haber="1530.00")]
            self.assertRechazo("C10", None, self.pol(otras, tipo="egreso", fecha=date(2026, 12, 20), evento=("PAGO", "a8b", 1, "a8b"), aplicaciones=[apl]))
            self.assertEqual(self.saldos_doc(), ("6800.00", "400.00"))
