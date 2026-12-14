"""F03A · Pantallas de cartera (B-22): antigüedad y controles, estado de cuenta por tercero a una fecha, comparación
externa por UUID y marcas comerciales. Aquí todo es consulta: los saldos sólo los mueve `contabilizar()` al validar,
póliza por póliza. La empresa y el periodo salen de la ruta.
"""
from datetime import date

from django.contrib import messages
from django.http import Http404, HttpResponse, HttpResponseBadRequest
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from despacho import reloj
from despacho.bitacora import registrar
from despacho.permisos import puede, requiere

from . import cartera, consultas, parametros
from .catalogo import ErrorCatalogo
from .models import DocumentoCartera, SeguimientoRep, Tercero
from .originales import MAX_BYTES, leer_carga
from .views import _base

TIPOS = {"clientes": "CXC", "proveedores": "CXP"}
RUTA = {v: k for k, v in TIPOS.items()}


def _tipo(clave):
    if clave not in TIPOS:
        raise Http404("La cartera es de clientes o de proveedores.")
    return TIPOS[clave]


def _corte(request, periodo):
    """Fecha de corte: la que pida la persona; si no, el fin del periodo de la ruta (o el día operativo si aún no termina)."""
    cruda = (request.GET.get("corte") or request.POST.get("corte") or "").strip()
    if cruda:
        try:
            return date.fromisoformat(cruda), True
        except ValueError:
            messages.error(request, f"«{cruda}» no es una fecha válida (AAAA-MM-DD): se muestra el corte del periodo.")
    ini, fin = consultas.limites(periodo)
    hoy = reloj.hoy()
    return (hoy if ini <= hoy < fin else fin), False


def _menu(tipo):
    return dict(m_cli="on" if tipo == "CXC" else "", m_prov="on" if tipo == "CXP" else "")


@requiere("ver")
def cartera_general(request, rfc, periodo, clave):
    """Antigüedad por vencimiento, control submayor = mayor (RQ-19) y los reportes que salen de la cartera (§8.6)."""
    tipo = _tipo(clave)
    corte, elegido = _corte(request, periodo)
    a = cartera.antiguedad(tipo, corte)
    ctx = request.contexto
    return render(request, "libro/cartera.html", _base(
        request, a=a, tipo=tipo, clave=clave, corte=corte, corte_elegido=elegido, tramos=cartera.TRAMOS, hoy=reloj.hoy(),
        comparaciones=cartera.comparaciones(tipo, limite=5), parametros=parametros.todos(corte),
        puede_comparar=puede(ctx.rol, "comparar_cartera"), puede_parametros=puede(ctx.rol, "definir_parametro"), **_menu(tipo)))


def _tercero(tercero_id):
    t = Tercero.objects.filter(pk=tercero_id).first()
    if t is None:
        raise Http404("El tercero no existe en esta empresa.")
    return t


@requiere("ver")
def estado_de_cuenta(request, rfc, periodo, clave, tercero_id):
    """B-22 · Estado de cuenta de un tercero a una fecha: documentos, parcialidades, IVA, REP y anticipos."""
    tipo = _tipo(clave)
    t = _tercero(tercero_id)
    corte, elegido = _corte(request, periodo)
    e = cartera.estado_de_cuenta(t, tipo, corte)
    ctx = request.contexto
    comp = None
    if str(request.GET.get("comparacion", "")).isdigit():
        comp = next((c for c in cartera.comparaciones(tipo, t, limite=50) if c.id == int(request.GET["comparacion"])), None)
    ini, fin = consultas.limites(periodo)
    anterior = consultas.limites(consultas.periodo_anterior(periodo))[1]
    return render(request, "libro/estado_cuenta.html", _base(
        request, e=e, t=t, tipo=tipo, clave=clave, corte=corte, corte_elegido=elegido, hoy=reloj.hoy(), fin_periodo=fin, fin_anterior=anterior,
        comparaciones=cartera.comparaciones(tipo, t, limite=5), comparacion=comp,
        puede_comparar=puede(ctx.rol, "comparar_cartera"), puede_marcar=puede(ctx.rol, "marcar_cartera"),
        puede_exportar=puede(ctx.rol, "exportar"), **_menu(tipo)))


