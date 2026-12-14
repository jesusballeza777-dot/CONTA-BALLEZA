"""F13.6 · Asistente de mapeo AG-12 (N-04): qué columna de un archivo del cliente es cada campo (cartera, almacén, vales).

    proponer(nombre, contenido, tipo)   → alias deterministas primero; si no alcanzan, AG-12 recibe el encabezado y hasta 30
                                          renglones como dato y propone la definición. El verificador lee el archivo COMPLETO
                                          con esa definición y exige el cuadre del tipo. Sólo lo que cuadra se muestra.
    aprobar_mapeo(...)                  → el contador la aprueba como versión nueva en `mapeo_archivo`.
    leer(clave, contenido)              → los renglones de un archivo con la versión vigente del mapeo.

Los mapeos bancarios siguen en `mapeo_bancario` (bancos.definir_mapeo): aquí no se duplican.
"""
import csv
import io
import itertools
import re
import unicodedata
import uuid as uuidlib
from decimal import Decimal, InvalidOperation

from django.db.models import Max
from django.utils import timezone

from despacho.bitacora import registrar, transaccion_empresa, negacion
from despacho.contexto import actual, candado
from despacho.permisos import puede

from . import agentes
from .agentes import AGENTES, ESQUEMAS, LECTORES, VERIFICADORES, Agente, Caso, Descartada
from .models import MapeoArchivo, Tercero

CENT = Decimal("0.01")
TIPOS = {"cartera": "Relación de cartera del cliente", "almacen": "Reporte de almacén", "vales": "Relación de vales de caja",
         "banco": "Estado bancario"}
CAMPOS = ("uuid", "saldo", "folio", "rfc", "total", "concepto", "importe", "fecha", "iva", "comprobante", "cargo", "abono", "referencia",
          "cuenta")
OBLIGATORIOS = {"cartera": ("uuid", "saldo"), "almacen": ("concepto", "importe"), "vales": ("folio", "total"),
                "banco": ("fecha", "cargo", "abono")}
FECHAS_BANCO = ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%d/%m/%y", "%Y/%m/%d")
# Alias deterministas: el encabezado debe estar en el primer renglón y cada campo obligatorio tener un nombre conocido.
ALIAS = {"uuid": ("uuid", "folio fiscal"), "saldo": ("saldo", "insoluto", "saldo insoluto"), "folio": ("folio", "factura", "documento"),
         "rfc": ("rfc",), "total": ("total", "importe total"), "concepto": ("concepto", "descripcion"), "importe": ("importe", "monto"),
         "fecha": ("fecha",), "iva": ("iva",), "comprobante": ("comprobante",), "cargo": ("cargo", "cargos"), "abono": ("abono", "abonos"),
         "referencia": ("referencia",), "cuenta": ("cuenta", "cuenta de gasto", "cuenta contable")}
MAX_MUESTRA = 30
MAX_RENGLONES = 50_000

AGENTES["AG-12"] = Agente(
    "AG-12", "Asistente de mapeo de archivos", "Alias deterministas + modelo de lenguaje", "Sin encabezado reconocible en la muestra",
    "El contador aprueba el mapeo", "Indica en qué renglón está el encabezado y qué columna corresponde a cada campo pedido, "
    "copiando el texto del encabezado tal como viene. No calcules ni transformes datos.", True)

ESQUEMA_MAPEO = {
    "type": "object", "additionalProperties": False, "required": ["abstencion", "fila_encabezado", "columnas", "marca_total", "razon"],
    "properties": {"abstencion": {"type": ["string", "null"]}, "fila_encabezado": {"type": ["integer", "null"]},
                   "columnas": {"type": "object", "additionalProperties": False, "required": list(CAMPOS),
                                "properties": {c: {"type": ["string", "null"]} for c in CAMPOS}},
                   "marca_total": {"type": "string"}, "razon": {"type": "string"}}}


class ErrorMapeo(ValueError):
    def __init__(self, codigo, mensaje):
        super().__init__(f"{codigo} · {mensaje}")
        self.codigo, self.mensaje = codigo, mensaje


def _norm(t):
    t = unicodedata.normalize("NFKD", str(t if t is not None else "")).encode("ascii", "ignore").decode()
    return " ".join(t.lower().replace("_", " ").split())


def _celda(v):
    if v is None:
        return ""
    if hasattr(v, "isoformat"):
        return v.isoformat()[:10]
    return str(v)


