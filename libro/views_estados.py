"""F06 · Visor de estados financieros (M10 · B-25): mes, acumulado y comparativo; cada renglón abre su detalle.

La pantalla calcula y muestra. Lo único que guarda es la emisión congelada, y sólo cuando el contador aprueba lo que vio.
"""
from django.contrib import messages
from django.http import Http404
from django.shortcuts import redirect, render
from django.views.decorators.http import require_POST

from despacho import reloj
from despacho.permisos import puede, requiere

from . import estados
from .contabilidad import nombre_periodo
from .estados import ErrorEstados
from .models import EmisionEstado
from .views import _base


def _presentacion(request, periodo):
    """La presentación pedida; si no se pide, la de la emisión vigente o la primera que el ejercicio admite."""
    pedida = request.GET.get("presentacion") or request.POST.get("presentacion")
    if pedida in estados.PRESENTACIONES:
        return pedida
    v = estados.vigente(periodo)
    return v.presentacion if v else estados.presentaciones_permitidas(periodo)[0]


@requiere("ver")
def inicio(request, rfc, periodo):
    ctx = request.contexto
    pres = _presentacion(request, periodo)
    e = estados.calcular(periodo, pres)
    m = estados.marca(e)
    return render(request, "libro/estados.html", _base(
        request, c=e.contenido, e=e, marca=m, emision=None, pres=pres, presentaciones=estados.PRESENTACIONES,
        permitidas=estados.presentaciones_permitidas(periodo), nombre_pres=estados.PRESENTACIONES[pres], nombre_mes=nombre_periodo(periodo),
        emisiones=estados.emisiones(periodo), puede_emitir=puede(ctx.rol, "emitir_estados"), nombres_clase=estados.NOMBRE_CLASE,
        siguiente=(m["emision"].version + 1) if m["emision"] else 1, hoy=reloj.hoy()))


@requiere("ver")
@require_POST
def emitir(request, rfc, periodo):
    """«Aprobar y emitir vN»: el servicio revisa permiso, cobertura del mapa, cuadres y que la huella sea la que se vio."""
    P = request.POST
    pres = _presentacion(request, periodo)
    try:
        em, nueva = estados.emitir(periodo, P.get("huella", ""), pres, P.get("motivo", ""), P.get("nota", ""))
    except ErrorEstados as x:
        messages.error(request, f"{x.codigo} · {x.mensaje}")
        return redirect(f"{request.path.rsplit('emitir/', 1)[0]}?presentacion={pres}")
    if nueva:
        messages.success(request, f"Estados de {nombre_periodo(periodo)} emitidos: v{em.version}, huella {em.hash[:12]}…, mapa v{em.mapa_version_id}, "
                                  f"aprobó {em.aprobado_por}." + (f" Sustituye a la v{em.version - 1} con {len(em.diferencias)} diferencia(s)." if em.version > 1 else ""))
    else:
        messages.info(request, f"Sin cambios: los estados ya estaban emitidos como v{em.version}.")
    return redirect("libro:estados_emision", rfc=rfc, periodo=periodo, emision_id=em.id)


@requiere("ver")
def emision(request, rfc, periodo, emision_id):
    """La copia congelada: se muestra tal como se aprobó, aunque el libro o el mapa hayan cambiado después."""
    em = EmisionEstado.objects.filter(pk=emision_id).first()
    if em is None:
        raise Http404("Esa emisión no existe en esta empresa.")
    if em.periodo != periodo:                               # la copia se ve en su propio periodo: sus enlaces abren los auxiliares de ese mes
        return redirect("libro:estados_emision", rfc=rfc, periodo=em.periodo, emision_id=em.id)
    return render(request, "libro/estados.html", _base(
        request, c=em.contenido, e=None, marca=None, emision=em, pres=em.presentacion, presentaciones=estados.PRESENTACIONES,
        nombre_pres=estados.PRESENTACIONES[em.presentacion], nombre_mes=nombre_periodo(em.periodo), emisiones=estados.emisiones(em.periodo),
        puede_emitir=False, nombres_clase=estados.NOMBRE_CLASE, integra=estados.integra(em)))
