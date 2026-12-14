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
from types import SimpleNamespace
import re
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from django.db import connection
from django.db.models import Q

from despacho.bitacora import registrar, reservar_cadena
from despacho.contexto import actual, como_servicio_contable
from despacho.esquemas import RFC_RE
from despacho.models import Empresa
from despacho.permisos import puede, rol_vigente

from .catalogo import ErrorCatalogo, normalizar_codigo, rubro_efectivo
from .models import (ActaApertura, Activo, ActivoBaja, Aplicacion, Cuenta, CuentaFuncion, Depreciacion, DocumentoCartera, EventoEconomico, FuenteArchivo,
                     LayoutVersion, Moneda, MovimientoBancario, PartidaTransito, Periodo, Poliza, PolizaLinea, Propuesta, Rectificacion,
                     Sucursal, Tercero, TerceroRol, TipoCambio, Valuacion)

CENT = Decimal("0.01")
CERO = Decimal("0.00")

# Tipo de póliza → prefijo del folio. Folio consecutivo por tipo y ejercicio; la apertura es la póliza 00.
PREFIJOS = {"diario": "D", "ingreso": "I", "egreso": "E", "apertura": "AP", "ajuste": "AJ", "valuacion": "VA",
            "cierre": "CI", "orden": "OR"}
NOMBRES_TIPO = {"diario": "Diario", "ingreso": "Ingreso", "egreso": "Egreso", "apertura": "Apertura", "ajuste": "Ajuste",
                "valuacion": "Valuación", "cierre": "Cierre", "orden": "Orden"}
RESERVADOS = ("ajuste", "valuacion", "cierre")          # C12 · los valida el contador
FECHA_AL_CIERRE = ("valuacion", "cierre")               # C04 · regla de fecha del tipo: último día del periodo
TC_FUENTES = ("FIX", "banco", "pactado", "libros")      # RQ-35 · «libros»: la línea sale a su valor en libros (F04FX)
SEIS = Decimal("0.000001")
PROPUESTAS_VIVAS = ("preparada", "en_revision", "devuelta")
# F03A · Documento de cartera → (rol de la subcuenta de control, lado en que nace, lado en que se aplica, signo del saldo en el mayor).
TIPOS_DOCUMENTO = {"CXC": ("cliente", "debe", "haber", 1), "CXP": ("proveedor", "haber", "debe", -1),
                   "ANT_C": ("anticipo_cliente", "haber", "debe", -1)}
