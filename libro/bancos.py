"""F04 · Bancos: del estado original al saldo en libros y al saldo de cada factura (M07, M23, M27 · biblia §8).

El original bancario dice qué pasó (DEC-32); el layout confirmado dice a qué corresponde (RQ-29); la póliza la publica
`contabilizar()` con la decisión de una persona. Aquí se lee el estado (CSV, Excel o PDF con mapeo versionado), se
coteja «saldo inicial + abonos − cargos = saldo final» (V-38), se reconoce cada renglón por su ID o por su huella y
ordinal, se confirma el layout de cada movimiento y se prepara UNA propuesta por movimiento. Nada de esto escribe en el
diario. La corrección de un folio ya publicado sigue el recorrido de rectificación (A36, DEC-31).
"""
import csv
import difflib
import hashlib
import io
import re
import unicodedata
from dataclasses import dataclass, field
from itertools import combinations
from datetime import date, datetime, timedelta
from decimal import Decimal

from django.db.models import Q

from despacho import calendario
from despacho.bitacora import registrar, transaccion_empresa
from despacho.contexto import actual, candado
from despacho.permisos import puede

from . import cartera, consultas, dolares, parametros
from .contabilidad import (CON_LAYOUT, _aplicaciones_vivas, _decimal_estricto, clave_idempotente, fm, huella_propuesta,
                           huella_rectificacion, iva_de_aplicacion, linea, propuesta, sustituir_rectificaciones, unidades_y_libros)
from .models import (AclaracionBancaria, Aplicacion, Conciliacion, CorteBancario, CorteMovimiento, Cuenta, CuentaBancaria, CuentaFuncion,
                     DocumentoCartera, DocumentoFiscal, LayoutAplicacion, LayoutVersion, MapeoBancario, MovimientoBancario, PartidaTransito,
                     Poliza, PolizaLinea, Prestamo, Propuesta, Rectificacion, Tercero, ValeCaja)
from .originales import celda_csv, guardar_original

CERO = Decimal("0.00")
CENT = Decimal("0.01")
VIVAS = ("preparada", "en_revision", "devuelta")
MAX_RENGLONES = 20000
ORIGENES = {"csv": "CSV", "xlsx": "Excel", "pdf": "PDF"}
# Naturalezas del contrato (§8.1) y dos del despacho para lo que el contrato no nombra: enteros de impuestos y «otro».
NATURALEZAS = {"cobro": "Cobro de clientes", "pago": "Pago a proveedores", "anticipo": "Anticipo de cliente", "traspaso": "Traspaso entre cuentas",
               "comision": "Comisión bancaria", "prestamo": "Préstamo", "caja": "Caja chica", "tarjeta": "Tarjeta de crédito",
               "nomina": "Nómina", "impuestos": "Entero de impuestos", "otro": "Otro (por cuenta)", "pendiente": "Por identificar"}
EVENTO = {"cobro": "COBRO", "pago": "PAGO", "comision": "COMISION", "caja": "CAJA", "prestamo": "PRESTAMO", "tarjeta": "TARJETA",
          "nomina": "NOMINA", "impuestos": "IMPUESTOS", "otro": "BANCO", "pendiente": "DEPOSITO", "traspaso": "TRASPASO"}
EVENTOS_BANCO = tuple(EVENTO.values())
NOMBRE_EVENTO = {"COBRO": "cobro", "PAGO": "pago", "COMISION": "comisión bancaria", "CAJA": "caja chica", "PRESTAMO": "préstamo",
                 "TARJETA": "tarjeta de crédito", "NOMINA": "nómina", "IMPUESTOS": "entero de impuestos", "BANCO": "movimiento bancario",
                 "DEPOSITO": "depósito por identificar", "TRASPASO": "traspaso entre cuentas", "IVA_CHEQUE": "IVA de un cheque cobrado",
                 "CONSUMO_CAJA": "consumo de caja chica", "RECTIFICA_APLICACION": "rectificación de una aplicación"}
SOLO_ABONO, SOLO_CARGO = ("cobro", "anticipo"), ("pago", "comision", "nomina", "impuestos")
META = {"saldo_ini": ("saldo_ini", "saldo inicial", "saldo anterior"), "saldo_fin": ("saldo_fin", "saldo final"),
        "fecha_ini": ("fecha_ini", "fecha inicial", "desde"), "fecha_fin": ("fecha_fin", "fecha final", "hasta"),
        "cuenta": ("cuenta",), "rfc": ("rfc",), "banco": ("banco",), "moneda": ("moneda",), "preparo": ("preparo",), "confirmo": ("confirmo",),
        "corte_id": ("corte_id",), "origen": ("origen",), "version_mapeo": ("version_mapeo",), "hash_archivo": ("hash_archivo",),
        "titular": ("titular", "nombre del titular", "cliente")}
# F14.2 · MA-01 · Los renglones que el banco pone arriba del encabezado se leen con expresiones tolerantes (en cualquier columna).
MAX_PREVIOS = 40                                   # el encabezado se busca en los primeros 40 renglones no vacíos
_RX_PERIODO = re.compile(r"(?i)\bdel\s+(\d{1,2}/\d{1,2}/\d{4}|\d{4}-\d{2}-\d{2})\s+al\s+(\d{1,2}/\d{1,2}/\d{4}|\d{4}-\d{2}-\d{2})")
_RX_SALDO = re.compile(r"(?i)\bsaldo\s+(anterior|inicial|final)\b\D{0,12}?(-?\$?\s*[\d,]+(?:\.\d{1,2})?)\s*$")
_RX_CUENTA = re.compile(r"(?i)\b(?:no\.?\s*de\s*)?(?:cuenta|clabe|contrato)\b\D{0,12}?([\d\s*·-]{4,30}\d)")
_RX_TITULAR = re.compile(r"(?i)^\s*(?:titular|cliente|nombre del titular)\s*[:\-]?\s*(.+)$")
COLUMNAS_APLICACION = ("mov_id", "linea", "rfc_tercero", "uuid", "folio", "importe_aplicado", "moneda_doc", "equivalencia", "saldo_anterior",
                       "saldo_posterior", "origen", "autor", "version", "evidencia")


class ErrorBanco(ValueError):
    """Un rechazo de bancos, con código y mensaje en español (BAN-…, LAY-…)."""

    def __init__(self, codigo, mensaje):
        self.codigo, self.mensaje = codigo, mensaje
        super().__init__(f"{codigo} · {mensaje}")


def _exigir(permiso, mensaje):
    if not puede(actual().rol, permiso):
        raise ErrorBanco("BAN-PERMISO", mensaje)


def _normal(texto):
    t = unicodedata.normalize("NFKD", str(texto or "")).encode("ascii", "ignore").decode()
    return " ".join(t.lower().replace("_", " ").split())


def _texto(v):
    if v is None:
        return ""
    if isinstance(v, datetime):
        return v.date().isoformat()
    if isinstance(v, date):
        return v.isoformat()
    if isinstance(v, float):
        # Excel guarda los números como binarios: se toma su escritura más corta (11600.01), nunca se opera con el flotante.
        return repr(v)[:-2] if repr(v).endswith(".0") else repr(v)
    return str(v).strip()


def _dec(v, donde, vacio=CERO):
    """Importe exacto de una celda del estado. Vacío o guion = `vacio`. Nunca flotante (regla 4)."""
    t = _texto(v).replace("$", "").replace(" ", "")
    if t in ("", "-"):
        return vacio
    d = _decimal_estricto(t)
    if d is None or d != d.quantize(CENT):
        raise ErrorBanco("BAN-IMPORTE", f"Importe ilegible en {donde}: «{t[:30]}». Se espera un decimal con punto, a dos decimales.")
    return d.quantize(CENT)


def _fecha(v, formatos, donde):
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    t = _texto(v)
    for f in formatos:
        try:
            return datetime.strptime(t[:10], f).date()
        except ValueError:
            continue
    raise ErrorBanco("BAN-FECHA", f"Fecha ilegible en {donde}: «{t[:30]}».")


# ══════════════════════════════════════════════════════════════════ Cuentas bancarias y mapeos
@transaccion_empresa
def alta_cuenta_bancaria(cuenta, banco, alias, terminacion="", tipo="banco", mapeo="contrato"):
    """El contador declara qué cuenta contable es una cuenta de banco (o una tarjeta, M28) y con qué mapeo se lee su estado."""
    _exigir("mantener_bancos", "Las cuentas bancarias las da de alta el contador.")
    cta = Cuenta.objects.filter(codigo=str(cuenta or "").strip()).first()
    banco, alias = " ".join(str(banco or "").split()), " ".join(str(alias or "").split())
    if cta is None or not cta.afectable or cta.estado != "activa":
        raise ErrorBanco("BAN-CUENTA", f"La cuenta {cuenta} no existe o no es afectable.")
    if tipo not in ("banco", "tarjeta") or not banco or not alias:
        raise ErrorBanco("BAN-DATOS", "Indica banco, alias y si es cuenta de banco o tarjeta de crédito.")
    if CuentaBancaria.objects.filter(Q(cuenta=cta) | Q(alias=alias)).exists():
        raise ErrorBanco("BAN-CUENTA", f"La cuenta {cta.codigo} o el alias «{alias}» ya están registrados.")
    if not MapeoBancario.objects.filter(clave=mapeo).exists():
        raise ErrorBanco("BAN-MAPEO", f"El mapeo «{mapeo}» no existe.")
    cb = CuentaBancaria.objects.create(cuenta=cta, tipo=tipo, signo=-1 if tipo == "tarjeta" else 1, banco=banco, alias=alias,
                                       terminacion=str(terminacion or "").strip(), moneda=cta.moneda, mapeo_clave=mapeo,
                                       creada_por=actual().nombre_usuario)
    registrar("CUENTA_BANCARIA_ALTA", {"cuenta": cta.codigo, "alias": alias, "tipo": tipo, "mapeo": mapeo})
    return cb


def mapeo_vigente(clave):
    m = MapeoBancario.objects.filter(clave=clave).order_by("-version").first()
    if m is None:
        raise ErrorBanco("BAN-MAPEO", f"El mapeo «{clave}» no existe.")
    return m


@transaccion_empresa
def definir_mapeo(clave, definicion, fuente):
    """Versión nueva de un mapeo de columnas. Los cortes ya importados conservan la versión con que se leyeron."""
    _exigir("mantener_bancos", "Los mapeos de columnas los define el contador.")
    clave, fuente = str(clave or "").strip().lower(), " ".join(str(fuente or "").split())
    if not re.fullmatch(r"[a-z][a-z0-9_]*", clave) or not fuente or not isinstance(definicion, dict) or not isinstance(definicion.get("columnas"), dict):
        raise ErrorBanco("BAN-MAPEO", "El mapeo necesita clave, fuente y sus columnas.")
    faltan = [c for c in ("fecha_op", "cargo", "abono") if not definicion["columnas"].get(c)]
    if faltan:
        raise ErrorBanco("BAN-MAPEO", f"Al mapeo le faltan las columnas: {', '.join(faltan)}.")
    if definicion.get("pdf"):
        try:
            re.compile(definicion["pdf"])
        except re.error as e:
            raise ErrorBanco("BAN-MAPEO", f"La expresión del adaptador PDF no es válida: {e}.")
    ultima = MapeoBancario.objects.filter(clave=clave).order_by("-version").first()
    m = MapeoBancario.objects.create(clave=clave, version=(ultima.version if ultima else 0) + 1, definicion=definicion, fuente=fuente,
                                     creado_por=actual().nombre_usuario)
    registrar("MAPEO_BANCARIO", {"clave": clave, "version": m.version, "fuente": fuente})
    return m


# ══════════════════════════════════════════════════════════════════ F14.2 · MA-01 · Pantalla de mapeos: probar, proponer, aprobar
def probar_mapeo(cb, nombre, contenido, definicion=None):
    """«Probar con un archivo»: lee el estado con el mapeo de la cuenta (o con `definicion`) y dice si cuadra. No importa ni escribe."""
    definicion = definicion or mapeo_vigente(cb.mapeo_clave).definicion
    lectura = leer_estado(nombre, contenido, definicion)
    renglones = _renglones(cb, lectura, definicion)
    abonos = sum((r["abono"] for r in renglones), CERO)
    cargos = sum((r["cargo"] for r in renglones), CERO)
    meta = lectura.meta
    s_ini = _dec(meta.get("saldo_ini"), "el saldo inicial", vacio=None) if meta.get("saldo_ini") not in (None, "") else None
    s_fin = _dec(meta.get("saldo_fin"), "el saldo final", vacio=None) if meta.get("saldo_fin") not in (None, "") else None
    calculado = None if s_ini is None else s_ini + cb.signo * (abonos - cargos)
    cuenta_ok = not _texto(meta.get("cuenta")) or _misma_cuenta(cb, meta.get("cuenta"))
    return dict(origen=lectura.origen, renglones=renglones[:30], total=len(renglones), abonos=abonos, cargos=cargos, saldo_ini=s_ini,
                saldo_fin=s_fin, calculado=calculado, cuadra=calculado is not None and calculado == s_fin and cuenta_ok,
                cuenta=_texto(meta.get("cuenta")), cuenta_ok=cuenta_ok, titular=_texto(meta.get("titular")),
                sin_leer=list(meta.get("sin_leer", [])), periodo=meta.get("periodo_leido"))


@transaccion_empresa
def aprobar_mapeo_propuesto(cb, clave, fuente, definicion, nombre, contenido, propuesta_ia=None, usar_en_cuenta=True):
    """El contador aprueba la definición propuesta (por alias o por AG-12) como versión nueva de un mapeo bancario. Antes se prueba
    de nuevo contra el mismo archivo: sólo se aprueba lo que cuadra. Si se pide, la cuenta pasa a leerse con ese mapeo."""
    _exigir("mantener_bancos", "Los mapeos de columnas los aprueba el contador.")
    prueba = probar_mapeo(cb, nombre, contenido, definicion)
    if not prueba["cuadra"]:
        raise ErrorBanco("BAN-MAPEO", "Con esa definición el archivo no cuadra (saldo inicial + abonos − cargos ≠ saldo final o la cuenta no "
                                      "es ésta): no se aprueba.")
    m = definir_mapeo(clave, definicion, fuente)
    if usar_en_cuenta and cb.mapeo_clave != m.clave:
        anterior = cb.mapeo_clave
        CuentaBancaria.objects.filter(pk=cb.pk).update(mapeo_clave=m.clave)
        cb.mapeo_clave = m.clave
        registrar("CUENTA_BANCARIA_MAPEO", {"cuenta": cb.cuenta_id, "de": anterior, "a": m.clave, "version": m.version})
    registrar("MAPEO_BANCARIO_APROBADO", {"clave": m.clave, "version": m.version, "cuenta": cb.cuenta_id, "archivo": str(nombre)[:200],
                                          "huella": hashlib.sha256(contenido).hexdigest(), "propuesta_ia": propuesta_ia,
                                          "renglones": prueba["total"]})
    return m


# ══════════════════════════════════════════════════════════════════ F04.1 · Lectura: CSV, Excel y PDF
@dataclass
class Lectura:
    origen: str
    meta: dict = field(default_factory=dict)
    movimientos: list = field(default_factory=list)        # dict campo → celda cruda
    aplicaciones: list = field(default_factory=list)       # hoja Aplicaciones del contrato


def _clave_meta(celda):
    n = _normal(celda)
    return next((k for k, alias in META.items() if n in [_normal(a) for a in alias]), None)


def _fecha_texto(t):
    """«07/01/2027» o «2027-01-07» → «2027-01-07» (el periodo que el banco escribe arriba de sus movimientos)."""
    m = re.fullmatch(r"(\d{1,2})/(\d{1,2})/(\d{4})", t)
    return f"{m.group(3)}-{int(m.group(2)):02d}-{int(m.group(1)):02d}" if m else t


def _meta_tolerante(celdas, meta):
    """F14.2 · Un renglón previo al encabezado, en cualquier columna: titular, cuenta o CLABE, periodo «del … al …», saldo
    anterior o inicial y saldo final. Devuelve True si entendió algo. Lo leído nunca contradice lo que ya se leyó."""
    llenas = [_texto(c) for c in celdas if _texto(c)]
    entendido = False
    k = _clave_meta(llenas[0]) if llenas else None
    if k is not None and len(llenas) >= 2:                  # «Saldo anterior | 1500000» en cualquier par de columnas
        meta.setdefault(k, next(c for c in celdas if _texto(c) and _texto(c) != llenas[0]))
        return True
    texto = " ".join(llenas)
    m = _RX_PERIODO.search(texto)
    if m:
        meta.setdefault("periodo_leido", (_fecha_texto(m.group(1)), _fecha_texto(m.group(2))))
        entendido = True
    m = _RX_SALDO.search(texto)
    if m:
        meta.setdefault("saldo_fin" if m.group(1).lower() == "final" else "saldo_ini", m.group(2).replace("$", "").replace(",", "").strip())
        entendido = True
    m = _RX_CUENTA.search(texto)
    if m and not entendido:
        meta.setdefault("cuenta", re.sub(r"[^\d]", "", m.group(1)) or m.group(1))
        entendido = True
    m = _RX_TITULAR.match(texto)
    if m and not entendido:
        meta.setdefault("titular", m.group(1)[:120])
        entendido = True
    return entendido


def _tabla(filas, mapeo, donde):
    """Filas crudas → (meta, renglones). El encabezado se busca en los primeros 40 renglones no vacíos (F14.2 · MA-01): lo de
    arriba se lee como metadatos con expresiones tolerantes y lo que no se entiende se conserva en `meta["sin_leer"]`, sin
    rechazar. Así entra el estado tal como lo exporta el banco."""
    alias = {_normal(a): campo for campo, lista in mapeo["columnas"].items() for a in lista}
    alias["naturaleza"] = "naturaleza"
    meta, encabezado, renglones, previos, sin_leer = {}, None, [], 0, []
    for fila in filas:
        celdas = [c for c in fila]
        if not any(_texto(c) for c in celdas):
            continue
        if encabezado is None:
            campos = [alias.get(_normal(c)) for c in celdas]
            if "fecha_op" in campos and ("cargo" in campos or "abono" in campos):
                encabezado = campos
                continue
            previos += 1
            if previos > MAX_PREVIOS:
                break
            if not _meta_tolerante(celdas, meta):
                sin_leer.append(" · ".join(_texto(c) for c in celdas if _texto(c))[:200])
            continue
        if len(renglones) >= MAX_RENGLONES:
            raise ErrorBanco("BAN-FORMATO", f"{donde} trae más de {MAX_RENGLONES:,} renglones: divídelo por periodo.")
        renglones.append({campo: celdas[i] for i, campo in enumerate(encabezado) if campo and i < len(celdas)})
    if encabezado is None:
        raise ErrorBanco("BAN-FORMATO", f"No se reconoce el encabezado de {donde} en sus primeros {MAX_PREVIOS} renglones: se esperan las "
                                        "columnas del mapeo (fecha, cargo, abono…). Prueba el archivo en «Mapeos» o pide uno nuevo.")
    if sin_leer:
        meta["sin_leer"] = sin_leer[:MAX_PREVIOS]
    return meta, renglones


