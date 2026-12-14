"""F14.6 · MA-05 · Señales de IA antes de validar: AG-05 (cuenta atípica) y AG-09 (gasto sin CFDI) sobre UNA propuesta.

    al_nacer(propuesta)   → al nacer o cambiar una propuesta (versión nueva), encola la tarea `senales_propuesta` de esa sola
                            propuesta. Con la IA apagada no encola nada y nada falla.
    al_cambiar_historial(tercero) → al validar una compra, vuelve a encolar las propuestas vivas de ese proveedor (su historial
                            cambió); la clave de la tarea lleva el tamaño del historial, así que repetir no duplica nada.
    analizar(id)          → la tarea: arma el caso de cada agente sobre esa propuesta, lo pasa por el recorrido A28 de
                            `agentes.procesar_caso` (dos llaves, agente no suspendido, presupuesto, verificación en el servidor,
                            registro en `propuesta_ia`) y, si quedó algo que mostrar, deja la marca en `senal_propuesta`.
    de(propuesta)         → las marcas que la ficha muestra, con su explicación verificada.
    marcadas(ids)         → qué propuestas de la cola llevan marca (para subirlas en el orden, sin tocar la exposición ni Wilson).

Una marca pide atención: la ficha marcada nunca se pliega y sube en la cola. No valida, no cambia la propuesta ni su huella y
no cuenta como decisión. Quién la ve sigue la regla de F08 (M30): con el agente en «observación», sólo quien dictamina sus
observaciones (el contador); cuando el agente pasa a «activa» con su evaluación aprobada, también el auxiliar. Con la IA
apagada o el agente suspendido no se ve ni ordena nada.
"""
from collections import Counter
from decimal import Decimal

from django.utils import timezone

from despacho import ia, reloj
from despacho.bitacora import registrar, transaccion_empresa
from despacho.contexto import actual, como_agente
from despacho.permisos import puede

from . import agentes, clasificacion, parametros
from .contabilidad import fm
from .models import ClasificacionLinea, Cuenta, Propuesta, SenalPropuesta

AGENTES_SENAL = ("AG-05", "AG-09")
VIVAS = ("preparada", "en_revision", "devuelta")
CERO = Decimal("0.00")


def disponibles():
    """Los agentes de señal que hoy pueden opinar: IA encendida y agente no suspendido."""
    if not ia.encendida():
        return ()
    return tuple(a for a in AGENTES_SENAL if agentes.modo_de(a) != "suspendido")


def _historial(prop):
    """Cuántas compras validadas tiene el proveedor de la propuesta: lo que AG-05 compara. Parte de la clave de la tarea, para que
    la misma propuesta se mire de nuevo sólo cuando ese historial cambió (repetirla con el mismo historial no hace nada)."""
    doc = prop.documento
    if doc is None or doc.rol != "recibido":
        return 0
    return Propuesta.objects.filter(estado="validada", documento__emisor_rfc=doc.emisor_rfc).count()


def al_nacer(prop):
    """Encola el análisis de una propuesta recién nacida (o de su versión nueva). Sin IA no hay nada que encolar."""
    if prop is None or prop.estado not in VIVAS or not disponibles():
        return None
    from despacho.cola import encolar
    ctx = actual()
    return encolar("senales_propuesta", ctx.rfc, ctx.nombre_usuario, clave_idem=f"senal|{prop.id}|h{_historial(prop)}", periodo=ctx.periodo,
                   propuesta=prop.id)


def al_cambiar_historial(tercero):
    """Validar una compra cambia el historial de su proveedor. Lo que de ese proveedor sigue esperando decisión se vuelve a mirar:
    una propuesta que nació cuando el proveedor aún no tenía historial suficiente (p. ej. la primera semana del mes) recibe su
    marca antes de que alguien la valide, no hasta el análisis después del cierre. Una marca ya puesta no se quita."""
    if tercero is None or not disponibles():
        return 0
    vivas = list(Propuesta.objects.filter(estado__in=VIVAS, documento__tercero=tercero, documento__rol="recibido").select_related("documento"))
    for prop in vivas:
        al_nacer(prop)                               # dentro de un contexto la tarea sale al terminar la transacción
    return len(vivas)


