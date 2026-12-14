"""F01V · Facturas (M04) y bandeja «Por validar» (M06, B-16).

La ingesta registra y prepara; la bandeja muestra UNA propuesta con su origen (XML), su asiento y su efecto
esperado, y un solo botón: «Validar esta póliza». No existe «validar todas» (regla 2).
"""
import re
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation

from urllib.parse import urlencode

from django.contrib import messages
from django.core import signing
from django.core.paginator import Paginator
from django.db.models import Count, Exists, OuterRef
from django.db.models.functions import TruncMonth
from django.http import Http404, HttpResponseBadRequest
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from despacho import calendario, reloj
from despacho.bitacora import registrar
from despacho.contexto import actual
from despacho.permisos import puede, requiere

from . import agentes, cancelaciones, cartera, clasificacion, cobertura, confianza, consultas, ficha_agil, ingesta, lotes, metadatos, preparacion, relaciones
from . import pue_combinada, senales
from . import terceros as svc_terceros
from .bancos import EVENTOS_BANCO, NOMBRE_EVENTO
from .cfdi import IMPUESTOS, MAX_XML, TIPOS
from .contabilidad import NOMBRES_TIPO, Rechazo, contabilizar, nombre_periodo
from .models import (Aclaracion, CfdiMetadato, ClasificacionLinea, CorreccionClasificacion, Cuenta, DocumentoFiscal, DocumentoRelacion,
                     IngestaRechazo, MovimientoBancario, Periodo, PoliticaAgrupacion, Poliza, Propuesta, Reapertura,
                     ReglaClasificacion, ValeCaja)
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
    from . import sucursales
    suc_doc, suc_origen = sucursales.del_documento(doc) if sucursales.activa() else (None, "")
    return render(request, "libro/factura.html", _base(
        request, doc=doc, suc_doc=suc_doc, suc_origen=suc_origen, lugar=doc.lugar_expedicion if doc.rol == "emitido" else None,
        puede_decir_sucursal=puede(request.contexto.rol, "asignar_sucursal") and not (doc.propuesta and doc.propuesta.estado == "validada"), tasas=_tasas(doc), salientes=salientes, entrantes=entrantes, sustitutos=relaciones.sustitutos(doc),
        recargas=list(doc.recargas.all()), hallazgos=list(doc.hallazgos.select_related("poliza")),
        cartera=cartera.del_comprobante(doc),
        meta=(CfdiMetadato.objects.filter(uuid=doc.uuid, sentido=doc.rol).select_related("carga", "carga__fuente").first()
              or CfdiMetadato.objects.filter(uuid=doc.uuid).select_related("carga", "carga__fuente").first()),
        detenidas=list(Propuesta.objects.filter(documento=doc, estado="obsoleta").order_by("-version")[:3]),
        periodo_doc=_periodo_de(doc.fecha_economica, periodo)))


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
FILTROS = ("sentido", "dia", "nivel", "estado", "tercero")
SENTIDOS = {"ventas": "emitido", "compras": "recibido"}
ESTADOS_FILTRO = {"listas": "Listas para validar", "dato": "Requieren dato", "clasificar": "Por clasificar",
                  "aclaracion": "Con aclaración"}


def _filtro(request):
    """El filtro de la bandeja, limpio. Viene de la URL (o del formulario al validar)."""
    datos = {**request.GET.dict(), **(request.POST.dict() if request.method == "POST" else {})}
    f = {}
    if datos.get("sentido") in SENTIDOS:
        f["sentido"] = datos["sentido"]
    if _fecha(datos.get("dia")):
        f["dia"] = _fecha(datos.get("dia")).isoformat()
    if datos.get("nivel") in clasificacion.NIVELES:
        f["nivel"] = datos["nivel"]
    if datos.get("estado") in ESTADOS_FILTRO:
        f["estado"] = datos["estado"]
    if str(datos.get("tercero") or "").isdigit():
        f["tercero"] = str(int(datos["tercero"]))
    return f


def _qs(f, **extra):
    """Cadena de consulta con el filtro (y lo que se agregue), para que cada enlace y cada formulario lo conserve."""
    return urlencode({**f, **{k: v for k, v in extra.items() if v not in (None, "")}})


