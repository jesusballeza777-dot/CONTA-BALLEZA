"""F05.4 · Sucursales como dimensión de la línea (M35 · A29 · biblia §11.6).

La sucursal no es otra empresa ni otra cuenta: es una dimensión de la LÍNEA de póliza, dentro del mismo RFC.

    1) La línea hereda la sucursal del documento      una venta, de su lugar de expedición; un gasto, de lo que diga una persona
    2) El gasto compartido se reparte por regla        porcentajes aprobados por el contador, con vigencia (renta 60/40)
    3) Lo desconocido va a «Por asignar»               con responsable; se asigna con un evento: Σ asignaciones = importe original
    4) El consolidado suma todo                        sucursales + «Por asignar» = total de la empresa

Sólo llevan sucursal las líneas de cuentas de resultados. El banco, los clientes y el IVA son de tesorería: una
venta de A cobrada en la cuenta central conserva A en la venta y el banco no lleva sucursal.
Lo publicado no se edita: una línea que nació sin sucursal se asigna después con `asignacion_dimension`, al lado.
"""
from dataclasses import dataclass, field
from datetime import date, timedelta
import re
from decimal import ROUND_DOWN, Decimal, InvalidOperation

from django.db import connection
from django.db.models import Q
from django.utils import timezone

from despacho.bitacora import registrar, transaccion_empresa
from despacho.contexto import actual
from despacho.permisos import puede

from . import catalogo
from .models import (AsignacionDimension, Bitacora, AsignacionDimensionParte, Cuenta, Dimension, DocumentoFiscal, DocumentoRelacion,
                     DocumentoSucursal, Periodo, Poliza, PolizaLinea, Propuesta, ReglaReparto, ReglaRepartoParte, ResponsableDimension,
                     Rubro, Sucursal, Tercero)

CENT = Decimal("0.01")
CERO = Decimal("0.00")
CIEN = Decimal("100")
POR_ASIGNAR = "Por asignar"
_CODIGO = re.compile(r"^[A-Z0-9]{1,10}$")


class ErrorSucursal(ValueError):
    def __init__(self, codigo, mensaje):
        self.codigo, self.mensaje = codigo, mensaje
        super().__init__(f"{codigo} · {mensaje}")


def _exigir(permiso, codigo, mensaje):
    if not puede(actual().rol, permiso):
        e = ErrorSucursal(codigo, mensaje)
        e.permiso_denegado = {"permiso": permiso}      # `transaccion_empresa` lo registra después de revertir: el rastro no se pierde
        raise e


def _numero(texto):
    """Decimal finito de lo que escribió la persona, o None («NaN», «Infinity» y «1e30» no son importes)."""
    try:
        d = Decimal(str(texto).replace(",", "").strip() or "0")
    except (InvalidOperation, ValueError):
        return None
    return d if d.is_finite() and abs(d) < Decimal("1e14") else None


def _periodo_abierto(fecha, codigo, que):
    """Lo cerrado no cambia sin reapertura: el reporte por sucursal de un mes cerrado tampoco."""
    per = Periodo.objects.filter(anio_mes=f"{fecha:%Y-%m}").first()
    if per is not None and per.estado != "abierto":
        raise ErrorSucursal(codigo, f"{fecha:%m/%Y} ya no está abierto: {que} cambiaría el reporte por sucursal de un periodo cerrado. "
                                    "Solicita la reapertura.")


# ── La dimensión y sus valores ──────────────────────────────────────────────────────────────────────────
def dimension():
    return Dimension.objects.get(clave="sucursal")


def activa(fecha=None):
    """La empresa lleva sucursales (y, si se da una fecha, ya las llevaba ese día)."""
    d = Dimension.objects.filter(clave="sucursal", activa=True).first()
    return d is not None and (fecha is None or d.vigente_desde <= fecha)


def vigentes(fecha):
    return [s for s in Sucursal.objects.all() if s.vigente_desde <= fecha and (s.vigente_hasta is None or fecha < s.vigente_hasta)]


def _activar(desde, quien):
    n = Dimension.objects.filter(clave="sucursal", activa=False).update(activa=True, vigente_desde=desde, activada_por=quien,
                                                                        activada_en=timezone.now())
    if n:
        registrar("DIMENSION_ACTIVADA", {"dimension": "sucursal", "desde": desde.isoformat()})
    return bool(n)


@transaccion_empresa
def activar(desde):
    """El contador activa la dimensión: desde esa fecha las líneas de resultados piden sucursal o quedan «Por asignar»."""
    _exigir("mantener_sucursales", "SUC-1", "La dimensión de sucursales la activa el contador.")
    if not isinstance(desde, date):
        raise ErrorSucursal("SUC-2", "Indica desde qué fecha se llevan sucursales.")
    if Sucursal.objects.count() < 2:
        raise ErrorSucursal("SUC-2", "Da de alta al menos dos sucursales antes de activar la dimensión.")
    # La activación no se deshace: una fecha fuera de los periodos de la empresa (un error de dedo) no se acepta.
    if not Periodo.objects.filter(anio_mes=f"{desde:%Y-%m}").exists():
        raise ErrorSucursal("SUC-2", f"El {desde:%d/%m/%Y} no cae en ningún periodo de la empresa: la dimensión se activa desde una fecha "
                                     "de un periodo que exista (la activación no se deshace).")
    if not _activar(desde, actual().nombre_usuario):
        raise ErrorSucursal("SUC-2", "La dimensión ya está activa: no se activa dos veces.")
    return dimension()


