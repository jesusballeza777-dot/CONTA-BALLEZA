"""M06 · Preparación automática de propuestas (F01V mínimo, F03 completo · A04, A16, biblia §5.5).

Preparar no autoriza: una propuesta no mueve saldos. Sólo se publica cuando una persona la valida y
`contabilizar()` la acepta, una por una. Aquí se arma la provisión a partir del CFDI:

    Venta (emitido)                                    Compra o gasto (recibido)
    Clientes (subcuenta del tercero)     total         Gasto, inventario o activo (M20)   importe por concepto
        Ventas (función según la tasa)   subtotal      IVA pendiente de pago (119)        IVA del comprobante
        IVA trasladado no cobrado (209)  IVA               Proveedores (subcuenta)                total a pagar
                                                           ISR retenido · IVA retenido            retenciones del CFDI

La regla es la misma para PPD y PUE (DEC-38): el IVA pasa a «cobrado» o «pagado» al ligar el banco (F03A, F04).
Los importes se toman del XML; las cuentas de impuestos y ventas, de la tabla `cuenta_funcion`; la cuenta de cada
concepto de compra, del motor de clasificación (`clasificacion.py`). Si falta un dato la propuesta se prepara de
todos modos y dice qué falta («lo que falta se ve»): no se puede validar hasta completarlo.
"""
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from django.utils import timezone

from despacho.bitacora import registrar, transaccion_empresa
from despacho.contexto import actual, candado
from despacho.permisos import puede

from . import clasificacion
from .catalogo import ErrorCatalogo, normalizar_codigo
from .cfdi import IMPUESTOS
from .contabilidad import clave_idempotente, fm, huella_propuesta, linea, propuesta
from .models import Cuenta, CuentaFuncion, DocumentoCartera, DocumentoFiscal, LotePreparacion, Propuesta, TerceroRol
from .plantillas import FUNCIONES

CENT = Decimal("0.01")
CERO = Decimal("0.00")
REGLA_VENTA = "provisión de venta v1"
REGLA_COMPRA = "provisión de compra v1"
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
    if funcion.startswith(("venta.impuesto.", "compra.impuesto.", "venta.retencion.", "compra.retencion.")):
        lado, clase, imp = partes[0], partes[1], partes[2] if len(partes) > 2 else ""
        nombre = IMPUESTOS.get(imp, f"impuesto {imp}")
        if clase == "impuesto":
            return f"{nombre} trasladado en {'ventas' if lado == 'venta' else 'compras'}"
        return f"{nombre} retenido {'por clientes' if lado == 'venta' else 'a proveedores'}"
    return {"venta.exento": "Ventas exentas de IVA", "venta.no_objeto": "Ventas no objeto de IVA",
            "iva.trasladado.no_cobrado": "IVA trasladado no cobrado", "iva.acreditable.pendiente": "IVA pendiente de pago",
            "isr.retenido": "ISR retenido por pagar", "iva.retenido": "IVA retenido por pagar",
            "venta.isr_retenido": "ISR que retienen los clientes", "venta.iva_retenido": "IVA que retienen los clientes"}.get(funcion, funcion)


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
    # Otros impuestos trasladados (IEPS…) y lo que el cliente retiene: cada uno a su cuenta de función, que define el contador.
    for imp, importe in _otros_traslados(doc):
        lineas.append(linea(_de_funcion(defs, f"venta.impuesto.{imp}", usadas, pendientes), haber=_dos(importe)))
    for imp, importe in _retenciones(doc):
        clave_f = {"001": "venta.isr_retenido", "002": "venta.iva_retenido"}.get(imp, f"venta.retencion.{imp}")
        lineas.append(linea(_de_funcion(defs, clave_f, usadas, pendientes), debe=_dos(importe)))

    cargos = sum((Decimal(l["debe"]) for l in lineas), CERO)
    abonos = sum((Decimal(l["haber"]) for l in lineas), CERO)
    if cargos != abonos and not falta:
        pendientes.append(f"El XML no cuadra: cargos {fm(cargos)} ≠ abonos {fm(abonos)} (total, subtotal − descuento, impuestos y retenciones).")

    altas = []
    if cuenta_cliente:
        altas.append(dict(tipo="CXC", folio=folio, tercero_id=tercero_id, cuenta=cuenta_cliente, total=_dos(doc.total),
                          moneda=doc.moneda, uuid_cfdi=str(doc.uuid)))
    regla = "N1 · " + REGLA_VENTA + "".join(f" · {f.funcion} v{f.version}" for f in usadas)
    return (propuesta("diario", doc.fecha_economica.isoformat(), concepto, evento, lineas, altas=altas, **base),
            " ".join(pendientes), regla)


