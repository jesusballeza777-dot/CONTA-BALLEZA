"""F13.1 · Cola y programador (N-01): el único punto de entrada para que algo corra solo.

Toda tarea de fondo corre como una persona con permiso, por `despacho.tareas.ejecutar_tarea()` y dentro de
`contexto_empresa()` (regla 6 del prompt maestro): el permiso se verifica al iniciar y antes de escribir. Ninguna tarea
valida, aprueba, firma, cierra, envía ni aplica un cobro (regla 1): preparan, cuadran y avisan.

    @tarea_empresa("procesar_insumo", cola="buzon")
    def procesar_insumo(ctx, periodo=None, insumo=None): ...

    encolar("procesar_insumo", "RCN1905153K7", "aux_centro", clave_idem=str(insumo.id), insumo=insumo.id)

Modo (`settings.DESPACHO_COLA`):
- «inmediata» (por omisión): la tarea corre en el acto, como el `ImmediateBackend` de `django.tasks`. Así corren las
  pruebas, las demostraciones y un equipo sin trabajador.
- «procrastinate»: el trabajo queda en la cola y lo corre el trabajador (`make worker`).
Quien encola no cambia con el modo: sólo este módulo sabe cuál es (un adaptador a `django.tasks` cabe aquí).

Idempotencia: la clave `RFC|tarea|clave_idem` con un trabajo encolado, corriendo o terminado no crea otro. Dentro de una
empresa (una pantalla o una tarea), lo que se encola se registra al salir de su contexto: la cola vive en el esquema común.
"""
import time
import traceback
from dataclasses import dataclass

from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils import timezone

from .bitacora import registrar_despacho
from .contexto import hay_contexto
from .contexto import actual as contexto_actual
from .models import VIVOS, TrabajoCola
from .tareas import CANCELADA, ejecutar_tarea

MODOS = ("inmediata", "procrastinate")


@dataclass(frozen=True)
class Tarea:
    nombre: str
    funcion: object
    cola: str
    reintentos: int
    atomica: bool = False


REGISTRO: dict = {}


class ErrorCola(ValueError):
    def __init__(self, codigo, mensaje):
        self.codigo, self.mensaje = codigo, mensaje
        super().__init__(f"{codigo} · {mensaje}")


def tarea_empresa(nombre, cola="general", reintentos=2, atomica=False):
    """Registra una tarea. La función recibe `(ctx, periodo=None, **argumentos)`; los argumentos son JSON.

    `atomica=True` corre toda la tarea en una transacción (el informe D+1); por omisión cada paso usa la suya."""
    def deco(funcion):
        REGISTRO[nombre] = Tarea(nombre, funcion, cola, max(0, int(reintentos)), bool(atomica))
        funcion.nombre_tarea = nombre
        return funcion
    return deco


def modo():
    m = str(getattr(settings, "DESPACHO_COLA", "inmediata") or "inmediata")
    if m not in MODOS:
        raise ErrorCola("COLA-MODO", f"Modo de cola desconocido: «{m}» (inmediata o procrastinate).")
    return m


def _cargar_tareas():
    """Las tareas viven junto a su módulo; se importan aquí para que el registro esté completo en cualquier proceso."""
    from libro import tareas_cola  # noqa: F401


def _nombre(tarea):
    return tarea if isinstance(tarea, str) else getattr(tarea, "nombre_tarea", None)


def clave_de(rfc, nombre, clave_idem):
    return f"{rfc}|{nombre}|{clave_idem}"[:300]


def encolar(tarea, rfc, usuario, clave_idem, periodo=None, **argumentos):
    """Encola una tarea. Devuelve el `TrabajoCola` (el existente si la clave ya tenía uno vivo o terminado).

    Dentro de una empresa, el trabajo se registra (y en modo inmediato corre) al salir de su contexto: devuelve None.
    """
    _cargar_tareas()
    nombre = _nombre(tarea)
    if nombre not in REGISTRO:
        raise ErrorCola("COLA-TAREA", f"No existe la tarea «{str(nombre)[:60]}».")
    usuario = getattr(usuario, "username", usuario)
    if not usuario:
        raise ErrorCola("COLA-USUARIO", "Toda tarea corre como una persona con permiso: indica el usuario.")
    rfc, clave_idem = str(rfc).upper(), str(clave_idem)
    import json
    json.dumps(argumentos)                                    # los argumentos viajan como JSON: falla aquí, no en el trabajador
    if hay_contexto():
        ctx = contexto_actual()
        ctx.extra.setdefault("al_salir", []).append(lambda: encolar(nombre, rfc, usuario, clave_idem, periodo, **argumentos))
        return None
    t = REGISTRO[nombre]
    clave = clave_de(rfc, nombre, clave_idem)
    existente = TrabajoCola.objects.filter(clave=clave, estado__in=VIVOS).first()
    if existente is not None:
        return existente
    try:
        with transaction.atomic():
            trabajo = TrabajoCola.objects.create(nombre=nombre, rfc=rfc, usuario=usuario, periodo=periodo or "", argumentos=argumentos,
                                                 clave=clave, cola=t.cola, max_intentos=t.reintentos + 1)
    except IntegrityError:                                    # otro proceso la encoló en el mismo instante: uno solo
        return TrabajoCola.objects.filter(clave=clave, estado__in=VIVOS).first()
    registrar_despacho("TAREA_ENCOLADA", {"trabajo": trabajo.id, "tarea": nombre, "rfc": rfc, "clave": clave_idem[:120]}, usuario=usuario)
    if modo() == "inmediata":
        ejecutar(trabajo.id, reintentar=False)
        trabajo.refresh_from_db()
    else:
        from . import cola_tareas
        cola_tareas.diferir(trabajo)
    return trabajo


