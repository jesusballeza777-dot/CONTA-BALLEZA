"""F13.2 · Buzón de insumos por RFC (N-02, MA-10 paso 1, MA-11 paso 1).

Todo insumo entra por aquí y se guarda tal cual con `guardar_original()` antes de leerse (regla 2 del prompt maestro). Lo
que no se pudo leer queda visible con su código y su motivo; nunca se descarta en silencio.

    recibir(nombre, contenido, canal)   → guarda el original, crea el `insumo` y encola `procesar_insumo`
    clasificar(insumo)                  → detectores deterministas en orden; si ninguno coincide, AG-11 (con la IA encendida)
                                          propone el tipo, o el insumo queda `en_espera` para que una persona lo elija
    procesar(insumo)                    → llama al importador que ya existe; lo que rechaza queda con su código original

El buzón no contabiliza, no valida y no decide: los importadores preparan propuestas que una persona valida una por una.
El texto de un archivo, el asunto y el cuerpo de un correo son dato, nunca instrucción.
"""
import csv
import hashlib
import io
import json
import re
import zipfile
from datetime import date

from django.db import transaction
from django.utils import timezone

from despacho.bitacora import registrar, transaccion_empresa, negacion
from despacho.contexto import actual, candado
from despacho.permisos import puede

from . import parametros
from .models import CuentaBancaria, Insumo, RemitenteAutorizado, Tercero
from .originales import MAX_BYTES, guardar_original, material_de_efirma, ruta_absoluta, zip_razonable

CANALES = ("carga", "carpeta", "correo", "agente_sat", "portal")
# F16 · Canales de entregas que esperan su decisión (D-10, D-12): no reciben nada mientras su capacidad esté apagada.
CANAL_CAPACIDAD = {"agente_sat": "descarga_sat_agente", "portal": "portal_cliente"}
TIPOS = {"cfdi_xml": "CFDI (XML)", "cfdi_zip": "ZIP de CFDI", "metadatos": "Metadatos del SAT", "layout": "Layout de identificación",
         "cartera": "Relación de cartera (UUID y saldo)", "estado_bancario": "Estado bancario", "ticket": "Ticket o comprobante simple",
         "acuse_sat": "Acuse del SAT", "reporte_almacen": "Reporte de almacén", "relacion_vales": "Relación de vales de caja",
         "imagen": "Imagen (foto o escaneo)", "pdf": "PDF", "otro": "Otro"}
# Tipos que sólo se leen con AG-11 (o a mano): no tienen importador estructurado.
POR_LEER = ("ticket", "acuse_sat", "reporte_almacen", "relacion_vales", "imagen", "pdf")
ESTADOS = {"recibido": "Recibido", "clasificado": "Clasificado", "en_espera": "En espera de una persona", "procesado": "Procesado",
           "rechazado": "Rechazado", "duplicado": "Duplicado"}
CODIGOS = {"BUZ-AJENO": "El comprobante no es de la empresa ni para la empresa: sin efectos.",
           "BUZ-TIPO": "Ningún detector reconoce el archivo: una persona elige el tipo.",
           "BUZ-CUENTA": "Falta saber de qué cuenta bancaria es el estado.",
           "BUZ-DATO": "Falta un dato para procesarlo (rango, corte o captura manual).",
           "BUZ-REMITENTE": "El remitente no está autorizado para este buzón.",
           "BUZ-TAMANO": "El archivo excede el tamaño máximo de un original.",
           "BUZ-DUP": "El mismo archivo ya había llegado: 0 efectos.",
           "BUZ-ERROR": "Falló al procesarse: una persona lo revisa y lo vuelve a procesar.",
           "BUZ-ORIGINAL": "El original no está en el almacén o no coincide con su huella."}
SAT_CFD4 = b"http://www.sat.gob.mx/cfd/4"
MAX_ADJUNTOS = 50


class ErrorBuzon(ValueError):
    def __init__(self, codigo, mensaje):
        super().__init__(f"{codigo} · {mensaje}")
        self.codigo, self.mensaje = codigo, mensaje


def _exigir(permiso, mensaje):
    if not puede(actual().rol, permiso):
        raise negacion(ErrorBuzon("BUZ-PERMISO", mensaje), {"permiso": permiso})


def sin_control(v):
    """Quita los caracteres de control (NUL incluido), de formato y sustitutos: PostgreSQL no guarda NUL en texto ni en jsonb, y
    un asunto o un nombre de adjunto con NUL tumbaba la lectura del buzón de todas las empresas (auditoría de seguridad F13–F16)."""
    import unicodedata
    return "".join(" " if unicodedata.category(c) in ("Cc", "Cf", "Cs", "Co", "Cn") else c for c in str(v or ""))


def _texto(v, tope=300):
    return " ".join(sin_control(v).split())[:tope]


def _nombre(nombre):
    n = " ".join(sin_control(nombre or "sin_nombre").split())
    return n.replace("\\", "/").rsplit("/", 1)[-1][:200].strip() or "sin_nombre"