def _pendientes(periodo, f=None):
    """La cola: propuestas vivas del periodo, por exposición (DEC-33: lo que más puede costar, primero)."""
    f = f or {}
    ini, fin = consultas.limites(periodo)
    q = Propuesta.objects.filter(fecha__range=(ini, fin), estado__in=VIVAS).select_related("documento", "documento__tercero")
    if "sentido" in f:
        q = q.filter(documento__rol=SENTIDOS[f["sentido"]])
    if "dia" in f:
        q = q.filter(fecha=f["dia"])
    if "nivel" in f:
        q = q.filter(nivel=f["nivel"])
    if "tercero" in f:
        q = q.filter(documento__tercero_id=f["tercero"])
    if f.get("estado") == "listas":
        q = q.filter(pendiente="", estado__in=("preparada", "devuelta"))
    elif f.get("estado") == "dato":
        q = q.exclude(pendiente="").exclude(nivel="N6")
    elif f.get("estado") == "clasificar":
        q = q.filter(nivel="N6")
    elif f.get("estado") == "aclaracion":
        q = q.filter(estado__in=("en_revision", "devuelta"))
    agentes_hoy = senales.visibles(actual().rol)
    if agentes_hoy:
        # F14.6 · Una marca de AG-05 o AG-09 sube la ficha en la cola; la exposición y su Wilson no cambian (DEC-33).
        from .models import SenalPropuesta
        marca = SenalPropuesta.objects.filter(propuesta_id=OuterRef("pk"), agente__in=agentes_hoy,
                                              propuesta_ia__resultado__in=("mostrada", "determinista"))
        return q.annotate(marcada=Exists(marca)).order_by("-marcada", "-exposicion", "fecha", "id")
    return q.order_by("-exposicion", "fecha", "id")


def _lista_para(rol):
    """Lo que esa persona puede decidir ya: sin dato pendiente y, si hay aclaración abierta, sólo quien la responde."""
    estados = VIVAS if puede(rol, "responder_aclaracion") else ("preparada", "devuelta")
    return dict(pendiente="", estado__in=estados)


def _siguiente(periodo, f, rol, despues_de=None):
    """«Validar esta póliza y abrir la siguiente»: la siguiente lista para validar en el mismo filtro y orden."""
    listas = list(_pendientes(periodo, f).filter(**_lista_para(rol)).values_list("id", "exposicion", "fecha"))
    if not listas:
        return None
    marcadas = senales.marcadas({pid for pid, _, _ in listas} | ({despues_de.id} if despues_de is not None else set()), rol)
    if despues_de is not None:
        clave = (-(despues_de.id in marcadas), -despues_de.exposicion, despues_de.fecha, despues_de.id)
        for pid, expo, fecha in listas:
            if (-(pid in marcadas), -expo, fecha, pid) > clave:
                return pid
    return listas[0][0]


def _sello(prop):
    """Marca de cuándo se mostró la ficha, firmada: de ahí sale el tiempo por ficha (F03.3)."""
    return signing.dumps({"p": prop.id, "t": timezone.now().isoformat()}, salt="ficha")


def _abierta_en(request, prop):
    try:
        d = signing.loads(request.POST.get("abierta", ""), salt="ficha", max_age=24 * 3600)
        if d.get("p") != prop.id:
            return None
        return timezone.datetime.fromisoformat(d["t"])
    except (signing.BadSignature, KeyError, ValueError, TypeError):
        return None


def _mm_ss(segundos):
    return None if segundos is None else f"{segundos // 60}:{segundos % 60:02d}"


def _origen_bancario(prop):
    """F04 · Una propuesta que nace del banco muestra su renglón del estado y el layout que la respalda (no hay XML)."""
    claves = [prop.evento_origen] + [l.get("documento") for l in prop.contenido.get("lineas", []) if l.get("documento")]
    movs = list(MovimientoBancario.objects.filter(mov_id__in=claves).select_related("cuenta_bancaria", "corte__fuente").order_by("fecha_op", "id"))
    return dict(movs=movs, evidencia=prop.contenido.get("evidencia", "")) if movs or prop.evento_tipo in NOMBRE_EVENTO else None


EVENTOS_DE_BANCO = frozenset(EVENTOS_BANCO) | {"IVA_CHEQUE", "RECTIFICA_APLICACION"}


def _lista_folios(folios):
    """«V-01», «V-01 y V-02», «V-01, V-02 y V-03»; con muchos, el conteo y los extremos."""
    if len(folios) > 4:
        return f"{len(folios)} vales ({folios[0]} a {folios[-1]})"
    return folios[0] if len(folios) == 1 else ", ".join(folios[:-1]) + " y " + folios[-1]


def _origen(prop, doc, banco):
    """M07 · De dónde viene la propuesta, por su tipo de evento y la evidencia que la respalda. Que no haya XML no la hace bancaria:
    el consumo de caja chica muestra su fondo y sus vales; lo que no se reconoce lleva un rótulo neutral. Sólo lee."""
    if doc is not None:
        return dict(clase="xml", titulo="Origen (XML)")
    if prop.evento_tipo == "CONSUMO_CAJA":
        vales = list(ValeCaja.objects.filter(consumo=prop.evento_origen).select_related("fondo").order_by("fecha", "id"))
        if vales:
            fondos = list(dict.fromkeys(v.fondo for v in vales))
            folios = [v.folio for v in vales]
            lista = _lista_folios(folios) if len(folios) > 4 else ("vale " if len(folios) == 1 else "vales ") + _lista_folios(folios)
            return dict(clase="caja", titulo=f"Caja chica · Consumo de {lista}",
                        fondos=fondos, vales=vales, total=sum((v.total for v in vales), Decimal("0")))
    elif prop.evento_tipo in EVENTOS_DE_BANCO or (banco and banco["movs"]):
        return dict(clase="banco", titulo="Origen (banco y layout)")
    return dict(clase="neutral", titulo="Origen")


