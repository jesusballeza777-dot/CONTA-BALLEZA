"""F02 · Pantalla B-20 «Facturas y cobertura»: cargar ZIP y metadatos desde el navegador y ver qué falta."""
import re
from datetime import date
from unittest import mock

from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings

from libro.contabilidad import contabilizar
from libro.models import DocumentoFiscal, Hallazgo, IngestaLote, Poliza, Propuesta
from libro.sintetico import b20

from .base import MIC, PER, SNO, Nucleo, ajustes, cliente
from .test_lotes_cobertura import D1, f02

A, B = f"/e/{SNO}/{PER}", f"/e/{MIC}/{PER}"


def fila(pagina, dia):
    """Celdas de texto del renglón de cobertura de un día."""
    tr = re.search(rf'<tr id="dia-{dia:02d}".*?</tr>', pagina, re.S).group(0)
    return [re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", td)).strip() for td in re.findall(r"<td.*?</td>", tr, re.S)]


@ajustes
@override_settings(FECHA_OPERATIVA="2026-12-10")
class PantallaB20(Nucleo, TestCase):
    @classmethod
    def setUpTestData(cls):
        f02(cls)
        cls.p = b20()

    def setUp(self):
        cache.clear()
        self.aux, self.con, self.fis, self.soc = cliente(self.aux_a), cliente(self.contador), cliente(self.fiscal), cliente(self.socio)
        parche = mock.patch("libro.cobertura.inicio_operacion", return_value=D1)       # como en la demo: la empresa inicia en diciembre
        parche.start()
        self.addCleanup(parche.stop)

    def subir(self, archivos=(), meta=None, sentido="", desde="2026-12-01", hasta="2026-12-09", c=None, base=A, seguir=True):
        datos = {"archivo": [SimpleUploadedFile(n, x) for n, x in archivos], "sentido": sentido, "desde": desde, "hasta": hasta}
        if meta is not None:
            datos["metadatos"] = SimpleUploadedFile(*meta)
        return (c or self.aux).post(f"{base}/facturas/", datos, follow=seguir)

    def todo(self):
        """La jornada completa del prototipo: tres ZIP, V-001 y los metadatos de ambos sentidos."""
        self.subir([self.p["zips"][7], self.p["zips"][8]])
        self.subir([self.p["zips"][9], self.p["v001"]])
        self.subir(meta=self.p["meta_emitidos"], sentido="emitido")
        return self.subir(meta=self.p["meta_recibidos"], sentido="recibido")

    def test_antes_de_cargar_la_pantalla_dice_sin_datos(self):
        r = self.aux.get(f"{A}/facturas/")
        t = r.content.decode()
        self.assertContains(r, "Sin datos:</b> no se han cargado comprobantes ni metadatos de 2026-12.")
        self.assertEqual(fila(t, 9), ["09/12", "—", "—", "—", "—", "—", "—", "Sin datos"])
        self.assertEqual(fila(t, 5)[-1], "Día inhábil Sábado")
        self.assertEqual(fila(t, 11)[-1], "—")
        self.assertContains(r, 'id="btn_cargar"')
        self.assertContains(r, 'name="hasta" value="2026-12-09"', msg_prefix="Se sugiere declarar hasta ayer: sólo días terminados")
        self.assertContains(r, 'name="desde" value="2026-12-01"', msg_prefix="…desde el primer día sin cubrir (aquí, el inicio de la contabilidad)")
        self.assertContains(r, "esperada 09/12 · continua completa —")

    def test_cargar_zip_y_metadatos_reproduce_el_prototipo_b20(self):
        r = self.subir([self.p["zips"][7], self.p["zips"][8]])
        self.assertContains(r, "cfdi_2026-12-07.zip: lote de 15 archivos: 15 nuevos · 0 reconocidos sin efecto · 0 aislados.")
        self.assertContains(r, "cfdi_2026-12-08.zip: lote de 16 archivos: 16 nuevos · 0 reconocidos sin efecto · 0 aislados.")
        self.assertEqual(fila(r.content.decode(), 7), ["07/12", "Emitidos · Recibidos", "— · —", "6 · 9", "0", "0", "0", "! Parcial"])
        r = self.subir([self.p["zips"][9], self.p["v001"]])
        self.assertContains(r, "cfdi_2026-12-09.zip: lote de 19 archivos: 17 nuevos · 2 reconocidos sin efecto · 0 aislados.")
        r = self.subir(meta=self.p["meta_emitidos"], sentido="emitido")
        self.assertContains(r, "17 comprobantes emitidos según metadatos del 01/12/2026 al 09/12/2026 · 17 nuevos · 1 cancelación.")
        self.assertContains(r, "V-011 cancelado: su propuesta se detuvo.")
        r = self.subir(meta=self.p["meta_recibidos"], sentido="recibido")
        t = r.content.decode()
        self.assertEqual(fila(t, 7), ["07/12", "Emitidos · Recibidos", "6 · 9", "6 · 9", "0", "0", "0", "✓ Completo"])
        self.assertEqual(fila(t, 8), ["08/12", "Emitidos · Recibidos", "4 · 11", "4 · 11", "0", "1", "2", "✓ Completo"])
        self.assertEqual(fila(t, 9), ["09/12", "Emitidos · Recibidos", "5 · 13", "5 · 12", "1", "0", "0",
                                      "! Parcial Emitidos: Completo · Recibidos: Parcial"])
        self.assertEqual(fila(t, 10), ["10/12", "—", "—", "—", "—", "—", "—", "Sin datos"])
        self.assertEqual(fila(t, 4)[-1], "✓ Sin movimientos")
        self.assertEqual(fila(t, 2)[-1], "✓ Completo Emitidos: Completo · Recibidos: Sin movimientos")
        self.assertContains(r, "Falta 1 recibido del 09/12: UUID …4C7E de Servicios Regio por 2,320.00, vigente en metadatos. "
                               "Descárgalo del SAT y vuelve a cargar.")
        # §5.3: emitidos al día; recibidos con la fecha continua detenida en el 08/12.
        self.assertRegex(re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", t)),
                         r"CFDI emitidos : esperada 09/12 · continua completa 09/12 ✓ Al día .* CFDI recibidos : esperada 09/12 · "
                         r"continua completa 08/12 ! Parcial el 09/12")
        # Llega el XML que faltaba.
        r = self.subir([self.p["faltante"]])
        t = self.aux.get(f"{A}/facturas/").content.decode()
        self.assertEqual(fila(t, 9), ["09/12", "Emitidos · Recibidos", "5 · 13", "5 · 13", "0", "0", "0", "✓ Completo"])
        self.assertNotIn('id="faltantes"', t)

    def test_cargar_dos_veces_el_mismo_zip_no_duplica(self):
        self.todo()
        with self.ctx():
            antes = (DocumentoFiscal.objects.count(), Propuesta.objects.count(), Poliza.objects.count())
        r = self.subir([self.p["zips"][7]])
        self.assertContains(r, "cfdi_2026-12-07.zip: lote de 15 archivos (intento 2): 15 reconocidos, 0 efectos.")
        t = r.content.decode()
        self.assertEqual(fila(t, 7), ["07/12", "Emitidos · Recibidos", "6 · 9", "6 · 9", "0", "0", "15", "✓ Completo"])
        with self.ctx():
            self.assertEqual((DocumentoFiscal.objects.count(), Propuesta.objects.count(), Poliza.objects.count()), antes)
            self.assertEqual(list(IngestaLote.objects.filter(nombre="cfdi_2026-12-07.zip").order_by("intento").values_list("intento", "nuevos", "duplicados")),
                             [(1, 15, 0), (2, 0, 15)])
        self.assertContains(r, "intento 2")
        # Los mismos metadatos otra vez: tampoco.
        r = self.subir(meta=self.p["meta_recibidos"], sentido="recibido")
        self.assertContains(r, "duplicado, 0 efectos.")

    def test_metadatos_sin_sentido_o_ajenos_no_entran(self):
        r = self.subir(meta=self.p["meta_emitidos"])
        self.assertContains(r, "indica si los metadatos son de emitidos o recibidos y el rango de fechas")
        r = self.subir(meta=self.p["meta_emitidos"], sentido="recibido")
        self.assertContains(r, "ING-SENTIDO · ")
        r = self.subir(meta=self.p["meta_emitidos"], sentido="emitido", c=cliente(self.aux_b), base=B)
        self.assertContains(r, f"ING-RFC · Renglón 2")
        self.assertContains(r, f"no es de {MIC} ni para {MIC}. Estos metadatos no pertenecen a esta empresa.")
        r = self.subir([("notas.pdf", b"%PDF")])
        self.assertContains(r, "notas.pdf: aquí se cargan XML de CFDI o un ZIP de XML.")
        r = self.subir()
        self.assertContains(r, "Elige al menos un XML, un ZIP de XML o un archivo de metadatos.")
        self.assertContains(self.aux.get(f"{A}/facturas/"), "Sin datos:</b> no se han cargado comprobantes ni metadatos")

    def test_fiscalista_y_socio_consultan_la_cobertura_pero_no_cargan(self):
        self.todo()
        for c in (self.fis, self.soc):
            self.assertEqual(self.subir([self.p["zips"][7]], c=c, seguir=False).status_code, 403)
            r = c.get(f"{A}/facturas/")
            self.assertNotContains(r, 'id="carga"')
            self.assertEqual(fila(r.content.decode(), 8)[2:7], ["4 · 11", "4 · 11", "0", "1", "2"])

    def test_ficha_del_comprobante_relaciones_y_cancelacion(self):
        self.todo()
        with self.ctx():
            ids = dict(DocumentoFiscal.objects.values_list("referencia", "id"))
            detenida = Propuesta.objects.get(referencia="V-011", estado="obsoleta")
        r = self.aux.get(f"{A}/facturas/{ids['V-011']}/")
        self.assertContains(r, "✕ Cancelado · sustituido")
        self.assertContains(r, "Cancelado en el SAT el 09/12/2026 12:30.")
        self.assertContains(r, f'Lo sustituye <a href="{A}/facturas/{ids["V-012"]}/">V-012</a>')
        self.assertContains(r, "Su propuesta se detuvo y ya no se puede validar.")
        self.assertContains(r, "Propuesta v1 detenida: CFDI cancelado en el SAT el 09/12/2026 (V-011).")
        r = self.aux.get(f"{A}/facturas/{ids['V-002']}/")
        self.assertContains(r, "Pago (REP) ← lo paga")
        self.assertContains(r, f'<a href="{A}/facturas/{ids["P-001"]}/">P-001</a>')
        self.assertContains(r, "pagado <b>5,000.00</b> · insoluto según el REP 5,440.00")
        r = self.aux.get(f"{A}/facturas/{ids['NC-001']}/")
        self.assertContains(r, "Nota de crédito → disminuye")
        self.assertContains(r, "✓ Vinculado")
        r = self.aux.get(f"{A}/facturas/{ids['V-008']}/")
        self.assertContains(r, "Este comprobante volvió a llegar 1 vez: «duplicado, 0 efectos».")
        self.assertContains(r, "Sin relaciones:")
        # La propuesta detenida ya no aparece en la bandeja; abrirla lo explica.
        r = self.aux.get(f"{A}/bandeja/?p={detenida.id}", follow=True)
        self.assertContains(r, "La propuesta de V-011 está detenida y no se puede validar: CFDI cancelado en el SAT el 09/12/2026 (V-011).")
        self.assertNotContains(r, ">V-011<")
        # Filtro por día desde la tabla de cobertura.
        r = self.aux.get(f"{A}/facturas/?dia=2026-12-08&sentido=emitido")
        self.assertContains(r, "Comprobantes del 08/12/2026")
        self.assertEqual(len(re.findall(r'<td class="pf" title="UUID', r.content.decode())), 5)
        # Otra empresa no ve ni la ficha ni la cobertura.
        otro = cliente(self.aux_b)
        self.assertEqual(otro.get(f"{B}/facturas/{ids['V-011']}/").status_code, 404)
        self.assertContains(otro.get(f"{B}/facturas/"), "Sin datos:</b> no se han cargado comprobantes ni metadatos")

    def test_rep_antes_que_su_factura_se_ve_pendiente_de_vinculacion(self):
        r = self.subir([self.p["zips"][9]])
        self.assertContains(r, "Pendiente de vinculación.")
        self.assertContains(r, "(Pago (REP)) se refiere al comprobante")
        self.assertContains(r, "! Por vincular")
        r = self.subir([self.p["zips"][7]])
        self.assertNotContains(r, "(Pago (REP)) se refiere al comprobante")

    def test_el_contador_revisa_la_cancelacion_posterior_en_hallazgos(self):
        self.todo()
        self.assertContains(self.con.get(f"{A}/hallazgos/"), "Sin hallazgos:")
        with self.ctx():
            prop = Propuesta.objects.get(referencia="V-004")
            hecha = contabilizar(prop.contenido, clave_idem=prop.clave_idem, huella_vista=prop.hash, rfc_ruta=SNO, periodo=PER)
        r = self.subir(meta=self.p["meta_emitidos_corte2"], sentido="emitido")
        self.assertContains(r, "V-004 cancelado con póliza: se abrió un hallazgo.")
        self.assertContains(r, "1 hallazgo abierto.")
        self.assertEqual(fila(r.content.decode(), 7)[5], "1")
        r = self.con.get(f"{A}/hallazgos/")
        self.assertContains(r, '<b id="n_abiertos">1</b> abierto')
        self.assertContains(r, f"V-004 fue cancelado en el SAT el 10/12/2026 y ya tiene póliza {hecha.folio}.")
        self.assertContains(r, f"<b>{PER}</b> (abierto): {hecha.folio}")
        self.assertContains(r, "La reversión la decide una persona: contrapartida enlazada a la póliza (A16).")
        with self.ctx():
            h = Hallazgo.objects.get()
            doc_id = h.documento_id
        r = self.con.get(f"{A}/facturas/{doc_id}/")
        self.assertContains(r, "Ya tenía póliza:")
        self.assertContains(r, "Hallazgo CFDI-CANCELADO.")
        self.assertContains(r, f">{hecha.folio}</a>")
        self.assertEqual(cliente(self.aux_b).get(f"{B}/hallazgos/").content.decode().count('class="box err"'), 0)
