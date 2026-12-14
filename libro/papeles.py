"""F15.7 · MA-17 · Expediente de papeles de trabajo del periodo en un clic.

    solicitar(periodo)   → una persona lo pide; si ya hay uno (en cola o listo) del mismo estado del libro, es ése (0 efectos).
                           Si no, versión nueva «en cola» y la tarea `expediente_papeles` lo genera.
    generar(id)          → (en la cola) el ZIP con balanza, diario, auxiliares de toda cuenta con movimiento, cédulas de
                           conciliación, cartera, reportes y originales, más su manifiesto de huellas. Queda «listo» con la
                           huella del ZIP o «error» con su motivo. Lo listo no se modifica.
    verificar(exp)       → el ZIP en disco da la huella registrada y cada archivo la de su manifiesto.

Los originales de nómina (resumen externo, V-16) no entran: los consulta el contador en «Nómina». Nada aquí escribe en el
diario: sólo lee el libro dentro del contexto de la empresa.
"""
import csv
import hashlib
import io
import secrets
import os
import json
import zipfile
from pathlib import Path

from django.conf import settings
from django.db.models import Max, Sum
from django.utils import timezone

from despacho.bitacora import registrar, transaccion_empresa, negacion
from despacho.contexto import actual, candado
from despacho.permisos import puede

from . import consultas
from .contabilidad import CERO, nombre_periodo
from .models import (CorteBancario, DocumentoFiscal, ExpedientePapeles, FuenteArchivo, LayoutVersion, MovimientoBancario, NominaExterna, Periodo,
                     Poliza, PolizaLinea)

LEEME = """Expediente de papeles de trabajo · {razon} · RFC {rfc} · {periodo_nombre} (v{version})

Lo generó CONT CAPITAL, el sistema contable del despacho, a solicitud de {quien} el {cuando}. Es una copia de lo que el libro decía en ese
momento: no sustituye al libro ni a los originales guardados con su huella.

  contabilidad/balanza_{periodo}.csv   balanza de comprobación a nivel 3 (saldo inicial, cargos, abonos, saldo final)
  contabilidad/diario_{periodo}.csv    pólizas del periodo con sus líneas, quién las validó y la huella de lo que vio
  auxiliares/<cuenta>.csv               auxiliar de cada cuenta con movimiento: saldo inicial, movimientos y saldo corrido
  conciliacion/<cuenta>.xlsx            cédula de conciliación de cada cuenta bancaria con movimiento (resumen y detalle)
  cartera/                              antigüedad de clientes y proveedores por documento al cierre del periodo
  reportes/                             ventas y cobros, compras y pagos, concentración y margen, cada uno con su contraste
  originales/                           XML, estados bancarios y demás originales del periodo (nombre = huella + nombre)
  manifiesto.json                       cada archivo con su tamaño y su huella SHA-256; cifras de control

Para comprobar que nada cambió: la huella SHA-256 de cada archivo debe ser la que dice manifiesto.json, y la del ZIP la que
muestra la pantalla «Cierre · Papeles de trabajo». Los originales de nómina no vienen aquí (los ve el contador en «Nómina»).
"""


class ErrorPapeles(ValueError):
    def __init__(self, codigo, mensaje):
        super().__init__(f"{codigo} · {mensaje}")
        self.codigo, self.mensaje = codigo, mensaje


def _sha(b):
    return hashlib.sha256(b).hexdigest()


def huella_libro(periodo):
    """El estado que retrata el expediente: el libro hasta el fin del periodo y lo último recibido de originales y bancos."""
    from .estados import _huella_libro
    _, fin = consultas.limites(periodo)
    marcas = [_huella_libro(fin), FuenteArchivo.objects.aggregate(m=Max("id"))["m"], MovimientoBancario.objects.aggregate(m=Max("id"))["m"],
              LayoutVersion.objects.aggregate(m=Max("id"))["m"]]
    return _sha(json.dumps(marcas, default=str).encode())


def directorio():
    return Path(settings.RESPALDOS_DIR) / "papeles" / actual().empresa.esquema


