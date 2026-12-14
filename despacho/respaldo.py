"""F00.5 · Respaldo, verificación aislada y restauración de UN RFC (M18, RQ-38, A26).

Respaldo = pg_dump del esquema de la empresa + sus originales + manifiesto con conteos y huellas.
Verificar = restaurar en una base temporal aislada y cuadrar contra el manifiesto.
Restaurar = renombrar el esquema actual (si existe), restaurar, cuadrar y, si algo no cuadra, regresar como estaba.
"""
import hashlib
import hmac
import json
import os
import re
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
          "hallazgo", "cobertura_dia",
          # F03 · reglas, clasificación, correcciones, aclaraciones y medición
          "regla_clasificacion", "clasificacion_linea", "correccion_clasificacion", "politica_agrupacion", "aclaracion",
          "lote_preparacion", "revision_tiempo",
          "parametro", "cartera_marca", "comparacion_externa",
          # F04 · bancos, layout, rectificación, conciliación, caja y préstamos
          "cuenta_bancaria", "mapeo_bancario", "corte_bancario", "movimiento_bancario", "corte_movimiento", "partida_transito",
          "aclaracion_bancaria", "rectificacion", "conciliacion", "fondo_caja", "vale_caja", "arqueo_caja", "prestamo", "prestamo_pago",
          # F04FX · tipos de cambio y valuaciones de cierre
          "tipo_cambio", "valuacion",
          # F05 · filtros guardados, dimensión sucursal, reparto, «Por asignar» y medición del recorrido
          "filtro_guardado", "dimension", "documento_sucursal", "regla_reparto", "regla_reparto_parte", "asignacion_dimension",
          "asignacion_dimension_parte", "responsable_dimension", "medicion_recorrido",
          # F06 · emisiones de estados financieros
          "emision_estado",
          # F06A · activos fijos
          "activo", "activo_mejora", "depreciacion", "activo_baja", "declaracion_activos",
          # F07 · cierre, reapertura, informe D+1, recorrido del hallazgo y expediente
          "cierre", "pendiente_cierre", "efecto_externo", "reapertura", "poliza_periodo_anterior", "documento_tardio", "informe_diario",
          "hallazgo_resolucion", "paquete", "entrega", "evaluacion", "agente_estado", "propuesta_ia", "ia_consulta",
          # F09 · papeles fiscales
          "parametro_fiscal", "papel_fiscal", "acuse_fiscal", "resolucion_fiscal",
          # F10 · archivos para el SAT y sus acuses
          "envio_sat", "acuse_envio", "plantilla_reporte",
          # F12 · paralelo con CONTPAQi y nómina externa
          "acta_apertura", "comparacion", "acta_transicion", "nomina_externa",
          # F13 · buzón, lecturas, mapeos de archivos y borradores (faltaban: el respaldo del RFC no los llevaba)
          "insumo", "remitente_autorizado", "lectura_documento", "mapeo_archivo", "borrador_mensaje",
          # F14 · seguimiento de REP
          "seguimiento_rep", "senal_propuesta", "muestra", "muestra_poliza",
          # F15 · reglas de identificación bancaria
          "regla_banco", "comprobante_ligado", "expediente_papeles",
          # Auditoría F13–F16 · C2: CFDI del banco que el contador decidió provisionar aparte
          "cfdi_banco_aparte"]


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
        cursor.execute("SELECT to_regclass(%s)", [f"{esquema}.{t}"])
        if cursor.fetchone()[0] is not None:
            cursor.execute(f"SELECT count(*) FROM {ident(esquema)}.{ident(t)}")
            out[t] = cursor.fetchone()[0]
    return out


HUELLA_RE = re.compile(r"[0-9a-f]{64}\Z")
ESQUEMA_RE = re.compile(r"e_[a-z0-9]{12,13}\Z")


def _conectar(base=None, **extra):
    d = _db()
    return psycopg.connect(dbname=base or d["dbname"], user=d["user"], password=d["password"], host=d["host"], port=d["port"], **extra)


def _firma(manifiesto_bytes):
    """HMAC del manifiesto con la llave de la instalación: un respaldo armado o alterado fuera del sistema no la trae."""
    llave = (os.environ.get("RESPALDO_LLAVE") or settings.SECRET_KEY).encode("utf8")
    return hmac.new(llave, b"respaldo-v1|" + manifiesto_bytes, hashlib.sha256).hexdigest()


