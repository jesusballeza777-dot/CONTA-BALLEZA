"""F06A · Activos fijos (biblia §9.6 · M26 · A20 · A47 · B-26 · RQ-27 · N-16 · HZ-19).

  · La ficha la confirma el contador: costo, vida útil, fecha de inicio de uso y tasa fiscal. No se edita: se anula con
    motivo y se confirma otra.
  · La cuota mensual es una propuesta por activo y mes. El contador la valida una por una y `contabilizar()` escribe la
    póliza y el renglón de `depreciacion` en la misma transacción (único por activo y mes, RQ-27): repetir el mes da
    0 efectos. Línea recta por vida útil; el último mes absorbe el residual de centavos.
  · El papel fiscal (art. 34 y 36 LISR) se calcula aparte, con parámetros con fuente y vigencia. No toca el diario.
  · La baja o la venta sacan costo y depreciación acumulada; el resultado es precio − valor en libros. La venta no mueve
    efectivo: queda por cobrar en una cuenta de inversión y su cobro, identificado en Bancos, es flujo de inversión.
  · Una empresa sin activos cierra con la declaración del contador (HZ-19).

Este módulo prepara; nada aquí escribe el diario.
"""
from dataclasses import dataclass, field
from datetime import date
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from django.db.models import Max, Q, Sum
from django.utils import timezone

from despacho.bitacora import registrar, transaccion_empresa
from despacho.contexto import actual
from despacho.permisos import puede

from . import catalogo, consultas, parametros, sucursales
from .contabilidad import clave_idempotente, contabilizar, fm, huella_propuesta, linea, nombre_periodo, propuesta
from .models import (Activo, ActivoBaja, ActivoMejora, Cuenta, CuentaFuncion, DeclaracionActivos, Depreciacion, Periodo, Poliza, PolizaLinea,
                     Sucursal)

CENT, CERO = Decimal("0.01"), Decimal("0.00")
RUBRO = "PROPIEDADES_Y_EQUIPO"
CATEGORIAS = {"computo": "Equipo de cómputo", "mobiliario": "Mobiliario y equipo de oficina", "automovil": "Automóvil",
              "transporte": "Equipo de transporte", "maquinaria": "Maquinaria y equipo", "edificio": "Construcciones",
              "otro": "Otro activo fijo"}
CLASES_DECLARACION = {"sin_activos": "La empresa no tiene activos fijos",
                      "conciliacion_externa": "Los activos fijos se concilian fuera del sistema"}
AVISO_FISCAL = ("Preliminar: por ciento máximo y tope de la tabla de parámetros, por meses completos de uso y sin actualización por "
                "INPC (art. 31 LISR). Lo valida el fiscalista (F09).")


class ErrorActivo(ValueError):
    def __init__(self, codigo, mensaje):
        self.codigo, self.mensaje = codigo, mensaje
        super().__init__(f"{codigo} · {mensaje}")


def _exigir(permiso, mensaje):
    if not puede(actual().rol, permiso):
        e = ErrorActivo("ACT-1", mensaje)
        e.permiso_denegado = {"permiso": permiso}          # `transaccion_empresa` lo registra después de revertir
        raise e


# ══════════════════════════════════════════════════════════════════ Utilerías
def _mes(d):
    return f"{d:%Y-%m}"


def _sig(mes, n=1):
    a, m = int(mes[:4]), int(mes[5:]) - 1 + n
    return f"{a + m // 12}-{m % 12 + 1:02d}"


def _entre(desde, hasta):
    """Meses de `desde` a `hasta`, ambos incluidos (0 si `hasta` es anterior)."""
    n = (int(hasta[:4]) - int(desde[:4])) * 12 + int(hasta[5:]) - int(desde[5:]) + 1
    return max(n, 0)


def _es_mes(texto):
    t = str(texto or "")
    return len(t) == 7 and t.isascii() and t[4] == "-" and t[:4].isdigit() and t[5:].isdigit() and 1 <= int(t[5:]) <= 12


def _dinero(texto, que, codigo="ACT-3", cero=False):
    """Decimal exacto con dos decimales de lo que escribió la persona (regla 4)."""
    try:
        d = Decimal(str(texto if texto not in (None, "") else "0").replace(",", "").strip())
    except (InvalidOperation, ValueError):
        raise ErrorActivo(codigo, f"{que}: «{texto}» no es un importe.")
    # El tamaño se revisa antes de cuantizar: «1e30» no cabe en la precisión del contexto y `quantize` truena.
    if not d.is_finite() or abs(d) >= Decimal("1e14") or d != d.quantize(CENT) or d < 0 or (d == 0 and not cero):
        raise ErrorActivo(codigo, f"{que}: indica un importe {'no negativo' if cero else 'mayor que cero'} con centavos exactos.")
    return d.quantize(CENT)


def _entero(texto, que, minimo, maximo, codigo="ACT-3"):
    t = str(texto if texto is not None else "").strip()
    if not (t.isascii() and t.isdigit()) or len(t) > 9 or not minimo <= int(t) <= maximo:
        raise ErrorActivo(codigo, f"{que}: indica un número entero entre {minimo} y {maximo}.")
    return int(t)


def _texto(valor, maximo=200):
    return " ".join("".join(ch for ch in str(valor or "") if ch.isprintable() or ch.isspace()).split())[:maximo]


# ══════════════════════════════════════════════════════════════════ Cuentas
def _del_rubro():
    return {k for k, v in catalogo.rubros_efectivos().items() if v and v[0] == RUBRO}


def cuentas_de_costo():
    """Cuentas afectables donde vive el costo de un activo fijo: rubro de propiedades y equipo, naturaleza deudora."""
    return list(Cuenta.objects.filter(codigo__in=_del_rubro(), afectable=True, tipo="activo", naturaleza="deudora").order_by("codigo"))


def cuentas_de_depreciacion():
    return list(Cuenta.objects.filter(codigo__in=_del_rubro(), afectable=True, tipo="activo", naturaleza="acreedora").order_by("codigo"))


def cuentas_de_gasto():
    return list(Cuenta.objects.filter(afectable=True, tipo="resultados", naturaleza="deudora").order_by("codigo"))


