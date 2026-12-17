"""Estado de arranque de la grabación · Mantenimiento Industrial Cumbres, diciembre V4, fecha operativa 15/01/2027.

Reutiliza la demostración F09 sin cambiar el producto: diciembre V4 validado, el fiscalista asignado y los 12 parámetros fiscales
firmados; se detiene antes de su paso 3. Queda: papel de IVA «listo» sin revisar, cierre sin liberar, IA apagada. El socio da
acceso al portal del dueño a «dueno_cumbres» (contraseña de demostración portal-demo-2027) con el mecanismo del despacho (dar_acceso_dueno).

Uso: DB_NAME=grab_cierre … python manage.py shell -c "exec(open('artifacts/capacitacion/montaje/preparar_cumbres.py').read())"
"""
from django.conf import settings
from django.test import override_settings

from despacho.servicios import dar_acceso_dueno
from libro.management.commands.demo_f09 import HOY, Command as F09

assert settings.DATABASES["default"]["NAME"].startswith("grab_"), "Sólo contra una base de grabación (grab_*)"


class Alto(Exception):
    pass


class Prep(F09):
    def titulo(self, t):
        if t.startswith("3 ·"):
            raise Alto(t)
        return super().titulo(t)


c = Prep()
c.resultados = []
with override_settings(FECHA_OPERATIVA=HOY, IA_PROVEEDOR="ninguno"):
    try:
        c.recorrido()
    except Alto:
        pass
    dar_acceso_dueno(c.mic, "dueno_cumbres", "portal-demo-2027", c.u["francisco"])
print("Listo · comprobaciones previas:", sum(c.resultados), "de", len(c.resultados))