def _leer_csv(contenido, mapeo):
    try:
        texto = contenido.decode("utf-8-sig")
    except UnicodeDecodeError:
        texto = contenido.decode("latin-1")
    primera = next((l for l in texto.splitlines() if l.strip()), "")
    delim = max(",;\t|", key=primera.count)
    meta, renglones = _tabla(csv.reader(io.StringIO(texto), delimiter=delim), mapeo, "el CSV")
    return Lectura("CSV", meta, renglones)


def _leer_xlsx(contenido, mapeo):
    import openpyxl
    try:
        wb = openpyxl.load_workbook(io.BytesIO(contenido), read_only=True, data_only=True)
    except Exception:
        raise ErrorBanco("BAN-FORMATO", "El archivo no es un libro de Excel legible (.xlsx).")
    hojas = {_normal(n): wb[n] for n in wb.sheetnames}
    hoja = hojas.get("movimientos") or wb[wb.sheetnames[0]]
    meta, renglones = _tabla(hoja.iter_rows(values_only=True), mapeo, f"la hoja «{hoja.title}»")
    if "cortes" in hojas:
        filas = [f for f in hojas["cortes"].iter_rows(values_only=True) if any(_texto(c) for c in f)]
        if len(filas) != 2:
            raise ErrorBanco("BAN-FORMATO", "La hoja «Cortes» debe traer su encabezado y un solo corte por archivo.")
        for nombre, valor in zip(filas[0], filas[1]):
            k = _clave_meta(nombre)
            if k is not None and _texto(valor):
                meta[k] = valor
    aplicaciones = []
    if "aplicaciones" in hojas:
        filas = [f for f in hojas["aplicaciones"].iter_rows(values_only=True) if any(_texto(c) for c in f)]
        if filas:
            campos = [_normal(c).replace(" ", "_") for c in filas[0]]
            aplicaciones = [{c: f[i] for i, c in enumerate(campos) if c in COLUMNAS_APLICACION and i < len(f)} for f in filas[1:]]
    return Lectura("Excel", meta, renglones, aplicaciones)


def _leer_pdf(contenido, mapeo):
    """F04.7 · Adaptador PDF: cada línea que cumple la expresión del mapeo es un renglón. El cotejo de saldo lo protege (V-38):
    si una línea no se leyó, la suma no llega al saldo final y el corte completo se rechaza."""
    patron = mapeo.get("pdf")
    if not patron:
        raise ErrorBanco("BAN-MAPEO", "El mapeo de esta cuenta no define el adaptador PDF.")
    try:
        from pypdf import PdfReader
        lineas = [l.strip() for pagina in PdfReader(io.BytesIO(contenido)).pages for l in (pagina.extract_text() or "").splitlines()]
    except Exception:
        raise ErrorBanco("BAN-FORMATO", "El PDF no se pudo leer como texto. Si es una imagen, captura el corte en Excel o CSV.")
    rx, meta, renglones = re.compile(patron), {}, []
    periodo = re.compile(r"(?i)per[ií]odo\s+del\s+(\d{2}/\d{2}/\d{4})\s+al\s+(\d{2}/\d{2}/\d{4})")
    saldo = re.compile(r"(?i)^saldo\s+(anterior|inicial|final)\s*:?\s+\$?\s*(-?[\d,]+\.\d{2})$")
    for l in lineas:
        m = rx.match(l)
        if m:
            renglones.append({k: v for k, v in m.groupdict().items() if v is not None})
            continue
        m = periodo.search(l)
        if m:
            meta["fecha_ini"], meta["fecha_fin"] = m.group(1), m.group(2)
        m = saldo.match(l)
        if m:
            meta["saldo_fin" if m.group(1).lower() == "final" else "saldo_ini"] = m.group(2)
    return Lectura("PDF", meta, renglones)


def _ilegible(e):
    """El archivo es dato (regla 8): si no se deja leer, es un rechazo con código, nunca un error del sistema."""
    return ErrorBanco("BAN-FORMATO", f"El archivo no se pudo leer ({type(e).__name__}): revisa que sea el original, sin comillas sin cerrar, "
                                     "celdas dañadas ni hojas de gráfico.")


def leer_estado(nombre, contenido, definicion):
    """Lee un estado bancario según su tipo de archivo. No escribe."""
    try:
        if contenido[:5] == b"%PDF-":
            lectura = _leer_pdf(contenido, definicion)
        elif contenido[:2] == b"PK":
            lectura = _leer_xlsx(contenido, definicion)
        elif str(nombre or "").lower().endswith((".csv", ".txt")):
            lectura = _leer_csv(contenido, definicion)
        else:
            raise ErrorBanco("BAN-FORMATO", "Formato no admitido: sube el estado en CSV, Excel (.xlsx) o PDF.")
    except ErrorBanco:
        raise
    except Exception as e:
        raise _ilegible(e)
    if len(lectura.movimientos) > MAX_RENGLONES or len(lectura.aplicaciones) > MAX_RENGLONES:
        raise ErrorBanco("BAN-FORMATO", f"El archivo trae más de {MAX_RENGLONES:,} renglones: divídelo por periodo.")
    return lectura


# ══════════════════════════════════════════════════════════════════ F04.2 · Importación con cotejo y deduplicación
@dataclass
class ResultadoCorte:
    corte: CorteBancario
    nuevo: bool                    # False = el mismo corte ya estaba: 0 efectos
    nuevos: int = 0
    reconocidos: int = 0
    hallazgos: list = field(default_factory=list)          # BK-DIF y avisos
    lectura: Lectura | None = None
    reglas: list = field(default_factory=list)             # F15.2 · lo que las reglas aprobadas y los traspasos identificaron


def _huella_renglon(cb, r):
    base = "|".join([cb.cuenta_id, r["fecha_op"].isoformat(), r["descripcion"], r["referencia"], f"{r['cargo']:.2f}", f"{r['abono']:.2f}",
                     "" if r["saldo_corrido"] is None else f"{r['saldo_corrido']:.2f}"])
    return hashlib.sha256(base.encode("utf8")).hexdigest()


def _renglones(cb, lectura, definicion):
    formatos = definicion.get("fechas") or ["%Y-%m-%d"]
    salida = []
    for n, crudo in enumerate(lectura.movimientos, start=1):
        donde = f"el renglón {n}"
        cargo, abono = _dec(crudo.get("cargo"), donde), _dec(crudo.get("abono"), donde)
        if cargo < 0 or abono < 0 or (cargo > 0) == (abono > 0):
            raise ErrorBanco("BAN-RENGLON", f"El renglón {n} debe traer cargo o abono: uno mayor que cero y el otro en cero "
                                            f"(trae cargo {fm(cargo)} y abono {fm(abono)}).")
        r = dict(n=n, id_banco=_texto(crudo.get("mov_id")) or None, fecha_op=_fecha(crudo.get("fecha_op"), formatos, donde),
                 fecha_valor=_fecha(crudo["fecha_valor"], formatos, donde) if _texto(crudo.get("fecha_valor")) else None,
                 referencia=_texto(crudo.get("referencia")), descripcion=_texto(crudo.get("descripcion")), cargo=cargo, abono=abono,
                 saldo_corrido=_dec(crudo.get("saldo_corrido"), donde, vacio=None),
                 importe_original=_dec(crudo.get("importe_original"), donde, vacio=None),
                 moneda=(_texto(crudo.get("moneda")) or cb.moneda).upper(), naturaleza=_normal(crudo.get("naturaleza")) or None)
        if r["moneda"] != cb.moneda:
            raise ErrorBanco("BAN-MONEDA", f"El renglón {n} viene en {r['moneda']} y la cuenta {cb.alias} se lleva en {cb.moneda}.")
        if r["id_banco"] and len(r["id_banco"]) > 80:
            raise ErrorBanco("BAN-RENGLON", f"El ID del renglón {n} es demasiado largo.")
        r["huella"] = _huella_renglon(cb, r)
        salida.append(r)
    return salida


def _cotejar(cb, saldo_ini, saldo_fin, renglones):
    """V-38 · saldo inicial + abonos − cargos = saldo final (en una tarjeta, + cargos − abonos). Si no, el corte no entra."""
    abonos = sum((r["abono"] for r in renglones), CERO)
    cargos = sum((r["cargo"] for r in renglones), CERO)
    calculado = saldo_ini + cb.signo * (abonos - cargos)
    pista = ""
    corrido = saldo_ini
    if renglones and all(r["saldo_corrido"] is not None for r in renglones):
        for r in renglones:
            corrido += cb.signo * (r["abono"] - r["cargo"])
            if corrido != r["saldo_corrido"]:
                pista = (f" El saldo corrido se rompe en el renglón {r['n']} ({r['fecha_op']:%d/%m} {r['descripcion'][:30]}): "
                         f"debería ser {fm(corrido)} y el banco dice {fm(r['saldo_corrido'])}.")
                break
        if not pista and calculado == saldo_fin:
            pista = ""
    if calculado != saldo_fin or pista:
        formula = "abonos − cargos" if cb.signo == 1 else "cargos − abonos"
        raise ErrorBanco("BAN-SALDO", f"El corte no cuadra: saldo inicial {fm(saldo_ini)} + {formula} = {fm(calculado)}; el estado dice "
                                      f"{fm(saldo_fin)} (diferencia {fm(abs(calculado - saldo_fin))}). Falta o sobra un renglón: "
                                      f"no se importó nada (V-38).{pista}")
    return abonos, cargos


def importar_corte(cb, nombre, contenido: bytes, *, clase="corte", saldo_ini=None, saldo_fin=None, fecha_ini=None, fecha_fin=None,
                   confirmo=None):
    """F04.1/F04.2 · Importa un corte bancario. Si no cuadra o contradice lo ya importado, no entra nada y el rechazo
    queda en la bitácora. Repetir el mismo corte no duplica: devuelve el existente con `nuevo=False`."""
    try:
        _exigir("importar_banco", "Tu función consulta: los estados bancarios los importa el auxiliar o el contador.")
        # El archivo se lee ANTES de tomar el candado de la empresa: un PDF grande no detiene las demás escrituras.
        mapeo = mapeo_vigente(cb.mapeo_clave)
        lectura = leer_estado(nombre, contenido, mapeo.definicion)
        return _importar_corte(cb, nombre, contenido, clase, saldo_ini, saldo_fin, fecha_ini, fecha_fin, confirmo, mapeo, lectura)
    except ErrorBanco as e:
        _registrar_rechazo("CORTE_RECHAZADO", {"cuenta": cb.cuenta_id, "archivo": str(nombre)[:200], "codigo": e.codigo, "mensaje": e.mensaje,
                                              "huella": hashlib.sha256(contenido).hexdigest()})
        raise


def _misma_cuenta(cb, leida):
    """La cuenta que el estado dice ser: su clave, su alias, su terminación o un número (cuenta o CLABE) que termina en ella."""
    t = _normal(leida)
    if t in {_normal(cb.cuenta_id), _normal(cb.alias), _normal(cb.terminacion)}:
        return True
    digitos = re.sub(r"\D", "", str(leida or ""))
    return bool(cb.terminacion) and len(digitos) >= len(cb.terminacion) and digitos.endswith(re.sub(r"\D", "", cb.terminacion) or "\0")


@transaccion_empresa
def _registrar_rechazo(evento, detalle):
    registrar(evento, detalle)


@transaccion_empresa
def _importar_corte(cb, nombre, contenido, clase, saldo_ini, saldo_fin, fecha_ini, fecha_fin, confirmo, mapeo, lectura):
    ctx = actual()
    _exigir("importar_banco", "Tu función consulta: los estados bancarios los importa el auxiliar o el contador.")
    if clase not in ("corte", "definitivo"):
        raise ErrorBanco("BAN-DATOS", "Un estado es un corte diario o el estado definitivo del mes.")
    if cb.estado != "activa":
        raise ErrorBanco("BAN-CUENTA", f"La cuenta {cb.alias} está inactiva.")
    definicion = mapeo.definicion
    formatos = definicion.get("fechas") or ["%Y-%m-%d"]
    meta = dict(lectura.meta)
    # DEC-32 · El original gobierna: lo tecleado sólo completa lo que el archivo no trae. Si ambos existen, deben coincidir.
    nombres = {"saldo_ini": "saldo inicial", "saldo_fin": "saldo final", "fecha_ini": "fecha inicial", "fecha_fin": "fecha final"}
    for k, v in (("saldo_ini", saldo_ini), ("saldo_fin", saldo_fin), ("fecha_ini", fecha_ini), ("fecha_fin", fecha_fin)):
        if v in (None, ""):
            continue
        if meta.get(k) in (None, ""):
            meta[k] = v
            continue
        if k.startswith("saldo"):
            tecleado, original = _dec(v, f"el {nombres[k]} capturado"), _dec(meta[k], f"el {nombres[k]}")
            if tecleado != original:
                raise ErrorBanco("BAN-SALDO", f"El {nombres[k]} capturado ({fm(tecleado)}) no es el que trae el archivo ({fm(original)}). "
                                              "El original gobierna: quita la captura o revisa que sea el estado correcto.")
        else:
            tecleado = _fecha(v, ["%Y-%m-%d"] + list(formatos), f"la {nombres[k]} capturada")
            original = _fecha(meta[k], formatos, f"la {nombres[k]}")
            if tecleado != original:
                raise ErrorBanco("BAN-FECHA", f"La {nombres[k]} capturada ({tecleado:%d/%m/%Y}) no es la que trae el archivo "
                                              f"({original:%d/%m/%Y}). El original gobierna: quita la captura o revisa el archivo.")
    # La cuenta debe pertenecer al RFC de la ruta (contrato §8.1): un estado de otra empresa o de otra cuenta no entra.
    if _texto(meta.get("rfc")) and _texto(meta.get("rfc")).upper() != ctx.rfc:
        raise ErrorBanco("BAN-RFC", f"El corte es de {_texto(meta.get('rfc')).upper()[:13]} y estás en {ctx.rfc}: no se importó.")
    if _texto(meta.get("cuenta")) and not _misma_cuenta(cb, meta.get("cuenta")):
        raise ErrorBanco("BAN-CUENTA", f"El corte dice ser de la cuenta «{_texto(meta.get('cuenta'))[:40]}» y lo estás cargando en {cb.alias}"
                                       + (f" (terminación {cb.terminacion})." if cb.terminacion else "."))
    # F14.2 · El periodo que el banco escribe arriba («del … al …») debe ser el de la carga.
    if meta.get("periodo_leido"):
        p_ini, p_fin = (_fecha(x, ["%Y-%m-%d"], "el periodo del estado") for x in meta["periodo_leido"])
        c_ini = _fecha(meta["fecha_ini"], ["%Y-%m-%d"] + list(formatos), "la fecha inicial") if meta.get("fecha_ini") not in (None, "") else p_ini
        c_fin = _fecha(meta["fecha_fin"], ["%Y-%m-%d"] + list(formatos), "la fecha final") if meta.get("fecha_fin") not in (None, "") else p_fin
        if (p_ini, p_fin) != (c_ini, c_fin):
            raise ErrorBanco("BAN-PERIODO", f"El estado dice cubrir del {p_ini:%d/%m/%Y} al {p_fin:%d/%m/%Y} y la carga es del {c_ini:%d/%m/%Y} al "
                                            f"{c_fin:%d/%m/%Y}: no se importó nada.")
        meta.setdefault("fecha_ini", p_ini.isoformat())
        meta.setdefault("fecha_fin", p_fin.isoformat())
        if meta.get("fecha_ini") in (None, ""):
            meta["fecha_ini"] = p_ini.isoformat()
        if meta.get("fecha_fin") in (None, ""):
            meta["fecha_fin"] = p_fin.isoformat()
    renglones = _renglones(cb, lectura, definicion)
    if meta.get("saldo_ini") in (None, "") or meta.get("saldo_fin") in (None, ""):
        raise ErrorBanco("BAN-SALDO", "El corte no trae saldo inicial y saldo final: sin ellos no se puede cotejar (V-38).")
    s_ini, s_fin = _dec(meta["saldo_ini"], "el saldo inicial"), _dec(meta["saldo_fin"], "el saldo final")
    fechas = [r["fecha_op"] for r in renglones]
    f_ini = _fecha(meta["fecha_ini"], formatos, "la fecha inicial") if meta.get("fecha_ini") not in (None, "") else (min(fechas) if fechas else None)
    f_fin = _fecha(meta["fecha_fin"], formatos, "la fecha final") if meta.get("fecha_fin") not in (None, "") else (max(fechas) if fechas else None)
    if f_ini is None or f_fin is None or f_fin < f_ini:
        raise ErrorBanco("BAN-FECHA", "El corte necesita su fecha inicial y final.")
    fuera = next((r for r in renglones if not f_ini <= r["fecha_op"] <= f_fin), None)
    if fuera is not None:
        raise ErrorBanco("BAN-FECHA", f"El renglón {fuera['n']} ({fuera['fecha_op']:%d/%m/%Y}) está fuera del corte {f_ini:%d/%m/%Y}–{f_fin:%d/%m/%Y}.")
    if not renglones and s_ini != s_fin:
        raise ErrorBanco("BAN-SALDO", f"Un corte sin movimientos sólo se acepta si su saldo no cambia: inicial {fm(s_ini)}, final {fm(s_fin)}.")
    abonos, cargos = _cotejar(cb, s_ini, s_fin, renglones)

    fa, _ = guardar_original(nombre, contenido, origen="banco")
    corte_id = f"{ctx.rfc}|{cb.cuenta_id}|{f_ini.isoformat()}|{f_fin.isoformat()}" + ("|definitivo" if clase == "definitivo" else "")
    candado(f"banco|{cb.cuenta_id}")
    existente = CorteBancario.objects.filter(corte_id=corte_id).first()
    if existente is not None:
        if existente.hash_archivo != fa.huella and (existente.saldo_ini, existente.saldo_fin, existente.abonos, existente.cargos,
                                                    existente.renglones) != (s_ini, s_fin, abonos, cargos, len(renglones)):
            raise ErrorBanco("BAN-CORTE", f"Ya existe el corte {f_ini:%d/%m}–{f_fin:%d/%m} de {cb.alias} con otro contenido "
                                          f"(saldo final {fm(existente.saldo_fin)}). El original no se sustituye: revisa el archivo.")
        registrar("CORTE_REPETIDO", {"corte": corte_id, "archivo": fa.nombre, "huella": fa.huella, "efectos": 0})
        return ResultadoCorte(existente, False, 0, existente.renglones, lectura=lectura)
    # Continuidad: el corte del día siguiente empieza donde terminó el anterior. Si son contiguos y no coinciden, uno de
    # los dos no es el original de esta cuenta: no entra (lo que falta ENTRE cortes no contiguos se ve en la conciliación).
    un_dia = timedelta(days=1)
    previo = CorteBancario.objects.filter(cuenta_bancaria=cb, clase=clase, fecha_fin=f_ini - un_dia).order_by("-id").first()
    if previo is not None and previo.saldo_fin != s_ini:
        raise ErrorBanco("BAN-CONTINUIDAD", f"El corte anterior de {cb.alias} terminó el {previo.fecha_fin:%d/%m/%Y} con saldo {fm(previo.saldo_fin)} "
                                            f"y éste empieza el {f_ini:%d/%m/%Y} con {fm(s_ini)} (diferencia {fm(abs(previo.saldo_fin - s_ini))}): "
                                            "no se importó nada.")
    siguiente = CorteBancario.objects.filter(cuenta_bancaria=cb, clase=clase, fecha_ini=f_fin + un_dia).order_by("-id").first()
    if siguiente is not None and siguiente.saldo_ini != s_fin:
        raise ErrorBanco("BAN-CONTINUIDAD", f"El corte siguiente de {cb.alias} empieza el {siguiente.fecha_ini:%d/%m/%Y} con saldo "
                                            f"{fm(siguiente.saldo_ini)} y éste termina el {f_fin:%d/%m/%Y} con {fm(s_fin)} "
                                            f"(diferencia {fm(abs(siguiente.saldo_ini - s_fin))}): no se importó nada.")

    # Deduplicación: por el ID del banco o, si no lo trae, por huella y ordinal entre renglones idénticos (dos pagos iguales se conservan).
    vistos, plan, ids = {}, [], set()
    for r in renglones:
        if r["id_banco"]:
            mov_id = r["id_banco"]
            if mov_id in ids:
                raise ErrorBanco("BAN-DUP", f"El ID {mov_id} aparece dos veces en el mismo corte (renglón {r['n']}).")
        else:
            vistos[r["huella"]] = k = vistos.get(r["huella"], 0) + 1
            mov_id = "H-" + hashlib.sha256(f"{r['huella']}|{k}".encode()).hexdigest()[:20]
        ids.add(mov_id)
        plan.append((r, mov_id))
    conocidos = {m.mov_id: m for m in MovimientoBancario.objects.filter(mov_id__in=ids)}
    for r, mov_id in plan:
        m = conocidos.get(mov_id)
        if m is not None and (m.cuenta_bancaria_id, m.fecha_op, m.cargo, m.abono) != (cb.id, r["fecha_op"], r["cargo"], r["abono"]):
            raise ErrorBanco("BAN-DUP", f"El ID {mov_id} ya existe con otros datos ({m.fecha_op:%d/%m/%Y}, cargo {fm(m.cargo)}, abono {fm(m.abono)}): "
                                        f"el renglón {r['n']} lo contradice. El original no se edita.")
    nuevos = sum(1 for _, mov_id in plan if mov_id not in conocidos)
    corte = CorteBancario.objects.create(
        corte_id=corte_id, cuenta_bancaria=cb, clase=clase, signo=cb.signo, fecha_ini=f_ini, fecha_fin=f_fin, saldo_ini=s_ini, saldo_fin=s_fin,
        abonos=abonos, cargos=cargos, renglones=len(renglones), nuevos=nuevos, reconocidos=len(renglones) - nuevos, origen=lectura.origen,
        fuente=fa, hash_archivo=fa.huella, mapeo_clave=mapeo.clave, mapeo_version=mapeo.version,
        preparo=_texto(meta.get("preparo"))[:80] or ctx.nombre_usuario, confirmo=confirmo or ctx.nombre_usuario)
    for r, mov_id in plan:
        m = conocidos.get(mov_id)
        nuevo = m is None
        if nuevo:
            m = MovimientoBancario.objects.create(
                cuenta_bancaria=cb, mov_id=mov_id, id_banco=r["id_banco"], corte=corte, ordinal=r["n"], fecha_op=r["fecha_op"],
                fecha_valor=r["fecha_valor"], referencia=r["referencia"], descripcion=r["descripcion"], cargo=r["cargo"], abono=r["abono"],
                saldo_corrido=r["saldo_corrido"], importe_original=r["importe_original"], moneda=r["moneda"], huella=r["huella"])
        CorteMovimiento.objects.create(corte=corte, ordinal=r["n"], movimiento=m, nuevo=nuevo)
        r["movimiento"] = m
    hallazgos = _diferencias_del_definitivo(corte, [m for _, m in ((r, r["movimiento"]) for r, _ in plan)]) if clase == "definitivo" else []
    registrar("CORTE_IMPORTADO", {"corte": corte_id, "cuenta": cb.cuenta_id, "clase": clase, "origen": lectura.origen, "archivo": fa.nombre,
                                  "huella": fa.huella, "mapeo": [mapeo.clave, mapeo.version], "saldo_ini": str(s_ini), "saldo_fin": str(s_fin),
                                  "abonos": str(abonos), "cargos": str(cargos), "renglones": len(renglones), "nuevos": nuevos,
                                  "reconocidos": len(renglones) - nuevos, "hallazgos": [h["codigo"] for h in hallazgos]})
    for h in hallazgos:
        registrar("BK-DIF", {"corte": corte_id, **{k: str(v) for k, v in h.items()}})
    for r, _ in plan:
        r["mov_id"] = r["movimiento"].mov_id
    lectura.movimientos = [r for r, _ in plan]
    # F15.2 · MA-06 · lo que cumple una regla aprobada (o es la otra pierna de un traspaso) nace con su propuesta.
    from . import reglas_banco
    aplicadas = reglas_banco.al_importar(corte)
    return ResultadoCorte(corte, True, nuevos, len(renglones) - nuevos, hallazgos, lectura, aplicadas)


