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


NO_ES_COMPROBANTE = ("sin comprobante", "sin cfdi", "sin factura", "sin ticket", "ninguno", "no", "n/a", "na", "s/c", "sc", "-", "--", "0")
NO_ES_COMPROBANTE_INICIO = ("sin comprobante", "sin cfdi", "sin factura", "sin fact", "ticket", "nota de venta", "nota ", "remision",
                            "recibo simple", "pendiente", "no aplica", "por llegar", "en tramite")


def _sin_comprobante(texto):
    import unicodedata
    t = unicodedata.normalize("NFKD", str(texto or "")).encode("ascii", "ignore").decode().lower()
    t = " ".join(t.replace(".", " ").split())
    # Auditoría F15 · un ticket, una nota o una remisión no son un comprobante fiscal (art. 27 fr. XVIII LISR, art. 5 fr. II LIVA).
    return bool(t) and (t in NO_ES_COMPROBANTE or t.startswith(NO_ES_COMPROBANTE_INICIO))


def _funcion(clave):
    f = CuentaFuncion.objects.filter(funcion=clave).first()
    if f is None:
        raise ErrorBanco("CAJ-FUNCION", f"Falta la cuenta de función «{clave}»: la define el contador.")
    return f.cuenta_id


def _desciende(cta, codigo):
    """La cuenta es `codigo` o una de sus subcuentas (auditoría F15: la subcuenta de combustible también es combustible)."""
    vistas = set()
    while cta is not None and cta.codigo not in vistas:
        if cta.codigo == codigo:
            return True
        vistas.add(cta.codigo)
        cta = cta.padre
    return False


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
def capturar_vale(fondo, folio, fecha, concepto, cuenta_gasto, total, iva="0", comprobante="", uuid=None, rfc_emisor=None, lectura=None):
    """Un vale de caja chica. DEC-34: sin comprobante, en efectivo arriba del tope o combustible en efectivo → no deducible
    (601-99, sin IVA acreditable). El tope vive en `parametro` con su fuente.

    F15.3 · `uuid` o `rfc_emisor` del CFDI del vale: con UUID se coteja con los CFDI recibidos (RFC + importe + mes); con sólo
    el RFC, con el único CFDI de ese RFC por ese total en el mes. Si coincide, el vale queda ligado a su CFDI (que ya no se
    provisiona aparte); si no, el vale queda como hoy, con su faltante, y la liga se intenta cuando el CFDI llegue."""
    import re
    import uuid as uuidlib
    _exigir("operar_caja", "Tu función consulta: los vales los captura el auxiliar o el contador.")
    folio, concepto, comprobante = _limpio(folio), _limpio(concepto), _limpio(comprobante)
    rfc_emisor = _limpio(rfc_emisor).upper()
    if rfc_emisor and not re.fullmatch(r"[A-ZÑ&]{3,4}[0-9]{6}[A-Z0-9]{3}", rfc_emisor):
        raise ErrorBanco("CAJ-DATOS", f"«{rfc_emisor[:20]}» no es un RFC.")
    if uuid:
        try:
            uuid = uuidlib.UUID(_limpio(uuid))
        except ValueError:
            raise ErrorBanco("CAJ-DATOS", "El UUID del CFDI del vale no tiene la forma de un folio fiscal.")
    if _sin_comprobante(comprobante):
        comprobante = ""                                   # «SIN COMPROBANTE», «N/A», «-»: no es un comprobante (DEC-34)
    if not uuid and rfc_emisor and not comprobante:
        # Sólo el RFC no es un comprobante: si hay un único CFDI recibido de ese RFC por ese total en el mes, ése es; si no, el
        # vale queda sin comprobante (no deducible) como hoy. La liga nunca inventa un CFDI.
        from . import ligas_cfdi
        doc = ligas_cfdi.candidato_por_rfc(rfc_emisor, _importe(total, "el total del vale"), fecha)
        if doc is not None:
            uuid = doc.uuid
    comprobante = comprobante or (f"CFDI {uuid}" if uuid else "")
    cta = Cuenta.objects.filter(codigo=_limpio(cuenta_gasto)).first()
    if not folio or not concepto or cta is None or not cta.afectable or cta.estado != "activa":
        raise ErrorBanco("CAJ-DATOS", "El vale necesita folio, concepto y una cuenta de gasto afectable.")
    if ValeCaja.objects.filter(fondo=fondo, folio=folio).exists():
        raise ErrorBanco("CAJ-DATOS", f"El vale {folio} ya está capturado en {fondo.clave}.")
    if uuid:
        # Auditoría F15 · un CFDI ampara un solo gasto: el mismo UUID en dos vales tomaría su IVA dos veces.
        candado(f"caja|uuid|{uuid}")
        otro = ValeCaja.objects.filter(uuid_cfdi=uuid).select_related("fondo").first()
        if otro is not None:
            raise ErrorBanco("CAJ-DATOS", f"El CFDI {uuid} ya ampara el vale {otro.folio} de {otro.fondo.clave}: un comprobante, un gasto.")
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
    elif _desciende(cta, _funcion("gasto.combustible")):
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
                                no_deducible=no_ded, total=total, comprobante=comprobante, motivo=motivo, capturado_por=actual().nombre_usuario,
                                uuid_cfdi=uuid or None, rfc_emisor=rfc_emisor, lectura=lectura)
    registrar("VALE_CAJA", {"fondo": fondo.clave, "folio": folio, "total": str(total), "no_deducible": str(no_ded), "motivo": motivo,
                            "uuid": str(uuid) if uuid else None, "rfc_emisor": rfc_emisor or None, "lectura": lectura.id if lectura else None})
    if uuid or rfc_emisor:
        from . import ligas_cfdi
        v.liga, v.liga_motivo = ligas_cfdi.ligar_vale(v)
    return v


