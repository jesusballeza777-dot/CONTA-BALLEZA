"""F01.3 · contabilizar(): el único servicio que publica en el diario (M05, DEC-29, A35).

Pantallas, importadores, tareas e IA preparan propuestas; sólo esta función inserta pólizas, líneas,
eventos, documentos de cartera y aplicaciones, con el rol de base de datos del servicio contable.

    BEGIN → bloquear clave, periodo y partidas → C01…C12 → póliza + líneas + efectos + bitácora → COMMIT

Si una comprobación falla no se escribe nada y la persona recibe código, cifra y acción (H-70).
Reintentar con la misma clave devuelve el mismo folio, sin efecto (V-36).

Una propuesta es un dict (se arma con `propuesta()` y `linea()`):
    tipo, fecha, concepto, evento{tipo, origen, version, referencia}, lineas[...], evidencia,
    altas[...] (documentos de cartera que nacen), aplicaciones[...] (cobros/pagos a documentos),
    fuente_id, revierte_a.
"""
import calendar
import hashlib
import json
import re
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from django.db import connection

from despacho.bitacora import registrar, reservar_cadena
from despacho.contexto import actual, como_servicio_contable
from despacho.esquemas import RFC_RE
from despacho.models import Empresa
from despacho.permisos import puede, rol_vigente

from .catalogo import ErrorCatalogo, normalizar_codigo, rubro_efectivo
from .models import (Aplicacion, Cuenta, CuentaFuncion, DocumentoCartera, EventoEconomico, FuenteArchivo, LayoutVersion, Moneda, Poliza,
                     PolizaLinea, Propuesta, Sucursal, Tercero, TerceroRol)

CENT = Decimal("0.01")
CERO = Decimal("0.00")

# Tipo de póliza → prefijo del folio. Folio consecutivo por tipo y ejercicio; la apertura es la póliza 00.
PREFIJOS = {"diario": "D", "ingreso": "I", "egreso": "E", "apertura": "AP", "ajuste": "AJ", "valuacion": "VA",
            "cierre": "CI", "orden": "OR"}
NOMBRES_TIPO = {"diario": "Diario", "ingreso": "Ingreso", "egreso": "Egreso", "apertura": "Apertura", "ajuste": "Ajuste",
                "valuacion": "Valuación", "cierre": "Cierre", "orden": "Orden"}
RESERVADOS = ("ajuste", "valuacion", "cierre")          # C12 · los valida el contador
FECHA_AL_CIERRE = ("valuacion", "cierre")               # C04 · regla de fecha del tipo: último día del periodo
TC_FUENTES = ("FIX", "banco", "pactado")                # RQ-35
PROPUESTAS_VIVAS = ("preparada", "en_revision", "devuelta")
# F03A · Documento de cartera → (rol de la subcuenta de control, lado en que nace, lado en que se aplica, signo del saldo en el mayor).
TIPOS_DOCUMENTO = {"CXC": ("cliente", "debe", "haber", 1), "CXP": ("proveedor", "haber", "debe", -1),
                   "ANT_C": ("anticipo_cliente", "haber", "debe", -1)}
CLASES_APLICACION = {"CXC": ("cobro", "nota", "anticipo"), "CXP": ("pago", "nota"), "ANT_C": ("anticipo",)}
# Función contable donde vive el IVA pendiente de cada tipo de documento y lado en que sale al aplicar (DEC-41).
IVA_PENDIENTE = {"CXC": ("iva.trasladado.no_cobrado", "debe"), "CXP": ("iva.acreditable.pendiente", "haber")}
# Un importe se escribe con punto decimal; la coma sólo se admite como separador de miles bien puesto (1,500.50).
NUMERO_RE = re.compile(r"^[+-]?([0-9]{1,3}(,[0-9]{3})+|[0-9]+)(\.[0-9]+)?$|^[+-]?\.[0-9]+$")       # sólo dígitos 0-9
TOPE = Decimal("100000000000000")                       # 10^14: cabe holgado en NUMERIC(18,2) y NUMERIC(18,6)
MESES = ("enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre", "octubre",
         "noviembre", "diciembre")


class Rechazo(Exception):
    """Una comprobación falló. Lleva código (C01–C12), mensaje con la cifra y la acción que sigue."""

    def __init__(self, codigo, mensaje, accion=""):
        self.codigo, self.mensaje, self.accion = codigo, mensaje, accion
        super().__init__(f"{codigo} · {mensaje}")


@dataclass(frozen=True)
class Resultado:
    folio: str
    poliza_id: int
    nuevo: bool          # False = la clave ya existía: mismo folio, 0 efectos
    ejercicio: int
    identica: bool = True   # False = la clave ya existía y lo enviado ahora NO es lo que se publicó (no se registró)


# ── Formato ─────────────────────────────────────────────────────────────────────────────────────────────
def fm(x):
    x = Decimal(x).quantize(CENT, ROUND_HALF_UP)
    s = f"{abs(x):,.2f}"
    return f"({s})" if x < 0 else s


def nombre_periodo(anio_mes, con_anio=True):
    a, m = anio_mes.split("-")
    return f"{MESES[int(m) - 1]} {a}" if con_anio else MESES[int(m) - 1]


def cuenta_corta(codigo):
    """601-55-000 → 601-55 (como la escribió la persona)."""
    c = str(codigo)
    if c.endswith("-00-000"):
        return c[:3]
    return c[:6] if c.endswith("-000") else c


# ── Armado y huella de la propuesta ─────────────────────────────────────────────────────────────────────
def linea(cuenta, debe=0, haber=0, **extra):
    d = dict(cuenta=cuenta, debe=debe, haber=haber)
    d.update(extra)
    return d


def propuesta(tipo, fecha, concepto, evento, lineas, evidencia="", **extra):
    """Arma una propuesta. `evento` = (tipo, origen, versión[, referencia]) o dict."""
    if not isinstance(evento, dict):
        ev = list(evento) + [None] * 4
        evento = dict(tipo=ev[0], origen=ev[1], version=ev[2] if ev[2] is not None else 1, referencia=ev[3] or "")
    d = dict(tipo=tipo, fecha=fecha, concepto=concepto, evento=evento, lineas=list(lineas), evidencia=evidencia)
    d.update(extra)
    return d


def _decimal_estricto(v):
    """Decimal exacto de lo que escribió la persona, o None si no es un número escrito de forma inequívoca.

    «1500,50» no es 150050: la coma sólo vale como separador de miles (1,500.50). Sin notación científica.
    """
    if isinstance(v, bool) or isinstance(v, float):
        return None
    if isinstance(v, int):
        return Decimal(v)
    if isinstance(v, Decimal):
        return v if v.is_finite() else None
    texto = str(v).strip()
    if not NUMERO_RE.match(texto):
        return None
    try:
        return Decimal(texto.replace(",", ""))
    except InvalidOperation:
        return None


def _canon_importe(v):
    if v is None or v == "":
        return None
    if isinstance(v, float):
        return f"float:{v!r}"
    d = _decimal_estricto(v)
    if d is None or abs(d) >= TOPE:
        return str(v)
    return f"{d:.2f}" if d == d.quantize(CENT) else format(d.normalize(), "f")