def _cp(texto):
    cp = "".join(str(texto or "").split())
    if cp and not (len(cp) == 5 and cp.isdigit()):
        raise ErrorSucursal("SUC-3", "El lugar de expedición es un código postal de cinco dígitos.")
    return cp or None


@transaccion_empresa
def alta(codigo, nombre, desde, lugar_expedicion=None):
    _exigir("mantener_sucursales", "SUC-1", "Las sucursales las da de alta el contador.")
    codigo, nombre = "".join(str(codigo or "").split()).upper(), " ".join(str(nombre or "").split())
    if not _CODIGO.match(codigo) or not nombre:
        raise ErrorSucursal("SUC-3", "Indica un código de hasta 10 letras (A–Z, sin acentos ni Ñ) o dígitos y el nombre de la sucursal.")
    if not isinstance(desde, date):
        raise ErrorSucursal("SUC-3", "Indica desde qué fecha está vigente la sucursal.")
    if Sucursal.objects.filter(codigo=codigo).exists():
        raise ErrorSucursal("SUC-3", f"La sucursal {codigo} ya existe.")
    cp = _cp(lugar_expedicion)
    if cp and Sucursal.objects.filter(lugar_expedicion=cp).exists():
        raise ErrorSucursal("SUC-3", f"Otra sucursal ya usa el lugar de expedición {cp}: con dos no se sabría de cuál es la venta.")
    s = Sucursal.objects.create(codigo=codigo, nombre=nombre, vigente_desde=desde, lugar_expedicion=cp)
    registrar("SUCURSAL_ALTA", {"codigo": codigo, "nombre": nombre, "desde": desde.isoformat(), "lugar_expedicion": cp})
    return s


@transaccion_empresa
def definir_lugar(codigo, lugar_expedicion):
    """Código postal en que la sucursal expide sus facturas. Las propuestas de venta sin validar se preparan de nuevo."""
    _exigir("mantener_sucursales", "SUC-1", "El lugar de expedición de una sucursal lo define el contador.")
    s = Sucursal.objects.filter(codigo=str(codigo or "").upper()).first()
    if s is None:
        raise ErrorSucursal("SUC-3", f"La sucursal {codigo} no existe.")
    cp = _cp(lugar_expedicion)
    if cp and Sucursal.objects.filter(lugar_expedicion=cp).exclude(codigo=s.codigo).exists():
        raise ErrorSucursal("SUC-3", f"Otra sucursal ya usa el lugar de expedición {cp}: con dos no se sabría de cuál es la venta.")
    anterior = s.lugar_expedicion
    Sucursal.objects.filter(codigo=s.codigo).update(lugar_expedicion=cp)
    registrar("SUCURSAL_LUGAR", {"codigo": s.codigo, "lugar_expedicion": cp, "anterior": anterior})
    _preparar_de_nuevo()
    return Sucursal.objects.get(codigo=s.codigo)


def _preparar_de_nuevo(documentos=None):
    from . import preparacion
    preparacion.actualizar_propuestas(documentos)


# ── 1) La línea hereda la sucursal del documento ────────────────────────────────────────────────────────
def del_documento(doc, _visto=None):
    """(sucursal o None, de dónde sale). Orden: lo que dijo una persona, el lugar de expedición de una emitida y, si no,
    el documento con el que se relaciona (la nota de crédito hereda la sucursal de su factura)."""
    dicho = DocumentoSucursal.objects.filter(documento=doc).order_by("-id").first()
    if dicho is not None and dicho.sucursal:
        return dicho.sucursal, "persona"
    if doc.rol == "emitido" and doc.lugar_expedicion:
        s = [x for x in vigentes(doc.fecha_economica) if x.lugar_expedicion == doc.lugar_expedicion]
        if len(s) == 1:
            return s[0].codigo, "lugar de expedición"
    visto = (_visto or set()) | {doc.id}
    heredadas = set()
    for r in DocumentoRelacion.objects.filter(origen=doc, tipo__in=("nota", "sustitucion"), destino__isnull=False).select_related("destino"):
        if r.destino_id not in visto:
            heredadas.add(del_documento(r.destino, visto)[0])
    if len(heredadas) == 1 and None not in heredadas:
        return heredadas.pop(), "documento relacionado"
    return None, ""


