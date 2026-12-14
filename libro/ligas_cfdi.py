"""F15.3 · MA-07 · CFDI de comisiones del banco y vales con RFC o UUID.

Un CFDI recibido que ampara gastos ya registrados por otra vía se LIGA a ellos; no se provisiona otra vez (sería el mismo
gasto dos veces) y el papel de IVA lo reconoce como el comprobante de ese IVA. Nada de esto escribe en el diario.

  · Comisiones: el CFDI mensual del banco (emisor = el RFC que el contador anotó en la cuenta bancaria, fecha en el mes) se
    liga con las comisiones identificadas de esa cuenta en el mes si cuadra al centavo: Σ cargos = total del CFDI y Σ IVA de
    sus desgloses = IVA trasladado del CFDI. Si no cuadra, no se liga y se dice la diferencia (nunca se fuerza).
  · Vales: `caja.capturar_vale(..., uuid=…, rfc_emisor=…)`. Con UUID, se coteja con el CFDI recibido de ese UUID (RFC si se
    anotó, total y mes); sólo con RFC, con el único CFDI recibido de ese RFC por el mismo total en el mes. Sin coincidencia,
    el vale queda como hoy, con su faltante; la liga se intenta otra vez cuando el CFDI llega.

Un CFDI cuya provisión ya se publicó no se liga: ya está en libros y el gasto quedaría dos veces (se dice; lo corrige una
persona con contrapartida). La liga se deshace con motivo y entonces el CFDI vuelve a su propuesta.
"""
import re
from decimal import Decimal

from django.db.models import Q
from django.utils import timezone

from despacho.bitacora import registrar, transaccion_empresa
from despacho.contexto import actual, candado
from despacho.permisos import puede

from .models import (CfdiBancoAparte, ComprobanteLigado, CuentaBancaria, CuentaFuncion, DocumentoFiscal, LayoutVersion, MovimientoBancario, Propuesta,
                     ValeCaja)

CERO = Decimal("0.00")
RFC = re.compile(r"^[A-ZÑ&]{3,4}[0-9]{6}[A-Z0-9]{3}$")


class ErrorLiga(ValueError):
    def __init__(self, codigo, mensaje):
        super().__init__(f"{codigo} · {mensaje}")
        self.codigo, self.mensaje = codigo, mensaje


def _periodo(fecha):
    return fecha.strftime("%Y-%m")


def _vigentes():
    return ComprobanteLigado.objects.filter(estado="vigente")


def ligado(doc):
    return _vigentes().filter(documento_fiscal_id=doc.id).exists()


CAMBIO_LAYOUT = "Cambió el layout"


def desligado(doc):
    """Una persona deshizo su liga: el CFDI ya no se liga solo (va por su propuesta). Una liga que se soltó porque cambió el
    layout de su movimiento no cuenta: se vuelve a intentar."""
    return (ComprobanteLigado.objects.filter(documento_fiscal_id=doc.id, estado="deshecha")
            .exclude(motivo__startswith=CAMBIO_LAYOUT).exists())


def soltar_movimiento(mov_id, version):
    """El layout de una comisión ligada cambió (versión nueva): la liga de su CFDI se suelta y se vuelve a intentar."""
    x = _vigentes().filter(mov_id=mov_id).first()
    if x is None:
        return
    ctx = actual()
    hermanas = list(_vigentes().filter(documento_fiscal_id=x.documento_fiscal_id))
    ComprobanteLigado.objects.filter(pk__in=[h.pk for h in hermanas]).update(
        estado="deshecha", deshecha_por=ctx.nombre_usuario, deshecha_en=timezone.now(),
        motivo=f"{CAMBIO_LAYOUT} de {mov_id} (v{version}): la liga se vuelve a intentar.")
    registrar("COMPROBANTE_DESLIGADO", {"documento": x.documento_fiscal_id, "ligas": [h.id for h in hermanas], "motivo": "cambio de layout",
                                        "mov": mov_id})
    from . import preparacion
    preparacion.preparar(DocumentoFiscal.objects.get(pk=x.documento_fiscal_id))


def de_movimientos(mov_ids):
    """{mov_id: DocumentoFiscal} de las comisiones ligadas."""
    return {x.mov_id: x.documento_fiscal for x in _vigentes().filter(mov_id__in=list(mov_ids)).select_related("documento_fiscal")}


def de_vales(vale_ids):
    return {x.vale_id: x.documento_fiscal for x in _vigentes().filter(vale_id__in=list(vale_ids)).select_related("documento_fiscal")}


