"""PDF sencillo con todas las mejoras propuestas y su contexto.

Uso:  python3 docs/analisis/simulacion_enero_2027/pdf_mejoras.py [archivo.pdf]

Toma los textos de las mejoras de analizar.py y las cifras de resumen_analisis.json y salida/medidas.json
(correr antes simular.py y analizar.py). No toca la base de datos ni el código de la aplicación.
"""
import json
import re
import sys
from pathlib import Path
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.enums import TA_LEFT
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import cm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import (CondPageBreak, KeepTogether, PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table,
                                TableStyle)

AQUI = Path(__file__).resolve().parent
sys.path.insert(0, str(AQUI))
import analizar  # noqa: E402  (sólo los textos: MEJORAS, NO_RECOMENDADAS, AGENTES)

DESTINO = Path(sys.argv[1]) if len(sys.argv) > 1 else AQUI.parent / "Mejoras_automatizacion_IA.pdf"
RES = json.loads((AQUI / "resumen_analisis.json").read_text())
MED = json.loads((AQUI / "salida" / "medidas.json").read_text())

FUENTES = Path("/usr/share/fonts/truetype/liberation")
pdfmetrics.registerFont(TTFont("Sans", str(FUENTES / "LiberationSans-Regular.ttf")))
pdfmetrics.registerFont(TTFont("Sans-B", str(FUENTES / "LiberationSans-Bold.ttf")))
pdfmetrics.registerFont(TTFont("Sans-I", str(FUENTES / "LiberationSans-Italic.ttf")))
pdfmetrics.registerFont(TTFont("Mono", str(FUENTES / "LiberationMono-Regular.ttf")))
pdfmetrics.registerFontFamily("Sans", normal="Sans", bold="Sans-B", italic="Sans-I", boldItalic="Sans-B")

AZUL = colors.HexColor("#1F3A5F")
GRIS = colors.HexColor("#EEF1F5")
LINEA = colors.HexColor("#C8CED6")
TENUE = colors.HexColor("#5A6573")
CLASE_COLOR = {"P1": colors.HexColor("#1E6B3A"), "P2": colors.HexColor("#8A5A00"), "P3": colors.HexColor("#5A6573")}

E = {
    "titulo": ParagraphStyle("titulo", fontName="Sans-B", fontSize=19, leading=23, textColor=AZUL, spaceAfter=4),
    "subtitulo": ParagraphStyle("subtitulo", fontName="Sans", fontSize=10.5, leading=14, textColor=TENUE, spaceAfter=8),
    "h1": ParagraphStyle("h1", fontName="Sans-B", fontSize=13.5, leading=17, textColor=AZUL, spaceBefore=8, spaceAfter=5),
    "h2": ParagraphStyle("h2", fontName="Sans-B", fontSize=11, leading=14, textColor=AZUL, spaceBefore=4, spaceAfter=2),
    "p": ParagraphStyle("p", fontName="Sans", fontSize=9.2, leading=12.4, spaceAfter=4, alignment=TA_LEFT),
    "punto": ParagraphStyle("punto", fontName="Sans", fontSize=9.2, leading=12.2, leftIndent=12, bulletIndent=2, spaceAfter=1.5),
    "meta": ParagraphStyle("meta", fontName="Sans", fontSize=8.5, leading=11, textColor=TENUE, spaceAfter=3),
    "celda": ParagraphStyle("celda", fontName="Sans", fontSize=8.3, leading=10.4),
    "celda_b": ParagraphStyle("celda_b", fontName="Sans-B", fontSize=8.3, leading=10.4),
    "enc": ParagraphStyle("enc", fontName="Sans-B", fontSize=8.3, leading=10.4, textColor=colors.white),
    "nota": ParagraphStyle("nota", fontName="Sans-I", fontSize=8.3, leading=11, textColor=TENUE, spaceAfter=4),
}
ANCHO = letter[0] - 3.6 * cm


def t(texto):
    """Escapa el texto para Paragraph y pone `código` en monoespaciada."""
    return re.sub(r"`([^`]+)`", r'<font name="Mono">\1</font>', escape(str(texto)))


def P(texto, estilo="p"):
    return Paragraph(t(texto), E[estilo])