# ═══════════════════════════════════════════════════════════════════════ Recepción
def recibir(nombre, contenido: bytes, canal="carga", remitente="", asunto="", datos=None, periodo=None):
    """Guarda el original tal cual, crea el insumo y encola su proceso. Devuelve el `Insumo` (o su registro de duplicado).

    El mismo archivo otra vez, por cualquier canal, queda como `duplicado` (BUZ-DUP) con 0 efectos."""
    ctx = actual()
    if canal not in CANALES:
        raise ErrorBuzon("BUZ-TIPO", f"Canal desconocido: «{_texto(canal, 20)}».")
    if not puede(ctx.rol, "subir_original") or (canal == "carga" and not puede(ctx.rol, "usar_buzon")):
        raise negacion(ErrorBuzon("BUZ-PERMISO", "Tu función consulta: al buzón suben archivos el auxiliar y el contador."),
                       {"permiso": "usar_buzon"})
    if canal in CANAL_CAPACIDAD:
        from despacho import capacidades
        if not capacidades.encendida(CANAL_CAPACIDAD[canal]):
            _rechazo_sin_original(_nombre(nombre), hashlib.sha256(contenido).hexdigest(), len(contenido), canal, "CAP-APAGADA",
                                  f"El canal «{canal}» está apagado por el socio: no se guardó.")
            raise ErrorBuzon("CAP-APAGADA", f"«{capacidades.NOMBRES[CANAL_CAPACIDAD[canal]]}» está apagada por el socio.")
    nombre = _nombre(nombre)
    if len(contenido) > MAX_BYTES:
        rechazo_tamano(nombre, hashlib.sha256(contenido).hexdigest(), len(contenido), canal)
    motivo = material_de_efirma(nombre, contenido)
    if motivo:                                   # DEC-03 · ni la e.firma ni el CSD se guardan; queda el rechazo con su huella
        _rechazo_sin_original(nombre, hashlib.sha256(contenido).hexdigest(), len(contenido), canal, "BUZ-EFIRMA",
                              f"{nombre}: {motivo}. El despacho no guarda la e.firma ni el CSD (DEC-03).")
        raise ErrorBuzon("BUZ-EFIRMA", f"{nombre}: {motivo}. El despacho no guarda la e.firma, el CSD ni sus llaves (DEC-03): no se "
                                       f"guardó. Si era otro archivo, súbelo por separado.")
    ajeno = _ajeno(contenido, ctx.rfc)
    if ajeno:                                    # DEC-19 · como en «Facturas»: lo de otra empresa no entra a este almacén
        _rechazo_sin_original(nombre, hashlib.sha256(contenido).hexdigest(), len(contenido), canal, "BUZ-AJENO",
                              f"{nombre}: {ajeno} No se guardó (DEC-19).")
        raise ErrorBuzon("BUZ-AJENO", f"{nombre}: {ajeno} No se guardó: el almacén de {ctx.rfc} no guarda datos de otra empresa (DEC-19).")
    datos = _datos_validos(datos or {})
    if periodo is not None and not re.fullmatch(r"[0-9]{4}-(0[1-9]|1[0-2])", str(periodo)):
        periodo = None
    insumo = _registrar(nombre, contenido, canal, _texto(remitente, 200), _texto(asunto, 300), datos, periodo or ctx.periodo)
    if insumo.estado == "recibido":
        from despacho.cola import encolar
        encolar("procesar_insumo", ctx.rfc, ctx.nombre_usuario, clave_idem=f"insumo|{insumo.id}", insumo=insumo.id)
    return insumo


def _cfdi_ajeno(xml, rfc):
    """¿Es un CFDI que no es de la empresa ni para ella? (Sin leerse, no se juzga: lo decide el importador.)"""
    from .cfdi import ErrorCfdi, leer_cfdi
    from .ingesta import rol_del_rfc
    try:
        return rol_del_rfc(leer_cfdi(xml), rfc) is None
    except (ErrorCfdi, ValueError):
        return False


def _ajeno(contenido, rfc):
    """El motivo si el archivo es un CFDI de otra empresa o un ZIP cuyos CFDI son TODOS de otra empresa; "" si no.
    Un ZIP mezclado (los propios más alguno ajeno) entra como hoy: «Facturas» y el buzón registran sólo los propios (ver ESTADO)."""
    if detectar_cfdi_xml("", contenido, None):
        return "el comprobante no es de la empresa ni para la empresa." if _cfdi_ajeno(contenido, rfc) else ""
    if contenido[:2] != b"PK" or not zip_razonable(contenido):
        return ""                                   # un ZIP que excede lo que se descomprime lo juzga el importador, con sus topes
    try:
        with zipfile.ZipFile(io.BytesIO(contenido)) as z:
            xmls = [i for i in z.infolist() if not i.is_dir() and i.filename.lower().endswith(".xml") and i.file_size <= 4 * 1024 * 1024]
            if not xmls or "xl/workbook.xml" in {i.filename.lower() for i in xmls} or len(xmls) > 20000:
                return ""
            leidos, ajenos = 0, 0
            for info in xmls:
                with z.open(info) as f:
                    datos = f.read(info.file_size + 1)
                if not detectar_cfdi_xml("", datos, None):
                    return ""                   # trae algo que no es CFDI: lo juzga el importador, como hoy
                leidos += 1
                if not _cfdi_ajeno(datos, rfc):
                    return ""                   # al menos uno es propio
                ajenos += 1
    except (zipfile.BadZipFile, zipfile.LargeZipFile, NotImplementedError, RuntimeError, EOFError, OSError):
        return ""
    return f"los {ajenos} comprobante(s) del ZIP son de otra empresa." if leidos and ajenos == leidos else ""


@transaccion_empresa
def rechazo_remitente(remitente, asunto, archivos, motivo):
    """Un correo de un remitente no autorizado (o suplantado): sus adjuntos no se guardan; queda el rechazo con nombre y huella
    de cada uno, visible en el buzón (BUZ-REMITENTE)."""
    registrar("INSUMO_RECHAZADO", {"canal": "correo", "codigo": "BUZ-REMITENTE", "remitente": _texto(remitente, 120),
                                   "asunto": _texto(asunto, 200), "motivo": _texto(motivo, 60),
                                   "mensaje": f"Remitente {_texto(remitente, 120) or 'sin remitente'} {_texto(motivo, 60)}: "
                                              f"{len(archivos)} adjunto(s) sin guardar.",
                                   "adjuntos": [{"nombre": _nombre(n), "huella": hashlib.sha256(c).hexdigest(), "tamano": len(c)}
                                                for n, c in archivos[:MAX_ADJUNTOS]]})