def _canon_texto(v):
    return None if v is None else str(v)


def canonica(p):
    """Forma canónica de la propuesta: lo mismo que la persona ve, siempre escrito igual. Nunca falla."""
    ev = p.get("evento") or {}
    if not isinstance(ev, dict):
        ev = propuesta("", "", "", ev, [])["evento"]
    fecha = p.get("fecha")
    return {
        "tipo": _canon_texto(p.get("tipo")),
        "fecha": fecha.isoformat() if isinstance(fecha, date) else _canon_texto(fecha),
        "concepto": _canon_texto(p.get("concepto")) or "",
        "evidencia": _canon_texto(p.get("evidencia")) or "",
        "fuente_id": p.get("fuente_id"),
        "revierte_a": p.get("revierte_a"),
        "evento": {"tipo": _canon_texto(ev.get("tipo")), "origen": _canon_texto(ev.get("origen")),
                   "version": str(ev.get("version", 1)), "referencia": _canon_texto(ev.get("referencia")) or ""},
        "lineas": [{
            "cuenta": _canon_texto(l.get("cuenta")),
            "debe": _canon_importe(l.get("debe")) or "0.00",
            "haber": _canon_importe(l.get("haber")) or "0.00",
            "concepto": _canon_texto(l.get("concepto")) or "",
            "tercero_id": l.get("tercero_id"),
            "documento": _canon_texto(l.get("documento")),
            "sucursal": _canon_texto(l.get("sucursal")) or None,
            "moneda": _canon_texto(l.get("moneda")) or "MXN",
            "importe_original": _canon_importe(l.get("importe_original")),
            "tipo_cambio": _canon_importe(l.get("tipo_cambio")),
            "tc_fuente": _canon_texto(l.get("tc_fuente")) or None,
        } for l in (p.get("lineas") or [])],
        "altas": [_con_opcionales({
            "tipo": _canon_texto(a.get("tipo")), "folio": _canon_texto(a.get("folio")), "tercero_id": a.get("tercero_id"),
            "cuenta": _canon_texto(a.get("cuenta")), "total": _canon_importe(a.get("total")),
            "moneda": _canon_texto(a.get("moneda")) or "MXN", "uuid_cfdi": _canon_texto(a.get("uuid_cfdi")),
        }, a, ("insoluto", "iva", "iva_pendiente"), ("vence", "metodo", "fecha")) for a in (p.get("altas") or [])],
        "aplicaciones": [_con_opcionales({
            "documento_id": a.get("documento_id"), "importe": _canon_importe(a.get("importe")),
            "tercero_id": a.get("tercero_id"), "mov_id": _canon_texto(a.get("mov_id")),
        }, a, ("iva",), ("clase", "uuid_cfdi")) for a in (p.get("aplicaciones") or [])],
    }


def _con_opcionales(base, origen, importes, textos):
    """Campos de F03A (IVA, vencimiento, clase…): entran a la huella sólo si vienen, para no cambiar las huellas ya publicadas."""
    for k in importes:
        if origen.get(k) not in (None, ""):
            base[k] = _canon_importe(origen.get(k))
    for k in textos:
        if origen.get(k) not in (None, ""):
            v = origen.get(k)
            base[k] = v.isoformat() if isinstance(v, date) else _canon_texto(v)
    return base


def iva_de_aplicacion(total, iva, insoluto, iva_pendiente, importe):
    """IVA que traslada (o acredita) una aplicación (DEC-41, RQ-41).

    Proporcional al importe sobre el total del documento; la aplicación que liquida el documento traslada el
    IVA remanente (nunca se recalcula por división) y ninguna excede lo que falta por trasladar.
    """
    if iva_pendiente <= 0 or importe <= 0 or total <= 0:
        return CERO
    if importe >= insoluto:
        return iva_pendiente
    return min((importe * iva / total).quantize(CENT, ROUND_HALF_UP), iva_pendiente)