def tabla(contenido):
    """Todas las filas de un Excel (primera hoja) o de un CSV, como listas de texto. ErrorMapeo si no es tabla."""
    if contenido[:2] == b"PK":
        import openpyxl
        from .originales import zip_razonable
        if not zip_razonable(contenido):
            raise ErrorMapeo("MAP-FORMATO", "El libro de Excel descomprimido excede el tamaño que se lee.")
        try:
            wb = openpyxl.load_workbook(io.BytesIO(contenido), read_only=True, data_only=True)
        except Exception:
            raise ErrorMapeo("MAP-FORMATO", "El archivo no es un libro de Excel legible (.xlsx).")
        filas = []
        for f in wb[wb.sheetnames[0]].iter_rows(values_only=True):
            filas.append([_celda(c) for c in f])
            if len(filas) > MAX_RENGLONES:
                raise ErrorMapeo("MAP-FORMATO", f"El archivo trae más de {MAX_RENGLONES:,} renglones.")
        return filas
    try:
        texto = contenido.decode("utf-8-sig")
    except UnicodeDecodeError:
        texto = contenido.decode("latin-1")
    primera = next((l for l in texto.splitlines() if l.strip()), "")
    delim = max(",;\t|", key=primera.count)
    return [list(r) for r in itertools.islice(csv.reader(io.StringIO(texto), delimiter=delim), MAX_RENGLONES + 1)]


def _importe(v, campo, n):
    t = str(v or "").strip().replace("$", "").replace(",", "").replace(" ", "")
    try:
        d = Decimal(t)
    except InvalidOperation:
        raise Descartada(f"renglón {n}: {campo} no es un importe («{str(v)[:20]}»)")
    if not d.is_finite() or abs(d) >= Decimal("1e15"):
        raise Descartada(f"renglón {n}: {campo} no es un importe")
    if d != d.quantize(CENT):
        raise Descartada(f"renglón {n}: {campo} trae más de dos decimales («{str(v)[:20]}»)")
    return d.quantize(CENT)


def aplicar(definicion, filas, tipo):
    """Lee las filas con la definición. Devuelve (renglones, total_declarado, resumen). Lanza Descartada si no cuadra.

    El archivo se lee completo: cada renglón de datos hasta el de total (o el final)."""
    fe = definicion.get("fila_encabezado")
    if not isinstance(fe, int) or not (0 <= fe < len(filas)):
        raise Descartada("el renglón del encabezado no existe en el archivo")
    encabezado = [_norm(c) for c in filas[fe]]
    indices = {}
    for campo, texto in (definicion.get("columnas") or {}).items():
        if campo not in CAMPOS or not texto:
            continue
        n = _norm(texto)
        if n not in encabezado:
            raise Descartada(f"la columna «{str(texto)[:40]}» no está en el encabezado")
        indices[campo] = encabezado.index(n)
    faltan = [c for c in OBLIGATORIOS[tipo] if c not in indices]
    if faltan:
        raise Descartada(f"faltan las columnas de {', '.join(faltan)}")
    marca = _norm(definicion.get("marca_total") or "")
    if tipo == "banco":
        return _aplicar_banco(indices, filas, fe, marca)
    renglones, total_fila = [], None
    campo_importe = {"cartera": "saldo", "almacen": "importe", "vales": "total"}[tipo]
    for n, f in enumerate(filas[fe + 1:], start=fe + 2):
        if not any(str(c).strip() for c in f):
            continue
        if marca and any(_norm(c).startswith(marca) for c in f[:2]):
            total_fila = (n, f)
            break
        r = {campo: (f[i] if i < len(f) else "") for campo, i in indices.items()}
        r[campo_importe] = _importe(r.get(campo_importe), campo_importe, n)
        if tipo == "cartera":
            u = str(r.get("uuid") or "").strip()
            if u:
                try:
                    r["uuid"] = str(uuidlib.UUID(u))
                except ValueError:
                    raise Descartada(f"renglón {n}: el UUID «{u[:40]}» no es válido")
            if r[campo_importe] < 0:
                raise Descartada(f"renglón {n}: el saldo es negativo")
        renglones.append(r)
    if not renglones:
        raise Descartada("el archivo no trae renglones de datos")
    suma = sum((r[campo_importe] for r in renglones), Decimal("0"))
    total, total_vacio = None, ""
    if total_fila is not None:
        n, f = total_fila
        i = indices[campo_importe]
        valor = f[i] if i < len(f) else ""
        if str(valor if valor is not None else "").strip() == "":
            # Un renglón de total sin valor (una fórmula que nadie calculó: el archivo lo generó un programa y no se abrió en Excel)
            # no es un total: se lee sin cuadre contra él y se dice. Nunca se supone que cuadra.
            total_vacio = (f"el renglón {n} de total no trae valor en «{campo_importe}» (si es una fórmula, el archivo se guardó sin "
                           "calcularla: ábrelo y guárdalo en Excel)")
        else:
            total = _importe(valor, f"el total de {campo_importe}", n)
    resumen = dict(renglones=len(renglones), suma=str(suma), total=str(total) if total is not None else None)
    if total_vacio:
        resumen["total_vacio"] = total_vacio
    if tipo == "cartera":
        resumen["sin_uuid"] = sum(1 for r in renglones if not r.get("uuid"))
        if total is not None and total != suma:
            raise Descartada(f"no cuadra: la suma de los saldos es {suma:,.2f} y el renglón de total dice {total:,.2f}")
    elif tipo == "vales":
        if total is None:
            raise Descartada(total_vacio or "la relación de vales no trae su renglón de total")
        if total != suma:
            raise Descartada(f"no cuadra: la suma de los vales es {suma:,.2f} y el total dice {total:,.2f}")
    elif tipo == "almacen":
        resumen.update(_cuadre_almacen(renglones))
    return renglones, total, resumen