# F04 · DEC-25: «cheque» liquida el documento al entregarlo y deja su IVA en tránsito; «iva_cheque» lo acredita cuando el banco lo refleja.
CLASES_APLICACION = {"CXC": ("cobro", "nota", "anticipo"), "CXP": ("pago", "nota", "cheque", "iva_cheque"), "ANT_C": ("anticipo",)}
CON_LAYOUT = ("cobro", "pago", "cheque")                # aplicaciones que gobierna el layout confirmado (RQ-29)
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
    forma = {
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
        }, a, ("insoluto", "iva", "iva_pendiente", "total_original"), ("vence", "metodo", "fecha")) for a in (p.get("altas") or [])],
        "aplicaciones": [_con_opcionales({
            "documento_id": a.get("documento_id"), "importe": _canon_importe(a.get("importe")),
            "tercero_id": a.get("tercero_id"), "mov_id": _canon_texto(a.get("mov_id")),
        }, a, ("iva", "importe_original"), ("clase", "uuid_cfdi", "alta")) for a in (p.get("aplicaciones") or [])],
    }
    # F04 · rectificación con póliza (DEC-31): entra a la huella sólo si viene, para no cambiar las huellas ya publicadas.
    if p.get("rectificacion_id") is not None:
        forma["rectificacion_id"] = p.get("rectificacion_id")
        forma["devoluciones"] = [{"aplicacion_id": d.get("aplicacion_id")} for d in (p.get("devoluciones") or [])]
    # F04FX · valuación de cierre: qué partida, cuántas unidades, a qué tipo y con qué diferencia.
    if p.get("valuaciones"):
        forma["valuaciones"] = [{"documento_id": v.get("documento_id"), "cuenta": _canon_texto(v.get("cuenta")),
                                 "unidades": _canon_importe(v.get("unidades")), "tipo_cambio": _canon_importe(v.get("tipo_cambio")),
                                 "diferencia": _canon_importe(v.get("diferencia"))} for v in p["valuaciones"]]
    # F06A · cuota de depreciación (activo, mes e importe) y baja o venta de un activo: entran a la huella sólo si vienen.
    if p.get("depreciaciones"):
        forma["depreciaciones"] = [{"activo_id": d.get("activo_id"), "mes": _canon_texto(d.get("mes")),
                                    "importe": _canon_importe(d.get("importe"))} for d in p["depreciaciones"]]
    if p.get("baja_activo"):
        b = p["baja_activo"]
        forma["baja_activo"] = {"activo_id": b.get("activo_id"), "clase": _canon_texto(b.get("clase")),
                                "precio": _canon_importe(b.get("precio")) or "0.00", "motivo": _canon_texto(b.get("motivo")) or ""}
    # F07 · §10.7 opción B: la póliza de un documento tardío, registrada en el periodo abierto, dice a qué periodo cerrado afectó.
    if p.get("afecta_periodo"):
        a = p["afecta_periodo"] if isinstance(p["afecta_periodo"], dict) else {"periodo": p["afecta_periodo"]}
        forma["afecta_periodo"] = {"periodo": _canon_texto(a.get("periodo")), "motivo": _canon_texto(a.get("motivo")) or "",
                                   "reapertura_id": a.get("reapertura_id")}
    return forma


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
    # Un mes abierto que nunca se cerró (quedó vacío) no recibe pólizas si uno posterior ya está cerrado: sus saldos son la
    # apertura de ese mes congelado. Sólo el mes reabierto con su solicitud firmada (M31) escribe detrás de un cierre.
    with connection.cursor() as c:
        c.execute("SELECT anio_mes FROM periodo WHERE anio_mes > %s AND estado = 'cerrado' ORDER BY anio_mes LIMIT 1", [per])
        posterior = c.fetchone()
        if posterior is not None:
            c.execute("SELECT 1 FROM reapertura WHERE periodo = %s AND estado = 'reabierta'", [per])
            if c.fetchone() is None:
                raise Rechazo("C03", f"{nombre_periodo(posterior[0]).capitalize()} ya está cerrado y {nombre_periodo(per)} es anterior: "
                                     f"una póliza aquí cambiaría los saldos con los que ese mes abrió.",
                              f"Solicita la reapertura de {nombre_periodo(posterior[0])} o registra el documento en el periodo abierto.")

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
    # DEC-37 con reversión: la contrapartida de una valuación se fecha el día 1 del mes siguiente.
    reversion_dia_1 = tipo == "valuacion" and p.get("revierte_a") is not None and fecha.day == 1
    if tipo in FECHA_AL_CIERRE and fecha != _ultimo_dia(fecha) and not reversion_dia_1:
        raise Rechazo("C04", f"Una póliza de {NOMBRES_TIPO[tipo].lower()} se fecha el último día del periodo "
                             f"({_ultimo_dia(fecha):%d/%m}), no el {dia}.", "Corrige la fecha.")
    if tipo == "cierre" and fecha.month != 12:
        # El cierre traspasa el resultado del ejercicio a capital: va el 31 de diciembre del ejercicio que cierra. Fechado
        # en el ejercicio siguiente, la situación financiera mostraría como «por cerrar» un resultado ya cerrado.
        raise Rechazo("C04", f"La póliza de cierre se fecha el último día del ejercicio (31/12/{fecha.year - 1 if fecha.month < 12 else fecha.year}), "
                             f"no el {fecha:%d/%m/%Y}.",
                      "Fecha el cierre el 31 de diciembre del ejercicio que cierra; si ese periodo ya está cerrado, solicita su reapertura.")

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
        if otra is not None and p.get("revierte_a") == otra.id:
            # M1 (auditoría 4) · la apertura no se revierte: la empresa quedaría sin saldos iniciales y, si vino de CONTPAQi, sin forma
            # de migrarlos otra vez (los mismos documentos y el mismo evento ya existen). Antes se rechazaba con el texto de abajo.
            migrada = ActaApertura.objects.filter(poliza=otra).exists()
            raise Rechazo("C10" if migrada else "C05",
                          f"{otra.folio} es la apertura{' migrada de CONTPAQi con su acta firmada' if migrada else ' de la empresa'}: "
                          "no se revierte.",
                          "Los ajustes a saldos iniciales los hace el contador con una póliza de ajuste en el primer periodo.")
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

    # F3 · una línea en moneda extranjera con unidades y sin tipo de cambio no puede tener pesos: es C08 antes de mirar importes.
    for l in lineas:
        cr = l["cruda"]
        if (l["moneda"] != empresa.moneda_registro and cr.get("importe_original") not in (None, "")
                and (cr.get("tipo_cambio") in (None, "") or not cr.get("tc_fuente"))):
            raise Rechazo("C08", f"Línea en {l['moneda']} sin tipo de cambio o sin fuente.",
                          "Captura el importe original, el tipo de cambio y su fuente (FIX, banco o pactado).")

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
        if tipo == "valuacion" and moneda_cuenta != empresa.moneda_registro and orig in (None, "") and tc in (None, "") and not fuente:
            # F04FX · el ajuste de valuación mueve sólo pesos: las unidades de la partida no cambian.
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
        if fuente == "libros":
            # La partida sale a su valor en libros: el tipo es el implícito (pesos ÷ unidades), no uno publicado.
            implicito = ((l["debe"] + l["haber"]) / orig).quantize(SEIS, ROUND_HALF_UP)
            if tc != implicito:
                raise Rechazo("C08", f"La línea {n} sale a valor en libros: {l['moneda']} {fm(orig)} por {fm(l['debe'] + l['haber'])} "
                                     f"es un tipo de {implicito}, no {tc}.", "Regenera la propuesta.")
            l.update(importe_original=orig, tipo_cambio=tc, tc_fuente=fuente)
            continue
        equivalente = (orig * tc).quantize(CENT, ROUND_HALF_UP)
        if equivalente != l["debe"] + l["haber"]:
            raise Rechazo("C08", f"El equivalente de la línea {n} no cuadra: {l['moneda']} {fm(orig)} × {tc} = {fm(equivalente)}, "
                                 f"no {fm(l['debe'] + l['haber'])}.", "Corrige el importe o el tipo de cambio.")
        if fuente == "FIX" and p.get("revierte_a") is None:
            # RQ-35 · el tipo publicado vive en la tabla con su fuente, sus fechas y su finalidad: sin él, la propuesta espera.
            publicado = TipoCambio.objects.filter(moneda=l["moneda"], finalidad="contable", fecha=fecha, estado="vigente").first()
            if publicado is None:
                raise Rechazo("C08", f"Línea en {l['moneda']} sin tipo de cambio: no hay tipo contable registrado para el {fecha:%d/%m/%Y}.",
                              "El contador registra el tipo con su fuente y sus fechas (en día inhábil, el que corresponde usar).")
            if publicado.valor != tc:
                raise Rechazo("C08", f"El tipo de la línea {n} ({tc}) no es el registrado para el {fecha:%d/%m/%Y}: {publicado.valor} "
                                     f"({publicado.fuente}).", "Regenera la propuesta con el tipo registrado.")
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
    rect, devoluciones = _validar_rectificacion(p, rol)
    aplicaciones = _validar_aplicaciones(p.get("aplicaciones") or [], lineas, devoluciones, fecha, p.get("revierte_a") is not None, altas)
    combinada = _validar_pue_combinada(altas, aplicaciones, lineas, rect, p.get("revierte_a") is not None)
    valuaciones = _validar_valuaciones(p.get("valuaciones") or [], tipo, fecha, per, lineas, p.get("revierte_a") is not None)
    _exigir_sin_valuacion_posterior(lineas, fecha)
    depreciaciones = _validar_depreciaciones(p.get("depreciaciones") or [], tipo, fecha, per, lineas, rol, p.get("revierte_a") is not None)
    baja_activo = _validar_baja_activo(p.get("baja_activo"), tipo, fecha, lineas, cuentas, rol, p.get("revierte_a") is not None)
    afecta = _validar_afecta_periodo(p.get("afecta_periodo"), per, rol)

    # ── C11 · aplicación idéntica al renglón del layout confirmado vigente (RQ-29) y al original bancario (DEC-32) ──
    _validar_contra_layout(aplicaciones, lineas, rect, es_contrapartida=p.get("revierte_a") is not None)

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
    if ev["tipo"] == "COSTO_VENTAS" and not puede(rol, "contabilizar_reservada"):
        # F15.6 · el costo del periodo sale del reporte de almacén del cliente y de su cotejo contra el libro: lo decide el contador.
        raise Rechazo("C12", "La póliza de costo de ventas (reporte de almacén) la valida el contador.", "Pide al contador que la valide.")
    if combinada:
        from . import pue_combinada
        if not pue_combinada.puede_validar(rol, fecha):
            raise Rechazo("C12", "La propuesta combinada PUE (provisión y liquidación en una póliza) la valida el contador (DEC-38).",
                          "Pide al contador que la valide; él decide en «Parámetros» si la valida el auxiliar (pue_combinada.valida).")
    if tipo == "valuacion" and not valuaciones and p.get("revierte_a") is None:
        # DEC-37 · la valuación lleva su partida, sus unidades y el tipo de cierre registrado: no se captura a mano.
        raise Rechazo("C10", "Una póliza de valuación valúa una partida en moneda extranjera con su tipo de cierre: no se captura a mano.",
                      "Prepárala desde «Dólares · Valuación»; un ajuste distinto va como póliza de ajuste.")
    revierte = _validar_contrapartida(p.get("revierte_a"), lineas, rol, fecha)
    cartera_revertida = _cartera_de_la_contrapartida(revierte)
    valuaciones_revertidas = _valuaciones_de_la_contrapartida(revierte)
    depreciaciones_revertidas, bajas_revertidas = _activos_de_la_contrapartida(revierte)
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
        nacidos = {}
        for a in altas:
            c.execute("INSERT INTO documento_cartera (tipo, folio, uuid_cfdi, tercero_id, cuenta, moneda, total, insoluto, fecha, poliza_id, "
                      "iva, iva_pendiente, vence, metodo, total_original, insoluto_original) "
                      "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id",
                      [a["tipo"], a["folio"], a["uuid_cfdi"], a["tercero_id"], a["cuenta"], a["moneda"], a["total"], a["insoluto"],
                       a["fecha"] or fecha, poliza_id, a["iva"], a["iva_pendiente"], a["vence"], a["metodo"], a["total_original"],
                       a["total_original"]])
            nacidos[a["folio"]] = c.fetchone()[0]
        # F15.1 · DEC-38: la aplicación de la propuesta combinada liquida el documento que esta misma póliza acaba de dar de alta.
        for a in aplicaciones:
            if a.get("alta") is not None:
                a["documento_id"] = nacidos[a["alta"]]
        # F04 · rectificación con póliza: primero se devuelve lo que la aplicación anterior había tomado (DEC-31).
        for r in devoluciones:
            _escribir_aplicacion(c, r["documento_id"], poliza_id, -r["importe"], -r["iva"], fecha, "rectificacion", revierte_a=r["aplicacion_id"],
                                 rectificacion_id=rect.id)
        for a in aplicaciones:
            _escribir_aplicacion(c, a["documento_id"], poliza_id, a["importe"], a["iva"], fecha, a["clase"], mov_id=a["mov_id"],
                                 layout_version=a.get("layout_version"), uuid_cfdi=a["uuid_cfdi"], transito=a.get("transito", CERO),
                                 rectificacion_id=rect.id if rect is not None else None, original=a.get("original"))
        # Contrapartida de una póliza con cartera: devuelve el saldo de lo que aplicó y deja en cero lo que dio de alta.
        for r in cartera_revertida:
            _escribir_aplicacion(c, r["documento_id"], poliza_id, r["importe"], r["iva"], fecha, r["clase"], revierte_a=r["revierte_a"],
                                 transito=r.get("transito", CERO), original=r.get("original"))
        # F04FX · valuación de cierre: la partida queda a su valor valuado en la misma transacción que su póliza.
        for v in valuaciones:
            c.execute("INSERT INTO valuacion (periodo, fecha, documento_id, cuenta, moneda, unidades, valor_libros, tipo_cambio, tipo_cambio_id, "
                      "valor_valuado, diferencia, politica, poliza_id) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                      [per, fecha, v["documento_id"], v["cuenta"], v["moneda"], v["unidades"], v["valor_libros"], v["tipo_cambio"],
                       v["tipo_cambio_id"], v["valor_valuado"], v["diferencia"], v["politica"], poliza_id])
            if v["documento_id"] is not None:
                c.execute("UPDATE documento_cartera SET insoluto = insoluto + %s WHERE id = %s", [v["diferencia"], v["documento_id"]])
        # DEC-37 con reversión: la contrapartida devuelve la partida a su valor anterior y marca la valuación.
        for v in valuaciones_revertidas:
            if v.documento_id is not None:
                c.execute("UPDATE documento_cartera SET insoluto = insoluto - %s WHERE id = %s", [v.diferencia, v.documento_id])
            c.execute("UPDATE valuacion SET revertida_por = %s WHERE id = %s", [poliza_id, v.id])
        # F06A · la cuota del mes y la baja del activo nacen con su póliza; la contrapartida las marca revertidas (RQ-27).
        for d in depreciaciones:
            c.execute("INSERT INTO depreciacion (activo_id, mes, numero, importe, poliza_id) VALUES (%s, %s, %s, %s, %s)",
                      [d["activo_id"], per, d["numero"], d["importe"], poliza_id])
        if baja_activo is not None:
            c.execute("INSERT INTO activo_baja (activo_id, clase, fecha, costo, depreciacion_acumulada, valor_libros, precio, resultado, motivo, "
                      "poliza_id) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                      [baja_activo["activo_id"], baja_activo["clase"], fecha, baja_activo["costo"], baja_activo["acumulada"],
                       baja_activo["valor_libros"], baja_activo["precio"], baja_activo["resultado"], baja_activo["motivo"], poliza_id])
        # F07 · §10.7 opción B: el rótulo «afectó periodo anterior» nace con la póliza; el periodo cerrado no se toca.
        if afecta is not None:
            c.execute("INSERT INTO poliza_periodo_anterior (poliza_id, periodo, motivo, reapertura_id) VALUES (%s, %s, %s, %s)",
                      [poliza_id, afecta["periodo"], afecta["motivo"], afecta["reapertura_id"]])
        for d in depreciaciones_revertidas:
            c.execute("UPDATE depreciacion SET revertida_por = %s WHERE id = %s", [poliza_id, d.id])
        for b in bajas_revertidas:
            c.execute("UPDATE activo_baja SET revertida_por = %s WHERE id = %s", [poliza_id, b.id])
        if rect is not None:
            c.execute("UPDATE rectificacion SET estado = 'aprobada', aprobada_por = %s, aprobada_en = clock_timestamp(), motivo = %s, "
                      "huella = %s, poliza_ajuste_id = %s WHERE id = %s",
                      [ctx.nombre_usuario, str(p.get("evidencia") or "").strip(), vigente, poliza_id, rect.id])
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
        # F12 · M33: el pasivo de una nómina externa no queda pagado de más (una dispersión lo liquida una sola vez).
        _verificar_pasivo_de_nomina(c, lineas, tipo)
        # El disparador diferido de cuadre se ejecuta aquí, dentro de la transacción del servicio.
        c.execute("SET CONSTRAINTS ALL IMMEDIATE")
        c.execute("SET CONSTRAINTS ALL DEFERRED")
    registrar("POLIZA_CONTABILIZADA", {"folio": folio, "poliza": poliza_id, "tipo": tipo, "fecha": fecha.isoformat(), "clave": clave,
                                       "huella": vigente, "cargos": str(cargos), "abonos": str(abonos),
                                       "evento": [ev["tipo"], ev["origen"], ev["version"]],
                                       "revierte_a": revierte.folio if revierte else None,
                                       "documentos": [a["folio"] for a in altas],
                                       "propuesta": preparada.id if preparada is not None else None,
                                       "aplicaciones": [[a["folio"], str(a["importe"])] for a in aplicaciones],
                                       **({"valuaciones": [[v["referencia"], str(v["unidades"]), str(v["tipo_cambio"]), str(v["diferencia"])]
                                                           for v in valuaciones]} if valuaciones else {}),
                                       **({"valuaciones_revertidas": [v.id for v in valuaciones_revertidas]} if valuaciones_revertidas else {}),
                                       **({"depreciaciones": [[d["clave"], per, d["numero"], str(d["importe"])] for d in depreciaciones]}
                                          if depreciaciones else {}),
                                       **({"baja_activo": [baja_activo["clave"], baja_activo["clase"], str(baja_activo["valor_libros"]),
                                                           str(baja_activo["precio"]), str(baja_activo["resultado"])]}
                                          if baja_activo is not None else {}),
                                       **({"depreciaciones_revertidas": [d.id for d in depreciaciones_revertidas]}
                                          if depreciaciones_revertidas else {}),
                                       **({"bajas_revertidas": [b.id for b in bajas_revertidas]} if bajas_revertidas else {}),
                                       **({"afecta_periodo": [afecta["periodo"], afecta["motivo"]]} if afecta is not None else {})})
    if rect is not None:
        registrar("RECTIFICA_APLICACION", {"rectificacion": rect.id, "mov": rect.mov_id, "layout_anterior": rect.layout_anterior,
                                           "layout_nuevo": rect.layout_nuevo, "clase": "reclasificacion", "poliza": folio,
                                           "de": [[r["folio"], str(r["importe"])] for r in devoluciones],
                                           "a": [[a["folio"], str(a["importe"])] for a in aplicaciones], "huella": vigente})
    return Resultado(folio, poliza_id, True, ejercicio)


