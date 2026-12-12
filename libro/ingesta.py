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
from django.db.models import F, Q
from psycopg.types.json import Jsonb

from despacho.bitacora import registrar
from despacho.contexto import actual, candado
from despacho.permisos import puede

from . import cancelaciones, cobertura, preparacion, relaciones
from .cfdi import Cfdi, ErrorCfdi, leer_cfdi
from .models import CfdiMetadato, DocumentoFiscal, DocumentoRecarga, Hallazgo, IngestaRechazo, Tercero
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


def _aislar(nombre, contenido, codigo, mensaje, contenedor=None, lote=None, huella=None):
    """Deja constancia del archivo que no se procesó: nombre, huella y motivo. El archivo no se guarda."""
    huella = huella or hashlib.sha256(contenido).hexdigest()
    IngestaRechazo.objects.create(nombre=nombre[:200], huella=huella, codigo=codigo, mensaje=mensaje,
                                  contenedor=contenedor, lote=lote, registrado_por=actual().nombre_usuario)
    registrar("CFDI_AISLADO", {"nombre": nombre[:200], "huella": huella, "codigo": codigo, "mensaje": mensaje,
                               "lote": lote.id if lote else None})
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
        registrado_por, lugar_expedicion)
    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
    RETURNING id"""


# Campos que una persona compara cuando llegan dos XML distintos con el mismo UUID.
_COMPARADOS = (("total", "Total"), ("subtotal", "Subtotal"), ("descuento", "Descuento"), ("iva_trasladado", "IVA trasladado"),
               ("moneda", "Moneda"), ("metodo_pago", "Método de pago"), ("receptor_rfc", "RFC del receptor"),
               ("emisor_rfc", "RFC del emisor"), ("tipo", "Tipo de comprobante"))


def _hallazgo_por_contenido_distinto(existente, cfdi, nombre, contenido, huella):
    """Mismo UUID, otro contenido: se conserva el primero, se guarda el segundo como original y una persona decide.

    Un UUID timbrado no cambia de contenido; si llegan dos versiones, una está alterada o dañada. Callarlo sería
    conservar la primera sin que nadie sepa que existe otra (regla 7).
    """
    fuente, _ = guardar_original(nombre, contenido, origen="cfdi_distinto")
    difs = {}
    for campo, etiqueta in _COMPARADOS:
        antes, ahora = getattr(existente, campo), getattr(cfdi, campo)
        if str(antes if antes is not None else "") != str(ahora if ahora is not None else ""):
            difs[etiqueta] = [str(antes), str(ahora)]
    if existente.fecha_emision != cfdi.fecha:
        difs["Fecha de emisión"] = [existente.fecha_emision.isoformat(), cfdi.fecha.isoformat()]
    Hallazgo.objects.get_or_create(
        clave=f"CFDI-DIFERENTE|{existente.uuid}|{existente.rol}|{huella}",
        defaults=dict(tipo="CFDI-DIFERENTE", severidad="alta" if difs else "baja", documento=existente, creado_por=actual().nombre_usuario,
                      titulo=f"{existente.referencia}: llegó otro XML con el mismo UUID y contenido distinto",
                      detalle={"uuid": str(existente.uuid), "rol": existente.rol, "referencia": existente.referencia,
                               "huella_registrada": existente.fuente.huella, "huella_nueva": huella, "original_nuevo": fuente.id,
                               "archivo": nombre, "diferencias": difs,
                               "accion": "Se conserva el primer XML. Compara ambos originales y pide el comprobante correcto "
                                         "al emisor o descárgalo de nuevo del SAT."}))


def registrar_cfdi(nombre, contenido: bytes, contenedor=None, preparar=True, lote=None, cubrir=True):
    """Registra UN comprobante en la empresa del contexto. Devuelve `Resultado`; nunca lanza por el contenido del XML.

    `lote` es el lote (ZIP) en que venía; con `cubrir=False` el llamador recalcula la cobertura al terminar el lote.
    """
    ctx = actual()
    _exigir_permiso()
    nombre = (nombre or "sin_nombre.xml").replace("\\", "/").rsplit("/", 1)[-1][:200]
    try:
        cfdi = leer_cfdi(contenido)
    except ErrorCfdi as e:
        return _aislar(nombre, contenido, e.codigo, e.mensaje, contenedor, lote)
    rol = rol_del_rfc(cfdi, ctx.rfc)
    if rol is None:
        # El motivo no copia el RFC, el nombre ni el folio de terceros ajenos: el expediente de una empresa no guarda datos
        # de otra (DEC-19). Quedan el nombre del archivo, su huella y los últimos cuatro caracteres del UUID.
        return _aislar(nombre, contenido, "ING-RFC",
                       f"El XML (UUID …{str(cfdi.uuid)[-4:].upper()}) no es de {ctx.rfc} ni para {ctx.rfc}: no pertenece a esta empresa.",
                       contenedor, lote)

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
                    Jsonb({"cfdi": cfdi.relacionados, "pagos": cfdi.pagos}), tercero.id if tercero else None, fuente.id, ctx.nombre_usuario,
                    cfdi.lugar_expedicion or None])
                fila = c.fetchone()
            doc = DocumentoFiscal.objects.select_related("tercero", "fuente").get(pk=fila[0])
            registrar("CFDI_REGISTRADO", {"documento": doc.id, "uuid": str(cfdi.uuid), "rol": rol, "tipo": cfdi.tipo,
                                          "referencia": doc.referencia, "total": str(cfdi.total), "moneda": cfdi.moneda,
                                          "original": fuente.id, "huella": fuente.huella, "lote": lote.id if lote else None})
            # F02.3 · relaciones: las que declara y las que lo esperaban (REP o nota que llegaron antes).
            relaciones.registrar_relaciones(doc)
            esperaban = relaciones.vincular_pendientes(doc)
            # F02.4 · si los metadatos ya lo reportan cancelado, nace cancelado y sin propuesta.
            meta = CfdiMetadato.objects.filter(uuid=cfdi.uuid, estatus="cancelado").filter(
                Q(sentido=rol) | Q(emisor_rfc=F("receptor_rfc"))).first()
            if meta is not None:
                cancelaciones.aplicar_cancelacion(doc, meta.fecha_cancelacion, meta.cancelacion_carga)
                doc.refresh_from_db()
            prop = preparacion.preparar(doc) if preparar else None
            if preparar and esperaban:
                preparacion.actualizar_relacionados(doc)     # F03A · la nota o el egreso que llegó antes ya puede decir qué le falta ahora
            if cubrir:
                cobertura.actualizar(doc.fecha_economica, doc.fecha_economica)
            return Resultado("nuevo", nombre, documento=doc, propuesta=prop)

        huella = hashlib.sha256(contenido).hexdigest()
        difiere = huella != existente.fuente.huella
        DocumentoRecarga.objects.create(documento=existente, nombre=nombre, huella=huella, difiere=difiere, lote=lote,
                                        registrado_por=ctx.nombre_usuario)
        registrar("CFDI_DUPLICADO", {"documento": existente.id, "uuid": str(cfdi.uuid), "rol": rol, "referencia": existente.referencia,
                                     "huella": huella, "difiere_del_original": difiere, "lote": lote.id if lote else None})
        if difiere:
            _hallazgo_por_contenido_distinto(existente, cfdi, nombre, contenido, huella)
        if cubrir:
            cobertura.actualizar(existente.fecha_economica, existente.fecha_economica)
    return Resultado("duplicado", nombre, documento=existente,
                     mensaje=("El archivo no es idéntico al original registrado: se conserva el primero y se abrió un hallazgo "
                              "para que una persona compare ambos." if difiere else ""))
