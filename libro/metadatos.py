"""F02.1 · Metadatos del SAT (DEC-39): lo que el SAT dice que existe, descargado fuera de la aplicación (DEC-03).

Archivo de texto separado por «~» con encabezado:
    Uuid~RfcEmisor~NombreEmisor~RfcReceptor~NombreReceptor~RfcPac~FechaEmision~FechaCertificacionSat~Monto~
    EfectoComprobante~Estatus~FechaCancelacion          (Estatus: 1 vigente, 0 cancelado)
Las columnas se ubican por su nombre, no por su posición.

Una carga = un archivo, un sentido (emitidos o recibidos) y el rango de fechas de emisión que la persona declara
que cubre la descarga. Ese rango permite distinguir «Sin movimientos» (metadatos en cero) de «Sin datos».
El archivo completo se acepta o se rechaza: unos metadatos leídos a medias no prueban cobertura.
"""
import hashlib
import io
import re
import uuid as uuidlib
import zipfile
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal

from django.db import connection, transaction
from django.utils import timezone

from despacho.bitacora import registrar, transaccion_empresa
from despacho.contexto import actual, candado
from despacho.permisos import puede
from despacho.reloj import hoy as hoy_operativo

from . import cancelaciones, cobertura
from .models import CfdiMetadato, DocumentoFiscal, IngestaRechazo, MetadatoCarga
from .originales import MAX_BYTES, guardar_original

SENTIDOS = {"emitido": "emitidos", "recibido": "recibidos"}
COLUMNAS = {"uuid": "uuid", "rfcemisor": "emisor_rfc", "nombreemisor": "emisor_nombre", "rfcreceptor": "receptor_rfc",
            "nombrereceptor": "receptor_nombre", "rfcpac": "rfc_pac", "fechaemision": "fecha_emision",
            "fechacertificacionsat": "fecha_certificacion", "monto": "monto", "efectocomprobante": "efecto", "estatus": "estatus",
            "fechacancelacion": "fecha_cancelacion"}
OBLIGATORIAS = ("uuid", "emisor_rfc", "receptor_rfc", "fecha_emision", "monto", "estatus")
ESTATUS = {"1": "vigente", "vigente": "vigente", "0": "cancelado", "cancelado": "cancelado"}
EFECTOS = {"i": "I", "ingreso": "I", "e": "E", "egreso": "E", "p": "P", "pago": "P", "n": "N", "nomina": "N", "nómina": "N",
           "t": "T", "traslado": "T", "": ""}
MONTO_RE = re.compile(r"^[0-9]{1,16}(\.[0-9]{1,6})?$")
MAX_FILAS = 200_000
MAX_DIAS_RANGO = 366          # una carga declara, a lo más, un año de fechas de emisión
MAX_TEXTOS_ZIP = 200


class ErrorMeta(Exception):
    def __init__(self, codigo, mensaje):
        super().__init__(mensaje)
        self.codigo, self.mensaje = codigo, mensaje


@dataclass
class Fila:
    renglon: int
    uuid: uuidlib.UUID
    emisor_rfc: str
    receptor_rfc: str
    fecha_emision: datetime
    monto: Decimal
    estatus: str
    emisor_nombre: str = ""
    receptor_nombre: str = ""
    rfc_pac: str = ""
    fecha_certificacion: datetime | None = None
    efecto: str = ""
    fecha_cancelacion: datetime | None = None

    @property
    def dia(self):
        return self.fecha_emision.date()


