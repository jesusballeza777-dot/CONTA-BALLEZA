"""F09 · Papeles fiscales (biblia §3, §10.1, §10.2 · M14 · A10 · A51).

Tres papeles de trabajo por RFC y periodo, calculados del libro cada vez que se abren (nunca guardan cifras propias):

  IVA           por flujo (arts. 1-B y 5 LIVA): lo efectivamente cobrado menos lo efectivamente pagado, renglón por documento.
                Los totales se suman por documento, nunca se recalculan sobre el subtotal global (RQ-41 · HZ-25).
  Retenciones   practicadas (por enterar) y sufridas (por acreditar), sin compensarlas.
  ISR           provisional según el perfil: coeficiente de utilidad o flujo; con y sin factor del Capítulo X cuando los
                ingresos se acercan al umbral (DEC-35 · RQ-37 · V-43).

Cada papel trae su base, su puente a libros y su lista de faltantes. Es «preliminar» mientras tenga un faltante que lo
detenga: un parámetro sin la firma del fiscalista o sin vigencia para el ejercicio (RQ-36), un REP en conflicto, una
decisión pendiente. El fiscalista resuelve, revisa (el papel se congela con su huella) y una persona presenta fuera de la
aplicación; aquí sólo se registra el acuse. Tasas, topes, factores y umbrales viven en `parametro_fiscal` con fuente,
fecha de consulta, vigencia y firma (regla 9). Nada se presenta desde la aplicación (regla 10).
"""
import hashlib
import json
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from django.db import connection
from django.db.models import Q
from django.utils import timezone

from despacho.bitacora import registrar, transaccion_empresa
from despacho.contexto import actual
from despacho.permisos import puede
from despacho.servicios import perfil_en

from . import cartera, catalogo, consultas, dolares, estados
from .contabilidad import fm, nombre_periodo
from .models import (AcuseFiscal, Aplicacion, Cierre, CuentaFuncion, DocumentoCartera, DocumentoFiscal, EfectoExterno, Hallazgo,
                     PapelFiscal, ParametroFiscal, Poliza, Propuesta, ResolucionFiscal, ValeCaja)

CERO = Decimal("0.00")
CLASES = {"iva": "IVA por flujo", "retenciones": "Retenciones", "isr": "ISR provisional"}
PREFIJO_HALLAZGO = "FIS|"

# clave → (qué es, unidad). El valor nunca vive aquí: lo propone una persona con su fuente y lo firma el fiscalista.
CLAVES = {
    "perfil.regimen": ("Régimen fiscal del RFC confirmado para el ejercicio (clave del régimen · DEC-12)", "opcion"),
    "iva.tasa_general": ("Tasa general del IVA, en por ciento (art. 1 LIVA)", "porciento"),
    "iva.ppd_sin_rep_acredita": ("IVA de un pago a plazo sin REP: 1 = se acredita, 0 = se difiere hasta recibirlo (DEC-11 · decisión 3)", "opcion"),
    "iva.tarjeta_y_cheque": ("IVA de tarjeta en la fecha del cargo e IVA de cheque al cobro: 1 = validado (DEC-24 y DEC-25 · decisión 4)", "opcion"),
    "isr.tasa": ("Tasa del ISR de personas morales, en por ciento (art. 9 LISR)", "porciento"),
    "isr.coeficiente_utilidad": ("Coeficiente de utilidad del ejercicio (de la última declaración anual)", "factor"),
    "isr.perdidas_pendientes": ("Pérdidas fiscales pendientes de amortizar, en pesos", "pesos"),
    "isr.fuente_ingresos": ("Fuente de los ingresos acumulables: 1 = ingresos contables del rubro «Ventas netas» (decisión 8)", "opcion"),
    "lisr.capx.umbral": ("Umbral de ingresos del Capítulo X de la LISR, en pesos (DEC-35)", "pesos"),
    "lisr.capx.alerta_1": ("Primer aviso del umbral, en por ciento del umbral", "porciento"),
    "lisr.capx.alerta_2": ("Segundo aviso del umbral, en por ciento del umbral", "porciento"),
    "lisr.capx.factor": ("Factor del Capítulo X sobre el coeficiente de utilidad (arts. 78-A a 78-F LISR)", "factor"),
    "comisiones.iva_sin_cfdi": ("IVA de comisiones bancarias sin el CFDI del banco: 0 = en espera hasta el CFDI, 1 = acreditable provisional, "
                                "2 = no acreditable (D-08 · F15.3)", "opcion"),
}
OPCIONES = {"isr.fuente_ingresos": (1,), "comisiones.iva_sin_cfdi": (0, 1, 2)}   # las demás decisiones son 0 o 1
D08 = {0: "en espera hasta el CFDI del banco", 1: "acreditable provisional", 2: "no acreditable"}
# Parámetros que son una decisión del fiscalista y no una tasa: sin ella el papel no queda «preliminar», se dice y se presenta como se
# publicó. En la pantalla salen «pendiente», no «falta» (lo que falta detiene; una decisión sin tomar no).
DECISIONES = {"comisiones.iva_sin_cfdi": "D-08"}
TOPE_VALOR = Decimal("1e12")
REGIMENES = {"601": ("General de Ley Personas Morales", "coeficiente"), "626": ("Régimen Simplificado de Confianza", "flujo")}
ORIGEN = {"COBRO": "Cobro", "PAGO": "Pago", "COMISION": "Comisión bancaria", "TARJETA": "Tarjeta de crédito", "CAJA": "Caja chica",
          "CONSUMO_CAJA": "Caja chica", "ANTICIPO": "Anticipo recibido", "IVA_CHEQUE": "Cheque cobrado", "PROVISION": "Comprobante de contado"}


class ErrorFiscal(ValueError):
    def __init__(self, codigo, mensaje):
        self.codigo, self.mensaje = codigo, mensaje
        super().__init__(f"{codigo} · {mensaje}")


def _dos(x):
    return Decimal(x).quantize(CERO, ROUND_HALF_UP) + 0          # + 0: nunca «-0.00»


def _s(x):
    return f"{_dos(x):.2f}"


