from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand

from despacho.models import PerfilUsuario


class Command(BaseCommand):
    help = "Crea un usuario del despacho (usa --socio para quien crea empresas y administra accesos)."

    def add_arguments(self, p):
        p.add_argument("usuario")
        p.add_argument("contrasena")
        p.add_argument("--socio", action="store_true")

    def handle(self, *a, **o):
        u, _ = get_user_model().objects.get_or_create(username=o["usuario"])
        u.set_password(o["contrasena"])
        u.save()
        PerfilUsuario.objects.update_or_create(usuario=u, defaults={"es_socio": o["socio"]})
        self.stdout.write(f"✓ {u.username}{' (socio)' if o['socio'] else ''}")
