"""Regla 9 · Plazos y políticas con fuente y vigencia. Viven en la tabla `parametro` de cada empresa, nunca en el código.

Un parámetro se lee a una fecha: vale el renglón cuya vigencia la contiene. Cambiarlo no reescribe el pasado: se
cierra la vigencia anterior y nace una nueva, con quién, cuándo y con qué fuente. Si falta, se dice («lo que falta se ve»).
"""
from datetime import timedelta
from decimal import Decimal, InvalidOperation

from django.db.models import Q

from despacho.bitacora import registrar, transaccion_empresa
from despacho.contexto import actual
from despacho.permisos import puede

from .catalogo import ErrorCatalogo
from .models import Parametro, Periodo

NOMBRES = {"cartera.dias_credito": "Días de crédito de un documento a plazo (PPD) cuando no hay contrato",
           "rep.dia_limite": "Día del mes siguiente en que debe existir el REP de un cobro a plazo",
           # F04 · bancos, caja y préstamos
           "iva.cheque_al_cobro": "El IVA de un cheque se acredita cuando el banco refleja su cobro (1 = sí, DEC-25)",
           "banco.dias_aclaracion": "Días hábiles para responder una aclaración de un movimiento bancario",
           "caja.tope_efectivo": "Importe en pesos desde el cual un gasto pagado en efectivo no es deducible",
           "prestamo.efectivo_aviso": "Importe en pesos desde el cual un préstamo recibido en efectivo se informa al SAT",
           "prestamo.dias_aviso": "Días hábiles para presentar el aviso de un préstamo en efectivo",
           # F04FX · dólares
           "valuacion.con_reversion": "La valuación cambiaria de cierre se revierte el día 1 del mes siguiente (1 = sí; 0 = no, DEC-37)",
           # F05 · meta del recorrido de la cifra al soporte (se mide con una persona real)
           "recorrido.meta_clics": "Clics como máximo para llegar de una cifra a su XML o renglón bancario",
           "recorrido.meta_segundos": "Segundos como máximo para llegar de una cifra a su XML o renglón bancario",
           # F06 · doble presentación NIF B-3 (DEC-36)
           "nif_b3_2028.anticipable_desde": "Ejercicio desde el que puede adoptarse anticipadamente la nueva NIF B-3",
           "nif_b3_2028.obligatoria_desde": "Ejercicio desde el que la nueva NIF B-3 es obligatoria",
           # F06A · activos fijos: política contable y papel fiscal (N-16)
           "activos.inicio_depreciacion": "La depreciación empieza el mes de inicio de uso (0) o el mes siguiente (1)",
           "lisr.art34.computo": "Por ciento máximo anual de deducción de equipo de cómputo (art. 34 LISR)",
           "lisr.art34.mobiliario": "Por ciento máximo anual de deducción de mobiliario y equipo de oficina (art. 34 LISR)",
           "lisr.art34.automovil": "Por ciento máximo anual de deducción de automóviles (art. 34 LISR)",
           "lisr.art34.transporte": "Por ciento máximo anual de deducción de camiones y equipo de transporte (art. 34 LISR)",
           "lisr.art34.maquinaria": "Por ciento máximo anual de deducción de maquinaria y equipo (art. 35 LISR)",
           "lisr.art34.edificio": "Por ciento máximo anual de deducción de construcciones (art. 34 LISR)",
           "lisr.art34.otro": "Por ciento máximo anual de deducción de otros activos fijos (art. 34 LISR)",
           "lisr.art36.tope_automovil": "Monto original de la inversión deducible como máximo por automóvil, en pesos (art. 36 LISR)",
           # F07 · cierre e informe D+1
           "cierre.concentracion_aviso": "Por ciento de la cartera en un solo tercero desde el cual el cierre lo informa como aviso",
           "cierre.variacion_aviso": "Por ciento de variación del resultado contra el mes anterior que el cierre informa como aviso",
           "informe.dias_sin_poliza": "Días que un renglón del banco puede estar sin póliza antes de entrar al informe D+1",
           "informe.dias_transito": "Días que una partida en tránsito puede seguir abierta antes de entrar al informe D+1",
           "informe.hora_corte": "Hora del corte de la vista madre y del informe D+1",
           # F08 · agentes de IA: umbrales de la estadística y de la evaluación (se ajustan con el piloto, §13.5)
           "ia.ag04.meses_minimos": "Meses de historia que AG-04 necesita para opinar de una variación",
           "ia.ag04.desviaciones": "Desviaciones estándar desde las que AG-04 informa una variación de balanza",
           "ia.ag04.importe_minimo": "Importe en pesos desde el cual AG-04 informa una variación",
           "ia.ag05.historial_minimo": "Conceptos validados del proveedor que AG-05 necesita para llamar atípica a una cuenta",
           "ia.evaluacion.casos_minimos": "Casos ya dictaminados que necesita la evaluación de un agente para activarlo",
           "ia.evaluacion.acierto_minimo": "Por ciento mínimo de acierto de un agente para activarlo o mantenerlo activo",
           # F11 · reportes
           "reportes.concentracion_aviso": "Por ciento de las ventas o compras del mes en un solo tercero desde el cual el reporte de "
                                           "concentración avisa",
           # F12 · paralelo con CONTPAQi
           "paralelo.cierres_conciliados": "Cierres mensuales conciliados y firmados que exige la transición desde CONTPAQi (DEC-01)"}


