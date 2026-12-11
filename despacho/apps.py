from django.apps import AppConfig
from django.db.models.signals import post_migrate


def _privilegios_comunes(sender, using="default", **kwargs):
    # Después de migrar el esquema común, el rol común (miembro de cada rol de empresa) puede leerlo.
    from .esquemas import asegurar_rol_comun
    asegurar_rol_comun()


class DespachoConfig(AppConfig):
    name = "despacho"
    verbose_name = "Despacho"

    def ready(self):
        post_migrate.connect(_privilegios_comunes, sender=self)