def cuentas_por_cobrar_de_inversion():
    """Dónde queda por cobrar la venta de un activo: cuentas de activo con clase de flujo «inversión» que no son de costo."""
    rubro = _del_rubro()
    return [c for c in Cuenta.objects.filter(afectable=True, tipo="activo", naturaleza="deudora", clase_flujo="inversion").order_by("codigo")
            if c.codigo not in rubro]


def cuentas_de_resultado():
    return list(Cuenta.objects.filter(afectable=True, tipo="resultados").order_by("codigo"))


def _cuenta(codigo, validas, que):
    codigo = str(codigo or "").strip()
    c = next((x for x in validas if x.codigo == codigo), None)
    if c is None:
        raise ErrorActivo("ACT-3", f"{que}: «{codigo or '(sin cuenta)'}» no es una cuenta válida para eso.")
    return c


# ══════════════════════════════════════════════════════════════════ F06A.1 · Candidatos y ficha
def candidatos(hasta=None):
    """Lo que el libro ya trae como activo y todavía no tiene ficha: cargos publicados a cuentas de costo (el clasificador
    o la persona llevó ahí el concepto) que no son de una póliza revertida ni están ligados a una ficha o a una mejora."""
    costo = {c.codigo for c in cuentas_de_costo()}
    if not costo:
        return []
    ligadas = set(Activo.objects.filter(estado="confirmado", poliza__isnull=False).values_list("poliza_id", "renglon"))
    ligadas |= set(ActivoMejora.objects.filter(activo__estado="confirmado", poliza__isnull=False).values_list("poliza_id", "renglon"))
    revertidas = set(Poliza.objects.filter(revierte_a__isnull=False).values_list("revierte_a_id", flat=True))
    qs = (PolizaLinea.objects.filter(cuenta_id__in=costo, debe__gt=0, poliza__revierte_a__isnull=True).exclude(poliza_id__in=revertidas)
          .select_related("poliza", "cuenta").order_by("poliza__fecha_economica", "poliza_id", "renglon"))
    if hasta is not None:
        qs = qs.filter(poliza__fecha_economica__lte=hasta)
    return [l for l in qs if (l.poliza_id, l.renglon) not in ligadas]


def sugerencia_fiscal(categoria, fecha, costo=None):
    """Lo que la tabla de parámetros propone para el papel fiscal a esa fecha (N-16). La tasa la valida el contador."""
    p = parametros.vigente(f"lisr.art34.{categoria}", fecha)
    tope = parametros.vigente("lisr.art36.tope_automovil", fecha) if categoria == "automovil" else None
    tasa = parametros.decimal(f"lisr.art34.{categoria}", fecha)
    tope_valor = parametros.decimal("lisr.art36.tope_automovil", fecha) if categoria == "automovil" else None
    moi = None
    if costo is not None:
        moi = min(costo, tope_valor) if tope_valor is not None else costo
    return dict(tasa=tasa, fuente=p.fuente if p is not None else "", tope=tope_valor, fuente_tope=tope.fuente if tope is not None else "", moi=moi)


def primer_mes_por_politica(fecha_uso):
    """Primer mes con cuota según la política contable vigente: el de inicio de uso (0) o el siguiente (1)."""
    politica = parametros.entero("activos.inicio_depreciacion", fecha_uso)
    return _sig(_mes(fecha_uso), 1 if politica == 1 else 0)


def _clave_nueva():
    n = Activo.objects.count() + 1
    return f"AF-{n:03d}"