def _diferencias_del_definitivo(corte, movimientos):
    """BK-DIF · El estado definitivo del mes contra los cortes diarios ya importados: lo que uno trae y el otro no."""
    hallazgos = []
    suyos = {m.id for m in movimientos}
    for m in MovimientoBancario.objects.filter(cuenta_bancaria=corte.cuenta_bancaria, fecha_op__range=(corte.fecha_ini, corte.fecha_fin)).exclude(
            id__in=suyos):
        hallazgos.append(dict(codigo="BK-DIF", mov=m.mov_id, mensaje=f"{m.mov_id} ({m.fecha_op:%d/%m}, {fm(m.importe)}) venía en un corte diario "
                                                                    "y no aparece en el estado definitivo."))
    nuevos = [m for m in movimientos if m.corte_id == corte.id]
    hay_diarios = CorteBancario.objects.filter(cuenta_bancaria=corte.cuenta_bancaria, clase="corte", fecha_ini__lte=corte.fecha_fin,
                                               fecha_fin__gte=corte.fecha_ini).exists()
    if hay_diarios:
        for m in nuevos:
            hallazgos.append(dict(codigo="BK-DIF", mov=m.mov_id, mensaje=f"{m.mov_id} ({m.fecha_op:%d/%m}, {fm(m.importe)}) aparece en el estado "
                                                                        "definitivo y no venía en los cortes diarios."))
    ultimo = CorteBancario.objects.filter(cuenta_bancaria=corte.cuenta_bancaria, clase="corte", fecha_fin=corte.fecha_fin).order_by("-id").first()
    if ultimo is not None and ultimo.saldo_fin != corte.saldo_fin:
        hallazgos.append(dict(codigo="BK-DIF", mov="", mensaje=f"Saldo final del definitivo {fm(corte.saldo_fin)} ≠ último corte diario "
                                                               f"{fm(ultimo.saldo_fin)} (diferencia {fm(abs(corte.saldo_fin - ultimo.saldo_fin))})."))
    return hallazgos


# ══════════════════════════════════════════════════════════════════ El hecho bancario: un movimiento o una partida en tránsito
@dataclass
class Hecho:
    """Lo que se identifica: un renglón del estado o una partida que el banco aún no refleja (cheque entregado, depósito hecho)."""
    clave: str
    cuenta_bancaria: CuentaBancaria
    fecha: date
    importe: Decimal
    es_abono: bool
    descripcion: str
    mov: MovimientoBancario | None = None
    partida: PartidaTransito | None = None

    @property
    def fuente_id(self):
        return self.mov.corte.fuente_id if self.mov is not None else None


def hecho_de(x):
    if isinstance(x, Hecho):
        return x
    if isinstance(x, MovimientoBancario):
        return Hecho(x.mov_id, x.cuenta_bancaria, x.fecha_op, x.importe, x.es_abono, x.descripcion, mov=x)
    if isinstance(x, PartidaTransito):
        return Hecho(x.clave, x.cuenta_bancaria, x.fecha_libro, x.importe, x.tipo == "deposito", x.concepto, partida=x)
    raise ErrorBanco("LAY-DATOS", "Se identifica un movimiento del banco o una partida en tránsito.")


def hecho_por_clave(clave):
    m = MovimientoBancario.objects.filter(mov_id=clave).select_related("cuenta_bancaria", "corte").first()
    if m is not None:
        return hecho_de(m)
    t = PartidaTransito.objects.filter(clave=clave).select_related("cuenta_bancaria").first()
    return hecho_de(t) if t is not None else None


def layout_vigente(clave):
    """Sólo la versión mayor confirmada es vigente (V-46)."""
    return LayoutVersion.objects.filter(mov_id=clave, estado="confirmado").order_by("-version").first()


def _referencias(h):
    """Con qué referencia puede estar en libros este hecho: su ID, la clave de su traspaso o la partida en tránsito que lo anticipó."""
    refs = [h.clave]
    lay = layout_vigente(h.clave)
    if lay is not None and lay.naturaleza == "traspaso" and lay.clave:
        refs.append(lay.clave)
    if h.mov is not None:
        refs += list(PartidaTransito.objects.filter(movimiento=h.mov).values_list("clave", flat=True))
    return refs


def lineas_en_libros(h):
    """Líneas publicadas en la cuenta bancaria que registran este hecho."""
    return list(PolizaLinea.objects.filter(cuenta_id=h.cuenta_bancaria.cuenta_id, documento__in=_referencias(h)).select_related("poliza").order_by("id"))


def en_libros(h):
    return sum((l.debe - l.haber for l in lineas_en_libros(h)), CERO) != 0


# ══════════════════════════════════════════════════════════════════ F04.3 · Layout: identificar un movimiento
@dataclass
class ResultadoLayout:
    layout: LayoutVersion
    nuevo: bool
    propuesta: Propuesta | None = None
    rectificacion: Rectificacion | None = None
    aviso: str = ""


def _importe_layout(v, donde):
    if isinstance(v, float):
        raise ErrorBanco("LAY-IMPORTE", "Los importes del layout son decimales exactos.")
    d = _decimal_estricto(v)
    if d is None or d <= 0 or d != d.quantize(CENT):
        raise ErrorBanco("LAY-IMPORTE", f"Importe inválido en {donde}: «{v}».")
    return d.quantize(CENT)


def _funcion(clave):
    f = CuentaFuncion.objects.filter(funcion=clave).first()
    if f is None:
        raise ErrorBanco("LAY-FUNCION", f"Falta la cuenta de función «{clave}»: la define el contador.")
    return f.cuenta_id


def _contenido_layout(lay):
    return (lay.naturaleza, lay.tercero_id, lay.clave or "",
            sorted((x.documento_id or 0, x.cuenta_id or "", str(x.uuid_cfdi or ""), x.importe, x.concepto) for x in lay.aplicaciones.all()),
            lay.tipo_cambio, lay.tc_fuente)


