"""Análisis de la simulación de enero 2027: tiempos por rol y la matriz de mejoras (automatización e IA) con su prioridad.

Uso:  python3 docs/analisis/simulacion_enero_2027/analizar.py [carpeta_salida]

Lee `bitacora_acciones.csv` y `medidas.json` que dejó `simular.py` y escribe `Matriz_mejoras_automatizacion.xlsx`
y `resumen_analisis.json` en la misma carpeta. En el Excel, las entradas (supuestos, minutos base, calificaciones) van en
azul y todo lo demás es fórmula: si se cambia un supuesto, la matriz se recalcula sola. El resumen JSON repite en Python el
mismo cálculo para el informe; se comprueba contra el Excel ya recalculado.

No toca la aplicación ni la base de datos: sólo lee los archivos de la simulación.
"""
import csv
import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

import openpyxl
from openpyxl.comments import Comment
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation

AQUI = Path(__file__).resolve().parent
SALIDA = Path(sys.argv[1]) if len(sys.argv) > 1 else AQUI / "salida"
LAB = AQUI.parents[2] / "docs" / "anexos" / "casos" / "GEN-VOL"
ARIAL = "Arial"
AZUL_TXT, VERDE_TXT = "0000FF", "008000"
ENC = PatternFill("solid", fgColor="1F3A5F")
GRIS = PatternFill("solid", fgColor="EEF1F5")
AMARILLO = PatternFill("solid", fgColor="FFF2CC")
FINO = Side(style="thin", color="C8CED6")

# ═══════════════════════════════════════════════════════════════════════════ Supuestos (entradas editables)
SUPUESTOS = [
    # clave, concepto, valor, formato, nota
    ("rfc_auxiliar", "RFC que atiende un auxiliar", 5, "0", "SUP-05 de la biblia: de 4 a 6 RFC por auxiliar (meta por medir). Se toma el punto medio."),
    ("rfc_contador", "RFC que supervisa un contador", 15, "0", "Supuesto de la simulación: un contador con tres auxiliares de 5 RFC. Ajustar al despacho."),
    ("rfc_fiscalista", "RFC que atiende un fiscalista", 25, "0", "Supuesto de la simulación (la biblia deja abierto quién es el fiscalista: decisión 12)."),
    ("rfc_socio", "RFC del despacho (socio)", 30, "0", "Supuesto de la simulación."),
    ("horas_mes", "Horas productivas al mes por persona", 140, "0", "Supuesto: 20 días × 7 h efectivas."),
    ("sensibilidad", "Sensibilidad del modelo de tiempos (±)", 0.30, "0%", "Los segundos por acción salen de un modelo de pulsaciones y lectura, no de un cronómetro: se reportan con ±30 %."),
    ("peso_ahorro", "Peso del ahorro de tiempo en la importancia", 2, "0", "Criterio de importancia: ahorro y riesgo pesan el doble que la frecuencia."),
    ("peso_riesgo", "Peso de la reducción de riesgo (errores, multas, trazabilidad)", 2, "0", ""),
    ("peso_frecuencia", "Peso de la frecuencia / cuántos roles toca", 1, "0", ""),
    ("umbral_a2", "Ahorro ≥ (min/mes/RFC) para puntaje 2", 5, "0", "Escala del puntaje de ahorro: <5 → 1; 5–14 → 2; 15–29 → 3; 30–59 → 4; ≥60 → 5. Con 5 RFC por auxiliar, 15 min/RFC ya son más de una hora al mes por persona."),
    ("umbral_a3", "Ahorro ≥ (min/mes/RFC) para puntaje 3", 15, "0", ""),
    ("umbral_a4", "Ahorro ≥ (min/mes/RFC) para puntaje 4", 30, "0", ""),
    ("umbral_a5", "Ahorro ≥ (min/mes/RFC) para puntaje 5", 60, "0", ""),
    ("factor_e1", "Factor de esfuerzo 1 (días)", 1.00, "0.00", "La prioridad castiga el esfuerzo: importancia × factor."),
    ("factor_e2", "Factor de esfuerzo 2 (1–2 semanas)", 0.90, "0.00", ""),
    ("factor_e3", "Factor de esfuerzo 3 (3–6 semanas)", 0.80, "0.00", ""),
    ("factor_e4", "Factor de esfuerzo 4 (2–3 meses)", 0.65, "0.00", ""),
    ("factor_e5", "Factor de esfuerzo 5 (más de 3 meses o integración externa)", 0.50, "0.00", ""),
    ("corte_p1", "Prioridad ≥ para P1 (hacer ya)", 2.8, "0.00", "Clases: P1 ≥ 2.8; P2 ≥ 2.2; P3 el resto."),
    ("corte_p2", "Prioridad ≥ para P2 (siguiente)", 2.2, "0.00", ""),
]

# Periodicidad de una acción de la bitácora: lo que se repite cada mes, lo que es anual y lo que sólo ocurre al dar de alta.
FACTOR_PERIODO = {"mensual": 1, "anual": 1 / 12, "alta": 0}


def periodicidad(r):
    t = r["tarea"]
    if "(una vez)" in t or t.startswith("Confirmar tercero nuevo") or t.startswith("Clasificar el tercero DIOT") \
            or t.startswith("Aprobar la regla") or t.startswith("Revisar los borradores de regla") or t.startswith("Clasificar X-"):
        return "alta"
    if "(cada ejercicio)" in t or t.startswith("Firmar un parámetro") or t.startswith("Revisar los parámetros propuestos"):
        return "anual"
    return "mensual"


def pue_por_movimiento():
    """mov_id → True si el documento que liquida es PUE (DEC-38: si se liga el mismo día, propuesta combinada)."""
    metodo = {}
    for f in ("ventas.csv", "compras.csv"):
        for r in csv.DictReader(open(LAB / f, encoding="utf8")):
            metodo[r["folio"]] = r["metodo"]
    return {a["mov_id"]: metodo.get(a["documento"]) == "PUE" for a in csv.DictReader(open(LAB / "aplicaciones.csv", encoding="utf8"))}


def etiqueta(r, pue):
    """A qué mejora se atribuye el tiempo de cada acción (una sola, para no contar dos veces)."""
    t, m = r["tarea"], r["modulo"]
    reglas = [
        ("MA-01", lambda: t.startswith("Borrar en Excel los renglones") or "limpiarlo en Excel" in t or "tal como sale del banco" in t),
        ("MA-11", lambda: t.startswith("Bajar de la banca en línea el estado BBVA")),
        ("MA-02", lambda: t.startswith("Mandar la plantilla a la tesorería") or t.startswith("Recibir de la tesorería") or
         t.startswith("Descargar la plantilla del layout") or t.startswith("Cargar el layout") or "rectificación" in t.lower()),
        ("MA-03", lambda: re.match(r"Validar MB-0\d+ \((COBRO|PAGO)\)", t) and pue.get(t.split()[1], False)),
        ("MA-04", lambda: re.match(r"Validar (V|C)-\d+ \(PROVISION\)", t) or (re.match(r"Validar MB-0\d+ \((COBRO|PAGO)\)", t)
                                                                              and not pue.get(t.split()[1], False))),
        ("MA-06", lambda: (m == "Bancos" and t.startswith("Identificar")) or re.match(r"Abrir (MB|NB)-", t) or
         re.match(r"Validar (MB-9|NB-|TR-)", t)),
        ("MA-07", lambda: t.startswith("Decidir un faltante")),
        ("MA-08", lambda: t.startswith("Armar en Excel la cédula") or "cédula de conciliación" in t),
        ("MA-09", lambda: t.startswith("Convertir la relación") or t.startswith("Explicar al cliente por correo")
         or t.startswith("Revisar el borrador del correo de diferencias") or t.startswith("Marcar enviado el correo")),
        ("MA-10", lambda: t.startswith("Descargar del portal del SAT") or t.startswith("Cargar ZIP y metadatos")),
        ("MA-12", lambda: t.startswith("Preguntar al cliente") or t.startswith("Pedir aclaración") or "por identificar" in t.lower()
         or t.startswith("Revisar la aclaración")),
        ("MA-13", lambda: t.startswith("Clasificar el tercero DIOT")),
        ("MA-14", lambda: t.startswith("Proponer el parámetro") or t.startswith("Firmar un parámetro") or t.startswith("Revisar los parámetros")),
        ("MA-15", lambda: t.startswith("Capturar y presentar la declaración") or t.startswith("Registrar el acuse")),
        ("MA-16", lambda: m in ("Costo de ventas", "Pólizas")),
        ("MA-17", lambda: t.startswith("Bajar el ") or t.startswith("Bajar la ") or t.startswith("Exportar ")),
        ("MA-18", lambda: t.startswith("Confirmar tercero nuevo")),
        ("MA-19", lambda: t.startswith("Clasificar X-") or re.match(r"Validar X-", t) or t.startswith("Aprobar la regla")
         or t.startswith("Revisar los borradores de regla")),
        ("MA-21", lambda: m == "Caja chica" and (t.startswith("Capturar el vale") or t.startswith("Proponer el consumo"))),
        ("MA-22", lambda: t.startswith("Abrir la bandeja")),
        ("MA-23", lambda: t.startswith("Documentar el seguimiento") or t.startswith("Preparar el paquete") or t.startswith("Declarar")),
    ]
    for clave, regla in reglas:
        if regla():
            return clave
    return ""