@transaccion_empresa
def decir_del_documento(documento_id, sucursal, motivo):
    """Una persona dice de qué sucursal es un documento (o retira lo dicho). La propuesta sin validar se prepara de nuevo."""
    _exigir("asignar_sucursal", "SUC-1", "La sucursal de un documento la indica el auxiliar o el contador.")
    doc = DocumentoFiscal.objects.filter(pk=documento_id).first()
    if doc is None:
        raise ErrorSucursal("SUC-4", "El documento no existe en esta empresa.")
    if not activa():
        raise ErrorSucursal("SUC-4", "Esta empresa no lleva sucursales.")
    motivo = " ".join(str(motivo or "").split())
    if not motivo:
        raise ErrorSucursal("SUC-4", "Indica el motivo: queda junto al documento y en la bitácora.")
    codigo = "".join(str(sucursal or "").split()).upper() or None
    if codigo and codigo not in {s.codigo for s in vigentes(doc.fecha_economica)}:
        raise ErrorSucursal("SUC-4", f"La sucursal {codigo} no está vigente al {doc.fecha_economica:%d/%m/%Y}.")
    if Propuesta.objects.filter(documento=doc, estado="validada").exists():
        raise ErrorSucursal("SUC-5", f"{doc.referencia} ya está publicado y lo publicado no se edita: si su línea quedó sin sucursal, "
                                     "asígnala en «Por asignar».")
    ultimo = DocumentoSucursal.objects.filter(documento=doc).order_by("-id").first()
    if ultimo is not None and (ultimo.sucursal or None) == codigo and ultimo.motivo == motivo:
        return doc                                         # el mismo clic dos veces: ya estaba dicho
    DocumentoSucursal.objects.create(documento=doc, sucursal=codigo, motivo=motivo, asignado_por=actual().nombre_usuario)
    registrar("DOCUMENTO_SUCURSAL", {"documento": doc.id, "referencia": doc.referencia, "sucursal": codigo, "motivo": motivo})
    _preparar_de_nuevo([doc])
    return doc


# ── 2) El gasto compartido se reparte por regla ─────────────────────────────────────────────────────────
def _porcentajes(partes):
    out = {}
    for suc, pct in (partes.items() if isinstance(partes, dict) else partes):
        suc = "".join(str(suc or "").split()).upper()
        pct = _numero(pct)
        if pct is None:
            raise ErrorSucursal("SUC-6", f"El porcentaje de {suc or 'la sucursal'} no es un número.")
        if not suc or pct == 0:
            continue
        if pct < 0 or pct != pct.quantize(Decimal("0.0001")) or suc in out:
            raise ErrorSucursal("SUC-6", "Cada sucursal lleva un porcentaje positivo, una sola vez y con hasta cuatro decimales.")
        out[suc] = pct
    if sum(out.values(), Decimal("0")) != CIEN:
        raise ErrorSucursal("SUC-6", f"Los porcentajes suman {sum(out.values(), Decimal('0'))} y deben sumar 100.")
    if len(out) < 2:
        raise ErrorSucursal("SUC-6", "Un reparto es entre dos sucursales o más: lo de una sola sucursal se dice en el documento.")
    return out


@transaccion_empresa
def proponer_regla(cuenta, partes, desde, motivo, tercero_id=None):
    """Propone repartir una cuenta de resultados entre sucursales desde una fecha. No rige hasta que el contador la aprueba."""
    _exigir("proponer_reparto", "SUC-1", "Las reglas de reparto las propone el auxiliar o el contador.")
    if not activa():
        raise ErrorSucursal("SUC-6", "Esta empresa no lleva sucursales.")
    try:
        cta = Cuenta.objects.filter(codigo=catalogo.normalizar_codigo(cuenta)).first()
    except catalogo.ErrorCatalogo:
        cta = None
    if cta is None or not cta.afectable or cta.tipo != "resultados":
        raise ErrorSucursal("SUC-6", "El reparto se define para una cuenta afectable de resultados.")
    if not isinstance(desde, date):
        raise ErrorSucursal("SUC-6", "Indica desde qué fecha rige el reparto.")
    motivo = " ".join(str(motivo or "").split())
    if not motivo:
        raise ErrorSucursal("SUC-6", "Indica en qué se basa el reparto (contrato, metros cuadrados, política del cliente).")
    pct = _porcentajes(partes)
    validas = {s.codigo for s in vigentes(desde)}
    if set(pct) - validas:
        raise ErrorSucursal("SUC-6", f"Sucursal no vigente al {desde:%d/%m/%Y}: {', '.join(sorted(set(pct) - validas))}.")
    if tercero_id and not Tercero.objects.filter(pk=tercero_id).exists():
        raise ErrorSucursal("SUC-6", "El tercero de la regla no existe en esta empresa.")
    # El mismo clic dos veces no deja dos propuestas iguales: la segunda ya no podría aprobarse y quedaría viva.
    for igual in ReglaReparto.objects.filter(cuenta=cta, tercero_id=tercero_id or None, vigente_desde=desde, estado="propuesta"):
        if {x.sucursal: x.porcentaje for x in igual.partes.all()} == pct:
            return igual
    r = ReglaReparto.objects.create(cuenta=cta, tercero_id=tercero_id or None, vigente_desde=desde, motivo=motivo,
                                    propuesta_por=actual().nombre_usuario)
    ReglaRepartoParte.objects.bulk_create([ReglaRepartoParte(regla=r, sucursal=s, porcentaje=p) for s, p in sorted(pct.items())])
    registrar("REPARTO_PROPUESTO", {"regla": r.id, "cuenta": cta.codigo, "tercero": tercero_id, "desde": desde.isoformat(),
                                   "partes": {s: str(p) for s, p in sorted(pct.items())}, "motivo": motivo})
    return r


