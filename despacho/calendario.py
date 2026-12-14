"""F02 · Días hábiles (biblia §5.3). Inhábil = sábado, domingo o feriado bancario del calendario común.

Los feriados viven en la tabla `DiaInhabil` con su fuente (regla 9). La siembra inicial sigue la regla general de
las disposiciones de la CNBV sobre los días en que las entidades financieras cierran, y queda «preliminar» hasta
cotejarla con la publicación anual en el DOF. Un año sin feriados cargados se avisa: «lo que falta se ve».
"""
from datetime import date, timedelta

from .models import DiaInhabil

FUENTE = ("Regla general de las disposiciones de la CNBV sobre días inhábiles bancarios; "
          "pendiente de cotejar con la publicación anual en el DOF")
ANIOS_SEMBRADOS = (2025, 2026, 2027)


def _pascua(anio):
    """Domingo de Pascua (calendario gregoriano, algoritmo de Meeus/Jones/Butcher)."""
    a, b, c = anio % 19, anio // 100, anio % 100
    d, e = b // 4, b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = c // 4, c % 4
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    mes = (h + l - 7 * m + 114) // 31
    dia = (h + l - 7 * m + 114) % 31 + 1
    return date(anio, mes, dia)


def _lunes(anio, mes, n):
    d = date(anio, mes, 1)
    d += timedelta(days=(7 - d.weekday()) % 7)
    return d + timedelta(weeks=n - 1)


def feriados_regla_general(anio):
    pascua = _pascua(anio)
    return [
        (date(anio, 1, 1), "Año Nuevo"),
        (_lunes(anio, 2, 1), "Día de la Constitución (primer lunes de febrero)"),
        (_lunes(anio, 3, 3), "Natalicio de Benito Juárez (tercer lunes de marzo)"),
        (pascua - timedelta(days=3), "Jueves Santo"),
        (pascua - timedelta(days=2), "Viernes Santo"),
        (date(anio, 5, 1), "Día del Trabajo"),
        (date(anio, 9, 16), "Día de la Independencia"),
        (date(anio, 11, 2), "Día de Muertos"),
        (_lunes(anio, 11, 3), "Revolución Mexicana (tercer lunes de noviembre)"),
        (date(anio, 12, 12), "Día del Empleado Bancario"),
        (date(anio, 12, 25), "Navidad"),
    ]


def sembrar(anios=ANIOS_SEMBRADOS):
    """Idempotente: agrega los feriados que falten; no toca los que ya existen (pudo corregirlos una persona)."""
    nuevos = 0
    for anio in anios:
        for fecha, motivo in feriados_regla_general(anio):
            _, creado = DiaInhabil.objects.get_or_create(fecha=fecha, defaults={"motivo": motivo, "fuente": FUENTE, "estado": "preliminar"})
            nuevos += creado
    return nuevos


def feriados(desde, hasta):
    return {d.fecha: d for d in DiaInhabil.objects.filter(fecha__range=(desde, hasta))}


def motivo_inhabil(fecha, tabla=None):
    """Texto del motivo si el día es inhábil; None si es hábil."""
    if fecha.weekday() == 5:
        return "Sábado"
    if fecha.weekday() == 6:
        return "Domingo"
    f = tabla.get(fecha) if tabla is not None else DiaInhabil.objects.filter(fecha=fecha).first()
    return f.motivo if f else None


def es_habil(fecha, tabla=None):
    return motivo_inhabil(fecha, tabla) is None


def habil_anterior(fecha):
    """D−1 hábil: el último día hábil anterior a `fecha`."""
    d = fecha - timedelta(days=1)
    tabla = feriados(fecha - timedelta(days=40), fecha)
    while not es_habil(d, tabla):
        d -= timedelta(days=1)
    return d


def habil_siguiente(fecha):
    """D+1 hábil: el primer día hábil posterior a `fecha`."""
    d = fecha + timedelta(days=1)
    tabla = feriados(fecha, fecha + timedelta(days=40))
    while not es_habil(d, tabla):
        d += timedelta(days=1)
    return d


def anio_cargado(anio):
    return DiaInhabil.objects.filter(fecha__year=anio).exists()
