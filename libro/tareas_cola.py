"""F13.1 · Las tareas que corren solas, registradas en la cola (`despacho.cola.tarea_empresa`).

Cada tarea corre como una persona con permiso dentro de `contexto_empresa()` y llama `ctx.verificar()` antes de escribir.
Ninguna valida, aprueba, firma, cierra, envía ni aplica un cobro: preparan, cuadran y avisan (regla 1 del prompt maestro).

- `informe_d1`: el informe determinista de las 06:00 (la misma función que usa `manage.py informe_d1`).
- `agentes_d1`: el comentario de los agentes en observación, aparte del informe (RQ-39).
- `procesar_insumo`: clasifica y procesa un insumo del buzón (F13.2) con el importador que ya existe.
- `procesar_buzon`: lo que quedó `recibido` en el buzón de una empresa (la red de seguridad de cada 10 minutos).
- `cartera_semanal` (F14.4, lunes 08:00): la comparación de la última relación del cliente y su borrador de diferencias.
- `seguimiento_rep` (F14.5, días hábiles 1 a 5, 09:00): los seguimientos de REP por tercero y su borrador de recordatorio.
- `muestreo_semanal` (F14.6, lunes 07:00): la muestra del contador de lo validado la semana anterior.
- `expediente_papeles` (F15.7, a solicitud): el ZIP de papeles de trabajo del periodo con su manifiesto de huellas.
"""
from collections import Counter

from despacho import ia
from despacho.cola import encolar, tarea_empresa
from despacho.models import Asignacion, Empresa


# ═══════════════════════════════════════════════════════════════════════ Informe D+1 (compartido con el comando)
def contador_vigente(empresa):
    """El usuario del contador vigente de la empresa, o None (sin contador el informe no se genera)."""
    return next((a.usuario for a in Asignacion.objects.filter(empresa=empresa, rol="contador").select_related("usuario")
                 .order_by("id") if a.vigente()), None)


def generar_informe(ctx):
    from . import informe
    ctx.verificar()
    return informe.generar()


def comentar_agentes(ctx):
    from . import agentes
    ctx.verificar()
    return agentes.analizar(disparador="informe")


@tarea_empresa("informe_d1", cola="general", reintentos=2, atomica=True)
def tarea_informe_d1(ctx, periodo=None):
    inf, nuevo = generar_informe(ctx)
    r = inf.contenido["resumen"]
    return {"fecha": inf.fecha.isoformat(), "version": inf.version, "nuevo": nuevo, "abiertos": r["abiertos"], "altos": r["altos"],
            "hash": inf.hash[:12]}


@tarea_empresa("agentes_d1", cola="ia", reintentos=0)
def tarea_agentes_d1(ctx, periodo=None):
    resumen = comentar_agentes(ctx)
    return dict(sum(resumen.values(), Counter())) if resumen else {}


def programar_informe_d1(fecha):
    """06:00 de un día hábil: encola el informe de cada empresa activa con su contador y, después, el de los agentes.

    La clave de idempotencia es la fecha: la tarea periódica repetida el mismo día no crea otro trabajo."""
    out = {}
    for empresa in Empresa.objects.filter(estado="activa").order_by("rfc"):
        contador = contador_vigente(empresa)
        if contador is None:
            out[empresa.rfc] = "sin contador asignado"
            continue
        t = encolar("informe_d1", empresa.rfc, contador, clave_idem=fecha.isoformat())
        out[empresa.rfc] = t.estado if t else "encolada"
    for empresa in Empresa.objects.filter(estado="activa").order_by("rfc"):
        contador = contador_vigente(empresa)
        if contador is not None and ia.encendida():
            encolar("agentes_d1", empresa.rfc, contador, clave_idem=fecha.isoformat())
    return out


# ═══════════════════════════════════════════════════════════════════════ Buzón (F13.2)
@tarea_empresa("procesar_insumo", cola="buzon", reintentos=2)
def tarea_procesar_insumo(ctx, periodo=None, insumo=None):
    from . import buzon
    ctx.verificar()
    i = buzon.procesar_id(int(insumo))
    return {"insumo": i.id, "estado": i.estado, "codigo": i.codigo, "destino": i.destino}


@tarea_empresa("procesar_buzon", cola="buzon", reintentos=0)
def tarea_procesar_buzon(ctx, periodo=None):
    from . import buzon
    ctx.verificar()
    return buzon.procesar_pendientes()


def programar_buzon(fecha, marca):
    """Cada 10 minutos: el buzón de cada empresa activa con responsable vigente. Sin responsable, la tarea no corre."""
    from . import buzon
    out = {}
    for empresa in Empresa.objects.filter(estado="activa").order_by("rfc"):
        responsable = buzon.responsable_de(empresa)
        if responsable is None:
            out[empresa.rfc] = "sin responsable del buzón"
            continue
        t = encolar("procesar_buzon", empresa.rfc, responsable, clave_idem=f"{fecha.isoformat()}|{int(marca) // 600}")
        out[empresa.rfc] = t.estado if t else "encolada"
    return out


# ═══════════════════════════════════════════════════════════════════════ F14 · Tareas programadas de las P1
@tarea_empresa("cartera_semanal", cola="general", reintentos=1)
def tarea_cartera_semanal(ctx, periodo=None):
    from . import cartera
    ctx.verificar()
    return cartera.comparar_ultimas()


