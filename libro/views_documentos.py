"""F01V · Facturas (M04) y bandeja «Por validar» (M06, B-16).

La ingesta registra y prepara; la bandeja muestra UNA propuesta con su origen (XML), su asiento y su efecto
esperado, y un solo botón: «Validar esta póliza». No existe «validar todas» (regla 2).
"""
from datetime import timedelta
from decimal import Decimal

from django.contrib import messages
from django.http import Http404, HttpResponseBadRequest
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from despacho.bitacora import registrar
from despacho.permisos import puede, requiere

from . import consultas, ingesta, preparacion
from . import terceros as svc_terceros
from .cfdi import IMPUESTOS, MAX_XML, TIPOS
from .contabilidad import NOMBRES_TIPO, Rechazo, contabilizar
from .models import DocumentoFiscal, IngestaRechazo, Periodo, Poliza, Propuesta
from .views import _base
from .views_nucleo import _lineas_para_pantalla, _totales

VIVAS = preparacion.VIVAS


def _mensaje(request, r):
    nivel = {"nuevo": messages.SUCCESS, "duplicado": messages.INFO, "rechazado": messages.ERROR}[r.estado]
    messages.add_message(request, nivel, f"{r.nombre}: {r.texto}")


def _periodo_de(fecha, respaldo):
    """Periodo de trabajo de una fecha si la empresa lo tiene; si no, el de la ruta."""
    per = fecha.strftime("%Y-%m")
    return per if Periodo.objects.filter(anio_mes=per).exists() else respaldo


def _tasas(doc):
    """IVA del comprobante como viene en el XML: [(«16 %», importe)], sin tasas escritas en el código."""
    out = []
    for t in doc.impuestos.get("traslados", []):
        if t.get("impuesto") != "002":
            out.append((IMPUESTOS.get(t.get("impuesto"), t.get("impuesto")), t.get("importe")))
        elif t.get("factor") == "Exento":
            out.append(("IVA exento", None))
        else:
            out.append((f"IVA {(Decimal(t['tasa']) * 100).normalize():f} %", t.get("importe")))
    return out


# ════════════════════════════════════════════════════════════════════════════════ M04 · Facturas
@requiere("ver")
def facturas(request, rfc, periodo):
    ctx = request.contexto
    if request.method == "POST":
        if not puede(ctx.rol, "subir_original"):
            registrar("PERMISO_DENEGADO", {"permiso": "subir_original", "ruta": request.path})
            return render(request, "despacho/sin_permiso.html", {"permiso": "cargar comprobantes"}, status=403)
        archivos = request.FILES.getlist("archivo")
        resultados = []
        for f in archivos:
            if not f.name.lower().endswith(".xml"):
                messages.error(request, f"{f.name}: en esta pantalla se cargan archivos XML de CFDI.")
                continue
            if f.size > MAX_XML:
                messages.error(request, f"{f.name}: excede 5 MB; no es un comprobante.")
                continue
            r = ingesta.registrar_cfdi(f.name, f.read())
            resultados.append(r)
            _mensaje(request, r)
        if not archivos:
            messages.error(request, "Elige al menos un archivo XML.")
        if len(resultados) == 1 and resultados[0].documento is not None:
            doc = resultados[0].documento
            prop = preparacion.propuesta_viva(doc)
            destino = _periodo_de(doc.fecha_economica, periodo)
            if prop is not None and prop.estado in VIVAS:
                return redirect(f"/e/{rfc}/{destino}/bandeja/?p={prop.id}")
            return redirect(f"/e/{rfc}/{destino}/facturas/")
        return redirect("libro:facturas", rfc=rfc, periodo=periodo)

    ini, fin = consultas.limites(periodo)
    sentido = request.GET.get("sentido") if request.GET.get("sentido") in ("emitido", "recibido") else None
    docs = DocumentoFiscal.objects.filter(fecha_economica__range=(ini, fin)).select_related("tercero", "fuente")
    if sentido:
        docs = docs.filter(rol=sentido)
    docs = list(docs)
    props = {}
    for p in Propuesta.objects.filter(documento_id__in=[d.id for d in docs]).exclude(estado="obsoleta").select_related("poliza"):
        props[p.documento_id] = p
    for d in docs:
        d.propuesta = props.get(d.id)
        d.sin_propuesta = "" if d.propuesta else preparacion.por_que_sin_propuesta(d)
        d.tipo_nombre = TIPOS.get(d.tipo, d.tipo)
    fuera = DocumentoFiscal.objects.exclude(fecha_economica__range=(ini, fin)).count()
    return render(request, "libro/facturas.html", _base(
        request, docs=docs, sentido=sentido, fuera=fuera, rechazos=IngestaRechazo.objects.all()[:20],
        ultima=DocumentoFiscal.objects.order_by("-registrado_en").first()))


