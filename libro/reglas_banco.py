"""F15.2 · MA-06 · Reglas de identificación bancaria y traspasos entre cuentas propias.

Una regla dice qué es un movimiento por el concepto que pone el banco: «COMISION MANEJO DE CUENTA» → comisión a 601-20;
«IVA COMISION» → comisión a 118 (IVA acreditable pagado); «RETIRO EFECTIVO FONDO FIJO» → fondeo de la caja. Ciclo de F03:

    proponer(...)          → borrador (auxiliar o contador; o AG-12 en modo «regla_banco», que el contador revisa)
    aprobar(regla)         → aprobada vN (sólo el contador); la versión anterior queda «reemplazada»
    suspender / descartar  → la regla deja de proponer (con motivo)

Al importar un corte (y al aprobar una regla) cada movimiento sin layout que cumple UNA regla aprobada recibe su layout
confirmado por esa regla y nace con su propuesta. Validar sigue siendo una decisión por póliza: aquí nada se publica.

El patrón es el INICIO del concepto normalizado (sin acentos, en mayúsculas), por palabras completas: «COMISION» captura
«COMISION MANEJO DE CUENTA» pero no «IVA COMISION MANEJO DE CUENTA» ni «COMISIONES»; las palabras con números (folios,
referencias) no estorban. Si dos reglas aplican, gana el patrón más largo; un empate con destinos distintos no propone nada.

Traspasos: un cargo en una cuenta propia y un abono en otra por el mismo importe, con fecha a ±1 día hábil, emparejados de
forma única en ambos sentidos, se identifican como las dos piernas de un traspaso (clave TR-AUTO-…): una sola propuesta.
"""
import re
import unicodedata
from collections import defaultdict
from dataclasses import dataclass

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from despacho import calendario
from despacho.bitacora import registrar, transaccion_empresa
from despacho.contexto import actual, candado
from despacho.permisos import puede

from .models import (Cuenta, CuentaBancaria, CuentaFuncion, FondoCaja, LayoutVersion, MovimientoBancario, PartidaTransito, Periodo,
                     ReglaBanco)

NATURALEZAS = {"comision": "Comisión bancaria (o su IVA)", "otro": "Otro, por cuenta", "fondeo": "Fondeo de caja chica",
               "reposicion": "Reposición de caja chica"}
SENTIDOS = {"cargo": "Cargo (sale dinero)", "abono": "Abono (entra dinero)"}
PATRON_MIN = 4
REPETICIONES_AG12 = 3                  # F15.2: un concepto sin regla que se repite 3 o más veces en el mes
MAX_CUENTAS_AG12 = 80


class ErrorRegla(ValueError):
    def __init__(self, codigo, mensaje):
        super().__init__(f"{codigo} · {mensaje}")
        self.codigo, self.mensaje = codigo, mensaje


def _exigir(permiso, mensaje):
    if not puede(actual().rol, permiso):
        raise ErrorRegla("RB-PERMISO", mensaje)


def normalizar(texto):
    """Sin acentos, en mayúsculas, sólo letras y dígitos separados por un espacio."""
    t = unicodedata.normalize("NFKD", str(texto or "")).encode("ascii", "ignore").decode().upper()
    return " ".join(re.sub(r"[^A-Z0-9]+", " ", t).split())


def coincide(patron, descripcion):
    """El concepto EMPIEZA con el patrón, por palabras completas («COMISION…» no es «IVA COMISION…» ni «COMISIONES»). Se mira el
    concepto tal cual y sin las palabras con números (un folio o una referencia al inicio no lo impiden)."""
    return any(f"{t} ".startswith(f"{patron} ") for t in (normalizar(descripcion), _familia(descripcion)))


def _familia(descripcion):
    """El concepto sin números (folios, referencias, terminaciones): lo que se repite cada mes."""
    return " ".join(p for p in normalizar(descripcion).split() if not any(c.isdigit() for c in p))


def sentido_de(m):
    return "abono" if m.es_abono else "cargo"


