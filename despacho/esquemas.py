"""F00.1 · Esquema y rol de base de datos por empresa (DEC-19) y migraciones por empresa (V-32)."""
import re
from pathlib import Path

from django.conf import settings
from django.db import connection, transaction
from django.utils import timezone

from .models import Empresa, MigracionEmpresa

RFC_RE = re.compile(r"^[A-ZÑ&]{3,4}[0-9]{6}[A-Z0-9]{3}$")
_IDENT = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")

# Privilegios del rol web de cada empresa por tabla. Sin DELETE en ninguna; lo que no aparece es sólo lectura.
# Originales y bitácora: sólo se agregan. El diario y sus efectos (póliza, líneas, eventos, aplicaciones,
# cartera, folios, saldos) son de sólo lectura: los escribe únicamente el rol del servicio contable (F01).
# El estado del periodo tampoco lo cambia el rol web: lo bloquea y lo cierra el servicio (RQ-40).
PRIVILEGIOS = {
    "moneda": "SELECT",
    "sucursal": "SELECT, INSERT, UPDATE",
    "periodo": "SELECT, INSERT",
    "perfil_vigencia": "SELECT, INSERT, UPDATE",
    "fuente_archivo": "SELECT, INSERT",
    "bitacora": "SELECT, INSERT",
    # M02 · catálogo y mapa de rubros
    "rubro": "SELECT, INSERT",
    "cuenta": "SELECT, INSERT, UPDATE",
    "equivalencia_externa": "SELECT, INSERT",
    "mapa_version": "SELECT, INSERT, UPDATE",
    "mapa_rubro": "SELECT, INSERT, UPDATE",
    # M03 · terceros
    "tercero": "SELECT, INSERT, UPDATE",
    "tercero_rol": "SELECT, INSERT",
    "tercero_alias": "SELECT, INSERT",
    "control_tercero": "SELECT, INSERT, UPDATE",
    # Capa de propuesta: el layout lo preparan importadores y personas (F04).
    "layout_version": "SELECT, INSERT, UPDATE",
    "layout_aplicacion": "SELECT, INSERT",
    # F01V · M04 documentos y M06 propuestas: los prepara la ingesta; ninguno mueve saldos.
    "cuenta_funcion": "SELECT, INSERT, UPDATE",
    "documento_fiscal": "SELECT, INSERT, UPDATE",
    "ingesta_rechazo": "SELECT, INSERT",
    "propuesta": "SELECT, INSERT, UPDATE",
    # F02 · lotes, metadatos, relaciones, hallazgos y cobertura: los prepara la ingesta; ninguno mueve saldos.
    "ingesta_lote": "SELECT, INSERT, UPDATE",
    "ingesta_lote_item": "SELECT, INSERT",
    "documento_recarga": "SELECT, INSERT",
    "metadato_carga": "SELECT, INSERT",
    "cfdi_metadato": "SELECT, INSERT, UPDATE",
    "documento_relacion": "SELECT, INSERT, UPDATE",
    "hallazgo": "SELECT, INSERT, UPDATE",
    "cobertura_dia": "SELECT, INSERT, UPDATE",
}

# Privilegios del rol del servicio contable: el único que escribe la capa publicada (regla 1 de CLAUDE.md).
# Lo que no aparece es sólo lectura. Sólo contabilizar() y el control del periodo cambian a este rol.
PRIVILEGIOS_SERVICIO = {
    "poliza": "SELECT, INSERT",
    "poliza_linea": "SELECT, INSERT",
    "evento_economico": "SELECT, INSERT",
    "aplicacion": "SELECT, INSERT",
    "documento_cartera": "SELECT, INSERT, UPDATE",
    "folio_consecutivo": "SELECT, INSERT, UPDATE",
    "saldo_cuenta": "SELECT, INSERT, UPDATE, DELETE",
    "periodo": "SELECT, INSERT, UPDATE",
    "bitacora": "SELECT, INSERT",
    "propuesta": "SELECT, UPDATE",          # sólo para marcarla validada junto con su póliza
}


