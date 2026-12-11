"""F00.5 · Respaldo, verificación aislada y restauración de UN RFC (M18, RQ-38, A26).

Respaldo = pg_dump del esquema de la empresa + sus originales + manifiesto con conteos y huellas.
Verificar = restaurar en una base temporal aislada y cuadrar contra el manifiesto.
Restaurar = renombrar el esquema actual (si existe), restaurar, cuadrar y, si algo no cuadra, regresar como estaba.
"""
import hashlib
import json
import os
import shutil
import subprocess
import tarfile
import tempfile
from pathlib import Path

import psycopg
from django.conf import settings
from django.db import connection
from django.utils import timezone

from .bitacora import registrar_despacho, verificar_cadena
from .esquemas import ident, migrar_empresa, otorgar_privilegios, revocar_privilegios
from .models import Empresa, MigracionEmpresa

TABLAS = ["moneda", "sucursal", "periodo", "perfil_vigencia", "fuente_archivo", "bitacora", "poliza", "poliza_linea",
          # F01 · catálogo, terceros, diario y submayor mínimo
          "rubro", "cuenta", "equivalencia_externa", "mapa_version", "mapa_rubro", "tercero", "tercero_rol", "tercero_alias",
          "control_tercero", "evento_economico", "folio_consecutivo", "saldo_cuenta", "documento_cartera", "layout_version",
          "layout_aplicacion", "aplicacion",
          # F01V · documentos fiscales y propuestas
          "cuenta_funcion", "documento_fiscal", "ingesta_rechazo", "propuesta",
          # F02 · lotes, metadatos, relaciones, hallazgos y cobertura
          "ingesta_lote", "ingesta_lote_item", "documento_recarga", "metadato_carga", "cfdi_metadato", "documento_relacion",
          "hallazgo", "cobertura_dia"]


class RespaldoInvalido(Exception):
    pass


def _db():
    d = settings.DATABASES["default"]
    return dict(dbname=d["NAME"], user=d["USER"], password=d["PASSWORD"], host=d["HOST"] or "localhost", port=str(d["PORT"] or 5432))


def _env():
    d = _db()
    return {**os.environ, "PGPASSWORD": d["password"], "PGHOST": d["host"], "PGPORT": d["port"], "PGUSER": d["user"]}