def de_poliza(evento):
    """Los CFDI ligados a lo que registró una póliza (su evento): la comisión del banco o los vales de un consumo de caja."""
    if evento.tipo == "COMISION":
        return [x.documento_fiscal for x in _vigentes().filter(mov_id=evento.origen).select_related("documento_fiscal")]
    if evento.tipo == "CONSUMO_CAJA":
        return [x.documento_fiscal for x in _vigentes().filter(vale__consumo=evento.origen).select_related("documento_fiscal")]
    return []


def cubre_propuesta(prop):
    """¿Lo que carga a gastos esta propuesta (sin CFDI propio) ya tiene su CFDI ligado? Comisión: su movimiento; consumo de
    caja: todos sus vales con IVA o gasto."""
    if prop.evento_tipo == "COMISION":
        return _vigentes().filter(mov_id=prop.evento_origen).exists()
    if prop.evento_tipo == "CONSUMO_CAJA":
        vales = list(ValeCaja.objects.filter(consumo=prop.evento_origen).values_list("id", flat=True))
        return bool(vales) and _vigentes().filter(vale_id__in=vales).count() == len(vales)
    return False


def publicados():
    """CFDI ligados cuyos gastos ya están en libros (para el control de documentos del mes, RQ-41)."""
    from .bancos import en_libros, hecho_por_clave
    out = set()
    for x in _vigentes().select_related("vale"):
        if x.origen == "vale":
            if x.vale.consumo and Propuesta.objects.filter(evento_tipo="CONSUMO_CAJA", evento_origen=x.vale.consumo, estado="validada").exists():
                out.add(x.documento_fiscal_id)
        else:
            h = hecho_por_clave(x.mov_id)
            if h is not None and en_libros(h):
                out.add(x.documento_fiscal_id)
    return out


def _provision_publicada(doc):
    """¿El CFDI ya está en libros por su cuenta? Su provisión validada o, por cualquier otra vía (propuesta combinada DEC-38,
    apertura M17), su documento de cartera. Auditoría F15: no basta mirar la provisión."""
    from .models import DocumentoCartera
    return (Propuesta.objects.filter(documento=doc, evento_tipo="PROVISION", estado="validada").exists()
            or DocumentoCartera.objects.filter(uuid_cfdi=doc.uuid).exists())


def _iva_de_layout(lay, cuenta_iva):
    return sum((x.importe for x in lay.aplicaciones.all() if x.cuenta_id and x.cuenta_id == cuenta_iva), CERO)


# ══════════════════════════════════════════════════════════════════════════════ El RFC del banco
@transaccion_empresa
def definir_rfc_banco(cb, rfc):
    """El contador anota con qué RFC emite el banco el CFDI de sus comisiones (está en el propio CFDI)."""
    if not puede(actual().rol, "mantener_bancos"):
        raise ErrorLiga("LIG-PERMISO", "El RFC del banco lo anota el contador.")
    rfc = str(rfc or "").strip().upper() or None
    if rfc is not None and not RFC.match(rfc):
        raise ErrorLiga("LIG-RFC", f"«{rfc[:20]}» no es un RFC de persona moral o física.")
    CuentaBancaria.objects.filter(pk=cb.pk).update(rfc_cfdi=rfc)
    registrar("RFC_BANCO", {"cuenta": cb.cuenta_id, "rfc": rfc})
    if rfc:
        # C2 · lo que ya llegó de ese RFC con su provisión aún sin validar se prepara otra vez: ahora espera su liga.
        from . import preparacion
        vivas = Propuesta.objects.filter(evento_tipo="PROVISION", estado__in=preparacion.VIVAS,
                                         documento__rol="recibido", documento__emisor_rfc=rfc).values_list("documento_id", flat=True)
        for doc in DocumentoFiscal.objects.filter(pk__in=list(vivas)).order_by("id"):
            preparacion.preparar(doc)
    return rfc


