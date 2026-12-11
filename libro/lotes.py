"""F02.1 / F02.5 · Carga de un ZIP de XML (A42): cada comprobante en su propia transacción; el reintento no duplica.

    ZIP → ¿se puede abrir? → por cada archivo: ¿es XML? → registrar_cfdi() → renglón del lote → siguiente

  · Cada XML se registra junto con su renglón de detalle y el contador del lote en UNA transacción. Si el proceso se
    corta, lo hecho queda hecho y el lote dice hasta dónde llegó.
  · Volver a cargar el mismo ZIP abre el intento siguiente: lo ya registrado se reconoce («duplicado, 0 efectos») y
    sólo entra lo que faltaba (laboratorio F9: 40 cortado en 23 → 17 nuevos y 23 reconocidos).
  · Un XML de otra empresa se aísla con ING-RFC. Si el ZIP traía alguno, el ZIP no se guarda en el almacén de esta
    empresa: quedan su huella y cada XML propio como original (DEC-19: el expediente de un RFC no lleva datos de otro).
"""
import hashlib
import io
import zipfile
from dataclasses import dataclass, field

from django.db import transaction
from django.db.models import F, Max
from django.utils import timezone

from despacho.bitacora import registrar
from despacho.contexto import actual, candado
from despacho.permisos import puede

from . import cobertura, ingesta
from .cfdi import MAX_XML
from .models import IngestaLote, IngestaLoteItem
from .originales import MAX_BYTES, guardar_original

MAX_ENTRADAS = 5000
MAX_DESCOMPRIMIDO = 500 * 1024 * 1024


@dataclass
class ResultadoLote:
    estado: str                        # completo | interrumpido | rechazado
    nombre: str
    lote: IngestaLote | None = None
    codigo: str = ""
    mensaje: str = ""
    resultados: list = field(default_factory=list)

    @property
    def texto(self):
        if self.estado == "rechazado":
            return f"{self.codigo} · {self.mensaje}"
        l = self.lote
        cab = f"lote de {l.total} archivo{'s' if l.total != 1 else ''}" + (f" (intento {l.intento})" if l.intento > 1 else "")
        cuerpo = (f"{l.nuevos} nuevo{'s' if l.nuevos != 1 else ''} · {l.duplicados} reconocido{'s' if l.duplicados != 1 else ''} sin efecto"
                  f" · {l.rechazados} aislado{'s' if l.rechazados != 1 else ''}")
        if self.estado == "interrumpido":
            return (f"{cab} interrumpido en {l.procesados} de {l.total}: {cuerpo}. Vuelve a cargar el mismo ZIP: lo ya registrado se "
                    f"reconoce y no se duplica." + (f" ({l.nota})" if l.nota else ""))
        if l.total and l.duplicados == l.total:
            return f"{cab}: {l.total} reconocido{'s' if l.total != 1 else ''}, 0 efectos."
        return f"{cab}: {cuerpo}."


def _entradas(z):
    """Archivos del ZIP en su orden, sin carpetas ni los adornos que agrega macOS."""
    return [i for i in z.infolist() if not i.is_dir() and not i.filename.startswith("__MACOSX/")
            and not i.filename.rsplit("/", 1)[-1].startswith("._")]


def _huella_entrada(z, info):
    """SHA-256 de un archivo del ZIP leído por partes (no se carga entero en memoria)."""
    h = hashlib.sha256()
    with z.open(info) as fh:
        for parte in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(parte)
    return h.hexdigest()


def _rechazar(nombre, contenido, codigo, mensaje):
    r = ingesta._aislar(nombre, contenido, codigo, mensaje)
    return ResultadoLote("rechazado", nombre, codigo=r.codigo, mensaje=r.mensaje)