@dataclass
class Resultado:
    estado: str                       # nuevo | duplicado | rechazado
    nombre: str
    codigo: str = ""
    mensaje: str = ""
    carga: MetadatoCarga | None = None
    cancelaciones: list = field(default_factory=list)     # [{referencia, propuesta_detenida, hallazgo}]

    @property
    def texto(self):
        if self.estado == "rechazado":
            return f"{self.codigo} · {self.mensaje}"
        c = self.carga
        base = (f"{c.filas} comprobante{'s' if c.filas != 1 else ''} {SENTIDOS[c.sentido]} según metadatos "
                f"del {c.desde:%d/%m/%Y} al {c.hasta:%d/%m/%Y}")
        if self.estado == "duplicado":
            return f"{base}: duplicado, 0 efectos."
        partes = [base, f"{c.nuevos} nuevo{'s' if c.nuevos != 1 else ''}"]
        if c.cancelaciones:
            partes.append(f"{c.cancelaciones} cancelación{'es' if c.cancelaciones != 1 else ''}")
        if c.discrepancias:
            partes.append(f"{c.discrepancias} renglón{'es' if c.discrepancias != 1 else ''} que contradice{'n' if c.discrepancias != 1 else ''} lo ya registrado")
        texto = " · ".join(partes) + "."
        for x in self.cancelaciones:
            if x.get("hallazgo"):
                texto += f" {x['referencia']} cancelado con póliza: se abrió un hallazgo."
            elif x.get("propuesta_detenida"):
                texto += f" {x['referencia']} cancelado: su propuesta se detuvo."
            else:
                texto += f" {x['referencia']} cancelado."
        return texto


def _fecha_hora(valor, nombre, renglon, obligatoria=True):
    valor = (valor or "").strip()
    if not valor:
        if obligatoria:
            raise ErrorMeta("ING-META", f"Renglón {renglon}: falta {nombre}.")
        return None
    try:
        return datetime.fromisoformat(valor.replace(" ", "T")[:19])
    except ValueError:
        raise ErrorMeta("ING-META", f"Renglón {renglon}: {nombre} ilegible («{valor[:30]}»).")


def leer_metadatos(contenido: bytes):
    """Devuelve la lista de `Fila`. Lanza ErrorMeta si el archivo no es un archivo de metadatos legible y completo."""
    if not contenido.strip():
        raise ErrorMeta("ING-META", "El archivo de metadatos está vacío: ni siquiera trae encabezado.")
    try:
        texto = contenido.decode("utf-8-sig")
    except UnicodeDecodeError:
        texto = contenido.decode("cp1252", errors="replace")
    # Sólo el salto de línea separa renglones: un separador exótico dentro de un nombre no parte el renglón.
    lineas = [l for l in re.split(r"\r?\n", texto) if l.strip()]
    if not lineas:
        raise ErrorMeta("ING-META", "El archivo de metadatos está vacío: ni siquiera trae encabezado.")
    encabezado = [COLUMNAS.get(re.sub(r"[^a-z]", "", c.lower())) for c in lineas[0].split("~")]
    faltan = [c for c in OBLIGATORIAS if c not in encabezado]
    if faltan:
        raise ErrorMeta("ING-META", "No es un archivo de metadatos del SAT: el encabezado no trae " + ", ".join(faltan) + ".")
    if len(lineas) - 1 > MAX_FILAS:
        raise ErrorMeta("ING-META", f"El archivo trae más de {MAX_FILAS:,} renglones; divídelo por rango de fechas.")
    filas, vistos = [], {}
    for n, linea in enumerate(lineas[1:], 2):
        campos = linea.split("~")
        if len(campos) != len(encabezado):
            raise ErrorMeta("ING-META", f"Renglón {n}: trae {len(campos)} columnas y el encabezado {len(encabezado)}.")
        d = {k: v.strip() for k, v in zip(encabezado, campos) if k}
        try:
            uid = uuidlib.UUID(d["uuid"])
        except ValueError:
            raise ErrorMeta("ING-META", f"Renglón {n}: UUID ilegible («{d['uuid'][:40]}»).")
        if not MONTO_RE.match(d["monto"]):
            raise ErrorMeta("ING-META", f"Renglón {n}: monto ilegible («{d['monto'][:30]}»).")
        monto = Decimal(d["monto"])
        if monto != monto.quantize(Decimal("0.01")):
            raise ErrorMeta("ING-META", f"Renglón {n}: el monto {d['monto']} trae más de dos decimales.")
        estatus = ESTATUS.get(d["estatus"].lower())
        if estatus is None:
            raise ErrorMeta("ING-META", f"Renglón {n}: estatus desconocido («{d['estatus'][:20]}»); se espera 1 (vigente) o 0 (cancelado).")
        efecto = EFECTOS.get(d.get("efecto", "").lower())
        if efecto is None:
            raise ErrorMeta("ING-META", f"Renglón {n}: efecto del comprobante desconocido («{d.get('efecto', '')[:20]}»).")
        emisor, receptor = d["emisor_rfc"].upper(), d["receptor_rfc"].upper()
        if not emisor or not receptor:
            raise ErrorMeta("ING-META", f"Renglón {n}: falta el RFC del emisor o del receptor.")
        f = Fila(renglon=n, uuid=uid, emisor_rfc=emisor, receptor_rfc=receptor, monto=monto.quantize(Decimal("0.01")), estatus=estatus,
                 fecha_emision=_fecha_hora(d["fecha_emision"], "la fecha de emisión", n), emisor_nombre=d.get("emisor_nombre", ""),
                 receptor_nombre=d.get("receptor_nombre", ""), rfc_pac=d.get("rfc_pac", ""), efecto=efecto,
                 fecha_certificacion=_fecha_hora(d.get("fecha_certificacion"), "la fecha de certificación", n, False),
                 fecha_cancelacion=_fecha_hora(d.get("fecha_cancelacion"), "la fecha de cancelación", n, False))
        if uid in vistos:
            raise ErrorMeta("ING-META", f"Renglón {n}: el UUID …{str(uid)[-4:].upper()} ya aparece en el renglón {vistos[uid]}.")
        vistos[uid] = n
        filas.append(f)
    return filas