def _fecha_banco(v, n, formato=None):
    from datetime import datetime
    t = str(v or "").strip()[:10]
    for f in ((formato,) if formato else FECHAS_BANCO):
        try:
            return datetime.strptime(t, f).date(), f
        except ValueError:
            continue
    raise Descartada(f"renglón {n}: la fecha «{t[:20]}» no se entiende")


def _aplicar_banco(indices, filas, fe, marca):
    """F14.2 · Un estado bancario: cada renglón trae fecha y un cargo o un abono (no ambos). Con columna de saldo, el saldo corrido
    debe cuadrar renglón por renglón; el cuadre contra el saldo final lo hace la importación (V-38)."""
    renglones, formato = [], None
    for n, f in enumerate(filas[fe + 1:], start=fe + 2):
        if not any(str(c).strip() for c in f):
            continue
        if marca and any(_norm(c).startswith(marca) for c in f[:2]):
            break
        r = {campo: (f[i] if i < len(f) else "") for campo, i in indices.items()}
        fecha, formato = _fecha_banco(r.get("fecha"), n, formato)
        cargo = _importe(r.get("cargo") or "0", "cargo", n)
        abono = _importe(r.get("abono") or "0", "abono", n)
        if cargo < 0 or abono < 0 or (cargo > 0) == (abono > 0):
            raise Descartada(f"renglón {n}: debe traer cargo o abono, uno mayor que cero y el otro en cero")
        r.update(fecha=fecha, cargo=cargo, abono=abono)
        if "saldo" in indices:
            r["saldo"] = _importe(r.get("saldo"), "saldo", n)
        renglones.append(r)
    if not renglones:
        raise Descartada("el archivo no trae renglones de movimientos")
    abonos = sum((r["abono"] for r in renglones), Decimal("0"))
    cargos = sum((r["cargo"] for r in renglones), Decimal("0"))
    resumen = dict(renglones=len(renglones), abonos=str(abonos), cargos=str(cargos), formato_fecha=formato, suma=str(abonos - cargos),
                   total=None)
    if "saldo" in indices:
        saldo = renglones[0]["saldo"] - (renglones[0]["abono"] - renglones[0]["cargo"])
        resumen["saldo_ini"] = str(saldo)
        for i, r in enumerate(renglones):
            saldo += r["abono"] - r["cargo"]
            if saldo != r["saldo"]:
                raise Descartada(f"no cuadra: el saldo corrido se rompe en el movimiento {i + 1} ({saldo:,.2f} contra {r['saldo']:,.2f})")
        resumen["saldo_fin"] = str(saldo)
    return renglones, None, resumen


def definicion_bancaria(definicion, resumen):
    """La definición de AG-12 (o de los alias) como mapeo bancario de F04: columnas por nombre del encabezado y formato de fecha."""
    c = definicion.get("columnas") or {}
    columnas = {"fecha_op": [c["fecha"]], "cargo": [c["cargo"]], "abono": [c["abono"]]}
    for campo, destino in (("concepto", "descripcion"), ("referencia", "referencia"), ("saldo", "saldo_corrido"), ("folio", "mov_id")):
        if c.get(campo):
            columnas[destino] = [c[campo]]
    return {"columnas": columnas, "fechas": [resumen.get("formato_fecha") or "%Y-%m-%d"]}


