"""F11 · Pantallas de reportes (M12 · B-25 · §10.4) y portal del dueño (M15 · B-28).

«Reportes» trae el catálogo, los reportes fijos, el diseñador de plantillas con vista previa y contraste contra el
mayor, y la exportación a Excel y PDF de lo mismo que se ve. Todo es consulta: nada de aquí escribe en el diario.
El portal del dueño es otra cosa: un rol que no es del despacho y que sólo ve los paquetes publicados de su empresa.
La empresa y el periodo salen de la ruta.
"""
import json
from urllib.parse import urlencode

from django.contrib import messages
from django.http import Http404, HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST

from despacho.bitacora import registrar
from despacho.permisos import puede, requiere

from . import expediente, exportar, reportes
from .contabilidad import nombre_periodo
from .expediente import ErrorExpediente
from .models import Paquete, PlantillaReporte, Tercero
from .reportes import ErrorReporte
from .views import _base

MENU = dict(m_rep="on")
MAX_FILTROS, MAX_FORMULAS = 6, 4


def _error(request, e):
    messages.error(request, f"{e.codigo} · {e.mensaje}")


def _entero(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def _url(request, periodo, enlace, base=""):
    """A dónde abre el detalle de un renglón (cada cifra abre su detalle)."""
    if not enlace:
        return ""
    rfc, que = request.contexto.rfc, enlace[0]
    if que == "poliza":
        return reverse("libro:poliza", args=[rfc, periodo, enlace[1]])
    if que == "reporte":
        return reverse("libro:reporte", args=[rfc, periodo, enlace[1]]) + f"?tercero={enlace[2]}"
    if que == "cuenta":
        return reverse("libro:mayor", args=[rfc, periodo]) + "?" + urlencode({"cuenta": enlace[1]})
    if que == "movimiento":
        return reverse("libro:banco_movimiento", args=[rfc, periodo, enlace[1]])
    if que == "estados":
        return reverse("libro:estados", args=[rfc, periodo])
    if que == "grupo":
        return base + "?" + urlencode({"abrir": 1, **{f"g_{k}": v for k, v in enlace[1].items()}})
    return ""


def _pintar(request, periodo, r, base=""):
    cuerpo, pie = reportes.tabla(r)
    return dict(r=r, cuerpo=[(celdas, _url(request, periodo, enlace, base)) for celdas, enlace in cuerpo], pie=pie)


def _exportar(request, r, formato):
    """Excel o PDF de lo mismo que se ve, con su encabezado. Deja rastro de quién exportó qué."""
    if not puede(request.contexto.rol, "exportar"):
        registrar("PERMISO_DENEGADO", {"permiso": "exportar", "ruta": request.path})
        return render(request, "despacho/sin_permiso.html", {"permiso": "exportar"}, status=403)
    empresa = request.contexto.empresa
    datos = (exportar.excel if formato == "xlsx" else exportar.pdf)([r], empresa)
    registrar("REPORTE_EXPORTADO", {"reporte": r.clave, "periodo": r.periodo, "formato": formato, "filtros": r.filtros, "version": r.version,
                                    "renglones": len(r.filas)})
    resp = HttpResponse(datos, content_type=exportar.XLSX if formato == "xlsx" else exportar.PDF)
    resp["Content-Disposition"] = f'attachment; filename="{exportar.nombre_archivo(r, empresa, formato)}"'
    return resp


# ══════════════════════════════════════════════════════════════════════════════ Catálogo y reportes fijos
@requiere("ver")
def inicio(request, rfc, periodo):
    catalogo = []
    for e in reportes.CATALOGO:
        if e.destino[0] == "reporte":
            url = reverse("libro:reporte", args=[rfc, periodo, e.destino[1]])
        else:
            url = reverse(f"libro:{e.destino[1]}", args=[rfc, periodo, *e.destino[2:]])
        catalogo.append(dict(e=e, url=url, propio=e.destino[0] == "reporte"))
    plantillas = reportes.plantillas()
    for p in plantillas:
        p.nombre_estado = reportes.ESTADOS[p.estado]
    return render(request, "libro/reportes.html", _base(
        request, periodo_nombre=nombre_periodo(periodo), catalogo=catalogo, plantillas=plantillas,
        puede_disenar=puede(request.contexto.rol, "disenar_reporte"), **MENU))


@requiere("ver")
def reporte(request, rfc, periodo, clave):
    tercero = _entero(request.GET.get("tercero"))
    nivel = "detalle" if request.GET.get("nivel") == "detalle" else "resumen"
    if tercero is not None and not Tercero.objects.filter(pk=tercero).exists():
        raise Http404("Ese tercero no existe en esta empresa.")
    try:
        r = reportes.fijo(clave, periodo, tercero=tercero, nivel=nivel)
    except ErrorReporte as e:
        raise Http404(e.mensaje) from None
    formato = request.GET.get("formato")
    if formato in ("xlsx", "pdf"):
        return _exportar(request, r, formato)
    q = {k: v for k, v in (("tercero", tercero), ("nivel", nivel if tercero is None and clave in reportes.CON_DETALLE else None)) if v}
    return render(request, "libro/reporte.html", _base(
        request, periodo_nombre=nombre_periodo(periodo), clave=clave, tercero=tercero, nivel=nivel, con_detalle=clave in reportes.CON_DETALLE,
        consulta=urlencode(q), volver=reverse("libro:reporte", args=[rfc, periodo, clave]) if tercero is not None else "",
        puede_exportar=puede(request.contexto.rol, "exportar"), **_pintar(request, periodo, r), **MENU))


# ══════════════════════════════════════════════════════════════════════════════ F14.1 · MA-08 · Cédula de conciliación
@requiere("ver")
def conciliacion(request, rfc, periodo):
    """Las cédulas de conciliación del periodo, una por cuenta con movimiento, exportables en Excel y PDF."""
    from .models import CuentaBancaria
    cuentas = reportes.cuentas_con_movimiento(periodo)
    cb_id = _entero(request.GET.get("cuenta"))
    formato = request.GET.get("formato")
    if cb_id is not None:
        cb = CuentaBancaria.objects.filter(pk=cb_id).first()
        if cb is None:
            raise Http404("Esa cuenta no existe en esta empresa.")
        if formato in ("xlsx", "pdf"):
            return _exportar_cedula(request, cb, periodo, formato)
    filas = []
    for cb in cuentas:
        resumen, detalle, extra = reportes.cedula_conciliacion(cb, periodo)
        filas.append(dict(cb=cb, resumen=_pintar(request, periodo, resumen), detalle=len(detalle.filas), extra=extra,
                          avisos=resumen.avisos))
    return render(request, "libro/reporte_conciliacion.html", _base(
        request, periodo_nombre=nombre_periodo(periodo), filas=filas, puede_exportar=puede(request.contexto.rol, "exportar"), **MENU))


def _exportar_cedula(request, cb, periodo, formato):
    if not puede(request.contexto.rol, "exportar"):
        registrar("PERMISO_DENEGADO", {"permiso": "exportar", "ruta": request.path})
        return render(request, "despacho/sin_permiso.html", {"permiso": "exportar"}, status=403)
    empresa = request.contexto.empresa
    resumen, detalle, extra = reportes.cedula_conciliacion(cb, periodo)
    datos = (exportar.excel if formato == "xlsx" else exportar.pdf)([resumen, detalle], empresa, extra=extra)
    registrar("REPORTE_EXPORTADO", {"reporte": f"conciliacion|{cb.cuenta_id}", "periodo": periodo, "formato": formato,
                                    "huella": dict(extra)["Huella"], "renglones": len(detalle.filas)})
    resp = HttpResponse(datos, content_type=exportar.XLSX if formato == "xlsx" else exportar.PDF)
    resp["Content-Disposition"] = f'attachment; filename="{empresa.rfc}_{periodo}_conciliacion_{cb.cuenta_id}.{formato}"'
    return resp


# ══════════════════════════════════════════════════════════════════════════════ Generador: diseñador y plantillas
def _definicion_del_formulario(P):
    """La definición tal como la armó la persona en el diseñador. Lo que venga se valida después contra la lista cerrada."""
    cruda = (P.get("definicion_json") or "").strip()
    if cruda:
        try:
            return json.loads(cruda)
        except ValueError:
            raise ErrorReporte("REP-DEF", "La definición pegada no es JSON válido.") from None
    fuente = P.get("fuente", "")
    d = dict(fuente=fuente, columnas=P.getlist("columnas"), agrupar=P.getlist("agrupar"), filtros=[], formulas=[])
    for i in range(1, MAX_FILTROS + 1):
        if P.get(f"f{i}_campo"):
            d["filtros"].append([P.get(f"f{i}_campo"), P.get(f"f{i}_op", ""), P.get(f"f{i}_valor", "")])
    for i in range(1, MAX_FORMULAS + 1):
        if P.get(f"x{i}_titulo") or P.get(f"x{i}_a"):
            d["formulas"].append(dict(titulo=P.get(f"x{i}_titulo", ""), a=P.get(f"x{i}_a", ""), op=P.get(f"x{i}_op", ""), b=P.get(f"x{i}_b", "")))
    if P.get("orden_campo"):
        d["orden"] = [P.get("orden_campo"), "desc" if P.get("orden_sentido") == "desc" else "asc"]
    return d


def _presentable(d):
    """Una definición rechazada vuelve a la pantalla para corregirla: sólo con la forma que la pantalla sabe pintar (R7)."""
    if not isinstance(d, dict):
        return None

    def textos(v):
        return [x for x in v if isinstance(x, str)] if isinstance(v, list) else []
    orden = d.get("orden")
    return dict(fuente=d.get("fuente") if isinstance(d.get("fuente"), str) else "", columnas=textos(d.get("columnas")), agrupar=textos(d.get("agrupar")),
                filtros=[[str(x) for x in f] for f in (d.get("filtros") if isinstance(d.get("filtros"), list) else [])
                         if isinstance(f, (list, tuple)) and len(f) == 3 and not any(isinstance(x, (list, dict)) for x in f)],
                formulas=[{k: str(f.get(k, "")) for k in ("titulo", "a", "op", "b")} for f in (d.get("formulas") if isinstance(d.get("formulas"), list) else [])
                          if isinstance(f, dict)],
                orden=[str(orden[0]), str(orden[1])] if isinstance(orden, list) and len(orden) == 2 and not any(isinstance(x, (list, dict)) for x in orden) else [])


def _fuentes(definicion):
    """Las fuentes con sus campos, marcando lo que la definición en pantalla ya eligió."""
    d = definicion or {}
    out = []
    for clave, f in reportes.FUENTES.items():
        suya = d.get("fuente") == clave
        out.append(dict(clave=clave, titulo=f["titulo"], elegida=suya,
                        campos=[dict(clave=k, titulo=c.titulo, medida=c.medida, columna=suya and k in d.get("columnas", []),
                                     agrupa=suya and k in d.get("agrupar", [])) for k, c in f["campos"].items()]))
    return out


@requiere("ver")
def disenar(request, rfc, periodo):
    """Diseñador: se arma la definición, se ve la vista previa con su contraste contra el mayor y, si se quiere, se guarda
    como borrador. Publicar es otro paso, del contador."""
    ctx = request.contexto
    P = request.POST
    definicion, vista, plantilla, nombre, clave = None, None, None, "", ""
    if request.method == "GET" and request.GET.get("plantilla"):
        plantilla = PlantillaReporte.objects.filter(pk=_entero(request.GET.get("plantilla"))).first()
        if plantilla is None:
            raise Http404("Esa plantilla no existe en esta empresa.")
        definicion, nombre, clave = plantilla.definicion, plantilla.nombre, plantilla.clave
    if request.method == "POST":
        nombre, clave = P.get("nombre", ""), P.get("clave", "")
        try:
            definicion = _definicion_del_formulario(P)
            definicion = reportes.validar(definicion)
            if P.get("accion") == "guardar":
                plantilla = reportes.guardar_borrador(clave, nombre, definicion)
                messages.success(request, f"Borrador de «{plantilla.clave}» v{plantilla.version} guardado. Falta que el contador lo publique.")
                return redirect(reverse("libro:reportes_disenar", args=[rfc, periodo]) + f"?plantilla={plantilla.id}")
        except ErrorReporte as e:
            _error(request, e)
            definicion = _presentable(definicion)
    if definicion:
        try:
            r = reportes.ejecutar(definicion, periodo, titulo=nombre or "Vista previa")
            vista = _pintar(request, periodo, r)
            vista["cuerpo"] = [(celdas, "") for celdas, _u in vista["cuerpo"][:200]]        # la vista previa no navega
            vista["recortada"] = len(r.filas) > 200
        except ErrorReporte as e:
            if request.method == "GET":
                _error(request, e)
    if plantilla is not None:
        plantilla.nombre_estado = reportes.ESTADOS[plantilla.estado]
    d = definicion or {}
    filtros = (d.get("filtros", []) + [["", "", ""]] * MAX_FILTROS)[:MAX_FILTROS]
    formulas = (d.get("formulas", []) + [dict(titulo="", a="", op="", b="")] * MAX_FORMULAS)[:MAX_FORMULAS]
    return render(request, "libro/reporte_disenar.html", _base(
        request, periodo_nombre=nombre_periodo(periodo), fuentes=_fuentes(definicion), definicion=definicion, vista=vista, plantilla=plantilla,
        nombre=nombre, clave=clave, filtros=[(i, f) for i, f in enumerate(filtros, 1)], formulas=[(i, f) for i, f in enumerate(formulas, 1)],
        operadores=reportes.OPERADORES, operaciones=reportes.OPERACIONES, orden=d.get("orden") or ["", "asc"],
        definicion_json=json.dumps(definicion, ensure_ascii=False, indent=1) if definicion else "",
        max_columnas=reportes.MAX_COLUMNAS, puede_disenar=puede(ctx.rol, "disenar_reporte"), puede_publicar=puede(ctx.rol, "publicar_reporte"),
        **MENU))


@requiere("ver")
@require_POST
def plantilla_accion(request, rfc, periodo):
    P, que = request.POST, request.POST.get("accion", "")
    try:
        if que == "publicar":
            p = reportes.publicar(_entero(P.get("plantilla")), P.get("huella_vista", ""), periodo, P.get("motivo", ""))
            messages.success(request, f"Plantilla «{p.clave}» v{p.version} publicada: su fuente cuadró con el mayor en {nombre_periodo(periodo)}.")
            return redirect("libro:reporte_plantilla", rfc=rfc, periodo=periodo, clave=p.clave)
        if que == "retirar":
            p = reportes.retirar(_entero(P.get("plantilla")), P.get("motivo", ""))
            messages.success(request, f"Plantilla «{p.clave}» v{p.version} retirada: queda en el historial.")
        else:
            messages.error(request, "Acción desconocida.")
    except ErrorReporte as e:
        _error(request, e)
        if P.get("plantilla"):
            return redirect(reverse("libro:reportes_disenar", args=[rfc, periodo]) + f"?plantilla={_entero(P.get('plantilla')) or ''}")
    return redirect("libro:reportes", rfc=rfc, periodo=periodo)


@requiere("ver")
def plantilla(request, rfc, periodo, clave):
    """Corre la plantilla publicada (o, con `v=N`, una versión del historial) sobre el periodo de la ruta."""
    v = _entero(request.GET.get("v"))
    p = PlantillaReporte.objects.filter(clave=clave, version=v).first() if v else reportes.publicada(clave)
    if p is None or (p.estado == "borrador" and not puede(request.contexto.rol, "disenar_reporte")):
        raise Http404("Esa plantilla no está publicada en esta empresa.")
    abrir = None
    if request.GET.get("abrir"):
        abrir = {k[2:]: val for k, val in request.GET.items() if k.startswith("g_")}
    try:
        r = reportes.correr(p, periodo, abrir=abrir)
    except ErrorReporte as e:
        _error(request, e)
        return redirect("libro:reportes", rfc=rfc, periodo=periodo)
    formato = request.GET.get("formato")
    if formato in ("xlsx", "pdf"):
        return _exportar(request, r, formato)
    base = reverse("libro:reporte_plantilla", args=[rfc, periodo, clave])
    consulta = {k: val for k, val in request.GET.items() if k == "v" or k == "abrir" or k.startswith("g_")}
    historial = reportes.historial(clave)
    for h in historial:
        h.nombre_estado = reportes.ESTADOS[h.estado]
    return render(request, "libro/reporte.html", _base(
        request, periodo_nombre=nombre_periodo(periodo), clave=clave, plantilla=p, historial=historial, consulta=urlencode(consulta),
        volver=base + (f"?v={v}" if v else "") if abrir else "", puede_exportar=puede(request.contexto.rol, "exportar"),
        puede_disenar=puede(request.contexto.rol, "disenar_reporte"), **_pintar(request, periodo, r, base), **MENU))


# ══════════════════════════════════════════════════════════════════════════════ Archivos del paquete y portal del dueño
def _descarga(request, paquete_id, clave, formato, publicados):
    q = Paquete.objects.select_related("cierre", "emision")
    if publicados:
        q = q.filter(estado__in=("publicado", "sustituido"), entregas__medio="portal").distinct()
    p = q.filter(pk=paquete_id).first()
    if p is None:
        raise Http404("Ese paquete no está disponible.")
    try:
        nombre, tipo, datos = expediente.archivo(p, clave, formato)
    except ErrorExpediente as e:
        raise Http404(e.mensaje) from None
    resp = HttpResponse(datos, content_type=tipo)
    resp["Content-Disposition"] = f'attachment; filename="{nombre}"'
    return resp


@requiere("ver")
def paquete_archivo(request, rfc, periodo, paquete_id, clave, formato):
    """Un documento del paquete (B-28) para quien trabaja en el despacho: sale de la copia congelada."""
    return _descarga(request, paquete_id, clave, formato, publicados=False)


@requiere("ver_paquete_publicado")
def dueno(request, rfc, periodo):
    """Portal del dueño: sólo los paquetes que el despacho publicó por el portal. Nada interno."""
    paquetes = expediente.publicados_en_portal()
    for p in paquetes:
        p.periodo_nombre = nombre_periodo(p.periodo)
        p.documentos = expediente.documentos(p)
        p.entregas_portal = list(p.entregas.filter(medio="portal"))
        p.kpis = [(etiqueta, p.contenido["kpis"][k]) for k, etiqueta in expediente.KPIS]
        p.vigente = p.estado == "publicado"
        # M04 · La fecha que ve el dueño es la de SU publicación en el portal, no la de una entrega previa por otro medio.
        p.publicado_portal = min(en.publicada_en for en in p.entregas_portal)
    for p in paquetes:
        # M04 · Si la versión que lo sustituye también está en el portal, se nombra; si no, se dice que aún no se publica aquí.
        p.sustituto = min((x for x in paquetes if x.periodo == p.periodo and x.version > p.version), key=lambda x: x.version, default=None)
    return render(request, "libro/dueno.html", _base(
        request, paquetes=paquetes, puede_acusar=puede(request.contexto.rol, "acusar_recibo"), es_dueno=request.contexto.rol == "dueno"))


@requiere("ver_paquete_publicado")
def dueno_archivo(request, rfc, periodo, paquete_id, clave, formato):
    return _descarga(request, paquete_id, clave, formato, publicados=True)


@requiere("acusar_recibo")
@require_POST
def dueno_acuse(request, rfc, periodo):
    try:
        en = expediente.acusar_recibo(_entero(request.POST.get("entrega")))
        messages.success(request, f"Acuse registrado: recibiste el paquete v{en.paquete.version} de {nombre_periodo(en.paquete.periodo)}.")
    except ErrorExpediente as e:
        _error(request, e)
    return redirect("libro:dueno", rfc=rfc, periodo=periodo)


__all__ = ["inicio", "reporte", "disenar", "plantilla", "plantilla_accion", "paquete_archivo", "dueno", "dueno_archivo", "dueno_acuse"]
