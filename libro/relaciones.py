"""F02.3 · Relaciones entre comprobantes (A15): REP (Pagos 2.0), notas de crédito y sustituciones.

Una relación es lo que un comprobante dice de otro. Se registra al llegar el comprobante que la declara; si el
destino todavía no está, queda «pendiente de vinculación» y se vincula cuando llega, aunque sea en otra carga.
Un REP no genera póliza: confirma el efecto fiscal de una aplicación (biblia §5.5). Aquí sólo se enlaza.
"""
from django.db import transaction
from django.utils import timezone

from despacho.bitacora import registrar
from despacho.contexto import candado

from .cfdi import NOMBRES_RELACION, RELACIONES
from .models import DocumentoFiscal, DocumentoRelacion

NOMBRES = {"pago": "Pago (REP)", "nota": "Nota de crédito", "sustitucion": "Sustitución", "otra": "Relación"}


def _declaradas(doc):
    """[(tipo, clave_sat, uuid_destino, datos)] tal como las declara el XML ya registrado."""
    rel = doc.relacionados if isinstance(doc.relacionados, dict) else {}
    out = []
    for r in rel.get("cfdi", []):
        clave = r.get("tipo_relacion") or ""
        out.append((RELACIONES.get(clave, "otra"), clave, r["uuid"], {"relacion": NOMBRES_RELACION.get(clave, clave)}))
    for pago in rel.get("pagos", []):
        for d in pago.get("documentos", []):
            out.append(("pago", "", d["uuid"], {
                "fecha_pago": pago.get("fecha"), "forma": pago.get("forma"), "moneda_pago": pago.get("moneda"),
                "serie": d.get("serie"), "folio": d.get("folio"), "moneda": d.get("moneda"), "parcialidad": d.get("parcialidad"),
                "saldo_anterior": d.get("saldo_anterior"), "pagado": d.get("pagado"), "saldo_insoluto": d.get("saldo_insoluto")}))
    return out


@transaction.atomic
def registrar_relaciones(doc):
    """Crea las relaciones que declara `doc`. Idempotente. Devuelve (vinculadas, pendientes)."""
    vinculadas = pendientes = 0
    ordinales = {}
    for tipo, clave, uuid_destino, datos in _declaradas(doc):
        ordinal = ordinales[(tipo, uuid_destino)] = ordinales.get((tipo, uuid_destino), 0) + 1
        candado(f"relacion|{uuid_destino}|{doc.rol}")     # quien registre el destino a la vez espera: nadie queda sin vincular
        destino = DocumentoFiscal.objects.filter(uuid=uuid_destino, rol=doc.rol).first()
        rel, creada = DocumentoRelacion.objects.get_or_create(
            origen=doc, tipo=tipo, uuid_destino=uuid_destino, ordinal=ordinal,
            defaults={"clave_sat": clave, "datos": datos, "destino": destino, "vinculada_en": timezone.now() if destino else None})
        if not creada:
            continue
        vinculadas += destino is not None
        pendientes += destino is None
        registrar("RELACION_REGISTRADA", {"relacion": rel.id, "tipo": tipo, "origen": doc.referencia, "uuid_origen": str(doc.uuid),
                                          "uuid_destino": str(uuid_destino), "destino": destino.referencia if destino else None,
                                          "pendiente_de_vinculacion": destino is None})
    return vinculadas, pendientes


@transaction.atomic
def vincular_pendientes(doc):
    """Al llegar `doc`, vincula las relaciones que lo esperaban (el REP o la nota llegaron antes). Devuelve cuántas."""
    candado(f"relacion|{doc.uuid}|{doc.rol}")
    n = 0
    for rel in DocumentoRelacion.objects.select_related("origen").filter(uuid_destino=doc.uuid, destino__isnull=True, origen__rol=doc.rol):
        DocumentoRelacion.objects.filter(pk=rel.pk, destino__isnull=True).update(destino=doc, vinculada_en=timezone.now())
        registrar("RELACION_VINCULADA", {"relacion": rel.id, "tipo": rel.tipo, "origen": rel.origen.referencia,
                                         "uuid_origen": str(rel.origen.uuid), "destino": doc.referencia, "uuid_destino": str(doc.uuid)})
        n += 1
    return n


def reconstruir():
    """Registra las relaciones de comprobantes que entraron antes de F02 (idempotente)."""
    total = 0
    for doc in DocumentoFiscal.objects.all():
        v, p = registrar_relaciones(doc)
        total += v + p
    return total


def de_documento(doc):
    """Relaciones del documento para pantalla: las que declara y las que otros declaran sobre él."""
    salientes = list(DocumentoRelacion.objects.filter(origen=doc).select_related("destino"))
    entrantes = list(DocumentoRelacion.objects.filter(destino=doc).select_related("origen"))
    for r in salientes + entrantes:
        r.tipo_nombre = NOMBRES.get(r.tipo, r.tipo)
    return salientes, entrantes


def pendientes():
    out = list(DocumentoRelacion.objects.filter(destino__isnull=True).select_related("origen"))
    for r in out:
        r.tipo_nombre = NOMBRES.get(r.tipo, r.tipo)
    return out


def sustitutos(doc):
    """Comprobantes que declaran sustituir a `doc` (TipoRelacion 04)."""
    return [r.origen for r in DocumentoRelacion.objects.filter(destino=doc, tipo="sustitucion").select_related("origen")]