# ══════════════════════════════════════════════════════════════════════════════ La solicitud (una persona)
@transaccion_empresa
def solicitar(periodo):
    ctx = actual()
    if not puede(ctx.rol, "exportar"):
        raise negacion(ErrorPapeles("PAP-PERMISO", "Tu función no exporta papeles de trabajo."), {"permiso": "exportar"})
    if not Periodo.objects.filter(anio_mes=str(periodo), solo_apertura=False).exists():
        raise ErrorPapeles("PAP-PERIODO", f"El periodo {periodo} no existe en esta empresa.")
    candado(f"papeles|{periodo}")
    huella = huella_libro(periodo)
    vivo = ExpedientePapeles.objects.filter(periodo=periodo, huella_libro=huella, estado__in=("en_cola", "listo")).order_by("-version").first()
    if vivo is not None:
        return vivo, False
    version = (ExpedientePapeles.objects.filter(periodo=periodo).aggregate(m=Max("version"))["m"] or 0) + 1
    e = ExpedientePapeles.objects.create(periodo=periodo, version=version, huella_libro=huella, solicitado_por=ctx.nombre_usuario)
    registrar("PAPELES_SOLICITADOS", {"expediente": e.id, "periodo": periodo, "version": version, "huella_libro": huella})
    from despacho.cola import encolar
    encolar("expediente_papeles", ctx.rfc, ctx.nombre_usuario, clave_idem=f"{periodo}|v{version}", periodo=periodo, expediente=e.id)
    return e, True


def expedientes(periodo):
    return list(ExpedientePapeles.objects.filter(periodo=periodo).order_by("-version"))


# ══════════════════════════════════════════════════════════════════════════════ La generación (en la cola)
def _csv(encabezado, filas):
    from .salida import _celda
    b = io.StringIO()
    w = csv.writer(b, lineterminator="\r\n")
    w.writerow(encabezado)
    n = 0
    for f in filas:
        w.writerow([_celda(v) for v in f])
        n += 1
    return b.getvalue().encode("utf-8-sig"), n


def _nombre_seguro(nombre):
    limpio = "".join(ch if ch.isalnum() or ch in "._- " else "_" for ch in str(nombre))[:90].strip(" .")
    return limpio or "archivo"


def _originales(periodo):
    """Los originales del periodo: de sus pólizas, de sus CFDI y de los estados bancarios que lo cubren. Sin los de nómina."""
    ini, fin = consultas.limites(periodo)
    ids = set(Poliza.objects.filter(fecha_economica__range=(ini, fin), fuente__isnull=False).values_list("fuente_id", flat=True))
    ids |= set(DocumentoFiscal.objects.filter(fecha_economica__range=(ini, fin)).values_list("fuente_id", flat=True))
    ids |= set(CorteBancario.objects.filter(fecha_ini__lte=fin, fecha_fin__gte=ini).values_list("fuente_id", flat=True))
    ids -= set(NominaExterna.objects.values_list("fuente_id", flat=True))
    return list(FuenteArchivo.objects.filter(pk__in=ids).order_by("id"))


