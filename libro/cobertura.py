"""F02.2 · Cobertura de CFDI por día y sentido (biblia §5.3, §5.4, B-20): demostrar que no falta ningún comprobante.

Cruza lo que el SAT dice que existe (metadatos) con los XML registrados, por fecha de emisión:

    Sin datos        no se han recibido metadatos del día ni XML.
    Sin movimientos  los metadatos cubren el día y vienen en cero.
    Día inhábil      sábado, domingo o feriado bancario, sin comprobantes; no cuenta como atraso. Para la fecha continua
                     completa hace falta que los metadatos cubran también ese día: una empresa puede facturar en sábado y
                     sin metadatos nadie puede probar que no lo hizo.
    Parcial          hay XML sin metadatos, falta un XML vigente en metadatos, o hay un XML que los metadatos no traen.
    Completo         todo lo vigente en metadatos está registrado.

«Completo» habla de documentos, no de pólizas: lo que falta validar se ve en «Por validar».
Un hueco intermedio sigue visible aunque lleguen días posteriores: la fecha continua completa no lo salta.
"""
import calendar
from dataclasses import dataclass, field
from datetime import date, timedelta

from django.db.models import Count, Max, Min

from despacho import calendario
from despacho.reloj import hoy as hoy_operativo

from .models import CfdiMetadato, CoberturaDia, DocumentoFiscal, DocumentoRecarga, MetadatoCarga, PerfilVigencia

SENTIDOS = ("emitido", "recibido")
NOMBRES = {"sin_datos": "Sin datos", "sin_movimientos": "Sin movimientos", "inhabil": "Día inhábil", "parcial": "Parcial",
           "completo": "Completo", "futuro": "—"}
CUBIERTO = ("completo", "sin_movimientos", "inhabil")          # con metadatos del día, no interrumpen la fecha continua completa
GRAVEDAD = {"parcial": 4, "sin_datos": 3, "completo": 2, "sin_movimientos": 1, "inhabil": 0, "futuro": 0}


@dataclass
class Celda:
    fecha: date
    sentido: str
    estado: str = "sin_datos"
    con_metadatos: bool = False
    esperados: int = 0
    encontrados: int = 0
    cancelados: int = 0
    duplicados: int = 0
    faltan: list = field(default_factory=list)            # metadatos vigentes sin XML
    sobran: list = field(default_factory=list)            # XML que los metadatos del día no traen
    motivo: str = ""

    @property
    def faltantes(self):
        return len(self.faltan)

    @property
    def sin_metadato(self):
        return len(self.sobran)

    @property
    def nombre(self):
        return NOMBRES[self.estado]

    @property
    def hay_algo(self):
        return self.con_metadatos or self.encontrados or self.cancelados

    @property
    def cubierto(self):
        """El día está demostrado: los metadatos lo cubren y todo lo vigente está registrado (o no hubo nada)."""
        return self.con_metadatos and self.estado in CUBIERTO


def _dias(desde, hasta):
    d = desde
    while d <= hasta:
        yield d
        d += timedelta(days=1)


