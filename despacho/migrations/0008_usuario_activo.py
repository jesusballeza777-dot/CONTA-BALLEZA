"""F13.2 · Responsable del buzón: el rol de una empresa no lee `auth_user` (contraseñas cifradas, correos).

Para validar que el responsable sea un usuario activo, la empresa sólo puede preguntar el id de un nombre de usuario
activo, con una función de propietario estrecha. EXECUTE se quita a PUBLIC y lo concede `asegurar_rol_comun()`.
"""
from django.db import migrations

CREA = """
CREATE OR REPLACE FUNCTION public.despacho_usuario_activo(p_username text) RETURNS integer
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp AS
$$ SELECT id FROM public.auth_user WHERE username = p_username AND is_active LIMIT 1 $$;
REVOKE ALL ON FUNCTION public.despacho_usuario_activo(text) FROM PUBLIC;
"""

QUITA = "DROP FUNCTION IF EXISTS public.despacho_usuario_activo(text);"


class Migration(migrations.Migration):
    dependencies = [("despacho", "0007_capacidad"), ("auth", "0012_alter_user_first_name_max_length")]
    operations = [migrations.RunSQL(CREA, QUITA)]
