"""F15.1 · MA-03 · Propuesta combinada PUE (DEC-38: «En PUE el IVA va a 209 o 119 al provisionar y se traslada al ligar el
banco; si es el mismo día, propuesta combinada» · VALIDA CONTADOR).

Si el renglón confirmado del layout liga un movimiento del banco con un CFDI PUE de ese mismo día, por su total y antes de
que su provisión se valide, el movimiento nace con UNA propuesta que da de alta el documento y lo liquida: la línea del
banco, las de la provisión con el IVA directo a «cobrado» o «pagado» (208/118) y la que deja en cero el documento, con su
aplicación. Es una sola decisión humana y la publica `contabilizar()`, que vuelve a comprobar todo (C10, C11, C12). Si no
ligan el mismo día —otro día, PPD, un pago parcial, varios documentos, moneda extranjera, partida en tránsito— todo queda
como antes: provisión con 209/119 y liquidación al ligar el banco.

Quién valida la combinada lo dice el parámetro `pue_combinada.valida` (contador | auxiliar); mientras el contador no lo
cambie, la valida el contador (DEC-38). Este módulo sólo prepara: no escribe en el diario.
"""
from decimal import Decimal

from despacho.contexto import actual
from despacho.permisos import puede

from .contabilidad import fm, linea, propuesta
from .models import CuentaFuncion, DocumentoCartera, DocumentoFiscal, LayoutAplicacion, Propuesta

CERO = Decimal("0.00")
VIVAS = ("preparada", "en_revision", "devuelta")
PARAMETRO = "pue_combinada.valida"
# (función del IVA pendiente, función del IVA cobrado o pagado) por sentido: cobro de un cliente o pago a un proveedor.
FUNCIONES = {True: ("iva.trasladado.no_cobrado", "iva.trasladado.cobrado"), False: ("iva.acreditable.pendiente", "iva.acreditable.pagado")}


def quien_valida(fecha):
    """«contador» (DEC-38, mientras él no cambie el parámetro) o «auxiliar»."""
    from . import parametros
    return "auxiliar" if parametros.texto(PARAMETRO, fecha) == "auxiliar" else "contador"


def puede_validar(rol, fecha):
    return puede(rol, "contabilizar_reservada" if quien_valida(fecha) == "contador" else "contabilizar")


def es_combinada(contenido):
    """Una propuesta es combinada si aplica un cobro o un pago al documento que ella misma da de alta."""
    return any(a.get("alta") for a in (contenido or {}).get("aplicaciones") or [])


def renglon(lay):
    """El renglón del layout que nombra un CFDI por su UUID (aún sin documento de cartera), o None."""
    return next((x for x in lay.aplicaciones.all() if x.uuid_cfdi is not None), None)


def por_que_no(doc, h, importe, naturaleza, renglones):
    """None si el CFDI y el movimiento forman una propuesta combinada; si no, por qué (el layout se rechaza con LAY-PUE)."""
    empresa = actual().empresa
    cobro = naturaleza == "cobro"
    ref = doc.referencia
    if naturaleza not in ("cobro", "pago"):
        return f"Un {naturaleza or 'movimiento'} no se aplica a facturas."
    if renglones != 1:
        return (f"El movimiento {h.clave} se aplica a varios documentos y {ref} aún no tiene provisión: la propuesta combinada es de "
                "un solo CFDI PUE pagado completo (DEC-38). Valida primero su provisión.")
    if doc.tipo != "I" or doc.rol != ("emitido" if cobro else "recibido"):
        return f"{ref} no es una factura {'emitida' if cobro else 'recibida'}: un {naturaleza} se aplica a facturas de {'clientes' if cobro else 'proveedores'}."
    if doc.estado_sat == "cancelado":
        return f"{ref} está cancelado en el SAT."
    from . import preparacion
    if preparacion.evento_de(doc) != "PROVISION":
        return f"{ref} no es una provisión (anticipo, nota o aplicación de anticipo): valida primero su propuesta."
    if (doc.metodo_pago or "").upper() != "PUE":
        return f"{ref} es {doc.metodo_pago or 'sin método de pago'}: sólo un PUE pagado el mismo día se combina (DEC-38). Valida primero su provisión."
    if doc.moneda != empresa.moneda_registro or h.cuenta_bancaria.moneda != empresa.moneda_registro:
        return f"{ref} o la cuenta están en moneda extranjera: provisión y liquidación van por separado (F04FX)."
    if h.mov is None or h.partida is not None:
        return f"{h.clave} es una partida en tránsito: la combinada liga un renglón del estado bancario."
    if doc.fecha_economica != h.fecha:
        return (f"{ref} es del {doc.fecha_economica:%d/%m/%Y} y {h.clave} del {h.fecha:%d/%m/%Y}: la propuesta combinada es del mismo día "
                "(DEC-38). Valida primero su provisión.")
    if importe != doc.total or h.importe != doc.total:
        return f"{h.clave} aplica {fm(importe)} y {ref} es por {fm(doc.total)}: la combinada liquida el total. Valida primero su provisión."
    if DocumentoCartera.objects.filter(uuid_cfdi=doc.uuid).exists():
        return f"{ref} ya está en la cartera: el layout se aplica a su documento."
    return None


def layout_de(doc):
    """(hecho, layout) si el layout vigente de un movimiento todavía sin póliza liga este CFDI por su UUID; si no, None."""
    from . import bancos
    filas = (LayoutAplicacion.objects.filter(uuid_cfdi=doc.uuid, layout_version__estado="confirmado")
             .select_related("layout_version").order_by("-id"))
    for x in filas:
        lay = x.layout_version
        vigente = bancos.layout_vigente(lay.mov_id)
        if vigente is None or vigente.id != lay.id:
            continue
        h = bancos.hecho_por_clave(lay.mov_id)
        if h is None or bancos.en_libros(h):
            continue
        return h, lay
    return None


