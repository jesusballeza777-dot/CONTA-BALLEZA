from django.core.management.base import BaseCommand, CommandError

from despacho.models import Empresa
from despacho.respaldo import respaldar, verificar_respaldo


class Command(BaseCommand):
    help = "Respalda el esquema y los originales de una empresa y comprueba que el respaldo se puede restaurar."

    def add_arguments(self, p):
        p.add_argument("rfc")
        p.add_argument("--destino")
        p.add_argument("--sin-verificar", action="store_true", help="No restaura el respaldo en una base temporal para comprobarlo.")

    def handle(self, *a, **o):
        archivo = respaldar(Empresa.objects.get(rfc=o["rfc"].upper()), o.get("destino"))
        if not o["sin_verificar"]:
            v = verificar_respaldo(archivo)
            if not v["ok"]:
                raise CommandError(f"El respaldo {archivo} no pasó su verificación: " + "; ".join(v["errores"]))
        self.stdout.write(str(archivo))