@transaccion_empresa
def aprobar_regla(regla_id):
    """El contador aprueba. La regla anterior de la misma cuenta y tercero cierra su vigencia el día previo (A29)."""
    _exigir("aprobar_reparto", "SUC-1", "Las reglas de reparto las aprueba el contador.")
    r = ReglaReparto.objects.select_for_update().filter(pk=regla_id).first()
    if r is None or r.estado != "propuesta":
        raise ErrorSucursal("SUC-6", "La regla no existe o ya fue decidida.")
    mismas = ReglaReparto.objects.select_for_update().filter(cuenta_id=r.cuenta_id, tercero_id=r.tercero_id, estado="aprobada")
    if mismas.filter(vigente_desde__gte=r.vigente_desde).exists():
        raise ErrorSucursal("SUC-6", "Ya hay un reparto aprobado para esa cuenta con vigencia igual o posterior: propón otra fecha.")
    ahora, quien = timezone.now(), actual().nombre_usuario
    cerradas = list(mismas.filter(vigente_hasta__isnull=True).values_list("id", flat=True))
    ReglaReparto.objects.filter(pk__in=cerradas).update(vigente_hasta=r.vigente_desde - timedelta(days=1))
    ReglaReparto.objects.filter(pk=r.id).update(estado="aprobada", decidida_por=quien, decidida_en=ahora)
    registrar("REPARTO_APROBADO", {"regla": r.id, "cuenta": r.cuenta_id, "desde": r.vigente_desde.isoformat(), "cierra": cerradas})
    _preparar_de_nuevo()
    return ReglaReparto.objects.get(pk=r.id)


@transaccion_empresa
def descartar_regla(regla_id):
    _exigir("aprobar_reparto", "SUC-1", "Las reglas de reparto las decide el contador.")
    r = ReglaReparto.objects.select_for_update().filter(pk=regla_id).first()
    if r is None or r.estado != "propuesta":
        raise ErrorSucursal("SUC-6", "La regla no existe o ya fue decidida.")
    ReglaReparto.objects.filter(pk=r.id).update(estado="descartada", decidida_por=actual().nombre_usuario, decidida_en=timezone.now())
    registrar("REPARTO_DESCARTADO", {"regla": r.id, "cuenta": r.cuenta_id})
    return ReglaReparto.objects.get(pk=r.id)


def regla_vigente(cuenta, fecha, tercero_id=None):
    """La regla aprobada que rige esa cuenta ese día. La de un tercero concreto gana a la general."""
    qs = (ReglaReparto.objects.filter(cuenta_id=cuenta, estado="aprobada", vigente_desde__lte=fecha)
          .filter(Q(vigente_hasta__isnull=True) | Q(vigente_hasta__gte=fecha)))
    if tercero_id:
        propia = qs.filter(tercero_id=tercero_id).order_by("-vigente_desde").first()
        if propia is not None:
            return propia
    return qs.filter(tercero__isnull=True).order_by("-vigente_desde").first()


def reglas():
    out = list(ReglaReparto.objects.select_related("cuenta", "tercero").prefetch_related("partes"))
    for r in out:
        r.texto = " / ".join(f"{p.sucursal} {fmt_pct(p.porcentaje)} %" for p in r.partes.all())
    return out


def fmt_pct(p):
    t = f"{Decimal(p):f}"
    return t.rstrip("0").rstrip(".") if "." in t else t


def repartir(importe, porcentajes):
    """Reparte un importe por porcentajes, al centavo: Σ partes = importe y ninguna parte es negativa.

    Cada parte se trunca al centavo y los centavos que faltan se dan, de uno en uno, a quien más fracción perdió; en el
    empate, al porcentaje mayor. (Redondear cada parte y cargar la diferencia a una sola podía dejarla en −0.01.)
    """
    importe = Decimal(importe)
    exactas = {s: importe * Decimal(p) / CIEN for s, p in porcentajes.items()}
    partes = {s: v.quantize(CENT, ROUND_DOWN) for s, v in exactas.items()}
    faltan = int((importe - sum(partes.values(), CERO)) / CENT)
    orden = sorted(partes, key=lambda s: (-(exactas[s] - partes[s]), -Decimal(porcentajes[s]), s))
    for s in orden[:max(faltan, 0)]:
        partes[s] += CENT
    return [(s, partes[s]) for s in sorted(partes) if partes[s] != 0]


def _dos(x):
    return f"{Decimal(x).quantize(CENT):.2f}"