def _h(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def _n(x):
    """Un decimal sin ceros de sobra ni notación científica (1E+7 se escribe con todos sus ceros)."""
    return format(Decimal(x).normalize(), "f")


def _texto(v, n=400):
    return " ".join(str(v or "").split())[:n]


def _exigir(permiso, mensaje):
    if not puede(actual().rol, permiso):
        e = ErrorFiscal("FIS-PERMISO", mensaje)
        e.permiso_denegado = {"permiso": permiso}
        raise e


def _periodo(periodo):
    try:
        return consultas.limites(periodo)
    except (ValueError, TypeError, IndexError):
        raise ErrorFiscal("FIS-PERIODO", "Indica el periodo como AAAA-MM.")


# ══════════════════════════════════════════════════════════════════════════════ F09.1 · Parámetros con fuente y vigencia
def parametro(clave, fecha):
    """El renglón cuya vigencia contiene la fecha, o None. Si hay uno firmado, es ése: una propuesta posterior sin firma
    no le quita el valor al que rige (lo sustituye cuando el fiscalista la firma)."""
    filas = list(ParametroFiscal.objects.filter(clave=clave, vigente_desde__lte=fecha)
                 .filter(Q(vigente_hasta__isnull=True) | Q(vigente_hasta__gte=fecha)).order_by("-vigente_desde"))
    return next((x for x in filas if x.firmado_por), filas[0] if filas else None)


def valor(clave, fecha):
    """El valor firmado y vigente a la fecha, o None. Un parámetro sin firma no vale para un papel (RQ-36)."""
    p = parametro(clave, fecha)
    return p.valor if p is not None and p.firmado_por else None


def parametros(fecha):
    """Todos los parámetros a una fecha, con su estado: firmado · sin firma · falta."""
    out = []
    for clave, (nombre, unidad) in CLAVES.items():
        p = parametro(clave, fecha)
        out.append(dict(clave=clave, nombre=nombre, unidad=unidad, parametro=p, decision=DECISIONES.get(clave, ""),
                        estado="falta" if p is None else ("firmado" if p.firmado_por else "sin_firma")))
    return out


def historial_parametros():
    return list(ParametroFiscal.objects.order_by("clave", "-vigente_desde"))


@transaccion_empresa
def proponer_parametro(clave, valor_, fuente, consultado_el, desde, hasta=None):
    """El contador o el fiscalista propone un valor con su fuente. Vale para un solo ejercicio: cada enero se revisa (N-01)."""
    _exigir("proponer_parametro_fiscal", "Los parámetros fiscales los propone el contador o el fiscalista.")
    if clave not in CLAVES:
        raise ErrorFiscal("FIS-PAR", f"Parámetro fiscal «{_texto(clave, 60)}» desconocido.")
    fuente = _texto(fuente)
    try:
        v = Decimal(str(valor_).strip())
    except (InvalidOperation, ValueError):
        raise ErrorFiscal("FIS-PAR", "Indica el valor como número.")
    if not v.is_finite() or v < 0 or v >= TOPE_VALOR or v != v.quantize(Decimal("0.000001")):
        raise ErrorFiscal("FIS-PAR", "El valor es un número no negativo, menor de un billón y con hasta seis decimales.")
    unidad = CLAVES[clave][1]
    if clave == "perfil.regimen":
        if v != v.to_integral_value() or not 600 <= v <= 699:
            raise ErrorFiscal("FIS-PAR", "El régimen se indica con su clave del catálogo del SAT (tres dígitos: 601, 626…).")
    elif unidad == "opcion" and v not in OPCIONES.get(clave, (0, 1)):
        raise ErrorFiscal("FIS-PAR", f"«{clave}» es una decisión: su valor es {' o '.join(str(x) for x in OPCIONES.get(clave, (0, 1)))}.")
    elif unidad == "porciento" and v > 100:
        raise ErrorFiscal("FIS-PAR", "Un porcentaje no pasa de 100.")
    if len(fuente) < 5 or not isinstance(consultado_el, date) or not isinstance(desde, date):
        raise ErrorFiscal("FIS-PAR", "Indica la fuente (ley, regla, declaración), la fecha en que se consultó y desde cuándo rige.")
    hasta = hasta or date(desde.year, 12, 31)
    if not isinstance(hasta, date) or hasta < desde or hasta.year != desde.year:
        raise ErrorFiscal("FIS-PAR", "La vigencia termina dentro del mismo ejercicio en que empieza: cada ejercicio se firma con su fuente (RQ-36).")
    choca = (ParametroFiscal.objects.filter(clave=clave, vigente_desde__lte=hasta)
             .filter(Q(vigente_hasta__isnull=True) | Q(vigente_hasta__gte=desde)).order_by("vigente_desde"))
    for previo in choca:
        if previo.vigente_desde >= desde:
            raise ErrorFiscal("FIS-PAR", f"Ya hay un valor de «{clave}» del {previo.vigente_desde:%d/%m/%Y} al {previo.vigente_hasta:%d/%m/%Y}"
                                         f"{' firmado por ' + previo.firmado_por if previo.firmado_por else ''}: el nuevo rige desde una fecha posterior.")
        # F9 · Un valor firmado sí se sustituye dentro del ejercicio (una reforma, un error): el nuevo empieza después y
        # cubre lo que le quedaba al anterior; cuando el fiscalista lo firme, la vigencia del anterior se acorta al día previo.
        if previo.firmado_por and previo.vigente_hasta is not None and hasta < previo.vigente_hasta:
            raise ErrorFiscal("FIS-PAR", f"El valor firmado de «{clave}» rige hasta el {previo.vigente_hasta:%d/%m/%Y}: el que lo sustituye "
                                         "llega al menos a esa fecha, para no dejar días sin valor.")
    ctx = actual()
    p = ParametroFiscal.objects.create(clave=clave, valor=v, unidad=CLAVES[clave][1], fuente=fuente, consultado_el=consultado_el,
                                       vigente_desde=desde, vigente_hasta=hasta, propuesto_por=ctx.nombre_usuario, propuesto_en=timezone.now())
    registrar("PARAMETRO_FISCAL_PROPUESTO", {"clave": clave, "valor": str(v), "fuente": fuente, "consultado_el": consultado_el.isoformat(),
                                            "desde": desde.isoformat(), "hasta": hasta.isoformat()})
    return p


@transaccion_empresa
def firmar_parametro(parametro_id):
    """La firma del fiscalista: desde aquí el valor cuenta para los papeles de su vigencia. No se retira."""
    _exigir("firmar_parametro_fiscal", "Los parámetros fiscales los firma el fiscalista.")
    p = ParametroFiscal.objects.select_for_update().filter(pk=parametro_id).first()
    if p is None:
        raise ErrorFiscal("FIS-PAR", "Ese parámetro no existe en esta empresa.")
    if p.firmado_por:
        return p
    ctx = actual()
    ParametroFiscal.objects.filter(pk=p.pk).update(firmado_por=ctx.nombre_usuario, firmado_en=timezone.now())
    # F9 · El firmado anterior que alcanzaba esta fecha deja de regir la víspera: no se borra ni se edita su valor.
    vispera = p.vigente_desde - timedelta(days=1)
    anteriores = list(ParametroFiscal.objects.select_for_update().filter(clave=p.clave, firmado_por__isnull=False, vigente_desde__lt=p.vigente_desde)
                      .filter(Q(vigente_hasta__isnull=True) | Q(vigente_hasta__gte=p.vigente_desde)).exclude(pk=p.pk))
    for previo in anteriores:
        ParametroFiscal.objects.filter(pk=previo.pk).update(vigente_hasta=vispera)
    registrar("PARAMETRO_FISCAL_FIRMADO", {"parametro": p.id, "clave": p.clave, "valor": str(p.valor), "fuente": p.fuente,
                                          "desde": p.vigente_desde.isoformat(), "hasta": p.vigente_hasta.isoformat() if p.vigente_hasta else None,
                                          **({"sustituye": [dict(parametro=x.id, valor=str(x.valor), regia_hasta=x.vigente_hasta.isoformat()
                                                                 if x.vigente_hasta else None, rige_hasta=vispera.isoformat()) for x in anteriores]}
                                             if anteriores else {})})
    p.refresh_from_db()
    return p


def perfil_preliminar(fecha):
    """RQ-36 · El perfil es «preliminar» a una fecha si el contador no lo confirmó o el fiscalista no firmó el régimen del
    ejercicio. Devuelve el motivo, o ''."""
    perfil = perfil_en(fecha)
    if perfil is None:
        return f"No hay perfil fiscal vigente al {fecha:%d/%m/%Y}."
    if perfil.confirmado_por is None:
        return f"El perfil vigente al {fecha:%d/%m/%Y} no está confirmado por el contador."
    p = parametro("perfil.regimen", fecha)
    if p is None or not p.firmado_por:
        return (f"El régimen del ejercicio {fecha.year} no tiene la firma del fiscalista"
                f"{' (propuesto por ' + p.propuesto_por + ', sin firma)' if p is not None else ''}: sin regla publicada y firmada, es preliminar (RQ-36).")
    if str(int(p.valor)) != str(perfil.regimen).strip():
        return f"El régimen firmado para {fecha.year} ({int(p.valor)}) no es el del perfil vigente ({perfil.regimen}): revisar el cambio de régimen."
    return ""


# ══════════════════════════════════════════════════════════════════════════════ Piezas comunes de los papeles
def huella_faltante(clave, importe, visto=""):
    """F8 · Lo que una resolución ampara: la clave, su importe y, si el faltante lo trae, lo que se tuvo a la vista."""
    return hashlib.sha256(f"{clave}|{importe if importe is not None else ''}|{visto}".encode()).hexdigest()[:16]


def _faltante(clave, texto, bloquea, importe=None, opciones=(), liga="", nota="", visto=""):
    importe = _s(importe) if importe is not None else None
    return dict(clave=clave, texto=texto, bloquea=bool(bloquea), importe=importe, opciones=[list(o) for o in opciones], liga=liga, nota=nota,
                resolucion=None, huella=huella_faltante(clave, importe, visto))


def _usa(clave, fin, usados, faltantes, bloquea=True, para=""):
    """Lee un parámetro firmado y vigente al cierre del periodo. Si falta o no está firmado, lo dice como faltante."""
    p = parametro(clave, fin)
    if p is not None and p.firmado_por:
        usados.append(dict(clave=clave, nombre=CLAVES[clave][0], valor=_n(p.valor),
                           unidad=p.unidad, fuente=p.fuente, consultado_el=p.consultado_el.isoformat(), desde=p.vigente_desde.isoformat(),
                           hasta=p.vigente_hasta.isoformat() if p.vigente_hasta else None, firmado_por=p.firmado_por, id=p.id))
        return p.valor
    if p is None:
        texto = f"Falta el parámetro «{CLAVES[clave][0]}» con vigencia al {fin:%d/%m/%Y}: sin regla publicada y firmada para {fin.year} (RQ-36)."
    else:
        texto = f"El parámetro «{CLAVES[clave][0]}» ({_n(p.valor)}, propuesto por {p.propuesto_por}) no tiene la firma del fiscalista."
    faltantes.append(_faltante(f"parametro|{clave}", texto + (f" {para}" if para else ""), bloquea, liga="fiscal"))
    return None


def _perfil(fin, usados, faltantes):
    motivo = perfil_preliminar(fin)
    if motivo:
        faltantes.append(_faltante("perfil", motivo, True, liga="fiscal"))
    else:
        _usa("perfil.regimen", fin, usados, faltantes)
    perfil = perfil_en(fin)
    return str(perfil.regimen).strip() if perfil is not None else ""


def _funciones():
    return {f.funcion: f.cuenta_id for f in CuentaFuncion.objects.all()}


def _movimientos(cuentas, ini, fin):
    """Líneas publicadas del periodo en las cuentas dadas, por póliza y cuenta (sin apertura)."""
    if not cuentas:
        return []
    with connection.cursor() as c:
        c.execute("SELECT p.id, p.folio, p.fecha_economica, p.concepto, l.cuenta, sum(l.debe)::numeric(18,2), sum(l.haber)::numeric(18,2) "
                  "FROM poliza_linea l JOIN poliza p ON p.id = l.poliza_id "
                  "WHERE p.fecha_economica BETWEEN %s AND %s AND p.tipo <> 'apertura' AND l.cuenta = ANY(%s) "
                  "GROUP BY p.id, p.folio, p.fecha_economica, p.concepto, l.cuenta ORDER BY p.fecha_economica, p.id, l.cuenta", [ini, fin, list(cuentas)])
        return c.fetchall()


def _saldos(cuentas, ini, fin):
    """{cuenta: (saldo antes del periodo, saldo al cierre)} como cargos − abonos."""
    if not cuentas:
        return {}
    with connection.cursor() as c:
        c.execute("SELECT l.cuenta, coalesce(sum(l.debe - l.haber) FILTER (WHERE p.fecha_economica < %s OR (p.tipo = 'apertura' AND p.fecha_economica <= %s)), 0)::numeric(18,2), "
                  "coalesce(sum(l.debe - l.haber), 0)::numeric(18,2) FROM poliza_linea l JOIN poliza p ON p.id = l.poliza_id "
                  "WHERE p.fecha_economica <= %s AND l.cuenta = ANY(%s) GROUP BY l.cuenta", [ini, fin, fin, list(cuentas)])
        return {k: (a, b) for k, a, b in c.fetchall()}


def _de_polizas(ids):
    """Para cada póliza: el evento que la originó y su comprobante, si lo tiene."""
    out = {}
    for p in Propuesta.objects.filter(poliza_id__in=ids, estado="validada").select_related("documento"):
        out[p.poliza_id] = p
    return out


def _puente(texto, papel, libros):
    papel, libros = _dos(papel), _dos(libros)
    return dict(texto=texto, papel=_s(papel), libros=_s(libros), diferencia=_s(papel - libros), cuadra=papel == libros)


def _resuelve(clase, periodo, faltantes):
    """Pone en cada faltante la última resolución del fiscalista. Uno resuelto ya no detiene el papel.

    F8 · La resolución ampara lo que el fiscalista vio (clave, importe y lo que el faltante declare): si el faltante cambió
    después —el conflicto creció, el umbral subió de nivel—, vuelve a pedir su decisión. Las anteriores a esta regla no
    traen huella y siguen valiendo."""
    ultimas = {}
    for r in ResolucionFiscal.objects.filter(periodo=periodo, clase=clase).order_by("id"):
        ultimas[r.clave] = r
    for f in faltantes:
        r = ultimas.get(f["clave"])
        if r is not None and r.huella and r.huella != f["huella"]:
            f["nota"] = (f["nota"] + " " if f["nota"] else "") + (f"Cambió desde la decisión de {r.por} del "
                                                                  f"{timezone.localtime(r.en):%d/%m/%Y}: se decide de nuevo.")
            ultimas.pop(f["clave"])
            continue
        if r is not None and f["opciones"] and r.decision in [o[0] for o in f["opciones"]]:
            f["resolucion"] = dict(decision=r.decision, etiqueta=dict(map(tuple, f["opciones"]))[r.decision], motivo=r.motivo, por=r.por,
                                   en=timezone.localtime(r.en).strftime("%d/%m/%Y %H:%M"))
            f["bloquea"] = False
    return ultimas


def _cerrar(clase, periodo, cuerpo, faltantes, usados):
    marca = "preliminar" if any(f["bloquea"] for f in faltantes) else "listo"
    papel = dict(clase=clase, nombre=CLASES[clase], periodo=periodo, **cuerpo, faltantes=faltantes, parametros=usados, marca=marca)
    papel["hash"] = _h(papel)
    return papel


# ══════════════════════════════════════════════════════════════════════════════ F09.2 · IVA por flujo
def _bases(doc):
    """Base por tasa de un CFDI, tal como viene en su XML (RQ-41: nada se recalcula)."""
    b = dict(base16=CERO, base0=CERO, exento=CERO, otras=CERO, tasas=set())
    traslados = [t for t in (doc.impuestos or {}).get("traslados") or [] if t.get("impuesto") == "002"]
    for t in traslados:
        base = Decimal(t.get("base") or "0")
        if t.get("factor") == "Exento":
            b["exento"] += base
        elif Decimal(t.get("tasa") or "0") == 0:
            b["base0"] += base
        else:
            b["base16"] += base
            b["tasas"].add(Decimal(t["tasa"]) * 100)
    if not traslados:
        b["otras"] += doc.subtotal - doc.descuento
    return b


def _tipo_del_comprobante(d, registro):
    """Con qué tipo entra en pesos un CFDI: 1 si viene en la moneda de registro; si no, el contable de su fecha y, a falta
    de éste, el que declara el propio comprobante. None: no hay con qué convertirlo."""
    if not d.moneda or d.moneda == registro:
        return Decimal(1)
    tc = dolares.tipo(d.moneda, d.fecha_economica)
    if tc is not None:
        return tc.valor
    return d.tipo_cambio if d.tipo_cambio and d.tipo_cambio > 0 else None


def documentos_del_mes(ini, fin, tasa_general=None):
    """Totales de control del mes, sumados comprobante por comprobante (RQ-41 · HZ-25 · V-45)."""
    out, publicados = {}, set(Propuesta.objects.filter(estado="validada", documento__isnull=False).values_list("documento_id", flat=True))
    from . import ligas_cfdi
    publicados |= ligas_cfdi.publicados()                     # F15.3 · el CFDI ligado está en libros por su comisión o su vale
    registro = actual().empresa.moneda_registro
    for rol, nombre in (("emitido", "ventas"), ("recibido", "compras")):
        t = dict(n=0, subtotal=CERO, base_gravada=CERO, base_cero=CERO, exento=CERO, sin_impuestos=CERO, iva=CERO, isr_retenido=CERO,
                 iva_retenido=CERO, total=CERO, sin_poliza=0, iva_sin_poliza=CERO, cancelados=0, otra_tasa=[], en_moneda_extranjera=0, sin_tipo=[])
        for d in DocumentoFiscal.objects.filter(rol=rol, tipo__in=("I", "E"), fecha_economica__range=(ini, fin)).order_by("fecha_economica", "id"):
            if d.estado_sat != "vigente":
                t["cancelados"] += 1
                continue
            # Un comprobante en moneda extranjera entra en pesos, al tipo con que el libro lo reconoce (el contable de su
            # fecha; si aún no está registrado, el del propio comprobante). Sin tipo no se suma: se dice.
            tc = _tipo_del_comprobante(d, registro)
            if tc is None:
                t["sin_tipo"].append(d.referencia)
                continue
            if tc != 1:
                t["en_moneda_extranjera"] += 1
            s = -1 if d.tipo == "E" else 1
            pesos = lambda x: s * (x if tc == 1 else _dos(x * tc))
            b = _bases(d)
            t["n"] += 1
            t["subtotal"] += pesos(d.subtotal - d.descuento)
            t["base_gravada"] += pesos(b["base16"])
            t["base_cero"] += pesos(b["base0"])
            t["exento"] += pesos(b["exento"])
            t["sin_impuestos"] += pesos(b["otras"])
            t["iva"] += pesos(d.iva_trasladado)
            t["isr_retenido"] += pesos(d.isr_retenido)
            t["iva_retenido"] += pesos(d.iva_retenido)
            t["total"] += pesos(d.total)
            if d.id not in publicados:
                t["sin_poliza"] += 1
                t["iva_sin_poliza"] += pesos(d.iva_trasladado)
            if tasa_general is not None and any(x != tasa_general for x in b["tasas"]):
                t["otra_tasa"].append(d.referencia)
        out[nombre] = {k: (_s(v) if isinstance(v, Decimal) else v) for k, v in t.items()}
    return out


def _filas_iva(ini, fin, cuenta_cobrado, cuenta_pagado):
    """Un renglón por documento: el IVA que el periodo llevó a «cobrado» o a «pagado» y con qué (cobro, pago, tarjeta…)."""
    movs = _movimientos([c for c in (cuenta_cobrado, cuenta_pagado) if c], ini, fin)
    ids = sorted({m[0] for m in movs})
    props = _de_polizas(ids)
    apps = {}
    for a in Aplicacion.objects.filter(poliza_id__in=ids).exclude(iva_trasladado=0).select_related("documento__tercero").order_by("id"):
        apps.setdefault(a.poliza_id, []).append(a)
    # El renglón «iva_cheque» lleva importe 0.00 (el cheque ya liquidó el documento): su base es la del cheque que se cobró.
    cheques = {}
    de_cheque = [a for grupo in apps.values() for a in grupo if a.clase == "iva_cheque"]
    if de_cheque:
        for c in Aplicacion.objects.filter(clase="cheque", reversiones__isnull=True, mov_id__in={a.mov_id for a in de_cheque},
                                           documento_id__in={a.documento_id for a in de_cheque}):
            cheques[(c.documento_id, c.mov_id)] = c.importe
    importe_de = lambda a: cheques.get((a.documento_id, a.mov_id), a.importe) if a.clase == "iva_cheque" else a.importe
    # F15.3 · el CFDI del banco ligado a sus comisiones y el CFDI ligado a un vale son el comprobante de ese IVA.
    from . import ligas_cfdi
    de_mov = ligas_cfdi.de_movimientos({p.evento_origen for p in props.values() if p is not None and p.evento_tipo == "COMISION"})
    vales = {}
    for v in ValeCaja.objects.filter(consumo__in={p.evento_origen for p in props.values() if p is not None and p.evento_tipo == "CONSUMO_CAJA"},
                                     iva__gt=0).order_by("fecha", "id"):
        vales.setdefault(v.consumo, []).append(v)
    de_vale = ligas_cfdi.de_vales([v.id for grupo in vales.values() for v in grupo])
    filas = []
    for pid, folio, fecha, concepto, cuenta, debe, haber in movs:
        lado = "trasladado" if cuenta == cuenta_cobrado else "acreditable"
        neto = (haber - debe) if lado == "trasladado" else (debe - haber)
        if not neto:
            continue
        prop = props.get(pid)
        evento = prop.evento_tipo if prop is not None else ""
        comunes = dict(poliza=pid, folio=folio, fecha=fecha.isoformat(), lado=lado, evento=evento)
        propias = [a for a in apps.get(pid, []) if a.documento.tipo == ("CXC" if lado == "trasladado" else "CXP")]
        if propias and sum((a.iva_trasladado for a in propias), CERO) == neto:
            for a in propias:
                d = a.documento
                filas.append(dict(comunes, origen=ORIGEN.get(evento, "Aplicación"), iva=_s(a.iva_trasladado), base=_s(importe_de(a) - a.iva_trasladado),
                                  importe=_s(importe_de(a)), documento=d.folio, doc_id=d.id, uuid=str(d.uuid_cfdi or ""), tercero=d.tercero.nombre,
                                  rfc=d.tercero.rfc, metodo=d.metodo or "", detalle=""))
            continue
        cfdi = prop.documento if prop is not None else None
        if cfdi is None and evento == "COMISION":
            cfdi = de_mov.get(prop.evento_origen)
        suyos = vales.get(prop.evento_origen, []) if evento == "CONSUMO_CAJA" and lado == "acreditable" else []
        if cfdi is None and suyos and any(v.id in de_vale for v in suyos) and sum((v.iva for v in suyos), CERO) == neto:
            # Un consumo de caja con algún vale ligado: un renglón por vale, cada uno con su CFDI o sin él.
            for v in suyos:
                d = de_vale.get(v.id)
                filas.append(dict(comunes, origen=ORIGEN.get(evento), iva=_s(v.iva), base=_s(v.subtotal), importe=_s(v.total),
                                  documento=d.referencia if d is not None else "", doc_id=None, uuid=str(d.uuid) if d is not None else "",
                                  tercero=d.contraparte_nombre if d is not None else "", rfc=d.contraparte_rfc if d is not None else "",
                                  metodo="", detalle=_texto(f"Vale {v.folio} · {v.concepto}", 120)))
            continue
        filas.append(dict(comunes, origen=ORIGEN.get(evento, "Póliza sin documento de cartera"), iva=_s(neto), base=None, importe=None,
                          documento=cfdi.referencia if cfdi is not None else "", doc_id=None, uuid=str(cfdi.uuid) if cfdi is not None else "",
                          tercero=cfdi.contraparte_nombre if cfdi is not None else "", rfc=cfdi.contraparte_rfc if cfdi is not None else "",
                          metodo="", detalle=_texto(concepto, 120)))
    return filas


def _rep_de(filas):
    """Estado del REP, a hoy, de los documentos a plazo que aparecen en el papel: {doc_id: Fila de cartera}."""
    ids = {f["doc_id"] for f in filas if f["doc_id"]}
    out = {}
    for tipo in ("CXC", "CXP"):
        propios = list(DocumentoCartera.objects.filter(pk__in=ids, tipo=tipo, metodo="PPD").values_list("id", flat=True))
        if propios:
            for f in cartera.filas(tipo, cartera.SIN_CORTE, documentos=propios):
                out[f.doc.id] = f
    return out


def _referencias(docs):
    """{documento: cómo se le nombra en la clave de un faltante}. Es su folio; si dos documentos del papel traen el mismo
    (dos proveedores con la serie A, una venta y una compra con igual folio), lleva además el documento: «A-100#57»."""
    veces = {}
    for d in docs:
        veces[d.folio] = veces.get(d.folio, 0) + 1
    return {d.id: d.folio if veces[d.folio] < 2 else f"{d.folio}#{d.id}" for d in docs}


def _rep_del_periodo(cobros, en_rep, ini, fin, unidades=None, al_flujo=None):
    """El REP ampara los cobros o pagos del documento en su orden. Dice qué pasa con los de este periodo: cuánto quedó sin
    REP y cuánto está en conflicto (el REP corta un cobro a la mitad o ampara más de lo aplicado). No depende de la fecha de hoy.

    `unidades(a)`: lo aplicado en la moneda del documento, que es en la que habla el REP (por omisión, el importe en pesos).
    `al_flujo(a)`: la fecha en que el IVA de esa aplicación llegó al flujo; la de un cheque es la de su cobro en el banco
    (DEC-25), y None mientras siga en tránsito. Por omisión, la fecha de la aplicación."""
    unidades = unidades or (lambda a: a.importe)
    al_flujo = al_flujo or (lambda a: a.fecha_efecto)
    acumulado, aplicado, sin_rep, conflicto = CERO, CERO, CERO, CERO
    for a in cobros:
        u = unidades(a)
        antes, acumulado = acumulado, acumulado + u
        if a.fecha_efecto > fin:
            continue
        aplicado += u
        flujo = al_flujo(a)
        if en_rep >= acumulado or flujo is None or not (ini <= flujo <= fin):
            continue
        if en_rep > antes:
            conflicto += acumulado - en_rep
        else:
            sin_rep += u
    if cobros and en_rep > acumulado and ini <= cobros[-1].fecha_efecto <= fin:
        conflicto += en_rep - acumulado
    return dict(aplicado=aplicado, sin_rep=sin_rep, conflicto=conflicto)


def papel_iva(periodo, rep=None):
    """El papel de IVA por flujo. Si se da `rep` (una lista), se le agregan los documentos con REP pendiente o en conflicto tal
    como los ve el papel (F14.5 · seguimiento de REP); el papel, sus cifras y su huella no cambian."""
    ini, fin = _periodo(periodo)
    faltantes, usados = [], []
    _perfil(fin, usados, faltantes)
    tasa = _usa("iva.tasa_general", fin, usados, faltantes)
    fun = _funciones()
    c_cobrado, c_pagado = fun.get("iva.trasladado.cobrado"), fun.get("iva.acreditable.pagado")
    c_no_cobrado, c_pendiente = fun.get("iva.trasladado.no_cobrado"), fun.get("iva.acreditable.pendiente")
    for funcion, cta in (("iva.trasladado.cobrado", c_cobrado), ("iva.acreditable.pagado", c_pagado)):
        if not cta:
            faltantes.append(_faltante(f"funcion|{funcion}", f"El catálogo no define la cuenta de «{funcion}»: sin ella no hay IVA por flujo que leer.", True,
                                       liga="cuentas"))
    filas = _filas_iva(ini, fin, c_cobrado, c_pagado)
    cobrado = sum((Decimal(f["iva"]) for f in filas if f["lado"] == "trasladado"), CERO)
    pagado = sum((Decimal(f["iva"]) for f in filas if f["lado"] == "acreditable"), CERO)

    # ── REP frente a lo aplicado (A10): el layout gobierna cartera y banco; el REP, el efecto fiscal.
    reps, disputa, sin_rep_cxp, vistos = _rep_de(filas), CERO, {}, set()
    registro = actual().empresa.moneda_registro
    # F3 · Dos terceros pueden traer el mismo folio: la clave del faltante lleva el documento cuando el folio se repite.
    refs = _referencias([x.doc for x in reps.values()])
    ref = lambda d: refs[d.id]
    # F4 · El IVA de un cheque llega al flujo el día que el banco refleja su cobro (DEC-25), no el día en que se entregó.
    cobro_de_cheque = {(a.documento_id, a.mov_id): a.fecha_efecto
                       for a in Aplicacion.objects.filter(documento_id__in=list(reps), clase="iva_cheque", reversiones__isnull=True)}
    al_flujo = lambda a: cobro_de_cheque.get((a.documento_id, a.mov_id)) if a.clase == "cheque" and a.iva_transito else a.fecha_efecto
    for f in filas:
        fila = reps.get(f["doc_id"])
        if fila is None:
            continue
        d = fila.doc
        cobros = [e.aplicacion for e in fila.efectos if e.aplicacion.clase in cartera.PAGOS and not e.revertida]
        en_rep = fila.rep.get("en_rep", CERO)
        # F2 · El REP habla en la moneda del documento: lo aplicado se compara en esas unidades, no en su valor en libros.
        extranjera = d.total_original is not None and d.moneda != registro
        unidades = (lambda a: a.importe_original if a.importe_original is not None else a.importe) if extranjera else (lambda a: a.importe)
        total_doc = d.total_original if extranjera else d.total
        en = (lambda x: f"{d.moneda} {fm(x)}") if extranjera else fm
        r = _rep_del_periodo(cobros, en_rep, ini, fin, unidades, al_flujo)
        f["rep"] = "REP en conflicto" if r["conflicto"] else ("Sin REP" if r["sin_rep"] else "Completo")
        if d.id in vistos or not (r["conflicto"] or r["sin_rep"]):
            continue
        vistos.add(d.id)
        propias = [x for x in filas if x["doc_id"] == d.id]
        iva_periodo = sum((Decimal(x["iva"]) for x in propias), CERO)
        del_periodo = sum((unidades(a) for a in cobros if (al_flujo(a) or date.max) >= ini and (al_flujo(a) or date.max) <= fin), CERO)
        proporcion = lambda importe: iva_periodo if importe == del_periodo else (_dos(importe * d.iva / total_doc) if total_doc else CERO)
        if rep is not None:
            rep.append(dict(doc_id=d.id, tipo=d.tipo, tercero_id=d.tercero_id, folio=d.folio, clase="conflicto" if r["conflicto"] else "sin_rep",
                            iva=str(_dos(r["conflicto"] * d.iva / total_doc) if r["conflicto"] and total_doc else proporcion(r["sin_rep"])),
                            aplicado=str(r["aplicado"]), en_rep=str(en_rep), moneda=d.moneda if extranjera else registro))
        if r["conflicto"]:
            iva_dif = _dos(r["conflicto"] * d.iva / total_doc) if total_doc else CERO
            disputa += iva_dif
            que = "cobro" if d.tipo == "CXC" else "pago"
            faltantes.append(_faltante(
                f"rep|{ref(d)}", f"REP en conflicto en {d.folio} de {d.tercero.nombre}: el layout aplica {en(r['aplicado'])} y el REP ampara {en(en_rep)}. "
                f"Se publicó la aplicación del layout (cartera y banco correctos); el IVA de la diferencia queda en disputa.", True, importe=iva_dif,
                opciones=(("falta_rep", f"Falta un REP por la diferencia: se pide al {'emisor' if d.tipo == 'CXP' else 'área que factura del cliente'}"),
                          ("sobra_aplicacion", f"Sobra {que} aplicado: el contador rectifica la aplicación con el cliente")), liga="cartera"))
        if not r["sin_rep"]:
            continue
        if d.tipo == "CXC":
            limite = fila.rep.get("limite")
            faltantes.append(_faltante(f"sin_rep|{ref(d)}", f"Cobro a plazo sin REP: {d.folio} de {d.tercero.nombre} lleva {en(r['sin_rep'])} cobrados en el "
                                       f"periodo sin REP{f'; debe existir a más tardar el {limite:%d/%m/%Y}' if limite else ''}. El IVA ya se causó al "
                                       "cobro (art. 1-B LIVA).", False, importe=proporcion(r["sin_rep"]), liga="cartera"))
        else:
            sin_rep_cxp[ref(d)] = (proporcion(r["sin_rep"]), d.tercero.nombre, d.id)
    sin_rep = sum((v[0] for v in sin_rep_cxp.values()), CERO)
    diferido = CERO
    if sin_rep_cxp:
        politica = valor("iva.ppd_sin_rep_acredita", fin)
        lista = ", ".join(f"{folio} ({fm(iva)})" for folio, (iva, *_) in sorted(sin_rep_cxp.items()))
        if politica is None:
            _usa("iva.ppd_sin_rep_acredita", fin, usados, faltantes,
                 para=f"Decisión 3 pendiente: {fm(sin_rep)} de IVA pagado a plazo sin REP recibido — {lista}.")
            diferido = sin_rep
        else:
            _usa("iva.ppd_sin_rep_acredita", fin, usados, faltantes)
            if politica == 0:
                diferido = sin_rep
            faltantes.append(_faltante("dec11", f"IVA pagado a plazo sin REP recibido: {lista}. Por decisión firmada "
                                       f"{'se difiere hasta recibir el REP (DEC-11)' if politica == 0 else 'se acredita con el pago'}.", False,
                                       importe=sin_rep, liga="cartera"))

    # ── Tarjeta (DEC-24) y cheque en tránsito (DEC-25): decisión 4 del fiscalista.
    tarjeta = sum((Decimal(f["iva"]) for f in filas if f["evento"] == "TARJETA"), CERO)
    transito = sum(Aplicacion.objects.filter(documento__tipo="CXP", fecha_efecto__lte=fin).exclude(iva_transito=0)
                   .values_list("iva_transito", flat=True), CERO)          # al cierre del periodo, no a hoy
    if tarjeta or transito:
        partes = ([f"{fm(tarjeta)} de IVA de tarjeta tomado en la fecha del cargo (DEC-24)"] if tarjeta else []) + \
                 ([f"{fm(transito)} de IVA de cheques en tránsito que sigue pendiente hasta su cobro (DEC-25)"] if transito else [])
        d4 = _usa("iva.tarjeta_y_cheque", fin, usados, faltantes, para="Decisión 4 pendiente: " + " y ".join(partes) + ".")
        if d4 is not None and d4 != 1:
            faltantes.append(_faltante("dec4", "El fiscalista firmó que el tratamiento del IVA de tarjeta y de cheque no está validado: "
                                       + " y ".join(partes) + ". El papel no se revisa con ese criterio pendiente.", True, liga="fiscal"))
    sin_doc = [f for f in filas if not f["uuid"] and not f["documento"]]
    # F15.3 · D-08 · el IVA de comisiones sin el CFDI del banco sigue la decisión firmada del fiscalista; mientras esté pendiente
    # se dice (COM-IVA) y se presenta como se publicó: la decisión no se inventa ni se fija en el código.
    com = [f for f in sin_doc if f["evento"] == "COMISION"]
    iva_com, fuera_com, nota_com = sum((Decimal(f["iva"]) for f in com), CERO), CERO, ""
    if com:
        d08 = valor("comisiones.iva_sin_cfdi", fin)
        if d08 is None:
            nota_com = (f" COM-IVA · {fm(iva_com)} son de comisiones del banco sin su CFDI: la decisión D-08 del fiscalista (en espera, "
                        "acreditable provisional o no acreditable) está pendiente; mientras tanto se presenta como se publicó.")
        else:
            _usa("comisiones.iva_sin_cfdi", fin, usados, faltantes)
            fuera_com = iva_com if int(d08) in (0, 2) else CERO
            nota_com = (f" COM-IVA · {fm(iva_com)} de comisiones del banco sin su CFDI: por decisión firmada (D-08), "
                        f"{D08.get(int(d08), '—')}" + (f"; {fm(fuera_com)} no se acreditan este mes." if fuera_com else "."))
    if sin_doc:
        faltantes.append(_faltante("sin_comprobante", f"{len(sin_doc)} póliza(s) llevan IVA al flujo sin comprobante enlazado: "
                                   + ", ".join(f"{f['folio']} ({fm(f['iva'])})" for f in sin_doc[:6]) + ". Requisitos de acreditamiento por revisar."
                                   + nota_com, False, importe=sum((Decimal(f["iva"]) for f in sin_doc), CERO), liga="polizas"))

    # ── Documentos del mes (RQ-41) y lo que sigue pendiente.
    control = documentos_del_mes(ini, fin, tasa)
    for nombre in ("ventas", "compras"):
        t = control[nombre]
        if t["sin_poliza"]:
            faltantes.append(_faltante(f"sin_poliza|{nombre}", f"{t['sin_poliza']} comprobante(s) de {nombre} del mes sin póliza publicada "
                                       f"({fm(t['iva_sin_poliza'])} de IVA en documentos que el libro aún no trae).", False, importe=t["iva_sin_poliza"],
                                       liga="bandeja"))
        if t["otra_tasa"]:
            faltantes.append(_faltante(f"tasa|{nombre}", f"{len(t['otra_tasa'])} comprobante(s) de {nombre} traen una tasa de IVA distinta de la general "
                                       f"({_n(tasa)} %): {', '.join(t['otra_tasa'][:6])}.", False, liga="facturas"))
    saldos = _saldos([c for c in (c_no_cobrado, c_pendiente) if c], ini, fin)
    no_cobrado = -saldos.get(c_no_cobrado, (CERO, CERO))[1]
    pendiente = saldos.get(c_pendiente, (CERO, CERO))[1]
    en_cartera = {t: sum((f.iva_pendiente for f in cartera.filas(t, fin)), CERO) for t in ("CXC", "CXP")}

    # ── Puente a libros.
    bal = {r.codigo: r for r in consultas.balanza(periodo).renglones}
    def mayor(cta, acreedora):
        r = bal.get(cta)
        return CERO if r is None else ((r.haber - r.debe) if acreedora else (r.debe - r.haber))
    puente = [_puente(f"IVA trasladado cobrado · papel por documento = movimiento del mes en {c_cobrado or '—'}", cobrado, mayor(c_cobrado, True)),
              _puente(f"IVA acreditable pagado · papel por documento = movimiento del mes en {c_pagado or '—'}", pagado, mayor(c_pagado, False)),
              _puente(f"IVA trasladado no cobrado · Σ por documento en cartera = saldo de {c_no_cobrado or '—'}", en_cartera["CXC"], no_cobrado),
              _puente(f"IVA pendiente de pago · Σ por documento en cartera = saldo de {c_pendiente or '—'}", en_cartera["CXP"], pendiente)]
    for i, p in enumerate(puente):
        if not p["cuadra"]:
            faltantes.append(_faltante(f"puente|{i}", f"El puente a libros no cuadra: {p['texto']} — papel {fm(p['papel'])}, libros {fm(p['libros'])}, "
                                       f"diferencia {fm(p['diferencia'])}.", True, importe=abs(Decimal(p["diferencia"])), liga="balanza"))
    _resuelve("iva", periodo, faltantes)
    for f in faltantes:                                       # el conflicto resuelto deja de estar en disputa
        if f["clave"].startswith("rep|") and f["resolucion"]:
            disputa -= Decimal(f["importe"])
    neto = cobrado - pagado
    cifras = dict(trasladado_documentos=control["ventas"]["iva"], acreditable_documentos=control["compras"]["iva"],
                  cobrado=_s(cobrado), pagado=_s(pagado), a_cargo=_s(neto), no_cobrado=_s(no_cobrado), pendiente_de_pago=_s(pendiente),
                  en_disputa=_s(disputa), sin_rep=_s(sin_rep), diferido=_s(diferido), acreditable=_s(pagado - diferido - fuera_com),
                  a_cargo_con_diferido=_s(neto + diferido + fuera_com), tarjeta=_s(tarjeta), cheques_en_transito=_s(transito),
                  comisiones_sin_cfdi=_s(iva_com), comisiones_no_acreditadas=_s(fuera_com))
    # Lo diferido, por documento: la DIOT (F10) lo informa como IVA pagado que aún no se acredita.
    diferidos = [dict(doc_id=v[2], folio=folio, iva=_s(v[0])) for folio, v in sorted(sin_rep_cxp.items())] if diferido else []
    return _cerrar("iva", periodo, dict(cifras=cifras, filas=filas, control=control, puente=puente, diferidos=diferidos,
                                        cuentas=dict(cobrado=c_cobrado, pagado=c_pagado, no_cobrado=c_no_cobrado, pendiente=c_pendiente)),
                   faltantes, usados)


# ══════════════════════════════════════════════════════════════════════════════ F09.3 · Retenciones
def papel_retenciones(periodo):
    ini, fin = _periodo(periodo)
    faltantes, usados = [], []
    _perfil(fin, usados, faltantes)
    fun = _funciones()
    grupos = {"practicadas": {}, "sufridas": {}}
    for funcion, cta in fun.items():
        if funcion in ("isr.retenido", "iva.retenido") or funcion.startswith("compra.retencion."):
            grupos["practicadas"][cta] = "ISR" if funcion == "isr.retenido" else ("IVA" if funcion == "iva.retenido" else funcion.rsplit(".", 1)[1])
        elif funcion in ("venta.isr_retenido", "venta.iva_retenido") or funcion.startswith("venta.retencion."):
            grupos["sufridas"][cta] = "ISR" if funcion == "venta.isr_retenido" else ("IVA" if funcion == "venta.iva_retenido" else funcion.rsplit(".", 1)[1])
    cuentas = list(grupos["practicadas"]) + list(grupos["sufridas"])
    movs = _movimientos(cuentas, ini, fin)
    props = _de_polizas(sorted({m[0] for m in movs}))
    # F10 · La contrapartida de una póliza no es un entero ni un acreditamiento: deshace la retención (o el entero) que revierte.
    contras = set(Poliza.objects.filter(pk__in={m[0] for m in movs}, revierte_a__isnull=False).values_list("id", flat=True))
    saldos = _saldos(cuentas, ini, fin)
    filas, cifras, puente = [], {}, []
    for grupo, signo in (("practicadas", -1), ("sufridas", 1)):
        for cta, impuesto in sorted(grupos[grupo].items()):
            inicial, final = (signo * x for x in saldos.get(cta, (CERO, CERO)))
            retenido = aplicado = cfdi_total = CERO
            for pid, folio, fecha, concepto, cuenta, debe, haber in movs:
                if cuenta != cta:
                    continue
                sube, baja = (haber, debe) if grupo == "practicadas" else (debe, haber)
                prop = props.get(pid)
                cfdi = prop.documento if prop is not None else None
                comunes = dict(grupo=grupo, impuesto=impuesto, cuenta=cta, poliza=pid, folio=folio, fecha=fecha.isoformat())
                if pid in contras:
                    if baja:                                   # deshace una retención: baja lo retenido del mes y lo que dicen los CFDI
                        retenido -= baja
                        cfdi_total -= baja
                    if sube:                                   # deshace un entero o un acreditamiento
                        aplicado -= sube
                    filas.append(dict(comunes, movimiento="reversión", importe=_s(sube - baja), documento="", uuid="", tercero="", rfc="",
                                      en_cfdi=None, detalle=_texto(concepto, 120)))
                    continue
                if sube:
                    retenido += sube
                    en_cfdi = (cfdi.isr_retenido if impuesto == "ISR" else cfdi.iva_retenido) if cfdi is not None and impuesto in ("ISR", "IVA") else None
                    cfdi_total += en_cfdi or CERO
                    filas.append(dict(comunes, movimiento="retención", importe=_s(sube), documento=cfdi.referencia if cfdi is not None else "",
                                      uuid=str(cfdi.uuid) if cfdi is not None else "", tercero=cfdi.contraparte_nombre if cfdi is not None else "",
                                      rfc=cfdi.contraparte_rfc if cfdi is not None else "", en_cfdi=_s(en_cfdi) if en_cfdi is not None else None,
                                      detalle="" if cfdi is not None else _texto(concepto, 120)))
                    if grupo == "sufridas" and cfdi is not None:
                        faltantes.append(_faltante(f"constancia|{cfdi.uuid}|{impuesto}", f"Retención de {impuesto} sufrida en {cfdi.referencia} de "
                                                   f"{cfdi.contraparte_nombre} por {fm(sube)}: falta registrar la constancia para acreditarla.", False,
                                                   importe=sube, opciones=(("recibida", "Constancia de retención recibida y cotejada"),), liga="facturas"))
                if baja:
                    aplicado += baja
                    filas.append(dict(comunes, movimiento="entero" if grupo == "practicadas" else "acreditamiento", importe=_s(baja), documento="",
                                      uuid="", tercero="", rfc="", en_cfdi=None, detalle=_texto(concepto, 120)))
            k = f"{grupo}_{impuesto.lower()}"
            cifras[k] = dict(cuenta=cta, impuesto=impuesto, inicial=_s(inicial), del_mes=_s(retenido), aplicado=_s(aplicado), final=_s(final))
            if retenido:
                puente.append(_puente(f"{impuesto} retenido {'a terceros' if grupo == 'practicadas' else 'por clientes'} · Σ de los CFDI = aumento del mes en {cta}",
                                      cfdi_total, retenido))
            if grupo == "practicadas" and inicial > aplicado:
                faltantes.append(_faltante(f"entero|{cta}", f"{impuesto} retenido en meses anteriores por {fm(inicial)}; en {nombre_periodo(periodo)} se "
                                           f"enteraron {fm(aplicado)}: quedan {fm(inicial - aplicado)} de meses anteriores sin su entero.", False,
                                           importe=inicial - aplicado, liga="auxiliares"))
    for i, p in enumerate(puente):
        if not p["cuadra"]:
            faltantes.append(_faltante(f"puente|{i}", f"El puente a libros no cuadra: {p['texto']} — CFDI {fm(p['papel'])}, libros {fm(p['libros'])}.", True,
                                       importe=abs(Decimal(p["diferencia"])), liga="balanza"))
    _resuelve("retenciones", periodo, faltantes)
    def suma(grupo, campo):
        return _s(sum((Decimal(v[campo]) for k, v in cifras.items() if k.startswith(grupo)), CERO))
    totales = dict(practicadas_del_mes=suma("practicadas", "del_mes"), enterado=suma("practicadas", "aplicado"), por_enterar=suma("practicadas", "final"),
                   sufridas_del_mes=suma("sufridas", "del_mes"), por_acreditar=suma("sufridas", "final"))
    return _cerrar("retenciones", periodo, dict(cifras=dict(cuentas=cifras, **totales), filas=filas, puente=puente), faltantes, usados)


# ══════════════════════════════════════════════════════════════════════════════ F09.5 · Vigilancia del umbral (DEC-35 · RQ-37)
def _ingresos(desde, hasta):
    """Ingresos contables (rubro «Ventas netas») entre dos fechas: abonos − cargos, sin apertura ni cierre."""
    cuentas = [c for c, r in catalogo.rubros_efectivos().items() if r and r[0] == "INGRESOS"]
    if not cuentas:
        return CERO
    with connection.cursor() as c:
        c.execute("SELECT coalesce(sum(l.haber - l.debe), 0)::numeric(18,2) FROM poliza_linea l JOIN poliza p ON p.id = l.poliza_id "
                  "WHERE p.fecha_economica BETWEEN %s AND %s AND p.tipo NOT IN ('apertura', 'cierre') AND l.cuenta = ANY(%s)", [desde, hasta, cuentas])
        return c.fetchone()[0]


def umbral(periodo):
    """Dos acumulados por RFC —últimos 12 meses y ejercicio en curso— frente al umbral del Capítulo X, con avisos (§10.2)."""
    ini, fin = _periodo(periodo)
    m = ini.year * 12 + ini.month - 1 - 11
    doce = _ingresos(date(m // 12, m % 12 + 1, 1), fin)
    ejercicio = _ingresos(date(fin.year, 1, 1), fin)
    tope, a1, a2 = valor("lisr.capx.umbral", fin), valor("lisr.capx.alerta_1", fin), valor("lisr.capx.alerta_2", fin)
    fuente = valor("isr.fuente_ingresos", fin)
    # F7 · Si los libros empezaron dentro de la ventana, los ingresos anteriores no están aquí: el acumulado es parcial y se dice.
    doce_ini = date(m // 12, m % 12 + 1, 1)
    apertura = Poliza.objects.filter(tipo="apertura").order_by("fecha_economica").values_list("fecha_economica", flat=True).first()
    parcial = apertura is not None and apertura >= doce_ini
    aviso = ""
    if parcial:
        cuales = "los últimos 12 meses" + (" y el ejercicio" if apertura > date(fin.year, 1, 1) and apertura.year == fin.year else "")
        aviso = (f"Los libros de esta empresa empiezan con la apertura del {apertura:%d/%m/%Y}: los ingresos anteriores no están en el sistema y el "
                 f"acumulado de {cuales} es parcial. El fiscalista suma lo de antes para vigilar el umbral (DEC-35).")
    out = dict(doce=_s(doce), ejercicio=_s(ejercicio), umbral=_s(tope) if tope is not None else None, avance=None, nivel="sin_parametro",
               parcial=parcial, aviso=aviso,
               alerta_1=_n(a1) if a1 is not None else None, alerta_2=_n(a2) if a2 is not None else None,
               fuente="ingresos contables (rubro «Ventas netas»)" + ("" if fuente is not None else "; la fuente oficial de los ingresos acumulables "
                                                                     "la define el fiscalista (decisión 8)"),
               fuente_firmada=fuente is not None)
    if tope is None or a1 is None or a2 is None or tope <= 0:
        out["texto"] = "Sin umbral ni avisos firmados para este ejercicio: los ingresos no se están vigilando (DEC-35)."
        return out
    mayor = max(doce, ejercicio)
    avance = (mayor * 100 / tope).quantize(Decimal("0.1"), ROUND_HALF_UP)
    nivel = "rebasado" if mayor > tope else ("alerta_2" if avance >= a2 else ("alerta_1" if avance >= a1 else "sin_alerta"))
    textos = {"sin_alerta": "Sin alerta.",
              "alerta_1": f"Alerta al {_n(a1)} %: el fiscalista revisa la proyección y las excepciones del art. 78-E.",
              "alerta_2": f"Alerta al {_n(a2)} %: papel de ISR con y sin factor; decisión documentada.",
              "rebasado": "Umbral rebasado: el papel de ISR se calcula con y sin factor; decisión documentada."}
    out.update(avance=str(avance), nivel=nivel, texto=f"{fm(mayor)} de {fm(tope)} ({avance} %). {textos[nivel]}")
    return out


# ══════════════════════════════════════════════════════════════════════════════ F09.4 · ISR provisional por perfil
OPCIONES_CAPX = (("aplica", "Aplica el factor del Capítulo X"), ("excepcion", "No aplica: excepción del art. 78-E documentada"),
                 ("no_aplica", "No aplica: los ingresos acumulables no rebasan el umbral"))


def papel_isr(periodo):
    ini, fin = _periodo(periodo)
    faltantes, usados = [], []
    regimen = _perfil(fin, usados, faltantes)
    metodo = REGIMENES.get(regimen, (None, None))[1]
    tasa = _usa("isr.tasa", fin, usados, faltantes)
    u = umbral(periodo)
    if u["nivel"] == "sin_parametro":
        for clave in ("lisr.capx.umbral", "lisr.capx.alerta_1", "lisr.capx.alerta_2"):
            _usa(clave, fin, usados, faltantes, para="Sin él no se vigila el umbral del Capítulo X (DEC-35).")
    else:
        for clave in ("lisr.capx.umbral", "lisr.capx.alerta_1", "lisr.capx.alerta_2"):
            _usa(clave, fin, usados, faltantes)
    if not u["fuente_firmada"]:
        faltantes.append(_faltante("fuente_ingresos", "Los ingresos del papel son los contables (rubro «Ventas netas»): la fuente oficial de los "
                                   "ingresos acumulables la define el fiscalista (decisión 8).", False, liga="fiscal"))
    else:
        _usa("isr.fuente_ingresos", fin, usados, faltantes)
    ejercicio_ini = date(fin.year, 1, 1)
    ingresos_mes, ingresos = _ingresos(ini, fin), _ingresos(ejercicio_ini, fin)
    fun = _funciones()
    c_ret = fun.get("venta.isr_retenido")
    retenido = sum((d - h for _, _, _, _, _, d, h in _movimientos([c_ret], ejercicio_ini, fin)), CERO) if c_ret else CERO
    # F1 · Todo acuse cuenta: el de un papel que después se revisó de nuevo (y quedó «sustituido») sigue siendo un pago hecho.
    anteriores = list(AcuseFiscal.objects.filter(papel__clase="isr", papel__periodo__gte=f"{fin.year}-01", papel__periodo__lt=periodo)
                      .select_related("papel").order_by("papel__periodo", "papel__version"))
    pagos = sum((a.importe for a in anteriores), CERO)
    cifras = dict(regimen=regimen, regimen_nombre=REGIMENES.get(regimen, ("sin regla de cálculo en el sistema",))[0], metodo=metodo,
                  ingresos_mes=_s(ingresos_mes), ingresos=_s(ingresos), retenido=_s(retenido), pagos_anteriores=_s(pagos),
                  pagos_detalle=[dict(periodo=a.papel.periodo, importe=_s(a.importe), operacion=a.numero_operacion) for a in anteriores])
    if u["parcial"]:
        faltantes.append(_faltante("ingresos_previos", u["aviso"], False, liga="fiscal"))
    calculos = []

    def provisional(base, etiqueta, coef=None):
        causado = _dos(base * tasa / 100) if tasa is not None else None
        a_pagar = max(causado - pagos - retenido, CERO) if causado is not None else None
        return dict(etiqueta=etiqueta, coeficiente=str(coef) if coef is not None else None, base=_s(base),
                    causado=_s(causado) if causado is not None else None, a_pagar=_s(a_pagar) if a_pagar is not None else None)

    if metodo == "coeficiente":
        coef = _usa("isr.coeficiente_utilidad", fin, usados, faltantes)
        perdidas = valor("isr.perdidas_pendientes", fin)
        if perdidas is None:
            faltantes.append(_faltante("perdidas", "Sin dato firmado de pérdidas fiscales pendientes de amortizar: el papel las toma como 0.00.", False,
                                       liga="fiscal"))
        else:
            _usa("isr.perdidas_pendientes", fin, usados, faltantes)
        perdidas = perdidas or CERO
        cifras["perdidas"] = _s(perdidas)
        if coef is not None:
            utilidad = _dos(ingresos * coef)
            cifras.update(coeficiente=_n(coef), utilidad_estimada=_s(utilidad))
            calculos.append(provisional(max(utilidad - perdidas, CERO), "Sin factor del Capítulo X", _n(coef)))
            if u["nivel"] in ("alerta_1", "alerta_2", "rebasado"):
                obliga = u["nivel"] != "alerta_1"
                faltantes.append(_faltante("capx", f"Umbral del Capítulo X: {u['texto']} "
                                           + ("La decisión de aplicar o no el factor se documenta antes de revisar el papel."
                                              if obliga else "Conviene dejar documentada la revisión de la proyección."), obliga,
                                           opciones=OPCIONES_CAPX, liga="fiscal", visto=u["nivel"]))
                factor = valor("lisr.capx.factor", fin)
                if factor is not None:
                    _usa("lisr.capx.factor", fin, usados, faltantes)
                    coef_f = (coef * factor).quantize(Decimal("0.000001"), ROUND_HALF_UP)
                    calculos.append(provisional(max(_dos(ingresos * coef_f) - perdidas, CERO), f"Con factor del Capítulo X ({_n(factor)})", _n(coef_f)))
    elif metodo == "flujo":
        cobrado = pagado = CERO
        # F5 · Por fecha: lo aplicado en el ejercicio menos lo que una reversión o una rectificación fechada en él devolvió
        # (sus renglones traen el signo contrario). El IVA sale siempre, también el que un cheque dejó en tránsito.
        q = (Aplicacion.objects.filter(fecha_efecto__range=(ejercicio_ini, fin))
             .filter(Q(clase__in=cartera.PAGOS) | Q(clase__in=cartera.DEVUELVEN, revierte_a__clase__in=cartera.PAGOS)).select_related("documento"))
        for a in q:
            sin_iva = a.importe - a.iva_trasladado - a.iva_transito
            if a.documento.tipo == "CXC":
                cobrado += sin_iva
            elif a.documento.tipo == "CXP":
                pagado += sin_iva
        cifras.update(ingresos_cobrados=_s(cobrado), deducciones_pagadas=_s(pagado))
        calculos.append(provisional(max(cobrado - pagado, CERO), "Flujo: ingresos cobrados − deducciones pagadas"))
        faltantes.append(_faltante("flujo", "El flujo sólo considera cobros y pagos aplicados a documentos de cartera: nómina, gastos sin documento "
                                   "y deducciones autorizadas los agrega el fiscalista antes de revisar.", True,
                                   opciones=(("completo", "Revisado: el flujo del papel está completo para este periodo"),), liga="cartera",
                                   visto=f"{_s(cobrado)}|{_s(pagado)}"))
    else:
        faltantes.append(_faltante("regimen", f"El régimen «{regimen or 'sin perfil'}» no tiene regla de cálculo de ISR provisional en el sistema: "
                                   "el papel lo arma el fiscalista fuera de la aplicación.", True, liga="inicio"))
    ultimas = _resuelve("isr", periodo, faltantes)
    decision = ultimas["capx"].decision if "capx" in ultimas and any(f["clave"] == "capx" for f in faltantes) else None
    elegido = calculos[0] if calculos else None
    if decision == "aplica":
        if len(calculos) > 1:
            elegido = calculos[1]
        else:
            _usa("lisr.capx.factor", fin, usados, faltantes, para="Se decidió aplicar el factor del Capítulo X y no hay factor firmado.")
            elegido = None
    cifras.update(umbral=u, calculos=calculos, decision_capx=decision, a_pagar=elegido["a_pagar"] if elegido else None,
                  causado=elegido["causado"] if elegido else None, base=elegido["base"] if elegido else None)
    de_ingresos = {c for c, r in catalogo.rubros_efectivos().items() if r and r[0] == "INGRESOS"}
    en_resultados = -sum((x for _, cta, x in estados._por_mes(ejercicio_ini, fin) if cta in de_ingresos), CERO)
    puente = [_puente("Ingresos del papel = ingresos del ejercicio en el estado de resultados (rubro «Ventas netas»)", ingresos, en_resultados)]
    if not puente[0]["cuadra"]:
        faltantes.append(_faltante("puente|0", f"El puente a libros no cuadra: papel {fm(ingresos)}, estado de resultados {fm(en_resultados)}.", True,
                                   liga="estados"))
    return _cerrar("isr", periodo, dict(cifras=cifras, filas=[], puente=puente), faltantes, usados)


# ══════════════════════════════════════════════════════════════════════════════ A51 · Revisión, devolución y acuse
PAPELES = {"iva": papel_iva, "retenciones": papel_retenciones, "isr": papel_isr}


def papel(clase, periodo):
    if clase not in PAPELES:
        raise ErrorFiscal("FIS-CLASE", "El papel es de IVA, de retenciones o de ISR.")
    return PAPELES[clase](periodo)


def vigente(clase, periodo):
    return PapelFiscal.objects.filter(clase=clase, periodo=periodo).exclude(estado="sustituido").first()


def versiones(clase, periodo):
    return list(PapelFiscal.objects.filter(clase=clase, periodo=periodo).order_by("-version"))


def estado(clase, periodo, vivo=None):
    """Preliminar → Revisado → Presentado, y si el libro cambió después de la revisión."""
    vivo = vivo or papel(clase, periodo)
    v = vigente(clase, periodo)
    if v is None:
        return dict(papel=vivo, version=None, marca="Preliminar", al_dia=True,
                    texto="Preliminar: tiene faltantes que lo detienen." if vivo["marca"] == "preliminar"
                    else "Sin faltantes que lo detengan: espera la revisión del fiscalista.")
    al_dia = v.hash == vivo["hash"]
    marca = "Presentado" if v.estado == "presentado" else "Revisado"
    return dict(papel=vivo, version=v, marca=marca if al_dia else f"{marca} v{v.version} · el libro cambió", al_dia=al_dia,
                texto=(f"{marca} v{v.version} por {v.revisado_por}." if al_dia else
                       f"{marca} v{v.version} por {v.revisado_por}, pero el papel de hoy ya no es el que se revisó: hace falta revisar una versión nueva."))


def resumen(periodo):
    return [dict(clase=c, nombre=n, **estado(c, periodo)) for c, n in CLASES.items()]


@transaccion_empresa
def resolver(clase, periodo, clave, decision, motivo):
    """El fiscalista resuelve un faltante (REP en conflicto, constancia, decisión del Capítulo X…) con su motivo."""
    _exigir("resolver_faltante", "Los faltantes del papel fiscal los resuelve el fiscalista.")
    motivo = _texto(motivo)
    f = next((x for x in papel(clase, periodo)["faltantes"] if x["clave"] == clave), None)
    if f is None or not f["opciones"]:
        raise ErrorFiscal("FIS-FALTANTE", "Ese faltante no está en el papel de hoy o no se resuelve con una decisión: se corrige en su origen.")
    if decision not in [o[0] for o in f["opciones"]]:
        raise ErrorFiscal("FIS-FALTANTE", "Elige una de las decisiones que ofrece el faltante.")
    if len(motivo) < 5:
        raise ErrorFiscal("FIS-MOTIVO", "Escribe el motivo o la evidencia de la decisión.")
    ctx = actual()
    r = ResolucionFiscal.objects.create(periodo=periodo, clase=clase, clave=clave, decision=decision, motivo=motivo, por=ctx.nombre_usuario,
                                        rol=ctx.rol, en=timezone.now(), huella=f["huella"])
    registrar("FALTANTE_FISCAL_RESUELTO", {"periodo": periodo, "clase": clase, "clave": clave, "decision": decision, "motivo": motivo,
                                          "importe": f["importe"], "huella": f["huella"]})
    return r


@transaccion_empresa
def revisar(clase, periodo, huella_vista, nota="", motivo=""):
    """El fiscalista aprueba el papel que vio: se congela con su huella. Con faltantes que lo detienen, sigue «preliminar»."""
    _exigir("revisar_papel", "El papel fiscal lo revisa el fiscalista.")
    vivo = papel(clase, periodo)
    if huella_vista != vivo["hash"]:
        raise ErrorFiscal("FIS-HUELLA", "El papel cambió desde que lo abriste: vuelve a cargarlo y revísalo de nuevo.")
    detienen = [f for f in vivo["faltantes"] if f["bloquea"]]
    if detienen:
        raise ErrorFiscal("FIS-PRELIMINAR", f"El papel es preliminar: {len(detienen)} faltante(s) lo detienen. " + detienen[0]["texto"])
    previo = PapelFiscal.objects.select_for_update().filter(clase=clase, periodo=periodo).exclude(estado="sustituido").first()
    motivo = _texto(motivo)
    if previo is not None:
        if previo.hash == vivo["hash"]:
            return previo
        if len(motivo) < 5:
            raise ErrorFiscal("FIS-MOTIVO", f"Ya hay una versión {previo.version} {previo.estado}: indica por qué se revisa una nueva"
                                            f"{' (lo presentado se corrige con una complementaria que presenta una persona)' if previo.estado == 'presentado' else ''}.")
        PapelFiscal.objects.filter(pk=previo.pk).update(estado="sustituido")
    ctx = actual()
    p = PapelFiscal.objects.create(periodo=periodo, clase=clase, version=(previo.version + 1) if previo else 1, estado="revisado", contenido=vivo,
                                   cifras=vivo["cifras"], hash=vivo["hash"], nota=_texto(nota), motivo=motivo if previo else "",
                                   revisado_por=ctx.nombre_usuario, revisado_rol=ctx.rol, revisado_en=timezone.now())
    registrar("PAPEL_FISCAL_REVISADO", {"periodo": periodo, "clase": clase, "version": p.version, "hash": p.hash, "motivo": p.motivo,
                                       "sustituye": previo.version if previo else None})
    return p


@transaccion_empresa
def devolver(clase, periodo, motivo):
    """El fiscalista devuelve el papel: nace un hallazgo para el contador con el motivo (A51 · «Devuelve»)."""
    _exigir("revisar_papel", "El papel fiscal lo revisa el fiscalista.")
    motivo = _texto(motivo)
    if len(motivo) < 5:
        raise ErrorFiscal("FIS-MOTIVO", "Escribe qué debe corregirse antes de volver a revisar.")
    vivo, ctx = papel(clase, periodo), actual()
    h, nuevo = Hallazgo.objects.get_or_create(clave=f"{PREFIJO_HALLAZGO}{clase}|{periodo}|{vivo['hash'][:12]}", defaults=dict(
        tipo="FIS", severidad="media", titulo=f"Papel de {CLASES[clase]} de {nombre_periodo(periodo)} devuelto por el fiscalista", creado_por=ctx.nombre_usuario,
        detalle=dict(evidencia=motivo, expuesto=None, accion="Corregir en el libro lo que señala el fiscalista y avisarle", liga="fiscal",
                     origen="fiscalista", papel=clase, periodo=periodo)))
    if nuevo:
        registrar("PAPEL_FISCAL_DEVUELTO", {"periodo": periodo, "clase": clase, "hash": vivo["hash"], "motivo": motivo, "hallazgo": h.id})
    return h


@transaccion_empresa
def exigir_acuse():
    """X4 · Quién registra un acuse. La pantalla lo pregunta antes de guardar el archivo que se adjunta."""
    _exigir("registrar_acuse", "El acuse de la presentación lo registra el contador o el fiscalista.")


@transaccion_empresa
def registrar_acuse(clase, periodo, numero_operacion, fecha, presento, importe, fuente=None):
    """Una persona presentó fuera de la aplicación; aquí queda su acuse y el papel pasa a «Presentado»."""
    exigir_acuse()
    numero_operacion, presento = _texto(numero_operacion, 80), _texto(presento, 120)
    try:
        importe = Decimal(str(importe).replace(",", "").strip())
        if not importe.is_finite() or abs(importe) >= TOPE_VALOR:
            raise InvalidOperation
        importe = _dos(importe)
    except (InvalidOperation, ValueError):
        raise ErrorFiscal("FIS-ACUSE", "Indica el importe pagado (0.00 si no hubo pago).")
    if not numero_operacion or not presento or not isinstance(fecha, date) or importe < 0:
        raise ErrorFiscal("FIS-ACUSE", "Indica el número de operación del acuse, la fecha, quién presentó y el importe pagado.")
    p = PapelFiscal.objects.select_for_update().filter(clase=clase, periodo=periodo).exclude(estado="sustituido").first()
    if p is None:
        raise ErrorFiscal("FIS-ACUSE", "Sólo se registra el acuse de un papel revisado por el fiscalista.")
    if p.estado == "presentado":
        if p.acuse.numero_operacion == numero_operacion:
            return p.acuse
        raise ErrorFiscal("FIS-ACUSE", f"La versión {p.version} ya tiene su acuse ({p.acuse.numero_operacion}). Una complementaria nace de revisar una versión nueva.")
    if p.hash != papel(clase, periodo)["hash"]:
        raise ErrorFiscal("FIS-ACUSE", "El papel de hoy ya no es el que revisó el fiscalista: primero se revisa la versión nueva.")
    if not Cierre.objects.filter(periodo=periodo, estado="cerrado").exists():
        raise ErrorFiscal("FIS-ACUSE", f"{nombre_periodo(periodo).capitalize()} no tiene un cierre liberado: lo que sale del despacho sale de un periodo cerrado.")
    ctx = actual()
    a = AcuseFiscal.objects.create(papel=p, numero_operacion=numero_operacion, fecha_presentacion=fecha, presento=presento, importe=importe,
                                   fuente=fuente, registrado_por=ctx.nombre_usuario, registrado_en=timezone.now())
    PapelFiscal.objects.filter(pk=p.pk).update(estado="presentado")
    # DEC-40 · Una declaración presentada es efecto externo: reabrir el periodo pedirá la firma del socio.
    EfectoExterno.objects.get_or_create(periodo=periodo, clase="declaracion_presentada", referencia=f"{CLASES[clase]} · operación {numero_operacion}",
                                        defaults=dict(fecha=fecha, registrado_por=ctx.nombre_usuario, registrado_en=timezone.now()))
    registrar("ACUSE_FISCAL", {"periodo": periodo, "clase": clase, "version": p.version, "operacion": numero_operacion, "fecha": fecha.isoformat(),
                              "presento": presento, "importe": str(importe), "hash_papel": p.hash,
                              "huella_archivo": fuente.huella if fuente is not None else None})
    return a


def integro(p):
    """El papel congelado sigue siendo el que se firmó."""
    c = dict(p.contenido)
    h = c.pop("hash", None)
    return h == p.hash and _h(c) == p.hash


# ══════════════════════════════════════════════════════════════════════════════ Lo fiscal que la lista de cierre debe ver (§10.6)
def pendientes_de_cierre(periodo):
    """Pendientes fiscales que no detienen el cierre contable: REP discrepante, retención sin constancia y aviso del umbral."""
    out = []
    try:
        ret = papel_retenciones(periodo)
        sin = [f for f in ret["faltantes"] if f["clave"].startswith("constancia|") and not f["resolucion"]]
        if sin:
            out.append(dict(clave="fiscal|constancias", control="Retenciones sufridas", categoria="fiscal", liga="fiscal",
                            evidencia="Papel de retenciones",
                            resultado=f"{len(sin)} retención(es) sufrida(s) sin constancia por {fm(sum(Decimal(f['importe']) for f in sin))}: "
                                      "no se acreditan hasta tenerla."))
        iva = papel_iva(periodo)
        conflictos = [f for f in iva["faltantes"] if f["clave"].startswith("rep|") and not f["resolucion"]]
        if conflictos:
            out.append(dict(clave="fiscal|rep_conflicto", control="REP en conflicto", categoria="fiscal", liga="fiscal", evidencia="Papel de IVA",
                            resultado=f"{len(conflictos)} documento(s) con REP distinto de lo aplicado: {fm(iva['cifras']['en_disputa'])} de IVA en "
                                      "disputa; el papel de IVA queda preliminar hasta que el fiscalista resuelva."))
        u = umbral(periodo)
        if u["nivel"] in ("alerta_1", "alerta_2", "rebasado"):
            out.append(dict(clave="fiscal|umbral", control="Umbral del Capítulo X", categoria="fiscal", liga="fiscal", evidencia="Vigilancia DEC-35",
                            resultado=u["texto"]))
    except ErrorFiscal:
        pass
    return out