def _rechazar(nombre, contenido, codigo, mensaje):
    huella = hashlib.sha256(contenido).hexdigest()
    IngestaRechazo.objects.create(nombre=nombre[:200], huella=huella, codigo=codigo, mensaje=mensaje, registrado_por=actual().nombre_usuario)
    registrar("METADATOS_AISLADOS", {"nombre": nombre[:200], "huella": huella, "codigo": codigo, "mensaje": mensaje})
    return Resultado("rechazado", nombre, codigo, mensaje)


_INSERTA = """
    INSERT INTO cfdi_metadato (uuid, sentido, emisor_rfc, emisor_nombre, receptor_rfc, receptor_nombre, rfc_pac, fecha_emision, dia,
        fecha_certificacion, monto, efecto, estatus, fecha_cancelacion, carga_id, cancelacion_carga_id)
    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"""


def _nombre(nombre):
    return (nombre or "metadatos.txt").replace("\\", "/").rsplit("/", 1)[-1][:200]


def _validar(contenido: bytes, sentido, desde, hasta):
    """Lee y comprueba un archivo contra lo declarado. Devuelve las filas o lanza ErrorMeta. No escribe nada."""
    ctx = actual()
    if sentido not in SENTIDOS:
        raise ErrorMeta("ING-SENTIDO", "Indica si los metadatos son de comprobantes emitidos o recibidos.")
    if desde is None or hasta is None or hasta < desde:
        raise ErrorMeta("ING-RANGO", "Indica el rango de fechas de emisión que cubre la descarga (desde ≤ hasta).")
    hoy = hoy_operativo()
    if hasta >= hoy:
        # Un día sólo se puede declarar cubierto cuando ya terminó: los metadatos de hoy todavía pueden crecer.
        raise ErrorMeta("ING-RANGO", f"El rango declarado llega al {hasta:%d/%m/%Y}: sólo se declaran días terminados "
                                     f"(hasta el {hoy - timedelta(days=1):%d/%m/%Y}).")
    if (hasta - desde).days + 1 > MAX_DIAS_RANGO:
        raise ErrorMeta("ING-RANGO", f"El rango declarado abarca {(hasta - desde).days + 1} días; el máximo por carga es {MAX_DIAS_RANGO}.")
    if len(contenido) > MAX_BYTES:
        raise ErrorMeta("ING-META", "El archivo excede 50 MB; divídelo por rango de fechas.")
    filas = leer_metadatos(contenido)
    for f in filas:
        # En un CFDI de traslado el emisor y el receptor son la misma empresa: aparece en emitidos y en recibidos.
        roles = {r for r, rfc in (("emitido", f.emisor_rfc), ("recibido", f.receptor_rfc)) if rfc == ctx.rfc}
        corto = f"…{str(f.uuid)[-4:].upper()}"
        if not roles:
            # No se copian aquí el RFC ni el nombre de terceros ajenos: el expediente de una empresa no guarda datos de otra.
            raise ErrorMeta("ING-RFC", f"Renglón {f.renglon}: el comprobante {corto} no es de {ctx.rfc} ni para {ctx.rfc}. "
                                       f"Estos metadatos no pertenecen a esta empresa.")
        if sentido not in roles:
            raise ErrorMeta("ING-SENTIDO", f"Renglón {f.renglon}: el comprobante {corto} es {next(iter(roles))} y declaraste "
                                           f"metadatos de {SENTIDOS[sentido]}.")
        if not (desde <= f.dia <= hasta):
            raise ErrorMeta("ING-RANGO", f"Renglón {f.renglon}: el comprobante {corto} es del {f.dia:%d/%m/%Y}, fuera "
                                         f"del rango declarado ({desde:%d/%m/%Y} a {hasta:%d/%m/%Y}).")
    return filas