def _restriccion(periodo):
    """M03 · Lo que hoy impide publicar en el periodo de la ruta, con el código con que lo rechazará `contabilizar()` (C03/C04).
    Sólo explica: la comprobación la hace el servidor al validar, con la función, el periodo y la huella."""
    per = Periodo.objects.filter(anio_mes=periodo).first()
    nombre = nombre_periodo(periodo).capitalize()
    if per is None:
        return dict(codigo="C04", texto="Sin periodo contable", detalle=f"{nombre} no es un periodo de la empresa: no recibe pólizas.")
    if per.estado == "cerrado":
        reabrir = periodo
        r = dict(codigo="C03", texto="Periodo cerrado", detalle=f"{nombre} está cerrado: no recibe pólizas hasta que se reabra.")
    elif per.estado != "abierto":
        return dict(codigo="C03", texto="Periodo en proceso de cierre",
                    detalle=f"{nombre} está en proceso de cierre: espera a que el contador lo termine.")
    else:
        posterior = Periodo.objects.filter(anio_mes__gt=periodo, estado="cerrado").order_by("anio_mes").first()
        if posterior is None or Reapertura.objects.filter(periodo=periodo, estado="reabierta").exists():
            return None
        reabrir = posterior.anio_mes
        r = dict(codigo="C03", texto=f"{nombre_periodo(reabrir).capitalize()} ya está cerrado",
                 detalle=f"Una póliza en {nombre_periodo(periodo)} cambiaría los saldos con que abrió {nombre_periodo(reabrir)}.")
    r.update(reabrir=reabrir, reabrir_nombre=nombre_periodo(reabrir),
             solicitud=Reapertura.objects.filter(periodo=reabrir, estado__in=("solicitada", "por_cofirmar")).first())
    return r