def procesar_zip(nombre, contenido: bytes):
    """Procesa un ZIP de XML en la empresa del contexto. Devuelve `ResultadoLote`; no lanza por el contenido."""
    ctx = actual()
    if not puede(ctx.rol, "subir_original"):
        raise PermissionError("Tu función no permite cargar comprobantes.")
    nombre = (nombre or "lote.zip").replace("\\", "/").rsplit("/", 1)[-1][:200]
    if len(contenido) > MAX_BYTES:
        return _rechazar(nombre, contenido, "ING-ZIP", "El ZIP excede 50 MB; divídelo por días.")
    try:
        z = zipfile.ZipFile(io.BytesIO(contenido))
        entradas = _entradas(z)
    except zipfile.BadZipFile:
        return _rechazar(nombre, contenido, "ING-ZIP", "El archivo no es un ZIP legible o está dañado.")
    if not entradas:
        return _rechazar(nombre, contenido, "ING-ZIP", "El ZIP no trae ningún archivo.")
    if len(entradas) > MAX_ENTRADAS:
        return _rechazar(nombre, contenido, "ING-ZIP", f"El ZIP trae {len(entradas):,} archivos; el máximo por lote es {MAX_ENTRADAS:,}.")
    if any(i.flag_bits & 0x1 for i in entradas):
        return _rechazar(nombre, contenido, "ING-ZIP", "El ZIP está protegido con contraseña; cárgalo sin cifrar.")
    if sum(i.file_size for i in entradas) > MAX_DESCOMPRIMIDO:
        return _rechazar(nombre, contenido, "ING-ZIP", "El contenido descomprimido del ZIP excede 500 MB; divídelo por días.")

    huella = hashlib.sha256(contenido).hexdigest()
    with transaction.atomic():
        candado(f"lote|{huella}")
        cortados = IngestaLote.objects.filter(huella=huella, estado="en_proceso")
        for anterior in cortados:
            registrar("LOTE_INTERRUMPIDO", {"lote": anterior.id, "huella": huella, "intento": anterior.intento,
                                            "procesados": anterior.procesados, "total": anterior.total})
        cortados.update(estado="interrumpido", terminado_en=timezone.now(), nota="Quedó a medias; se reintentó con una carga nueva.")
        intento = (IngestaLote.objects.filter(huella=huella).aggregate(m=Max("intento"))["m"] or 0) + 1
        lote = IngestaLote.objects.create(nombre=nombre, huella=huella, tamano=len(contenido), intento=intento, total=len(entradas),
                                          iniciado_por=ctx.nombre_usuario)
        registrar("LOTE_INICIADO", {"lote": lote.id, "nombre": nombre, "huella": huella, "intento": intento, "total": len(entradas)})

    resultados, dias, ajenos = [], set(), False
    try:
        for orden, info in enumerate(entradas, 1):
            archivo = info.filename.rsplit("/", 1)[-1][:200]
            with transaction.atomic():
                if not archivo.lower().endswith(".xml"):
                    motivo = ("es un ZIP dentro del ZIP: cárgalo por separado" if archivo.lower().endswith(".zip") else
                              "son metadatos: cárgalos en el campo «Metadatos del SAT»" if archivo.lower().endswith(".txt") else
                              "no es un XML de CFDI")
                    huella_xml = _huella_entrada(z, info)
                    r = ingesta._aislar(archivo, b"", "ING-TIPO", f"{archivo} {motivo}.", lote=lote, huella=huella_xml)
                elif info.file_size > MAX_XML:
                    huella_xml = _huella_entrada(z, info)
                    r = ingesta._aislar(archivo, b"", "ING-XML", "El archivo excede 5 MB; no es un comprobante.", lote=lote, huella=huella_xml)
                else:
                    with z.open(info) as fh:
                        datos = fh.read(MAX_XML + 1)
                    huella_xml = hashlib.sha256(datos).hexdigest()
                    r = ingesta.registrar_cfdi(archivo, datos, lote=lote, cubrir=False)
                IngestaLoteItem.objects.create(lote=lote, orden=orden, nombre=archivo, huella=huella_xml, resultado=r.estado,
                                               codigo=r.codigo, mensaje=r.mensaje if r.estado != "nuevo" else "",
                                               documento=r.documento)
                campo = {"nuevo": "nuevos", "duplicado": "duplicados", "rechazado": "rechazados"}[r.estado]
                IngestaLote.objects.filter(pk=lote.pk).update(procesados=F("procesados") + 1, **{campo: F(campo) + 1})
            resultados.append(r)
            ajenos = ajenos or r.codigo == "ING-RFC"
            if r.documento is not None:
                dias.add(r.documento.fecha_economica)
    except Exception as e:                       # una falla inesperada corta el lote; lo ya hecho queda hecho
        lote.refresh_from_db()
        if lote.estado == "en_proceso":
            IngestaLote.objects.filter(pk=lote.pk, estado="en_proceso").update(estado="interrumpido", terminado_en=timezone.now(),
                                                                               nota=f"{type(e).__name__}: {e}"[:300])
            registrar("LOTE_INTERRUMPIDO", {"lote": lote.id, "huella": huella, "intento": lote.intento, "procesados": lote.procesados,
                                            "total": lote.total, "error": f"{type(e).__name__}: {e}"[:300]})
        cobertura.actualizar_dias(dias)
        lote.refresh_from_db()
        return ResultadoLote("interrumpido", nombre, lote=lote, resultados=resultados)

    with transaction.atomic():
        fuente = None
        if not ajenos:
            fuente, _ = guardar_original(nombre, contenido, origen="cfdi_zip")
        IngestaLote.objects.filter(pk=lote.pk).update(
            estado="completo", terminado_en=timezone.now(), fuente=fuente,
            nota="" if fuente else "El ZIP traía XML de otra empresa: no se guarda en este almacén; cada XML propio es su original.")
        lote.refresh_from_db()
        registrar("LOTE_PROCESADO", {"lote": lote.id, "nombre": nombre, "huella": huella, "intento": lote.intento, "total": lote.total,
                                     "nuevos": lote.nuevos, "duplicados": lote.duplicados, "rechazados": lote.rechazados,
                                     "original": fuente.id if fuente else None})
        cobertura.actualizar_dias(dias)
    return ResultadoLote("completo", nombre, lote=lote, resultados=resultados)


def recientes(n=8):
    return list(IngestaLote.objects.select_related("fuente")[:n])
