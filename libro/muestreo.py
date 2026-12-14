"""F14.6 · MA-05 · V-18 · Muestreo semanal del contador: revisar, póliza por póliza, una parte de lo validado.

    elegir(semana)            → la muestra de esa semana ISO (lunes a domingo, por la fecha económica de la póliza; en la rutina
                                D+1 coincide con la semana en que se validó). El porcentaje y el criterio son decisiones del
                                contador (V-18): mientras estén «pendiente», no se elige nada (MUE-PENDIENTE).
    revisar(id, resultado, …) → «sin observación» o «ajuste» (con nota; el ajuste se corrige por el camino que ya existe:
                                contrapartida enlazada desde la póliza). Sólo el contador.
    indicador()               → ajustes por cada 100 pólizas revisadas.

Criterio «ponderado»: peso 1, +2 si el tercero no tenía una póliza validada antes, +2 si AG-05 marcó la propuesta o su cuenta y
+1 si el límite inferior de Wilson es bajo (lectura «débil»). «uniforme»: todas pesan 1. La elección es reproducible: la semilla
es la huella de RFC y semana, y el sorteo ponderado sin reemplazo (Efraimidis–Spirakis) recorre las pólizas en orden de id. La
misma semana y el mismo RFC dan siempre la misma muestra; una vez elegida queda guardada y no cambia.
"""
import hashlib
import math
import random
from datetime import timedelta
from decimal import ROUND_CEILING, Decimal

from django.utils import timezone

from despacho.bitacora import registrar, transaccion_empresa
from despacho.contexto import actual, candado
from despacho.permisos import puede

from . import confianza, parametros
from .models import Muestra, MuestraPoliza, Propuesta, PropuestaIA, SenalPropuesta

RESULTADOS = {"sin_observacion": "Sin observación", "ajuste": "Ajuste"}


class ErrorMuestreo(ValueError):
    def __init__(self, codigo, mensaje):
        super().__init__(f"{codigo} · {mensaje}")
        self.codigo, self.mensaje = codigo, mensaje


def _exigir():
    ctx = actual()
    if not puede(ctx.rol, "revisar_muestra"):
        _negar()
        raise ErrorMuestreo("MUE-PERMISO", "La muestra de lo validado la revisa el contador.")


@transaccion_empresa
def _negar():
    registrar("PERMISO_DENEGADO", {"permiso": "revisar_muestra"})


def semana_de(fecha):
    """(«AAAA-Www», lunes, domingo) de la semana ISO de una fecha."""
    anio, num, _ = fecha.isocalendar()
    lunes = fecha - timedelta(days=fecha.weekday())
    return f"{anio}-W{num:02d}", lunes, lunes + timedelta(days=6)


def semilla(rfc, semana):
    return hashlib.sha256(f"muestreo|{rfc}|{semana}".encode()).hexdigest()


def decisiones(fecha):
    """(porcentaje, criterio) decididos por el contador a esa fecha; MUE-PENDIENTE si falta alguno."""
    porcentaje = parametros.decision("muestreo.porcentaje", fecha)
    criterio = parametros.decision("muestreo.criterio", fecha)
    faltan = [n for n, v in (("porcentaje (muestreo.porcentaje)", porcentaje), ("criterio (muestreo.criterio)", criterio))
              if v == parametros.PENDIENTE]
    if faltan:
        raise ErrorMuestreo("MUE-PENDIENTE", f"El muestreo espera la decisión V-18 del contador: {' y '.join(faltan)}. "
                                             "Defínelos en Parámetros con su fuente.")
    porcentaje = Decimal(porcentaje)
    if not (Decimal("0") < porcentaje <= Decimal("100")):
        raise ErrorMuestreo("MUE-PENDIENTE", "El porcentaje del muestreo debe ser mayor que 0 y hasta 100.")
    return porcentaje, criterio


def universo(desde, hasta):
    """Las pólizas publicadas desde una propuesta validada (una decisión humana) con fecha económica en la semana."""
    return list(Propuesta.objects.filter(estado="validada", poliza__isnull=False, poliza__fecha_economica__range=(desde, hasta),
                                         poliza__contrapartida__isnull=True, poliza__revierte_a__isnull=True)
                .select_related("poliza", "documento").order_by("poliza_id"))


def _pesos(props, criterio):
    from .ficha_agil import tercero_de
    if criterio == "uniforme":
        return [(p, Decimal("1"), []) for p in props]
    marcadas_ag05 = set(SenalPropuesta.objects.filter(propuesta_id__in=[p.id for p in props], agente="AG-05").values_list("propuesta_id", flat=True))
    ag05_docs = set()
    for c in PropuestaIA.objects.filter(agente="AG-05", resultado__in=("mostrada", "determinista"), clave__startswith="AG-05|atipica|").values_list("clave", flat=True):
        partes = c.split("|")
        if len(partes) > 2 and partes[2].isdigit():
            ag05_docs.add(int(partes[2]))
    out = []
    for p in props:
        peso, motivos = Decimal("1"), []
        t = tercero_de(p)
        if t is not None:
            previas = Propuesta.objects.filter(estado="validada", poliza_id__lt=p.poliza_id)
            previas = (previas.filter(documento__tercero_id=t) if p.documento_id else
                       previas.filter(documento__isnull=True, contenido__aplicaciones__contains=[{"tercero_id": t}]))
            if not previas.exists():
                peso += 2
                motivos.append("tercero nuevo")
        if p.id in marcadas_ag05 or (p.documento_id in ag05_docs):
            peso += 2
            motivos.append("marcada por AG-05")
        if p.evidencia_n and confianza.lectura(p.confianza)[0] == "debil":
            peso += 1
            motivos.append("Wilson bajo")
        out.append((p, peso, motivos))
    return out


