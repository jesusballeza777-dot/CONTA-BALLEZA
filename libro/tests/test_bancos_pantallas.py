"""F04 · Pantallas de Bancos (B-18, B-21, B-24): lo que la persona ve y lo que cada función puede hacer. Demostración de la
ficha: «Francisco procesa MX-01 y cambia el folio con una v2; el contador revisa la conciliación de BBVA».
"""
from decimal import Decimal as D

from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase

from libro import bancos
from libro.models import (AclaracionBancaria, ArqueoCaja, Bitacora, Conciliacion, CuentaBancaria, FondoCaja, MovimientoBancario, PartidaTransito,
                          Poliza, Prestamo, Propuesta, Rectificacion, ValeCaja)
from libro.sintetico import MX01_BANCO, estado_csv

from .base import MIC, PER, SNO, Nucleo, ajustes, cliente
from .test_bancos import BANCO, CAJA, SASB, VENTAS, bbva, importa, mov, mx01_bancos, mx01_completo, saldo
from .test_cartera import _ctx, doc
from .test_primera_factura import oculto

A, B = f"/e/{SNO}/{PER}", f"/e/{MIC}/{PER}"


class Pantallas(Nucleo):
    def setUp(self):
        cache.clear()
        self.aux, self.con, self.fis = cliente(self.aux_a), cliente(self.contador), cliente(self.fiscal)

    def ids(self):
        with _ctx(self):
            return bbva().id, {m.mov_id: m.id for m in MovimientoBancario.objects.all()}, {f: doc(f).id for f in ("V-001", "V-002", "G-001")}

    def validar(self, prop, c=None):
        c = c or self.aux
        ficha = c.get(f"{A}/bandeja/?p={prop.id}")
        self.assertContains(ficha, "Origen (banco y layout)")
        self.assertContains(ficha, 'id="origen_banco"')
        return c.post(f"{A}/bandeja/validar/", {"propuesta_id": oculto(ficha, "propuesta_id"), "huella_vista": oculto(ficha, "huella_vista")}, follow=True)

    def propuesta(self, origen):
        with _ctx(self):
            return Propuesta.objects.exclude(estado="obsoleta").get(evento_origen=origen)