def rechazo_tamano(nombre, huella, tamano, canal):
    """Un archivo de más de 50 MB no se guarda: queda su rechazo con nombre, huella y tamaño (visible en el buzón) y se lanza
    BUZ-TAMANO. La pantalla calcula la huella por partes, sin leer el archivo completo en memoria."""
    _exigir("subir_original", "Tu función consulta: al buzón suben archivos el auxiliar y el contador.")
    nombre = _nombre(nombre)
    _rechazo_sin_original(nombre, huella, tamano, canal, "BUZ-TAMANO",
                          f"{nombre} pesa {tamano / 1048576:,.1f} MB; el máximo de un original es {MAX_BYTES // 1048576} MB.")
    raise ErrorBuzon("BUZ-TAMANO", f"{nombre} excede {MAX_BYTES // 1048576} MB: divídelo (por días o por cuenta) y súbelo de nuevo.")


@transaccion_empresa
def _rechazo_sin_original(nombre, huella, tamano, canal, codigo, mensaje):
    registrar("INSUMO_RECHAZADO", {"nombre": nombre, "canal": canal, "codigo": codigo, "mensaje": mensaje, "huella": huella,
                                   "tamano": tamano})


@transaccion_empresa
def _registrar(nombre, contenido, canal, remitente, asunto, datos, periodo):
    ctx = actual()
    fuente, _ = guardar_original(nombre, contenido, origen=f"buzon_{canal}")
    candado(f"insumo|{fuente.id}")
    vivo = Insumo.objects.filter(fuente=fuente, duplicado_de__isnull=True).first()
    if vivo is not None:
        dup = Insumo.objects.create(fuente=fuente, canal=canal, remitente=remitente, asunto=asunto, recibido_por=ctx.nombre_usuario,
                                    recibido_en=timezone.now(), estado="duplicado", duplicado_de=vivo, codigo="BUZ-DUP",
                                    motivo=f"El mismo archivo ya llegó por {vivo.canal} el {timezone.localtime(vivo.recibido_en):%d/%m/%Y %H:%M} "
                                           f"(insumo {vivo.id}, {ESTADOS[vivo.estado].lower()}): 0 efectos.", periodo=periodo,
                                    procesado_por=ctx.nombre_usuario, procesado_en=timezone.now())
        registrar("INSUMO_DUPLICADO", {"insumo": dup.id, "de": vivo.id, "nombre": nombre, "canal": canal, "huella": fuente.huella})
        return dup
    insumo = Insumo.objects.create(fuente=fuente, canal=canal, remitente=remitente, asunto=asunto, recibido_por=ctx.nombre_usuario,
                                   recibido_en=timezone.now(), datos=datos, periodo=periodo)
    registrar("INSUMO_RECIBIDO", {"insumo": insumo.id, "nombre": nombre, "canal": canal, "remitente": remitente[:120],
                                  "huella": fuente.huella, "tamano": len(contenido)})
    return insumo


def _datos_validos(datos):
    """Lo que una persona indica para procesar un insumo. Sólo claves conocidas y valores cortos: es dato, no instrucción."""
    out = {}
    for k in ("cuenta", "clase", "tipo_cartera", "corte", "desde", "hasta", "tercero", "fondo"):
        v = datos.get(k)
        if v not in (None, ""):
            out[k] = _texto(v, 40)
    if datos.get("sentidos"):
        out["sentidos"] = [s for s in datos["sentidos"] if s in ("emitido", "recibido")]
    if datos.get("cuerpo"):
        out["cuerpo"] = _texto(datos["cuerpo"], 2000)          # el cuerpo de un correo: dato que nunca se interpreta
    return out


def contenido_de(insumo):
    """Los bytes del original, verificados contra su huella. Un original alterado no se procesa."""
    p = ruta_absoluta(actual().empresa, insumo.fuente.ruta)
    datos = p.read_bytes()
    if hashlib.sha256(datos).hexdigest() != insumo.fuente.huella:
        raise ErrorBuzon("BUZ-ORIGINAL", f"El original del insumo {insumo.id} no coincide con su huella: no se procesa.")
    return datos


# ═══════════════════════════════════════════════════════════════════════ Detectores deterministas (funciones puras)
def _tabla_de(nombre, contenido, hoja=None, max_filas=60):
    """Primeras filas de un CSV o de un Excel, como listas de texto. None si no es tabla."""
    if contenido[:2] == b"PK" and not zipfile.is_zipfile(io.BytesIO(contenido)):
        return None
    if contenido[:2] == b"PK":
        try:
            with zipfile.ZipFile(io.BytesIO(contenido)) as z:
                if "xl/workbook.xml" not in z.namelist():
                    return None
            if not zip_razonable(contenido):
                return None
            import openpyxl
            wb = openpyxl.load_workbook(io.BytesIO(contenido), read_only=True, data_only=True)
        except Exception:
            return None
        hojas = {n.strip().lower(): n for n in wb.sheetnames}
        nombre_hoja = hojas.get(hoja) if hoja else wb.sheetnames[0]
        if nombre_hoja is None:
            return None
        filas = []
        for i, f in enumerate(wb[nombre_hoja].iter_rows(values_only=True)):
            if i >= max_filas:
                break
            filas.append(["" if c is None else str(c) for c in f])
        return filas
    if hoja:
        return None
    try:
        texto = contenido[:200_000].decode("utf-8-sig")
    except UnicodeDecodeError:
        try:
            texto = contenido[:200_000].decode("latin-1")
        except UnicodeDecodeError:
            return None
    if "\x00" in texto:
        return None
    primera = next((l for l in texto.splitlines() if l.strip()), "")
    delim = max(",;\t|", key=primera.count)
    if primera.count(delim) == 0:
        return None
    return [r for _, r in zip(range(max_filas), csv.reader(io.StringIO(texto), delimiter=delim))]


def _norm(c):
    from .bancos import _normal
    return _normal(c)


def detectar_cfdi_xml(nombre, contenido, amb):
    cabeza = contenido[:4096].lstrip(b"\xef\xbb\xbf \t\r\n")
    if cabeza[:1] == b"<" and SAT_CFD4 in contenido[:20_000] and b"Comprobante" in contenido[:20_000]:
        return "cfdi_xml", {}
    return None


