"""F04FX · Dólares (M34 · biblia §9 · A07 · A54 · prototipo B-26).

Una partida en moneda extranjera pasa por tres momentos —reconocimiento, liquidación y valuación— y en cada uno se ven
las unidades originales, el tipo de cambio con su fuente y el equivalente en pesos.

  · F04FX.1  `tipo_cambio`: cada tipo con fuente, tres fechas (determinación, publicación, uso) y finalidad contable o
             fiscal (RQ-35). Sin tipo registrado la propuesta espera (C08).
  · F04FX.2  Liquidación: diferencia realizada = pesos pagados o cobrados − valor en libros de la porción.
  · F04FX.3  Valuación de cierre, única por partida y mes, reservada al contador; política DEC-37 con vigencia.
  · F04FX.4  Banco en dólares y el renglón «efecto por cambios en el valor del efectivo» del flujo (NIF B-2).

Nada de aquí escribe en el diario: arma propuestas que publica `contabilizar()`, una por una.
"""
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal

from django.db import connection

from despacho import calendario, reloj
from despacho.bitacora import registrar, transaccion_empresa
from despacho.contexto import actual, candado
from despacho.permisos import puede

from . import consultas, parametros
from .catalogo import crear_cuenta
from .contabilidad import (CENT, CERO, SEIS, _decimal_estricto, clave_idempotente, contabilizar, fm, huella_propuesta, iva_de_aplicacion,
                           linea, nombre_periodo, proponer_contrapartida, propuesta, unidades_y_libros, valor_en_libros)
from .models import (Aplicacion, ControlTercero, Cuenta, CuentaBancaria, CuentaFuncion, DocumentoCartera, DocumentoFiscal, Moneda,
                     TerceroRol, TipoCambio, Valuacion)

FINALIDADES = {"contable": "Contable (NIF B-15)", "fiscal": "Fiscal (art. 20 CFF)"}
FUENTE_DE = {"contable": "FIX", "fiscal": "DOF"}           # el tipo publicado; banco y pactado van en la línea, con su evidencia
NOMBRE_FUENTE = {"FIX": "FIX publicado", "DOF": "DOF", "banco": "banco", "pactado": "pactado", "libros": "valor en libros"}
FUNCION_PERDIDA, FUNCION_UTILIDAD = "cambiaria.perdida", "cambiaria.utilidad"
CUENTAS_RESULTADO = ((FUNCION_PERDIDA, "701-01-000"), (FUNCION_UTILIDAD, "702-01-000"))
POLITICA = "valuacion.con_reversion"
FALTA_TIPO = "Pendiente: falta tipo de cambio"


class ErrorDolares(ValueError):
    def __init__(self, codigo, mensaje):
        super().__init__(f"{codigo} · {mensaje}")
        self.codigo, self.mensaje = codigo, mensaje


def _registro():
    return actual().empresa.moneda_registro


def fmt_tc(valor):
    """17.700000 → «17.70»; 17.123456 → «17.123456»: al menos dos decimales, sin ceros de relleno."""
    texto = format(Decimal(valor).normalize(), "f")
    entero, _, dec = texto.partition(".")
    return f"{entero}.{dec.ljust(2, '0')}"


def _siguiente_habil(d):
    d += timedelta(days=1)
    while not calendario.es_habil(d):
        d += timedelta(days=1)
    return d


# ══════════════════════════════════════════════════════════════════ Habilitar una moneda en la empresa
@transaccion_empresa
def habilitar_moneda(moneda="USD"):
    """El contador habilita la moneda antes de aceptar operaciones en ella: cuentas de control por tercero y moneda
    (clientes y proveedores) y cuentas de función del resultado cambiario. Idempotente: devuelve lo que creó."""
    from . import preparacion
    ctx = actual()
    if not puede(ctx.rol, "habilitar_moneda"):
        raise ErrorDolares("FX-PERMISO", "La moneda extranjera de la empresa la habilita el contador.")
    moneda = str(moneda or "").upper()
    if moneda == _registro() or not Moneda.objects.filter(codigo=moneda).exists():
        raise ErrorDolares("FX-MONEDA", f"La moneda «{moneda}» no está dada de alta o es la moneda de registro.")
    hecho = []
    for rol in ("cliente", "proveedor"):
        if ControlTercero.objects.filter(rol=rol, moneda=moneda).exists():
            continue
        base = ControlTercero.objects.filter(rol=rol, moneda=_registro()).select_related("cuenta_padre").first()
        if base is None:
            raise ErrorDolares("FX-CUENTA", f"No hay cuenta de control de {rol} en {_registro()}: aplica primero el catálogo.")
        mayor = base.cuenta_padre_id[:3]
        nombre = f"{base.cuenta_padre.nombre.split(' ')[0]} {moneda}"
        cta = Cuenta.objects.filter(codigo__startswith=mayor + "-", nivel=2, moneda=moneda, afectable=False).order_by("codigo").first()
        if cta is None:
            usados = set(Cuenta.objects.filter(codigo__startswith=mayor + "-", nivel=2).values_list("codigo", flat=True))
            codigo = next(f"{mayor}-{n:02d}-000" for n in range(2, 100) if f"{mayor}-{n:02d}-000" not in usados)
            cta = crear_cuenta(codigo=codigo, nombre=nombre, afectable=False, moneda=moneda)
        ControlTercero.objects.create(rol=rol, moneda=moneda, cuenta_padre=cta, prefijo=nombre)
        hecho.append(f"{cta.codigo} {nombre}")
    for funcion, codigo in CUENTAS_RESULTADO:
        if CuentaFuncion.objects.filter(funcion=funcion).exists():
            continue
        if not Cuenta.objects.filter(codigo=codigo, afectable=True, estado="activa").exists():
            raise ErrorDolares("FX-CUENTA", f"Falta la cuenta {codigo} para «{funcion}»: créala o define la función en otra cuenta.")
        preparacion.definir_funcion(funcion, codigo, f"Habilitación de {moneda} (F04FX)")
        hecho.append(f"{funcion} → {codigo}")
    if hecho:
        registrar("MONEDA_HABILITADA", {"moneda": moneda, "creado": hecho})
    return hecho