def _de_funcion(defs, clave_f, usadas, pendientes):
    """Cuenta de una función contable, o «» y el aviso de que falta definirla (la define el contador, nunca el código)."""
    f = defs.get(clave_f)
    if f is None:
        pendientes.append(f"Por clasificar: no hay cuenta de función para «{nombre_funcion(clave_f)}» ({clave_f}). La define el contador.")
        return ""
    usadas.append(f)
    return f.cuenta_id


def _suma_por_impuesto(filas, excepto=()):
    out = {}
    for t in filas or []:
        imp = t.get("impuesto") or ""
        if imp in excepto or t.get("importe") in (None, ""):
            continue
        out[imp] = out.get(imp, Decimal("0")) + Decimal(t["importe"])
    return sorted((k, v) for k, v in out.items() if v)


def _otros_traslados(doc):
    """Impuestos trasladados distintos del IVA (IEPS…), por clave, como vienen en el comprobante."""
    return _suma_por_impuesto(doc.impuestos.get("traslados"), excepto=("002",))


def _retenciones(doc):
    """Retenciones del comprobante por impuesto: 001 ISR, 002 IVA y las demás."""
    return _suma_por_impuesto(doc.impuestos.get("retenciones"))


def _conceptos_por_cuenta(doc, clas):
    """Suma los conceptos por cuenta (se agrupan sólo los que comparten cuenta) y cuadra contra subtotal − descuento.

    Devuelve ([(cuenta o None, importe)], motivo si el XML no cuadra). El redondeo de centavos va al grupo mayor.
    """
    neto = doc.subtotal - doc.descuento
    grupos, orden = {}, []
    for l in clas:
        if l.cuenta not in grupos:
            grupos[l.cuenta] = Decimal("0")
            orden.append(l.cuenta)
        grupos[l.cuenta] += l.importe
    if not grupos:
        return [], "El comprobante no trae conceptos."
    redondeados = {k: v.quantize(CENT, ROUND_HALF_UP) for k, v in grupos.items()}
    diferencia = neto - sum(redondeados.values(), CERO)
    falta = ""
    if diferencia != 0:
        if abs(diferencia) > CENT * len(clas):
            falta = (f"Los conceptos suman {fm(sum(redondeados.values(), CERO))} y el subtotal menos descuento es {fm(neto)}: "
                     "el XML no cuadra.")
        else:
            mayor = max(redondeados, key=lambda k: (redondeados[k], str(k)))
            redondeados[mayor] += diferencia
    return [(k, redondeados[k]) for k in orden if redondeados[k] != 0], falta


