"""F01V.1 · Lectura de un CFDI 4.0 (M04). Sólo lee: no consulta la base ni decide nada contable.

El XML es un dato, nunca una instrucción (regla 8): se leen atributos conocidos y nada más. No se resuelven
DTD ni entidades. No se verifica el sello ni el estado en el SAT: el estado llega con los metadatos (F02) y la
descarga ocurre fuera de la aplicación (DEC-03, DEC-39).

Errores con código, para que la ingesta aísle el archivo y diga por qué:
    ING-XML      no es un XML legible o no es un CFDI
    ING-VERSION  versión de CFDI que el sistema no lee
    ING-UUID     sin timbre fiscal o con UUID ilegible
    ING-DATO     falta un dato obligatorio o un importe es ilegible
"""
import re
import uuid as uuidlib
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal

from defusedxml import ElementTree as ET
from defusedxml.common import DefusedXmlException

NS_CFDI = "http://www.sat.gob.mx/cfd/4"
NS_CFDI_ANTERIORES = {"http://www.sat.gob.mx/cfd/3": "3.3", "http://www.sat.gob.mx/cfd/2": "2.x"}
NS_TFD = "http://www.sat.gob.mx/TimbreFiscalDigital"
NS_PAGOS = "http://www.sat.gob.mx/Pagos20"

TIPOS = {"I": "Ingreso", "E": "Egreso", "P": "Pago", "T": "Traslado", "N": "Nómina"}
IMPUESTOS = {"001": "ISR", "002": "IVA", "003": "IEPS"}
# c_TipoRelacion del SAT → cómo lo usa el sistema (M04 · documento_relacion).
RELACIONES = {"01": "nota", "03": "nota", "04": "sustitucion"}
NOMBRES_RELACION = {"01": "Nota de crédito", "02": "Nota de débito", "03": "Devolución de mercancía", "04": "Sustitución de CFDI previos",
                    "05": "Traslado de mercancía facturada", "06": "Factura por traslados previos", "07": "Aplicación de anticipo",
                    "08": "Factura por pagos en parcialidades", "09": "Factura por pagos diferidos"}

MAX_XML = 5 * 1024 * 1024
RFC_RE = re.compile(r"^[A-ZÑ&]{3,4}[0-9]{6}[A-Z0-9]{3}$")
CENT = Decimal("0.01")
# Hasta 14 enteros y 6 decimales: lo que cabe sin pérdida en NUMERIC(18,2) y NUMERIC(18,6).
IMPORTE_RE = re.compile(r"^[0-9]{1,14}(\.[0-9]{1,6})?$")


class ErrorCfdi(Exception):
    def __init__(self, codigo, mensaje):
        self.codigo, self.mensaje = codigo, mensaje
        super().__init__(f"{codigo} · {mensaje}")


@dataclass
class Cfdi:
    version: str
    uuid: uuidlib.UUID
    tipo: str
    serie: str
    folio: str
    fecha: datetime
    fecha_timbrado: datetime | None
    emisor_rfc: str
    emisor_nombre: str
    receptor_rfc: str
    receptor_nombre: str
    uso_cfdi: str
    metodo_pago: str | None
    forma_pago: str
    moneda: str
    tipo_cambio: Decimal | None
    subtotal: Decimal
    descuento: Decimal
    total: Decimal
    conceptos: list = field(default_factory=list)
    traslados: list = field(default_factory=list)       # nivel comprobante
    retenciones: list = field(default_factory=list)     # nivel comprobante
    relacionados: list = field(default_factory=list)    # [{tipo_relacion, uuid}]
    pagos: list = field(default_factory=list)           # complemento de pagos 2.0
    lugar_expedicion: str = ""                          # código postal donde se expidió (F05: sucursal de una emitida)

    @property
    def referencia(self):
        """Como lo nombra la persona: V-001. Sin serie ni folio, los últimos ocho caracteres del UUID."""
        if self.serie and self.folio:
            return f"{self.serie}-{self.folio}"
        return self.folio or self.serie or str(self.uuid)[-8:].upper()

    def _suma(self, renglones, impuesto):
        return sum((Decimal(r["importe"]) for r in renglones if r["impuesto"] == impuesto and r.get("importe") is not None), Decimal("0"))

    @property
    def iva_trasladado(self):
        return self._suma(self.traslados, "002")

    @property
    def iva_retenido(self):
        return self._suma(self.retenciones, "002")

    @property
    def isr_retenido(self):
        return self._suma(self.retenciones, "001")

    @property
    def otros_impuestos(self):
        """Claves de impuestos que no son IVA trasladado ni retenciones de ISR o IVA (por ejemplo, IEPS)."""
        return sorted({r["impuesto"] for r in self.traslados if r["impuesto"] != "002"}
                      | {r["impuesto"] for r in self.retenciones if r["impuesto"] not in ("001", "002")})