@ajustes
class SinEstado(Pantallas, TestCase):
    """MX-01 provisionado y la cuenta BBVA declarada, sin ningún estado bancario todavía."""

    @classmethod
    def setUpTestData(cls):
        mx01_bancos(cls)

    def test_sin_estado_no_es_sin_movimientos(self):
        cb, _, _ = self.ids()
        r = self.aux.get(f"{A}/bancos/")
        self.assertContains(r, "BBVA ···4471")
        self.assertContains(r, "✕ sin estado")
        self.assertContains(r, "Sin datos del periodo")
        r = self.aux.get(f"{A}/bancos/{cb}/")
        self.assertContains(r, "«Sin estado» no es «sin movimientos»")
        self.assertContains(r, "Importar y cotejar")
        self.assertNotContains(self.fis.get(f"{A}/bancos/{cb}/"), "Importar y cotejar")       # el fiscalista consulta

    def test_importar_por_pantalla_coteja_y_no_duplica(self):
        cb, _, _ = self.ids()
        archivo = lambda datos, nombre="bbva_semana1.csv": {"archivo": SimpleUploadedFile(nombre, datos, content_type="text/csv")}      # noqa: E731
        bueno = estado_csv(MX01_BANCO, "30000.00", fecha_ini="2026-12-01", fecha_fin="2026-12-07")
        self.assertEqual(self.fis.post(f"{A}/bancos/{cb}/importar/", archivo(bueno)).status_code, 403)
        malo = estado_csv(MX01_BANCO[:3], "30000.00", saldo_fin="37584.00", fecha_ini="2026-12-01", fecha_fin="2026-12-07")
        r = self.aux.post(f"{A}/bancos/{cb}/importar/", archivo(malo), follow=True)
        self.assertContains(r, "BAN-SALDO")
        with _ctx(self):
            self.assertEqual(MovimientoBancario.objects.count(), 0)                            # si no cuadra, no entra nada (V-38)
        r = self.aux.post(f"{A}/bancos/{cb}/importar/", archivo(bueno), follow=True)
        self.assertContains(r, "4 movimiento(s) nuevo(s), 0 ya conocido(s)")
        self.assertContains(r, "30,000.00 + abonos 11,600.00 − cargos 4,016.00 = 37,584.00 ✓")
        self.assertContains(r, '<b id="saldo_banco">37,584.00</b>')
        self.assertContains(r, "Sin identificar (4)")
        r = self.aux.post(f"{A}/bancos/{cb}/importar/", archivo(bueno, "otra_vez.csv"), follow=True)
        self.assertContains(r, "ya estaba importado")
        self.assertContains(r, "0 efectos")
        with _ctx(self):
            self.assertEqual(MovimientoBancario.objects.count(), 4)
        r = self.aux.post(f"{A}/bancos/{cb}/importar/", {"archivo": SimpleUploadedFile("foto.png", b"\x89PNG....")}, follow=True)
        self.assertContains(r, "BAN-FORMATO")
        # Otra empresa: ni la cuenta ni sus movimientos existen por URL directa.
        otra = cliente(self.aux_b)
        self.assertEqual(otra.get(f"{A}/bancos/").status_code, 404)
        self.assertEqual(otra.get(f"{B}/bancos/{cb}/").status_code, 404)
        self.assertEqual(otra.post(f"{B}/bancos/{cb}/importar/", archivo(bueno)).status_code, 404)
        self.assertContains(otra.get(f"{B}/bancos/"), "Sin cuentas bancarias")

    def test_alta_de_cuenta_fondo_y_prestamo_son_del_contador(self):
        datos = {"cuenta": "102-01-002", "banco": "Banorte", "alias": "Banorte ···8830", "terminacion": "8830", "tipo": "banco"}
        self.assertEqual(self.aux.post(f"{A}/bancos/alta/", datos).status_code, 403)
        r = self.con.post(f"{A}/bancos/alta/", datos, follow=True)
        self.assertContains(r, "Banorte ···8830 quedó registrada sobre la cuenta 102-01-002")
        self.assertContains(self.con.post(f"{A}/bancos/alta/", datos, follow=True), "BAN-CUENTA")
        self.assertEqual(self.aux.post(f"{A}/bancos/prestamo/", {}).status_code, 403)
        base = {"clave": "P-01", "rfc_tercero": "OSA190312AB1", "importe": "700000.00", "fecha": "2026-12-08", "en_efectivo": "1"}
        self.assertContains(self.con.post(f"{A}/bancos/prestamo/", dict(base, contrato=""), follow=True), "PRE-CONTRATO")
        r = self.con.post(f"{A}/bancos/prestamo/", dict(base, contrato="Contrato de mutuo del 08/12/2026"), follow=True)
        self.assertContains(r, "Préstamo P-01")
        self.assertContains(r, 'id="alerta_prestamo"')
        self.assertContains(r, "más de 600,000.00")
        with _ctx(self):
            self.assertEqual((CuentaBancaria.objects.count(), Prestamo.objects.get().en_efectivo), (2, True))