def _contenido(periodo):
    """[(ruta dentro del ZIP, bytes)] y las cifras de control. Todo calculado del libro en este momento."""
    from . import exportar, reportes
    from .originales import ruta_absoluta
    ctx = actual()
    empresa = ctx.empresa
    ini, fin = consultas.limites(periodo)
    archivos, faltantes = [], []
    b = consultas.balanza(periodo, 3)
    datos, _ = _csv(["cuenta", "nombre", "saldo_inicial", "cargos", "abonos", "saldo_final"],
                    ([r.codigo, r.nombre, f"{r.inicial:.2f}", f"{r.debe:.2f}", f"{r.haber:.2f}", f"{r.final:.2f}"] for r in b.renglones))
    archivos.append((f"contabilidad/balanza_{periodo}.csv", datos))
    lineas = list(PolizaLinea.objects.filter(poliza__fecha_economica__range=(ini, fin)).select_related("poliza", "cuenta", "tercero")
                  .order_by("poliza__fecha_economica", "poliza_id", "renglon"))
    datos, _ = _csv(["fecha", "folio", "tipo", "concepto", "renglon", "cuenta", "nombre_cuenta", "debe", "haber", "tercero_rfc", "documento",
                     "concepto_linea", "validado_por", "validado_en", "huella_propuesta"],
                    ([l.poliza.fecha_economica.isoformat(), l.poliza.folio, l.poliza.tipo, l.poliza.concepto, l.renglon, l.cuenta_id, l.cuenta.nombre,
                      f"{l.debe:.2f}", f"{l.haber:.2f}", l.tercero.rfc if l.tercero_id else "", l.documento or "", l.concepto or "",
                      l.poliza.validado_por, l.poliza.validado_en.isoformat(timespec="seconds"), l.poliza.huella_propuesta] for l in lineas))
    archivos.append((f"contabilidad/diario_{periodo}.csv", datos))
    cuentas = sorted({l.cuenta_id for l in lineas})
    for codigo in cuentas:
        a = consultas.auxiliar(codigo, ini, fin)
        filas = [["", "", "Saldo inicial", "", "", f"{a.inicial:.2f}"]]
        filas += [[l.poliza.fecha_economica.isoformat(), l.poliza.folio, l.concepto or l.poliza.concepto, f"{l.debe:.2f}", f"{l.haber:.2f}",
                   f"{l.saldo:.2f}"] for l in a.movimientos]
        filas.append(["", "", "Totales y saldo final", f"{a.debe:.2f}", f"{a.haber:.2f}", f"{a.inicial + a.debe - a.haber:.2f}"])
        datos, _ = _csv(["fecha", "poliza", "concepto", "debe", "haber", "saldo"], filas)
        archivos.append((f"auxiliares/{codigo}.csv", datos))
    emitido = timezone.localtime()
    for cb in reportes.cuentas_con_movimiento(periodo):
        resumen, detalle, extra = reportes.cedula_conciliacion(cb, periodo)
        archivos.append((f"conciliacion/{cb.cuenta_id}.xlsx", exportar.excel([resumen, detalle], empresa, emitido, extra)))
        if not resumen.cuadra:
            faltantes.append(f"La cédula de {cb.alias} no cuadra con el mayor de {cb.cuenta_id}: va como está, para revisarse.")
    for clave, archivo in (("CXC", "cartera/antiguedad_clientes.xlsx"), ("CXP", "cartera/antiguedad_proveedores.xlsx")):
        archivos.append((archivo, exportar.excel([reportes.antiguedad(clave, periodo, nivel="detalle")], empresa, emitido)))
    for r in (reportes.ventas_cobros(periodo), reportes.compras_pagos(periodo), reportes.concentracion(periodo, "clientes"),
              reportes.concentracion(periodo, "proveedores"), reportes.margen(periodo)):
        archivos.append((f"reportes/{r.clave.split('|')[0]}.xlsx", exportar.excel([r], empresa, emitido)))
        if not r.cuadra:
            faltantes.append(f"El reporte «{r.titulo}» no cuadra con el mayor: va como está, para revisarse.")
    originales = _originales(periodo)
    for fa in originales:
        p = ruta_absoluta(empresa, fa.ruta)
        try:
            crudo = p.read_bytes()
        except OSError:
            faltantes.append(f"El original «{fa.nombre}» ({fa.huella[:12]}…) no está en el almacén.")
            continue
        if _sha(crudo) != fa.huella:
            faltantes.append(f"El original «{fa.nombre}» no coincide con su huella: no se incluye.")
            continue
        archivos.append((f"originales/{fa.huella[:12]}_{_nombre_seguro(fa.nombre)}", crudo))
    tot = PolizaLinea.objects.filter(poliza__fecha_economica__range=(ini, fin)).aggregate(d=Sum("debe"), h=Sum("haber"))
    control = dict(polizas=len({l.poliza_id for l in lineas}), lineas=len(lineas), cargos=str(tot["d"] or CERO), abonos=str(tot["h"] or CERO),
                   cuentas_con_movimiento=len(cuentas), balanza_cuadra=b.cuadra, originales=len(originales), faltantes=faltantes)
    return archivos, control