@requiere("exportar")
def exportar_estado_de_cuenta(request, rfc, periodo, clave, tercero_id):
    """Exportación con RFC en el nombre y en el contenido, y con el corte aplicado (V-42)."""
    tipo = _tipo(clave)
    t = _tercero(tercero_id)
    corte, _ = _corte(request, periodo)
    texto, n = cartera.csv_estado_de_cuenta(cartera.estado_de_cuenta(t, tipo, corte))
    registrar("EXPORTACION", {"reporte": "estado_de_cuenta", "filtros": {"tipo": tipo, "tercero": t.id, "corte": corte.isoformat()}, "renglones": n})
    resp = HttpResponse(texto.encode("utf-8-sig"), content_type="text/csv; charset=utf-8")
    resp["Content-Disposition"] = (f'attachment; filename="estado_de_cuenta_{request.contexto.rfc}_{t.rfc}_{corte:%Y%m%d}_'
                                   f'{timezone.localtime():%Y%m%d_%H%M}.csv"')
    return resp


@requiere("comparar_cartera")
@require_POST
def comparar(request, rfc, periodo, clave):
    """F03A.5 · Carga la relación del cliente o de su agente de cobranza y la compara por UUID. No toca el libro."""
    tipo = _tipo(clave)
    corte, _ = _corte(request, periodo)
    t = _tercero(request.POST["tercero_id"]) if str(request.POST.get("tercero_id", "")).isdigit() else None
    destino = (redirect("libro:estado_de_cuenta", rfc=rfc, periodo=periodo, clave=clave, tercero_id=t.id) if t is not None
               else redirect("libro:cartera", rfc=rfc, periodo=periodo, clave=clave))
    archivo = request.FILES.get("archivo")
    if archivo is None:
        messages.error(request, "CMP-1 · Elige el archivo CSV con la relación (columnas uuid, folio y saldo).")
        return destino
    contenido = leer_carga(archivo, MAX_BYTES)
    if contenido is None:
        messages.error(request, "CMP-3 · El archivo excede el tamaño permitido.")
        return destino
    try:
        comp, nueva = cartera.comparar_externa(archivo.name, contenido, tipo, corte, t)
    except cartera.ErrorCartera as e:
        messages.error(request, f"{e.codigo} · {e.mensaje}")
        return destino
    texto = (f"Comparación al {corte:%d/%m/%Y}: {comp.coinciden} coinciden, {comp.diferentes} con diferencia, "
             f"{comp.solo_despacho} que ellos no traen y {comp.solo_externo} que el despacho no tiene. El libro no cambia.")
    (messages.success if nueva else messages.info)(request, texto if nueva else f"Esa relación ya se había comparado con ese corte; 0 efectos. {texto}")
    if "sin total de control" in getattr(comp, "lectura", ""):
        messages.warning(request, f"Leída {comp.lectura}.")
    # F14.4 · Con diferencias que preguntar, el borrador del correo queda listo (idempotente por comparación). No sale solo: lo revisa
    # y lo envía una persona desde «Borradores». Quien sólo consulta no redacta (BOR-PERMISO), y la comparación vale igual.
    if puede(request.contexto.rol, "redactar_borrador") and any(f.get("clase") not in ("coincide", "en_transito") for f in comp.detalle):
        from . import borradores
        try:
            b, nuevo = borradores.preparar_diferencias(comp.id)
            messages.info(request, f"Borrador del correo de diferencias {'listo' if nuevo else 'ya estaba listo'} en «Borradores»: "
                                   f"«{b.asunto}». Revísalo y envíalo tú; el sistema no lo manda.")
        except borradores.ErrorBorrador as e:
            messages.warning(request, f"{e.codigo} · {e.mensaje}")
    destino["Location"] += f"?corte={corte.isoformat()}&comparacion={comp.id}#comparacion"
    return destino