# ═══════════════════════════════════════════════════════════════════════════ Las mejoras
# adicional: minutos/mes/RFC que la simulación no reproduce (volumen real mayor que el laboratorio); se explica en su nota.
# riesgo, frecuencia, esfuerzo: 1–5. compat: Compatible · Lo prevé la biblia · Requiere decisión · Fuera de alcance hoy.
MEJORAS = [
    dict(id="MA-01", rama="Bancos", rol="auxiliar", titulo="Lector bancario tolerante y mapeo por banco con pantalla",
         hoy="El estado tal como sale de la banca en línea se rechaza (BAN-FORMATO): trae título, «Titular» y la cuenta completa antes del "
             "encabezado. El auxiliar borra esos renglones en Excel cada semana y lo que se guarda como «original» ya no es el archivo del banco.",
         sistema="Detectar el renglón de encabezado aunque haya renglones previos; leer titular, cuenta y periodo de esos renglones como "
                 "metadatos (cotejar la terminación con la cuenta dada de alta); mapeo versionado por banco con pantalla (hoy `definir_mapeo` no "
                 "tiene pantalla) que aprueba el contador. Guardar el archivo tal como lo dio el banco.",
         ia="Si el banco cambia su formato, un agente propone el mapeo de columnas (fecha, cargo, abono, saldo) y el sistema lo prueba: "
            "sólo se muestra si saldo inicial + abonos − cargos = saldo final. Lo aprueba el contador.",
         refs="M07 · F04 · regla 5 (inmutabilidad) · SUP-04 · pregunta 4", compat="Compatible", decide="Contador (aprueba el mapeo)",
         pct=0.8, adicional=0, riesgo=4, frecuencia=5, esfuerzo=2,
         nota="Base: 4 limpiezas semanales + el definitivo de BBVA y Banorte. Riesgo 4: el original guardado no es el del banco."),
    dict(id="MA-02", rama="Bancos", rol="auxiliar", titulo="Layout prellenado con candidatos y confirmación del cliente",
         hoy="La plantilla del layout sólo trae lo que dijo el banco; la tesorería busca la factura de cada movimiento. Medido antes de "
             "recibir el layout: en 112 de 120 movimientos (93 %) hay una sola factura abierta con el importe exacto y es la correcta. "
             "El error de la tesorería en MB-0201 (V-061 por V-062) obligó a una rectificación que aprobó el contador.",
         sistema="Prellenar en la plantilla (Excel, no sólo CSV) el candidato: importe exacto + nombre o RFC del SPEI + referencia; marcar "
                 "«único», «empate» o «sin candidato». La factura no se aplica hasta que el cliente confirme el renglón (columna «confirma»), "
                 "como pide M23 («prellenada con candidatos»). Los empates y los «sin candidato» van primero.",
         ia="AG-02 (ya existe en observación) puntúa candidatos cuando el importe no es único: nombre parecido, parcialidades que suman, "
            "folio en la referencia. Se abstiene en empate. Nunca aplica: sólo ordena y explica.",
         refs="M23 · AG-02 · DEC-32 · pregunta 9 · F5", compat="Lo prevé la biblia", decide="Cliente confirma; contador fija la evidencia mínima (pregunta 9)",
         pct=0.5, adicional=30, riesgo=4, frecuencia=5, esfuerzo=2,
         nota="Base simulada: seguimiento a la tesorería y la rectificación F5. Adicional 30 min: cliente que no manda layout y el despacho "
              "identifica a mano (≈120 movimientos × 15 s de búsqueda)."),
    dict(id="MA-03", rama="Por validar", rol="auxiliar", titulo="Propuesta combinada PUE (factura + su pago el mismo día)",
         hoy="Cada PUE genera dos decisiones: la provisión y el cobro o pago. En el laboratorio los 89 PUE se pagan el mismo día. No está "
             "construida la «propuesta combinada» de DEC-38.",
         sistema="Cuando el CFDI PUE y su renglón de layout confirmado llegan en la misma corrida D+1, armar una sola propuesta (provisión + "
                 "liquidación, IVA directo a 208/118) con una sola validación individual y su huella. Si no se liga el mismo día, se queda "
                 "como hoy (209/119 hasta ligar).",
         ia="—", refs="DEC-38 · DEC-13 · M05", compat="Lo prevé la biblia", decide="Contador (DEC-38 «valida contador»)",
         pct=0.75, adicional=0, riesgo=2, frecuencia=5, esfuerzo=3,
         nota="Base: validaciones de cobros y pagos de documentos PUE (89 de 120). La ficha combinada se lee un poco más (≈25 % del tiempo)."),
    dict(id="MA-04", rama="Por validar", rol="auxiliar", titulo="Ficha ágil: sólo lo que cambia, teclado y «validar y abrir la siguiente»",
         hoy="Es la mayor carga dentro del sistema: 389 validaciones al mes por RFC. El 96 % llega lista (ventas, compras N1–N3 y cobros y pagos "
             "del layout), pero la ficha se lee completa cada vez.",
         sistema="Para N1–N3 y aplicaciones de layout: ficha compacta que resalta sólo lo distinto de la última validada del mismo RFC y "
                 "regla (cuenta, IVA, importe contra layout), atajos de teclado y «validar y abrir la siguiente» (ya descrito en M05). Sigue "
                 "siendo una decisión por póliza, con usuario, hora y huella.",
         ia="La IA no valida. Puede resumir en una línea «por qué esta ficha es igual a las anteriores» con citas verificadas (RQ-26).",
         refs="M05 · DEC-13 · DEC-33 · V-18 · FUNDADOR «1 póliza = 1 decisión»", compat="Compatible", decide="Contador (diseño de la ficha)",
         pct=0.35, adicional=0, riesgo=2, frecuencia=5, esfuerzo=2,
         nota="Base: validaciones de provisiones y de cobros/pagos no PUE. Debe ir con MA-05 para no aumentar el riesgo V-18 «aprobar sin revisar»."),
    dict(id="MA-05", rama="Calidad", rol="contador", titulo="Anomalías de IA dentro de la ficha y muestreo del contador",
         hoy="Con la IA en observación, AG-05 marcó 5 cuentas atípicas (p. ej. un proveedor que siempre va a inventario y un concepto fue a "
             "combustibles) cuando el mes ya estaba validado y cerrado. Nadie lo vio antes de validar. El muestreo del contador (V-18) no está diseñado.",
         sistema="Mostrar la marca de AG-05 y de AG-09 en la ficha antes de validar (la ficha sube en la cola por exposición); muestreo semanal "
                 "del contador: 5 % de lo validado, con más peso a terceros nuevos, cuentas atípicas y Wilson bajo; el resultado alimenta "
                 "«ajustes por cada 100 pólizas».",
         ia="AG-05 (estadística + modelo) ya existe en observación: pasa de informe posterior a señal previa. Sólo observa.",
         refs="AG-05 · AG-09 · V-18 · DEC-33 · RQ-26", compat="Lo prevé la biblia", decide="Contador",
         pct=0, adicional=0, riesgo=5, frecuencia=4, esfuerzo=2,
         nota="No ahorra tiempo directo: evita reclasificaciones después del cierre (cada una: contrapartida, nueva póliza y, si ya se publicó, reapertura)."),
    dict(id="MA-06", rama="Bancos", rol="auxiliar", titulo="Reglas de identificación bancaria (comisiones, IVA, traspasos, caja)",
         hoy="Comisiones, IVA de comisiones, traspasos entre cuentas propias, fondeo y reposición de caja se identifican uno por uno en pantalla "
             "(11 movimientos en la simulación). El layout sólo cubre cobros y pagos.",
         sistema="Reglas de identificación por concepto del banco (como las de clasificación: borrador → aprobada por el contador, con versión): "
                 "«COMISION…» → 601-20; «IVA COMISION» → 118. Traspasos: emparejar cargo en una cuenta con abono en otra por importe y fecha "
                 "±1 día hábil y proponer ambas piernas. Cada movimiento se sigue validando.",
         ia="Para conceptos nuevos el agente sugiere la regla a partir de la descripción y del histórico; el contador la aprueba.",
         refs="M07 · M23 · DEC-34 · F04", compat="Compatible", decide="Contador (aprueba cada regla)",
         pct=0.6, adicional=15, riesgo=2, frecuencia=5, esfuerzo=3,
         nota="Adicional 15 min: una cuenta real trae comisión e IVA por cada SPEI o servicio (≈30 renglones al mes)."),
    dict(id="MA-07", rama="Fiscal", rol="fiscalista", titulo="Ligar el CFDI de comisiones del banco y pedir RFC o UUID en cada vale",
         hoy="El papel de IVA y la DIOT se detuvieron: 4 pólizas llevan IVA sin comprobante enlazado (caja chica 216.00 y comisiones 183.84) "
             "y sin tercero. El fiscalista decide el faltante cada mes y ese IVA no es acreditable mientras no haya CFDI.",
         sistema="Ligar automáticamente el CFDI mensual de comisiones del banco (RFC del banco, mes, IVA) con sus movimientos; en caja chica, "
                 "el vale pide UUID o RFC y se cruza con los CFDI recibidos (RFC + importe + fecha). Lo que no liga se ve como faltante, igual que hoy.",
         ia="Lectura de tickets y facturas en foto o PDF para proponer RFC, UUID e importes; el sistema coteja contra el CFDI descargado.",
         refs="AG-09 · N-09 · DEC-34 · RQ-41", compat="Compatible", decide="Fiscalista",
         pct=1.0, adicional=5, riesgo=4, frecuencia=4, esfuerzo=3,
         nota="Además del tiempo: 399.84 de IVA del mes sin comprobante (no acreditable mientras falte el CFDI)."),
    dict(id="MA-08", rama="Conciliación", rol="auxiliar", titulo="Exportar la cédula de conciliación bancaria (Excel y PDF)",
         hoy="La conciliación se calcula y se revisa en pantalla, pero el catálogo de reportes la manda a la pantalla de bancos y no hay "
             "exportación: el auxiliar arma la cédula en Excel para el expediente.",
         sistema="Exportar la conciliación como los demás reportes: RFC, razón social, periodo, versión, fecha de emisión, revisó y huella; "
                 "hoja de detalle con tránsito y movimientos conciliados. Incluirla en el expediente del cierre.",
         ia="—", refs="§10.4 (Conciliación · contador, mensual) · M07 · F11", compat="Lo prevé la biblia", decide="—",
         pct=0.9, adicional=0, riesgo=2, frecuencia=4, esfuerzo=1, nota="Base: dos cédulas armadas a mano (BBVA y Banorte)."),
    dict(id="MA-09", rama="Cartera", rol="auxiliar", titulo="Comparar la cartera del cliente desde Excel y redactar el correo de diferencias",
         hoy="La comparación por UUID sólo acepta CSV (uuid, folio, saldo): el auxiliar convierte el Excel del cliente. Después explica por correo "
             "las diferencias (V-005 en tránsito, V-073 por 0.01, V-101 sin CFDI, X-007/X-008 que el cliente no ha capturado).",
         sistema="Aceptar Excel con mapeo de columnas recordado por cliente (como el de bancos); clasificar cada diferencia con la tabla de la "
                 "biblia (en tránsito, no registrada por ellos o por nosotros, importe distinto) y programar la comparación semanal.",
         ia="AG-10 redacta el correo al cliente con la lista por UUID y la evidencia; una persona lo revisa y lo envía.",
         refs="§8.6 (comparación externa semanal y al cierre) · AG-10 · pregunta 10", compat="Compatible", decide="Contador",
         pct=0.6, adicional=0, riesgo=3, frecuencia=4, esfuerzo=2, nota="Base: conversión a CSV y dos correos de diferencias."),
    dict(id="MA-10", rama="Comprobantes", rol="auxiliar", titulo="Descarga del SAT sin intervención del auxiliar",
         hoy="Lo más pesado fuera del sistema: 8 descargas al mes (emitidos y recibidos, XML y metadatos) en el portal del SAT y otra carga "
             "por sentido. Hoy es manual por diseño (DEC-03, DEC-39).",
         sistema="Paso 1 (sin riesgo): un solo ZIP con emitidos y recibidos y el sentido deducido del RFC; buzón de correo o carpeta por RFC. "
                 "Paso 2 (decisión del socio): servicio de descarga masiva con la e.firma bajo control del cliente (equipo del cliente o "
                 "servicio que él contrata), nunca guardada por el despacho; con su propia evaluación de seguridad.",
         ia="—", refs="DEC-03 · DEC-39 · N-21 · V-14", compat="Fuera de alcance hoy", decide="Socio (con evaluación de seguridad)",
         pct=0.85, adicional=0, riesgo=3, frecuencia=5, esfuerzo=5,
         nota="Base: 8 descargas + 8 cargas. Custodiar la e.firma del cliente está fuera de alcance (DEC-03): sólo con un esquema en el que el despacho no la guarde."),
    dict(id="MA-11", rama="Bancos", rol="auxiliar", titulo="Recepción automática del estado bancario",
         hoy="Cada semana el auxiliar entra a la banca en línea (o espera que el cliente mande el archivo). No hay conexión con bancos.",
         sistema="Paso 1: buzón por RFC que recibe los estados programados por correo o SFTP del banco. Paso 2: conexión con el banco o "
                 "con un agregador autorizado, cuando el banco del piloto esté definido.",
         ia="—", refs="SUP-04 · pregunta 4 · M07", compat="Fuera de alcance hoy", decide="Socio",
         pct=0.9, adicional=0, riesgo=2, frecuencia=5, esfuerzo=4, nota="Base: 4 descargas semanales de BBVA."),
    dict(id="MA-12", rama="Cliente", rol="auxiliar", titulo="Portal del cliente para insumos y aclaraciones",
         hoy="Todo lo que se le pide al cliente viaja por correo: layout, aclaraciones (depósito NB-0002 sin referencia), cartera, reporte de "
             "almacén, vales, REP pendientes. El seguimiento es manual.",
         sistema="Portal por RFC (como el del dueño) donde el cliente ve lo que falta, sube archivos, confirma renglones del layout (con la "
                 "evidencia que se acuerde en la pregunta 9) y responde aclaraciones; cada respuesta queda con su huella.",
         ia="AG-10 redacta las preguntas al cliente cuando falta un dato; una persona las envía.",
         refs="Pregunta 9 · M23 · AG-10 · DEC-31", compat="Requiere decisión", decide="Socio y contador (evidencia mínima, pregunta 9)",
         pct=0.6, adicional=15, riesgo=3, frecuencia=4, esfuerzo=4,
         nota="Base: depósito sin referencia y su aclaración. Adicional 15 min de recordatorios. Habilita MA-02, MA-09, MA-16, MA-20 y MA-21."),
    dict(id="MA-13", rama="DIOT", rol="contador", titulo="Tipo de tercero y de operación DIOT sugeridos",
         hoy="Antes de la primera DIOT se clasificaron 29 proveedores uno por uno (tipo de tercero y de operación).",
         sistema="Sugerir el tipo de tercero por el RFC (nacional, extranjero, global) y la operación por el régimen, el uso y la cuenta "
                 "dominante (honorarios → 03, arrendamiento → 06, resto → 85 o 02); se confirma con un clic por tercero.",
         ia="—", refs="N-09 · M03 · F10", compat="Compatible", decide="Contador o fiscalista",
         pct=0.7, adicional=0, riesgo=2, frecuencia=1, esfuerzo=1, nota="Ocurre al dar de alta el tercero: pesa en el primer mes de cada cliente."),
    dict(id="MA-14", rama="Fiscal", rol="fiscalista", titulo="Parámetros fiscales del ejercicio por perfil, para todas las empresas",
         hoy="Cada RFC exige proponer y firmar sus 12 parámetros del ejercicio (régimen, tasas, coeficiente, umbral del Capítulo X…).",
         sistema="El contador propone una vez el juego del ejercicio por perfil (régimen 601, RESICO…) con fuente y vigencia; cada empresa lo "
                 "adopta y el fiscalista firma por empresa (una firma por juego, que guarda cada parámetro firmado).",
         ia="—", refs="RQ-36 · DEC-12 · `parametro_fiscal` · V-20", compat="Requiere decisión", decide="Fiscalista (¿una firma por juego?)",
         pct=0.8, adicional=0, riesgo=2, frecuencia=1, esfuerzo=2, nota="Anual: pesa en enero. Con 25 RFC son 300 propuestas y 300 firmas al año."),
    dict(id="MA-15", rama="Fiscal", rol="fiscalista", titulo="Hoja de captura de la declaración y lectura del acuse",
         hoy="El fiscalista captura la declaración en el portal del SAT copiando del papel y después teclea folio, fecha e importe de cada acuse.",
         sistema="Hoja de captura con las cifras en el orden del formulario del SAT y sus cuadres; al subir el PDF del acuse, el sistema "
                 "lee folio, fecha e importe y los coteja contra el papel revisado (si no coincide, avisa).",
         ia="Extracción del acuse con el modelo sólo si el formato no es legible por reglas; la cifra se verifica en el servidor.",
         refs="M14 · A51 · DEC-03 · DEC-40", compat="Compatible", decide="Fiscalista", pct=0.35, adicional=0, riesgo=3, frecuencia=4, esfuerzo=2,
         nota="Nada se presenta desde la aplicación: sólo se prepara y se registra lo presentado."),
    dict(id="MA-16", rama="Cierre", rol="contador", titulo="Costo de ventas propuesto desde el reporte de almacén",
         hoy="Sin costo registrado los estados no se emiten (EST-COSTO) y el paquete del dueño se detiene (EXP-2). El contador pide el reporte, "
             "coteja entradas contra el auxiliar 115 y captura una póliza manual.",
         sistema="Cargar el reporte de almacén (Excel con mapeo) y preparar la propuesta periódica: costo = inventario inicial + entradas − "
                 "final, con el cotejo de entradas contra el 115 a la vista; el contador la valida.",
         ia="—", refs="§5 costo de inventarios · EST-COSTO · propuestas periódicas", compat="Compatible", decide="Contador",
         pct=0.5, adicional=0, riesgo=3, frecuencia=4, esfuerzo=2, nota="Está en la ruta crítica del cierre: sin costo no hay estados ni paquete."),
    dict(id="MA-17", rama="Reportes", rol="auxiliar", titulo="Expediente de papeles de trabajo en un clic",
         hoy="Para el expediente se bajan uno por uno balanza, diario, originales, auxiliares (11 cuentas), estados de cuenta y 7 reportes en dos formatos.",
         sistema="Un ZIP del periodo con balanza, auxiliares de toda cuenta con movimiento, conciliaciones, cartera y reportes, con su manifiesto "
                 "de huellas (como el paquete del dueño).", ia="—", refs="F11 · M18 · §10.4", compat="Compatible", decide="—",
         pct=0.8, adicional=5, riesgo=2, frecuencia=4, esfuerzo=1, nota="Adicional 5 min: un catálogo real tiene 40 o más cuentas con movimiento."),
    dict(id="MA-18", rama="Por validar", rol="auxiliar", titulo="Alta de terceros por lote desde el catálogo del cliente",
         hoy="En el primer mes se confirmaron 67 terceros nuevos, uno por uno, al validar su primera factura.",
         sistema="Al dar de alta la empresa (o en la apertura desde CONTPAQi), importar el catálogo de clientes y proveedores; el contador revisa "
                 "y aprueba la lista. Sigue sin fusionarse nada por nombre.", ia="—", refs="M03 · F12 · M17",
         compat="Requiere decisión", decide="Contador", pct=0.8, adicional=0, riesgo=1, frecuencia=1, esfuerzo=1,
         nota="Sólo pesa al arrancar un cliente."),
    dict(id="MA-19", rama="Por validar", rol="auxiliar", titulo="Cuenta sugerida por IA para conceptos con clave genérica (N5)",
         hoy="Las compras con ClaveProdServ 01010101 llegan «por clasificar» (N6): el auxiliar lee la descripción, elige la cuenta y propone la "
             "regla; el contador la aprueba.",
         sistema="Mientras no haya regla, mostrar las cuentas que ese RFC usó y las de conceptos parecidos (determinista).",
         ia="AG-01 (ya existe en observación) propone la cuenta leyendo la descripción, con cita a facturas comparables; la persona elige. "
            "Activarlo exige evaluación con casos dictaminados del piloto.",
         refs="AG-01 · M20 · N5 · DEC-33 · RQ-26", compat="Requiere decisión", decide="Contador (activa el agente tras su evaluación)",
         pct=0.4, adicional=10, riesgo=2, frecuencia=3, esfuerzo=2,
         nota="Adicional 10 min: en proveedores pequeños las claves genéricas son más frecuentes que en el laboratorio."),
    dict(id="MA-20", rama="Fiscal", rol="auxiliar", titulo="Seguimiento de REP pendientes con clientes y proveedores",
         hoy="Dos proveedores no emitieron REP (C-141 y C-142): 1,600.00 de IVA diferido por DEC-11. V-090 tiene un REP por 5,000 contra 5,800 "
             "aplicados: 110.34 de IVA en disputa. Se resuelven en el papel cuando ya cerró el mes.",
         sistema="Lista diaria del día 1 al 5 (ya está en el catálogo: «PPD cobradas sin REP») convertida en tareas por tercero con su "
                 "importe de IVA detenido; recordatorio programado.",
         ia="AG-10 redacta la solicitud del REP al proveedor o la aclaración al cliente; una persona la envía.",
         refs="N-05 · DEC-11 · A10 · AG-10", compat="Compatible", decide="Fiscalista",
         pct=0.6, adicional=15, riesgo=4, frecuencia=4, esfuerzo=2, nota="Base estimada: 15 min de correos y seguimiento por mes."),
    dict(id="MA-21", rama="Caja chica", rol="auxiliar", titulo="Vales de caja chica desde Excel o foto",
         hoy="Los 8 vales se capturan uno por uno a partir de la relación en Excel del custodio.",
         sistema="Importar la relación de vales (plantilla Excel) y cruzar cada vale con su CFDI recibido; el consumo se sigue validando.",
         ia="Lectura de la foto del ticket o del PDF para proponer fecha, importe, IVA y RFC; el total debe cuadrar con la relación.",
         refs="DEC-34 · M07", compat="Compatible", decide="Contador", pct=0.7, adicional=15, riesgo=2, frecuencia=3, esfuerzo=2,
         nota="Adicional 15 min: un fondo real maneja 30 o más vales al mes."),
    dict(id="MA-22", rama="Operación", rol="auxiliar", titulo="«Mi día»: cola del auxiliar a través de sus RFC",
         hoy="Con 4 a 6 RFC, el auxiliar entra empresa por empresa para saber qué le toca (bandeja, aclaraciones, insumos que faltan).",
         sistema="Vista del despacho que suma por RFC lo pendiente y lo vencido (calculado dentro de cada esquema, como la vista madre) y "
                 "abre cada tarea en su ruta /e/<RFC>/…; nunca mezcla datos de dos empresas.",
         ia="Sólo ordena (exposición, vencimiento); no decide.", refs="DEC-19 · M19 · DEC-33", compat="Compatible", decide="—",
         pct=0.5, adicional=10, riesgo=1, frecuencia=5, esfuerzo=3, nota="Adicional 10 min/RFC: navegación entre empresas (estimado)."),
    dict(id="MA-23", rama="Cierre", rol="contador", titulo="Borradores de seguimiento y nota ejecutiva",
         hoy="El contador redacta los seguimientos del cierre (vencidas, por identificar) y la nota del paquete.",
         sistema="Proponer el texto de cada seguimiento con sus cifras (lista de cierre) y el borrador de la nota del sistema.",
         ia="AG-08 ya redacta la nota ejecutiva sobre cifras publicadas; extenderlo a los seguimientos. Aprueba siempre el contador.",
         refs="AG-06 · AG-08 · M13 · M15", compat="Compatible", decide="Contador", pct=0.4, adicional=0, riesgo=1, frecuencia=3, esfuerzo=1,
         nota="Base: seguimientos, declaración «sin activos» y preparación del paquete."),
]

