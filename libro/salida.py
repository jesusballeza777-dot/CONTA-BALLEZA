"""F12.3 · Expediente de salida de un RFC y restauración de prueba (biblia M18 · RQ-38 · A26).

Cuando un cliente se va, el despacho le entrega su contabilidad completa y verificable, sin tocar la de nadie más:

    expediente_salida_<RFC>_<marca>.zip
        LEEME.txt · manifiesto.json (cada archivo con su huella) · firma.txt
        contabilidad/  catálogo, pólizas, líneas, balanza por periodo, cierres
        cartera/       documentos con su UUID y sus aplicaciones
        fiscal/        comprobantes registrados
        terceros.csv · permisos.csv · bitacora.csv
        originales/    cada XML, PDF y CSV recibido, por su huella, con su índice
        respaldo/      el respaldo técnico de la empresa, ya restaurado en una base aislada y cuadrado

Todo sale en formatos abiertos (CSV y los originales tal como llegaron). `verificar_expediente()` recalcula las huellas,
restaura el respaldo en una base aislada y cuadra diario, documentos y permisos contra el manifiesto: «restauración con
diferencias → no se da por exitosa». `probar_restauracion()` deja constancia de una restauración de prueba (la exige la
transición del paralelo, §17.2). Las consultas de la empresa ocurren dentro de `contexto_empresa()`.
"""
import csv
import hashlib
import hmac
import json
import os
import re
import shutil
import tempfile
import zipfile
from decimal import Decimal
from pathlib import Path

from django.conf import settings
from django.utils import timezone

from despacho import respaldo
from despacho.bitacora import registrar_despacho
from despacho.contexto import contexto_empresa
from despacho.models import Asignacion, PruebaRestauracion

from . import consultas
from .models import (Aplicacion, Bitacora, Cierre, Cuenta, DocumentoCartera, DocumentoFiscal, FuenteArchivo, Periodo, Poliza, PolizaLinea,
                     Tercero, TerceroRol)
from .originales import celda_csv, ruta_absoluta

CERO = Decimal("0.00")
LEEME = """EXPEDIENTE DE SALIDA · {razon} · {rfc}
Generado el {fecha} por {usuario}.

Este archivo contiene toda la contabilidad de la empresa que el despacho llevó en su sistema, y nada de ninguna otra.
Está en formatos abiertos: los CSV se abren con cualquier hoja de cálculo (UTF-8, separados por comas) y los originales
son los archivos tal como se recibieron (XML del SAT, PDF, estados bancarios), nombrados por su huella SHA-256.

  manifiesto.json            lista de cada archivo con su tamaño y su huella; cifras de control
  contabilidad/              catálogo de cuentas, pólizas, líneas, balanza de cada periodo y cierres liberados
  cartera/                   documentos por cobrar y por pagar (con UUID) y sus cobros, pagos y notas
  fiscal/comprobantes.csv    CFDI registrados, con el nombre de su original
  terceros.csv               clientes, proveedores y sus subcuentas
  permisos.csv               quién tuvo acceso a la empresa, con qué función y en qué fechas
  bitacora.csv               bitácora encadenada por huellas
  originales/                los archivos recibidos; originales/indice.csv dice qué es cada uno
  respaldo/                  respaldo técnico de la base de datos (PostgreSQL) con su propio manifiesto

Para comprobar que nada cambió: la huella SHA-256 de cada archivo debe ser la que dice manifiesto.json.
El sistema no guarda la e.firma ni contraseñas del SAT: no vienen aquí porque nunca estuvieron.
"""


class SalidaInvalida(Exception):
    pass


def _sha(p):
    return respaldo._sha(p)


def _firma(crudo):
    llave = (os.environ.get("RESPALDO_LLAVE") or settings.SECRET_KEY).encode("utf8")
    return hmac.new(llave, b"expediente-salida-v1|" + crudo, hashlib.sha256).hexdigest()


_NUMERO = re.compile(r"-?[0-9]+(\.[0-9]+)?")