def _registrar_carga(nombre, contenido, filas, sentido, desde, hasta, contenedor=None):
    """Registra un archivo ya validado. Debe llamarse dentro de una transacción con el candado «metadatos»."""
    ctx = actual()
    fuente, _ = guardar_original(nombre, contenido, origen="metadatos")
    previa = MetadatoCarga.objects.filter(fuente=fuente, sentido=sentido, desde=desde, hasta=hasta, anulada_en__isnull=True).first()
    if previa is not None:
        registrar("METADATOS_DUPLICADOS", {"carga": previa.id, "nombre": nombre, "huella": fuente.huella})
        return Resultado("duplicado", nombre, carga=previa)
    existentes = {}
    uuids = [f.uuid for f in filas]
    for i in range(0, len(uuids), 2000):
        for m in CfdiMetadato.objects.filter(sentido=sentido, uuid__in=uuids[i:i + 2000]):
            existentes[m.uuid] = m
    nuevas, por_cancelar, discrepancias = [], [], []
    for f in filas:
        m = existentes.get(f.uuid)
        if m is None:
            nuevas.append(f)
        elif m.estatus == "vigente" and f.estatus == "cancelado":
            por_cancelar.append(f)
        elif (m.estatus == "cancelado" and f.estatus == "vigente") or m.monto != f.monto or m.fecha_emision != f.fecha_emision:
            discrepancias.append({"renglon": f.renglon, "uuid": str(f.uuid), "registrado": f"{m.estatus} · {m.monto}",
                                  "archivo": f"{f.estatus} · {f.monto}"})
    carga = MetadatoCarga.objects.create(fuente=fuente, sentido=sentido, desde=desde, hasta=hasta, filas=len(filas), nuevos=len(nuevas),
                                         cancelaciones=len(por_cancelar) + sum(f.estatus == "cancelado" for f in nuevas),
                                         discrepancias=len(discrepancias), registrado_por=ctx.nombre_usuario)
    with connection.cursor() as c:
        if nuevas:
            c.executemany(_INSERTA, [
                [f.uuid, sentido, f.emisor_rfc, f.emisor_nombre, f.receptor_rfc, f.receptor_nombre, f.rfc_pac, f.fecha_emision, f.dia,
                 f.fecha_certificacion, f.monto, f.efecto, f.estatus, f.fecha_cancelacion, carga.id,
                 carga.id if f.estatus == "cancelado" else None] for f in nuevas])
        for f in por_cancelar:
            c.execute("UPDATE cfdi_metadato SET estatus = 'cancelado', fecha_cancelacion = %s, cancelacion_carga_id = %s "
                      "WHERE uuid = %s AND sentido = %s AND estatus = 'vigente'", [f.fecha_cancelacion, carga.id, f.uuid, sentido])
    # Cancelación posterior: comprobantes ya registrados que el SAT ahora reporta cancelados (en cualquiera de sus sentidos).
    canceladas = {f.uuid: f for f in filas if f.estatus == "cancelado"}
    efectos = []
    for doc in DocumentoFiscal.objects.filter(estado_sat="vigente", uuid__in=list(canceladas)).select_related("tercero"):
        if doc.rol != sentido and doc.emisor_rfc != doc.receptor_rfc:
            continue
        r = cancelaciones.aplicar_cancelacion(doc, canceladas[doc.uuid].fecha_cancelacion, carga)
        if r is not None:
            efectos.append({"referencia": doc.referencia, "uuid": str(doc.uuid), "propuesta_detenida": r["propuesta_detenida"],
                            "hallazgo": r["hallazgo"].id if r["hallazgo"] else None})
    registrar("METADATOS_CARGADOS", {"carga": carga.id, "original": fuente.id, "huella": fuente.huella, "sentido": sentido,
                                     "desde": desde.isoformat(), "hasta": hasta.isoformat(), "filas": len(filas), "nuevos": len(nuevas),
                                     "cancelaciones": carga.cancelaciones, "cancelados_ya_registrados": efectos,
                                     "discrepancias": discrepancias[:50], "contenedor": contenedor})
    return Resultado("nuevo", nombre, carga=carga, cancelaciones=efectos)