def validada_de(doc):
    """La propuesta combinada ya publicada del CFDI, o None: entonces su provisión no se prepara de nuevo."""
    return (Propuesta.objects.filter(documento=doc, estado="validada", evento_tipo__in=("COBRO", "PAGO"), contenido__has_key="combinada")
            .order_by("-id").first())


def al_cancelarse(doc):
    """El CFDI se canceló antes de validar la combinada: su movimiento vuelve a prepararse y la propuesta dice que falta otro layout."""
    enlace = layout_de(doc)
    if enlace is not None:
        from . import bancos
        bancos.preparar_movimiento(*enlace)


def contenido(h, lay):
    """La propuesta combinada del movimiento: (evento, origen, contenido, pendiente, extra) con extra = documento,
    clasificación de la compra y regla de la provisión. No escribe."""
    from . import preparacion
    x = renglon(lay)
    cobro = h.es_abono
    evento_tipo = "COBRO" if cobro else "PAGO"
    evento = dict(tipo=evento_tipo, origen=h.clave, version=1, referencia=h.clave)
    lado_banco = "debe" if cobro else "haber"
    banco = linea(h.cuenta_bancaria.cuenta_id, documento=h.clave, **{lado_banco: f"{h.importe:.2f}"})
    evidencia = f"estado de {h.cuenta_bancaria.alias} + layout v{lay.version}: {lay.evidencia}"
    doc = DocumentoFiscal.objects.filter(uuid=x.uuid_cfdi).select_related("tercero").first() if x is not None else None
    if doc is None:
        falta = f"El CFDI {x.uuid_cfdi if x else ''} del layout no está en esta empresa: confirma otra versión del layout."
        c = propuesta("ingreso" if cobro else "egreso", h.fecha.isoformat(), f"{'Cobro' if cobro else 'Pago'} {h.clave}", evento, [banco],
                      evidencia=evidencia)
        return evento_tipo, h.clave, c, falta, dict(doc=None, clas=None, regla="")
    prov, pendiente, regla, clas, _ = preparacion.contenido_de(doc, "PROVISION")
    faltas = [pendiente] if pendiente else []
    motivo = por_que_no(doc, h, x.importe, lay.naturaleza, len(list(lay.aplicaciones.all())))
    if motivo:
        faltas.append(f"{motivo} Confirma otra versión del layout.")
    f_pend, f_real = (CuentaFuncion.objects.filter(funcion=f).first() for f in FUNCIONES[cobro])
    lado_iva = "haber" if cobro else "debe"
    lineas_prov = [dict(l) for l in prov.get("lineas") or []]
    iva_en_lineas = CERO
    if f_pend is not None:
        for l in lineas_prov:
            if l.get("cuenta") == f_pend.cuenta_id:
                iva_en_lineas += Decimal(str(l.get(lado_iva) or 0))
                if f_real is not None:
                    l["cuenta"] = f_real.cuenta_id      # DEC-38 · el dinero se movió el mismo día: el IVA va directo a cobrado o pagado
    altas = prov.get("altas") or []
    aplicaciones = []
    if altas:
        alta = altas[0]
        iva_p = Decimal(str(alta.get("iva_pendiente") or alta.get("iva") or "0"))
        if iva_p and (f_pend is None or f_real is None):
            faltas.append("Faltan las cuentas de función del IVA pendiente y del cobrado o pagado: las define el contador.")
        elif iva_en_lineas != iva_p:
            faltas.append(f"El IVA de la provisión ({fm(iva_en_lineas)}) no es el IVA por {'trasladar' if cobro else 'acreditar'} del documento "
                          f"({fm(iva_p)}): no se combina. Lo revisa el contador.")
        liquida = linea(alta["cuenta"], documento=alta["folio"], **{"haber" if cobro else "debe": alta["total"]})
        aplicaciones = [dict(alta=alta["folio"], importe=alta["total"], tercero_id=alta["tercero_id"], mov_id=h.clave,
                             clase="cobro" if cobro else "pago", iva=f"{iva_p:.2f}")]
    else:
        liquida = linea("", documento=doc.referencia, **{"haber" if cobro else "debe": f"{doc.total:.2f}"})
    from .bancos import _ordenar
    nombre = doc.contraparte_nombre
    concepto = (f"{'Cobro' if cobro else 'Pago'} {h.clave} de {doc.referencia} {nombre} · PUE del mismo día: provisión y "
                f"{'cobro' if cobro else 'pago'} en una sola póliza (DEC-38)")
    c = propuesta("ingreso" if cobro else "egreso", h.fecha.isoformat(), concepto, evento, _ordenar([banco] + lineas_prov + [liquida]),
                  evidencia=f"{evidencia} · CFDI {doc.uuid}", altas=altas, aplicaciones=aplicaciones, fuente_id=doc.fuente_id,
                  combinada=dict(uuid=str(doc.uuid), documento=doc.referencia, movimiento=h.clave))
    return evento_tipo, h.clave, c, " ".join(f for f in faltas if f), dict(doc=doc, clas=clas, regla=regla)


def ficha(prop, rol):
    """Lo que la ficha de «Por validar» dice de una propuesta combinada, o None."""
    if not es_combinada(prop.contenido) and "combinada" not in (prop.contenido or {}):
        return None
    datos = (prop.contenido or {}).get("combinada") or {}
    valida = quien_valida(prop.fecha)
    return dict(movimiento=datos.get("movimiento") or prop.evento_origen, documento=datos.get("documento", ""), valida=valida,
                puede=puede_validar(rol, prop.fecha))
