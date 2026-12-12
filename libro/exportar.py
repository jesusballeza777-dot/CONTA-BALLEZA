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
from openpyxl.styles import Alignment, Font
from openpyxl.utils import get_column_letter
from reportlab.lib import colors
from reportlab.lib.pagesizes import landscape, letter
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import inch
from reportlab.platypus import PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from despacho import reloj

from .contabilidad import nombre_periodo
from .reportes import tabla

XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
PDF = "application/pdf"
FORMATO = {"importe": "#,##0.00", "pct": '0.0" %"', "fecha": "DD/MM/YYYY", "entero": "0"}
ANCHO = {"texto": 2.4, "importe": 1.35, "pct": 0.9, "fecha": 1.1, "entero": 0.8}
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
def _hoja(ws, r, empresa, emitido, extra):
    negrita = Font(bold=True)
    for etiqueta, valor in encabezado(r, empresa, emitido, extra):
        ws.append([etiqueta, valor])
        ws.cell(row=ws.max_row, column=1).font = negrita
    ws.append([])
    ws.append([c.titulo for c in r.columnas])
    titulos = ws.max_row
    for celda_ in ws[titulos]:
        celda_.font = negrita
        celda_.alignment = Alignment(wrap_text=True, vertical="top")

    def renglon(valores, pie=False):
        ws.append([None] * len(r.columnas))
        n = ws.max_row
        for i, c in enumerate(r.columnas, 1):
            x = ws.cell(row=n, column=i)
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
                x.font = negrita
    for f in r.filas:
        renglon(f)
    if r.totales:
        renglon(r.totales, pie=True)
    for titulo, lineas in (("Avisos", r.avisos), ("Notas", r.notas)):
        if lineas:
            ws.append([])
            ws.append([titulo])
            ws.cell(row=ws.max_row, column=1).font = negrita
            for t in lineas:
                ws.append([t])
    if r.contraste:
        ws.append([])
        ws.append(["Contraste contra el mayor", "Reporte", "Mayor", "Resultado"])
        for x in ws[ws.max_row]:
            x.font = negrita
        for c in r.contraste:
            ws.append([c["texto"], c["reporte"], c["mayor"], "Cuadra" if c["cuadra"] else "NO CUADRA"])
            for i in (2, 3):
                ws.cell(row=ws.max_row, column=i).number_format = FORMATO["importe"]
    for i, c in enumerate(r.columnas, 1):
        ws.column_dimensions[get_column_letter(i)].width = max(14, ANCHO[c.tipo] * 12) if i > 1 else 34
    ws.freeze_panes = ws.cell(row=titulos + 1, column=1)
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
    wb.properties.creator = "Sistema contable del despacho"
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


def _estilos(cuerpo=8):
    base = dict(fontName="Helvetica", fontSize=cuerpo, leading=cuerpo + 2)
    return dict(titulo=ParagraphStyle("titulo", fontName="Helvetica-Bold", fontSize=13, leading=16, spaceAfter=4),
                sub=ParagraphStyle("sub", fontName="Helvetica-Bold", fontSize=10, leading=13, spaceBefore=8, spaceAfter=3),
                texto=ParagraphStyle("texto", **base), der=ParagraphStyle("der", alignment=2, **base),
                negro=ParagraphStyle("negro", **dict(base, fontName="Helvetica-Bold")),
                negro_der=ParagraphStyle("negro_der", alignment=2, **dict(base, fontName="Helvetica-Bold")),
                parrafo=ParagraphStyle("parrafo", fontName="Helvetica", fontSize=10, leading=14, spaceAfter=6))


REJILLA = [("GRID", (0, 0), (-1, -1), 0.25, colors.HexColor("#b8b8b8")), ("VALIGN", (0, 0), (-1, -1), "TOP"),
           ("LEFTPADDING", (0, 0), (-1, -1), 3), ("RIGHTPADDING", (0, 0), (-1, -1), 3), ("TOPPADDING", (0, 0), (-1, -1), 2),
           ("BOTTOMPADDING", (0, 0), (-1, -1), 2)]


def _bloque_encabezado(datos, e, ancho):
    t = Table([[Paragraph(_t(k), e["negro"]), Paragraph(_t(v), e["texto"])] for k, v in datos], colWidths=[1.5 * inch, ancho - 1.5 * inch])
    t.setStyle(TableStyle(REJILLA + [("BACKGROUND", (0, 0), (0, -1), colors.HexColor("#eef1f4"))]))
    return t