@transaccion_empresa
def identificar(movimiento, naturaleza, *, aplicaciones=(), desglose=(), clave=None, evidencia, origen="despacho", nota="", fuente=None,
                preparo=None, tc=None, tc_fuente=None):
    """Confirma una versión del layout de un movimiento y prepara su propuesta (M23: sólo entonces se generan propuestas).

    `aplicaciones`: [(DocumentoCartera, importe)] · `desglose`: [(cuenta, importe, concepto)] para lo que no es factura.
    La suma debe ser el importe del movimiento. Si el movimiento ya está contabilizado, la versión nueva abre el
    recorrido de rectificación (A36): no hay otra póliza de banco ni otra venta (RQ-30).
    """
    ctx = actual()
    _exigir("identificar_banco", "Tu función consulta: el layout lo confirma el auxiliar o el contador.")
    h = hecho_de(movimiento)
    candado(f"layout|{h.clave}")
    evidencia, nota = " ".join(str(evidencia or "").split()), " ".join(str(nota or "").split())
    if not evidencia:
        raise ErrorBanco("LAY-DATOS", "El layout necesita la evidencia de quién lo indicó (correo, ficha, contrato, CFDI).")
    if naturaleza not in NATURALEZAS or origen not in ("cliente", "despacho", "mixto"):
        raise ErrorBanco("LAY-DATOS", "Naturaleza u origen del layout no admitidos.")
    banco = h.cuenta_bancaria.tipo == "banco"
    if banco and ((naturaleza in SOLO_ABONO and not h.es_abono) or (naturaleza in SOLO_CARGO and h.es_abono)):
        raise ErrorBanco("LAY-NATURALEZA", f"{h.clave} es un {'abono' if h.es_abono else 'cargo'} de {fm(h.importe)}: no puede ser "
                                           f"«{NATURALEZAS[naturaleza].lower()}». El original gobierna el hecho bancario (DEC-32).")
    if naturaleza == "pendiente" and not puede(ctx.rol, "aprobar_por_identificar"):
        raise ErrorBanco("LAY-PERMISO", "Llevar un movimiento a «por identificar» (205-99) lo aprueba el contador.")
    if h.mov is not None:
        ligada = PartidaTransito.objects.filter(movimiento=h.mov).first()
        if ligada is not None:
            # El renglón sólo confirma que el banco reflejó la partida: lo que está en libros es la partida, con su layout.
            raise ErrorBanco("LAY-LIGADO", f"{h.clave} es el reflejo en el banco de la partida en tránsito {ligada.clave}: su identificación "
                                           f"se corrige en la partida (layout de {ligada.clave}), no en el renglón.")
    publicado = en_libros(h)
    apls, tercero, cfdis = [], None, []
    for i, (doc, importe) in enumerate(aplicaciones, start=1):
        if isinstance(doc, DocumentoFiscal):
            # F15.1 · DEC-38: el CFDI PUE del mismo día aún sin provisión se nombra por su UUID (propuesta combinada).
            cfdis.append((doc, _importe_layout(importe, f"el renglón {i}")))
            continue
        d = doc if isinstance(doc, DocumentoCartera) else DocumentoCartera.objects.filter(pk=doc).first()
        if d is None:
            raise ErrorBanco("LAY-DOCUMENTO", f"El documento del renglón {i} no existe en esta empresa.")
        apls.append((d, _importe_layout(importe, f"el renglón {i}")))

    desg = []
    for i, renglon in enumerate(desglose, start=1):
        cuenta, importe, concepto = (list(renglon) + [""])[:3]
        cta = Cuenta.objects.filter(codigo=str(cuenta or "").strip()).first()
        if cta is None or not cta.afectable or cta.estado != "activa":
            raise ErrorBanco("LAY-CUENTA", f"La cuenta {cuenta} del desglose no existe o no es afectable.")
        if cta.codigo == h.cuenta_bancaria.cuenta_id:
            raise ErrorBanco("LAY-CUENTA", "El desglose no puede ir a la misma cuenta bancaria del movimiento.")
        desg.append((cta.codigo, _importe_layout(importe, f"el desglose {i}"), " ".join(str(concepto or "").split())))
    clave = " ".join(str(clave or "").split()) or None
    if cfdis:
        from . import pue_combinada
        doc_f, importe_f = cfdis[0]
        if publicado:
            raise ErrorBanco("LAY-PUE", f"{h.clave} ya está contabilizado: su layout se corrige con una rectificación, no con una propuesta "
                                        f"combinada. Valida primero la provisión de {doc_f.referencia}.")
        motivo = pue_combinada.por_que_no(doc_f, h, importe_f, naturaleza, len(cfdis) + len(apls) + len(desg))
        if motivo:
            raise ErrorBanco("LAY-PUE", motivo)

    # ── Reglas por naturaleza
    if naturaleza in ("cobro", "pago") and cfdis:
        tercero = cfdis[0][0].tercero
    elif naturaleza in ("cobro", "pago"):
        tipo = "CXC" if naturaleza == "cobro" else "CXP"
        if not apls:
            raise ErrorBanco("LAY-DATOS", f"Un {naturaleza} se aplica al menos a un documento. Si no se sabe a cuál, pide la aclaración.")
        if any(d.tipo != tipo for d, _ in apls):
            raise ErrorBanco("LAY-DOCUMENTO", f"Un {naturaleza} se aplica a facturas de {'clientes' if tipo == 'CXC' else 'proveedores'}.")
        if len({d.tercero_id for d, _ in apls}) != 1:
            raise ErrorBanco("LAY-TERCERO", "Las facturas de un mismo movimiento son de un solo tercero.")
        tercero = apls[0][0].tercero
    elif apls or cfdis:
        raise ErrorBanco("LAY-DATOS", f"«{NATURALEZAS[naturaleza]}» no se aplica a facturas: usa cobro o pago.")
    if naturaleza == "traspaso":
        otra = CuentaBancaria.objects.filter(cuenta_id=desg[0][0]).first() if len(desg) == 1 else None
        if clave is None or otra is None:
            raise ErrorBanco("LAY-TRASPASO", "Un traspaso lleva su clave (TR-…) y la otra cuenta bancaria: son dos piernas del mismo dinero.")
        _exigir_clave_de_traspaso_libre(h, clave, publicado)
    if naturaleza == "anticipo":
        doc_f = DocumentoFiscal.objects.filter(uuid=clave).first() if clave and re.fullmatch(r"[0-9a-fA-F-]{36}", clave) else None
        if doc_f is None or doc_f.rol != "emitido" or doc_f.total != h.importe:
            raise ErrorBanco("LAY-ANTICIPO", "Un anticipo se liga al CFDI de anticipo emitido por ese mismo importe: indica su UUID.")
        desg, clave = [], str(doc_f.uuid)
    if naturaleza == "prestamo":
        pr = Prestamo.objects.filter(clave=clave).first() if clave else None
        if pr is None:
            raise ErrorBanco("LAY-PRESTAMO", "Un préstamo se liga a su contrato registrado. Sin contrato va a aclaración y, si el contador "
                                             "lo aprueba, a depósitos por identificar (205-99).")
        desg = desg or [(pr.cuenta_id, h.importe, f"Préstamo {pr.clave} (contrato {pr.contrato})")]
        tercero = pr.tercero
        _exigir_dentro_del_contrato(h, pr, desg)
    if naturaleza == "pendiente":
        desg = desg or [(_funcion("deposito.por_identificar"), h.importe, "Movimiento por identificar, aprobado por el contador")]
    if naturaleza == "nomina":
        # F12 · M33: la dispersión liquida el pasivo de SU nómina; sin provisión aprobada el egreso se queda en conciliación.
        from . import nomina
        try:
            clave, desg = nomina.desglose_de_dispersion(h, clave, desg, publicado)
        except nomina.ErrorNomina as e:
            raise ErrorBanco(e.codigo, e.mensaje)
    # F04FX · con moneda extranjera el layout guarda el tipo del movimiento; sus renglones van en la moneda del documento.
    try:
        tc, tc_fuente = dolares.reglas_de_layout(h, naturaleza, apls, desg, publicado, tc, tc_fuente)
    except dolares.ErrorDolares as e:
        raise ErrorBanco(e.codigo, e.mensaje)
    en_otra_moneda = tc is not None and h.cuenta_bancaria.moneda == actual().empresa.moneda_registro
    if naturaleza != "anticipo" and not en_otra_moneda:
        total = sum((i for _, i in apls), CERO) + sum((i for _, i, _ in desg), CERO) + sum((i for _, i in cfdis), CERO)
        if total != h.importe:
            raise ErrorBanco("LAY-SUMA", f"Las aplicaciones suman {fm(total)} y el movimiento {h.clave} es de {fm(h.importe)} "
                                         f"(diferencia {fm(abs(total - h.importe))}).")
    if not publicado:
        usado = {}
        for d, importe in apls:
            usado[d.id] = usado.get(d.id, CERO) + importe
            if usado[d.id] > _saldo_doc(d):
                raise ErrorBanco("LAY-SALDO", f"{d.folio} tiene saldo {_moneda_doc(d)}{fm(_saldo_doc(d))}: no alcanza para {fm(usado[d.id])}. "
                                              "El excedente se identifica aparte (anticipo o saldo a favor), con soporte.")

    # ── Versión nueva (si cambió algo)
    vigente = layout_vigente(h.clave)
    # F15.1 · el renglón por UUID de una combinada ya publicada nombra al documento que esa póliza dio de alta: es el mismo.
    por_uuid = {str(x.uuid_cfdi) for x in vigente.aplicaciones.all() if x.uuid_cfdi} if vigente is not None else set()
    def _renglon(d, i):
        return (0, "", str(d.uuid_cfdi), i, "") if d.uuid_cfdi and str(d.uuid_cfdi) in por_uuid else (d.id, "", "", i, "")
    nuevo_contenido = (naturaleza, tercero.id if tercero else None, clave or "",
                       sorted([_renglon(d, i) for d, i in apls] + [(0, c, "", i, con) for c, i, con in desg]
                              + [(0, "", str(d.uuid), i, "") for d, i in cfdis]), tc, tc_fuente)
    if vigente is not None and _contenido_layout(vigente) == nuevo_contenido:
        if h.mov is not None and AclaracionBancaria.objects.filter(movimiento=h.mov, estado="abierta").exists():
            # La aclaración se respondió «queda como estaba»: se cierra y el movimiento recupera su propuesta.
            _cerrar_aclaracion(h, f"Se confirma el layout v{vigente.version} sin cambios: {evidencia}")
            return ResultadoLayout(vigente, False, propuesta=None if publicado else _preparar(h, vigente),
                                   aviso=f"El layout v{vigente.version} se confirma sin cambios: la aclaración queda respondida.")
        return ResultadoLayout(vigente, False, propuesta=_propuesta_viva(h.clave, vigente), aviso="El layout ya estaba confirmado así: 0 efectos.")
    repuestos = list(ValeCaja.objects.filter(reposicion=h.clave).order_by("id"))
    if repuestos:
        folios = ", ".join(v.folio for v in repuestos)
        if publicado:
            raise ErrorBanco("LAY-REPOSICION", f"{h.clave} es la reposición ya contabilizada de los vales {folios}: no se reidentifica. Si la "
                                               "póliza está mal, el contador la revierte con su contrapartida y entonces se identifica de nuevo.")
        # La reposición se había identificado y nadie la validó: los vales vuelven a estar por reponer.
        ValeCaja.objects.filter(pk__in=[v.pk for v in repuestos]).update(reposicion=None)
        registrar("REPOSICION_LIBERADA", {"mov": h.clave, "vales": [v.folio for v in repuestos]})
    previas = list(LayoutVersion.objects.select_for_update().filter(mov_id=h.clave))
    version = max((v.version for v in previas), default=0) + 1
    LayoutVersion.objects.filter(mov_id=h.clave, estado="confirmado").update(estado="sustituido")
    from django.utils import timezone
    # Nace en borrador, recibe sus renglones y se confirma: desde ahí la base ya no admite editarlo ni agregarle renglones (V-46).
    lay = LayoutVersion.objects.create(mov_id=h.clave, version=version, estado="borrador", origen=origen, preparo=preparo or ctx.nombre_usuario,
                                       confirmo=ctx.nombre_usuario, confirmado_en=timezone.now(), evidencia=evidencia, naturaleza=naturaleza,
                                       tercero=tercero, clave=clave, partida=h.partida, fuente=fuente, nota=nota, tipo_cambio=tc,
                                       tc_fuente=tc_fuente)
    filas, n = [], 0
    for d, importe in apls:
        n += 1
        filas.append(LayoutAplicacion(layout_version=lay, linea=n, documento=d, importe=importe, saldo_anterior=_saldo_doc(d),
                                      saldo_posterior=max(_saldo_doc(d) - importe, CERO) if not publicado else None))
    for cuenta, importe, concepto in desg:
        n += 1
        filas.append(LayoutAplicacion(layout_version=lay, linea=n, cuenta_id=cuenta, importe=importe, concepto=concepto))
    for d, importe in cfdis:
        n += 1
        filas.append(LayoutAplicacion(layout_version=lay, linea=n, uuid_cfdi=d.uuid, importe=importe, saldo_anterior=d.total,
                                      saldo_posterior=d.total - importe))
    LayoutAplicacion.objects.bulk_create(filas)
    LayoutVersion.objects.filter(pk=lay.pk).update(estado="confirmado")
    lay.estado = "confirmado"
    registrar("LAYOUT_CONFIRMADO", {"mov": h.clave, "version": version, "naturaleza": naturaleza, "origen": origen, "evidencia": evidencia,
                                    "aplicaciones": [[d.folio, str(i)] for d, i in apls] + [[d.referencia, str(i), str(d.uuid)] for d, i in cfdis],
                                    "desglose": [[c, str(i)] for c, i, _ in desg],
                                    "clave": clave, "ya_contabilizado": publicado})
    _cerrar_aclaracion(h, f"Identificado con el layout v{version}: {evidencia}")
    # F15.3 · una comisión con el CFDI del banco ligado que cambia de layout suelta la liga; una comisión nueva busca su CFDI.
    from . import ligas_cfdi
    if vigente is not None:
        ligas_cfdi.soltar_movimiento(h.clave, version)
    if naturaleza == "comision" and h.cuenta_bancaria.rfc_cfdi and h.mov is not None:
        ligas_cfdi.ligar_comisiones(h.fecha.strftime("%Y-%m"), h.cuenta_bancaria)
    res = ResultadoLayout(lay, True)
    if publicado:
        res.rectificacion = _solicitar_rectificacion(h, vigente, lay)
        res.aviso = (f"{h.clave} ya está contabilizado: el layout v{version} abre una rectificación que aprueba el contador. "
                     "No se crea otro depósito ni otra venta (RQ-30).") if res.rectificacion is not None else ""
    else:
        res.propuesta = _preparar(h, lay)
    return res


def _exigir_clave_de_traspaso_libre(h, clave, publicado):
    """Una clave de traspaso nombra UN traspaso: dos piernas del mismo dinero. No se reutiliza para otro."""
    otras = sorted(set(LayoutVersion.objects.filter(estado="confirmado", naturaleza="traspaso", clave=clave).exclude(mov_id=h.clave)
                       .values_list("mov_id", flat=True)))
    if len(otras) > 1:
        raise ErrorBanco("LAY-TRASPASO", f"El traspaso {clave} ya tiene sus dos piernas ({', '.join(otras)}): {h.clave} necesita otra clave.")
    hecha = (Propuesta.objects.filter(evento_tipo=EVENTO["traspaso"], evento_origen=clave, estado="validada", poliza__isnull=False)
             .select_related("poliza").order_by("-id").first())
    if hecha is None or publicado or Poliza.objects.filter(revierte_a=hecha.poliza).exists():
        return
    mias = list(PolizaLinea.objects.filter(poliza=hecha.poliza, cuenta_id=h.cuenta_bancaria.cuenta_id))
    es_abono = bool(mias) and sum((l.debe - l.haber for l in mias), CERO) > 0
    importe = sum(((l.importe_original if l.importe_original is not None else l.debe + l.haber) for l in mias), CERO)
    if not mias or es_abono != h.es_abono or importe != h.importe or any(l.documento not in (clave, h.clave) for l in mias):
        raise ErrorBanco("LAY-TRASPASO", f"El traspaso {clave} ya está contabilizado ({hecha.poliza.folio}) y {h.clave} no es su otra pierna "
                                         "(cuenta, sentido o importe): usa otra clave.")


def _exigir_dentro_del_contrato(h, pr, desg):
    """§8.3 · Un préstamo se compara con su contrato: no se dispone más de lo contratado ni se paga más capital del dispuesto."""
    if h.cuenta_bancaria.moneda != pr.moneda:
        return                                        # en otra moneda lo compara el contador (F04FX)
    capital = sum((i for c, i, _ in desg if c == pr.cuenta_id), CERO)
    if h.es_abono and capital != h.importe:
        raise ErrorBanco("LAY-PRESTAMO", f"La disposición del préstamo {pr.clave} entra completa a su cuenta ({pr.cuenta_id}): el desglose "
                                         f"lleva {fm(capital)} de {fm(h.importe)}.")
    dispuesto = pagado = CERO
    for lay in LayoutVersion.objects.filter(estado="confirmado", naturaleza="prestamo", clave=pr.clave).exclude(mov_id=h.clave):
        otro = hecho_por_clave(lay.mov_id)
        suyo = sum((x.importe for x in lay.aplicaciones.all() if x.cuenta_id == pr.cuenta_id), CERO)
        if otro is not None and otro.es_abono:
            dispuesto += suyo
        elif otro is not None:
            pagado += suyo
    if h.es_abono and dispuesto + capital > pr.importe:
        raise ErrorBanco("LAY-PRESTAMO", f"El contrato {pr.contrato} ampara {fm(pr.importe)}: ya se dispusieron {fm(dispuesto)} y este depósito "
                                         f"de {fm(capital)} lo rebasa por {fm(dispuesto + capital - pr.importe)}. El excedente necesita su propio "
                                         "contrato o va a aclaración.")
    if not h.es_abono and pagado + capital > dispuesto:
        raise ErrorBanco("LAY-PRESTAMO", f"Del préstamo {pr.clave} se han dispuesto {fm(dispuesto)} y pagado {fm(pagado)} de capital: este pago "
                                         f"lleva {fm(capital)} de capital y lo rebasa por {fm(pagado + capital - dispuesto)}. Lo que no es "
                                         "capital va a su cuenta de intereses.")


def _saldo_doc(d):
    """Saldo del documento en SU moneda: unidades si es en moneda extranjera (F04FX), pesos si no."""
    return d.insoluto if d.total_original is None else d.insoluto_original


def _moneda_doc(d):
    return "" if d.total_original is None else f"{d.moneda} "


def _propuesta_viva(clave, lay=None):
    origenes = [clave] + ([lay.clave] if lay is not None and lay.clave else [])
    return (Propuesta.objects.filter(evento_origen__in=origenes).filter(Q(evento_tipo__in=EVENTOS_BANCO) | Q(evento_tipo="ANTICIPO"))
            .exclude(estado="obsoleta").order_by("-id").first())


# ══════════════════════════════════════════════════════════════════ Propuesta de un movimiento identificado
def _etiqueta(h):
    return f"{h.cuenta_bancaria.alias} · {h.fecha:%d/%m} · {h.descripcion[:60]}".strip(" ·")


def _lineas_de(h, lay, referencia_banco=None):
    """Líneas que dice el layout, sin la línea del banco: aplicaciones a documentos (con su IVA, DEC-41) y desglose por cuenta."""
    filas = list(lay.aplicaciones.select_related("documento").order_by("linea"))
    apls = [(x.documento, x.importe) for x in filas if x.documento_id is not None]
    desg = [(x.cuenta_id, x.importe, x.concepto) for x in filas if x.documento_id is None and x.cuenta_id]
    contra = "haber" if h.es_abono else "debe"
    lineas, aplicaciones = [], []
    if apls:
        cheque = (h.partida is not None and h.partida.tipo == "cheque" and h.mov is None
                  and parametros.entero("iva.cheque_al_cobro", h.fecha) == 1)
        base = cartera.propuesta_de_aplicacion(h.clave, h.fecha, h.cuenta_bancaria.cuenta_id, apls, clase="cheque" if cheque else None)
        lineas = [l for l in base["lineas"] if not (l["cuenta"] == h.cuenta_bancaria.cuenta_id and not l.get("documento"))]
        aplicaciones = base["aplicaciones"]
    for cuenta, importe, concepto in desg:
        ref = referencia_banco if CuentaBancaria.objects.filter(cuenta_id=cuenta).exists() else None
        if lay.naturaleza == "nomina" and lay.clave:
            ref = lay.clave                              # F12 · M33: el cargo al pasivo lleva la clave de su nómina
        lineas.append(linea(cuenta, concepto=concepto, **({"documento": ref} if ref else {}), **{contra: f"{importe:.2f}"}))
    return lineas, aplicaciones


def _ordenar(lineas):
    """Cargos primero, abonos después (como se lee una póliza)."""
    return [l for l in lineas if Decimal(str(l.get("debe") or 0)) > 0] + [l for l in lineas if Decimal(str(l.get("debe") or 0)) == 0]


def _contenido(h, lay):
    """La propuesta que corresponde al layout vigente: (evento, origen, contenido, pendiente, referencia)."""
    nat = lay.naturaleza
    cta = h.cuenta_bancaria.cuenta_id
    evento_tipo, origen = EVENTO[nat], h.clave
    pendiente = ""
    ref_otra = None
    fecha = h.fecha
    if nat == "traspaso":
        origen = lay.clave
        # La otra pierna, si ya llegó con la misma clave: su renglón respalda la línea de la otra cuenta.
        otra = (LayoutVersion.objects.filter(estado="confirmado", naturaleza="traspaso", clave=lay.clave).exclude(mov_id=h.clave)
                .order_by("-id").first())
        ref_otra = lay.clave
        if otra is not None:
            ho = hecho_por_clave(otra.mov_id)
            mia = lay.aplicaciones.first()
            if ho is None or ho.es_abono == h.es_abono or ho.importe != h.importe or ho.cuenta_bancaria.cuenta_id != mia.cuenta_id:
                pendiente = (f"Las dos piernas del traspaso {lay.clave} no coinciden (importe, sentido o cuenta): revisa "
                             f"{h.clave} y {otra.mov_id}.")
            else:
                ref_otra = ho.clave
                fecha = min(h.fecha, ho.fecha) if not h.es_abono else ho.fecha
    lado = "debe" if h.es_abono else "haber"
    if lay.tipo_cambio is not None:
        # F04FX.2 · liquidación con moneda extranjera: unidades, valor en libros y diferencia cambiaria realizada.
        try:
            lineas, aplicaciones, banco = dolares.liquidacion(h, lay, ref_otra)
        except dolares.ErrorDolares as e:
            lineas, aplicaciones, banco, pendiente = [], [], linea(cta, documento=h.clave, **{lado: f"{h.importe:.2f}"}), e.mensaje
    else:
        lineas, aplicaciones = _lineas_de(h, lay, ref_otra)
        banco = linea(cta, documento=h.clave, **{lado: f"{h.importe:.2f}"})
    cargos = [l for l in lineas if Decimal(str(l.get("debe") or 0)) > 0]
    abonos = [l for l in lineas if Decimal(str(l.get("debe") or 0)) == 0]
    lineas = [banco] + cargos + abonos if h.es_abono else cargos + [banco] + abonos
    if nat in ("cobro", "pago"):
        folios = ", ".join(dict.fromkeys(x.documento.folio for x in lay.aplicaciones.all() if x.documento_id))
        concepto = f"{'Cobro' if nat == 'cobro' else 'Pago'} {h.clave} aplicado a {folios}"
    elif nat == "traspaso":
        concepto = f"Traspaso {lay.clave}: {h.cuenta_bancaria.alias} {'←' if h.es_abono else '→'} {lay.aplicaciones.first().cuenta_id}"
    else:
        concepto = f"{NATURALEZAS[nat]} ({h.clave}): {h.descripcion[:80]}".rstrip(": ")
    if lay.nota:
        concepto += f" · {lay.nota}"
    if h.cuenta_bancaria.tipo == "tarjeta" or nat == "caja":
        tipo = "diario"
    elif nat == "traspaso":
        tipo = "egreso"
    else:
        tipo = "ingreso" if h.es_abono else "egreso"
    soporte = f"estado de {h.cuenta_bancaria.alias}" if h.mov is not None else f"partida en tránsito {h.clave}"
    contenido = propuesta(tipo, fecha.isoformat(), concepto, dict(tipo=evento_tipo, origen=origen, version=1, referencia=origen), lineas,
                          evidencia=f"{soporte} + layout v{lay.version}: {lay.evidencia}", aplicaciones=aplicaciones,
                          **({"fuente_id": h.fuente_id} if h.fuente_id else {}))
    return evento_tipo, origen, contenido, pendiente


def _retirar_ajenas(h, lay):
    """V-46 · Sólo el layout vigente genera propuesta. Un traspaso o un anticipo viven bajo otra clave (TR-…, el UUID del
    CFDI): si el layout del movimiento cambió de naturaleza o de clave, esa propuesta ya no corresponde y se retira; la
    otra pierna del traspaso y el CFDI del anticipo recuperan la suya, sin este renglón."""
    from . import preparacion
    cta = h.cuenta_bancaria.cuenta_id
    ajenas = list(Propuesta.objects.select_for_update(of=("self",)).filter(estado__in=VIVAS, contenido__lineas__contains=[{"cuenta": cta, "documento": h.clave}])
                  .filter(Q(evento_tipo="ANTICIPO") | Q(evento_tipo=EVENTO["traspaso"])).select_related("documento"))
    for v in ajenas:
        if lay.clave and v.evento_origen == lay.clave and (v.evento_tipo == "ANTICIPO") == (lay.naturaleza == "anticipo") and (
                lay.naturaleza in ("anticipo", "traspaso")):
            continue                                  # es la del layout vigente: la decide el resto de `_preparar`
        if not preparacion.detener(v, f"El layout de {h.clave} cambió a la versión {lay.version} ({NATURALEZAS[lay.naturaleza].lower()})."):
            continue
        if v.evento_tipo == "ANTICIPO":
            if v.documento is not None:
                preparacion.preparar(v.documento)     # vuelve a esperar el renglón del banco que lo identifique
        else:
            otra = (LayoutVersion.objects.filter(estado="confirmado", naturaleza="traspaso", clave=v.evento_origen).exclude(mov_id=h.clave)
                    .order_by("-id").first())
            ho = hecho_por_clave(otra.mov_id) if otra is not None else None
            if ho is not None and not en_libros(ho):
                _preparar(ho, otra)


