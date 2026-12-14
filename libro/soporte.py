"""F05.3 · De la póliza a su soporte: el XML del comprobante o el renglón del estado bancario (M11 · A22). Sólo lectura.

La ruta completa es balanza → mayor → auxiliar → póliza → soporte. Aquí se resuelve el último tramo: qué original
respalda una póliza publicada. Nada se infiere del texto: se sigue el evento de la póliza, sus aplicaciones y la
referencia de sus líneas bancarias.
"""
import uuid as uuid_
from dataclasses import dataclass

from .models import CuentaBancaria, DocumentoFiscal, FuenteArchivo, LayoutVersion, MovimientoBancario, PartidaTransito


@dataclass
class Soporte:
    clase: str                              # xml | banco | original
    titulo: str
    detalle: str = ""
    fuente: FuenteArchivo | None = None     # el archivo original, cuando existe
    documento: DocumentoFiscal | None = None
    movimiento: MovimientoBancario | None = None


def _uuid(texto):
    try:
        return uuid_.UUID(str(texto))
    except (ValueError, AttributeError, TypeError):
        return None


def _movimientos(claves):
    """Movimientos del banco a los que llevan esas referencias: su ID, la clave de un traspaso o una partida en tránsito."""
    claves = [c for c in dict.fromkeys(claves) if c]
    if not claves:
        return []
    vistos, out = set(), []

    def agrega(qs):
        for m in qs.select_related("cuenta_bancaria", "corte", "corte__fuente"):
            if m.id not in vistos:
                vistos.add(m.id)
                out.append(m)

    agrega(MovimientoBancario.objects.filter(mov_id__in=claves))
    por_layout = LayoutVersion.objects.filter(estado="confirmado", clave__in=claves).values_list("mov_id", flat=True)
    agrega(MovimientoBancario.objects.filter(mov_id__in=list(por_layout)))
    por_partida = PartidaTransito.objects.filter(clave__in=claves, movimiento__isnull=False).values_list("movimiento_id", flat=True)
    agrega(MovimientoBancario.objects.filter(pk__in=list(por_partida)))
    return out


def de_poliza(p, lineas=None):
    """Los soportes de una póliza publicada, primero el comprobante y luego el banco. Lista vacía = no tiene original
    enlazado (una captura manual con evidencia en texto): se dice así, no se inventa."""
    lineas = list(lineas if lineas is not None else p.lineas.all())
    out, fuentes = [], set()
    evento = getattr(p, "evento", None)
    uuids = []
    if evento is not None and _uuid(evento.origen):
        uuids.append(_uuid(evento.origen))
    for a in p.aplicaciones.select_related("documento"):
        # El CFDI de la propia aplicación (un REP) y el del documento que se cobra o se paga.
        for u in (a.uuid_cfdi, a.documento.uuid_cfdi):
            if u and u not in uuids:
                uuids.append(u)
    for d in p.documentos.all():
        if d.uuid_cfdi and d.uuid_cfdi not in uuids:
            uuids.append(d.uuid_cfdi)
    if evento is not None:
        # F15.3 · el CFDI del banco ligado a la comisión, o los CFDI ligados a los vales del consumo de caja.
        from . import ligas_cfdi
        for doc in ligas_cfdi.de_poliza(evento):
            if doc.uuid not in uuids:
                uuids.append(doc.uuid)
    for doc in DocumentoFiscal.objects.filter(uuid__in=uuids).select_related("fuente").order_by("fecha_emision", "id"):
        if doc.fuente_id in fuentes:
            continue
        fuentes.add(doc.fuente_id)
        out.append(Soporte("xml", f"XML de {doc.referencia}", f"{doc.contraparte_nombre} · UUID {doc.uuid}", fuente=doc.fuente, documento=doc))
    bancarias = set(CuentaBancaria.objects.values_list("cuenta_id", flat=True))
    claves = [l.documento for l in lineas if l.cuenta_id in bancarias] + [a.mov_id for a in p.aplicaciones.all()]
    if evento is not None:
        claves.append(evento.origen)
    for m in _movimientos(claves):
        out.append(Soporte("banco", f"Renglón {m.mov_id} del estado de {m.cuenta_bancaria.alias}",
                           f"{m.fecha_op:%d/%m/%Y} · {m.descripcion}", fuente=m.corte.fuente, movimiento=m))
        fuentes.add(m.corte.fuente_id)
    if p.fuente_id and p.fuente_id not in fuentes:
        out.append(Soporte("original", f"Original #{p.fuente_id} {p.fuente.nombre}", f"huella {p.fuente.huella[:12]}…", fuente=p.fuente))
    return out