NO_RECOMENDADAS = [
    ("«Validar todas» o validar por lote", "Ahorraría la mayor parte de las 389 decisiones del mes.",
     "FUNDADOR «1 póliza = 1 decisión» y V-03 (validación masiva retirada).", "MA-03 (menos decisiones legítimas) y MA-04 (decisiones más rápidas)."),
    ("Aplicar cobros sola cuando el importe es único", "El 93 % de los movimientos tenía un candidato único y correcto.",
     "M23: el sistema nunca elige la factura; la identificación es del cliente o del despacho con evidencia.",
     "MA-02: prellenar el candidato y que el cliente lo confirme."),
    ("Autonomía de una regla tras N aciertos", "Quitaría fichas N1 de la cola.", "V-03: autonomía tras 300 aciertos retirada; DEC-33: la confianza sólo ordena.",
     "MA-04 y MA-05: ficha ágil con muestreo del contador."),
    ("Absorber diferencias de centavos", "V-073 queda con 0.01 y se documenta en el cierre.",
     "F6: ninguna diferencia se absorbe sola; decisión 10 (tolerancia por documento y quién la aprueba).",
     "Regla de tolerancia aprobada por el contador, con su propia póliza propuesta."),
    ("Que la IA calcule impuestos o decida faltantes fiscales", "Cerraría los papeles más rápido.",
     "AG-03: determinista, el modelo sólo redacta; regla 8 (la IA no escribe ni decide).", "MA-15 y MA-20: el cálculo es determinista; la IA redacta."),
    ("Guardar la e.firma o la contraseña del SAT del cliente", "Automatizaría la descarga y la presentación.",
     "DEC-03 (fuera de alcance) y DEC-39 (descarga como integración futura con evaluación propia).", "MA-10: e.firma bajo control del cliente."),
    ("Presentar declaraciones o enviar archivos al SAT desde la aplicación", "Ahorraría la captura en el portal.",
     "DEC-03; regla 10. La aplicación registra el acuse de lo que una persona presentó.", "MA-15: hoja de captura y lectura del acuse."),
    ("Ejecutar pagos o timbrar", "Cerraría el ciclo de CxP y de REP.", "Regla 10: fuera de alcance.", "MA-20: seguimiento de REP; el cliente timbra."),
    ("Dar permisos de escritura al rol de IA", "Los agentes podrían dejar la póliza lista.",
     "Regla 1 (un solo escritor: contabilizar()) y regla 8; el rol de IA es de sólo lectura.", "Los agentes proponen; la persona decide en la ficha."),
]