def calcular(desde: date, hasta: date, hoy=None):
    """Cobertura calculada desde metadatos, documentos y calendario. Devuelve {(fecha, sentido): Celda}."""
    hoy = hoy or hoy_operativo()
    feriados = calendario.feriados(desde, hasta)
    celdas = {(d, s): Celda(d, s) for d in _dias(desde, hasta) for s in SENTIDOS}
    # Una carga anulada conserva su archivo y sus renglones, pero su rango ya no cuenta como cobertura.
    for c in MetadatoCarga.objects.filter(desde__lte=hasta, hasta__gte=desde, anulada_en__isnull=True):
        for d in _dias(max(c.desde, desde), min(c.hasta, hasta)):
            celdas[(d, c.sentido)].con_metadatos = True
    docs, propios = {}, {}
    for doc in DocumentoFiscal.objects.filter(fecha_economica__range=(desde, hasta)).only(
            "id", "uuid", "rol", "referencia", "fecha_economica", "estado_sat", "total", "emisor_nombre", "receptor_nombre",
            "emisor_rfc", "receptor_rfc"):
        docs.setdefault((doc.fecha_economica, doc.rol), {})[doc.uuid] = doc
        if doc.emisor_rfc == doc.receptor_rfc:
            # Emitido a sí misma (traslado): el SAT lo lista en emitidos y en recibidos; el XML se registra una vez.
            propios.setdefault(doc.fecha_economica, {})[doc.uuid] = doc
    metas = {}
    for m in CfdiMetadato.objects.filter(dia__range=(desde, hasta)):
        metas.setdefault((m.dia, m.sentido), {})[m.uuid] = m
    recargas = {(r["documento__fecha_economica"], r["documento__rol"]): r["n"] for r in DocumentoRecarga.objects.filter(
        documento__fecha_economica__range=(desde, hasta)).values("documento__fecha_economica", "documento__rol").annotate(n=Count("id"))}

    for (d, s), c in celdas.items():
        del_dia, meta = docs.get((d, s), {}), metas.get((d, s), {})
        espejo = {u: x for u, x in propios.get(d, {}).items() if u in meta and u not in del_dia}
        if espejo:
            del_dia = {**del_dia, **espejo}
        c.duplicados = recargas.get((d, s), 0)
        inhabil = calendario.motivo_inhabil(d, feriados)
        if c.con_metadatos:
            vigentes = {u: m for u, m in meta.items() if m.estatus == "vigente"}
            c.esperados = len(vigentes)
            c.encontrados = sum(u in del_dia for u in vigentes)
            c.cancelados = len(meta) - len(vigentes)
            c.faltan = [m for u, m in vigentes.items() if u not in del_dia]
            c.sobran = [x for u, x in del_dia.items() if u not in meta]
            if c.faltan or c.sobran:
                c.estado = "parcial"
                partes = []
                if c.faltan:
                    partes.append(f"{'falta' if len(c.faltan) == 1 else 'faltan'} {len(c.faltan)} XML vigente{'s' if len(c.faltan) != 1 else ''} en metadatos")
                if c.sobran:
                    partes.append(f"{len(c.sobran)} XML no aparece{'n' if len(c.sobran) != 1 else ''} en los metadatos")
                c.motivo = "; ".join(partes)
            elif not meta and not del_dia:
                c.estado, c.motivo = ("inhabil", inhabil) if inhabil else ("sin_movimientos", "metadatos en cero")
            else:
                c.estado = "completo"
        else:
            c.encontrados = len(del_dia)
            c.cancelados = sum(x.estado_sat == "cancelado" for x in del_dia.values())
            if del_dia:
                c.estado, c.motivo = "parcial", "hay XML pero faltan los metadatos del día: no se puede probar que estén todos"
            elif inhabil:
                c.estado, c.motivo = "inhabil", inhabil
            elif d > hoy:
                c.estado, c.motivo = "futuro", "todavía no corresponde"
            else:
                c.estado, c.motivo = "sin_datos", "no se han recibido metadatos ni XML"
    return celdas


def actualizar(desde: date, hasta: date):
    """Guarda en `cobertura_dia` el resultado del cruce para los días con información. Idempotente."""
    n = 0
    guardados = set(CoberturaDia.objects.filter(fecha__range=(desde, hasta)).values_list("fecha", "sentido"))
    for (d, s), c in calcular(desde, hasta).items():
        if not c.hay_algo and (d, s) not in guardados:
            continue
        if not c.hay_algo:
            c.estado = "sin_datos"                   # el renglón existía (carga anulada): queda sin información, no se borra
        CoberturaDia.objects.update_or_create(
            fecha=d, sentido=s, defaults=dict(estado=c.estado, con_metadatos=c.con_metadatos, esperados=c.esperados, encontrados=c.encontrados,
                                              faltantes=c.faltantes, cancelados=c.cancelados, duplicados=c.duplicados,
                                              sin_metadato=c.sin_metadato))
        n += 1
    return n


def actualizar_dias(dias):
    """Recalcula los días indicados (los que tocó una carga), agrupados en un solo rango."""
    dias = [d for d in dias if d is not None]
    return actualizar(min(dias), max(dias)) if dias else 0


@dataclass
class Dia:
    fecha: date
    emitido: Celda
    recibido: Celda

    @property
    def estado(self):
        return max((self.emitido, self.recibido), key=lambda c: GRAVEDAD[c.estado]).estado

    @property
    def nombre(self):
        return NOMBRES[self.estado]

    @property
    def con_datos(self):
        return self.emitido.hay_algo or self.recibido.hay_algo

    @property
    def distintos(self):
        return self.emitido.estado != self.recibido.estado

    @property
    def faltantes(self):
        return self.emitido.faltantes + self.recibido.faltantes

    @property
    def cancelados(self):
        return self.emitido.cancelados + self.recibido.cancelados

    @property
    def duplicados(self):
        return self.emitido.duplicados + self.recibido.duplicados