def moneda_habilitada(moneda="USD"):
    return (ControlTercero.objects.filter(moneda=moneda).count() >= 2
            and CuentaFuncion.objects.filter(funcion__in=(FUNCION_PERDIDA, FUNCION_UTILIDAD)).count() == 2)


def _resultado():
    f = {x.funcion: x.cuenta_id for x in CuentaFuncion.objects.filter(funcion__in=(FUNCION_PERDIDA, FUNCION_UTILIDAD))}
    if len(f) != 2:
        raise ErrorDolares("FX-CUENTA", "Faltan las cuentas de función del resultado cambiario: el contador habilita la moneda extranjera.")
    return f[FUNCION_PERDIDA], f[FUNCION_UTILIDAD]


# ══════════════════════════════════════════════════════════════════ F04FX.1 · Tipos de cambio (RQ-35)
@dataclass
class ResultadoTipo:
    tipo: TipoCambio
    nuevo: bool
    repreparadas: int = 0


def tipo(moneda, fecha, finalidad="contable"):
    """El tipo vigente para convertir las operaciones de ese día con esa finalidad, o None («lo que falta se ve»)."""
    return TipoCambio.objects.filter(moneda=moneda, finalidad=finalidad, fecha=fecha, estado="vigente").first()


@transaccion_empresa
def registrar_tipo(moneda, fecha, valor, *, finalidad="contable", referencia, determinacion=None, publicacion=None, motivo=""):
    """Registra el tipo de cambio de un día con su fuente y sus tres fechas. No se edita: si cambia, el anterior queda
    sustituido y el nuevo dice por qué. Repetir el mismo registro: 0 efectos.

    Contable: el FIX determinado ese día (en día inhábil, el contador dice de qué día hábil es el que se usa).
    Fiscal: el publicado en el DOF el día hábil anterior (art. 20 CFF)."""
    ctx = actual()
    if finalidad not in FINALIDADES:
        raise ErrorDolares("TC-DATOS", "La finalidad del tipo de cambio es contable o fiscal.")
    if not puede(ctx.rol, "definir_tipo_cambio" if finalidad == "contable" else "definir_tipo_fiscal"):
        raise ErrorDolares("TC-PERMISO", "El tipo contable lo registra el contador; el fiscal, el fiscalista o el contador.")
    moneda = str(moneda or "").upper()
    if moneda == _registro() or not Moneda.objects.filter(codigo=moneda).exists():
        raise ErrorDolares("TC-DATOS", f"La moneda «{moneda}» no está dada de alta o es la moneda de registro.")
    v = _decimal_estricto(valor)
    if v is None or v <= 0 or v != v.quantize(SEIS) or v >= 10000:
        raise ErrorDolares("TC-DATOS", "El tipo de cambio es un decimal mayor que cero con hasta seis decimales, por ejemplo 17.7000.")
    v = v.quantize(SEIS)
    referencia, motivo = " ".join(str(referencia or "").split()), " ".join(str(motivo or "").split())
    if not isinstance(fecha, date) or not referencia:
        raise ErrorDolares("TC-DATOS", "Indica la fecha de uso y dónde consta el tipo (DOF del día, comunicado del banco central).")
    if fecha > reloj.hoy():
        raise ErrorDolares("TC-FECHA", f"El {fecha:%d/%m/%Y} es una fecha futura: su tipo de cambio todavía no existe.")
    if finalidad == "contable":
        if determinacion is None and not calendario.es_habil(fecha):
            raise ErrorDolares("TC-FECHA", f"El {fecha:%d/%m/%Y} es inhábil ({calendario.motivo_inhabil(fecha)}): indica de qué día hábil es "
                                           "el tipo que se usará.")
        determinacion = determinacion or fecha
        publicacion = publicacion or _siguiente_habil(determinacion)
    else:
        publicacion = publicacion or calendario.habil_anterior(fecha)
        determinacion = determinacion or calendario.habil_anterior(publicacion)
    if not (calendario.es_habil(determinacion) and calendario.es_habil(publicacion)) or determinacion > publicacion or determinacion > fecha:
        raise ErrorDolares("TC-FECHA", "El tipo se determina y se publica en días hábiles, y no se usa antes de determinarse (N-11).")
    fuente = FUENTE_DE[finalidad]
    candado(f"tc|{moneda}|{finalidad}|{fecha}")
    vigente = tipo(moneda, fecha, finalidad)
    if vigente is not None:
        if (vigente.valor, vigente.fecha_determinacion, vigente.fecha_publicacion) == (v, determinacion, publicacion):
            return ResultadoTipo(vigente, False)
        if not motivo:
            raise ErrorDolares("TC-MOTIVO", f"Ya hay un tipo {finalidad} de {moneda} para el {fecha:%d/%m/%Y} ({fmt_tc(vigente.valor)}): "
                                            "para sustituirlo indica el motivo.")
        TipoCambio.objects.filter(pk=vigente.pk).update(estado="sustituido")
    nuevo = TipoCambio.objects.create(moneda=moneda, finalidad=finalidad, fecha=fecha, fecha_determinacion=determinacion,
                                      fecha_publicacion=publicacion, valor=v, fuente=fuente, referencia=referencia, sustituye_a=vigente,
                                      motivo=motivo if vigente is not None else "", registrado_por=ctx.nombre_usuario)
    registrar("TIPO_CAMBIO_REGISTRADO", {"moneda": moneda, "finalidad": finalidad, "fecha": fecha.isoformat(), "valor": str(v), "fuente": fuente,
                                         "determinacion": determinacion.isoformat(), "publicacion": publicacion.isoformat(),
                                         "referencia": referencia, "sustituye": str(vigente.valor) if vigente else None, "motivo": motivo})
    n = 0
    if finalidad == "contable":
        # Las propuestas que esperaban este tipo se preparan de nuevo: dejan de estar pendientes.
        from . import preparacion
        for doc in DocumentoFiscal.objects.filter(moneda=moneda, fecha_economica=fecha):
            antes = preparacion.propuesta_viva(doc)
            if antes is not None and antes.estado != "validada":
                preparacion.preparar(doc)
                n += 1
    return ResultadoTipo(nuevo, True, n)


