"""F15.5 · MA-15 · Hoja de captura de la declaración y lectura del acuse.

    hoja(clase, periodo)          → las cifras del papel REVISADO (la versión congelada, no un cálculo nuevo) en el orden en
                                    que se teclean en el formulario de la declaración provisional, con sus cuadres. Sale en
                                    pantalla, Excel y PDF por `exportar.py`. Sin papel revisado no hay hoja.
    leer_acuse(texto)             → reglas primero (`pypdf` + expresiones para número de operación, fecha, periodo, concepto e
                                    importe); si no leen, el buzón manda el PDF a AG-11 `acuse_sat` (con la IA encendida).
    cotejar(datos)                → contra la hoja del papel revisado: concepto → papel, ejercicio y mes → periodo, importe =
                                    cantidad a pagar de la hoja, fecha posterior al periodo y no posterior a hoy.
    registrar_desde_insumo(...)   → sólo si coincide, prellena `fiscal.registrar_acuse()` y lo registra con la persona que lo
                                    confirma (DEC-40 intacto). Si no coincide: aviso con las diferencias y ningún registro.

Nada se presenta desde la aplicación: el acuse es la constancia de lo que una persona presentó fuera (regla 10).
El texto del acuse es dato, nunca instrucción.
"""
import re
import unicodedata
from datetime import date
from decimal import Decimal, InvalidOperation

from despacho import reloj
from despacho.bitacora import registrar, transaccion_empresa
from despacho.contexto import actual

from . import fiscal
from .contabilidad import fm, nombre_periodo
from .fiscal import CLASES, ErrorFiscal
from .models import AcuseFiscal, Insumo

CERO = Decimal("0.00")
MESES = ("enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre", "octubre", "noviembre", "diciembre")
# El orden de captura del formulario de la declaración provisional (sintético: se coteja contra el formulario vigente del SAT
# antes de usarse con un cliente). Es el ORDEN de los campos, no una tasa ni un tope: las cifras salen del papel revisado.
FUENTE_ORDEN = "Orden de captura del formulario de declaración provisional o definitiva de impuestos federales (por cotejar con el vigente)"


def _s(x):
    return f"{Decimal(x):.2f}" if x is not None else None


def _d(x):
    return Decimal(str(x)) if x not in (None, "") else None


# ══════════════════════════════════════════════════════════════════════════════ La hoja de captura
def _renglones_iva(p):
    c = p["cifras"]
    filas = p.get("filas") or []
    tras = [f for f in filas if f.get("lado") == "trasladado"]
    acr = [f for f in filas if f.get("lado") == "acreditable"]
    def base(fs, lado):
        # Un renglón sin base (póliza sin documento de cartera) no permite saber el valor de los actos: no se deduce del IVA
        # con la tasa general (podría ser tasa 0 o exento); sale «sin cifra» y dice cuántos renglones la detienen (regla 7).
        sin = [f for f in fs if f.get("base") in (None, "")]
        if sin:
            return None, (f"Σ base de los renglones «{lado}» del papel: {len(sin)} renglón(es) sin base "
                          f"({', '.join(str(f.get('folio') or '—') for f in sin[:4])}); se captura con su soporte")
        return sum((Decimal(f["base"]) for f in fs), CERO), f"Σ base de los renglones «{lado}» del papel"
    cobrado, acreditable = Decimal(c["cobrado"]), Decimal(c["acreditable"])
    cargo, favor = max(cobrado - acreditable, CERO), max(acreditable - cobrado, CERO)
    renglones = [("Valor de los actos o actividades gravados cobrados en el periodo", *base(tras, "trasladado")),
                 ("IVA cobrado del periodo", cobrado, "cifra «cobrado» del papel"),
                 ("Valor de los actos o actividades pagados por los que se acredita IVA", *base(acr, "acreditable")),
                 ("IVA acreditable del periodo", acreditable, "pagado − diferido (DEC-11) − comisiones no acreditadas (D-08)"),
                 ("Cantidad a cargo", cargo, "IVA cobrado − IVA acreditable, si es positivo"),
                 ("Saldo a favor", favor, "IVA acreditable − IVA cobrado, si es positivo"),
                 # Auditoría F15 · el papel de IVA no lleva estas dos cifras: salen «sin cifra» y se capturan con su soporte; si
                 # existen, la cantidad a pagar del formulario baja y el acuse no coincide con la hoja (no se registra solo).
                 ("IVA retenido a la empresa por sus clientes (art. 5-D LIVA)", None, "no está en el papel: constancias de retención"),
                 ("Saldo a favor de periodos anteriores que se acredita (art. 6 LIVA)", None, "no está en el papel: declaraciones anteriores"),
                 ("Cantidad a pagar", cargo, "cantidad a cargo, antes de los dos renglones anteriores")]
    cuadres = [("Cantidad a cargo − saldo a favor = IVA a cargo con lo diferido del papel", cargo - favor, Decimal(c["a_cargo_con_diferido"])),
               ("IVA acreditable = pagado − diferido − comisiones no acreditadas", acreditable,
                Decimal(c["pagado"]) - Decimal(c["diferido"]) - Decimal(c.get("comisiones_no_acreditadas") or "0"))]
    return renglones, cuadres, cargo