def _resumen(valor):
    """Lo que la pantalla de tareas muestra del resultado: un dict JSON corto o el tipo de objeto."""
    import json
    if valor is None:
        return {}
    if isinstance(valor, dict):
        try:
            return json.loads(json.dumps(valor, default=str))
        except (TypeError, ValueError):
            return {"tipo": type(valor).__name__}
    return {"resultado": str(valor)[:200]}


def ejecutar(trabajo_id, reintentar=True):
    """Corre un trabajo (lo llama el modo inmediato o el trabajador). Sólo fuera de toda empresa en contexto.

    Si la tarea falla y le quedan intentos, con `reintentar` se relanza el error para que la cola la vuelva a programar."""
    _cargar_tareas()
    trabajo = TrabajoCola.objects.get(pk=trabajo_id)
    if trabajo.estado in ("terminada", "cancelada"):
        return trabajo
    t = REGISTRO.get(trabajo.nombre)
    TrabajoCola.objects.filter(pk=trabajo.pk).update(estado="corriendo", iniciada_en=timezone.now(), intentos=trabajo.intentos + 1)
    inicio = time.monotonic()
    try:
        if t is None:
            raise ErrorCola("COLA-TAREA", f"La tarea «{trabajo.nombre}» ya no existe en este despliegue.")
        argumentos = dict(trabajo.argumentos or {})
        res = ejecutar_tarea(trabajo.rfc, trabajo.usuario, trabajo.nombre,
                             lambda ctx: t.funcion(ctx, periodo=trabajo.periodo or None, **argumentos), atomica=t.atomica, senal_cancelada=True)
    except Exception as e:
        ms = int((time.monotonic() - inicio) * 1000)
        error = " ".join(f"{type(e).__name__}: {getattr(e, 'mensaje', None) or e}".split())[:300]
        TrabajoCola.objects.filter(pk=trabajo.pk).update(estado="fallida", terminada_en=timezone.now(), duracion_ms=ms, error=error)
        registrar_despacho("TAREA_FALLIDA", {"trabajo": trabajo.id, "tarea": trabajo.nombre, "rfc": trabajo.rfc, "error": error,
                                             "intento": trabajo.intentos + 1, "traza": traceback.format_exc(limit=3)[-300:]},
                           usuario=trabajo.usuario)
        if reintentar and trabajo.intentos + 1 < trabajo.max_intentos:
            TrabajoCola.objects.filter(pk=trabajo.pk).update(estado="encolada")
            raise
        return TrabajoCola.objects.get(pk=trabajo.pk)
    ms = int((time.monotonic() - inicio) * 1000)
    if res is CANCELADA:
        TrabajoCola.objects.filter(pk=trabajo.pk).update(estado="cancelada", terminada_en=timezone.now(), duracion_ms=ms,
                                                         error="Permiso revocado: la tarea no corrió (TAREA_CANCELADA).")
    else:
        TrabajoCola.objects.filter(pk=trabajo.pk).update(estado="terminada", terminada_en=timezone.now(), duracion_ms=ms, error="",
                                                         resultado=_resumen(res))
        registrar_despacho("TAREA_TERMINADA", {"trabajo": trabajo.id, "tarea": trabajo.nombre, "rfc": trabajo.rfc, "duracion_ms": ms},
                           usuario=trabajo.usuario)
    return TrabajoCola.objects.get(pk=trabajo.pk)


def recientes(usuario, limite=200):
    """Las últimas tareas que la persona puede ver: el socio, todas; un contador, las de sus empresas."""
    from .models import Asignacion
    qs = TrabajoCola.objects.order_by("-id")
    if not getattr(getattr(usuario, "perfil", None), "es_socio", False):
        hoy = timezone.localdate()
        rfcs = [a.empresa.rfc for a in Asignacion.objects.filter(usuario=usuario, rol="contador").select_related("empresa") if a.vigente(hoy)]
        qs = qs.filter(rfc__in=rfcs)
    return list(qs[:limite])
