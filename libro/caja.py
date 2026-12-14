"""F04.6 · Caja chica y préstamos (M29, M28 · DEC-34 · biblia §8.3).

Caja chica: el fondeo (Caja / Bancos), el consumo (gasto + IVA / Caja, con vale) y la reposición (Caja / Bancos) son tres
hechos separados. Fondeo y reposición son movimientos del banco: se identifican en Bancos. Aquí viven el fondo, los
vales, la propuesta de consumo y el arqueo «efectivo + vales = fondo». Nada escribe en el diario: la propuesta de
consumo la valida una persona con `contabilizar()`.
"""
from datetime import timedelta
from decimal import Decimal

from despacho import calendario
from despacho.bitacora import registrar, transaccion_empresa
from despacho.contexto import actual, candado
from despacho.permisos import puede

from . import consultas, parametros, terceros
from .bancos import CERO, ErrorBanco, _importe_layout, identificar
from .contabilidad import _decimal_estricto, clave_idempotente, fm, huella_propuesta, linea, propuesta
from .models import ArqueoCaja, Cuenta, CuentaFuncion, FondoCaja, Prestamo, PrestamoPago, Propuesta, TerceroRol, ValeCaja

CENT = Decimal("0.01")


def _exigir(permiso, mensaje):
    if not puede(actual().rol, permiso):
        raise ErrorBanco("CAJ-PERMISO", mensaje)


def _limpio(x):
    return " ".join(str(x or "").split())


def _importe(v, donde, cero=False):
    if isinstance(v, float):
        raise ErrorBanco("CAJ-IMPORTE", "Los importes son decimales exactos.")
    d = _decimal_estricto(v if v not in (None, "") else "0")
    if d is None or d < 0 or (d == 0 and not cero) or d != d.quantize(CENT):
        raise ErrorBanco("CAJ-IMPORTE", f"Importe inválido en {donde}: «{v}».")
    return d.quantize(CENT)


def _funcion(clave):
    f = CuentaFuncion.objects.filter(funcion=clave).first()
    if f is None:
        raise ErrorBanco("CAJ-FUNCION", f"Falta la cuenta de función «{clave}»: la define el contador.")
    return f.cuenta_id


# ══════════════════════════════════════════════════════════════════ Fondo fijo
@transaccion_empresa
def abrir_fondo(clave, cuenta, custodio, monto):
    """El contador declara un fondo fijo: su cuenta de caja, quién lo custodia y de cuánto es."""
    _exigir("mantener_bancos", "Los fondos de caja los abre el contador.")
    clave, custodio = _limpio(clave), _limpio(custodio)
    cta = Cuenta.objects.filter(codigo=_limpio(cuenta)).first()
    if not clave or not custodio or cta is None or not cta.afectable or cta.estado != "activa":
        raise ErrorBanco("CAJ-DATOS", "El fondo necesita clave, custodio y una cuenta de caja afectable.")
    if FondoCaja.objects.filter(clave=clave).exists() or FondoCaja.objects.filter(cuenta=cta).exists():
        raise ErrorBanco("CAJ-DATOS", f"El fondo {clave} o la cuenta {cta.codigo} ya están registrados.")
    f = FondoCaja.objects.create(clave=clave, cuenta=cta, custodio=custodio, monto=_importe(monto, "el monto del fondo"),
                                 creado_por=actual().nombre_usuario)
    registrar("FONDO_CAJA", {"clave": clave, "cuenta": cta.codigo, "custodio": custodio, "monto": str(f.monto)})
    return f