def _renglones_retenciones(p):
    c = p["cifras"]
    cuentas = c.get("cuentas") or {}
    renglones = []
    for k in sorted(cuentas):
        if k.startswith("practicadas_"):
            v = cuentas[k]
            renglones.append((f"{v['impuesto']} retenido a terceros en el mes (cuenta {v['cuenta']})", Decimal(v["del_mes"]), "aumento del mes en la cuenta"))
    total = Decimal(c["practicadas_del_mes"])
    renglones.append(("Total de retenciones a enterar", total, "Σ de las retenciones practicadas del mes"))
    cuadres = [("Σ por impuesto = total del papel", sum((r[1] for r in renglones[:-1]), CERO), total)]
    return renglones, cuadres, total


def _renglones_isr(p):
    c = p["cifras"]
    a_pagar = _d(c.get("a_pagar"))
    causado, base = _d(c.get("causado")), _d(c.get("base"))
    pagos, retenido = Decimal(c["pagos_anteriores"]), Decimal(c["retenido"])
    if c.get("metodo") == "coeficiente":
        renglones = [("Ingresos nominales del mes", _d(c["ingresos_mes"]), "rubro «Ventas netas» del mes"),
                     ("Ingresos nominales acumulados del ejercicio", _d(c["ingresos"]), "rubro «Ventas netas» del ejercicio"),
                     ("Coeficiente de utilidad", None if c.get("coeficiente") is None else Decimal(str(c["coeficiente"])), "parámetro firmado"),
                     ("Utilidad fiscal estimada", _d(c.get("utilidad_estimada")), "ingresos acumulados × coeficiente"),
                     ("Pérdidas fiscales de ejercicios anteriores aplicadas", _d(c.get("perdidas")), "parámetro firmado")]
    else:
        renglones = [("Ingresos cobrados", _d(c.get("ingresos_cobrados")), "cobros aplicados a documentos"),
                     ("Deducciones pagadas", _d(c.get("deducciones_pagadas")), "pagos aplicados a documentos")]
    renglones += [("Base del pago provisional", base, "del cálculo elegido en el papel"),
                  ("ISR causado", causado, "base × tasa firmada"),
                  ("Pagos provisionales efectuados con anterioridad", pagos, "acuses registrados del ejercicio"),
                  ("ISR retenido al contribuyente", retenido, "cuenta de ISR retenido por clientes"),
                  ("ISR a cargo · cantidad a pagar", a_pagar, "causado − pagos anteriores − retenido, si es positivo")]
    cuadres = []
    if causado is not None and a_pagar is not None:
        cuadres.append(("Causado − pagos anteriores − retenido = ISR a cargo", max(causado - pagos - retenido, CERO), a_pagar))
    return renglones, cuadres, a_pagar


RENGLONES = {"iva": _renglones_iva, "retenciones": _renglones_retenciones, "isr": _renglones_isr}