# ══════════════════════════════════════════════════════════════════════════════ Destino de una regla
def destino(regla):
    """(naturaleza del layout, cuenta del desglose) que la regla confirma."""
    if regla.naturaleza in ("fondeo", "reposicion"):
        return "caja", regla.fondo.cuenta_id
    return regla.naturaleza, regla.cuenta_id


def _destino_de_layout(lay):
    filas = list(lay.aplicaciones.all())
    if lay.naturaleza in ("comision", "otro", "caja") and len(filas) == 1 and filas[0].cuenta_id:
        return lay.naturaleza, filas[0].cuenta_id
    return lay.naturaleza, None


def _validar_destino(naturaleza, cuenta, fondo):
    if naturaleza not in NATURALEZAS:
        raise ErrorRegla("RB-DATOS", "Naturaleza no admitida: comisión, otro por cuenta, fondeo o reposición de caja.")
    if naturaleza in ("fondeo", "reposicion"):
        if fondo is None:
            raise ErrorRegla("RB-DATOS", "El fondeo y la reposición de caja nombran su fondo fijo.")
        return None, fondo
    cta = cuenta if isinstance(cuenta, Cuenta) else Cuenta.objects.filter(codigo=str(cuenta or "").strip()).first()
    if cta is None or not cta.afectable or cta.estado != "activa":
        raise ErrorRegla("RB-CUENTA", f"La cuenta {cuenta or '—'} no existe o no es afectable.")
    if CuentaBancaria.objects.filter(cuenta_id=cta.codigo).exists():
        raise ErrorRegla("RB-CUENTA", f"{cta.codigo} es una cuenta bancaria: un traspaso se identifica como traspaso, no con una regla.")
    if FondoCaja.objects.filter(cuenta_id=cta.codigo).exists():
        raise ErrorRegla("RB-CUENTA", f"{cta.codigo} es la caja chica: usa «fondeo» o «reposición» con su fondo (DEC-34).")
    return cta, None


def _ganadora(m, reglas):
    """(regla, None) si una regla aprobada aplica al movimiento; (None, motivo) si hay empate con destinos distintos; (None, None)."""
    sentido = sentido_de(m)
    candidatas = [r for r in reglas if r.sentido == sentido and (r.cuenta_bancaria_id is None or r.cuenta_bancaria_id == m.cuenta_bancaria_id)
                  and coincide(r.patron, m.descripcion)]
    if not candidatas:
        return None, None
    largo = max(len(r.patron) for r in candidatas)
    mejores = [r for r in candidatas if len(r.patron) == largo]
    # La regla de una cuenta bancaria precisa gana a la general con el mismo patrón.
    if any(r.cuenta_bancaria_id for r in mejores):
        mejores = [r for r in mejores if r.cuenta_bancaria_id]
    if len({destino(r) for r in mejores}) > 1:
        return None, "Reglas en empate con destinos distintos: " + ", ".join(f"{r.clave} v{r.version}" for r in mejores)
    return mejores[0], None


def aprobadas():
    return list(ReglaBanco.objects.filter(estado="aprobada").select_related("fondo", "cuenta"))


def capturados(regla, desde=None):
    """Movimientos ya identificados de otra forma que esta regla (guardada o no) ganaría: así no se aprueba (F15.2)."""
    otras = [r for r in aprobadas() if r.clave != regla.clave]
    meta = destino(regla)
    qs = MovimientoBancario.objects.select_related("cuenta_bancaria")
    qs = qs.filter(abono__gt=0) if regla.sentido == "abono" else qs.filter(cargo__gt=0)
    if regla.cuenta_bancaria_id:
        qs = qs.filter(cuenta_bancaria_id=regla.cuenta_bancaria_id)
    if desde:
        qs = qs.filter(fecha_op__gte=desde)
    fuera = []
    for m in qs.iterator():
        if not coincide(regla.patron, m.descripcion):
            continue
        lay = LayoutVersion.objects.filter(mov_id=m.mov_id, estado="confirmado").order_by("-version").first()
        if lay is None:
            continue
        gana, _ = _ganadora(m, otras + [regla])
        if gana is regla and _destino_de_layout(lay) != meta:
            fuera.append(m.mov_id)
    return fuera


