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


def _cambiar(anio_mes, de, a, evento, motivo, permiso="controlar_periodo"):
    ctx = actual()
    rol = rol_vigente(ctx.usuario, ctx.empresa)
    if rol != ctx.rol or not puede(rol, permiso):
        registrar("PERMISO_DENEGADO", {"permiso": permiso, "periodo": anio_mes})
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
    """El contador cierra el periodo: desde ese momento contabilizar() responde C03.

    F04 · RQ-29 también al cerrar: no se cierra con una aplicación que contradiga a su layout vigente ni con una
    rectificación sin resolver (C11).
    """
    from . import bancos
    from .models import Rectificacion
    autorizado = puede(actual().rol, "controlar_periodo")          # quien no puede cerrar recibe PER-PERMISO, no el detalle
    diferencias = bancos.verificar_layout(anio_mes) if autorizado else []
    pendientes = list(Rectificacion.objects.filter(estado="pendiente", poliza__periodo=anio_mes).values_list("mov_id", flat=True)) if autorizado else []
    if diferencias or pendientes:
        detalle = "; ".join(diferencias[:3]) or f"rectificación pendiente de {', '.join(pendientes[:3])}"
        registrar("CIERRE_DETENIDO", {"periodo": anio_mes, "codigo": "C11", "diferencias": diferencias[:20], "rectificaciones": pendientes[:20]})
        raise ErrorPeriodo("C11", f"{nombre_periodo(anio_mes).capitalize()} no se cierra: hay aplicaciones que no coinciden con su layout "
                                  f"vigente (RQ-29). {detalle}.")
    return _cambiar(anio_mes, "abierto", "cerrado", "PERIODO_CERRADO", motivo)


def reabrir_periodo(anio_mes, motivo, reapertura=None):
    """Reapertura trazable: el motivo y quién la hizo quedan en la bitácora.

    F07 · M31: un periodo con cierre liberado no se reabre de un golpe; pasa por su solicitud de reapertura (evidencia,
    diferencia esperada, firmas), que deja el cierre anterior como «reabierto» antes de llegar aquí. Cuando la reapertura
    llevó la firma del socio (DEC-40), es su cofirma la que la ejecuta.
    """
    from .models import Cierre, Reapertura
    if Cierre.objects.filter(periodo=anio_mes, estado="cerrado").exists():
        raise ErrorPeriodo("PER-CIERRE", f"{nombre_periodo(anio_mes).capitalize()} tiene un cierre liberado: se reabre con solicitud "
                                         "de reapertura (evidencia, diferencia esperada y firmas), desde «Cierre».")
    permiso = "controlar_periodo"
    if reapertura is not None:
        r = Reapertura.objects.filter(pk=reapertura, periodo=anio_mes, estado="reabierta").first()
        if r is None:
            raise ErrorPeriodo("PER-CIERRE", "La solicitud de reapertura no está autorizada para este periodo.")
        if r.cofirmada_por is not None and r.cofirmada_por == actual().nombre_usuario:
            permiso = "cofirmar_reapertura"
    return _cambiar(anio_mes, "cerrado", "abierto", "PERIODO_REABIERTO", motivo, permiso=permiso)