@ajustes
class ConEstado(Pantallas, TestCase):
    """El corte del 01 al 07/12 importado; nadie ha identificado nada."""

    @classmethod
    def setUpTestData(cls):
        mx01_bancos(cls)
        importa(cls)

    def test_francisco_procesa_mx01_y_cambia_el_folio_con_una_v2(self):
        cb, m, d = self.ids()
        r = self.aux.get(f"{A}/bancos/movimiento/{m['MB-01']}/")
        self.assertContains(r, "SPEI RECIBIDO OPERADORA SASB OSA190312AB1")
        self.assertContains(r, "✕ Sin identificar")
        self.assertContains(r, f'name="ap_{d["V-002"]}"')
        self.assertContains(r, "en la descripción")                                         # el RFC del cliente viene en el renglón: ayuda, no elige
        # la suma no es el importe del movimiento → LAY-SUMA, y nada cambia
        r = self.aux.post(f"{A}/bancos/movimiento/{m['MB-01']}/identificar/",
                          {"naturaleza": "cobro", f"ap_{d['V-002']}": "11000.00", "evidencia": "Correo del cliente"}, follow=True)
        self.assertContains(r, "LAY-SUMA")
        self.assertEqual(self.fis.post(f"{A}/bancos/movimiento/{m['MB-01']}/identificar/", {"naturaleza": "cobro"}).status_code, 403)
        r = self.aux.post(f"{A}/bancos/movimiento/{m['MB-01']}/identificar/",
                          {"naturaleza": "cobro", "origen": "cliente", f"ap_{d['V-002']}": "11,600.00", f"ap_{d['V-001']}": "",
                           "evidencia": "Correo del cliente con la relación de pagos"}, follow=True)
        self.assertContains(r, "Layout v1 confirmado. La propuesta de MB-01 está en «Por validar»")
        self.assertContains(r, 'id="layout_v1"')
        self.assertContains(r, "! Por validar")
        r = self.validar(self.propuesta("MB-01"))
        self.assertContains(r, "I-01")
        with _ctx(self):
            self.assertEqual((doc("V-002").insoluto, doc("V-001").insoluto, saldo(BANCO)), (D("400.00"), D("12000.00"), D("41600.00")))
        r = self.aux.get(f"{A}/bancos/{cb}/")
        self.assertContains(r, "Contabilizado (1)")
        self.assertContains(r, "Sin identificar (3)")
        # El cliente corrige: el depósito era de V-001. Francisco confirma la v2; no nace otra propuesta ni otra póliza.
        r = self.aux.get(f"{A}/bancos/movimiento/{m['MB-01']}/")
        self.assertContains(r, 'id="aviso_rectificacion"')
        self.assertContains(r, "Confirmar v2 y solicitar rectificación")
        antes = self.foto()
        r = self.aux.post(f"{A}/bancos/movimiento/{m['MB-01']}/identificar/",
                          {"naturaleza": "cobro", "origen": "cliente", f"ap_{d['V-001']}": "11600.00", f"ap_{d['V-002']}": "",
                           "evidencia": "El cliente corrige el folio en el layout v2"}, follow=True)
        with _ctx(self):
            rect = Rectificacion.objects.get()
        self.assertRedirects(r, f"{A}/bancos/rectificacion/{rect.id}/")
        self.assertContains(r, "Evento sin póliza (RECTIFICA_APLICACION)")
        self.assertContains(r, 'id="solo_contador"')                                        # R01: el auxiliar la solicita, no la aprueba
        self.assertNotContains(r, 'id="btn_aprobar"')
        self.assertEqual(self.aux.post(f"{A}/bancos/rectificacion/{rect.id}/aprobar/", {"motivo": "yo mismo", "huella": "x"}).status_code, 403)
        self.assertContains(self.aux.get(f"{A}/bancos/"), "C11 · Aplicaciones que no coinciden con su layout confirmado")
        ficha = self.con.get(f"{A}/bancos/rectificacion/{rect.id}/")
        self.assertContains(ficha, 'id="btn_aprobar"')
        self.assertContains(ficha, "Aprobar la rectificación (0 pólizas)")
        huella = oculto(ficha, "huella")
        r = self.con.post(f"{A}/bancos/rectificacion/{rect.id}/aprobar/", {"motivo": "", "huella": huella}, follow=True)
        self.assertContains(r, "C12")
        r = self.con.post(f"{A}/bancos/rectificacion/{rect.id}/aprobar/", {"motivo": "El cliente corrigió el folio", "huella": "0" * 64}, follow=True)
        self.assertContains(r, "C12")                                                       # la huella no es la de lo que vio
        r = self.con.post(f"{A}/bancos/rectificacion/{rect.id}/aprobar/",
                          {"motivo": "El cliente corrigió el folio (correo del 12/12)", "huella": huella}, follow=True)
        self.assertContains(r, "aprobada: 0 pólizas nuevas")
        self.assertContains(r, "✓ Aprobada")
        self.assertEqual(self.foto(), antes)                                                # banco, ventas, 105 y número de pólizas: sin cambio
        with _ctx(self):
            self.assertEqual((doc("V-002").insoluto, doc("V-001").insoluto), (D("12000.00"), D("400.00")))
            self.assertEqual(bancos.verificar_layout(PER), [])
        self.assertNotContains(self.aux.get(f"{A}/bancos/"), 'id="c11"')

    def foto(self):
        with _ctx(self):
            return Poliza.objects.count(), saldo(BANCO), saldo(VENTAS), saldo(SASB)

    def test_aclaracion_y_por_identificar(self):
        _, m, _ = self.ids()
        r = self.aux.post(f"{A}/bancos/movimiento/{m['MB-02']}/aclarar/", {"motivo": "No sabemos a qué factura corresponde el pago"}, follow=True)
        self.assertContains(r, "ACL-0001 abierta para MB-02")
        self.assertContains(r, "? En aclaración")
        self.assertNotContains(r, 'id="por_identificar"')                                   # eso lo decide el contador
        with _ctx(self):
            acl = AclaracionBancaria.objects.get()
            self.assertFalse(Propuesta.objects.filter(evento_origen="MB-02").exists())
        self.assertContains(self.aux.get(f"{A}/bancos/"), "ACL-0001")
        self.assertEqual(self.aux.post(f"{A}/bancos/aclaracion/{acl.id}/por-identificar/", {"motivo": "Sin respuesta"}).status_code, 403)
        r = self.con.post(f"{A}/bancos/aclaracion/{acl.id}/por-identificar/", {"motivo": "El cliente no respondió en el plazo"}, follow=True)
        self.assertContains(r, "MB-02 va a «por identificar»")
        self.assertEqual(self.propuesta("MB-02").evento_tipo, "DEPOSITO")

    def test_cheque_en_transito_y_su_liga_con_el_banco(self):
        cb, m, d = self.ids()
        datos = {"numero": "0012", "fecha": "2026-12-06", "importe": "2900.00", "documento": d["G-001"], "evidencia": "Póliza de cheque 0012"}
        self.assertEqual(self.fis.post(f"{A}/bancos/{cb}/cheque/", datos).status_code, 403)
        r = self.aux.post(f"{A}/bancos/{cb}/cheque/", datos, follow=True)
        self.assertContains(r, "CH-0012 por 2,900.00 quedó en tránsito")
        self.assertContains(self.validar(self.propuesta("CH-0012")), "E-01")
        r = self.aux.get(f"{A}/bancos/{cb}/conciliacion/")
        self.assertContains(r, '<td class="r mono" id="c_cheques">2,900.00</td>')
        self.assertContains(r, "CH-0012")
        # MB-02 es ese cheque cobrado: se liga, deja de estar en tránsito y nace la propuesta del IVA (DEC-25)
        r = self.aux.get(f"{A}/bancos/movimiento/{m['MB-02']}/")
        self.assertContains(r, "¿Es CH-0012?")
        with _ctx(self):
            partida = PartidaTransito.objects.get()
        r = self.aux.post(f"{A}/bancos/movimiento/{m['MB-02']}/ligar/", {"partida": partida.id}, follow=True)
        self.assertContains(r, "MB-02 es CH-0012: ya no está en tránsito. El IVA del cheque quedó propuesto")
        self.assertContains(r, "✓ Contabilizado")
        with _ctx(self):
            self.assertEqual(Propuesta.objects.get(evento_tipo="IVA_CHEQUE").total, D("400.00"))
        self.assertContains(self.aux.get(f"{A}/bancos/{cb}/conciliacion/"), '<td class="r mono" id="c_cheques">0.00</td>')

    def test_plantilla_y_layout_por_archivo(self):
        cb, m, _ = self.ids()
        r = self.aux.get(f"{A}/bancos/{cb}/plantilla.csv")
        self.assertEqual(r.status_code, 200)
        self.assertIn(f"layout_{SNO}_{BANCO}_{PER}_", r["Content-Disposition"])
        texto = r.content.decode("utf-8-sig")
        self.assertEqual([l.split(",")[0] for l in texto.splitlines()[2:]], ["MB-01", "MB-02", "MB-03", "MB-04"])
        with _ctx(self):
            self.assertTrue(Bitacora.objects.filter(evento="EXPORTACION", detalle__reporte="plantilla_layout").exists())
        layout = b"mov_id,linea,folio,importe_aplicado,evidencia\r\nMB-01,1,V-002,11600.00,Correo del 04/12\r\nMB-02,1,,2900.00,Correo del 05/12\r\n"
        r = self.aux.post(f"{A}/bancos/{cb}/layout/", {"archivo": SimpleUploadedFile("layout.csv", layout)}, follow=True)
        self.assertContains(r, "Layout: 1 confirmado(s), 1 a aclaración, 0 a rectificación, 0 rechazado(s), 0 sin cambio.")
        self.assertContains(r, "MB-02: ACL-0001: folio vacío; se pide aclaración")
        self.assertContains(r, "Por validar (1)")
        self.assertContains(r, "En aclaración (1)")
        self.assertEqual(self.fis.post(f"{A}/bancos/{cb}/layout/", {"archivo": SimpleUploadedFile("layout.csv", layout)}).status_code, 403)

    def test_caja_chica_por_pantalla(self):
        with _ctx(self):
            f = FondoCaja.objects.get().id
        r = self.aux.get(f"{A}/bancos/caja/")
        self.assertContains(r, "CAJA-01 · Recepción")
        vale = {"folio": "VC-01", "fecha": "2026-12-09", "concepto": "Gasolina", "cuenta_gasto": "601-06-000", "total": "500.00", "iva": "68.97",
                "comprobante": "uuid-gasolina"}
        self.assertEqual(self.fis.post(f"{A}/bancos/caja/{f}/vale/", vale).status_code, 403)
        r = self.aux.post(f"{A}/bancos/caja/{f}/vale/", vale, follow=True)
        self.assertContains(r, "Vale VC-01 por 500.00 capturado. No deducible: combustible pagado en efectivo (DEC-34).")
        r = self.aux.post(f"{A}/bancos/caja/{f}/consumo/", {"fecha": "2026-12-15"}, follow=True)
        self.assertContains(r, "Consumo DC-0001 por 500.00 preparado")
        r = self.aux.post(f"{A}/bancos/caja/{f}/arqueo/", {"fecha": "2026-12-15", "efectivo": "400.00"}, follow=True)
        self.assertContains(r, "CAJ-ARQUEO")
        r = self.aux.post(f"{A}/bancos/caja/{f}/arqueo/", {"fecha": "2026-12-15", "efectivo": "500.00"}, follow=True)
        self.assertContains(r, "efectivo 500.00 + vales 500.00 = fondo 1,000.00 ✓")
        self.assertEqual(self.aux.post(f"{A}/bancos/caja/abrir/", {}).status_code, 403)
        r = self.con.post(f"{A}/bancos/caja/abrir/", {"clave": "CAJA-02", "cuenta": CAJA, "custodio": "Almacén", "monto": "500.00"}, follow=True)
        self.assertContains(r, "CAJ-DATOS")                                                 # la cuenta de caja ya es de CAJA-01
        with _ctx(self):
            self.assertEqual((ValeCaja.objects.count(), ArqueoCaja.objects.count(), FondoCaja.objects.count()), (1, 1, 1))

    def test_otra_empresa_no_ve_movimientos_ni_rectificaciones(self):
        _, m, _ = self.ids()
        otra = cliente(self.aux_b)
        self.assertEqual(otra.get(f"{B}/bancos/movimiento/{m['MB-01']}/").status_code, 404)
        self.assertEqual(otra.post(f"{B}/bancos/movimiento/{m['MB-01']}/identificar/", {"naturaleza": "cobro"}).status_code, 404)
        self.assertEqual(otra.get(f"{B}/bancos/rectificacion/1/").status_code, 404)
        self.assertEqual(otra.get(f"{A}/bancos/movimiento/{m['MB-01']}/").status_code, 404)