def detectar_zip(nombre, contenido, amb):
    if contenido[:2] != b"PK":
        return None
    try:
        with zipfile.ZipFile(io.BytesIO(contenido)) as z:
            nombres = [i.filename.lower() for i in z.infolist() if not i.is_dir() and not i.filename.startswith("__MACOSX/")]
    except Exception:
        return None
    if not nombres or "xl/workbook.xml" in nombres or "[content_types].xml" in nombres:
        return None
    xml, txt = sum(n.endswith(".xml") for n in nombres), sum(n.endswith(".txt") for n in nombres)
    if xml and xml >= txt:
        return "cfdi_zip", {}
    if txt:
        return "metadatos", {}
    return None


def detectar_metadatos(nombre, contenido, amb):
    try:
        primera = contenido[:4000].decode("utf-8-sig").splitlines()[0]
    except (UnicodeDecodeError, IndexError):
        return None
    columnas = {c.strip().lower() for c in primera.split("~")}
    if {"uuid", "rfcemisor", "rfcreceptor"} <= columnas:
        return "metadatos", {}
    return None


def detectar_layout(nombre, contenido, amb):
    from .bancos import COLUMNAS_APLICACION
    filas = _tabla_de(nombre, contenido, hoja="aplicaciones") or _tabla_de(nombre, contenido)
    for f in (filas or [])[:10]:
        cols = {_norm(c).replace(" ", "_") for c in f if c}
        if {"mov_id", "importe_aplicado"} <= cols and len(cols & set(COLUMNAS_APLICACION)) >= 4:
            return "layout", {}
    return None


def detectar_cartera(nombre, contenido, amb):
    from .cartera import ENCABEZADOS
    if contenido[:2] == b"PK":
        return _cartera_excel(contenido)               # F14.4 · MA-09: alias o el mapeo que aprobó el contador
    filas = _tabla_de(nombre, contenido)
    if not filas:
        return None
    cols = {ENCABEZADOS.get(" ".join(c.strip().lower().split())) for c in filas[0]}
    if {"uuid", "saldo"} <= cols:
        return "cartera", {}
    return None


def _cartera_excel(contenido):
    """Un Excel es relación de cartera si los alias deterministas o un mapeo aprobado de tipo cartera lo leen con su cuadre."""
    from . import mapeos
    from .agentes import Descartada
    from .models import MapeoArchivo
    try:
        filas = mapeos.tabla(contenido)
    except mapeos.ErrorMapeo:
        return None
    definiciones = [mapeos.por_alias(filas, "cartera")] + [m.definicion for m in MapeoArchivo.objects.filter(tipo="cartera").order_by("-aprobado_en")[:20]]
    for d in definiciones:
        if d is None:
            continue
        try:
            mapeos.aplicar(d, filas, "cartera")
            return "cartera", {}
        except Descartada:
            continue
    return None


def detectar_estado_bancario(nombre, contenido, amb):
    """Algún mapeo vigente de las cuentas de la empresa reconoce el encabezado de movimientos (en cualquier renglón)."""
    filas = _tabla_de(nombre, contenido, hoja="movimientos") or _tabla_de(nombre, contenido)
    if not filas:
        return None
    for clave, definicion, cuentas in amb.get("mapeos", ()):
        alias = {_norm(a): campo for campo, lista in definicion.get("columnas", {}).items() for a in lista}
        for f in filas:
            campos = {alias.get(_norm(c)) for c in f}
            if "fecha_op" in campos and ({"cargo", "abono"} & campos):
                return "estado_bancario", {"cuenta": cuenta_probable(nombre, filas, cuentas)}
    return None


def cuenta_probable(nombre, filas, cuentas):
    """La cuenta cuya terminación aparece en el nombre del archivo o en sus primeros renglones; None si no hay una sola."""
    texto = " ".join([nombre] + [" ".join(f) for f in filas[:12]])
    digitos = re.findall(r"\d{4,}", texto)
    hallados = {c for c, term in cuentas if term and any(d.endswith(term) for d in digitos)}
    if len(hallados) == 1:
        return hallados.pop()
    if not hallados and len(cuentas) == 1:
        return None                                    # una sola cuenta no basta para suponer: lo dice la persona
    return None


def detectar_vales(nombre, contenido, amb):
    """F15.4 · MA-21 · Una tabla (Excel o CSV) es relación de vales si los alias o un mapeo aprobado de tipo «vales» la leen con
    su cuadre (Σ vales = renglón de total)."""
    if contenido[:5] == b"%PDF-" or detectar_imagen(nombre, contenido, amb):
        return None
    from . import caja
    try:
        caja.leer_relacion(contenido)
    except caja.ErrorBanco:
        return None
    return "relacion_vales", {}


def detectar_almacen(nombre, contenido, amb):
    """F15.6 · Una tabla es reporte de almacén si los alias o un mapeo aprobado de tipo «almacen» la leen con su cuadre
    (inicial + entradas − costo de lo vendido = final)."""
    if contenido[:5] == b"%PDF-" or detectar_imagen(nombre, contenido, amb):
        return None
    from . import costo
    try:
        costo.leer_reporte(contenido)
    except costo.ErrorCosto:
        return None
    return "reporte_almacen", {}


def detectar_imagen(nombre, contenido, amb):
    if contenido[:3] == b"\xff\xd8\xff" or contenido[:8] == b"\x89PNG\r\n\x1a\n" or contenido[4:12] in (b"ftypheic", b"ftypheix", b"ftypmif1"):
        return "imagen", {}
    return None


def detectar_acuse(nombre, contenido, amb):
    """F15.5 · Un PDF con capa de texto que dice ser un acuse de la declaración (número de operación, fecha de presentación)."""
    if contenido[:5] != b"%PDF-":
        return None
    from .lector import texto_pdf
    t = _norm(texto_pdf(contenido)[:4000])
    return ("acuse_sat", {}) if "acuse" in t and "operacion" in t and "presentacion" in t else None


def detectar_pdf(nombre, contenido, amb):
    return ("pdf", {}) if contenido[:5] == b"%PDF-" else None