@transaccion_empresa
def confirmar_ficha(*, descripcion, categoria, fecha_uso, vida_meses, tasa_fiscal, linea_id=None, costo=None, fecha_adquisicion=None,
                    cuenta=None, evidencia="", valor_residual="0", cuenta_depreciacion=None, cuenta_gasto=None, sucursal=None,
                    meses_previos=0, depreciacion_previa="0", primer_mes=None, moi_deducible=None, fuente_fiscal=None):
    """El contador confirma la ficha: con ella valida la vida útil (contable) y la tasa fiscal (N-16)."""
    _exigir("mantener_activos", "La ficha de un activo (vida útil y tasa fiscal) la confirma el contador.")
    ctx = actual()
    descripcion, evidencia = _texto(descripcion), _texto(evidencia, 400)
    if not descripcion:
        raise ErrorActivo("ACT-3", "Describe el activo.")
    if categoria not in CATEGORIAS:
        raise ErrorActivo("ACT-3", "Elige la categoría del activo.")
    if not isinstance(fecha_uso, date):
        raise ErrorActivo("ACT-3", "Indica la fecha de inicio de uso: desde ella corre la depreciación.")
    poliza_id = renglon = None
    if linea_id:
        l = next((x for x in candidatos() if x.id == linea_id), None)
        if l is None:
            ya = PolizaLinea.objects.filter(pk=linea_id).first()
            previa = Activo.objects.filter(estado="confirmado", poliza_id=ya.poliza_id, renglon=ya.renglon).first() if ya else None
            if previa is not None and previa.descripcion == descripcion:
                return previa                                  # el mismo clic dos veces: ya estaba confirmada
            raise ErrorActivo("ACT-2", f"Esa línea ya tiene la ficha {previa.clave}." if previa is not None else
                              "Esa línea no es una compra de activo sin ficha (cuenta de costo, publicada y sin revertir).")
        poliza_id, renglon = l.poliza_id, l.renglon
        costo, fecha_adquisicion, cta = l.debe, l.poliza.fecha_economica, l.cuenta
        evidencia = evidencia or f"{l.poliza.folio} del {l.poliza.fecha_economica:%d/%m/%Y}, renglón {l.renglon}"
    else:
        # Caso especial M26 · activo sin CFDI: el costo lo respalda la evidencia que cita el contador.
        if not evidencia:
            raise ErrorActivo("ACT-3", "Un activo sin póliza de compra necesita su evidencia (contrato, avalúo, acta).")
        if not isinstance(fecha_adquisicion, date):
            raise ErrorActivo("ACT-3", "Indica la fecha de adquisición.")
        costo = _dinero(costo, "Costo")
        cta = _cuenta(cuenta, cuentas_de_costo(), "Cuenta de costo")
        # El mismo clic dos veces (regla 6): la ficha sin póliza con la misma descripción, fecha, costo, cuenta y evidencia ya existe.
        gemela = Activo.objects.filter(estado="confirmado", poliza__isnull=True, descripcion=descripcion, fecha_adquisicion=fecha_adquisicion,
                                       costo=costo, cuenta=cta, evidencia=evidencia).first()
        if gemela is not None:
            return gemela
    if fecha_uso < fecha_adquisicion:
        raise ErrorActivo("ACT-3", f"El uso ({fecha_uso:%d/%m/%Y}) no empieza antes de la adquisición ({fecha_adquisicion:%d/%m/%Y}).")
    vida = _entero(vida_meses, "Vida útil en meses", 1, 1200)
    residual = _dinero(valor_residual, "Valor residual", cero=True)
    if residual >= costo:
        raise ErrorActivo("ACT-3", f"El valor residual ({fm(residual)}) debe ser menor que el costo ({fm(costo)}).")
    deps, gastos = cuentas_de_depreciacion(), cuentas_de_gasto()
    if cuenta_depreciacion:
        dep = _cuenta(cuenta_depreciacion, deps, "Cuenta de depreciación acumulada")
    elif len(deps) == 1:
        dep = deps[0]
    else:
        raise ErrorActivo("ACT-3", "Elige la cuenta de depreciación acumulada (rubro de propiedades y equipo, naturaleza acreedora)."
                          if deps else "El catálogo no tiene una cuenta de depreciación acumulada: el contador la da de alta en Cuentas.")
    if cuenta_gasto:
        gasto = _cuenta(cuenta_gasto, gastos, "Cuenta del gasto por depreciación")
    else:
        propias = [g for g in gastos if g.nombre.lower().startswith("depreciaci")]
        if len(propias) != 1:
            raise ErrorActivo("ACT-3", "Elige la cuenta de resultados que recibe el gasto por depreciación.")
        gasto = propias[0]
    suc = str(sucursal or "").strip().upper() or None
    if suc and not Sucursal.objects.filter(codigo=suc).exists():
        raise ErrorActivo("ACT-3", f"La sucursal {suc} no existe.")
    # Activo que ya venía depreciándose fuera del sistema.
    previos = _entero(meses_previos or 0, "Meses ya depreciados", 0, 1199)
    previa = _dinero(depreciacion_previa, "Depreciación acumulada anterior", cero=True)
    if (previos == 0) != (previa == 0):
        raise ErrorActivo("ACT-3", "Un activo que ya venía depreciándose lleva los dos datos: meses ya depreciados y su depreciación acumulada.")
    if previos >= vida or previa >= costo - residual:
        raise ErrorActivo("ACT-3", "Lo ya depreciado debe ser menor que la vida útil y que el importe por depreciar.")
    if primer_mes:
        if not _es_mes(primer_mes):
            raise ErrorActivo("ACT-3", "El primer mes con cuota se escribe AAAA-MM.")
    else:
        primer_mes = ctx.periodo if previos else primer_mes_por_politica(fecha_uso)
    if primer_mes < _mes(fecha_uso):
        raise ErrorActivo("ACT-3", f"La primera cuota ({nombre_periodo(primer_mes)}) no puede ser anterior al inicio de uso.")
    per = Periodo.objects.filter(anio_mes=primer_mes).first()
    ultimo = Periodo.objects.aggregate(m=Max("anio_mes"))["m"] or ""
    if (per is None and primer_mes <= ultimo) or (per is not None and (per.estado != "abierto" or per.solo_apertura)):
        raise ErrorActivo("ACT-3", f"La primera cuota caería en {nombre_periodo(primer_mes)}, que "
                                   f"{'no es un periodo de esta empresa' if per is None or per.solo_apertura else 'ya no está abierto'}: esa cuota "
                                   "nunca se podría validar y el cierre quedaría detenido. Si el activo ya venía depreciándose, indica los "
                                   "meses ya depreciados y su depreciación acumulada; si no, elige como primer mes un periodo abierto.")
    # Papel fiscal (N-16): la tasa la valida el contador contra el por ciento máximo vigente; el tope es el del art. 36.
    sug = sugerencia_fiscal(categoria, fecha_uso, costo)
    try:
        tasa = Decimal(str(tasa_fiscal if tasa_fiscal not in (None, "") else "").strip())
    except (InvalidOperation, ValueError):
        tasa = None
    if tasa is None or not tasa.is_finite() or tasa <= 0 or tasa > 100 or tasa != tasa.quantize(CENT):
        raise ErrorActivo("ACT-4", "Valida la tasa fiscal anual del activo (por ciento, hasta dos decimales)"
                          + (f": el máximo vigente para {CATEGORIAS[categoria].lower()} es {sug['tasa']} %." if sug["tasa"] is not None else "."))
    if sug["tasa"] is not None and tasa > sug["tasa"]:
        raise ErrorActivo("ACT-4", f"La tasa fiscal {tasa} % supera el máximo de {sug['tasa']} % para {CATEGORIAS[categoria].lower()} "
                                   f"({sug['fuente']})")
    fuente = _texto(fuente_fiscal, 400) or sug["fuente"]
    if not fuente:
        raise ErrorActivo("ACT-4", f"No hay parámetro vigente para {CATEGORIAS[categoria].lower()}: cita la fuente de la tasa fiscal.")
    moi = _dinero(moi_deducible, "Monto original de la inversión deducible", "ACT-4", cero=True) if moi_deducible not in (None, "") else sug["moi"]
    if moi > costo:
        raise ErrorActivo("ACT-4", f"El monto deducible ({fm(moi)}) no puede ser mayor que el costo ({fm(costo)}).")
    if sug["tope"] is not None and moi > sug["tope"]:
        raise ErrorActivo("ACT-4", f"El monto deducible de un automóvil no pasa de {fm(sug['tope'])} ({sug['fuente_tope']})")
    a = Activo.objects.create(clave=_clave_nueva(), descripcion=descripcion, categoria=categoria, cuenta=cta, cuenta_depreciacion=dep,
                              cuenta_gasto=gasto, sucursal=suc, poliza_id=poliza_id, renglon=renglon, evidencia=evidencia,
                              fecha_adquisicion=fecha_adquisicion, fecha_uso=fecha_uso, costo=costo, valor_residual=residual, vida_meses=vida,
                              primer_mes=primer_mes, meses_previos=previos, depreciacion_previa=previa, tasa_fiscal=tasa, moi_deducible=moi,
                              fuente_fiscal=fuente, confirmado_por=ctx.nombre_usuario, confirmado_en=timezone.now())
    registrar("ACTIVO_CONFIRMADO", {"activo": a.clave, "descripcion": descripcion, "categoria": categoria, "costo": str(costo),
                                    "vida_meses": vida, "valor_residual": str(residual), "fecha_uso": fecha_uso.isoformat(),
                                    "primer_mes": primer_mes, "tasa_fiscal": str(tasa), "moi_deducible": str(moi), "fuente_fiscal": fuente,
                                    "poliza": poliza_id, "renglon": renglon, "meses_previos": previos, "depreciacion_previa": str(previa)})
    return a