def cargar_metadatos(nombre, contenido: bytes, *, sentido, desde: date, hasta: date):
    """Registra un archivo de metadatos para la empresa del contexto. Devuelve `Resultado`; no lanza por el contenido."""
    ctx = actual()
    if not puede(ctx.rol, "subir_original"):
        raise PermissionError("Tu función no permite cargar metadatos.")
    nombre = _nombre(nombre)
    try:
        filas = _validar(contenido, sentido, desde, hasta)
    except ErrorMeta as e:
        return _rechazar(nombre, contenido, e.codigo, e.mensaje)
    with transaction.atomic():
        candado("metadatos")
        r = _registrar_carga(nombre, contenido, filas, sentido, desde, hasta)
        if r.estado == "nuevo":
            cobertura.actualizar(desde, hasta)
    return r


def cargar_archivo(nombre, contenido: bytes, *, sentido, desde, hasta):
    """Metadatos tal como los entrega el SAT: un .txt, o un ZIP con uno o varios .txt. Devuelve una lista de `Resultado`.

    Un ZIP con varios .txt se acepta completo o no se acepta: si uno solo no pasa, no se registra ninguno. Unos metadatos
    cargados a medias harían ver «Completo» o «Sin movimientos» un rango que en realidad no se revisó entero.
    """
    ctx = actual()
    if not puede(ctx.rol, "subir_original"):
        raise PermissionError("Tu función no permite cargar metadatos.")
    if not zipfile.is_zipfile(io.BytesIO(contenido)):
        return [cargar_metadatos(nombre, contenido, sentido=sentido, desde=desde, hasta=hasta)]
    nombre = _nombre(nombre)
    try:
        with zipfile.ZipFile(io.BytesIO(contenido)) as z:
            textos = [i for i in z.infolist() if not i.is_dir() and i.filename.lower().endswith(".txt")
                      and not i.filename.startswith("__MACOSX/") and not i.filename.rsplit("/", 1)[-1].startswith("._")]
            if not textos:
                return [_rechazar(nombre, contenido, "ING-META", "El ZIP no trae ningún archivo .txt de metadatos.")]
            if len(textos) > MAX_TEXTOS_ZIP:
                return [_rechazar(nombre, contenido, "ING-ZIP", f"El ZIP trae {len(textos)} archivos de metadatos; el máximo es {MAX_TEXTOS_ZIP}.")]
            if any(i.flag_bits & 0x1 for i in textos) or sum(i.file_size for i in textos) > MAX_BYTES:
                return [_rechazar(nombre, contenido, "ING-ZIP", "El ZIP de metadatos está cifrado o excede 50 MB descomprimido.")]
            leidos = []
            for i in textos:
                with z.open(i) as fh:
                    datos = fh.read(MAX_BYTES + 1)
                leidos.append((_nombre(i.filename), datos))
    except Exception:                                # un ZIP dañado o malicioso falla de muchas maneras: ninguna debe dar error 500
        return [_rechazar(nombre, contenido, "ING-ZIP", "El ZIP de metadatos está dañado y no se puede abrir.")]
    validados = []
    for interno, datos in leidos:
        try:
            validados.append((interno, datos, _validar(datos, sentido, desde, hasta)))
        except ErrorMeta as e:
            return [_rechazar(nombre, contenido, e.codigo, f"{interno}: {e.mensaje} No se registró ningún archivo del ZIP."[:900])]
    with transaction.atomic():
        candado("metadatos")
        zip_original, _ = guardar_original(nombre, contenido, origen="metadatos_zip")
        resultados = [_registrar_carga(interno, datos, filas, sentido, desde, hasta, contenedor=zip_original.id)
                      for interno, datos, filas in validados]
        if any(r.estado == "nuevo" for r in resultados):
            cobertura.actualizar(desde, hasta)
    return resultados