def dimensionar(contenido, doc):
    """Pone la sucursal en las líneas de resultados de una propuesta. Devuelve (contenido, etiqueta para la regla).

    Una empresa sin sucursales recibe el contenido tal cual. Lo que no se sabe se deja sin sucursal: saldrá «Por asignar».
    """
    try:
        fecha = date.fromisoformat(str(contenido.get("fecha")))
    except ValueError:
        return contenido, ""
    if not activa(fecha):
        return contenido, ""
    codigos = [l.get("cuenta") for l in contenido.get("lineas", []) if l.get("cuenta")]
    resultados = set(Cuenta.objects.filter(codigo__in=codigos, tipo="resultados").values_list("codigo", flat=True))
    if not resultados:
        return contenido, ""
    suc_doc, origen = del_documento(doc)
    lineas, etiquetas = [], []
    for l in contenido["lineas"]:
        if l.get("cuenta") not in resultados or l.get("sucursal"):
            lineas.append(l)
            continue
        regla = None if origen == "persona" else regla_vigente(l["cuenta"], fecha, doc.tercero_id)
        if regla is not None and l.get("moneda") in (None, "MXN") and not l.get("importe_original"):
            lado = "debe" if Decimal(str(l.get("debe") or "0")) != 0 else "haber"
            pct = {p.sucursal: p.porcentaje for p in regla.partes.all()}
            for suc, parte in repartir(Decimal(str(l[lado])), pct):
                lineas.append(dict(l, sucursal=suc, **{lado: _dos(parte)}))
            etiquetas.append(f"reparto #{regla.id}")
        elif suc_doc:
            lineas.append(dict(l, sucursal=suc_doc))
            etiquetas.append(f"sucursal {suc_doc} ({origen})")
        else:
            lineas.append(l)
    if not etiquetas:
        return contenido, ""
    return dict(contenido, lineas=lineas), " · " + ", ".join(dict.fromkeys(etiquetas))


# ── 3) «Por asignar» con responsable ────────────────────────────────────────────────────────────────────
@dataclass
class Pendiente:
    linea: PolizaLinea
    importe: Decimal
    responsable: str
    nombrado: bool
    regla: ReglaReparto | None = None


def _lineas_de_resultados(desde=None, hasta=None):
    # Como el estado de resultados: la apertura trae saldos y el cierre los cancela contra capital; ninguno es movimiento del mes.
    qs = PolizaLinea.objects.filter(cuenta__tipo="resultados").exclude(poliza__tipo__in=("apertura", "cierre")).select_related("poliza", "cuenta")
    if desde is not None:
        qs = qs.filter(poliza__fecha_economica__gte=desde)
    if hasta is not None:
        qs = qs.filter(poliza__fecha_economica__lte=hasta)
    return qs.order_by("poliza__fecha_economica", "poliza_id", "renglon")


def _revertidas():
    """Pólizas que se cancelan entre sí: la revertida y su contrapartida. {póliza: su pareja}."""
    pares = {}
    for pid, original in Poliza.objects.filter(revierte_a__isnull=False).values_list("id", "revierte_a_id"):
        pares[pid], pares[original] = original, pid
    return pares


def pendientes(desde=None, hasta=None):
    """Líneas de resultados publicadas sin sucursal y sin asignar, con su responsable. Lo revertido no se pide asignar."""
    d = Dimension.objects.filter(clave="sucursal", activa=True).first()
    if d is None:
        return []
    desde = max(desde, d.vigente_desde) if desde else d.vigente_desde
    pares = _revertidas()
    lineas = [l for l in _lineas_de_resultados(desde, hasta).filter(sucursal__isnull=True) if l.poliza_id not in pares]
    asignadas = set(AsignacionDimension.objects.filter(linea_id__in=[l.id for l in lineas], anulada_en__isnull=True)
                    .values_list("linea_id", flat=True))
    nombrados = {}
    for r in ResponsableDimension.objects.filter(linea_id__in=[l.id for l in lineas]).order_by("id"):
        nombrados[r.linea_id] = r.responsable
    terceros = _terceros_de({l.poliza_id for l in lineas})
    out = []
    for l in lineas:
        if l.id in asignadas:
            continue
        out.append(Pendiente(linea=l, importe=l.debe + l.haber, responsable=nombrados.get(l.id, l.poliza.validado_por),
                             nombrado=l.id in nombrados,
                             regla=regla_vigente(l.cuenta_id, l.poliza.fecha_economica, l.tercero_id or terceros.get(l.poliza_id))))
    return out


def _terceros_de(polizas):
    """{póliza: tercero de su comprobante}. La línea de gasto no lleva tercero; la regla por tercero se busca con el del documento."""
    return dict(Propuesta.objects.filter(poliza_id__in=polizas, documento__isnull=False, documento__tercero__isnull=False)
                .values_list("poliza_id", "documento__tercero_id"))


def _linea_asignable(linea_id):
    l = PolizaLinea.objects.select_related("poliza", "cuenta").filter(pk=linea_id).first()
    if l is None:
        raise ErrorSucursal("SUC-7", "La línea no existe en esta empresa.")
    if not activa(l.poliza.fecha_economica):
        raise ErrorSucursal("SUC-7", "La línea es anterior a la fecha desde la que la empresa lleva sucursales.")
    if l.cuenta.tipo != "resultados":
        raise ErrorSucursal("SUC-7", "Sólo las líneas de resultados llevan sucursal: el banco, los clientes y el IVA son de tesorería.")
    if l.sucursal:
        raise ErrorSucursal("SUC-7", f"La línea nació con la sucursal {l.sucursal}: lo publicado no se edita. "
                                     "Si es un error, se corrige con contrapartida.")
    if l.poliza_id in _revertidas():
        raise ErrorSucursal("SUC-7", f"La póliza {l.poliza.folio} está revertida: no hay importe que asignar.")
    if l.poliza.tipo in ("apertura", "cierre"):
        raise ErrorSucursal("SUC-7", f"{l.poliza.folio} es una póliza de {l.poliza.tipo}: no es un movimiento del periodo y no lleva sucursal.")
    return l