def _t(ns, nombre):
    return f"{{{ns}}}{nombre}"


def _texto(nodo, atributo, obligatorio=True, donde=""):
    v = nodo.get(atributo)
    if v is None or not str(v).strip():
        if obligatorio:
            raise ErrorCfdi("ING-DATO", f"Al comprobante le falta {atributo}{' en ' + donde if donde else ''}.")
        return ""
    return " ".join(str(v).split())


def _decimal(nodo, atributo, obligatorio=True, donde=""):
    v = nodo.get(atributo)
    if v is None or not str(v).strip():
        if obligatorio:
            raise ErrorCfdi("ING-DATO", f"Al comprobante le falta {atributo}{' en ' + donde if donde else ''}.")
        return None
    # Sólo decimales escritos como tales: ni notación científica, ni signos, ni separadores de miles.
    if not IMPORTE_RE.match(str(v).strip()):
        raise ErrorCfdi("ING-DATO", f"Importe ilegible en {atributo}: «{v}».")
    return Decimal(str(v).strip())


def _dinero(nodo, atributo, obligatorio=True, donde=""):
    """Importe a nivel comprobante: a lo más dos decimales (los catálogos del SAT dan 2 a MXN y USD)."""
    d = _decimal(nodo, atributo, obligatorio, donde)
    if d is not None and d != d.quantize(CENT):
        raise ErrorCfdi("ING-DATO", f"{atributo} trae más de dos decimales: {d}.")
    return d


def _fecha(valor, atributo):
    try:
        return datetime.fromisoformat(valor).replace(tzinfo=None)
    except (TypeError, ValueError):
        raise ErrorCfdi("ING-DATO", f"Fecha ilegible en {atributo}: «{valor}».")


def _impuestos(nodo, prefijo=""):
    """Traslados y retenciones bajo un nodo Impuestos (de concepto, de comprobante o de un documento relacionado)."""
    traslados, retenciones = [], []
    if nodo is None:
        return traslados, retenciones
    ns = nodo.tag[1:].split("}")[0]
    for grupo, hijo, destino in (("Traslados" + prefijo, "Traslado" + prefijo, traslados), ("Retenciones" + prefijo, "Retencion" + prefijo, retenciones)):
        for x in nodo.findall(f"{_t(ns, grupo)}/{_t(ns, hijo)}"):
            base, importe, tasa = _decimal(x, "Base" + prefijo, False), _decimal(x, "Importe" + prefijo, False), _decimal(x, "TasaOCuota" + prefijo, False)
            factor = _texto(x, "TipoFactor" + prefijo, False)
            if factor not in ("", "Tasa", "Cuota", "Exento"):
                raise ErrorCfdi("ING-DATO", f"Tipo de factor desconocido en un impuesto: «{factor[:20]}».")
            if factor in ("Tasa", "Cuota") and tasa is None:
                raise ErrorCfdi("ING-DATO", f"Un impuesto con factor {factor} no trae TasaOCuota.")
            destino.append({"impuesto": _texto(x, "Impuesto" + prefijo), "factor": factor,
                            "tasa": None if tasa is None else f"{tasa:.6f}", "base": None if base is None else str(base),
                            "importe": None if importe is None else str(importe)})
    return traslados, retenciones


