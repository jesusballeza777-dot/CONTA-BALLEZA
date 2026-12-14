"""F03 · Motor de clasificación (M20, A43, D-58) sin IA.

Propone la cuenta de cada concepto de una compra como lo haría el despacho, sin crear cuentas y explicando
por qué. Cada concepto se clasifica por separado, en este orden:

    corrección   la persona ya eligió la cuenta de ese concepto en ese documento
    N1           regla aprobada por el contador: «este RFC + ClaveProdServ» y después «siempre este RFC»
    N2           historial del RFC: ≥ 3 facturas en 12 meses y ≥ 80 % a una cuenta → cuenta dominante.
                 Si el concepto es distinto de los que fueron a esa cuenta NO se hereda: baja a N3 «variante»
    N3           ClaveProdServ exacta
    N4           criterio del despacho (prefijo de ClaveProdServ y/o uso del CFDI)
    N6           por clasificar: no se puede validar sin cuenta                      (N5, la IA, llega en F08)

RQ-20: nunca propone una cuenta inexistente, acumulativa o inactiva. RQ-21: cada línea guarda nivel, razón,
evidencia y versión de la regla. DEC-33: la confianza sólo ordena la cola (ver `confianza.py`); ningún nivel
autoriza. V-41: la descripción del concepto es un dato que se muestra; nunca se interpreta como instrucción.
V-24: una regla nace en borrador, la aprueba el contador y tres correcciones seguidas la suspenden.
"""
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal

from django.db.models import Count, Max
from django.utils import timezone

from despacho.bitacora import registrar, transaccion_empresa
from despacho.contexto import actual
from despacho.permisos import puede

from . import confianza
from .catalogo import ErrorCatalogo, normalizar_codigo, rubros_efectivos
from .contabilidad import fm
from .models import (Aclaracion, ClasificacionLinea, CorreccionClasificacion, Cuenta, DocumentoFiscal, Periodo, PoliticaAgrupacion,
                     Propuesta, ReglaClasificacion, RevisionTiempo, TerceroRol)
from .plantillas import CRITERIOS, FUENTE_CRITERIOS

CENT = Decimal("0.01")
CERO = Decimal("0.00")
# Umbrales del nivel N2 (M20): «historial ≥ 3 facturas en 12 meses y ≥ 80 % a una cuenta».
N2_MINIMO = 3
N2_MESES = 12
N2_PROPORCION = Decimal("0.80")
CORRECCIONES_QUE_SUSPENDEN = 3          # V-24
VIVAS = ("preparada", "en_revision", "devuelta")
NIVELES = ("N1", "N2", "N3", "N4", "N6", "MANUAL")
# De la evidencia más firme a la más débil: el nivel de una propuesta es el más débil de sus conceptos.
DEBILIDAD = {"N1": 0, "N2": 1, "N3": 2, "N4": 3, "MANUAL": 4, "N6": 5}
NOMBRES_NIVEL = {"N1": "N1 · regla aprobada", "N2": "N2 · historial del RFC", "N3": "N3 · ClaveProdServ", "N4": "N4 · criterio del despacho",
                 "N6": "N6 · por clasificar", "MANUAL": "Corrección de una persona"}
ALCANCES_CORRECCION = {"factura": "sólo esta factura", "rfc": "siempre este RFC", "rfc_clave": "este RFC + ClaveProdServ"}
TOPE_TIEMPO = 30 * 60                   # una ficha abierta más de 30 minutos es una sesión interrumpida, no un tiempo de revisión


class ErrorClasificacion(ValueError):
    """Rechazo del motor de clasificación, con código (CLA-n) y mensaje en español."""

    def __init__(self, codigo, mensaje):
        super().__init__(f"{codigo} · {mensaje}")
        self.codigo, self.mensaje = codigo, mensaje


@dataclass
class Linea:
    """La clasificación de un concepto."""
    renglon: int
    clave: str
    descripcion: str
    importe: Decimal                    # importe − descuento del concepto, como viene
    cuenta: str | None = None
    nivel: str = "N6"
    razon: str = ""
    evidencia: dict = field(default_factory=dict)
    regla: ReglaClasificacion | None = None
    variante: bool = False
    agrupada: bool = False
    cuenta_propia: str | None = None
    k: int = 0
    n: int = 0
    impuestos: tuple = ()

    @property
    def wilson(self):
        return confianza.wilson_inferior(self.k, self.n)

    @property
    def nombre_nivel(self):
        return NOMBRES_NIVEL[self.nivel]

    @property
    def etiqueta(self):
        """Como en B-16: «N2 · 14 de 15»."""
        base = "Manual" if self.nivel == "MANUAL" else self.nivel
        if self.nivel == "N2":
            base += f" · {self.k} de {self.n}"
        return base + (" · variante" if self.variante else "")


# ════════════════════════════════════════════════════════════════════════════════ Cuentas que se pueden proponer
def _exigir(permiso, mensaje):
    if not puede(actual().rol, permiso):
        raise ErrorClasificacion("CLA-1", mensaje)


def cuentas_proponibles():
    """RQ-20 · Sólo cuentas existentes, afectables, activas y en moneda de registro; nunca la subcuenta de un tercero."""
    de_terceros = set(TerceroRol.objects.values_list("subcuenta_id", flat=True))
    moneda = actual().empresa.moneda_registro
    return {c.codigo: c for c in Cuenta.objects.filter(afectable=True, estado="activa", moneda=moneda) if c.codigo not in de_terceros}


def cuenta_valida(codigo, proponibles=None):
    """Devuelve la cuenta o lanza CLA-2 con el motivo."""
    try:
        codigo = normalizar_codigo(codigo)
    except ErrorCatalogo:
        raise ErrorClasificacion("CLA-2", f"«{str(codigo)[:20]}» no es una cuenta del catálogo (formato 000-00-000).")
    proponibles = cuentas_proponibles() if proponibles is None else proponibles
    c = proponibles.get(codigo)
    if c is None:
        raise ErrorClasificacion("CLA-2", f"La cuenta {codigo} no existe, es acumulativa, está inactiva o es la subcuenta de un tercero: "
                                          "no se puede proponer (RQ-20).")
    return c


