"""F01V · Facturas (M04) y bandeja «Por validar» (M06, B-16).

La ingesta registra y prepara; la bandeja muestra UNA propuesta con su origen (XML), su asiento y su efecto
esperado, y un solo botón: «Validar esta póliza». No existe «validar todas» (regla 2).
"""
import re
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation

from django.contrib import messages
from django.core.paginator import Paginator
from django.db.models import Count
from django.db.models.functions import TruncMonth
from django.http import Http404, HttpResponseBadRequest
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from despacho import calendario, reloj
from despacho.bitacora import registrar
from despacho.permisos import puede, requiere

from . import cancelaciones, cobertura, consultas, ingesta, lotes, metadatos, preparacion, relaciones
from . import terceros as svc_terceros
from .cfdi import IMPUESTOS, MAX_XML, TIPOS
from .contabilidad import NOMBRES_TIPO, Rechazo, contabilizar
from .models import CfdiMetadato, DocumentoFiscal, DocumentoRelacion, Hallazgo, IngestaRechazo, Periodo, Poliza, Propuesta
from .originales import MAX_BYTES
from .views import _base
from .views_nucleo import _lineas_para_pantalla, _totales

VIVAS = preparacion.VIVAS
MES_RE = re.compile(r"[0-9]{4}-(0[1-9]|1[0-2])\Z")
POR_PAGINA = 100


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
            try:
                out.append((f"IVA {(Decimal(t['tasa']) * 100).normalize():f} %", t.get("importe")))
            except (InvalidOperation, TypeError, KeyError):
                out.append(("IVA (tasa no indicada)", t.get("importe")))
    return out


# ════════════════════════════════════════════════════════════════════════════════ M04 · Facturas y cobertura (B-20)
def _fecha(valor):
    try:
        return date.fromisoformat(valor or "")
    except ValueError:
        return None


def _cargar(request, rfc, periodo):
    """«Cargar ZIP y metadatos»: XML sueltos, ZIP de XML y el archivo de metadatos del SAT, en un solo envío."""
    archivos = request.FILES.getlist("archivo")
    meta = request.FILES.get("metadatos")
    sueltos = []
    for f in archivos:
        nombre = f.name.lower()
        if nombre.endswith(".zip"):
            if f.size > MAX_BYTES:
                messages.error(request, f"{f.name}: excede 50 MB; divídelo por días.")
                continue
            r = lotes.procesar_zip(f.name, f.read())
            nivel = {"completo": messages.SUCCESS, "interrumpido": messages.WARNING, "rechazado": messages.ERROR}[r.estado]
            messages.add_message(request, nivel, f"{r.nombre}: {r.texto}")
            for x in [x for x in r.resultados if x.estado == "rechazado"][:10]:
                messages.error(request, f"{r.nombre} › {x.nombre}: {x.texto}")
        elif nombre.endswith(".xml"):
            if f.size > MAX_XML:
                messages.error(request, f"{f.name}: excede 5 MB; no es un comprobante.")
                continue
            r = ingesta.registrar_cfdi(f.name, f.read())
            sueltos.append(r)
            _mensaje(request, r)
        else:
            messages.error(request, f"{f.name}: aquí se cargan XML de CFDI o un ZIP de XML. Los metadatos van en su propio campo.")
    if meta is not None:
        sentido, desde, hasta = request.POST.get("sentido"), _fecha(request.POST.get("desde")), _fecha(request.POST.get("hasta"))
        if meta.size > MAX_BYTES:
            messages.error(request, f"{meta.name}: excede 50 MB; divídelo por rango de fechas.")
        elif sentido not in ("emitido", "recibido") or desde is None or hasta is None:
            messages.error(request, f"{meta.name}: indica si los metadatos son de emitidos o recibidos y el rango de fechas de emisión "
                                    f"que cubre la descarga. Sin eso no se puede distinguir «Sin movimientos» de «Sin datos».")
        else:
            for r in metadatos.cargar_archivo(meta.name, meta.read(), sentido=sentido, desde=desde, hasta=hasta):
                nivel = {"nuevo": messages.SUCCESS, "duplicado": messages.INFO, "rechazado": messages.ERROR}[r.estado]
                messages.add_message(request, nivel, f"{r.nombre}: {r.texto}")
    if not archivos and meta is None:
        messages.error(request, "Elige al menos un XML, un ZIP de XML o un archivo de metadatos.")
    if len(archivos) == 1 and meta is None and len(sueltos) == 1 and sueltos[0].documento is not None:
        doc = sueltos[0].documento
        prop = preparacion.propuesta_viva(doc)
        destino = _periodo_de(doc.fecha_economica, periodo)
        if prop is not None and prop.estado in VIVAS:
            return redirect(f"/e/{rfc}/{destino}/bandeja/?p={prop.id}")
        # El comprobante se muestra aunque la empresa todavía no tenga abierto el periodo de su fecha: nada queda invisible.
        if destino == f"{doc.fecha_economica:%Y-%m}":
            return redirect(f"/e/{rfc}/{destino}/facturas/?dia={doc.fecha_economica.isoformat()}#documentos")
        return redirect(f"/e/{rfc}/{periodo}/facturas/?mes={doc.fecha_economica:%Y-%m}#documentos")
    return redirect("libro:facturas", rfc=rfc, periodo=periodo)