def _preparar(h, lay):
    """Deja UNA propuesta viva para el movimiento, con la huella de lo que se mostrará. Si el layout cambió, la anterior
    queda obsoleta y nace la versión siguiente (A36 · «Borrador: se recalcula la propuesta»)."""
    from . import clasificacion, preparacion
    ctx = actual()
    if h.mov is not None and AclaracionBancaria.objects.filter(movimiento=h.mov, estado="abierta").exists():
        return None                                   # A39 · mientras la aclaración esté abierta, el movimiento no genera propuesta
    _retirar_ajenas(h, lay)
    if lay.naturaleza == "anticipo":
        # El anticipo nace de su CFDI (M25): su propuesta toma la cuenta y el renglón del banco de este layout.
        for v in Propuesta.objects.filter(evento_origen=h.clave, evento_tipo__in=EVENTOS_BANCO, estado__in=VIVAS):
            preparacion.detener(v, f"El layout v{lay.version} identifica {h.clave} como anticipo de cliente.")
        doc = DocumentoFiscal.objects.filter(uuid=lay.clave).first()
        return preparacion.preparar(doc) if doc is not None else None
    from . import pue_combinada
    extra = None
    if pue_combinada.renglon(lay) is not None:
        evento_tipo, origen, contenido, pendiente, extra = pue_combinada.contenido(h, lay)
    else:
        evento_tipo, origen, contenido, pendiente = _contenido(h, lay)
    doc = extra["doc"] if extra else None
    clave_i = clave_idempotente(ctx.rfc, evento_tipo, origen, 1)
    candado(f"idem|{clave_i}")
    huella = huella_propuesta(contenido)
    regla = f"Layout v{lay.version} · {NATURALEZAS[lay.naturaleza].lower()} · {lay.origen}"
    if doc is not None:
        regla += f" · PUE combinada (DEC-38) · {extra['regla']}"
    liberados = []
    for v in Propuesta.objects.select_for_update().filter(evento_origen__in=[h.clave, origen], evento_tipo__in=EVENTOS_BANCO, estado__in=VIVAS):
        if (v.evento_tipo, v.evento_origen, v.hash, v.pendiente) == (evento_tipo, origen, huella, pendiente):
            return v
        if preparacion.detener(v, f"El layout de {h.clave} cambió a la versión {lay.version}.") and v.documento_id and (
                doc is None or v.documento_id != doc.id):
            liberados.append(v.documento)             # F15.1 · el CFDI que salió de la combinada recupera su provisión
    validada = Propuesta.objects.filter(evento_tipo=evento_tipo, evento_origen=origen, estado="validada").first()
    if validada is not None:
        return validada
    ultima = Propuesta.objects.filter(evento_tipo=evento_tipo, evento_origen=origen).order_by("-version").first()
    orden = ("N1", 0, 0, Decimal("0"), h.importe)
    if doc is not None:
        orden = (clasificacion.orden_de(doc.total, extra["clas"]) if extra["clas"] is not None
                 else preparacion._orden_de_venta(extra["regla"], doc.total))
    nueva = Propuesta.objects.create(documento=doc, evento_tipo=evento_tipo, evento_origen=origen, version=(ultima.version if ultima else 0) + 1,
                                     clave_idem=clave_i, hash=huella, contenido=contenido, regla_version=regla, referencia=origen,
                                     fecha=date.fromisoformat(contenido["fecha"]), total=h.importe, pendiente=pendiente,
                                     preparada_por=ctx.nombre_usuario, nivel=orden[0], evidencia_k=orden[1], evidencia_n=orden[2],
                                     confianza=orden[3], exposicion=orden[4])
    if doc is not None:
        if extra["clas"] is not None:
            clasificacion.guardar_lineas(nueva, extra["clas"])
        for v in Propuesta.objects.filter(evento_tipo="PROVISION", evento_origen=str(doc.uuid), estado__in=VIVAS):
            preparacion.detener(v, f"{doc.referencia} se paga el mismo día ({h.clave}): va en la propuesta combinada (DEC-38).")
    estado = clasificacion.estado_por_aclaracion(nueva)
    if estado != "preparada":                        # una aclaración pedida o respondida en la bandeja sobrevive a la versión nueva
        Propuesta.objects.filter(pk=nueva.pk).update(estado=estado)
        nueva.estado = estado
    registrar("PROPUESTA_LISTA", {"propuesta": nueva.id, "documento": origen, "version": nueva.version, "huella": huella, "regla": regla,
                                  "pendiente": pendiente, "nivel": nueva.nivel, "movimiento": h.clave,
                                  **({"combinada": str(doc.uuid)} if doc is not None else {})})
    from . import senales
    senales.al_nacer(nueva)                          # F14.6 · AG-09 si carga gastos sin CFDI (con IA)
    for d in liberados:
        preparacion.preparar(d)
    return nueva


def preparar_movimiento(h, lay):
    """La propuesta del movimiento con su layout vigente (la usa `preparacion` cuando el CFDI va en una combinada, F15.1)."""
    return _preparar(h, lay)


def documentos_del_layout(lay):
    """[(documento_id, importe)] de los renglones que van a documentos. El renglón por UUID (F15.1 · DEC-38) es el documento
    de cartera que su póliza combinada dio de alta; mientras no exista, su id es None."""
    filas = [x for x in lay.aplicaciones.all() if x.documento_id is not None or x.uuid_cfdi is not None]
    por_uuid = {str(d.uuid_cfdi): d.id for d in DocumentoCartera.objects.filter(uuid_cfdi__in=[x.uuid_cfdi for x in filas if x.uuid_cfdi])}
    return [(x.documento_id if x.documento_id else por_uuid.get(str(x.uuid_cfdi)), x.importe) for x in filas]


# ══════════════════════════════════════════════════════════════════ F04.4 · Rectificación (DEC-31 · RQ-30 · A36)
def _solicitar_rectificacion(h, anterior, nuevo):
    """El layout vN+1 llegó con el movimiento ya contabilizado: se abre la rectificación, que aprueba el contador.

    «evento» (sin póliza) si el cobro sólo cambia de documento dentro del mismo tercero, la misma cuenta y el mismo IVA;
    «reclasificacion» (con póliza del contador) en cualquier otro caso.
    """
    ctx = actual()
    vivas = _aplicaciones_vivas(h.clave)
    lineas_banco = lineas_en_libros(h)
    poliza = vivas[0].poliza if vivas else (lineas_banco[0].poliza if lineas_banco else None)
    if poliza is None:
        return None
    # Llega un layout más nuevo: la rectificación pendiente anterior ya no puede aprobarse.
    sustituir_rectificaciones(h.clave)
    filas = list(nuevo.aplicaciones.select_related("documento").order_by("linea"))
    de = [dict(documento_id=a.documento_id, folio=a.documento.folio, importe=f"{a.importe:.2f}", iva=f"{a.iva_trasladado:.2f}") for a in vivas]
    a_ = [dict(documento_id=x.documento_id, folio=x.documento.folio, importe=f"{x.importe:.2f}") if x.documento_id else
          dict(cuenta=x.cuenta_id, importe=f"{x.importe:.2f}", concepto=x.concepto) for x in filas]
    if sorted((x["documento_id"], x["importe"]) for x in de) == sorted((x.get("documento_id"), x["importe"]) for x in a_) and all(
            "documento_id" in x for x in a_) and anterior is not None and anterior.naturaleza == nuevo.naturaleza:
        return None                                   # dice lo mismo que lo publicado: no hay nada que rectificar
    clase = "reclasificacion"
    if vivas and filas and all(x.documento_id for x in filas) and all(a.clase != "cheque" and a.poliza_id == poliza.id for a in vivas):
        mismos = ({a.documento.cuenta_id for a in vivas} == {x.documento.cuenta_id for x in filas}
                  and {a.documento.tercero_id for a in vivas} == {x.documento.tercero_id for x in filas}
                  and len({a.documento.cuenta_id for a in vivas}) == 1)
        if mismos:
            # ¿Cambia el IVA trasladado? Se calcula sobre los saldos como quedarían al devolver lo anterior.
            saldo = {a.documento_id: [a.documento.insoluto, a.documento.iva_pendiente - a.documento.iva_en_transito] for a in vivas}
            for x in filas:
                saldo.setdefault(x.documento_id, [x.documento.insoluto, x.documento.iva_pendiente - x.documento.iva_en_transito])
            for a in vivas:
                saldo[a.documento_id][0] += a.importe
                saldo[a.documento_id][1] += a.iva_trasladado
            iva_nuevo = CERO
            for x in filas:
                s = saldo[x.documento_id]
                iva = iva_de_aplicacion(x.documento.total, x.documento.iva, s[0], s[1], x.importe)
                s[0] -= x.importe
                s[1] -= iva
                iva_nuevo += iva
            if iva_nuevo == sum((a.iva_trasladado for a in vivas), CERO):
                clase = "evento"
    rect = Rectificacion.objects.create(mov_id=h.clave, layout_anterior=anterior.version if anterior else 0, layout_nuevo=nuevo.version,
                                        clase=clase, poliza=poliza, detalle={"de": de, "a": a_, "evidencia": nuevo.evidencia},
                                        solicitada_por=ctx.nombre_usuario)
    registrar("RECTIFICACION_SOLICITADA", {"rectificacion": rect.id, "mov": h.clave, "layout_anterior": rect.layout_anterior,
                                           "layout_nuevo": rect.layout_nuevo, "clase": clase, "poliza": poliza.folio})
    return rect


def propuesta_de_rectificacion(rect):
    """Póliza de reclasificación de una rectificación (A36): lo que el movimiento tenía en libros —sin su línea del banco—
    se devuelve, y entra lo que dice el layout nuevo. El banco no se toca (RQ-30). La valida el contador."""
    h = hecho_por_clave(rect.mov_id)
    lay = LayoutVersion.objects.filter(mov_id=rect.mov_id, version=rect.layout_nuevo).first()
    if h is None or lay is None:
        raise ErrorBanco("BAN-RECT", "La rectificación perdió su movimiento o su layout.")
    cta = h.cuenta_bancaria.cuenta_id
    vivas = _aplicaciones_vivas(rect.mov_id)
    # Lo que hoy está en libros por este movimiento: su póliza y las reclasificaciones aprobadas, sin la línea del banco.
    # (La póliza de la rectificación es la de la aplicación viva: tras una primera reclasificación ya no es la del banco.)
    polizas = ({l.poliza_id for l in lineas_en_libros(h)} | {rect.poliza_id}
               | set(Rectificacion.objects.filter(mov_id=rect.mov_id, estado="aprobada", poliza_ajuste__isnull=False)
                     .values_list("poliza_ajuste_id", flat=True)))
    control = {d.cuenta_id for d in DocumentoCartera.objects.filter(cuenta__in=PolizaLinea.objects.filter(poliza_id__in=polizas).values("cuenta_id"))}
    neto = {}
    for l in PolizaLinea.objects.filter(poliza_id__in=polizas).order_by("poliza_id", "renglon"):
        if l.cuenta_id == cta or l.cuenta_id in control:
            continue                                  # el banco no se toca; la cartera se devuelve por aplicación, no por línea
        neto[l.cuenta_id] = neto.get(l.cuenta_id, CERO) + l.haber - l.debe          # espejo
    lineas = [linea(a.documento.cuenta_id, documento=a.documento.folio,
                    **{cartera.TIPOS_DOCUMENTO[a.documento.tipo][1]: f"{a.importe:.2f}"}) for a in vivas]
    nuevas, aplicaciones = _lineas_de(_sin_partida(h), lay)
    # Las aplicaciones nuevas se calculan sobre el saldo como quedará al devolver las anteriores.
    if aplicaciones:
        docs = {x.documento_id: x.documento for x in lay.aplicaciones.select_related("documento") if x.documento_id}
        for a in vivas:
            if a.documento_id in docs:
                docs[a.documento_id].insoluto += a.importe
                docs[a.documento_id].iva_pendiente += a.iva_trasladado
        base = cartera.propuesta_de_aplicacion(h.clave, h.fecha, cta, [(docs[x.documento_id], x.importe) for x in
                                                                     lay.aplicaciones.order_by("linea") if x.documento_id])
        aplicaciones = base["aplicaciones"]
        por_doc = [l for l in base["lineas"] if l.get("documento")]
        otras = [l for l in base["lineas"] if not l.get("documento") and l["cuenta"] != cta]
        nuevas = por_doc + otras + [l for l in nuevas if l["cuenta"] not in {x["cuenta"] for x in por_doc + otras}]
    for l in nuevas:
        if l.get("documento"):
            lineas.append(l)
        else:
            neto[l["cuenta"]] = neto.get(l["cuenta"], CERO) + Decimal(str(l.get("debe") or 0)) - Decimal(str(l.get("haber") or 0))
    for cuenta, importe in sorted(neto.items()):
        if importe:
            lineas.append(linea(cuenta, **{"debe" if importe > 0 else "haber": f"{abs(importe):.2f}"}))
    hoy = _fecha_de_efecto(rect)
    return propuesta("diario", hoy.isoformat(), f"Rectificación de {rect.mov_id}: layout v{rect.layout_anterior} → v{rect.layout_nuevo}",
                     dict(tipo="RECTIFICA_APLICACION", origen=rect.mov_id, version=rect.layout_nuevo, referencia=rect.mov_id), _ordenar(lineas),
                     evidencia=f"Layout v{rect.layout_nuevo}: {lay.evidencia}", aplicaciones=aplicaciones, rectificacion_id=rect.id,
                     devoluciones=[dict(aplicacion_id=a.id) for a in vivas])


def _sin_partida(h):
    return Hecho(h.clave, h.cuenta_bancaria, h.fecha, h.importe, h.es_abono, h.descripcion, mov=h.mov, partida=None)


def _fecha_de_efecto(rect):
    """La reclasificación se fecha el día de la póliza original si su periodo sigue abierto; si no, hoy (efecto en el periodo actual)."""
    from despacho import reloj
    from .models import Periodo
    per = Periodo.objects.filter(anio_mes=rect.poliza.periodo).first()
    return rect.poliza.fecha_economica if per is not None and per.estado == "abierto" else reloj.hoy()


def rectificaciones(estado="pendiente"):
    return list(Rectificacion.objects.filter(estado=estado).select_related("poliza").order_by("id"))


def ficha_rectificacion(rect):
    """Lo que el contador ve antes de aprobar: de dónde sale, a dónde va, saldo de cada documento antes y después, y la póliza si la hay."""
    ids = [x["documento_id"] for x in rect.detalle.get("de", [])] + [x["documento_id"] for x in rect.detalle.get("a", []) if "documento_id" in x]
    docs = {d.id: d for d in DocumentoCartera.objects.filter(pk__in=ids).select_related("tercero")}
    efecto = {i: [docs[i], docs[i].insoluto, docs[i].insoluto] for i in dict.fromkeys(ids) if i in docs}      # primero de dónde sale
    if rect.estado == "pendiente":
        for x in rect.detalle.get("de", []):
            efecto[x["documento_id"]][2] += Decimal(x["importe"])
        for x in rect.detalle.get("a", []):
            if "documento_id" in x:
                efecto[x["documento_id"]][2] -= Decimal(x["importe"])
    contenido = propuesta_de_rectificacion(rect) if rect.clase == "reclasificacion" and rect.estado == "pendiente" else None
    return dict(rect=rect, efecto=[dict(doc=d, antes=a, despues=b, alcanza=b >= 0) for d, a, b in efecto.values()], contenido=contenido,
                huella=huella_propuesta(contenido) if contenido else huella_rectificacion(rect),
                anterior=LayoutVersion.objects.filter(mov_id=rect.mov_id, version=rect.layout_anterior).first(),
                nuevo=LayoutVersion.objects.filter(mov_id=rect.mov_id, version=rect.layout_nuevo).first())


def aprobar_rectificacion(rect, motivo, huella_vista, rfc_ruta, periodo=None, en_periodo_actual=None):
    """El contador aprueba la rectificación: evento sin póliza, o póliza de reclasificación por `contabilizar()`.
    Devuelve (rectificación, póliza o None). Los rechazos son `Rechazo` (R01, R02, R03, C03, C11, C12)."""
    from .contabilidad import contabilizar, rectificar_aplicacion
    if rect.clase == "evento":
        r, _ = rectificar_aplicacion(rect.id, motivo=motivo, huella_vista=huella_vista, rfc_ruta=rfc_ruta, en_periodo_actual=en_periodo_actual)
        return r, None
    from .contabilidad import Rechazo
    motivo = " ".join(str(motivo or "").split())
    if not motivo:
        raise Rechazo("C12", "Indica el motivo de la rectificación: queda en la póliza y en la bitácora.",
                      "Escribe quién corrigió el folio y con qué evidencia.")
    base = propuesta_de_rectificacion(rect)
    vista = huella_vista == huella_propuesta(base)          # lo que el contador vio es la póliza sin su motivo
    contenido = dict(base, evidencia=motivo)
    res = contabilizar(contenido, clave_idem=clave_idempotente(actual().rfc, "RECTIFICA_APLICACION", rect.mov_id, rect.layout_nuevo),
                       huella_vista=huella_propuesta(contenido) if vista else "", rfc_ruta=rfc_ruta, periodo=periodo or contenido["fecha"][:7])
    rect.refresh_from_db()
    return rect, res


# ══════════════════════════════════════════════════════════════════ Candidatos y aclaraciones (M23 · A39)
def candidatos(h, limite=30):
    """Facturas con saldo a las que podría aplicarse el movimiento, para prellenar el layout. Nunca se elige sola una:
    ni por importe ni por antigüedad (M23). `exacto` marca las que coinciden en saldo; `empate` avisa si son varias."""
    h = hecho_de(h)
    tipo = "CXC" if h.es_abono else "CXP"
    docs = list(DocumentoCartera.objects.filter(tipo=tipo, insoluto__gt=0, fecha__lte=h.fecha).select_related("tercero").order_by("fecha", "id"))
    descripcion = _normal(h.descripcion)
    salida = []
    for d in docs:
        nombrado = bool(d.tercero.rfc and d.tercero.rfc.lower() in descripcion) or _normal(d.folio) in descripcion.split()
        salida.append(dict(doc=d, exacto=d.insoluto == h.importe, nombrado=nombrado))
    salida.sort(key=lambda x: (not x["nombrado"], not x["exacto"], x["doc"].fecha, x["doc"].id))
    exactos = [x for x in salida if x["exacto"]]
    return dict(tipo=tipo, lista=salida[:limite], exactos=len(exactos), empate=len(exactos) > 1, total=len(salida))


