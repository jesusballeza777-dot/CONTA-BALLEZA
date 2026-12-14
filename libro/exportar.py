"""F11 · Exportación a Excel y PDF (biblia §10.4 · M12 · M15).

«Toda exportación a Excel o PDF lleva RFC, razón social, periodo, filtros, versión y fecha de emisión.» Aquí no se
calcula nada: se escribe el `Reporte` que ya se ve en pantalla (o la copia congelada del paquete), con las mismas cifras.
En Excel los importes van como número exacto (el `Decimal` del libro, sin pasar por coma flotante); en PDF, con el mismo
texto de la pantalla. Los estados financieros del paquete salen de la emisión congelada, nunca de un cálculo nuevo.
"""
import io
from decimal import Decimal
from xml.sax.saxutils import escape

from django.utils import timezone
from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from reportlab.lib import colors
from reportlab.lib.pagesizes import landscape, letter
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import inch
from reportlab.platypus import PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
from reportlab.platypus.flowables import HRFlowable

from despacho import marca, reloj

from .contabilidad import nombre_periodo
from .reportes import tabla

XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
PDF = "application/pdf"
FORMATO = {"importe": "#,##0.00", "pct": '0.0" %"', "fecha": "DD/MM/YYYY", "entero": "0"}
ANCHO = {"texto": 2.4, "importe": 1.35, "pct": 0.9, "fecha": 1.1, "entero": 1.1}
SIN_GLIFO = {"Σ": "Suma de", "−": "-", "≠": "distinto de", "≤": "<=", "≥": ">=", "→": "a", "×": "x", "÷": "/"}


def encabezado(r, empresa, emitido=None, extra=()):
    """Los datos que identifican la exportación: [(etiqueta, valor)]."""
    emitido = emitido or reloj.hoy()
    return [("Razón social", empresa.razon_social), ("RFC", empresa.rfc), ("Reporte", r.titulo),
            ("Periodo", f"{nombre_periodo(r.periodo).capitalize()} · corte al {r.corte:%d/%m/%Y}"), ("IVA", r.iva),
            ("Filtros", "; ".join(r.filtros) or "Sin filtros"), ("Versión", r.version or "—"),
            ("Fecha de emisión", f"{emitido:%d/%m/%Y}"), *extra]


def nombre_archivo(r, empresa, extension):
    return f"{empresa.rfc}_{r.periodo}_{r.clave}.{extension}"


# ══════════════════════════════════════════════════════════════════════════════ Excel
# CONT CAPITAL · el formato del libro. Sólo presentación: las celdas, sus valores y su orden son los de siempre.
_X = marca.sin_gato
_RELLENO = {k: PatternFill("solid", fgColor=_X(v)) for k, v in
            (("tinta", marca.TINTA), ("fondo", marca.FONDO), ("cebra", marca.CEBRA), ("verde", marca.VERDE_SUAVE))}
_FINA = Side(style="thin", color=_X(marca.LINEA))
_TOTAL = Side(style="medium", color=_X(marca.VERDE))


def _cabeza(celdas):
    """Renglón de títulos: azul medianoche con letra blanca."""
    for x in celdas:
        x.font = Font(bold=True, color="FFFFFF")
        x.fill = _RELLENO["tinta"]
        x.alignment = Alignment(wrap_text=True, vertical="center")


