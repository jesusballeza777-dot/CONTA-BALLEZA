from django.core.management.base import BaseCommand

from despacho.respaldo import restaurar


class Command(BaseCommand):
    help = "Restaura UNA empresa desde su respaldo verificado; el esquema anterior se conserva renombrado."

    def add_arguments(self, p):
        p.add_argument("archivo")

    def handle(self, *a, **o):
        r = restaurar(o["archivo"])
        self.stdout.write(f"✓ {r['rfc']} restaurada · conteos {r['conteos']} · esquema anterior: {r['esquema_previo'] or '—'}")
