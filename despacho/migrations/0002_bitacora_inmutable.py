from django.db import migrations

SQL = """
CREATE FUNCTION public.bitacora_inmutable() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'La bitácora es inmutable: % no permitido', TG_OP USING ERRCODE = 'insufficient_privilege';
END $$;
CREATE TRIGGER bitacora_sin_cambios BEFORE UPDATE OR DELETE ON public.despacho_bitacoradespacho
    FOR EACH ROW EXECUTE FUNCTION public.bitacora_inmutable();
"""
REVERSA = """
DROP TRIGGER IF EXISTS bitacora_sin_cambios ON public.despacho_bitacoradespacho;
DROP FUNCTION IF EXISTS public.bitacora_inmutable();
"""


class Migration(migrations.Migration):
    dependencies = [("despacho", "0001_initial")]
    operations = [migrations.RunSQL(SQL, REVERSA)]
