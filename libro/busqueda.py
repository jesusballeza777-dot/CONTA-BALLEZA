"""F05.1 · Búsqueda universal «/» (M09 · A49 · biblia §11.6). Sólo lectura.

Busca por folio, UUID, importe (con y sin IVA) y RFC, y además por texto. Todo ocurre dentro del esquema de la
empresa de la ruta: el mismo folio en otra empresa no aparece porque aquí no existe.

Cada resultado dice POR QUÉ coincide («total», «subtotal sin IVA», «línea de la póliza», «UUID», «RFC»…): una cifra
que aparece en tres lugares no debe obligar a adivinar cuál es cuál.

Las tasas no se suponen: «con y sin IVA» compara lo tecleado contra el total del comprobante y contra su subtotal
menos descuento, que son datos del XML. No se multiplica por ninguna tasa.
"""
import re
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation

from django.db.models import F, Q, Sum

from despacho.permisos import puede

from .catalogo import buscar_cuentas
from .models import Aplicacion, Bitacora, DocumentoCartera, DocumentoFiscal, FuenteArchivo, MovimientoBancario, Poliza, PolizaLinea
from .terceros import buscar_terceros

LIMITE = 50
_IMPORTE = re.compile(r"^\$?\s*\(?-?\d{1,3}(,\d{3})*(\.\d{1,2})?\)?$|^\$?\s*\(?-?\d+(\.\d{1,2})?\)?$")
_RFC = re.compile(r"^[A-ZÑ&]{3,4}\d{6}[A-Z0-9]{3}$")
_UUID = re.compile(r"^[0-9a-fA-F-]{8,36}$")


def como_importe(texto):
    """«11,600.00», «$11600» o «11600.5» → Decimal positivo; None si lo tecleado no es un importe."""
    t = str(texto or "").strip()
    if not _IMPORTE.match(t):
        return None
    try:
        v = abs(Decimal(t.replace("$", "").replace(",", "").replace("(", "").replace(")", "").strip()))
    except InvalidOperation:
        return None
    return v.quantize(Decimal("0.01")) if v < Decimal("1e14") else None


def como_rfc(texto):
    t = "".join(str(texto or "").split()).upper()
    return t if _RFC.match(t) else None


def como_uuid(texto):
    """UUID completo o un fragmento de 8 caracteres o más (con al menos una letra o un guion: «12000000» es un importe)."""
    t = str(texto or "").strip().lower()
    if not _UUID.match(t) or not (set(t) & set("abcdef-")):
        return None
    return t


@dataclass
class Resultados:
    q: str
    criterios: list = field(default_factory=list)        # cómo se leyó lo tecleado: folio, UUID, importe, RFC, texto
    polizas: list = field(default_factory=list)
    documentos: list = field(default_factory=list)
    cartera: list = field(default_factory=list)
    movimientos: list = field(default_factory=list)
    terceros: list = field(default_factory=list)
    cuentas: list = field(default_factory=list)
    originales: list = field(default_factory=list)
    eventos: list = field(default_factory=list)

    @property
    def total(self):
        return sum(len(x) for x in (self.polizas, self.documentos, self.cartera, self.movimientos, self.terceros, self.cuentas,
                                    self.originales, self.eventos))


def _agrega(lista, vistos, obj, motivo):
    """Un objeto aparece una vez; si coincide por varios criterios, se dicen todos."""
    if obj.pk in vistos:
        if motivo not in vistos[obj.pk].motivos:
            vistos[obj.pk].motivos.append(motivo)
        return
    if len(lista) >= LIMITE:
        return
    obj.motivos = [motivo]
    vistos[obj.pk] = obj
    lista.append(obj)