def sortear(props, criterio, n, semilla_hex):
    """Sorteo ponderado sin reemplazo, reproducible: clave u^(1/peso) con u de un generador sembrado; se toman las n mayores."""
    rng = random.Random(int(semilla_hex, 16))
    claves = []
    for p, peso, motivos in _pesos(props, criterio):
        u = rng.random() or 1e-12
        claves.append((math.log(u) / float(peso), p.poliza_id, p, peso, motivos))
    claves.sort(key=lambda x: (-x[0], x[1]))
    return [(p, peso, motivos) for _, _, p, peso, motivos in claves[:n]]


@transaccion_empresa
def elegir(fecha_en_semana):
    """La muestra de la semana de esa fecha. Si ya existe, la devuelve tal cual (0 efectos)."""
    _exigir()
    ctx = actual()
    semana, lunes, domingo = semana_de(fecha_en_semana)
    candado(f"muestra|{semana}")
    previa = Muestra.objects.filter(semana=semana).first()
    if previa is not None:
        return previa, False
    porcentaje, criterio = decisiones(domingo)
    props = universo(lunes, domingo)
    n = int((Decimal(len(props)) * porcentaje / 100).to_integral_value(rounding=ROUND_CEILING)) if props else 0
    s = semilla(ctx.rfc, semana)
    elegidas = sortear(props, criterio, n, s)
    m = Muestra.objects.create(semana=semana, desde=lunes, hasta=domingo, porcentaje=porcentaje, criterio=criterio, semilla=s,
                               universo=len(props), elegidas=len(elegidas), creada_por=ctx.nombre_usuario, creada_en=timezone.now())
    for p, peso, motivos in sorted(elegidas, key=lambda x: x[0].poliza_id):
        MuestraPoliza.objects.create(muestra=m, poliza_id=p.poliza_id, peso=peso, motivos=motivos)
    registrar("MUESTRA_ELEGIDA", {"muestra": m.id, "semana": semana, "porcentaje": str(porcentaje), "criterio": criterio,
                                  "semilla": s, "universo": len(props), "elegidas": len(elegidas),
                                  "polizas": [p.poliza_id for p, _, _ in elegidas]})
    return m, True


@transaccion_empresa
def revisar(muestra_poliza_id, resultado, nota=""):
    """El contador revisa UNA póliza de la muestra. «Ajuste» exige nota y se corrige con contrapartida desde la póliza."""
    _exigir()
    ctx = actual()
    if resultado not in RESULTADOS:
        raise ErrorMuestreo("MUE-RESULTADO", "El resultado es «sin observación» o «ajuste».")
    nota = " ".join(str(nota or "").split())[:500]
    if resultado == "ajuste" and len(nota) < 10:
        raise ErrorMuestreo("MUE-NOTA", "Un ajuste lleva nota: qué está mal y cómo se corrige (contrapartida enlazada).")
    mp = MuestraPoliza.objects.select_for_update().get(pk=muestra_poliza_id)
    if mp.resultado is not None:
        raise ErrorMuestreo("MUE-REVISADA", f"La póliza {mp.poliza.folio} ya se revisó ({RESULTADOS[mp.resultado].lower()}).")
    MuestraPoliza.objects.filter(pk=mp.pk).update(resultado=resultado, nota=nota, revisada_por=ctx.nombre_usuario, revisada_en=timezone.now())
    registrar("MUESTRA_REVISADA", {"muestra": mp.muestra_id, "poliza": mp.poliza_id, "folio": mp.poliza.folio, "resultado": resultado,
                                   "nota": nota})
    return MuestraPoliza.objects.select_related("poliza").get(pk=mp.pk)


def indicador(muestras=None):
    """Ajustes por cada 100 pólizas revisadas (todas las muestras o las indicadas)."""
    q = MuestraPoliza.objects.exclude(resultado__isnull=True)
    if muestras is not None:
        q = q.filter(muestra__in=muestras)
    revisadas = q.count()
    ajustes = q.filter(resultado="ajuste").count()
    por_100 = (Decimal(100 * ajustes) / revisadas).quantize(Decimal("0.1")) if revisadas else None
    return dict(revisadas=revisadas, ajustes=ajustes, por_100=por_100)


@transaccion_empresa
def detenida(error):
    """La tarea del lunes no eligió nada: queda dicho con su código (por ejemplo, la decisión V-18 pendiente)."""
    registrar("MUESTRA_DETENIDA", {"codigo": error.codigo, "mensaje": error.mensaje})


def semana_anterior(hoy):
    return hoy - timedelta(days=7)


def lista():
    return list(Muestra.objects.prefetch_related("polizas__poliza").order_by("-semana")[:12])