def tipos(desde=None, hasta=None):
    q = TipoCambio.objects.all()
    if desde is not None:
        q = q.filter(fecha__gte=desde)
    if hasta is not None:
        q = q.filter(fecha__lte=hasta)
    return list(q.order_by("-fecha", "moneda", "finalidad", "-id"))


# ══════════════════════════════════════════════════════════════════ Reconocimiento: el CFDI en moneda extranjera
def convertir(contenido, moneda, fecha):
    """Convierte a pesos una propuesta armada en la moneda del CFDI: cada línea conserva sus unidades y lleva el tipo
    contable del día con su fuente. Sin tipo registrado no hay pesos: la propuesta queda pendiente (C08, F3).
    Devuelve (contenido, pendiente)."""
    tc = tipo(moneda, fecha)
    cargos = abonos = CERO
    tercero = {}
    for l in contenido["lineas"]:
        lado = "debe" if Decimal(str(l.get("debe") or 0)) > 0 else "haber"
        unidades = Decimal(str(l.get(lado) or 0)).quantize(CENT)
        pesos = (unidades * tc.valor).quantize(CENT, ROUND_HALF_UP) if tc is not None else CERO
        l.update(moneda=moneda, importe_original=f"{unidades:.2f}", debe="0.00", haber="0.00")
        l[lado] = f"{pesos:.2f}"
        if tc is not None:
            l.update(tipo_cambio=str(tc.valor), tc_fuente="FIX")
            cargos, abonos = cargos + (pesos if lado == "debe" else CERO), abonos + (pesos if lado == "haber" else CERO)
        if l.get("documento"):
            tercero[l["documento"]] = pesos
    for a in contenido.get("altas") or []:
        a["total_original"] = a["total"]
        a["total"] = f"{tercero.get(a['folio'], CERO):.2f}"
        for k in ("iva", "iva_pendiente"):
            if a.get(k) not in (None, "") and tc is not None:
                a[k] = f"{(Decimal(str(a[k])) * tc.valor).quantize(CENT, ROUND_HALF_UP):.2f}"
    if tc is None:
        return contenido, (f"{FALTA_TIPO} de {moneda} del {fecha:%d/%m/%Y}: el contador lo registra con su fuente y sus fechas (C08).")
    if cargos != abonos and all(l.get("cuenta") for l in contenido["lineas"]):
        # Cada línea se convierte a dos decimales: si la suma se va por centavos, el redondeo queda a la vista.
        perdida, utilidad = _resultado()
        dif = cargos - abonos
        contenido["lineas"].append(linea(utilidad if dif > 0 else perdida, concepto="Redondeo de conversión",
                                         **{"haber" if dif > 0 else "debe": f"{abs(dif):.2f}"}))
    contenido["concepto"] = f"{contenido['concepto']} · {moneda} a {fmt_tc(tc.valor)} ({NOMBRE_FUENTE[tc.fuente]})"
    return contenido, ""