# ════════════════════════════════════════════════════════════════════════════════ Reglas vigentes
def _un_anio_antes(d):
    try:
        return d.replace(year=d.year - N2_MESES // 12)
    except ValueError:                                  # 29 de febrero
        return d.replace(year=d.year - N2_MESES // 12, day=28)


def reglas_para(fecha):
    """Reglas que clasifican un documento de esa fecha: la versión más alta cuya vigencia la cubre, si sigue aprobada.

    Una versión reemplazada (o suspendida) no clasifica nada, ni siquiera dentro de la vigencia que tuvo: quien la reemplazó
    dijo que esa cuenta ya no es la buena, así que sus documentos pendientes bajan a historial o a «por clasificar» y los
    decide una persona. Si la versión nueva debe regir también hacia atrás, el contador la aprueba con esa fecha."""
    por_llave = {}
    for r in ReglaClasificacion.objects.filter(estado__in=("aprobada", "reemplazada"), vigente_desde__lte=fecha).order_by("version"):
        if r.vigente_hasta is not None and fecha > r.vigente_hasta:
            continue
        por_llave[r.llave] = r                          # la versión mayor pisa a la anterior
    return {k: r for k, r in por_llave.items() if r.estado == "aprobada"}


def validadas_en_pie():
    """DEC-33 · La evidencia es lo validado que sigue en pie: ni revertido con contrapartida ni cancelado después en el SAT."""
    return (Propuesta.objects.filter(estado="validada").exclude(poliza__contrapartida__isnull=False)
            .exclude(documento__estado_sat="cancelado"))


def _correcciones_por_regla(desde=None, regla=None):
    """Correcciones a una regla, UNA por factura (una factura con tres conceptos corregidos es una corrección: V-24, DEC-33)."""
    q = CorreccionClasificacion.objects.filter(regla_antes__isnull=False)
    if regla is not None:
        q = q.filter(regla_antes=regla)
    if desde is not None:
        q = q.filter(corregida_en__gt=desde)
    return dict(q.values_list("regla_antes_id").annotate(n=Count("documento_id", distinct=True)))


def historial(rfc, fecha, excepto_documento=None):
    """Historial validado del RFC: sus facturas con fecha posterior a 12 meses antes de `fecha` (la del documento).

    No hay tope hacia adelante: lo que la persona ya validó de ese RFC cuenta aunque el documento que se revisa
    sea de unos días antes (la cola no se valida en orden de fecha, sino de exposición).

    Devuelve dict(n, k, cuenta, claves, comparables): n facturas, k a la cuenta dominante, las ClaveProdServ que
    fueron a esa cuenta y hasta cinco facturas comparables. La cuenta de una factura es la de su concepto mayor.
    """
    filas = (ClasificacionLinea.objects
             .filter(propuesta__in=validadas_en_pie(), propuesta__documento__rol="recibido", propuesta__documento__emisor_rfc=rfc,
                     propuesta__documento__fecha_economica__gt=_un_anio_antes(fecha),
                     cuenta__isnull=False)
             .exclude(propuesta__documento_id=excepto_documento)
             .values_list("propuesta__documento_id", "propuesta__documento__referencia", "cuenta_id", "clave_prod_serv", "importe")
             .order_by("propuesta__documento__fecha_economica", "propuesta__documento_id", "renglon"))
    por_doc, referencias, claves = {}, {}, {}
    for doc_id, ref, cuenta, clave, importe in filas:
        por_doc.setdefault(doc_id, Counter())[cuenta] += importe
        referencias[doc_id] = ref
        claves.setdefault(cuenta, set()).add(clave)
    principales = {d: min(c, key=lambda k: (-c[k], k)) for d, c in por_doc.items()}
    cuentas = Counter(principales.values())
    if not cuentas:
        return dict(n=0, k=0, cuenta=None, claves=set(), comparables=[])
    dominante = min(cuentas, key=lambda k: (-cuentas[k], k))
    return dict(n=len(principales), k=cuentas[dominante], cuenta=dominante, claves=claves.get(dominante, set()),
                comparables=[referencias[d] for d, c in principales.items() if c == dominante][-5:])


def marcador(regla):
    """(k, n) de una regla: validaciones sin corrección y total de veces que una persona la tuvo enfrente."""
    usos = (ClasificacionLinea.objects.filter(regla=regla, propuesta__in=validadas_en_pie()).values("propuesta_id").distinct().count())
    correcciones = _correcciones_por_regla(regla=regla).get(regla.id, 0)
    return usos, usos + correcciones


def marcadores():
    """{regla_id: (k, n)} de todas las reglas, con el mismo criterio que `marcador`."""
    usos = dict(ClasificacionLinea.objects.filter(regla__isnull=False, propuesta__in=validadas_en_pie())
                .values_list("regla_id").annotate(n=Count("propuesta_id", distinct=True)))
    corr = _correcciones_por_regla()
    return {r: (usos.get(r, 0), usos.get(r, 0) + corr.get(r, 0)) for r in set(usos) | set(corr)}


def _impuestos_del_concepto(c):
    """Tratamiento fiscal del concepto tal como viene: sirve para saber si dos conceptos «no cambian IVA» (DEC-14)."""
    t = tuple(sorted((x.get("impuesto") or "", x.get("factor") or "", x.get("tasa") or "") for x in c.get("traslados", [])))
    r = tuple(sorted((x.get("impuesto") or "", x.get("factor") or "", x.get("tasa") or "") for x in c.get("retenciones", [])))
    return (t, r, c.get("objeto_imp") or "")


# ════════════════════════════════════════════════════════════════════════════════ Clasificar
def clasificar(doc):
    """Clasifica cada concepto de un CFDI recibido. No escribe nada. Devuelve una `Linea` por concepto."""
    proponibles = cuentas_proponibles()
    reglas = reglas_para(doc.fecha_economica)
    rfc, uso = doc.emisor_rfc, (doc.uso_cfdi or "").upper()
    hist = historial(rfc, doc.fecha_economica, excepto_documento=doc.id)
    manuales = {}
    for c in CorreccionClasificacion.objects.filter(documento=doc).order_by("id"):
        manuales[c.renglon] = c                         # manda la última
    marcadores = {}

    def de_regla(r):
        if r.id not in marcadores:
            marcadores[r.id] = marcador(r)
        return marcadores[r.id]

    def utilizable(r, notas):
        if r.cuenta_id in proponibles:
            return True
        notas.append(f"La regla {r.nivel} v{r.version} apunta a {r.cuenta_id}, que ya no se puede usar (RQ-20): no se aplicó.")
        return False

    lineas = []
    for i, c in enumerate(doc.conceptos or []):
        clave = str(c.get("clave") or "").strip()
        importe = (Decimal(c.get("importe") or "0") - Decimal(c.get("descuento") or "0"))
        l = Linea(renglon=i, clave=clave, descripcion=str(c.get("descripcion") or "")[:300], importe=importe,
                  impuestos=_impuestos_del_concepto(c))
        notas = []
        # ── La decisión de una persona sobre este concepto de este documento manda ──
        m = manuales.get(i)
        if m is not None:
            if m.cuenta_id in proponibles:
                l.cuenta, l.nivel = m.cuenta_id, "MANUAL"
                l.razon = (f"Corrección de {m.corregida_por} del {timezone.localtime(m.corregida_en):%d/%m/%Y} "
                           f"({ALCANCES_CORRECCION[m.alcance]}).")
                l.evidencia = {"correccion": m.id, "alcance": m.alcance}
                lineas.append(l)
                continue
            notas.append(f"La corrección a {m.cuenta_id} ya no aplica: la cuenta no se puede usar (RQ-20).")
        # ── N1 · regla aprobada ──
        r = reglas.get(("rfc_clave", rfc, clave, "")) or reglas.get(("rfc", rfc, "", ""))
        if r is not None and utilizable(r, notas):
            l.cuenta, l.nivel, l.regla = r.cuenta_id, "N1", r
            l.k, l.n = de_regla(r)
            l.razon = f"Regla aprobada v{r.version}: {r.condicion.lower()} → {r.cuenta_id} (aprobó {r.aprobada_por})."
        # ── N2 · historial del RFC ──
        if l.cuenta is None and hist["n"] >= N2_MINIMO and Decimal(hist["k"]) / Decimal(hist["n"]) >= N2_PROPORCION \
                and hist["cuenta"] in proponibles:
            if clave in hist["claves"]:
                l.cuenta, l.nivel, l.k, l.n = hist["cuenta"], "N2", hist["k"], hist["n"]
                l.razon = (f"{hist['k']} de {hist['n']} facturas de este RFC en {N2_MESES} meses fueron a {hist['cuenta']} "
                           f"(límite inferior {confianza.cuatro(confianza.wilson_inferior(hist['k'], hist['n']))}).")
                l.evidencia = {"comparables": hist["comparables"]}
            else:
                l.variante = True
                notas.append(f"Variante: el proveedor es habitual ({hist['k']} de {hist['n']} a {hist['cuenta']}) pero este concepto "
                             f"({clave or 'sin clave'}) es distinto: no se hereda la cuenta.")
        # ── N3 · ClaveProdServ exacta ──
        if l.cuenta is None:
            r = reglas.get(("clave", "", clave, ""))
            if r is not None and utilizable(r, notas):
                l.cuenta, l.nivel, l.regla = r.cuenta_id, "N3", r
                l.k, l.n = de_regla(r)
                l.razon = f"ClaveProdServ {clave} → {r.cuenta_id} (regla v{r.version})."
        # ── N4 · criterio del despacho: el más específico ──
        if l.cuenta is None:
            candidatos = []
            for (alcance, _, prefijo, uso_regla), r in reglas.items():
                if alcance != "criterio" or (prefijo and not clave.startswith(prefijo)) or (uso_regla and uso_regla != uso):
                    continue
                candidatos.append(((len(prefijo), bool(uso_regla), r.version, -r.id), r))
            for _, r in sorted(candidatos, key=lambda x: x[0], reverse=True):
                if utilizable(r, notas):
                    l.cuenta, l.nivel, l.regla = r.cuenta_id, "N4", r
                    l.k, l.n = de_regla(r)
                    l.razon = f"{r.condicion} → {r.cuenta_id} (v{r.version})."
                    break
        # ── N6 · por clasificar ──
        if l.cuenta is None:
            if hist["n"] and not l.variante:
                falta = (f"el historial del RFC no alcanza ({hist['k']} de {hist['n']}; se necesitan {N2_MINIMO} facturas y "
                         f"{int(N2_PROPORCION * 100)} % a una cuenta)")
            else:
                falta = "el RFC no tiene historial" if not l.variante else "el concepto es una variante"
            l.razon = f"Por clasificar: no hay regla aprobada, {falta} y ningún criterio cubre la clave {clave or '(sin clave)'}."
        if notas:
            l.razon = (l.razon + " " + " ".join(notas)).strip()
        if l.regla is not None:
            l.evidencia = {"regla": l.regla.id, "version": l.regla.version}
        l.evidencia.update({"k": l.k, "n": l.n, "laplace": str(confianza.cuatro(confianza.laplace(l.k, l.n))),
                            "wilson": str(confianza.cuatro(l.wilson))})
        lineas.append(l)
    _agrupar_pequenos(lineas, proponibles)
    return lineas


def politica_vigente():
    return PoliticaAgrupacion.objects.filter(estado="aprobada").first()


def _agrupar_pequenos(lineas, proponibles):
    """DEC-14 · Un concepto pequeño se suma a la cuenta del concepto mayor sólo si el contador aprobó la política
    y el cambio no altera IVA, costo, activo, sucursal ni naturaleza. Un concepto sin cuenta nunca se agrupa."""
    politica = politica_vigente()
    con_cuenta = [l for l in lineas if l.cuenta]
    if politica is None or len(con_cuenta) < 2:
        return
    mayor = max(con_cuenta, key=lambda l: (l.importe, -l.renglon))
    rubros = rubros_efectivos()
    principal = proponibles[mayor.cuenta]
    for l in con_cuenta:
        if l is mayor or l.cuenta == mayor.cuenta or l.importe > politica.tope or l.nivel == "MANUAL":
            continue
        propia = proponibles[l.cuenta]
        if l.impuestos != mayor.impuestos:                                            # cambiaría el IVA
            continue
        if (propia.tipo, propia.naturaleza, propia.clase_flujo) != (principal.tipo, principal.naturaleza, principal.clase_flujo):
            continue                                                                   # cambiaría la naturaleza
        if rubros.get(propia.codigo) != rubros.get(principal.codigo):                  # cambiaría costo, activo o rubro
            continue
        l.cuenta_propia, l.cuenta, l.agrupada = l.cuenta, mayor.cuenta, True
        l.razon += (f" Agrupado con «{mayor.descripcion[:60]}» en {mayor.cuenta} por la política de conceptos pequeños "
                    f"v{politica.version} (hasta {fm(politica.tope)}; no cambia IVA, costo, activo ni naturaleza · DEC-14).")
        l.evidencia["politica"] = politica.version


# ════════════════════════════════════════════════════════════════════════════════ Orden de la cola (DEC-33)
def orden_de(total, lineas):
    """(nivel, k, n, confianza, exposición) de una propuesta: exposición = Σ (1 − Wilson) × parte del total de cada concepto."""
    total = Decimal(total)
    base = sum((abs(l.importe) for l in lineas), CERO)
    if not lineas or base == 0:
        return "N6", 0, 0, CERO, total.quantize(CENT)
    expuesto = sum(((Decimal(1) - l.wilson) * abs(l.importe) / base for l in lineas), Decimal(0))
    expo = (total * expuesto).quantize(CENT, ROUND_HALF_UP)
    debil = min(lineas, key=lambda l: (l.wilson, -DEBILIDAD[l.nivel], l.renglon))
    nivel = max((l.nivel for l in lineas), key=lambda n: DEBILIDAD[n])
    return nivel, debil.k, debil.n, confianza.cuatro(Decimal(1) - expuesto), max(CERO, expo)


def orden_por_marcador(total, k, n, nivel="N1"):
    w = confianza.wilson_inferior(k, n)
    return nivel, k, n, confianza.cuatro(w), confianza.exposicion(total, w)


def descriptor(lineas):
    """Texto de la regla de una propuesta de compra (RQ-21): cambia cuando cambia el nivel, la regla o su versión."""
    partes = []
    for l in lineas:
        if l.regla is not None:
            t = f"{l.nivel} · regla #{l.regla.id} v{l.regla.version}"
        elif l.nivel == "N2":
            t = "N2 · historial del RFC"
        elif l.nivel == "MANUAL":
            t = f"corrección #{l.evidencia.get('correccion')}"
        else:
            t = "N6 · por clasificar"
        if l.variante:
            t += " (variante)"
        if l.agrupada:
            t += f" (agrupado, política v{l.evidencia.get('politica')})"
        if t not in partes:
            partes.append(t)
    return " + ".join(partes) or "N6 · por clasificar"


def guardar_lineas(prop, lineas):
    """RQ-21 · Deja escrito, junto con la propuesta, por qué cada concepto va a su cuenta."""
    ClasificacionLinea.objects.bulk_create([
        ClasificacionLinea(propuesta=prop, renglon=l.renglon, clave_prod_serv=l.clave, descripcion=l.descripcion,
                           importe=l.importe.quantize(CENT, ROUND_HALF_UP), cuenta_id=l.cuenta, cuenta_propia_id=l.cuenta_propia,
                           nivel=l.nivel, razon=l.razon, evidencia=l.evidencia, regla=l.regla,
                           regla_version=l.regla.version if l.regla else None, variante=l.variante, agrupada=l.agrupada)
        for l in lineas])


# ════════════════════════════════════════════════════════════════════════════════ F15.8 · N5 determinista (MA-19)
UMBRAL_PARECIDO = 0.60          # similitud de texto mínima para «concepto parecido» (dato técnico de presentación, no fiscal)
MAX_SUGERENCIAS = 3
MAX_CANDIDATOS = 3000           # descripciones validadas que se comparan, las más recientes


def _norma(t):
    import unicodedata
    t = unicodedata.normalize("NFKD", str(t or "")).encode("ascii", "ignore").decode().lower()
    return " ".join("".join(ch if ch.isalnum() else " " for ch in t).split())


def _con_trgm():
    """¿El servidor tiene `pg_trgm` instalado? Si no, la similitud se calcula con difflib (mismo umbral)."""
    from django.db import connection
    with connection.cursor() as c:
        c.execute("SELECT 1 FROM pg_extension WHERE extname = 'pg_trgm'")
        return c.fetchone() is not None


def _parecidos(descripcion, excepto_documento):
    """[(similitud, descripción, cuenta, referencia, emisor)] de conceptos validados que se parecen al de la ficha."""
    texto = _norma(descripcion)
    if len(texto) < 4:
        return []
    base = (ClasificacionLinea.objects.filter(propuesta__in=validadas_en_pie(), propuesta__documento__rol="recibido", cuenta__isnull=False)
            .exclude(propuesta__documento_id=excepto_documento).exclude(descripcion=""))
    campos = ("descripcion", "cuenta_id", "propuesta__documento__referencia", "propuesta__documento__emisor_nombre")
    if _con_trgm():
        try:
            from django.db.models import FloatField
            from django.db.models.expressions import RawSQL
            filas = (base.annotate(sim=RawSQL("similarity(lower(clasificacion_linea.descripcion), %s)", (texto,), output_field=FloatField()))
                     .filter(sim__gte=UMBRAL_PARECIDO).order_by("-sim", "-propuesta_id").values_list("sim", *campos)[:50])
            return [(float(x[0]), *x[1:]) for x in filas]
        except Exception:                                 # una función ausente en el esquema no tumba la ficha: difflib
            pass
    import difflib
    out = []
    for d, cuenta, ref, emisor in base.order_by("-propuesta_id").values_list(*campos)[:MAX_CANDIDATOS]:
        m = difflib.SequenceMatcher(None, texto, _norma(d))
        if m.real_quick_ratio() >= UMBRAL_PARECIDO and m.quick_ratio() >= UMBRAL_PARECIDO:
            r = m.ratio()
            if r >= UMBRAL_PARECIDO:
                out.append((r, d, cuenta, ref, emisor))
    return sorted(out, key=lambda x: -x[0])


def sugerencias(doc, linea, proponibles=None):
    """F15.8 · Para un concepto por clasificar (N6): las cuentas que este RFC ya usó en lo validado y las de conceptos
    parecidos que una persona validó. Sólo se muestran con su porqué; nunca se aplican: la persona elige (y su elección es
    una corrección como cualquier otra). Determinista: no necesita la IA. Sólo cuentas proponibles (RQ-20)."""
    proponibles = cuentas_proponibles() if proponibles is None else proponibles
    por = {}
    usos = {}
    for ref, cuenta in (ClasificacionLinea.objects.filter(propuesta__in=validadas_en_pie(), propuesta__documento__rol="recibido",
                                                          propuesta__documento__emisor_rfc=doc.emisor_rfc, cuenta__isnull=False)
                        .exclude(propuesta__documento_id=doc.id).order_by("propuesta__documento__fecha_economica", "propuesta_id")
                        .values_list("propuesta__documento__referencia", "cuenta_id")):
        usos.setdefault(cuenta, [])
        if ref not in usos[cuenta]:
            usos[cuenta].append(ref)
    total = len({r for refs in usos.values() for r in refs})
    for cuenta, refs in sorted(usos.items(), key=lambda x: (-len(x[1]), x[0])):
        if cuenta in proponibles:
            por[cuenta] = dict(cuenta=cuenta, nombre=proponibles[cuenta].nombre, origen="rfc", peso=(2, len(refs)),
                               razones=[f"Este proveedor la usó en {len(refs)} de {total} factura{'s' if total != 1 else ''} validada"
                                        f"{'s' if total != 1 else ''} ({', '.join(refs[-3:])})."])
    for sim, d, cuenta, ref, emisor in _parecidos(linea.descripcion, doc.id):
        if cuenta not in proponibles:
            continue
        razon = f"Concepto parecido ({int(sim * 100)} %): «{d[:60]}» de {emisor or 'otro proveedor'} ({ref})."
        if cuenta in por:
            if len(por[cuenta]["razones"]) < 2 and por[cuenta]["origen"] == "rfc":
                por[cuenta]["razones"].append(razon)
            continue
        por[cuenta] = dict(cuenta=cuenta, nombre=proponibles[cuenta].nombre, origen="parecido", peso=(1, sim), razones=[razon])
    return sorted(por.values(), key=lambda x: x["peso"], reverse=True)[:MAX_SUGERENCIAS]


def lineas_guardadas(prop):
    """Las líneas de clasificación tal como quedaron escritas con la propuesta, en la forma que usa la pantalla."""
    out = []
    for c in ClasificacionLinea.objects.filter(propuesta=prop).select_related("regla"):
        out.append(Linea(renglon=c.renglon, clave=c.clave_prod_serv, descripcion=c.descripcion, importe=c.importe, cuenta=c.cuenta_id,
                         nivel=c.nivel, razon=c.razon, evidencia=c.evidencia, regla=c.regla, variante=c.variante, agrupada=c.agrupada,
                         cuenta_propia=c.cuenta_propia_id, k=int(c.evidencia.get("k", 0)), n=int(c.evidencia.get("n", 0))))
    return out


def refrescar_orden():
    """Recalcula la exposición de las propuestas vivas de compra cuando cambia el marcador de sus reglas.

    No cambia lo que la persona valida (contenido y huella): sólo el orden de la cola. El historial N2 de un RFC se
    refresca al preparar de nuevo sus documentos.
    """
    vivas = {p.id: p for p in Propuesta.objects.filter(estado__in=VIVAS, documento__rol="recibido").select_related("documento")}
    if not vivas:
        return 0
    marcas = marcadores()
    historiales = {}
    por_prop = {}
    for c in ClasificacionLinea.objects.filter(propuesta_id__in=list(vivas)):
        k, n = int(c.evidencia.get("k", 0)), int(c.evidencia.get("n", 0))
        if c.regla_id is not None:
            k, n = marcas.get(c.regla_id, (0, 0))
        elif c.nivel == "N2":
            # El historial del RFC también se mueve con cada validación: se usa el de hoy, no el que se guardó al preparar.
            doc = vivas[c.propuesta_id].documento
            if doc.id not in historiales:
                historiales[doc.id] = historial(doc.emisor_rfc, doc.fecha_economica, excepto_documento=doc.id)
            hist = historiales[doc.id]
            if hist["cuenta"] == (c.cuenta_propia_id or c.cuenta_id) or hist["cuenta"] == c.cuenta_id:
                k, n = hist["k"], hist["n"]
        por_prop.setdefault(c.propuesta_id, []).append(Linea(renglon=c.renglon, clave="", descripcion="", importe=c.importe,
                                                             cuenta=c.cuenta_id, nivel=c.nivel, k=k, n=n))
    cambiadas = 0
    for pid, lineas in por_prop.items():
        p = vivas[pid]
        nivel, k, n, conf, expo = orden_de(p.total, lineas)
        if (p.nivel, p.evidencia_k, p.evidencia_n, p.confianza, p.exposicion) != (nivel, k, n, conf, expo):
            cambiadas += Propuesta.objects.filter(pk=pid, estado__in=VIVAS).update(nivel=nivel, evidencia_k=k, evidencia_n=n,
                                                                                    confianza=conf, exposicion=expo)
    return cambiadas


# ════════════════════════════════════════════════════════════════════════════════ Reglas: proponer, aprobar, suspender
def _repreparar():
    from . import preparacion
    return preparacion.actualizar_propuestas()


def _normalizar_llave(alcance, rfc, clave, uso):
    alcance = str(alcance or "").strip().lower()
    rfc, clave, uso = str(rfc or "").strip().upper(), str(clave or "").strip(), str(uso or "").strip().upper()
    if alcance not in ("rfc", "rfc_clave", "clave", "criterio"):
        raise ErrorClasificacion("CLA-4", f"Alcance de regla desconocido: «{alcance[:20]}».")
    if alcance == "rfc":
        clave = uso = ""
    if alcance in ("rfc_clave", "clave"):
        uso = ""
        if not (len(clave) == 8 and clave.isascii() and clave.isdigit()):
            raise ErrorClasificacion("CLA-4", f"La ClaveProdServ debe tener 8 dígitos: «{clave[:20]}».")
    if alcance in ("rfc", "rfc_clave"):
        if not rfc:
            raise ErrorClasificacion("CLA-4", "Falta el RFC de la regla.")
    else:
        rfc = ""
    if alcance == "criterio":
        if clave and not (len(clave) in (2, 4, 6) and clave.isascii() and clave.isdigit()):
            raise ErrorClasificacion("CLA-4", f"El prefijo de ClaveProdServ de un criterio tiene 2, 4 o 6 dígitos: «{clave[:20]}».")
        if not clave and not uso:
            raise ErrorClasificacion("CLA-4", "Un criterio necesita un prefijo de ClaveProdServ o un uso del CFDI.")
    nivel = "N1" if alcance in ("rfc", "rfc_clave") else "N3" if alcance == "clave" else "N4"
    return nivel, alcance, rfc, clave, uso


@transaccion_empresa
def proponer_regla(alcance, cuenta, fuente, rfc="", clave="", uso="", origen_documento=None):
    """Una regla en borrador (evento REGLA_PROPUESTA). No clasifica nada hasta que el contador la aprueba (V-24)."""
    ctx = actual()
    _exigir("corregir_clasificacion", "Tu función no propone reglas de clasificación.")
    nivel, alcance, rfc, clave, uso = _normalizar_llave(alcance, rfc, clave, uso)
    cta = cuenta_valida(cuenta)
    fuente = " ".join(str(fuente or "").split())
    if not fuente:
        raise ErrorClasificacion("CLA-4", "Indica la fuente de la regla (por ejemplo, «corrección de G-014»).")
    llave = dict(alcance=alcance, rfc=rfc, clave_prod_serv=clave, uso_cfdi=uso)
    en_uso = ReglaClasificacion.objects.select_for_update().filter(estado__in=("aprobada", "suspendida"), **llave).first()
    if en_uso is not None and en_uso.estado == "aprobada" and en_uso.cuenta_id == cta.codigo:
        return en_uso                                                      # ya es la regla vigente: nada que proponer
    borrador = ReglaClasificacion.objects.select_for_update().filter(estado="borrador", **llave).first()
    if borrador is not None:
        if borrador.cuenta_id == cta.codigo:
            return borrador
        ReglaClasificacion.objects.filter(pk=borrador.pk).update(estado="descartada", decidida_por=ctx.nombre_usuario,
                                                                 decidida_en=timezone.now(), motivo=f"Se propuso {cta.codigo} en su lugar.")
        registrar("REGLA_DESCARTADA", {"regla": borrador.id, "motivo": f"Se propuso {cta.codigo} en su lugar."})
    ultima = ReglaClasificacion.objects.filter(**llave).exclude(estado="descartada").aggregate(v=Max("version"))["v"] or 0
    regla = ReglaClasificacion.objects.create(nivel=nivel, cuenta=cta, version=ultima + 1, fuente=fuente, origen_documento=origen_documento,
                                              propuesta_por=ctx.nombre_usuario, **llave)
    registrar("REGLA_PROPUESTA", {"regla": regla.id, "nivel": nivel, "condicion": regla.condicion, "cuenta": cta.codigo,
                                  "version": regla.version, "fuente": fuente,
                                  "documento": origen_documento.referencia if origen_documento else None})
    return regla


def _primer_dia_de_operacion():
    primero = Periodo.objects.order_by("anio_mes").first()
    return date(int(primero.anio_mes[:4]), int(primero.anio_mes[5:7]), 1) if primero else timezone.localdate().replace(day=1)


@transaccion_empresa
def aprobar_regla(regla, vigente_desde=None):
    """El contador aprueba un borrador: queda «aprobada vN» y reemplaza a la versión anterior desde `vigente_desde`.

    Una regla nueva nunca reescribe lo publicado: sólo vuelve a preparar las propuestas que siguen vivas (la anterior
    queda obsoleta y nace la versión siguiente). Reclasificar una póliza exige un ajuste del contador.
    """
    ctx = actual()
    _exigir("aprobar_regla", "Las reglas de clasificación las aprueba el contador.")
    regla = ReglaClasificacion.objects.select_for_update().get(pk=regla.pk)
    if regla.estado != "borrador":
        raise ErrorClasificacion("CLA-5", f"La regla ya está {regla.estado}: sólo se aprueba un borrador.")
    cuenta_valida(regla.cuenta_id)
    if vigente_desde is None:
        origen = regla.origen_documento
        vigente_desde = origen.fecha_economica.replace(day=1) if origen else _primer_dia_de_operacion()
    ahora = timezone.now()
    llave = dict(alcance=regla.alcance, rfc=regla.rfc, clave_prod_serv=regla.clave_prod_serv, uso_cfdi=regla.uso_cfdi)
    anterior = ReglaClasificacion.objects.select_for_update().filter(estado__in=("aprobada", "suspendida"), **llave).first()
    if anterior is not None:
        hasta = max(anterior.vigente_desde, vigente_desde - timedelta(days=1))
        ReglaClasificacion.objects.filter(pk=anterior.pk).update(estado="reemplazada", vigente_hasta=hasta, decidida_por=ctx.nombre_usuario,
                                                                 decidida_en=ahora, motivo=f"Reemplazada por la versión {regla.version}.")
    ReglaClasificacion.objects.filter(pk=regla.pk).update(estado="aprobada", vigente_desde=vigente_desde, aprobada_por=ctx.nombre_usuario,
                                                          aprobada_en=ahora)
    regla.refresh_from_db()
    registrar("REGLA_APROBADA", {"regla": regla.id, "nivel": regla.nivel, "condicion": regla.condicion, "cuenta": regla.cuenta_id,
                                 "version": regla.version, "vigente_desde": vigente_desde.isoformat(),
                                 "reemplaza": anterior.id if anterior else None, "propuso": regla.propuesta_por})
    _repreparar()
    return regla


@transaccion_empresa
def descartar_regla(regla, motivo):
    ctx = actual()
    _exigir("aprobar_regla", "Las reglas de clasificación las decide el contador.")
    motivo = " ".join(str(motivo or "").split())
    if len(motivo) < 5:
        raise ErrorClasificacion("CLA-5", "Indica por qué se descarta la regla.")
    n = ReglaClasificacion.objects.filter(pk=regla.pk, estado="borrador").update(estado="descartada", decidida_por=ctx.nombre_usuario,
                                                                                 decidida_en=timezone.now(), motivo=motivo)
    if not n:
        raise ErrorClasificacion("CLA-5", "Sólo se descarta un borrador.")
    registrar("REGLA_DESCARTADA", {"regla": regla.id, "motivo": motivo})
    regla.refresh_from_db()
    return regla


def _suspender(regla, motivo, por):
    n = ReglaClasificacion.objects.filter(pk=regla.pk, estado="aprobada").update(estado="suspendida", decidida_por=por,
                                                                                 decidida_en=timezone.now(), motivo=motivo)
    if n:
        registrar("REGLA_SUSPENDIDA", {"regla": regla.id, "condicion": regla.condicion, "cuenta": regla.cuenta_id,
                                       "version": regla.version, "motivo": motivo})
    return bool(n)


@transaccion_empresa
def suspender_regla(regla, motivo):
    """El contador deja de usar una regla sin reemplazarla."""
    _exigir("aprobar_regla", "Las reglas de clasificación las decide el contador.")
    motivo = " ".join(str(motivo or "").split())
    if len(motivo) < 5:
        raise ErrorClasificacion("CLA-5", "Indica por qué se suspende la regla.")
    if not _suspender(regla, motivo, actual().nombre_usuario):
        raise ErrorClasificacion("CLA-5", "Sólo se suspende una regla aprobada.")
    _repreparar()
    regla.refresh_from_db()
    return regla


@transaccion_empresa
def reactivar_regla(regla, motivo):
    """El contador revisó una regla suspendida y decide que sigue siendo correcta: vuelve a clasificar y la cuenta empieza de cero."""
    ctx = actual()
    _exigir("aprobar_regla", "Las reglas de clasificación las decide el contador.")
    motivo = " ".join(str(motivo or "").split())
    if len(motivo) < 5:
        raise ErrorClasificacion("CLA-5", "Indica por qué se reactiva la regla.")
    cuenta_valida(regla.cuenta_id)
    n = ReglaClasificacion.objects.filter(pk=regla.pk, estado="suspendida").update(estado="aprobada", decidida_por=ctx.nombre_usuario,
                                                                                   decidida_en=timezone.now(), motivo=f"Reactivada: {motivo}")
    if not n:
        raise ErrorClasificacion("CLA-5", "Sólo se reactiva una regla suspendida.")
    registrar("REGLA_REACTIVADA", {"regla": regla.id, "condicion": regla.condicion, "cuenta": regla.cuenta_id, "motivo": motivo})
    _repreparar()
    regla.refresh_from_db()
    return regla


def correcciones_seguidas(regla):
    """V-24 · Correcciones a la regla desde la última vez que una persona validó sin corregirla (o desde que se aprobó o reactivó)."""
    desde = regla.aprobada_en
    if regla.decidida_en and regla.estado == "aprobada":
        desde = max(desde, regla.decidida_en)                              # reactivada: la cuenta empieza de nuevo
    ultima_buena = (ClasificacionLinea.objects.filter(regla=regla, propuesta__in=validadas_en_pie())
                    .aggregate(m=Max("propuesta__decidida_en"))["m"])
    if ultima_buena and (desde is None or ultima_buena > desde):
        desde = ultima_buena
    return _correcciones_por_regla(desde=desde, regla=regla).get(regla.id, 0)        # una por factura, no una por concepto


@transaccion_empresa
def cargar_criterios_del_despacho(vigente_desde=None):
    """El contador carga los criterios del despacho (N3 y N4) de la plantilla y los aprueba para esta empresa.

    Idempotente. Sólo entran los criterios cuya cuenta existe y se puede usar en el catálogo de la empresa (RQ-20).
    Devuelve (creados, omitidos).
    """
    ctx = actual()
    _exigir("aprobar_regla", "Los criterios del despacho los carga y aprueba el contador.")
    proponibles = cuentas_proponibles()
    vigente_desde = vigente_desde or _primer_dia_de_operacion()
    creados, omitidos = [], []
    ahora = timezone.now()
    for alcance, clave, uso, cuenta in CRITERIOS:
        nivel, alcance, _, clave, uso = _normalizar_llave(alcance, "", clave, uso)
        if cuenta not in proponibles:
            omitidos.append((alcance, clave, uso, cuenta))
            continue
        llave = dict(alcance=alcance, rfc="", clave_prod_serv=clave, uso_cfdi=uso)
        if ReglaClasificacion.objects.filter(**llave).exclude(estado="descartada").exists():
            continue
        r = ReglaClasificacion.objects.create(nivel=nivel, cuenta_id=cuenta, version=1, fuente=FUENTE_CRITERIOS,
                                              propuesta_por=ctx.nombre_usuario, **llave)
        ReglaClasificacion.objects.filter(pk=r.pk).update(estado="aprobada", vigente_desde=vigente_desde,
                                                          aprobada_por=ctx.nombre_usuario, aprobada_en=ahora)
        creados.append(r.id)
    if creados:
        registrar("CRITERIOS_CARGADOS", {"fuente": FUENTE_CRITERIOS, "reglas": len(creados), "omitidos": len(omitidos),
                                         "vigente_desde": vigente_desde.isoformat()})
        _repreparar()
    return len(creados), omitidos


# ════════════════════════════════════════════════════════════════════════════════ DEC-14 · política de conceptos pequeños
@transaccion_empresa
def aprobar_politica(tope, fuente):
    """El contador aprueba (o cambia) el tope de «concepto pequeño». Sin política aprobada nada se agrupa."""
    ctx = actual()
    _exigir("aprobar_regla", "La política de conceptos pequeños la aprueba el contador (DEC-14).")
    fuente = " ".join(str(fuente or "").split())
    try:
        tope = Decimal(str(tope).replace(",", "").strip())
    except ArithmeticError:
        raise ErrorClasificacion("CLA-6", "El tope debe ser un importe.")
    if not tope.is_finite() or tope <= 0 or tope != tope.quantize(CENT) or tope >= Decimal("1000000000000"):
        raise ErrorClasificacion("CLA-6", "El tope debe ser un importe mayor que cero, con dos decimales.")
    if not fuente:
        raise ErrorClasificacion("CLA-6", "Indica la fuente de la política (por ejemplo, «acuerdo con el cliente, 10/12/2026»).")
    actual_ = PoliticaAgrupacion.objects.select_for_update().filter(estado="aprobada").first()
    if actual_ is not None and actual_.tope == tope:
        return actual_
    if actual_ is not None:
        PoliticaAgrupacion.objects.filter(pk=actual_.pk).update(estado="retirada", retirada_por=ctx.nombre_usuario, retirada_en=timezone.now())
    version = (PoliticaAgrupacion.objects.aggregate(v=Max("version"))["v"] or 0) + 1
    nueva = PoliticaAgrupacion.objects.create(version=version, tope=tope, fuente=fuente, aprobada_por=ctx.nombre_usuario)
    registrar("POLITICA_AGRUPACION_APROBADA", {"version": version, "tope": str(tope), "fuente": fuente})
    _repreparar()
    return nueva


@transaccion_empresa
def retirar_politica():
    ctx = actual()
    _exigir("aprobar_regla", "La política de conceptos pequeños la decide el contador (DEC-14).")
    actual_ = PoliticaAgrupacion.objects.select_for_update().filter(estado="aprobada").first()
    if actual_ is None:
        return None
    PoliticaAgrupacion.objects.filter(pk=actual_.pk).update(estado="retirada", retirada_por=ctx.nombre_usuario, retirada_en=timezone.now())
    registrar("POLITICA_AGRUPACION_RETIRADA", {"version": actual_.version})
    _repreparar()
    return actual_


# ════════════════════════════════════════════════════════════════════════════════ F03.4 · Corrección
@dataclass
class Correccion:
    propuesta: Propuesta | None
    regla_propuesta: ReglaClasificacion | None = None
    regla_suspendida: ReglaClasificacion | None = None


@transaccion_empresa
def corregir(prop, renglon, cuenta, alcance):
    """La persona cambia la cuenta de UN concepto de UNA propuesta viva.

    «factura»: sólo este documento. «rfc» / «rfc_clave»: además propone una regla N1 en borrador para el contador.
    La propuesta se prepara de nuevo (la que se veía queda obsoleta). Si la cuenta corregida venía de una regla y es
    la tercera corrección seguida, la regla se suspende (V-24).
    """
    from . import preparacion
    ctx = actual()
    _exigir("corregir_clasificacion", "Tu función consulta: la clasificación la corrige el auxiliar o el contador.")
    if alcance not in ALCANCES_CORRECCION:
        raise ErrorClasificacion("CLA-4", "Elige el alcance: sólo esta factura, siempre este RFC o este RFC + ClaveProdServ.")
    prop = Propuesta.objects.select_for_update(of=("self",)).select_related("documento").get(pk=prop.pk)
    doc = prop.documento
    if prop.estado not in VIVAS or doc is None or doc.rol != "recibido":
        raise ErrorClasificacion("CLA-3", f"La propuesta de {prop.referencia} ya no se puede corregir (está {prop.estado}).")
    linea = ClasificacionLinea.objects.filter(propuesta=prop, renglon=renglon).first()
    if linea is None:
        raise ErrorClasificacion("CLA-3", f"{prop.referencia} no tiene el concepto {renglon + 1 if isinstance(renglon, int) else renglon}.")
    cta = cuenta_valida(cuenta)
    if linea.cuenta_id == cta.codigo and alcance == "factura":
        raise ErrorClasificacion("CLA-3", f"El concepto ya va a {cta.codigo}: no hay nada que corregir.")
    if linea.cuenta_id == cta.codigo:
        # Regla 6 · La misma corrección repetida (doble envío, botón atrás): si la regla ya está propuesta o vigente con
        # esa cuenta, no hay otra corrección ni otra versión de la propuesta.
        nivel_, alcance_, rfc_, clave_, uso_ = _normalizar_llave(alcance, doc.emisor_rfc, linea.clave_prod_serv if alcance == "rfc_clave" else "", "")
        ya = ReglaClasificacion.objects.filter(alcance=alcance_, rfc=rfc_, clave_prod_serv=clave_, uso_cfdi=uso_, cuenta=cta,
                                               estado__in=("borrador", "aprobada")).order_by("-version").first()
        if ya is not None:
            return Correccion(prop, ya if ya.estado == "borrador" else None, None)
    if alcance == "rfc_clave" and not (len(linea.clave_prod_serv) == 8 and linea.clave_prod_serv.isdigit()):
        raise ErrorClasificacion("CLA-4", "El concepto no trae una ClaveProdServ de 8 dígitos: usa «siempre este RFC» o «sólo esta factura».")
    regla_antes = linea.regla if (linea.regla_id and not linea.agrupada and linea.cuenta_id != cta.codigo) else None
    borrador = None
    if alcance != "factura":
        borrador = proponer_regla(alcance, cta.codigo, f"Corrección de {doc.referencia} por {ctx.nombre_usuario}", rfc=doc.emisor_rfc,
                                  clave=linea.clave_prod_serv if alcance == "rfc_clave" else "", origen_documento=doc)
    c = CorreccionClasificacion.objects.create(
        documento=doc, renglon=renglon, propuesta=prop, cuenta_antes=linea.cuenta_propia_id or linea.cuenta_id, nivel_antes=linea.nivel,
        regla_antes=regla_antes, cuenta=cta, alcance=alcance, corregida_por=ctx.nombre_usuario,
        regla_propuesta=borrador if (borrador is not None and borrador.estado == "borrador") else None)
    registrar("CLASIFICACION_CORREGIDA", {"correccion": c.id, "documento": doc.referencia, "uuid": str(doc.uuid), "concepto": renglon + 1,
                                          "antes": c.cuenta_antes, "nivel_antes": linea.nivel, "despues": cta.codigo, "alcance": alcance,
                                          "regla_corregida": regla_antes.id if regla_antes else None,
                                          "regla_propuesta": c.regla_propuesta_id})
    from . import agentes
    agentes.anotar_clasificacion(doc.id, renglon, cta.codigo)     # F08 · si AG-01 había opinado, ésta es la decisión humana
    suspendida = None
    if regla_antes is not None and regla_antes.estado == "aprobada":
        seguidas = correcciones_seguidas(regla_antes)
        if seguidas >= CORRECCIONES_QUE_SUSPENDEN and _suspender(
                regla_antes, f"{seguidas} correcciones seguidas (V-24): la revisa el contador.", "sistema"):
            suspendida = regla_antes
            suspendida.refresh_from_db()
    if suspendida is not None:
        preparacion.actualizar_propuestas()
    nueva = preparacion.preparar(doc)
    refrescar_orden()
    return Correccion(nueva, c.regla_propuesta, suspendida)


# ════════════════════════════════════════════════════════════════════════════════ B-16 · Aclaración (Alt+A)
def aclaracion_abierta(prop):
    return Aclaracion.objects.filter(evento_tipo=prop.evento_tipo, evento_origen=prop.evento_origen, respondida_en__isnull=True).first()


def aclaraciones_de(prop):
    return list(Aclaracion.objects.filter(evento_tipo=prop.evento_tipo, evento_origen=prop.evento_origen).order_by("id"))


@transaccion_empresa
def pedir_aclaracion(prop, pregunta):
    """El auxiliar no valida a ciegas: deja su duda y la propuesta pasa a «en revisión» hasta que el contador responde."""
    ctx = actual()
    _exigir("pedir_aclaracion", "Tu función no pide aclaraciones sobre propuestas.")
    pregunta = " ".join(str(pregunta or "").split())[:1000]
    if len(pregunta) < 5:
        raise ErrorClasificacion("CLA-7", "Escribe la duda (al menos cinco caracteres).")
    prop = Propuesta.objects.select_for_update().get(pk=prop.pk)
    if prop.estado not in VIVAS:
        raise ErrorClasificacion("CLA-7", f"La propuesta de {prop.referencia} ya está {prop.estado}.")
    if aclaracion_abierta(prop) is not None:
        raise ErrorClasificacion("CLA-7", f"{prop.referencia} ya tiene una aclaración abierta: la responde el contador.")
    a = Aclaracion.objects.create(evento_tipo=prop.evento_tipo, evento_origen=prop.evento_origen, documento=prop.documento, propuesta=prop,
                                  referencia=prop.referencia, pregunta=pregunta, pedida_por=ctx.nombre_usuario)
    Propuesta.objects.filter(pk=prop.pk, estado__in=VIVAS).update(estado="en_revision")
    registrar("ACLARACION_PEDIDA", {"aclaracion": a.id, "propuesta": prop.id, "documento": prop.referencia, "pregunta": pregunta})
    return a


@transaccion_empresa
def responder_aclaracion(aclaracion, respuesta):
    """El contador responde: la propuesta vuelve al auxiliar como «devuelta», con la respuesta a la vista."""
    ctx = actual()
    _exigir("responder_aclaracion", "Las aclaraciones las responde el contador.")
    respuesta = " ".join(str(respuesta or "").split())[:1000]
    if len(respuesta) < 2:
        raise ErrorClasificacion("CLA-7", "Escribe la respuesta.")
    n = Aclaracion.objects.filter(pk=aclaracion.pk, respondida_en__isnull=True).update(
        respuesta=respuesta, respondida_por=ctx.nombre_usuario, respondida_en=timezone.now())
    if not n:
        raise ErrorClasificacion("CLA-7", "Esa aclaración ya fue respondida.")
    Propuesta.objects.filter(evento_tipo=aclaracion.evento_tipo, evento_origen=aclaracion.evento_origen, estado="en_revision").update(
        estado="devuelta")
    registrar("ACLARACION_RESPONDIDA", {"aclaracion": aclaracion.id, "documento": aclaracion.referencia, "respuesta": respuesta})
    aclaracion.refresh_from_db()
    return aclaracion


def estado_por_aclaracion(prop):
    """Estado que le toca a una versión nueva de la propuesta según sus aclaraciones (sobreviven a la nueva preparación)."""
    ultima = Aclaracion.objects.filter(evento_tipo=prop.evento_tipo, evento_origen=prop.evento_origen).order_by("-id").first()
    if ultima is None:
        return "preparada"
    return "en_revision" if ultima.respondida_en is None else "devuelta"


# ════════════════════════════════════════════════════════════════════════════════ F03.3 · Tiempo por ficha
def registrar_tiempo(prop, abierta_en, resultado):
    """Guarda cuánto tardó la persona en decidir la ficha. Una ficha abierta más de 30 minutos no cuenta: fue una interrupción."""
    if abierta_en is None:
        return None
    ahora = timezone.now()
    segundos = int((ahora - abierta_en).total_seconds())
    if segundos < 0 or segundos > TOPE_TIEMPO:
        return None
    return RevisionTiempo.objects.create(propuesta=prop, usuario=actual().nombre_usuario, abierta_en=abierta_en, segundos=segundos,
                                         resultado=resultado)


def tiempos_del_dia(dia=None, usuario=None):
    """Fichas decididas en el día y segundos por ficha: (n, promedio, mediana). «Sin datos» si no hay ninguna."""
    dia = dia or timezone.localdate()
    ini = timezone.make_aware(timezone.datetime.combine(dia, timezone.datetime.min.time()))
    q = RevisionTiempo.objects.filter(cerrada_en__gte=ini, cerrada_en__lt=ini + timedelta(days=1), resultado="validada")
    if usuario:
        q = q.filter(usuario=usuario)
    valores = sorted(q.values_list("segundos", flat=True))
    if not valores:
        return dict(n=0, promedio=None, mediana=None)
    mitad = len(valores) // 2
    mediana = valores[mitad] if len(valores) % 2 else (valores[mitad - 1] + valores[mitad]) // 2
    return dict(n=len(valores), promedio=sum(valores) // len(valores), mediana=mediana)


def documentos_sin_propuesta():
    """Documentos que deberían tener borrador y no lo tienen (los que entraron antes de F03 o cuya propuesta se detuvo)."""
    con = Propuesta.objects.exclude(estado="obsoleta").filter(documento__isnull=False).values_list("documento_id", flat=True)
    return DocumentoFiscal.objects.filter(tipo__in=("I", "E"), estado_sat="vigente").exclude(pk__in=con).select_related("tercero")


def sin_borrador(desde, hasta):
    """Regla 7 · Del periodo: (documentos a los que les falta su borrador, documentos que no generan póliza en esta fase).
    Los segundos no son un pendiente de «Preparar»: se muestran aparte con su motivo."""
    from . import preparacion
    faltan, no_generan = [], []
    for d in documentos_sin_propuesta().filter(fecha_economica__range=(desde, hasta)):
        (faltan if preparacion.preparable(d) else no_generan).append(d)
    return faltan, no_generan
