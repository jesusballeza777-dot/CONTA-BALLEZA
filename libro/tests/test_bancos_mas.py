"""F04 · Lo que rodea a MX-01: contrato de tres hojas, aclaración y «por identificar», PDF, definitivo, traspasos,
caja chica (DEC-34), préstamos, contrapartidas y privilegios (M07, M23, M27, M28, M29 · A39 · V-38).
"""
from datetime import date
from decimal import Decimal as D

from django.core.cache import cache
from django.db import connection, transaction
from django.db.utils import DatabaseError
from django.test import TestCase

from libro import bancos, caja, terceros
from libro.bancos import ErrorBanco
from libro.contabilidad import Rechazo, clave_idempotente, contabilizar, huella_propuesta, proponer_contrapartida
from libro.models import (AclaracionBancaria, Aplicacion, Bitacora, CuentaBancaria, FondoCaja, LayoutVersion, MovimientoBancario,
                          PartidaTransito, Poliza, Propuesta, ValeCaja)
from libro.sintetico import MX01_BANCO, estado_csv, estado_pdf, estado_xlsx

from .base import PER, SNO, Nucleo, ajustes
from .test_bancos import (BANCO, BANCO_2, CAJA, COMISION, IVA_C, IVA_NC, IVA_PAG, IVA_PEND, POR_IDENT, REGIO, SASB, bbva, identifica, importa,
                          lineas_de, mov, mx01_bancos, publica, saldo)
from .test_cartera import _control, _ctx, doc

NO_DED, PAPELERIA, COMBUSTIBLE = "601-99-000", "601-07-000", "601-06-000"


def _lineas(contenido):
    return sorted((l["cuenta"], str(l.get("debe") or "0.00"), str(l.get("haber") or "0.00"), l.get("documento")) for l in contenido["lineas"])