def generar(expediente_id):
    """La tarea de la cola: arma el ZIP, lo guarda fuera de la base y deja el expediente «listo» (o «error» con su motivo)."""
    ctx = actual()
    e = ExpedientePapeles.objects.filter(pk=expediente_id).first()
    if e is None or e.estado != "en_cola":
        return e
    try:
        archivos, control = _contenido(e.periodo)
        empresa = ctx.empresa
        raiz = f"papeles_{empresa.rfc}_{e.periodo}_v{e.version}"
        generado = timezone.now()
        leeme = LEEME.format(razon=empresa.razon_social, rfc=empresa.rfc, periodo=e.periodo, periodo_nombre=nombre_periodo(e.periodo),
                             version=e.version, quien=e.solicitado_por, cuando=f"{timezone.localtime(generado):%d/%m/%Y %H:%M}").encode("utf-8")
        archivos = [("LEEME.txt", leeme)] + archivos
        manifiesto = dict(tipo="papeles_de_trabajo", version=e.version, rfc=empresa.rfc, razon_social=empresa.razon_social, periodo=e.periodo,
                          solicitado_por=e.solicitado_por, generado_en=generado.isoformat(timespec="seconds"), huella_libro=e.huella_libro,
                          archivos=[dict(archivo=n, bytes=len(b), sha256=_sha(b)) for n, b in archivos], control=control)
        crudo_m = json.dumps(manifiesto, ensure_ascii=False, indent=1).encode("utf-8")
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            for nombre, b in archivos + [("manifiesto.json", crudo_m)]:
                z.writestr(zipfile.ZipInfo(f"{raiz}/{nombre}", date_time=timezone.localtime(generado).timetuple()[:6]), b,
                           compress_type=zipfile.ZIP_DEFLATED)
        zbytes = buf.getvalue()
        d = directorio()
        d.mkdir(parents=True, exist_ok=True)
        destino = d / f"{raiz}.zip"
        # Escritura atómica (auditoría F13–F16): un temporal en la misma carpeta y un rename; un corte a medias no deja un ZIP
        # truncado con el nombre del bueno, y otro trabajador que lo genere a la vez no escribe sobre el mismo archivo.
        tmp = d / f".{raiz}.{os.getpid()}.{secrets.token_hex(4)}.tmp"
        try:
            with open(tmp, "wb") as fh:
                fh.write(zbytes)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, destino)
        finally:
            if tmp.exists():
                tmp.unlink()
        return _terminar(e.id, estado="listo", generado_en=generado, nombre=f"{raiz}.zip", ruta=str(destino.relative_to(settings.RESPALDOS_DIR)),
                         huella=_sha(zbytes), tamano=len(zbytes), manifiesto=dict(archivos=len(manifiesto["archivos"]), control=control,
                                                                                    huella_manifiesto=_sha(crudo_m)))
    except Exception as x:                                  # el motivo queda a la vista; la persona pide otro
        return _terminar(e.id, estado="error", error=f"{type(x).__name__}: {str(x)[:280]}")


@transaccion_empresa
def _terminar(expediente_id, **campos):
    ExpedientePapeles.objects.filter(pk=expediente_id, estado="en_cola").update(**campos)
    e = ExpedientePapeles.objects.get(pk=expediente_id)
    registrar("PAPELES_LISTOS" if e.estado == "listo" else "PAPELES_ERROR",
              {"expediente": e.id, "periodo": e.periodo, "version": e.version, "huella": e.huella, "error": e.error[:200]})
    return e


# ══════════════════════════════════════════════════════════════════════════════ Descarga verificada
def archivo(e):
    """Los bytes del ZIP si siguen siendo los que se generaron; ErrorPapeles si no."""
    if e.estado != "listo":
        raise ErrorPapeles("PAP-ESTADO", "El expediente todavía no está listo.")
    p = Path(settings.RESPALDOS_DIR) / e.ruta
    try:
        crudo = p.read_bytes()
    except OSError:
        raise ErrorPapeles("PAP-ARCHIVO", "El archivo del expediente ya no está en el almacén: pide uno nuevo.")
    if _sha(crudo) != e.huella:
        raise ErrorPapeles("PAP-HUELLA", "El archivo del expediente no coincide con su huella: no se entrega. Pide uno nuevo.")
    return crudo


@transaccion_empresa
def anotar_descarga(e):
    registrar("PAPELES_DESCARGADOS", {"expediente": e.id, "periodo": e.periodo, "version": e.version, "huella": e.huella})


def verificar(e):
    """(ok, errores): la huella del ZIP y la de cada archivo contra su manifiesto."""
    try:
        crudo = archivo(e)
    except ErrorPapeles as x:
        return False, [x.mensaje]
    errores = []
    with zipfile.ZipFile(io.BytesIO(crudo)) as z:
        nombres = z.namelist()
        m = json.loads(z.read(next(n for n in nombres if n.endswith("/manifiesto.json"))))
        raiz = nombres[0].split("/")[0]
        listados = {a["archivo"]: a["sha256"] for a in m["archivos"]}
        presentes = {n.split("/", 1)[1] for n in nombres} - {"manifiesto.json"}
        if presentes != set(listados):
            errores.append("Los archivos del ZIP no son los del manifiesto.")
        for nombre, h in listados.items():
            if nombre in presentes and _sha(z.read(f"{raiz}/{nombre}")) != h:
                errores.append(f"{nombre} no coincide con su huella.")
    return not errores, errores