def respaldar(empresa, destino=None):
    destino = Path(destino or settings.RESPALDOS_DIR)
    destino.mkdir(parents=True, exist_ok=True)
    marca = timezone.now().strftime("%Y%m%dT%H%M%S%f")
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        # Volcado, conteos, cadena y lista de originales salen de LA MISMA instantánea: lo que se valide mientras
        # corre el respaldo queda fuera de todo o dentro de todo, nunca a medias.
        with _conectar() as cx:
            with cx.cursor() as c:
                c.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
                c.execute("SELECT pg_export_snapshot()")
                instantanea = c.fetchone()[0]
                subprocess.run(["pg_dump", "-Fc", "--no-owner", "--no-privileges", "-n", empresa.esquema, f"--snapshot={instantanea}",
                                "-f", str(tmp / "esquema.dump"), _db()["dbname"]], check=True, env=_env(), capture_output=True)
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
        crudo = json.dumps(manifiesto, ensure_ascii=False, indent=1).encode("utf8")
        (tmp / "manifiesto.json").write_bytes(crudo)
        (tmp / "firma.txt").write_text(_firma(crudo), encoding="ascii")
        archivo = destino / f"respaldo_{empresa.rfc}_{marca}.tar.gz"
        with tarfile.open(archivo, "w:gz") as tar:
            for p in ("manifiesto.json", "firma.txt", "esquema.dump", "originales"):
                tar.add(tmp / p, arcname=p)
        os.chmod(archivo, 0o600)                      # el respaldo trae toda la contabilidad de la empresa: sólo su dueño lo lee
    registrar_despacho("RESPALDO_CREADO", {"rfc": empresa.rfc, "archivo": archivo.name, "conteos": conteos,
                                           "bitacora_cabeza": cadena["cabeza"], "bitacora_total": cadena["total"]})
    return archivo


def _extraer(archivo, tmp):
    """Extrae el respaldo y valida su forma: nada de lo que dice el manifiesto se usa sin comprobar."""
    with tarfile.open(archivo, "r:gz") as tar:
        tar.extractall(tmp, filter="data")
    crudo = (Path(tmp) / "manifiesto.json").read_bytes()
    try:
        man = json.loads(crudo.decode("utf8"))
        esquema, originales = man["esquema"], man["originales"]
        man["rfc"], man["conteos"], man["bitacora"]["cabeza"], man["dump_sha256"], man["migraciones"]
    except (ValueError, KeyError, TypeError) as e:
        raise RespaldoInvalido(f"El manifiesto del respaldo es ilegible o está incompleto ({type(e).__name__}).")
    if not isinstance(esquema, str) or not ESQUEMA_RE.match(esquema):
        raise RespaldoInvalido("El manifiesto no indica un esquema de empresa válido.")
    errores = []
    f = Path(tmp) / "firma.txt"
    man["_firma"] = "ausente" if not f.exists() else ("valida" if hmac.compare_digest(f.read_text(encoding="ascii").strip(), _firma(crudo))
                                                      else "invalida")
    if _sha(Path(tmp) / "esquema.dump") != man["dump_sha256"]:
        errores.append("La huella del volcado no coincide con el manifiesto.")
    for o in originales:
        h = o.get("huella") if isinstance(o, dict) else None
        if not isinstance(h, str) or not HUELLA_RE.match(h) or o.get("ruta") != f"{h[:2]}/{h}":
            # La ruta de un original es su huella y nada más: así ningún manifiesto puede escribir fuera de su carpeta.
            raise RespaldoInvalido("El manifiesto trae un original con huella o ruta inválida.")
        p = Path(tmp) / "originales" / h
        if not p.exists() or _sha(p) != h:
            errores.append(f"Original faltante o alterado en el respaldo: {h[:12]}…")
    return man, errores


def _restaurar_esquema(base, esquema, dump):
    """Restaura SÓLO los objetos del esquema de la empresa, todo o nada. Devuelve el error de pg_restore o ''."""
    with _conectar(base, autocommit=True) as cx:
        cx.execute(f"CREATE SCHEMA {ident(esquema)}")
    r = subprocess.run(["pg_restore", "--no-owner", "--no-privileges", "--single-transaction", "--exit-on-error", "-n", esquema,
                        "-d", base, str(dump)], env=_env(), capture_output=True, text=True)
    return "" if r.returncode == 0 else "pg_restore: " + r.stderr.strip()[:300]


def _cuadrar(cursor, esquema, man):
    errores = []
    conteos = _conteos(cursor, esquema)
    if conteos != man["conteos"]:
        errores.append(f"Conteos distintos: respaldo {man['conteos']} · restaurado {conteos}")
    cadena = verificar_cadena(cursor, f"{ident(esquema)}.bitacora")
    if not cadena["ok"] or cadena["cabeza"] != man["bitacora"]["cabeza"]:
        errores.append(f"La bitácora restaurada no coincide: {cadena}")
    cursor.execute(f"SELECT huella, ruta FROM {ident(esquema)}.fuente_archivo ORDER BY id")
    if [(o["huella"], o["ruta"]) for o in man["originales"]] != [tuple(f) for f in cursor.fetchall()]:
        errores.append("La lista de originales del manifiesto no coincide con la del esquema restaurado.")
    return errores, conteos, cadena