@transaccion_empresa
def capturar_vale(fondo, folio, fecha, concepto, cuenta_gasto, total, iva="0", comprobante=""):
    """Un vale de caja chica. DEC-34: sin comprobante, en efectivo arriba del tope o combustible en efectivo → no deducible
    (601-99, sin IVA acreditable). El tope vive en `parametro` con su fuente."""
    _exigir("operar_caja", "Tu función consulta: los vales los captura el auxiliar o el contador.")
    folio, concepto, comprobante = _limpio(folio), _limpio(concepto), _limpio(comprobante)
    cta = Cuenta.objects.filter(codigo=_limpio(cuenta_gasto)).first()
    if not folio or not concepto or cta is None or not cta.afectable or cta.estado != "activa":
        raise ErrorBanco("CAJ-DATOS", "El vale necesita folio, concepto y una cuenta de gasto afectable.")
    if ValeCaja.objects.filter(fondo=fondo, folio=folio).exists():
        raise ErrorBanco("CAJ-DATOS", f"El vale {folio} ya está capturado en {fondo.clave}.")
    total, iva = _importe(total, "el total del vale"), _importe(iva, "el IVA del vale", cero=True)
    if iva >= total:
        raise ErrorBanco("CAJ-IMPORTE", "El IVA del vale no puede ser igual o mayor que su total.")
    tope = parametros.entero("caja.tope_efectivo", fecha)
    if tope is None:
        raise ErrorBanco("CAJ-PARAMETRO", "Falta el parámetro «caja.tope_efectivo»: lo define el contador.")
    motivo = ""
    if not comprobante:
        motivo = "sin comprobante fiscal"
    elif total > tope:
        motivo = f"pago en efectivo mayor a {fm(Decimal(tope))}"
    elif cta.codigo == _funcion("gasto.combustible"):
        motivo = "combustible pagado en efectivo"
    if motivo:
        subtotal, iva_ac, no_ded = CERO, CERO, total
    else:
        subtotal, iva_ac, no_ded = total - iva, iva, CERO
    # DEC-34 · Fondo fijo: lo que salió en vales y aún no se repone no puede ser más que el fondo.
    candado(f"caja|{fondo.clave}")
    sin_reponer = sum((x.total for x in ValeCaja.objects.filter(fondo=fondo, reposicion__isnull=True)), CERO)
    if sin_reponer + total > fondo.monto:
        raise ErrorBanco("CAJ-FONDO", f"El fondo {fondo.clave} es de {fm(fondo.monto)}: los vales sin reponer suman {fm(sin_reponer)} y este "
                                      f"vale de {fm(total)} lo rebasa por {fm(sin_reponer + total - fondo.monto)}. Un pago mayor sale del banco.")
    v = ValeCaja.objects.create(fondo=fondo, folio=folio, fecha=fecha, concepto=concepto, cuenta_gasto=cta, subtotal=subtotal, iva=iva_ac,
                                no_deducible=no_ded, total=total, comprobante=comprobante, motivo=motivo, capturado_por=actual().nombre_usuario)
    registrar("VALE_CAJA", {"fondo": fondo.clave, "folio": folio, "total": str(total), "no_deducible": str(no_ded), "motivo": motivo})
    return v


