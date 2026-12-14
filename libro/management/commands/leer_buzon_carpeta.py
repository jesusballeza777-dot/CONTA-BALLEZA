"""F13.2 · Lee una carpeta compartida: una subcarpeta por RFC; lo leído pasa a `procesados/AAAA-MM-DD/`.

    python manage.py leer_buzon_carpeta /ruta/al/buzon

Corre como el responsable del buzón de cada empresa (parámetro `buzon.responsable`). Sólo con la capacidad `buzon_carpeta`
encendida por el socio.
"""
from django.core.management.base import BaseCommand, CommandError

from despacho.capacidades import ErrorCapacidad
from libro import buzon, buzon_carpeta


class Command(BaseCommand):
    help = "Lee la carpeta del buzón (una subcarpeta por RFC) y registra cada archivo como insumo."

    def add_arguments(self, parser):
        parser.add_argument("directorio")

    def handle(self, *args, **o):
        try:
            resumen = buzon_carpeta.leer(o["directorio"])
        except (ErrorCapacidad, buzon.ErrorBuzon) as e:
            raise CommandError(str(e))
        if not resumen:
            self.stdout.write("Ninguna subcarpeta con el RFC de una empresa activa.")
        for rfc, r in resumen.items():
            if r["estado"] == "cancelada":
                self.stdout.write(f"{rfc}: sin responsable del buzón o sin permiso; {r.get('pendientes', 0)} archivo(s) se quedan sin leer (TAREA_CANCELADA).")
            elif r["estado"] in ("vacia", "sin_empresa"):
                self.stdout.write(f"{rfc}: {'sin archivos' if r['estado'] == 'vacia' else 'no es una empresa activa'}.")
            else:
                self.stdout.write(f"{rfc}: {r['recibidos']} recibido(s) · {r.get('duplicados', 0)} duplicado(s) · {r['rechazados']} rechazado(s).")