# ══════════════════════════════════════════════════════════════════ F04FX.2 · Liquidación (layout con moneda extranjera)
def reglas_de_layout(h, naturaleza, apls, desg, publicado, tc=None, tc_fuente=None):
    """Qué tipo de cambio lleva el layout de un movimiento. Devuelve (tipo, fuente) o (None, None) si todo es en pesos.

    · Banco en pesos y facturas en dólares: el layout dice cuántos dólares de cada factura cubre el movimiento; el tipo
      es el implícito del banco (pesos ÷ unidades).
    · Banco en dólares: el tipo del día registrado (FIX) o el que el banco aplicó, con su evidencia."""
    registro = _registro()
    cb = h.cuenta_bancaria
    monedas = {d.moneda for d, _ in apls}
    if cb.moneda == registro and monedas <= {registro}:
        if tc not in (None, ""):
            raise ErrorDolares("LAY-MONEDA", "Este movimiento es en pesos contra facturas en pesos: no lleva tipo de cambio.")
        return None, None
    if publicado:
        raise ErrorDolares("LAY-MONEDA", "La rectificación de un movimiento en moneda extranjera no está habilitada: la registra el contador "
                                         "con una póliza.")
    if len(monedas) > 1 or (apls and desg) or naturaleza in ("traspaso", "caja", "anticipo", "prestamo"):
        raise ErrorDolares("LAY-MONEDA", "En moneda extranjera un movimiento se aplica a facturas de una sola moneda o se desglosa por cuenta; "
                                         "traspasos, caja, anticipos y préstamos en otra moneda los registra el contador.")
    if cb.moneda == registro:
        unidades = sum((i for _, i in apls), CERO)
        return (h.importe / unidades).quantize(SEIS, ROUND_HALF_UP), "banco"
    if monedas and monedas != {cb.moneda}:
        raise ErrorDolares("LAY-MONEDA", f"{cb.alias} se lleva en {cb.moneda}: sus movimientos se aplican a facturas en {cb.moneda}.")
    if tc in (None, ""):
        publicado_hoy = tipo(cb.moneda, h.fecha)
        if publicado_hoy is None:
            raise ErrorDolares("LAY-TC", f"Falta tipo de cambio de {cb.moneda} del {h.fecha:%d/%m/%Y} (C08): el contador lo registra, o indica "
                                         "el tipo que aplicó el banco con su evidencia.")
        return publicado_hoy.valor, "FIX"
    v = _decimal_estricto(tc)
    if v is None or v <= 0 or v != v.quantize(SEIS) or tc_fuente not in ("banco", "pactado"):
        raise ErrorDolares("LAY-TC", "El tipo del movimiento es un decimal con hasta seis decimales y su fuente es «banco» o «pactado».")
    return v.quantize(SEIS), tc_fuente


