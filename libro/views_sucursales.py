"""F05.4 · Pantalla de sucursales (M35): reporte por sucursal y consolidado, «Por asignar» y reglas de reparto.

La pantalla prepara y registra eventos al lado del diario; ninguna acción edita una línea publicada.
"""
import csv
import io
from datetime import date

from django.contrib import messages
from django.http import Http404, HttpResponse
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from despacho.bitacora import registrar
from despacho.permisos import puede, requiere

from . import consultas, sucursales
from .models import Cuenta, DocumentoFiscal, Sucursal, Tercero
from .originales import celda_csv
from .sucursales import ErrorSucursal
from .views import _base


def _fecha(texto):
    try:
        return date.fromisoformat(str(texto or "").strip())
    except ValueError:
        return None


def _rango(request, periodo):
    ini, fin = consultas.limites(periodo)
    desde, hasta = _fecha(request.GET.get("desde")) or ini, _fecha(request.GET.get("hasta")) or fin
    if desde > hasta:
        desde, hasta = ini, fin
    return desde, hasta, (desde, hasta) == (ini, fin)


def _tabla(rep):
    """El reporte como renglones planos para la plantilla y el CSV: una celda por columna (sucursales, «Por asignar», total)."""
    cols = list(rep.columnas) + [None]
    filas = []
    for s in rep.secciones:
        for f in s.filas:
            filas.append(dict(clase="cuenta", cuenta=f.cuenta, nombre=f.cuenta.nombre, celdas=[f.por_sucursal.get(c, consultas.CERO) for c in cols],
                              total=f.total))
        filas.append(dict(clase="seccion", nombre=s.nombre, celdas=[s.totales.get(c, consultas.CERO) for c in cols], total=s.total))
    resultado = [rep.resultado.get(c, consultas.CERO) for c in cols]
    return cols, filas, resultado


@requiere("ver")
def inicio(request, rfc, periodo):
    ctx = request.contexto
    desde, hasta, completo = _rango(request, periodo)
    d = sucursales.dimension()
    rep = sucursales.reporte(desde, hasta)
    cols, filas, resultado = _tabla(rep)
    pend = sucursales.pendientes(desde, hasta)
    vig = sucursales.vigentes(hasta)
    return render(request, "libro/sucursales.html", _base(
        request, dim=d, rep=rep, cols=cols, filas=filas, resultado=resultado, desde=desde, hasta=hasta, completo=completo,
        pendientes=pend, por_asignar=sum((p.importe for p in pend), consultas.CERO), asignaciones=sucursales.asignaciones(desde, hasta),
        reglas=sucursales.reglas(), vigentes=vig, todas=list(Sucursal.objects.all()),
        cuentas_resultados=list(Cuenta.objects.filter(tipo="resultados", afectable=True, estado="activa").order_by("codigo")),
        proveedores=list(Tercero.objects.filter(roles__rol="proveedor").distinct().order_by("nombre")),
        puede_mantener=puede(ctx.rol, "mantener_sucursales"), puede_proponer=puede(ctx.rol, "proponer_reparto"),
        puede_aprobar=puede(ctx.rol, "aprobar_reparto"), puede_asignar=puede(ctx.rol, "asignar_sucursal"),
        puede_nombrar=puede(ctx.rol, "nombrar_responsable"), personas=sucursales.personas()))


@requiere("exportar")
def exportar(request, rfc, periodo):
    """Reporte por sucursal en CSV: RFC, rango y moneda en el encabezado; «Por asignar» y consolidado como columnas."""
    ctx = request.contexto
    desde, hasta, _ = _rango(request, periodo)
    rep = sucursales.reporte(desde, hasta)
    cols, filas, resultado = _tabla(rep)
    buf = io.StringIO()
    w = csv.writer(buf)
    ahora = timezone.localtime()
    for linea in (f"RFC: {ctx.rfc}", f"Razón social: {ctx.empresa.razon_social}", f"Periodo: {periodo}",
                  f"Rango: {desde:%Y-%m-%d} a {hasta:%Y-%m-%d}", f"Moneda: importes en {ctx.empresa.moneda_registro}",
                  "Filtros: (ninguno)", f"Generado: {ahora:%Y-%m-%d %H:%M} por {ctx.nombre_usuario}"):
        w.writerow([f"# {linea}"])
    d = sucursales.dimension()
    if not d.activa:
        w.writerow(["# Esta empresa no lleva sucursales: el reporte no reparte nada. El resultado de la empresa está en los estados financieros."])
    elif rep.antes:
        # Regla 7: lo anterior a la dimensión no desaparece en silencio del archivo.
        w.writerow([f"# Las filas y columnas sólo incluyen movimientos desde el {d.vigente_desde:%Y-%m-%d}, cuando la empresa empezó a llevar "
                    f"sucursales. Lo anterior del rango va en el renglón «ANTES DE LLEVAR SUCURSALES»."])
    if rep.revertido:
        w.writerow([f"# «{sucursales.POR_ASIGNAR}» incluye {rep.revertido} de pólizas revertidas en otro periodo: su par las cancela y no se asignan."])
    w.writerow(["cuenta", "nombre"] + [c or sucursales.POR_ASIGNAR for c in cols] + ["consolidado"])
    for f in filas:
        w.writerow([f["cuenta"].codigo if f["clase"] == "cuenta" else "", celda_csv(f["nombre"] if f["clase"] == "cuenta" else f"TOTAL {f['nombre']}")]
                   + f["celdas"] + [f["total"]])
    w.writerow(["", "RESULTADO"] + resultado + [rep.consolidado - rep.antes])
    if rep.antes:
        w.writerow(["", "ANTES DE LLEVAR SUCURSALES"] + [""] * len(resultado) + [rep.antes])
        w.writerow(["", "RESULTADO DE LA EMPRESA EN EL RANGO"] + [""] * len(resultado) + [rep.consolidado])
    registrar("EXPORTACION", {"reporte": "sucursales", "filtros": {"periodo": periodo, "desde": desde.isoformat(), "hasta": hasta.isoformat()},
                              "renglones": len(filas)})
    resp = HttpResponse(buf.getvalue().encode("utf-8-sig"), content_type="text/csv; charset=utf-8")
    resp["Content-Disposition"] = f'attachment; filename="sucursales_{ctx.rfc}_{desde:%Y%m%d}_{hasta:%Y%m%d}_{ahora:%Y%m%d_%H%M}.csv"'
    return resp