def vigente(clave, fecha):
    """El renglón vigente a la fecha, o None."""
    return (Parametro.objects.filter(clave=clave, vigente_desde__lte=fecha).filter(Q(vigente_hasta__isnull=True) | Q(vigente_hasta__gte=fecha))
            .order_by("-vigente_desde").first())


def entero(clave, fecha):
    """Valor entero del parámetro a la fecha; None si no está definido (quien lo usa lo dice en pantalla)."""
    p = vigente(clave, fecha)
    try:
        return int(p.valor) if p is not None else None
    except ValueError:
        return None


def decimal(clave, fecha):
    p = vigente(clave, fecha)
    try:
        return Decimal(p.valor) if p is not None else None
    except InvalidOperation:
        return None


def todos(fecha):
    return [(clave, NOMBRES[clave], vigente(clave, fecha)) for clave in sorted(NOMBRES)]


@transaccion_empresa
def definir(clave, valor, fuente, desde):
    """El contador cambia un parámetro desde una fecha. La vigencia anterior se cierra el día previo; nada se borra."""
    ctx = actual()
    if not puede(ctx.rol, "definir_parametro"):
        raise ErrorCatalogo("PAR-1", "Los parámetros de la empresa los define el contador.")
    valor, fuente = str(valor or "").strip(), str(fuente or "").strip()
    if clave not in NOMBRES:
        raise ErrorCatalogo("PAR-2", f"Parámetro «{clave}» desconocido.")
    if not valor.isdigit() or not fuente:
        raise ErrorCatalogo("PAR-3", "Indica un valor entero y la fuente (contrato, política del despacho, disposición).")
    # Regla 9 · Un parámetro no cambia hacia atrás lo que ya se cerró con el valor anterior.
    cerrado = Periodo.objects.filter(anio_mes__gte=f"{desde:%Y-%m}").exclude(estado="abierto").order_by("anio_mes").first()
    if cerrado is not None:
        raise ErrorCatalogo("PAR-5", f"El periodo {cerrado.anio_mes} ya no está abierto: el valor nuevo rige desde un periodo abierto "
                                     "(lo cerrado se calculó con el valor anterior).")
    anterior = vigente(clave, desde)
    if anterior is not None and anterior.vigente_desde == desde:
        raise ErrorCatalogo("PAR-4", f"Ya hay un valor vigente desde el {desde:%d/%m/%Y}: elige una fecha posterior.")
    if Parametro.objects.filter(clave=clave, vigente_desde__gt=desde).exists():
        raise ErrorCatalogo("PAR-4", "Ya hay un valor con vigencia posterior a esa fecha.")
    if anterior is not None:
        Parametro.objects.filter(clave=clave, vigente_desde=anterior.vigente_desde).update(vigente_hasta=desde - timedelta(days=1))
    Parametro.objects.create(clave=clave, valor=valor, fuente=fuente, vigente_desde=desde, definido_por=ctx.nombre_usuario)
    registrar("PARAMETRO_DEFINIDO", {"clave": clave, "valor": valor, "fuente": fuente, "desde": desde.isoformat(),
                                    "anterior": anterior.valor if anterior else None})
    # Regla 9 · El plazo entra en lo que la persona valida (vencimiento): las propuestas vivas se preparan de nuevo con él.
    from . import preparacion
    preparacion.actualizar_propuestas()
    return vigente(clave, desde)
