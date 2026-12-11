"""Control mínimo del periodo (RQ-40): abierto ⇄ cerrado, con el mismo bloqueo que usa contabilizar().

F01 sólo necesita que un periodo cerrado rechace pólizas (C03) y que cierre y validación se atiendan uno
tras otro (V-37). El cierre completo —lista de verificación, póliza de cierre, sellado, reapertura con
solicitud— es la fase F07 (M35). Aquí no hay pantalla: lo usa el contador desde el servicio.
"""
from django.db import connection

from despacho.bitacora import registrar
from despacho.contexto import actual, como_servicio_contable
from despacho.permisos import puede, rol_vigente

from .contabilidad import nombre_periodo


class ErrorPeriodo(ValueError):
    def __init__(self, codigo, mensaje):
        self.codigo, self.mensaje = codigo, mensaje
        super().__init__(f"{codigo} · {mensaje}")


def _cambiar(anio_mes, de, a, evento, motivo):
    ctx = actual()
    rol = rol_vigente(ctx.usuario, ctx.empresa)
    if rol != ctx.rol or not puede(rol, "controlar_periodo"):
        registrar("PERMISO_DENEGADO", {"permiso": "controlar_periodo", "periodo": anio_mes})
        raise ErrorPeriodo("PER-PERMISO", "Sólo el contador cierra o reabre un periodo.")
    motivo = " ".join(str(motivo or "").split())
    if not motivo:
        raise ErrorPeriodo("PER-MOTIVO", "Indica el motivo: queda en la bitácora.")
    with como_servicio_contable():
        with connection.cursor() as c:
            # Mismo bloqueo que contabilizar(): mientras una póliza se valida, el cierre espera; y al revés.
            c.execute("SELECT estado FROM periodo WHERE anio_mes = %s FOR UPDATE", [anio_mes])
            fila = c.fetchone()
            if fila is None:
                raise ErrorPeriodo("PER-NO-EXISTE", f"El periodo {anio_mes} no existe en esta empresa.")
            if fila[0] != de:
                raise ErrorPeriodo("PER-ESTADO", f"{nombre_periodo(anio_mes).capitalize()} no está {de}: está {fila[0]}.")
            c.execute("SELECT count(*) FROM poliza WHERE periodo = %s", [anio_mes])
            polizas = c.fetchone()[0]
            c.execute("UPDATE periodo SET estado = %s WHERE anio_mes = %s", [a, anio_mes])
        registrar(evento, {"periodo": anio_mes, "motivo": motivo, "polizas": polizas})
    return polizas


def cerrar_periodo(anio_mes, motivo):
    """El contador cierra el periodo: desde ese momento contabilizar() responde C03."""
    return _cambiar(anio_mes, "abierto", "cerrado", "PERIODO_CERRADO", motivo)


def reabrir_periodo(anio_mes, motivo):
    """Reapertura trazable: el motivo y quién la hizo quedan en la bitácora."""
    return _cambiar(anio_mes, "cerrado", "abierto", "PERIODO_REABIERTO", motivo)