DETECTORES = (detectar_cfdi_xml, detectar_zip, detectar_metadatos, detectar_layout, detectar_cartera, detectar_estado_bancario,
              detectar_vales, detectar_almacen, detectar_imagen, detectar_acuse, detectar_pdf)


def ambiente():
    """Lo que los detectores necesitan saber de la empresa (sus cuentas y sus mapeos). Se lee una vez por insumo."""
    from .bancos import mapeo_vigente
    por_mapeo = {}
    for cb in CuentaBancaria.objects.filter(estado="activa"):
        por_mapeo.setdefault(cb.mapeo_clave, []).append((cb.cuenta_id, (cb.terminacion or "").strip()))
    mapeos = []
    for clave, cuentas in sorted(por_mapeo.items()):
        try:
            mapeos.append((clave, mapeo_vigente(clave).definicion, cuentas))
        except Exception:
            continue
    return {"rfc": actual().rfc, "mapeos": mapeos}


def detectar(nombre, contenido, amb=None):
    """(tipo, datos) del primer detector que coincide, o (None, {})."""
    amb = amb if amb is not None else ambiente()
    for d in DETECTORES:
        try:
            r = d(nombre, contenido, amb)
        except Exception:
            r = None                                   # un archivo malicioso no tumba al detector: sigue el siguiente
        if r:
            return r
    return None, {}


# ═══════════════════════════════════════════════════════════════════════ Clasificación y proceso
@transaccion_empresa
def _actualizar(insumo_id, **campos):
    candado(f"insumo|proceso|{insumo_id}")
    i = Insumo.objects.get(pk=insumo_id)
    if i.estado in ("procesado", "duplicado"):
        return i
    for k, v in campos.items():
        setattr(i, k, v)
    i.save()
    evento = {"procesado": "INSUMO_PROCESADO", "rechazado": "INSUMO_RECHAZADO", "en_espera": "INSUMO_EN_ESPERA",
              "clasificado": "INSUMO_CLASIFICADO"}.get(i.estado)
    if evento:
        registrar(evento, {"insumo": i.id, "tipo": i.tipo, "tipo_por": i.tipo_por, "destino": i.destino, "codigo": i.codigo,
                           "motivo": _texto(i.motivo, 300)})
    return i


def clasificar(insumo, contenido=None):
    """Detectores deterministas en orden. Si ninguno coincide y la IA está encendida, AG-11 propone el tipo; si no, en espera."""
    if insumo.tipo:
        return insumo
    contenido = contenido if contenido is not None else contenido_de(insumo)
    tipo, datos = detectar(insumo.fuente.nombre, contenido)
    if tipo:
        return _actualizar(insumo.id, tipo=tipo, tipo_por="regla", estado="clasificado", datos={**datos, **insumo.datos})
    from . import lector
    propuesto = lector.clasificar_insumo(insumo, contenido)
    if propuesto:
        return _actualizar(insumo.id, tipo=propuesto, tipo_por="ia", estado="clasificado")
    return _actualizar(insumo.id, estado="en_espera", codigo="BUZ-TIPO", motivo=CODIGOS["BUZ-TIPO"])


def procesar_id(insumo_id):
    return procesar(Insumo.objects.select_related("fuente").get(pk=insumo_id))


def procesar(insumo):
    """Clasifica (si hace falta) y llama al importador que ya existe. Repetirlo no duplica: los importadores son idempotentes."""
    ctx = actual()
    if insumo.estado in ("procesado", "duplicado"):
        return insumo
    verificar = getattr(ctx, "verificar", None)
    if verificar is not None:
        verificar()                                     # una tarea: el permiso se verifica antes de escribir
    try:
        return _procesar(insumo)
    except Exception as e:
        # Auditoría F13–F16 · un error inesperado (original perdido, un importador que truena) no deja el insumo «recibido» sin
        # motivo ni atora la pasada de cada 10 minutos: queda en espera, con su código, para que una persona lo revise.
        from despacho.bitacora import en_transaccion_empresa
        if en_transaccion_empresa() or transaction.get_connection().needs_rollback:
            raise                                       # dentro de una transacción de la empresa, la revierte quien la abrió
        return _actualizar(insumo.id, estado="en_espera", codigo="BUZ-ERROR", motivo=_texto(f"{type(e).__name__}: {e}", 300))


def _procesar(insumo):
    try:
        contenido = contenido_de(insumo)
    except FileNotFoundError:
        return _actualizar(insumo.id, estado="rechazado", codigo="BUZ-ORIGINAL", motivo=f"El original del insumo {insumo.id} no está en el almacén.")
    except ErrorBuzon as e:
        return _actualizar(insumo.id, estado="rechazado", codigo=e.codigo, motivo=e.mensaje)
    insumo = clasificar(insumo, contenido)
    if insumo.estado == "en_espera" and insumo.codigo == "BUZ-TIPO":
        return insumo
    tipo = insumo.tipo
    permitido = _tipo_del_remitente(insumo)
    if permitido:
        return _actualizar(insumo.id, estado="rechazado", codigo="BUZ-REMITENTE", motivo=permitido)
    try:
        if tipo == "cfdi_xml":
            return _procesar_xml(insumo, contenido)
        if tipo == "cfdi_zip":
            return _procesar_zip(insumo, contenido)
        if tipo == "metadatos":
            return _procesar_metadatos(insumo, contenido)
        if tipo == "layout":
            return _procesar_layout(insumo, contenido)
        if tipo == "cartera":
            return _procesar_cartera(insumo, contenido)
        if tipo == "estado_bancario" and _escaneado(contenido):
            from . import lector                         # sin capa de texto: lo lee AG-11 y el saldo final es el juez (F13.4)
            return lector.leer_insumo(insumo, contenido)
        if tipo == "estado_bancario":
            return _procesar_banco(insumo, contenido)
        if tipo == "relacion_vales" and not _escaneado(contenido):
            return _procesar_vales(insumo, contenido)
        if tipo == "reporte_almacen" and not _escaneado(contenido):
            return _procesar_almacen(insumo, contenido)
        if tipo == "acuse_sat" and not _escaneado(contenido):
            from . import declaracion                     # F15.5 · reglas primero; si no leen, AG-11 (abajo)
            datos = declaracion.leer_pdf(contenido)
            if datos is not None:
                c = declaracion.cotejar(datos)
                return _hecho(insumo, "fiscal", {"lectura": "reglas", "datos": datos, "clase": c["clase"], "periodo": c["periodo"]},
                              motivo="" if c["coincide"] else "No coincide con el papel revisado: " + " ".join(c["diferencias"])[:600])
        if tipo in POR_LEER:
            from . import lector
            return lector.leer_insumo(insumo, contenido)
        return _actualizar(insumo.id, estado="en_espera", codigo="BUZ-TIPO", motivo=CODIGOS["BUZ-TIPO"])
    except ErrorBuzon as e:
        estado = "en_espera" if e.codigo in ("BUZ-CUENTA", "BUZ-DATO", "BUZ-TIPO") else "rechazado"
        return _actualizar(insumo.id, estado=estado, codigo=e.codigo, motivo=e.mensaje)
    except PermissionError as e:
        return _actualizar(insumo.id, estado="en_espera", codigo="BUZ-PERMISO", motivo=_texto(e, 300))