@ajustes
class Conciliada(Pantallas, TestCase):
    """MX-01 completo: los cuatro movimientos con su póliza."""

    @classmethod
    def setUpTestData(cls):
        mx01_bancos(cls)
        mx01_completo(cls)

    def test_el_contador_revisa_la_conciliacion_de_bbva(self):
        cb, _, _ = self.ids()
        r = self.aux.get(f"{A}/bancos/")
        self.assertContains(r, "✓ todos en libros")
        self.assertContains(r, "Cuadra al 07/12 · falta el estado al 31/12")               # cuadra, pero el estado no llega al cierre
        self.assertNotContains(r, "Cuadra · por revisar")
        r = self.con.get(f"{A}/bancos/{cb}/conciliacion/")
        for clave, valor in (("c_banco", "37,584.00"), ("c_cheques", "0.00"), ("c_depositos", "0.00"), ("c_conciliado", "37,584.00"),
                             ("c_libros", "37,584.00"), ("c_diferencia", "0.00")):
            self.assertContains(r, f'id="{clave}">{valor}</td>')
        self.assertContains(r, "Conciliados (4)")
        self.assertContains(r, "falta el estado al 31/12")
        self.assertNotContains(r, 'id="btn_revisar"')                                       # el estado no llega al fin del mes
        self.assertContains(self.con.post(f"{A}/bancos/{cb}/conciliacion/revisar/", follow=True), "CON-SALDO")
        importa(self, movs=[], saldo_ini="37584.00", nombre="bbva_resto.csv", fecha_ini="2026-12-08", fecha_fin="2026-12-31")
        self.assertNotContains(self.aux.get(f"{A}/bancos/{cb}/conciliacion/"), 'id="btn_revisar"')      # la revisa el contador
        self.assertEqual(self.aux.post(f"{A}/bancos/{cb}/conciliacion/revisar/").status_code, 403)
        self.assertContains(self.con.get(f"{A}/bancos/{cb}/conciliacion/"), 'id="btn_revisar"')
        r = self.con.post(f"{A}/bancos/{cb}/conciliacion/revisar/", follow=True)
        self.assertContains(r, "Conciliación de BBVA ···4471 revisada: banco 37,584.00 − cheques en tránsito 0.00 + depósitos en tránsito 0.00 = libros 37,584.00.")
        self.assertContains(r, "✓ Revisada")
        with _ctx(self):
            c = Conciliacion.objects.get()
            self.assertEqual((c.saldo_banco, c.saldo_libros, c.diferencia, c.revisada_por, c.detalle["conciliados"]),
                             (D("37584.00"), D("37584.00"), D("0.00"), self.contador.username, 4))
        self.assertContains(self.aux.get(f"{A}/bancos/"), "✓ Revisada")

    def test_movimiento_contabilizado_muestra_su_poliza_y_su_layout(self):
        _, m, _ = self.ids()
        r = self.aux.get(f"{A}/bancos/movimiento/{m['MB-04']}/")
        self.assertContains(r, "✓ Contabilizado")
        self.assertContains(r, "E-02")
        self.assertContains(r, "Comisión bancaria")
        self.assertContains(r, "CFDI de la comisión del banco")
        self.assertContains(self.aux.get(f"{A}/bancos/movimiento/{mov_pk(self, 'MB-03')}/"), "Caja chica")


def mov_pk(obj, clave):
    with _ctx(obj):
        return mov(clave).id
