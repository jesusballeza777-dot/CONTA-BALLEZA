"""F01V.2 · Preparación automática de propuestas (M06 mínimo, A04).

Preparar no autoriza: una propuesta no mueve saldos. Sólo se publica cuando una persona la valida y
`contabilizar()` la acepta. Aquí se arma la provisión de una venta a partir de su CFDI:

    Clientes (subcuenta del tercero)              total
        Ventas (cuenta de función según la tasa)          subtotal − descuento
        IVA trasladado no cobrado                         IVA del comprobante

La regla es la misma para PPD y PUE (DEC-38): el IVA pasa a «cobrado» al ligar el banco (F03A, F04).
Los importes se toman del XML; las cuentas, de la tabla `cuenta_funcion`. Si falta un dato la propuesta se
prepara de todos modos y dice qué falta («lo que falta se ve»): no se puede validar hasta completarlo.
"""
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from django.utils import timezone

from despacho.bitacora import registrar, transaccion_empresa
from despacho.contexto import actual, candado
from despacho.permisos import puede

from .catalogo import ErrorCatalogo, normalizar_codigo
from .contabilidad import clave_idempotente, fm, huella_propuesta, linea, propuesta
from .models import Cuenta, CuentaFuncion, DocumentoCartera, DocumentoFiscal, Propuesta, TerceroRol
from .plantillas import FUNCIONES

CENT = Decimal("0.01")
CERO = Decimal("0.00")
REGLA_VENTA = "provisión de venta v1"
VIVAS = ("preparada", "en_revision", "devuelta")


# ── Cuentas de función ──────────────────────────────────────────────────────────────────────────────────
def nombre_funcion(funcion):
    """Texto para la persona a partir de la clave: venta.tasa.0.160000 → «Ventas con IVA 16 %»."""
    partes = funcion.split(".")
    if funcion.startswith("venta.tasa."):
        try:
            tasa = Decimal(".".join(partes[2:])) * 100
        except InvalidOperation:
            return "Ventas con IVA a tasa no indicada"
        return f"Ventas con IVA {tasa.normalize():f} %"
    return {"venta.exento": "Ventas exentas de IVA", "venta.no_objeto": "Ventas no objeto de IVA",
            "iva.trasladado.no_cobrado": "IVA trasladado no cobrado"}.get(funcion, funcion)


def funciones():
    return {f.funcion: f for f in CuentaFuncion.objects.select_related("cuenta")}


@transaccion_empresa
def definir_funcion(funcion, cuenta, fuente):
    """El contador define o cambia la cuenta de una función. Cada cambio sube la versión y repara las propuestas vivas."""
    ctx = actual()
    if not puede(ctx.rol, "mantener_catalogo"):
        raise ErrorCatalogo("CAT-7", "Las cuentas de función las define el contador.")
    funcion, fuente = str(funcion or "").strip().lower(), " ".join(str(fuente or "").split())
    if not funcion or any(ch not in "abcdefghijklmnopqrstuvwxyz0123456789_." for ch in funcion):
        raise ErrorCatalogo("CAT-1", f"Clave de función inválida: «{funcion}».")
    if not fuente:
        raise ErrorCatalogo("CAT-2", "Indica la fuente de la regla (por ejemplo, «criterio del contador, 10/12/2026»).")
    codigo = normalizar_codigo(cuenta)
    cta = Cuenta.objects.filter(codigo=codigo).first()
    if cta is None or not cta.afectable or cta.estado != "activa":
        raise ErrorCatalogo("CAT-2", f"La cuenta {codigo} no existe, es acumulativa o está inactiva.")
    actual_ = CuentaFuncion.objects.select_for_update().filter(funcion=funcion).first()
    if actual_ is not None and actual_.cuenta_id == codigo:
        return actual_
    antes = actual_.cuenta_id if actual_ else None
    if actual_ is None:
        f = CuentaFuncion.objects.create(funcion=funcion, cuenta_id=codigo, version=1, fuente=fuente, definida_por=ctx.nombre_usuario,
                                         definida_en=timezone.now())
    else:
        CuentaFuncion.objects.filter(funcion=funcion).update(cuenta_id=codigo, version=actual_.version + 1, fuente=fuente,
                                                             definida_por=ctx.nombre_usuario, definida_en=timezone.now())
        f = CuentaFuncion.objects.get(funcion=funcion)
    registrar("FUNCION_DEFINIDA", {"funcion": funcion, "antes": antes, "despues": codigo, "version": f.version, "fuente": fuente})
    actualizar_propuestas()
    return f