def _tipo_del_remitente(insumo):
    """Un remitente autorizado sólo para ciertos tipos (p. ej. el banco, para estados bancarios) no puede mandar otros: el motivo,
    o "" si puede. Sin tipos anotados, puede mandar cualquiera (auditoría de seguridad F13–F16)."""
    if insumo.canal != "correo" or not insumo.remitente:
        return ""
    r = remitente_autorizado(insumo.remitente)
    if r is None or not r.tipos or insumo.tipo in r.tipos:
        return ""
    return (f"{insumo.remitente} está autorizado sólo para {', '.join(TIPOS.get(t, t) for t in r.tipos)}; este archivo es "
            f"«{TIPOS.get(insumo.tipo, insumo.tipo)}»: no se procesa. Si es correcto, se sube por «Subir al buzón».")


def _hecho(insumo, destino, resultado, codigo="", motivo=""):
    ctx = actual()
    return _actualizar(insumo.id, estado="procesado", destino=destino, resultado=json.loads(json.dumps(resultado, default=str)),
                       codigo=codigo, motivo=motivo, procesado_por=ctx.nombre_usuario, procesado_en=timezone.now())


def _rechazo(insumo, destino, codigo, motivo, resultado=None):
    ctx = actual()
    return _actualizar(insumo.id, estado="rechazado", destino=destino, codigo=codigo or "BUZ-TIPO", motivo=_texto(motivo, 900),
                       resultado=json.loads(json.dumps(resultado or {}, default=str)), procesado_por=ctx.nombre_usuario,
                       procesado_en=timezone.now())


def _procesar_xml(insumo, contenido):
    from . import ingesta
    r = ingesta.registrar_cfdi(insumo.fuente.nombre, contenido)
    if r.estado == "rechazado":
        codigo = "BUZ-AJENO" if r.codigo == "ING-RFC" else r.codigo
        return _rechazo(insumo, "ingesta", codigo, r.mensaje, {"codigo_importador": r.codigo})
    return _hecho(insumo, "ingesta", {"estado": r.estado, "documento": r.documento.id if r.documento else None,
                                      "referencia": r.documento.referencia if r.documento else "",
                                      "propuesta": getattr(r.propuesta, "id", None)})


def _procesar_zip(insumo, contenido):
    from . import lotes
    r = lotes.procesar_zip(insumo.fuente.nombre, contenido)
    if r.estado == "rechazado":
        return _rechazo(insumo, "lotes", r.codigo, r.mensaje)
    por = []
    for x in r.resultados:
        codigo = "BUZ-AJENO" if x.codigo == "ING-RFC" else x.codigo
        por.append({"archivo": x.nombre, "estado": x.estado, "codigo": codigo,
                    "documento": x.documento.id if getattr(x, "documento", None) else None})
    ajenos = sum(1 for p in por if p["codigo"] == "BUZ-AJENO")
    l = r.lote
    resumen = {"lote": l.id if l else None, "estado": r.estado, "total": l.total if l else 0, "nuevos": l.nuevos if l else 0,
               "duplicados": l.duplicados if l else 0, "rechazados": l.rechazados if l else 0, "ajenos": ajenos, "comprobantes": por[:500]}
    if r.estado != "completo":
        if l is not None and (l.intento or 0) < 3:   # vuelve a «clasificado»: la siguiente pasada lo retoma (antes quedaba rechazado)
            return _actualizar(insumo.id, estado="clasificado", codigo="ING-ZIP",
                               motivo=f"El lote quedó interrumpido (intento {l.intento}); se reintenta en la siguiente pasada del buzón.")
        return _actualizar(insumo.id, estado="en_espera", codigo="ING-ZIP",
                           motivo="El lote se interrumpió tres veces: una persona lo revisa y lo completa.")
    motivo = f"{ajenos} comprobante(s) de otra empresa quedaron fuera (BUZ-AJENO), sin efectos." if ajenos else ""
    return _hecho(insumo, "lotes", resumen, codigo="BUZ-AJENO" if ajenos else "", motivo=motivo)


def _fecha(valor, que):
    try:
        return date.fromisoformat(str(valor))
    except (TypeError, ValueError):
        raise ErrorBuzon("BUZ-DATO", f"Indica {que} (AAAA-MM-DD).")