def _habiles_despues(fecha, n):
    d = fecha
    while n > 0:
        d += timedelta(days=1)
        if calendario.es_habil(d):
            n -= 1
    return d


@transaccion_empresa
def pedir_aclaracion(movimiento, motivo, detalle=None):
    """A39 · El movimiento no se puede identificar con lo que hay (empate de importes, folio vacío, sin contrato): se pregunta.
    Mientras esté abierta, el movimiento no genera propuesta."""
    from despacho import reloj
    ctx = actual()
    _exigir("identificar_banco", "Tu función consulta: la aclaración la pide el auxiliar o el contador.")
    h = hecho_de(movimiento)
    if h.mov is None:
        raise ErrorBanco("ACL-DATOS", "La aclaración se pide sobre un renglón del estado bancario.")
    motivo = " ".join(str(motivo or "").split())
    if not motivo:
        raise ErrorBanco("ACL-DATOS", "Escribe qué se necesita aclarar.")
    abierta = AclaracionBancaria.objects.filter(movimiento=h.mov, estado="abierta").first()
    if abierta is not None:
        return abierta
    if en_libros(h):
        raise ErrorBanco("ACL-DATOS", f"{h.clave} ya está contabilizado: una corrección entra como nueva versión del layout.")
    dias = parametros.entero("banco.dias_aclaracion", reloj.hoy())
    if dias is None:
        raise ErrorBanco("ACL-PLAZO", "Falta el parámetro «banco.dias_aclaracion»: lo define el contador.")
    n = AclaracionBancaria.objects.count() + 1
    acl = AclaracionBancaria.objects.create(clave=f"ACL-{n:04d}", movimiento=h.mov, motivo=motivo, detalle=detalle or {},
                                            vence=_habiles_despues(reloj.hoy(), dias), pedida_por=ctx.nombre_usuario)
    registrar("ACLARACION_BANCARIA", {"clave": acl.clave, "mov": h.clave, "motivo": motivo, "vence": acl.vence.isoformat()})
    from . import preparacion
    for v in Propuesta.objects.select_for_update().filter(estado__in=VIVAS, contenido__lineas__contains=[
            {"cuenta": h.cuenta_bancaria.cuenta_id, "documento": h.clave}]):
        preparacion.detener(v, f"{acl.clave}: se pidió aclaración sobre {h.clave}. Mientras esté abierta no hay propuesta (A39).")
    return acl


def _cerrar_aclaracion(h, respuesta, estado="respondida"):
    from django.utils import timezone
    if h.mov is None:
        return
    for acl in AclaracionBancaria.objects.filter(movimiento=h.mov, estado="abierta"):
        AclaracionBancaria.objects.filter(pk=acl.pk).update(estado=estado, respuesta=respuesta, respondida_por=actual().nombre_usuario,
                                                            respondida_en=timezone.now())
        registrar("ACLARACION_BANCARIA_RESPONDIDA", {"clave": acl.clave, "mov": h.clave, "estado": estado, "respuesta": respuesta})


@transaccion_empresa
def aprobar_por_identificar(aclaracion, motivo):
    """El contador decide que el movimiento se registre como «por identificar» (205-99) mientras llega la respuesta."""
    _exigir("aprobar_por_identificar", "Llevar un movimiento a «por identificar» (205-99) lo aprueba el contador.")
    motivo = " ".join(str(motivo or "").split())
    if aclaracion.estado != "abierta" or not motivo:
        raise ErrorBanco("ACL-DATOS", "La aclaración ya está resuelta o falta el motivo.")
    h = hecho_de(aclaracion.movimiento)
    _cerrar_aclaracion(h, motivo, estado="por_identificar")
    return identificar(aclaracion.movimiento, "pendiente", evidencia=f"{aclaracion.clave} sin respuesta: {motivo}")


def aclaraciones(estado="abierta"):
    return list(AclaracionBancaria.objects.filter(estado=estado).select_related("movimiento", "movimiento__cuenta_bancaria").order_by("vence", "id"))


# ══════════════════════════════════════════════════════════════════ Importar el layout del cliente (hoja Aplicaciones)
def importar_layout(lectura, fuente=None, canal=None):
    """Contrato §8.1 · Cada movimiento con renglones en la hoja «Aplicaciones» se confirma si es resoluble sin elegir.

    Devuelve un renglón por movimiento: confirmado, aclaración (ACL), rechazado (con el motivo) o sin cambios. Un
    movimiento rechazado no detiene a los demás: cada layout es una confirmación independiente.
    La plantilla con candidatos (F14.3, columna «confirma») sigue sus propias reglas: `_importar_confirmaciones`.
    """
    if (lectura.meta or {}).get("plantilla"):
        return _importar_confirmaciones(lectura, fuente, canal)
    por_mov = {}
    for a in lectura.aplicaciones:
        mov_id = _texto(a.get("mov_id")).lstrip("'")
        # Un renglón de la plantilla que el cliente dejó en blanco no es una instrucción: el movimiento sigue sin identificar.
        if mov_id and any(_texto(a.get(k)) for k in ("uuid", "folio", "importe_aplicado")):
            por_mov.setdefault(mov_id, []).append(a)
    naturalezas = {r.get("mov_id"): r.get("naturaleza") for r in lectura.movimientos if isinstance(r, dict) and r.get("mov_id")}
    resultados = []
    for mov_id, filas in por_mov.items():
        try:
            resultados.append(_layout_de_archivo(mov_id, filas, naturalezas.get(mov_id), fuente))
        except ErrorBanco as e:
            _registrar_rechazo("LAYOUT_RECHAZADO", {"mov": mov_id, "codigo": e.codigo, "mensaje": e.mensaje})
            resultados.append(dict(mov_id=mov_id, estado="rechazado", mensaje=f"{e.codigo} · {e.mensaje}"))
    return resultados


def leer_layout(nombre, contenido):
    """Lee sólo la hoja «Aplicaciones» del contrato (Excel) o un CSV con esas columnas. No escribe."""
    try:
        return _leer_layout(nombre, contenido)
    except ErrorBanco:
        raise
    except Exception as e:
        raise _ilegible(e)


def _leer_layout(nombre, contenido):
    if contenido[:2] == b"PK":
        import openpyxl
        try:
            wb = openpyxl.load_workbook(io.BytesIO(contenido), read_only=True, data_only=True)
        except Exception:
            raise ErrorBanco("BAN-FORMATO", "El archivo no es un libro de Excel legible (.xlsx).")
        hojas = {_normal(n): wb[n] for n in wb.sheetnames}
        hoja = hojas.get("aplicaciones") or wb[wb.sheetnames[0]]
        filas = [list(f) for f in hoja.iter_rows(values_only=True) if any(_texto(c) for c in f)]
        origen = "Excel"
    elif str(nombre or "").lower().endswith((".csv", ".txt")):
        try:
            texto = contenido.decode("utf-8-sig")
        except UnicodeDecodeError:
            texto = contenido.decode("latin-1")
        primera = next((l for l in texto.splitlines() if l.strip()), "")
        filas = [f for f in csv.reader(io.StringIO(texto), delimiter=max(",;\t|", key=primera.count)) if any(_texto(c) for c in f)]
        origen = "CSV"
    else:
        raise ErrorBanco("BAN-FORMATO", "El layout se recibe en Excel (.xlsx, hoja «Aplicaciones») o en CSV.")
    filas = [f for f in filas if not _texto(f[0]).startswith("#")]          # la plantilla prellenada trae un renglón de contexto
    campos = [_normal(c).replace(" ", "_") for c in filas[0]] if filas else []
    if "mov_id" not in campos or "importe_aplicado" not in campos:
        raise ErrorBanco("BAN-FORMATO", "El layout necesita al menos las columnas mov_id e importe_aplicado del contrato (§8.1).")
    if len(filas) - 1 > MAX_RENGLONES:
        raise ErrorBanco("BAN-FORMATO", f"El layout trae más de {MAX_RENGLONES:,} renglones: divídelo.")
    # F14.3 · La plantilla con candidatos trae la columna «confirma»: entonces sólo cuenta el renglón confirmado.
    plantilla = "confirma" in campos
    leidas = COLUMNAS_APLICACION + (COLUMNAS_CONFIRMACION if plantilla else ())
    return Lectura(origen, {"plantilla": plantilla} if plantilla else {}, [],
                   [{c: f[i] for i, c in enumerate(campos) if c in leidas and i < len(f)} for f in filas[1:]])


def importar_archivo_layout(nombre, contenido, canal=None):
    """El layout que manda el cliente: se conserva el original y cada movimiento se confirma, se pregunta o se rechaza por separado.
    `canal` es el del buzón por el que llegó (la evidencia «correo» de la plantilla lo exige)."""
    _exigir("identificar_banco", "Tu función consulta: el layout lo confirma el auxiliar o el contador.")
    lectura = leer_layout(nombre, contenido)
    fa, _ = guardar_original(nombre, contenido, origen="layout")
    return importar_layout(lectura, fuente=fa, canal=canal)


def plantilla_layout(cb, periodo):
    """M23 · Plantilla prellenada: un renglón por movimiento aún sin layout, con lo que el banco dijo. El cliente llena
    folio o UUID y devuelve el archivo; el sistema nunca elige la factura por él. Devuelve (texto CSV, renglones).
    F14.3 · Al final van, sólo como información, la marca, el puntaje, el motivo y el candidato (columnas que el lector del
    contrato ignora: en el CSV el cliente sigue escribiendo él mismo el folio). La plantilla con «confirma» es la de Excel."""
    salida = io.StringIO()
    w = csv.writer(salida, lineterminator="\r\n")
    w.writerow(["# RFC", actual().rfc, "cuenta", cb.alias, "periodo", periodo])
    w.writerow(list(COLUMNAS_APLICACION) + ["fecha_op", "descripcion", "sentido", "importe_movimiento"] + list(COLUMNAS_INFORMATIVAS))
    n = 0
    for f in movimientos(cb, periodo):
        if f["estado"] not in ("sin_identificar", "aclaracion"):
            continue
        m = f["mov"]
        p = puntaje_candidatos(m)
        c = p["candidatos"][0] if len(p["candidatos"]) == 1 else None
        w.writerow([celda_csv(m.mov_id), 1, "", "", "", "", m.moneda, "", "", "", "cliente", "", 1, "", m.fecha_op.isoformat(),
                    celda_csv(m.descripcion), "abono" if m.es_abono else "cargo", f"{m.importe:.2f}", p["marca"], p["puntaje"],
                    celda_csv(p["motivo"]), celda_csv(c["doc"].folio) if c else "", c["doc"].uuid_cfdi or "" if c else "",
                    c["doc"].tercero.rfc if c else "", f"{c['doc'].insoluto:.2f}" if c else ""])
        n += 1
    return salida.getvalue(), n


# ══════════════════════════════════════════════════════════════════ F14.3 · MA-02 · Candidatos con puntaje y confirmación del cliente
COLUMNAS_INFORMATIVAS = ("marca", "puntaje", "motivo", "candidato_folio", "candidato_uuid", "candidato_rfc", "candidato_saldo")
COLUMNAS_CONFIRMACION = ("confirma", "importe_movimiento") + COLUMNAS_INFORMATIVAS
COLUMNAS_PLANTILLA = ("mov_id", "linea", "fecha_op", "descripcion", "sentido", "importe_movimiento", "marca", "puntaje", "motivo",
                      "candidato_folio", "candidato_uuid", "candidato_rfc", "candidato_saldo", "confirma", "folio", "uuid", "rfc_tercero",
                      "importe_aplicado", "evidencia", "autor")
MARCAS = ("empate", "sin_candidato", "unico")                     # orden de la plantilla: lo que pide atención primero
COMBINACION_MAXIMA = 3                                              # parcialidades: hasta 3 facturas del mismo tercero
DOCUMENTOS_COMBINABLES = 12                                         # por tercero, para que la búsqueda no explote
SI = {"si", "sí", "s", "x", "ok", "confirmo", "confirmado", "correcto"}
NO = {"no", "n"}
EVIDENCIAS = {"columna": "la columna «confirma» de la plantilla devuelta", "correo": "la plantilla devuelta por el correo autorizado del cliente"}


def _similitud(nombre, descripcion):
    """Qué tanto aparece el nombre del tercero en la descripción del banco: 1 si está literal; si no, la mejor razón de
    difflib contra las ventanas de palabras del mismo largo (un banco trunca o abrevia)."""
    n, d = _normal(nombre), _normal(descripcion)
    if not n or not d:
        return Decimal(0)
    if n in d:
        return Decimal(1)
    pn, pd = n.split(), d.split()
    mejor = 0.0
    for largo in {len(pn), max(1, len(pn) - 1)}:
        for i in range(max(1, len(pd) - largo + 1)):
            mejor = max(mejor, difflib.SequenceMatcher(None, n, " ".join(pd[i:i + largo])).ratio())
    return Decimal(str(round(mejor, 4)))


@dataclass
class _PorProvisionar:
    """Un CFDI vigente con su provisión viva aún sin validar, con la forma de un documento de cartera para la plantilla."""
    folio: str
    uuid_cfdi: object
    tercero: object
    tercero_id: int
    insoluto: Decimal
    fecha: date
    por_provisionar: bool = True


def _cfdi_por_provisionar(tipo, h):
    from .models import DocumentoFiscal, Propuesta
    rol = "emitido" if tipo == "CXC" else "recibido"
    moneda = getattr(h.mov, "moneda", None) or "MXN"
    ya = DocumentoCartera.objects.filter(uuid_cfdi__isnull=False).values("uuid_cfdi")
    vivas = Propuesta.objects.filter(evento_tipo="PROVISION", estado__in=VIVAS).values("documento_id")
    docs = (DocumentoFiscal.objects.filter(rol=rol, tipo="I", estado_sat="vigente", moneda=moneda, fecha_economica__lte=h.fecha,
                                           tercero__isnull=False, id__in=vivas)
            .exclude(uuid__in=ya).select_related("tercero").order_by("fecha_emision", "id"))
    return [_PorProvisionar(folio=d.referencia or d.folio, uuid_cfdi=d.uuid, tercero=d.tercero, tercero_id=d.tercero_id, insoluto=d.total,
                            fecha=d.fecha_economica) for d in docs]


def puntaje_candidatos(h, fecha=None):
    """AG-02 determinista (sin modelo) · A qué factura podría aplicarse el movimiento, con marca, puntaje y motivo en palabras.

    Señales: importe exacto contra el insoluto; RFC o nombre del tercero en la descripción del SPEI (similitud con difflib,
    umbral en el parámetro `layout.similitud_nombre`; sin él sólo cuenta el nombre literal); folio en la referencia o la
    descripción; combinaciones de hasta 3 facturas del mismo tercero nombrado que suman el importe. `unico` sólo si queda
    uno; `empate` no propone; `sin_candidato` dice por qué. Nunca aplica: lo hace el cliente al confirmar (M23)."""
    from despacho import reloj
    h = hecho_de(h)
    tipo = "CXC" if h.es_abono else "CXP"
    umbral = parametros.decimal("layout.similitud_nombre", fecha or reloj.hoy())
    umbral = umbral if umbral is not None else Decimal(1)
    desc = _normal(h.descripcion)
    ref = _normal(h.mov.referencia if h.mov is not None else "")
    palabras = set(desc.split()) | set(ref.split())
    filas = []
    for d in (DocumentoCartera.objects.filter(tipo=tipo, insoluto__gt=0, fecha__lte=h.fecha).select_related("tercero").order_by("fecha", "id")):
        rfc = bool(d.tercero.rfc) and d.tercero.rfc.lower() in f"{desc} {ref}"
        sim = _similitud(d.tercero.nombre, h.descripcion)
        folio = bool(d.folio) and _normal(d.folio) in palabras
        exacto = d.insoluto == h.importe
        senal = rfc or sim >= umbral or folio
        # La misma escala que la pista de AG-02 en pantalla (F08): 60 por el saldo, 30 por estar nombrado, 10 por cercanía.
        puntos = (60 if exacto else 0) + (30 if senal else 0) + (10 if abs((h.fecha - d.fecha).days) <= 45 else 0)
        filas.append(dict(doc=d, exacto=exacto, rfc=rfc, similitud=sim, folio=folio, senal=senal, puntos=puntos))
    # Rutina D+1 (F15.1): el CFDI del día ya registrado pero con su provisión aún por validar todavía no está en la cartera. Es un
    # candidato igual de legítimo (el layout lo liga por UUID); se rotula «aún sin provisión». Sólo informa: decide el cliente.
    for d in _cfdi_por_provisionar(tipo, h):
        rfc = d.tercero.rfc.lower() in f"{desc} {ref}"
        sim = _similitud(d.tercero.nombre, h.descripcion)
        folio = bool(d.folio) and _normal(d.folio) in palabras
        exacto = d.insoluto == h.importe
        senal = rfc or sim >= umbral or folio
        puntos = (60 if exacto else 0) + (30 if senal else 0) + (10 if abs((h.fecha - d.fecha).days) <= 45 else 0)
        filas.append(dict(doc=d, exacto=exacto, rfc=rfc, similitud=sim, folio=folio, senal=senal, puntos=puntos))

    def por_que(f):
        r = (["saldo igual al importe"] if f["exacto"] else []) + (["RFC en el SPEI"] if f["rfc"] else [])
        r += ([f"nombre en el SPEI ({f['similitud'] * 100:.0f} %)"] if f["similitud"] >= umbral and not f["rfc"] else [])
        r += (["folio en la referencia"] if f["folio"] else [])
        return r + (["CFDI aún sin provisión"] if getattr(f["doc"], "por_provisionar", False) else [])

    def unico(cands, motivo):
        return dict(marca="unico", candidatos=[dict(doc=f["doc"], importe=f["doc"].insoluto) for f in cands],
                    puntaje=min(100, max(f["puntos"] for f in cands)), motivo=motivo, filas=filas)

    exactos = [f for f in filas if f["exacto"]]
    senalados = [f for f in filas if f["senal"]]
    if len(exactos) == 1:
        f = exactos[0]
        return unico([f], f"{f['doc'].folio} de {f['doc'].tercero.nombre}: {', '.join(por_que(f))}.")
    if len(exactos) > 1:
        # Desempate sólo por una señal que distinga a una sola: primero el folio, luego el RFC o el nombre.
        por_folio = [f for f in exactos if f["folio"]]
        fuertes = por_folio if len(por_folio) == 1 else [f for f in exactos if f["senal"]]
        if len(fuertes) == 1:
            f = fuertes[0]
            return unico([f], f"{len(exactos)} facturas con saldo {fm(h.importe)}; sólo {f['doc'].folio} de {f['doc'].tercero.nombre} "
                              f"coincide además en {', '.join(por_que(f)[1:])}.")
        lista = fuertes or exactos
        return dict(marca="empate", candidatos=[], puntaje=0, filas=filas,
                    motivo=f"Empate: {len(lista)} facturas con saldo {fm(h.importe)} "
                           f"({', '.join(f['doc'].folio for f in lista[:5])}{'…' if len(lista) > 5 else ''}). No se propone: lo dice el cliente.")
    # Sin importe exacto: ¿varias facturas del mismo tercero nombrado suman el importe? (parcialidades)
    combos = []
    for tercero in dict.fromkeys(f["doc"].tercero_id for f in senalados):
        del_tercero = [f for f in filas if f["doc"].tercero_id == tercero][:DOCUMENTOS_COMBINABLES]
        for k in range(2, COMBINACION_MAXIMA + 1):
            combos += [c for c in combinations(del_tercero, k) if sum((f["doc"].insoluto for f in c), CERO) == h.importe]
    if len(combos) == 1:
        c = combos[0]
        partes = " + ".join(f"{x['doc'].folio} ({fm(x['doc'].insoluto)})" for x in c)
        return unico(list(c), f"{len(c)} facturas de {c[0]['doc'].tercero.nombre} suman {fm(h.importe)}: {partes}.")
    if len(combos) > 1:
        return dict(marca="empate", candidatos=[], puntaje=0, filas=filas,
                    motivo=f"Empate: {len(combos)} combinaciones de facturas del tercero suman {fm(h.importe)}. No se propone: lo dice el cliente.")
    if len(senalados) == 1:
        d = senalados[0]["doc"]
        return dict(marca="sin_candidato", candidatos=[], puntaje=0, filas=filas,
                    motivo=f"La única factura abierta de {d.tercero.nombre} es {d.folio} con saldo {fm(d.insoluto)}, distinto del importe "
                           f"(diferencia {fm(abs(d.insoluto - h.importe))}): no se propone; ¿anticipo, parcialidad o descuento?")
    if senalados:
        return dict(marca="sin_candidato", candidatos=[], puntaje=0, filas=filas,
                    motivo=f"{len(senalados)} facturas abiertas del tercero nombrado, ninguna ni su suma coincide con {fm(h.importe)}.")
    return dict(marca="sin_candidato", candidatos=[], puntaje=0, filas=filas,
                motivo="Ninguna factura abierta coincide en saldo ni su tercero aparece en la descripción del banco.")