def liquidacion(h, lay, referencia_banco=None):
    """Líneas de un movimiento con moneda extranjera: (líneas sin el banco, aplicaciones, línea del banco).

    La partida sale a su valor en libros (porción de las unidades); la diferencia contra los pesos del movimiento es
    pérdida o utilidad cambiaria realizada. El IVA se traslada en pesos históricos, proporcional a las unidades (DEC-41)."""
    registro = _registro()
    cb = h.cuenta_bancaria
    tc, fuente = lay.tipo_cambio, lay.tc_fuente
    filas = list(lay.aplicaciones.select_related("documento").order_by("linea"))
    apls = [(x.documento, x.importe) for x in filas if x.documento_id is not None]
    desg = [(x.cuenta_id, x.importe, x.concepto) for x in filas if x.documento_id is None]
    lado = "debe" if h.es_abono else "haber"
    contra = "haber" if h.es_abono else "debe"
    if cb.moneda != registro:
        pesos_banco = (h.importe * tc).quantize(CENT, ROUND_HALF_UP)
        banco = linea(cb.cuenta_id, documento=h.clave, moneda=cb.moneda, importe_original=f"{h.importe:.2f}", tipo_cambio=str(tc),
                      tc_fuente=fuente, **{lado: f"{pesos_banco:.2f}"})
    else:
        pesos_banco = h.importe
        unidades = sum((i for _, i in apls), CERO)
        moneda = apls[0][0].moneda
        if (unidades * tc).quantize(CENT, ROUND_HALF_UP) == h.importe:
            banco = linea(cb.cuenta_id, documento=h.clave, moneda=moneda, importe_original=f"{unidades:.2f}", tipo_cambio=str(tc),
                          tc_fuente=fuente, **{lado: f"{h.importe:.2f}"})
        else:
            banco = linea(cb.cuenta_id, documento=h.clave, concepto=f"{moneda} {fm(unidades)} por {fm(h.importe)} (tipo {fmt_tc(tc)})",
                          **{lado: f"{h.importe:.2f}"})
    perdida, utilidad = _resultado()
    cargos, abonos, aplicaciones = [], [], []
    en_libros = CERO
    if apls:
        cobro = apls[0][0].tipo == "CXC"
        saldo, saldo_o, pend = {}, {}, {}
        iva_total = CERO
        for d, u in apls:
            s, so = saldo.get(d.id, d.insoluto), saldo_o.get(d.id, d.insoluto_original)
            p = pend.get(d.id, d.iva_pendiente - d.iva_en_transito)
            libros = valor_en_libros(s, so, u)
            iva = iva_de_aplicacion(d.total_original, d.iva, so, p, u)
            saldo[d.id], saldo_o[d.id], pend[d.id] = s - libros, so - u, p - iva
            en_libros += libros
            iva_total += iva
            (abonos if cobro else cargos).append(linea(
                d.cuenta_id, documento=d.folio, moneda=d.moneda, importe_original=f"{u:.2f}",
                tipo_cambio=str((libros / u).quantize(SEIS, ROUND_HALF_UP)), tc_fuente="libros", **{contra: f"{libros:.2f}"}))
            aplicaciones.append(dict(documento_id=d.id, importe=f"{libros:.2f}", importe_original=f"{u:.2f}", tercero_id=d.tercero_id,
                                     mov_id=h.clave, clase="cobro" if cobro else "pago", iva=f"{iva:.2f}"))
        if iva_total:
            f_pend = CuentaFuncion.objects.filter(funcion="iva.trasladado.no_cobrado" if cobro else "iva.acreditable.pendiente").first()
            f_real = CuentaFuncion.objects.filter(funcion="iva.trasladado.cobrado" if cobro else "iva.acreditable.pagado").first()
            if f_pend is None or f_real is None:
                raise ErrorDolares("FX-CUENTA", "Faltan las cuentas de función del IVA (pendiente y cobrado o pagado): las define el contador.")
            if cobro:
                cargos.insert(0, linea(f_pend.cuenta_id, debe=f"{iva_total:.2f}"))
                abonos.append(linea(f_real.cuenta_id, haber=f"{iva_total:.2f}"))
            else:
                cargos.append(linea(f_real.cuenta_id, debe=f"{iva_total:.2f}"))
                abonos.append(linea(f_pend.cuenta_id, haber=f"{iva_total:.2f}"))
        concepto_dif = "realizada"
    else:
        for cuenta, u, concepto in desg:
            pesos = (u * tc).quantize(CENT, ROUND_HALF_UP)
            en_libros += pesos
            ref = referencia_banco if CuentaBancaria.objects.filter(cuenta_id=cuenta).exists() else None
            (abonos if h.es_abono else cargos).append(linea(
                cuenta, concepto=concepto, moneda=cb.moneda, importe_original=f"{u:.2f}", tipo_cambio=str(tc), tc_fuente=fuente,
                **({"documento": ref} if ref else {}), **{contra: f"{pesos:.2f}"}))
        concepto_dif = "por redondeo de conversión"
    # Entra más de lo que valía en libros (cobro) o sale menos (pago): utilidad. Lo contrario: pérdida.
    resultado = (pesos_banco - en_libros) * (1 if h.es_abono else -1)
    if resultado > 0:
        abonos.append(linea(utilidad, concepto=f"Utilidad cambiaria {concepto_dif}", haber=f"{resultado:.2f}"))
    elif resultado < 0:
        cargos.append(linea(perdida, concepto=f"Pérdida cambiaria {concepto_dif}", debe=f"{-resultado:.2f}"))
    return cargos + abonos, aplicaciones, banco


# ══════════════════════════════════════════════════════════════════ F04FX.3 · Valuación de cierre (DEC-37 · B-26)
@dataclass
class Partida:
    clave: str                    # «DOC-<id>» o el código de la cuenta
    clase: str                    # documento | cuenta
    nombre: str
    referencia: str
    cuenta: str
    moneda: str
    signo: int                    # 1 activo · −1 pasivo
    unidades: Decimal
    libros: Decimal | None
    tipo: TipoCambio | None = None
    valuado: Decimal | None = None
    diferencia: Decimal | None = None
    estado: str = "por_validar"   # por_validar | valuada | revertida | sin_tipo | sin_diferencia | posterior
    valuacion: Valuacion | None = None
    documento: DocumentoCartera | None = None
    contenido: dict | None = None
    huella: str = ""
    version: int = 1              # valuaciones de la partida deshechas en el mismo mes + 1

    @property
    def efecto(self):
        """Efecto en resultados: positivo utilidad, negativo pérdida."""
        return None if self.diferencia is None else self.diferencia * self.signo

    @property
    def es_perdida(self):
        return self.efecto is not None and self.efecto < 0


