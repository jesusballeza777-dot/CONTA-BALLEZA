"""F06A · Pantallas de activos fijos (M26 · B-26): catálogo, cuotas del mes, ficha con la tabla contable y fiscal lado a
lado, papel de diferencias, baja o venta y la declaración del contador (HZ-19).

La pantalla no escribe en el diario: «Validar cuota» y «Validar baja» llaman a `contabilizar()` con la huella de lo que el
contador vio, un activo a la vez. La empresa y el periodo salen de la ruta.
"""
from datetime import date

from django.contrib import messages
from django.http import Http404
from django.shortcuts import redirect, render
from django.views.decorators.http import require_POST

from despacho.permisos import puede, requiere

from . import activos, consultas
from .activos import ErrorActivo
from .contabilidad import Rechazo, fm, nombre_periodo
from .models import Activo, Sucursal
from .views import _base

MENU = dict(m_act="on")


def _fecha(texto):
    try:
        return date.fromisoformat(str(texto or "").strip())
    except ValueError:
        return None


def _error(request, e):
    extra = f" {e.accion}" if isinstance(e, Rechazo) else ""
    messages.error(request, f"{e.codigo} · {e.mensaje}{extra}".strip())


def _permisos(request):
    rol = request.contexto.rol
    return dict(puede_mantener=puede(rol, "mantener_activos"), puede_validar=puede(rol, "validar_depreciacion"))


def _opciones():
    return dict(categorias=activos.CATEGORIAS, cuentas_costo=activos.cuentas_de_costo(), cuentas_dep=activos.cuentas_de_depreciacion(),
                cuentas_gasto=activos.cuentas_de_gasto(), todas_sucursales=list(Sucursal.objects.all()))


@requiere("ver")
def inicio(request, rfc, periodo):
    _, fin = consultas.limites(periodo)
    compras = activos.candidatos(fin)
    for l in compras:
        l.sugerida = activos.sugerencia_fiscal("computo", l.poliza.fecha_economica, l.debe)
    return render(request, "libro/activos.html", _base(
        request, fin=fin, periodo_nombre=nombre_periodo(periodo), catalogo=activos.catalogo_de_activos(fin), cuotas=activos.cuotas(periodo),
        compras=compras, cuadre=activos.cuadre(fin), papel=activos.papel_fiscal(periodo), cierre=activos.estado_para_cierre(periodo),
        declaracion=activos.declaracion(periodo), clases_declaracion=activos.CLASES_DECLARACION,
        tasas={k: activos.sugerencia_fiscal(k, fin) for k in activos.CATEGORIAS}, **_opciones(), **_permisos(request), **MENU))


@requiere("ver")
def ficha(request, rfc, periodo, activo_id):
    a = Activo.objects.select_related("cuenta", "cuenta_depreciacion", "cuenta_gasto", "poliza").filter(pk=activo_id).first()
    if a is None:
        raise Http404("Ese activo no existe en esta empresa.")
    ini, fin = consultas.limites(periodo)
    costo, acumulada = activos.costo_y_acumulada(a, fin)
    baja = activos._baja(a)
    G = request.GET
    previa, error_baja = None, ""
    if G.get("baja") in ("baja", "venta") and baja is None and a.estado == "confirmado":
        try:
            previa = activos.proponer_baja(a.id, G.get("baja"), _fecha(G.get("fecha")), G.get("motivo"), precio=G.get("precio"), iva=G.get("iva"),
                                           cuenta_por_cobrar=G.get("cuenta_por_cobrar"), cuenta_resultado=G.get("cuenta_resultado"))
            previa["lineas"] = [dict(cuenta=l["cuenta"], debe=l.get("debe") or "", haber=l.get("haber") or "") for l in previa["contenido"]["lineas"]]
        except ErrorActivo as e:
            error_baja = f"{e.codigo} · {e.mensaje}"
    filas = activos.tabla(a)
    return render(request, "libro/activo.html", _base(
        request, a=a, estado=activos.estado_de(a, fin), categoria=activos.CATEGORIAS[a.categoria], fin=fin, costo=costo, acumulada=acumulada,
        libros=costo - acumulada, baja=baja, mejoras=list(a.mejoras.all()), filas=filas, total_plan=sum((f.cuota.importe for f in filas if f.cuota), consultas.CERO),
        total_fiscal=sum((f.fiscal for f in filas), consultas.CERO), previa=previa, error_baja=error_baja, G=G,
        compras=activos.candidatos(fin), cuentas_cxc=activos.cuentas_por_cobrar_de_inversion(), cuentas_resultado=activos.cuentas_de_resultado(),
        aviso_fiscal=activos.AVISO_FISCAL, **_permisos(request), **MENU))