def _partes(P, prefijo):
    """{sucursal: valor} de los campos «<prefijo>_<CÓDIGO>» del formulario."""
    return {k[len(prefijo) + 1:]: v for k, v in P.items() if k.startswith(prefijo + "_") and str(v).strip()}


@requiere("ver")
@require_POST
def accion(request, rfc, periodo):
    """Una acción, un evento. Cada servicio revisa su permiso y deja su huella en la bitácora."""
    P = request.POST
    a = P.get("accion", "")
    try:
        if a == "activar":
            d = sucursales.activar(_fecha(P.get("desde")))
            messages.success(request, f"La empresa lleva sucursales desde el {d.vigente_desde:%d/%m/%Y}.")
        elif a == "alta":
            s = sucursales.alta(P.get("codigo"), P.get("nombre"), _fecha(P.get("desde")), P.get("lugar"))
            messages.success(request, f"Sucursal {s.codigo} {s.nombre} dada de alta.")
        elif a == "lugar":
            s = sucursales.definir_lugar(P.get("codigo"), P.get("lugar"))
            messages.success(request, f"Sucursal {s.codigo}: lugar de expedición {s.lugar_expedicion or '(ninguno)'}. Las propuestas sin validar se prepararon de nuevo.")
        elif a == "regla_proponer":
            r = sucursales.proponer_regla(P.get("cuenta"), _partes(P, "pct"), _fecha(P.get("desde")), P.get("motivo"),
                                          tercero_id=int(P["tercero"]) if str(P.get("tercero", "")).isdigit() else None)
            messages.success(request, f"Regla de reparto #{r.id} propuesta: rige cuando la apruebe el contador.")
        elif a == "regla_aprobar":
            r = sucursales.aprobar_regla(int(P.get("regla") or 0))
            messages.success(request, f"Regla de reparto #{r.id} aprobada desde el {r.vigente_desde:%d/%m/%Y}. Las propuestas sin validar se prepararon de nuevo.")
        elif a == "regla_descartar":
            r = sucursales.descartar_regla(int(P.get("regla") or 0))
            messages.info(request, f"Regla de reparto #{r.id} descartada.")
        elif a == "asignar":
            linea = int(P.get("linea") or 0)
            if P.get("modo") == "regla":
                x = sucursales.asignar(linea, regla_id=int(P.get("regla") or 0), motivo=P.get("motivo", ""))
            else:
                x = sucursales.asignar(linea, partes=_partes(P, "imp"), motivo=P.get("motivo", ""))
            messages.success(request, f"Línea asignada (evento #{x.id}): Σ asignaciones = importe original. La póliza no cambió.")
        elif a == "anular":
            x = sucursales.anular_asignacion(int(P.get("asignacion") or 0), P.get("motivo"))
            messages.info(request, f"Asignación #{x.id} anulada: la línea vuelve a «Por asignar».")
        elif a == "responsable":
            sucursales.nombrar_responsable(int(P.get("linea") or 0), P.get("responsable"))
            messages.success(request, "Responsable nombrado.")
        else:
            raise Http404
    except ErrorSucursal as e:
        messages.error(request, f"{e.codigo} · {e.mensaje}")
    except ValueError:
        messages.error(request, "SUC-0 · La solicitud no se pudo leer: vuelve a intentarlo desde la pantalla.")
    destino = redirect("libro:sucursales", rfc=rfc, periodo=periodo)
    volver = P.get("volver", "")
    if volver.startswith("?") and volver.isprintable():
        destino["Location"] += volver[:200]
    return destino


@requiere("asignar_sucursal")
@require_POST
def documento_sucursal(request, rfc, periodo, documento_id):
    """Una persona dice de qué sucursal es un comprobante. Su propuesta sin validar se prepara de nuevo."""
    if not DocumentoFiscal.objects.filter(pk=documento_id).exists():
        raise Http404
    try:
        doc = sucursales.decir_del_documento(documento_id, request.POST.get("sucursal"), request.POST.get("motivo"))
        messages.success(request, f"{doc.referencia}: sucursal registrada. Su propuesta se preparó de nuevo.")
    except ErrorSucursal as e:
        messages.error(request, f"{e.codigo} · {e.mensaje}")
    return redirect("libro:factura", rfc=rfc, periodo=periodo, documento_id=documento_id)