def _celda(v):
    """S2 · un texto que empieza con =, +, -, @ no se abre como fórmula en la hoja de cálculo del dueño; las cifras quedan tal cual."""
    if v is None:
        return ""
    if isinstance(v, (int, Decimal)) or (isinstance(v, str) and _NUMERO.fullmatch(v)):
        return v
    return celda_csv(v)


def _csv(ruta, encabezado, filas):
    ruta.parent.mkdir(parents=True, exist_ok=True)
    n = 0
    with open(ruta, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f, lineterminator="\r\n")
        w.writerow(encabezado)
        for fila in filas:
            w.writerow([_celda(v) for v in fila])
            n += 1
    return n


def _permisos(empresa):
    """Quién tuvo acceso a la empresa. Se lee fuera del contexto de la empresa: su rol de base de datos no ve a los usuarios."""
    return [[a.usuario.username, a.rol, a.vigente_desde.isoformat(), a.vigente_hasta.isoformat() if a.vigente_hasta else None,
             a.revocada_en.isoformat(timespec="seconds") if a.revocada_en else None, a.asignada_por]
            for a in Asignacion.objects.filter(empresa_id=empresa.pk).select_related("usuario").order_by("id")]


def _exportar(empresa, destino, permisos):
    """Escribe el libro de la empresa en CSV. Se llama dentro de `contexto_empresa()`. Devuelve las cifras de control."""
    conteos = {}
    conteos["cuentas"] = _csv(destino / "contabilidad" / "catalogo.csv",
                              ["codigo", "nombre", "nivel", "tipo", "naturaleza", "afectable", "agrupador_sat", "moneda", "estado"],
                              ([c.codigo, c.nombre, c.nivel, c.tipo, c.naturaleza, "si" if c.afectable else "no", c.agrupador_sat, c.moneda, c.estado]
                               for c in Cuenta.objects.order_by("codigo")))
    folios = dict(Poliza.objects.values_list("id", "folio"))
    conteos["polizas"] = _csv(destino / "contabilidad" / "polizas.csv",
                              ["folio", "tipo", "fecha", "periodo", "concepto", "evidencia", "validado_por", "validado_rol", "validado_en",
                               "huella", "revierte_a"],
                              ([p.folio, p.tipo, p.fecha_economica.isoformat(), p.periodo, p.concepto, p.evidencia, p.validado_por, p.validado_rol,
                                p.validado_en.isoformat(timespec="seconds"), p.huella_propuesta, folios.get(p.revierte_a_id)]
                               for p in Poliza.objects.order_by("id")))
    debe = haber = CERO
    lineas = []
    for l in PolizaLinea.objects.select_related("tercero").order_by("poliza_id", "renglon"):
        debe += l.debe
        haber += l.haber
        lineas.append([folios[l.poliza_id], l.renglon, l.cuenta_id, f"{l.debe:.2f}", f"{l.haber:.2f}", l.documento, l.tercero.rfc if l.tercero_id else None,
                       l.concepto, l.moneda, l.importe_original, l.tipo_cambio])
    conteos["lineas"] = _csv(destino / "contabilidad" / "polizas_lineas.csv",
                             ["folio", "renglon", "cuenta", "debe", "haber", "documento", "tercero_rfc", "concepto", "moneda", "importe_original",
                              "tipo_cambio"], lineas)
    periodos = sorted(set(Poliza.objects.values_list("periodo", flat=True)) | set(Periodo.objects.filter(solo_apertura=False)
                                                                                   .values_list("anio_mes", flat=True)))
    for per in periodos:
        b = consultas.balanza(per, 3)
        _csv(destino / "contabilidad" / f"balanza_{per}.csv", ["cuenta", "nombre", "saldo_inicial", "cargos", "abonos", "saldo_final"],
             ([r.codigo, r.nombre, f"{r.inicial:.2f}", f"{r.debe:.2f}", f"{r.haber:.2f}", f"{r.final:.2f}"] for r in b.renglones))
    conteos["periodos"] = len(periodos)
    conteos["cierres"] = _csv(destino / "contabilidad" / "cierres.csv", ["periodo", "version", "estado", "huella_balanza", "cerrado_por", "cerrado_en"],
                              ([c.periodo, c.version, c.estado, c.hash_balanza, c.cerrado_por, c.cerrado_en.isoformat(timespec="seconds")]
                               for c in Cierre.objects.order_by("periodo", "version").defer("balanza", "lista")))
    conteos["documentos_cartera"] = _csv(
        destino / "cartera" / "documentos.csv",
        ["tipo", "tercero_rfc", "tercero", "folio", "uuid", "fecha", "vence", "moneda", "total", "saldo", "iva", "iva_pendiente", "poliza"],
        ([d.tipo, d.tercero.rfc, d.tercero.nombre, d.folio, d.uuid_cfdi, d.fecha.isoformat(), d.vence.isoformat() if d.vence else None, d.moneda,
          f"{d.total:.2f}", f"{d.insoluto:.2f}", f"{d.iva:.2f}", f"{d.iva_pendiente:.2f}", folios.get(d.poliza_id)]
         for d in DocumentoCartera.objects.select_related("tercero").order_by("id")))
    conteos["aplicaciones"] = _csv(
        destino / "cartera" / "aplicaciones.csv", ["documento", "tercero_rfc", "clase", "fecha", "importe", "iva", "movimiento", "uuid", "poliza"],
        ([a.documento.folio, a.documento.tercero.rfc, a.clase, a.fecha_efecto.isoformat(), f"{a.importe:.2f}", f"{a.iva_trasladado:.2f}", a.mov_id,
          a.uuid_cfdi, folios.get(a.poliza_id)] for a in Aplicacion.objects.select_related("documento", "documento__tercero").order_by("id")))
    conteos["comprobantes"] = _csv(
        destino / "fiscal" / "comprobantes.csv",
        ["uuid", "rol", "tipo", "referencia", "fecha", "emisor_rfc", "emisor", "receptor_rfc", "receptor", "moneda", "subtotal", "iva", "total",
         "metodo_pago", "estado_sat", "original"],
        ([d.uuid, d.rol, d.tipo, d.referencia, d.fecha_economica.isoformat(), d.emisor_rfc, d.emisor_nombre, d.receptor_rfc, d.receptor_nombre,
          d.moneda, f"{d.subtotal:.2f}", f"{d.iva_trasladado:.2f}", f"{d.total:.2f}", d.metodo_pago, d.estado_sat, d.fuente.huella]
         for d in DocumentoFiscal.objects.select_related("fuente").order_by("id")))
    roles = {}
    for tr in TerceroRol.objects.order_by("subcuenta_id"):
        roles.setdefault(tr.tercero_id, []).append(f"{tr.rol}:{tr.subcuenta_id}")
    conteos["terceros"] = _csv(destino / "terceros.csv", ["rfc", "nombre", "residencia", "estado", "roles_y_subcuentas"],
                               ([t.rfc, t.nombre, t.residencia, t.estado, " ".join(roles.get(t.id, []))] for t in Tercero.objects.order_by("id")))
    conteos["bitacora"] = _csv(destino / "bitacora.csv", ["id", "momento", "usuario", "rol", "evento", "detalle", "hash_prev", "hash"],
                               ([b.id, b.momento.isoformat(), b.usuario, b.rol, b.evento, json.dumps(b.detalle, ensure_ascii=False, sort_keys=True),
                                 b.hash_prev, b.hash] for b in Bitacora.objects.order_by("id").iterator()))
    conteos["permisos"] = _csv(destino / "permisos.csv", ["usuario", "funcion", "vigente_desde", "vigente_hasta", "revocada_en", "asignada_por"],
                               permisos)
    (destino / "originales").mkdir()
    indice = []
    for fa in FuenteArchivo.objects.order_by("id"):
        src = ruta_absoluta(empresa, fa.ruta)
        if not src.exists() or _sha(src) != fa.huella:
            raise SalidaInvalida(f"Original faltante o alterado: «{fa.nombre}» ({fa.huella[:12]}…). El expediente no se entrega incompleto.")
        shutil.copyfile(src, destino / "originales" / fa.huella)
        indice.append([fa.huella, fa.nombre, fa.origen, fa.tamano, fa.recibido_por, fa.recibido_en.isoformat(timespec="seconds")])
    conteos["originales"] = _csv(destino / "originales" / "indice.csv", ["huella", "nombre", "origen", "bytes", "recibido_por", "recibido_en"], indice)
    return conteos, dict(debe=f"{debe:.2f}", haber=f"{haber:.2f}", cuadra=debe == haber)


