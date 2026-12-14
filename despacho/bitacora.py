"""F00.3 · Bitácora encadenada por huellas SHA-256 (M16, V-15).

Cada registro guarda la huella del anterior; alterar o borrar uno rompe la cadena desde ese punto.
Un disparador impide UPDATE y DELETE. `verificar_cadena` recalcula todo y dice dónde se rompió.
"""
import functools
import hashlib
import json
import threading
from datetime import timezone as tz

from django.db import connection, transaction
from django.utils import timezone

from .contexto import actual

CERO = "0" * 64
TABLA_DESPACHO = "public.despacho_bitacoradespacho"


def _canonico(prev, momento, usuario, rol, evento, detalle):
    m = momento.astimezone(tz.utc).isoformat(timespec="microseconds")
    return json.dumps([prev, m, usuario, rol or "", evento, detalle], sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def huella(prev, momento, usuario, rol, evento, detalle):
    return hashlib.sha256(_canonico(prev, momento, usuario, rol, evento, detalle).encode("utf8")).hexdigest()


def _registrar(tabla, evento, detalle, usuario, rol):
    detalle = json.loads(json.dumps(detalle or {}, ensure_ascii=False, default=str))
    momento = timezone.now()
    with transaction.atomic():
        with connection.cursor() as c:
            # Serializa escrituras concurrentes sobre la misma cadena.
            c.execute("SELECT pg_advisory_xact_lock(hashtext(current_schema() || %s))", [tabla])
            c.execute(f"SELECT hash FROM {tabla} ORDER BY id DESC LIMIT 1")
            fila = c.fetchone()
            prev = fila[0] if fila else CERO
            h = huella(prev, momento, usuario, rol, evento, detalle)
            c.execute(
                f"INSERT INTO {tabla} (momento, usuario, rol, evento, detalle, hash_prev, hash) "
                "VALUES (%s, %s, %s, %s, %s::jsonb, %s, %s) RETURNING id",
                [momento, usuario, rol or "", evento, json.dumps(detalle, ensure_ascii=False), prev, h])
            return c.fetchone()[0]


def reservar_cadena():
    """Toma, antes que cualquier otro candado, el de la cadena de la empresa en contexto.

    Toda transacción que escribe en una empresa termina registrando en su bitácora. Si cada una toma primero este
    candado, ninguna espera a otra con candados cruzados (validar ↔ preparar ↔ cancelar): las escrituras de una
    empresa se atienden una tras otra y las de empresas distintas no se estorban. Se suelta al terminar la transacción.
    """
    with connection.cursor() as c:
        c.execute("SELECT pg_advisory_xact_lock(hashtext(current_schema() || %s))", ["bitacora"])


_anidamiento = threading.local()


def transaccion_empresa(funcion):
    """Decorador: una transacción de escritura de la empresa en contexto, con la cadena reservada desde el principio.

    Una negación de permiso (excepción con `permiso_denegado`) se registra DESPUÉS de revertir la transacción más externa:
    registrarla dentro se la llevaría el ROLLBACK y el intento no dejaría rastro.
    """
    @functools.wraps(funcion)
    def envoltura(*args, **kwargs):
        _anidamiento.n = getattr(_anidamiento, "n", 0) + 1
        try:
            with transaction.atomic():
                reservar_cadena()
                return funcion(*args, **kwargs)
        except Exception as e:
            negado = getattr(e, "permiso_denegado", None)
            if negado and _anidamiento.n == 1:
                e.permiso_denegado = None
                registrar("PERMISO_DENEGADO", negado)
            tras = getattr(e, "tras_rollback", None)          # p. ej. ORIGINAL_RECHAZADO (DEC-03): mismo trato que la negación
            if tras and _anidamiento.n == 1 and not transaction.get_connection().in_atomic_block:
                e.tras_rollback = None
                registrar(*tras)
            raise
        finally:
            _anidamiento.n -= 1
    return envoltura


def en_transaccion_empresa():
    """Si el hilo está dentro de un `transaccion_empresa` (para decidir si una negación se registra ya o tras el ROLLBACK)."""
    return getattr(_anidamiento, "n", 0) > 0


def negacion(e, detalle):
    """Deja la negación de un permiso para la bitácora y devuelve la excepción: dentro de un `transaccion_empresa`, se registra
    DESPUÉS de su ROLLBACK (`permiso_denegado`); fuera, en el acto. Registrarla dentro con `registrar()` o con un ayudante
    decorado (un savepoint) se la llevaba el ROLLBACK de la transacción externa (auditoría F13–F16)."""
    if en_transaccion_empresa():
        e.permiso_denegado = detalle
    else:
        registrar("PERMISO_DENEGADO", detalle)
    return e


def registrar(evento, detalle=None, usuario=None, rol=None):
    """Registra en la bitácora de la empresa en contexto."""
    ctx = actual()
    return _registrar("bitacora", evento, detalle, usuario or ctx.nombre_usuario, rol if rol is not None else ctx.rol)


def registrar_despacho(evento, detalle=None, usuario="sistema", rol=""):
    """Registra en la bitácora común del despacho (fuera de cualquier empresa)."""
    return _registrar(TABLA_DESPACHO, evento, detalle, usuario, rol)


def verificar_cadena(cursor, tabla):
    """Recalcula la cadena con cualquier cursor DB-API. Devuelve dict(ok, total, roto_en, cabeza)."""
    cursor.execute(f"SELECT id, momento, usuario, rol, evento, detalle, hash_prev, hash FROM {tabla} ORDER BY id")
    prev, total = CERO, 0
    for id_, momento, usuario, rol, evento, detalle, hash_prev, h in cursor.fetchall():
        total += 1
        if isinstance(detalle, str):
            detalle = json.loads(detalle)
        if hash_prev != prev or huella(prev, momento, usuario, rol, evento, detalle) != h:
            return dict(ok=False, total=total, roto_en=id_, cabeza=None)
        prev = h
    return dict(ok=True, total=total, roto_en=None, cabeza=prev)


def verificar(tabla="bitacora"):
    with connection.cursor() as c:
        return verificar_cadena(c, tabla)