def _provision_compra(doc):
    """Provisión de una compra o gasto (biblia §5.5). Devuelve (contenido, pendiente, regla, clasificación)."""
    empresa = actual().empresa
    pendientes, usadas = [], []
    tercero = doc.tercero
    nombre = tercero.nombre if tercero else (doc.emisor_nombre or doc.emisor_rfc)
    concepto = f"{doc.referencia} {nombre}" + (f" ({doc.metodo_pago})" if doc.metodo_pago else "")
    evento = dict(tipo="PROVISION", origen=str(doc.uuid), version=1, referencia=doc.referencia)
    base = dict(evidencia=f"CFDI {doc.uuid}", fuente_id=doc.fuente_id)

    if doc.moneda != empresa.moneda_registro:
        return (propuesta("diario", doc.fecha_economica.isoformat(), concepto, evento, [], **base),
                f"Comprobante en {doc.moneda}: la provisión en moneda extranjera llega con la fase F04FX.", "N6 · " + REGLA_COMPRA, [])

    # Proveedor: la subcuenta del tercero es la cuenta de control de su documento (RQ-19).
    cuenta_prov, tercero_id = None, None
    rol = TerceroRol.objects.filter(tercero=tercero, rol="proveedor", moneda=doc.moneda).first() if tercero else None
    if tercero is None or tercero.estado == "propuesto" or rol is None:
        pendientes.append(f"Confirma a {nombre} ({doc.emisor_rfc}) como proveedor para asignarle su subcuenta.")
    elif tercero.estado != "activo":
        pendientes.append(f"El expediente de {nombre} está inactivo: el contador decide si se reactiva.")
    else:
        cuenta_prov, tercero_id = rol.subcuenta_id, tercero.id

    folio = doc.referencia
    if cuenta_prov and DocumentoCartera.objects.filter(tipo="CXP", tercero_id=tercero_id, folio=folio).exclude(uuid_cfdi=doc.uuid).exists():
        folio = f"{doc.referencia} ({str(doc.uuid)[:8]})"            # el mismo folio en otro comprobante del proveedor

    clas = clasificacion.clasificar(doc)
    grupos, falta = _conceptos_por_cuenta(doc, clas)
    if falta:
        pendientes.append(falta)
    sin_cuenta = [l for l in clas if l.cuenta is None]
    if sin_cuenta:
        detalle = "; ".join(f"concepto {l.renglon + 1} (clave {l.clave or 'sin clave'}, {fm(l.importe)})" for l in sin_cuenta[:5])
        pendientes.append(f"Por clasificar: {detalle}{'…' if len(sin_cuenta) > 5 else ''}. Elige la cuenta con Editar (Alt+E).")

    defs = funciones()
    lineas = [linea(cuenta or "", debe=_dos(importe)) for cuenta, importe in grupos]
    if doc.iva_trasladado:
        lineas.append(linea(_de_funcion(defs, "iva.acreditable.pendiente", usadas, pendientes), debe=_dos(doc.iva_trasladado)))
    for imp, importe in _otros_traslados(doc):
        lineas.append(linea(_de_funcion(defs, f"compra.impuesto.{imp}", usadas, pendientes), debe=_dos(importe)))
    lineas.append(linea(cuenta_prov or "", haber=_dos(doc.total), documento=folio))
    for imp, importe in _retenciones(doc):
        clave_f = {"001": "isr.retenido", "002": "iva.retenido"}.get(imp, f"compra.retencion.{imp}")
        lineas.append(linea(_de_funcion(defs, clave_f, usadas, pendientes), haber=_dos(importe)))

    cargos = sum((Decimal(l["debe"]) for l in lineas), CERO)
    abonos = sum((Decimal(l["haber"]) for l in lineas), CERO)
    if cargos != abonos and not falta:
        pendientes.append(f"El XML no cuadra: cargos {fm(cargos)} ≠ abonos {fm(abonos)} (conceptos, impuestos, retenciones y total).")
    if doc.total <= 0:
        pendientes.append("El comprobante no deja saldo por pagar: lo revisa el contador.")

    altas = []
    if cuenta_prov and doc.total > 0:
        altas.append(dict(tipo="CXP", folio=folio, tercero_id=tercero_id, cuenta=cuenta_prov, total=_dos(doc.total),
                          moneda=doc.moneda, uuid_cfdi=str(doc.uuid)))
    regla = clasificacion.descriptor(clas) + " · " + REGLA_COMPRA + "".join(f" · {f.funcion} v{f.version}" for f in usadas)
    return (propuesta("diario", doc.fecha_economica.isoformat(), concepto, evento, lineas, altas=altas, **base),
            " ".join(pendientes), regla, clas)


def preparable(doc):
    """Se prepara la provisión de una venta (ingreso emitido) o de una compra o gasto (ingreso recibido).

    Las notas de crédito y los anticipos se proponen con la cartera (F03A); el REP no genera póliza.
    """
    return doc.tipo == "I" and doc.rol in ("emitido", "recibido")


def rol_de_tercero(doc):
    """Papel de la contraparte del documento en la cartera de la empresa."""
    return "cliente" if doc.rol == "emitido" else "proveedor"


def por_que_sin_propuesta(doc):
    if preparable(doc):
        return ""
    if doc.tipo == "P":
        return "Un REP no genera póliza: confirma el efecto fiscal de un cobro (F03A)."
    if doc.tipo == "N":
        return "Nómina: fuera del alcance de esta fase (M33)."
    if doc.tipo == "T":
        return "Traslado: no genera póliza."
    return "Las notas de crédito se proponen con la cartera (F03A)."


def propuesta_viva(doc):
    return Propuesta.objects.filter(documento=doc).exclude(estado="obsoleta").first()


def _orden_de_venta(regla, total):
    """Las ventas siguen una regla fija (cuentas de función): su marcador son las ventas ya validadas con esa misma regla."""
    n = Propuesta.objects.filter(estado="validada", evento_tipo="PROVISION", regla_version=regla).count()
    return clasificacion.orden_por_marcador(total, n, n)


def refrescar_orden_de_ventas(regla):
    """Al validar una venta sube el marcador de su regla: se actualiza el orden de las ventas vivas con esa misma regla."""
    vivas = list(Propuesta.objects.filter(estado__in=VIVAS, evento_tipo="PROVISION", regla_version=regla, documento__rol="emitido"))
    if not vivas:
        return 0
    n = Propuesta.objects.filter(estado="validada", evento_tipo="PROVISION", regla_version=regla).count()
    for p in vivas:
        _poner_orden(p, clasificacion.orden_por_marcador(p.total, n, n))
    return len(vivas)


