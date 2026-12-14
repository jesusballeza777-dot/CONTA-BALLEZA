"""M06 · Preparación automática de propuestas (F01V mínimo, F03 completo · A04, A16, biblia §5.5).

Preparar no autoriza: una propuesta no mueve saldos. Sólo se publica cuando una persona la valida y
`contabilizar()` la acepta, una por una. Aquí se arma la provisión a partir del CFDI:

    Venta (emitido)                                    Compra o gasto (recibido)
    Clientes (subcuenta del tercero)     total         Gasto, inventario o activo (M20)   importe por concepto
        Ventas (función según la tasa)   subtotal      IVA pendiente de pago (119)        IVA del comprobante
        IVA trasladado no cobrado (209)  IVA               Proveedores (subcuenta)                total a pagar
                                                           ISR retenido · IVA retenido            retenciones del CFDI

La regla es la misma para PPD y PUE (DEC-38): el IVA pasa a «cobrado» o «pagado» al ligar el banco (F03A, F04).

F03A · Además de la provisión, el CFDI puede ser (M24, M25 · A46):

    Nota de crédito emitida (egreso, relación 01 o 03)      Anticipo de cliente (ingreso, clave 84111506)
    Devoluciones y descuentos (402)      base               Bancos                              total
    IVA trasladado no cobrado (209)      IVA                    Anticipos de clientes (206)     base
        Clientes (subcuenta)             total                  IVA trasladado cobrado (208)    IVA

    Egreso de aplicación de anticipo (forma de pago 30 o relación 07): Anticipos (206) + IVA no cobrado (209) / Clientes.
    Nunca contra 402 (V-29). La nota de un proveedor reduce su documento y el gasto original en proporción.
Los importes se toman del XML; las cuentas de impuestos y ventas, de la tabla `cuenta_funcion`; la cuenta de cada
concepto de compra, del motor de clasificación (`clasificacion.py`). Si falta un dato la propuesta se prepara de
todos modos y dice qué falta («lo que falta se ve»): no se puede validar hasta completarlo.
"""
from datetime import timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from django.utils import timezone

from despacho.bitacora import registrar, transaccion_empresa
from despacho.contexto import actual, candado
from despacho.permisos import puede

from . import clasificacion, parametros, terceros
from .catalogo import ErrorCatalogo, normalizar_codigo
from .cfdi import IMPUESTOS
from .contabilidad import clave_idempotente, fm, huella_propuesta, linea, propuesta
from .models import (Cuenta, CuentaFuncion, DocumentoCartera, DocumentoFiscal, LayoutVersion, LotePreparacion, MovimientoBancario, PolizaLinea,
                     Propuesta, TerceroRol)
from .plantillas import FUNCIONES

CENT = Decimal("0.01")
CERO = Decimal("0.00")
REGLA_VENTA = "provisión de venta v1"
REGLA_COMPRA = "provisión de compra v1"
REGLA_NOTA = "nota de crédito v1"
REGLA_ANTICIPO = "anticipo de cliente v1"
REGLA_APLICACION = "aplicación de anticipo v1"
# Tipo de evento económico que prepara cada CFDI. Un UUID produce a lo más un evento.
EVENTOS = {"PROVISION": "provisión", "NOTA_CREDITO": "nota de crédito", "ANTICIPO": "anticipo de cliente",
           "APLICACION_ANTICIPO": "aplicación de anticipo"}