def _pantalla_bandeja(request, periodo, prop=None, rechazo=None, status=200, filtro=None, editar=False):
    ctx = request.contexto
    f = _filtro(request) if filtro is None else filtro
    lista = list(_pendientes(periodo, f))
    for x in lista:
        x.tercero_nombre = (x.documento.tercero.nombre if x.documento and x.documento.tercero else
                            (x.documento.contraparte_nombre if x.documento else NOMBRE_EVENTO.get(x.evento_tipo, "—").capitalize()))
        x.etiqueta = _etiqueta(x)
    if prop is None and lista:
        listas = [x for x in lista if not x.pendiente and (x.estado != "en_revision" or puede(ctx.rol, "responder_aclaracion"))]
        prop = (listas or lista)[0]                  # recuperación de sesión: el primer pendiente del mismo filtro
        if prop.estado in VIVAS and prop.documento is not None and puede(ctx.rol, "subir_original"):
            # Lo que se muestra es lo vigente también cuando la ficha se abre por omisión (sin ?p=).
            vigente = preparacion.preparar(prop.documento)
            if vigente is not None and vigente.id != prop.id:
                prop = Propuesta.objects.filter(pk=vigente.id).select_related("documento", "documento__tercero", "poliza").first() or prop
                lista = list(_pendientes(periodo, f))
                for x in lista:
                    x.tercero_nombre = (x.documento.tercero.nombre if x.documento and x.documento.tercero else
                                        (x.documento.contraparte_nombre if x.documento else NOMBRE_EVENTO.get(x.evento_tipo, "—").capitalize()))
                    x.etiqueta = _etiqueta(x)
    ficha = None
    if prop is not None:
        doc = prop.documento
        p = prop.contenido
        cargos, abonos, diferencia = _totales(p)
        lineas = _lineas_para_pantalla(p)
        tercero = doc.tercero if doc else None
        por_confirmar = None
        rol_tercero = preparacion.rol_de_tercero(doc) if doc else "cliente"
        if doc and tercero is not None and prop.estado in VIVAS and (tercero.estado == "propuesto" or not tercero.roles.filter(rol=rol_tercero, moneda=doc.moneda).exists()):
            por_confirmar = dict(tercero=tercero, rol=rol_tercero, subcuenta=svc_terceros.subcuenta_propuesta(rol_tercero, doc.moneda))
        clas = clasificacion.lineas_guardadas(prop) if doc and doc.rol == "recibido" else []
        nombres = {c.codigo: c.nombre for c in Cuenta.objects.filter(codigo__in=[l.cuenta for l in clas if l.cuenta])}
        ag01 = bool(clas) and prop.estado in VIVAS and agentes.activo("AG-01")      # F08 · sólo con la IA encendida y AG-01 activo
        for l in clas:
            l.cuenta_nombre = nombres.get(l.cuenta, "")
            l.limite = confianza.cuatro(l.wilson) if l.n else None
            l.ia = agentes.sugerencia("AG-01", f"AG-01|{doc.id}|{l.renglon}") if ag01 and l.nivel == "N6" else None
            # F15.8 · N5 determinista: lo que este RFC ya usó y los conceptos parecidos validados (la persona elige).
            l.sugerencias = clasificacion.sugerencias(doc, l) if l.nivel == "N6" and prop.estado in VIVAS else []
        abierta = clasificacion.aclaracion_abierta(prop)
        banco = _origen_bancario(prop) if doc is None and prop.evento_tipo != "CONSUMO_CAJA" else None
        ficha = dict(
            prop=prop, doc=doc, p=p, lineas=lineas, cargos=cargos, abonos=abonos, diferencia=diferencia,
            efecto=consultas.efecto_esperado(p.get("lineas", [])), tasas=_tasas(doc) if doc else [],
            cartera=cartera.efecto_en_cartera(p), evento=preparacion.EVENTOS.get(prop.evento_tipo) or NOMBRE_EVENTO.get(prop.evento_tipo, ""),
            banco=banco, origen=_origen(prop, doc, banco),
            tercero=tercero, por_confirmar=por_confirmar, tipo_nombre=NOMBRES_TIPO.get(p.get("tipo"), p.get("tipo")),
            validable=(prop.estado in VIVAS and not prop.pendiente and diferencia == 0 and bool(cargos)
                       and (prop.estado != "en_revision" or puede(ctx.rol, "responder_aclaracion"))),
            fuera_de_periodo=prop.fecha.strftime("%Y-%m") != periodo, clas=clas, etiqueta=_etiqueta(prop),
            lectura=confianza.lectura(prop.confianza)[1], aclaraciones=clasificacion.aclaraciones_de(prop), aclaracion_abierta=abierta,
            sello=_sello(prop) if prop.estado in VIVAS else "", es_compra=bool(doc and doc.rol == "recibido"),
            editable=bool(doc and doc.rol == "recibido" and prop.estado in VIVAS and clas),
            # F14.6 · Ficha ágil y señales: lo igual a la última validada se pliega (no se oculta); una marca nunca se pliega.
            senales=senales.de(prop, ctx.rol) if prop.estado in VIVAS else [],
            agil=ficha_agil.comparar(prop) if prop.estado in VIVAS else None,
            # F15.1 · DEC-38: provisión y liquidación del mismo día en una sola póliza; quién la valida lo dice su parámetro.
            combinada=pue_combinada.ficha(prop, ctx.rol))
        if ficha["combinada"] is not None and not ficha["combinada"]["puede"]:
            ficha["validable"] = False
    hoy = timezone.localdate()
    ini_hoy = timezone.make_aware(timezone.datetime.combine(hoy, timezone.datetime.min.time()))
    validadas_hoy = Propuesta.objects.filter(estado="validada", decidida_en__gte=ini_hoy, decidida_en__lt=ini_hoy + timedelta(days=1)).count()
    ini, fin = consultas.limites(periodo)
    ini_per = timezone.make_aware(timezone.datetime.combine(ini, timezone.datetime.min.time()))
    fin_per = timezone.make_aware(timezone.datetime.combine(fin + timedelta(days=1), timezone.datetime.min.time()))
    hecha = Poliza.objects.filter(pk=request.GET.get("hecha") or 0).first() if str(request.GET.get("hecha", "")).isdigit() else None
    if hecha is not None:
        hecha.cuenta_cartera = next((d.cuenta_id for d in hecha.documentos.all()), None)
    tiempos = clasificacion.tiempos_del_dia(usuario=ctx.nombre_usuario)
    faltan, no_generan = clasificacion.sin_borrador(ini, fin)
    sin_propuesta = len(faltan)
    for d in no_generan:
        d.motivo = preparacion.por_que_sin_propuesta(d)
    return render(request, "libro/bandeja.html", _base(
        request, lista=lista, ficha=ficha, rechazo=rechazo, validadas_hoy=validadas_hoy, hecha=hecha,
        rechazos=IngestaRechazo.objects.filter(registrado_en__gte=ini_per, registrado_en__lt=fin_per)[:20] if not f else [],
        ultima=DocumentoFiscal.objects.order_by("-registrado_en").first(),
        puede_validar=puede(ctx.rol, "contabilizar"), puede_confirmar=puede(ctx.rol, "editar_terceros"),
        restriccion=_restriccion(periodo), puede_solicitar=puede(ctx.rol, "solicitar_reapertura"),
        puede_corregir=puede(ctx.rol, "corregir_clasificacion"), puede_preguntar=puede(ctx.rol, "pedir_aclaracion"),
        puede_responder=puede(ctx.rol, "responder_aclaracion"), puede_preparar=puede(ctx.rol, "subir_original"),
        filtro=f, qs=_qs(f), estados_filtro=ESTADOS_FILTRO, niveles=clasificacion.NIVELES, editar=editar,
        listas=sum(1 for x in lista if not x.pendiente and x.estado != "en_revision"),
        tiempo_promedio=_mm_ss(tiempos["promedio"]), tiempo_mediana=_mm_ss(tiempos["mediana"]), fichas_medidas=tiempos["n"],
        sin_propuesta=sin_propuesta, no_generan=no_generan, borradores=ReglaClasificacion.objects.filter(estado="borrador").count(),
        alcances=clasificacion.ALCANCES_CORRECCION,
        cuentas_dl=sorted(clasificacion.cuentas_proponibles().values(), key=lambda c: c.codigo) if (ficha and ficha["editable"]) else []),
        status=status)