AGENTES = [
    ("AG-01", "Cuenta por concepto (N5)", "Observación", "0 casos: nada quedó «por clasificar» al correr (las 3 claves genéricas ya tenían regla)",
     "MA-19: activar tras evaluación con casos dictaminados; mostrar la sugerencia dentro de la ficha N6."),
    ("AG-02", "Candidatos de aplicación", "Observación", "0 casos: el layout llegó completo",
     "MA-02: puntuar candidatos para prellenar el layout; abstenerse en empate."),
    ("AG-03", "Revisión fiscal (el modelo sólo redacta)", "Observación",
     "Sin casos: con los parámetros ya firmados buscó cobros a plazo con el REP vencido y no hubo (V-090 tiene REP, por menos)",
     "Redactar el memo de revisión del papel con las cifras deterministas; nunca calcular."),
    ("AG-04", "Variaciones de balanza", "Observación", "Abstención: menos de 6 meses de historia",
     "Con la apertura desde CONTPAQi (F12) puede tener historia desde el primer mes."),
    ("AG-05", "Anomalías y reclasificaciones", "Observación", "5 cuentas atípicas mostradas (después del cierre)",
     "MA-05: mostrar la marca en la ficha antes de validar y alimentar el muestreo del contador."),
    ("AG-06", "Lista de cierre", "Determinista", "Corre como lista de cierre (2 seguimientos, 0 bloqueos)", "MA-23: proponer el texto de cada seguimiento."),
    ("AG-07", "Búsqueda en español", "Observación", "No se usó en la simulación", "Pregunta del dueño en su portal con citas (sólo lo publicado)."),
    ("AG-08", "Nota ejecutiva", "Observación", "1 borrador sobre cifras publicadas", "MA-23: extender a seguimientos; aprueba el contador."),
    ("AG-09", "Asientos sin CFDI", "Determinista", "5 asientos: caja chica y comisiones bancarias", "MA-07: ligar el CFDI de comisiones y el de cada vale."),
    ("AG-10", "Borradores de aclaración", "Observación", "0 casos: la aclaración pasó a «por identificar»",
     "MA-09, MA-12 y MA-20: correos de diferencias, aclaraciones y REP pendientes; los envía una persona."),
    ("Nuevo · lector", "Lector de documentos no estructurados", "Propuesta",
     "—", "Estado bancario en PDF escaneado, ticket, acuse del SAT, reporte de almacén: extrae y el servidor verifica el cuadre antes de mostrar."),
    ("Nuevo · mapeo", "Asistente de mapeo de columnas", "Propuesta", "—",
     "MA-01 y MA-09: propone el mapeo de un Excel nuevo; sólo se muestra si cuadra; lo aprueba el contador."),
]