def _escribir_aplicacion(c, documento_id, poliza_id, importe, iva, fecha, clase, *, mov_id=None, layout_version=None, uuid_cfdi=None,
                         revierte_a=None, transito=CERO, rectificacion_id=None, original=None):
    """El saldo del documento y su renglón de aplicación cambian juntos. `transito` es el IVA que entra (+) o sale (−) de tránsito.
    `original` (F04FX) son las unidades que se liquidan de un documento en moneda extranjera; `importe` es su valor en libros."""
    c.execute("UPDATE documento_cartera SET insoluto = insoluto - %s, insoluto_original = insoluto_original - %s, "
              "iva_pendiente = iva_pendiente - %s, iva_en_transito = iva_en_transito + %s WHERE id = %s",
              [importe, original or CERO, iva, transito, documento_id])
    c.execute("INSERT INTO aplicacion (documento_id, poliza_id, importe, iva_trasladado, mov_id, layout_version, fecha_efecto, clase, uuid_cfdi, "
              "revierte_a, iva_transito, rectificacion_id, importe_original) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
              [documento_id, poliza_id, importe, iva, mov_id, layout_version, fecha, clase, uuid_cfdi, revierte_a, transito, rectificacion_id,
               original])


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
        # F04FX · un documento en moneda extranjera nace con sus unidades originales: las de su línea en la subcuenta.
        moneda = cuentas[cuenta].moneda
        total_original = None
        if moneda != actual().empresa.moneda_registro:
            total_original = _importe(a.get("total_original"), f"el importe original del documento {folio}", codigo="C10")
            unidades = sum((l["importe_original"] or CERO for l in lineas if l["cuenta"] == cuenta and l["documento"] == folio and l[lado_alta] > 0),
                           CERO)
            if total_original <= 0 or unidades != total_original or insoluto != total:
                raise Rechazo("C10", f"El documento {folio} en {moneda} nace por {moneda} {fm(total_original)} y su línea en {cuenta} trae "
                                     f"{moneda} {fm(unidades)}.", "Las unidades del documento son las de su línea en la subcuenta del tercero.")
        elif a.get("total_original") not in (None, ""):
            raise Rechazo("C10", f"El documento {folio} está en {moneda}: no lleva importe original.", "Regenera la propuesta.")
        if str(a.get("moneda") or moneda).upper() != moneda:
            raise Rechazo("C10", f"El documento {folio} dice {a.get('moneda')} y la subcuenta {cuenta} se lleva en {moneda}.",
                          "El documento va en la moneda de la subcuenta de su tercero.")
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
                          metodo=metodo, moneda=moneda, total_original=total_original, uuid_cfdi=a.get("uuid_cfdi") or None))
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


def valor_en_libros(insoluto, unidades, porcion):
    """Pesos en libros de la porción que se liquida de una partida en moneda extranjera (M34): proporcional a las
    unidades; la que liquida se lleva el remanente, de modo que nunca queda un centavo sin unidades."""
    if porcion >= unidades:
        return insoluto
    return (insoluto * porcion / unidades).quantize(CENT, ROUND_HALF_UP)


def _exigir_valuacion_previa(d, fecha):
    """DEC-37 · el mes siguiente parte del valor valuado: una partida que venía del mes anterior se liquida ya valuada."""
    inicio = fecha.replace(day=1)
    if d.fecha >= inicio:
        return
    anterior = _periodo_anterior(fecha.strftime("%Y-%m"))
    per = Periodo.objects.filter(anio_mes=anterior).first()
    cierre = _ultimo_dia(date.fromisoformat(anterior + "-01"))
    # Cuenta la valuación que seguía en pie al cierre: vigente, o revertida ya en el mes siguiente (reversión del día 1, DEC-37).
    en_pie = Valuacion.objects.filter(documento=d, periodo=anterior).filter(
        Q(revertida_por__isnull=True) | Q(revertida_por__fecha_economica__gt=cierre)).exists()
    if per is None or per.solo_apertura or en_pie:
        return
    tc = TipoCambio.objects.filter(moneda=d.moneda, finalidad="contable", fecha=cierre, estado="vigente").first()
    if tc is None:
        raise Rechazo("C08", f"{d.folio} viene de {nombre_periodo(anterior)} y no hay tipo de cierre de {d.moneda} registrado para el "
                             f"{cierre:%d/%m/%Y}.", "Registra el tipo de cierre y valúa la partida antes de liquidarla (DEC-37).")
    if (d.insoluto_original * tc.valor).quantize(CENT, ROUND_HALF_UP) != d.insoluto:
        raise Rechazo("C10", f"{d.folio} no se ha valuado al cierre de {nombre_periodo(anterior)}: {nombre_periodo(fecha.strftime('%Y-%m'))} "
                             "parte del valor valuado (DEC-37).", "El contador valida primero la valuación de cierre de esa partida.")


def _exigir_sin_valuacion_posterior(lineas, fecha):
    """DEC-37 · Una cuenta de efectivo en moneda extranjera ya valuada a una fecha no recibe unidades con fecha igual o
    anterior: la valuación diría unidades que no eran. Primero se revierte la valuación y después se valúa de nuevo."""
    for cuenta in sorted({l["cuenta"] for l in lineas if l["importe_original"] is not None}):
        v = (Valuacion.objects.filter(documento__isnull=True, cuenta_id=cuenta, revertida_por__isnull=True, fecha__gte=fecha)
             .select_related("poliza").order_by("-fecha").first())
        if v is not None:
            raise Rechazo("C10", f"{cuenta} ya está valuada al {v.fecha:%d/%m/%Y} ({v.poliza.folio}): un movimiento fechado el "
                                 f"{fecha:%d/%m/%Y} cambiaría las unidades que se valuaron.",
                          "Pide al contador revertir esa valuación; después de validar el movimiento se valúa de nuevo.")


def _validar_aplicaciones(crudas, lineas, devoluciones=(), fecha=None, es_contrapartida=False, altas=()):
    """Cobros y pagos aplicados a documentos: mismo tercero, insoluto ≥ 0, partida bloqueada (V-27).

    F15.1 · DEC-38: una aplicación con «alta» liquida el documento que esta misma póliza da de alta (propuesta combinada PUE):
    se valida contra lo que la póliza declara de ese documento, con las mismas reglas que un documento que ya existe."""
    aplicaciones, pedido = [], {}
    nacen = {x["folio"]: x for x in altas}
    for a in crudas:
        importe = _importe(a.get("importe"), "el importe aplicado", codigo="C10")
        clase = str(a.get("clase") or "").strip() or None
        alta = str(a.get("alta") or "").strip() or None
        # Sólo el IVA de un cheque que el banco ya reflejó se aplica sin importe (DEC-25): el documento se liquidó al entregarlo.
        if (importe <= 0 and clase != "iva_cheque") or (importe != 0 and clase == "iva_cheque") or (a.get("documento_id") is None and alta is None):
            raise Rechazo("C10", "Aplicación mal definida: falta el documento o el importe.", "Regenera la propuesta.")
        if alta is not None and (a.get("documento_id") is not None or alta not in nacen or es_contrapartida):
            raise Rechazo("C10", f"La aplicación nombra el documento {alta}, que esta póliza no da de alta.", "Regenera la propuesta.")
        iva = None if a.get("iva") in (None, "") else _importe(a.get("iva"), "el IVA de la aplicación", codigo="C10")
        original = (None if a.get("importe_original") in (None, "")
                    else _importe(a.get("importe_original"), "el importe original de la aplicación", codigo="C10"))
        aplicaciones.append(dict(documento_id=int(a["documento_id"]) if alta is None else f"alta:{alta}", importe=importe,
                                 tercero_id=a.get("tercero_id"), original=original,
                                 mov_id=(str(a["mov_id"]).strip() or None) if a.get("mov_id") is not None else None,
                                 clase=clase, iva=iva, uuid_cfdi=a.get("uuid_cfdi") or None, alta=alta))
    # Bloqueo en orden estable: dos operadores sobre las mismas partidas nunca se traban entre sí.
    documentos = {}
    for doc_id in sorted({a["documento_id"] for a in aplicaciones if a["alta"] is None} | {r["documento_id"] for r in devoluciones}):
        d = DocumentoCartera.objects.select_for_update().filter(pk=doc_id).first()
        if d is None:
            raise Rechazo("C10", f"El documento {doc_id} no existe en la cartera de esta empresa.", "Regenera la propuesta.")
        documentos[doc_id] = d
    for a in aplicaciones:
        if a["alta"] is not None and a["documento_id"] not in documentos:
            x = nacen[a["alta"]]
            documentos[a["documento_id"]] = SimpleNamespace(
                id=a["documento_id"], tipo=x["tipo"], folio=x["folio"], tercero_id=x["tercero_id"], cuenta_id=x["cuenta"], moneda=x["moneda"],
                total=x["total"], insoluto=x["insoluto"], iva=x["iva"], iva_pendiente=x["iva_pendiente"], iva_en_transito=CERO,
                total_original=x["total_original"], insoluto_original=x["total_original"], metodo=x["metodo"], uuid_cfdi=x["uuid_cfdi"])
        if a["alta"] is not None:
            a["uuid_alta"] = str(nacen[a["alta"]]["uuid_cfdi"] or "").lower()
    # F04 · rectificación con póliza: lo que la aplicación anterior tomó vuelve al documento antes de aplicar lo nuevo.
    devuelto = {}
    for r in devoluciones:
        d = documentos[r["documento_id"]]
        r["folio"] = d.folio
        devuelto[d.id] = devuelto.get(d.id, CERO) + r["importe"]
        d.insoluto += r["importe"]
        d.iva_pendiente += r["iva"]
        if d.insoluto > d.total:
            raise Rechazo("C10", f"Devolver {fm(r['importe'])} a {d.folio} dejaría su saldo por encima de su total.", "Revisa el estado de cuenta.")
    for d_id, importe in devuelto.items():
        d = documentos[d_id]
        if _movido(lineas, d.cuenta_id, d.folio, TIPOS_DOCUMENTO[d.tipo][1]) != importe:
            raise Rechazo("C10", f"La devolución a {d.folio} por {fm(importe)} no coincide con su línea en {d.cuenta_id}.",
                          "La póliza de reclasificación devuelve al documento exactamente lo que la aplicación anterior tomó.")
    for d in documentos.values():
        pedido.setdefault(d.id, CERO)
    pedido_o = {}
    for a in aplicaciones:
        d = documentos[a["documento_id"]]
        a["folio"] = d.folio
        if a["tercero_id"] is not None and a["tercero_id"] != d.tercero_id:
            raise Rechazo("C10", f"{d.folio} pertenece a otro tercero.", "Aplica el movimiento a un documento del mismo tercero.")
        if d.total_original is None:
            if a["original"] is not None:
                raise Rechazo("C10", f"{d.folio} está en pesos: su aplicación no lleva importe original.", "Regenera la propuesta.")
        else:
            # F04FX.2 · liquidación: salen las unidades y, con ellas, su valor en libros. Lo demás es resultado cambiario.
            if devoluciones or a["clase"] in ("cheque", "iva_cheque", "nota", "anticipo") or a["original"] is None or a["original"] <= 0:
                raise Rechazo("C10", f"{d.folio} está en {d.moneda}: se liquida con un cobro o un pago que diga cuántas unidades cubre.",
                              "Notas, anticipos, cheques y rectificaciones en moneda extranjera no están habilitados.")
            disponible = d.insoluto_original - pedido_o.get(d.id, CERO)
            if a["original"] > disponible:
                raise Rechazo("C10", f"Saldo {d.moneda} {fm(disponible)} < {fm(a['original'])}; partida {d.folio}.",
                              "El excedente se identifica como anticipo o saldo a favor, con soporte.")
            if fecha is not None and d.id not in pedido_o:
                _exigir_valuacion_previa(d, fecha)
                v = (Valuacion.objects.filter(documento=d, revertida_por__isnull=True, fecha__gte=fecha).select_related("poliza")
                     .order_by("-fecha").first())
                if v is not None:
                    raise Rechazo("C10", f"{d.folio} ya está valuada al {v.fecha:%d/%m/%Y} ({v.poliza.folio}): un movimiento fechado el "
                                         f"{fecha:%d/%m/%Y} cambiaría las unidades que se valuaron.",
                                  "Pide al contador revertir esa valuación; después de validar el movimiento se valúa de nuevo.")
            libros = valor_en_libros(d.insoluto - pedido[d.id], disponible, a["original"])
            if a["importe"] != libros:
                raise Rechazo("C10", f"{d.moneda} {fm(a['original'])} de {d.folio} valen {fm(libros)} en libros, no {fm(a['importe'])}.",
                              "La partida sale a su valor en libros; la diferencia contra lo pagado o cobrado es resultado cambiario (M34).")
            pedido_o[d.id] = pedido_o.get(d.id, CERO) + a["original"]
        pedido[d.id] = pedido.get(d.id, CERO) + a["importe"]
        if d.insoluto - pedido[d.id] < 0:
            raise Rechazo("C10", f"Saldo {fm(d.insoluto - pedido[d.id] + a['importe'])} < {fm(a['importe'])}; partida {d.folio}.",
                          "El excedente se identifica como anticipo o saldo a favor, con soporte.")
    for d in documentos.values():
        lado = TIPOS_DOCUMENTO[d.tipo][2]
        if _movido(lineas, d.cuenta_id, d.folio, lado) != pedido[d.id]:
            raise Rechazo("C10", f"La aplicación a {d.folio} por {fm(pedido[d.id])} no coincide con su línea en {d.cuenta_id}.",
                          "El importe aplicado debe ser el de la línea de la cuenta de control.")
    _validar_iva_de_aplicaciones(aplicaciones, documentos, lineas, sum((r["iva"] for r in devoluciones), CERO))
    if not es_contrapartida:
        # M34 · «libros» es la fuente de la línea que LIQUIDA una partida: sale con las unidades que dice su aplicación.
        unidades = {}
        for a in aplicaciones:
            if a["original"] is not None:
                d = documentos[a["documento_id"]]
                unidades[(d.cuenta_id, d.folio)] = unidades.get((d.cuenta_id, d.folio), CERO) + a["original"]
        en_lineas = {}
        for l in lineas:
            if l["tc_fuente"] == "libros":
                k = (l["cuenta"], l["documento"])
                if k not in unidades:
                    raise Rechazo("C08", f"La línea de {l['cuenta']} dice salir a valor en libros y no liquida ningún documento en moneda "
                                         "extranjera.", "«Libros» sólo lo usa la liquidación de una partida: captura FIX, banco o pactado.")
                en_lineas[k] = en_lineas.get(k, CERO) + l["importe_original"]
        for (cuenta, folio), u in unidades.items():
            if en_lineas.get((cuenta, folio), u) != u:
                moneda = next(d.moneda for d in documentos.values() if d.folio == folio and d.cuenta_id == cuenta)
                raise Rechazo("C10", f"La aplicación a {folio} cubre {moneda} {fm(u)} y su línea en {cuenta} dice "
                                     f"{moneda} {fm(en_lineas[(cuenta, folio)])}.", "Regenera la propuesta.")
    return aplicaciones