def _etiqueta(prop):
    """Como en B-16: «N1», «N2 · 14 de 15», «N6»."""
    if prop.nivel == "N2":
        return f"N2 · {prop.evidencia_k} de {prop.evidencia_n}"
    return "Manual" if prop.nivel == "MANUAL" else prop.nivel


@requiere("ver")
def bandeja(request, rfc, periodo):
    """B-16 · La cola por exposición y la ficha de UNA propuesta: origen (XML), clasificación, asiento y efecto esperado."""
    f = _filtro(request)
    llave = f"bandeja|{rfc}"
    if not any(k in request.GET for k in (*FILTROS, "p", "todo", "hecha", "editar")) and request.session.get(llave):
        # Sesión interrumpida: al volver se retoma el mismo filtro, en su primer pendiente (M06).
        return redirect(f"{request.path}?{urlencode(request.session[llave])}")
    if f:
        request.session[llave] = f
    elif "todo" in request.GET:
        request.session.pop(llave, None)
    prop = None
    if request.GET.get("p"):
        prop = Propuesta.objects.filter(pk=request.GET.get("p") if str(request.GET.get("p")).isdigit() else 0).select_related(
            "documento", "documento__tercero", "poliza").first()
        if prop is None:
            raise Http404("La propuesta no existe en esta empresa.")
        if prop.estado == "obsoleta":
            viva = Propuesta.objects.filter(evento_tipo=prop.evento_tipo, evento_origen=prop.evento_origen).exclude(estado="obsoleta").first()
            if viva is not None:
                messages.info(request, f"La propuesta de {prop.referencia} se preparó de nuevo (v{viva.version}). Estás viendo la vigente.")
                return redirect(f"{request.path}?{_qs(f, p=viva.id)}")
            messages.warning(request, f"La propuesta de {prop.referencia} está detenida y no se puede validar: {prop.motivo}")
            return redirect(f"{request.path}?{_qs(f)}")
        elif prop.estado in VIVAS and prop.documento is not None and puede(request.contexto.rol, "subir_original"):
            # Lo que se muestra es lo vigente: si cambió el tercero o la regla, se prepara la versión siguiente.
            vigente = preparacion.preparar(prop.documento)
            if vigente is not None and vigente.id != prop.id:
                return redirect(f"{request.path}?{_qs(f, p=vigente.id)}")
            prop = vigente or prop
    return _pantalla_bandeja(request, periodo, prop, filtro=f, editar="editar" in request.GET)


