"""Pantallas dentro de una empresa. El middleware ya fijó esquema y rol; aquí nunca se elige la empresa."""
import csv
import io

from django.contrib import messages
from django.db.models import Q
from django.http import HttpResponse
from django.shortcuts import redirect, render
from django.utils import timezone

from despacho.bitacora import registrar, verificar
from despacho.contexto import cache_get, cache_set
from despacho.permisos import PERMISOS, puede, requiere
from despacho.servicios import perfil_en

from .models import Bitacora, FuenteArchivo, Periodo, Sucursal
from .originales import celda_csv, guardar_original, leer_carga


def _periodo_actual():
    hoy = timezone.localdate().strftime("%Y-%m")
    p = Periodo.objects.filter(anio_mes=hoy).first() or Periodo.objects.order_by("-anio_mes").first()
    return p.anio_mes


def _base(request, **extra):
    ctx = request.contexto
    periodo = Periodo.objects.filter(anio_mes=ctx.periodo).first() if ctx.periodo else None
    sucursales = list(Sucursal.objects.all())
    d = dict(ctx=ctx, empresa=ctx.empresa, periodo=periodo, sucursales=sucursales,
             puede_subir=puede(ctx.rol, "subir_original"), puede_bitacora=puede(ctx.rol, "ver_bitacora"))
    d.update(extra)
    return d


@requiere("ver")
def inicio_empresa(request, rfc):
    return redirect("libro:inicio", rfc=request.contexto.rfc, periodo=_periodo_actual())


@requiere("ver")
def inicio(request, rfc, periodo):
    total = cache_get("total_originales")
    if total is None:
        total = FuenteArchivo.objects.count()
        cache_set("total_originales", total)
    perfil = perfil_en(timezone.localdate())
    return render(request, "libro/inicio.html", _base(request, total_originales=total, perfil=perfil,
                                                      permisos=sorted(p for p in PERMISOS if puede(request.contexto.rol, p))))


@requiere("ver")
def originales(request, rfc, periodo):
    if request.method == "POST":
        if not puede(request.contexto.rol, "subir_original"):
            registrar("PERMISO_DENEGADO", {"permiso": "subir_original", "ruta": request.path})
            return render(request, "despacho/sin_permiso.html", {"permiso": "subir originales"}, status=403)
        archivos = request.FILES.getlist("archivo")
        for f in archivos:
            contenido = leer_carga(f)
            if contenido is None:
                messages.error(request, f"{f.name}: excede 50 MB y no se cargó.")
                continue
            fa, nuevo = guardar_original(f.name, contenido)
            if nuevo:
                messages.success(request, f"{fa.nombre} registrado · huella {fa.huella[:12]}…")
            else:
                messages.info(request, f"{f.name}: duplicado, 0 efectos (ya estaba como registro {fa.id}).")
        return redirect("libro:originales", rfc=rfc, periodo=periodo)
    q = request.GET.get("q", "").strip()
    filas = FuenteArchivo.objects.all()
    if q:
        filas = filas.filter(Q(nombre__icontains=q) | Q(huella__startswith=q.lower()))
    return render(request, "libro/originales.html", _base(request, filas=filas[:200], q=q))


@requiere("exportar")
def exportar_originales(request, rfc, periodo):
    """Exportación con RFC en el nombre y en el contenido, y con los filtros aplicados (V-42)."""
    ctx = request.contexto
    q = request.GET.get("q", "").strip()
    filas = FuenteArchivo.objects.all()
    if q:
        filas = filas.filter(Q(nombre__icontains=q) | Q(huella__startswith=q.lower()))
    buf = io.StringIO()
    w = csv.writer(buf)
    ahora = timezone.localtime()
    for linea in (f"RFC: {ctx.rfc}", f"Razón social: {ctx.empresa.razon_social}", f"Periodo: {ctx.periodo}",
                  f"Filtros: q={q or '(ninguno)'}", f"Generado: {ahora:%Y-%m-%d %H:%M} por {ctx.nombre_usuario}"):
        w.writerow([f"# {linea}"])
    w.writerow(["id", "nombre", "tipo", "tamano", "huella", "recibido_por", "recibido_en"])
    n = 0
    for f in filas.order_by("id"):
        w.writerow([f.id, celda_csv(f.nombre), f.tipo, f.tamano, f.huella, f.recibido_por, timezone.localtime(f.recibido_en).isoformat()])
        n += 1
    registrar("EXPORTACION", {"reporte": "originales", "filtros": {"q": q}, "renglones": n})
    resp = HttpResponse(buf.getvalue().encode("utf-8-sig"), content_type="text/csv; charset=utf-8")
    resp["Content-Disposition"] = f'attachment; filename="originales_{ctx.rfc}_{ahora:%Y%m%d_%H%M}.csv"'
    return resp


@requiere("buscar")
def buscar(request, rfc, periodo):
    """Búsqueda universal (M09) limitada al RFC de la ruta."""
    q = request.GET.get("q", "").strip()
    originales_ = FuenteArchivo.objects.filter(Q(nombre__icontains=q) | Q(huella__startswith=q.lower()))[:50] if q else []
    eventos = []
    if q and puede(request.contexto.rol, "ver_bitacora"):
        eventos = Bitacora.objects.filter(Q(evento__icontains=q) | Q(usuario__icontains=q))[:50]
    polizas_, cuentas_, terceros_, documentos_ = [], [], [], []
    if q:
        from .catalogo import buscar_cuentas
        from .models import Poliza
        from .terceros import buscar_terceros
        polizas_ = Poliza.objects.filter(Q(folio__iexact=q) | Q(concepto__icontains=q))[:50]
        cuentas_ = buscar_cuentas(q, limite=50)
        terceros_ = buscar_terceros(q, limite=50)
        from .models import DocumentoFiscal
        filtro = Q(referencia__iexact=q) | Q(emisor_nombre__icontains=q) | Q(receptor_nombre__icontains=q) | Q(emisor_rfc__iexact=q) | Q(receptor_rfc__iexact=q)
        if len(q) >= 4 and all(ch in "0123456789abcdefABCDEF-" for ch in q):
            filtro |= Q(uuid__icontains=q.lower())
        documentos_ = DocumentoFiscal.objects.filter(filtro)[:50]
    return render(request, "libro/buscar.html", _base(request, q=q, originales=originales_, eventos=eventos, polizas=polizas_,
                                                      cuentas=cuentas_, terceros=terceros_, documentos=documentos_))


@requiere("ver_bitacora")
def bitacora(request, rfc, periodo):
    eventos = Bitacora.objects.all()[:300]
    return render(request, "libro/bitacora.html", _base(request, eventos=eventos, cadena=verificar()))