def huella_propuesta(p):
    """SHA-256 de la forma canónica: la huella de lo que la persona vio al decidir (C12)."""
    texto = json.dumps(canonica(p), sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(texto.encode("utf8")).hexdigest()


def clave_idempotente(rfc, *partes):
    """Clave con su RFC dueño por delante (RQ-33): SNO2001019X1|PROVISION|<uuid>|1."""
    return "|".join([rfc] + [str(x) for x in partes])


# ── Lectura estricta de importes ────────────────────────────────────────────────────────────────────────
def _importe(v, donde, decimales=2, codigo="C07"):
    """Decimal exacto con a lo más `decimales`. Nunca float (regla 4)."""
    accion = "Corrige el importe y vuelve a revisar la póliza."
    if v is None or v == "":
        return CERO
    if isinstance(v, (float, bool)):
        raise Rechazo(codigo, f"Importe no decimal en {donde}: {v!r}. Los importes se capturan como decimales exactos.", accion)
    d = _decimal_estricto(v)
    if d is None:
        raise Rechazo(codigo, f"Importe ilegible en {donde}: «{str(v)[:40]}». Escríbelo con punto decimal, por ejemplo 1500.50.", accion)
    if abs(d) >= TOPE:
        raise Rechazo(codigo, f"El importe de {donde} es demasiado grande para registrarse.", accion)
    if d != d.quantize(Decimal(1).scaleb(-decimales)):
        raise Rechazo(codigo, f"El importe {d} de {donde} tiene más de {decimales} decimales.", accion)
    if d < 0:
        raise Rechazo(codigo, f"Importe negativo en {donde}: {fm(d)}.", "Usa el otro lado de la línea: un cargo negativo es un abono.")
    return d.quantize(Decimal(1).scaleb(-decimales))


def _fecha(v):
    if isinstance(v, date):
        return v
    try:
        return date.fromisoformat(str(v))
    except (TypeError, ValueError):
        raise Rechazo("C04", f"Fecha económica ilegible: «{v}».", "Captura la fecha como día/mes/año.")


def _ultimo_dia(d):
    return d.replace(day=calendar.monthrange(d.year, d.month)[1])


def _periodo_anterior(anio_mes):
    a, m = int(anio_mes[:4]), int(anio_mes[5:])
    return f"{a - 1}-12" if m == 1 else f"{a}-{m - 1:02d}"


# ══════════════════════════════════════════════════════════════════════════════════════════════════════
def contabilizar(p, *, clave_idem, huella_vista, rfc_ruta, periodo=None):
    """Publica UNA póliza a partir de UNA decisión humana. Devuelve `Resultado` o lanza `Rechazo`.

    p             propuesta vigente (dict)
    clave_idem    clave idempotente con el RFC dueño por delante (RQ-33)
    huella_vista  huella de la propuesta que la persona tuvo a la vista al decidir (C12)
    rfc_ruta      RFC de la ruta /e/<RFC>/…; debe coincidir con la empresa en contexto (C01)
    periodo       periodo de trabajo de la ruta (AAAA-MM); por omisión, el del contexto
    """
    ctx = actual()
    empresa = ctx.empresa
    periodo = periodo or ctx.periodo

    # ── C01 · usuario, rol y RFC autorizados; la empresa coincide con la de la ruta ──────────────────────
    rol = rol_vigente(ctx.usuario, empresa)            # consulta fresca: una revocación surte efecto de inmediato
    estado = Empresa.objects.filter(pk=empresa.pk).values_list("estado", flat=True).first()
    with connection.cursor() as c:
        c.execute("SELECT current_schema()")
        esquema = c.fetchone()[0]
    if (rol is None or rol != ctx.rol or not puede(rol, "contabilizar") or estado != "activa"
            or str(rfc_ruta or "").upper() != empresa.rfc or esquema != empresa.esquema):
        registrar("CONTABILIZAR_DENEGADO", {"rfc_ruta": str(rfc_ruta), "rol_contexto": ctx.rol, "rol_vigente": rol})
        raise Rechazo("C01", "No tienes permiso en esta empresa.", "Pide al socio que revise tu asignación.")

    # ── C02 (primera parte) · la clave idempotente pertenece a este RFC ───────────────────────────────────
    clave = str(clave_idem or "")
    dueno = clave.split("|", 1)[0]
    if "|" not in clave or len(clave) > 300 or not RFC_RE.match(dueno):
        raise Rechazo("C02", "La clave idempotente no indica a qué empresa pertenece.", "Recarga la pantalla y vuelve a validar.")
    if dueno != empresa.rfc:
        # No se consulta nada de la otra empresa: nunca se revela un folio ajeno (RQ-33).
        registrar("CONTABILIZAR_DENEGADO", {"motivo": "clave idempotente de otra empresa"})
        raise Rechazo("C02", "La clave pertenece a otra empresa.", "Recarga la pantalla de esta empresa y vuelve a validar.")

    with como_servicio_contable():
        # Orden único de candados: primero la cadena de la bitácora, después la clave, el periodo y las partidas.
        reservar_cadena()
        with connection.cursor() as c:
            # Dos envíos con la misma clave se atienden uno tras otro.
            c.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", [f"{empresa.esquema}|idem|{clave}"])
        # ── C02 (segunda parte) · si ya existe, devuelve el mismo folio sin efecto ───────────────────────
        existente = Poliza.objects.filter(clave_idem=clave).first()
        if existente is not None:
            # C02 devuelve siempre el folio existente, sin efecto. Si lo enviado ahora no es lo que se publicó, se dice:
            # responder sólo «ya quedó» haría creer que la póliza distinta se registró (regla 7).
            identica = existente.huella_propuesta == huella_propuesta(p)
            registrar("POLIZA_REPETIDA", {"clave": clave, "folio": existente.folio, "poliza": existente.id, "mismo_contenido": identica})
            return Resultado(existente.folio, existente.id, False, existente.ejercicio, identica)
        return _publicar(p, ctx, rol, clave, huella_vista, periodo)


def _publicar(p, ctx, rol, clave, huella_vista, periodo_trabajo):
    empresa = ctx.empresa
    tipo = p.get("tipo")
    fecha = _fecha(p.get("fecha"))
    per = fecha.strftime("%Y-%m")
    dia = fecha.strftime("%d/%m")

    # La apertura se fecha dentro del periodo de inicio o el último día del mes anterior (saldos iniciales).
    apertura_previa = (tipo == "apertura" and bool(periodo_trabajo) and per == _periodo_anterior(periodo_trabajo)
                       and fecha == _ultimo_dia(fecha))
    fuera_del_periodo = bool(periodo_trabajo) and per != periodo_trabajo and not apertura_previa
    c04_fuera = Rechazo("C04", f"La fecha {dia} no pertenece a {nombre_periodo(periodo_trabajo or per, con_anio=False)}.",
                        f"Cambia la fecha o trabaja en {nombre_periodo(per)}.")

    # ── Bloqueo del periodo (RQ-40): cierre y validación se serializan por RFC y periodo ─────────────────
    with connection.cursor() as c:
        if apertura_previa:
            # El mes anterior al inicio sólo existe para recibir la apertura: nace marcado y no admite otra póliza.
            c.execute("INSERT INTO periodo (anio_mes, solo_apertura) VALUES (%s, true) ON CONFLICT (anio_mes) DO NOTHING", [per])
        c.execute("SELECT estado, solo_apertura FROM periodo WHERE anio_mes = %s FOR UPDATE", [per])
        fila = c.fetchone()
    if fila is None:
        if fuera_del_periodo:
            raise c04_fuera
        raise Rechazo("C04", f"La fecha {fecha:%d/%m/%Y} no pertenece a ningún periodo de la empresa.",
                      "Revisa la fecha o pide al contador abrir el periodo.")
    # ── C03 · periodo abierto y no bloqueado por un cierre en curso ──────────────────────────────────────
    if fila[0] == "cerrado":
        raise Rechazo("C03", f"{nombre_periodo(per).capitalize()} está cerrado. Solicita reapertura.",
                      "Pide al contador la reapertura o registra el documento en el periodo abierto.")
    if fila[0] != "abierto":
        raise Rechazo("C03", f"{nombre_periodo(per).capitalize()} está en proceso de cierre.",
                      "Espera a que el contador termine el cierre o solicita reapertura.")

    # ── C04 · fecha económica dentro del periodo y conforme a la regla de fecha de su tipo ───────────────
    if tipo not in PREFIJOS:
        raise Rechazo("C04", f"Tipo de póliza «{tipo}» no admitido.", "Elige diario, ingreso, egreso, apertura, ajuste, "
                                                                      "valuación, cierre u orden.")
    if fuera_del_periodo:
        raise c04_fuera
    if fila[1] and tipo != "apertura":
        raise Rechazo("C04", f"{nombre_periodo(per).capitalize()} es anterior al inicio de la contabilidad: sólo recibe la póliza "
                             f"de apertura con los saldos iniciales.",
                      "Fecha la póliza dentro del primer periodo de trabajo; los saldos anteriores entran por la apertura.")
    if tipo in FECHA_AL_CIERRE and fecha != _ultimo_dia(fecha):
        raise Rechazo("C04", f"Una póliza de {NOMBRES_TIPO[tipo].lower()} se fecha el último día del periodo "
                             f"({_ultimo_dia(fecha):%d/%m}), no el {dia}.", "Corrige la fecha.")

    # ── C05 · evento económico único: tipo de evento, UUID o movimiento, versión ─────────────────────────
    ev = canonica(p)["evento"]
    if not ev["tipo"] or not ev["origen"]:
        raise Rechazo("C05", "La propuesta no identifica su evento económico (tipo y origen).", "Regenera la propuesta.")
    previo = EventoEconomico.objects.filter(tipo=ev["tipo"], origen=ev["origen"], version=ev["version"]).select_related("poliza").first()
    if previo is not None:
        ref = ev["referencia"] or previo.referencia or ev["origen"]
        if ev["tipo"] == "PROVISION":
            raise Rechazo("C05", f"{ref} ya tiene provisión: {previo.poliza.folio}.", "Abre esa póliza; no se contabiliza dos veces.")
        raise Rechazo("C05", f"{ref} ya está contabilizado ({ev['tipo'].lower().replace('_', ' ')}): {previo.poliza.folio}.",
                      "Abre esa póliza; no se contabiliza dos veces.")
    ajena = (Propuesta.objects.filter(evento_tipo=ev["tipo"], evento_origen=ev["origen"], estado__in=PROPUESTAS_VIVAS)
             .exclude(clave_idem=clave).first())
    if ajena is not None:
        raise Rechazo("C05", f"{ajena.referencia} ya tiene una propuesta preparada (v{ajena.version}): se valida desde su ficha.",
                      "Abre «Por validar» y decide ahí esa póliza.")
    if tipo == "apertura":
        otra = Poliza.objects.filter(tipo="apertura", contrapartida__isnull=True, revierte_a__isnull=True).first()
        if otra is not None:
            raise Rechazo("C05", f"La empresa ya tiene apertura: {otra.folio}.", "Los ajustes a saldos iniciales los hace el contador.")

    # ── C06 · cuentas vigentes, afectables y con rubro (o pendiente de mapeo permitido) ──────────────────
    crudas = p.get("lineas") or []
    codigos = []

    def _lo_que_falta():
        # M06 · «Sin regla: no se puede validar sin cuenta». Si es una propuesta preparada a la que le falta algo, se dice
        # qué le falta (el renglón por clasificar, la factura que espera una nota) en lugar de «cuenta vacía» o «sin líneas».
        falta = Propuesta.objects.filter(clave_idem=clave).exclude(estado="obsoleta").exclude(pendiente="").order_by("-version").first()
        if falta is not None:
            raise Rechazo("C12", f"A la propuesta de {falta.referencia} le falta: {falta.pendiente}",
                          "Completa lo que falta; la propuesta se prepara de nuevo y entonces se valida.")
    if not crudas:
        _lo_que_falta()
    for l in crudas:
        try:
            codigos.append(normalizar_codigo(l.get("cuenta")))
        except ErrorCatalogo:
            if not l.get("cuenta"):
                _lo_que_falta()
            raise Rechazo("C06", f"La cuenta {l.get('cuenta') or '(vacía)'} no existe o es acumulativa.", "Elige una cuenta afectable con F3.")
    cuentas = {c.codigo: c for c in Cuenta.objects.filter(codigo__in=codigos)}
    de_tercero = {tr.subcuenta_id: tr for tr in TerceroRol.objects.filter(subcuenta_id__in=codigos).select_related("tercero")}
    for cod in codigos:
        cta = cuentas.get(cod)
        if cta is None or not cta.afectable:
            raise Rechazo("C06", f"La cuenta {cuenta_corta(cod)} no existe o es acumulativa.", "Elige una cuenta afectable con F3.")
        if cta.estado != "activa":
            raise Rechazo("C06", f"La cuenta {cod} está inactiva.", "Elige otra cuenta o pide al contador reactivarla.")
        if not cta.pendiente_mapeo and rubro_efectivo(cod) is None:
            raise Rechazo("C06", f"La cuenta {cod} no tiene rubro ni está registrada como pendiente de mapeo.",
                          "Pide al contador asignarle rubro en el mapa.")
    lineas = []
    for i, (l, cod) in enumerate(zip(crudas, codigos), start=1):
        tercero_id = l.get("tercero_id")
        tr = de_tercero.get(cod)
        if tr is not None:
            if tercero_id not in (None, tr.tercero_id):
                raise Rechazo("C06", f"La subcuenta {cod} pertenece a {tr.tercero.nombre}, no al tercero indicado en la línea {i}.",
                              "Corrige la cuenta o el tercero.")
            tercero_id = tr.tercero_id
        lineas.append(dict(renglon=i, cuenta=cod, tercero_id=tercero_id, documento=(str(l["documento"]).strip() or None)
                           if l.get("documento") is not None else None, sucursal=l.get("sucursal") or None,
                           concepto=str(l.get("concepto") or ""), moneda=str(l.get("moneda") or empresa.moneda_registro).upper(),
                           cruda=l))

    # ── C07 · importes decimales, un solo lado por línea, Σ debe = Σ haber ───────────────────────────────
    for l in lineas:
        l["debe"] = _importe(l["cruda"].get("debe"), f"el cargo de la línea {l['renglon']}")
        l["haber"] = _importe(l["cruda"].get("haber"), f"el abono de la línea {l['renglon']}")
        if (l["debe"] > 0) == (l["haber"] > 0):
            raise Rechazo("C07", f"La línea {l['renglon']} ({l['cuenta']}) debe llevar cargo o abono: uno solo y mayor que cero.",
                          "Corrige la línea.")
    if len(lineas) < 2:
        raise Rechazo("C07", "Una póliza necesita al menos un cargo y un abono.", "Agrega líneas con Ins.")
    cargos = sum((l["debe"] for l in lineas), CERO)
    abonos = sum((l["haber"] for l in lineas), CERO)
    if cargos != abonos:
        raise Rechazo("C07", f"Cargos {fm(cargos)} ≠ abonos {fm(abonos)} (diferencia {fm(abs(cargos - abonos))}).",
                      "Corrige los importes: sólo se valida con diferencia 0.00.")

    # ── C08 · moneda, tipo de cambio con fuente y equivalente = original × tipo, a dos decimales ─────────
    monedas = set(Moneda.objects.values_list("codigo", flat=True))
    for l in lineas:
        cr, n = l["cruda"], l["renglon"]
        if l["moneda"] not in monedas:
            raise Rechazo("C08", f"La moneda {l['moneda']} de la línea {n} no está dada de alta.", "Elige MXN o USD.")
        orig, tc, fuente = cr.get("importe_original"), cr.get("tipo_cambio"), cr.get("tc_fuente")
        moneda_cuenta = cuentas[l["cuenta"]].moneda
        if moneda_cuenta != empresa.moneda_registro and l["moneda"] != moneda_cuenta:
            raise Rechazo("C08", f"La cuenta {l['cuenta']} se lleva en {moneda_cuenta}: la línea {n} viene en {l['moneda']}.",
                          f"Captura la línea en {moneda_cuenta} con su importe original y su tipo de cambio.")
        if l["moneda"] == empresa.moneda_registro:
            if orig not in (None, "") or tc not in (None, "") or fuente:
                raise Rechazo("C08", f"La línea {n} está en {l['moneda']}: no lleva importe original ni tipo de cambio.", "Quítalos.")
            l.update(importe_original=None, tipo_cambio=None, tc_fuente=None)
            continue
        if orig in (None, "") or tc in (None, "") or not fuente:
            raise Rechazo("C08", f"Línea en {l['moneda']} sin tipo de cambio o sin fuente.",
                          "Captura el importe original, el tipo de cambio y su fuente (FIX, banco o pactado).")
        orig = _importe(orig, f"el importe original de la línea {n}", codigo="C08")
        tc = _importe(tc, f"el tipo de cambio de la línea {n}", decimales=6, codigo="C08")
        if fuente not in TC_FUENTES or tc <= 0 or orig <= 0:
            raise Rechazo("C08", f"Línea en {l['moneda']} sin tipo de cambio o sin fuente.",
                          "La fuente del tipo de cambio es FIX, banco o pactado.")
        equivalente = (orig * tc).quantize(CENT, ROUND_HALF_UP)
        if equivalente != l["debe"] + l["haber"]:
            raise Rechazo("C08", f"El equivalente de la línea {n} no cuadra: {l['moneda']} {fm(orig)} × {tc} = {fm(equivalente)}, "
                                 f"no {fm(l['debe'] + l['haber'])}.", "Corrige el importe o el tipo de cambio.")
        l.update(importe_original=orig, tipo_cambio=tc, tc_fuente=fuente)

    # ── C09 · sucursal y demás dimensiones válidas en su vigencia ────────────────────────────────────────
    sucursales = {s.codigo: s for s in Sucursal.objects.all()}
    for l in lineas:
        if l["sucursal"] is None:
            continue
        s = sucursales.get(str(l["sucursal"]).upper())
        if s is None or fecha < s.vigente_desde or (s.vigente_hasta is not None and fecha >= s.vigente_hasta):
            raise Rechazo("C09", f"La sucursal {l['sucursal']} no está vigente.", f"Elige una sucursal vigente al {fecha:%d/%m/%Y}.")
        l["sucursal"] = s.codigo

    # ── C10 · aplicaciones al mismo tercero, insoluto ≥ 0 y partida bloqueada durante la operación ───────
    altas = _validar_altas(p.get("altas") or [], lineas, cuentas)
    aplicaciones = _validar_aplicaciones(p.get("aplicaciones") or [], lineas)

    # ── C11 · aplicación idéntica al renglón del layout confirmado vigente (RQ-29) ───────────────────────
    _validar_contra_layout(aplicaciones)

    # ── C12 · decisión individual sobre la huella vigente, evidencia mínima y tipo permitido al rol ──────
    vigente = huella_propuesta(p)
    if not huella_vista:
        raise Rechazo("C12", "Falta la huella de la propuesta que revisaste.", "Abre la ficha de la póliza y valida desde ahí.")
    # Propuesta preparada (M06): sólo se valida su versión vigente. La fila queda bloqueada hasta el COMMIT.
    preparada = Propuesta.objects.select_for_update().filter(clave_idem=clave).order_by("-version").first()
    if huella_vista != vigente:
        vista = Propuesta.objects.filter(clave_idem=clave, hash=huella_vista).first()
        if preparada is not None and vista is not None and vista.version != preparada.version:
            raise Rechazo("C12", f"La propuesta v{preparada.version} difiere de la que viste (v{vista.version}). Recarga.",
                          "Recarga la ficha, revisa de nuevo y valida.")
        raise Rechazo("C12", "La propuesta cambió desde que la viste. Recarga.", "Recarga la ficha, revisa de nuevo y valida.")
    if preparada is not None:
        if preparada.hash != vigente:
            raise Rechazo("C12", "La propuesta cambió desde que la viste. Recarga.", "Recarga la ficha, revisa de nuevo y valida.")
        if preparada.estado == "obsoleta":
            raise Rechazo("C12", f"La propuesta de {preparada.referencia} está detenida: {preparada.motivo or 'su origen cambió.'}",
                          "Abre el documento y revisa por qué se detuvo.")
        if preparada.pendiente:
            raise Rechazo("C12", f"A la propuesta de {preparada.referencia} le falta: {preparada.pendiente}",
                          "Completa lo que falta; la propuesta se prepara de nuevo y entonces se valida.")
        if preparada.estado == "en_revision" and not puede(rol, "responder_aclaracion"):
            raise Rechazo("C12", f"{preparada.referencia} tiene una aclaración abierta: la responde el contador.",
                          "Espera la respuesta; la propuesta volverá a tu bandeja como «devuelta».")
    evidencia = str(p.get("evidencia") or "").strip()
    fuente_id = p.get("fuente_id")
    if fuente_id is not None and not FuenteArchivo.objects.filter(pk=fuente_id).exists():
        raise Rechazo("C12", "El original que respalda la póliza no existe en esta empresa.", "Sube el soporte en Originales.")
    if not evidencia and fuente_id is None:
        raise Rechazo("C12", "Falta la evidencia mínima de la póliza.", "Indica el soporte (XML, contrato, estado de cuenta, acta…).")
    if tipo in RESERVADOS and not puede(rol, "contabilizar_reservada"):
        raise Rechazo("C12", f"La póliza de {NOMBRES_TIPO[tipo].lower()} está reservada al contador.", "Pide al contador que la valide.")
    revierte = _validar_contrapartida(p.get("revierte_a"), lineas, rol, fecha)
    cartera_revertida = _cartera_de_la_contrapartida(revierte)
    if not str(p.get("concepto") or "").strip():
        raise Rechazo("C12", "Falta el concepto de la póliza.", "Describe la operación.")

    # ══ Todas pasan: póliza + líneas + efectos + bitácora, en la misma transacción ══════════════════════
    ejercicio = fecha.year
    with connection.cursor() as c:
        c.execute("INSERT INTO folio_consecutivo (ejercicio, tipo, ultimo) VALUES (%s, %s, %s) "
                  "ON CONFLICT (ejercicio, tipo) DO UPDATE SET ultimo = folio_consecutivo.ultimo + 1 RETURNING ultimo",
                  [ejercicio, tipo, 0 if tipo == "apertura" else 1])
        numero = c.fetchone()[0]
        folio = f"{PREFIJOS[tipo]}-{numero:02d}"
        c.execute("INSERT INTO poliza (clave_idem, tipo, folio, ejercicio, numero, periodo, fecha_economica, concepto, evidencia, "
                  "fuente_id, huella_propuesta, validado_por, validado_rol, revierte_a) "
                  "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id",
                  [clave, tipo, folio, ejercicio, numero, per, fecha, str(p["concepto"]).strip(), evidencia or f"original #{fuente_id}",
                   fuente_id, vigente, ctx.nombre_usuario, rol, revierte.id if revierte else None])
        poliza_id = c.fetchone()[0]
        c.executemany("INSERT INTO poliza_linea (poliza_id, renglon, cuenta, debe, haber, moneda, importe_original, tipo_cambio, "
                      "tc_fuente, sucursal, concepto, tercero_id, documento) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                      [[poliza_id, l["renglon"], l["cuenta"], l["debe"], l["haber"], l["moneda"], l["importe_original"], l["tipo_cambio"],
                        l["tc_fuente"], l["sucursal"], l["concepto"], l["tercero_id"], l["documento"]] for l in lineas])
        c.execute("INSERT INTO evento_economico (tipo, origen, version, referencia, poliza_id) VALUES (%s, %s, %s, %s, %s)",
                  [ev["tipo"], ev["origen"], ev["version"], ev["referencia"], poliza_id])
        for a in altas:
            c.execute("INSERT INTO documento_cartera (tipo, folio, uuid_cfdi, tercero_id, cuenta, moneda, total, insoluto, fecha, poliza_id, "
                      "iva, iva_pendiente, vence, metodo) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                      [a["tipo"], a["folio"], a["uuid_cfdi"], a["tercero_id"], a["cuenta"], a["moneda"], a["total"], a["insoluto"],
                       a["fecha"] or fecha, poliza_id, a["iva"], a["iva_pendiente"], a["vence"], a["metodo"]])
        for a in aplicaciones:
            c.execute("UPDATE documento_cartera SET insoluto = insoluto - %s, iva_pendiente = iva_pendiente - %s WHERE id = %s",
                      [a["importe"], a["iva"], a["documento_id"]])
            c.execute("INSERT INTO aplicacion (documento_id, poliza_id, importe, iva_trasladado, mov_id, layout_version, fecha_efecto, clase, uuid_cfdi) "
                      "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
                      [a["documento_id"], poliza_id, a["importe"], a["iva"], a["mov_id"], a.get("layout_version"), fecha, a["clase"], a["uuid_cfdi"]])
        # Contrapartida de una póliza con cartera: devuelve el saldo de lo que aplicó y deja en cero lo que dio de alta.
        for r in cartera_revertida:
            c.execute("UPDATE documento_cartera SET insoluto = insoluto - %s, iva_pendiente = iva_pendiente - %s WHERE id = %s",
                      [r["importe"], r["iva"], r["documento_id"]])
            c.execute("INSERT INTO aplicacion (documento_id, poliza_id, importe, iva_trasladado, fecha_efecto, clase, revierte_a) "
                      "VALUES (%s, %s, %s, %s, %s, %s, %s)",
                      [r["documento_id"], poliza_id, r["importe"], r["iva"], fecha, r["clase"], r["revierte_a"]])
        for l in lineas:
            c.execute("INSERT INTO saldo_cuenta (periodo, cuenta, apertura, debe, haber) VALUES (%s, %s, %s, %s, %s) "
                      "ON CONFLICT (periodo, cuenta, apertura) DO UPDATE SET debe = saldo_cuenta.debe + EXCLUDED.debe, "
                      "haber = saldo_cuenta.haber + EXCLUDED.haber", [per, l["cuenta"], tipo == "apertura", l["debe"], l["haber"]])
        if preparada is not None:
            # La propuesta queda validada en la misma transacción que su póliza: nunca una sin la otra.
            c.execute("UPDATE propuesta SET estado = 'validada', poliza_id = %s, decidida_por = %s, decidida_en = clock_timestamp(), error = '' "
                      "WHERE id = %s", [poliza_id, ctx.nombre_usuario, preparada.id])
        # RQ-19 · en cada validación: Σ saldos por documento = subcuenta de control del tercero. Si no, nada se publica.
        _verificar_control_de_cartera(c, lineas, altas, aplicaciones, cartera_revertida)
        # El disparador diferido de cuadre se ejecuta aquí, dentro de la transacción del servicio.
        c.execute("SET CONSTRAINTS ALL IMMEDIATE")
        c.execute("SET CONSTRAINTS ALL DEFERRED")
    registrar("POLIZA_CONTABILIZADA", {"folio": folio, "poliza": poliza_id, "tipo": tipo, "fecha": fecha.isoformat(), "clave": clave,
                                       "huella": vigente, "cargos": str(cargos), "abonos": str(abonos),
                                       "evento": [ev["tipo"], ev["origen"], ev["version"]],
                                       "revierte_a": revierte.folio if revierte else None,
                                       "documentos": [a["folio"] for a in altas],
                                       "propuesta": preparada.id if preparada is not None else None,
                                       "aplicaciones": [[a["folio"], str(a["importe"])] for a in aplicaciones]})
    return Resultado(folio, poliza_id, True, ejercicio)