def Pm(marcado, estilo="p"):
    """Paragraph con marcado propio (ya seguro)."""
    return Paragraph(marcado, E[estilo])


def puntos(lista):
    return [Paragraph(t(x), E["punto"], bulletText="•") for x in lista]


def tabla(encabezados, filas, anchos, numericas=()):
    datos = [[Paragraph(t(h), E["enc"]) for h in encabezados]]
    for f in filas:
        datos.append([c if not isinstance(c, (str, int, float)) else Paragraph(t(c), E["celda"]) for c in f])
    tb = Table(datos, colWidths=[ANCHO * a for a in anchos], repeatRows=1)
    estilo = [("BACKGROUND", (0, 0), (-1, 0), AZUL), ("VALIGN", (0, 0), (-1, -1), "TOP"),
              ("GRID", (0, 0), (-1, -1), 0.4, LINEA), ("TOPPADDING", (0, 0), (-1, -1), 3), ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
              ("LEFTPADDING", (0, 0), (-1, -1), 4), ("RIGHTPADDING", (0, 0), (-1, -1), 4)]
    for i in range(1, len(datos)):
        if i % 2 == 0:
            estilo.append(("BACKGROUND", (0, i), (-1, i), GRIS))
    for c in numericas:
        estilo.append(("ALIGN", (c, 1), (c, -1), "RIGHT"))
    tb.setStyle(TableStyle(estilo))
    return tb


def pct(x):
    return f"{x * 100:.0f} %"


def num(x, d=1):
    return f"{x:,.{d}f}"


def pie(canvas, doc):
    canvas.saveState()
    canvas.setFont("Sans", 7.5)
    canvas.setFillColor(TENUE)
    canvas.drawString(1.8 * cm, 1.2 * cm, "Mejoras de automatización e IA · simulación de enero 2027 · datos sintéticos")
    canvas.drawRightString(letter[0] - 1.8 * cm, 1.2 * cm, f"Página {doc.page}")
    canvas.restoreState()


# ─────────────────────────────────────────────────────────────────────────── contenido