CLAVE_ANTICIPO = "84111506"        # ClaveProdServ del CFDI de anticipo (Anexo 20, guía de llenado: «Anticipo del bien o servicio»)
FORMA_APLICACION = "30"            # FormaPago «Aplicación de anticipos»
REL_NOTA = ("01", "03")            # TipoRelacion: nota de crédito, devolución de mercancía
REL_ANTICIPO = "07"                # TipoRelacion: CFDI por aplicación de anticipo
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
            "venta.isr_retenido": "ISR que retienen los clientes", "venta.iva_retenido": "IVA que retienen los clientes",
            "venta.devolucion": "Devoluciones y descuentos sobre ventas", "iva.trasladado.cobrado": "IVA trasladado cobrado",
            "iva.acreditable.pagado": "IVA acreditable pagado", "anticipo.banco": "Banco donde se reciben los anticipos",
            # F12 · M33: cuentas de la póliza de nómina externa (las define el contador; la plantilla no las trae)
            "nomina.sueldos": "Sueldos y salarios (gasto)", "nomina.cuotas_patronales": "Cuotas patronales (gasto)",
            "nomina.isr_retenido": "ISR retenido por salarios", "nomina.cuotas_por_pagar": "Cuotas de seguridad social por pagar",
            "nomina.otras_deducciones": "Otras deducciones de nómina por pagar",
            "nomina.por_pagar": "Sueldos por pagar (se liquida con la dispersión)"}.get(funcion, funcion)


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
    if funcion == "nomina.por_pagar" and antes:
        # N4 (auditoría 4) · El pasivo de cada nómina se sigue por documento en ESTA cuenta: cambiarla con nóminas por dispersar
        # las dejaría como liquidadas en la pantalla y fuera del control de «una dispersión, una vez».
        from django.db.models import Sum
        vivas = [x["documento"] for x in (PolizaLinea.objects.filter(cuenta_id=antes, documento__startswith="NOM-").values("documento")
                                          .annotate(d=Sum("debe"), h=Sum("haber")).order_by("documento")) if x["d"] != x["h"]]
        if vivas:
            raise ErrorCatalogo("CAT-2", f"La cuenta de «nomina.por_pagar» no se cambia mientras haya nóminas provisionadas por dispersar "
                                         f"({', '.join(vivas[:5])}): su pasivo vive en {antes}. Primero se dispersan o se revierte su provisión.")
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
                          moneda=doc.moneda, uuid_cfdi=str(doc.uuid), **_ejes(doc, pendientes)))
    regla = "N1 · " + REGLA_VENTA + "".join(f" · {f.funcion} v{f.version}" for f in usadas)
    contenido = propuesta("diario", doc.fecha_economica.isoformat(), concepto, evento, lineas, altas=altas, **base)
    return (*_en_pesos(contenido, doc, pendientes, empresa), regla)


def _en_pesos(contenido, doc, pendientes, empresa):
    """F04FX · Un CFDI en moneda extranjera se reconoce al tipo contable de su fecha: cada línea conserva sus unidades.
    Sin tipo registrado la propuesta espera («Pendiente: falta tipo de cambio», C08). Devuelve (contenido, pendiente)."""
    if doc.moneda == empresa.moneda_registro:
        return contenido, " ".join(pendientes)
    from . import dolares
    try:
        contenido, falta = dolares.convertir(contenido, doc.moneda, doc.fecha_economica)
    except dolares.ErrorDolares as e:
        falta = e.mensaje
    return contenido, " ".join(([falta] if falta else []) + pendientes)


def _ejes(doc, pendientes):
    """Ejes comercial y fiscal con que nace el documento (A45): IVA por trasladar o acreditar, método y vencimiento.

    El plazo sale de la tabla de parámetros a la fecha del documento (regla 9). PUE vence el mismo día.
    """
    ejes = dict(iva=_dos(doc.iva_trasladado or 0))
    metodo = (doc.metodo_pago or "").upper()
    if metodo in ("PUE", "PPD"):
        ejes["metodo"] = metodo
    fecha = doc.fecha_economica
    if metodo == "PPD":
        dias = parametros.entero("cartera.dias_credito", fecha)
        if dias is None:
            pendientes.append("Falta el parámetro «días de crédito» vigente a la fecha del documento: lo define el contador.")
        else:
            ejes["vence"] = (fecha + timedelta(days=dias)).isoformat()
    else:
        ejes["vence"] = fecha.isoformat()
    return ejes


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
                          moneda=doc.moneda, uuid_cfdi=str(doc.uuid), **_ejes(doc, pendientes)))
    regla = clasificacion.descriptor(clas) + " · " + REGLA_COMPRA + "".join(f" · {f.funcion} v{f.version}" for f in usadas)
    contenido = propuesta("diario", doc.fecha_economica.isoformat(), concepto, evento, lineas, altas=altas, **base)
    return (*_en_pesos(contenido, doc, pendientes, empresa), regla, clas)


def _relacionados(doc, claves):
    """UUID que el comprobante declara con esas claves de relación, sin repetir y en su orden."""
    rel = doc.relacionados if isinstance(doc.relacionados, dict) else {}
    vistos = []
    for r in rel.get("cfdi", []):
        if r.get("tipo_relacion") in claves and r.get("uuid") and r["uuid"] not in vistos:
            vistos.append(r["uuid"])
    return vistos


def es_anticipo(doc):
    """CFDI de anticipo: un ingreso cuyos conceptos llevan la clave de anticipo. Es dato del XML, no interpretación."""
    conceptos = doc.conceptos or []
    return doc.tipo == "I" and bool(conceptos) and all(str(c.get("clave") or "") == CLAVE_ANTICIPO for c in conceptos)


def es_aplicacion_de_anticipo(doc):
    """M24: «Egreso con forma de pago 30 → es aplicación de anticipo (M25), no descuento». También la relación 07."""
    return doc.tipo == "E" and (doc.forma_pago == FORMA_APLICACION or bool(_relacionados(doc, (REL_ANTICIPO,))))