def expediente_de_salida(empresa, usuario, destino=None, rol="socio"):
    """Arma y verifica el expediente de salida de UNA empresa. Devuelve la ruta del ZIP."""
    destino = Path(destino or settings.RESPALDOS_DIR)
    destino.mkdir(parents=True, exist_ok=True)
    marca = timezone.now().strftime("%Y%m%dT%H%M%S%f")
    nombre_usuario = getattr(usuario, "username", None) or str(usuario or "sistema")
    with tempfile.TemporaryDirectory() as tmp:
        raiz = Path(tmp) / "expediente"
        (raiz / "respaldo").mkdir(parents=True)
        tecnico = respaldo.respaldar(empresa, raiz / "respaldo")
        v = respaldo.verificar_respaldo(tecnico)
        if not v["ok"]:
            raise SalidaInvalida("El respaldo de la empresa no se pudo restaurar y cuadrar: " + "; ".join(v["errores"]))
        permisos = _permisos(empresa)
        with contexto_empresa(empresa, usuario, rol=rol):
            conteos, diario = _exportar(empresa, raiz, permisos)
        if not diario["cuadra"]:
            raise SalidaInvalida(f"El diario exportado no cuadra: cargos {diario['debe']}, abonos {diario['haber']}.")
        if conteos["polizas"] != v["conteos"].get("poliza") or conteos["lineas"] != v["conteos"].get("poliza_linea"):
            raise SalidaInvalida("Lo exportado no coincide con el respaldo: la empresa cambió mientras se armaba el expediente. Genera otro.")
        (raiz / "LEEME.txt").write_text(LEEME.format(razon=empresa.razon_social, rfc=empresa.rfc, usuario=nombre_usuario,
                                                     fecha=timezone.localtime().strftime("%d/%m/%Y %H:%M")), encoding="utf-8")
        archivos = [dict(ruta=str(p.relative_to(raiz)).replace(os.sep, "/"), bytes=p.stat().st_size, sha256=_sha(p))
                    for p in sorted(raiz.rglob("*")) if p.is_file()]
        manifiesto = dict(tipo="expediente_de_salida", version=1, rfc=empresa.rfc, razon_social=empresa.razon_social,
                          generado_en=timezone.now().isoformat(timespec="seconds"), generado_por=nombre_usuario, conteos=conteos, diario=diario,
                          bitacora=v["bitacora"], respaldo=dict(archivo=f"respaldo/{tecnico.name}", firma=v["firma"], conteos=v["conteos"]),
                          archivos=archivos)
        crudo = json.dumps(manifiesto, ensure_ascii=False, indent=1).encode("utf8")
        (raiz / "manifiesto.json").write_bytes(crudo)
        (raiz / "firma.txt").write_text(_firma(crudo), encoding="ascii")
        salida = destino / f"expediente_salida_{empresa.rfc}_{marca}.zip"
        with zipfile.ZipFile(salida, "w", zipfile.ZIP_DEFLATED) as z:
            for p in sorted(raiz.rglob("*")):
                if p.is_file():
                    z.write(p, str(p.relative_to(raiz)).replace(os.sep, "/"))
        os.chmod(salida, 0o600)
    # «Armado y verificado»: el ZIP que se entrega se abre de nuevo y se comprueban huellas, firma, cuadre y conteos.
    comprobado = verificar_expediente(salida, restaurar=False)
    if not comprobado["ok"]:
        salida.unlink(missing_ok=True)
        raise SalidaInvalida("El expediente armado no pasó su verificación: " + "; ".join(comprobado["errores"][:3]))
    registrar_despacho("EXPEDIENTE_SALIDA", {"rfc": empresa.rfc, "archivo": salida.name, "huella": _sha(salida), "archivos": len(archivos),
                                             "conteos": conteos, "bitacora_cabeza": v["bitacora"]["cabeza"]}, usuario=nombre_usuario)
    return salida