# ══════════════════════════════════════════════════════════════════════════════ Ciclo de vida
def _siguiente_clave():
    n = 0
    for c in ReglaBanco.objects.values_list("clave", flat=True).distinct():
        try:
            n = max(n, int(c.split("-")[1]))
        except (IndexError, ValueError):
            pass
    return f"RB-{n + 1:04d}"


@transaccion_empresa
def proponer(patron, sentido, naturaleza, *, evidencia, cuenta=None, fondo=None, cuenta_bancaria=None, clave=None, propuesta_ia=None):
    """Una regla en borrador (o la versión siguiente de `clave`). No propone nada hasta que el contador la aprueba."""
    ctx = actual()
    _exigir("identificar_banco", "Tu función consulta: las reglas bancarias las propone el auxiliar o el contador.")
    candado("regla_banco")
    patron = normalizar(patron)
    evidencia = " ".join(str(evidencia or "").split())
    if len(patron) < PATRON_MIN or not re.search(r"[A-Z]", patron):
        raise ErrorRegla("RB-PATRON", f"El patrón necesita al menos {PATRON_MIN} caracteres y una letra: «{patron[:40]}».")
    if sentido not in SENTIDOS:
        raise ErrorRegla("RB-DATOS", "El sentido es cargo o abono.")
    if naturaleza in ("comision", "fondeo", "reposicion") and sentido != "cargo":
        raise ErrorRegla("RB-DATOS", f"«{NATURALEZAS.get(naturaleza, naturaleza)}» es un cargo del banco.")
    if len(evidencia) < 5:
        raise ErrorRegla("RB-DATOS", "La regla lleva su evidencia: de dónde sale (estado de cuenta, contrato, CFDI del banco).")
    cta, fondo = _validar_destino(naturaleza, cuenta, fondo)
    cb = cuenta_bancaria if cuenta_bancaria is None or isinstance(cuenta_bancaria, CuentaBancaria) else \
        CuentaBancaria.objects.filter(pk=cuenta_bancaria).first()
    if cuenta_bancaria is not None and cb is None:
        raise ErrorRegla("RB-DATOS", "La cuenta bancaria de la regla no existe en esta empresa.")
    if clave:
        previa = ReglaBanco.objects.filter(clave=clave).order_by("-version").first()
        if previa is None:
            raise ErrorRegla("RB-DATOS", f"No existe la regla {clave}.")
        if ReglaBanco.objects.filter(clave=clave, estado="borrador").exists():
            raise ErrorRegla("RB-BORRADOR", f"{clave} ya tiene una versión en borrador: decide esa primero.")
        version = previa.version + 1
    else:
        # La misma regla (patrón, sentido, naturaleza y cuenta bancaria) ya propuesta o vigente no nace otra vez: AG-12 la
        # volvía a sugerir con cada corrida y el contador veía borradores repetidos (auditoría F13–F16).
        igual = ReglaBanco.objects.filter(patron=patron, sentido=sentido, naturaleza=naturaleza, cuenta_bancaria=cb,
                                          estado__in=("borrador", "aprobada")).order_by("-id").first()
        if igual is not None:
            raise ErrorRegla("RB-DUPLICADA", f"{igual.clave} v{igual.version} ya es esa regla ({igual.estado}).")
        clave, version = _siguiente_clave(), 1
    r = ReglaBanco.objects.create(clave=clave, version=version, patron=patron, sentido=sentido, naturaleza=naturaleza,
                                  cuenta=cta, fondo=fondo, cuenta_bancaria=cb, estado="borrador", evidencia=evidencia[:500],
                                  origen="AG-12" if propuesta_ia is not None else "despacho", propuesta_ia=propuesta_ia,
                                  propuesta_por=ctx.nombre_usuario)
    registrar("REGLA_BANCO_PROPUESTA", {"regla": r.id, "clave": clave, "version": version, "patron": patron, "sentido": sentido,
                                        "naturaleza": naturaleza, "cuenta": cta.codigo if cta else None, "fondo": fondo.clave if fondo else None,
                                        "origen": r.origen, "propuesta_ia": propuesta_ia.id if propuesta_ia is not None else None})
    return r