def ident(nombre):
    """Identificador SQL validado y entrecomillado. Sólo minúsculas, dígitos y guion bajo."""
    if not _IDENT.match(nombre):
        raise ValueError(f"Identificador inválido: {nombre!r}")
    return f'"{nombre}"'


def _base_bd():
    return re.sub(r"[^a-z0-9_]", "_", connection.settings_dict["NAME"].lower())


def normalizar_rfc(rfc):
    return (rfc or "").strip().upper()


def validar_rfc(rfc):
    rfc = normalizar_rfc(rfc)
    if not RFC_RE.match(rfc):
        raise ValueError(f"RFC con formato inválido: {rfc}")
    return rfc


def nombre_esquema(rfc):
    return "e_" + validar_rfc(rfc).lower().replace("ñ", "n").replace("&", "y")


def rol_empresa(empresa):
    """Rol de base de datos de la empresa. Incluye el nombre de la base para no chocar entre bases."""
    return f"r_{_base_bd()}_{empresa.esquema[2:]}"


def rol_servicio(empresa):
    """Rol de base de datos del servicio contable de la empresa: el único con INSERT en el diario (F01.3)."""
    return f"{rol_empresa(empresa)}_svc"


def rol_comun():
    return f"r_{_base_bd()}_comun"


def _rol_existe(c, rol):
    c.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", [rol])
    return c.fetchone() is not None


def asegurar_rol_comun():
    """Rol que agrupa lo que todo rol de empresa puede hacer en el esquema común (public)."""
    rol = rol_comun()
    with connection.cursor() as c:
        if not _rol_existe(c, rol):
            c.execute(f"CREATE ROLE {ident(rol)} NOLOGIN")
        c.execute(f"GRANT {ident(rol)} TO CURRENT_USER")
        c.execute(f"GRANT USAGE ON SCHEMA public TO {ident(rol)}")
        c.execute(f"GRANT SELECT ON ALL TABLES IN SCHEMA public TO {ident(rol)}")
        c.execute("SELECT to_regclass('public.django_session') IS NOT NULL")
        if c.fetchone()[0]:
            c.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON public.django_session TO {ident(rol)}")
    return rol


def asegurar_roles(empresa):
    """Crea, si faltan, el rol web y el rol del servicio contable de la empresa. Idempotente."""
    comun = asegurar_rol_comun()
    web, svc = rol_empresa(empresa), rol_servicio(empresa)
    with connection.cursor() as c:
        for rol in (web, svc):
            if not _rol_existe(c, rol):
                c.execute(f"CREATE ROLE {ident(rol)} NOLOGIN")
            c.execute(f"GRANT {ident(rol)} TO CURRENT_USER")
        c.execute(f"GRANT {ident(comun)} TO {ident(web)}")
    return web, svc


def otorgar_privilegios(empresa):
    """Privilegios mínimos de los dos roles de la empresa sobre SU esquema. Ningún otro esquema de empresa."""
    web, svc = asegurar_roles(empresa)
    esq = empresa.esquema
    with connection.cursor() as c:
        c.execute("SELECT tablename FROM pg_tables WHERE schemaname = %s", [esq])
        tablas = [r[0] for r in c.fetchall()]
        for rol, privilegios in ((web, PRIVILEGIOS), (svc, PRIVILEGIOS_SERVICIO)):
            c.execute(f"GRANT USAGE ON SCHEMA {ident(esq)} TO {ident(rol)}")
            c.execute(f"REVOKE ALL ON ALL TABLES IN SCHEMA {ident(esq)} FROM {ident(rol)}")
            for t in tablas:
                c.execute(f"GRANT {privilegios.get(t, 'SELECT')} ON {ident(esq)}.{ident(t)} TO {ident(rol)}")
            c.execute(f"GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA {ident(esq)} TO {ident(rol)}")