def programar_por_contador(tarea, clave_idem):
    """Encola `tarea` en cada empresa activa con el usuario de su contador vigente (sin contador, no corre)."""
    out = {}
    for empresa in Empresa.objects.filter(estado="activa").order_by("rfc"):
        contador = contador_vigente(empresa)
        if contador is None:
            out[empresa.rfc] = "sin contador asignado"
            continue
        t = encolar(tarea, empresa.rfc, contador, clave_idem=clave_idem)
        out[empresa.rfc] = t.estado if t else "encolada"
    return out


@tarea_empresa("seguimiento_rep", cola="general", reintentos=1)
def tarea_seguimiento_rep(ctx, periodo=None, mes=None):
    """Días hábiles 1 a 5: los REP pendientes del mes anterior por tercero y su borrador de recordatorio. No cambia ningún
    papel fiscal ni cierra un seguimiento: eso lo hacen el REP recibido o el fiscalista."""
    from . import seguimiento_rep
    ctx.verificar()
    segs = seguimiento_rep.actualizar(periodo)
    nuevos = seguimiento_rep.preparar_recordatorios(periodo, mes or periodo)
    return {"seguimientos": len(segs), "vivos": sum(1 for s in segs if s.estado in seguimiento_rep.VIVOS), "borradores": len(nuevos)}


def habil_del_mes(fecha):
    """Qué día hábil del mes es `fecha` (1 el primero); None si no es hábil."""
    from datetime import date
    from despacho.calendario import es_habil
    if not es_habil(fecha):
        return None
    return sum(1 for d in range(1, fecha.day + 1) if es_habil(date(fecha.year, fecha.month, d)))


def programar_seguimiento_rep(fecha):
    """09:00 de los días hábiles 1 a 5: el seguimiento del mes anterior en cada empresa activa, con el usuario de su contador."""
    n = habil_del_mes(fecha)
    if n is None or n > 5:
        return {"omitido": f"{fecha:%d/%m/%Y} no es uno de los primeros cinco días hábiles del mes"}
    from datetime import timedelta
    anterior = (fecha.replace(day=1) - timedelta(days=1)).strftime("%Y-%m")
    out = {}
    for empresa in Empresa.objects.filter(estado="activa").order_by("rfc"):
        contador = contador_vigente(empresa)
        if contador is None:
            out[empresa.rfc] = "sin contador asignado"
            continue
        t = encolar("seguimiento_rep", empresa.rfc, contador, periodo=anterior, clave_idem=fecha.isoformat(), mes=f"{fecha:%Y-%m}")
        out[empresa.rfc] = t.estado if t else "encolada"
    return out



# ═══════════════════════════════════════════════════════════════════════ F14.6 · Señales y muestreo
@tarea_empresa("senales_propuesta", cola="ia", reintentos=1)
def tarea_senales_propuesta(ctx, periodo=None, propuesta=None):
    """AG-05 y AG-09 sobre UNA propuesta recién nacida. Marca; no valida ni cambia la propuesta."""
    from . import senales
    ctx.verificar()
    return senales.analizar(int(propuesta))


@tarea_empresa("muestreo_semanal", cola="general", reintentos=1)
def tarea_muestreo_semanal(ctx, periodo=None, fecha=None):
    """Lunes 07:00: la muestra de la semana anterior, con el usuario del contador. Sin la decisión V-18 no elige nada y lo deja
    dicho en la bitácora con su código (MUE-PENDIENTE); la tarea no falla por eso."""
    from datetime import date
    from . import muestreo
    ctx.verificar()
    from despacho import reloj
    dia = date.fromisoformat(fecha) if fecha else muestreo.semana_anterior(reloj.hoy())
    try:
        m, nueva = muestreo.elegir(dia)
    except muestreo.ErrorMuestreo as e:
        muestreo.detenida(e)
        return {"codigo": e.codigo, "mensaje": e.mensaje}
    return {"semana": m.semana, "nueva": nueva, "universo": m.universo, "elegidas": m.elegidas}


def programar_muestreo(fecha):
    """Lunes 07:00: la muestra de la semana anterior en cada empresa activa, con el usuario de su contador."""
    from datetime import timedelta
    anterior = fecha - timedelta(days=7)
    out = {}
    for empresa in Empresa.objects.filter(estado="activa").order_by("rfc"):
        contador = contador_vigente(empresa)
        if contador is None:
            out[empresa.rfc] = "sin contador asignado"
            continue
        t = encolar("muestreo_semanal", empresa.rfc, contador, clave_idem=f"{anterior:%G-W%V}", fecha=anterior.isoformat())
        out[empresa.rfc] = t.estado if t else "encolada"
    return out


# ═══════════════════════════════════════════════════════════════════════ F15.7 · Expediente de papeles de trabajo
@tarea_empresa("expediente_papeles", cola="general", reintentos=0)
def tarea_expediente_papeles(ctx, periodo=None, expediente=None):
    """El ZIP de papeles de trabajo que pidió una persona (con su usuario): queda «listo» con su huella o «error» con su motivo."""
    from . import papeles
    ctx.verificar()
    e = papeles.generar(int(expediente))
    return {"expediente": e.id, "estado": e.estado, "huella": (e.huella or "")[:12], "error": e.error[:120]} if e else {}
