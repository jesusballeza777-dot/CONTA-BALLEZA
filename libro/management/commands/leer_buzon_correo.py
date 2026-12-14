"""F13.2 · Lee el buzón de correo (`insumos+<RFC>@…`) por IMAP: sólo adjuntos de remitentes autorizados.

    python manage.py leer_buzon_correo

Sólo con la capacidad `buzon_correo` encendida por el socio y los ajustes `DESPACHO_BUZON_IMAP_*`. La misma lectura corre
cada 10 minutos en la cola (`make worker`).
"""
from django.core.management.base import BaseCommand, CommandError

from despacho.capacidades import ErrorCapacidad
from libro import buzon, buzon_correo


class Command(BaseCommand):
    help = "Lee los mensajes no vistos del buzón de correo y registra sus adjuntos como insumos."

    def handle(self, *args, **o):
        try:
            resultados = buzon_correo.leer()
        except (ErrorCapacidad, buzon.ErrorBuzon) as e:
            raise CommandError(str(e))
        except OSError as e:
            raise CommandError(f"BUZ-CORREO · Sin conexión con el servidor de correo ({type(e).__name__}).")
        if not resultados:
            self.stdout.write("Sin mensajes nuevos.")
        for r in resultados:
            self.stdout.write(f"{r['rfc'] or 'sin empresa'}: {r['estado']} · {len(r['insumos'])} adjunto(s)"
                              + (f" · {r['codigo']} {r['motivo']}" if r["codigo"] else ""))