# ════════════════════════════════════════════════════════════════════════════════ M06 · Bandeja
def _pendientes(periodo):
    ini, fin = consultas.limites(periodo)
    return Propuesta.objects.filter(fecha__range=(ini, fin), estado__in=VIVAS).select_related("documento", "documento__tercero")


def _pantalla_bandeja(request, periodo, prop=None, rechazo=None, status=200):
    ctx = request.contexto
    lista = list(_pendientes(periodo))
    for x in lista:
        x.tercero_nombre = (x.documento.tercero.nombre if x.documento and x.documento.tercero else
                            (x.documento.contraparte_nombre if x.documento else "—"))
    if prop is None and lista:
        prop = lista[0]
    ficha = None
    if prop is not None:
        doc = prop.documento
        p = prop.contenido
        cargos, abonos, diferencia = _totales(p)
        lineas = _lineas_para_pantalla(p)
        tercero = doc.tercero if doc else None
        por_confirmar = None
        if doc and tercero is not None and prop.estado in VIVAS and (tercero.estado == "propuesto" or not tercero.roles.filter(rol="cliente").exists()):
            por_confirmar = dict(tercero=tercero, rol="cliente", subcuenta=svc_terceros.subcuenta_propuesta("cliente", doc.moneda))
        ficha = dict(
            prop=prop, doc=doc, p=p, lineas=lineas, cargos=cargos, abonos=abonos, diferencia=diferencia,
            efecto=consultas.efecto_esperado(p.get("lineas", [])), tasas=_tasas(doc) if doc else [],
            tercero=tercero, por_confirmar=por_confirmar, tipo_nombre=NOMBRES_TIPO.get(p.get("tipo"), p.get("tipo")),
            validable=(prop.estado in VIVAS and not prop.pendiente and diferencia == 0 and bool(cargos)),
            fuera_de_periodo=prop.fecha.strftime("%Y-%m") != periodo)
    hoy = timezone.localdate()
    ini_hoy = timezone.make_aware(timezone.datetime.combine(hoy, timezone.datetime.min.time()))
    validadas_hoy = Propuesta.objects.filter(estado="validada", decidida_en__gte=ini_hoy, decidida_en__lt=ini_hoy + timedelta(days=1)).count()
    ini, fin = consultas.limites(periodo)
    ini_per = timezone.make_aware(timezone.datetime.combine(ini, timezone.datetime.min.time()))
    fin_per = timezone.make_aware(timezone.datetime.combine(fin + timedelta(days=1), timezone.datetime.min.time()))
    hecha = Poliza.objects.filter(pk=request.GET.get("hecha") or 0).first() if str(request.GET.get("hecha", "")).isdigit() else None
    if hecha is not None:
        hecha.cuenta_cartera = next((d.cuenta_id for d in hecha.documentos.all()), None)
    return render(request, "libro/bandeja.html", _base(
        request, lista=lista, ficha=ficha, rechazo=rechazo, validadas_hoy=validadas_hoy, hecha=hecha,
        rechazos=IngestaRechazo.objects.filter(registrado_en__gte=ini_per, registrado_en__lt=fin_per)[:20],
        ultima=DocumentoFiscal.objects.order_by("-registrado_en").first(),
        puede_validar=puede(ctx.rol, "contabilizar"), puede_confirmar=puede(ctx.rol, "editar_terceros")), status=status)