@requiere("contabilizar")
@require_POST
def bandeja_validar(request, rfc, periodo):
    """Una decisión sobre UNA propuesta visible → contabilizar(). Se valida la versión vigente con la huella que la persona vio.

    «Validar esta póliza y abrir la siguiente» (Alt+V): publica sólo ésta y abre la siguiente del mismo filtro.
    Ningún atajo publica más de una póliza: este servicio recibe una propuesta y una huella, nunca una lista.
    """
    if len(request.POST.getlist("propuesta_id")) != 1:
        return HttpResponseBadRequest("Se valida una póliza a la vez.")
    vista = Propuesta.objects.filter(pk=request.POST.get("propuesta_id") if str(request.POST.get("propuesta_id")).isdigit() else 0).first()
    if vista is None:
        return HttpResponseBadRequest("Propuesta desconocida.")
    f = _filtro(request)
    vigente = (Propuesta.objects.filter(evento_tipo=vista.evento_tipo, evento_origen=vista.evento_origen).exclude(estado="obsoleta")
               .select_related("documento", "documento__tercero").first()) or vista
    abierta_en = _abierta_en(request, vista)
    try:
        r = contabilizar(vigente.contenido, clave_idem=vigente.clave_idem, huella_vista=request.POST.get("huella_vista", ""),
                         rfc_ruta=rfc, periodo=periodo)
    except Rechazo as e:
        if vigente.estado in VIVAS:
            Propuesta.objects.filter(pk=vigente.pk, estado__in=VIVAS).update(error=f"{e.codigo} · {e.mensaje}")
            vigente.error = f"{e.codigo} · {e.mensaje}"
            clasificacion.registrar_tiempo(vigente, abierta_en, "rechazo")
        return _pantalla_bandeja(request, periodo, vigente, rechazo=e, status=422, filtro=f)
    base = f"/e/{rfc}/{periodo}"
    if r.nuevo:
        clasificacion.registrar_tiempo(vigente, abierta_en, "validada")
        messages.success(request, f"Póliza {r.folio} publicada: {vigente.referencia}. Sólo esa.")
        # Lo validado ya es historial (N2) y marcador de sus reglas: se actualiza lo que sigue en la cola del mismo tercero.
        if vigente.documento is not None and vigente.documento.tercero is not None and puede(request.contexto.rol, "subir_original"):
            if vigente.documento.rol == "recibido":
                preparacion.actualizar_del_tercero(vigente.documento.tercero)
                clasificacion.refrescar_orden()
            else:
                preparacion.refrescar_orden_de_ventas(vigente.regla_version)
            # F03A · La factura o el anticipo recién validados ya tienen documento: sus notas y aplicaciones se preparan.
            preparacion.actualizar_relacionados(vigente.documento)
    else:
        messages.info(request, f"{r.folio}: {vigente.referencia} ya estaba publicada; 0 efectos.")
    siguiente = _siguiente(periodo, f, request.contexto.rol, despues_de=vigente)
    if siguiente is None:
        siguiente = _pendientes(periodo, f).values_list("id", flat=True).first()
    return redirect(f"{base}/bandeja/?{_qs(f, p=siguiente, hecha=r.poliza_id)}")


@requiere("editar_terceros")
@require_POST
def bandeja_confirmar_tercero(request, rfc, periodo):
    """El auxiliar confirma con un clic al tercero propuesto desde el CFDI; sus propuestas se preparan de nuevo."""
    prop = Propuesta.objects.filter(pk=request.POST.get("propuesta_id") if str(request.POST.get("propuesta_id")).isdigit() else 0).select_related(
        "documento", "documento__tercero").first()
    if prop is None or prop.documento is None or prop.documento.tercero is None:
        return HttpResponseBadRequest("Propuesta desconocida.")
    f = _filtro(request)
    t = prop.documento.tercero
    rol = preparacion.rol_de_tercero(prop.documento)
    try:
        tr = svc_terceros.confirmar_tercero(t, rol, prop.documento.moneda)
    except svc_terceros.ErrorTercero as e:
        messages.error(request, f"{e.codigo} · {e.mensaje}")
        return redirect(f"/e/{rfc}/{periodo}/bandeja/?{_qs(f, p=prop.id)}")
    messages.success(request, f"{t.nombre} confirmado como {rol} con la subcuenta {tr.subcuenta_id}.")
    preparacion.actualizar_del_tercero(t)
    viva = preparacion.propuesta_viva(prop.documento)
    return redirect(f"/e/{rfc}/{periodo}/bandeja/?{_qs(f, p=(viva or prop).id)}")


def _propuesta_del_post(request):
    pid = request.POST.get("propuesta_id")
    return Propuesta.objects.filter(pk=pid if str(pid).isdigit() else 0).select_related("documento", "documento__tercero").first()