# ── C10 ─────────────────────────────────────────────────────────────────────────────────────────────────
def _movido(lineas, cuenta, documento, lado):
    return sum((l[lado] for l in lineas if l["cuenta"] == cuenta and l["documento"] == documento), CERO)


def _validar_altas(crudas, lineas, cuentas):
    """Documentos de cartera que nacen con la póliza (la provisión crea el documento con saldo)."""
    altas = []
    for a in crudas:
        tipo, folio = a.get("tipo"), str(a.get("folio") or "").strip()
        if tipo not in TIPOS_DOCUMENTO or not folio:
            raise Rechazo("C10", "Documento de cartera mal definido: falta el folio o el tipo (CXC o CXP).", "Regenera la propuesta.")
        rol_doc, lado_alta = TIPOS_DOCUMENTO[tipo][:2]
        total = _importe(a.get("total"), f"el total del documento {folio}", codigo="C10")
        tercero = Tercero.objects.filter(pk=a.get("tercero_id")).first()
        try:
            cuenta = normalizar_codigo(a.get("cuenta"))
        except ErrorCatalogo:
            cuenta = None
        tr = TerceroRol.objects.filter(subcuenta_id=cuenta).first() if cuenta else None
        if tercero is None or tr is None or tr.tercero_id != tercero.id or tr.rol != rol_doc:
            raise Rechazo("C10", f"El documento {folio} no está ligado a la subcuenta de su tercero.",
                          "Da de alta al tercero con su rol y usa su subcuenta.")
        if total <= 0:
            raise Rechazo("C10", f"El documento {folio} debe tener un total mayor que cero.", "Regenera la propuesta.")
        if DocumentoCartera.objects.filter(tipo=tipo, tercero_id=tercero.id, folio=folio).exists():
            raise Rechazo("C10", f"El documento {folio} ya existe en la cartera de {tercero.nombre}.", "Abre el documento existente.")
        # F03A · un documento puede nacer con saldo menor a su total (apertura con parcialidades ya cobradas).
        insoluto = total if a.get("insoluto") in (None, "") else _importe(a.get("insoluto"), f"el saldo del documento {folio}", codigo="C10")
        if insoluto <= 0 or insoluto > total:
            raise Rechazo("C10", f"El saldo con que nace {folio} ({fm(insoluto)}) debe ser mayor que cero y no exceder su total ({fm(total)}).",
                          "Regenera la propuesta.")
        movido = _movido(lineas, cuenta, folio, lado_alta)
        if movido != insoluto:
            raise Rechazo("C10", f"El documento {folio} por {fm(insoluto)} no coincide con su línea en {cuenta}: {fm(movido)}.",
                          "El total del documento debe ser el importe de su línea en la cuenta de control.")
        iva = CERO if a.get("iva") in (None, "") else _importe(a.get("iva"), f"el IVA del documento {folio}", codigo="C10")
        iva_pendiente = (iva if insoluto == total else None) if a.get("iva_pendiente") in (None, "") else _importe(
            a.get("iva_pendiente"), f"el IVA pendiente del documento {folio}", codigo="C10")
        if iva < 0 or iva > total or iva_pendiente is None or iva_pendiente < 0 or iva_pendiente > iva:
            raise Rechazo("C10", f"El IVA del documento {folio} no es válido: debe estar entre cero y su total, y el pendiente no excede al IVA (RQ-41).",
                          "Regenera la propuesta.")
        metodo = str(a.get("metodo") or "").upper() or None
        if metodo not in (None, "PUE", "PPD"):
            raise Rechazo("C10", f"El método de pago de {folio} debe ser PUE o PPD.", "Regenera la propuesta.")
        altas.append(dict(tipo=tipo, folio=folio, tercero_id=tercero.id, cuenta=cuenta, total=total, insoluto=insoluto, iva=iva,
                          iva_pendiente=iva_pendiente, vence=_fecha_opcional(a.get("vence"), folio), fecha=_fecha_opcional(a.get("fecha"), folio),
                          metodo=metodo, moneda=str(a.get("moneda") or "MXN").upper(), uuid_cfdi=a.get("uuid_cfdi") or None))
    return altas


