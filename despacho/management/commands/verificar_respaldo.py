from django.core.management.base import BaseCommand, CommandError

from despacho.respaldo import verificar_respaldo


class Command(BaseCommand):
    help = "Restaura un respaldo en una base temporal aislada y lo cuadra contra su manifiesto."

    def add_arguments(self, p):
        p.add_argument("archivo")

    def handle(self, *a, **o):
        v = verificar_respaldo(o["archivo"])
        self.stdout.write(f"{'✓' if v['ok'] else '✕'} {v['rfc']} · conteos {v['conteos']} · originales {v['originales']}")
        if not v["ok"]:
            raise CommandError("; ".join(v["errores"]))