def _poner_orden(prop, orden):
    nivel, k, n, conf, expo = orden
    if (prop.nivel, prop.evidencia_k, prop.evidencia_n, prop.confianza, prop.exposicion) != (nivel, k, n, conf, expo):
        Propuesta.objects.filter(pk=prop.pk, estado__in=VIVAS).update(nivel=nivel, evidencia_k=k, evidencia_n=n, confianza=conf, exposicion=expo)
        prop.nivel, prop.evidencia_k, prop.evidencia_n, prop.confianza, prop.exposicion = nivel, k, n, conf, expo


@transaccion_empresa
def preparar(doc):
    """Prepara o actualiza la propuesta del documento. Idempotente: sin cambios no hace nada.

    Devuelve la propuesta viva (o la validada), o None si el documento no genera propuesta en esta fase.
    Si cambió el origen o la regla, la propuesta anterior queda obsoleta y nace la versión siguiente (F03.5).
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
    if doc.rol == "emitido":
        contenido, pendiente, regla = _provision_venta(doc)
        clas = None
        orden = _orden_de_venta(regla, doc.total)
    else:
        contenido, pendiente, regla, clas = _provision_compra(doc)
        orden = clasificacion.orden_de(doc.total, clas)
    huella = huella_propuesta(contenido)
    if viva is not None and viva.hash == huella and viva.pendiente == pendiente and viva.regla_version == regla:
        _poner_orden(viva, orden)                    # lo que la persona valida no cambió; el orden de la cola sí puede
        return viva
    ultima = Propuesta.objects.filter(evento_tipo="PROVISION", evento_origen=str(doc.uuid)).order_by("-version").first()
    version = (ultima.version if ultima else 0) + 1
    if viva is not None:
        detener(viva, f"Se preparó la versión {version}: cambió el origen o la regla.")
    nueva = Propuesta.objects.create(documento=doc, evento_tipo="PROVISION", evento_origen=str(doc.uuid), version=version, clave_idem=clave,
                                     hash=huella, contenido=contenido, regla_version=regla, referencia=doc.referencia,
                                     fecha=doc.fecha_economica, total=doc.total, pendiente=pendiente, preparada_por=ctx.nombre_usuario,
                                     nivel=orden[0], evidencia_k=orden[1], evidencia_n=orden[2], confianza=orden[3], exposicion=orden[4])
    if clas is not None:
        clasificacion.guardar_lineas(nueva, clas)
    estado = clasificacion.estado_por_aclaracion(nueva)
    if estado != "preparada":                        # una aclaración pedida o respondida sobrevive a la nueva versión
        Propuesta.objects.filter(pk=nueva.pk).update(estado=estado)
        nueva.estado = estado
    registrar("PROPUESTA_LISTA", {"propuesta": nueva.id, "documento": doc.referencia, "uuid": str(doc.uuid), "version": version,
                                  "huella": huella, "regla": regla, "pendiente": pendiente, "nivel": nueva.nivel})
    return nueva


@transaccion_empresa
def preparar_lote(documentos=None):
    """M06 · Prepara en una sola operación los borradores de muchos documentos. Preparar no autoriza: no mueve saldos.

    Sin argumentos toma los documentos que deberían tener borrador y no lo tienen. Devuelve el `LotePreparacion`.
    """
    ctx = actual()
    if not puede(ctx.rol, "subir_original"):
        raise ErrorCatalogo("CLA-1", "Tu función consulta: las propuestas las prepara el auxiliar o el contador.")
    if documentos is None:
        documentos = clasificacion.documentos_sin_propuesta()
    conteo = dict(documentos=0, nuevas=0, sin_cambio=0, listas=0, por_clasificar=0, requieren_dato=0)
    for d in documentos:
        if not preparable(d):
            continue
        conteo["documentos"] += 1
        antes = propuesta_viva(d)
        p = preparar(d)
        if p is None:
            continue
        conteo["nuevas" if (antes is None or antes.id != p.id) else "sin_cambio"] += 1
        if p.estado == "validada":
            continue
        if not p.pendiente:
            conteo["listas"] += 1
        elif p.nivel == "N6":
            conteo["por_clasificar"] += 1
        else:
            conteo["requieren_dato"] += 1
    lote = LotePreparacion.objects.create(iniciado_por=ctx.nombre_usuario, **conteo)
    registrar("PROPUESTAS_PREPARADAS", {"lote": lote.id, **conteo})
    return lote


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
    """Al confirmar un tercero, darle un rol o validar una de sus facturas (cambia su historial N2), sus documentos
    sin póliza se vuelven a preparar."""
    validados = Propuesta.objects.filter(estado="validada", documento__tercero=tercero).values_list("documento_id", flat=True)
    docs = DocumentoFiscal.objects.filter(tercero=tercero).exclude(pk__in=validados).select_related("tercero")
    return actualizar_propuestas([d for d in docs if preparable(d)])