def _procesar_metadatos(insumo, contenido):
    from . import metadatos
    d = insumo.datos or {}
    if not d.get("desde") or not d.get("hasta"):
        raise ErrorBuzon("BUZ-DATO", "Indica el rango de fechas de emisión que cubre la descarga (desde y hasta): sin él no se sabe "
                                     "qué días quedan cubiertos.")
    resultados, ajenos = metadatos.cargar_mixto(insumo.fuente.nombre, contenido, desde=_fecha(d["desde"], "desde"),
                                                hasta=_fecha(d["hasta"], "hasta"), sentidos=d.get("sentidos"))
    if len(resultados) == 1 and resultados[0].estado == "rechazado":
        r = resultados[0]
        if r.codigo == "BUZ-DATO":
            raise ErrorBuzon("BUZ-DATO", r.mensaje)
        return _rechazo(insumo, "metadatos", r.codigo, r.mensaje)
    resumen = {"cargas": [{"estado": r.estado, "carga": r.carga.id if r.carga else None, "sentido": r.carga.sentido if r.carga else None,
                           "filas": r.carga.filas if r.carga else 0} for r in resultados], "ajenos": ajenos[:200]}
    motivo = f"{len(ajenos)} renglón(es) de otra empresa quedaron fuera (BUZ-AJENO), sin efectos." if ajenos else ""
    return _hecho(insumo, "metadatos", resumen, codigo="BUZ-AJENO" if ajenos else "", motivo=motivo)


def _procesar_layout(insumo, contenido):
    from . import bancos
    try:
        r = bancos.importar_archivo_layout(insumo.fuente.nombre, contenido, canal=insumo.canal)
    except bancos.ErrorBanco as e:
        return _rechazo(insumo, "layout", e.codigo, e.mensaje)
    return _hecho(insumo, "layout", _resumen_layout(r))


def _resumen_layout(resultados):
    from collections import Counter
    conteo = Counter(str(r.get("estado")) for r in resultados)
    return {"movimientos": len(resultados), "por_estado": dict(conteo),
            "detalle": [{"mov_id": str(r.get("mov_id"))[:40], "estado": str(r.get("estado")), "mensaje": _texto(r.get("mensaje"), 200)}
                        for r in resultados[:300]]}


def _procesar_cartera(insumo, contenido):
    from . import cartera
    d = insumo.datos or {}
    tipo = d.get("tipo_cartera")
    if tipo not in ("CXC", "CXP") or not d.get("corte"):
        raise ErrorBuzon("BUZ-DATO", "Indica si la relación es de clientes (CXC) o de proveedores (CXP) y la fecha de corte.")
    tercero = None
    if d.get("tercero"):
        tercero = Tercero.objects.filter(rfc=str(d["tercero"]).strip().upper()).first()
        if tercero is None:
            raise ErrorBuzon("BUZ-DATO", f"El tercero {_texto(d['tercero'], 20)} no está en el catálogo de esta empresa.")
    try:
        comp, nueva = cartera.comparar_externa(insumo.fuente.nombre, contenido, tipo, _fecha(d["corte"], "la fecha de corte"), tercero)
    except cartera.ErrorCartera as e:
        return _rechazo(insumo, "cartera", e.codigo, e.mensaje)
    return _hecho(insumo, "cartera", {"comparacion": comp.id, "nueva": nueva, "tipo": tipo, "corte": d["corte"]})


def _procesar_vales(insumo, contenido):
    """F15.4 · La relación de vales del cliente: un vale por renglón con `caja.capturar_vale()` (todo o nada, Σ = total)."""
    from . import caja
    from .models import FondoCaja
    d = insumo.datos or {}
    fondos = list(FondoCaja.objects.order_by("clave"))
    if d.get("fondo"):
        fondos = [f for f in fondos if f.clave == str(d["fondo"]).strip().upper() or str(f.id) == str(d["fondo"]).strip()]
    if len(fondos) != 1:
        raise ErrorBuzon("BUZ-DATO", "Indica a qué fondo de caja chica pertenece la relación de vales." if fondos or not d.get("fondo")
                         else f"El fondo «{_texto(d['fondo'], 20)}» no existe en esta empresa.")
    try:
        r = caja.importar_vales(fondos[0], insumo.fuente.nombre, contenido)
    except caja.ErrorBanco as e:
        return _rechazo(insumo, "caja", e.codigo, e.mensaje)
    return _hecho(insumo, "caja", {"fondo": fondos[0].clave, **r})


def _procesar_almacen(insumo, contenido):
    """F15.6 · El reporte de almacén del periodo del insumo → la propuesta de costo de ventas (la valida el contador)."""
    from . import costo
    if not insumo.periodo:
        raise ErrorBuzon("BUZ-DATO", "Indica de qué periodo es el reporte de almacén.")
    try:
        r = costo.proponer(insumo.periodo, insumo.fuente.nombre, contenido)
    except costo.ErrorCosto as e:
        return _rechazo(insumo, "costo", e.codigo, e.mensaje)
    p = r["propuesta"]
    return _hecho(insumo, "costo", {"propuesta": p.id, "version": p.version, "periodo": insumo.periodo, "lectura": r["como"],
                                    "costo": str(p.total), "cotejo_ok": r["cotejo"]["ok"], "pendiente": p.pendiente},
                  motivo="" if r["cotejo"]["ok"] else "El reporte no coincide con el libro: lo decide el contador al validar.")


def _escaneado(contenido):
    """Una imagen o un PDF sin capa de texto: el importador de bancos no lo lee."""
    if contenido[:5] == b"%PDF-":
        from .lector import texto_pdf
        return not texto_pdf(contenido).strip()
    return detectar_imagen("", contenido, None) is not None


def _procesar_banco(insumo, contenido):
    from . import bancos
    d = insumo.datos or {}
    cb = CuentaBancaria.objects.filter(cuenta_id=d.get("cuenta"), estado="activa").first() if d.get("cuenta") else None
    if cb is None:
        raise ErrorBuzon("BUZ-CUENTA", "Indica de qué cuenta bancaria es el estado: no se pudo saber por su nombre ni por su contenido.")
    clase = d.get("clase") if d.get("clase") in ("corte", "definitivo") else "corte"
    try:
        corte, nuevo = _importar_corte(bancos, cb, insumo.fuente.nombre, contenido, clase)
    except bancos.ErrorBanco as e:
        return _rechazo(insumo, "bancos", e.codigo, e.mensaje, {"cuenta": cb.cuenta_id})
    return _hecho(insumo, "bancos", {"cuenta": cb.cuenta_id, "corte": getattr(corte, "id", None), "nuevo": nuevo, "clase": clase})