@transaccion_empresa
def proponer_consumo(fondo, fecha, clave=None):
    """Propuesta del consumo: gasto + IVA + no deducibles / Caja, por los vales aún sin consumir. Una póliza, una decisión."""
    ctx = actual()
    _exigir("operar_caja", "Tu función consulta: el consumo lo prepara el auxiliar o el contador.")
    candado(f"caja|{fondo.clave}")
    vales = list(ValeCaja.objects.select_for_update().filter(fondo=fondo, consumo__isnull=True, fecha__lte=fecha).order_by("fecha", "id"))
    if not vales:
        raise ErrorBanco("CAJ-VACIO", f"{fondo.clave} no tiene vales por consumir al {fecha:%d/%m/%Y}.")
    n = Propuesta.objects.filter(evento_tipo="CONSUMO_CAJA").count() + 1
    clave = _limpio(clave) or f"DC-{n:04d}"
    if Propuesta.objects.filter(evento_tipo="CONSUMO_CAJA", evento_origen=clave).exists():
        raise ErrorBanco("CAJ-DATOS", f"El consumo {clave} ya existe.")
    gastos = {}
    for v in vales:
        if v.subtotal:
            gastos[v.cuenta_gasto_id] = gastos.get(v.cuenta_gasto_id, CERO) + v.subtotal
    iva = sum((v.iva for v in vales), CERO)
    no_ded = sum((v.no_deducible for v in vales), CERO)
    total = sum((v.total for v in vales), CERO)
    lineas = [linea(c, debe=f"{i:.2f}") for c, i in sorted(gastos.items())]
    if iva:
        lineas.append(linea(_funcion("iva.acreditable.pagado"), debe=f"{iva:.2f}"))
    if no_ded:
        motivos = "; ".join(dict.fromkeys(f"{v.folio}: {v.motivo}" for v in vales if v.no_deducible))
        lineas.append(linea(_funcion("gasto.no_deducible"), debe=f"{no_ded:.2f}", concepto=motivos[:200]))
    lineas.append(linea(fondo.cuenta_id, haber=f"{total:.2f}", documento=clave))
    folios = ", ".join(v.folio for v in vales)
    contenido = propuesta("diario", fecha.isoformat(), f"Vales de caja chica {fondo.clave} (consumo {clave})",
                          dict(tipo="CONSUMO_CAJA", origen=clave, version=1, referencia=clave), lineas, evidencia=f"Vales {folios}"[:500])
    p = Propuesta.objects.create(documento=None, evento_tipo="CONSUMO_CAJA", evento_origen=clave, version=1,
                                 clave_idem=clave_idempotente(ctx.rfc, "CONSUMO_CAJA", clave, 1), hash=huella_propuesta(contenido),
                                 contenido=contenido, regla_version="DEC-34 · consumo de caja chica", referencia=clave, fecha=fecha, total=total,
                                 preparada_por=ctx.nombre_usuario, nivel="N1", exposicion=total)
    ValeCaja.objects.filter(pk__in=[v.pk for v in vales]).update(consumo=clave)
    registrar("PROPUESTA_LISTA", {"propuesta": p.id, "documento": clave, "version": 1, "huella": p.hash, "regla": p.regla_version,
                                  "pendiente": "", "nivel": "N1", "vales": [v.folio for v in vales]})
    from . import senales
    senales.al_nacer(p)                              # F14.6 · AG-09: gasto sin CFDI enlazado (con IA)
    return p


@transaccion_empresa
def reponer(fondo, movimiento, evidencia):
    """La reposición es un movimiento del banco por el importe exacto de los vales consumidos y no repuestos: Caja / Bancos."""
    _exigir("identificar_banco", "Tu función consulta: la reposición la identifica el auxiliar o el contador.")
    candado(f"caja|{fondo.clave}")
    suyos = list(ValeCaja.objects.filter(fondo=fondo, reposicion=movimiento.mov_id))
    if suyos:
        # Repetir la misma reposición no vuelve a marcar nada: el layout responde «0 efectos».
        return identificar(movimiento, "caja", desglose=[(fondo.cuenta_id, movimiento.importe, f"Reposición del fondo {fondo.clave}")],
                           evidencia=evidencia, nota=f"reposición de {len(suyos)} vale(s)")
    # Sólo se repone lo consumido en libros: un consumo que nadie ha validado todavía no salió de la caja.
    validados = set(Propuesta.objects.filter(evento_tipo="CONSUMO_CAJA", estado="validada").values_list("evento_origen", flat=True))
    vales = [v for v in ValeCaja.objects.select_for_update().filter(fondo=fondo, consumo__isnull=False, reposicion__isnull=True).order_by("fecha", "id")
             if v.consumo in validados]
    total = sum((v.total for v in vales), CERO)
    if not vales or total != movimiento.importe:
        raise ErrorBanco("CAJ-REPOSICION", f"La reposición de {fondo.clave} debe ser por los vales consumidos (con póliza) sin reponer: {fm(total)}; "
                                           f"{movimiento.mov_id} es de {fm(movimiento.importe)}.")
    r = identificar(movimiento, "caja", desglose=[(fondo.cuenta_id, movimiento.importe, f"Reposición del fondo {fondo.clave}")],
                    evidencia=evidencia, nota=f"reposición de {len(vales)} vale(s)")
    ValeCaja.objects.filter(pk__in=[v.pk for v in vales]).update(reposicion=movimiento.mov_id)
    registrar("REPOSICION_CAJA", {"fondo": fondo.clave, "mov": movimiento.mov_id, "vales": [v.folio for v in vales], "total": str(total)})
    return r