def leer_cfdi(contenido: bytes) -> Cfdi:
    """Convierte los bytes de un XML en un `Cfdi` o lanza `ErrorCfdi` con su código."""
    if len(contenido) > MAX_XML:
        raise ErrorCfdi("ING-XML", "El XML excede 5 MB: no es un comprobante.")
    try:
        raiz = ET.fromstring(contenido, forbid_dtd=True)
    except DefusedXmlException:
        raise ErrorCfdi("ING-XML", "El XML trae definiciones (DTD o entidades) que un CFDI no lleva: no se procesa.")
    except Exception:
        raise ErrorCfdi("ING-XML", "El archivo no es un XML legible.")
    if not raiz.tag.endswith("}Comprobante"):
        raise ErrorCfdi("ING-XML", "El XML no es un CFDI: no tiene el nodo Comprobante.")
    ns = raiz.tag[1:].split("}")[0]
    if ns in NS_CFDI_ANTERIORES or (ns == NS_CFDI and raiz.get("Version") != "4.0"):
        raise ErrorCfdi("ING-VERSION", f"CFDI versión {raiz.get('Version') or raiz.get('version') or NS_CFDI_ANTERIORES.get(ns, '?')}: "
                                       f"el sistema lee la versión 4.0.")
    if ns != NS_CFDI:
        raise ErrorCfdi("ING-XML", "El XML no es un CFDI del SAT.")

    timbre = raiz.find(f"{_t(NS_CFDI, 'Complemento')}/{_t(NS_TFD, 'TimbreFiscalDigital')}")
    if timbre is None:
        raise ErrorCfdi("ING-UUID", "El comprobante no tiene timbre fiscal: no es un CFDI certificado.")
    try:
        uuid = uuidlib.UUID(str(timbre.get("UUID", "")).strip())
    except ValueError:
        raise ErrorCfdi("ING-UUID", f"UUID ilegible en el timbre: «{timbre.get('UUID')}».")

    tipo = _texto(raiz, "TipoDeComprobante")
    if tipo not in TIPOS:
        raise ErrorCfdi("ING-DATO", f"Tipo de comprobante desconocido: «{tipo}».")
    emisor, receptor = raiz.find(_t(NS_CFDI, "Emisor")), raiz.find(_t(NS_CFDI, "Receptor"))
    if emisor is None or receptor is None:
        raise ErrorCfdi("ING-DATO", "Al comprobante le falta el emisor o el receptor.")
    emisor_rfc, receptor_rfc = _texto(emisor, "Rfc", donde="Emisor").upper(), _texto(receptor, "Rfc", donde="Receptor").upper()
    for rfc, quien in ((emisor_rfc, "emisor"), (receptor_rfc, "receptor")):
        if not RFC_RE.match(rfc):
            raise ErrorCfdi("ING-DATO", f"RFC del {quien} con formato inválido: «{rfc}».")
    metodo = _texto(raiz, "MetodoPago", False) or None
    if metodo not in (None, "PUE", "PPD"):
        raise ErrorCfdi("ING-DATO", f"Método de pago desconocido: «{metodo}».")
    moneda = _texto(raiz, "Moneda").upper()
    if not re.match(r"^[A-Z]{3}$", moneda):
        raise ErrorCfdi("ING-DATO", f"Moneda ilegible: «{moneda}».")

    conceptos = []
    for c in raiz.findall(f"{_t(NS_CFDI, 'Conceptos')}/{_t(NS_CFDI, 'Concepto')}"):
        tras, ret = _impuestos(c.find(_t(NS_CFDI, "Impuestos")))
        importe, descuento = _decimal(c, "Importe", donde="un concepto"), _decimal(c, "Descuento", False) or Decimal("0")
        conceptos.append({"clave": _texto(c, "ClaveProdServ", False), "descripcion": _texto(c, "Descripcion", False)[:1000],
                          "cantidad": str(_decimal(c, "Cantidad", False) or ""), "unidad": _texto(c, "ClaveUnidad", False),
                          "valor_unitario": str(_decimal(c, "ValorUnitario", False) or ""), "importe": str(importe),
                          "descuento": str(descuento), "objeto_imp": _texto(c, "ObjetoImp", False), "traslados": tras, "retenciones": ret})
    traslados, retenciones = _impuestos(raiz.find(_t(NS_CFDI, "Impuestos")))
    for r in traslados + retenciones:
        # A nivel comprobante los impuestos van a dos decimales, igual que SubTotal y Total: aquí nada se redondea.
        if r["importe"] is not None and Decimal(r["importe"]) != Decimal(r["importe"]).quantize(CENT):
            raise ErrorCfdi("ING-DATO", f"El impuesto {r['impuesto']} del comprobante trae más de dos decimales: {r['importe']}.")

    relacionados = []
    for grupo in raiz.findall(_t(NS_CFDI, "CfdiRelacionados")):
        clave = _texto(grupo, "TipoRelacion", False)
        for r in grupo.findall(_t(NS_CFDI, "CfdiRelacionado")):
            try:
                relacionados.append({"tipo_relacion": clave, "uuid": str(uuidlib.UUID(str(r.get("UUID", "")).strip()))})
            except ValueError:
                raise ErrorCfdi("ING-DATO", f"UUID relacionado ilegible: «{r.get('UUID')}».")

    pagos = []
    for p in raiz.findall(f"{_t(NS_CFDI, 'Complemento')}/{_t(NS_PAGOS, 'Pagos')}/{_t(NS_PAGOS, 'Pago')}"):
        doctos = []
        for d in p.findall(_t(NS_PAGOS, "DoctoRelacionado")):
            try:
                id_doc = str(uuidlib.UUID(str(d.get("IdDocumento", "")).strip()))
            except ValueError:
                raise ErrorCfdi("ING-DATO", f"UUID del documento pagado ilegible: «{d.get('IdDocumento')}».")
            tras, ret = _impuestos(d.find(_t(NS_PAGOS, "ImpuestosDR")), "DR")
            doctos.append({"uuid": id_doc, "serie": _texto(d, "Serie", False), "folio": _texto(d, "Folio", False),
                           "moneda": _texto(d, "MonedaDR", False), "parcialidad": _texto(d, "NumParcialidad", False),
                           "saldo_anterior": str(_decimal(d, "ImpSaldoAnt", False) or "0"), "pagado": str(_decimal(d, "ImpPagado", donde="un pago")),
                           "saldo_insoluto": str(_decimal(d, "ImpSaldoInsoluto", False) or "0"), "traslados": tras, "retenciones": ret})
        pagos.append({"fecha": _fecha(_texto(p, "FechaPago", donde="un pago"), "FechaPago").isoformat(), "forma": _texto(p, "FormaDePagoP", False),
                      "moneda": _texto(p, "MonedaP", False), "monto": str(_decimal(p, "Monto", donde="un pago")), "documentos": doctos})

    fecha_timbrado = timbre.get("FechaTimbrado")
    return Cfdi(
        version="4.0", uuid=uuid, tipo=tipo, serie=_texto(raiz, "Serie", False), folio=_texto(raiz, "Folio", False),
        fecha=_fecha(_texto(raiz, "Fecha"), "Fecha"), fecha_timbrado=_fecha(fecha_timbrado, "FechaTimbrado") if fecha_timbrado else None,
        emisor_rfc=emisor_rfc, emisor_nombre=_texto(emisor, "Nombre", False), receptor_rfc=receptor_rfc,
        receptor_nombre=_texto(receptor, "Nombre", False), uso_cfdi=_texto(receptor, "UsoCFDI", False), metodo_pago=metodo,
        forma_pago=_texto(raiz, "FormaPago", False), moneda=moneda, tipo_cambio=_decimal(raiz, "TipoCambio", False),
        subtotal=_dinero(raiz, "SubTotal"), descuento=_dinero(raiz, "Descuento", False) or Decimal("0.00"), total=_dinero(raiz, "Total"),
        conceptos=conceptos, traslados=traslados, retenciones=retenciones, relacionados=relacionados, pagos=pagos,
        lugar_expedicion=_texto(raiz, "LugarExpedicion", False)[:10])