def plantilla_layout_excel(cb, periodo):
    """F14.3 · La plantilla en Excel: hoja «Aplicaciones» (empates y sin candidato primero, luego los únicos) con el candidato,
    la marca, el puntaje, el motivo y la columna «confirma» vacía; hoja «Instrucciones». Devuelve (bytes, renglones, conteo)."""
    import openpyxl
    from openpyxl.styles import Alignment, Font, PatternFill
    from collections import Counter
    ctx = actual()
    filas, conteo = [], Counter()
    for f in movimientos(cb, periodo):
        if f["estado"] not in ("sin_identificar", "aclaracion"):
            continue
        m = f["mov"]
        p = puntaje_candidatos(m)
        conteo[p["marca"]] += 1
        base = [m.mov_id, None, m.fecha_op, m.descripcion, "abono" if m.es_abono else "cargo", m.importe, p["marca"], p["puntaje"], p["motivo"]]
        cands = p["candidatos"] or [None]
        for i, c in enumerate(cands, start=1):
            d = c["doc"] if c else None
            fila = list(base)
            fila[1] = i
            fila += [d.folio if d else "", str(d.uuid_cfdi or "") if d else "", d.tercero.rfc if d else "", c["importe"] if c else None,
                     "", "", "", "", None, "", ""]
            filas.append((MARCAS.index(p["marca"]), m.fecha_op, m.id, i, fila))
    filas.sort(key=lambda x: x[:4])
    wb = openpyxl.Workbook()
    hoja = wb.active
    hoja.title = "Aplicaciones"
    hoja.append(["# RFC", ctx.rfc, "cuenta", cb.alias, "periodo", periodo])
    hoja.append(list(COLUMNAS_PLANTILLA))
    for c in hoja[2]:
        c.font = Font(bold=True)
    amarillo = PatternFill("solid", fgColor="FFFF00")
    for *_, fila in filas:
        hoja.append([celda_csv(v) if isinstance(v, str) else v for v in fila])
        r = hoja.max_row
        for col in ("F", "M"):
            hoja[f"{col}{r}"].number_format = "#,##0.00"
        hoja[f"C{r}"].number_format = "dd/mm/yyyy"
        hoja[f"N{r}"].fill = amarillo
    for col, ancho in zip("ABCDEFGHIJKLMNOPQRST", (12, 6, 11, 40, 8, 14, 14, 8, 60, 14, 38, 15, 14, 10, 14, 38, 15, 14, 30, 18)):
        hoja.column_dimensions[col].width = ancho
    hoja.freeze_panes = "B3"
    inst = wb.create_sheet("Instrucciones")
    for linea in (
            f"Plantilla del layout · {ctx.rfc} · cuenta {cb.alias} · periodo {periodo}",
            "",
            "Cada renglón de «Aplicaciones» es un movimiento del banco que el despacho todavía no identifica.",
            "Las columnas «candidato_…» son una sugerencia del sistema (importe, nombre o RFC en el SPEI, folio). No se aplica nada sin usted.",
            "marca «unico»: hay un solo candidato. «empate»: varias facturas podrían ser; el sistema no elige. «sin_candidato»: no hay sugerencia.",
            "",
            "Qué escribir en la columna «confirma» (celda amarilla):",
            "  • «sí» si el candidato es correcto: se aplica la factura del candidato por el importe del candidato.",
            "  • «sí» y, en «folio» o «uuid», la factura correcta si el candidato está mal o no hay candidato (manda lo que usted escriba).",
            "    Si es otra cantidad, escríbala en «importe_aplicado». Para varias facturas, copie el renglón y cambie «linea».",
            "  • «no» si el candidato no es correcto y no sabe cuál es: el movimiento queda «por identificar».",
            "  • Vacía si no lo sabe: el movimiento queda «por identificar»; nada se aplica.",
            "En «autor» escriba quién confirma y en «evidencia», si quiere, la referencia de su soporte.",
            "Devuelva el archivo por el buzón del despacho. Un renglón confirmado dos veces no se aplica dos veces."):
        inst.append([linea])
    inst.column_dimensions["A"].width = 120
    inst["A1"].font = Font(bold=True)
    for r in inst.iter_rows():
        r[0].alignment = Alignment(wrap_text=False)
    salida = io.BytesIO()
    wb.save(salida)
    return salida.getvalue(), len({x[2] for x in filas}), dict(conteo)


def _importar_confirmaciones(lectura, fuente, canal):
    """F14.3 · La plantilla devuelta: sólo el renglón con «confirma» se aplica, y sólo con la evidencia mínima decidida por el
    contador (pregunta 9 · `layout.evidencia_confirmacion`). Sin decisión, nada se aplica (LAY-EVIDENCIA). Un renglón sin
    confirmar deja el movimiento «por identificar». Una confirmación que contradice al candidato vale: manda el cliente."""
    from despacho import reloj
    por_mov = {}
    for a in lectura.aplicaciones:
        mov_id = _texto(a.get("mov_id")).lstrip("'")
        if mov_id:
            por_mov.setdefault(mov_id, []).append(a)
    evidencia = parametros.decision("layout.evidencia_confirmacion", reloj.hoy())
    resultados = []
    for mov_id, filas in por_mov.items():
        marcas = [_normal(f.get("confirma")) for f in filas]
        if not any(marcas):
            resultados.append(dict(mov_id=mov_id, estado="sin_confirmar", mensaje="Sin «confirma»: sigue por identificar."))
            continue
        try:
            raras = [m for m in marcas if m and m not in SI and m not in NO]
            if raras:
                raise ErrorBanco("LAY-DATOS", f"{mov_id}: en «confirma» escribe «sí», «no» o déjala vacía (llegó «{raras[0][:20]}»).")
            if all(m in NO or not m for m in marcas):
                resultados.append(dict(mov_id=mov_id, estado="no_confirmado", mensaje="El cliente dijo que el candidato no es: sigue por identificar."))
                continue
            if evidencia == parametros.PENDIENTE:
                raise ErrorBanco("LAY-EVIDENCIA", "La evidencia mínima de la confirmación del cliente no está decidida (pregunta 9 · "
                                                  "parámetro «layout.evidencia_confirmacion»): no se aplica nada hasta que el contador la defina.")
            if evidencia == "correo" and canal != "correo":
                raise ErrorBanco("LAY-EVIDENCIA", "La evidencia decidida es la plantilla devuelta por el correo autorizado del cliente: "
                                                  "este archivo no llegó por el buzón de correo.")
            contrato = [_fila_confirmada(mov_id, f, len(filas), evidencia, fuente) for f, m in zip(filas, marcas) if m in SI]
            r = _layout_de_archivo(mov_id, contrato, None, fuente)
            contradice = [x for x in contrato if x.pop("_contradice", None)]
            if contradice and r.get("estado") in ("confirmado", "rectificacion"):
                r["mensaje"] += " El cliente indicó otra factura que la del candidato: manda el cliente."
            resultados.append(r)
        except ErrorBanco as e:
            _registrar_rechazo("LAYOUT_RECHAZADO", {"mov": mov_id, "codigo": e.codigo, "mensaje": e.mensaje})
            resultados.append(dict(mov_id=mov_id, estado="rechazado", mensaje=f"{e.codigo} · {e.mensaje}"))
    return resultados


def _fila_confirmada(mov_id, f, renglones, evidencia, fuente):
    """Un renglón confirmado de la plantilla en la forma del contrato (§8.1). Lo que el cliente escribió manda sobre el candidato."""
    folio, uuid = _texto(f.get("folio")), _texto(f.get("uuid"))
    c_folio, c_uuid, c_rfc = _texto(f.get("candidato_folio")), _texto(f.get("candidato_uuid")), _texto(f.get("candidato_rfc"))
    propio = bool(folio or uuid)
    if not propio and not (c_folio or c_uuid):
        raise ErrorBanco("LAY-DATOS", f"{mov_id}: se confirmó un renglón sin candidato; escribe el folio o el UUID de la factura.")
    importe = _texto(f.get("importe_aplicado"))
    if not importe:
        if not propio:
            importe = _texto(f.get("candidato_saldo"))
        elif renglones == 1:
            importe = _texto(f.get("importe_movimiento"))
    if not importe:
        raise ErrorBanco("LAY-DATOS", f"{mov_id}: indica el importe aplicado a {folio or uuid}.")
    autor = _texto(f.get("autor"))
    texto = _texto(f.get("evidencia"))
    soporte = f"Confirmado por {autor or 'el cliente'} en {EVIDENCIAS[evidencia]}" + (f" (original {fuente.huella[:12]})" if fuente else "")
    contradice = propio and (c_folio or c_uuid) and (uuid or folio).lower() not in (c_uuid.lower(), c_folio.lower())
    return {"mov_id": mov_id, "linea": f.get("linea"), "uuid": uuid if propio else c_uuid,
            "folio": folio if propio else (c_folio if not c_uuid else ""), "rfc_tercero": _texto(f.get("rfc_tercero")) if propio else c_rfc,
            "importe_aplicado": importe, "origen": "cliente", "autor": autor, "evidencia": " · ".join(x for x in (texto, soporte) if x),
            "_contradice": bool(contradice)}


def _layout_de_archivo(mov_id, filas, naturaleza, fuente):
    h = hecho_por_clave(mov_id)
    if h is None:
        raise ErrorBanco("LAY-ORIGINAL", f"{mov_id} no tiene par en el original bancario: el layout no crea movimientos (DEC-32).")
    naturaleza = naturaleza if naturaleza in ("cobro", "pago") else ("cobro" if h.es_abono else "pago")
    tipo = "CXC" if naturaleza == "cobro" else "CXP"
    apls, evidencias, origenes, autores = [], [], set(), set()
    for f in sorted(filas, key=lambda x: _texto(x.get("linea")).zfill(6)):
        importe = _importe_layout(_texto(f.get("importe_aplicado")), f"la aplicación de {mov_id}")
        uuid, folio, rfc = _texto(f.get("uuid")).lower(), _texto(f.get("folio")), _texto(f.get("rfc_tercero")).upper()
        q = DocumentoCartera.objects.filter(tipo=tipo)
        if uuid:
            q = q.filter(uuid_cfdi=uuid)
        elif folio:
            q = q.filter(folio=folio)
            if rfc:
                q = q.filter(tercero__rfc=rfc)
        else:
            # Folio vacío: no se elige por importe ni por antigüedad (M23). Se pregunta.
            cands = candidatos(h)
            acl = pedir_aclaracion(h.mov, f"El layout no indica a qué factura se aplica {mov_id} ({fm(h.importe)})."
                                          + (f" Hay {cands['exactos']} facturas con ese mismo saldo." if cands["empate"] else ""),
                                   {"candidatos": [x["doc"].folio for x in cands["lista"] if x["exacto"]][:10]})
            return dict(mov_id=mov_id, estado="aclaracion", mensaje=f"{acl.clave}: folio vacío; se pide aclaración (vence {acl.vence:%d/%m}).",
                        aclaracion=acl)
        docs = list(q[:2])
        if not docs:
            # F15.1 · DEC-38: el CFDI aún no está en la cartera porque su provisión no se ha validado. Si es un PUE del mismo día
            # por el total, el movimiento nace con la propuesta combinada (identificar() vuelve a comprobarlo: LAY-PUE).
            cfdi = _cfdi_sin_provision(tipo, uuid, folio, rfc)
            if cfdi is not None:
                apls.append((cfdi, importe))
                evidencias.append(_texto(f.get("evidencia")))
                origenes.add(_normal(f.get("origen")) or "cliente")
                autores.add(_texto(f.get("autor")))
                continue
        if len(docs) != 1:
            raise ErrorBanco("LAY-DOCUMENTO", f"{mov_id}: «{uuid or folio}» {'no existe en la cartera' if not docs else 'no es único: indica el UUID'}.")
        posterior = _texto(f.get("saldo_posterior"))
        if posterior and _dec(posterior, "el saldo posterior") < 0:
            raise ErrorBanco("LAY-SALDO", f"{mov_id}: el saldo posterior de {docs[0].folio} no puede ser negativo.")
        apls.append((docs[0], importe))
        evidencias.append(_texto(f.get("evidencia")))
        origenes.add(_normal(f.get("origen")) or "cliente")
        autores.add(_texto(f.get("autor")))
    evidencia = " · ".join(dict.fromkeys(e for e in evidencias if e))
    if not evidencia:
        raise ErrorBanco("LAY-DATOS", f"{mov_id}: el layout llegó sin evidencia de quién lo confirmó.")
    origen = next(iter(origenes)) if len(origenes) == 1 and next(iter(origenes)) in ("cliente", "despacho", "mixto") else "mixto"
    r = identificar(h, naturaleza, aplicaciones=apls, evidencia=evidencia, origen=origen, fuente=fuente,
                    preparo=", ".join(sorted(a for a in autores if a))[:80] or None)
    estado = "sin_cambio" if not r.nuevo else ("rectificacion" if r.rectificacion is not None else "confirmado")
    nombres = ", ".join(d.folio if isinstance(d, DocumentoCartera) else f"{d.referencia} (PUE del mismo día: propuesta combinada)" for d, _ in apls)
    return dict(mov_id=mov_id, estado=estado, layout=r.layout, propuesta=r.propuesta, rectificacion=r.rectificacion,
                mensaje=r.aviso or f"Layout v{r.layout.version} confirmado: {nombres}.")


def _cfdi_sin_provision(tipo, uuid, folio, rfc):
    """El CFDI vigente que el renglón nombra y que todavía no es documento de cartera (F15.1), o None."""
    q = DocumentoFiscal.objects.filter(tipo="I", rol="emitido" if tipo == "CXC" else "recibido", estado_sat="vigente")
    if uuid:
        if not re.fullmatch(r"[0-9a-f-]{36}", uuid):
            return None
        q = q.filter(uuid=uuid)
    elif folio and rfc:
        q = q.filter(referencia=folio).filter(Q(receptor_rfc=rfc) if tipo == "CXC" else Q(emisor_rfc=rfc))
    else:
        return None
    docs = list(q.select_related("tercero")[:2])
    return docs[0] if len(docs) == 1 else None


# ══════════════════════════════════════════════════════════════════ F04.5 · Partidas en tránsito y conciliación (M27 · B-24)
@transaccion_empresa
def registrar_partida(cb, tipo, clave, fecha, importe, concepto, evidencia):
    """Un cheque entregado o un depósito hecho que el banco aún no refleja. Vive en libros con su fecha; al llegar su
    renglón en el estado, se liga y deja de estar en tránsito."""
    _exigir("identificar_banco", "Tu función consulta: las partidas en tránsito las registra el auxiliar o el contador.")
    clave, concepto, evidencia = " ".join(str(clave or "").split()), " ".join(str(concepto or "").split()), " ".join(str(evidencia or "").split())
    if tipo not in ("cheque", "deposito") or not clave or not concepto or not evidencia:
        raise ErrorBanco("TRA-DATOS", "La partida necesita tipo (cheque o depósito), clave, concepto y evidencia.")
    if PartidaTransito.objects.filter(clave=clave).exists() or MovimientoBancario.objects.filter(mov_id=clave).exists():
        raise ErrorBanco("TRA-DATOS", f"La clave {clave} ya existe.")
    t = PartidaTransito.objects.create(clave=clave, cuenta_bancaria=cb, tipo=tipo, fecha_libro=fecha, importe=_importe_layout(importe, "la partida"),
                                       concepto=concepto, evidencia=evidencia, creada_por=actual().nombre_usuario)
    registrar("PARTIDA_TRANSITO", {"clave": clave, "cuenta": cb.cuenta_id, "tipo": tipo, "fecha": fecha.isoformat(), "importe": str(t.importe)})
    return t


