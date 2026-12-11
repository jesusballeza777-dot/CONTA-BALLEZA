"""F00.1 · Contexto de empresa: fija search_path y SET ROLE para que nada fuera del RFC sea visible.

Todo acceso a datos de una empresa (pantallas, búsquedas, caché, exportaciones, tareas) ocurre dentro de
`contexto_empresa()`. Fuera del contexto, los modelos de «libro» no encuentran sus tablas (no existen en public).
"""
import contextvars
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, Optional

from django.core.cache import cache
from django.db import connection, transaction

from .esquemas import ident, rol_empresa, rol_servicio

_actual = contextvars.ContextVar("empresa_actual", default=None)


class SinEmpresa(RuntimeError):
    """Se intentó usar datos de empresa sin contexto."""


@dataclass
class Contexto:
    empresa: Any
    usuario: Any = None
    rol: str = ""
    periodo: Optional[str] = None
    extra: dict = field(default_factory=dict)

    @property
    def rfc(self):
        return self.empresa.rfc

    @property
    def nombre_usuario(self):
        return getattr(self.usuario, "username", None) or str(self.usuario or "sistema")


def actual():
    ctx = _actual.get()
    if ctx is None:
        raise SinEmpresa("No hay una empresa en contexto.")
    return ctx


def hay_contexto():
    return _actual.get() is not None


@contextmanager
def contexto_empresa(empresa, usuario=None, rol="", periodo=None):
    if _actual.get() is not None:
        raise RuntimeError("No se permiten contextos de empresa anidados.")
    ctx = Contexto(empresa=empresa, usuario=usuario, rol=rol, periodo=periodo)
    token = _actual.set(ctx)
    try:
        with connection.cursor() as c:
            c.execute(f"SET search_path TO {ident(empresa.esquema)}, public")
            c.execute(f"SET ROLE {ident(rol_empresa(empresa))}")
        yield ctx
    finally:
        _actual.reset(token)
        try:
            with connection.cursor() as c:
                c.execute("RESET ROLE")
                c.execute("SET search_path TO public")
        except Exception:
            # Si la conexión quedó en mal estado, se cierra para que ningún rol ni esquema se herede.
            connection.close()


@contextmanager
def como_servicio_contable():
    """Una transacción con el rol del servicio contable de la empresa en contexto (regla 1 · F01.3).

    Sólo lo usan `libro.contabilidad.contabilizar()` y el control del periodo. El rol se fija con SET LOCAL:
    termina con la transacción; si algo falla, el ROLLBACK lo devuelve al rol web sin dejar nada escrito.
    """
    ctx = actual()
    web, svc = ident(rol_empresa(ctx.empresa)), ident(rol_servicio(ctx.empresa))
    with transaction.atomic():
        with connection.cursor() as c:
            c.execute(f"SET LOCAL ROLE {svc}")
            # Orden único de candados: quien escribe lo publicado toma primero la cadena de la bitácora de la empresa.
            c.execute("SELECT pg_advisory_xact_lock(hashtext(current_schema() || 'bitacora'))")
        yield ctx
        with connection.cursor() as c:
            c.execute(f"SET LOCAL ROLE {web}")


# ---- Caché con llave por empresa (V-42) --------------------------------------------------------------
def candado(nombre):
    """Candado de la transacción en curso, propio de la empresa del contexto: serializa a quien pida el mismo nombre.

    Se suelta solo al terminar la transacción. Úsalo dentro de `transaction.atomic()`. Antes toma el candado de la
    cadena de la bitácora (el mismo de `bitacora.reservar_cadena`): así todos los candados se piden en el mismo orden.
    """
    with connection.cursor() as c:
        c.execute("SELECT pg_advisory_xact_lock(hashtext(current_schema() || 'bitacora'))")
        c.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", [f"{actual().empresa.esquema}|{nombre}"])


def clave_cache(nombre):
    ctx = actual()
    return f"empresa:{ctx.empresa.rfc}:{nombre}"


def cache_get(nombre, default=None):
    return cache.get(clave_cache(nombre), default)


def cache_set(nombre, valor, segundos=60):
    cache.set(clave_cache(nombre), valor, segundos)


def cache_delete(nombre):
    cache.delete(clave_cache(nombre))