@transaccion_empresa
def anular_ficha(activo_id, motivo):
    """Una ficha no se edita: si un dato estaba mal se anula, con motivo, y se confirma otra. Con cuotas o baja publicadas,
    primero se revierten con su contrapartida."""
    _exigir("mantener_activos", "La ficha de un activo la anula el contador.")
    a = Activo.objects.select_for_update().filter(pk=activo_id).first()
    motivo = _texto(motivo, 400)
    if a is None or a.estado != "confirmado":
        raise ErrorActivo("ACT-5", "Esa ficha no existe o ya está anulada.")
    if not motivo:
        raise ErrorActivo("ACT-5", "Indica el motivo de la anulación: queda en la ficha y en la bitácora.")
    if Depreciacion.objects.filter(activo=a, revertida_por__isnull=True).exists() or ActivoBaja.objects.filter(activo=a, revertida_por__isnull=True).exists():
        raise ErrorActivo("ACT-5", f"{a.clave} ya tiene cuotas o baja publicadas: primero se revierten con su contrapartida.")
    Activo.objects.filter(pk=a.pk).update(estado="anulado", motivo_anulacion=motivo)
    registrar("ACTIVO_ANULADO", {"activo": a.clave, "motivo": motivo})
    a.refresh_from_db()
    return a


@transaccion_empresa
def registrar_mejora(activo_id, *, linea_id=None, importe=None, fecha=None, evidencia="", desde_mes=None, meses_adicionales=0):
    """Caso especial M26 · mejora capitalizable: aumenta el costo desde un mes; lo pendiente se reparte en los meses que restan."""
    _exigir("mantener_activos", "Las mejoras de un activo las registra el contador.")
    ctx = actual()
    a = Activo.objects.select_for_update().filter(pk=activo_id, estado="confirmado").first()
    if a is None:
        raise ErrorActivo("ACT-6", "Ese activo no existe o su ficha está anulada.")
    if _baja(a) is not None:
        raise ErrorActivo("ACT-6", f"{a.clave} ya se dio de baja: no recibe mejoras.")
    evidencia = _texto(evidencia, 400)
    poliza_id = renglon = None
    if linea_id:
        l = next((x for x in candidatos() if x.id == linea_id), None)
        if l is None:
            raise ErrorActivo("ACT-2", "Esa línea no es un cargo a una cuenta de costo sin ficha.")
        poliza_id, renglon, importe, fecha = l.poliza_id, l.renglon, l.debe, l.poliza.fecha_economica
        evidencia = evidencia or f"{l.poliza.folio} del {l.poliza.fecha_economica:%d/%m/%Y}, renglón {l.renglon}"
    else:
        if not evidencia or not isinstance(fecha, date):
            raise ErrorActivo("ACT-6", "Una mejora sin póliza lleva su fecha y su evidencia.")
        importe = _dinero(importe, "Importe de la mejora", "ACT-6")
    adicionales = _entero(meses_adicionales or 0, "Meses que la mejora agrega a la vida útil", 0, 1200, "ACT-6")
    desde_mes = desde_mes or max(_mes(fecha), ctx.periodo)
    if not _es_mes(desde_mes) or desde_mes < _mes(fecha) or desde_mes < a.primer_mes:
        raise ErrorActivo("ACT-6", "La mejora cuenta desde un mes (AAAA-MM) que no sea anterior a su fecha ni a la primera cuota del activo.")
    publicada = Depreciacion.objects.filter(activo=a, revertida_por__isnull=True, mes__gte=desde_mes).order_by("-mes").first()
    if publicada is not None:
        raise ErrorActivo("ACT-6", f"{a.clave} ya tiene publicada la cuota de {nombre_periodo(publicada.mes)}: la mejora cuenta desde un mes "
                                   "posterior (lo publicado no se recalcula).")
    restantes = [c for c in plan(a) if c.mes >= desde_mes]
    if not restantes and not adicionales:
        raise ErrorActivo("ACT-6", f"{a.clave} ya terminó su vida útil en ese mes: indica cuántos meses agrega la mejora.")
    if poliza_id is None:
        gemela = ActivoMejora.objects.filter(activo=a, poliza__isnull=True, fecha=fecha, importe=importe, desde_mes=desde_mes,
                                             meses_adicionales=adicionales, evidencia=evidencia).first()
        if gemela is not None:
            return gemela                                      # el mismo clic dos veces: 0 efectos
    m = ActivoMejora.objects.create(activo=a, fecha=fecha, importe=importe, desde_mes=desde_mes, meses_adicionales=adicionales,
                                    poliza_id=poliza_id, renglon=renglon, evidencia=evidencia, registrada_por=ctx.nombre_usuario,
                                    registrada_en=timezone.now())
    registrar("ACTIVO_MEJORA", {"activo": a.clave, "importe": str(importe), "desde_mes": desde_mes, "meses_adicionales": adicionales,
                                "poliza": poliza_id, "renglon": renglon})
    return m


# ══════════════════════════════════════════════════════════════════ F06A.2 · Plan en línea recta
@dataclass
class Cuota:
    mes: str
    numero: int          # «mes 1 de 48»
    total: int
    importe: Decimal
    acumulada: Decimal   # depreciación acumulada del plan al cierre de ese mes