def hoja_de(p):
    """La hoja de un papel congelado (`PapelFiscal`). dict(renglones, cuadres, a_pagar, version, hash)."""
    renglones, cuadres, a_pagar = RENGLONES[p.clase](p.contenido)
    cuadres = [dict(texto=t, hoja=_s(a), papel=_s(b), cuadra=a == b) for t, a, b in cuadres]
    return dict(clase=p.clase, periodo=p.periodo, version=p.version, hash=p.hash, estado=p.estado, a_pagar=a_pagar,
                renglones=[dict(n=i, concepto=t, importe=v, origen=o) for i, (t, v, o) in enumerate(renglones, 1)], cuadres=cuadres,
                cuadra=all(x["cuadra"] for x in cuadres), por_capturar=[r[0] for r in renglones if r[1] is None])


def hoja(clase, periodo):
    if clase not in CLASES:
        raise ErrorFiscal("FIS-CLASE", "El papel es de IVA, de retenciones o de ISR.")
    p = fiscal.vigente(clase, periodo)
    if p is None:
        raise ErrorFiscal("FIS-HOJA", f"La hoja de captura sale del papel revisado: {CLASES[clase]} de {nombre_periodo(periodo)} aún no lo está.")
    if not fiscal.integro(p):
        raise ErrorFiscal("FIS-HOJA", f"El papel {CLASES[clase]} v{p.version} no coincide con su huella: no se usa.")
    return hoja_de(p)


def reporte(clase, periodo):
    """La hoja como `Reporte` para exportarla a Excel y PDF con RFC, razón social, periodo, versión y fecha (F11)."""
    from .reportes import Col, Reporte
    from .consultas import limites
    h = hoja(clase, periodo)
    _, fin = limites(periodo)
    r = Reporte(clave=f"hoja_{clase}", titulo=f"Hoja de captura · {CLASES[clase]}", iva="", periodo=periodo, corte=fin,
                columnas=[Col("n", "Renglón", "entero"), Col("concepto", "Campo del formulario"), Col("importe", "Importe", "importe"),
                          Col("origen", "De dónde sale")],
                filas=[dict(n=x["n"], concepto=x["concepto"], importe=x["importe"], origen=x["origen"]) for x in h["renglones"]],
                version=f"Papel revisado v{h['version']} · huella {h['hash'][:16]}")
    r.contraste = [dict(texto=c["texto"], reporte=Decimal(c["hoja"]), mayor=Decimal(c["papel"]), cuadra=c["cuadra"]) for c in h["cuadres"]]
    r.notas = [FUENTE_ORDEN + ".", "La aplicación no presenta la declaración: la teclea una persona en el portal del SAT."]
    if h["por_capturar"]:
        r.avisos = [f"Sin cifra en el papel: {', '.join(h['por_capturar'])}. Se captura a mano con su soporte."]
    return r


# ══════════════════════════════════════════════════════════════════════════════ Lectura del acuse
def _norm(t):
    t = unicodedata.normalize("NFKD", str(t or "")).encode("ascii", "ignore").decode()
    return " ".join(t.split())


PATRONES = {
    "folio": r"(?:numero\s+de\s+operacion|no\.?\s+de\s+operacion|folio(?:\s+de\s+la\s+declaracion)?)\s*:?\s*([A-Za-z0-9-]{6,40})",
    "fecha": r"fecha\s+(?:y\s+hora\s+)?de\s+presentacion\s*:?\s*(\d{4}-\d{2}-\d{2}|\d{2}/\d{2}/\d{4})",
    "ejercicio": r"ejercicio\s*:?\s*(\d{4})",
    "periodo": r"periodo\s*:?\s*(" + "|".join(MESES) + r")",
    "impuesto": r"concepto\s*:?\s*(.+?)(?:\s+·|\s+tipo\b|$)",
    "tipo_declaracion": r"tipo\s*(?:de\s+declaracion)?\s*:?\s*(normal|complementaria)",
    "rfc": r"\brfc\s*:?\s*([A-Z&]{3,4}[0-9]{6}[A-Z0-9]{3})\b",
    "importe": r"(?:importe\s+a\s+cargo|total\s+a\s+pagar|cantidad\s+a\s+pagar|importe\s+pagado)\s*:?\s*\$?\s*([\d,]+\.\d{2})",
}