def verificar_respaldo(archivo):
    """Restaura en una base temporal aislada y cuadra contra el manifiesto. No toca la base de trabajo."""
    d = _db()
    base_tmp = f"verif_{d['dbname']}_{timezone.now().strftime('%H%M%S%f')}"[:63]
    with tempfile.TemporaryDirectory() as tmp:
        man, errores = _extraer(archivo, tmp)
        with _conectar(autocommit=True) as adm:
            adm.execute(f"CREATE DATABASE {ident(base_tmp)}")
        conteos = cadena = None
        try:
            error = _restaurar_esquema(base_tmp, man["esquema"], Path(tmp) / "esquema.dump")
            if error:
                errores.append(error)
            else:
                with _conectar(base_tmp) as cx:
                    with cx.cursor() as c:
                        e2, conteos, cadena = _cuadrar(c, man["esquema"], man)
                        errores += e2
        finally:
            with _conectar(autocommit=True) as adm:
                adm.execute(f"DROP DATABASE IF EXISTS {ident(base_tmp)}")
    return dict(ok=not errores, errores=errores, rfc=man["rfc"], conteos=man["conteos"], bitacora=man["bitacora"],
                originales=len(man["originales"]), firma=man["_firma"])


def restaurar(archivo, usuario="sistema", aceptar_sin_firma=False):
    """Restaura un RFC desde su respaldo verificado. Las demás empresas no se tocan.

    Sólo se restaura un respaldo firmado por esta instalación. Uno sin firma o con firma de otra llave (otro servidor,
    una versión anterior) exige `aceptar_sin_firma=True`: es una decisión explícita de quien responde por el archivo.
    """
    v = verificar_respaldo(archivo)
    if not v["ok"]:
        raise RespaldoInvalido("; ".join(v["errores"]))
    if v["firma"] != "valida" and not aceptar_sin_firma:
        raise RespaldoInvalido(f"La firma del respaldo es {v['firma']}: no fue generado por esta instalación o fue alterado. "
                               "Si confías en su origen, restaura con --aceptar-sin-firma.")
    with tempfile.TemporaryDirectory() as tmp:
        man, _ = _extraer(archivo, tmp)
        empresa = Empresa.objects.filter(rfc=man["rfc"]).first()
        if empresa is None:
            raise RespaldoInvalido(f"La empresa {man['rfc']} no existe en este despacho.")
        esq = empresa.esquema
        if man["esquema"] != esq:
            raise RespaldoInvalido(f"El respaldo es del esquema {man['esquema']} y la empresa {empresa.rfc} usa {esq}.")
        previo = None
        with connection.cursor() as c:
            c.execute("SELECT 1 FROM pg_namespace WHERE nspname = %s", [esq])
            if c.fetchone():
                previo = f"{esq}_previo_{timezone.now().strftime('%H%M%S')}"[:63]
                c.execute(f"ALTER SCHEMA {ident(esq)} RENAME TO {ident(previo)}")
                revocar_privilegios(empresa, previo)
        completo = False
        try:
            errores = [e for e in [_restaurar_esquema(_db()["dbname"], esq, Path(tmp) / "esquema.dump")] if e]
            conteos = cadena = None
            if not errores:
                with connection.cursor() as c:
                    errores, conteos, cadena = _cuadrar(c, esq, man)
            if errores:
                raise RespaldoInvalido("Restauración revertida: " + "; ".join(errores))
            completo = True
        finally:
            if not completo:
                # Pase lo que pase (error, interrupción, caída de pg_restore) la empresa vuelve a su esquema anterior.
                with connection.cursor() as c:
                    c.execute(f"DROP SCHEMA IF EXISTS {ident(esq)} CASCADE")
                    if previo:
                        c.execute(f"ALTER SCHEMA {ident(previo)} RENAME TO {ident(esq)}")
                if previo:
                    otorgar_privilegios(empresa)
        # Originales: direccionados por huella, se reponen los que falten.
        base = Path(settings.ORIGINALES_DIR) / esq
        for o in man["originales"]:
            dst = base / o["huella"][:2] / o["huella"]
            if not dst.exists() or _sha(dst) != o["huella"]:
                dst.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                if dst.exists():
                    os.chmod(dst, 0o600)
                    dst.unlink()
                shutil.copy2(Path(tmp) / "originales" / o["huella"], dst)
                os.chmod(dst, 0o400)
        # Versiones registradas = las del respaldo; luego se aplica lo que falte.
        MigracionEmpresa.objects.filter(empresa=empresa).exclude(version__in=man["migraciones"]).delete()
        otorgar_privilegios(empresa)
        ok, detalle = migrar_empresa(empresa)
    registrar_despacho("RESPALDO_RESTAURADO", {"rfc": empresa.rfc, "archivo": Path(archivo).name, "conteos": conteos,
                                               "esquema_previo": previo, "migraciones": detalle, "firma": v["firma"]}, usuario=usuario)
    return dict(rfc=empresa.rfc, conteos=conteos, bitacora=cadena, esquema_previo=previo, migraciones=detalle, firma=v["firma"])
