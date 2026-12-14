"""F00.4 · Almacén de originales: archivo inmutable direccionado por su huella SHA-256 (M04, M18)."""
import hashlib
import os
import secrets
from pathlib import Path

from django.conf import settings
from django.db import transaction

from despacho.bitacora import registrar
from despacho.contexto import actual, cache_delete, candado

from .models import FuenteArchivo

TIPOS = {".xml": "xml", ".zip": "zip", ".pdf": "pdf", ".csv": "csv", ".xlsx": "xlsx", ".txt": "txt"}
MAX_BYTES = 50 * 1024 * 1024

# DEC-03 · El despacho no custodia la e.firma ni el CSD: ni el certificado, ni la llave privada, ni sus contenedores. Si alguien los
# manda por error (al buzón, a una pantalla de carga o dentro de un ZIP), no se guardan: el original es inmutable y no se podría borrar.
EXT_EFIRMA = (".key", ".cer", ".pfx", ".p12", ".pem", ".req", ".crt", ".der", ".p8", ".pk8")
_OID_LLAVE = (bytes.fromhex("06092a864886f70d01050d"),        # PBES2: llave privada cifrada (la .key del SAT)
              bytes.fromhex("06092a864886f70d010101"),        # rsaEncryption: llave o certificado RSA
              bytes.fromhex("060b2a864886f70d010c0a0102"))    # PKCS#12: bolsa de llave cifrada
_PEM = (b"PRIVATE KEY-----", b"BEGIN CERTIFICATE-----", b"BEGIN ENCRYPTED", b"BEGIN CERTIFICATE REQUEST")


class OriginalProhibido(ValueError):
    """Un archivo que el sistema no debe guardar (DEC-03). Es `ValueError`: toda pantalla de carga ya lo muestra como rechazo."""

    def __init__(self, codigo, mensaje):
        self.codigo, self.mensaje = codigo, mensaje
        super().__init__(f"{codigo} · {mensaje}")


_COMPRIMIDOS_OPACOS = ((b"7z\xbc\xaf\x27\x1c", "7z"), (b"Rar!\x1a\x07", "RAR"))
_MIEMBRO_REVISADO = 64 * 1024            # un certificado o una llave pesan unos KB: se lee el contenido de todo miembro hasta este tamaño
_PRESUPUESTO = 200 * 1024 * 1024         # lo más que se descomprime para revisar un ZIP (también lo que viene dentro de otro ZIP)


def _llave_en(nombre, datos):
    """¿Estos bytes (o este nombre) son un certificado o una llave? Motivo o ""."""
    if nombre.endswith(EXT_EFIRMA):
        return f"extensión {Path(nombre).suffix} de certificado o llave"
    cabeza = datos[:4096]
    if b"-----BEGIN" in cabeza and any(m in cabeza for m in _PEM):
        return "certificado o llave en formato PEM"
    if datos[:1] == b"\x30" and datos[1:2] in (b"\x82", b"\x83", b"\x81") and any(o in cabeza for o in _OID_LLAVE):
        return "certificado o llave en formato DER"
    return ""


def _en_zip(contenido, profundidad, presupuesto):
    """Revisa un ZIP por nombre y por contenido (miembros chicos y ZIP dentro del ZIP). Devuelve (motivo, presupuesto restante)."""
    import io
    import zipfile
    try:
        with zipfile.ZipFile(io.BytesIO(contenido)) as z:
            for info in z.infolist():
                n = info.filename.lower()
                if n.endswith(EXT_EFIRMA):
                    return f"el ZIP trae «{Path(info.filename).name[:60]}», un certificado o llave", presupuesto
                if info.is_dir() or presupuesto <= 0:
                    continue
                anidado = n.endswith(".zip")
                if info.file_size > (presupuesto if anidado else _MIEMBRO_REVISADO):
                    continue
                if anidado and profundidad >= 2:
                    return f"el ZIP trae «{Path(info.filename).name[:60]}», otro ZIP dentro de un ZIP dentro de un ZIP: no se revisa", presupuesto
                with z.open(info) as f:
                    datos = f.read(info.file_size + 1)
                presupuesto -= len(datos)
                motivo = _llave_en(n, datos)
                if motivo:
                    return f"el ZIP trae «{Path(info.filename).name[:60]}»: {motivo}", presupuesto
                if anidado or datos[:4] == b"PK\x03\x04":
                    motivo, presupuesto = _en_zip(datos, profundidad + 1, presupuesto)
                    if motivo:
                        return f"dentro de «{Path(info.filename).name[:60]}»: {motivo}", presupuesto
    except (zipfile.BadZipFile, zipfile.LargeZipFile, NotImplementedError, RuntimeError, EOFError, ValueError, OSError):
        return "", presupuesto
    return "", presupuesto


def zip_razonable(contenido, tope=_PRESUPUESTO):
    """Un ZIP (o un .xlsx) cuyo contenido declarado cabe en `tope`: `zipfile` nunca entrega más bytes de los que declara cada
    miembro, así que esta suma acota lo que un lector puede descomprimir (bomba de descompresión; auditoría F13–F16)."""
    import io
    import zipfile
    try:
        with zipfile.ZipFile(io.BytesIO(contenido)) as z:
            return sum(i.file_size for i in z.infolist()) <= tope
    except (zipfile.BadZipFile, OSError, ValueError, EOFError):
        return False


