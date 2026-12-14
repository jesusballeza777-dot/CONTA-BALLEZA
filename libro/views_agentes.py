"""F08 · Pantalla de los agentes de IA (M30) y de la consulta en español (M08 · AG-07).

Ninguna vista escribe en el diario: todas llaman a `libro.agentes`, que lee con el rol de sólo lectura, verifica la salida
del modelo antes de mostrarla y deja el registro en `propuesta_ia`. La empresa y el periodo salen de la ruta.
"""
from django.contrib import messages
from django.shortcuts import redirect, render
from django.views.decorators.http import require_POST

from despacho import ia, reloj
from despacho.permisos import puede, requiere

from . import agentes, informe
from .agentes import ErrorAgente
from .contabilidad import nombre_periodo
from .models import IAConsulta
from .views import _base

MENU = dict(m_age="on")


def _permisos(request):
    rol = request.contexto.rol
    return dict(puede_correr=puede(rol, "correr_agentes"), puede_decidir=puede(rol, "decidir_observacion"),
                puede_administrar=puede(rol, "administrar_agentes"), puede_preguntar=puede(rol, "preguntar_ia"))


def comparacion():
    """El informe del día sin IA (el determinista) junto al mismo informe con el comentario de los agentes."""
    inf = informe.ultimo()
    _, huella_hoy = informe.calcular()
    obs = agentes.observaciones()
    return dict(informe=inf, huella_hoy=huella_hoy, igual=inf is not None and inf.hash == huella_hoy, observaciones=obs)


@requiere("ver_agentes")
def inicio(request, rfc, periodo):
    filtro = request.GET.get("agente") if request.GET.get("agente") in agentes.AGENTES else None
    registro = agentes.propuestas(agente=filtro, limite=120)
    # En observación, lo que el agente propone lo ve quien lo dictamina (el contador); los demás sólo ven que corrió.
    decide, activos = puede(request.contexto.rol, "decidir_observacion"), {}
    for p in registro:
        if p.agente not in activos:
            activos[p.agente] = agentes.activo(p.agente)
        p.reservada = not decide and not activos[p.agente]
        p.dictaminable = not agentes.AGENTES[p.agente].en_informe and p.agente != "AG-01"   # las del informe se deciden en su sección
    return render(request, "libro/agentes.html", _base(
        request, ia=ia.estado(), filas=agentes.tablero(), presupuesto=agentes.presupuesto(), registro=registro, filtro=filtro, comparacion=comparacion(),
        consultas=list(IAConsulta.objects.order_by("-id")[:8]), periodo_nombre=nombre_periodo(periodo), hoy=reloj.hoy(),
        **_permisos(request), **MENU))


@requiere("ver_agentes")
@require_POST
def accion(request, rfc, periodo):
    P, que = request.POST, request.POST.get("accion", "")
    agente = P.get("agente", "")
    try:
        if que == "analizar":
            if not ia.encendida():
                messages.warning(request, "La IA está apagada: no corrió ningún agente. El informe determinista no depende de ella.")
            else:
                resumen = agentes.analizar(periodo)
                total = sum(sum(c.values()) for c in resumen.values())
                messages.success(request, f"Análisis de {nombre_periodo(periodo)}: {total} caso(s) revisados por {len(resumen)} agente(s). "
                                          "Son observaciones: nada se contabilizó ni se envió.")
        elif que == "evaluar":
            ev = agentes.evaluar(agente)
            messages.success(request, f"Evaluación de {agente}: {ev.aciertos} acierto(s) en {ev.respondidos} respuesta(s) de {ev.casos} caso(s) "
                                      f"({ev.resultado['acierto']} %). {'Aprobada' if ev.aprobada else 'No alcanza el umbral'}.")
        elif que == "activar":
            agentes.activar(agente)
            messages.success(request, f"{agente} pasa a «sugerencia activa»: quien trabaja la pantalla verá su sugerencia, marcada como tal.")
        elif que == "suspender":
            agentes.suspender(agente, P.get("motivo", ""))
            messages.success(request, f"{agente} suspendido.")
        elif que == "reanudar":
            agentes.reanudar(agente, P.get("motivo", ""))
            messages.success(request, f"{agente} vuelve a «observación».")
        elif que in ("procede", "no_procede"):
            p = agentes.decidir(P.get("propuesta") or 0, que == "procede", P.get("motivo", ""), P.get("asignado_a", ""))
            messages.success(request, (f"Observación aceptada: nace el hallazgo {p.hallazgo_id}." if p.hallazgo_id else "Observación aceptada.")
                             if que == "procede" else "Observación descartada con su motivo: no reaparece sin explicación.")
        else:
            messages.error(request, "Acción desconocida.")
    except ErrorAgente as e:
        messages.error(request, f"{e.codigo} · {e.mensaje}")
    destino = "libro:hallazgos" if P.get("volver") == "hallazgos" else "libro:agentes"
    return redirect(destino, rfc=rfc, periodo=periodo)


@requiere("preguntar_ia")
@require_POST
def preguntar(request, rfc, periodo):
    try:
        c = agentes.preguntar(request.POST.get("pregunta", ""))
        if c is None:
            messages.warning(request, "La consulta en español está apagada. La búsqueda «/» (folio, UUID, importe o RFC) funciona igual.")
    except ErrorAgente as e:
        messages.error(request, f"{e.codigo} · {e.mensaje}")
    return redirect("libro:agentes", rfc=rfc, periodo=periodo)
