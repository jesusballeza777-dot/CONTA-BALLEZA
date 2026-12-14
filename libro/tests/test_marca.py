"""CONT CAPITAL · la identidad visual no cambia lo que dicen las pantallas ni los reportes.

El nombre, el logotipo, la tipografía y los colores son presentación. Estas pruebas cuidan dos cosas: que la marca esté donde
se ve (marco, ingreso, PDF y Excel) y que el formato nuevo no movió una celda ni un texto de lo exportado, ni lo volvió
distinto al armarlo dos veces. Las cifras son de ejemplo y sólo viven aquí.
"""
import io
from datetime import date
from decimal import Decimal as D
from pathlib import Path
from types import SimpleNamespace

from django.conf import settings
from django.test import SimpleTestCase, TestCase
from openpyxl import load_workbook

from despacho import marca
from libro import exportar
from libro.reportes import Col, Reporte

EMPRESA = SimpleNamespace(rfc="MIC180522AB3", razon_social="Mantenimiento Industrial Cumbres, S.A. de C.V.")
EMITIDO = date(2027, 1, 8)
ESTATICO = Path(settings.BASE_DIR) / "despacho" / "static" / "despacho"


def _reporte(cuadra=True):
    return Reporte(clave="prueba", titulo="Ventas y cobros", iva="Ambos, rotulado", periodo="2026-12", corte=date(2026, 12, 31),
                   columnas=[Col("cliente", "Cliente"), Col("docs", "Documentos", "entero", True),
                             Col("ventas", "Ventas del mes (sin IVA)", "importe", True)],
                   filas=[dict(cliente="Talleres Escobedo", docs=2, ventas=D("22000.00")),
                          dict(cliente="Envases Plásticos Apodaca", docs=2, ventas=D("7500.00"))],
                   totales=dict(docs=4, ventas=D("29500.00")), avisos=["Una factura cuenta una vez."],
                   contraste=[dict(texto="Ventas del mes = mayor", reporte=D("29500.00"), mayor=D("29500.00"), cuadra=cuadra)],
                   filtros=["Resumen por tercero"], version="Cierre v1")


class ReportesConMarca(SimpleTestCase):

    def test_el_pdf_lleva_la_marca_y_dice_lo_mismo(self):
        datos = exportar.pdf([_reporte()], EMPRESA, EMITIDO)
        texto = exportar.texto_pdf(datos)
        for trozo in (marca.NOMBRE, "Ventas y cobros", EMPRESA.razon_social, EMPRESA.rfc, "Talleres Escobedo", "22,000.00", "29,500.00",
                      "Resumen por tercero", "Cierre v1", "08/01/2027", "Una factura cuenta una vez.", "Cuadra", "Página 1"):
            self.assertIn(trozo, texto)
        self.assertNotIn("NO CUADRA", texto, "la marca no agrega palabras que se lean como un resultado")
        self.assertEqual(datos, exportar.pdf([_reporte()], EMPRESA, EMITIDO), "el mismo reporte da el mismo PDF, byte a byte")

    def test_lo_que_no_cuadra_se_sigue_leyendo(self):
        self.assertIn("NO CUADRA", exportar.texto_pdf(exportar.pdf([_reporte(cuadra=False)], EMPRESA, EMITIDO)))

    def test_el_excel_conserva_cada_celda_y_suma_el_formato(self):
        r = _reporte()
        ws = load_workbook(io.BytesIO(exportar.excel([r], EMPRESA, EMITIDO))).worksheets[0]
        filas = [list(f) for f in ws.iter_rows(values_only=True)]
        cab = exportar.encabezado(r, EMPRESA, EMITIDO)
        self.assertEqual([f[:2] for f in filas[:len(cab)]], [list(x) for x in cab], "el encabezado sigue en las mismas celdas")
        n = len(cab)
        self.assertEqual(set(filas[n]), {None})                                   # el renglón en blanco
        self.assertEqual(filas[n + 1][:3], ["Cliente", "Documentos", "Ventas del mes (sin IVA)"])
        self.assertEqual(filas[n + 2][:3], ["Talleres Escobedo", 2, 22000])
        self.assertEqual(filas[n + 4][:3], ["Total", 4, 29500])
        self.assertIn(["Ventas del mes = mayor", 29500, 29500, "Cuadra"], filas)
        self.assertIsInstance(ws.cell(row=n + 3, column=3).value, (int, float, D))
        # El formato: títulos en azul medianoche, totales en verde capital, sin cuadrícula y con la marca al imprimir.
        self.assertEqual(ws.cell(row=n + 2, column=1).fill.fgColor.rgb[-6:], marca.sin_gato(marca.TINTA))
        self.assertEqual(ws.cell(row=n + 5, column=2).border.top.color.rgb[-6:], marca.sin_gato(marca.VERDE))
        self.assertFalse(ws.sheet_view.showGridLines)
        self.assertEqual(ws.oddHeader.left.text, marca.NOMBRE)
        self.assertEqual(ws.print_title_rows, f"${n + 2}:${n + 2}")                # se repite en cada página impresa

    def test_un_titulo_con_ampersand_no_rompe_el_encabezado_de_impresion(self):
        r = _reporte()
        r.titulo = "Compras & pagos"
        ws = load_workbook(io.BytesIO(exportar.excel([r], EMPRESA, EMITIDO))).worksheets[0]
        self.assertIn("Compras && pagos", ws.oddHeader.right.text)


class MarcoConMarca(TestCase):

    def test_el_ingreso_y_el_marco_dicen_cont_capital(self):
        r = self.client.get("/entrar/")
        self.assertContains(r, "CONT <span>CAPITAL</span>")
        self.assertContains(r, "· CONT CAPITAL</title>", html=False)
        self.assertContains(r, "despacho/cont-capital.svg")
        self.assertContains(r, marca.LEMA)
        self.assertNotContains(r, "CONTA-BALLEZA")

    def test_la_tipografia_y_el_logotipo_viven_dentro_del_sistema(self):
        css = (ESTATICO / "app.css").read_text()
        self.assertIn('url("fuentes/manrope-latin.woff2")', css)
        self.assertTrue((ESTATICO / "fuentes" / "manrope-latin.woff2").stat().st_size > 10_000)
        self.assertIn("SIL Open Font License", (ESTATICO / "fuentes" / "OFL.txt").read_text())
        self.assertTrue((ESTATICO / "cont-capital.svg").read_text().startswith("<svg"))
        base = (Path(settings.BASE_DIR) / "despacho" / "templates" / "despacho" / "base.html").read_text()
        for texto in (css, base):
            self.assertNotIn("http://", texto.replace("http://www.w3.org/2000/svg", ""))
            self.assertNotIn("https://", texto, "sin recursos externos: ni CDN ni fuentes de terceros")
