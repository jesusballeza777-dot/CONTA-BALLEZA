"""F01V.1 · Ingesta de CFDI (M04, A42): control de RFC y UUID, registro único y propuesta.

    XML → ¿se puede leer? → ¿es de esta empresa? → ¿UUID ya registrado? → registrar → proponer

  · El RFC de la empresa sale del contexto (la ruta), nunca del archivo. Si no es emisor ni receptor del
    comprobante, el XML se aísla con ING-RFC: no entra al almacén de la empresa y no hay propuesta.
  · Cada (uuid, rol) se registra una sola vez. Volver a cargarlo responde «duplicado, 0 efectos».
  · El original se guarda inmutable con su huella (F00) antes de registrar el documento.
"""
import hashlib
from dataclasses import dataclass

from django.db import connection, transaction
from psycopg.types.json import Jsonb

from despacho.bitacora import registrar
from despacho.contexto import actual, candado
from despacho.permisos import puede

from . import preparacion
from .cfdi import Cfdi, ErrorCfdi, leer_cfdi
from .models import DocumentoFiscal, IngestaRechazo, Tercero
from .originales import guardar_original
from .terceros import alta_tercero, es_generico


@dataclass
class Resultado:
    estado: str                      # nuevo | duplicado | rechazado
    nombre: str
    codigo: str = ""
    mensaje: str = ""
    documento: DocumentoFiscal | None = None
    propuesta: object = None

    @property
    def texto(self):
        if self.estado == "nuevo":
            return f"{self.documento.referencia} registrado" + (" · propuesta preparada" if self.propuesta else "") + "."
        if self.estado == "duplicado":
            return f"{self.documento.referencia}: duplicado, 0 efectos." + (f" {self.mensaje}" if self.mensaje else "")
        return f"{self.codigo} · {self.mensaje}"


def _exigir_permiso():
    if not puede(actual().rol, "subir_original"):
        raise PermissionError("Tu función no permite cargar comprobantes.")


def _aislar(nombre, contenido, codigo, mensaje, contenedor=None):
    """Deja constancia del archivo que no se procesó: nombre, huella y motivo. El archivo no se guarda."""
    huella = hashlib.sha256(contenido).hexdigest()
    IngestaRechazo.objects.create(nombre=nombre[:200], huella=huella, codigo=codigo, mensaje=mensaje,
                                  contenedor=contenedor, registrado_por=actual().nombre_usuario)
    registrar("CFDI_AISLADO", {"nombre": nombre[:200], "huella": huella, "codigo": codigo, "mensaje": mensaje})
    return Resultado("rechazado", nombre, codigo, mensaje)


def rol_del_rfc(cfdi: Cfdi, rfc):
    """Papel de la empresa en el comprobante, o None si no es suyo."""
    if cfdi.emisor_rfc == rfc:
        return "emitido"
    if cfdi.receptor_rfc == rfc:
        return "recibido"
    return None


def _tercero_del_cfdi(cfdi: Cfdi, rol):
    """El expediente de la contraparte. Un RFC nuevo se propone; lo confirma el auxiliar con un clic (M03)."""
    if cfdi.tipo not in ("I", "E", "P"):
        return None
    rfc, nombre = (cfdi.receptor_rfc, cfdi.receptor_nombre) if rol == "emitido" else (cfdi.emisor_rfc, cfdi.emisor_nombre)
    candado(f"tercero|{rfc}")                        # dos comprobantes del mismo RFC nuevo a la vez: un solo expediente
    if es_generico(rfc):
        t = Tercero.objects.filter(rfc=rfc, nombre__iexact=nombre or rfc).first()      # el genérico no se fusiona: se distingue por nombre
    else:
        t = Tercero.objects.filter(rfc=rfc).first()
    if t is None:
        t = alta_tercero(rfc=rfc, nombre=nombre or rfc, roles=(), estado="propuesto")
    return t