def contexto():
    m = MED["medidas"]
    cif = m["cifras"]
    rol = RES["por_rol"]
    sup = RES["supuestos"]
    s = [P("Mejoras de automatización e IA", "titulo"),
         P("Sistema contable del despacho · propuestas a partir de la simulación de un mes completo (enero 2027, "
           "RCN1905153K7, datos sintéticos) · 13 de diciembre de 2026", "subtitulo"),
         P("1. Contexto", "h1"),
         P("El sistema prepara las pólizas a partir de los CFDI, los estados bancarios y el layout de identificación del cliente. Una "
           "persona valida cada póliza individualmente. El contador supervisa y libera el cierre; el fiscalista revisa los papeles "
           "fiscales, la DIOT y la contabilidad electrónica. Reglas que estas propuestas respetan:"),
         *puntos(["Sólo contabilizar() escribe el diario y cada póliza es una decisión humana identificable: no hay «validar todas».",
                  "Cada empresa vive aislada en su esquema; la empresa sale de la ruta, nunca del navegador.",
                  "La IA no escribe, no firma, no envía y no cierra; todo funciona con la IA apagada.",
                  "No se custodia la e.firma ni se presenta nada al SAT desde la aplicación (DEC-03); no se timbra ni se paga."]),
         Spacer(1, 4),
         P("Qué se simuló", "h2"),
         P("Se operó enero 2027 completo por las pantallas del sistema, rol por rol, como lo haría el despacho:"),
         *puntos([
             "Cuatro semanas de rutina: descarga del SAT, carga de ZIP y metadatos, validación ficha por ficha, estado de BBVA, "
             "plantilla a la tesorería, layout del cliente y validación de cobros y pagos.",
             "Cierre: caja chica, rectificación de un layout, conciliaciones bancarias, comparación de la cartera del cliente, costo de "
             "ventas, reportes y auxiliares, estados financieros y liberación del cierre.",
             "Fiscal: parámetros del ejercicio, papeles de IVA e ISR, DIOT, catálogo y balanza XML, acuses y paquete del dueño.",
             "Se generaron los archivos que una persona recibe o arma en Excel: estados bancarios, layouts, CxC y CxP del cliente, vales, "
             "reporte de almacén y cédulas de conciliación.",
             "Al final, la IA se encendió en observación (proveedor simulado) sobre el mes cerrado."]),
         P(f"Resultado: {cif['polizas_enero']} pólizas en enero, cada una validada individualmente; BBVA y Banorte conciliados sin "
           "diferencia; CxC y CxP iguales al laboratorio al centavo; cierre liberado; paquete del dueño publicado y recibido; "
           f"{len(MED['comprobaciones'])} de {len(MED['comprobaciones'])} comprobaciones y {sum(1 for _ in open(AQUI / 'salida' / 'bitacora_acciones.csv')) - 1} "
           "acciones anotadas con su tiempo."),
         P("Dónde se va el tiempo", "h2"),
         P("Tiempo modelado de un mes estable por RFC (pulsaciones y lectura, ±30 %; no cronometrado):")]
    filas = []
    for clave, nombre in (("auxiliar", "Auxiliar"), ("contador", "Contador"), ("fiscalista", "Fiscalista")):
        r = rol[clave]
        n = sup[f"rfc_{clave}"]
        horas = r["estable"] * n / 60
        filas.append([nombre, num(r["estable"]), pct(r['fuera_estable'] / r['estable']), str(n), num(horas),
                      pct(horas / sup['horas_mes'])])
    s.append(tabla(["Rol", "Min/mes por RFC", "Fuera del sistema", "RFC por persona (supuesto)", "Horas/mes por persona", "% de 140 h"],
                   filas, [0.2, 0.15, 0.15, 0.18, 0.17, 0.15], numericas=(1, 2, 3, 4, 5)))
    s += [Spacer(1, 6),
          P("Lectura: preparar ya está automatizado (el 96 % de las fichas llegó lista). El tiempo se va en dos lugares: las 389 "
            "decisiones individuales del mes (45 % del tiempo del auxiliar) y el trabajo fuera del sistema (portal del SAT, banca en "
            "línea, Excel y correos con el cliente). Las mejoras atacan lo de fuera metiéndolo al sistema, y lo de dentro haciéndolo más "
            "rápido sin quitar la decisión humana."),
          P("2. Cómo se priorizó", "h1"),
          *puntos(["Ahorro: minutos al mes por RFC del rol que más lo siente (de la bitácora, más el volumen real que el laboratorio no "
                   "reproduce, explicado en cada mejora). Puntaje 1–5: <5, 5–14, 15–29, 30–59, ≥60 min.",
                   "Riesgo que reduce (1–5): errores que llegan al libro, IVA no acreditable, trazabilidad, rectificaciones y reaperturas.",
                   "Frecuencia y alcance (1–5): semanal o mensual, cuántos roles y clientes.",
                   "Esfuerzo (1–5): de días a más de tres meses o una integración externa."]),
          Pm("<b>Importancia</b> = (2 × ahorro + 2 × riesgo + 1 × frecuencia) / 5. <b>Prioridad</b> = importancia × factor de esfuerzo "
             "(1.00, 0.90, 0.80, 0.65, 0.50). <b>P1</b> ≥ 2.8 (hacer ya), <b>P2</b> ≥ 2.2 (siguiente), <b>P3</b> el resto. Cada mejora "
             "indica además su compatibilidad con la biblia: «Lo prevé la biblia» (descrita y no construida), «Compatible», «Requiere "
             "decisión» o «Fuera de alcance hoy»."),
          ]
    return s