@requiere("marcar_cartera")
@require_POST
def disputa(request, rfc, periodo, documento_id):
    """Eje comercial: poner o retirar «en disputa». No cambia el saldo."""
    d = DocumentoCartera.objects.filter(pk=documento_id).select_related("tercero").first()
    if d is None or d.tipo not in RUTA:
        raise Http404("El documento no existe en la cartera de esta empresa.")
    accion = request.POST.get("accion")
    if accion not in ("poner", "retirar"):
        return HttpResponseBadRequest("Acción no reconocida.")
    try:
        if accion == "poner":
            cartera.marcar_disputa(d, request.POST.get("motivo"))
            messages.success(request, f"{d.folio} quedó en disputa. Su saldo no cambia.")
        else:
            cartera.retirar_disputa(d, request.POST.get("motivo"))
            messages.success(request, f"Se retiró la disputa de {d.folio}.")
    except cartera.ErrorCartera as e:
        messages.error(request, f"{e.codigo} · {e.mensaje}")
    destino = redirect("libro:estado_de_cuenta", rfc=rfc, periodo=periodo, clave=RUTA[d.tipo], tercero_id=d.tercero_id)
    if request.POST.get("corte"):
        destino["Location"] += f"?corte={_corte(request, periodo)[0].isoformat()}"
    return destino


@requiere("definir_parametro")
@require_POST
def definir_parametro(request, rfc, periodo, clave):
    """El contador cambia un plazo desde una fecha, con su fuente (regla 9). No reescribe documentos ya publicados."""
    _tipo(clave)
    try:
        desde = date.fromisoformat(request.POST.get("desde", ""))
    except ValueError:
        messages.error(request, "PAR-3 · Indica desde qué fecha vale (AAAA-MM-DD).")
    else:
        try:
            p = parametros.definir(request.POST.get("parametro"), request.POST.get("valor"), request.POST.get("fuente"), desde)
            messages.success(request, f"{parametros.nombre_de(p.clave)}: {p.valor} desde el {p.vigente_desde:%d/%m/%Y}. "
                                      "Los documentos ya publicados conservan su vencimiento.")
        except ErrorCatalogo as e:
            messages.error(request, f"{e.codigo} · {e.mensaje}")
    return redirect("libro:cartera", rfc=rfc, periodo=periodo, clave=clave)


# ══════════════════════════════════════════════════════════════════ F14.5 · Seguimiento de REP pendientes (MA-20)
@requiere("ver")
def seguimientos_rep(request, rfc, periodo):
    """Los REP pendientes por tercero del periodo: documentos, IVA detenido y estado. Actualizar y preparar el recordatorio es del
    auxiliar o el contador; cerrar, del fiscalista. Nada de esto cambia el papel de IVA."""
    from . import seguimiento_rep as sr
    ctx = request.contexto
    if request.method == "POST":
        accion = request.POST.get("accion")
        try:
            if accion == "actualizar":
                segs = sr.actualizar(periodo)
                messages.success(request, f"{sum(1 for s in segs if s.estado in sr.VIVOS)} seguimiento(s) vivo(s) de {len(segs)}.")
            elif accion == "recordatorios":
                nuevos = sr.preparar_recordatorios(periodo, f"{reloj.hoy():%Y-%m}")
                messages.success(request, f"{len(nuevos)} borrador(es) nuevo(s): revísalos y envíalos desde «Borradores».")
            elif accion == "cerrar":
                sid = str(request.POST.get("seguimiento") or "")
                if not sid.isdigit() or not SeguimientoRep.objects.filter(pk=int(sid)).exists():
                    raise Http404("El seguimiento no existe en esta empresa.")
                s = sr.cerrar(int(sid), request.POST.get("motivo"))
                messages.success(request, f"Seguimiento {s.id} cerrado por el fiscalista.")
            else:
                messages.error(request, "Acción desconocida.")
        except sr.ErrorSeguimiento as e:
            if e.codigo == "SEG-PERMISO":
                return render(request, "despacho/sin_permiso.html", {"permiso": "seguimiento de REP"}, status=403)
            messages.error(request, f"{e.codigo} · {e.mensaje}")
        return redirect("libro:seguimientos_rep", rfc=rfc, periodo=periodo)
    filas = sr.lista(periodo)
    return render(request, "libro/seguimiento_rep.html", _base(
        request, filas=filas, estados=sr.ESTADOS, vivos=sr.VIVOS, puede_seguir=puede(ctx.rol, "seguir_rep"),
        puede_cerrar=puede(ctx.rol, "cerrar_seguimiento_rep"), **_menu("CXC")))