# ══════════════════════════════════════════════════════════════════════════════ Comisiones del banco
def comisiones_del_mes(cb, periodo):
    """[(movimiento, importe, iva)] de las comisiones identificadas de la cuenta en el mes que no tienen CFDI ligado."""
    anio, mes = (int(x) for x in periodo.split("-"))
    cuenta_iva = CuentaFuncion.objects.filter(funcion="iva.acreditable.pagado").values_list("cuenta_id", flat=True).first()
    ya = set(_vigentes().filter(origen="comision").values_list("mov_id", flat=True))
    out = []
    for m in MovimientoBancario.objects.filter(cuenta_bancaria=cb, fecha_op__year=anio, fecha_op__month=mes, cargo__gt=0).order_by("fecha_op", "id"):
        if m.mov_id in ya:
            continue
        lay = LayoutVersion.objects.filter(mov_id=m.mov_id, estado="confirmado").order_by("-version").first()
        if lay is not None and lay.naturaleza == "comision":
            out.append((m, m.importe, _iva_de_layout(lay, cuenta_iva)))
    return out


def ligar_comisiones(periodo, cb=None, preparar=True):
    """Liga el CFDI del banco del mes con sus comisiones si cuadra al centavo. Devuelve [dict(cuenta, estado, texto)]."""
    out = []
    for c in ([cb] if cb is not None else CuentaBancaria.objects.exclude(rfc_cfdi__isnull=True).order_by("cuenta_id")):
        if not c.rfc_cfdi:
            continue
        anio, mes = (int(x) for x in periodo.split("-"))
        cfdis = [d for d in DocumentoFiscal.objects.filter(rol="recibido", tipo="I", estado_sat="vigente", emisor_rfc=c.rfc_cfdi,
                                                          fecha_economica__year=anio, fecha_economica__month=mes).order_by("fecha_economica", "id")
                 if not ligado(d) and not desligado(d)]
        movs = comisiones_del_mes(c, periodo)
        if not cfdis:
            if movs:
                out.append(dict(cuenta=c.alias, estado="sin_cfdi", texto=f"{len(movs)} comisión(es) de {c.alias} en {periodo} sin el CFDI del banco "
                                                                          f"({c.rfc_cfdi}) cargado."))
            continue
        if len(cfdis) > 1:
            out.append(dict(cuenta=c.alias, estado="varios", texto=f"{len(cfdis)} CFDI de {c.rfc_cfdi} en {periodo}: la liga automática es de "
                                                                    "uno por mes; revísalos con el fiscalista."))
            continue
        doc = cfdis[0]
        if _provision_publicada(doc):
            out.append(dict(cuenta=c.alias, estado="provisionado", texto=f"{doc.referencia} ya se provisionó como compra: el gasto estaría dos "
                                                                          "veces. Lo corrige una persona con contrapartida."))
            continue
        total, iva = sum((i for _, i, _ in movs), CERO), sum((v for _, _, v in movs), CERO)
        if not movs or total != doc.total or iva != doc.iva_trasladado:
            out.append(dict(cuenta=c.alias, estado="no_cuadra", cfdi=doc.referencia,
                            texto=f"{doc.referencia} de {c.rfc_cfdi}: total {doc.total:,.2f} e IVA {doc.iva_trasladado:,.2f}; las comisiones "
                                  f"identificadas del mes suman {total:,.2f} e IVA {iva:,.2f}. No se liga: la diferencia se aclara."))
            continue
        try:
            _crear(doc, [("comision", m.mov_id, None, importe, v) for m, importe, v in movs], periodo, "RFC del banco + mes + IVA", preparar)
        except ErrorLiga as e:
            out.append(dict(cuenta=c.alias, estado="no_cuadra", cfdi=doc.referencia, texto=f"{doc.referencia}: {e.mensaje}. No se liga."))
            continue
        out.append(dict(cuenta=c.alias, estado="ligado", cfdi=doc.referencia,
                        texto=f"{doc.referencia} ampara {len(movs)} comisión(es) de {c.alias} ({iva:,.2f} de IVA)."))
    return out