def revocar_privilegios(empresa, esquema):
    """Retira a los dos roles de la empresa todo acceso a un esquema (p. ej. el conservado tras restaurar)."""
    with connection.cursor() as c:
        for rol in (rol_empresa(empresa), rol_servicio(empresa)):
            if _rol_existe(c, rol):
                c.execute(f"REVOKE ALL ON SCHEMA {ident(esquema)} FROM {ident(rol)}")
                c.execute(f"REVOKE ALL ON ALL TABLES IN SCHEMA {ident(esquema)} FROM {ident(rol)}")
                c.execute(f"REVOKE ALL ON ALL SEQUENCES IN SCHEMA {ident(esquema)} FROM {ident(rol)}")


def archivos_migracion():
    return sorted(Path(settings.EMPRESA_SQL_DIR).glob("[0-9][0-9][0-9][0-9]_*.sql"))


def migrar_empresa(empresa, estricto=False):
    """Aplica las migraciones SQL pendientes al esquema de la empresa. Reanudable; registra cada versión.

    Devuelve (ok, detalle). Con estricto=True propaga el error (se usa al crear la empresa).
    """
    for archivo in archivos_migracion():
        version = archivo.stem
        if MigracionEmpresa.objects.filter(empresa=empresa, version=version, estado="ok").exists():
            continue
        try:
            with transaction.atomic():
                with connection.cursor() as c:
                    try:
                        c.execute(f"SET search_path TO {ident(empresa.esquema)}")
                        c.execute(archivo.read_text(encoding="utf8"))
                    finally:
                        c.execute("SET search_path TO public")
                MigracionEmpresa.objects.update_or_create(
                    empresa=empresa, version=version,
                    defaults=dict(estado="ok", detalle="", aplicada_en=timezone.now()))
        except Exception as exc:  # se registra y se sigue con la siguiente empresa
            if estricto:
                raise
            MigracionEmpresa.objects.update_or_create(
                empresa=empresa, version=version,
                defaults=dict(estado="error", detalle=str(exc)[:1000], aplicada_en=timezone.now()))
            return False, f"{version}: {exc}"
    otorgar_privilegios(empresa)
    return True, "al día"


def esquema_al_dia(empresa):
    versiones = {a.stem for a in archivos_migracion()}
    aplicadas = set(MigracionEmpresa.objects.filter(empresa=empresa, estado="ok").values_list("version", flat=True))
    return versiones <= aplicadas


def crear_estructura(empresa):
    """Crea roles y esquema de la empresa, aplica migraciones y privilegios. Debe llamarse dentro de una transacción."""
    asegurar_roles(empresa)
    with connection.cursor() as c:
        c.execute(f"CREATE SCHEMA {ident(empresa.esquema)}")
    migrar_empresa(empresa, estricto=True)


def eliminar_estructura(empresa_o_esquema):
    """Sólo para demostración y pruebas: borra esquema y rol físicamente."""
    esq = empresa_o_esquema if isinstance(empresa_o_esquema, str) else empresa_o_esquema.esquema
    web = f"r_{_base_bd()}_{esq[2:]}"
    with connection.cursor() as c:
        c.execute(f"DROP SCHEMA IF EXISTS {ident(esq)} CASCADE")
        for rol in (f"{web}_svc", web):
            if _rol_existe(c, rol):
                c.execute(f"DROP OWNED BY {ident(rol)}")
                c.execute(f"DROP ROLE {ident(rol)}")


def eliminar_todas_las_estructuras():
    """Sólo para demostración y pruebas: borra todos los esquemas e_* y roles de empresa de esta base."""
    with connection.cursor() as c:
        c.execute("SELECT nspname FROM pg_namespace WHERE nspname LIKE 'e\\_%'")
        esquemas = [r[0] for r in c.fetchall()]
        c.execute("SELECT rolname FROM pg_roles WHERE rolname LIKE %s AND rolname <> %s",
                  [f"r\\_{_base_bd()}\\_%", rol_comun()])
        roles = [r[0] for r in c.fetchall()]
        for e in esquemas:
            c.execute(f"DROP SCHEMA IF EXISTS {ident(e)} CASCADE")
        for r in roles:
            c.execute(f"DROP OWNED BY {ident(r)}")
            c.execute(f"DROP ROLE {ident(r)}")
    return esquemas, roles