def _hoja(ws, r, empresa, emitido, extra):
    for etiqueta, valor in encabezado(r, empresa, emitido, extra):
        ws.append([etiqueta, valor])
        ws.cell(row=ws.max_row, column=1).font = Font(bold=True, color=_X(marca.TENUE))
        ws.cell(row=ws.max_row, column=1).fill = _RELLENO["fondo"]
        ws.cell(row=ws.max_row, column=1).border = Border(bottom=_FINA)
        ws.cell(row=ws.max_row, column=2).border = Border(bottom=_FINA)
    ws.cell(row=3, column=2).font = Font(bold=True, color=_X(marca.TINTA), size=12)          # el nombre del reporte
    ws.append([])
    ws.append([c.titulo for c in r.columnas])
    titulos = ws.max_row
    _cabeza(ws[titulos])
    for i, c in enumerate(r.columnas, 1):                     # el título de una cifra va a la derecha, como la cifra
        if c.tipo in ("importe", "pct", "entero"):
            ws.cell(row=titulos, column=i).alignment = Alignment(wrap_text=True, vertical="center", horizontal="right")
    # Alto del renglón de títulos según el título más largo para su ancho (hasta cuatro líneas): ninguno se corta.
    lineas = max([-(-len(c.titulo) // max(8, int(max(14, ANCHO[c.tipo] * 12)) - 3)) for c in r.columnas[1:]] + [1])
    ws.row_dimensions[titulos].height = max(30, 15 * min(lineas, 4) + 4)

    def renglon(valores, pie=False):
        ws.append([None] * len(r.columnas))
        n = ws.max_row
        for i, c in enumerate(r.columnas, 1):
            x = ws.cell(row=n, column=i)
            x.border = Border(top=_TOTAL, bottom=_FINA) if pie else Border(bottom=_FINA)
            if pie:
                x.fill = _RELLENO["verde"]
            elif (n - titulos) % 2 == 0:
                x.fill = _RELLENO["cebra"]
            if c.clave not in valores:
                x.value = "Total" if pie and i == 1 else None
            else:
                v = valores[c.clave]
                if v is None:
                    x.value = "n/a" if c.tipo in ("pct", "importe") else None
                    x.alignment = Alignment(horizontal="right")
                else:
                    x.value = v                              # Decimal, int, date o texto: tal cual, sin coma flotante
                    if c.tipo in FORMATO:
                        x.number_format = FORMATO[c.tipo]
            if pie:
                x.font = Font(bold=True, color=_X(marca.TINTA))
    for f in r.filas:
        renglon(f)
    if r.totales:
        renglon(r.totales, pie=True)
    for titulo, lineas in (("Avisos", r.avisos), ("Notas", r.notas)):
        if lineas:
            ws.append([])
            ws.append([titulo])
            ws.cell(row=ws.max_row, column=1).font = Font(bold=True, color=_X(marca.VERDE))
            for t in lineas:
                ws.append([t])
    if r.contraste:
        ws.append([])
        ws.append(["Contraste contra el mayor", "Reporte", "Mayor", "Resultado"])
        _cabeza(ws[ws.max_row])
        for c in r.contraste:
            ws.append([c["texto"], c["reporte"], c["mayor"], "Cuadra" if c["cuadra"] else "NO CUADRA"])
            ws.cell(row=ws.max_row, column=1).alignment = Alignment(wrap_text=True, vertical="top")
            for i in (2, 3):
                ws.cell(row=ws.max_row, column=i).number_format = FORMATO["importe"]
            for i in range(1, 5):
                ws.cell(row=ws.max_row, column=i).border = Border(bottom=_FINA)
            ws.cell(row=ws.max_row, column=4).font = Font(bold=True, color=_X(marca.VERDE if c["cuadra"] else marca.ROJO))
    for i, c in enumerate(r.columnas, 1):
        ws.column_dimensions[get_column_letter(i)].width = max(14, ANCHO[c.tipo] * 12) if i > 1 else 34
    ws.freeze_panes = ws.cell(row=titulos + 1, column=1)
    ws.sheet_view.showGridLines = False
    ws.sheet_properties.tabColor = _X(marca.VERDE)
    # Impresión: horizontal, a lo ancho de la hoja, con los títulos en cada página y la marca en el encabezado.
    ws.page_setup.orientation = "landscape"
    ws.page_setup.fitToWidth, ws.page_setup.fitToHeight = 1, 0
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.print_title_rows = f"{titulos}:{titulos}"
    ws.oddHeader.left.text = marca.NOMBRE
    ws.oddHeader.right.text = f"{empresa.rfc} · {r.titulo}".replace("&", "&&")
    ws.oddFooter.left.text = marca.DESCRIPCION
    ws.oddFooter.right.text = "Página &P de &N"
    # R5 · Estos libros no llevan fórmulas: un texto que empieza con «=» (un concepto, un nombre, un filtro) es texto.
    for fila in ws.iter_rows():
        for x in fila:
            if x.data_type == "f":
                x.data_type = "s"


def excel(reportes, empresa, emitido=None, extra=()):
    """Un libro de Excel con una hoja por reporte. Devuelve los bytes."""
    wb = Workbook()
    wb.remove(wb.active)
    usados = set()
    for r in reportes:
        titulo = "".join(ch for ch in r.titulo if ch not in '[]:*?/\\')[:31] or "Reporte"
        while titulo in usados:
            titulo = titulo[:28] + f" {len(usados)}"
        usados.add(titulo)
        _hoja(wb.create_sheet(titulo), r, empresa, emitido, extra)
    wb.properties.creator = f"{marca.NOMBRE} · {marca.DESCRIPCION}"
    salida = io.BytesIO()
    wb.save(salida)
    return salida.getvalue()


# ══════════════════════════════════════════════════════════════════════════════ PDF
def _t(texto):
    """Texto para el PDF: los signos que la tipografía estándar no trae se escriben con palabras, y se escapa el marcado."""
    texto = str(texto if texto is not None else "")
    for a, b in SIN_GLIFO.items():
        texto = texto.replace(a, b)
    return escape(texto.encode("cp1252", "replace").decode("cp1252"))


# CONT CAPITAL · los colores del reporte (los de la pantalla). Sólo presentación: el texto y las cifras son los de siempre.
C = {k: colors.HexColor(getattr(marca, k.upper())) for k in ("tinta", "texto", "tenue", "verde", "verde_suave", "oro", "rojo",
                                                              "linea", "fondo", "cebra")}


def _estilos(cuerpo=8):
    base = dict(fontName="Helvetica", fontSize=cuerpo, leading=cuerpo + 2, textColor=C["texto"])
    negra = dict(base, fontName="Helvetica-Bold")
    blanca = dict(negra, textColor=colors.white)
    return dict(titulo=ParagraphStyle("titulo", fontName="Helvetica-Bold", fontSize=17, leading=21, spaceAfter=3, textColor=C["tinta"]),
                sub=ParagraphStyle("sub", fontName="Helvetica-Bold", fontSize=10.5, leading=13, spaceBefore=12, spaceAfter=4, keepWithNext=1,
                                    textColor=C["tinta"]),
                texto=ParagraphStyle("texto", **base), der=ParagraphStyle("der", alignment=2, **base),
                negro=ParagraphStyle("negro", **negra), negro_der=ParagraphStyle("negro_der", alignment=2, **negra),
                cab=ParagraphStyle("cab", **blanca), cab_der=ParagraphStyle("cab_der", alignment=2, **blanca),
                etiqueta=ParagraphStyle("etiqueta", **dict(negra, textColor=C["tenue"])),
                bien=ParagraphStyle("bien", **dict(negra, textColor=C["verde"])),
                mal=ParagraphStyle("mal", **dict(negra, textColor=C["rojo"])),
                aviso=ParagraphStyle("aviso", **dict(base, leftIndent=8, spaceAfter=2)),
                kpi_et=ParagraphStyle("kpi_et", fontName="Helvetica", fontSize=7.5, leading=9.5, textColor=C["tenue"]),
                kpi=ParagraphStyle("kpi", fontName="Helvetica-Bold", fontSize=15, leading=19, textColor=C["tinta"]),
                parrafo=ParagraphStyle("parrafo", fontName="Helvetica", fontSize=10, leading=14, spaceAfter=6, textColor=C["texto"]))


REJILLA = [("VALIGN", (0, 0), (-1, -1), "TOP"), ("LINEBELOW", (0, 0), (-1, -1), 0.3, C["linea"]), ("BOX", (0, 0), (-1, -1), 0.4, C["linea"]),
           ("LEFTPADDING", (0, 0), (-1, -1), 4), ("RIGHTPADDING", (0, 0), (-1, -1), 4), ("TOPPADDING", (0, 0), (-1, -1), 3),
           ("BOTTOMPADDING", (0, 0), (-1, -1), 3)]


def _regla():
    """La firma bajo el título: una línea corta en oro."""
    return HRFlowable(width=1.1 * inch, thickness=2.2, color=C["oro"], spaceBefore=1, spaceAfter=9, hAlign="LEFT")


def _tabla_datos(datos, anchos, pie=False):
    """Encabezado azul medianoche, renglones en cebra y el total con su línea verde."""
    t = Table(datos, colWidths=anchos, repeatRows=1)
    estilo = REJILLA + [("BACKGROUND", (0, 0), (-1, 0), C["tinta"]), ("VALIGN", (0, 0), (-1, 0), "MIDDLE"),
                        ("TOPPADDING", (0, 0), (-1, 0), 5), ("BOTTOMPADDING", (0, 0), (-1, 0), 5)]
    ultimo = len(datos) - (2 if pie else 1)
    if ultimo >= 1:
        estilo.append(("ROWBACKGROUNDS", (0, 1), (-1, ultimo), [colors.white, C["cebra"]]))
    if pie:
        estilo += [("BACKGROUND", (0, -1), (-1, -1), C["verde_suave"]), ("LINEABOVE", (0, -1), (-1, -1), 1.1, C["verde"])]
    t.setStyle(TableStyle(estilo))
    return t


def _bloque_encabezado(datos, e, ancho):
    t = Table([[Paragraph(_t(k), e["etiqueta"]), Paragraph(_t(v), e["texto"])] for k, v in datos], colWidths=[1.5 * inch, ancho - 1.5 * inch])
    t.setStyle(TableStyle(REJILLA + [("BACKGROUND", (0, 0), (0, -1), C["fondo"])]))
    return t


def _tarjetas(cifras, e, ancho):
    """Las cifras que encabezan el documento, en tarjetas con la línea de oro. Se leen del contenido congelado, no se calculan."""
    hueco = 0.16 * inch
    w = (ancho - hueco * (len(cifras) - 1)) / len(cifras)
    fila, anchos = [], []
    # Todas las tarjetas del mismo alto: la etiqueta más larga fija el de las demás.
    alto = max(Paragraph(_t(et), e["kpi_et"]).wrap(w - 18, 10 * inch)[1] for et, _v in cifras) + 7 + 3
    for i, (etiqueta, valor) in enumerate(cifras):
        if i:
            fila.append("")
            anchos.append(hueco)
        t = Table([[Paragraph(_t(etiqueta), e["kpi_et"])], [Paragraph(_t(valor), e["kpi"])]], colWidths=[w], rowHeights=[alto, None])
        t.setStyle(TableStyle([("VALIGN", (0, 0), (-1, 0), "TOP"), ("BACKGROUND", (0, 0), (-1, -1), C["cebra"]), ("LINEABOVE", (0, 0), (-1, 0), 2.2, C["oro"]),
                               ("BOX", (0, 0), (-1, -1), 0.4, C["linea"]), ("LEFTPADDING", (0, 0), (-1, -1), 9),
                               ("RIGHTPADDING", (0, 0), (-1, -1), 9), ("TOPPADDING", (0, 0), (-1, 0), 7), ("BOTTOMPADDING", (0, -1), (-1, -1), 8)]))
        fila.append(t)
        anchos.append(w)
    exterior = Table([fila], colWidths=anchos)
    exterior.setStyle(TableStyle([(p, (0, 0), (-1, -1), 0) for p in ("LEFTPADDING", "RIGHTPADDING", "TOPPADDING", "BOTTOMPADDING")]
                                 + [("VALIGN", (0, 0), (-1, -1), "TOP")]))
    return exterior


def _flujo_reporte(r, empresa, emitido, extra, ancho):
    n = len(r.columnas)
    e = _estilos(8 if n <= 9 else 7 if n <= 13 else 6 if n <= 18 else 5)
    cuerpo, pie = tabla(r)
    num = lambda tipo: tipo in ("importe", "pct", "entero")                                    # noqa: E731
    datos = [[Paragraph(_t(c.titulo), e["cab_der" if num(c.tipo) else "cab"]) for c in r.columnas]]
    datos += [[Paragraph(_t(texto), e["der" if num(tipo) else "texto"]) for texto, tipo in celdas] for celdas, _enlace in cuerpo]
    if pie:
        datos.append([Paragraph(_t(texto), e["negro_der" if num(tipo) else "negro"]) for texto, tipo in pie])
    pesos = [ANCHO[c.tipo] for c in r.columnas]
    t = _tabla_datos(datos, [ancho * p / sum(pesos) for p in pesos], pie=bool(pie))
    e0 = _estilos()
    partes = [Paragraph(_t(r.titulo), e0["titulo"]), _regla(), _bloque_encabezado(encabezado(r, empresa, emitido, extra), e0, ancho),
              Spacer(1, 10), t]
    if not r.filas:
        partes.append(Paragraph("Sin renglones en el periodo.", e0["texto"]))
    for titulo, lineas in (("Avisos", r.avisos), ("Notas", r.notas)):
        if lineas:
            partes.append(Paragraph(titulo, e0["sub"]))
            partes += [Paragraph("• " + _t(x), e0["aviso"]) for x in lineas]
    if r.contraste:
        partes.append(Paragraph("Contraste contra el mayor", e0["sub"]))
        c = Table([[Paragraph(_t(x["texto"]), e0["texto"]), Paragraph(f"{x['reporte']:,.2f}", e0["der"]), Paragraph(f"{x['mayor']:,.2f}", e0["der"]),
                    Paragraph("Cuadra" if x["cuadra"] else "NO CUADRA", e0["bien" if x["cuadra"] else "mal"])] for x in r.contraste],
                  colWidths=[ancho - 3.6 * inch, 1.3 * inch, 1.3 * inch, 1.0 * inch])
        c.setStyle(TableStyle(REJILLA))
        partes.append(c)
    return partes


def _logo(canvas, x, y, s):
    """El logotipo de CONT CAPITAL: una «C» con tres barras que suben, sobre oro. (x, y) es la esquina inferior izquierda."""
    canvas.saveState()
    canvas.setFillColor(C["oro"])
    canvas.roundRect(x, y, s, s, s * 0.25, stroke=0, fill=1)
    canvas.setStrokeColor(C["tinta"])
    canvas.setLineWidth(s * 0.09)
    canvas.setLineCap(1)
    r = s * 0.28
    canvas.arc(x + s / 2 - r, y + s / 2 - r, x + s / 2 + r, y + s / 2 + r, startAng=40, extent=280)
    canvas.setFillColor(C["tinta"])
    for i, alto in enumerate((0.11, 0.18, 0.25)):
        canvas.rect(x + s * (0.40 + i * 0.097), y + s * 0.36, s * 0.067, s * alto, stroke=0, fill=1)
    canvas.restoreState()


def _documento(partes, titulo):
    salida = io.BytesIO()
    ancho_p, alto_p = landscape(letter)
    doc = SimpleDocTemplate(salida, pagesize=landscape(letter), leftMargin=0.5 * inch, rightMargin=0.5 * inch, topMargin=0.66 * inch,
                            bottomMargin=0.62 * inch, title=titulo, author=f"{marca.NOMBRE} · {marca.DESCRIPCION}", invariant=1)

    def pagina(canvas, d):
        canvas.saveState()
        # Banda superior en azul medianoche con la marca y, debajo, la línea capital (verde → oro).
        banda = 0.36 * inch
        canvas.setFillColor(C["tinta"])
        canvas.rect(0, alto_p - banda, ancho_p, banda, stroke=0, fill=1)
        canvas.setFillColor(C["verde"])
        canvas.rect(0, alto_p - banda - 0.035 * inch, ancho_p * 0.62, 0.035 * inch, stroke=0, fill=1)
        canvas.setFillColor(C["oro"])
        canvas.rect(ancho_p * 0.62, alto_p - banda - 0.035 * inch, ancho_p * 0.38, 0.035 * inch, stroke=0, fill=1)
        _logo(canvas, 0.5 * inch, alto_p - banda + 0.06 * inch, 0.24 * inch)
        nombre, apellido = marca.NOMBRE.split(" ", 1)
        texto = canvas.beginText(0.5 * inch + 0.33 * inch, alto_p - banda + 0.135 * inch)
        texto.setFont("Helvetica-Bold", 10)
        texto.setCharSpace(1.2)
        texto.setFillColor(colors.white)
        texto.textOut(nombre + " ")
        texto.setFont("Helvetica", 10)
        texto.setFillColor(C["oro"])
        texto.textOut(apellido)
        canvas.drawText(texto)
        canvas.setFillColor(colors.HexColor("#B9C7D3"))
        canvas.setFont("Helvetica", 7.5)
        canvas.drawRightString(ancho_p - 0.5 * inch, alto_p - banda + 0.14 * inch, _t(marca.DESCRIPCION))
        # Pie: una línea fina, el documento y la página.
        canvas.setStrokeColor(C["linea"])
        canvas.setLineWidth(0.6)
        canvas.line(0.5 * inch, 0.47 * inch, ancho_p - 0.5 * inch, 0.47 * inch)
        canvas.setFillColor(C["tenue"])
        canvas.setFont("Helvetica", 7)
        canvas.drawString(0.5 * inch, 0.32 * inch, _t(titulo)[:150])
        canvas.drawRightString(ancho_p - 0.5 * inch, 0.32 * inch, f"Página {d.page}")
        canvas.restoreState()
    doc.build(partes, onFirstPage=pagina, onLaterPages=pagina)
    return salida.getvalue()


def pdf(reportes, empresa, emitido=None, extra=()):
    """Un PDF con un reporte por sección (cada uno empieza en su página). Devuelve los bytes."""
    ancho = landscape(letter)[0] - inch
    partes = []
    for i, r in enumerate(reportes):
        if i:
            partes.append(PageBreak())
        partes += _flujo_reporte(r, empresa, emitido, extra, ancho)
    return _documento(partes, f"{empresa.rfc} · {' · '.join(r.titulo for r in reportes)} · {reportes[0].periodo}")


def _m(v):
    return f"{Decimal(v):,.2f}"


def pdf_estados(paquete, empresa):
    """«Estados financieros y nota ejecutiva — PDF» (B-28): la emisión congelada del paquete, tal cual, con la nota que el
    contador aprobó. No recalcula: lee `paquete.emision.contenido`."""
    e, c = _estilos(9), paquete.emision.contenido
    ancho = landscape(letter)[0] - inch
    # I6 · La fecha de emisión es la de Monterrey: aprobado a las 19:00 del 31, en UTC ya sería el día 1.
    aprobado = timezone.localtime(paquete.aprobado_en).date() if paquete.aprobado_en else reloj.hoy()
    datos = [("Razón social", empresa.razon_social), ("RFC", empresa.rfc), ("Documento", "Estados financieros y nota ejecutiva"),
             ("Periodo", f"{nombre_periodo(paquete.periodo).capitalize()} · del {c['desde'][8:]}/{c['desde'][5:7]}/{c['desde'][:4]} "
                         f"al {c['hasta'][8:]}/{c['hasta'][5:7]}/{c['hasta'][:4]}"),
             ("Filtros", "Sin filtros"), ("Versión", f"Paquete v{paquete.version} · estados v{paquete.emision.version} · cierre v{paquete.cierre.version}"),
             ("Fecha de emisión", f"{aprobado:%d/%m/%Y}"), ("Aprobó", paquete.aprobado_por or "— (borrador sin aprobar)"),
             ("Huella de los estados", paquete.emision.hash), ("Huella del paquete", paquete.hash)]
    res, sit, flu = c["resultados"], c["situacion"], c["flujo"]
    total = next((r for r in reversed(res["renglones"]) if r["tipo"] == "total"), None)
    cifras = ([(f"{total['nombre']} · mes", _m(total["mes"])), (f"{total['nombre']} · acumulado", _m(total["acumulado"]))] if total else [])
    if sit["secciones"]:
        cifras.append((f"Total {sit['secciones'][0]['nombre'].lower()}", _m(sit["secciones"][0]["total"])))
    cifras.append(("Efectivo al final", _m(flu["final"])))
    partes = [Paragraph("Estados financieros y nota ejecutiva", e["titulo"]), _regla(), _bloque_encabezado(datos, e, ancho),
              Spacer(1, 10), _tarjetas(cifras, e, ancho), Paragraph("Nota ejecutiva", e["sub"])]
    partes += [Paragraph(_t(p), e["parrafo"]) for p in (paquete.nota_ejecutiva or "(sin nota ejecutiva)").split("\n") if p.strip()]

    def cuadro(titulo, encabezados, filas, negritas=()):
        partes.append(Paragraph(_t(titulo), e["sub"]))
        datos_ = [[Paragraph(_t(h), e["cab" if i == 0 else "cab_der"]) for i, h in enumerate(encabezados)]]
        for n, f in enumerate(filas):
            fuerte = n in negritas
            datos_.append([Paragraph(_t(x), e[("negro" if fuerte else "texto") if i == 0 else ("negro_der" if fuerte else "der")])
                           for i, x in enumerate(f)])
        resto = (ancho - 4.6 * inch) / max(1, len(encabezados) - 1)
        t = _tabla_datos(datos_, [4.6 * inch] + [resto] * (len(encabezados) - 1))
        estilo = [("BACKGROUND", (0, n + 1), (-1, n + 1), C["fondo"]) for n in negritas]
        if estilo:
            t.setStyle(TableStyle(estilo))
        partes.append(t)

    res = c["resultados"]
    comp = res.get("comparativo_con_datos")
    filas = [[r["nombre"], _m(r["mes"]), _m(r["acumulado"])] + ([_m(r["comparativo"])] if comp else []) for r in res["renglones"]]
    cuadro("Estado de resultados (sin IVA)", ["Concepto", "Mes", "Acumulado"] + (["Mismo mes del ejercicio anterior"] if comp else []), filas,
           negritas={n for n, r in enumerate(res["renglones"]) if r["tipo"] != "rubro"})
    filas, fuertes = [], set()
    for s in c["situacion"]["secciones"]:
        filas += [[r["nombre"], _m(r["importe"])] for r in s["renglones"]]
        fuertes.add(len(filas))
        filas.append([f"Total {s['nombre'].lower()}", _m(s["total"])])
    fuertes.add(len(filas))
    filas.append(["Pasivo más capital", _m(c["situacion"]["pasivo_y_capital"])])
    cuadro(f"Situación financiera al {c['situacion']['fecha'][8:]}/{c['situacion']['fecha'][5:7]}/{c['situacion']['fecha'][:4]}",
           ["Rubro", "Importe"], filas, negritas=fuertes)
    f = c["flujo"]
    filas, fuertes = [], set()
    for g in f["directo"]:
        filas += [[x["concepto"], _m(x["importe"])] for x in g["renglones"]]
        fuertes.add(len(filas))
        filas.append([f"Flujo de {g['nombre'].lower()}", _m(g["total"])])
    filas += [["Efecto cambiario en el efectivo", _m(f["efecto_cambiario"])], ["Efectivo al inicio", _m(f["inicial"])]]
    fuertes.update({len(filas), len(filas) + 1})
    filas += [["Variación del efectivo", _m(f["variacion"])], ["Efectivo al final", _m(f["final"])]]
    cuadro("Flujo de efectivo · método directo (con IVA)", ["Concepto", "Importe"], filas, negritas=fuertes)
    cuadro("Flujo de efectivo · método indirecto", ["Concepto", "Importe"], [[x["nombre"], _m(x["importe"])] for x in f["indirecto"]],
           negritas={n for n, x in enumerate(f["indirecto"]) if x["tipo"] == "total"})
    cap = c["capital"]
    cuadro("Cambios en el capital contable", ["Concepto"] + [x["nombre"] for x in cap["columnas"]] + ["Total"],
           [[r["nombre"]] + [_m(v) for v in r["valores"]] + [_m(r["total"])] for r in cap["renglones"]],
           negritas={len(cap["renglones"]) - 1})
    if c.get("notas"):
        partes.append(Paragraph("Notas a los estados financieros", e["sub"]))
        partes += [Paragraph(f"<b>{_t(n['titulo'])}.</b> {_t(n['texto'])}", e["texto"]) for n in c["notas"]]
    return _documento(partes, f"{empresa.rfc} · Estados financieros y nota ejecutiva · {paquete.periodo} · paquete v{paquete.version}")


def texto_pdf(contenido: bytes):
    """El texto de un PDF (para comprobar que lo exportado dice lo mismo que la pantalla)."""
    from pypdf import PdfReader
    return "\n".join(p.extract_text() for p in PdfReader(io.BytesIO(contenido)).pages)


__all__ = ["excel", "pdf", "pdf_estados", "encabezado", "nombre_archivo", "texto_pdf", "XLSX", "PDF"]