# ── F13.2 · MA-10 paso 1: emitidos y recibidos juntos en una sola carga ───────────────────────────────
def _textos(nombre, contenido):
    """[(nombre interno, bytes)] de un .txt o de un ZIP de .txt. Lanza ErrorMeta si el ZIP no sirve."""
    if not zipfile.is_zipfile(io.BytesIO(contenido)):
        return [(_nombre(nombre), contenido)], False
    try:
        with zipfile.ZipFile(io.BytesIO(contenido)) as z:
            textos = [i for i in z.infolist() if not i.is_dir() and i.filename.lower().endswith(".txt")
                      and not i.filename.startswith("__MACOSX/") and not i.filename.rsplit("/", 1)[-1].startswith("._")]
            if not textos:
                raise ErrorMeta("ING-META", "El ZIP no trae ningún archivo .txt de metadatos.")
            if len(textos) > MAX_TEXTOS_ZIP or any(i.flag_bits & 0x1 for i in textos) or sum(i.file_size for i in textos) > MAX_BYTES:
                raise ErrorMeta("ING-ZIP", "El ZIP de metadatos está cifrado, excede 50 MB descomprimido o trae demasiados archivos.")
            leidos = []
            for i in textos:
                with z.open(i) as fh:
                    leidos.append((_nombre(i.filename), fh.read(MAX_BYTES + 1)))
            return leidos, True
    except ErrorMeta:
        raise
    except Exception:
        raise ErrorMeta("ING-ZIP", "El ZIP de metadatos está dañado y no se puede abrir.")


