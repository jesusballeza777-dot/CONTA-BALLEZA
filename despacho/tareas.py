"""Tareas de fondo con contexto de empresa. El permiso se verifica al iniciar y antes de cada escritura (M32)."""
from django.contrib.auth import get_user_model
from django.db import transaction

from .bitacora import registrar_despacho
from .contexto import contexto_empresa
from .models import Empresa
from .permisos import entrada_permitida, rol_vigente


class TareaCancelada(Exception):
    pass


CANCELADA = object()       # lo que devuelve `ejecutar_tarea(..., senal_cancelada=True)` si el permiso ya no estaba vigente


def ejecutar_tarea(rfc, usuario, nombre, funcion, atomica=True, senal_cancelada=False):
    """Ejecuta `funcion(ctx)` como `usuario` en la empresa `rfc`. La función llama `ctx.verificar()` antes de escribir.

    Si el permiso se revocó, la tarea se cancela sin escribir (todo en una transacción) y queda en bitácora.
    `atomica=False` es para tareas largas hechas de pasos independientes e idempotentes (el análisis de los agentes de F08,
    que espera a un servicio externo): cada paso escribe en su propia transacción y no retiene el candado de la bitácora.
    """
    if isinstance(usuario, str):
        usuario = get_user_model().objects.get(username=usuario)
    empresa = Empresa.objects.get(rfc=rfc)

    inicial = []

    def verificar():
        rol = rol_vigente(usuario, empresa)
        if rol is None or not entrada_permitida(empresa, rol):
            raise TareaCancelada(f"{usuario.username} ya no tiene permiso en {rfc}")
        if inicial and rol != inicial[0]:
            # La tarea corre con el rol con que empezó: si cambió (p. ej. de contador a auxiliar) no sigue con el viejo.
            raise TareaCancelada(f"{usuario.username} ya no es {inicial[0]} en {rfc}")
        return rol

    try:
        rol = verificar()
        inicial.append(rol)
        with contexto_empresa(empresa, usuario, rol) as ctx:
            ctx.verificar = verificar
            if not atomica:
                return funcion(ctx)
            with transaction.atomic():
                return funcion(ctx)
    except TareaCancelada as e:
        registrar_despacho("TAREA_CANCELADA", {"tarea": nombre, "rfc": rfc, "motivo": str(e)}, usuario=usuario.username)
        return CANCELADA if senal_cancelada else None