def funciones_de_plantilla_faltantes():
    """Funciones de la plantilla que la empresa aún no define y cuya cuenta sí existe en su catálogo."""
    definidas = set(CuentaFuncion.objects.values_list("funcion", flat=True))
    existentes = set(Cuenta.objects.filter(codigo__in=[c for _, c in FUNCIONES], afectable=True, estado="activa")
                     .values_list("codigo", flat=True))
    return [(f, c) for f, c in FUNCIONES if f not in definidas and c in existentes]


# ── Provisión de una venta ──────────────────────────────────────────────────────────────────────────────
def _dos(x):
    return f"{Decimal(x).quantize(CENT):.2f}"


def _clave_de_venta(concepto):
    """Función contable del concepto según su IVA trasladado, tal como viene en el XML."""
    ivas = [t for t in concepto.get("traslados", []) if t.get("impuesto") == "002"]
    if not ivas:
        return "venta.no_objeto"
    if ivas[0].get("factor") == "Exento":
        return "venta.exento"
    return f"venta.tasa.{ivas[0].get('tasa')}"


def _ventas_por_funcion(doc):
    """Reparte (subtotal − descuento) entre las funciones de venta de los conceptos. Devuelve (dict, pendiente)."""
    neto = doc.subtotal - doc.descuento
    grupos = {}
    for c in doc.conceptos:
        k = _clave_de_venta(c)
        grupos[k] = grupos.get(k, Decimal("0")) + Decimal(c["importe"]) - Decimal(c.get("descuento") or "0")
    if not grupos:
        return {}, "El comprobante no trae conceptos."
    if len(grupos) == 1:
        return {next(iter(grupos)): neto}, ""
    redondeados = {k: v.quantize(CENT, ROUND_HALF_UP) for k, v in grupos.items()}
    diferencia = neto - sum(redondeados.values(), CERO)
    if diferencia != 0:
        # Sólo se admite el redondeo de centavos de los conceptos; va a la función de mayor importe.
        if abs(diferencia) > CENT * len(grupos):
            return redondeados, (f"Los conceptos suman {fm(sum(redondeados.values(), CERO))} y el subtotal menos descuento es "
                                 f"{fm(neto)}: el XML no cuadra.")
        mayor = max(redondeados, key=lambda k: (redondeados[k], k))
        redondeados[mayor] += diferencia
    return redondeados, ""