def politica(fecha):
    """DEC-37 · «sin_reversion» (por omisión) o «con_reversion», según el parámetro vigente a la fecha."""
    return "con_reversion" if parametros.entero(POLITICA, fecha) == 1 else "sin_reversion"


def definir_politica(con_reversion, fuente, desde):
    """El contador elige la política de la empresa; queda con fuente y vigencia. Las dos dan el mismo resultado acumulado."""
    parametros.definir(POLITICA, "1" if con_reversion else "0", fuente, desde)


def _origen(periodo, clave):
    return f"{periodo}|{clave}"


def _contenido_valuacion(p, periodo, fin):
    perdida, utilidad = _resultado()
    monto = abs(p.diferencia)
    extra = {"documento": p.referencia} if p.clase == "documento" else {}
    partida = linea(p.cuenta, moneda=p.moneda, concepto=f"{p.moneda} {fm(p.unidades)} a {fmt_tc(p.tipo.valor)}", **extra,
                    **{"debe" if p.efecto > 0 else "haber": f"{monto:.2f}"})     # sube un activo o baja un pasivo: cargo
    if p.efecto > 0:
        resultado = linea(utilidad, concepto="Utilidad cambiaria por valuación", haber=f"{monto:.2f}")
    else:
        resultado = linea(perdida, concepto="Pérdida cambiaria por valuación", debe=f"{monto:.2f}")
    lineas = [partida, resultado] if Decimal(partida["debe"]) > 0 else [resultado, partida]
    val = dict(unidades=f"{p.unidades:.2f}", tipo_cambio=str(p.tipo.valor), diferencia=f"{p.diferencia:.2f}")
    val.update({"documento_id": p.documento.id} if p.clase == "documento" else {"cuenta": p.cuenta})
    return propuesta("valuacion", fin.isoformat(), f"Valuación de {p.referencia}: {p.moneda} {fm(p.unidades)} a {fmt_tc(p.tipo.valor)}",
                     dict(tipo="VALUACION", origen=_origen(periodo, p.clave), version=p.version, referencia=f"{p.referencia} · {periodo}"),
                     lineas,
                     evidencia=f"Tipo de cierre {fmt_tc(p.tipo.valor)} ({NOMBRE_FUENTE[p.tipo.fuente]}) del {fin:%d/%m/%Y}: {p.tipo.referencia}",
                     valuaciones=[val])


