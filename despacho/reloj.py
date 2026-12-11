"""Fecha operativa del despacho (D). Por omisión es hoy en la zona de Monterrey.

`FECHA_OPERATIVA` (variable de entorno DESPACHO_HOY=AAAA-MM-DD) la fija para demostraciones y pruebas, de modo que
«fecha esperada» y «Sin datos» no dependan del día en que se corre la demo.
"""
from datetime import date

from django.conf import settings
from django.utils import timezone


def hoy():
    fija = getattr(settings, "FECHA_OPERATIVA", None)
    if fija:
        return fija if isinstance(fija, date) else date.fromisoformat(str(fija))
    return timezone.localdate()