@transaccion_empresa
def ligar_partida(partida, movimiento):
    """El banco ya reflejó la partida: se liga a su renglón. Si era un cheque con IVA en tránsito (DEC-25), se prepara la
    propuesta que lo acredita; la valida una persona."""
    from django.utils import timezone
    _exigir("identificar_banco", "Tu función consulta: la liga la hace el auxiliar o el contador.")
    m = movimiento
    if partida.movimiento_id is not None:
        if partida.movimiento_id == m.id:
            return _propuesta_iva_cheque(partida)
        raise ErrorBanco("TRA-LIGA", f"{partida.clave} ya está ligada a {partida.movimiento.mov_id}.")
    esperado_abono = partida.tipo == "deposito"
    if m.cuenta_bancaria_id != partida.cuenta_bancaria_id or m.importe != partida.importe or m.es_abono != esperado_abono:
        raise ErrorBanco("TRA-LIGA", f"{m.mov_id} no corresponde a {partida.clave}: debe ser un {'abono' if esperado_abono else 'cargo'} de "
                                     f"{fm(partida.importe)} en {partida.cuenta_bancaria.alias}.")
    otra = PartidaTransito.objects.filter(movimiento=m).exclude(pk=partida.pk).first()
    if otra is not None:
        raise ErrorBanco("TRA-LIGA", f"{m.mov_id} ya es el reflejo de la partida {otra.clave}: un renglón del banco respalda una sola partida.")
    if en_libros(hecho_de(m)) or layout_vigente(m.mov_id) is not None:
        raise ErrorBanco("TRA-LIGA", f"{m.mov_id} ya está identificado: no puede ser además la partida {partida.clave}.")
    PartidaTransito.objects.filter(pk=partida.pk).update(movimiento=m, ligada_por=actual().nombre_usuario, ligada_en=timezone.now())
    partida.refresh_from_db()
    registrar("PARTIDA_LIGADA", {"clave": partida.clave, "mov": m.mov_id})
    return _propuesta_iva_cheque(partida)


def _propuesta_iva_cheque(partida):
    """DEC-25 · El IVA de un cheque se acredita cuando el banco refleja su cobro: 118 / 119 por el IVA que quedó en tránsito."""
    ctx = actual()
    cheques = list(Aplicacion.objects.filter(mov_id=partida.clave, clase="cheque", reversiones__isnull=True, iva_transito__gt=0)
                   .select_related("documento"))
    pendientes = [a for a in cheques if not Aplicacion.objects.filter(mov_id=partida.clave, documento=a.documento, clase="iva_cheque",
                                                                      reversiones__isnull=True).exists()]
    if partida.movimiento_id is None or not pendientes:
        return None
    total = sum((a.iva_transito for a in pendientes), CERO)
    m = partida.movimiento
    contenido = propuesta("diario", m.fecha_op.isoformat(), f"IVA acreditable del cheque {partida.clave}, cobrado el {m.fecha_op:%d/%m} ({m.mov_id})",
                          dict(tipo="IVA_CHEQUE", origen=partida.clave, version=1, referencia=partida.clave),
                          [linea(_funcion("iva.acreditable.pagado"), debe=f"{total:.2f}"), linea(_funcion("iva.acreditable.pendiente"), haber=f"{total:.2f}")],
                          evidencia=f"estado de {partida.cuenta_bancaria.alias}: {m.mov_id} refleja el cheque {partida.clave} (DEC-25)",
                          aplicaciones=[dict(documento_id=a.documento_id, importe="0.00", tercero_id=a.documento.tercero_id, mov_id=partida.clave,
                                             clase="iva_cheque", iva=f"{a.iva_transito:.2f}") for a in pendientes],
                          fuente_id=m.corte.fuente_id)
    clave_i = clave_idempotente(ctx.rfc, "IVA_CHEQUE", partida.clave, 1)
    viva = Propuesta.objects.filter(evento_tipo="IVA_CHEQUE", evento_origen=partida.clave).exclude(estado="obsoleta").first()
    if viva is not None:
        return viva
    p = Propuesta.objects.create(documento=None, evento_tipo="IVA_CHEQUE", evento_origen=partida.clave, version=1, clave_idem=clave_i,
                                 hash=huella_propuesta(contenido), contenido=contenido, regla_version="DEC-25 · IVA al cobro del cheque",
                                 referencia=partida.clave, fecha=m.fecha_op, total=total, preparada_por=ctx.nombre_usuario, nivel="N1", exposicion=total)
    registrar("PROPUESTA_LISTA", {"propuesta": p.id, "documento": partida.clave, "version": 1, "huella": p.hash, "regla": p.regla_version,
                                  "pendiente": "", "nivel": "N1"})
    return p


@transaccion_empresa
def emitir_cheque(cb, numero, fecha, importe, aplicaciones, evidencia):
    """Cheque entregado a un proveedor: nace la partida en tránsito y su layout (pago a facturas). La propuesta liquida el
    documento ese día; el IVA queda en tránsito hasta que el banco refleje el cobro (DEC-25)."""
    partida = registrar_partida(cb, "cheque", f"CH-{' '.join(str(numero).split())}", fecha, importe, f"Cheque {numero}", evidencia)
    return partida, identificar(partida, "pago", aplicaciones=aplicaciones, evidencia=evidencia)


def saldo_del_banco(cb, corte):
    """Último saldo que el banco informó hasta la fecha: (saldo, fecha del estado, corte) o (None, None, None) si no hay estado."""
    c = (CorteBancario.objects.filter(cuenta_bancaria=cb, fecha_fin__lte=corte).order_by("-fecha_fin", "-clase", "-id").first())
    return (c.saldo_fin, c.fecha_fin, c) if c is not None else (None, None, None)


def huecos_de_cortes(cb, desde, hasta):
    """Regla 7 · Tramos sin estado: entre dos cortes diarios consecutivos, el saldo final de uno no es el inicial del
    siguiente. Falta un corte en medio (o sobra uno): mientras exista, el saldo del banco no está respaldado."""
    cortes = list(CorteBancario.objects.filter(cuenta_bancaria=cb, clase="corte", fecha_fin__lte=hasta).order_by("fecha_ini", "fecha_fin", "id"))
    huecos = []
    for a, b in zip(cortes, cortes[1:]):
        if b.fecha_fin >= desde and b.fecha_ini > a.fecha_fin and a.saldo_fin != b.saldo_ini:
            huecos.append(dict(desde=a.fecha_fin, hasta=b.fecha_ini, saldo_fin=a.saldo_fin, saldo_ini=b.saldo_ini,
                               diferencia=b.saldo_ini - a.saldo_fin))
    return huecos


def huecos_de_estados(cb, desde, hasta):
    """Como `huecos_de_cortes`, con los estados definitivos dentro de la cadena. Un definitivo cubre su rango (los cortes
    diarios que caen dentro ya no cuentan), pero no lo que hay antes ni entre dos definitivos: si el saldo final de un tramo
    no es el inicial del siguiente, falta un estado en medio (I2)."""
    todos = list(CorteBancario.objects.filter(cuenta_bancaria=cb, fecha_fin__lte=hasta).order_by("fecha_ini", "fecha_fin", "id"))
    definitivos = [c for c in todos if c.clase == "definitivo"]
    cadena = [c for c in todos if c.clase == "definitivo"
              or not any(d.fecha_ini <= c.fecha_ini and c.fecha_fin <= d.fecha_fin for d in definitivos)]
    huecos = []
    for a, b in zip(cadena, cadena[1:]):
        if b.fecha_fin >= desde and b.fecha_ini > a.fecha_fin and a.saldo_fin != b.saldo_ini:
            huecos.append(dict(desde=a.fecha_fin, hasta=b.fecha_ini, saldo_fin=a.saldo_fin, saldo_ini=b.saldo_ini,
                               diferencia=b.saldo_ini - a.saldo_fin))
    return huecos


def conciliar(cb, periodo):
    """B-24 · Saldo del banco − cheques en tránsito + depósitos en tránsito = saldo en libros, al último día del periodo.

    Lo que el banco trae y los libros no (movimientos sin póliza) explica la diferencia: mientras exista, no se puede
    marcar revisada. No escribe.
    """
    ini, fin = consultas.limites(periodo)
    signo = cb.signo
    saldo_banco, fecha_banco, corte = saldo_del_banco(cb, fin)
    # F04FX · una cuenta en dólares se concilia en dólares: unidades del banco contra unidades en libros.
    extranjera = cb.moneda != actual().empresa.moneda_registro
    if extranjera:
        libros = unidades_y_libros(cb.cuenta_id, fin)[0] * signo

        def neto_de(l):
            return (l.importe_original or CERO) * (1 if l.debe > 0 else -1)
    else:
        libros = consultas.saldo(cb.cuenta_id, hasta=fin) * signo

        def neto_de(l):
            return l.debe - l.haber
    movs = list(MovimientoBancario.objects.filter(cuenta_bancaria=cb, fecha_op__lte=fecha_banco or fin).order_by("fecha_op", "id"))
    ligas = dict(PartidaTransito.objects.filter(movimiento__in=movs).values_list("clave", "movimiento__mov_id"))
    traspasos = {}
    for lay in LayoutVersion.objects.filter(mov_id__in=[m.mov_id for m in movs], estado="confirmado", naturaleza="traspaso"):
        traspasos[lay.clave] = lay.mov_id
    por_ref = {}
    lineas = (PolizaLinea.objects.filter(cuenta_id=cb.cuenta_id, poliza__fecha_economica__lte=fin).exclude(poliza__tipo="apertura")
              .select_related("poliza").order_by("poliza__fecha_economica", "id"))
    sueltas = []
    for l in lineas:
        ref = l.documento
        ref = ligas.get(ref, traspasos.get(ref, ref))
        if ref:
            por_ref.setdefault(ref, []).append(l)
        else:
            sueltas.append(l)
    conciliados, sin_poliza = [], []
    ids = set()
    for m in movs:
        ids.add(m.mov_id)
        suyas = por_ref.get(m.mov_id, [])
        neto = sum((neto_de(l) for l in suyas), CERO)
        if neto == m.abono - m.cargo:
            conciliados.append(dict(mov=m, poliza=suyas[-1].poliza))
        else:
            sin_poliza.append(dict(mov=m, registrado=neto, falta=(m.abono - m.cargo) - neto, layout=layout_vigente(m.mov_id),
                                   aclaracion=AclaracionBancaria.objects.filter(movimiento=m, estado="abierta").first()))
    transito = []
    partidas = {t.clave: t for t in PartidaTransito.objects.filter(cuenta_bancaria=cb)}
    grupos = [(ref, ls) for ref, ls in por_ref.items() if ref not in ids] + [(None, [l]) for l in sueltas]
    for ref, ls in grupos:
        neto = sum((neto_de(l) for l in ls), CERO)
        if neto == 0:
            continue
        t = partidas.get(ref)
        transito.append(dict(ref=ref or ls[0].poliza.folio, poliza=ls[0].poliza, fecha=ls[0].poliza.fecha_economica, importe=abs(neto),
                             efecto=neto * signo, partida=t, concepto=t.concepto if t else ls[0].poliza.concepto,
                             dias=(fin - ls[0].poliza.fecha_economica).days))
    cheques = sum((-x["efecto"] for x in transito if x["efecto"] < 0), CERO)
    depositos = sum((x["efecto"] for x in transito if x["efecto"] > 0), CERO)
    conciliado = None if saldo_banco is None else saldo_banco - cheques + depositos
    diferencia = None if conciliado is None else conciliado - libros
    revisada = Conciliacion.objects.filter(cuenta_bancaria=cb, periodo=periodo).order_by("-id").first()
    # El estado definitivo del mes cubre el periodo entero; con cortes diarios, la cadena debe ser continua.
    cubre = corte is not None and corte.clase == "definitivo" and corte.fecha_ini <= ini
    huecos = [] if corte is None or cubre else huecos_de_cortes(cb, ini, fecha_banco)
    return dict(huecos=huecos, cuenta=cb, periodo=periodo, al=fin, saldo_banco=saldo_banco, fecha_banco=fecha_banco, corte=corte,
                completo=fecha_banco is not None and fecha_banco >= fin, cheques=cheques, depositos=depositos, conciliado=conciliado,
                libros=libros, diferencia=diferencia, transito=sorted(transito, key=lambda x: (x["fecha"], str(x["ref"]))),
                sin_poliza=sin_poliza, conciliados=conciliados, n_conciliados=len(conciliados),
                cuadra=diferencia == 0 and not sin_poliza and saldo_banco is not None and not huecos, revisada=revisada,
                vigente=revisada is not None and (revisada.saldo_banco, revisada.saldo_libros, revisada.cheques_transito, revisada.depositos_transito)
                == (saldo_banco, libros, cheques, depositos))


@transaccion_empresa
def marcar_revisada(cb, periodo):
    """El contador acepta la conciliación del periodo: queda la fotografía de lo que vio. Sólo con diferencia 0.00."""
    _exigir("revisar_conciliacion", "La conciliación la revisa el contador.")
    c = conciliar(cb, periodo)
    if c["revisada"] is not None and c["vigente"] and c["cuadra"] and c["completo"]:
        return c["revisada"]                          # ya está revisada con estas mismas cifras: 0 efectos
    if not c["cuadra"]:
        if c["saldo_banco"] is None:
            raise ErrorBanco("CON-SALDO", f"No hay estado de {cb.alias} hasta el {c['al']:%d/%m/%Y}: sin el original no hay conciliación.")
        if c["huecos"]:
            x = c["huecos"][0]
            raise ErrorBanco("CON-HUECO", f"Falta estado de {cb.alias} entre el {x['desde']:%d/%m/%Y} (saldo final {fm(x['saldo_fin'])}) y el "
                                          f"{x['hasta']:%d/%m/%Y} (saldo inicial {fm(x['saldo_ini'])}): diferencia {fm(abs(x['diferencia']))} "
                                          "sin renglones que la expliquen.")
        raise ErrorBanco("CON-DIF", f"La conciliación de {cb.alias} no cuadra: diferencia {fm(c['diferencia'])}, "
                                    f"{len(c['sin_poliza'])} movimiento(s) del banco sin póliza.")
    if not c["completo"]:
        raise ErrorBanco("CON-SALDO", f"El último estado de {cb.alias} llega al {c['fecha_banco']:%d/%m/%Y}: falta el estado al {c['al']:%d/%m/%Y}.")
    detalle = {"transito": [dict(ref=str(x["ref"]), poliza=x["poliza"].folio, fecha=x["fecha"].isoformat(), importe=str(x["importe"]),
                                 efecto=str(x["efecto"])) for x in c["transito"]],
               "conciliados": c["n_conciliados"], "corte": c["corte"].corte_id}
    r = Conciliacion.objects.create(cuenta_bancaria=cb, periodo=periodo, saldo_banco=c["saldo_banco"], cheques_transito=c["cheques"],
                                    depositos_transito=c["depositos"], saldo_conciliado=c["conciliado"], saldo_libros=c["libros"],
                                    diferencia=CERO, detalle=detalle, revisada_por=actual().nombre_usuario)
    registrar("CONCILIACION_REVISADA", {"cuenta": cb.cuenta_id, "periodo": periodo, "saldo_banco": str(r.saldo_banco),
                                        "cheques_transito": str(r.cheques_transito), "depositos_transito": str(r.depositos_transito),
                                        "saldo_libros": str(r.saldo_libros)})
    return r


# ══════════════════════════════════════════════════════════════════ Tablero de la cuenta (B-18 · B-21)
def movimientos(cb, periodo=None, estado=None, solo=None):
    """Los renglones del estado con lo que el sistema sabe de cada uno: layout, propuesta, póliza, aclaración."""
    q = MovimientoBancario.objects.filter(cuenta_bancaria=cb).select_related("corte")
    if solo is not None:
        q = q.filter(pk=solo)
    if periodo:
        ini, fin = consultas.limites(periodo)
        q = q.filter(fecha_op__range=(ini, fin))
    movs = list(q.order_by("fecha_op", "id"))
    claves = [m.mov_id for m in movs]
    layouts = {}
    for lay in LayoutVersion.objects.filter(mov_id__in=claves, estado="confirmado").order_by("version"):
        layouts[lay.mov_id] = lay
    acls = {a.movimiento_id: a for a in AclaracionBancaria.objects.filter(movimiento__in=movs, estado="abierta")}
    rects = {r.mov_id: r for r in Rectificacion.objects.filter(mov_id__in=claves, estado="pendiente")}
    partidas = {t.movimiento_id: t for t in PartidaTransito.objects.filter(movimiento__in=movs)}
    filas = []
    for m in movs:
        h = hecho_de(m)
        lay = layouts.get(m.mov_id)
        libro = lineas_en_libros(h)
        publicado = sum((l.debe - l.haber for l in libro), CERO) != 0
        prop = None if publicado else _propuesta_viva(m.mov_id, lay)
        if m.id in acls:
            est = "aclaracion"
        elif m.mov_id in rects:
            est = "rectificacion"
        elif publicado:
            est = "contabilizado"
        elif prop is not None and prop.estado in VIVAS:
            est = "por_validar"
        elif lay is not None:
            est = "identificado"
        else:
            est = "sin_identificar"
        filas.append(dict(mov=m, layout=lay, propuesta=prop, poliza=libro[-1].poliza if publicado else None, aclaracion=acls.get(m.id),
                          rectificacion=rects.get(m.mov_id), partida=partidas.get(m.id), estado=est))
    if estado:
        filas = [f for f in filas if f["estado"] == estado]
    return filas


ESTADOS_MOVIMIENTO = {"sin_identificar": "Sin identificar", "aclaracion": "En aclaración", "identificado": "Identificado",
                      "por_validar": "Por validar", "contabilizado": "Contabilizado", "rectificacion": "En rectificación"}


def verificar_layout(periodo=None):
    """RQ-29 · Toda aplicación publicada coincide con su renglón del layout confirmado vigente. Devuelve las que no (para el cierre)."""
    q = Aplicacion.objects.filter(mov_id__isnull=False, clase__in=CON_LAYOUT, reversiones__isnull=True).select_related("documento", "poliza")
    if periodo:
        q = q.filter(poliza__periodo=periodo)
    por_mov = {}
    for a in q.order_by("id"):
        por_mov.setdefault(a.mov_id, []).append(a)
    diferencias = []
    for mov_id, apls in sorted(por_mov.items()):
        lay = layout_vigente(mov_id)
        if lay is None:
            diferencias.append(f"{mov_id}: aplicado en {apls[0].poliza.folio} sin layout confirmado")
            continue
        suyos = sorted(documentos_del_layout(lay), key=lambda x: (x[0] or 0, x[1]))
        if sorted((a.documento_id, a.importe) for a in apls) != suyos or any(a.layout_version != lay.version for a in apls):
            dice = ", ".join(f"{x.documento.folio} {fm(x.importe)}" for x in lay.aplicaciones.select_related("documento") if x.documento_id)
            diferencias.append(f"{mov_id}: {apls[0].poliza.folio} aplicó a {', '.join(f'{a.documento.folio} {fm(a.importe)}' for a in apls)} "
                               f"y el layout v{lay.version} dice {dice or 'otra cosa'}")
    return diferencias


def terceros_de(ids):
    return {t.id: t for t in Tercero.objects.filter(pk__in=ids)}


def polizas_del_movimiento(clave):
    h = hecho_por_clave(clave)
    return [] if h is None else list(Poliza.objects.filter(pk__in={l.poliza_id for l in lineas_en_libros(h)}).order_by("id"))
