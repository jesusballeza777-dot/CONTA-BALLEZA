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