def evento_de(doc):
    """Tipo de evento económico que prepara el documento, o None si en esta fase no genera propuesta."""
    if doc.rol not in ("emitido", "recibido"):
        return None
    if doc.tipo == "I":
        if es_anticipo(doc):
            return "ANTICIPO" if doc.rol == "emitido" else None
        # F12 · M17: «CFDI de una partida de apertura vuelve a entrar → no se provisiona de nuevo: ya existe el documento».
        from .migracion import partida_de_apertura
        if partida_de_apertura(doc) is not None:
            return None
        return "PROVISION"
    if doc.tipo == "E":
        if es_aplicacion_de_anticipo(doc):
            return "APLICACION_ANTICIPO" if doc.rol == "emitido" else None
        return "NOTA_CREDITO"
    return None


def preparable(doc):
    """Se prepara la provisión de una venta o compra, la nota de crédito, el anticipo de un cliente y su aplicación.

    El REP no genera póliza; los anticipos a proveedores nacen del pago identificado en el banco (F04).
    """
    return evento_de(doc) is not None


# ══════════════════════════════════════════════════════════════════ F03A.2 · aplicaciones sin banco (M24, M25)
def _encabezado(doc, tipo_evento, etiqueta):
    """Lo común de una propuesta de cartera: tercero, concepto, evento y evidencia."""
    emitido = doc.rol == "emitido"
    tercero = doc.tercero
    nombre = tercero.nombre if tercero else (doc.contraparte_nombre or doc.contraparte_rfc)
    evento = dict(tipo=tipo_evento, origen=str(doc.uuid), version=1, referencia=doc.referencia)
    base = dict(evidencia=f"CFDI {doc.uuid}", fuente_id=doc.fuente_id)
    return emitido, tercero, nombre, f"{doc.referencia} {etiqueta} {nombre}", evento, base


def _vacia(doc, tipo, concepto, evento, base, motivo, regla):
    return propuesta(tipo, doc.fecha_economica.isoformat(), concepto, evento, [], **base), motivo, "N1 · " + regla


def _sin_otros_impuestos(doc, pendientes):
    if _otros_traslados(doc) or _retenciones(doc):
        pendientes.append("El comprobante trae otros impuestos o retenciones: su reparto lo revisa el contador.")


def _documento_relacionado(doc, claves, tipo_cartera, pendientes, que):
    """El documento de cartera que el CFDI dice afectar (por UUID relacionado). Devuelve (documento | None, fiscal | None)."""
    uuids = _relacionados(doc, claves)
    if not uuids:
        pendientes.append(f"{doc.referencia} no dice a qué factura corresponde (el XML no trae CFDI relacionado): aclara con el contador.")
        return None, None
    if len(uuids) > 1:
        pendientes.append(f"{doc.referencia} relaciona {len(uuids)} facturas: el reparto entre ellas lo decide el contador.")
        return None, None
    fiscal = DocumentoFiscal.objects.filter(uuid=uuids[0], rol=doc.rol).first()
    cartera = DocumentoCartera.objects.filter(tipo=tipo_cartera, uuid_cfdi=uuids[0]).first()
    if cartera is None:
        if fiscal is None:
            pendientes.append(f"La factura relacionada ({uuids[0]}) todavía no llega: {que} se propone cuando esté registrada y validada.")
        else:
            pendientes.append(f"{fiscal.referencia} todavía no tiene póliza: valida primero su provisión; {que} reduce ese documento.")
        return None, fiscal
    if doc.tercero_id is None or cartera.tercero_id != doc.tercero_id:
        pendientes.append(f"{cartera.folio} pertenece a otro tercero: {que} no se aplica entre terceros distintos.")
        return None, fiscal
    return cartera, fiscal


def _cabe(doc, cartera, importe, iva, pendientes, que):
    """M24 · «NC > saldo → aclaración». También el IVA: no se disminuye más de lo que falta trasladar (RQ-41)."""
    if importe > cartera.insoluto:
        pendientes.append(f"{doc.referencia} por {fm(importe)} excede el saldo de {cartera.folio} ({fm(cartera.insoluto)}): "
                          "aclaración — saldo a favor o devolución con soporte (M24).")
        return False
    if iva > cartera.iva_pendiente or (importe == cartera.insoluto and iva != cartera.iva_pendiente):
        pendientes.append(f"El IVA de {doc.referencia} ({fm(iva)}) no corresponde al IVA pendiente de {cartera.folio} "
                          f"({fm(cartera.iva_pendiente)}): {que} lo revisa el contador (RQ-41).")
        return False
    return True