def mes(periodo, hoy=None):
    """Todos los días del mes, cada uno con sus dos sentidos: un hueco intermedio se sigue viendo."""
    a, m = int(periodo[:4]), int(periodo[5:7])
    desde, hasta = date(a, m, 1), date(a, m, calendar.monthrange(a, m)[1])
    celdas = calcular(desde, hasta, hoy)
    return [Dia(d, celdas[(d, "emitido")], celdas[(d, "recibido")]) for d in _dias(desde, hasta)]


def inicio_operacion():
    """Primer día que la empresa debe cubrir: el inicio de su contabilidad en el sistema (primera vigencia del perfil).

    La póliza de apertura lleva fecha anterior (trae los saldos con que se recibe la empresa) y no obliga a cubrir ese mes.
    """
    return PerfilVigencia.objects.aggregate(m=Min("vigente_desde"))["m"]


@dataclass
class Avance:
    sentido: str
    esperada: date | None            # D−1 hábil
    continua: date | None            # último día hasta el cual no hay huecos
    hueco: Celda | None              # el primer día que rompe la continuidad
    al_dia: bool


def avance(hoy=None):
    """Fecha esperada (D−1 hábil) y fecha continua completa por sentido (biblia §5.3).

    Se lee de `cobertura_dia` (una consulta), no se recalcula todo el historial en cada pantalla: cada carga actualiza
    sus días y `verificar()` prueba que lo guardado coincide con el origen. Un día sin renglón no tiene metadatos: es hueco.
    """
    hoy = hoy or hoy_operativo()
    inicio, esperada = inicio_operacion(), calendario.habil_anterior(hoy)
    if inicio is None or esperada < inicio:
        return [Avance(s, None, None, None, True) for s in SENTIDOS]
    cubiertos = {s: set() for s in SENTIDOS}
    for fecha, sentido in CoberturaDia.objects.filter(fecha__range=(inicio, esperada), con_metadatos=True,
                                                      estado__in=CUBIERTO).values_list("fecha", "sentido"):
        cubiertos[sentido].add(fecha)
    out = []
    for s in SENTIDOS:
        continua, hueco = None, None
        for d in _dias(inicio, esperada):
            if d not in cubiertos[s]:
                hueco = calcular(d, d, hoy)[(d, s)]          # sólo el día que rompe la continuidad se calcula a detalle
                if hueco.cubierto:                           # lo guardado quedó atrás del origen: se corrige y se sigue
                    actualizar(d, d)
                    continua = d
                    hueco = None
                    continue
                break
            continua = d
        out.append(Avance(s, esperada, continua, hueco, hueco is None))
    return out


def rango_sugerido(hoy=None):
    """Rango que conviene declarar en la siguiente carga de metadatos: del día siguiente a la fecha continua hasta ayer."""
    hoy = hoy or hoy_operativo()
    ayer, inicio = hoy - timedelta(days=1), inicio_operacion()
    if inicio is None or ayer < inicio:
        return None, None
    desde = ayer
    for a in avance(hoy):
        siguiente = (a.continua + timedelta(days=1)) if a.continua else inicio
        desde = min(desde, siguiente)
    return max(desde, ayer - timedelta(days=365)), ayer


def ultimo_dia_con_datos():
    return max(filter(None, [DocumentoFiscal.objects.aggregate(m=Max("fecha_economica"))["m"],
                             MetadatoCarga.objects.filter(anulada_en__isnull=True).aggregate(m=Max("hasta"))["m"]]), default=None)


def verificar(desde: date, hasta: date):
    """Compara `cobertura_dia` con el cálculo desde las tablas de origen. Devuelve las diferencias (vacío = íntegra)."""
    guardado = {(c.fecha, c.sentido): c for c in CoberturaDia.objects.filter(fecha__range=(desde, hasta))}
    difs = []
    for (d, s), c in calcular(desde, hasta).items():
        g = guardado.get((d, s))
        if not c.hay_algo:
            # Un renglón que se quedó sin información (carga anulada) se conserva en ceros y «sin datos».
            if g is not None and (g.estado != "sin_datos" or g.con_metadatos or g.esperados or g.encontrados or g.faltantes
                                  or g.cancelados or g.sin_metadato):
                difs.append((d, s, "renglón guardado sin información de origen"))
            continue
        actual_ = (c.estado, c.con_metadatos, c.esperados, c.encontrados, c.faltantes, c.cancelados, c.duplicados, c.sin_metadato)
        if g is None or (g.estado, g.con_metadatos, g.esperados, g.encontrados, g.faltantes, g.cancelados, g.duplicados, g.sin_metadato) != actual_:
            difs.append((d, s, "sin renglón guardado" if g is None else "el renglón guardado no coincide"))
    return difs