def _importar_corte(bancos, cb, nombre, contenido, clase):
    r = bancos.importar_corte(cb, nombre, contenido, clase=clase)
    return r.corte, r.nuevo


def procesar_pendientes(limite=200):
    """Lo que quedó `recibido` o `clasificado` (una caída, un trabajo perdido): la red de seguridad de cada 10 minutos."""
    out = {"procesados": 0, "en_espera": 0, "rechazados": 0}
    for i in Insumo.objects.select_related("fuente").filter(estado__in=("recibido", "clasificado")).order_by("id")[:limite]:
        try:
            r = procesar(i)
        except Exception as e:                            # uno que truena no detiene a los demás (auditoría F13–F16)
            registrar("INSUMO_ERROR", {"insumo": i.id, "error": _texto(f"{type(e).__name__}: {e}", 300)})
            out["rechazados"] += 1
            continue
        out["procesados" if r.estado == "procesado" else "en_espera" if r.estado == "en_espera" else "rechazados"] += 1
    return out


# ═══════════════════════════════════════════════════════════════════════ Lo que decide una persona
def completar(insumo_id, tipo=None, datos=None):
    """La persona elige el tipo o completa el dato que faltaba (cuenta, corte, rango) y el insumo se procesa de nuevo."""
    _exigir("usar_buzon", "Tu función consulta: el tipo y los datos de un insumo los indica el auxiliar o el contador.")
    insumo = Insumo.objects.select_related("fuente").get(pk=insumo_id)
    if insumo.estado in ("procesado", "duplicado"):
        raise ErrorBuzon("BUZ-DUP", f"El insumo {insumo.id} ya está {ESTADOS[insumo.estado].lower()}.")
    campos = {"estado": "clasificado", "codigo": "", "motivo": ""}
    if tipo:
        if tipo not in TIPOS:
            raise ErrorBuzon("BUZ-TIPO", f"Tipo desconocido: «{_texto(tipo, 30)}».")
        campos.update(tipo=tipo, tipo_por="persona")
    elif not insumo.tipo:
        raise ErrorBuzon("BUZ-TIPO", "Elige el tipo del archivo.")
    if datos:
        campos["datos"] = {**(insumo.datos or {}), **_datos_validos(datos)}
    _actualizar(insumo.id, **campos)
    return procesar_id(insumo.id)


def rechazos_recientes(limite=20):
    """Lo que no llegó a guardarse (más de 50 MB, remitente no autorizado): su rechazo, con código, desde la bitácora."""
    from .models import Bitacora
    return [dict(momento=b.momento, usuario=b.usuario, **{k: b.detalle.get(k) for k in ("nombre", "canal", "codigo", "mensaje", "remitente")})
            for b in Bitacora.objects.filter(evento="INSUMO_RECHAZADO").order_by("-id")[:limite]]


def insumos(periodo=None, limite=200):
    from django.db.models import Q
    qs = Insumo.objects.select_related("fuente")
    if periodo:
        qs = qs.filter(Q(periodo=periodo) | Q(periodo__isnull=True))
    return list(qs.order_by("-id")[:limite])


# ═══════════════════════════════════════════════════════════════════════ Remitentes y responsable
@transaccion_empresa
def alta_remitente(correo, nombre, tipos=()):
    ctx = actual()
    if not puede(ctx.rol, "mantener_buzon"):
        raise negacion(ErrorBuzon("BUZ-PERMISO", "Los remitentes autorizados los da de alta el contador."), {"permiso": "mantener_buzon"})
    correo = _texto(correo, 200).lower()
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", correo) or not _texto(nombre):
        raise ErrorBuzon("BUZ-REMITENTE", "Indica un correo válido y el nombre del remitente.")
    tipos = [t for t in tipos if t in TIPOS]
    if RemitenteAutorizado.objects.filter(correo__iexact=correo, baja_en__isnull=True).exists():
        raise ErrorBuzon("BUZ-REMITENTE", f"{correo} ya está autorizado.")
    r = RemitenteAutorizado.objects.create(correo=correo, nombre=_texto(nombre, 120), tipos=tipos, alta_por=ctx.nombre_usuario,
                                           alta_en=timezone.now())
    registrar("REMITENTE_ALTA", {"remitente": r.id, "correo": correo, "tipos": tipos})
    return r


@transaccion_empresa
def baja_remitente(remitente_id):
    ctx = actual()
    if not puede(ctx.rol, "mantener_buzon"):
        raise negacion(ErrorBuzon("BUZ-PERMISO", "Los remitentes autorizados los da de baja el contador."), {"permiso": "mantener_buzon"})
    r = RemitenteAutorizado.objects.filter(pk=remitente_id, baja_en__isnull=True).first()
    if r is None:
        raise ErrorBuzon("BUZ-REMITENTE", "Ese remitente no está vigente.")
    r.baja_por, r.baja_en = ctx.nombre_usuario, timezone.now()
    r.save()
    registrar("REMITENTE_BAJA", {"remitente": r.id, "correo": r.correo})
    return r


def remitente_autorizado(correo):
    return RemitenteAutorizado.objects.filter(correo__iexact=_texto(correo, 200), baja_en__isnull=True).first()


def responsable_de(empresa):
    """El usuario del parámetro `buzon.responsable` de la empresa, o None. Lo lee con el usuario del contador vigente."""
    from despacho.contexto import contexto_empresa, hay_contexto
    from despacho import reloj
    from .tareas_cola import contador_vigente
    if hay_contexto():
        return parametros.texto("buzon.responsable", reloj.hoy())
    contador = contador_vigente(empresa)
    if contador is None:
        return None
    with contexto_empresa(empresa, contador, "contador"):
        return parametros.texto("buzon.responsable", reloj.hoy())
