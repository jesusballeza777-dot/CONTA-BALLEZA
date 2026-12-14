"""Regla 9 · Pantalla «Parámetros»: plazos, políticas y decisiones del contador con fuente y vigencia.

Leer es de quien ve la empresa; definir es del contador (`definir_parametro`, también lo vigila `parametros.definir`). Primero
van las decisiones que F14 dejó como mecanismo (ficha ágil, muestreo, evidencia del layout, tolerancia de redondeo): mientras
sigan «pendientes», lo que depende de ellas se detiene con su código o se queda en lo conservador.
"""
from datetime import date

from django.contrib import messages
from django.shortcuts import redirect, render
from django.views.decorators.http import require_POST

from despacho import reloj
from despacho.permisos import puede, requiere

from . import parametros
from .catalogo import ErrorCatalogo
from .views import _base


def _filas(fecha):
    out = []
    for clave, nombre, p in parametros.todos(fecha):
        tipo = parametros.tipo_de(clave)
        out.append(dict(clave=clave, nombre=nombre, p=p, tipo=tipo, opciones=parametros.OPCIONES.get(clave, ()),
                        tope=parametros.TOPES.get(clave)))
    return out


@requiere("ver")
def inicio(request, rfc, periodo):
    hoy = reloj.hoy()
    filas = _filas(hoy)
    por_clave = {f["clave"]: f for f in filas}
    decisiones = []
    for clave, referencia in parametros.DECISIONES:
        f = dict(por_clave[clave], referencia=referencia)
        f["pendiente"] = (parametros.decision(clave, hoy) == parametros.PENDIENTE)
        decisiones.append(f)
    otros = [f for f in filas if f["clave"] not in {c for c, _ in parametros.DECISIONES}]
    return render(request, "libro/parametros.html", _base(
        request, hoy=hoy, decisiones=decisiones, otros=otros, puede_definir=puede(request.contexto.rol, "definir_parametro")))


@requiere("definir_parametro")
@require_POST
def definir(request, rfc, periodo):
    P = request.POST
    try:
        desde = date.fromisoformat(str(P.get("desde") or ""))
    except ValueError:
        messages.error(request, "PAR-3 · Indica desde qué fecha vale (AAAA-MM-DD).")
    else:
        try:
            p = parametros.definir(P.get("parametro"), P.get("valor"), P.get("fuente"), desde)
            messages.success(request, f"{p.clave}: {p.valor} desde el {p.vigente_desde:%d/%m/%Y}. El valor anterior conserva su vigencia.")
        except ErrorCatalogo as e:
            messages.error(request, f"{e.codigo} · {e.mensaje}")
    return redirect("libro:parametros", rfc=rfc, periodo=periodo)