@requiere("corregir_clasificacion")
@require_POST
def bandeja_corregir(request, rfc, periodo):
    """Alt+E · La persona cambia la cuenta de uno o varios conceptos de ESTA propuesta. Cada concepto es una corrección."""
    prop = _propuesta_del_post(request)
    if prop is None or prop.documento is None:
        return HttpResponseBadRequest("Propuesta desconocida.")
    f = _filtro(request)
    doc = prop.documento
    abierta_en = _abierta_en(request, prop)
    hechas, avisos = 0, []
    for l in ClasificacionLinea.objects.filter(propuesta=prop).order_by("renglon"):
        # F15.8 · «Usar esta cuenta» de una sugerencia es la misma corrección, con un clic (lo escrito a mano manda).
        cuenta = (request.POST.get(f"cuenta_{l.renglon}") or request.POST.get(f"sugerida_{l.renglon}") or "").strip()
        alcance = request.POST.get(f"alcance_{l.renglon}") or "factura"
        if not cuenta:
            continue
        viva = preparacion.propuesta_viva(doc) or prop
        try:
            r = clasificacion.corregir(viva, l.renglon, cuenta, alcance)
        except clasificacion.ErrorClasificacion as e:
            messages.error(request, f"Concepto {l.renglon + 1}: {e.codigo} · {e.mensaje}")
            continue
        hechas += 1
        if r.regla_propuesta is not None:
            avisos.append(f"Se propuso al contador la regla «{r.regla_propuesta.condicion} → {r.regla_propuesta.cuenta_id}» (borrador).")
        if r.regla_suspendida is not None:
            avisos.append(f"La regla «{r.regla_suspendida.condicion}» quedó suspendida: tres correcciones seguidas (V-24).")
    viva = preparacion.propuesta_viva(doc) or prop
    if hechas:
        clasificacion.registrar_tiempo(prop, abierta_en, "correccion")
        messages.success(request, f"{doc.referencia}: {hechas} concepto{'s' if hechas != 1 else ''} corregido{'s' if hechas != 1 else ''}. "
                                  f"La propuesta se preparó de nuevo (v{viva.version}); revísala y valídala.")
        for a in avisos:
            messages.info(request, a)
    elif not messages.get_messages(request):
        messages.warning(request, "No se indicó ninguna cuenta nueva: nada cambió.")
    return redirect(f"/e/{rfc}/{periodo}/bandeja/?{_qs(f, p=viva.id)}")


@requiere("pedir_aclaracion")
@require_POST
def bandeja_aclarar(request, rfc, periodo):
    """Alt+A · El auxiliar deja su duda: la propuesta queda «en revisión» y la cola sigue con la siguiente."""
    prop = _propuesta_del_post(request)
    if prop is None:
        return HttpResponseBadRequest("Propuesta desconocida.")
    f = _filtro(request)
    try:
        clasificacion.pedir_aclaracion(prop, request.POST.get("pregunta"))
    except clasificacion.ErrorClasificacion as e:
        messages.error(request, f"{e.codigo} · {e.mensaje}")
        return redirect(f"/e/{rfc}/{periodo}/bandeja/?{_qs(f, p=prop.id)}")
    clasificacion.registrar_tiempo(prop, _abierta_en(request, prop), "aclaracion")
    messages.success(request, f"Aclaración pedida sobre {prop.referencia}: la responde el contador. No se publicó nada.")
    siguiente = _siguiente(periodo, f, request.contexto.rol, despues_de=prop)
    return redirect(f"/e/{rfc}/{periodo}/bandeja/?{_qs(f, p=siguiente or prop.id)}")


@requiere("responder_aclaracion")
@require_POST
def bandeja_responder(request, rfc, periodo):
    """El contador responde la aclaración: la propuesta vuelve al auxiliar como «devuelta»."""
    a = Aclaracion.objects.filter(pk=request.POST.get("aclaracion_id") if str(request.POST.get("aclaracion_id")).isdigit() else 0).first()
    if a is None:
        return HttpResponseBadRequest("Aclaración desconocida.")
    f = _filtro(request)
    try:
        clasificacion.responder_aclaracion(a, request.POST.get("respuesta"))
        messages.success(request, f"Respuesta registrada: {a.referencia} vuelve a la bandeja como «devuelta».")
    except clasificacion.ErrorClasificacion as e:
        messages.error(request, f"{e.codigo} · {e.mensaje}")
    viva = Propuesta.objects.filter(evento_tipo=a.evento_tipo, evento_origen=a.evento_origen).exclude(estado="obsoleta").first()
    return redirect(f"/e/{rfc}/{periodo}/bandeja/?{_qs(f, p=viva.id if viva else None)}")


@requiere("subir_original")
@require_POST
def bandeja_preparar(request, rfc, periodo):
    """M06 · «Preparar propuestas»: deja listos los borradores que faltan. Preparar no autoriza ni mueve saldos."""
    f = _filtro(request)
    lote = preparacion.preparar_lote()
    messages.success(request, f"Se prepararon {lote.nuevas} propuestas nuevas de {lote.documentos} documentos: {lote.listas} listas para validar, "
                              f"{lote.por_clasificar} por clasificar y {lote.requieren_dato} que requieren un dato. "
                              "Ninguna afecta saldos hasta que una persona la valide.")
    return redirect(f"/e/{rfc}/{periodo}/bandeja/?{_qs(f)}")


# ════════════════════════════════════════════════════════════════════════════════ M20 · Reglas de clasificación
def _regla_del_post(request, regla_id):
    r = ReglaClasificacion.objects.filter(pk=regla_id).first()
    if r is None:
        raise Http404("La regla no existe en esta empresa.")
    return r


