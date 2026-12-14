"""F13.3 · Interruptores por capacidad: lo que toca a terceros nace apagado y sólo lo mueve el socio (regla 7 del prompt maestro).

Generaliza el patrón de `InterruptorIA` (que se queda como está): un renglón por movimiento, el último de cada clave manda y
sin renglones la capacidad está apagada. Mover una capacidad exige motivo y queda en la bitácora del despacho.
"""
from .bitacora import registrar_despacho
from .models import CAPACIDADES, Capacidad

NOMBRES = dict(CAPACIDADES)


class ErrorCapacidad(ValueError):
    def __init__(self, codigo, mensaje):
        self.codigo, self.mensaje = codigo, mensaje
        super().__init__(f"{codigo} · {mensaje}")


def ultima(clave):
    return Capacidad.objects.filter(clave=clave).order_by("-id").first()


def encendida(clave):
    """¿Está encendida la capacidad? Una clave desconocida cuenta como apagada (nunca se enciende por error de dedo)."""
    if clave not in NOMBRES:
        return False
    c = ultima(clave)
    return bool(c is not None and c.encendida)


def exigir(clave):
    """Para servicios y vistas: si la capacidad está apagada, se niega con código (la ruta responde «apagado por el socio»)."""
    if not encendida(clave):
        raise ErrorCapacidad("CAP-APAGADA", f"«{NOMBRES.get(clave, clave)}» está apagada por el socio.")


def estado():
    filas = []
    for clave, nombre in CAPACIDADES:
        c = ultima(clave)
        filas.append(dict(clave=clave, nombre=nombre, encendida=bool(c and c.encendida), por=c.por if c else "",
                          en=c.en if c else None, motivo=c.motivo if c else "Nunca se ha encendido"))
    return filas


def mover(usuario, clave, encender, motivo):
    motivo = " ".join(str(motivo or "").split())
    if not getattr(getattr(usuario, "perfil", None), "es_socio", False):
        registrar_despacho("PERMISO_DENEGADO", {"permiso": "capacidad", "clave": clave}, usuario=getattr(usuario, "username", "sistema"))
        raise ErrorCapacidad("CAP-PERMISO", "Las capacidades las mueve el socio.")
    if clave not in NOMBRES:
        raise ErrorCapacidad("CAP-CLAVE", f"No existe la capacidad «{str(clave)[:40]}».")
    if len(motivo) < 5:
        raise ErrorCapacidad("CAP-MOTIVO", "Indica el motivo (al menos 5 caracteres): queda en la bitácora del despacho.")
    actual = ultima(clave)
    if (actual is not None and actual.encendida == encender) or (actual is None and not encender):
        return actual                                          # ya estaba así: 0 efectos
    c = Capacidad.objects.create(clave=clave, encendida=encender, motivo=motivo[:500], por=usuario.username)
    registrar_despacho("CAPACIDAD_ENCENDIDA" if encender else "CAPACIDAD_APAGADA", {"clave": clave, "motivo": motivo[:300]},
                       usuario=usuario.username, rol="socio")
    return c