@ajustes
class Estados(Nucleo, TestCase):
    """Antes de cualquier estado bancario: apertura 30,000.00, V-001 y V-002 (12,000.00 c/u) y G-001 (5,800.00) provisionadas."""

    @classmethod
    def setUpTestData(cls):
        mx01_bancos(cls)

    def setUp(self):
        cache.clear()

    def lineas(self, resultado):
        with _ctx(self):
            return lineas_de(resultado)

    # ── F04.1 · contrato de tres hojas
    def test_excel_de_tres_hojas_trae_corte_movimientos_y_layout(self):
        apl = [("MB-01", 1, "OSA190312AB1", "", "V-002", 11600.00, "MXN", "", 12000.00, 400.00, "cliente", "Lucía (SASB)", 1, "Correo del 04/12 con la relación"),
               ("MB-02", 1, "", "", "G-001", 2900.00, "MXN", "", 5800.00, 2900.00, "despacho", "Francisco", 1, "Transferencia a Servicios Regio"),
               ("MB-99", 1, "", "", "V-001", 500.00, "MXN", "", 12000.00, 11500.00, "cliente", "Lucía (SASB)", 1, "Correo del 04/12")]
        x = estado_xlsx(MX01_BANCO, "30000.00", "2026-12-01", "2026-12-07", SNO, BANCO, aplicaciones=apl, naturalezas={"MB-01": "cobro", "MB-02": "pago"})
        r = importa(self, contenido=x, nombre="bbva_semana1.xlsx")
        self.assertEqual((r.corte.origen, r.nuevos, r.corte.saldo_ini, r.corte.saldo_fin, r.corte.preparo), ("Excel", 4, D("30000.00"), D("37584.00"), "cliente"))
        with _ctx(self):
            res = bancos.importar_layout(r.lectura, fuente=r.corte.fuente)
            self.assertEqual([(x["mov_id"], x["estado"]) for x in res], [("MB-01", "confirmado"), ("MB-02", "confirmado"), ("MB-99", "rechazado")])
            self.assertIn("LAY-ORIGINAL", res[2]["mensaje"])           # el layout no crea movimientos (DEC-32) y no detiene a los demás
            lay = LayoutVersion.objects.get(mov_id="MB-01")
            self.assertEqual((lay.origen, lay.preparo, lay.naturaleza, lay.fuente_id, lay.evidencia),
                             ("cliente", "Lucía (SASB)", "cobro", r.corte.fuente_id, "Correo del 04/12 con la relación"))
            self.assertTrue(Bitacora.objects.filter(evento="LAYOUT_RECHAZADO", detalle__mov="MB-99").exists())
            self.assertEqual(bancos.importar_layout(r.lectura, fuente=r.corte.fuente)[0]["estado"], "sin_cambio")       # idempotente
        publica(self, res[0]["propuesta"])
        publica(self, res[1]["propuesta"])
        with _ctx(self):
            self.assertEqual((doc("V-002").insoluto, doc("G-001").insoluto, saldo(BANCO)), (D("400.00"), D("2900.00"), D("38700.00")))

    # ── F04.3 · empate → aclaración → por identificar → identificación
    def test_empate_de_importes_va_a_aclaracion_y_nunca_se_aplica_por_antiguedad(self):
        importa(self, movs=[("MB-11", "2026-12-08", "DEPOSITO EN EFECTIVO SIN REFERENCIA", "0", "12000.00")], fecha_ini="2026-12-08", fecha_fin="2026-12-08")
        with _ctx(self):
            c = bancos.candidatos(mov("MB-11"))
            self.assertEqual((c["exactos"], c["empate"], [x["doc"].folio for x in c["lista"] if x["exacto"]]), (2, True, ["V-001", "V-002"]))
            res = bancos.importar_archivo_layout("layout_sasb.csv", b"mov_id,linea,folio,importe_aplicado,evidencia\r\nMB-11,1,,12000.00,Correo del 08/12\r\n")
            self.assertEqual([(x["mov_id"], x["estado"]) for x in res], [("MB-11", "aclaracion")])
            acl = AclaracionBancaria.objects.get()
            self.assertEqual((acl.clave, acl.estado, acl.detalle["candidatos"]), ("ACL-0001", "abierta", ["V-001", "V-002"]))
            self.assertIn("Hay 2 facturas con ese mismo saldo", acl.motivo)
            self.assertFalse(Propuesta.objects.filter(evento_origen="MB-11").exists())        # sin layout confirmado no hay propuesta (M23)
            self.assertFalse(LayoutVersion.objects.filter(mov_id="MB-11").exists())
            self.assertEqual([f["estado"] for f in bancos.movimientos(bbva(), PER)], ["aclaracion"])
            self.assertEqual(bancos.pedir_aclaracion(mov("MB-11"), "otra vez").id, acl.id)    # repetir no abre otra
            with self.assertRaises(ErrorBanco) as cm:
                bancos.aprobar_por_identificar(acl, "Sin respuesta")
            self.assertEqual(cm.exception.codigo, "BAN-PERMISO")
        with _ctx(self, "contador"):
            r = bancos.aprobar_por_identificar(AclaracionBancaria.objects.get(), "El cliente no respondió en el plazo")
            self.assertEqual((r.layout.naturaleza, r.propuesta.evento_tipo, AclaracionBancaria.objects.get().estado), ("pendiente", "DEPOSITO", "por_identificar"))
        p1 = publica(self, r.propuesta)
        self.assertEqual(self.lineas(p1), [(BANCO, "12000.00", "0.00", "MB-11"), (POR_IDENT, "0.00", "12000.00", None)])
        with _ctx(self):
            self.assertEqual((saldo(POR_IDENT), doc("V-001").insoluto, doc("V-002").insoluto), (D("-12000.00"), D("12000.00"), D("12000.00")))
        # Llega la respuesta: era V-001. Versión nueva del layout → rectificación con póliza (cambia la cuenta); el banco no se toca.
        r2 = identifica(self, "MB-11", "cobro", [("V-001", "12000.00")], evidencia="Correo del cliente del 15/12: el depósito paga V-001")
        rect = r2.rectificacion
        self.assertEqual((rect.clase, rect.layout_anterior, rect.layout_nuevo, r2.propuesta), ("reclasificacion", 1, 2, None))
        with _ctx(self, "contador"):
            ficha = bancos.ficha_rectificacion(rect)
            self.assertEqual(_lineas(ficha["contenido"]), sorted([(POR_IDENT, "12000.00", "0.00", None), (SASB, "0.00", "12000.00", "V-001"),
                                                                 (IVA_NC, "1655.17", "0.00", None), (IVA_C, "0.00", "1655.17", None)]))
            antes = (saldo(BANCO), Poliza.objects.count())
            rect, res = bancos.aprobar_rectificacion(rect, "El cliente confirmó que el depósito paga V-001", ficha["huella"], SNO)
            self.assertEqual((saldo(BANCO), Poliza.objects.count(), rect.estado), (antes[0], antes[1] + 1, "aprobada"))
            self.assertEqual((saldo(POR_IDENT), doc("V-001").insoluto, doc("V-001").iva_pendiente, saldo(SASB)), (D("0.00"), D("0.00"), D("0.00"), D("12000.00")))
            a = Aplicacion.objects.get(mov_id="MB-11")
            self.assertEqual((a.documento.folio, a.importe, a.iva_trasladado, a.layout_version, a.poliza_id), ("V-001", D("12000.00"), D("1655.17"), 2, res.poliza_id))
            self.assertEqual(bancos.verificar_layout(PER), [])
            _control(self)

    def test_plantilla_prellenada_va_y_vuelve(self):
        importa(self)
        publica(self, identifica(self, "MB-01", "cobro", [("V-002", "11600.00")]).propuesta)
        with _ctx(self):
            texto, n = bancos.plantilla_layout(bbva(), PER)
            self.assertEqual(n, 3)
            renglones = texto.splitlines()
            self.assertTrue(renglones[0].startswith(f"# RFC,{SNO},"))
            self.assertEqual([r.split(",")[0] for r in renglones[2:]], ["MB-02", "MB-03", "MB-04"])
            # el cliente llena sólo MB-02 y devuelve el archivo; los renglones en blanco no son una instrucción
            llenas = [r for r in renglones]
            celdas = llenas[2].split(",")
            celdas[4], celdas[5], celdas[13] = "G-001", "2900.00", "Relación de pagos del 05/12"
            llenas[2] = ",".join(celdas)
            res = bancos.importar_archivo_layout("layout_devuelto.csv", "\r\n".join(llenas).encode("utf-8-sig"))
            self.assertEqual([(x["mov_id"], x["estado"]) for x in res], [("MB-02", "confirmado")])
            self.assertEqual(LayoutVersion.objects.get(mov_id="MB-02").origen, "cliente")
            with self.assertRaises(ErrorBanco) as cm:
                bancos.importar_archivo_layout("nota.csv", b"hola,mundo\r\n1,2\r\n")
            self.assertEqual(cm.exception.codigo, "BAN-FORMATO")

    # ── F04.7 · PDF protegido por el cotejo de saldo (V-38)
    def test_pdf_se_lee_y_el_saldo_lo_protege(self):
        r = importa(self, contenido=estado_pdf(MX01_BANCO, "30000.00", "2026-12-01", "2026-12-07"), nombre="estado_bbva.pdf")
        self.assertEqual((r.corte.origen, r.nuevos, r.corte.saldo_fin, r.corte.fecha_ini, r.corte.fecha_fin),
                         ("PDF", 4, D("37584.00"), date(2026, 12, 1), date(2026, 12, 7)))
        with _ctx(self):
            m = mov("MB-03")
            self.assertEqual((m.descripcion, m.cargo, m.saldo_corrido), ("RETIRO EN VENTANILLA FONDO FIJO", D("1000.00"), D("37700.00")))

    def test_pdf_con_un_renglon_que_no_se_leyo_no_entra(self):
        with self.assertRaises(ErrorBanco) as cm:
            importa(self, contenido=estado_pdf(MX01_BANCO, "30000.00", "2026-12-01", "2026-12-07", saldo_fin="37584.00", omitir=("MB-03",)), nombre="estado.pdf")
        self.assertEqual(cm.exception.codigo, "BAN-SALDO")
        with _ctx(self):
            self.assertEqual(MovimientoBancario.objects.count(), 0)
            self.assertTrue(Bitacora.objects.filter(evento="CORTE_RECHAZADO", detalle__codigo="BAN-SALDO").exists())

    # ── F04.2 · estado definitivo contra cortes diarios
    def test_estado_definitivo_reconoce_los_cortes_y_avisa_lo_que_difiere(self):
        importa(self)
        with _ctx(self):
            movs = MX01_BANCO + [("MB-05", "2026-12-20", "SPEI RECIBIDO SIN REFERENCIA", "0", "500.00")]
            r = bancos.importar_corte(bbva(), "bbva_diciembre.csv", estado_csv(movs, "30000.00", fecha_ini="2026-12-01", fecha_fin="2026-12-31"),
                                      clase="definitivo")
            self.assertEqual((r.nuevos, r.reconocidos, r.corte.clase, MovimientoBancario.objects.count()), (1, 4, "definitivo", 5))
            self.assertEqual([(h["codigo"], h["mov"]) for h in r.hallazgos], [("BK-DIF", "MB-05")])
            self.assertTrue(Bitacora.objects.filter(evento="BK-DIF").exists())
            self.assertEqual(bancos.saldo_del_banco(bbva(), date(2026, 12, 31))[:2], (D("38084.00"), date(2026, 12, 31)))

    # ── F04.5 · traspaso con una pierna en tránsito
    def test_traspaso_con_una_pierna_en_transito(self):
        with _ctx(self, "contador"):
            bancos.alta_cuenta_bancaria(BANCO_2, "Banorte", "Banorte ···8830", "8830")
        importa(self, movs=[("MB-21", "2026-12-09", "TRASPASO A BANORTE", "5000.00", "0")], fecha_ini="2026-12-09", fecha_fin="2026-12-09")
        with _ctx(self):
            with self.assertRaises(ErrorBanco) as cm:
                bancos.identificar(mov("MB-21"), "traspaso", desglose=[(BANCO_2, "5000.00", "")], evidencia="Comprobante del traspaso")
            self.assertEqual(cm.exception.codigo, "LAY-TRASPASO")
        r = identifica(self, "MB-21", "traspaso", desglose=[(BANCO_2, "5000.00", "")], clave="TR-01", evidencia="Comprobante del traspaso")
        p = publica(self, r.propuesta)
        self.assertEqual(self.lineas(p), [(BANCO_2, "5000.00", "0.00", "TR-01"), (BANCO, "0.00", "5000.00", "MB-21")])
        with _ctx(self, "contador"):
            banorte = CuentaBancaria.objects.get(cuenta_id=BANCO_2)
            c = bancos.conciliar(banorte, PER)
            self.assertEqual((c["saldo_banco"], c["libros"], c["cuadra"], [(x["ref"], x["efecto"]) for x in c["transito"]]),
                             (None, D("5000.00"), False, [("TR-01", D("5000.00"))]))
            with self.assertRaises(ErrorBanco) as cm:
                bancos.marcar_revisada(banorte, PER)
            self.assertEqual(cm.exception.codigo, "CON-SALDO")                         # sin el original no hay conciliación
        importa(self, movs=[], saldo_ini="0.00", cuenta=BANCO_2, nombre="banorte_1.csv", fecha_ini="2026-12-01", fecha_fin="2026-12-09")
        with _ctx(self, "contador"):
            c = bancos.conciliar(banorte, PER)
            self.assertEqual((c["saldo_banco"], c["depositos"], c["conciliado"], c["diferencia"], c["cuadra"], c["completo"]),
                             (D("0.00"), D("5000.00"), D("5000.00"), D("0.00"), True, False))
            with self.assertRaises(ErrorBanco) as cm:
                bancos.marcar_revisada(banorte, PER)                                   # el estado no llega al fin de mes
            self.assertEqual(cm.exception.codigo, "CON-SALDO")
        importa(self, movs=[("N-01", "2026-12-10", "TRASPASO RECIBIDO DE BBVA", "0", "5000.00")], saldo_ini="0.00", cuenta=BANCO_2, nombre="banorte_2.csv",
                fecha_ini="2026-12-10", fecha_fin="2026-12-31")
        with _ctx(self):
            n = Poliza.objects.count()
            r2 = bancos.identificar(mov("N-01"), "traspaso", desglose=[(BANCO, "5000.00", "")], clave="TR-01", evidencia="Comprobante del traspaso")
            self.assertEqual((r2.propuesta.estado, r2.propuesta.poliza_id, Poliza.objects.count()), ("validada", p.poliza_id, n))   # una póliza por traspaso
            self.assertEqual([f["estado"] for f in bancos.movimientos(banorte, PER)], ["contabilizado"])
        with _ctx(self, "contador"):
            c = bancos.conciliar(banorte, PER)
            self.assertEqual((c["saldo_banco"], c["transito"], c["n_conciliados"], c["cuadra"], c["completo"]), (D("5000.00"), [], 1, True, True))
            rev = bancos.marcar_revisada(banorte, PER)
            self.assertEqual((rev.saldo_banco, rev.saldo_libros, rev.diferencia), (D("5000.00"), D("5000.00"), D("0.00")))

    # ── F04.6 · caja chica (DEC-34)
    def test_caja_chica_consumo_reposicion_y_arqueo(self):
        importa(self)
        with _ctx(self):
            fondo = FondoCaja.objects.get(clave="CAJA-01")
            r = caja.fondear(fondo, mov("MB-03"), "Vale de fondo fijo firmado por Recepción")
        publica(self, r.propuesta)
        with _ctx(self):
            v1 = caja.capturar_vale(fondo, "VC-01", date(2026, 12, 9), "Papelería", PAPELERIA, "232.00", "32.00", "uuid-papeleria")
            v2 = caja.capturar_vale(fondo, "VC-02", date(2026, 12, 10), "Gasolina", COMBUSTIBLE, "500.00", "68.97", "uuid-gasolina")
            v3 = caja.capturar_vale(fondo, "VC-03", date(2026, 12, 11), "Propinas", PAPELERIA, "100.00")
            with self.assertRaises(ErrorBanco) as cm:                                  # un fondo de 1,000.00 no paga 2,320.00
                caja.capturar_vale(fondo, "VC-04", date(2026, 12, 20), "Reparación urgente", "601-03-000", "2320.00", "320.00", "uuid-reparacion")
            self.assertEqual(cm.exception.codigo, "CAJ-FONDO")
            self.assertEqual([(v.subtotal, v.iva, v.no_deducible, v.motivo) for v in (v1, v2, v3)],
                             [(D("200.00"), D("32.00"), D("0.00"), ""), (D("0.00"), D("0.00"), D("500.00"), "combustible pagado en efectivo"),
                              (D("0.00"), D("0.00"), D("100.00"), "sin comprobante fiscal")])
            with self.assertRaises(ErrorBanco) as cm:
                caja.capturar_vale(fondo, "VC-01", date(2026, 12, 9), "Repetido", PAPELERIA, "10.00")
            self.assertEqual(cm.exception.codigo, "CAJ-DATOS")
            prop = caja.proponer_consumo(fondo, date(2026, 12, 15))
            self.assertEqual(_lineas(prop.contenido), sorted([(PAPELERIA, "200.00", "0.00", None), (IVA_PAG, "32.00", "0.00", None),
                                                             (NO_DED, "600.00", "0.00", None), (CAJA, "0.00", "832.00", "DC-0001")]))
            with self.assertRaises(ErrorBanco) as cm:
                caja.proponer_consumo(fondo, date(2026, 12, 15))                       # los mismos vales no se consumen dos veces
            self.assertEqual(cm.exception.codigo, "CAJ-VACIO")
        publica(self, prop)
        with _ctx(self):
            self.assertEqual((saldo(CAJA), saldo(NO_DED)), (D("168.00"), D("600.00")))
            with self.assertRaises(ErrorBanco) as cm:
                caja.arqueo(fondo, date(2026, 12, 15), "150.00")
            self.assertEqual(cm.exception.codigo, "CAJ-ARQUEO")
            a = caja.arqueo(fondo, date(2026, 12, 15), "168.00")
            self.assertEqual((a.efectivo, a.vales, a.fondo_monto, a.diferencia), (D("168.00"), D("832.00"), D("1000.00"), D("0.00")))
            b = caja.arqueo(fondo, date(2026, 12, 15), "150.00", "Faltante por aclarar con Recepción")
            self.assertEqual(b.diferencia, D("-18.00"))                                # queda a la vista; no se ajusta sola
        importa(self, movs=[("MB-31", "2026-12-16", "RETIRO EN VENTANILLA", "800.00", "0"), ("MB-32", "2026-12-16", "RETIRO REPOSICION FONDO", "832.00", "0")],
                saldo_ini="37584.00", nombre="bbva_2.csv", fecha_ini="2026-12-08", fecha_fin="2026-12-16")
        with _ctx(self):
            with self.assertRaises(ErrorBanco) as cm:
                caja.reponer(fondo, mov("MB-31"), "Vales VC-01 a VC-03")
            self.assertEqual(cm.exception.codigo, "CAJ-REPOSICION")                    # la reposición es por el importe exacto de los vales
            r = caja.reponer(fondo, mov("MB-32"), "Vales VC-01 a VC-03")
            self.assertEqual((r.propuesta.evento_tipo, r.propuesta.contenido["tipo"]), ("CAJA", "diario"))
        p = publica(self, r.propuesta)
        self.assertEqual(self.lineas(p), [(CAJA, "832.00", "0.00", None), (BANCO, "0.00", "832.00", "MB-32")])
        with _ctx(self):
            self.assertEqual((saldo(CAJA), [v.folio for v in caja.vales_pendientes(fondo)]), (D("1000.00"), []))
            self.assertEqual(set(ValeCaja.objects.filter(reposicion="MB-32").values_list("folio", flat=True)), {"VC-01", "VC-02", "VC-03"})

    # ── F04.6 · préstamos
    def test_prestamo_exige_contrato_y_avisa_el_efectivo_mayor_al_umbral(self):
        importa(self, movs=[("MB-41", "2026-12-08", "DEPOSITO EN EFECTIVO", "0", "700000.00")], fecha_ini="2026-12-08", fecha_fin="2026-12-08")
        with _ctx(self, "contador"):
            socio = terceros.alta_tercero(rfc="XAXX010101000", nombre="Socio Francisco B.", roles=("socio",))
            with self.assertRaises(ErrorBanco) as cm:
                caja.registrar_prestamo("P-01", socio, "700000.00", date(2026, 12, 8), "", en_efectivo=True)
            self.assertEqual(cm.exception.codigo, "PRE-CONTRATO")
            with self.assertRaises(ErrorBanco) as cm:
                bancos.identificar(mov("MB-41"), "prestamo", evidencia="Dice el cliente que es un préstamo")
            self.assertEqual(cm.exception.codigo, "LAY-PRESTAMO")                      # sin contrato no es préstamo: aclaración
            self.assertEqual(caja.alertas_prestamos(date(2026, 12, 31)), [])
            p = caja.registrar_prestamo("P-01", socio, "700000.00", date(2026, 12, 8), "Contrato de mutuo del 08/12/2026", en_efectivo=True)
            alertas = caja.alertas_prestamos(date(2026, 12, 20))
            self.assertEqual((len(alertas), alertas[0]["vencida"], alertas[0]["umbral"]), (1, False, D("600000")))
            self.assertIn("más de 600,000.00", alertas[0]["texto"])
            self.assertTrue(caja.alertas_prestamos(date(2027, 3, 1))[0]["vencida"])
            r = bancos.identificar(mov("MB-41"), "prestamo", clave="P-01", evidencia="Contrato de mutuo del 08/12/2026")
        res = publica(self, r.propuesta)
        self.assertEqual(self.lineas(res), [(BANCO, "700000.00", "0.00", "MB-41"), (p.cuenta_id, "0.00", "700000.00", None)])

    # ── contrapartidas y privilegios
    def test_lo_que_el_banco_ya_refleja_no_se_revierte_y_un_cheque_en_transito_si(self):
        importa(self)
        i01 = publica(self, identifica(self, "MB-01", "cobro", [("V-002", "11600.00")]).propuesta)
        with _ctx(self):
            partida, r = bancos.emitir_cheque(bbva(), "0012", date(2026, 12, 10), "5800.00", [(doc("G-001"), "5800.00")], "Póliza de cheque 0012")
        ch = publica(self, r.propuesta)
        with _ctx(self, "contador"):
            g = doc("G-001")
            self.assertEqual((g.insoluto, g.iva_pendiente, g.iva_en_transito, saldo(IVA_PEND), saldo(IVA_PAG)),
                             (D("0.00"), D("800.00"), D("800.00"), D("800.00"), D("0.00")))       # DEC-25: el IVA espera al cobro
            p = proponer_contrapartida(Poliza.objects.get(pk=i01.poliza_id), date(2026, 12, 12), "Se aplicó mal")
            with self.assertRaises(Rechazo) as cm:
                contabilizar(p, clave_idem=clave_idempotente(SNO, "REVERSION", i01.poliza_id, 1), huella_vista=huella_propuesta(p), rfc_ruta=SNO, periodo=PER)
            self.assertEqual(cm.exception.codigo, "C11")
            self.assertIn("su póliza no se revierte", cm.exception.mensaje)
            p = proponer_contrapartida(Poliza.objects.get(pk=ch.poliza_id), date(2026, 12, 12), "Cheque 0012 cancelado antes de cobrarse")
            contabilizar(p, clave_idem=clave_idempotente(SNO, "REVERSION", ch.poliza_id, 1), huella_vista=huella_propuesta(p), rfc_ruta=SNO, periodo=PER)
            g = doc("G-001")
            self.assertEqual((g.insoluto, g.iva_pendiente, g.iva_en_transito, saldo(REGIO)), (D("5800.00"), D("800.00"), D("0.00"), D("-5800.00")))
            self.assertEqual(bancos.conciliar(bbva(), PER)["transito"], [])
            self.assertEqual(PartidaTransito.objects.get().clave, partida.clave)
            _control(self)

    def test_el_rol_web_no_edita_originales_ni_aprueba_por_su_cuenta(self):
        importa(self)
        i01 = publica(self, identifica(self, "MB-01", "cobro", [("V-002", "11600.00")]).propuesta)
        rect = identifica(self, "MB-01", "cobro", [("V-001", "11600.00")], evidencia="El cliente corrige el folio").rectificacion
        with _ctx(self, "contador"):
            for sql in ("UPDATE movimiento_bancario SET abono = 1 WHERE mov_id = 'MB-01'", "DELETE FROM corte_bancario",
                        f"UPDATE rectificacion SET estado = 'aprobada' WHERE id = {rect.id}", "DELETE FROM layout_version",
                        f"INSERT INTO aplicacion (documento_id, poliza_id, importe, fecha_efecto) VALUES (1, {i01.poliza_id}, 1, '2026-12-04')",
                        "UPDATE conciliacion SET diferencia = 0", "DELETE FROM vale_caja"):
                with self.assertRaises(DatabaseError, msg=sql):
                    with transaction.atomic(), connection.cursor() as c:
                        c.execute(sql)
            self.assertEqual(COMISION, "601-20-000")