_INSERTA = """
    INSERT INTO documento_fiscal (uuid, rol, tipo, version, serie, folio, referencia, fecha_emision, fecha_timbrado, fecha_economica,
        emisor_rfc, emisor_nombre, receptor_rfc, receptor_nombre, uso_cfdi, metodo_pago, forma_pago, moneda, tipo_cambio, subtotal,
        descuento, total, iva_trasladado, iva_retenido, isr_retenido, impuestos, conceptos, relacionados, tercero_id, fuente_id,
        registrado_por)
    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
    RETURNING id"""


def registrar_cfdi(nombre, contenido: bytes, contenedor=None, preparar=True):
    """Registra UN comprobante en la empresa del contexto. Devuelve `Resultado`; nunca lanza por el contenido del XML."""
    ctx = actual()
    _exigir_permiso()
    nombre = (nombre or "sin_nombre.xml").replace("\\", "/").rsplit("/", 1)[-1][:200]
    try:
        cfdi = leer_cfdi(contenido)
    except ErrorCfdi as e:
        return _aislar(nombre, contenido, e.codigo, e.mensaje, contenedor)
    rol = rol_del_rfc(cfdi, ctx.rfc)
    if rol is None:
        return _aislar(nombre, contenido, "ING-RFC",
                       f"El XML {cfdi.referencia} (UUID …{str(cfdi.uuid)[-4:].upper()}) es de {cfdi.emisor_rfc} para {cfdi.receptor_rfc}: "
                       f"no pertenece a {ctx.rfc}.", contenedor)

    with transaction.atomic():
        candado(f"cfdi|{cfdi.uuid}|{rol}")           # cargas simultáneas del mismo comprobante: una registra, las demás lo reconocen
        existente = DocumentoFiscal.objects.filter(uuid=cfdi.uuid, rol=rol).select_related("fuente").first()
        if existente is None:
            fuente, _ = guardar_original(nombre, contenido, origen="cfdi")
            tercero = _tercero_del_cfdi(cfdi, rol)
            with connection.cursor() as c:
                c.execute(_INSERTA, [
                    cfdi.uuid, rol, cfdi.tipo, cfdi.version, cfdi.serie, cfdi.folio, cfdi.referencia, cfdi.fecha, cfdi.fecha_timbrado,
                    cfdi.fecha.date(), cfdi.emisor_rfc, cfdi.emisor_nombre, cfdi.receptor_rfc, cfdi.receptor_nombre, cfdi.uso_cfdi,
                    cfdi.metodo_pago, cfdi.forma_pago, cfdi.moneda, cfdi.tipo_cambio, cfdi.subtotal, cfdi.descuento, cfdi.total,
                    cfdi.iva_trasladado, cfdi.iva_retenido, cfdi.isr_retenido,
                    Jsonb({"traslados": cfdi.traslados, "retenciones": cfdi.retenciones}), Jsonb(cfdi.conceptos),
                    Jsonb({"cfdi": cfdi.relacionados, "pagos": cfdi.pagos}), tercero.id if tercero else None, fuente.id, ctx.nombre_usuario])
                fila = c.fetchone()
            doc = DocumentoFiscal.objects.select_related("tercero", "fuente").get(pk=fila[0])
            registrar("CFDI_REGISTRADO", {"documento": doc.id, "uuid": str(cfdi.uuid), "rol": rol, "tipo": cfdi.tipo,
                                          "referencia": doc.referencia, "total": str(cfdi.total), "moneda": cfdi.moneda,
                                          "original": fuente.id, "huella": fuente.huella})
            prop = preparacion.preparar(doc) if preparar else None
            return Resultado("nuevo", nombre, documento=doc, propuesta=prop)

    huella = hashlib.sha256(contenido).hexdigest()
    difiere = huella != existente.fuente.huella
    registrar("CFDI_DUPLICADO", {"documento": existente.id, "uuid": str(cfdi.uuid), "rol": rol, "referencia": existente.referencia,
                                 "huella": huella, "difiere_del_original": difiere})
    return Resultado("duplicado", nombre, documento=existente,
                     mensaje=("El archivo no es idéntico al original registrado: se conserva el primero." if difiere else ""))