# ══════════════════════════════════════════════════════════════════════════════ F15.4 · MA-21 · Relación de vales
COLUMNAS_PLANTILLA = ("Folio", "Fecha", "Concepto", "Cuenta", "Total", "IVA", "Comprobante", "RFC emisor", "UUID")
OBLIGATORIOS_VALE = ("folio", "fecha", "concepto", "cuenta", "total")


def _fecha_vale(v, n):
    from datetime import datetime
    t = str(v or "").strip()[:10]
    for f in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%d/%m/%y", "%Y/%m/%d"):
        try:
            return datetime.strptime(t, f).date()
        except ValueError:
            continue
    raise ErrorBanco("CAJ-RELACION", f"Renglón {n}: la fecha «{t[:20]}» no se entiende (AAAA-MM-DD o DD/MM/AAAA).")


def leer_relacion(contenido, mapeo=None):
    """Los renglones de la relación de vales con su cuadre: alias deterministas primero, luego los mapeos aprobados de tipo
    «vales» (o el que se indique). Σ vales = total de la relación o no se lee. Devuelve (renglones, total, como)."""
    from . import mapeos
    from .agentes import Descartada
    from .models import MapeoArchivo
    try:
        filas = mapeos.tabla(contenido)
    except mapeos.ErrorMapeo as e:
        raise ErrorBanco("CAJ-RELACION", e.mensaje)
    if mapeo:
        try:
            m, renglones, resumen = mapeos.leer(mapeo, contenido)
        except mapeos.ErrorMapeo as e:
            raise ErrorBanco("CAJ-RELACION", e.mensaje)
        if m.tipo != "vales":
            raise ErrorBanco("CAJ-RELACION", f"El mapeo {m.clave} es de {m.tipo}, no de vales.")
        return renglones, Decimal(resumen["total"]), f"mapeo {m.clave} v{m.version}"
    definiciones = [("alias", mapeos.por_alias(filas, "vales"))]
    vistos = set()
    for m in MapeoArchivo.objects.filter(tipo="vales").order_by("clave", "-version"):
        if m.clave not in vistos:
            vistos.add(m.clave)
            definiciones.append((f"mapeo {m.clave} v{m.version}", m.definicion))
    motivo = ""
    for como, d in definiciones:
        if d is None:
            continue
        try:
            renglones, total, _ = mapeos.aplicar(d, filas, "vales")
        except Descartada as x:
            motivo = motivo or str(x)
            continue
        return renglones, total, como
    raise ErrorBanco("CAJ-RELACION", "La relación de vales no se importa: " + (motivo or "ningún encabezado conocido ni mapeo aprobado la lee; "
                                     "usa la plantilla o pide al contador el mapeo (AG-12 lo propone)") + ".")


