"""F07 · Tarea de las 06:00: genera el informe D+1 de cada empresa activa con el usuario de su contador (M19 · A53).

    python manage.py informe_d1                 # todas las empresas activas
    python manage.py informe_d1 MIC180522AB3    # sólo una

Las reglas son fijas y no usan IA. Repetir la tarea con las mismas entradas no duplica hallazgos ni crea otra versión.
La programación diaria (cron, 06:00) es del despliegue: aquí sólo vive el comando.
"""
from django.core.management.base import BaseCommand

from despacho.models import Asignacion, Empresa
from despacho.tareas import ejecutar_tarea
from libro import informe


class Command(BaseCommand):
    help = "Genera el informe D+1 (inconsistencias y cobertura por fuente) de cada empresa activa."

    def add_arguments(self, parser):
        parser.add_argument("rfc", nargs="*", help="RFC de las empresas; sin argumentos, todas las activas.")

    def handle(self, *args, **opciones):
        empresas = Empresa.objects.filter(estado="activa").order_by("rfc")
        if opciones["rfc"]:
            empresas = empresas.filter(rfc__in=[r.upper() for r in opciones["rfc"]])
        for empresa in empresas:
            contador = next((a.usuario for a in Asignacion.objects.filter(empresa=empresa, rol="contador").select_related("usuario")
                             .order_by("id") if a.vigente()), None)
            if contador is None:
                self.stdout.write(f"{empresa.rfc}: sin contador asignado; el informe no se genera.")
                continue

            def tarea(ctx):
                ctx.verificar()
                return informe.generar()

            res = ejecutar_tarea(empresa.rfc, contador, "informe_d1", tarea)
            if res is None:
                self.stdout.write(f"{empresa.rfc}: tarea cancelada (permiso revocado).")
                continue
            inf, nuevo = res
            r = inf.contenido["resumen"]
            self.stdout.write(f"{empresa.rfc}: informe del {inf.fecha:%d/%m/%Y} v{inf.version} "
                              f"{'generado' if nuevo else 'sin cambios'} · {r['abiertos']} sin cerrar · {r['altos']} alto(s) · {inf.hash[:12]}")