def partidas(periodo):
    """Partidas monetarias en moneda extranjera al cierre del periodo: documentos con saldo y cuentas de efectivo.
    Cada una con unidades, valor en libros, tipo de cierre, valor valuado y diferencia; y su propuesta si falta valuarla."""
    _, fin = consultas.limites(periodo)
    registro = _registro()
    salida = []
    vals = {(v.documento_id, v.cuenta_id): v for v in Valuacion.objects.filter(periodo=periodo, revertida_por__isnull=True)
            .select_related("poliza", "tipo_cambio_ref")}
    # Una valuación revertida dentro del mismo mes se deshizo (una corrección): la partida se valúa de nuevo, como versión
    # siguiente. La que se revierte ya en el mes siguiente (día 1, DEC-37) sigue siendo la valuación de este cierre.
    revertidas, deshechas = {}, {}
    for v in (Valuacion.objects.filter(periodo=periodo, revertida_por__isnull=False).select_related("poliza", "tipo_cambio_ref", "revertida_por")
              .order_by("id")):
        k = (v.documento_id, v.cuenta_id)
        if v.revertida_por.fecha_economica > fin:
            revertidas[k] = v
        else:
            deshechas[k] = deshechas.get(k, 0) + 1
    tipos_cierre = {}

    def cierre(moneda):
        if moneda not in tipos_cierre:
            tipos_cierre[moneda] = tipo(moneda, fin)
        return tipos_cierre[moneda]

    def completar(p, v):
        p.version = deshechas.get((p.documento.id if p.documento is not None else None, p.cuenta), 0) + 1
        if v is not None:
            p.unidades, p.libros, p.tipo, p.valuado, p.diferencia = v.unidades, v.valor_libros, v.tipo_cambio_ref, v.valor_valuado, v.diferencia
            p.valuacion, p.estado = v, "valuada" if v.revertida_por_id is None else "revertida"
        elif p.estado != "posterior":
            p.tipo = cierre(p.moneda)
            if p.tipo is None:
                p.estado = "sin_tipo"
            else:
                p.valuado = (p.unidades * p.tipo.valor).quantize(CENT, ROUND_HALF_UP)
                p.diferencia = p.valuado - p.libros
                p.estado = "sin_diferencia" if p.diferencia == 0 else "por_validar"
        if p.diferencia:
            p.contenido = _contenido_valuacion(p, periodo, fin)
            p.huella = huella_propuesta(p.contenido)
        salida.append(p)

    docs = DocumentoCartera.objects.filter(total_original__isnull=False, fecha__lte=fin).select_related("tercero").order_by("tipo", "fecha", "id")
    for d in docs:
        v = vals.get((d.id, d.cuenta_id)) or revertidas.get((d.id, d.cuenta_id))
        despues = list(Aplicacion.objects.filter(documento=d, fecha_efecto__gt=fin))
        unidades = d.insoluto_original + sum((a.importe_original or CERO for a in despues), CERO)
        if v is None and unidades <= 0:
            continue
        p = Partida(clave=f"DOC-{d.id}", clase="documento", nombre=f"{'Cliente' if d.tipo == 'CXC' else 'Proveedor'} · {d.tercero.nombre}",
                    referencia=d.folio, cuenta=d.cuenta_id, moneda=d.moneda, signo=1 if d.tipo == "CXC" else -1, unidades=unidades,
                    libros=d.insoluto, documento=d)
        if v is None and (despues or Valuacion.objects.filter(documento=d, fecha__gt=fin).exists()):
            p.estado, p.libros = "posterior", None
        completar(p, v)
    de_terceros = set(TerceroRol.objects.values_list("subcuenta_id", flat=True))
    for cta in Cuenta.objects.filter(afectable=True).exclude(moneda=registro).order_by("codigo"):
        if cta.codigo in de_terceros:
            continue
        signo = 1 if cta.naturaleza == "deudora" else -1
        unidades, libros = (x * signo for x in unidades_y_libros(cta.codigo, fin))
        v = vals.get((None, cta.codigo)) or revertidas.get((None, cta.codigo))
        if v is None and unidades <= 0:
            continue
        completar(Partida(clave=cta.codigo, clase="cuenta", nombre=cta.nombre, referencia=cta.codigo, cuenta=cta.codigo, moneda=cta.moneda,
                          signo=signo, unidades=unidades, libros=libros), v)
    return salida


def validar_valuacion(periodo, clave, huella_vista, rfc_ruta):
    """El contador valida UNA valuación: la de la partida que vio, con su huella. Repetirla no genera otra póliza."""
    p = next((x for x in partidas(periodo) if x.clave == clave), None)
    if p is None or p.contenido is None:
        raise ErrorDolares("VAL-PARTIDA", "Esa partida no tiene valuación por validar en este periodo "
                                          "(sin unidades, sin tipo de cierre o sin diferencia).")
    rfc = actual().rfc
    return contabilizar(p.contenido, clave_idem=clave_idempotente(rfc, "VALUACION", _origen(periodo, clave), p.version),
                        huella_vista=huella_vista,
                        rfc_ruta=rfc_ruta, periodo=periodo)


def reversiones(periodo):
    """DEC-37 con reversión: valuaciones del mes anterior que se revierten el día 1 de este periodo, cada una con su propuesta."""
    anterior = consultas.periodo_anterior(periodo)
    ini, _ = consultas.limites(periodo)
    salida = []
    for v in Valuacion.objects.filter(periodo=anterior, politica="con_reversion").select_related("poliza", "documento", "revertida_por"):
        ref = v.documento.folio if v.documento_id else v.cuenta_id
        contenido = proponer_contrapartida(v.poliza, ini.isoformat(), f"Reversión del día 1 de la valuación de {ref} (DEC-37)")
        salida.append(dict(valuacion=v, referencia=ref, contenido=contenido, huella=huella_propuesta(contenido), hecha=v.revertida_por))
    return salida


def revertir_valuacion(periodo, valuacion_id, huella_vista, rfc_ruta):
    r = next((x for x in reversiones(periodo) if x["valuacion"].id == valuacion_id), None)
    if r is None:
        raise ErrorDolares("VAL-POLITICA", "Esa valuación no se revierte: la política vigente cuando se validó es sin reversión (DEC-37).")
    rfc = actual().rfc
    return contabilizar(r["contenido"], clave_idem=clave_idempotente(rfc, "REVERSION", r["valuacion"].poliza_id, 1), huella_vista=huella_vista,
                        rfc_ruta=rfc_ruta, periodo=periodo)