# ═══════════════════════════════════════════════════════════════════════ Los casos de una sola propuesta
def caso_ag05(prop, hoy=None):
    """Conceptos de la compra cuya cuenta propuesta el proveedor nunca había usado, contra lo validado que sigue en pie. Misma
    regla que AG-05 después del cierre (`agentes.casos_ag05`), pero antes de validar. Devuelve una lista de casos."""
    doc = prop.documento
    if doc is None or doc.rol != "recibido":
        return []
    hoy = hoy or reloj.hoy()
    minimo = parametros.entero("ia.ag05.historial_minimo", hoy) or 5
    historial = Counter(ClasificacionLinea.objects.filter(propuesta__in=clasificacion.validadas_en_pie(), cuenta__isnull=False,
                                                          propuesta__documento__emisor_rfc=doc.emisor_rfc)
                        .exclude(propuesta__documento_id=doc.id).values_list("cuenta_id", flat=True))
    n = sum(historial.values())
    if n < minimo:
        return []
    dominante, kd = min(historial.items(), key=lambda x: (-x[1], x[0]))
    if Decimal(kd) / Decimal(n) < clasificacion.N2_PROPORCION:
        return []
    out = []
    nom_dom = Cuenta.objects.get(pk=dominante).nombre
    for l in ClasificacionLinea.objects.filter(propuesta=prop, cuenta__isnull=False).select_related("cuenta").order_by("renglon"):
        if historial.get(l.cuenta_id, 0):
            continue
        citas = [dict(tipo="documento", id=str(doc.id), etiqueta=doc.referencia), dict(tipo="concepto", id=str(l.id), etiqueta=f"concepto {l.renglon + 1}"),
                 dict(tipo="cuenta", id=dominante, etiqueta=f"{dominante} {nom_dom}")]
        texto = (f"{doc.referencia} de {doc.emisor_nombre}: «{agentes._texto(l.descripcion, 80)}» por {fm(l.importe)} se propone a {l.cuenta_id} "
                 f"{l.cuenta.nombre}; {kd} de {n} conceptos validados de ese proveedor fueron a {dominante} {nom_dom}. El asiento cuadra.")
        out.append(agentes.Caso(
            clave=f"AG-05|propuesta|{prop.id}|{l.renglon}",
            datos=dict(concepto=agentes._texto(l.descripcion, 300), clave_prod_serv=l.clave_prod_serv,
                       proveedor=agentes._texto(doc.emisor_nombre, 120), cuenta_usada=dict(cuenta=l.cuenta_id, nombre=l.cuenta.nombre),
                       cuenta_habitual=dict(cuenta=dominante, nombre=nom_dom), conceptos_anteriores=n, a_la_habitual=kd),
            hechos=dict(importe=agentes._s(l.importe)), citas=citas,
            alerta=agentes.ALERTA_INYECCION if agentes.parece_instruccion(l.descripcion) else "",
            determinista=dict(titulo=f"Cuenta atípica: {l.cuenta_id} {l.cuenta.nombre} (lo habitual de {doc.emisor_nombre} es {dominante} {nom_dom})",
                              texto=texto, citas=citas, severidad="media", expuesto=agentes._s(l.importe),
                              accion="Revisar la clasificación antes de validar")))
    return out


def caso_ag09(prop):
    """Una propuesta sin CFDI (banco o caja) que carga gastos o costos: lo dice antes de validar, como AG-09 después."""
    if prop.documento_id is not None:
        return []
    from . import ligas_cfdi
    if ligas_cfdi.cubre_propuesta(prop):                       # F15.3 · ya trae su CFDI ligado (banco o vale)
        return []
    lineas = prop.contenido.get("lineas") or []
    cuentas = {c.codigo: c for c in Cuenta.objects.filter(codigo__in=[l.get("cuenta") for l in lineas if l.get("cuenta")])}
    gasto, nombres = CERO, set()
    for l in lineas:
        c = cuentas.get(l.get("cuenta"))
        if c is None or c.tipo != "resultados" or c.naturaleza != "deudora":
            continue
        try:
            debe = Decimal(str(l.get("debe") or 0))
        except Exception:
            continue
        if debe > 0:
            gasto += debe
            nombres.add(f"{c.codigo} {c.nombre}")
    if gasto <= 0:
        return []
    citas = [dict(tipo="cuenta", id=c.split(" ")[0], etiqueta=c) for c in sorted(nombres)]
    evidencia = agentes._texto(prop.contenido.get("evidencia"), 100) or "ninguna"
    return [agentes.Caso(clave=f"AG-09|propuesta|{prop.id}", usa_modelo=False, hechos=dict(importe=agentes._s(gasto)), citas=citas,
                         determinista=dict(titulo=f"Sin CFDI: {prop.referencia} carga {fm(gasto)} a gastos sin comprobante enlazado",
                                           texto=f"{prop.referencia} carga {fm(gasto)} a {', '.join(sorted(nombres))} y no trae un CFDI. "
                                                 f"Evidencia anotada: «{evidencia}».",
                                           citas=citas, severidad="media", expuesto=agentes._s(gasto),
                                           accion="Confirmar el soporte antes de validar o pedir el CFDI"))]