@requiere("ver")
def reglas(request, rfc, periodo):
    """Reglas N1, N3 y N4 con su estado, su marcador y quién las propuso y aprobó; política DEC-14 y tabla 4.3."""
    ctx = request.contexto
    todas = list(ReglaClasificacion.objects.select_related("cuenta", "origen_documento"))
    marcas = clasificacion.marcadores()
    for r in todas:
        r.k, r.n = marcas.get(r.id, (0, 0))
        r.limite = confianza.cuatro(confianza.wilson_inferior(r.k, r.n)) if r.n else None
        r.seguidas = clasificacion.correcciones_seguidas(r) if r.estado == "aprobada" and r.n > r.k else 0
    grupos = [("Borradores por aprobar", [r for r in todas if r.estado == "borrador"]),
              ("Suspendidas (tres correcciones seguidas, V-24)", [r for r in todas if r.estado == "suspendida"]),
              ("Aprobadas", [r for r in todas if r.estado == "aprobada"]),
              ("Historial", [r for r in todas if r.estado in ("reemplazada", "descartada")])]
    tiempos = clasificacion.tiempos_del_dia()
    return render(request, "libro/reglas.html", _base(
        request, grupos=grupos, hay_reglas=bool(todas), politica=clasificacion.politica_vigente(),
        politicas=PoliticaAgrupacion.objects.all()[:5], puede_aprobar=puede(ctx.rol, "aprobar_regla"), tabla=confianza.tabla(),
        tiempo_promedio=_mm_ss(tiempos["promedio"]), tiempo_mediana=_mm_ss(tiempos["mediana"]), fichas_medidas=tiempos["n"],
        correcciones=CorreccionClasificacion.objects.select_related("documento").order_by("-id")[:15],
        n2=dict(minimo=clasificacion.N2_MINIMO, meses=clasificacion.N2_MESES, proporcion=int(clasificacion.N2_PROPORCION * 100),
                suspende=clasificacion.CORRECCIONES_QUE_SUSPENDEN)))


@requiere("aprobar_regla")
@require_POST
def regla_decidir(request, rfc, periodo, regla_id, accion):
    """El contador aprueba, descarta, suspende o reactiva UNA regla."""
    r = _regla_del_post(request, regla_id)
    motivo = request.POST.get("motivo", "")
    try:
        if accion == "aprobar":
            r = clasificacion.aprobar_regla(r, _fecha(request.POST.get("vigente_desde")))
            messages.success(request, f"Regla aprobada v{r.version}: {r.condicion} → {r.cuenta_id}, vigente desde el "
                                      f"{r.vigente_desde:%d/%m/%Y}. Las propuestas vivas se prepararon de nuevo; lo publicado no cambia.")
        elif accion == "descartar":
            clasificacion.descartar_regla(r, motivo)
            messages.success(request, "Borrador descartado.")
        elif accion == "suspender":
            clasificacion.suspender_regla(r, motivo)
            messages.success(request, "Regla suspendida: deja de clasificar.")
        elif accion == "reactivar":
            clasificacion.reactivar_regla(r, motivo)
            messages.success(request, "Regla reactivada: vuelve a clasificar y su cuenta de correcciones empieza de cero.")
        else:
            raise Http404("Acción desconocida.")
    except clasificacion.ErrorClasificacion as e:
        messages.error(request, f"{e.codigo} · {e.mensaje}")
    return redirect("libro:reglas", rfc=rfc, periodo=periodo)


@requiere("aprobar_regla")
@require_POST
def reglas_criterios(request, rfc, periodo):
    """El contador carga los criterios del despacho (N3 y N4) para esta empresa."""
    try:
        creados, omitidos = clasificacion.cargar_criterios_del_despacho(_fecha(request.POST.get("vigente_desde")))
    except clasificacion.ErrorClasificacion as e:
        messages.error(request, f"{e.codigo} · {e.mensaje}")
        return redirect("libro:reglas", rfc=rfc, periodo=periodo)
    texto = f"Criterios del despacho: {creados} regla{'s' if creados != 1 else ''} nueva{'s' if creados != 1 else ''}."
    if omitidos:
        texto += f" {len(omitidos)} se omitieron porque su cuenta no existe o no se puede usar en este catálogo (RQ-20)."
    messages.success(request, texto)
    return redirect("libro:reglas", rfc=rfc, periodo=periodo)


@requiere("aprobar_regla")
@require_POST
def reglas_politica(request, rfc, periodo):
    """DEC-14 · El contador aprueba, cambia o retira la política de conceptos pequeños."""
    try:
        if request.POST.get("retirar"):
            clasificacion.retirar_politica()
            messages.success(request, "Política retirada: ningún concepto se agrupa.")
        else:
            pol = clasificacion.aprobar_politica(request.POST.get("tope"), request.POST.get("fuente"))
            messages.success(request, f"Política de conceptos pequeños v{pol.version} aprobada: hasta {pol.tope:,.2f}.")
    except clasificacion.ErrorClasificacion as e:
        messages.error(request, f"{e.codigo} · {e.mensaje}")
    return redirect("libro:reglas", rfc=rfc, periodo=periodo)