def _cuadre_almacen(renglones):
    """Inventario inicial + entradas = disponible; disponible − costo de lo vendido = inventario final (por conceptos)."""
    por = {}
    for r in renglones:
        c = _norm(r.get("concepto"))
        clave = ("inicial" if "inicial" in c else "entradas" if "entrada" in c else "disponible" if "disponible" in c
                 else "costo" if "costo" in c else "final" if "final" in c else None)
        if clave:
            if clave in por:
                # F15.6 · dos renglones de «costo» (o de inventario final…) no se resuelven tomando uno: el reporte es ambiguo.
                raise Descartada(f"el reporte trae dos renglones de {clave}: no se sabe cuál vale")
            por[clave] = r["importe"]
    faltan = [k for k in ("inicial", "entradas", "costo", "final") if k not in por]
    if faltan:
        raise Descartada(f"el reporte no trae {', '.join(faltan)}")
    disponible = por.get("disponible", por["inicial"] + por["entradas"])
    if por["inicial"] + por["entradas"] != disponible or disponible - por["costo"] != por["final"]:
        raise Descartada(f"no cuadra: inicial {por['inicial']:,.2f} + entradas {por['entradas']:,.2f} − costo {por['costo']:,.2f} ≠ "
                         f"final {por['final']:,.2f}")
    return {k: str(v) for k, v in por.items()}


def verificar_mapeo(caso, salida):
    if caso.extra.get("modo") == "regla_banco":                # F15.2 · AG-12 en modo «regla_banco»
        from .reglas_banco import verificar_regla
        return verificar_regla(caso, salida)
    if salida.get("abstencion"):
        return {"abstencion": " ".join(str(salida["abstencion"]).split())[:300]}
    if not set(salida) <= set(ESQUEMA_MAPEO["properties"]):
        raise Descartada("la salida no tiene la forma pedida")
    definicion = dict(fila_encabezado=salida.get("fila_encabezado"), marca_total=str(salida.get("marca_total") or "")[:30],
                      columnas={k: str(v)[:80] for k, v in (salida.get("columnas") or {}).items() if k in CAMPOS and v})
    for t in definicion["columnas"].values():
        if agentes.parece_instruccion(t):
            raise Descartada("una columna propuesta trae una instrucción")
    _, _, resumen = aplicar(definicion, caso.extra["filas"], caso.extra["tipo"])
    return dict(definicion=definicion, resumen=resumen)


ESQUEMAS["AG-12"] = ESQUEMA_MAPEO
VERIFICADORES["AG-12"] = verificar_mapeo
LECTORES["AG-12"] = lambda periodo=None, hoy=None: []          # trabaja por pedido: no tiene casos en la corrida diaria


def _es_alias(celda, alias):
    """«Saldo» o «Saldo al 31/01/2027» son el alias «saldo»; «Saldos» o «Saldo/IVA» no."""
    return any(celda == a or celda.startswith(a + " ") for a in alias)


def por_alias(filas, tipo):
    """La definición por alias deterministas: el primer renglón (de la muestra) en que cada campo obligatorio tiene un nombre
    conocido es el encabezado; los renglones de título de arriba se ignoran. Reglas primero; el modelo, si no alcanzan."""
    for fe, fila in enumerate(filas[:MAX_MUESTRA]):
        encabezado = [_norm(c) for c in fila]
        columnas = {}
        for campo, alias in ALIAS.items():
            for j, c in enumerate(encabezado):
                if c and _es_alias(c, alias) and fila[j] not in columnas.values():
                    columnas[campo] = fila[j]
                    break
        if all(c in columnas for c in OBLIGATORIOS[tipo]):
            return dict(fila_encabezado=fe, columnas=columnas, marca_total="total")
    return None