def plan(a):
    """Línea recta por vida útil, mes calendario por mes calendario desde la primera cuota. La cuota es lo pendiente entre
    los meses que restan, al centavo; se recalcula sólo donde una mejora cambia la base, y el último mes absorbe el residual
    de centavos (47 × 416.67 + 416.51 = 20,000.00). El plan no depende de qué cuotas se hayan publicado."""
    por_mes = {}
    for m in a.mejoras.all():
        por_mes.setdefault(m.desde_mes, []).append(m)
    pendiente = a.costo - a.valor_residual - a.depreciacion_previa
    restantes, total, numero, acumulada = a.vida_meses - a.meses_previos, a.vida_meses, a.meses_previos, a.depreciacion_previa
    cuota = (pendiente / restantes).quantize(CENT, ROUND_HALF_UP)
    ultimo = max(por_mes) if por_mes else None
    mes, out = a.primer_mes, []
    while restantes > 0 or (ultimo is not None and mes <= ultimo):
        for m in por_mes.get(mes, ()):
            pendiente += m.importe
            restantes += m.meses_adicionales
            total += m.meses_adicionales
            cuota = (pendiente / restantes).quantize(CENT, ROUND_HALF_UP) if restantes else CERO
        if restantes > 0:
            numero += 1
            importe = pendiente if restantes == 1 else min(cuota, pendiente)
            pendiente -= importe
            restantes -= 1
            acumulada += importe
            if importe > 0:
                out.append(Cuota(mes=mes, numero=numero, total=total, importe=importe, acumulada=acumulada))
        mes = _sig(mes)
    return out


def cuota_de(a, mes):
    """La cuota que el plan da a ese mes, o None."""
    return next((c for c in plan(a) if c.mes == mes), None)


def costo_y_acumulada(a, fecha):
    """Costo (con mejoras) y depreciación acumulada (la anterior al sistema más las cuotas publicadas) a una fecha."""
    costo = a.costo + (a.mejoras.filter(fecha__lte=fecha).aggregate(s=Sum("importe"))["s"] or CERO)
    acumulada = a.depreciacion_previa + (Depreciacion.objects.filter(activo=a, revertida_por__isnull=True, mes__lte=_mes(fecha))
                                         .aggregate(s=Sum("importe"))["s"] or CERO)
    return costo, acumulada


def acumulada_historica(a, fecha):
    """Depreciación acumulada como estaba en el mayor a esa fecha: una cuota revertida con contrapartida posterior todavía
    contaba. Es para el catálogo y el cuadre a una fecha; la baja usa `costo_y_acumulada` (lo vigente)."""
    q = Depreciacion.objects.filter(activo=a, mes__lte=_mes(fecha)).filter(Q(revertida_por__isnull=True) | Q(revertida_por__fecha_economica__gt=fecha))
    return a.depreciacion_previa + (q.aggregate(s=Sum("importe"))["s"] or CERO)


def impedimentos_de_baja(a, fecha):
    """Lo que impide dar de baja el activo a esa fecha: cuotas del plan de meses anteriores sin publicar (el valor en libros
    saldría mal y, ya dado de baja, esas cuotas no se podrían validar: el cierre quedaría detenido) y mejoras posteriores
    (su costo se quedaría en la cuenta, sin activo). Devuelve el mensaje, o ''."""
    publicados = set(Depreciacion.objects.filter(activo=a, revertida_por__isnull=True).values_list("mes", flat=True))
    faltan = [c.mes for c in plan(a) if c.mes < _mes(fecha) and c.mes not in publicados]
    if faltan:
        return (f"{a.clave} tiene {len(faltan)} cuota(s) del plan sin publicar antes de {nombre_periodo(_mes(fecha))} "
                f"({', '.join(nombre_periodo(m) for m in faltan[:6])}{'…' if len(faltan) > 6 else ''}): valídalas primero; el valor en "
                "libros de la baja sale de lo publicado.")
    mejora = a.mejoras.filter(Q(fecha__gt=fecha) | Q(desde_mes__gt=_mes(fecha))).order_by("fecha").first()
    if mejora is not None:
        return (f"{a.clave} tiene una mejora del {mejora.fecha:%d/%m/%Y} que cuenta desde {nombre_periodo(mejora.desde_mes)}: "
                "la baja no puede ser anterior a ella.")
    return ""


def _baja(a):
    return ActivoBaja.objects.filter(activo=a, revertida_por__isnull=True).select_related("poliza").first()


def estado_de(a, fecha=None):
    """En uso → Totalmente depreciado → Baja (M26). Se deriva del libro: no se guarda."""
    if a.estado == "anulado":
        return "Anulada"
    baja = _baja(a)
    if baja is not None and (fecha is None or baja.fecha <= fecha):
        return "Vendido" if baja.clase == "venta" else "Baja"
    costo, acumulada = costo_y_acumulada(a, fecha or date.max)
    return "Totalmente depreciado" if acumulada >= costo - a.valor_residual else "En uso"


@dataclass
class Renglon:
    """Un mes de la tabla de la ficha: contable y fiscal lado a lado."""
    mes: str
    cuota: Cuota = None
    publicada: Depreciacion = None
    fiscal: Decimal = CERO
    fiscal_acumulada: Decimal = CERO

    @property
    def diferencia(self):
        return (self.cuota.importe if self.cuota else CERO) - self.fiscal


def tabla(a):
    """Tabla de depreciación de la ficha: el plan contable, lo publicado y el papel fiscal, mes por mes."""
    cuotas_plan = {c.mes: c for c in plan(a)}
    publicadas = {d.mes: d for d in Depreciacion.objects.filter(activo=a, revertida_por__isnull=True).select_related("poliza")}
    baja = _baja(a)
    fin_fiscal = _sig(primer_mes_fiscal(a), _meses_fiscales(a) - 1) if _meses_fiscales(a) else None
    meses = set(cuotas_plan) | set(publicadas)
    if fin_fiscal:
        m = primer_mes_fiscal(a)
        while m <= fin_fiscal:
            meses.add(m)
            m = _sig(m)
    out = []
    for m in sorted(meses):
        if baja is not None and m > _mes(baja.fecha) and m not in publicadas:
            continue                                           # después de la baja ya no hay cuota ni deducción mensual
        out.append(Renglon(mes=m, cuota=cuotas_plan.get(m), publicada=publicadas.get(m), fiscal=fiscal_del_mes(a, m),
                           fiscal_acumulada=fiscal_acumulada(a, m)))
    return out


# ══════════════════════════════════════════════════════════════════ La cuota del mes: una propuesta por activo
@dataclass
class CuotaDelMes:
    activo: Activo
    cuota: Cuota = None
    publicada: Depreciacion = None
    contenido: dict = None
    huella: str = ""
    version: int = 1
    nota: str = ""
    atrasadas: list = field(default_factory=list)      # meses anteriores con cuota del plan sin publicar