@requiere("ver")
@require_POST
def accion(request, rfc, periodo):
    """Una acción, un evento. Cada servicio revisa su permiso; lo que publica pasa por contabilizar() con su huella."""
    P = request.POST
    a = P.get("accion", "")
    destino = redirect("libro:activos", rfc=rfc, periodo=periodo)
    try:
        activo_id = int(P.get("activo") or 0)
        if activo_id:
            destino = redirect("libro:activo", rfc=rfc, periodo=periodo, activo_id=activo_id)
        if a == "confirmar":
            x = activos.confirmar_ficha(
                descripcion=P.get("descripcion"), categoria=P.get("categoria"), fecha_uso=_fecha(P.get("fecha_uso")), vida_meses=P.get("vida_meses"),
                tasa_fiscal=P.get("tasa_fiscal"), linea_id=int(P.get("linea") or 0) or None, costo=P.get("costo"),
                fecha_adquisicion=_fecha(P.get("fecha_adquisicion")), cuenta=P.get("cuenta"), evidencia=P.get("evidencia"),
                valor_residual=P.get("valor_residual") or "0", cuenta_depreciacion=P.get("cuenta_depreciacion"), cuenta_gasto=P.get("cuenta_gasto"),
                sucursal=P.get("sucursal"), meses_previos=P.get("meses_previos") or 0, depreciacion_previa=P.get("depreciacion_previa") or "0",
                primer_mes=P.get("primer_mes") or None, moi_deducible=P.get("moi_deducible"), fuente_fiscal=P.get("fuente_fiscal"))
            messages.success(request, f"Ficha {x.clave} confirmada: {x.vida_meses} meses de vida útil y tasa fiscal de {x.tasa_fiscal} % validadas por "
                                      f"{x.confirmado_por}. Primera cuota: {nombre_periodo(x.primer_mes)}.")
            destino = redirect("libro:activo", rfc=rfc, periodo=periodo, activo_id=x.id)
        elif a == "anular":
            x = activos.anular_ficha(activo_id, P.get("motivo"))
            messages.info(request, f"Ficha {x.clave} anulada. Su compra vuelve a «Compras de activo sin ficha».")
        elif a == "mejora":
            m = activos.registrar_mejora(activo_id, linea_id=int(P.get("linea") or 0) or None, importe=P.get("importe"), fecha=_fecha(P.get("fecha")),
                                         evidencia=P.get("evidencia"), desde_mes=P.get("desde_mes") or None, meses_adicionales=P.get("meses_adicionales") or 0)
            messages.success(request, f"Mejora de {fm(m.importe)} capitalizada desde {nombre_periodo(m.desde_mes)}: la cuota se recalcula desde ese mes.")
        elif a == "cuota":
            r = activos.validar_cuota(periodo, activo_id, P.get("huella") or "", rfc)
            destino = redirect("libro:activos", rfc=rfc, periodo=periodo)
            if r.nuevo:
                messages.success(request, f"Cuota validada: póliza {r.folio}.")
            else:
                messages.info(request, f"La cuota de {nombre_periodo(periodo)} ya estaba publicada ({r.folio}): 0 efectos.")
        elif a == "baja":
            r = activos.validar_baja(activo_id, P.get("clase"), _fecha(P.get("fecha")), P.get("motivo"), P.get("huella") or "", rfc, periodo,
                                     precio=P.get("precio"), iva=P.get("iva"), cuenta_por_cobrar=P.get("cuenta_por_cobrar"),
                                     cuenta_resultado=P.get("cuenta_resultado"))
            messages.success(request, f"{'Venta' if P.get('clase') == 'venta' else 'Baja'} publicada: póliza {r.folio}." if r.nuevo
                             else f"La baja ya estaba publicada ({r.folio}): 0 efectos.")
        elif a == "declarar":
            d = activos.declarar(periodo, P.get("clase"), P.get("texto"))
            messages.success(request, f"Declaración registrada desde {nombre_periodo(d.periodo)}: {d.texto}")
        elif a == "retirar":
            d = activos.retirar_declaracion(int(P.get("declaracion") or 0), P.get("motivo"))
            messages.info(request, f"Declaración de {nombre_periodo(d.periodo)} retirada.")
        else:
            raise Http404
    except (ErrorActivo, Rechazo) as e:
        _error(request, e)
    except ValueError:
        messages.error(request, "ACT-0 · La solicitud no se pudo leer: vuelve a intentarlo desde la pantalla.")
    return destino
