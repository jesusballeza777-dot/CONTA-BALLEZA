from django.core.management.base import BaseCommand

from despacho.esquemas import migrar_empresa
from despacho.models import Empresa


class Command(BaseCommand):
    help = "Aplica las migraciones SQL pendientes al esquema de cada empresa (reanudable, V-32)."

    def handle(self, *args, **o):
        errores = 0
        for e in Empresa.objects.order_by("rfc"):
            ok, detalle = migrar_empresa(e)
            errores += not ok
            self.stdout.write(f"{'✓' if ok else '✕'} {e.rfc} · {detalle}")
        if errores:
            self.stdout.write(self.style.WARNING(f"{errores} empresa(s) con error: corrige y vuelve a ejecutar; lo aplicado no se repite."))