def _decorar(docs):
    props = {}
    for p in Propuesta.objects.filter(documento_id__in=[d.id for d in docs]).exclude(estado="obsoleta").select_related("poliza"):
        props[p.documento_id] = p
    pendientes = set(DocumentoRelacion.objects.filter(origen_id__in=[d.id for d in docs], destino__isnull=True).values_list("origen_id", flat=True))
    for d in docs:
        d.propuesta = props.get(d.id)
        d.sin_propuesta = "" if d.propuesta else preparacion.por_que_sin_propuesta(d)
        d.tipo_nombre = TIPOS.get(d.tipo, d.tipo)
        d.pendiente_de_vinculacion = d.id in pendientes
    return docs


@requiere("ver")
def facturas(request, rfc, periodo):
    ctx = request.contexto
    if request.method == "POST":
        if not puede(ctx.rol, "subir_original"):
            registrar("PERMISO_DENEGADO", {"permiso": "subir_original", "ruta": request.path})
            return render(request, "despacho/sin_permiso.html", {"permiso": "cargar comprobantes"}, status=403)
        return _cargar(request, rfc, periodo)

    ini, fin = consultas.limites(periodo)
    hoy = reloj.hoy()
    sentido = request.GET.get("sentido") if request.GET.get("sentido") in ("emitido", "recibido") else None
    dia = _fecha(request.GET.get("dia"))
    dia = dia if dia and ini <= dia <= fin else None
    # «?mes=AAAA-MM» lista los comprobantes de otro mes (por ejemplo, uno sin periodo contable abierto) sin salir de la ruta.
    mes = request.GET.get("mes") if MES_RE.match(request.GET.get("mes") or "") and request.GET.get("mes") != periodo else None
    rango = consultas.limites(mes) if mes else ((dia, dia) if dia else (ini, fin))
    docs = DocumentoFiscal.objects.filter(fecha_economica__range=rango).select_related("tercero", "fuente")
    if sentido:
        docs = docs.filter(rol=sentido)
    pagina = Paginator(docs, POR_PAGINA).get_page(request.GET.get("pag"))
    docs = _decorar(list(pagina.object_list))
    abiertos = set(Periodo.objects.values_list("anio_mes", flat=True))
    fuera = [dict(periodo=m.strftime("%Y-%m"), n=n, con_periodo=m.strftime("%Y-%m") in abiertos)
             for m, n in DocumentoFiscal.objects.exclude(fecha_economica__range=(ini, fin))
             .annotate(m=TruncMonth("fecha_economica")).values("m").annotate(n=Count("id")).order_by("m").values_list("m", "n")]
    desde_sugerido, hasta_sugerido = cobertura.rango_sugerido(hoy)
    dias = cobertura.mes(periodo, hoy)
    faltan = [m for d in dias for c in (d.emitido, d.recibido) for m in c.faltan]
    sobran = [x for d in dias for c in (d.emitido, d.recibido) for x in c.sobran]
    esperada = calendario.habil_anterior(hoy)
    return render(request, "libro/facturas.html", _base(
        request, docs=docs, pagina=pagina, sentido=sentido, dia=dia, dias=dias, faltan=faltan, sobran=sobran, avance=cobertura.avance(hoy), hoy=hoy,
        desde_sugerido=desde_sugerido or esperada, hasta_sugerido=hasta_sugerido or esperada,
        anio_sin_calendario=not calendario.anio_cargado(ini.year),
        hay_cobertura=any(d.con_datos for d in dias), lotes=lotes.recientes(), cargas=metadatos.cargas_recientes(8),
        puede_anular=puede(ctx.rol, "anular_metadatos"),
        por_vincular=relaciones.pendientes(), hallazgos=cancelaciones.abiertos().count(),
        fuera=sum(f["n"] for f in fuera), fuera_por_periodo=fuera, mes=mes,
        rechazos=IngestaRechazo.objects.select_related("lote")[:20], ultima=DocumentoFiscal.objects.order_by("-registrado_en").first()))