def _provision_venta(doc):
    """Contenido de la propuesta, lo que falta para validarla y la regla que la armó."""
    empresa = actual().empresa
    pendientes, usadas = [], []
    tercero = doc.tercero
    nombre = tercero.nombre if tercero else (doc.receptor_nombre or doc.receptor_rfc)
    concepto = f"{doc.referencia} {nombre}" + (f" ({doc.metodo_pago})" if doc.metodo_pago else "")
    evento = dict(tipo="PROVISION", origen=str(doc.uuid), version=1, referencia=doc.referencia)
    base = dict(evidencia=f"CFDI {doc.uuid}", fuente_id=doc.fuente_id)

    if doc.moneda != empresa.moneda_registro:
        return (propuesta("diario", doc.fecha_economica.isoformat(), concepto, evento, [], **base),
                f"Comprobante en {doc.moneda}: la provisión en moneda extranjera llega con la fase F04FX.", REGLA_VENTA)

    # Cliente: la subcuenta del tercero es la cuenta de control de su documento (RQ-19).
    cuenta_cliente, tercero_id = None, None
    rol = TerceroRol.objects.filter(tercero=tercero, rol="cliente", moneda=doc.moneda).first() if tercero else None
    if tercero is None or tercero.estado == "propuesto" or rol is None:
        pendientes.append(f"Confirma a {nombre} ({doc.receptor_rfc}) como cliente para asignarle su subcuenta.")
    elif tercero.estado != "activo":
        pendientes.append(f"El expediente de {nombre} está inactivo: el contador decide si se reactiva.")
    else:
        cuenta_cliente, tercero_id = rol.subcuenta_id, tercero.id

    folio = doc.referencia
    if cuenta_cliente and DocumentoCartera.objects.filter(tipo="CXC", tercero_id=tercero_id, folio=folio).exclude(uuid_cfdi=doc.uuid).exists():
        folio = f"{doc.referencia} ({str(doc.uuid)[:8]})"            # el mismo folio en otro comprobante del cliente

    otros = sorted({t.get("impuesto") for t in doc.impuestos.get("traslados", []) if t.get("impuesto") != "002"})
    if otros:
        pendientes.append("El comprobante traslada impuestos distintos del IVA (" + ", ".join(otros) + "): sin regla todavía (F03).")
    if doc.iva_retenido or doc.isr_retenido or doc.impuestos.get("retenciones"):
        pendientes.append("El comprobante trae retenciones: su tratamiento en ventas llega con F03.")

    defs = funciones()
    ventas, falta = _ventas_por_funcion(doc)
    if falta:
        pendientes.append(falta)
    lineas = [linea(cuenta_cliente or "", debe=_dos(doc.total), documento=folio)]
    for k in sorted(ventas):
        if ventas[k] == 0:
            continue
        f = defs.get(k)
        if f is None:
            pendientes.append(f"Por clasificar: no hay cuenta de función para «{nombre_funcion(k)}» ({k}). La define el contador.")
        else:
            usadas.append(f)
        lineas.append(linea(f.cuenta_id if f else "", haber=_dos(ventas[k])))
    if doc.iva_trasladado:
        f = defs.get("iva.trasladado.no_cobrado")
        if f is None:
            pendientes.append("Por clasificar: no hay cuenta de función para el IVA trasladado no cobrado. La define el contador.")
        else:
            usadas.append(f)
        lineas.append(linea(f.cuenta_id if f else "", haber=_dos(doc.iva_trasladado)))

    cargos = sum((Decimal(l["debe"]) for l in lineas), CERO)
    abonos = sum((Decimal(l["haber"]) for l in lineas), CERO)
    if cargos != abonos and not falta and not otros and not doc.impuestos.get("retenciones"):
        pendientes.append(f"El XML no cuadra: total {fm(cargos)} ≠ subtotal − descuento + IVA {fm(abonos)}.")

    altas = []
    if cuenta_cliente:
        altas.append(dict(tipo="CXC", folio=folio, tercero_id=tercero_id, cuenta=cuenta_cliente, total=_dos(doc.total),
                          moneda=doc.moneda, uuid_cfdi=str(doc.uuid)))
    regla = "N1 · " + REGLA_VENTA + "".join(f" · {f.funcion} v{f.version}" for f in usadas)
    return (propuesta("diario", doc.fecha_economica.isoformat(), concepto, evento, lineas, altas=altas, **base),
            " ".join(pendientes), regla)


def preparable(doc):
    """En F01V y F02 sólo se prepara la provisión de una venta (ingreso emitido). Compras y notas llegan con F03."""
    return doc.rol == "emitido" and doc.tipo == "I"


def por_que_sin_propuesta(doc):
    if preparable(doc):
        return ""
    if doc.tipo == "P":
        return "Un REP no genera póliza: confirma el efecto fiscal de un cobro (F03A)."
    if doc.tipo == "N":
        return "Nómina: fuera del alcance de esta fase (M33)."
    if doc.tipo == "T":
        return "Traslado: no genera póliza."
    if doc.rol == "recibido":
        return "La propuesta de compras y gastos necesita la clasificación por concepto (F03)."
    return "Las notas de crédito se proponen con la cartera (F03A)."