@transaccion_empresa
def aprobar(regla):
    """El contador aprueba la regla. Antes se comprueba que no capture movimientos ya identificados de otra forma y que no
    empate con otra aprobada; la anterior de la misma clave queda reemplazada. Después se aplica a lo que está sin layout."""
    ctx = actual()
    _exigir("aprobar_regla", "Las reglas bancarias las aprueba el contador.")
    candado("regla_banco")
    regla = ReglaBanco.objects.select_for_update(of=("self",)).select_related("fondo", "cuenta").get(pk=regla.pk)
    if regla.estado != "borrador":
        raise ErrorRegla("RB-ESTADO", f"{regla.clave} v{regla.version} está «{regla.estado}»: sólo se aprueba un borrador.")
    _validar_destino(regla.naturaleza, regla.cuenta_id, regla.fondo)
    fuera = capturados(regla)
    if fuera:
        raise ErrorRegla("RB-CAPTURA", f"«{regla.patron}» capturaría {len(fuera)} movimiento(s) ya identificados de otra forma "
                                       f"({', '.join(fuera[:6])}{'…' if len(fuera) > 6 else ''}): afina el patrón.")
    for otra in aprobadas():
        if (otra.clave != regla.clave and otra.patron == regla.patron and otra.sentido == regla.sentido
                and otra.cuenta_bancaria_id == regla.cuenta_bancaria_id and destino(otra) != destino(regla)):
            raise ErrorRegla("RB-AMBIGUA", f"{otra.clave} v{otra.version} ya usa «{regla.patron}» con otro destino: suspende una de las dos.")
    ahora = timezone.now()
    ReglaBanco.objects.filter(clave=regla.clave, estado="aprobada").update(estado="reemplazada", cerrada_por=ctx.nombre_usuario, cerrada_en=ahora,
                                                                           motivo=f"Reemplazada por v{regla.version}")
    ReglaBanco.objects.filter(pk=regla.pk).update(estado="aprobada", aprobada_por=ctx.nombre_usuario, aprobada_en=ahora)
    regla.refresh_from_db()
    registrar("REGLA_BANCO_APROBADA", {"regla": regla.id, "clave": regla.clave, "version": regla.version, "patron": regla.patron})
    return regla, aplicar()


@transaccion_empresa
def suspender(regla, motivo):
    """Deja de proponer. Lo que ya identificó sigue con su propuesta por validar, una por una (se listan para revisarlas)."""
    ctx = actual()
    _exigir("aprobar_regla", "Las reglas bancarias las decide el contador.")
    motivo = " ".join(str(motivo or "").split())
    if len(motivo) < 10:
        raise ErrorRegla("RB-MOTIVO", "Escribe el motivo (al menos 10 caracteres).")
    regla = ReglaBanco.objects.select_for_update().get(pk=regla.pk)
    if regla.estado != "aprobada":
        raise ErrorRegla("RB-ESTADO", f"{regla.clave} v{regla.version} no está aprobada.")
    ReglaBanco.objects.filter(pk=regla.pk).update(estado="suspendida", cerrada_por=ctx.nombre_usuario, cerrada_en=timezone.now(),
                                                  motivo=motivo[:500])
    vivos = identificados_por(regla, solo_sin_validar=True)
    registrar("REGLA_BANCO_SUSPENDIDA", {"regla": regla.id, "clave": regla.clave, "version": regla.version, "motivo": motivo[:200],
                                         "por_revisar": vivos[:50]})
    return vivos