@transaccion_empresa
def _crear(doc, renglones, periodo, criterio, preparar=True):
    """Crea las ligas. Lo que se comprobó antes (fuera del candado) se comprueba otra vez aquí, con el candado del CFDI y de cada
    movimiento o vale: dos «Ligar» a la vez, o un «Ligar» y la captura de un vale, no ligan el mismo comprobante dos veces
    (auditoría F15)."""
    ctx = actual()
    candado(f"liga|{doc.uuid}")
    for llave in sorted(f"liga|mov|{r[1]}" if r[1] else f"liga|vale|{r[2].id}" for r in renglones):
        candado(llave)
    if _provision_publicada(doc):
        raise ErrorLiga("LIG-CARRERA", f"{doc.referencia} ya está en libros por su cuenta: el gasto estaría dos veces")
    if _vigentes().filter(documento_fiscal_id=doc.id).exists():
        raise ErrorLiga("LIG-CARRERA", f"{doc.referencia} ya ampara otro gasto")
    ocupados = (set(_vigentes().filter(mov_id__in=[r[1] for r in renglones if r[1]]).values_list("mov_id", flat=True))
                | {f"vale {v}" for v in _vigentes().filter(vale_id__in=[r[2].id for r in renglones if r[2]]).values_list("vale_id", flat=True)})
    if ocupados:
        raise ErrorLiga("LIG-CARRERA", f"ya tienen su CFDI ligado: {', '.join(sorted(str(x) for x in ocupados))}")
    creadas = []
    for origen, mov_id, vale, importe, iva in renglones:
        creadas.append(ComprobanteLigado.objects.create(documento_fiscal=doc, origen=origen, mov_id=mov_id, vale=vale, periodo=periodo,
                                                        importe=importe, iva=iva, criterio=criterio, ligado_por=ctx.nombre_usuario))
    registrar("COMPROBANTE_LIGADO", {"documento": doc.id, "uuid": str(doc.uuid), "referencia": doc.referencia, "criterio": criterio,
                                     "movimientos": [r[1] for r in renglones if r[1]], "vales": [r[2].folio for r in renglones if r[2]],
                                     "iva": str(sum((r[4] for r in renglones), CERO))})
    if preparar:
        from . import preparacion
        preparacion.preparar(doc)                             # su provisión viva, si la tenía, se detiene: ya está en libros por otra vía
    return creadas


# ══════════════════════════════════════════════════════════════════════════════ Vales
# Catálogos del SAT (no son tasas ni topes): forma de pago 01 = efectivo; ClaveProdServ 151015xx = combustibles.
FORMA_EFECTIVO = "01"
SEGMENTO_COMBUSTIBLE = "151015"


def _no_ampara(vale, doc):
    """Auditoría F15 · el CFDI no ampara el IVA que el vale toma: lo dice y no se liga. El total no basta (art. 5 LIVA)."""
    if vale.iva > 0 and doc.iva_trasladado != vale.iva:
        return f"el IVA del vale ({vale.iva:,.2f}) no es el que traslada {doc.referencia} ({doc.iva_trasladado:,.2f}): se corrige el vale o se aclara"
    if vale.iva > 0 and (doc.forma_pago or "").strip() == FORMA_EFECTIVO and any(
            str((c or {}).get("clave", "")).startswith(SEGMENTO_COMBUSTIBLE) for c in (doc.conceptos or [])):
        return (f"{doc.referencia} es de combustible pagado en efectivo (forma de pago 01): no es deducible ni su IVA acreditable "
                "(DEC-34); lo trata el contador")
    return ""


def candidato_de_vale(vale):
    """El CFDI recibido que ampara el vale, o (None, motivo)."""
    doc, motivo = _candidato_de_vale(vale)
    if doc is not None:
        falla = _no_ampara(vale, doc)
        if falla:
            return None, falla
    return doc, motivo


def _candidato_de_vale(vale):
    mes = (vale.fecha.year, vale.fecha.month)
    base = DocumentoFiscal.objects.filter(rol="recibido", tipo="I", estado_sat="vigente")
    if vale.uuid_cfdi:
        doc = base.filter(uuid=vale.uuid_cfdi).first()
        if doc is None:
            return None, "el CFDI de ese UUID aún no está cargado"
        if desligado(doc):
            return None, f"una persona deshizo la liga de {doc.referencia}"
        if vale.rfc_emisor and doc.emisor_rfc != vale.rfc_emisor:
            return None, f"el CFDI es de {doc.emisor_rfc}, no de {vale.rfc_emisor}"
        if doc.total != vale.total or (doc.fecha_economica.year, doc.fecha_economica.month) != mes:
            return None, f"el CFDI es por {doc.total:,.2f} del {doc.fecha_economica:%d/%m/%Y}; el vale, por {vale.total:,.2f} del {vale.fecha:%d/%m/%Y}"
        return doc, "UUID"
    if vale.rfc_emisor:
        # Auditoría F15 · un vale que nació no deducible (p. ej. sin comprobante porque su CFDI aún no llegaba) también se liga:
        # si no, su CFDI se provisionaría como compra y el gasto quedaría dos veces. El vale sigue como se publicó.
        docs = _por_rfc(vale.rfc_emisor, vale.total, vale.fecha)
        if len(docs) == 1:
            return docs[0], "RFC + importe + fecha"
        return None, ("ningún CFDI de ese RFC por ese total en el mes" if not docs else f"{len(docs)} CFDI de ese RFC por ese total: anota el UUID")
    return None, "el vale no trae UUID ni RFC"