@transaccion_empresa
def fondear(fondo, movimiento, evidencia):
    """El fondeo del fondo fijo es un retiro del banco: Caja / Bancos. Nunca por más de lo que le falta al fondo."""
    from .bancos import en_libros, hecho_de
    _exigir("identificar_banco", "Tu función consulta: el fondeo lo identifica el auxiliar o el contador.")
    candado(f"caja|{fondo.clave}")
    if not en_libros(hecho_de(movimiento)):
        en_caja = consultas.saldo(fondo.cuenta_id)
        if en_caja + movimiento.importe > fondo.monto:
            raise ErrorBanco("CAJ-FONDO", f"El fondo {fondo.clave} es de {fm(fondo.monto)} y su caja ya tiene {fm(en_caja)} en libros: un retiro de "
                                          f"{fm(movimiento.importe)} lo rebasa por {fm(en_caja + movimiento.importe - fondo.monto)}. Si repone "
                                          "vales, identifícalo como reposición.")
    return identificar(movimiento, "caja", desglose=[(fondo.cuenta_id, movimiento.importe, f"Fondo fijo {fondo.clave}")], evidencia=evidencia)


def vales_pendientes(fondo, fecha=None):
    q = ValeCaja.objects.filter(fondo=fondo, reposicion__isnull=True)
    return list(q.filter(fecha__lte=fecha) if fecha else q)


@transaccion_empresa
def arqueo(fondo, fecha, efectivo, nota=""):
    """Arqueo: efectivo contado + vales sin reponer = fondo. La diferencia queda a la vista con su nota; no se ajusta sola."""
    _exigir("operar_caja", "Tu función consulta: el arqueo lo hace el auxiliar o el contador.")
    efectivo = _importe(efectivo, "el efectivo contado", cero=True)
    vales = sum((v.total for v in vales_pendientes(fondo, fecha)), CERO)
    diferencia = efectivo + vales - fondo.monto
    nota = _limpio(nota)
    igual = ArqueoCaja.objects.filter(fondo=fondo, fecha=fecha).order_by("-id").first()
    if igual is not None and (igual.efectivo, igual.vales, igual.fondo_monto, igual.nota) == (efectivo, vales, fondo.monto, nota):
        return igual                                  # el mismo arqueo repetido (doble clic): 0 efectos
    if diferencia != 0 and not nota:
        raise ErrorBanco("CAJ-ARQUEO", f"El arqueo no cuadra: efectivo {fm(efectivo)} + vales {fm(vales)} = {fm(efectivo + vales)}; el fondo es de "
                                       f"{fm(fondo.monto)} (diferencia {fm(diferencia)}). Explica la diferencia en la nota.")
    a = ArqueoCaja.objects.create(fondo=fondo, fecha=fecha, efectivo=efectivo, vales=vales, fondo_monto=fondo.monto, diferencia=diferencia,
                                  nota=nota, hecho_por=actual().nombre_usuario)
    registrar("ARQUEO_CAJA", {"fondo": fondo.clave, "fecha": fecha.isoformat(), "efectivo": str(efectivo), "vales": str(vales),
                              "diferencia": str(diferencia)})
    return a