@transaccion_empresa
def importar_vales(fondo, nombre, contenido, mapeo=None):
    """La relación de vales del cliente (Excel o CSV) → un vale por renglón con `capturar_vale()` y sus reglas DEC-34 intactas.

    Todo o nada: Σ vales = total de la relación (si no, no se importa ninguno) y un renglón rechazado detiene la relación
    con su código. Repetirla no duplica: un folio ya capturado con la misma fecha y total se omite; uno distinto se rechaza.
    El consumo se sigue validando como una póliza."""
    from .originales import guardar_original
    _exigir("operar_caja", "Tu función consulta: los vales los captura el auxiliar o el contador.")
    fuente, _ = guardar_original(nombre, contenido, origen="caja_vales")
    renglones, total, como = leer_relacion(contenido, mapeo)
    for n, r in enumerate(renglones, 1):
        faltan = [c for c in OBLIGATORIOS_VALE if not str(r.get(c) or "").strip()]
        if faltan:
            raise ErrorBanco("CAJ-RELACION", f"Renglón {n} de la relación: falta {', '.join(faltan)} (la plantilla trae las columnas).")
    nuevos, omitidos = [], []
    for n, r in enumerate(renglones, 1):
        folio, fecha = _limpio(r["folio"]), _fecha_vale(r["fecha"], n)
        previo = ValeCaja.objects.filter(fondo=fondo, folio=folio).first()
        if previo is not None:
            if previo.fecha == fecha and previo.total == r["total"]:
                omitidos.append(folio)
                continue
            raise ErrorBanco("CAJ-DATOS", f"Renglón {n}: el vale {folio} ya está capturado con otra fecha o total "
                                          f"({previo.fecha:%d/%m/%Y}, {fm(previo.total)}). La relación no se importa.")
        try:
            v = capturar_vale(fondo, folio, fecha, r["concepto"], _limpio(r["cuenta"]).split(" ")[0], r["total"], str(r.get("iva") or "0").strip() or "0",
                              r.get("comprobante") or "", uuid=_limpio(r.get("uuid")) or None, rfc_emisor=_limpio(r.get("rfc")) or None)
        except ErrorBanco as e:
            raise ErrorBanco(e.codigo, f"Renglón {n} ({folio}): {e.mensaje} La relación no se importa.")
        nuevos.append(v)
    registrar("VALES_IMPORTADOS", {"fondo": fondo.clave, "fuente": fuente.id, "huella": fuente.huella, "lectura": como, "total": str(total),
                                   "nuevos": [v.folio for v in nuevos], "omitidos": omitidos})
    return dict(fuente=fuente.id, lectura=como, total=total, nuevos=[v.folio for v in nuevos], omitidos=omitidos,
                no_deducibles=[(v.folio, v.motivo) for v in nuevos if v.motivo],
                ligados=[v.folio for v in nuevos if getattr(v, "liga", None) is not None])


def plantilla_vales():
    """La plantilla de la relación de vales (Excel): encabezado reconocido por alias, renglón de total con SUMA y una hoja de
    instrucciones con un ejemplo. Los vales se escriben en la primera hoja; el ejemplo no se importa."""
    import io
    import openpyxl
    from openpyxl.styles import Font, PatternFill
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Vales"
    negrita, fuente = Font(name="Arial", bold=True), Font(name="Arial")
    ws.append(["Relación de vales de caja chica"])
    ws.append(list(COLUMNAS_PLANTILLA))
    for c in ws[2]:
        c.font = negrita
        c.fill = PatternFill("solid", fgColor="DDEBF7")
    for i in range(3, 33):
        for j in range(1, len(COLUMNAS_PLANTILLA) + 1):
            ws.cell(i, j).font = fuente
    ws.append([])
    ws.cell(33, 1, "Total").font = negrita
    ws.cell(33, 5, "=SUM(E3:E32)").font = negrita
    ws.cell(33, 6, "=SUM(F3:F32)").font = negrita
    for col, ancho in zip("ABCDEFGHI", (10, 12, 36, 14, 12, 10, 20, 16, 38)):
        ws.column_dimensions[col].width = ancho
    for fila in range(3, 34):
        ws.cell(fila, 5).number_format = ws.cell(fila, 6).number_format = "#,##0.00"
    ins = wb.create_sheet("Instrucciones")
    for t in ("Cómo llenar la relación de vales (F15.4)",
              "· Un vale por renglón en la hoja «Vales», a partir del renglón 3; no muevas el encabezado ni el renglón «Total».",
              "· Fecha AAAA-MM-DD o DD/MM/AAAA; Cuenta = la cuenta de gasto del catálogo (p. ej. 601-07-000).",
              "· Total con IVA; IVA sólo si el comprobante lo desglosa. Sin comprobante: deja «Comprobante» vacío (no deducible, DEC-34).",
              "· «Comprobante» es el comprobante fiscal (CFDI). Un ticket, una nota de venta o una remisión no lo son: déjalo vacío.",
              "· RFC emisor y UUID del CFDI, si los tienes: el vale se liga a su CFDI cuando coincide (F15.3).",
              "· Guarda el archivo en Excel antes de enviarlo: el renglón «Total» debe traer su valor. Si la suma no cuadra, no se importa.",
              "", "Ejemplo (no se importa):"):
        ins.append([t])
    ins.append(list(COLUMNAS_PLANTILLA))
    ins.append(["VC-001", "2027-01-05", "Papelería para mostrador", "601-07-000", 580.00, 80.00, "CFDI A-1201", "PMI160311TZ2",
                "3f2a9c1e-5b7d-4e8a-9c0b-1d2e3f4a5b6c"])
    ins.append(["VC-002", "2027-01-06", "Propina de mensajería (sin CFDI)", "601-07-000", 50.00, 0, "", "", ""])
    for fila in ins.iter_rows():
        for c in fila:
            c.font = fuente
    ins.column_dimensions["A"].width = 110
    b = io.BytesIO()
    wb.save(b)
    return b.getvalue()