def _nota_de_credito(doc):
    """M24 · La nota reduce el documento correcto, una sola vez (art. 7 LIVA: el IVA se disminuye con la restitución)."""
    emitido, tercero, nombre, concepto, evento, base = _encabezado(doc, "NOTA_CREDITO", "nota de crédito")
    if doc.moneda != actual().empresa.moneda_registro:
        return _vacia(doc, "diario", concepto, evento, base, f"Comprobante en {doc.moneda}: notas de crédito y anticipos en moneda extranjera los registra el contador.", REGLA_NOTA)
    pendientes, usadas = [], []
    cartera, _ = _documento_relacionado(doc, REL_NOTA, "CXC" if emitido else "CXP", pendientes, "la nota")
    _sin_otros_impuestos(doc, pendientes)
    total, iva = doc.total, doc.iva_trasladado or CERO
    neto = doc.subtotal - doc.descuento
    if neto + iva != total and not pendientes:
        pendientes.append(f"El XML no cuadra: base {fm(neto)} + IVA {fm(iva)} ≠ total {fm(total)}.")
    if cartera is None or not _cabe(doc, cartera, total, iva, pendientes, "la nota"):
        return _vacia(doc, "diario", concepto, evento, base, " ".join(pendientes), REGLA_NOTA)
    concepto = f"{doc.referencia} nota de crédito sobre {cartera.folio} {nombre}"
    defs = funciones()
    if emitido:
        lineas = [linea(_de_funcion(defs, "venta.devolucion", usadas, pendientes), debe=_dos(neto))]
        if iva:
            lineas.append(linea(_de_funcion(defs, "iva.trasladado.no_cobrado", usadas, pendientes), debe=_dos(iva)))
        lineas.append(linea(cartera.cuenta_id, haber=_dos(total), documento=cartera.folio))
    else:
        lineas = [linea(cartera.cuenta_id, debe=_dos(total), documento=cartera.folio)]
        for cuenta, importe, suc in _gasto_original(cartera, neto, defs, pendientes):
            lineas.append(linea(cuenta, haber=_dos(importe), **({"sucursal": suc} if suc else {})))
        if iva:
            lineas.append(linea(_de_funcion(defs, "iva.acreditable.pendiente", usadas, pendientes), haber=_dos(iva)))
    apl = [dict(documento_id=cartera.id, importe=_dos(total), tercero_id=cartera.tercero_id, clase="nota", iva=_dos(iva), uuid_cfdi=str(doc.uuid))]
    regla = "N1 · " + REGLA_NOTA + "".join(f" · {f.funcion} v{f.version}" for f in usadas)
    return (propuesta("diario", doc.fecha_economica.isoformat(), concepto, evento, lineas, aplicaciones=apl, **base), " ".join(pendientes), regla)


def _gasto_original(cartera, neto, defs, pendientes):
    """M24 · «Se calcula base e IVA por línea en proporción»: la nota de un proveedor disminuye las mismas cuentas que
    cargó la provisión original, en su proporción. El centavo de redondeo va a la línea de mayor importe."""
    from . import sucursales
    iva = defs.get("iva.acreditable.pendiente")
    originales = [l for l in PolizaLinea.objects.filter(poliza_id=cartera.poliza_id, debe__gt=0).select_related("poliza", "cuenta").order_by("id")
                  if iva is None or l.cuenta_id != iva.cuenta_id]
    # F05.4 · la nota disminuye el gasto en las mismas sucursales en que quedó (como nació la línea o como se asignó después):
    # una regla de reparto posterior no manda sobre un gasto que ya tiene sucursal.
    reparto = sucursales.distribucion(originales) if originales and sucursales.activa(originales[0].poliza.fecha_economica) else {}
    cargos = {}
    for l in originales:
        for suc, importe in (reparto.get(l.id) or {None: l.debe}).items():
            cargos[(l.cuenta_id, suc)] = cargos.get((l.cuenta_id, suc), CERO) + abs(importe)
    suma = sum(cargos.values(), CERO)
    if not cargos or suma <= 0 or neto > suma:
        pendientes.append(f"La nota por {fm(neto)} no se puede repartir sobre el gasto original de {cartera.folio} ({fm(suma)}): lo revisa el contador.")
        return [("", neto, None)]
    partes = {c: (neto * v / suma).quantize(CENT, ROUND_HALF_UP) for c, v in cargos.items()}
    mayor = max(partes, key=lambda c: (partes[c], c[0], c[1] or ""))
    partes[mayor] += neto - sum(partes.values(), CERO)
    return [(c, v, suc) for (c, suc), v in partes.items() if v != 0]