def _validar_iva_de_aplicaciones(aplicaciones, documentos, lineas, iva_devuelto=CERO):
    """F03A.3 · Cada aplicación lleva su clase y su IVA: proporcional, y el remanente en la que liquida (DEC-41, RQ-41)."""
    # F04FX · en un documento en moneda extranjera la proporción se mide en sus unidades; el IVA sigue en pesos históricos.
    saldo = {d.id: (d.insoluto if d.total_original is None else d.insoluto_original) for d in documentos.values()}
    # El IVA de un cheque en tránsito ya está comprometido: no lo traslada otra aplicación (DEC-25).
    pendiente = {d.id: d.iva_pendiente - d.iva_en_transito for d in documentos.values()}
    por_tipo = {}
    for a in aplicaciones:
        d = documentos[a["documento_id"]]
        clases = CLASES_APLICACION[d.tipo]
        a["clase"] = a["clase"] or clases[0]
        if a["clase"] not in clases:
            raise Rechazo("C10", f"Una aplicación de clase «{a['clase']}» no corresponde a {d.folio}.", "Regenera la propuesta.")
        if a["clase"] == "iva_cheque":
            cheque = (Aplicacion.objects.filter(documento=d, mov_id=a["mov_id"], clase="cheque", reversiones__isnull=True).first()
                      if a["mov_id"] else None)
            if cheque is None or Aplicacion.objects.filter(documento=d, mov_id=a["mov_id"], clase="iva_cheque", reversiones__isnull=True).exists():
                raise Rechazo("C10", f"{d.folio} no tiene IVA de un cheque en tránsito por acreditar ({a['mov_id'] or 'sin cheque'}).",
                              "El IVA de un cheque se acredita una sola vez, cuando el banco refleja su cobro (DEC-25).")
            if a["iva"] not in (None, cheque.iva_transito):
                raise Rechazo("C10", f"IVA del cheque {a['mov_id']} a {d.folio}: corresponde {fm(cheque.iva_transito)}, no {fm(a['iva'])} (DEC-25).",
                              "Regenera la propuesta.")
            a["iva"], a["transito"] = cheque.iva_transito, -cheque.iva_transito
            a["layout_version"] = cheque.layout_version      # el mismo layout del cheque: el renglón completa aquella aplicación
            por_tipo[d.tipo] = por_tipo.get(d.tipo, CERO) + a["iva"]
            continue
        base = a["importe"] if d.total_original is None else a["original"]
        esperado = iva_de_aplicacion(d.total if d.total_original is None else d.total_original, d.iva, saldo[d.id], pendiente[d.id], base)
        if a["clase"] == "cheque":
            if a["iva"] not in (None, CERO):
                raise Rechazo("C10", f"El cheque a {d.folio} no acredita IVA al entregarse: se acredita cuando el banco lo refleja (DEC-25).",
                              "Regenera la propuesta.")
            a["iva"], a["transito"] = CERO, esperado
            saldo[d.id] -= base
            pendiente[d.id] -= esperado
            continue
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
            if base == saldo[d.id] and a["iva"] != pendiente[d.id]:
                raise Rechazo("C10", f"La aplicación liquida {d.folio}: debe llevar el IVA remanente, {fm(pendiente[d.id])} (DEC-41).",
                              "Regenera la propuesta.")
        saldo[d.id] -= base
        pendiente[d.id] -= a["iva"]
        if d.tipo in IVA_PENDIENTE and a.get("alta") is None:
            # F15.1 · el IVA de la combinada no pasa por la cuenta de IVA pendiente: lo comprueba _validar_pue_combinada (DEC-38).
            por_tipo[d.tipo] = por_tipo.get(d.tipo, CERO) + a["iva"]
    # El IVA que sale del submayor sale también del mayor: misma cifra en la cuenta de IVA pendiente.
    if iva_devuelto and len(por_tipo) <= 1:
        # Rectificación: el IVA que la aplicación anterior había trasladado vuelve al pendiente; cuenta el neto.
        tipo = next(iter(por_tipo), None) or next((d.tipo for d in documentos.values() if d.tipo in IVA_PENDIENTE), None)
        if tipo is not None:
            por_tipo[tipo] = por_tipo.get(tipo, CERO) - iva_devuelto
    for tipo, total_iva in por_tipo.items():
        if total_iva == 0 and not iva_devuelto:
            continue
        funcion, lado = IVA_PENDIENTE[tipo]
        f = CuentaFuncion.objects.filter(funcion=funcion).first()
        if f is None:
            continue
        movido = sum((l[lado] for l in lineas if l["cuenta"] == f.cuenta_id), CERO)
        if iva_devuelto:
            movido -= sum((l["haber" if lado == "debe" else "debe"] for l in lineas if l["cuenta"] == f.cuenta_id), CERO)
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
    apls = list(Aplicacion.objects.filter(poliza=original).exclude(clase__in=("reversion", "rectificacion")).order_by("id"))
    if Rectificacion.objects.filter(poliza_ajuste=original).exists():
        raise Rechazo("C10", f"{original.folio} es la póliza de una rectificación aprobada: no se revierte.",
                      "Si el layout volvió a cambiar, confirma su nueva versión: la rectificación siguiente corrige el submayor.")
    altas = list(DocumentoCartera.objects.filter(poliza=original).order_by("id"))
    docs = {d.id: d for d in DocumentoCartera.objects.select_for_update().filter(
        pk__in=sorted({a.documento_id for a in apls} | {d.id for d in altas})).order_by("id")}
    for a in apls:
        d = docs[a.documento_id]
        if Aplicacion.objects.filter(revierte_a=a).exists():
            continue
        acreditado = (a.clase == "cheque" and Aplicacion.objects.filter(documento=d, mov_id=a.mov_id, clase="iva_cheque",
                                                                         reversiones__isnull=True).exists())
        if d.total_original is None:
            excede = d.insoluto + a.importe > d.total
        else:
            # F04FX · si la partida se valuó después de esta aplicación, su valor en libros ya no es el que salió.
            excede = (a.importe_original is None or d.insoluto_original + a.importe_original > d.total_original
                      or Valuacion.objects.filter(documento=d, fecha__gte=a.fecha_efecto, revertida_por__isnull=True).exists())
        if a.clase == "cancelacion" or excede or acreditado:
            raise Rechazo("C10", f"La aplicación de {original.folio} a {d.folio} ya no se puede devolver: el documento cambió después.",
                          "Revisa el estado de cuenta del tercero y corrige con una póliza del contador.")
        efectos.append(dict(documento_id=d.id, folio=d.folio, importe=-a.importe, iva=-a.iva_trasladado, clase="reversion", revierte_a=a.id,
                            transito=-a.iva_transito, original=-a.importe_original if a.importe_original is not None else None))
        d.insoluto += a.importe
        d.iva_pendiente += a.iva_trasladado            # F15.1 · la combinada da de alta y liquida el mismo documento
        if a.importe_original is not None:
            d.insoluto_original += a.importe_original
    for d in altas:
        vivas = (Aplicacion.objects.filter(documento=d).exclude(clase__in=("reversion", "rectificacion")).exclude(reversiones__isnull=False)
                 .exclude(poliza=original))
        valuado = d.total_original is not None and (d.insoluto_original != d.total_original
                                                    or Valuacion.objects.filter(documento=d, revertida_por__isnull=True).exists())
        if d.insoluto != d.total or vivas.exists() or valuado:
            fx = d.total_original is not None
            raise Rechazo("C10", f"{d.folio} tiene aplicaciones{' o valuaciones' if fx else ''} vigentes (saldo {fm(d.insoluto)} de {fm(d.total)}): "
                                 f"{original.folio} no se revierte mientras existan.",
                          "Revierte primero sus cobros, pagos, notas, anticipos aplicados o su valuación." if fx
                          else "Revierte primero sus cobros, pagos, notas o anticipos aplicados.")
        efectos.append(dict(documento_id=d.id, folio=d.folio, importe=d.insoluto, iva=d.iva_pendiente, clase="cancelacion", revierte_a=None,
                            original=d.insoluto_original))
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