def vale_de_lectura(lectura_id, fondo, folio, cuenta_gasto):
    """Foto o PDF de un ticket leído por AG-11 y confirmado por una persona → un vale con esos datos (fecha, total, IVA,
    RFC y UUID). Sin lectura confirmada no hay vale: la propuesta de la IA nunca se usa sin la decisión humana."""
    from .models import LecturaDocumento
    _exigir("operar_caja", "Tu función consulta: los vales los captura el auxiliar o el contador.")
    lectura = LecturaDocumento.objects.filter(pk=lectura_id).first()
    if lectura is None:
        raise ErrorBanco("CAJ-LECTURA", "La lectura no existe en esta empresa.")
    if lectura.tipo != "ticket" or lectura.estado not in ("aceptada", "corregida"):
        raise ErrorBanco("CAJ-LECTURA", f"La lectura {lectura.id} no es un ticket confirmado por una persona ({lectura.estado}).")
    if ValeCaja.objects.filter(lectura_id=lectura.id).exists():
        raise ErrorBanco("CAJ-LECTURA", f"La lectura {lectura.id} ya dio su vale.")
    d = lectura.datos_confirmados or {}
    from datetime import date
    v = capturar_vale(fondo, folio, date.fromisoformat(d["fecha"]), d.get("concepto") or d.get("emisor") or "Ticket", cuenta_gasto, d["total"],
                      d.get("iva") or "0", "", uuid=d.get("uuid") or None, rfc_emisor=d.get("rfc_emisor") or None, lectura=lectura)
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
def reponer(fondo, movimiento, evidencia, preparo=None):
    """La reposición es un movimiento del banco por el importe exacto de los vales consumidos y no repuestos: Caja / Bancos."""
    _exigir("identificar_banco", "Tu función consulta: la reposición la identifica el auxiliar o el contador.")
    candado(f"caja|{fondo.clave}")
    suyos = list(ValeCaja.objects.filter(fondo=fondo, reposicion=movimiento.mov_id))
    if suyos:
        # Repetir la misma reposición no vuelve a marcar nada: el layout responde «0 efectos».
        return identificar(movimiento, "caja", desglose=[(fondo.cuenta_id, movimiento.importe, f"Reposición del fondo {fondo.clave}")],
                           evidencia=evidencia, nota=f"reposición de {len(suyos)} vale(s)", preparo=preparo)
    # Sólo se repone lo consumido en libros: un consumo que nadie ha validado todavía no salió de la caja.
    validados = set(Propuesta.objects.filter(evento_tipo="CONSUMO_CAJA", estado="validada").values_list("evento_origen", flat=True))
    vales = [v for v in ValeCaja.objects.select_for_update().filter(fondo=fondo, consumo__isnull=False, reposicion__isnull=True).order_by("fecha", "id")
             if v.consumo in validados]
    total = sum((v.total for v in vales), CERO)
    if not vales or total != movimiento.importe:
        raise ErrorBanco("CAJ-REPOSICION", f"La reposición de {fondo.clave} debe ser por los vales consumidos (con póliza) sin reponer: {fm(total)}; "
                                           f"{movimiento.mov_id} es de {fm(movimiento.importe)}.")
    r = identificar(movimiento, "caja", desglose=[(fondo.cuenta_id, movimiento.importe, f"Reposición del fondo {fondo.clave}")],
                    evidencia=evidencia, nota=f"reposición de {len(vales)} vale(s)", preparo=preparo)
    ValeCaja.objects.filter(pk__in=[v.pk for v in vales]).update(reposicion=movimiento.mov_id)
    registrar("REPOSICION_CAJA", {"fondo": fondo.clave, "mov": movimiento.mov_id, "vales": [v.folio for v in vales], "total": str(total)})
    return r


@transaccion_empresa
def fondear(fondo, movimiento, evidencia, preparo=None):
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
    return identificar(movimiento, "caja", desglose=[(fondo.cuenta_id, movimiento.importe, f"Fondo fijo {fondo.clave}")], evidencia=evidencia,
                       preparo=preparo)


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