OPCIONALES = ("tipo_declaracion", "rfc")      # sin ellos se lee, pero el cotejo no coincide sin el RFC de la empresa


def leer_acuse(texto):
    """Reglas sobre el texto del PDF. Devuelve los datos (como los de AG-11 `acuse_sat`) o None si alguna falta."""
    t = _norm(texto)
    datos = {}
    for k, pat in PATRONES.items():
        m = re.search(pat, t, re.IGNORECASE | re.MULTILINE)
        if m is None and k not in OPCIONALES:
            return None
        datos[k] = m.group(1).strip() if m else ""
    f = datos["fecha"]
    try:
        datos["fecha"] = (date.fromisoformat(f) if "-" in f else date(int(f[6:]), int(f[3:5]), int(f[:2]))).isoformat()
        importe = Decimal(datos["importe"].replace(",", ""))
    except (ValueError, InvalidOperation):
        return None
    datos.update(importe=f"{importe:.2f}", periodo=datos["periodo"].capitalize(), impuesto=datos["impuesto"][:60],
                 tipo_declaracion=datos["tipo_declaracion"].capitalize(), rfc=datos["rfc"].upper())
    return datos


def rfc_de_texto(texto):
    """El RFC del contribuyente que muestra el acuse, leído del texto del PDF (para la lectura de AG-11, en el servidor)."""
    m = re.search(PATRONES["rfc"], _norm(texto), re.IGNORECASE)
    return m.group(1).upper() if m else ""


def leer_pdf(contenido):
    from .lector import texto_pdf
    return leer_acuse(texto_pdf(contenido))


def clase_de(impuesto):
    """Por palabra completa: «iva» dentro de «definitiva» o «privada» no es IVA (auditoría F15)."""
    t = _norm(impuesto).lower()
    if re.search(r"\bretenci(?:on|ones)\b", t):
        return "retenciones"
    if re.search(r"\biva\b", t):
        return "iva"
    if re.search(r"\bisr\b", t):
        return "isr"
    return None