def _verificar_pasivo_de_nomina(c, lineas, tipo="diario"):
    """F12 · M33 · «Una dispersión de 25,000 liquida el pasivo una sola vez»: tras escribir la póliza, el pasivo de cada
    nómina externa (su cuenta de función, por documento NOM-…) no puede quedar con más cargos que abonos.

    N2 (auditoría 4) · El control es por documento, así que ningún movimiento entra a esa cuenta sin la clave de una nómina
    registrada: un cargo «suelto» liquidaría el pasivo por fuera y la nómina seguiría apareciendo por dispersar (o se pagaría
    dos veces). La póliza de apertura trae saldos de antes del sistema y queda fuera."""
    c.execute("SELECT cuenta FROM cuenta_funcion WHERE funcion = 'nomina.por_pagar'")
    fila = c.fetchone()
    if fila is None:
        return
    propias = [l for l in lineas if l["cuenta"] == fila[0]]
    if not propias or tipo == "apertura":
        return
    for l in propias:
        clave = str(l["documento"] or "")
        if clave.startswith("NOM-"):
            c.execute("SELECT 1 FROM nomina_externa WHERE clave = %s", [clave])
        if not clave.startswith("NOM-") or c.fetchone() is None:
            raise Rechazo("C10", f"La cuenta {fila[0]} es el pasivo de las nóminas externas: cada movimiento lleva la clave de una nómina "
                                 f"registrada (NOM-…){' y «' + clave[:40] + '» no lo es' if clave else ''}.",
                          "Identifica el egreso como «Nómina» con su clave o aprueba la provisión desde «Nómina»; otro pasivo va a otra cuenta.")
    tocadas = sorted({(l["cuenta"], l["documento"]) for l in propias if l["debe"] > 0})
    for cuenta, clave in tocadas:
        c.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", [f"{actual().empresa.esquema}|nomina|{clave}"])
        c.execute("SELECT coalesce(sum(haber - debe), 0) FROM poliza_linea WHERE cuenta = %s AND documento = %s", [cuenta, clave])
        saldo = c.fetchone()[0]
        if saldo < 0:
            raise Rechazo("C10", f"La nómina {clave} quedaría pagada de más por {fm(-saldo)}: su pasivo ya se liquidó o es menor que este egreso.",
                          "Una dispersión liquida la nómina una sola vez. Revisa a qué nómina corresponde el movimiento.")


# ── F04FX.3 · Valuación de cierre (M34 · DEC-37 · B-26) ─────────────────────────────────────────────────
def unidades_y_libros(cuenta, hasta):
    """Unidades originales y pesos en libros de una cuenta en moneda extranjera a una fecha (debe − haber)."""
    with connection.cursor() as c:
        c.execute("SELECT coalesce(sum(CASE WHEN l.debe > 0 THEN l.importe_original ELSE -l.importe_original END), 0), "
                  "coalesce(sum(l.debe - l.haber), 0) FROM poliza_linea l JOIN poliza p ON p.id = l.poliza_id "
                  "WHERE l.cuenta = %s AND p.fecha_economica <= %s", [cuenta, hasta])
        return c.fetchone()


def _validar_valuaciones(crudas, tipo, fecha, per, lineas, es_contrapartida):
    """Cada partida monetaria en moneda extranjera queda a unidades × tipo de cierre; la diferencia va a resultados (NIF B-15).
    Única por partida y mes: repetirla no produce otra póliza. La reserva al contador la da el tipo «valuación» (C12)."""
    if not crudas:
        return []
    if tipo != "valuacion" or es_contrapartida:
        raise Rechazo("C10", "Sólo una póliza de valuación valúa partidas en moneda extranjera.", "Prepárala desde «Valuación».")
    from . import parametros
    registro = actual().empresa.moneda_registro
    politica = "con_reversion" if parametros.entero("valuacion.con_reversion", fecha) == 1 else "sin_reversion"
    resultado = {f.funcion: f.cuenta_id for f in CuentaFuncion.objects.filter(funcion__in=("cambiaria.perdida", "cambiaria.utilidad"))}
    if len(resultado) != 2:
        raise Rechazo("C10", "Faltan las cuentas de función del resultado cambiario (pérdida y utilidad).",
                      "El contador habilita la moneda extranjera de la empresa.")
    valuaciones, partidas = [], set()
    for v in crudas:
        unidades = _importe(v.get("unidades"), "las unidades de la valuación", codigo="C10")
        tc = _importe(v.get("tipo_cambio"), "el tipo de cierre", decimales=6, codigo="C08")
        dif = _decimal_estricto(v.get("diferencia")) if v.get("diferencia") not in (None, "") else None
        doc_id = v.get("documento_id")
        if doc_id is not None:
            d = DocumentoCartera.objects.select_for_update().filter(pk=doc_id if str(doc_id).isdigit() else 0).first()
            if d is None or d.total_original is None:
                raise Rechazo("C10", "La partida que se quiere valuar no es un documento en moneda extranjera de esta empresa.", "Regenera la propuesta.")
            cuenta, moneda, ref, signo = d.cuenta_id, d.moneda, d.folio, TIPOS_DOCUMENTO[d.tipo][3]
            u, libros = d.insoluto_original, d.insoluto
            if d.fecha > fecha or Aplicacion.objects.filter(documento=d, fecha_efecto__gt=fecha).exists():
                raise Rechazo("C10", f"{d.folio} tiene movimientos posteriores al {fecha:%d/%m/%Y}: ya no se valúa a esa fecha.",
                              "La valuación de cierre se valida antes de liquidar la partida en el mes siguiente (DEC-37).")
            repetida = Valuacion.objects.filter(documento=d, periodo=per, revertida_por__isnull=True).select_related("poliza").first()
            suyas = [l for l in lineas if l["cuenta"] == cuenta and l["documento"] == d.folio]
        else:
            try:
                cta = Cuenta.objects.filter(codigo=normalizar_codigo(v.get("cuenta"))).first()
            except ErrorCatalogo:
                cta = None
            if cta is None or cta.moneda == registro or not cta.afectable or TerceroRol.objects.filter(subcuenta=cta).exists():
                raise Rechazo("C10", "La cuenta que se quiere valuar no es una cuenta de efectivo en moneda extranjera.", "Regenera la propuesta.")
            cuenta, moneda, ref, signo = cta.codigo, cta.moneda, cta.codigo, 1 if cta.naturaleza == "deudora" else -1
            u, libros = (x * signo for x in unidades_y_libros(cuenta, fecha))
            repetida = Valuacion.objects.filter(documento__isnull=True, cuenta=cta, periodo=per, revertida_por__isnull=True).select_related("poliza").first()
            suyas = [l for l in lineas if l["cuenta"] == cuenta]
        if repetida is not None:
            raise Rechazo("C05", f"{ref} ya está valuada en {nombre_periodo(per)}: {repetida.poliza.folio}.",
                          "La valuación es única por partida y mes: repetirla no genera otra póliza.")
        if u <= 0 or unidades != u:
            raise Rechazo("C10", f"{ref} tiene {moneda} {fm(u)} al {fecha:%d/%m/%Y}; la valuación dice {moneda} {fm(unidades)}.",
                          "Recarga la valuación: la partida cambió.")
        publicado = TipoCambio.objects.filter(moneda=moneda, finalidad="contable", fecha=fecha, estado="vigente").first()
        if publicado is None or publicado.valor != tc:
            raise Rechazo("C08", f"El tipo de cierre de {moneda} al {fecha:%d/%m/%Y} "
                                 + ("no está registrado." if publicado is None else f"es {publicado.valor} ({publicado.fuente}), no {tc}."),
                          "El contador registra el tipo de cierre con su fuente y sus fechas (RQ-35).")
        valuado = (u * tc).quantize(CENT, ROUND_HALF_UP)
        if dif is None or dif != valuado - libros or dif == 0:
            raise Rechazo("C10", f"Valuación de {ref}: {moneda} {fm(u)} × {tc} = {fm(valuado)}; en libros {fm(libros)}; "
                                 f"la diferencia es {fm(valuado - libros)}.", "Recarga la valuación.")
        neto = sum((l["debe"] - l["haber"] for l in suyas), CERO)
        if neto != dif * signo or any(l["importe_original"] is not None for l in suyas):
            raise Rechazo("C10", f"La valuación de {ref} mueve {fm(dif)} en pesos en {cuenta}, sin unidades; la póliza trae {fm(neto * signo)}.",
                          "Regenera la propuesta.")
        partidas.add(cuenta)
        valuaciones.append(dict(documento_id=d.id if doc_id is not None else None, cuenta=cuenta, moneda=moneda, unidades=u, valor_libros=libros, tipo_cambio=tc,
                                tipo_cambio_id=publicado.id, valor_valuado=valuado, diferencia=dif, politica=politica, referencia=ref))
    for l in lineas:
        if l["cuenta"] not in partidas and l["cuenta"] not in resultado.values():
            raise Rechazo("C10", f"Una valuación sólo mueve la partida valuada y el resultado cambiario, no {l['cuenta']}.", "Regenera la propuesta.")
    return valuaciones


def _valuaciones_de_la_contrapartida(original):
    """DEC-37 con reversión: la contrapartida de una valuación devuelve la partida a su valor anterior, si nada la tocó después."""
    if original is None:
        return []
    vals = list(Valuacion.objects.select_for_update().filter(poliza=original, revertida_por__isnull=True).order_by("id"))
    for v in vals:
        if v.documento_id is None:
            continue
        d = DocumentoCartera.objects.select_for_update().get(pk=v.documento_id)
        if (d.insoluto, d.insoluto_original) != (v.valor_valuado, v.unidades) or Aplicacion.objects.filter(documento=d, fecha_efecto__gt=v.fecha).exists():
            raise Rechazo("C10", f"{d.folio} cambió después de su valuación: {original.folio} ya no se revierte.",
                          "La reversión de la valuación se registra el día 1, antes de liquidar la partida.")
    return vals