def _flujo_reporte(r, empresa, emitido, extra, ancho):
    n = len(r.columnas)
    e = _estilos(8 if n <= 9 else 7 if n <= 13 else 6 if n <= 18 else 5)
    cuerpo, pie = tabla(r)
    num = lambda tipo: tipo in ("importe", "pct", "entero")                                    # noqa: E731
    datos = [[Paragraph(_t(c.titulo), e["negro_der" if num(c.tipo) else "negro"]) for c in r.columnas]]
    datos += [[Paragraph(_t(texto), e["der" if num(tipo) else "texto"]) for texto, tipo in celdas] for celdas, _enlace in cuerpo]
    if pie:
        datos.append([Paragraph(_t(texto), e["negro_der" if num(tipo) else "negro"]) for texto, tipo in pie])
    pesos = [ANCHO[c.tipo] for c in r.columnas]
    t = Table(datos, colWidths=[ancho * p / sum(pesos) for p in pesos], repeatRows=1)
    estilo = REJILLA + [("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#dfe5ea"))]
    if pie:
        estilo.append(("BACKGROUND", (0, -1), (-1, -1), colors.HexColor("#eef1f4")))
    t.setStyle(TableStyle(estilo))
    e0 = _estilos()
    partes = [Paragraph(_t(r.titulo), e0["titulo"]), _bloque_encabezado(encabezado(r, empresa, emitido, extra), e0, ancho), Spacer(1, 8), t]
    if not r.filas:
        partes.append(Paragraph("Sin renglones en el periodo.", e0["texto"]))
    for titulo, lineas in (("Avisos", r.avisos), ("Notas", r.notas)):
        if lineas:
            partes.append(Paragraph(titulo, e0["sub"]))
            partes += [Paragraph("• " + _t(x), e0["texto"]) for x in lineas]
    if r.contraste:
        partes.append(Paragraph("Contraste contra el mayor", e0["sub"]))
        c = Table([[Paragraph(_t(x["texto"]), e0["texto"]), Paragraph(f"{x['reporte']:,.2f}", e0["der"]), Paragraph(f"{x['mayor']:,.2f}", e0["der"]),
                    Paragraph("Cuadra" if x["cuadra"] else "NO CUADRA", e0["negro"])] for x in r.contraste],
                  colWidths=[ancho - 3.6 * inch, 1.3 * inch, 1.3 * inch, 1.0 * inch])
        c.setStyle(TableStyle(REJILLA))
        partes.append(c)
    return partes


def _documento(partes, titulo):
    salida = io.BytesIO()
    doc = SimpleDocTemplate(salida, pagesize=landscape(letter), leftMargin=0.5 * inch, rightMargin=0.5 * inch, topMargin=0.5 * inch,
                            bottomMargin=0.55 * inch, title=titulo, author="Sistema contable del despacho", invariant=1)

    def pie(canvas, d):
        canvas.saveState()
        canvas.setFont("Helvetica", 7)
        canvas.drawString(0.5 * inch, 0.32 * inch, _t(titulo)[:150])
        canvas.drawRightString(landscape(letter)[0] - 0.5 * inch, 0.32 * inch, f"Página {d.page}")
        canvas.restoreState()
    doc.build(partes, onFirstPage=pie, onLaterPages=pie)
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
    partes = [Paragraph("Estados financieros y nota ejecutiva", e["titulo"]), _bloque_encabezado(datos, e, ancho),
              Paragraph("Nota ejecutiva", e["sub"])]
    partes += [Paragraph(_t(p), e["parrafo"]) for p in (paquete.nota_ejecutiva or "(sin nota ejecutiva)").split("\n") if p.strip()]

    def cuadro(titulo, encabezados, filas, negritas=()):
        partes.append(Paragraph(_t(titulo), e["sub"]))
        datos_ = [[Paragraph(_t(h), e["negro" if i == 0 else "negro_der"]) for i, h in enumerate(encabezados)]]
        for n, f in enumerate(filas):
            fuerte = n in negritas
            datos_.append([Paragraph(_t(x), e[("negro" if fuerte else "texto") if i == 0 else ("negro_der" if fuerte else "der")])
                           for i, x in enumerate(f)])
        resto = (ancho - 4.6 * inch) / max(1, len(encabezados) - 1)
        t = Table(datos_, colWidths=[4.6 * inch] + [resto] * (len(encabezados) - 1), repeatRows=1)
        t.setStyle(TableStyle(REJILLA + [("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#dfe5ea"))]))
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