# ═══════════════════════════════════════════════════════════════════════════ Estilo
def fnt(**k):
    return Font(name=ARIAL, size=k.pop("size", 10), **k)


def encabezado(h, fila, columnas, anchos=None):
    for j, c in enumerate(columnas, 1):
        x = h.cell(row=fila, column=j, value=c)
        x.font, x.fill = fnt(bold=True, color="FFFFFF"), ENC
        x.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    for j, a in enumerate(anchos or [], 1):
        h.column_dimensions[get_column_letter(j)].width = a


def titulo(h, texto, sub=None):
    h["A1"] = texto
    h["A1"].font = fnt(bold=True, size=13, color="1F3A5F")
    if sub:
        h["A2"] = sub
        h["A2"].font = fnt(size=10, color="444444")


def celda(h, f, c, v, fmt=None, entrada=False, envolver=False, negrita=False, verde=False):
    x = h.cell(row=f, column=c, value=v)
    x.font = fnt(color=AZUL_TXT if entrada else VERDE_TXT if verde else "000000", bold=negrita)
    x.border = Border(bottom=FINO)
    x.alignment = Alignment(vertical="top", wrap_text=envolver)
    if fmt:
        x.number_format = fmt
    return x


# ═══════════════════════════════════════════════════════════════════════════ Cálculo
def leer():
    filas = list(csv.DictReader(open(SALIDA / "bitacora_acciones.csv", encoding="utf8")))
    medidas = json.load(open(SALIDA / "medidas.json", encoding="utf8"))
    pue = pue_por_movimiento()
    for r in filas:
        r["segundos"] = float(r["segundos"])
        r["periodicidad"] = periodicidad(r)
        r["mejora"] = etiqueta(r, pue)
    return filas, medidas


def calcular(filas, sup):
    """El mismo cálculo que hace el Excel, para el informe y para comprobar el Excel recalculado."""
    base, alta = defaultdict(float), defaultdict(float)
    for r in filas:
        if r["mejora"]:
            base[r["mejora"]] += r["segundos"] / 60 * FACTOR_PERIODO[r["periodicidad"]]
            if r["periodicidad"] == "alta":
                alta[r["mejora"]] += r["segundos"] / 60
    rfc_rol = {"auxiliar": sup["rfc_auxiliar"], "contador": sup["rfc_contador"], "fiscalista": sup["rfc_fiscalista"]}
    out = []
    for m in MEJORAS:
        b = base.get(m["id"], 0.0)
        ahorro = (b + m["adicional"]) * m["pct"]
        p_ahorro = 5 if ahorro >= sup["umbral_a5"] else 4 if ahorro >= sup["umbral_a4"] else 3 if ahorro >= sup["umbral_a3"] \
            else 2 if ahorro >= sup["umbral_a2"] else 1
        w = sup["peso_ahorro"] + sup["peso_riesgo"] + sup["peso_frecuencia"]
        imp = (sup["peso_ahorro"] * p_ahorro + sup["peso_riesgo"] * m["riesgo"] + sup["peso_frecuencia"] * m["frecuencia"]) / w
        prio = round(imp * sup[f"factor_e{m['esfuerzo']}"], 4)
        clase = "P1" if prio >= sup["corte_p1"] else "P2" if prio >= sup["corte_p2"] else "P3"
        out.append(dict(m, base=round(b, 2), ahorro=round(ahorro, 2), ahorro_alta=round(alta.get(m["id"], 0.0) * m["pct"], 2), horas_persona=round(ahorro * rfc_rol[m["rol"]] / 60, 2),
                        p_ahorro=p_ahorro, importancia=round(imp, 3), prioridad=round(prio, 3), clase=clase))
    orden = sorted(out, key=lambda x: -x["prioridad"])
    for i, x in enumerate(orden, 1):
        x["orden"] = i
    return out


def tiempos(filas, sup):
    por_rol = defaultdict(lambda: defaultdict(float))
    for r in filas:
        d = por_rol[r["rol"]]
        d["mes1"] += r["segundos"] / 60
        d["estable"] += r["segundos"] / 60 * FACTOR_PERIODO[r["periodicidad"]]
        d["fuera_estable"] += r["segundos"] / 60 * FACTOR_PERIODO[r["periodicidad"]] * (r["dentro_del_sistema"] == "no")
        d["acciones"] += 1
    por_modulo = defaultdict(float)
    for r in filas:
        por_modulo[(r["rol"], r["modulo"], r["dentro_del_sistema"])] += r["segundos"] / 60 * FACTOR_PERIODO[r["periodicidad"]]
    return {k: {kk: round(vv, 2) for kk, vv in v.items()} for k, v in por_rol.items()}, por_modulo