def analizar(propuesta_id):
    """La tarea de una propuesta: sus casos, el recorrido A28 y la marca. Repetirla no duplica nada (huella de entrada)."""
    prop = Propuesta.objects.select_related("documento").filter(pk=propuesta_id).first()
    if prop is None or prop.estado not in VIVAS:
        return dict(estado="omitida", motivo="La propuesta ya no está viva.")
    agentes_hoy = disponibles()
    if not agentes_hoy:
        return dict(estado="omitida", motivo="IA apagada o agentes suspendidos.")
    with como_agente():
        casos = {"AG-05": caso_ag05(prop) if "AG-05" in agentes_hoy else [], "AG-09": caso_ag09(prop) if "AG-09" in agentes_hoy else []}
    out = Counter()
    for agente, lista in casos.items():
        for caso in lista:
            p = agentes.procesar_caso(agente, caso, disparador="propuesta")
            if p is None:
                continue
            out[f"{agente}:{p.resultado}"] += 1
            if p.resultado in ("mostrada", "determinista"):
                _marcar(prop.id, agente, p.id)
    return dict(estado="analizada", **out)


@transaccion_empresa
def _marcar(propuesta_id, agente, propuesta_ia_id):
    if SenalPropuesta.objects.filter(propuesta_id=propuesta_id, propuesta_ia_id=propuesta_ia_id).exists():
        return
    SenalPropuesta.objects.create(propuesta_id=propuesta_id, agente=agente, propuesta_ia_id=propuesta_ia_id, creada_en=timezone.now())
    registrar("SENAL_PROPUESTA", {"propuesta": propuesta_id, "agente": agente, "propuesta_ia": propuesta_ia_id})


# ═══════════════════════════════════════════════════════════════════════ Lo que se ve
def visibles(rol):
    """Los agentes cuyas marcas ve esta función: activos para todos; en observación, sólo para quien los dictamina."""
    return tuple(a for a in disponibles() if agentes.activo(a) or puede(rol, "decidir_observacion"))


def hay_marca(prop):
    """¿La propuesta trae una marca vigente (IA encendida, agente no suspendido), la vea o no quien la abre? Una ficha marcada
    nunca se pliega."""
    agentes_hoy = disponibles()
    return bool(agentes_hoy) and SenalPropuesta.objects.filter(propuesta_id=prop.id, agente__in=agentes_hoy,
                                                                 propuesta_ia__resultado__in=("mostrada", "determinista")).exists()


def de(prop, rol=None):
    """Las marcas de la ficha que ve esta función: [{agente, titulo, texto, modo, alerta}]. Vacío con la IA apagada."""
    agentes_hoy = visibles(rol if rol is not None else actual().rol)
    if prop is None or not agentes_hoy:
        return []
    out = []
    for s in SenalPropuesta.objects.filter(propuesta_id=prop.id, agente__in=agentes_hoy).select_related("propuesta_ia").order_by("id"):
        p = s.propuesta_ia
        if p.resultado not in ("mostrada", "determinista"):
            continue
        out.append(dict(agente=s.agente, titulo=p.contenido.get("titulo") or "", texto=p.contenido.get("texto") or "",
                        modo=agentes.ESTADOS.get(p.modo, p.modo), alerta=bool(p.alerta), verificada=p.verificada, propuesta_ia=p.id,
                        nombre=agentes.AGENTES[s.agente].nombre))
    return out


def marcadas(ids, rol=None):
    """El subconjunto de propuestas con marca que esta función ve hoy."""
    agentes_hoy = visibles(rol if rol is not None else actual().rol)
    if not agentes_hoy or not ids:
        return set()
    return set(SenalPropuesta.objects.filter(propuesta_id__in=list(ids), agente__in=agentes_hoy,
                                             propuesta_ia__resultado__in=("mostrada", "determinista"))
               .values_list("propuesta_id", flat=True))