def _contenido_cuota(a, c, fin, version):
    suc = a.sucursal if a.sucursal and sucursales.activa(fin) else None
    lineas = [linea(a.cuenta_gasto_id, debe=str(c.importe), **({"sucursal": suc} if suc else {})),
              linea(a.cuenta_depreciacion_id, haber=str(c.importe))]
    return propuesta("diario", fin.isoformat(), f"Depreciación de {a.clave} {a.descripcion} · mes {c.numero} de {c.total}",
                     ("DEPRECIACION", f"{a.clave}/{c.mes}", version, a.clave), lineas,
                     evidencia=f"Ficha {a.clave}: línea recta, {a.vida_meses} meses, costo {fm(a.costo)}, en uso desde el {a.fecha_uso:%d/%m/%Y}",
                     depreciaciones=[dict(activo_id=a.id, mes=c.mes, importe=str(c.importe))])


def _atrasadas(a, mes, publicados, baja):
    return [c.mes for c in plan(a) if c.mes < mes and c.mes not in publicados and (baja is None or c.mes <= _mes(baja.fecha))
            and Periodo.objects.filter(anio_mes=c.mes, estado="abierto").exists()]


def cuotas(periodo):
    """Una propuesta por activo para el mes (paso 3 de M26). La publicada se muestra con su póliza: repetirla da 0 efectos."""
    _, fin = consultas.limites(periodo)
    out = []
    for a in Activo.objects.filter(estado="confirmado").select_related("cuenta", "cuenta_depreciacion", "cuenta_gasto").order_by("id"):
        baja = _baja(a)
        publicados = {d.mes: d for d in Depreciacion.objects.filter(activo=a, revertida_por__isnull=True).select_related("poliza")}
        c, pub = cuota_de(a, periodo), publicados.get(periodo)
        if c is None and pub is None:
            continue
        x = CuotaDelMes(activo=a, cuota=c, publicada=pub, atrasadas=_atrasadas(a, periodo, publicados, baja),
                        version=Depreciacion.objects.filter(activo=a, mes=periodo, revertida_por__isnull=False).count() + 1)
        if baja is not None and pub is None:
            if _mes(baja.fecha) < periodo:
                continue
            x.nota = f"Se dio de baja el {baja.fecha:%d/%m/%Y} ({baja.poliza.folio}): ya no se deprecia."
        elif c is not None:
            x.contenido = _contenido_cuota(a, c, fin, x.version)
            x.huella = huella_propuesta(x.contenido)
            if pub is not None and pub.importe != c.importe:
                x.nota = f"La ficha hoy daría {fm(c.importe)}; lo publicado ({fm(pub.importe)}) no se recalcula."
        out.append(x)
    return out


def validar_cuota(periodo, activo_id, huella_vista, rfc_ruta):
    """El contador valida UNA cuota: la del activo que vio, con su huella. Repetirla no genera otra póliza (RQ-27)."""
    x = next((q for q in cuotas(periodo) if q.activo.id == activo_id), None)
    if x is None or x.contenido is None:
        raise ErrorActivo("ACT-8", f"Ese activo no tiene cuota por validar en {nombre_periodo(periodo)}.")
    return contabilizar(x.contenido, clave_idem=clave_idempotente(actual().rfc, "DEPRECIACION", x.activo.clave, periodo, x.version),
                        huella_vista=huella_vista, rfc_ruta=rfc_ruta, periodo=periodo)


# ══════════════════════════════════════════════════════════════════ F06A.3 · Papel fiscal (art. 34 y 36 LISR), aparte
def primer_mes_fiscal(a):
    """La deducción corre por meses completos de uso (art. 31 LISR): el mes de inicio cuenta sólo si se usó desde el día 1."""
    return _mes(a.fecha_uso) if a.fecha_uso.day == 1 else _sig(_mes(a.fecha_uso))


def _fiscal_mensual(a):
    return (a.moi_deducible * a.tasa_fiscal / Decimal(1200)).quantize(CENT, ROUND_HALF_UP)


def _meses_fiscales(a):
    """Meses en que se agota el monto deducible a la tasa validada (el último absorbe el residual)."""
    mensual = _fiscal_mensual(a)
    if not mensual or not a.moi_deducible:
        return 0
    n = int(a.moi_deducible / mensual)
    return n if n * mensual >= a.moi_deducible else n + 1


def fiscal_acumulada(a, mes):
    """Deducción fiscal acumulada al cierre de ese mes (histórica, sin actualización)."""
    n = _entre(primer_mes_fiscal(a), mes)
    baja = _baja(a)
    if baja is not None:
        n = min(n, _entre(primer_mes_fiscal(a), _mes(baja.fecha)))
    if n <= 0:
        return CERO
    return a.moi_deducible if n >= _meses_fiscales(a) else n * _fiscal_mensual(a)


def fiscal_del_mes(a, mes):
    return fiscal_acumulada(a, mes) - fiscal_acumulada(a, _sig(mes, -1))


def papel_fiscal(periodo):
    """Papel de diferencias del ejercicio al periodo: depreciación contable publicada contra deducción fiscal. No se guarda
    ni toca el diario; es el insumo que el fiscalista valida en F09."""
    enero, anterior = f"{periodo[:4]}-01", _sig(f"{periodo[:4]}-01", -1)
    filas = []
    for a in Activo.objects.filter(estado="confirmado").order_by("id"):
        pubs = Depreciacion.objects.filter(activo=a, revertida_por__isnull=True)
        contable_mes = pubs.filter(mes=periodo).aggregate(s=Sum("importe"))["s"] or CERO
        contable = pubs.filter(mes__gte=enero, mes__lte=periodo).aggregate(s=Sum("importe"))["s"] or CERO
        fiscal = fiscal_acumulada(a, periodo) - fiscal_acumulada(a, anterior)
        filas.append(dict(activo=a, categoria=CATEGORIAS[a.categoria], contable_mes=contable_mes, fiscal_mes=fiscal_del_mes(a, periodo),
                          contable=contable, fiscal=fiscal, diferencia=contable - fiscal, no_deducible=a.costo - a.moi_deducible,
                          meses=min(_entre(max(primer_mes_fiscal(a), enero), periodo), 12)))
    return dict(filas=filas, contable=sum((f["contable"] for f in filas), CERO), fiscal=sum((f["fiscal"] for f in filas), CERO),
                diferencia=sum((f["diferencia"] for f in filas), CERO), aviso=AVISO_FISCAL)


