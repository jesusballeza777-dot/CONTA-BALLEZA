"""F07 · Tarea de las 06:00: genera el informe D+1 de cada empresa activa con el usuario de su contador (M19 · A53).

    python manage.py informe_d1                 # todas las empresas activas
    python manage.py informe_d1 MIC180522AB3    # sólo una

Las reglas son fijas y no usan IA. Repetir la tarea con las mismas entradas no duplica hallazgos ni crea otra versión.
Si la IA está encendida (F08), después del informe y en una tarea aparte corren los agentes en observación: su comentario
no forma parte del informe determinista y un fallo suyo no lo detiene (RQ-39).
La programación diaria (cron, 06:00) es del despliegue: aquí sólo vive el comando.
"""
from collections import Counter

from django.core.management.base import BaseCommand, CommandError

from despacho import ia
from despacho.models import Asignacion, Empresa
from despacho.tareas import ejecutar_tarea
from libro import agentes, informe


class Command(BaseCommand):
    help = "Genera el informe D+1 (inconsistencias y cobertura por fuente) de cada empresa activa."

    def add_arguments(self, parser):
        parser.add_argument("rfc", nargs="*", help="RFC de las empresas; sin argumentos, todas las activas.")

    def handle(self, *args, **opciones):
        empresas = Empresa.objects.filter(estado="activa").order_by("rfc")
        if opciones["rfc"]:
            empresas = empresas.filter(rfc__in=[r.upper() for r in opciones["rfc"]])
        fallidas = []
        # Primero el informe determinista de TODAS las empresas; después, y aparte, el comentario de los agentes. Así un
        # proveedor de IA lento no retrasa el informe de nadie, y lo que falle en una empresa no deja sin informe a las demás.
        con_informe = []
        for empresa in empresas:
            contador = next((a.usuario for a in Asignacion.objects.filter(empresa=empresa, rol="contador").select_related("usuario")
                             .order_by("id") if a.vigente()), None)
            if contador is None:
                self.stdout.write(f"{empresa.rfc}: sin contador asignado; el informe no se genera.")
                continue

            def tarea(ctx):
                ctx.verificar()
                return informe.generar()

            try:
                res = ejecutar_tarea(empresa.rfc, contador, "informe_d1", tarea)
            except Exception as e:
                fallidas.append(empresa.rfc)
                self.stderr.write(f"{empresa.rfc}: el informe NO se generó ({type(e).__name__}: {str(e)[:200]}). Las demás empresas siguen.")
                continue
            if res is None:
                self.stdout.write(f"{empresa.rfc}: tarea cancelada (permiso revocado).")
                continue
            inf, nuevo = res
            r = inf.contenido["resumen"]
            self.stdout.write(f"{empresa.rfc}: informe del {inf.fecha:%d/%m/%Y} v{inf.version} "
                              f"{'generado' if nuevo else 'sin cambios'} · {r['abiertos']} sin cerrar · {r['altos']} alto(s) · {inf.hash[:12]}")
            con_informe.append((empresa, contador))
        for empresa, contador in con_informe:
            if not ia.encendida():
                break
            # F08 · El comentario de los agentes va después y aparte: el informe determinista ya quedó publicado y nada de lo
            # que pase aquí lo cambia ni lo detiene (RQ-39).

            def comentario(ctx):
                ctx.verificar()
                return agentes.analizar(disparador="informe")

            try:
                resumen = ejecutar_tarea(empresa.rfc, contador, "agentes_d1", comentario, atomica=False)
            except Exception as e:
                self.stdout.write(f"{empresa.rfc}: el análisis de los agentes falló ({type(e).__name__}); el informe determinista no cambia.")
                continue
            if resumen is not None:
                conteo = sum(resumen.values(), Counter())
                self.stdout.write(f"{empresa.rfc}: agentes en observación · " + (", ".join(f"{n} {k}" for k, n in sorted(conteo.items())) or "sin casos"))
        if fallidas:
            raise CommandError(f"El informe D+1 no se generó en: {', '.join(fallidas)}.")