def _anticipo_de_cliente(doc):
    """M25 paso 1 · Cobro del anticipo: Bancos / Anticipos de clientes (206) + IVA trasladado cobrado (208).

    El anticipo nace como documento del cliente (ANT_C) en su subcuenta de anticipos: su saldo es lo que falta aplicar.
    """
    _, tercero, nombre, concepto, evento, base = _encabezado(doc, "ANTICIPO", "anticipo de")
    if doc.moneda != actual().empresa.moneda_registro:
        return _vacia(doc, "ingreso", concepto, evento, base, f"Comprobante en {doc.moneda}: notas de crédito y anticipos en moneda extranjera los registra el contador.", REGLA_ANTICIPO)
    pendientes, usadas = [], []
    cuenta_anticipo, tercero_id = None, None
    cliente = TerceroRol.objects.filter(tercero=tercero, rol="cliente", moneda=doc.moneda).first() if tercero else None
    if tercero is None or tercero.estado == "propuesto" or cliente is None:
        pendientes.append(f"Confirma a {nombre} ({doc.receptor_rfc}) como cliente para asignarle su subcuenta.")
    elif tercero.estado != "activo":
        pendientes.append(f"El expediente de {nombre} está inactivo: el contador decide si se reactiva.")
    else:
        rol = TerceroRol.objects.filter(tercero=tercero, rol="anticipo_cliente", moneda=doc.moneda).first()
        if rol is None and puede(actual().rol, "editar_terceros"):
            try:
                rol = terceros.agregar_rol(tercero, "anticipo_cliente", doc.moneda)      # su subcuenta bajo Anticipos de clientes
            except terceros.ErrorTercero as e:
                pendientes.append(e.mensaje)
        if rol is None:
            if not pendientes:
                pendientes.append(f"Falta la subcuenta de anticipos de {nombre}: se abre cuando el auxiliar prepara la propuesta.")
        else:
            cuenta_anticipo, tercero_id = rol.subcuenta_id, tercero.id
    _sin_otros_impuestos(doc, pendientes)
    total, iva = doc.total, doc.iva_trasladado or CERO
    neto = total - iva
    if doc.subtotal - doc.descuento != neto and not pendientes:
        pendientes.append(f"El XML no cuadra: base {fm(doc.subtotal - doc.descuento)} + IVA {fm(iva)} ≠ total {fm(total)}.")
    folio = doc.referencia
    if cuenta_anticipo and DocumentoCartera.objects.filter(tipo="ANT_C", tercero_id=tercero_id, folio=folio).exclude(uuid_cfdi=doc.uuid).exists():
        folio = f"{doc.referencia} ({str(doc.uuid)[:8]})"
    defs = funciones()
    # F04 · Si el layout de un movimiento bancario identifica este anticipo, el cargo va a ESA cuenta, con su renglón del estado.
    lay = LayoutVersion.objects.filter(estado="confirmado", naturaleza="anticipo", clave=str(doc.uuid)).order_by("-id").first()
    mov = MovimientoBancario.objects.filter(mov_id=lay.mov_id).select_related("cuenta_bancaria").first() if lay is not None else None
    if mov is not None:
        banco = linea(mov.cuenta_bancaria.cuenta_id, debe=_dos(total), documento=mov.mov_id)
    else:
        banco = linea(_de_funcion(defs, "anticipo.banco", usadas, pendientes), debe=_dos(total))
    lineas = [banco, linea(cuenta_anticipo or "", haber=_dos(neto), documento=folio)]
    if iva:
        lineas.append(linea(_de_funcion(defs, "iva.trasladado.cobrado", usadas, pendientes), haber=_dos(iva)))
    altas = []
    if cuenta_anticipo and neto > 0:
        altas.append(dict(tipo="ANT_C", folio=folio, tercero_id=tercero_id, cuenta=cuenta_anticipo, total=_dos(neto), moneda=doc.moneda,
                          uuid_cfdi=str(doc.uuid), iva="0.00"))
    regla = "N1 · " + REGLA_ANTICIPO + "".join(f" · {f.funcion} v{f.version}" for f in usadas) + (f" · layout v{lay.version} de {mov.mov_id}" if mov else "")
    return (propuesta("ingreso", doc.fecha_economica.isoformat(), concepto, evento, lineas, altas=altas, **base), " ".join(pendientes), regla)