@transaccion_empresa
def descartar(regla, motivo):
    ctx = actual()
    regla = ReglaBanco.objects.select_for_update().get(pk=regla.pk)
    if not (puede(ctx.rol, "aprobar_regla") or (regla.propuesta_por == ctx.nombre_usuario and puede(ctx.rol, "identificar_banco"))):
        raise ErrorRegla("RB-PERMISO", "Un borrador lo descarta quien lo propuso o el contador.")
    motivo = " ".join(str(motivo or "").split())
    if len(motivo) < 10:
        raise ErrorRegla("RB-MOTIVO", "Escribe el motivo (al menos 10 caracteres).")
    if regla.estado != "borrador":
        raise ErrorRegla("RB-ESTADO", f"{regla.clave} v{regla.version} no está en borrador.")
    ReglaBanco.objects.filter(pk=regla.pk).update(estado="descartada", cerrada_por=ctx.nombre_usuario, cerrada_en=timezone.now(),
                                                  motivo=motivo[:500])
    registrar("REGLA_BANCO_DESCARTADA", {"regla": regla.id, "clave": regla.clave, "version": regla.version, "motivo": motivo[:200]})


def preparo_de(regla):
    return f"regla {regla.clave} v{regla.version}"


def identificados_por(regla, solo_sin_validar=False):
    from .bancos import _propuesta_viva
    movs = []
    for lay in LayoutVersion.objects.filter(estado="confirmado", preparo=preparo_de(regla)).order_by("mov_id"):
        if solo_sin_validar:
            p = _propuesta_viva(lay.mov_id, lay)
            if p is None or p.estado == "validada":
                continue
        movs.append(lay.mov_id)
    return movs


# ══════════════════════════════════════════════════════════════════════════════ Aplicación
def _periodo_abierto(fecha, cache):
    am = fecha.strftime("%Y-%m")
    if am not in cache:
        cache[am] = Periodo.objects.filter(anio_mes=am).values_list("estado", flat=True).first()
    return cache[am] == "abierto"


def pendientes(movimientos=None):
    """Movimientos del banco sin layout confirmado, sin póliza, sin partida en tránsito ligada y en un periodo abierto."""
    from .bancos import en_libros, hecho_de
    qs = movimientos if movimientos is not None else MovimientoBancario.objects.select_related("cuenta_bancaria").order_by("fecha_op", "id")
    con_layout = set(LayoutVersion.objects.filter(estado="confirmado").values_list("mov_id", flat=True))
    ligados = set(PartidaTransito.objects.filter(movimiento__isnull=False).values_list("movimiento_id", flat=True))
    cache, out = {}, []
    for m in qs:
        if m.mov_id in con_layout or m.id in ligados or m.cuenta_bancaria.tipo != "banco":
            continue
        if not _periodo_abierto(m.fecha_op, cache) or en_libros(hecho_de(m)):
            continue
        out.append(m)
    return out


@dataclass
class Aplicado:
    mov_id: str
    resultado: str                   # propuesta | rechazo | empate | traspaso
    regla: str = ""
    mensaje: str = ""


def _intentar(m, regla):
    from . import caja
    from .bancos import ErrorBanco, identificar
    evidencia = (f"Regla bancaria {regla.clave} v{regla.version} «{regla.patron}», aprobada por {regla.aprobada_por}: {regla.evidencia}")[:480]
    try:
        with transaction.atomic():
            if regla.naturaleza == "fondeo":
                r = caja.fondear(regla.fondo, m, evidencia, preparo=preparo_de(regla))
            elif regla.naturaleza == "reposicion":
                r = caja.reponer(regla.fondo, m, evidencia, preparo=preparo_de(regla))
            else:
                r = identificar(m, regla.naturaleza, desglose=[(regla.cuenta_id, m.importe, m.descripcion[:80])], evidencia=evidencia,
                                preparo=preparo_de(regla))
        return Aplicado(m.mov_id, "propuesta", f"{regla.clave} v{regla.version}", r.aviso or "")
    except ErrorBanco as e:
        return Aplicado(m.mov_id, "rechazo", f"{regla.clave} v{regla.version}", f"{e.codigo} · {e.mensaje}")