# ══════════════════════════════════════════════════════════════════ F06A.4 · Baja y venta
def proponer_baja(activo_id, clase, fecha, motivo, precio=None, iva=None, cuenta_por_cobrar=None, cuenta_resultado=None):
    """Arma la póliza de la baja o venta: sale el costo y la depreciación acumulada; el resultado es precio − valor en
    libros. Devuelve dict(activo, contenido, huella, costo, acumulada, valor_libros, precio, iva, resultado, version)."""
    a = Activo.objects.filter(pk=activo_id, estado="confirmado").first()
    if a is None:
        raise ErrorActivo("ACT-9", "Ese activo no existe o su ficha está anulada.")
    previa = _baja(a)
    if previa is not None:
        raise ErrorActivo("ACT-9", f"{a.clave} ya se dio de baja: {previa.poliza.folio}.")
    motivo = _texto(motivo, 400)
    if clase not in ("baja", "venta") or not isinstance(fecha, date) or not motivo:
        raise ErrorActivo("ACT-9", "Indica si es baja o venta, la fecha y el motivo.")
    if fecha < a.fecha_uso:
        raise ErrorActivo("ACT-9", f"{a.clave} empezó a usarse el {a.fecha_uso:%d/%m/%Y}: la baja no puede ser anterior.")
    impide = impedimentos_de_baja(a, fecha)
    if impide:
        raise ErrorActivo("ACT-9", impide)
    costo, acumulada = costo_y_acumulada(a, fecha)
    libros = costo - acumulada
    precio_ = _dinero(precio, "Precio de venta (sin IVA)", "ACT-9") if clase == "venta" else CERO
    iva_ = _dinero(iva, "IVA de la venta", "ACT-9", cero=True) if clase == "venta" else CERO
    resultado = precio_ - libros
    suc = a.sucursal if a.sucursal and sucursales.activa(fecha) else None
    lineas = []
    if acumulada:
        lineas.append(linea(a.cuenta_depreciacion_id, debe=str(acumulada)))
    if clase == "venta":
        cxc = _cuenta(cuenta_por_cobrar, cuentas_por_cobrar_de_inversion(), "Cuenta por cobrar de la venta (activo con clase de flujo «inversión»)")
        lineas.append(linea(cxc.codigo, debe=str(precio_ + iva_)))
    res = _cuenta(cuenta_resultado, cuentas_de_resultado(), "Cuenta de resultados de la baja o venta") if resultado else None
    if resultado < 0:
        lineas.append(linea(res.codigo, debe=str(-resultado), **({"sucursal": suc} if suc else {})))
    lineas.append(linea(a.cuenta_id, haber=str(costo)))
    if iva_:
        f = CuentaFuncion.objects.filter(funcion="iva.trasladado.no_cobrado").order_by("-version").first()
        if f is None:
            raise ErrorActivo("ACT-9", "La empresa no tiene definida la cuenta del IVA trasladado no cobrado: el contador la define en Cuentas.")
        lineas.append(linea(f.cuenta_id, haber=str(iva_)))
    if resultado > 0:
        lineas.append(linea(res.codigo, haber=str(resultado), **({"sucursal": suc} if suc else {})))
    version = ActivoBaja.objects.filter(activo=a, revertida_por__isnull=False).count() + 1
    que = "Venta" if clase == "venta" else "Baja"
    contenido = propuesta("diario", fecha.isoformat(), f"{que} de {a.clave} {a.descripcion}", ("BAJA_ACTIVO", a.clave, version, a.clave), lineas,
                          evidencia=motivo, baja_activo=dict(activo_id=a.id, clase=clase, precio=str(precio_), motivo=motivo))
    return dict(activo=a, clase=clase, fecha=fecha, contenido=contenido, huella=huella_propuesta(contenido), costo=costo, acumulada=acumulada,
                valor_libros=libros, precio=precio_, iva=iva_, resultado=resultado, version=version, motivo=motivo)


def validar_baja(activo_id, clase, fecha, motivo, huella_vista, rfc_ruta, periodo, **kw):
    """El contador valida la baja o venta que vio (huella). Un activo se da de baja una vez; repetir da 0 efectos."""
    b = proponer_baja(activo_id, clase, fecha, motivo, **kw)
    return contabilizar(b["contenido"], clave_idem=clave_idempotente(actual().rfc, "BAJA_ACTIVO", b["activo"].clave, b["version"]),
                        huella_vista=huella_vista, rfc_ruta=rfc_ruta, periodo=periodo)


# ══════════════════════════════════════════════════════════════════ Catálogo de activos y cuadre contra el mayor
def catalogo_de_activos(fecha):
    """Cada ficha con su estado, costo, depreciación acumulada y valor en libros a la fecha."""
    out = []
    for a in Activo.objects.select_related("cuenta").order_by("id"):
        costo, acumulada = costo_y_acumulada(a, fecha)
        acumulada = acumulada_historica(a, fecha)
        baja = _baja(a)
        aun_no = a.fecha_adquisicion > fecha                   # a esa fecha todavía no se había comprado: no está en el mayor
        fuera = a.estado == "anulado" or aun_no or (baja is not None and baja.fecha <= fecha)
        out.append(dict(activo=a, estado="Aún no adquirido" if aun_no and a.estado != "anulado" else estado_de(a, fecha),
                        categoria=CATEGORIAS[a.categoria], costo=costo, acumulada=acumulada,
                        libros=CERO if fuera else costo - acumulada, baja=baja, vigente=not fuera))
    return out


def cuadre(fecha):
    """Σ fichas = mayor, cuenta por cuenta: costo y depreciación acumulada. La diferencia es lo que falta por fichar (o una
    depreciación registrada a mano)."""
    fichas = {}
    for x in catalogo_de_activos(fecha):
        if not x["vigente"]:
            continue
        a = x["activo"]
        fichas[a.cuenta_id] = fichas.get(a.cuenta_id, CERO) + x["costo"]
        fichas[a.cuenta_depreciacion_id] = fichas.get(a.cuenta_depreciacion_id, CERO) + x["acumulada"]
    out = []
    for c in cuentas_de_costo() + cuentas_de_depreciacion():
        saldo = consultas.saldo(c.codigo, hasta=fecha)
        libros = saldo if c.naturaleza == "deudora" else -saldo
        f = fichas.get(c.codigo, CERO)
        if libros or f:
            out.append(dict(cuenta=c, libros=libros, fichas=f, diferencia=libros - f, coincide=libros == f))
    return out