def _fecha_opcional(valor, folio):
    if valor in (None, ""):
        return None
    if isinstance(valor, date):
        return valor
    try:
        return date.fromisoformat(str(valor))
    except ValueError:
        raise Rechazo("C10", f"La fecha «{valor}» del documento {folio} no es válida.", "Regenera la propuesta.")


def _validar_aplicaciones(crudas, lineas):
    """Cobros y pagos aplicados a documentos: mismo tercero, insoluto ≥ 0, partida bloqueada (V-27)."""
    aplicaciones, pedido = [], {}
    for a in crudas:
        importe = _importe(a.get("importe"), "el importe aplicado", codigo="C10")
        if importe <= 0 or a.get("documento_id") is None:
            raise Rechazo("C10", "Aplicación mal definida: falta el documento o el importe.", "Regenera la propuesta.")
        iva = None if a.get("iva") in (None, "") else _importe(a.get("iva"), "el IVA de la aplicación", codigo="C10")
        aplicaciones.append(dict(documento_id=int(a["documento_id"]), importe=importe, tercero_id=a.get("tercero_id"),
                                 mov_id=(str(a["mov_id"]).strip() or None) if a.get("mov_id") is not None else None,
                                 clase=str(a.get("clase") or "").strip() or None, iva=iva, uuid_cfdi=a.get("uuid_cfdi") or None))
    # Bloqueo en orden estable: dos operadores sobre las mismas partidas nunca se traban entre sí.
    documentos = {}
    for doc_id in sorted({a["documento_id"] for a in aplicaciones}):
        d = DocumentoCartera.objects.select_for_update().filter(pk=doc_id).first()
        if d is None:
            raise Rechazo("C10", f"El documento {doc_id} no existe en la cartera de esta empresa.", "Regenera la propuesta.")
        documentos[doc_id] = d
    for a in aplicaciones:
        d = documentos[a["documento_id"]]
        a["folio"] = d.folio
        if a["tercero_id"] is not None and a["tercero_id"] != d.tercero_id:
            raise Rechazo("C10", f"{d.folio} pertenece a otro tercero.", "Aplica el movimiento a un documento del mismo tercero.")
        pedido[d.id] = pedido.get(d.id, CERO) + a["importe"]
        if d.insoluto - pedido[d.id] < 0:
            raise Rechazo("C10", f"Saldo {fm(d.insoluto - pedido[d.id] + a['importe'])} < {fm(a['importe'])}; partida {d.folio}.",
                          "El excedente se identifica como anticipo o saldo a favor, con soporte.")
    for d in documentos.values():
        lado = TIPOS_DOCUMENTO[d.tipo][2]
        if _movido(lineas, d.cuenta_id, d.folio, lado) != pedido[d.id]:
            raise Rechazo("C10", f"La aplicación a {d.folio} por {fm(pedido[d.id])} no coincide con su línea en {d.cuenta_id}.",
                          "El importe aplicado debe ser el de la línea de la cuenta de control.")
    _validar_iva_de_aplicaciones(aplicaciones, documentos, lineas)
    return aplicaciones