def cargar_mixto(nombre, contenido: bytes, *, desde, hasta, sentidos=None):
    """Metadatos con emitidos y recibidos juntos (MA-10 paso 1). El sentido de cada renglón sale del RFC de la ruta:
    emisor = la empresa → emitido; receptor = la empresa → recibido; ninguno → BUZ-AJENO para ese comprobante, sin efectos.

    Devuelve (resultados, ajenos). Cada sentido con renglones es una carga con el rango declarado; `sentidos` declara además
    un sentido sin renglones («sin movimientos»). El archivo se acepta completo o no se acepta (salvo los ajenos)."""
    ctx = actual()
    if not puede(ctx.rol, "subir_original"):
        raise PermissionError("Tu función no permite cargar metadatos.")
    nombre = _nombre(nombre)
    declarados = set(sentidos or ()) & set(SENTIDOS)
    try:
        leidos, es_zip = _textos(nombre, contenido)
        hoy = hoy_operativo()
        if desde is None or hasta is None or hasta < desde or hasta >= hoy or (hasta - desde).days + 1 > MAX_DIAS_RANGO:
            raise ErrorMeta("ING-RANGO", "El rango declarado no es válido: desde ≤ hasta, sólo días terminados y a lo más un año.")
        if len(contenido) > MAX_BYTES:
            raise ErrorMeta("ING-META", "El archivo excede 50 MB; divídelo por rango de fechas.")
        grupos, ajenos = [], []
        for interno, datos in leidos:
            por_sentido = {}
            for f in leer_metadatos(datos):
                roles = [r for r, rfc in (("emitido", f.emisor_rfc), ("recibido", f.receptor_rfc)) if rfc == ctx.rfc]
                if not roles:
                    ajenos.append({"archivo": interno, "renglon": f.renglon, "uuid": f"…{str(f.uuid)[-4:].upper()}", "codigo": "BUZ-AJENO"})
                    continue
                if not (desde <= f.dia <= hasta):
                    raise ErrorMeta("ING-RANGO", f"{interno}, renglón {f.renglon}: el comprobante …{str(f.uuid)[-4:].upper()} es del "
                                                 f"{f.dia:%d/%m/%Y}, fuera del rango declarado ({desde:%d/%m/%Y} a {hasta:%d/%m/%Y}).")
                for r in roles:
                    por_sentido.setdefault(r, []).append(f)
            for r in declarados - set(por_sentido):
                por_sentido[r] = []
            grupos.append((interno, datos, por_sentido))
        if not any(por for _, _, por in grupos):
            raise ErrorMeta("BUZ-DATO", "Los metadatos no traen comprobantes de la empresa: indica de qué sentido son para declararlos "
                                        "«sin movimientos».")
    except ErrorMeta as e:
        return [_rechazar(nombre, contenido, e.codigo, e.mensaje)], []
    with transaction.atomic():
        candado("metadatos")
        contenedor = guardar_original(nombre, contenido, origen="metadatos_zip")[0].id if es_zip else None
        resultados = [_registrar_carga(interno, datos, filas, sentido, desde, hasta, contenedor=contenedor)
                      for interno, datos, por in grupos for sentido, filas in sorted(por.items())]
        if any(r.estado == "nuevo" for r in resultados):
            cobertura.actualizar(desde, hasta)
    return resultados, ajenos


# ── Anulación de una carga: el rango declarado fue un error ─────────────────────────────────────────────
@transaccion_empresa
def anular_carga(carga_id, motivo):
    """El contador anula una carga con motivo. El archivo y sus renglones se conservan; su rango deja de contar como cobertura.

    Las cancelaciones que trajo no se deshacen: son hechos del SAT sobre comprobantes concretos, no sobre el rango.
    """
    ctx = actual()
    if not puede(ctx.rol, "anular_metadatos"):
        raise PermissionError("Sólo el contador anula una carga de metadatos.")
    motivo = " ".join(str(motivo or "").split())
    if len(motivo) < 10:
        raise ErrorMeta("ING-ANULA", "Indica el motivo de la anulación (al menos 10 caracteres): queda en la bitácora.")
    candado("metadatos")
    carga = MetadatoCarga.objects.select_for_update().filter(pk=carga_id).first()
    if carga is None:
        raise ErrorMeta("ING-ANULA", "La carga de metadatos no existe en esta empresa.")
    if carga.anulada_en is not None:
        return carga                                 # repetir el clic no hace nada
    MetadatoCarga.objects.filter(pk=carga.pk).update(anulada_en=timezone.now(), anulada_por=ctx.nombre_usuario, anulada_motivo=motivo[:500])
    carga.refresh_from_db()
    registrar("METADATOS_ANULADOS", {"carga": carga.id, "sentido": carga.sentido, "desde": carga.desde.isoformat(),
                                     "hasta": carga.hasta.isoformat(), "filas": carga.filas, "motivo": motivo[:500]})
    cobertura.actualizar(carga.desde, carga.hasta)
    return carga


def cargas_recientes(n=10):
    return list(MetadatoCarga.objects.select_related("fuente")[:n])