def _aplicacion_de_anticipo(doc):
    """M25 paso 3 · Egreso de aplicación: Anticipos (206) + IVA no cobrado (209) / Clientes. Nunca contra 402 (V-29).

    El egreso se relaciona (07) con la factura por el total; ésta, con el CFDI del anticipo. RQ-28: IVA del anticipo
    + IVA del total − IVA del egreso = IVA de la operación.
    """
    _, tercero, nombre, concepto, evento, base = _encabezado(doc, "APLICACION_ANTICIPO", "aplicación de anticipo de")
    if doc.moneda != actual().empresa.moneda_registro:
        return _vacia(doc, "diario", concepto, evento, base, f"Comprobante en {doc.moneda}: notas de crédito y anticipos en moneda extranjera los registra el contador.", REGLA_APLICACION)
    pendientes, usadas = [], []
    factura, fiscal = _documento_relacionado(doc, (REL_ANTICIPO,), "CXC", pendientes, "la aplicación del anticipo")
    _sin_otros_impuestos(doc, pendientes)
    total, iva = doc.total, doc.iva_trasladado or CERO
    neto = total - iva
    anticipo = None
    if factura is not None:
        origenes = _relacionados(fiscal, (REL_ANTICIPO,)) if fiscal is not None else []
        anticipos = list(DocumentoCartera.objects.filter(tipo="ANT_C", tercero_id=factura.tercero_id, uuid_cfdi__in=origenes)) if origenes else []
        if not origenes:
            pendientes.append(f"{factura.folio} no declara el anticipo que se le aplica (relación 07): aclara con el contador qué anticipo es.")
        elif not anticipos:
            pendientes.append(f"El anticipo relacionado con {factura.folio} todavía no tiene póliza: valida primero su cobro.")
        elif len(anticipos) > 1:
            pendientes.append(f"{factura.folio} relaciona {len(anticipos)} anticipos: el reparto lo decide el contador.")
        else:
            anticipo = anticipos[0]
            if neto > anticipo.insoluto:
                pendientes.append(f"{doc.referencia} aplica {fm(neto)} y al anticipo {anticipo.folio} le quedan {fm(anticipo.insoluto)}: aclaración.")
                anticipo = None
    if factura is None or anticipo is None or not _cabe(doc, factura, total, iva, pendientes, "la aplicación"):
        return _vacia(doc, "diario", concepto, evento, base, " ".join(pendientes), REGLA_APLICACION)
    concepto = f"{doc.referencia} aplicación del anticipo {anticipo.folio} a {factura.folio} {nombre}"
    defs = funciones()
    lineas = [linea(anticipo.cuenta_id, debe=_dos(neto), documento=anticipo.folio)]
    if iva:
        lineas.append(linea(_de_funcion(defs, "iva.trasladado.no_cobrado", usadas, pendientes), debe=_dos(iva)))
    lineas.append(linea(factura.cuenta_id, haber=_dos(total), documento=factura.folio))
    apl = [dict(documento_id=anticipo.id, importe=_dos(neto), tercero_id=anticipo.tercero_id, clase="anticipo", iva="0.00", uuid_cfdi=str(doc.uuid)),
           dict(documento_id=factura.id, importe=_dos(total), tercero_id=factura.tercero_id, clase="anticipo", iva=_dos(iva), uuid_cfdi=str(doc.uuid))]
    regla = "N1 · " + REGLA_APLICACION + "".join(f" · {f.funcion} v{f.version}" for f in usadas)
    return (propuesta("diario", doc.fecha_economica.isoformat(), concepto, evento, lineas, aplicaciones=apl, **base), " ".join(pendientes), regla)


def rol_de_tercero(doc):
    """Papel de la contraparte del documento en la cartera de la empresa."""
    return "cliente" if doc.rol == "emitido" else "proveedor"


def por_que_sin_propuesta(doc):
    if preparable(doc):
        return ""
    if doc.tipo == "I":
        from .migracion import partida_de_apertura
        migrada = partida_de_apertura(doc)
        if migrada is not None:
            return (f"Partida de apertura: {migrada.folio} ya existe en la cartera desde {migrada.poliza.folio} "
                    f"(saldo {migrada.insoluto:,.2f}). No se provisiona de nuevo (M17).")
    if doc.tipo == "P":
        return "Un REP no genera póliza: confirma el efecto fiscal de un cobro (F03A)."
    if doc.tipo == "N":
        return "Nómina: fuera del alcance de esta fase (M33)."
    if doc.tipo == "T":
        return "Traslado: no genera póliza."
    if doc.rol == "recibido" and (es_anticipo(doc) or es_aplicacion_de_anticipo(doc)):
        return "Anticipo a proveedor: se registra al identificar su pago en el banco (F04)."
    return "Este tipo de comprobante no genera póliza."


def propuesta_viva(doc):
    return Propuesta.objects.filter(documento=doc).exclude(estado="obsoleta").first()


def _orden_de_venta(regla, total):
    """Las ventas siguen una regla fija (cuentas de función): su marcador son las ventas ya validadas con esa misma regla."""
    n = clasificacion.validadas_en_pie().filter(regla_version=regla).count()
    return clasificacion.orden_por_marcador(total, n, n)


