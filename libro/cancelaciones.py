"""F02.4 · Cancelación posterior (N-07, art. 29-A CFF): detiene la propuesta o abre un hallazgo con periodos afectados.

La cancelación llega por los metadatos del SAT. El sistema no revierte nada por su cuenta: «la reversión la decide
una persona» (biblia §5.5). Si el comprobante todavía no tiene póliza, su propuesta se detiene y ya no se puede
validar. Si ya la tiene, se abre un hallazgo que enlaza UUID, póliza y periodos afectados.
"""
from django.db import connection

from despacho.bitacora import registrar, transaccion_empresa
from despacho.contexto import actual, candado

from . import preparacion
from .models import Aplicacion, DocumentoCartera, DocumentoFiscal, EventoEconomico, Hallazgo, Periodo
from .relaciones import sustitutos

TIPO_HALLAZGO = "CFDI-CANCELADO"


def _fecha(d):
    return d.strftime("%d/%m/%Y") if d else "fecha no informada"


def _poliza_de(doc):
    """La póliza que registró el comprobante (provisión, nota, anticipo o su aplicación), si existe."""
    prop = preparacion.propuesta_viva(doc)
    if prop is not None and prop.estado == "validada" and prop.poliza_id:
        return prop.poliza
    ev = EventoEconomico.objects.filter(tipo__in=list(preparacion.EVENTOS), origen=str(doc.uuid)).select_related("poliza").first()
    return ev.poliza if ev else None


def _periodos_afectados(doc, poliza):
    """Periodos donde el comprobante ya produjo efecto: su provisión y las aplicaciones a su saldo."""
    polizas = {poliza.id: poliza}
    for cartera in DocumentoCartera.objects.filter(uuid_cfdi=doc.uuid):
        for ap in Aplicacion.objects.filter(documento=cartera).select_related("poliza"):
            polizas[ap.poliza_id] = ap.poliza
    por_periodo = {}
    for p in polizas.values():
        por_periodo.setdefault(p.fecha_economica.strftime("%Y-%m"), []).append(p.folio)
    estados = dict(Periodo.objects.filter(anio_mes__in=por_periodo).values_list("anio_mes", "estado"))
    return [{"periodo": per, "estado": estados.get(per, "sin periodo"), "polizas": sorted(folios)} for per, folios in sorted(por_periodo.items())]


@transaccion_empresa
def aplicar_cancelacion(doc, fecha_cancelacion=None, carga=None):
    """Registra que el SAT reporta cancelado el comprobante y evalúa su efecto. Idempotente.

    Devuelve None si ya estaba cancelado; si no, {"propuesta_detenida": bool, "hallazgo": Hallazgo | None}.
    """
    candado(f"cfdi|{doc.uuid}|{doc.rol}")
    doc = DocumentoFiscal.objects.select_related("tercero").get(pk=doc.pk)
    if doc.estado_sat == "cancelado":
        return None
    with connection.cursor() as c:
        c.execute("UPDATE documento_fiscal SET estado_sat = 'cancelado', cancelado_en = %s, cancelacion_carga_id = %s WHERE id = %s",
                  [fecha_cancelacion, carga.id if carga else None, doc.id])
    doc.estado_sat, doc.cancelado_en = "cancelado", fecha_cancelacion
    por = [{"referencia": s.referencia, "uuid": str(s.uuid)} for s in sustitutos(doc)]
    poliza = _poliza_de(doc)
    detenida, hallazgo = False, None
    if poliza is None:
        viva = preparacion.propuesta_viva(doc)
        if viva is not None and viva.estado in preparacion.VIVAS:
            detenida = preparacion.detener(viva, f"CFDI cancelado en el SAT el {_fecha(fecha_cancelacion)} ({doc.referencia}).")
        # F15.1 · si el CFDI iba en la propuesta combinada de un movimiento, el movimiento vuelve a prepararse y su propuesta
        # dice que falta otra versión del layout (no se queda sin propuesta).
        from . import pue_combinada
        pue_combinada.al_cancelarse(doc)
    else:
        periodos = _periodos_afectados(doc, poliza)
        cerrados = [p["periodo"] for p in periodos if p["estado"] != "abierto"]
        hallazgo, _ = Hallazgo.objects.get_or_create(
            clave=f"{TIPO_HALLAZGO}|{doc.uuid}|{doc.rol}",
            defaults=dict(
                tipo=TIPO_HALLAZGO, severidad="alta", documento=doc, poliza=poliza, creado_por=actual().nombre_usuario,
                titulo=f"{doc.referencia} fue cancelado en el SAT el {_fecha(fecha_cancelacion)} y ya tiene póliza {poliza.folio}",
                detalle={"uuid": str(doc.uuid), "rol": doc.rol, "referencia": doc.referencia, "total": str(doc.total), "moneda": doc.moneda,
                         "tercero": doc.contraparte_nombre, "poliza": poliza.folio,
                         "fecha_cancelacion": fecha_cancelacion.isoformat() if fecha_cancelacion else None,
                         "periodos_afectados": periodos, "periodos_cerrados": cerrados, "sustituido_por": por,
                         "accion": ("La reversión la decide una persona: contrapartida enlazada a la póliza (A16)."
                                    + (f" {', '.join(cerrados)} está cerrado: requiere reapertura." if cerrados else ""))}))
    registrar("CFDI_CANCELADO", {"documento": doc.id, "uuid": str(doc.uuid), "rol": doc.rol, "referencia": doc.referencia,
                                 "fecha_cancelacion": fecha_cancelacion.isoformat() if fecha_cancelacion else None,
                                 "metadatos": carga.id if carga else None, "propuesta_detenida": detenida,
                                 "poliza": poliza.folio if poliza else None, "hallazgo": hallazgo.id if hallazgo else None,
                                 "sustituido_por": por})
    return {"propuesta_detenida": detenida, "hallazgo": hallazgo}


def abiertos():
    return Hallazgo.objects.filter(estado="abierto").select_related("documento", "poliza")