# ── F06A · activos fijos: la cuota del mes y la baja nacen con su póliza ─────────────────────────────────
def _validar_depreciaciones(crudas, tipo, fecha, per, lineas, rol, es_contrapartida):
    """RQ-27 · una cuota por activo y mes. La propuesta trae el activo, el mes y el importe; aquí se comprueba contra el
    plan de la ficha (línea recta; el último mes absorbe el residual de centavos) y contra las líneas de la póliza."""
    if not crudas:
        return []
    from . import activos
    if tipo != "diario" or es_contrapartida:
        raise Rechazo("C10", "La cuota de depreciación va en una póliza de diario propia.", "Prepárala desde «Activos».")
    if not puede(rol, "validar_depreciacion"):
        raise Rechazo("C12", "La cuota de depreciación la valida el contador.", "Pide al contador que la valide desde «Activos».")
    if len(crudas) != 1:
        raise Rechazo("C10", "Cada cuota de depreciación es una póliza: una por activo y mes.", "Valida las cuotas una por una desde «Activos».")
    if fecha != _ultimo_dia(fecha):
        raise Rechazo("C04", f"La cuota de {nombre_periodo(per)} se fecha el último día del periodo ({_ultimo_dia(fecha):%d/%m}), "
                             f"no el {fecha:%d/%m}.", "Corrige la fecha.")
    d = crudas[0]
    aid = d.get("activo_id")
    a = Activo.objects.filter(pk=aid if str(aid).isdigit() else 0).first()
    if a is None or a.estado != "confirmado":
        raise Rechazo("C10", "El activo de la cuota no existe o su ficha está anulada.", "Regenera la propuesta desde «Activos».")
    if str(d.get("mes") or "") != per:
        raise Rechazo("C04", f"La cuota es de {d.get('mes')}, pero la póliza se fecha en {nombre_periodo(per)}.", "Regenera la propuesta.")
    repetida = Depreciacion.objects.filter(activo=a, mes=per, revertida_por__isnull=True).select_related("poliza").first()
    if repetida is not None:
        raise Rechazo("C05", f"{a.clave} ya tiene la cuota de {nombre_periodo(per)}: {repetida.poliza.folio}.",
                      "La cuota es única por activo y mes (RQ-27): repetirla no genera otra póliza.")
    baja = ActivoBaja.objects.filter(activo=a, revertida_por__isnull=True).first()
    if baja is not None:
        raise Rechazo("C10", f"{a.clave} se dio de baja el {baja.fecha:%d/%m/%Y}: ya no se deprecia.", "Revisa la ficha del activo.")
    cuota = activos.cuota_de(a, per)
    importe = _importe(d.get("importe"), "el importe de la cuota", codigo="C10")
    if cuota is None:
        raise Rechazo("C10", f"A {a.clave} no le corresponde cuota en {nombre_periodo(per)}.", "Revisa la tabla de depreciación de la ficha.")
    if importe != cuota.importe:
        raise Rechazo("C10", f"La cuota {cuota.numero} de {cuota.total} de {a.clave} es {fm(cuota.importe)}, no {fm(importe)}.",
                      "Regenera la propuesta: la ficha o una mejora cambiaron.")
    esperado = sorted([(a.cuenta_gasto_id, importe, CERO), (a.cuenta_depreciacion_id, CERO, importe)])
    if sorted((l["cuenta"], l["debe"], l["haber"]) for l in lineas) != esperado:
        raise Rechazo("C10", f"La cuota de {a.clave} carga {fm(importe)} a {a.cuenta_gasto_id} y lo abona a {a.cuenta_depreciacion_id}; "
                             "la póliza trae otra cosa.", "Regenera la propuesta desde «Activos».")
    return [dict(activo_id=a.id, clave=a.clave, numero=cuota.numero, importe=importe)]


def _validar_baja_activo(cruda, tipo, fecha, lineas, cuentas, rol, es_contrapartida):
    """Baja o venta: sale el costo y la depreciación acumulada; el resultado es precio − valor en libros (M26). No mueve
    efectivo: la venta queda por cobrar en una cuenta de inversión y el cobro se identifica después en Bancos."""
    if not cruda:
        return None
    from . import activos
    if tipo != "diario" or es_contrapartida:
        raise Rechazo("C10", "La baja de un activo va en una póliza de diario propia.", "Prepárala desde la ficha del activo.")
    if not puede(rol, "validar_depreciacion"):
        raise Rechazo("C12", "La baja o venta de un activo la valida el contador.", "Pide al contador que la valide desde la ficha.")
    aid = cruda.get("activo_id")
    a = Activo.objects.filter(pk=aid if str(aid).isdigit() else 0).first()
    if a is None or a.estado != "confirmado":
        raise Rechazo("C10", "El activo de la baja no existe o su ficha está anulada.", "Regenera la propuesta desde «Activos».")
    clase, motivo = str(cruda.get("clase") or ""), str(cruda.get("motivo") or "").strip()
    if clase not in ("baja", "venta") or not motivo:
        raise Rechazo("C10", "La baja indica si es baja o venta y su motivo.", "Completa la baja en la ficha del activo.")
    previa = ActivoBaja.objects.filter(activo=a, revertida_por__isnull=True).select_related("poliza").first()
    if previa is not None:
        raise Rechazo("C05", f"{a.clave} ya se dio de baja: {previa.poliza.folio}.", "Abre esa póliza; un activo se da de baja una vez.")
    if fecha < a.fecha_uso:
        raise Rechazo("C04", f"{a.clave} empezó a usarse el {a.fecha_uso:%d/%m/%Y}: la baja no puede ser anterior.", "Corrige la fecha.")
    posterior = Depreciacion.objects.filter(activo=a, revertida_por__isnull=True, mes__gt=fecha.strftime("%Y-%m")).order_by("-mes").first()
    if posterior is not None:
        raise Rechazo("C10", f"{a.clave} tiene cuotas publicadas después de {nombre_periodo(fecha.strftime('%Y-%m'))} "
                             f"(hasta {nombre_periodo(posterior.mes)}).", "Revierte esas cuotas o corrige la fecha de la baja.")
    impide = activos.impedimentos_de_baja(a, fecha)
    if impide:
        raise Rechazo("C10", impide, "Valida las cuotas pendientes desde «Activos» o corrige la fecha de la baja.")
    precio = _importe(cruda.get("precio") or "0", "el precio de venta", codigo="C10") if clase == "venta" else CERO
    if clase == "venta" and precio <= 0:
        raise Rechazo("C10", "Una venta lleva precio (sin IVA) mayor que cero.", "Captura el precio o registra una baja sin venta.")
    costo, acumulada = activos.costo_y_acumulada(a, fecha)
    libros = costo - acumulada
    resultado = precio - libros
    for l in lineas:
        if cuentas[l["cuenta"]].clase_flujo == "efectivo":
            raise Rechazo("C10", "La baja de un activo no mueve efectivo: la venta queda por cobrar y el cobro se identifica en Bancos.",
                          "Usa una cuenta por cobrar de inversión; el depósito se aplica contra ella.")

    def neto(cuenta):
        return sum((l["debe"] - l["haber"] for l in lineas if l["cuenta"] == cuenta), CERO)
    if neto(a.cuenta_id) != -costo or neto(a.cuenta_depreciacion_id) != acumulada:
        raise Rechazo("C10", f"La baja de {a.clave} saca su costo ({fm(costo)}) y su depreciación acumulada ({fm(acumulada)}); "
                             "la póliza trae otra cosa.", "Regenera la propuesta: se publicó una cuota o una mejora.")
    en_resultados = -sum((l["debe"] - l["haber"] for l in lineas if cuentas[l["cuenta"]].tipo == "resultados"), CERO)
    if en_resultados != resultado:
        raise Rechazo("C10", f"El resultado de la {clase} de {a.clave} es precio {fm(precio)} − valor en libros {fm(libros)} = {fm(resultado)}; "
                             f"la póliza lleva {fm(en_resultados)} a resultados.", "Regenera la propuesta desde la ficha.")
    if clase == "venta":
        por_cobrar = sum((l["debe"] - l["haber"] for l in lineas if cuentas[l["cuenta"]].clase_flujo == "inversion"
                          and l["cuenta"] not in (a.cuenta_id, a.cuenta_depreciacion_id) and cuentas[l["cuenta"]].tipo == "activo"), CERO)
        if por_cobrar < precio:
            raise Rechazo("C10", f"La venta de {a.clave} deja por cobrar al menos su precio ({fm(precio)}) en una cuenta de activo con clase "
                                 "de flujo «inversión».", "Elige la cuenta por cobrar de la venta de activos (clase inversión).")
    return dict(activo_id=a.id, clave=a.clave, clase=clase, costo=costo, acumulada=acumulada, valor_libros=libros, precio=precio,
                resultado=resultado, motivo=motivo)


def _validar_afecta_periodo(cruda, per, rol):
    """F07 · §10.7 opción B: un documento de un periodo ya cerrado se registra en el periodo abierto, lo valida el contador y
    la póliza queda rotulada «afectó periodo anterior». Devuelve dict(periodo, motivo, reapertura_id) o None."""
    if not cruda:
        return None
    cruda = cruda if isinstance(cruda, dict) else {"periodo": cruda}
    anterior, motivo = str(cruda.get("periodo") or "").strip(), " ".join(str(cruda.get("motivo") or "").split())
    if not puede(rol, "contabilizar_reservada"):
        raise Rechazo("C12", "Registrar en el periodo abierto un documento de un periodo cerrado lo valida el contador.",
                      "Pide al contador que la valide: la decisión queda registrada con su motivo.")
    with connection.cursor() as c:
        c.execute("SELECT estado FROM periodo WHERE anio_mes = %s", [anterior])
        fila = c.fetchone()
    if fila is None or anterior >= per or fila[0] != "cerrado":
        raise Rechazo("C04", f"«Afectó periodo anterior» señala un periodo cerrado anterior a {nombre_periodo(per)}: "
                             f"{anterior or '(vacío)'} no lo es.",
                      "Si ese periodo sigue abierto, fecha la póliza en él; si está cerrado, indícalo tal cual (AAAA-MM).")
    if not motivo:
        raise Rechazo("C12", "Falta el motivo por el que el documento se registra en el periodo abierto y no en el suyo.",
                      "Describe la decisión (documento tardío, importe, por qué no se reabre).")
    reapertura_id = cruda.get("reapertura_id")
    if reapertura_id is not None:
        with connection.cursor() as c:
            c.execute("SELECT 1 FROM reapertura WHERE id = %s AND periodo = %s", [reapertura_id, anterior])
            if c.fetchone() is None:
                raise Rechazo("C12", "La solicitud de reapertura indicada no es de ese periodo.", "Recarga la pantalla de cierre.")
    return dict(periodo=anterior, motivo=motivo, reapertura_id=reapertura_id)


def _activos_de_la_contrapartida(original):
    """La contrapartida de una cuota la deja pendiente otra vez; la de una baja devuelve el activo al uso."""
    if original is None:
        return [], []
    deps = list(Depreciacion.objects.select_for_update(of=("self",)).filter(poliza=original, revertida_por__isnull=True).select_related("activo"))
    for d in deps:
        baja = ActivoBaja.objects.filter(activo=d.activo, revertida_por__isnull=True).select_related("poliza").first()
        if baja is not None:
            raise Rechazo("C10", f"{d.activo.clave} ya se dio de baja ({baja.poliza.folio}) con esta cuota en su depreciación acumulada: "
                                 f"{original.folio} ya no se revierte sola.", "Revierte primero la baja del activo.")
    bajas = list(ActivoBaja.objects.select_for_update().filter(poliza=original, revertida_por__isnull=True))
    ficha = (Activo.objects.filter(poliza=original, estado="confirmado").first()
             or Activo.objects.filter(mejoras__poliza=original, estado="confirmado").first())
    if ficha is not None:
        raise Rechazo("C10", f"{original.folio} es la compra de la ficha {ficha.clave}: no se revierte con la ficha confirmada.",
                      "Revierte sus cuotas y anula la ficha en «Activos»; después revierte la compra.")
    return deps, bajas


