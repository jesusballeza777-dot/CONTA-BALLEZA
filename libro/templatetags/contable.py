"""Filtros de presentación de importes. Siempre Decimal; nunca float."""
from decimal import ROUND_HALF_UP, Decimal

from django import template

register = template.Library()
CENT = Decimal("0.01")


def _d(v):
    if v is None or v == "":
        return None
    try:
        return Decimal(str(v)).quantize(CENT, ROUND_HALF_UP)
    except Exception:
        return None


@register.filter
def dinero(v):
    """12000 → 12,000.00 · negativo entre paréntesis."""
    d = _d(v)
    if d is None:
        return ""
    s = f"{abs(d):,.2f}"
    return f"({s})" if d < 0 else s


@register.filter
def dinero_nz(v):
    """Como «dinero», pero en blanco cuando es cero (columnas Debe / Haber)."""
    d = _d(v)
    return "" if not d else dinero(d)


@register.filter
def saldo(v):
    """Saldo con su lado: 30,000.00 D · 30,000.00 A · 0.00."""
    d = _d(v)
    if d is None:
        return ""
    if d == 0:
        return "0.00"
    return f"{abs(d):,.2f} {'D' if d > 0 else 'A'}"


@register.filter
def naturaleza(clave):
    """Clave de la naturaleza de un movimiento bancario → su nombre (contrato §8.1)."""
    from libro.bancos import NATURALEZAS
    return NATURALEZAS.get(clave, clave or "")


# ── F04FX · dólares
@register.filter
def tc(v):
    """Tipo de cambio con al menos dos decimales y sin ceros de relleno: 17.700000 → 17.70."""
    if v in (None, ""):
        return ""
    texto = format(Decimal(v).normalize(), "f")
    entero, _, dec = texto.partition(".")
    return f"{entero}.{dec.ljust(2, '0')}"


@register.filter
def fuente_tc(clave):
    return {"FIX": "FIX publicado", "DOF": "DOF", "banco": "banco", "pactado": "pactado", "libros": "valor en libros"}.get(clave, clave or "")


@register.filter
def contable(v):
    """Importe con signo al estilo contable: los negativos entre paréntesis."""
    return dinero(v)


@register.filter
def abs_dinero(v):
    d = _d(v)
    return "" if d is None else dinero(abs(d))


@register.filter
def clase_flujo(clave):
    """Clave de la clase de flujo de una póliza → su nombre (F06 · RQ-34)."""
    from libro.estados import NOMBRE_CLASE
    return NOMBRE_CLASE.get(clave, clave)


@register.filter
def de(diccionario, clave):
    """Valor de una clave en un diccionario (o '' si no está): {{ cifras|de:"resultado" }}."""
    try:
        return diccionario.get(clave, "")
    except AttributeError:
        return ""


@register.filter
def fecha_iso(v):
    """«2026-12-05» → 05/12/2026 (las fechas de un papel congelado viajan como texto)."""
    try:
        a, m, d = str(v)[:10].split("-")
        return f"{d}/{m}/{a}"
    except ValueError:
        return v or ""


@register.filter
def decimal_corto(v):
    """0.200000 → 0.2 · 50000000.000000 → 50000000 (parámetros con seis decimales guardados)."""
    try:
        return format(Decimal(str(v)).normalize(), "f")
    except Exception:
        return ""


@register.filter
def envio_nombre(clase):
    """Clave de un archivo para el SAT → su nombre (F10)."""
    from libro.envios import CLASES
    return CLASES.get(clase, clase)
