from django.core.management.base import BaseCommand, CommandError

from despacho.respaldo import RespaldoInvalido, restaurar


class Command(BaseCommand):
    help = "Restaura UNA empresa desde su respaldo verificado; el esquema anterior se conserva renombrado."

    def add_arguments(self, p):
        p.add_argument("archivo")
        p.add_argument("--aceptar-sin-firma", action="store_true",
                       help="Restaura un respaldo que no firmó esta instalación (otro servidor o versión anterior). Úsalo sólo si confías en su origen.")

    def handle(self, *a, **o):
        try:
            r = restaurar(o["archivo"], aceptar_sin_firma=o["aceptar_sin_firma"])
        except RespaldoInvalido as e:
            raise CommandError(str(e))
        self.stdout.write(f"✓ {r['rfc']} restaurada · conteos {r['conteos']} · firma {r['firma']} · esquema anterior: {r['esquema_previo'] or '—'}")
