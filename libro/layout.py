"""Layout de identificación, lo mínimo que el contrato de contabilizar() necesita (C11 · RQ-29).

El layout dice a qué documentos se aplica un movimiento bancario. Aquí sólo se registran sus versiones
confirmadas; cortes bancarios, importación, cotejo y la pantalla del layout llegan en F04 (M08).
Es capa de propuesta: confirmar un layout no escribe en el diario.
"""
from decimal import Decimal

from django.utils import timezone

from despacho.bitacora import registrar, transaccion_empresa
from despacho.contexto import actual
from despacho.permisos import puede

from .models import DocumentoCartera, LayoutAplicacion, LayoutVersion


class ErrorLayout(ValueError):
    def __init__(self, codigo, mensaje):
        self.codigo, self.mensaje = codigo, mensaje
        super().__init__(f"{codigo} · {mensaje}")


@transaccion_empresa
def confirmar_layout(mov_id, aplicaciones, evidencia, origen="despacho"):
    """Confirma una versión nueva del layout de un movimiento: [(documento_id, importe), …].

    La versión anterior queda «sustituida»; sólo la mayor confirmada es vigente (V-46).
    """
    ctx = actual()
    if not puede(ctx.rol, "contabilizar"):
        raise ErrorLayout("LAY-PERMISO", "Tu función no permite confirmar el layout.")
    mov_id, evidencia = str(mov_id or "").strip(), str(evidencia or "").strip()
    if not mov_id or not evidencia:
        raise ErrorLayout("LAY-DATOS", "El layout necesita el movimiento y la evidencia de quién lo indicó.")
    renglones = []
    for doc_id, importe in aplicaciones:
        if isinstance(importe, float):
            raise ErrorLayout("LAY-IMPORTE", "Los importes del layout son decimales exactos.")
        importe = Decimal(str(importe))
        if importe <= 0 or importe != importe.quantize(Decimal("0.01")):
            raise ErrorLayout("LAY-IMPORTE", f"Importe inválido en el layout: {importe}.")
        if not DocumentoCartera.objects.filter(pk=doc_id).exists():
            raise ErrorLayout("LAY-DOCUMENTO", f"El documento {doc_id} no existe en esta empresa.")
        renglones.append((doc_id, importe))
    if not renglones:
        raise ErrorLayout("LAY-DATOS", "El layout no trae aplicaciones.")
    previas = LayoutVersion.objects.select_for_update().filter(mov_id=mov_id)
    version = max((v.version for v in previas), default=0) + 1
    LayoutVersion.objects.filter(mov_id=mov_id, estado="confirmado").update(estado="sustituido")
    # Nace en borrador, recibe sus renglones y se confirma: desde ahí la base no admite editarlo ni agregarle renglones (V-46).
    lay = LayoutVersion.objects.create(mov_id=mov_id, version=version, estado="borrador", origen=origen, preparo=ctx.nombre_usuario,
                                       confirmo=ctx.nombre_usuario, confirmado_en=timezone.now(), evidencia=evidencia)
    LayoutAplicacion.objects.bulk_create([LayoutAplicacion(layout_version=lay, linea=i, documento_id=d, importe=imp)
                                          for i, (d, imp) in enumerate(renglones, start=1)])
    LayoutVersion.objects.filter(pk=lay.pk).update(estado="confirmado")
    lay.estado = "confirmado"
    registrar("LAYOUT_CONFIRMADO", {"mov": mov_id, "version": version, "aplicaciones": [[d, str(i)] for d, i in renglones]})
    return lay