# ══════════════════════════════════════════════════════════════════ Préstamos (biblia §8.3)
@transaccion_empresa
def registrar_prestamo(clave, tercero, importe, fecha, contrato, en_efectivo=False, condiciones="", tabla=(), cuenta=None, cuenta_interes=None):
    """Un préstamo recibido con su contrato y, si la hay, su tabla de pagos. Sin contrato no se registra: el depósito va
    a aclaración y, si el contador lo aprueba, a depósitos por identificar (205-99)."""
    _exigir("mantener_bancos", "Los préstamos los registra el contador.")
    clave, contrato = _limpio(clave), _limpio(contrato)
    if not contrato:
        raise ErrorBanco("PRE-CONTRATO", "Un préstamo sin contrato no se registra: pide la aclaración; si el contador lo aprueba, "
                                         "el depósito va a por identificar (205-99).")
    if not clave or Prestamo.objects.filter(clave=clave).exists():
        raise ErrorBanco("PRE-DATOS", f"La clave del préstamo falta o ya existe ({clave}).")
    importe = _importe_layout(importe, "el préstamo")
    if cuenta is None:
        rol = TerceroRol.objects.filter(tercero=tercero, rol="socio").first()
        if rol is None:
            try:
                rol = terceros.agregar_rol(tercero, "socio")
            except terceros.ErrorTercero as e:
                raise ErrorBanco("PRE-DATOS", e.mensaje)
        cuenta = rol.subcuenta_id
    cta = Cuenta.objects.filter(codigo=_limpio(cuenta)).first()
    if cta is None or not cta.afectable:
        raise ErrorBanco("PRE-DATOS", f"La cuenta {cuenta} del préstamo no existe o no es afectable.")
    pagos = [(f, _importe(c, "el capital"), _importe(i, "el interés", cero=True)) for f, c, i in tabla]
    if pagos and sum((c for _, c, _ in pagos), CERO) != importe:
        raise ErrorBanco("PRE-TABLA", f"La tabla de pagos suma {fm(sum((c for _, c, _ in pagos), CERO))} de capital y el préstamo es de {fm(importe)}.")
    p = Prestamo.objects.create(clave=clave, tercero=tercero, cuenta=cta, moneda=cta.moneda, importe=importe, fecha=fecha, en_efectivo=bool(en_efectivo),
                                condiciones=_limpio(condiciones), contrato=contrato, cuenta_interes_id=cuenta_interes,
                                creado_por=actual().nombre_usuario)
    PrestamoPago.objects.bulk_create([PrestamoPago(prestamo=p, numero=n, fecha=f, capital=c, interes=i) for n, (f, c, i) in enumerate(pagos, start=1)])
    registrar("PRESTAMO", {"clave": clave, "tercero": tercero.rfc, "importe": str(importe), "contrato": contrato, "en_efectivo": bool(en_efectivo)})
    return p


def _habiles_despues(fecha, n):
    d = fecha
    while n > 0:
        d += timedelta(days=1)
        if calendario.es_habil(d):
            n -= 1
    return d


def alertas_prestamos(hoy):
    """Préstamos recibidos en efectivo por arriba del umbral: deben informarse en el plazo (umbral y días, en `parametro`)."""
    alertas = []
    for p in Prestamo.objects.filter(en_efectivo=True).select_related("tercero").order_by("fecha", "id"):
        umbral, dias = parametros.entero("prestamo.efectivo_aviso", p.fecha), parametros.entero("prestamo.dias_aviso", p.fecha)
        if umbral is None or dias is None:
            alertas.append(dict(prestamo=p, sin_parametro=True, texto="Faltan los parámetros del aviso de préstamos en efectivo: los define el contador."))
            continue
        if p.importe > umbral:
            limite = _habiles_despues(p.fecha, dias)
            alertas.append(dict(prestamo=p, limite=limite, vencida=hoy > limite, umbral=Decimal(umbral),
                                texto=f"{p.clave}: préstamo en efectivo de {fm(p.importe)} (más de {fm(Decimal(umbral))}). "
                                      f"Aviso 86-A a más tardar el {limite:%d/%m/%Y} ({dias} días hábiles)."))
    return alertas