def _validar_iva_de_aplicaciones(aplicaciones, documentos, lineas):
    """F03A.3 · Cada aplicación lleva su clase y su IVA: proporcional, y el remanente en la que liquida (DEC-41, RQ-41)."""
    saldo = {d.id: d.insoluto for d in documentos.values()}
    pendiente = {d.id: d.iva_pendiente for d in documentos.values()}
    por_tipo = {}
    for a in aplicaciones:
        d = documentos[a["documento_id"]]
        clases = CLASES_APLICACION[d.tipo]
        a["clase"] = a["clase"] or clases[0]
        if a["clase"] not in clases:
            raise Rechazo("C10", f"Una aplicación de clase «{a['clase']}» no corresponde a {d.folio}.", "Regenera la propuesta.")
        esperado = iva_de_aplicacion(d.total, d.iva, saldo[d.id], pendiente[d.id], a["importe"])
        if a["iva"] is None:
            a["iva"] = esperado
        elif a["clase"] in ("cobro", "pago"):
            if a["iva"] != esperado:
                raise Rechazo("C10", f"IVA de la aplicación a {d.folio}: corresponde {fm(esperado)}, no {fm(a['iva'])} (DEC-41).",
                              "El IVA es proporcional al importe; la aplicación que liquida el documento traslada el remanente.")
        else:
            # Nota de crédito o anticipo aplicado: manda el IVA de su CFDI (RQ-41), sin exceder lo que falta del documento.
            if a["iva"] > pendiente[d.id]:
                raise Rechazo("C10", f"El IVA de la aplicación a {d.folio} ({fm(a['iva'])}) excede el IVA pendiente del documento "
                                     f"({fm(pendiente[d.id])}) (RQ-41).", "Aclara con el contador: parte del IVA ya se trasladó.")
            if a["importe"] == saldo[d.id] and a["iva"] != pendiente[d.id]:
                raise Rechazo("C10", f"La aplicación liquida {d.folio}: debe llevar el IVA remanente, {fm(pendiente[d.id])} (DEC-41).",
                              "Regenera la propuesta.")
        saldo[d.id] -= a["importe"]
        pendiente[d.id] -= a["iva"]
        if d.tipo in IVA_PENDIENTE:
            por_tipo[d.tipo] = por_tipo.get(d.tipo, CERO) + a["iva"]
    # El IVA que sale del submayor sale también del mayor: misma cifra en la cuenta de IVA pendiente.
    for tipo, total_iva in por_tipo.items():
        if total_iva == 0:
            continue
        funcion, lado = IVA_PENDIENTE[tipo]
        f = CuentaFuncion.objects.filter(funcion=funcion).first()
        if f is None:
            continue
        movido = sum((l[lado] for l in lineas if l["cuenta"] == f.cuenta_id), CERO)
        if movido != total_iva:
            raise Rechazo("C10", f"El IVA de las aplicaciones ({fm(total_iva)}) no coincide con el movimiento en {f.cuenta_id}: {fm(movido)} (DEC-41).",
                          "La póliza debe mover de la cuenta de IVA pendiente exactamente el IVA de sus aplicaciones.")
    # V-29 · RQ-28: la aplicación de un anticipo nunca va a devoluciones y descuentos (reduciría el ingreso dos veces).
    if any(a["clase"] == "anticipo" for a in aplicaciones):
        dev = CuentaFuncion.objects.filter(funcion="venta.devolucion").first()
        if dev is not None and any(l["cuenta"][:3] == dev.cuenta_id[:3] for l in lineas):
            raise Rechazo("C10", f"La aplicación de un anticipo no se registra contra devoluciones y descuentos ({dev.cuenta_id[:3]}): "
                                 "reduciría el ingreso dos veces (V-29).",
                          "Usa Anticipos de clientes y el IVA trasladado no cobrado, como en el CFDI de egreso de aplicación.")