# ══════════════════════════════════════════════════════════════════ HZ-19 · Declaración del contador
def declaracion(periodo):
    """La declaración vigente que cubre el periodo: la más reciente de ese periodo o de uno anterior."""
    return DeclaracionActivos.objects.filter(retirada_en__isnull=True, periodo__lte=periodo).order_by("-periodo").first()


@transaccion_empresa
def declarar(periodo, clase, texto=""):
    """El contador declara que la empresa no tiene activos fijos (o que los concilia fuera del sistema). Vale desde ese
    periodo mientras no se retire; con una ficha o una compra de activo en el libro, «sin activos» no se puede declarar."""
    _exigir("mantener_activos", "La declaración sobre los activos fijos la hace el contador.")
    ctx = actual()
    if clase not in CLASES_DECLARACION:
        raise ErrorActivo("ACT-7", "Elige qué se declara: sin activos fijos o conciliación fuera del sistema.")
    if not Periodo.objects.filter(anio_mes=periodo).exists():
        raise ErrorActivo("ACT-7", f"El periodo {periodo} no existe en esta empresa.")
    texto = _texto(texto, 600) or CLASES_DECLARACION[clase] + "."
    _, fin = consultas.limites(periodo)
    if clase == "sin_activos":
        fichas = Activo.objects.filter(estado="confirmado").count()
        compras = len(candidatos(fin))
        if fichas or compras:
            raise ErrorActivo("ACT-7", f"No se puede declarar «sin activos fijos»: hay {fichas} ficha(s) y {compras} compra(s) de activo sin "
                                       "ficha en el libro.")
    elif clase == "conciliacion_externa" and len(texto) < 20:
        raise ErrorActivo("ACT-7", "Di con qué se concilian los activos fuera del sistema (cédula, responsable, fecha).")
    vigente = DeclaracionActivos.objects.select_for_update().filter(periodo=periodo, retirada_en__isnull=True).first()
    if vigente is not None:
        if vigente.clase == clase:
            return vigente                                     # el mismo clic dos veces
        raise ErrorActivo("ACT-7", f"{nombre_periodo(periodo).capitalize()} ya tiene una declaración: retírala, con motivo, antes de hacer otra.")
    d = DeclaracionActivos.objects.create(periodo=periodo, clase=clase, texto=texto, declarada_por=ctx.nombre_usuario,
                                          declarada_en=timezone.now())
    registrar("ACTIVOS_DECLARACION", {"periodo": periodo, "clase": clase, "texto": texto})
    return d


@transaccion_empresa
def retirar_declaracion(declaracion_id, motivo):
    _exigir("mantener_activos", "La declaración sobre los activos fijos la retira el contador.")
    ctx = actual()
    motivo = _texto(motivo, 400)
    d = DeclaracionActivos.objects.select_for_update().filter(pk=declaracion_id, retirada_en__isnull=True).first()
    if d is None:
        raise ErrorActivo("ACT-7", "Esa declaración no existe o ya se retiró.")
    if not motivo:
        raise ErrorActivo("ACT-7", "Indica el motivo del retiro.")
    DeclaracionActivos.objects.filter(pk=d.pk).update(retirada_en=timezone.now(), retirada_por=ctx.nombre_usuario, motivo_retiro=motivo)
    registrar("ACTIVOS_DECLARACION_RETIRADA", {"periodo": d.periodo, "clase": d.clase, "motivo": motivo})
    d.refresh_from_db()
    return d


def estado_para_cierre(periodo):
    """Lo que F07 pregunta antes de cerrar: ¿los activos están al corriente, falta algo o la empresa lo declaró?

    estado: «al_corriente» · «pendiente» (compras sin ficha o cuotas sin validar) · «declarado» · «sin_declarar».
    """
    _, fin = consultas.limites(periodo)
    fichas = list(Activo.objects.filter(estado="confirmado").order_by("id"))
    compras = candidatos(fin)
    decl = declaracion(periodo)
    if decl is not None and decl.clase == "conciliacion_externa":
        return dict(estado="declarado", declaracion=decl, compras=compras, cuotas=[],
                    mensaje=f"Los activos se concilian fuera del sistema: {decl.texto} (declaró {decl.declarada_por}).")
    if not fichas and not compras:
        if decl is not None:
            return dict(estado="declarado", declaracion=decl, compras=[], cuotas=[],
                        mensaje=f"Sin activos fijos: {decl.texto} (declaró {decl.declarada_por} desde {nombre_periodo(decl.periodo)}).")
        return dict(estado="sin_declarar", declaracion=None, compras=[], cuotas=[],
                    mensaje="La empresa no tiene fichas de activo: falta la declaración del contador «sin activos fijos» (HZ-19).")
    faltan = []
    for a in fichas:
        baja = _baja(a)
        publicados = set(Depreciacion.objects.filter(activo=a, revertida_por__isnull=True).values_list("mes", flat=True))
        for c in plan(a):
            if c.mes > periodo:
                break
            if c.mes not in publicados and (baja is None or c.mes < _mes(baja.fecha)):
                faltan.append((a, c))
    if compras or faltan:
        partes = ([f"{len(compras)} compra(s) de activo sin ficha"] if compras else []) + \
                 ([f"{len(faltan)} cuota(s) de depreciación sin validar"] if faltan else [])
        return dict(estado="pendiente", declaracion=decl, compras=compras, cuotas=faltan, mensaje="Activos fijos: " + " y ".join(partes) + ".")
    return dict(estado="al_corriente", declaracion=decl, compras=[], cuotas=[],
                mensaje=f"Activos fijos al corriente: {len(fichas)} ficha(s), cuotas validadas hasta {nombre_periodo(periodo)}.")


def ultima_cuota(a):
    return Depreciacion.objects.filter(activo=a, revertida_por__isnull=True).aggregate(m=Max("mes"))["m"]