def cotejar(datos):
    """El acuse contra la hoja del papel revisado. dict(clase, periodo, coincide, diferencias, a_pagar, version)."""
    clase = clase_de(datos.get("impuesto"))
    out = dict(clase=clase, periodo=None, coincide=False, diferencias=[], a_pagar=None, version=None)
    try:
        mes = MESES.index(_norm(datos.get("periodo")).lower()) + 1
        anio = int(str(datos.get("ejercicio")))
        fecha = date.fromisoformat(str(datos.get("fecha")))
        importe = Decimal(str(datos.get("importe")))
    except (ValueError, InvalidOperation, TypeError):
        out["diferencias"].append("El acuse no trae completos su ejercicio, periodo, fecha o importe.")
        return out
    periodo = f"{anio}-{mes:02d}"
    out["periodo"] = periodo
    if clase is None:
        out["diferencias"].append(f"El concepto «{_norm(datos.get('impuesto'))[:40]}» no es IVA, retenciones ni ISR.")
        return out
    # Auditoría F15 · el acuse debe ser de ESTA empresa y de una declaración normal: un acuse ajeno o una complementaria no
    # se registran solos (la complementaria declara una diferencia, no la cantidad de la hoja).
    rfc = str(datos.get("rfc") or "").strip().upper()
    propio = actual().empresa.rfc
    if not rfc:
        out["diferencias"].append(f"El acuse no muestra el RFC del contribuyente: no consta que sea de {propio}.")
    elif rfc != propio:
        out["diferencias"].append(f"El acuse es del RFC {rfc}, no de {propio}.")
    if _norm(datos.get("tipo_declaracion")).lower().startswith("complementaria"):
        out["diferencias"].append("Es una declaración complementaria: su importe es una diferencia, no la cantidad de la hoja. Se registra "
                                  "con el acuse manual y su soporte.")
    p = fiscal.vigente(clase, periodo)
    if p is None or not fiscal.integro(p):
        out["diferencias"].append(f"No hay papel revisado de {CLASES[clase]} de {nombre_periodo(periodo)}: se revisa antes de registrar su acuse.")
        return out
    h = hoja_de(p)
    out.update(a_pagar=_s(h["a_pagar"]), version=p.version)
    favor = next((r["importe"] for r in h["renglones"] if r["concepto"] == "Saldo a favor"), None)
    if h["a_pagar"] == 0 and importe == 0 and favor:
        # 0.00 = 0.00 no prueba nada cuando la hoja trae saldo a favor: ese saldo lo coteja una persona con el acuse.
        out["diferencias"].append(f"La hoja tiene saldo a favor de {fm(favor)} y el acuse, cantidad a pagar 0.00: el saldo a favor se coteja "
                                  "a mano antes de registrar.")
    if h["a_pagar"] is None or importe != h["a_pagar"]:
        out["diferencias"].append(f"Importe del acuse {fm(importe)}; la hoja de captura del papel v{p.version} dice "
                                  f"{fm(h['a_pagar']) if h['a_pagar'] is not None else 'sin cifra'}.")
    from .consultas import limites
    _, fin = limites(periodo)
    if fecha <= fin:
        out["diferencias"].append(f"La fecha de presentación ({fecha:%d/%m/%Y}) no es posterior al periodo declarado.")
    if fecha > reloj.hoy():
        out["diferencias"].append(f"La fecha de presentación ({fecha:%d/%m/%Y}) es posterior a hoy.")
    if p.estado == "presentado":
        previo = AcuseFiscal.objects.filter(papel=p).first()
        if previo is not None and previo.numero_operacion != datos.get("folio"):
            out["diferencias"].append(f"El papel v{p.version} ya tiene su acuse ({previo.numero_operacion}).")
    out["coincide"] = not out["diferencias"]
    return out


def acuses_leidos(periodo=None):
    """Los acuses que llegaron por el buzón y se leyeron (por reglas o con la lectura de AG-11 que una persona confirmó), aún
    sin registrar, cada uno con su cotejo de hoy."""
    registrados = set(AcuseFiscal.objects.exclude(fuente__isnull=True).values_list("fuente_id", flat=True))
    out = []
    for i in Insumo.objects.filter(tipo="acuse_sat", estado="procesado").select_related("fuente").order_by("-id")[:50]:
        datos = (i.resultado or {}).get("datos")
        if not datos or i.fuente_id in registrados:
            continue
        c = cotejar(datos)
        if periodo is None or c["periodo"] == periodo:
            out.append(dict(insumo=i, datos=datos, cotejo=c, lectura=(i.resultado or {}).get("lectura", "")))
    return out


def registrar_desde_insumo(insumo_id, presento):
    """La persona confirma el acuse leído: sólo si coincide con la hoja del papel revisado se registra (prellenado)."""
    fiscal.exigir_acuse()
    i = Insumo.objects.select_related("fuente").filter(pk=insumo_id, tipo="acuse_sat", estado="procesado").first()
    if i is None or not (i.resultado or {}).get("datos"):
        raise ErrorFiscal("FIS-ACUSE", "Ese acuse no se ha leído en el buzón de esta empresa.")
    datos = i.resultado["datos"]
    c = cotejar(datos)
    if not c["coincide"]:
        _aviso(i, c)
        raise ErrorFiscal("FIS-COTEJO", "El acuse no coincide con el papel revisado: " + " ".join(c["diferencias"]) + " No se registró nada.")
    return fiscal.registrar_acuse(c["clase"], c["periodo"], datos["folio"], date.fromisoformat(datos["fecha"]), presento, datos["importe"], i.fuente)


@transaccion_empresa
def _aviso(insumo, c):
    registrar("ACUSE_NO_COINCIDE", {"insumo": insumo.id, "clase": c["clase"], "periodo": c["periodo"], "diferencias": c["diferencias"][:5],
                                    "usuario": actual().nombre_usuario})