def proponer(nombre, contenido, tipo, tercero=None):
    """La definición propuesta y lo que leyó con ella. Devuelve dict(origen, definicion, resumen, propuesta) o lanza ErrorMapeo.

    Sólo lo que cuadra se muestra: una propuesta del modelo que no cuadra queda «descartada» en `propuesta_ia`."""
    if tipo not in TIPOS:
        raise ErrorMapeo("MAP-TIPO", f"Tipo de archivo desconocido: «{str(tipo)[:20]}».")
    filas = tabla(contenido)
    d = por_alias(filas, tipo)
    if d is not None:
        try:
            _, _, resumen = aplicar(d, filas, tipo)
            return dict(origen="regla", definicion=d, resumen=resumen, propuesta=None)
        except Descartada:
            pass                                               # los alias no alcanzan: se pregunta al asistente
    p = agentes.procesar_caso("AG-12", caso_mapeo(nombre, contenido, tipo, filas), disparador="mapeo")
    if p is None:
        raise ErrorMapeo("MAP-SIN-IA", "Los alias no reconocen el archivo y la IA está apagada: define el mapeo a mano.")
    if p.resultado != "mostrada":
        raise ErrorMapeo("MAP-DESCARTADA", f"La propuesta del asistente no se muestra: {p.motivo[:300]}")
    return dict(origen="AG-12", definicion=p.contenido["definicion"], resumen=p.contenido["resumen"], propuesta=p)


def caso_mapeo(nombre, contenido, tipo, filas=None):
    """El caso de AG-12: el encabezado y hasta 30 renglones como dato; el verificador recibe el archivo completo."""
    filas = tabla(contenido) if filas is None else filas
    muestra = [[str(c)[:60] for c in f[:20]] for f in filas[:MAX_MUESTRA]]
    return Caso(clave=f"mapeo-{tipo}-{_huella(contenido)[:16]}", datos=dict(nombre=str(nombre)[:120], tipo=tipo, muestra=muestra,
                                                                             campos=list(OBLIGATORIOS[tipo])),
                extra=dict(tipo=tipo, filas=filas))


def _huella(contenido):
    import hashlib
    return hashlib.sha256(contenido).hexdigest()


@transaccion_empresa
def aprobar_mapeo(clave, tipo, definicion, fuente, tercero=None, propuesta_ia=None, contenido=None):
    """El contador aprueba una definición como versión nueva. Si trae el archivo, se vuelve a verificar contra él."""
    ctx = actual()
    if not puede(ctx.rol, "aprobar_mapeo"):
        raise negacion(ErrorMapeo("MAP-PERMISO", "Los mapeos de archivos los aprueba el contador."), {"permiso": "aprobar_mapeo"})
    clave, fuente = str(clave or "").strip().lower(), " ".join(str(fuente or "").split())
    if not re.fullmatch(r"[a-z][a-z0-9_]{1,60}", clave) or tipo not in TIPOS or not fuente:
        raise ErrorMapeo("MAP-DATOS", "El mapeo necesita clave (minúsculas y _), tipo y fuente.")
    if contenido is not None:
        try:
            aplicar(definicion, tabla(contenido), tipo)
        except Descartada as d:
            raise ErrorMapeo("MAP-CUADRE", f"El mapeo no cuadra con el archivo: {d}.")
    candado(f"mapeo_archivo|{clave}")
    ultimo = MapeoArchivo.objects.filter(clave=clave).order_by("-version").first()
    tercero_id = tercero.id if isinstance(tercero, Tercero) else None
    if ultimo is not None and (ultimo.tipo, ultimo.tercero_id, ultimo.definicion) == (tipo, tercero_id, definicion):
        return ultimo                                    # repetir la aprobación (otro clic, la misma propuesta) no crea otra versión
    version = (MapeoArchivo.objects.filter(clave=clave).aggregate(m=Max("version"))["m"] or 0) + 1
    m = MapeoArchivo.objects.create(clave=clave, tipo=tipo, tercero=tercero if isinstance(tercero, Tercero) else None, version=version,
                                    definicion=definicion, fuente=fuente, propuesta_ia=propuesta_ia, aprobado_por=ctx.nombre_usuario,
                                    aprobado_en=timezone.now())
    registrar("MAPEO_APROBADO", {"mapeo": m.id, "clave": clave, "version": version, "tipo": tipo,
                                 "propuesta_ia": getattr(propuesta_ia, "id", None)})
    return m


def vigente(clave):
    m = MapeoArchivo.objects.filter(clave=clave).order_by("-version").first()
    if m is None:
        raise ErrorMapeo("MAP-CLAVE", f"No hay un mapeo «{str(clave)[:40]}».")
    return m


def leer(clave, contenido):
    """Renglones del archivo con la versión vigente del mapeo (y el resumen de su cuadre)."""
    m = vigente(clave)
    try:
        renglones, total, resumen = aplicar(m.definicion, tabla(contenido), m.tipo)
    except Descartada as d:
        raise ErrorMapeo("MAP-CUADRE", f"El archivo no cuadra con el mapeo {m.clave} v{m.version}: {d}.")
    return m, renglones, resumen
