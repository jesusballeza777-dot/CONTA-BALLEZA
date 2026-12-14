"""F13.2 · Canal de carpeta del buzón: una subcarpeta por RFC; lo leído pasa a `procesados/AAAA-MM-DD/`.

Corre como el responsable del buzón de cada empresa (`buzon.responsable`) con `ejecutar_tarea()`. Sin responsable vigente
la carpeta de esa empresa no se lee (`TAREA_CANCELADA`) y sus archivos se quedan donde están. Un archivo que no se pudo
guardar (más de 50 MB) pasa a `rechazados/AAAA-MM-DD/` y su rechazo queda en la bitácora de la empresa con su código.
Sólo archivos regulares del primer nivel de cada subcarpeta; los enlaces simbólicos y los ocultos no se siguen ni se leen.
Sólo con la capacidad `buzon_carpeta` encendida.
"""
import hashlib
import os
import re
import shutil
import stat
from pathlib import Path

from despacho import capacidades, reloj
from despacho.bitacora import registrar_despacho
from despacho.models import Empresa
from despacho.tareas import CANCELADA, ejecutar_tarea

from . import buzon

RFC_CARPETA = re.compile(r"^[A-ZÑ&]{3,4}[0-9]{6}[A-Z0-9]{3}$")
RESERVADAS = {"procesados", "rechazados"}


def _destino(carpeta, sub, fecha, nombre):
    d = carpeta / sub / fecha.isoformat()
    d.mkdir(parents=True, exist_ok=True)
    final, n = d / nombre, 1
    while final.exists():
        n += 1
        final = d / f"{Path(nombre).stem}_{n}{Path(nombre).suffix}"
    return final


def _leer_seguro(p, canal="carpeta"):
    """Los bytes de un archivo regular sin seguir enlaces (O_NOFOLLOW) y midiendo antes de leer: un archivo de más de 50 MB no
    se carga en memoria; su huella se calcula por partes y queda su rechazo BUZ-TAMANO (auditoría F13–F16)."""
    fd = os.open(p, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    with os.fdopen(fd, "rb") as f:
        info = os.fstat(f.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise buzon.ErrorBuzon("BUZ-CARPETA", f"{p.name} no es un archivo regular.")
        if info.st_size > buzon.MAX_BYTES:
            h = hashlib.sha256()
            for bloque in iter(lambda: f.read(1 << 20), b""):
                h.update(bloque)
            buzon.rechazo_tamano(p.name, h.hexdigest(), info.st_size, canal)
        return f.read(buzon.MAX_BYTES + 1)


def archivos_de(carpeta):
    return sorted(p for p in carpeta.iterdir() if p.is_file() and not p.is_symlink() and not p.name.startswith("."))


def leer(raiz, fecha=None):
    """Lee cada subcarpeta de `raiz` con nombre de RFC de una empresa activa. Devuelve dict RFC → resumen."""
    capacidades.exigir("buzon_carpeta")
    raiz = Path(raiz)
    if not raiz.is_dir():
        raise buzon.ErrorBuzon("BUZ-CARPETA", f"No existe la carpeta {raiz}.")
    fecha = fecha or reloj.hoy()
    resumen = {}
    for carpeta in sorted(p for p in raiz.iterdir() if p.is_dir() and not p.is_symlink()):
        rfc = carpeta.name.upper()
        if not RFC_CARPETA.match(rfc):
            continue
        empresa = Empresa.objects.filter(rfc=rfc, estado="activa").first()
        if empresa is None:
            resumen[rfc] = dict(estado="sin_empresa", recibidos=0, rechazados=0)
            continue
        pendientes = archivos_de(carpeta)
        if not pendientes:
            resumen[rfc] = dict(estado="vacia", recibidos=0, rechazados=0)
            continue
        responsable = buzon.responsable_de(empresa)
        if not responsable:
            registrar_despacho("TAREA_CANCELADA", {"tarea": "leer_buzon_carpeta", "rfc": rfc,
                                                   "motivo": "sin responsable del buzón (parámetro buzon.responsable)"})
            resumen[rfc] = dict(estado="cancelada", recibidos=0, rechazados=0, pendientes=len(pendientes))
            continue

        def recibir(ctx, pendientes=pendientes, carpeta=carpeta):
            hechos = dict(estado="leida", recibidos=0, duplicados=0, rechazados=0, insumos=[])
            for p in pendientes:
                ctx.verificar()                           # el permiso, antes de cada escritura
                try:
                    i = buzon.recibir(p.name, _leer_seguro(p), canal="carpeta")
                except OSError:                           # se volvió enlace, desapareció o no se puede leer: se queda donde está
                    hechos["rechazados"] += 1
                    continue
                except buzon.ErrorBuzon:
                    shutil.move(str(p), _destino(carpeta, "rechazados", fecha, p.name))
                    hechos["rechazados"] += 1
                    continue
                shutil.move(str(p), _destino(carpeta, "procesados", fecha, p.name))   # el original ya está guardado
                hechos["duplicados" if i.estado == "duplicado" else "recibidos"] += 1
                hechos["insumos"].append(i.id)
            return hechos

        r = ejecutar_tarea(rfc, responsable, "leer_buzon_carpeta", recibir, atomica=False, senal_cancelada=True)
        resumen[rfc] = r if isinstance(r, dict) else dict(estado="cancelada", recibidos=0, rechazados=0, pendientes=len(pendientes))
    return resumen