def buscar(q, rol=None):
    """Todo lo que coincide con `q` en la empresa del contexto. Vacío → resultados vacíos (no «todo»)."""
    q = " ".join(str(q or "").split())
    r = Resultados(q=q)
    if not q:
        return r
    importe, rfc, uuid = como_importe(q), como_rfc(q), como_uuid(q)
    pol, doc, car, mov = {}, {}, {}, {}
    pol_qs = Poliza.objects.select_related("revierte_a")
    doc_qs = DocumentoFiscal.objects.select_related("tercero")
    car_qs = DocumentoCartera.objects.select_related("tercero", "poliza")
    mov_qs = MovimientoBancario.objects.select_related("cuenta_bancaria")

    # ── Folio: de póliza, de comprobante, de documento de cartera, de movimiento bancario
    r.criterios.append("folio")
    for p in pol_qs.filter(folio__iexact=q)[:LIMITE]:
        _agrega(r.polizas, pol, p, "folio de la póliza")
    for p in pol_qs.filter(lineas__documento__iexact=q).distinct()[:LIMITE]:
        _agrega(r.polizas, pol, p, f"línea con la referencia {q}")
    for d in doc_qs.filter(Q(referencia__iexact=q) | Q(folio__iexact=q))[:LIMITE]:
        _agrega(r.documentos, doc, d, "folio del comprobante")
    for c in car_qs.filter(folio__iexact=q)[:LIMITE]:
        _agrega(r.cartera, car, c, "folio del documento")
    for m in mov_qs.filter(Q(mov_id__iexact=q) | Q(referencia__iexact=q) | Q(id_banco__iexact=q))[:LIMITE]:
        _agrega(r.movimientos, mov, m, "identificador del movimiento")
    for p in pol_qs.filter(aplicaciones__mov_id__iexact=q).distinct()[:LIMITE]:
        _agrega(r.polizas, pol, p, f"aplica el movimiento {q}")

    # ── UUID completo o fragmento
    if uuid:
        r.criterios.append("UUID")
        for d in doc_qs.filter(uuid__icontains=uuid)[:LIMITE]:
            _agrega(r.documentos, doc, d, "UUID")
            for p in pol_qs.filter(evento__origen=str(d.uuid))[:LIMITE]:
                _agrega(r.polizas, pol, p, f"nace del CFDI {d.uuid_corto}")
            for c in car_qs.filter(uuid_cfdi=d.uuid)[:LIMITE]:
                _agrega(r.cartera, car, c, "UUID de su CFDI")
        for a in Aplicacion.objects.filter(uuid_cfdi__icontains=uuid).select_related("poliza")[:LIMITE]:
            _agrega(r.polizas, pol, a.poliza, "aplicación con ese UUID")

    # ── Importe: con IVA (total) y sin IVA (subtotal − descuento), en líneas, pólizas, cartera y banco
    if importe is not None:
        r.criterios.append("importe")
        for d in doc_qs.filter(total=importe)[:LIMITE]:
            _agrega(r.documentos, doc, d, "total (con impuestos)")
        for d in doc_qs.annotate(neto=F("subtotal") - F("descuento")).filter(neto=importe)[:LIMITE]:
            _agrega(r.documentos, doc, d, "subtotal (sin IVA)")
        for d in doc_qs.filter(iva_trasladado=importe)[:LIMITE]:
            _agrega(r.documentos, doc, d, "IVA trasladado")
        ids = list(PolizaLinea.objects.filter(Q(debe=importe) | Q(haber=importe)).values_list("poliza_id", flat=True).distinct()[:LIMITE])
        for p in pol_qs.filter(pk__in=ids):
            _agrega(r.polizas, pol, p, "importe de una línea")
        ids = list(PolizaLinea.objects.filter(importe_original=importe).values_list("poliza_id", flat=True).distinct()[:LIMITE])
        for p in pol_qs.filter(pk__in=ids):
            _agrega(r.polizas, pol, p, "importe en su moneda original")
        for p in pol_qs.annotate(cargos=Sum("lineas__debe")).filter(cargos=importe)[:LIMITE]:
            _agrega(r.polizas, pol, p, "total de la póliza")
        for c in car_qs.filter(total=importe)[:LIMITE]:
            _agrega(r.cartera, car, c, "total del documento")
        for c in car_qs.filter(insoluto=importe).exclude(total=importe)[:LIMITE]:
            _agrega(r.cartera, car, c, "saldo insoluto")
        for m in mov_qs.filter(Q(cargo=importe) | Q(abono=importe))[:LIMITE]:
            _agrega(r.movimientos, mov, m, "importe del movimiento")

    # ── RFC: del tercero, del comprobante y en el texto del banco
    if rfc:
        r.criterios.append("RFC")
        for d in doc_qs.filter(Q(emisor_rfc=rfc) | Q(receptor_rfc=rfc))[:LIMITE]:
            _agrega(r.documentos, doc, d, "RFC del emisor" if d.emisor_rfc == rfc else "RFC del receptor")
        for c in car_qs.filter(tercero__rfc=rfc)[:LIMITE]:
            _agrega(r.cartera, car, c, "RFC del tercero")
        for m in mov_qs.filter(descripcion__icontains=rfc)[:LIMITE]:
            _agrega(r.movimientos, mov, m, "RFC en la descripción del banco")

    # ── Texto: concepto, nombre, descripción (lo que ya buscaba M09 desde F01)
    r.criterios.append("texto")
    if len(q) >= 3:
        for p in pol_qs.filter(concepto__icontains=q)[:LIMITE]:
            _agrega(r.polizas, pol, p, "concepto")
        for d in doc_qs.filter(Q(emisor_nombre__icontains=q) | Q(receptor_nombre__icontains=q))[:LIMITE]:
            _agrega(r.documentos, doc, d, "nombre")
        for m in mov_qs.filter(descripcion__icontains=q)[:LIMITE]:
            _agrega(r.movimientos, mov, m, "descripción del banco")
    r.terceros = buscar_terceros(q, limite=LIMITE)
    r.cuentas = buscar_cuentas(q, limite=LIMITE)
    r.originales = list(FuenteArchivo.objects.filter(Q(nombre__icontains=q) | Q(huella__startswith=q.lower()))[:LIMITE])
    if rol is not None and puede(rol, "ver_bitacora"):
        r.eventos = list(Bitacora.objects.filter(Q(evento__icontains=q) | Q(usuario__icontains=q))[:LIMITE])
    for p in r.polizas:
        p.cargos = sum((l.debe for l in p.lineas.all()), Decimal("0.00"))
    r.polizas.sort(key=lambda p: (p.fecha_economica, p.id))
    r.documentos.sort(key=lambda d: (d.fecha_emision, d.id))
    return r
