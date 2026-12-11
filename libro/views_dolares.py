"""F04FX · Pantalla de dólares (M34 · prototipo B-26): tipos de cambio contable y fiscal, saldos en unidades y pesos,
valuación de cierre partida por partida, política DEC-37, flujo con efecto cambiario y papel del IVA fiscal.

La pantalla no escribe en el diario: «Validar valuación» llama a `contabilizar()` con la huella de lo que la persona vio,
una partida a la vez. La empresa y el periodo salen de la ruta.
"""
from datetime import date

from django.contrib import messages
from django.shortcuts import redirect, render
from django.views.decorators.http import require_POST

from despacho.permisos import puede, requiere

from . import dolares
from .catalogo import ErrorCatalogo
from .contabilidad import Rechazo, fm
from .dolares import ErrorDolares
from .views import _base

MENU = dict(m_bancos="on")


def _fecha(texto):
    try:
        return date.fromisoformat(str(texto or "").strip())
    except ValueError:
        return None


def _error(request, e):
    extra = f" {e.accion}" if isinstance(e, Rechazo) else ""
    messages.error(request, f"{e.codigo} · {e.mensaje}{extra}".strip())


def _volver(rfc, periodo):
    return redirect("libro:dolares", rfc=rfc, periodo=periodo)


@requiere("ver")
def inicio(request, rfc, periodo):
    rol = request.contexto.rol
    r = dolares.resumen(periodo)
    return render(request, "libro/dolares.html", _base(
        request, r=r, finalidades=dolares.FINALIDADES, puede_valuar=puede(rol, "contabilizar_reservada"),
        puede_tipo=puede(rol, "definir_tipo_cambio"), puede_fiscal=puede(rol, "definir_tipo_fiscal"),
        puede_habilitar=puede(rol, "habilitar_moneda"), puede_politica=puede(rol, "definir_parametro"), **MENU))


@requiere("habilitar_moneda")
@require_POST
def habilitar(request, rfc, periodo):
    try:
        hecho = dolares.habilitar_moneda(request.POST.get("moneda") or "USD")
        messages.success(request, "Dólares habilitados: " + ("; ".join(hecho) if hecho else "ya estaban habilitados (0 efectos)") + ".")
    except (ErrorDolares, ErrorCatalogo) as e:
        _error(request, e)
    return _volver(rfc, periodo)


@requiere("definir_tipo_fiscal")
@require_POST
def tipo(request, rfc, periodo):
    P = request.POST
    fecha = _fecha(P.get("fecha"))
    try:
        if fecha is None:
            raise ErrorDolares("TC-DATOS", "Indica la fecha de uso del tipo de cambio.")
        r = dolares.registrar_tipo(P.get("moneda") or "USD", fecha, (P.get("valor") or "").strip().replace(",", ""),
                                   finalidad=P.get("finalidad") or "contable", referencia=P.get("referencia"),
                                   determinacion=_fecha(P.get("determinacion")), publicacion=_fecha(P.get("publicacion")),
                                   motivo=P.get("motivo") or "")
        t = r.tipo
        if r.nuevo:
            extra = f" {r.repreparadas} propuesta(s) que lo esperaban se prepararon de nuevo." if r.repreparadas else ""
            messages.success(request, f"Tipo {t.finalidad} de {t.moneda} del {t.fecha:%d/%m/%Y}: {dolares.fmt_tc(t.valor)} "
                                      f"({dolares.NOMBRE_FUENTE[t.fuente]}; determinado el {t.fecha_determinacion:%d/%m}, publicado el "
                                      f"{t.fecha_publicacion:%d/%m}).{extra}")
        else:
            messages.info(request, f"Ese tipo ya estaba registrado así: 0 efectos ({dolares.fmt_tc(t.valor)}).")
    except ErrorDolares as e:
        _error(request, e)
    return _volver(rfc, periodo)


@requiere("contabilizar_reservada")
@require_POST
def valuar(request, rfc, periodo):
    """Una valuación = una decisión del contador sobre la partida que vio (huella). Repetirla no genera otra póliza."""
    try:
        r = dolares.validar_valuacion(periodo, request.POST.get("partida") or "", request.POST.get("huella") or "", rfc)
        if r.nuevo:
            messages.success(request, f"Valuación publicada: {r.folio}. Sólo esa partida.")
        else:
            messages.info(request, f"Esa partida ya estaba valuada en el mes ({r.folio}): 0 pólizas nuevas.")
    except (ErrorDolares, Rechazo) as e:
        _error(request, e)
    return _volver(rfc, periodo)


@requiere("contabilizar_reservada")
@require_POST
def revertir(request, rfc, periodo):
    try:
        vid = request.POST.get("valuacion") or ""
        r = dolares.revertir_valuacion(periodo, int(vid) if vid.isdigit() else 0, request.POST.get("huella") or "", rfc)
        messages.success(request, f"Reversión del día 1 publicada: {r.folio}." if r.nuevo else f"Ya estaba revertida ({r.folio}): 0 pólizas nuevas.")
    except (ErrorDolares, Rechazo) as e:
        _error(request, e)
    return _volver(rfc, periodo)


@requiere("definir_parametro")
@require_POST
def politica(request, rfc, periodo):
    desde = _fecha(request.POST.get("desde"))
    try:
        if desde is None:
            raise ErrorDolares("PAR-3", "Indica desde qué fecha rige la política.")
        con = request.POST.get("con_reversion") == "1"
        dolares.definir_politica(con, request.POST.get("fuente"), desde)
        messages.success(request, f"Política de valuación desde el {desde:%d/%m/%Y}: {'con' if con else 'sin'} reversión el día 1 (DEC-37).")
    except (ErrorDolares, ErrorCatalogo) as e:
        _error(request, e)
    return _volver(rfc, periodo)


__all__ = ["inicio", "habilitar", "tipo", "valuar", "revertir", "politica", "fm"]