def _cartera_de_la_contrapartida(original):
    """Efectos de cartera de una contrapartida: devuelve el saldo de las aplicaciones de la póliza original y deja en
    cero los documentos que esa póliza dio de alta (si nadie los ha aplicado). Todo con la fecha de la contrapartida."""
    if original is None:
        return []
    efectos = []
    apls = list(Aplicacion.objects.filter(poliza=original).exclude(clase="reversion").order_by("id"))
    altas = list(DocumentoCartera.objects.filter(poliza=original).order_by("id"))
    docs = {d.id: d for d in DocumentoCartera.objects.select_for_update().filter(
        pk__in=sorted({a.documento_id for a in apls} | {d.id for d in altas})).order_by("id")}
    for a in apls:
        d = docs[a.documento_id]
        if Aplicacion.objects.filter(revierte_a=a).exists():
            continue
        if a.clase == "cancelacion" or d.insoluto + a.importe > d.total:
            raise Rechazo("C10", f"La aplicación de {original.folio} a {d.folio} ya no se puede devolver: el documento cambió después.",
                          "Revisa el estado de cuenta del tercero y corrige con una póliza del contador.")
        efectos.append(dict(documento_id=d.id, folio=d.folio, importe=-a.importe, iva=-a.iva_trasladado, clase="reversion", revierte_a=a.id))
        d.insoluto += a.importe
    for d in altas:
        vivas = Aplicacion.objects.filter(documento=d).exclude(clase="reversion").exclude(reversiones__isnull=False).exclude(poliza=original)
        if d.insoluto != d.total or vivas.exists():
            raise Rechazo("C10", f"{d.folio} tiene aplicaciones vigentes (saldo {fm(d.insoluto)} de {fm(d.total)}): "
                                 f"{original.folio} no se revierte mientras existan.",
                          "Revierte primero sus cobros, pagos, notas o anticipos aplicados.")
        efectos.append(dict(documento_id=d.id, folio=d.folio, importe=d.insoluto, iva=d.iva_pendiente, clase="cancelacion", revierte_a=None))
    return efectos