@transaccion_empresa
def asignar(linea_id, partes=None, motivo="", regla_id=None):
    """Asigna TODO el importe de una línea «Por asignar». `partes` = {sucursal: importe}; o `regla_id` para repartir con
    una regla aprobada. Σ asignaciones = importe original (lo repite la base de datos)."""
    _exigir("asignar_sucursal", "SUC-1", "«Por asignar» lo resuelve el auxiliar o el contador.")
    l = _linea_asignable(linea_id)
    _periodo_abierto(l.poliza.fecha_economica, "SUC-10", "asignar la línea")
    original = l.debe + l.haber
    motivo = " ".join(str(motivo or "").split())
    regla = None
    if regla_id:
        regla = ReglaReparto.objects.filter(pk=regla_id, estado="aprobada", cuenta_id=l.cuenta_id).first()
        if regla is None:
            raise ErrorSucursal("SUC-8", "La regla de reparto no está aprobada para la cuenta de esa línea.")
        tercero = l.tercero_id or _terceros_de({l.poliza_id}).get(l.poliza_id)
        vigente = regla_vigente(l.cuenta_id, l.poliza.fecha_economica, tercero)
        if vigente is None or vigente.id != regla.id:
            raise ErrorSucursal("SUC-8", f"La regla #{regla.id} no es la que rige esa línea al {l.poliza.fecha_economica:%d/%m/%Y}"
                                         + (f": rige la #{vigente.id}." if vigente is not None else ": no rige ninguna."))
        importes = dict(repartir(original, {p.sucursal: p.porcentaje for p in regla.partes.all()}))
        motivo = motivo or f"Regla de reparto #{regla.id}: {regla.motivo}"
    else:
        importes = {}
        for suc, imp in (partes or {}).items():
            suc = "".join(str(suc or "").split()).upper()
            imp = _numero(imp)
            if imp is None:
                raise ErrorSucursal("SUC-8", f"El importe de {suc} no es un número.")
            if imp == 0:
                continue
            if imp < 0 or imp != imp.quantize(CENT) or suc in importes:
                raise ErrorSucursal("SUC-8", "Cada sucursal lleva un importe positivo con centavos, una sola vez.")
            importes[suc] = imp
    if not motivo:
        raise ErrorSucursal("SUC-8", "Indica el motivo de la asignación: queda junto a la línea y en la bitácora.")
    suma = sum(importes.values(), CERO)
    if suma != original:
        raise ErrorSucursal("SUC-8", f"Σ asignaciones {suma:,.2f} ≠ importe original {original:,.2f}: la línea se asigna completa.")
    validas = {s.codigo for s in vigentes(l.poliza.fecha_economica)}
    if set(importes) - validas:
        raise ErrorSucursal("SUC-8", f"Sucursal no vigente al {l.poliza.fecha_economica:%d/%m/%Y}: {', '.join(sorted(set(importes) - validas))}.")
    if AsignacionDimension.objects.select_for_update().filter(linea=l, anulada_en__isnull=True).exists():
        raise ErrorSucursal("SUC-8", "La línea ya está asignada: anula esa asignación, con motivo, antes de registrar otra.")
    a = AsignacionDimension.objects.create(linea=l, motivo=motivo, regla=regla, asignado_por=actual().nombre_usuario)
    AsignacionDimensionParte.objects.bulk_create([AsignacionDimensionParte(asignacion=a, sucursal=s, importe=i)
                                                  for s, i in sorted(importes.items())])
    with connection.cursor() as c:
        c.execute("SET CONSTRAINTS ALL IMMEDIATE")           # Σ = importe original se comprueba aquí, no al final de la petición
        c.execute("SET CONSTRAINTS ALL DEFERRED")
    registrar("SUCURSAL_ASIGNADA", {"asignacion": a.id, "poliza": l.poliza.folio, "renglon": l.renglon, "cuenta": l.cuenta_id,
                                    "importe": str(original), "partes": {s: str(i) for s, i in sorted(importes.items())},
                                    "regla": regla.id if regla else None, "motivo": motivo})
    return a


@transaccion_empresa
def anular_asignacion(asignacion_id, motivo):
    """La asignación no se edita: se anula con motivo y la línea vuelve a «Por asignar»."""
    _exigir("asignar_sucursal", "SUC-1", "Una asignación la anula el auxiliar o el contador.")
    a = AsignacionDimension.objects.select_for_update(of=("self",)).select_related("linea__poliza").filter(pk=asignacion_id).first()
    if a is None or a.anulada_en is not None:
        raise ErrorSucursal("SUC-8", "La asignación no existe o ya estaba anulada.")
    motivo = " ".join(str(motivo or "").split())
    if not motivo:
        raise ErrorSucursal("SUC-8", "Indica el motivo de la anulación.")
    _periodo_abierto(a.linea.poliza.fecha_economica, "SUC-10", "anular la asignación")
    AsignacionDimension.objects.filter(pk=a.id).update(anulada_por=actual().nombre_usuario, anulada_en=timezone.now(),
                                                       motivo_anulacion=motivo)
    registrar("SUCURSAL_ASIGNACION_ANULADA", {"asignacion": a.id, "poliza": a.linea.poliza.folio, "renglon": a.linea.renglon,
                                              "motivo": motivo})
    return AsignacionDimension.objects.get(pk=a.id)