def _por_rfc(rfc, total, fecha):
    return [d for d in DocumentoFiscal.objects.filter(rol="recibido", tipo="I", estado_sat="vigente", emisor_rfc=rfc, total=total,
                                                      fecha_economica__year=fecha.year, fecha_economica__month=fecha.month)
            if not ligado(d) and not desligado(d) and not _provision_publicada(d)]


def candidato_por_rfc(rfc, total, fecha):
    """Al capturar un vale sólo con el RFC: el único CFDI recibido de ese RFC por ese total en el mes, o None."""
    docs = _por_rfc(rfc, total, fecha)
    return docs[0] if len(docs) == 1 else None


def ligar_vale(vale, preparar=True):
    """Liga el vale con su CFDI si coincide. Devuelve (liga | None, motivo)."""
    if _vigentes().filter(vale_id=vale.id).exists():
        return None, "ya ligado"
    doc, criterio = candidato_de_vale(vale)
    if doc is None:
        return None, criterio
    if _provision_publicada(doc):
        return None, f"{doc.referencia} ya se provisionó como compra: el gasto estaría dos veces"
    if _vigentes().filter(documento_fiscal_id=doc.id).exists():
        return None, f"{doc.referencia} ya ampara otro gasto"
    try:
        (liga,) = _crear(doc, [("vale", None, vale, vale.total, vale.iva)], _periodo(vale.fecha), criterio, preparar)
    except ErrorLiga as e:
        return None, e.mensaje
    return liga, criterio + (f" (el vale sigue no deducible: {vale.motivo}; si su CFDI lo ampara, lo corrige el contador con contrapartida)"
                             if vale.motivo else "")


def ligar(periodo):
    """Comisiones del mes y vales sin liga. Lo que no coincide se queda como estaba, con su motivo."""
    if not puede(actual().rol, "identificar_banco"):
        raise ErrorLiga("LIG-PERMISO", "Tu función consulta: las ligas las hace el auxiliar o el contador.")
    out = ligar_comisiones(periodo)
    anio, mes = (int(x) for x in periodo.split("-"))
    for v in ValeCaja.objects.filter(fecha__year=anio, fecha__month=mes).exclude(uuid_cfdi__isnull=True, rfc_emisor="").order_by("fecha", "id"):
        liga, motivo = ligar_vale(v)
        if liga is not None:
            out.append(dict(cuenta=v.fondo.clave, estado="ligado", cfdi=liga.documento_fiscal.referencia, texto=f"Vale {v.folio}: {motivo}."))
        elif motivo != "ya ligado":
            out.append(dict(cuenta=v.fondo.clave, estado="sin_cfdi", texto=f"Vale {v.folio}: {motivo}."))
    return out


def al_llegar(doc):
    """Al prepararse un CFDI recibido: si ampara comisiones del banco o un vale, se liga. Devuelve si quedó ligado."""
    if ligado(doc):
        return True
    if doc.rol != "recibido" or doc.tipo != "I" or doc.estado_sat != "vigente" or desligado(doc):
        return False
    p = _periodo(doc.fecha_economica)
    cb = CuentaBancaria.objects.filter(rfc_cfdi=doc.emisor_rfc).first()
    if cb is not None:
        ligar_comisiones(p, cb, preparar=False)
        if ligado(doc):
            return True
    for v in ValeCaja.objects.filter(Q(uuid_cfdi=doc.uuid) | Q(rfc_emisor=doc.emisor_rfc, total=doc.total, uuid_cfdi__isnull=True)):
        if ligar_vale(v, preparar=False)[0] is not None and ligado(doc):
            return True
    return False


# ═══════════════════════════════════════════════════════════════════════ C2 · CFDI del banco que no se ligó
def aparte(doc):
    return CfdiBancoAparte.objects.filter(documento_fiscal_id=doc.id).exists()