@requiere("ver")
def bandeja(request, rfc, periodo):
    """B-16 · Lista de propuestas por validar y la ficha de una: origen (XML), asiento y efecto esperado."""
    prop = None
    if request.GET.get("p"):
        prop = Propuesta.objects.filter(pk=request.GET.get("p")).select_related("documento", "documento__tercero", "poliza").first()
        if prop is None:
            raise Http404("La propuesta no existe en esta empresa.")
        if prop.estado == "obsoleta":
            viva = Propuesta.objects.filter(evento_tipo=prop.evento_tipo, evento_origen=prop.evento_origen).exclude(estado="obsoleta").first()
            if viva is not None:
                messages.info(request, f"La propuesta de {prop.referencia} se preparó de nuevo (v{viva.version}). Estás viendo la vigente.")
                return redirect(f"{request.path}?p={viva.id}")
        elif prop.estado in VIVAS and prop.documento is not None and puede(request.contexto.rol, "subir_original"):
            # Lo que se muestra es lo vigente: si cambió el tercero o la regla, se prepara la versión siguiente.
            vigente = preparacion.preparar(prop.documento)
            if vigente is not None and vigente.id != prop.id:
                return redirect(f"{request.path}?p={vigente.id}")
    return _pantalla_bandeja(request, periodo, prop)


@requiere("contabilizar")
@require_POST
def bandeja_validar(request, rfc, periodo):
    """Una decisión sobre UNA propuesta visible → contabilizar(). Se valida la versión vigente con la huella que la persona vio."""
    vista = Propuesta.objects.filter(pk=request.POST.get("propuesta_id") or 0).first()
    if vista is None:
        return HttpResponseBadRequest("Propuesta desconocida.")
    vigente = (Propuesta.objects.filter(evento_tipo=vista.evento_tipo, evento_origen=vista.evento_origen).exclude(estado="obsoleta")
               .select_related("documento", "documento__tercero").first()) or vista
    try:
        r = contabilizar(vigente.contenido, clave_idem=vigente.clave_idem, huella_vista=request.POST.get("huella_vista", ""),
                         rfc_ruta=rfc, periodo=periodo)
    except Rechazo as e:
        if vigente.estado in VIVAS:
            Propuesta.objects.filter(pk=vigente.pk, estado__in=VIVAS).update(error=f"{e.codigo} · {e.mensaje}")
            vigente.error = f"{e.codigo} · {e.mensaje}"
        return _pantalla_bandeja(request, periodo, vigente, rechazo=e, status=422)
    base = f"/e/{rfc}/{periodo}"
    if r.nuevo:
        messages.success(request, f"Póliza {r.folio} publicada: {vigente.referencia}. Sólo esa.")
    else:
        messages.info(request, f"{r.folio}: {vigente.referencia} ya estaba publicada; 0 efectos.")
    siguiente = _pendientes(periodo).first()
    if siguiente is not None:
        return redirect(f"{base}/bandeja/?p={siguiente.id}&hecha={r.poliza_id}")
    return redirect(f"{base}/bandeja/?hecha={r.poliza_id}")


@requiere("editar_terceros")
@require_POST
def bandeja_confirmar_tercero(request, rfc, periodo):
    """El auxiliar confirma con un clic al tercero propuesto desde el CFDI; su propuesta se prepara de nuevo."""
    prop = Propuesta.objects.filter(pk=request.POST.get("propuesta_id") or 0).select_related("documento", "documento__tercero").first()
    if prop is None or prop.documento is None or prop.documento.tercero is None:
        return HttpResponseBadRequest("Propuesta desconocida.")
    t = prop.documento.tercero
    try:
        tr = svc_terceros.confirmar_tercero(t, "cliente", prop.documento.moneda)
    except svc_terceros.ErrorTercero as e:
        messages.error(request, f"{e.codigo} · {e.mensaje}")
        return redirect(f"/e/{rfc}/{periodo}/bandeja/?p={prop.id}")
    messages.success(request, f"{t.nombre} confirmado como cliente con la subcuenta {tr.subcuenta_id}.")
    preparacion.actualizar_del_tercero(t)
    viva = preparacion.propuesta_viva(prop.documento)
    return redirect(f"/e/{rfc}/{periodo}/bandeja/?p={(viva or prop).id}")