@requiere("ver")
def factura(request, rfc, periodo, documento_id):
    """Ficha de un comprobante: sus hechos, su original, su estado en el SAT, sus relaciones y su efecto contable."""
    doc = DocumentoFiscal.objects.select_related("tercero", "fuente", "cancelacion_carga").filter(pk=documento_id).first()
    if doc is None:
        raise Http404
    _decorar([doc])
    salientes, entrantes = relaciones.de_documento(doc)
    return render(request, "libro/factura.html", _base(
        request, doc=doc, tasas=_tasas(doc), salientes=salientes, entrantes=entrantes, sustitutos=relaciones.sustitutos(doc),
        recargas=list(doc.recargas.all()), hallazgos=list(doc.hallazgos.select_related("poliza")),
        meta=(CfdiMetadato.objects.filter(uuid=doc.uuid, sentido=doc.rol).select_related("carga", "carga__fuente").first()
              or CfdiMetadato.objects.filter(uuid=doc.uuid).select_related("carga", "carga__fuente").first()),
        detenidas=list(Propuesta.objects.filter(documento=doc, estado="obsoleta").order_by("-version")[:3]),
        periodo_doc=_periodo_de(doc.fecha_economica, periodo)))


@requiere("ver")
def hallazgos(request, rfc, periodo):
    """Hallazgos abiertos de la empresa. Aquí sólo se consultan; confirmar, descartar o resolver llega con F07 (A08)."""
    lista = list(Hallazgo.objects.select_related("documento", "poliza"))
    for h in lista:
        # Lo que sustituye al comprobante se lee al momento: el sustituto puede llegar después de abierto el hallazgo.
        h.sustitutos = relaciones.sustitutos(h.documento) if h.documento is not None and h.tipo == cancelaciones.TIPO_HALLAZGO else []
    return render(request, "libro/hallazgos.html", _base(request, hallazgos=lista, abiertos=sum(h.estado == "abierto" for h in lista)))


@requiere("anular_metadatos")
@require_POST
def metadatos_anular(request, rfc, periodo, carga_id):
    """El contador anula una carga de metadatos cuyo rango se declaró mal. No se borra: deja de contar como cobertura."""
    try:
        carga = metadatos.anular_carga(carga_id, request.POST.get("motivo", ""))
    except metadatos.ErrorMeta as e:
        messages.error(request, f"{e.codigo} · {e.mensaje}")
    else:
        messages.success(request, f"Carga de metadatos del {carga.desde:%d/%m/%Y} al {carga.hasta:%d/%m/%Y} anulada: su rango ya no "
                                  f"cuenta como cobertura. El archivo y sus renglones se conservan.")
    return redirect("libro:facturas", rfc=rfc, periodo=periodo)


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
            messages.warning(request, f"La propuesta de {prop.referencia} está detenida y no se puede validar: {prop.motivo}")
            return redirect(request.path)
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
