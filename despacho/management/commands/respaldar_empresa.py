from django.core.management.base import BaseCommand

from despacho.models import Empresa
from despacho.respaldo import respaldar


class Command(BaseCommand):
    help = "Respalda el esquema y los originales de una empresa."

    def add_arguments(self, p):
        p.add_argument("rfc")
        p.add_argument("--destino")

    def handle(self, *a, **o):
        archivo = respaldar(Empresa.objects.get(rfc=o["rfc"].upper()), o.get("destino"))
        self.stdout.write(str(archivo))
