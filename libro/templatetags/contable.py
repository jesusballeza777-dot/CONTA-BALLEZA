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