def pendiente_banco(doc):
    """Auditoría F13–F16 · C2. El texto con que la provisión de un CFDI del banco queda detenida (C12), o «». Un CFDI emitido
    con el RFC que el contador anotó para un banco ampara, por lo común, comisiones que ya entraron por el estado de cuenta:
    provisionarlo sin ligarlo las duplica (gasto e IVA acreditable). Se libera al ligarse, si una persona deshizo su liga o
    si el contador decide provisionarlo aparte con su motivo."""
    if doc.rol != "recibido" or doc.tipo != "I" or doc.estado_sat != "vigente" or not doc.emisor_rfc:
        return ""
    cb = CuentaBancaria.objects.filter(rfc_cfdi=doc.emisor_rfc).order_by("cuenta_id").first()
    if cb is None or ligado(doc) or desligado(doc) or aparte(doc):
        return ""
    return (f"CFDI del banco ({cb.alias}, RFC {doc.emisor_rfc}) sin ligar a sus comisiones del mes: si ampara comisiones ya "
            "registradas por el estado de cuenta, provisionarlo las duplica. Lígalo en Bancos (o espera su estado de cuenta) o el "
            "contador decide «provisionar aparte» con su motivo.")


def bancos_sin_ligar(cb=None):
    """Los CFDI de un banco que esperan liga o la decisión del contador (para la pantalla de la cuenta). No escribe."""
    rfcs = [cb.rfc_cfdi] if cb is not None and cb.rfc_cfdi else \
        list(CuentaBancaria.objects.exclude(rfc_cfdi__isnull=True).exclude(rfc_cfdi="").values_list("rfc_cfdi", flat=True))
    if not rfcs:
        return []
    docs = DocumentoFiscal.objects.filter(rol="recibido", tipo="I", estado_sat="vigente", emisor_rfc__in=rfcs).order_by("fecha_emision", "id")
    return [d for d in docs if pendiente_banco(d)]


@transaccion_empresa
def provisionar_aparte(documento_id, motivo):
    """El contador decide que un CFDI del banco que no se liga se provisiona aparte (con su motivo). Su provisión se prepara de
    nuevo, ya sin el `pendiente`; la valida una persona como cualquier otra."""
    ctx = actual()
    if not puede(ctx.rol, "aprobar_regla"):
        raise ErrorLiga("LIG-PERMISO", "Que un CFDI del banco se provisione aparte lo decide el contador.")
    motivo = " ".join(str(motivo or "").split())[:300]
    if len(motivo) < 10:
        raise ErrorLiga("LIG-MOTIVO", "Escribe el motivo (al menos 10 caracteres): qué ampara ese CFDI si no son las comisiones.")
    candado(f"cfdi_banco_aparte|{documento_id}")
    doc = DocumentoFiscal.objects.filter(pk=documento_id).first()
    if doc is None or not pendiente_banco(doc):
        raise ErrorLiga("LIG-ESTADO", "Ese CFDI no espera esta decisión: ya se ligó, ya se decidió o no es de un banco.")
    d = CfdiBancoAparte.objects.create(documento_fiscal=doc, motivo=motivo, decidido_por=ctx.nombre_usuario)
    registrar("CFDI_BANCO_APARTE", {"documento": doc.id, "uuid": str(doc.uuid), "emisor": doc.emisor_rfc, "total": str(doc.total),
                                    "motivo": motivo[:200]})
    from . import preparacion
    preparacion.preparar(doc)
    return d


@transaccion_empresa
def deshacer(liga, motivo):
    """La liga estaba mal: se deshace con motivo y el CFDI vuelve a su propuesta (lo decide el contador o el fiscalista)."""
    ctx = actual()
    if not (puede(ctx.rol, "aprobar_regla") or puede(ctx.rol, "revisar_papel")):
        raise ErrorLiga("LIG-PERMISO", "Una liga la deshace el contador o el fiscalista.")
    motivo = " ".join(str(motivo or "").split())
    if len(motivo) < 10:
        raise ErrorLiga("LIG-MOTIVO", "Escribe el motivo (al menos 10 caracteres).")
    liga = ComprobanteLigado.objects.select_for_update().get(pk=liga.pk)
    if liga.estado != "vigente":
        raise ErrorLiga("LIG-ESTADO", "La liga ya estaba deshecha.")
    hermanas = list(_vigentes().filter(documento_fiscal_id=liga.documento_fiscal_id))
    ComprobanteLigado.objects.filter(pk__in=[x.pk for x in hermanas]).update(estado="deshecha", deshecha_por=ctx.nombre_usuario,
                                                                            deshecha_en=timezone.now(), motivo=motivo[:300])
    registrar("COMPROBANTE_DESLIGADO", {"documento": liga.documento_fiscal_id, "ligas": [x.id for x in hermanas], "motivo": motivo[:200]})
    from . import preparacion
    preparacion.preparar(DocumentoFiscal.objects.get(pk=liga.documento_fiscal_id))
    return len(hermanas)