def personas():
    """Quienes ya trabajan esta empresa, según su propia bitácora: de ahí se elige al responsable.

    El rol de la empresa no lee las cuentas de usuario del despacho (DEC-19); su bitácora sí es suya.
    Sólo quienes pueden resolver la línea: su función más reciente en esta empresa permite asignar sucursal.
    """
    ultimo = {}
    for u, rol in Bitacora.objects.exclude(usuario__in=("", "sistema")).exclude(rol="").order_by("id").values_list("usuario", "rol"):
        ultimo[u] = rol
    return sorted(u for u, rol in ultimo.items() if puede(rol, "asignar_sucursal"))


@transaccion_empresa
def nombrar_responsable(linea_id, responsable):
    """El contador nombra a quien debe resolver una línea «Por asignar» (por omisión, quien validó la póliza)."""
    _exigir("nombrar_responsable", "SUC-1", "El responsable de una línea «Por asignar» lo nombra el contador.")
    l = _linea_asignable(linea_id)
    responsable = " ".join(str(responsable or "").split())
    if responsable not in personas():
        raise ErrorSucursal("SUC-9", "El responsable debe ser una persona que ya trabaja esta empresa y puede asignar sucursales "
                                     "(auxiliar o contador).")
    actual_ = ResponsableDimension.objects.filter(linea=l).order_by("-id").first()
    if actual_ is not None and actual_.responsable == responsable:
        return l                                           # el mismo clic dos veces
    ResponsableDimension.objects.create(linea=l, responsable=responsable, nombrado_por=actual().nombre_usuario)
    registrar("SUCURSAL_RESPONSABLE", {"poliza": l.poliza.folio, "renglon": l.renglon, "responsable": responsable})
    return l


def asignaciones_de(lineas):
    """{línea: asignación vigente con sus partes} para mostrar junto a las líneas que nacieron sin sucursal."""
    out = {}
    for a in (AsignacionDimension.objects.filter(linea_id__in=[l.id for l in lineas], anulada_en__isnull=True)
              .prefetch_related("partes").select_related("regla")):
        a.texto = " · ".join(f"{p.sucursal} {p.importe:,.2f}" for p in a.partes.all())
        out[a.linea_id] = a
    return out


def asignaciones(desde=None, hasta=None):
    """Asignaciones vigentes de líneas del rango, de la más reciente a la más antigua."""
    qs = AsignacionDimension.objects.filter(anulada_en__isnull=True).select_related("linea__poliza", "linea__cuenta", "regla")
    if desde is not None:
        qs = qs.filter(linea__poliza__fecha_economica__gte=desde)
    if hasta is not None:
        qs = qs.filter(linea__poliza__fecha_economica__lte=hasta)
    out = list(qs.prefetch_related("partes").order_by("-id"))
    for a in out:
        a.texto = " · ".join(f"{p.sucursal} {p.importe:,.2f}" for p in a.partes.all())
    return out


# ── 4) Reporte por sucursal y consolidado ───────────────────────────────────────────────────────────────
@dataclass
class Fila:
    cuenta: Cuenta
    por_sucursal: dict = field(default_factory=dict)       # código → importe; None → «Por asignar»

    @property
    def total(self):
        return sum(self.por_sucursal.values(), CERO)


@dataclass
class Seccion:
    clave: str
    nombre: str
    signo: int
    filas: list = field(default_factory=list)
    totales: dict = field(default_factory=dict)

    @property
    def total(self):
        return sum(self.totales.values(), CERO)


@dataclass
class Reporte:
    desde: date
    hasta: date
    columnas: list                                           # códigos de sucursal, en orden
    secciones: list
    resultado: dict                                          # código → resultado (ingresos − costos − gastos); None → por asignar
    antes: Decimal = CERO                                    # resultado de líneas anteriores a la dimensión (fuera del reparto)
    revertido: Decimal = CERO                                # parte de «Por asignar» que es de pólizas revertidas: no se asigna

    @property
    def consolidado(self):
        return sum(self.resultado.values(), CERO) + self.antes

    @property
    def por_asignar(self):
        return sum((s.totales.get(None, CERO) for s in self.secciones), CERO)

    def seccion(self, clave):
        return next((s for s in self.secciones if s.clave == clave), None)

    def celda(self, cuenta, sucursal):
        for s in self.secciones:
            for f in s.filas:
                if f.cuenta.codigo == cuenta:
                    return f.por_sucursal.get(sucursal, CERO)
        return CERO