def _sha(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def _conteos(cursor, esquema):
    out = {}
    for t in TABLAS:
        cursor.execute(f"SELECT to_regclass(%s)", [f"{esquema}.{t}"])
        if cursor.fetchone()[0] is not None:
            cursor.execute(f"SELECT count(*) FROM {ident(esquema)}.{ident(t)}")
            out[t] = cursor.fetchone()[0]
    return out


def respaldar(empresa, destino=None):
    destino = Path(destino or settings.RESPALDOS_DIR)
    destino.mkdir(parents=True, exist_ok=True)
    marca = timezone.now().strftime("%Y%m%dT%H%M%S%f")
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        subprocess.run(["pg_dump", "-Fc", "--no-owner", "--no-privileges", "-n", empresa.esquema,
                        "-f", str(tmp / "esquema.dump"), _db()["dbname"]], check=True, env=_env(), capture_output=True)
        with connection.cursor() as c:
            conteos = _conteos(c, empresa.esquema)
            cadena = verificar_cadena(c, f"{ident(empresa.esquema)}.bitacora")
            c.execute(f"SELECT huella, ruta, tamano FROM {ident(empresa.esquema)}.fuente_archivo ORDER BY id")
            originales = [dict(huella=h, ruta=r, tamano=t) for h, r, t in c.fetchall()]
        (tmp / "originales").mkdir()
        base = Path(settings.ORIGINALES_DIR) / empresa.esquema
        for o in originales:
            src = base / o["ruta"]
            if not src.exists() or _sha(src) != o["huella"]:
                raise RespaldoInvalido(f"Original faltante o alterado: {o['huella']}")
            shutil.copy2(src, tmp / "originales" / o["huella"])
        manifiesto = dict(rfc=empresa.rfc, razon_social=empresa.razon_social, esquema=empresa.esquema,
                          moneda_registro=empresa.moneda_registro, estado=empresa.estado,
                          migraciones=sorted(MigracionEmpresa.objects.filter(empresa=empresa, estado="ok").values_list("version", flat=True)),
                          generado_en=timezone.now().isoformat(), conteos=conteos, bitacora=cadena,
                          originales=originales, dump_sha256=_sha(tmp / "esquema.dump"))
        (tmp / "manifiesto.json").write_text(json.dumps(manifiesto, ensure_ascii=False, indent=1), encoding="utf8")
        archivo = destino / f"respaldo_{empresa.rfc}_{marca}.tar.gz"
        with tarfile.open(archivo, "w:gz") as tar:
            for p in ("manifiesto.json", "esquema.dump", "originales"):
                tar.add(tmp / p, arcname=p)
    registrar_despacho("RESPALDO_CREADO", {"rfc": empresa.rfc, "archivo": archivo.name, "conteos": conteos,
                                           "bitacora_cabeza": cadena["cabeza"]})
    return archivo


def _extraer(archivo, tmp):
    with tarfile.open(archivo, "r:gz") as tar:
        tar.extractall(tmp, filter="data")
    man = json.loads((Path(tmp) / "manifiesto.json").read_text(encoding="utf8"))
    errores = []
    if _sha(Path(tmp) / "esquema.dump") != man["dump_sha256"]:
        errores.append("La huella del volcado no coincide con el manifiesto.")
    for o in man["originales"]:
        p = Path(tmp) / "originales" / o["huella"]
        if not p.exists() or _sha(p) != o["huella"]:
            errores.append(f"Original faltante o alterado en el respaldo: {o['huella'][:12]}…")
    return man, errores


def _cuadrar(cursor, esquema, man):
    errores = []
    conteos = _conteos(cursor, esquema)
    if conteos != man["conteos"]:
        errores.append(f"Conteos distintos: respaldo {man['conteos']} · restaurado {conteos}")
    cadena = verificar_cadena(cursor, f"{ident(esquema)}.bitacora")
    if not cadena["ok"] or cadena["cabeza"] != man["bitacora"]["cabeza"]:
        errores.append(f"La bitácora restaurada no coincide: {cadena}")
    return errores, conteos, cadena


def verificar_respaldo(archivo):
    """Restaura en una base temporal aislada y cuadra contra el manifiesto. No toca la base de trabajo."""
    d = _db()
    base_tmp = f"verif_{d['dbname']}_{timezone.now().strftime('%H%M%S%f')}"[:63]
    with tempfile.TemporaryDirectory() as tmp:
        man, errores = _extraer(archivo, tmp)
        with psycopg.connect(dbname=d["dbname"], user=d["user"], password=d["password"], host=d["host"], port=d["port"], autocommit=True) as adm:
            adm.execute(f"CREATE DATABASE {ident(base_tmp)}")
        try:
            r = subprocess.run(["pg_restore", "--no-owner", "--no-privileges", "-d", base_tmp, str(Path(tmp) / "esquema.dump")],
                               env=_env(), capture_output=True, text=True)
            if r.returncode != 0:
                errores.append("pg_restore: " + r.stderr.strip()[:300])
            with psycopg.connect(dbname=base_tmp, user=d["user"], password=d["password"], host=d["host"], port=d["port"]) as cx:
                with cx.cursor() as c:
                    e2, conteos, cadena = _cuadrar(c, man["esquema"], man)
                    errores += e2
        finally:
            with psycopg.connect(dbname=d["dbname"], user=d["user"], password=d["password"], host=d["host"], port=d["port"], autocommit=True) as adm:
                adm.execute(f"DROP DATABASE IF EXISTS {ident(base_tmp)}")
    return dict(ok=not errores, errores=errores, rfc=man["rfc"], conteos=man["conteos"], bitacora=man["bitacora"],
                originales=len(man["originales"]))


def restaurar(archivo, usuario="sistema"):
    """Restaura un RFC desde su respaldo verificado. Las demás empresas no se tocan."""
    v = verificar_respaldo(archivo)
    if not v["ok"]:
        raise RespaldoInvalido("; ".join(v["errores"]))
    with tempfile.TemporaryDirectory() as tmp:
        man, _ = _extraer(archivo, tmp)
        empresa = Empresa.objects.get(rfc=man["rfc"])
        esq = empresa.esquema
        previo = None
        with connection.cursor() as c:
            c.execute("SELECT 1 FROM pg_namespace WHERE nspname = %s", [esq])
            if c.fetchone():
                previo = f"{esq}_previo_{timezone.now().strftime('%H%M%S')}"[:63]
                c.execute(f"ALTER SCHEMA {ident(esq)} RENAME TO {ident(previo)}")
                revocar_privilegios(empresa, previo)
        r = subprocess.run(["pg_restore", "--no-owner", "--no-privileges", "-d", _db()["dbname"], str(Path(tmp) / "esquema.dump")],
                           env=_env(), capture_output=True, text=True)
        with connection.cursor() as c:
            errores, conteos, cadena = _cuadrar(c, esq, man)
            if r.returncode != 0:
                errores.insert(0, "pg_restore: " + r.stderr.strip()[:300])
            if errores:
                c.execute(f"DROP SCHEMA IF EXISTS {ident(esq)} CASCADE")
                if previo:
                    c.execute(f"ALTER SCHEMA {ident(previo)} RENAME TO {ident(esq)}")
                    otorgar_privilegios(empresa)
                raise RespaldoInvalido("Restauración revertida: " + "; ".join(errores))
        # Originales: direccionados por huella, se reponen los que falten.
        base = Path(settings.ORIGINALES_DIR) / esq
        for o in man["originales"]:
            dst = base / o["ruta"]
            if not dst.exists() or _sha(dst) != o["huella"]:
                dst.parent.mkdir(parents=True, exist_ok=True)
                if dst.exists():
                    os.chmod(dst, 0o644)
                    dst.unlink()
                shutil.copy2(Path(tmp) / "originales" / o["huella"], dst)
                os.chmod(dst, 0o444)
        # Versiones registradas = las del respaldo; luego se aplica lo que falte.
        MigracionEmpresa.objects.filter(empresa=empresa).exclude(version__in=man["migraciones"]).delete()
        otorgar_privilegios(empresa)
        ok, detalle = migrar_empresa(empresa)
    registrar_despacho("RESPALDO_RESTAURADO", {"rfc": empresa.rfc, "archivo": Path(archivo).name, "conteos": conteos,
                                               "esquema_previo": previo, "migraciones": detalle}, usuario=usuario)
    return dict(rfc=empresa.rfc, conteos=conteos, bitacora=cadena, esquema_previo=previo, migraciones=detalle)