# ═══════════════════════════════════════════════════════════════════════════ Excel
def escribir(filas, medidas, sup_valores):
    wb = openpyxl.Workbook()

    # ── Léeme
    h = wb.active
    h.title = "Léeme"
    titulo(h, "Matriz de mejoras de automatización e IA · simulación de enero 2027 (RCN1905153K7, datos sintéticos)")
    texto = [
        "Qué es: el mes de enero 2027 de una empresa de volumen de diseño (100 ventas, 158 compras, 127 movimientos BBVA y 4 de Banorte) "
        "operado por las pantallas reales del sistema, rol por rol. Cada clic, captura, lectura y trabajo fuera del sistema quedó en la hoja «Bitácora».",
        "Cómo leer los tiempos: segundos por acción con un modelo de pulsaciones y lectura (hoja «Supuestos»), no con cronómetro. Sirven para "
        "comparar dónde se va el tiempo; los absolutos llevan ±30 %. La biblia no fija metas de tiempo (§17.4): se miden en el piloto.",
        "Colores: azul = dato de entrada que se puede cambiar; negro = fórmula; verde = vínculo a otra hoja. Amarillo = supuestos clave.",
        "Criterio de importancia (hoja «Mejoras»): importancia = (2 × puntaje de ahorro + 2 × riesgo + 1 × frecuencia) / 5; prioridad = "
        "importancia × factor de esfuerzo. P1 ≥ 2.8, P2 ≥ 2.2, P3 el resto. Los pesos y cortes están en «Supuestos».",
        "Compatibilidad con la biblia: «Lo prevé la biblia» = descrito y aún no construido; «Compatible» = cabe en las reglas tal como están; "
        "«Requiere decisión» = alguien con autoridad decide antes; «Fuera de alcance hoy» = DEC-03, DEC-39 o SUP-04: necesita decisión del socio y evaluación de seguridad.",
        "Ninguna mejora valida por lote, aplica pagos sola, deja escribir a la IA, calcula impuestos con un modelo ni guarda la e.firma: ver «No recomendadas».",
        "Fuentes: bitacora_acciones.csv y medidas.json de la simulación; docs/biblia (Plan Maestro V6); docs/anexos/casos/GEN-VOL.",
    ]
    for i, t in enumerate(texto, 3):
        h.cell(row=i, column=1, value=t).font = fnt()
        h.cell(row=i, column=1).alignment = Alignment(wrap_text=True, vertical="top")
        h.row_dimensions[i].height = 42
    h.column_dimensions["A"].width = 150

    # ── Supuestos
    s = wb.create_sheet("Supuestos")
    titulo(s, "Supuestos y pesos (cambiar las celdas azules recalcula la matriz)")
    encabezado(s, 3, ["Clave", "Supuesto", "Valor", "Nota y fuente"], [18, 58, 12, 110])
    ref = {}
    for i, (clave, concepto, valor, fmt, nota) in enumerate(SUPUESTOS, 4):
        celda(s, i, 1, clave)
        celda(s, i, 2, concepto, envolver=True)
        c = celda(s, i, 3, valor, fmt=fmt, entrada=True)
        c.fill = AMARILLO if clave in ("rfc_auxiliar", "sensibilidad", "peso_ahorro", "peso_riesgo", "peso_frecuencia") else PatternFill()
        celda(s, i, 4, nota, envolver=True)
        ref[clave] = f"Supuestos!$C${i}"
    r0 = 4 + len(SUPUESTOS) + 2
    s.cell(row=r0 - 1, column=1, value="Modelo de tiempos por acción (segundos)").font = fnt(bold=True, color="1F3A5F")
    encabezado(s, r0, ["Componente", "Descripción", "Segundos", "Uso"], None)
    filas_t = [(k, {"pantalla": "Cargar y orientarse en una pantalla", "clic": "Mover el ratón y hacer clic", "corto": "Teclear un dato corto",
                    "texto": "Redactar una nota o motivo", "lista": "Elegir de una lista", "archivo": "Elegir un archivo para subir",
                    "descarga": "Descargar y guardar un archivo"}.get(k, k), v, "Se suma por acción")
               for k, v in medidas.get("tiempos", {}).items()]
    filas_t += [(f"lectura · {k}", "Leer y decidir una ficha de este tipo", v, "Validación en «Por validar»")
                for k, v in medidas.get("lectura", {}).items()]
    for i, (a, b, c_, d) in enumerate(filas_t, r0 + 1):
        celda(s, i, 1, a)
        celda(s, i, 2, b)
        celda(s, i, 3, c_, fmt="0.0", entrada=True)
        celda(s, i, 4, d)
    roles_fila = r0 + len(filas_t) + 3
    s.cell(row=roles_fila - 1, column=1, value="RFC por persona según su rol (para pasar de minutos por RFC a horas por persona)").font = fnt(bold=True, color="1F3A5F")
    encabezado(s, roles_fila, ["Rol", "", "RFC", ""])
    for i, (rol, clave) in enumerate((("auxiliar", "rfc_auxiliar"), ("contador", "rfc_contador"), ("fiscalista", "rfc_fiscalista")), roles_fila + 1):
        celda(s, i, 1, rol)
        celda(s, i, 3, f"={ref[clave].split('!')[1]}", fmt="0")
    rango_roles = (f"Supuestos!$A${roles_fila + 1}:$A${roles_fila + 3}", f"Supuestos!$C${roles_fila + 1}:$C${roles_fila + 3}")

    # ── Bitácora (datos de la simulación)
    b = wb.create_sheet("Bitácora")
    cols = ["n", "semana", "rol", "usuario", "modulo", "tarea", "tipo", "dentro_del_sistema", "segundos", "periodicidad", "mejora", "detalle"]
    encabezado(b, 1, ["N.º", "Semana", "Rol", "Usuario", "Módulo", "Tarea", "Tipo", "¿Dentro del sistema?", "Segundos", "Periodicidad",
                      "Mejora a la que se atribuye", "Detalle (mensaje del sistema)"], [6, 7, 11, 10, 20, 60, 15, 10, 9, 11, 10, 90])
    for i, r in enumerate(filas, 2):
        for j, cname in enumerate(cols, 1):
            v = r[cname]
            if cname in ("n", "semana"):
                v = int(v)
            celda(b, i, j, v, fmt="0.0" if cname == "segundos" else None)
    b.freeze_panes = "A2"
    b.auto_filter.ref = f"A1:L{len(filas) + 1}"
    nb = len(filas) + 1
    B = {k: f"Bitácora!${get_column_letter(j)}$2:${get_column_letter(j)}${nb}" for j, k in enumerate(cols, 1)}

    # ── Periodicidad (factor por tipo)
    p = wb.create_sheet("Periodicidad")
    titulo(p, "Cuánto de cada acción se repite en un mes normal", "alta = sólo al dar de alta la empresa o un tercero; anual = una vez por ejercicio")
    encabezado(p, 3, ["Periodicidad", "Factor mensual", "Nota"], [16, 16, 80])
    notas_p = {"mensual": "Se repite cada mes", "anual": "Se reparte en 12 meses (parámetros fiscales)",
               "alta": "No entra al mes estable (cuentas bancarias, fondo de caja, terceros nuevos, reglas iniciales)"}
    for i, (k, v) in enumerate(FACTOR_PERIODO.items(), 4):
        celda(p, i, 1, k)
        celda(p, i, 2, v, fmt="0.0000", entrada=True)
        celda(p, i, 3, notas_p[k])
    F = {k: f"Periodicidad!$B${i}" for i, k in enumerate(FACTOR_PERIODO, 4)}

    # ── Tiempo por rol
    t = wb.create_sheet("Tiempo por rol")
    titulo(t, "Tiempo de enero por rol (minutos por RFC) y su escala por persona", "Fórmulas sobre la hoja «Bitácora»")
    encabezado(t, 4, ["Rol", "Acciones", "Mes 1 (min)", "Sólo alta (min)", "Anual en el mes 1 (min)", "Mes estable (min/RFC)",
                      "Fuera del sistema · mes estable (min/RFC)", "% fuera del sistema", "RFC por persona", "Horas/mes por persona (estable)",
                      "Bajo (−sens.)", "Alto (+sens.)", "% de la jornada"], [12, 10, 12, 12, 13, 14, 16, 11, 10, 14, 11, 11, 11])
    roles = ["auxiliar", "contador", "fiscalista", "dueño"]
    for i, rol in enumerate(roles, 5):
        q = f'"{rol}"'
        celda(t, i, 1, rol)
        celda(t, i, 2, f"=COUNTIFS({B['rol']},{q})", fmt="0")
        celda(t, i, 3, f"=SUMIFS({B['segundos']},{B['rol']},{q})/60", fmt="0.0")
        celda(t, i, 4, f'=SUMIFS({B["segundos"]},{B["rol"]},{q},{B["periodicidad"]},"alta")/60', fmt="0.0")
        celda(t, i, 5, f'=SUMIFS({B["segundos"]},{B["rol"]},{q},{B["periodicidad"]},"anual")/60', fmt="0.0")
        celda(t, i, 6, f"=C{i}-D{i}-E{i}*(1-{F['anual']})", fmt="0.0")
        celda(t, i, 7, f'=SUMIFS({B["segundos"]},{B["rol"]},{q},{B["dentro_del_sistema"]},"no",{B["periodicidad"]},"mensual")/60'
                       f'+SUMIFS({B["segundos"]},{B["rol"]},{q},{B["dentro_del_sistema"]},"no",{B["periodicidad"]},"anual")/60*{F["anual"]}', fmt="0.0")
        celda(t, i, 8, f"=IF(F{i}=0,0,G{i}/F{i})", fmt="0%")
        rfc = {"auxiliar": ref["rfc_auxiliar"], "contador": ref["rfc_contador"], "fiscalista": ref["rfc_fiscalista"], "dueño": "1"}[rol]
        celda(t, i, 9, f"={rfc}", fmt="0", verde=rol != "dueño")
        celda(t, i, 10, f"=F{i}*I{i}/60", fmt="0.0")
        celda(t, i, 11, f"=J{i}*(1-{ref['sensibilidad']})", fmt="0.0")
        celda(t, i, 12, f"=J{i}*(1+{ref['sensibilidad']})", fmt="0.0")
        celda(t, i, 13, f"=IF({ref['horas_mes']}=0,0,J{i}/{ref['horas_mes']})", fmt="0%")
    tot = 5 + len(roles)
    celda(t, tot, 1, "Total", negrita=True)
    for c in range(2, 8):
        col = get_column_letter(c)
        celda(t, tot, c, f"=SUM({col}5:{col}{tot - 1})", fmt="0" if c == 2 else "0.0", negrita=True)
    celda(t, tot, 8, f"=IF(F{tot}=0,0,G{tot}/F{tot})", fmt="0%", negrita=True)
    nota_t = tot + 2
    for k, txt in enumerate([
            "El modelo cuenta la interacción con el sistema y las tareas mecánicas fuera de él (portal del SAT, banca en línea, Excel, correos "
            "con el cliente). No cuenta llamadas, esperas ni el tiempo de pensar un caso difícil: el % de la jornada es un piso, no un pronóstico.",
            "Mes estable = mes 1 sin lo que sólo ocurre al dar de alta y con lo anual repartido en 12."], nota_t):
        t.cell(row=k, column=1, value=txt).font = fnt(size=9, color="444444")

    # ── Tiempo por módulo
    mm = wb.create_sheet("Tiempo por módulo")
    titulo(mm, "Mes estable por rol y módulo (min/RFC), dentro y fuera del sistema", "Fórmulas sobre la hoja «Bitácora»")
    pares = sorted({(r["rol"], r["modulo"]) for r in filas})
    encabezado(mm, 4, ["Rol", "Módulo", "Dentro (min/RFC)", "Fuera (min/RFC)", "Total (min/RFC)", "% del rol"], [12, 26, 15, 15, 15, 10])
    primera = 5
    for i, (rol, mod) in enumerate(pares, primera):
        celda(mm, i, 1, rol)
        celda(mm, i, 2, mod)
        for c, dentro in ((3, "sí"), (4, "no")):
            celda(mm, i, c, f'=(SUMIFS({B["segundos"]},{B["rol"]},$A{i},{B["modulo"]},$B{i},{B["dentro_del_sistema"]},"{dentro}",{B["periodicidad"]},"mensual")'
                            f'+SUMIFS({B["segundos"]},{B["rol"]},$A{i},{B["modulo"]},$B{i},{B["dentro_del_sistema"]},"{dentro}",{B["periodicidad"]},"anual")*{F["anual"]})/60',
                  fmt="0.0")
        celda(mm, i, 5, f"=C{i}+D{i}", fmt="0.0")
        ult = primera + len(pares) - 1
        celda(mm, i, 6, f"=IF(SUMIFS($E${primera}:$E${ult},$A${primera}:$A${ult},$A{i})=0,0,E{i}/SUMIFS($E${primera}:$E${ult},$A${primera}:$A${ult},$A{i}))",
              fmt="0%")
    mm.auto_filter.ref = f"A4:F{primera + len(pares) - 1}"

    # ── Mejoras
    x = wb.create_sheet("Mejoras", 1)
    titulo(x, "Mejoras de automatización e IA, con su criterio de importancia",
           "Azul = calificación o supuesto editable · negro = fórmula · ordenar por «Orden» para ver la prioridad")
    cols_m = ["ID", "Rama", "Mejora", "Qué pasa hoy (evidencia de la simulación)", "Automatización del sistema", "Con IA (siempre propone, nunca decide)",
              "Rol que ahorra", "Referencias de la biblia", "Compatibilidad con la biblia", "Quién decide", "Minutos base/mes/RFC (bitácora)",
              "Minutos adicionales (volumen real)", "% de reducción", "Ahorro min/mes/RFC", "Ahorro h/mes por persona", "Puntaje ahorro (1–5)",
              "Riesgo que reduce (1–5)", "Frecuencia y alcance (1–5)", "Importancia (1–5)", "Esfuerzo (1–5)", "Factor de esfuerzo", "Prioridad",
              "Clase", "Orden", "Nota del cálculo", "Ahorro al dar de alta un cliente (min/RFC, una vez)"]
    encabezado(x, 4, cols_m, [7, 12, 30, 55, 55, 45, 11, 22, 16, 22, 12, 12, 10, 12, 12, 10, 10, 10, 11, 10, 10, 10, 8, 8, 50, 16])
    x.row_dimensions[4].height = 45
    n0, n1 = 5, 5 + len(MEJORAS) - 1
    dv = DataValidation(type="whole", operator="between", formula1="1", formula2="5", allow_blank=False)
    x.add_data_validation(dv)
    for i, m in enumerate(MEJORAS, n0):
        valores = [m["id"], m["rama"], m["titulo"], m["hoy"], m["sistema"], m["ia"], m["rol"], m["refs"], m["compat"], m["decide"]]
        for j, v in enumerate(valores, 1):
            celda(x, i, j, v, envolver=True, negrita=j == 1)
        q = f'"{m["id"]}"'
        celda(x, i, 11, f'=(SUMIFS({B["segundos"]},{B["mejora"]},{q},{B["periodicidad"]},"mensual")'
                        f'+SUMIFS({B["segundos"]},{B["mejora"]},{q},{B["periodicidad"]},"anual")*{F["anual"]})/60', fmt="0.0")
        celda(x, i, 12, m["adicional"], fmt="0", entrada=True)
        celda(x, i, 13, m["pct"], fmt="0%", entrada=True)
        celda(x, i, 14, f"=(K{i}+L{i})*M{i}", fmt="0.0")
        celda(x, i, 15, f"=N{i}*INDEX({rango_roles[1]},MATCH(G{i},{rango_roles[0]},0))/60", fmt="0.0")
        celda(x, i, 16, f"=IF(N{i}>={ref['umbral_a5']},5,IF(N{i}>={ref['umbral_a4']},4,IF(N{i}>={ref['umbral_a3']},3,IF(N{i}>={ref['umbral_a2']},2,1))))", fmt="0")
        for c, k in ((17, "riesgo"), (18, "frecuencia"), (20, "esfuerzo")):
            celda(x, i, c, m[k], fmt="0", entrada=True)
            dv.add(x.cell(row=i, column=c))
        celda(x, i, 19, f"=({ref['peso_ahorro']}*P{i}+{ref['peso_riesgo']}*Q{i}+{ref['peso_frecuencia']}*R{i})"
                        f"/({ref['peso_ahorro']}+{ref['peso_riesgo']}+{ref['peso_frecuencia']})", fmt="0.00")
        celda(x, i, 21, f"=CHOOSE(T{i},{ref['factor_e1']},{ref['factor_e2']},{ref['factor_e3']},{ref['factor_e4']},{ref['factor_e5']})", fmt="0.00")
        celda(x, i, 22, f"=ROUND(S{i}*U{i},4)", fmt="0.00", negrita=True)
        celda(x, i, 23, f'=IF(V{i}>={ref["corte_p1"]},"P1",IF(V{i}>={ref["corte_p2"]},"P2","P3"))', negrita=True)
        celda(x, i, 24, f"=RANK(V{i},$V${n0}:$V${n1})+COUNTIF($V${n0}:V{i},V{i})-1", fmt="0")
        celda(x, i, 25, m["nota"], envolver=True)
        celda(x, i, 26, f'=SUMIFS({B["segundos"]},{B["mejora"]},{q},{B["periodicidad"]},"alta")/60*M{i}', fmt="0.0")
        x.row_dimensions[i].height = 120
    tm = n1 + 1
    celda(x, tm, 3, "Total (sin MA-10 y MA-11, fuera de alcance hoy)", negrita=True)
    celda(x, tm, 14, f'=SUM(N{n0}:N{n1})-SUMIFS(N{n0}:N{n1},I{n0}:I{n1},"Fuera de alcance hoy")', fmt="0.0", negrita=True)
    celda(x, tm + 1, 3, "Total con MA-10 y MA-11", negrita=True)
    celda(x, tm + 1, 14, f"=SUM(N{n0}:N{n1})", fmt="0.0", negrita=True)
    x.freeze_panes = "D5"
    x.auto_filter.ref = f"A4:Z{n1}"

    # ── Ahorro por rol (resumen)
    r = wb.create_sheet("Ahorro por rol", 2)
    titulo(r, "Ahorro estimado por rol en un mes estable", "Fórmulas sobre «Mejoras» y «Tiempo por rol»")
    encabezado(r, 4, ["Rol", "Mes estable simulado (min/RFC)", "Volumen real adicional estimado (min/RFC)", "Mes de referencia (min/RFC)",
                      "Ahorro P1 (min/RFC)", "Ahorro P1+P2 (min/RFC)", "Ahorro de todo lo que está en alcance (min/RFC)",
                      "% del mes de referencia que libera P1+P2", "Horas/mes por persona que libera P1+P2"], [12, 16, 18, 16, 14, 16, 20, 18, 18])
    rng = {c: f"Mejoras!${c}${n0}:${c}${n1}" for c in ("G", "I", "L", "N", "W")}
    for i, rol in enumerate(["auxiliar", "contador", "fiscalista"], 5):
        q = f'"{rol}"'
        celda(r, i, 1, rol)
        celda(r, i, 2, f"=INDEX('Tiempo por rol'!$F$5:$F$8,MATCH(A{i},'Tiempo por rol'!$A$5:$A$8,0))", fmt="0.0", verde=True)
        celda(r, i, 3, f"=SUMIFS({rng['L']},{rng['G']},{q})", fmt="0.0", verde=True)
        celda(r, i, 4, f"=B{i}+C{i}", fmt="0.0")
        celda(r, i, 5, f'=SUMIFS({rng["N"]},{rng["G"]},{q},{rng["W"]},"P1",{rng["I"]},"<>Fuera de alcance hoy")', fmt="0.0")
        celda(r, i, 6, f'=E{i}+SUMIFS({rng["N"]},{rng["G"]},{q},{rng["W"]},"P2",{rng["I"]},"<>Fuera de alcance hoy")', fmt="0.0")
        celda(r, i, 7, f'=SUMIFS({rng["N"]},{rng["G"]},{q},{rng["I"]},"<>Fuera de alcance hoy")', fmt="0.0")
        celda(r, i, 8, f"=IF(D{i}=0,0,F{i}/D{i})", fmt="0%")
        celda(r, i, 9, f"=F{i}*INDEX({rango_roles[1]},MATCH(A{i},{rango_roles[0]},0))/60", fmt="0.0")
    r.cell(row=9, column=1, value="El ahorro de una mejora se atribuye al rol que más lo siente; parte del ahorro del auxiliar libera también "
                                  "revisión del contador. El «volumen real adicional» son minutos que la simulación no reproduce (cliente sin "
                                  "layout, más comisiones, más vales…): están explicados mejora por mejora en «Mejoras».").font = fnt(size=9, color="444444")

    # ── Prellenado del layout
    lp = wb.create_sheet("Prellenado layout")
    titulo(lp, "¿Cuántos movimientos acertaría un prellenado determinista del layout?",
           "Medido en la simulación antes de recibir el layout de la tesorería: candidatos del sistema (importe exacto) y nombre del SPEI")
    encabezado(lp, 4, ["Resultado del candidato", "Movimientos", "%"], [62, 14, 10])
    cand = medidas["medidas"].get("candidatos", {}).get("total", {})
    orden_c = sorted(cand.items(), key=lambda kv: -kv[1])
    for i, (k, v) in enumerate(orden_c, 5):
        celda(lp, i, 1, k)
        celda(lp, i, 2, v, fmt="0", entrada=True)
        celda(lp, i, 3, f"=IF($B${5 + len(orden_c)}=0,0,B{i}/$B${5 + len(orden_c)})", fmt="0.0%")
    tl = 5 + len(orden_c)
    celda(lp, tl, 1, "Total", negrita=True)
    celda(lp, tl, 2, f"=SUM(B5:B{tl - 1})", fmt="0", negrita=True)
    celda(lp, tl, 3, f"=SUM(C5:C{tl - 1})", fmt="0.0%", negrita=True)
    lp.cell(row=tl + 2, column=1, value="Los conceptos del SPEI del laboratorio traen el nombre completo del tercero; un banco real lo trunca o abrevia. "
                                        "Aun así, el importe con centavos suele ser único: el prellenado propone y el cliente confirma (M23).").font = fnt(size=9, color="444444")

    # ── IA
    ia = wb.create_sheet("IA")
    titulo(ia, "Agentes de IA: qué hicieron en la simulación y qué se propone",
           "La IA se encendió sólo después de cerrar el mes, en observación y con el proveedor simulado: el resultado determinista fue el mismo")
    encabezado(ia, 4, ["Agente", "Qué hace", "Modo hoy", "Qué vio en enero", "Propuesta"], [14, 34, 14, 52, 80])
    vistos = medidas["medidas"].get("ia", {}).get("por_agente", {})
    for i, (a, que, modo, vio, prop) in enumerate(AGENTES, 5):
        conteo = vistos.get(a)
        for j, v in enumerate([a, que, modo, vio + (f" · {conteo}" if conteo else ""), prop], 1):
            celda(ia, i, j, v, envolver=True, negrita=j == 1)
        ia.row_dimensions[i].height = 48

    # ── No recomendadas
    nr = wb.create_sheet("No recomendadas")
    titulo(nr, "Automatizaciones que ahorrarían tiempo pero chocan con la biblia", "Se proponen en su lugar las alternativas de la última columna")
    encabezado(nr, 4, ["Idea", "Por qué tienta", "Con qué regla choca", "Alternativa compatible"], [40, 45, 60, 55])
    for i, fila in enumerate(NO_RECOMENDADAS, 5):
        for j, v in enumerate(fila, 1):
            celda(nr, i, j, v, envolver=True, negrita=j == 1)
        nr.row_dimensions[i].height = 45

    # ── Hallazgos de la simulación
    hz = wb.create_sheet("Hallazgos")
    titulo(hz, "Comprobaciones y hallazgos de la simulación")
    encabezado(hz, 3, ["Tipo", "Qué", "Resultado o dato"], [16, 70, 90])
    i = 4
    for c in medidas["comprobaciones"]:
        for j, v in enumerate(["Comprobación " + ("✓" if c["ok"] else "✗"), c["que"], str(c.get("dato", ""))], 1):
            celda(hz, i, j, v, envolver=True)
        i += 1
    for hh in medidas["hallazgos"]:
        for j, v in enumerate(["Hallazgo", hh["texto"], hh.get("dato", "")], 1):
            celda(hz, i, j, v, envolver=True)
        i += 1
    for clase, d in (medidas["medidas"].get("fiscal") or {}).items():
        for f in d.get("faltantes", []):
            for j, v in enumerate([f"Fiscal · {clase}", f[1], f"Clave {f[0]} · opciones: {' / '.join(f[2]) or '—'}"], 1):
                celda(hz, i, j, v, envolver=True)
            i += 1
    for f in (medidas["medidas"].get("diot") or {}).get("faltantes", []):
        for j, v in enumerate(["DIOT", f[1], f"Clave {f[0]}"], 1):
            celda(hz, i, j, v, envolver=True)
        i += 1
    for c in (medidas["medidas"].get("lista_cierre") or {}).get("controles", []):
        if c["categoria"] != "ok":
            for j, v in enumerate([f"Cierre · {c['categoria']}", c["control"], c["resultado"]], 1):
                celda(hz, i, j, v, envolver=True)
            i += 1

    for hoja_ in wb.worksheets:
        hoja_.sheet_view.zoomScale = 90
        hoja_.page_setup.orientation = "landscape"
        hoja_.sheet_properties.pageSetUpPr.fitToPage = True
        hoja_.page_setup.fitToWidth, hoja_.page_setup.fitToHeight = 1, 0
    destino = SALIDA.parent / "Matriz_mejoras_automatizacion.xlsx" if SALIDA.name == "salida" else SALIDA / "Matriz_mejoras_automatizacion.xlsx"
    wb.save(destino)
    return destino, (n0, n1)