def propuesta_viva(doc):
    return Propuesta.objects.filter(documento=doc).exclude(estado="obsoleta").first()


@transaccion_empresa
def preparar(doc):
    """Prepara o actualiza la propuesta del documento. Idempotente: sin cambios no hace nada.

    Devuelve la propuesta viva (o la validada), o None si el documento no genera propuesta en esta fase.
    """
    ctx = actual()
    if not preparable(doc):
        return None
    clave = clave_idempotente(ctx.rfc, "PROVISION", doc.uuid, 1)
    # El mismo candado que usa contabilizar(): preparar y validar el mismo evento nunca se cruzan.
    candado(f"idem|{clave}")
    viva = Propuesta.objects.select_for_update().filter(evento_tipo="PROVISION", evento_origen=str(doc.uuid)).exclude(estado="obsoleta").first()
    if viva is not None and viva.estado == "validada":
        return viva
    if getattr(doc, "estado_sat", "vigente") == "cancelado":
        if viva is not None:
            detener(viva, f"CFDI cancelado en el SAT ({doc.referencia}).")
        return None
    contenido, pendiente, regla = _provision_venta(doc)
    huella = huella_propuesta(contenido)
    if viva is not None and viva.hash == huella and viva.pendiente == pendiente:
        return viva
    ultima = Propuesta.objects.filter(evento_tipo="PROVISION", evento_origen=str(doc.uuid)).order_by("-version").first()
    version = (ultima.version if ultima else 0) + 1
    if viva is not None:
        detener(viva, f"Se preparó la versión {version}: cambió el origen o la regla.")
    nueva = Propuesta.objects.create(documento=doc, evento_tipo="PROVISION", evento_origen=str(doc.uuid), version=version, clave_idem=clave,
                                     hash=huella, contenido=contenido, regla_version=regla, referencia=doc.referencia,
                                     fecha=doc.fecha_economica, total=doc.total, pendiente=pendiente, preparada_por=ctx.nombre_usuario)
    registrar("PROPUESTA_LISTA", {"propuesta": nueva.id, "documento": doc.referencia, "uuid": str(doc.uuid), "version": version,
                                  "huella": huella, "regla": regla, "pendiente": pendiente})
    return nueva


def detener(prop, motivo):
    """La propuesta deja de poder validarse. No se borra: queda obsoleta con su motivo.

    Sólo se detiene una propuesta viva: si en el intervalo se validó, su póliza manda y aquí no se toca nada.
    """
    detenidas = Propuesta.objects.filter(pk=prop.pk, estado__in=VIVAS).update(
        estado="obsoleta", motivo=motivo, decidida_por=actual().nombre_usuario, decidida_en=timezone.now())
    if not detenidas:
        return False
    registrar("PROPUESTA_OBSOLETA", {"propuesta": prop.id, "documento": prop.referencia, "version": prop.version, "motivo": motivo})
    return True


def actualizar_propuestas(documentos=None):
    """Vuelve a preparar las propuestas vivas (o las de `documentos`) después de un cambio de regla o de tercero."""
    if documentos is None:
        ids = Propuesta.objects.filter(estado__in=VIVAS, documento__isnull=False).values_list("documento_id", flat=True)
        documentos = DocumentoFiscal.objects.filter(pk__in=list(ids)).select_related("tercero")
    return [p for p in (preparar(d) for d in documentos) if p is not None]


def actualizar_del_tercero(tercero):
    """Al confirmar un tercero o darle un rol, sus documentos sin póliza se vuelven a preparar."""
    docs = DocumentoFiscal.objects.filter(tercero=tercero).select_related("tercero")
    return actualizar_propuestas([d for d in docs if preparable(d)])