def _verificar_control_de_cartera(c, lineas, altas, aplicaciones, revertidas):
    """RQ-19 · Σ saldos por documento = subcuenta de control por tercero, en la misma transacción que la póliza."""
    cuentas = sorted({l["cuenta"] for l in lineas})
    roles = {tr.subcuenta_id: tr.rol for tr in TerceroRol.objects.filter(subcuenta_id__in=cuentas)}
    signo = {rol: s for rol, _, _, s in TIPOS_DOCUMENTO.values()}
    for cuenta in cuentas:
        if roles.get(cuenta) not in signo:
            continue
        c.execute("SELECT coalesce(sum(debe - haber), 0) FROM saldo_cuenta WHERE cuenta = %s", [cuenta])
        mayor = c.fetchone()[0] * signo[roles[cuenta]]
        c.execute("SELECT coalesce(sum(insoluto), 0), count(*) FROM documento_cartera WHERE cuenta = %s", [cuenta])
        documentos, n = c.fetchone()
        if mayor != documentos:
            raise Rechazo("C10", f"La subcuenta {cuenta} quedaría en {fm(mayor)} y sus documentos suman {fm(documentos)} (RQ-19).",
                          "Cada movimiento en la subcuenta de un tercero nace con un documento o se aplica contra uno.")


# ── C11 ─────────────────────────────────────────────────────────────────────────────────────────────────
def _validar_contra_layout(aplicaciones):
    por_movimiento = {}
    for a in aplicaciones:
        if a["mov_id"]:
            por_movimiento.setdefault(a["mov_id"], []).append(a)
    for mov_id, apls in por_movimiento.items():
        # Sólo la versión mayor confirmada es vigente (V-46).
        lay = LayoutVersion.objects.filter(mov_id=mov_id, estado="confirmado").order_by("-version").first()
        if lay is None:
            raise Rechazo("C11", f"El movimiento {mov_id} no tiene layout confirmado.", "Confirma el layout antes de validar.")
        renglones = [(x.documento_id, x.importe, x.documento.folio) for x in lay.aplicaciones.select_related("documento")]
        if sorted((d, i) for d, i, _ in renglones) != sorted((a["documento_id"], a["importe"]) for a in apls):
            dice = " · ".join(f"{folio} por {fm(importe)}" for _, importe, folio in renglones)
            raise Rechazo("C11", f"No coincide con el layout v{lay.version}: {dice}.",
                          "Corrige la propuesta o solicita una nueva versión del layout.")
        for a in apls:
            a["layout_version"] = lay.version


# ── Contrapartida (A16): lo publicado no se edita; se corrige con una póliza enlazada ───────────────────
def _espejo(cuenta, debe, haber, moneda, original, tc):
    return (cuenta, f"{debe:.2f}", f"{haber:.2f}", moneda, "" if original is None else f"{original:.2f}", "" if tc is None else f"{tc:.6f}")


def _validar_contrapartida(revierte_a, lineas, rol, fecha):
    if revierte_a is None:
        return None
    original = Poliza.objects.filter(pk=revierte_a).first()
    if original is None:
        raise Rechazo("C12", "La póliza que se quiere revertir no existe en esta empresa.", "Abre la póliza desde el diario.")
    if not puede(rol, "contabilizar_reservada"):
        raise Rechazo("C12", f"La contrapartida de {original.folio} la aprueba el contador.", "Solicítala al contador.")
    if Poliza.objects.filter(revierte_a=original.id).exists():
        raise Rechazo("C05", f"{original.folio} ya fue revertida.", "Abre su contrapartida en el diario.")
    if original.revierte_a_id is not None:
        raise Rechazo("C12", f"{original.folio} es una contrapartida: no se revierte.",
                      "Si la operación original sí procede, regístrala de nuevo como póliza nueva.")
    if fecha < original.fecha_economica:
        raise Rechazo("C04", f"La contrapartida de {original.folio} no puede fecharse antes que ella ({original.fecha_economica:%d/%m/%Y}).",
                      "Corrige la fecha.")
    # Espejo completo: cuenta, lados invertidos, moneda, importe original y tipo de cambio (misma valuación que la original).
    espejo = sorted(_espejo(l.cuenta_id, l.haber, l.debe, l.moneda, l.importe_original, l.tipo_cambio)
                    for l in PolizaLinea.objects.filter(poliza=original))
    if sorted(_espejo(l["cuenta"], l["debe"], l["haber"], l["moneda"], l["importe_original"], l["tipo_cambio"]) for l in lineas) != espejo:
        raise Rechazo("C12", f"La contrapartida debe ser el espejo exacto de {original.folio}.", "Genera la contrapartida desde la póliza.")
    return original


def proponer_contrapartida(poliza, fecha, motivo):
    """Propuesta espejo de una póliza publicada. La valida el contador con contabilizar()."""
    lineas = [linea(l.cuenta_id, debe=l.haber, haber=l.debe, concepto=l.concepto, sucursal=l.sucursal, moneda=l.moneda,
                    importe_original=l.importe_original, tipo_cambio=l.tipo_cambio, tc_fuente=l.tc_fuente, documento=l.documento)
              for l in PolizaLinea.objects.filter(poliza=poliza)]
    return propuesta(poliza.tipo, fecha, f"Contrapartida de {poliza.folio}: {motivo}".strip(),
                     ("REVERSION", str(poliza.id), 1, poliza.folio), lineas, evidencia=motivo, revierte_a=poliza.id)