def aplicar(movimientos=None):
    """Cada movimiento pendiente que cumple una regla aprobada recibe su layout y su propuesta. Lo que una regla no puede
    identificar (p. ej. una reposición sin vales validados) se queda como estaba, con su motivo. Devuelve [Aplicado]."""
    if not puede(actual().rol, "identificar_banco"):
        return []
    reglas = aprobadas()
    hechos = []
    for m in pendientes(movimientos):
        regla, empate = _ganadora(m, reglas) if reglas else (None, None)
        if empate:
            hechos.append(Aplicado(m.mov_id, "empate", "", empate))
        elif regla is not None:
            hechos.append(_intentar(m, regla))
    hechos += traspasos(movimientos)
    if hechos:
        registrar("REGLAS_BANCO_APLICADAS", {"movimientos": [vars(h) for h in hechos[:200]], "total": len(hechos)})
    return hechos


def al_importar(corte):
    """Al terminar la importación de un corte: reglas y traspasos sobre lo que el corte trajo. Lo que falle no detiene la carga."""
    movs = list(MovimientoBancario.objects.filter(corte=corte).select_related("cuenta_bancaria").order_by("fecha_op", "id"))
    try:
        with transaction.atomic():
            return aplicar(movs)
    except Exception as e:                                    # la carga del banco no depende de una regla
        registrar("REGLAS_BANCO_FALLO", {"corte": corte.id, "error": f"{type(e).__name__}: {str(e)[:300]}"})
        return []


# ══════════════════════════════════════════════════════════════════════════════ Traspasos entre cuentas propias
def _ventana(fecha):
    return calendario.habil_anterior(fecha), calendario.habil_siguiente(fecha)


def traspasos(movimientos=None):
    """Cargo en una cuenta propia y abono en otra por el mismo importe a ±1 día hábil, únicos en ambos sentidos → traspaso."""
    from .bancos import ErrorBanco, identificar
    base = pendientes(movimientos)
    if not base:
        return []
    # La otra pierna puede venir de un corte anterior de otra cuenta: se buscan sólo los importes que interesan.
    importes = {m.importe for m in base}
    universo = pendientes(MovimientoBancario.objects.filter(Q(cargo__in=importes) | Q(abono__in=importes))
                          .select_related("cuenta_bancaria").order_by("fecha_op", "id"))
    por_importe = defaultdict(list)
    for m in universo:
        por_importe[(m.importe, m.cuenta_bancaria.moneda)].append(m)

    def candidatos(m):
        ini, fin = _ventana(m.fecha_op)
        return [o for o in por_importe[(m.importe, m.cuenta_bancaria.moneda)]
                if o.cuenta_bancaria_id != m.cuenta_bancaria_id and o.es_abono != m.es_abono and ini <= o.fecha_op <= fin]

    hechos, usados = [], set()
    for m in base:
        if m.mov_id in usados:
            continue
        otros = candidatos(m)
        if len(otros) != 1 or len(candidatos(otros[0])) != 1 or otros[0].mov_id in usados:
            continue
        cargo, abono = (otros[0], m) if m.es_abono else (m, otros[0])
        clave = f"TR-AUTO-{cargo.mov_id}"
        evidencia = (f"Traspaso detectado por el sistema: {cargo.mov_id} ({cargo.cuenta_bancaria.alias}, {cargo.fecha_op:%d/%m/%Y}) y "
                     f"{abono.mov_id} ({abono.cuenta_bancaria.alias}, {abono.fecha_op:%d/%m/%Y}), mismo importe a ±1 día hábil (F15.2)")
        try:
            with transaction.atomic():
                for pierna, otra in ((cargo, abono), (abono, cargo)):
                    identificar(pierna, "traspaso", desglose=[(otra.cuenta_bancaria.cuenta_id, pierna.importe, f"Traspaso {clave}")],
                                clave=clave, evidencia=evidencia, preparo="detección de traspasos")
            usados |= {cargo.mov_id, abono.mov_id}
            hechos.append(Aplicado(cargo.mov_id, "traspaso", clave, f"con {abono.mov_id}"))
        except ErrorBanco as e:
            hechos.append(Aplicado(cargo.mov_id, "rechazo", clave, f"{e.codigo} · {e.mensaje}"))
    return hechos