def refrescar_orden_de_ventas(regla):
    """Al validar una venta sube el marcador de su regla: se actualiza el orden de las ventas vivas con esa misma regla."""
    vivas = list(Propuesta.objects.filter(estado__in=VIVAS, regla_version=regla, documento__rol="emitido"))
    if not vivas:
        return 0
    n = clasificacion.validadas_en_pie().filter(regla_version=regla).count()
    for p in vivas:
        _poner_orden(p, clasificacion.orden_por_marcador(p.total, n, n))
    return len(vivas)


def _poner_orden(prop, orden):
    nivel, k, n, conf, expo = orden
    if (prop.nivel, prop.evidencia_k, prop.evidencia_n, prop.confianza, prop.exposicion) != (nivel, k, n, conf, expo):
        Propuesta.objects.filter(pk=prop.pk, estado__in=VIVAS).update(nivel=nivel, evidencia_k=k, evidencia_n=n, confianza=conf, exposicion=expo)
        prop.nivel, prop.evidencia_k, prop.evidencia_n, prop.confianza, prop.exposicion = nivel, k, n, conf, expo


def contenido_de(doc, tipo_evento=None):
    """Lo que la propuesta del documento diría hoy, sin escribir nada: (contenido, pendiente, regla, clasificación, fecha).
    La usa `preparar()` y la propuesta combinada PUE (F15.1 · DEC-38), que parte de esta misma provisión."""
    tipo_evento = tipo_evento or evento_de(doc)
    if tipo_evento != "PROVISION":
        contenido, pendiente, regla = {"NOTA_CREDITO": _nota_de_credito, "ANTICIPO": _anticipo_de_cliente,
                                       "APLICACION_ANTICIPO": _aplicacion_de_anticipo}[tipo_evento](doc)
        clas = None
    elif doc.rol == "emitido":
        contenido, pendiente, regla = _provision_venta(doc)
        clas = None
    else:
        contenido, pendiente, regla, clas = _provision_compra(doc)
    # F05.4 · La línea de resultados hereda la sucursal del documento o se reparte con la regla aprobada (M35).
    from . import sucursales
    contenido, etiqueta = sucursales.dimensionar(contenido, doc)
    regla += etiqueta
    # F07 · §10.7 opción B: el contador decidió registrar este comprobante en el periodo abierto (el suyo ya cerró). La
    # propuesta lleva la fecha decidida y el rótulo «afectó periodo anterior»; la valida el contador.
    from .models import DocumentoTardio
    tardio = DocumentoTardio.objects.filter(documento=doc).first()
    fecha_propuesta = doc.fecha_economica
    if tardio is not None and contenido.get("lineas"):
        fecha_propuesta = tardio.fecha
        contenido = dict(contenido, fecha=tardio.fecha.isoformat(),
                         afecta_periodo=dict(periodo=tardio.periodo, motivo=tardio.motivo, reapertura_id=tardio.reapertura_id))
        regla += " · registrado en periodo posterior"
    return contenido, pendiente, regla, clas, fecha_propuesta