def _filas(ruta):
    with open(ruta, encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def verificar_expediente(archivo, restaurar=True):
    """Comprueba un expediente de salida sin tocar la base de trabajo: huellas, firma, cuadre del diario y restauración
    aislada del respaldo que trae dentro. Devuelve dict(ok, errores, rfc, archivos, conteos, firma).

    Un expediente sin firma o con firma inválida no es «ok»: nadie puede decir que lo generó esta instalación.
    `restaurar=False` lo usa quien lo acaba de armar con un respaldo que ya restauró: se comprueba todo menos repetir la
    restauración."""
    errores = []
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        try:
            with zipfile.ZipFile(archivo) as z:
                for n in z.namelist():
                    if n.startswith(("/", "\\")) or ".." in Path(n).parts:
                        raise SalidaInvalida("El expediente trae una ruta fuera de su carpeta.")
                z.extractall(tmp)
            crudo = (tmp / "manifiesto.json").read_bytes()
            man = json.loads(crudo.decode("utf8"))
            listados = {a["ruta"]: a for a in man["archivos"]}
            man["rfc"], man["conteos"], man["respaldo"]["archivo"]
        except SalidaInvalida:
            raise
        except Exception as e:
            raise SalidaInvalida(f"El expediente es ilegible o está incompleto ({type(e).__name__}).")
        f = tmp / "firma.txt"
        try:
            firma = "ausente" if not f.exists() else ("valida" if hmac.compare_digest(f.read_text(encoding="ascii").strip(), _firma(crudo))
                                                      else "invalida")
        except (UnicodeDecodeError, TypeError):
            firma = "invalida"
        if firma != "valida":
            errores.append(f"La firma del expediente es {firma}: no se puede afirmar que lo generó esta instalación ni que nadie lo alteró.")
        if man["respaldo"]["archivo"] not in listados or not str(man["respaldo"]["archivo"]).startswith("respaldo/"):
            errores.append("El manifiesto señala un respaldo que no es uno de sus archivos listados en «respaldo/».")
        presentes = {str(p.relative_to(tmp)).replace(os.sep, "/") for p in tmp.rglob("*") if p.is_file()} - {"manifiesto.json", "firma.txt"}
        for ruta in sorted(set(listados) - presentes):
            errores.append(f"Falta el archivo {ruta}.")
        for ruta in sorted(presentes - set(listados)):
            errores.append(f"El archivo {ruta} no está en el manifiesto.")
        for ruta in sorted(set(listados) & presentes):
            if _sha(tmp / ruta) != listados[ruta]["sha256"]:
                errores.append(f"La huella de {ruta} no coincide con el manifiesto.")
        conteos = {}
        if not [x for x in errores if not x.startswith("La firma del expediente")]:
            lineas = _filas(tmp / "contabilidad" / "polizas_lineas.csv")
            debe = sum((Decimal(l["debe"]) for l in lineas), CERO)
            haber = sum((Decimal(l["haber"]) for l in lineas), CERO)
            conteos = dict(polizas=len(_filas(tmp / "contabilidad" / "polizas.csv")), lineas=len(lineas),
                           comprobantes=len(_filas(tmp / "fiscal" / "comprobantes.csv")), permisos=len(_filas(tmp / "permisos.csv")),
                           originales=len(_filas(tmp / "originales" / "indice.csv")),
                           documentos_cartera=len(_filas(tmp / "cartera" / "documentos.csv")))
            if debe != haber:
                errores.append(f"El diario del expediente no cuadra: cargos {debe:.2f}, abonos {haber:.2f}.")
            for k, n in conteos.items():
                if man["conteos"].get(k) != n:
                    errores.append(f"El manifiesto dice {man['conteos'].get(k)} en «{k}» y el archivo trae {n}.")
            # Restauración aislada del respaldo: cuadran diario, documentos y originales contra lo exportado.
            v = respaldo.verificar_respaldo(tmp / man["respaldo"]["archivo"]) if restaurar else dict(ok=False, errores=[])
            errores += v["errores"]
            if v["ok"]:
                for k, tabla in (("polizas", "poliza"), ("lineas", "poliza_linea"), ("comprobantes", "documento_fiscal"),
                                 ("documentos_cartera", "documento_cartera")):
                    if v["conteos"].get(tabla) != conteos[k]:
                        errores.append(f"El respaldo restaurado trae {v['conteos'].get(tabla)} en «{tabla}» y el expediente {conteos[k]}.")
                if v["originales"] != conteos["originales"]:
                    errores.append(f"El respaldo trae {v['originales']} originales y el expediente {conteos['originales']}.")
                if v["bitacora"]["cabeza"] != man["bitacora"]["cabeza"]:
                    errores.append("La bitácora restaurada no termina en la huella que dice el manifiesto.")
    return dict(ok=not errores, errores=errores, rfc=man["rfc"], archivos=len(listados), conteos=conteos, firma=firma)


def probar_restauracion(empresa, usuario, archivo=None, destino=None):
    """M18 · Restauración de prueba: respalda la empresa (o toma `archivo`), la restaura en una base aislada, cuadra cifras y
    archivos y deja constancia. No toca la base de trabajo ni a ninguna otra empresa."""
    nombre_usuario = getattr(usuario, "username", None) or str(usuario or "sistema")
    archivo = Path(archivo) if archivo else respaldo.respaldar(empresa, destino)
    v = respaldo.verificar_respaldo(archivo)
    if v["rfc"] != empresa.rfc:
        raise SalidaInvalida(f"El respaldo es de {v['rfc']}, no de {empresa.rfc}.")
    prueba = PruebaRestauracion.objects.create(empresa=empresa, archivo=archivo.name, huella=_sha(archivo), ok=v["ok"], firma=v["firma"],
                                               errores=v["errores"], conteos=v["conteos"], bitacora_cabeza=v["bitacora"]["cabeza"] or "",
                                               originales=v["originales"], por=nombre_usuario)
    registrar_despacho("RESTAURACION_PROBADA", {"rfc": empresa.rfc, "archivo": archivo.name, "ok": v["ok"], "errores": v["errores"],
                                                "polizas": v["conteos"].get("poliza"), "originales": v["originales"]}, usuario=nombre_usuario)
    return prueba


def archivos_de(empresa, directorio=None):
    """Respaldos y expedientes de la empresa que hay en la carpeta de respaldos, del más reciente al más antiguo."""
    d = Path(directorio or settings.RESPALDOS_DIR)
    if not d.exists():
        return []
    out = []
    for patron, clase in ((f"respaldo_{empresa.rfc}_*.tar.gz", "respaldo"), (f"expediente_salida_{empresa.rfc}_*.zip", "expediente")):
        for p in d.glob(patron):
            out.append(dict(nombre=p.name, clase=clase, bytes=p.stat().st_size, fecha=timezone.datetime.fromtimestamp(p.stat().st_mtime,
                                                                                                                      tz=timezone.get_current_timezone())))
    return sorted(out, key=lambda x: x["nombre"].rsplit("_", 1)[-1], reverse=True)