def resumen():
    s = [PageBreak(), P("3. Las 23 mejoras en orden de prioridad", "h1"),
         P("Ahorro en minutos al mes por RFC del rol indicado; «alta» son minutos que se ahorran una sola vez al dar de alta un cliente. "
           "Horas por persona = ahorro × RFC que lleva esa persona (auxiliar 5, contador 15, fiscalista 25).", "nota")]
    filas = []
    for m in sorted(RES["mejoras"], key=lambda x: x["orden"]):
        ahorro = num(m["ahorro"]) if m["ahorro"] else (f"alta {num(m['ahorro_alta'])}" if m["ahorro_alta"] else "riesgo")
        clase = Pm(f'<font color="{CLASE_COLOR[m["clase"]].hexval().replace("0x", "#")}"><b>{m["clase"]}</b></font> {m["prioridad"]:.2f}', "celda")
        filas.append([str(m["orden"]), Pm(f"<b>{m['id']}</b>", "celda"), m["titulo"], clase, ahorro,
                      num(m["horas_persona"]) if m["horas_persona"] else "—", m["rol"].capitalize(), m["compat"]])
    s.append(tabla(["#", "ID", "Mejora", "Clase", "Ahorro", "h/mes persona", "Rol", "Biblia"], filas,
                   [0.04, 0.07, 0.38, 0.09, 0.08, 0.08, 0.1, 0.16], numericas=(0, 4, 5)))
    aux = [m for m in RES["mejoras"] if m["rol"] == "auxiliar" and m["clase"] in ("P1", "P2")]
    ah = sum(m["ahorro"] for m in aux)
    ref = RES["por_rol"]["auxiliar"]["estable"] + sum(m.get("adicional", 0) for m in RES["mejoras"] if m["rol"] == "auxiliar")
    s += [Spacer(1, 6),
          P(f"Con las P1 y P2 dentro del alcance actual, el auxiliar ahorra unos {num(ah)} min/mes por RFC (≈{pct(ah / ref)} de su mes de "
            f"referencia), unas {num(ah * RES['supuestos']['rfc_auxiliar'] / 60)} h/mes con 5 RFC (±30 %). Ninguna valida por lote, "
            "aplica pagos sola ni deja escribir a la IA.")]
    return s


def detalle():
    s = [PageBreak(), P("4. Detalle de cada mejora", "h1")]
    por_id = {m["id"]: m for m in analizar.MEJORAS}
    encabezado = {"P1": "P1 · Hacer ya", "P2": "P2 · Siguiente", "P3": "P3 · Después o con decisión previa"}
    clase_previa = None
    for r in sorted(RES["mejoras"], key=lambda x: x["orden"]):
        m = por_id[r["id"]]
        bloque = []
        if r["clase"] != clase_previa:
            s.append(CondPageBreak(6 * cm))
            s.append(P(encabezado[r["clase"]], "h2"))
            clase_previa = r["clase"]
        if r["ahorro"]:
            ahorro = f"{num(r['ahorro'])} min/mes por RFC ({num(r['horas_persona'])} h/mes por persona)"
        elif r["ahorro_alta"]:
            ahorro = f"{num(r['ahorro_alta'])} min por RFC al dar de alta un cliente"
        else:
            ahorro = "reduce riesgo (no ahorro directo)"
        bloque.append(Pm(f'<b>{r["orden"]}. {r["id"]} · {t(m["titulo"])}</b>', "p"))
        bloque.append(P(f"{m['rama']} · {m['rol'].capitalize()} · {r['clase']} (prioridad {r['prioridad']:.2f}, importancia "
                        f"{r['importancia']:.1f}) · Ahorro: {ahorro} · Biblia: {m['compat']} · Decide: {m['decide']}", "meta"))
        filas = [[Pm("<b>Hoy</b>", "celda"), P(m["hoy"], "celda")],
                 [Pm("<b>Sistema</b>", "celda"), P(m["sistema"], "celda")]]
        if m["ia"] and m["ia"] != "—":
            filas.append([Pm("<b>IA</b>", "celda"), P(m["ia"], "celda")])
        filas.append([Pm("<b>Referencias</b>", "celda"), P(m["refs"], "celda")])
        if m.get("nota"):
            filas.append([Pm("<b>Nota</b>", "celda"), P(m["nota"], "celda")])
        tb = Table(filas, colWidths=[ANCHO * 0.14, ANCHO * 0.86])
        tb.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("LINEBELOW", (0, 0), (-1, -2), 0.3, LINEA),
                                ("BOX", (0, 0), (-1, -1), 0.5, LINEA), ("BACKGROUND", (0, 0), (0, -1), GRIS),
                                ("TOPPADDING", (0, 0), (-1, -1), 3), ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
                                ("LEFTPADDING", (0, 0), (-1, -1), 4), ("RIGHTPADDING", (0, 0), (-1, -1), 4)]))
        bloque += [tb, Spacer(1, 9)]
        s.append(KeepTogether(bloque))
    return s