# ══════════════════════════════════════════════════════════════════════════════ AG-12 · modo «regla_banco»
ESQUEMA_REGLA = {
    "type": "object", "additionalProperties": False, "required": ["abstencion", "patron", "naturaleza", "cuenta", "razon"],
    "properties": {"abstencion": {"type": ["string", "null"]}, "patron": {"type": "string"},
                   "naturaleza": {"type": "string", "enum": ["comision", "otro"]}, "cuenta": {"type": "string"},
                   "razon": {"type": "string"}}}


def repetidos(periodo):
    """Conceptos sin regla que se repiten 3 o más veces en el mes entre los movimientos sin layout: {(familia, sentido, cb): [movs]}."""
    anio, mes = (int(x) for x in periodo.split("-"))
    reglas = aprobadas() + list(ReglaBanco.objects.filter(estado="borrador"))
    grupos = defaultdict(list)
    for m in pendientes(MovimientoBancario.objects.filter(fecha_op__year=anio, fecha_op__month=mes).select_related("cuenta_bancaria")):
        if any(r.sentido == sentido_de(m) and coincide(r.patron, m.descripcion) for r in reglas):
            continue
        fam = _familia(m.descripcion)
        if len(fam) >= PATRON_MIN:
            grupos[(fam, sentido_de(m), m.cuenta_bancaria_id)].append(m)
    return {k: v for k, v in grupos.items() if len(v) >= REPETICIONES_AG12}


def _cuentas_para_ag12():
    usadas = defaultdict(list)
    for lay in LayoutVersion.objects.filter(estado="confirmado", naturaleza__in=("comision", "otro")).order_by("-id")[:300]:
        nat, cta = _destino_de_layout(lay)
        m = MovimientoBancario.objects.filter(mov_id=lay.mov_id).first()
        if cta and m is not None and len(usadas[cta]) < 3:
            usadas[cta].append(_familia(m.descripcion)[:60])
    iva = set(CuentaFuncion.objects.filter(funcion__startswith="iva.acreditable").values_list("cuenta_id", flat=True))
    qs = Cuenta.objects.filter(afectable=True, estado="activa").filter(Q(tipo="resultados", naturaleza="deudora") | Q(codigo__in=iva)
                                                                         | Q(codigo__in=list(usadas)))
    excluidas = set(CuentaBancaria.objects.values_list("cuenta_id", flat=True)) | set(FondoCaja.objects.values_list("cuenta_id", flat=True))
    cuentas = [dict(codigo=c.codigo, nombre=c.nombre[:60], historico=usadas.get(c.codigo, [])) for c in qs.order_by("codigo")
               if c.codigo not in excluidas]
    cuentas.sort(key=lambda c: (not c["historico"], c["codigo"]))
    return cuentas[:MAX_CUENTAS_AG12]


def caso_regla(familia, sentido, movs, cuentas):
    from .agentes import Caso
    return Caso(clave=f"regla_banco-{sentido}-{normalizar(familia)[:60]}",
                datos=dict(modo="regla_banco", sentido=sentido, conceptos=[m.descripcion[:80] for m in movs[:10]], veces=len(movs),
                           cuentas=cuentas),
                extra=dict(modo="regla_banco", familia=familia, sentido=sentido, cuenta_bancaria_id=movs[0].cuenta_bancaria_id,
                           movimientos=[m.mov_id for m in movs], cuentas=[c["codigo"] for c in cuentas]),
                esquema=ESQUEMA_REGLA)