def _validar_pue_combinada(altas, aplicaciones, lineas, rect=None, es_contrapartida=False):
    """F15.1 · DEC-38 · La propuesta combinada da de alta UN documento PUE en pesos y lo liquida completo con UN movimiento del
    banco; el IVA va directo a «cobrado» o «pagado» (la cuenta de IVA pendiente no se mueve). Devuelve si es combinada."""
    combinadas = [a for a in aplicaciones if a.get("alta") is not None]
    if not combinadas:
        return False
    a = combinadas[0]
    alta = next((x for x in altas if x["folio"] == a["alta"]), None)
    if (len(combinadas) != 1 or len(aplicaciones) != 1 or len(altas) != 1 or alta is None or rect is not None or es_contrapartida
            or alta["tipo"] not in IVA_PENDIENTE):
        raise Rechazo("C10", "Una propuesta combinada da de alta un solo documento y lo liquida con un solo movimiento (DEC-38).",
                      "Regenera la propuesta desde el layout del movimiento.")
    folio = alta["folio"]
    from .models import DocumentoFiscal
    if alta["uuid_cfdi"] and DocumentoFiscal.objects.filter(uuid=alta["uuid_cfdi"], estado_sat="cancelado").exists():
        raise Rechazo("C10", f"{folio} está cancelado en el SAT: la propuesta combinada no se publica.",
                      "Confirma otra versión del layout del movimiento.")
    if alta["metodo"] != "PUE" or alta["total_original"] is not None:
        raise Rechazo("C10", f"{folio} no es un PUE en pesos: provisión y liquidación van por separado (DEC-38).", "Regenera la propuesta.")
    if not a["mov_id"] or a["clase"] not in ("cobro", "pago") or a["importe"] != alta["total"] or alta["insoluto"] != alta["total"]:
        raise Rechazo("C10", f"La propuesta combinada liquida {folio} completo ({fm(alta['total'])}) con su movimiento del banco: "
                             f"aplica {fm(a['importe'])}.", "Regenera la propuesta; un pago parcial va por provisión y liquidación separadas.")
    pendiente_f, _ = IVA_PENDIENTE[alta["tipo"]]
    real_f = "iva.trasladado.cobrado" if alta["tipo"] == "CXC" else "iva.acreditable.pagado"
    lado = "haber" if alta["tipo"] == "CXC" else "debe"
    cuentas_f = {f.funcion: f.cuenta_id for f in CuentaFuncion.objects.filter(funcion__in=(pendiente_f, real_f))}
    if a["iva"] != alta["iva_pendiente"]:
        raise Rechazo("C10", f"IVA de la aplicación a {folio}: corresponde {fm(alta['iva_pendiente'])}, no {fm(a['iva'])} (DEC-41).",
                      "Regenera la propuesta.")
    if alta["iva_pendiente"]:
        if len(cuentas_f) != 2:
            raise Rechazo("C10", "Faltan las cuentas de función del IVA pendiente y del cobrado o pagado: las define el contador.",
                          "Pide al contador que las defina en Cuentas.")
        en_pendiente = sum((l["debe"] + l["haber"] for l in lineas if l["cuenta"] == cuentas_f[pendiente_f]), CERO)
        en_real = sum((l[lado] for l in lineas if l["cuenta"] == cuentas_f[real_f]), CERO)
        if en_pendiente or en_real != alta["iva_pendiente"]:
            raise Rechazo("C10", f"En la propuesta combinada el IVA de {folio} ({fm(alta['iva_pendiente'])}) va directo a {cuentas_f[real_f]} "
                                 f"y no pasa por {cuentas_f[pendiente_f]} (DEC-38): la póliza mueve {fm(en_real)} y {fm(en_pendiente)}.",
                          "Regenera la propuesta.")
    return True


# ── C11 ─────────────────────────────────────────────────────────────────────────────────────────────────
def _validar_contra_layout(aplicaciones, lineas=(), rect=None, es_contrapartida=False):
    """RQ-29 · la aplicación es idéntica al layout confirmado vigente; DEC-32 · el hecho bancario lo gobierna el original."""
    por_movimiento = {}
    for a in aplicaciones:
        if a["mov_id"] and a["clase"] != "iva_cheque":
            por_movimiento.setdefault(a["mov_id"], []).append(a)
    for mov_id, apls in por_movimiento.items():
        # Sólo la versión mayor confirmada es vigente (V-46).
        lay = LayoutVersion.objects.filter(mov_id=mov_id, estado="confirmado").order_by("-version").first()
        if lay is None:
            raise Rechazo("C11", f"El movimiento {mov_id} no tiene layout confirmado.", "Confirma el layout antes de validar.")
        # F15.1 · el renglón que nombra un CFDI por su UUID corresponde al documento que la póliza combinada da de alta.
        renglones = [(x.documento_id if x.documento_id is not None else f"uuid:{x.uuid_cfdi}", x.importe,
                      x.documento.folio if x.documento_id is not None else str(x.uuid_cfdi))
                     for x in lay.aplicaciones.select_related("documento") if x.documento_id is not None or x.uuid_cfdi is not None]
        clave_doc = lambda a: f"uuid:{a['uuid_alta']}" if a.get("alta") is not None else a["documento_id"]
        # F04FX · el layout dice cuántas unidades de cada factura cubre el movimiento (la moneda del documento).
        if sorted((str(d), i) for d, i, _ in renglones) != sorted((str(clave_doc(a)), a["importe"] if a.get("original") is None else a["original"])
                                                                  for a in apls):
            dice = " · ".join(f"{folio} por {fm(importe)}" for _, importe, folio in renglones) or "no se aplica a documentos"
            raise Rechazo("C11", f"No coincide con el layout v{lay.version}: {dice}.",
                          "Corrige la propuesta o solicita una nueva versión del layout.")
        if rect is not None and (mov_id != rect.mov_id or lay.version != rect.layout_nuevo):
            raise Rechazo("C11", f"La rectificación de {rect.mov_id} corresponde al layout v{rect.layout_nuevo}; el vigente es v{lay.version}.",
                          "Abre la rectificación vigente del movimiento.")
        for a in apls:
            a["layout_version"] = lay.version
    # DEC-32 · Si el movimiento existe en un estado importado, la línea de su cuenta bancaria es exactamente ese renglón.
    referencias = {l["documento"] for l in lineas if l["documento"]} | set(por_movimiento)
    if rect is not None:
        referencias.add(rect.mov_id)
    hechos = [(m.mov_id, m.cuenta_bancaria.cuenta_id, m.abono - m.cargo, m.cuenta_bancaria.alias, "el original bancario", True,
               m.cuenta_bancaria.moneda)
              for m in MovimientoBancario.objects.filter(mov_id__in=referencias).select_related("cuenta_bancaria")]
    hechos += [(t.clave, t.cuenta_bancaria.cuenta_id, t.importe if t.tipo == "deposito" else -t.importe, t.cuenta_bancaria.alias,
                "la partida en tránsito", t.movimiento_id is not None, t.cuenta_bancaria.moneda)
               for t in PartidaTransito.objects.filter(clave__in=referencias).select_related("cuenta_bancaria")]
    registro = actual().empresa.moneda_registro
    for clave, cuenta, neto, alias, origen, en_el_banco, moneda_banco in hechos:
        suyas = [l for l in lineas if l["cuenta"] == cuenta and l["documento"] == clave]
        if es_contrapartida and suyas:
            # Lo que el banco ya trae no se deshace con una contrapartida: se corrige a qué corresponde (A36). Un cheque o un
            # depósito que el banco aún no refleja sí puede cancelarse: su contrapartida lo saca de tránsito.
            if en_el_banco:
                raise Rechazo("C11", f"{clave} es un movimiento que el banco ya refleja en {alias}: su póliza no se revierte (DEC-32).",
                              "Si se aplicó mal, confirma una versión nueva del layout: abre la rectificación que aprueba el contador.")
            continue
        if rect is not None:
            # RQ-30 · una rectificación nunca crea otro depósito: no toca la cuenta del banco.
            if any(l["cuenta"] == cuenta for l in lineas):
                raise Rechazo("C11", f"Una rectificación no mueve la cuenta bancaria ({cuenta}): el depósito ya está en libros (RQ-30).",
                              "La póliza de reclasificación sólo cambia a qué se aplicó el movimiento.")
            continue
        if not suyas and clave not in por_movimiento:
            continue                                  # la referencia es de otra cuenta (p. ej. el folio de un documento)
        if moneda_banco == registro:
            registrado = sum((l["debe"] - l["haber"] for l in suyas), CERO)
        else:
            # Cuenta en moneda extranjera: el banco dice unidades; la póliza las trae como importe original de su línea.
            registrado = sum(((l["importe_original"] or CERO) * (1 if l["debe"] > 0 else -1) for l in suyas), CERO)
        if registrado != neto:
            raise Rechazo("C11", f"No coincide con {origen}: {clave} es un {'abono' if neto > 0 else 'cargo'} de {fm(abs(neto))} en {alias} "
                                 f"y la póliza registra {fm(registrado)} en {cuenta} (DEC-32).",
                          "El original gobierna el hecho bancario: corrige la propuesta, no el importe.")
        ya = PolizaLinea.objects.filter(cuenta_id=cuenta, documento=clave).select_related("poliza").order_by("id")
        if sum((l.debe - l.haber for l in ya), CERO) != 0:
            raise Rechazo("C11", f"{clave} ya está en libros: {ya[0].poliza.folio}.", "Un movimiento del banco se contabiliza una sola vez.")


# ── Rectificación de una aplicación publicada (DEC-31 · RQ-30 · A36) ────────────────────────────────────
def _aplicaciones_vivas(mov_id):
    """Aplicaciones publicadas de un movimiento que siguen vigentes: ni revertidas ni rectificadas."""
    return list(Aplicacion.objects.filter(mov_id=mov_id, clase__in=CON_LAYOUT, reversiones__isnull=True).select_related("documento").order_by("id"))


def _validar_rectificacion(p, rol):
    """Póliza de reclasificación de una rectificación: la aprueba el contador (R01) y devuelve TODAS las aplicaciones vivas del movimiento."""
    rect_id, crudas = p.get("rectificacion_id"), p.get("devoluciones") or []
    if rect_id is None:
        if crudas:
            raise Rechazo("C10", "Sólo una rectificación devuelve aplicaciones publicadas.", "Regenera la propuesta.")
        return None, []
    if not puede(rol, "aprobar_rectificacion"):
        raise Rechazo("R01", "La rectificación de una aplicación publicada la aprueba el contador.", "Pide al contador que la revise.")
    rect = Rectificacion.objects.select_for_update().filter(pk=rect_id if str(rect_id).isdigit() else 0).first()
    if rect is None or rect.estado != "pendiente" or rect.clase != "reclasificacion":
        raise Rechazo("C12", "La rectificación ya no está pendiente.", "Recarga la pantalla de rectificaciones.")
    vivas = {a.id: a for a in _aplicaciones_vivas(rect.mov_id)}
    pedidas = [d.get("aplicacion_id") for d in crudas]
    if sorted(vivas) != sorted(x for x in pedidas if isinstance(x, int)) or len(pedidas) != len(vivas):
        raise Rechazo("C12", f"Las aplicaciones de {rect.mov_id} cambiaron desde que se preparó la rectificación.", "Recarga y revisa de nuevo.")
    return rect, [dict(aplicacion_id=a.id, documento_id=a.documento_id, importe=a.importe, iva=a.iva_trasladado) for a in vivas.values()]


