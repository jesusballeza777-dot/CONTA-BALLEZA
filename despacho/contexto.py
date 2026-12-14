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

from .esquemas import ident, rol_agente, rol_empresa, rol_servicio

_actual = contextvars.ContextVar("empresa_actual", default=None)
_en_agente = contextvars.ContextVar("leyendo_como_agente", default=False)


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
    # F13.1 · Lo que se encoló dentro de la empresa se registra al salir de ella (la cola vive en el esquema común, que el rol
    # de la empresa no puede escribir). Sólo si el bloque terminó bien: lo que falló no deja trabajos encolados.
    # Un encolado que falla no tumba la respuesta de la persona: queda en el registro y la tarea de cada 10 minutos lo recoge.
    pendientes = ctx.extra.pop("al_salir", [])
    for f in pendientes:
        try:
            f()
        except Exception:
            import logging
            logging.getLogger("despacho.cola").exception("No se pudo encolar un trabajo al salir de %s", ctx.empresa.rfc)


class EscrituraDesdeAgente(RuntimeError):
    """Se intentó escribir el diario mientras se leía con el rol de los agentes (regla 8)."""


@contextmanager
def como_servicio_contable():
    """Una transacción con el rol del servicio contable de la empresa en contexto (regla 1 · F01.3).

    Sólo lo usan `libro.contabilidad.contabilizar()` y el control del periodo. El rol se fija con SET LOCAL:
    termina con la transacción; si algo falla, el ROLLBACK lo devuelve al rol web sin dejar nada escrito.
    """
    ctx = actual()
    if _en_agente.get():
        # F08 · RQ-18. PostgreSQL permite cambiar de rol dentro de la misma sesión, así que esta barrera es de la aplicación:
        # mientras se lee con el rol de los agentes, nadie toma el rol del único escritor del diario.
        raise EscrituraDesdeAgente("Un agente de IA no contabiliza: dentro de su lectura no se toma el rol del servicio contable.")
    web, svc = ident(rol_empresa(ctx.empresa)), ident(rol_servicio(ctx.empresa))
    with transaction.atomic():
        with connection.cursor() as c:
            c.execute(f"SET LOCAL ROLE {svc}")
            # Orden único de candados: quien escribe lo publicado toma primero la cadena de la bitácora de la empresa.
            c.execute("SELECT pg_advisory_xact_lock(hashtext(current_schema() || 'bitacora'))")
        yield ctx
        with connection.cursor() as c:
            c.execute(f"SET LOCAL ROLE {web}")


@contextmanager
def como_agente():
    """Lectura con el rol de los agentes de IA de la empresa en contexto (F08 · RQ-18): sólo SELECT en su esquema.

    Sólo lo usa `libro.agentes`. Todo lo que un agente lee para armar su propuesta ocurre aquí dentro; lo que el
    orquestador registra después (la propuesta, nunca el diario) lo escribe con el rol web, fuera de este bloque.
    """
    ctx = actual()
    if _en_agente.get():                                     # ya se lee con el rol de los agentes: no se anida
        yield ctx
        return
    web, ia = ident(rol_empresa(ctx.empresa)), ident(rol_agente(ctx.empresa))
    token = _en_agente.set(True)
    try:
        with transaction.atomic():
            with connection.cursor() as c:
                c.execute(f"SET LOCAL ROLE {ia}")
            yield ctx
            with connection.cursor() as c:
                c.execute(f"SET LOCAL ROLE {web}")
    finally:
        _en_agente.reset(token)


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