def verificar_regla(caso, salida):
    """El verificador del servidor: patrón que captura los movimientos del grupo, cuenta afectable de la lista y sin capturar
    movimientos ya identificados de otra forma. Lo que no cumple se descarta (no se muestra)."""
    from .agentes import Descartada, parece_instruccion
    if salida.get("abstencion"):
        return {"abstencion": " ".join(str(salida["abstencion"]).split())[:300]}
    patron = normalizar(salida.get("patron"))
    naturaleza, cuenta = salida.get("naturaleza"), str(salida.get("cuenta") or "").strip()
    x = caso.extra
    if parece_instruccion(salida.get("patron")) or parece_instruccion(salida.get("razon")):
        raise Descartada("la salida trae una instrucción")
    if len(patron) < PATRON_MIN or not re.search(r"[A-Z]", patron):
        raise Descartada(f"patrón demasiado corto: «{patron[:30]}»")
    if naturaleza not in ("comision", "otro") or (naturaleza == "comision" and x["sentido"] != "cargo"):
        raise Descartada("naturaleza no admitida para el sentido del movimiento")
    if cuenta not in x["cuentas"]:
        raise Descartada(f"la cuenta {cuenta[:12]} no estaba entre las ofrecidas")
    try:
        _validar_destino(naturaleza, cuenta, None)
    except ErrorRegla as e:
        raise Descartada(e.mensaje)
    movs = list(MovimientoBancario.objects.filter(mov_id__in=x["movimientos"]))
    tocados = [m.mov_id for m in movs if coincide(patron, m.descripcion)]
    if len(tocados) < REPETICIONES_AG12:
        raise Descartada(f"el patrón «{patron[:40]}» sólo captura {len(tocados)} de los {len(movs)} movimientos del grupo")
    fuera = capturados(ReglaBanco(clave="RB-0000", version=0, patron=patron, sentido=x["sentido"], naturaleza=naturaleza, cuenta_id=cuenta,
                                  cuenta_bancaria_id=x["cuenta_bancaria_id"]))
    if fuera:
        raise Descartada(f"el patrón captura movimientos ya identificados de otra forma: {', '.join(fuera[:5])}")
    return dict(patron=patron, naturaleza=naturaleza, cuenta=cuenta, sentido=x["sentido"], cuenta_bancaria_id=x["cuenta_bancaria_id"],
                captura=tocados, razon=" ".join(str(salida.get("razon") or "").split())[:300])


def sugerir(periodo):
    """AG-12 en modo «regla_banco» sobre los conceptos repetidos del mes. Cada propuesta mostrada nace como borrador
    (origen AG-12) que el contador aprueba o descarta. Fuera de transacción: la llamada al modelo no retiene candados.
    Con la IA apagada no hace nada: las reglas se proponen a mano."""
    from . import agentes
    _exigir("identificar_banco", "Tu función consulta: las reglas bancarias las propone el auxiliar o el contador.")
    cuentas = None
    nuevas = []
    for (familia, sentido, _cb), movs in sorted(repetidos(periodo).items(), key=lambda kv: kv[0][:2]):
        cuentas = cuentas if cuentas is not None else _cuentas_para_ag12()
        p = agentes.procesar_caso("AG-12", caso_regla(familia, sentido, movs, cuentas), disparador="regla_banco")
        if p is None:
            return nuevas                                     # IA apagada o agente suspendido
        if p.resultado != "mostrada":
            continue
        c = p.contenido
        if ReglaBanco.objects.filter(propuesta_ia=p).exists():
            continue                                          # la misma propuesta ya dio su borrador: 0 efectos
        try:
            nuevas.append(proponer(c["patron"], c["sentido"], c["naturaleza"], cuenta=c["cuenta"],
                                   cuenta_bancaria=c["cuenta_bancaria_id"], propuesta_ia=p,
                                   evidencia=f"AG-12 · {len(c['captura'])} movimientos del mes: {c['razon'] or 'concepto repetido'}"))
        except ErrorRegla:
            continue
    return nuevas