def main():
    filas, medidas = leer()
    sup = {k: v for k, _, v, _, _ in SUPUESTOS}
    mejoras = calcular(filas, sup)
    por_rol, por_modulo = tiempos(filas, sup)
    destino, _ = escribir(filas, medidas, sup)
    sin_atribuir = sum(r["segundos"] for r in filas if not r["mejora"]) / 60
    resumen = dict(
        supuestos=sup, por_rol=por_rol,
        por_modulo=[dict(rol=k[0], modulo=k[1], dentro=k[2], minutos=round(v, 2)) for k, v in sorted(por_modulo.items(), key=lambda kv: -kv[1])],
        mejoras=[{k: m[k] for k in ("id", "rama", "titulo", "rol", "compat", "base", "adicional", "pct", "ahorro", "ahorro_alta", "horas_persona", "p_ahorro",
                                    "riesgo", "frecuencia", "esfuerzo", "importancia", "prioridad", "clase", "orden")} for m in mejoras],
        minutos_sin_atribuir=round(sin_atribuir, 2),
        candidatos=medidas["medidas"].get("candidatos", {}).get("total", {}),
        ia=medidas["medidas"].get("ia", {}).get("por_agente", {}),
    )
    destino_json = destino.parent / "resumen_analisis.json"
    destino_json.write_text(json.dumps(resumen, ensure_ascii=False, indent=1), encoding="utf8")
    print(f"Escrito {destino} y {destino_json}")
    for m in sorted(mejoras, key=lambda x: x["orden"]):
        print(f"{m['orden']:2} {m['id']} {m['clase']} prio {m['prioridad']:.2f} imp {m['importancia']:.2f} ahorro {m['ahorro']:6.1f} min/RFC "
              f"({m['horas_persona']:5.1f} h/persona) base {m['base']:6.1f}  {m['titulo'][:60]}")
    for rol, d in por_rol.items():
        print(rol, d)


if __name__ == "__main__":
    main()
