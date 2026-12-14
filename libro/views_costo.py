"""F15.6 · Pantalla «Costo de ventas»: el reporte de almacén entra por el buzón y deja la propuesta del periodo con su cotejo
contra el libro a la vista. La póliza se valida en «Por validar» (sólo el contador: C12) y la publica `contabilizar()`.

La empresa y el periodo salen de la ruta; ninguna acción de esta pantalla escribe en el diario.
"""
from django.contrib import messages
from django.shortcuts import redirect, render
from django.views.decorators.http import require_POST

from despacho.permisos import puede, requiere

from . import costo
from .contabilidad import nombre_periodo
from .models import Insumo
from .views import _base


@requiere("ver")
def inicio(request, rfc, periodo):
    r = costo.resumen(periodo)
    reportes = list(Insumo.objects.filter(tipo="reporte_almacen", periodo=periodo, duplicado_de__isnull=True)
                    .select_related("fuente").order_by("-id")[:20])
    return render(request, "libro/costo.html", _base(
        request, r=r, reportes=reportes, periodo_nombre=nombre_periodo(periodo), m_cie="on",
        puede_subir=puede(request.contexto.rol, "usar_buzon"), puede_validar=puede(request.contexto.rol, "contabilizar_reservada")))


@requiere("usar_buzon")
@require_POST
def reporte(request, rfc, periodo):
    """El reporte de almacén entra por el buzón (se guarda el original) y su proceso prepara la propuesta del periodo."""
    from . import buzon
    archivo = request.FILES.get("archivo")
    if archivo is None:
        messages.error(request, "COS-REPORTE · Elige el reporte de almacén (Excel o CSV).")
    elif archivo.size > buzon.MAX_BYTES:
        messages.error(request, "BUZ-TAMANO · " + buzon.CODIGOS["BUZ-TAMANO"])
    else:
        try:
            i = buzon.recibir(archivo.name, archivo.read(), canal="carga", periodo=periodo)
            messages.success(request, f"Reporte {i.fuente.nombre} recibido en el buzón (insumo {i.id}). Si cuadra por sí mismo, queda la "
                                      "propuesta de costo con su cotejo; la valida el contador en «Por validar».")
        except buzon.ErrorBuzon as e:
            messages.error(request, f"{e.codigo} · {e.mensaje}")
    return redirect("libro:costo", rfc=rfc, periodo=periodo)


@requiere("usar_buzon")
@require_POST
def preparar(request, rfc, periodo):
    """Prepara de nuevo la propuesta viva con el mismo original (el libro cambió desde que se preparó). 0 efectos si nada cambió."""
    import hashlib
    from .models import FuenteArchivo
    from .originales import ruta_absoluta
    viva = costo.resumen(periodo)["viva"]
    if viva is None:
        messages.error(request, "COS-REPORTE · No hay una propuesta de costo por validar en este periodo.")
        return redirect("libro:costo", rfc=rfc, periodo=periodo)
    fa = FuenteArchivo.objects.filter(pk=(viva.contenido or {}).get("fuente_id")).first()
    try:
        datos = ruta_absoluta(request.contexto.empresa, fa.ruta).read_bytes() if fa is not None else b""
    except OSError:
        fa = None                                          # el original no está: se dice, no un 500
    if fa is None or hashlib.sha256(datos).hexdigest() != fa.huella:
        messages.error(request, "COS-REPORTE · El original del reporte no coincide con su huella: no se prepara.")
        return redirect("libro:costo", rfc=rfc, periodo=periodo)
    try:
        r = costo.proponer(periodo, fa.nombre, datos)
        p = r["propuesta"]
        messages.success(request, f"Propuesta v{p.version} preparada de nuevo." if r["nueva"] else "Nada cambió: la propuesta sigue igual (0 efectos).")
    except costo.ErrorCosto as e:
        messages.error(request, f"{e.codigo} · {e.mensaje}")
    return redirect("libro:costo", rfc=rfc, periodo=periodo)