def distribucion(lineas):
    """{línea: {sucursal o None: importe con signo (cargos − abonos)}} para líneas de resultados.

    La sucursal con que nació la línea manda; si no la tiene, su asignación vigente; la contrapartida de una póliza
    revertida refleja la asignación de la original (misma posición), y así el par siempre suma cero por sucursal.
    """
    lineas = list(lineas)
    asignacion = {}
    partes = (AsignacionDimensionParte.objects.filter(asignacion__anulada_en__isnull=True).select_related("asignacion"))
    por_linea = {}
    for p in partes:
        por_linea.setdefault(p.asignacion.linea_id, {})[p.sucursal] = p.importe
    reflejo = {}
    contrapartidas = {l.poliza_id: l.poliza.revierte_a_id for l in lineas if l.poliza.revierte_a_id and not l.sucursal}
    if contrapartidas:
        for o in PolizaLinea.objects.filter(poliza_id__in=set(contrapartidas.values()), id__in=por_linea):
            reflejo[(o.poliza_id, o.renglon)] = por_linea[o.id]
    for l in lineas:
        neto = l.debe - l.haber
        signo = 1 if neto >= 0 else -1
        if l.sucursal:
            asignacion[l.id] = {l.sucursal: neto}
        elif l.id in por_linea:
            asignacion[l.id] = {s: signo * i for s, i in por_linea[l.id].items()}
        elif (contrapartidas.get(l.poliza_id), l.renglon) in reflejo and \
                sum(reflejo[(contrapartidas[l.poliza_id], l.renglon)].values(), CERO) == abs(neto):
            asignacion[l.id] = {s: signo * i for s, i in reflejo[(contrapartidas[l.poliza_id], l.renglon)].items()}
        else:
            asignacion[l.id] = {None: neto}
    return asignacion


def reporte(desde, hasta):
    """Resultados por sucursal, «Por asignar» y consolidado, desde las líneas publicadas del rango (M35)."""
    d = Dimension.objects.filter(clave="sucursal", activa=True).first()
    lineas = list(_lineas_de_resultados(desde, hasta))
    dist = distribucion(lineas)
    efectivos = catalogo.rubros_efectivos()
    rubros = {r.clave: r for r in Rubro.objects.filter(presentacion="B3", estado_financiero="resultados")}
    secciones, columnas, antes, revertido = {}, set(), CERO, CERO
    resultado = {}
    pares = _revertidas()
    for l in lineas:
        clave = (efectivos.get(l.cuenta_id) or (None, None))[0]
        clave = clave if clave in rubros else "SIN_RUBRO"
        if clave not in secciones:
            r = rubros.get(clave)
            secciones[clave] = Seccion(clave=clave, nombre=r.nombre if r else "Sin rubro (pendiente de mapeo)",
                                       signo=0, filas=[])
            secciones[clave].orden = r.orden if r else 10_000
        s = secciones[clave]
        if d is None or l.poliza.fecha_economica < d.vigente_desde:
            antes += -(l.debe - l.haber)
            continue
        fila = next((f for f in s.filas if f.cuenta.codigo == l.cuenta_id), None)
        if fila is None:
            fila = Fila(cuenta=l.cuenta)
            s.filas.append(fila)
        for suc, importe in dist[l.id].items():
            fila.por_sucursal[suc] = fila.por_sucursal.get(suc, CERO) + importe
            resultado[suc] = resultado.get(suc, CERO) - importe
            if suc is not None:
                columnas.add(suc)
            elif l.poliza_id in pares:
                revertido += importe                         # su par (en otro periodo) la cancela: se ve, pero no se pide asignar
    cuenta_nat = {}
    for codigo, nat in Cuenta.objects.filter(tipo="resultados").values_list("codigo", "naturaleza"):
        clave = (efectivos.get(codigo) or (None, None))[0]
        clave = clave if clave in rubros else "SIN_RUBRO"
        cuenta_nat[clave] = cuenta_nat.get(clave, 0) + (1 if nat == "acreedora" else -1)
    naturalezas = {k: (-1 if v > 0 else 1) for k, v in cuenta_nat.items()}
    out = []
    for s in sorted(secciones.values(), key=lambda x: x.orden):
        if not s.filas:
            continue
        s.filas.sort(key=lambda f: f.cuenta.codigo)
        # Cada rubro se presenta en su naturaleza: ventas en positivo (abonos − cargos), costos y gastos en positivo (cargos − abonos).
        # La naturaleza del rubro es la de la mayoría de sus cuentas en el catálogo (no la de la primera que se movió en el
        # rango): una devolución sola en el mes no vuelve positivas las «ventas netas». En el empate se presenta como gasto.
        s.signo = naturalezas.get(s.clave, 1)
        for f in s.filas:
            f.por_sucursal = {k: s.signo * v for k, v in f.por_sucursal.items()}
            for k, v in f.por_sucursal.items():
                s.totales[k] = s.totales.get(k, CERO) + v
        out.append(s)
    columnas = sorted(columnas | {x.codigo for x in vigentes(hasta)}) if d is not None else []
    return Reporte(desde=desde, hasta=hasta, columnas=columnas, secciones=out, resultado=resultado, antes=antes, revertido=revertido)
