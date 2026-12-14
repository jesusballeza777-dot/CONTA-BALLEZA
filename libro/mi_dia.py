"""F15.10 · MA-22 · «Mi día»: lo pendiente y lo vencido de una persona en UNA empresa.

La vista del despacho (`/despacho/mi-dia/`) llama a `de_la_empresa()` una vez por cada empresa asignada, cada vez dentro de
`contexto_empresa()` de esa empresa (su esquema y su rol de base de datos), como la vista madre. Nunca se consultan dos
empresas en una misma consulta: lo que sale de aquí son cuentas y la ruta `/e/<RFC>/<AAAA-MM>/…` donde se atiende cada cosa.

Qué cuenta (sólo lo que la función de la persona puede atender, por sus permisos):
  · Bandeja: propuestas vivas que esa persona puede ver, por periodo. Vencida = de antes del día hábil anterior (rutina D+1).
  · Aclaraciones: el contador, las que esperan su respuesta; el auxiliar, las respuestas que ya le llegaron y siguen sin atender.
  · Buzón: insumos en espera de una persona. Vencido = recibido antes del día hábil anterior.
  · Seguimientos de REP: abiertos, solicitados o en disputa. Vencido = de un periodo anterior al de la fecha operativa.
  · Muestra del contador (V-18): pólizas de la muestra sin revisar. Vencida = de una semana que terminó hace más de siete días.
Sólo lee.
"""
from datetime import timedelta

from django.db.models import Exists, OuterRef
from django.urls import reverse
from django.utils import timezone

from despacho import calendario, reloj
from despacho.contexto import actual
from despacho.permisos import puede

from .contabilidad import PROPUESTAS_VIVAS
from .models import Aclaracion, Insumo, MuestraPoliza, Periodo, Propuesta, SeguimientoRep

REP_ABIERTOS = ("abierto", "solicitado", "en_disputa")


def periodo_de_trabajo(hoy):
    """El periodo de la fecha operativa si existe; si no, el último abierto o el último que haya."""
    actual_ = hoy.strftime("%Y-%m")
    p = (Periodo.objects.filter(anio_mes=actual_).first() or Periodo.objects.filter(estado="abierto").order_by("-anio_mes").first()
         or Periodo.objects.order_by("-anio_mes").first())
    return p.anio_mes if p else actual_


def _dia(momento):
    """El día en la hora de Monterrey: `.date()` de un momento guardado en UTC movía a otro día lo de la noche (auditoría F13–F16)."""
    return timezone.localtime(momento).date() if timezone.is_aware(momento) else momento.date()


def _tarea(clave, titulo, pendientes, vencidos, url, detalle=""):
    return dict(clave=clave, titulo=titulo, pendientes=pendientes, vencidos=vencidos, url=url, detalle=detalle)


def de_la_empresa(hoy=None):
    """Las tareas de la persona en la empresa del contexto: [{clave, titulo, pendientes, vencidos, url, detalle}]."""
    ctx = actual()
    rol, rfc = ctx.rol, ctx.empresa.rfc
    hoy = hoy or reloj.hoy()
    limite = calendario.habil_anterior(hoy)                       # D−1: lo de antes ya va tarde
    trabajo = periodo_de_trabajo(hoy)
    tareas = []

    if puede(rol, "contabilizar"):
        estados = PROPUESTAS_VIVAS if puede(rol, "responder_aclaracion") else ("preparada", "devuelta")
        por_periodo = {}
        for fecha in Propuesta.objects.filter(estado__in=estados).values_list("fecha", flat=True):
            per = fecha.strftime("%Y-%m")
            n, v = por_periodo.get(per, (0, 0))
            por_periodo[per] = (n + 1, v + (1 if fecha < limite else 0))
        for per in sorted(por_periodo):
            n, v = por_periodo[per]
            tareas.append(_tarea(f"bandeja_{per}", f"Por validar · {per}", n, v, reverse("libro:bandeja", args=[rfc, per]),
                                 "Propuestas que esperan tu decisión, una por una."))

    if puede(rol, "responder_aclaracion"):
        abiertas = list(Aclaracion.objects.filter(respondida_en__isnull=True).values_list("pedida_en", "propuesta__fecha"))
        if abiertas:
            per = min(f for _, f in abiertas).strftime("%Y-%m")
            tareas.append(_tarea("aclaraciones", "Aclaraciones por responder", len(abiertas),
                                 sum(1 for p, _ in abiertas if _dia(p) < limite),
                                 reverse("libro:bandeja", args=[rfc, per]) + "?estado=aclaracion", "Dudas del auxiliar sobre una propuesta."))
    elif puede(rol, "pedir_aclaracion"):
        devuelta = Propuesta.objects.filter(evento_tipo=OuterRef("evento_tipo"), evento_origen=OuterRef("evento_origen"), estado="devuelta")
        respondidas = list(Aclaracion.objects.filter(pedida_por=ctx.nombre_usuario, respondida_en__isnull=False)
                           .filter(Exists(devuelta)).values_list("respondida_en", "propuesta__fecha"))
        if respondidas:
            per = min(f for _, f in respondidas).strftime("%Y-%m")
            tareas.append(_tarea("aclaraciones", "Aclaraciones respondidas por atender", len(respondidas),
                                 sum(1 for r, _ in respondidas if _dia(r) < limite),
                                 reverse("libro:bandeja", args=[rfc, per]) + "?estado=aclaracion", "El contador ya respondió: la propuesta volvió a ti."))

    if puede(rol, "usar_buzon"):
        espera = list(Insumo.objects.filter(estado="en_espera").values_list("recibido_en", flat=True))
        if espera:
            tareas.append(_tarea("buzon", "Insumos en espera", len(espera), sum(1 for r in espera if _dia(r) < limite),
                                 reverse("libro:buzon", args=[rfc, trabajo]), "Archivos que esperan el tipo o un dato de una persona."))

    if puede(rol, "seguir_rep") or puede(rol, "cerrar_seguimiento_rep"):
        abiertos = list(SeguimientoRep.objects.filter(estado__in=REP_ABIERTOS).values_list("periodo", flat=True))
        if abiertos:
            tareas.append(_tarea("rep", "Seguimientos de REP", len(abiertos), sum(1 for p in abiertos if p < hoy.strftime("%Y-%m")),
                                 reverse("libro:seguimientos_rep", args=[rfc, trabajo]), "Complementos de pago que faltan, por tercero."))

    if puede(rol, "revisar_muestra"):
        sin_revisar = list(MuestraPoliza.objects.filter(resultado__isnull=True).values_list("muestra__hasta", flat=True))
        if sin_revisar:
            tareas.append(_tarea("muestra", "Muestra semanal por revisar", len(sin_revisar),
                                 sum(1 for h in sin_revisar if h < hoy - timedelta(days=7)),
                                 reverse("libro:muestreo", args=[rfc, trabajo]), "Pólizas validadas elegidas para tu revisión (V-18)."))

    return [t for t in tareas if t["pendientes"]]


__all__ = ["de_la_empresa", "periodo_de_trabajo"]