def material_de_efirma(nombre, contenido: bytes):
    """¿Es (o trae dentro de un ZIP, también de un ZIP dentro de otro) un certificado, una llave privada o un contenedor de e.firma o
    CSD? Devuelve el motivo o "".

    Por la extensión, por la cabecera PEM y por la estructura DER (ASN.1) con los identificadores de llave o certificado; dentro de
    un ZIP, por el nombre de cada miembro y por el contenido de los miembros chicos (una llave renombrada «.bin» también se ve).
    Un comprimido 7z o RAR no se puede revisar y no se guarda. Un CFDI trae el certificado del emisor en base64 dentro de un
    atributo: eso es texto del comprobante y no se confunde con un archivo."""
    import io
    import zipfile
    nombre = str(nombre or "").lower()
    motivo = _llave_en(nombre, contenido)
    if motivo:
        return motivo
    for firma, clase in _COMPRIMIDOS_OPACOS:
        if contenido[:len(firma)] == firma:
            return f"archivo comprimido {clase}: no se puede revisar que no traiga la e.firma; se manda descomprimido o en ZIP"
    if contenido[:4] == b"PK\x03\x04" or nombre.endswith(".zip") or zipfile.is_zipfile(io.BytesIO(contenido)):
        return _en_zip(contenido, 0, _PRESUPUESTO)[0]
    return ""


def ruta_absoluta(empresa, ruta_relativa):
    return Path(settings.ORIGINALES_DIR) / empresa.esquema / ruta_relativa


def guardar_original(nombre, contenido: bytes, origen="carga"):
    """Guarda un original en la empresa del contexto. Devuelve (FuenteArchivo, nuevo).

    El mismo contenido otra vez → el registro existente y 0 efectos (sólo queda el intento en bitácora).
    """
    ctx = actual()
    if len(contenido) > MAX_BYTES:
        raise ValueError("El archivo excede 50 MB.")
    nombre = os.path.basename(nombre or "sin_nombre")[:200]
    huella = hashlib.sha256(contenido).hexdigest()
    motivo = material_de_efirma(nombre, contenido)
    if motivo:
        e = OriginalProhibido("ORI-EFIRMA", f"{nombre}: {motivo}. El despacho no guarda la e.firma, el CSD ni sus llaves (DEC-03): "
                                            f"no se guardó. Si era otro archivo, súbelo por separado.")
        detalle = {"nombre": nombre, "huella": huella, "tamano": len(contenido), "codigo": "ORI-EFIRMA", "motivo": motivo}
        from despacho.bitacora import en_transaccion_empresa
        # Dentro de una transacción, el ROLLBACK se llevaría el registro: lo escribe `transaccion_empresa` (o el middleware)
        # después de revertir, como una negación de permiso (auditoría F13–F16). Fuera de `transaccion_empresa` se registra
        # ya; si un `atomic` externo lo revierte, el middleware lo vuelve a escribir (nunca quedan los dos: uno se revirtió).
        if transaction.get_connection().in_atomic_block:
            e.tras_rollback = ("ORIGINAL_RECHAZADO", detalle)
        if not en_transaccion_empresa():
            registrar("ORIGINAL_RECHAZADO", detalle)
        raise e
    with transaction.atomic():
        candado(f"original|{huella}")                # dos cargas simultáneas del mismo archivo: una registra, la otra lo reconoce
        existente = FuenteArchivo.objects.filter(huella=huella).first()
        if existente:
            registrar("ORIGINAL_DUPLICADO", {"nombre": nombre, "huella": huella, "registro": existente.id})
            return existente, False

        relativa = f"{huella[:2]}/{huella}"
        destino = ruta_absoluta(ctx.empresa, relativa)
        destino.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        if destino.exists() and hashlib.sha256(destino.read_bytes()).hexdigest() != huella:
            os.chmod(destino, 0o600)                  # un archivo truncado por una caída no se da por bueno: se reescribe
            destino.unlink()
        if not destino.exists():
            tmp = destino.with_name(f"{huella}.{secrets.token_hex(6)}.tmp")
            with open(tmp, "wb") as f:
                f.write(contenido)
                f.flush()
                os.fsync(f.fileno())
            os.chmod(tmp, 0o400)                      # sólo lectura y sólo para el usuario del sistema
            os.replace(tmp, destino)
        fa = FuenteArchivo.objects.create(huella=huella, nombre=nombre, tipo=TIPOS.get(Path(nombre).suffix.lower(), "otro"),
                                          tamano=len(contenido), ruta=relativa, origen=origen, recibido_por=ctx.nombre_usuario)
        registrar("ORIGINAL_REGISTRADO", {"id": fa.id, "nombre": nombre, "huella": huella, "tamano": len(contenido)})
    cache_delete("total_originales")
    return fa, True


def celda_csv(valor):
    """Texto de un tercero (nombre de archivo, cuenta, concepto) listo para CSV: una hoja de cálculo no lo evalúa como fórmula."""
    t = "" if valor is None else str(valor)
    return "'" + t if t[:1] in ("=", "+", "-", "@", "\t", "\r") else t


def leer_carga(f, maximo=MAX_BYTES):
    """Contenido de un archivo subido, o None si excede el tope: el tamaño se revisa ANTES de leerlo a memoria."""
    if getattr(f, "size", 0) > maximo:
        return None
    return f.read()


def verificar_original(fa, empresa=None):
    empresa = empresa or actual().empresa
    p = ruta_absoluta(empresa, fa.ruta)
    return p.exists() and hashlib.sha256(p.read_bytes()).hexdigest() == fa.huella