@transaccion_empresa
def preparar(doc):
    """Prepara o actualiza la propuesta del documento. Idempotente: sin cambios no hace nada.

    Devuelve la propuesta viva (o la validada), o None si el documento no genera propuesta en esta fase.
    Si cambió el origen o la regla, la propuesta anterior queda obsoleta y nace la versión siguiente (F03.5).
    """
    ctx = actual()
    tipo_evento = evento_de(doc)
    if tipo_evento is None:
        if doc.tipo == "I":
            # F12 · M17: el comprobante resultó ser una partida de apertura; si tenía un borrador vivo, se detiene.
            for v in Propuesta.objects.filter(evento_tipo="PROVISION", evento_origen=str(doc.uuid), estado__in=VIVAS):
                detener(v, f"Partida de apertura: {doc.referencia} ya existe en la cartera. No se provisiona de nuevo (M17).")
        return None
    clave = clave_idempotente(ctx.rfc, tipo_evento, doc.uuid, 1)
    # El mismo candado que usa contabilizar(): preparar y validar el mismo evento nunca se cruzan.
    candado(f"idem|{clave}")
    viva = Propuesta.objects.select_for_update().filter(evento_tipo=tipo_evento, evento_origen=str(doc.uuid)).exclude(estado="obsoleta").first()
    if viva is not None and viva.estado == "validada":
        return viva
    # F15.1 · DEC-38: el CFDI PUE pagado el mismo día vive en la propuesta combinada de su movimiento (alta + liquidación).
    from . import pue_combinada
    combinada = pue_combinada.validada_de(doc) if tipo_evento == "PROVISION" else None
    if combinada is not None:
        return combinada
    if getattr(doc, "estado_sat", "vigente") == "cancelado":
        if viva is not None:
            detener(viva, f"CFDI cancelado en el SAT ({doc.referencia}).")
        pue_combinada.al_cancelarse(doc)
        return None
    if tipo_evento == "PROVISION" and doc.rol == "recibido":
        # F15.3 · MA-07 · el CFDI que ampara comisiones del banco o un vale de caja ya está en libros por esa vía.
        from . import ligas_cfdi
        if ligas_cfdi.al_llegar(doc):
            if viva is not None:
                detener(viva, f"{doc.referencia} ampara gastos ya registrados (comisiones del banco o vale de caja): no se provisiona (F15.3).")
            return None
        aviso_banco = ligas_cfdi.pendiente_banco(doc)          # C2 · sin ligar, el CFDI del banco no se valida a ciegas
    else:
        aviso_banco = ""
    enlace = pue_combinada.layout_de(doc) if tipo_evento == "PROVISION" else None
    if enlace is not None:
        if viva is not None:
            detener(viva, f"{doc.referencia} se paga el mismo día ({enlace[0].clave}): va en la propuesta combinada (DEC-38).")
        from . import bancos
        return bancos.preparar_movimiento(*enlace)
    contenido, pendiente, regla, clas, fecha_propuesta = contenido_de(doc, tipo_evento)
    if aviso_banco:
        pendiente = f"{pendiente} · {aviso_banco}" if pendiente else aviso_banco
    orden = _orden_de_venta(regla, doc.total) if clas is None else clasificacion.orden_de(doc.total, clas)
    huella = huella_propuesta(contenido)
    if viva is not None and viva.hash == huella and viva.pendiente == pendiente and viva.regla_version == regla:
        _poner_orden(viva, orden)                    # lo que la persona valida no cambió; el orden de la cola sí puede
        return viva
    ultima = Propuesta.objects.filter(evento_tipo=tipo_evento, evento_origen=str(doc.uuid)).order_by("-version").first()
    version = (ultima.version if ultima else 0) + 1
    if viva is not None:
        detener(viva, f"Se preparó la versión {version}: cambió el origen o la regla.")
    nueva = Propuesta.objects.create(documento=doc, evento_tipo=tipo_evento, evento_origen=str(doc.uuid), version=version, clave_idem=clave,
                                     hash=huella, contenido=contenido, regla_version=regla, referencia=doc.referencia,
                                     fecha=fecha_propuesta, total=doc.total, pendiente=pendiente, preparada_por=ctx.nombre_usuario,
                                     nivel=orden[0], evidencia_k=orden[1], evidencia_n=orden[2], confianza=orden[3], exposicion=orden[4])
    if clas is not None:
        clasificacion.guardar_lineas(nueva, clas)
    estado = clasificacion.estado_por_aclaracion(nueva)
    if estado != "preparada":                        # una aclaración pedida o respondida sobrevive a la nueva versión
        Propuesta.objects.filter(pk=nueva.pk).update(estado=estado)
        nueva.estado = estado
    registrar("PROPUESTA_LISTA", {"propuesta": nueva.id, "documento": doc.referencia, "uuid": str(doc.uuid), "version": version,
                                  "huella": huella, "regla": regla, "pendiente": pendiente, "nivel": nueva.nivel})
    from . import senales
    senales.al_nacer(nueva)                          # F14.6 · AG-05 y AG-09 sobre esta sola propuesta (con IA)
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


def actualizar_relacionados(doc):
    """Al validar un documento, las notas, anticipos y aplicaciones del mismo tercero que lo esperaban se preparan de nuevo
    (ya existe el documento de cartera que reducen)."""
    if doc is None or doc.tercero_id is None:
        return []
    validados = Propuesta.objects.filter(estado="validada", documento__tercero_id=doc.tercero_id).values_list("documento_id", flat=True)
    docs = (DocumentoFiscal.objects.filter(tercero_id=doc.tercero_id, rol=doc.rol, tipo="E", estado_sat="vigente")
            .exclude(pk__in=validados).select_related("tercero"))
    return actualizar_propuestas([d for d in docs if preparable(d)])


def actualizar_del_tercero(tercero):
    """Al confirmar un tercero, darle un rol o validar una de sus facturas (cambia su historial N2), sus documentos
    sin póliza se vuelven a preparar."""
    validados = Propuesta.objects.filter(estado="validada", documento__tercero=tercero).values_list("documento_id", flat=True)
    docs = DocumentoFiscal.objects.filter(tercero=tercero).exclude(pk__in=validados).select_related("tercero")
    out = actualizar_propuestas([d for d in docs if preparable(d)])
    from . import senales
    senales.al_cambiar_historial(tercero)            # F14.6 · con su historial nuevo, AG-05 vuelve a mirar lo que sigue vivo (con IA)
    return out