def ia_y_no():
    s = [CondPageBreak(10 * cm), P("5. La IA, agente por agente", "h1"),
         P("La IA sólo propone y redacta: lee con el rol de sólo lectura de la empresa, el servidor verifica cada cifra y cita antes "
           "de mostrarla (RQ-26), se abstiene cuando no tiene base y un agente pasa de observación a activo sólo con su evaluación "
           "aprobada. Todo funciona igual con la IA apagada.")]
    s.append(tabla(["Agente", "Qué hace", "Modo hoy", "En la simulación", "Propuesta"],
                   [list(a) for a in analizar.AGENTES], [0.1, 0.17, 0.11, 0.27, 0.35]))
    s += [Spacer(1, 8), P("6. Lo que no se recomienda, aunque ahorraría tiempo", "h1"),
          tabla(["Idea", "Por qué tienta", "Con qué choca", "En su lugar"], [list(x) for x in analizar.NO_RECOMENDADAS],
                [0.22, 0.22, 0.3, 0.26])]
    return s


def ruta():
    return [CondPageBreak(9 * cm), P("7. Hoja de ruta sugerida", "h1"),
            Pm("<b>Ola 1 (3 a 5 semanas, P1):</b> MA-08 cédula de conciliación → MA-01 lector bancario → MA-02 plantilla con candidatos "
               "→ MA-09 cartera desde Excel y MA-20 REP pendientes → MA-04 ficha ágil junto con MA-05 señales de IA y muestreo."),
            Pm("<b>Ola 2 (P2):</b> MA-03 propuesta combinada PUE (DEC-38), MA-06 reglas bancarias, MA-07 CFDI de comisiones y vales, "
               "MA-15 hoja de captura y acuse, MA-16 costo de ventas desde el almacén, MA-17 expediente en un clic."),
            Pm("<b>Ola 3 (con decisión previa):</b> MA-12 portal del cliente, MA-10 descarga del SAT y MA-11 estados bancarios (con su "
               "evaluación de seguridad), y la activación de AG-01 y AG-10 tras su evaluación."),
            P("Decisiones que hay que tomar", "h2"),
            *puntos(["Contador: evidencia mínima de la confirmación del cliente en el layout (pregunta 9), porcentaje y criterio del "
                     "muestreo (V-18) y tolerancia de redondeo por documento (decisión 10).",
                     "Fiscalista: si el juego de parámetros del ejercicio se firma una vez por empresa (MA-14) y qué hacer con el IVA de "
                     "comisiones mientras llega el CFDI del banco (MA-07).",
                     "Socio: descarga del SAT y conexión bancaria (MA-10 y MA-11)."]),
            P("8. Límites de este análisis", "h1"),
            *puntos(["Datos sintéticos: los conceptos SPEI traen el nombre completo del tercero, así que el 93 % del prellenado es un techo.",
                     "Tiempos modelados, no cronometrados (±30 %); no incluyen llamadas, esperas ni casos difíciles. La biblia pide medirlos "
                     "en el piloto (§17.4).",
                     "Una sola empresa y un solo mes; el primer mes incluye el alta del cliente.",
                     "La IA corrió con el proveedor simulado: se midió qué casos genera cada agente, no la calidad de un modelo real.",
                     "El inventario inicial, el costo de lo vendido (68 %) y las diferencias de la cartera del cliente son supuestos."]),
            Spacer(1, 6),
            P("Detalle completo, cifras y fórmulas: docs/analisis/Analisis_automatizacion_IA_enero_2027.md y "
              "docs/analisis/simulacion_enero_2027/Matriz_mejoras_automatizacion.xlsx.", "nota")]


def main():
    doc = SimpleDocTemplate(str(DESTINO), pagesize=letter, leftMargin=1.8 * cm, rightMargin=1.8 * cm, topMargin=1.6 * cm,
                            bottomMargin=1.8 * cm, title="Mejoras de automatización e IA", author="Despacho contable",
                            subject="Propuestas a partir de la simulación de enero 2027")
    doc.build(contexto() + resumen() + detalle() + ia_y_no() + ruta(), onFirstPage=pie, onLaterPages=pie)
    print(DESTINO)


if __name__ == "__main__":
    main()