def rectificar_aplicacion(rect_id, *, motivo, huella_vista, rfc_ruta, en_periodo_actual=None):
    """A36 · Evento RECTIFICA_APLICACION sin póliza: el cobro pasa de un documento a otro del mismo tercero, cuenta e IVA.

    No escribe en el diario: la cuenta de control, el banco y las ventas quedan igual; cambia el submayor. Lo aprueba el
    contador (R01). Si cambia el tercero, la cuenta o el IVA se exige la póliza de reclasificación (R02); si el documento
    destino no tiene saldo, R03. `en_periodo_actual` es la fecha de efecto cuando el periodo de la póliza está cerrado.
    """
    ctx = actual()
    empresa = ctx.empresa
    rol = rol_vigente(ctx.usuario, empresa)
    estado = Empresa.objects.filter(pk=empresa.pk).values_list("estado", flat=True).first()
    if rol is None or rol != ctx.rol or estado != "activa" or str(rfc_ruta or "").upper() != empresa.rfc:
        registrar("CONTABILIZAR_DENEGADO", {"rfc_ruta": str(rfc_ruta), "rol_contexto": ctx.rol, "rol_vigente": rol, "servicio": "rectificar"})
        raise Rechazo("C01", "No tienes permiso en esta empresa.", "Pide al socio que revise tu asignación.")
    if not puede(rol, "aprobar_rectificacion"):
        registrar("RECTIFICACION_DENEGADA", {"rectificacion": rect_id, "rol": rol})
        raise Rechazo("R01", "La rectificación de una aplicación publicada la aprueba el contador.", "Pide al contador que la revise.")
    motivo = " ".join(str(motivo or "").split())
    if not motivo:
        raise Rechazo("C12", "Indica el motivo de la rectificación: queda en la bitácora.", "Escribe quién corrigió el folio y con qué evidencia.")
    with como_servicio_contable():
        reservar_cadena()
        rect = Rectificacion.objects.select_for_update().filter(pk=rect_id).first()
        if rect is None:
            raise Rechazo("C12", "La rectificación no existe en esta empresa.", "Abre las rectificaciones del movimiento.")
        if rect.estado == "aprobada":
            return rect, False                         # repetir la aprobación no duplica el efecto (V-36)
        lay = LayoutVersion.objects.filter(mov_id=rect.mov_id, estado="confirmado").order_by("-version").first()
        if rect.estado != "pendiente" or lay is None or lay.version != rect.layout_nuevo:
            raise Rechazo("C12", f"La rectificación de {rect.mov_id} fue sustituida por un layout más reciente.", "Abre la rectificación vigente.")
        if not huella_vista or huella_vista != huella_rectificacion(rect):
            raise Rechazo("C12", "La rectificación cambió desde que la viste. Recarga.", "Recarga, revisa de nuevo y aprueba.")
        if rect.clase != "evento":
            raise Rechazo("R02", f"La rectificación de {rect.mov_id} cambia tercero, cuenta o IVA: requiere póliza de reclasificación.",
                          "Aprueba su póliza de reclasificación.")
        vivas = _aplicaciones_vivas(rect.mov_id)
        nuevas = [(x.documento_id, x.importe) for x in lay.aplicaciones.all() if x.documento_id is not None]
        if not vivas or not nuevas or len(nuevas) != lay.aplicaciones.count():
            raise Rechazo("R02", f"El layout v{lay.version} de {rect.mov_id} ya no se aplica sólo a documentos: requiere póliza de reclasificación.",
                          "Confirma de nuevo el layout para preparar la reclasificación.")
        docs = {d.id: d for d in DocumentoCartera.objects.select_for_update().filter(
            pk__in=sorted({a.documento_id for a in vivas} | {d for d, _ in nuevas})).order_by("id")}
        poliza = vivas[0].poliza
        per = Periodo.objects.select_for_update().filter(anio_mes=poliza.periodo).first()
        fecha = poliza.fecha_economica
        if per is None or per.estado != "abierto":
            # A36 · periodo cerrado: reapertura (DEC-40) o efecto en el periodo actual, que decide el contador.
            if en_periodo_actual is None:
                raise Rechazo("C03", f"{nombre_periodo(poliza.periodo).capitalize()} está cerrado: la rectificación de {poliza.folio} necesita "
                                     "reapertura o surtir efecto en el periodo actual.",
                              "Solicita la reapertura o aprueba con efecto en el periodo actual.")
            fecha = _fecha(en_periodo_actual)
            actual_ = Periodo.objects.select_for_update().filter(anio_mes=fecha.strftime("%Y-%m")).first()
            if actual_ is None or actual_.estado != "abierto" or fecha < poliza.fecha_economica:
                raise Rechazo("C03", f"El {fecha:%d/%m/%Y} no cae en un periodo abierto posterior a {poliza.folio}.", "Elige una fecha del periodo abierto.")
        cuenta, tercero = {a.documento.cuenta_id for a in vivas}, {a.documento.tercero_id for a in vivas}
        iva_anterior = sum((a.iva_trasladado for a in vivas), CERO)
        for a in vivas:
            d = docs[a.documento_id]
            d.insoluto += a.importe
            d.iva_pendiente += a.iva_trasladado
        plan, iva_nuevo = [], CERO
        for doc_id, importe in nuevas:
            d = docs[doc_id]
            if {d.cuenta_id} != cuenta or {d.tercero_id} != tercero or any(a.poliza_id != poliza.id or a.clase == "cheque" for a in vivas):
                raise Rechazo("R02", f"{d.folio} es de otro tercero o de otra cuenta: la rectificación requiere póliza de reclasificación.",
                              "Confirma de nuevo el layout para preparar la reclasificación.")
            if d.insoluto - importe < 0:
                raise Rechazo("R03", f"{d.folio} no tiene saldo suficiente: {fm(d.insoluto)} < {fm(importe)}.",
                              "Revisa el layout: el documento destino debe tener saldo para recibir el cobro.")
            iva = iva_de_aplicacion(d.total, d.iva, d.insoluto, d.iva_pendiente - d.iva_en_transito, importe)
            d.insoluto -= importe
            d.iva_pendiente -= iva
            iva_nuevo += iva
            plan.append((d, importe, iva))
        if iva_nuevo != iva_anterior:
            raise Rechazo("R02", f"La rectificación cambia el IVA trasladado ({fm(iva_anterior)} → {fm(iva_nuevo)}): requiere póliza de ajuste.",
                          "Confirma de nuevo el layout para preparar la póliza.")
        huella = huella_rectificacion(rect)
        clase = vivas[0].clase
        with connection.cursor() as c:
            for a in vivas:
                _escribir_aplicacion(c, a.documento_id, poliza.id, -a.importe, -a.iva_trasladado, fecha, "rectificacion", revierte_a=a.id,
                                     rectificacion_id=rect.id)
            for d, importe, iva in plan:
                _escribir_aplicacion(c, d.id, poliza.id, importe, iva, fecha, clase, mov_id=rect.mov_id, layout_version=lay.version,
                                     rectificacion_id=rect.id)
            c.execute("UPDATE rectificacion SET estado = 'aprobada', aprobada_por = %s, aprobada_en = clock_timestamp(), motivo = %s, "
                      "huella = %s WHERE id = %s", [ctx.nombre_usuario, motivo, huella, rect.id])
            # RQ-19 · la cuenta de control no se movió: sus documentos deben seguir sumando lo mismo.
            _verificar_control_de_cartera(c, [dict(cuenta=x) for x in cuenta], [], [], [])
        registrar("RECTIFICA_APLICACION", {"rectificacion": rect.id, "mov": rect.mov_id, "layout_anterior": rect.layout_anterior,
                                           "layout_nuevo": rect.layout_nuevo, "clase": "evento", "poliza": poliza.folio, "polizas_nuevas": 0,
                                           "de": [[a.documento.folio, str(a.importe)] for a in vivas],
                                           "a": [[d.folio, str(i)] for d, i, _ in plan], "motivo": motivo, "fecha_efecto": fecha.isoformat(),
                                           "huella": huella})
        rect.refresh_from_db()
        return rect, True


def sustituir_rectificaciones(mov_id):
    """Llegó una versión más nueva del layout: la rectificación pendiente del movimiento queda sustituida (no se borra)."""
    with como_servicio_contable():
        return Rectificacion.objects.filter(mov_id=mov_id, estado="pendiente").update(estado="sustituida")


def huella_rectificacion(rect):
    """Huella de lo que el contador ve al aprobar: movimiento, las dos versiones del layout y el detalle (de → a)."""
    texto = json.dumps({"mov": rect.mov_id, "anterior": rect.layout_anterior, "nuevo": rect.layout_nuevo, "clase": rect.clase,
                        "poliza": rect.poliza_id, "detalle": rect.detalle}, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(texto.encode("utf8")).hexdigest()


# ── Contrapartida (A16): lo publicado no se edita; se corrige con una póliza enlazada ───────────────────
def _espejo(cuenta, debe, haber, moneda, original, tc, fuente=None, documento=None, sucursal=None):
    return (cuenta, f"{debe:.2f}", f"{haber:.2f}", moneda, "" if original is None else f"{original:.2f}", "" if tc is None else f"{tc:.6f}",
            fuente or "", documento or "", sucursal or "")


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
    # Espejo completo: cuenta, lados invertidos, moneda, importe original, tipo de cambio con su fuente, documento y sucursal.
    # El documento de cada línea es el de la póliza original: de él depende saber si el banco ya refleja el movimiento (C11, DEC-32).
    espejo = sorted(_espejo(l.cuenta_id, l.haber, l.debe, l.moneda, l.importe_original, l.tipo_cambio, l.tc_fuente, l.documento, l.sucursal)
                    for l in PolizaLinea.objects.filter(poliza=original))
    if sorted(_espejo(l["cuenta"], l["debe"], l["haber"], l["moneda"], l["importe_original"], l["tipo_cambio"], l["tc_fuente"],
                      l["documento"], l["sucursal"]) for l in lineas) != espejo:
        raise Rechazo("C12", f"La contrapartida debe ser el espejo exacto de {original.folio}.", "Genera la contrapartida desde la póliza.")
    return original


def proponer_contrapartida(poliza, fecha, motivo):
    """Propuesta espejo de una póliza publicada. La valida el contador con contabilizar()."""
    lineas = [linea(l.cuenta_id, debe=l.haber, haber=l.debe, concepto=l.concepto, sucursal=l.sucursal, moneda=l.moneda,
                    importe_original=l.importe_original, tipo_cambio=l.tipo_cambio, tc_fuente=l.tc_fuente, documento=l.documento)
              for l in PolizaLinea.objects.filter(poliza=poliza)]
    return propuesta(poliza.tipo, fecha, f"Contrapartida de {poliza.folio}: {motivo}".strip(),
                     ("REVERSION", str(poliza.id), 1, poliza.folio), lineas, evidencia=motivo, revierte_a=poliza.id)