# ══════════════════════════════════════════════════════════════════ F04FX.4 · Flujo con efecto cambiario (NIF B-2 · RQ-34)
def flujo_de_efectivo(desde, hasta):
    """Flujo directo del periodo por la contrapartida de cada póliza de efectivo: operación, inversión, financiamiento
    y, en renglón aparte, el efecto por cambios en el valor del efectivo (la valuación del efectivo en moneda
    extranjera). Los movimientos entre cuentas de efectivo son internos y no suman."""
    with connection.cursor() as c:
        c.execute("SELECT p.id, p.tipo, k.clase_flujo, sum(l.debe - l.haber) FROM poliza_linea l JOIN poliza p ON p.id = l.poliza_id "
                  "JOIN cuenta k ON k.codigo = l.cuenta WHERE p.fecha_economica BETWEEN %s AND %s AND p.tipo <> 'apertura' "
                  "GROUP BY p.id, p.tipo, k.clase_flujo", [desde, hasta])
        filas = c.fetchall()
        c.execute("SELECT coalesce(sum(l.debe - l.haber), 0) FROM poliza_linea l JOIN poliza p ON p.id = l.poliza_id "
                  "JOIN cuenta k ON k.codigo = l.cuenta WHERE k.clase_flujo = 'efectivo' AND (p.fecha_economica < %s OR "
                  "(p.tipo = 'apertura' AND p.fecha_economica <= %s))", [desde, hasta])
        inicial = c.fetchone()[0]
    por_poliza = {}
    for pid, tipo_p, clase, neto in filas:
        por_poliza.setdefault((pid, tipo_p), {})[clase] = neto
    r = dict(operacion=CERO, inversion=CERO, financiamiento=CERO, efecto_cambiario=CERO)
    for (pid, tipo_p), clases in por_poliza.items():
        efectivo = clases.get("efectivo", CERO)
        if efectivo == 0:
            continue
        if tipo_p == "valuacion":
            r["efecto_cambiario"] += efectivo
            continue
        for clase, neto in clases.items():
            if clase != "efectivo":
                r[clase] -= neto
    r["inicial"] = inicial
    r["final"] = inicial + sum((r[k] for k in ("operacion", "inversion", "financiamiento", "efecto_cambiario")), CERO)
    r["libros"] = consultas_efectivo(hasta)
    return r


def consultas_efectivo(hasta):
    with connection.cursor() as c:
        c.execute("SELECT coalesce(sum(l.debe - l.haber), 0) FROM poliza_linea l JOIN poliza p ON p.id = l.poliza_id "
                  "JOIN cuenta k ON k.codigo = l.cuenta WHERE k.clase_flujo = 'efectivo' AND p.fecha_economica <= %s", [hasta])
        return c.fetchone()[0]


# ══════════════════════════════════════════════════════════════════ Papel contable–fiscal del IVA (art. 20 CFF · N-12)
def papel_fiscal(periodo):
    """Por cada cobro o pago en moneda extranjera del periodo: el IVA que los libros trasladaron (pesos históricos) y el
    que resulta con el tipo fiscal del día. La diferencia va al puente libros–fiscal; aquí sólo se muestra. Sin tipo
    fiscal registrado, se dice."""
    ini, fin = consultas.limites(periodo)
    filas = []
    q = (Aplicacion.objects.filter(importe_original__isnull=False, fecha_efecto__range=(ini, fin), clase__in=("cobro", "pago"),
                                   reversiones__isnull=True).select_related("documento__tercero", "poliza").order_by("fecha_efecto", "id"))
    for a in q:
        d = a.documento
        iva_u = (a.iva_trasladado * d.total_original / d.total).quantize(CENT, ROUND_HALF_UP) if d.total else CERO
        fiscal = tipo(d.moneda, a.fecha_efecto, "fiscal")
        iva_fiscal = (iva_u * fiscal.valor).quantize(CENT, ROUND_HALF_UP) if fiscal is not None else None
        filas.append(dict(aplicacion=a, documento=d, fecha=a.fecha_efecto, unidades=a.importe_original, iva_unidades=iva_u,
                          iva_libros=a.iva_trasladado, fiscal=fiscal, iva_fiscal=iva_fiscal,
                          diferencia=None if iva_fiscal is None else iva_fiscal - a.iva_trasladado))
    return filas


def resumen(periodo):
    """Lo que la pantalla de dólares enseña del periodo, sin escribir."""
    ini, fin = consultas.limites(periodo)
    ps = partidas(periodo)
    return dict(partidas=ps, por_validar=[p for p in ps if p.estado == "por_validar"], sin_tipo=[p for p in ps if p.estado == "sin_tipo"],
                politica=politica(fin), reversiones=reversiones(periodo), tipos=tipos(ini - timedelta(days=7), fin),
                flujo=flujo_de_efectivo(ini, fin), papel=papel_fiscal(periodo), fin=fin, habilitada=moneda_habilitada(),
                periodo_nombre=nombre_periodo(periodo))


__all__ = ["ErrorDolares", "habilitar_moneda", "registrar_tipo", "tipo", "convertir", "liquidacion", "partidas", "validar_valuacion",
           "revertir_valuacion", "flujo_de_efectivo", "papel_fiscal", "politica", "definir_politica"]
