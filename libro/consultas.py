"""F01.4 · Diario, mayor y balanza (M05, M11). Sólo lectura.

Los saldos se reconstruyen SIEMPRE desde las líneas publicadas. La tabla `saldo_cuenta` es una caché que
`verificar_saldos()` compara contra las líneas y `reconstruir_saldos()` rehace.

Convención de signo: saldo = cargos − abonos. Positivo es deudor (D); negativo, acreedor (A).
Balanza de un periodo (igual que el laboratorio):
    inicial   = líneas con fecha anterior al periodo + pólizas de apertura fechadas dentro del periodo
    debe/haber = movimientos del periodo, sin la apertura
    final     = inicial + debe − haber
"""
import calendar
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from django.db import connection
from django.db.models import Prefetch, Q, Sum

from despacho.contexto import como_servicio_contable

from .catalogo import normalizar_codigo
from .models import Cuenta, Poliza, PolizaLinea

CERO = Decimal("0.00")
NIVELES = (1, 2, 3)


def limites(periodo):
    a, m = int(periodo[:4]), int(periodo[5:7])
    return date(a, m, 1), date(a, m, calendar.monthrange(a, m)[1])


def periodo_anterior(periodo):
    a, m = int(periodo[:4]), int(periodo[5:7])
    return f"{a - 1}-12" if m == 1 else f"{a}-{m - 1:02d}"


def prefijo(codigo):
    """Prefijo con el que una cuenta agrupa a sus subcuentas: 102-00-000 → «102-», 102-01-000 → «102-01-»."""
    if codigo.endswith("-00-000"):
        return codigo[:4]
    return codigo[:7] if codigo.endswith("-000") else codigo


def _clave_nivel(nivel):
    return {1: "left(l.cuenta, 3) || '-00-000'", 2: "left(l.cuenta, 6) || '-000'", 3: "l.cuenta"}[nivel]


# ── Diario ──────────────────────────────────────────────────────────────────────────────────────────────
ORDENES = {"fecha": "Fecha (más antigua primero)", "-fecha": "Fecha (más reciente primero)", "folio": "Folio",
           "-importe": "Importe (mayor primero)", "importe": "Importe (menor primero)"}


def diario(periodo, tipo=None, q=None, tercero=None, cuenta=None, sucursal=None, moneda=None, desde=None, hasta=None, importe=None,
           orden=None):
    """Pólizas del periodo con sus líneas, con los filtros de M09 (todos viajan en la ruta, ninguno se guarda en el navegador).

    El primer periodo de trabajo muestra también la apertura fechada el último día del mes anterior (los saldos con que
    se recibe la empresa), siempre que ese mes no tenga ninguna otra póliza. Una apertura fechada dentro de un mes con
    operaciones pertenece sólo a ese mes: no se repite en el diario del siguiente.

    tercero: texto del nombre, alias o RFC del tercero de alguna línea · cuenta: código de cualquier nivel ·
    sucursal: código, o «-» para lo que está por asignar · moneda · desde/hasta: fechas dentro del periodo ·
    importe: el de una línea o el total de la póliza.

    Cuenta, sucursal, moneda e importe de línea los cumple UNA MISMA línea: «cuenta 102 e importe 2,068.97» no trae la
    póliza cuyo banco es de 15,000.00 y cuyo IVA es de 2,068.97. La sucursal es la efectiva: la de la línea o la de su
    asignación vigente (lo mismo que el reporte por sucursal); «por asignar» es lo que ese reporte pide asignar.
    """
    ini, _ = limites(periodo)
    filtro = Q(periodo=periodo)
    anterior = periodo_anterior(periodo)
    if not Poliza.objects.filter(periodo=anterior).exclude(tipo="apertura").exists():
        filtro |= Q(tipo="apertura", periodo=anterior, fecha_economica=limites(anterior)[1])
    qs = Poliza.objects.filter(filtro)
    if tipo:
        qs = qs.filter(tipo=tipo)
    if q:
        qs = qs.filter(Q(folio__iexact=q) | Q(concepto__icontains=q) | Q(lineas__cuenta__codigo__startswith=q)
                       | Q(lineas__documento__iexact=q))
    if tercero:
        qs = qs.filter(Q(lineas__tercero__nombre__icontains=tercero) | Q(lineas__tercero__rfc__iexact=tercero)
                       | Q(lineas__tercero__alias__alias__icontains=tercero))
    if desde:
        qs = qs.filter(fecha_economica__gte=desde)
    if hasta:
        qs = qs.filter(fecha_economica__lte=hasta)
    # Las condiciones de línea van en UNA sola llamada a filter(): así las cumple la misma línea, no una cada quien.
    de_linea = Q()
    if cuenta:
        de_linea &= Q(lineas__cuenta__codigo__startswith=prefijo(cuenta))
    if moneda:
        de_linea &= Q(lineas__moneda=moneda)
    if importe is not None:
        con_total = Poliza.objects.annotate(cargos_=Sum("lineas__debe")).filter(cargos_=importe).values("id")
        de_linea &= Q(lineas__debe=importe) | Q(lineas__haber=importe) | Q(lineas__importe_original=importe) | Q(pk__in=con_total)
    if cuenta or moneda or importe is not None:
        qs = qs.filter(de_linea)
    polizas = list(qs.distinct().select_related("revierte_a").prefetch_related(
        Prefetch("lineas", queryset=PolizaLinea.objects.select_related("cuenta", "tercero", "poliza").order_by("renglon"))))
    for p in polizas:
        p.cargos = sum((l.debe for l in p.lineas.all()), CERO)
        p.abonos = sum((l.haber for l in p.lineas.all()), CERO)
    if sucursal:
        polizas = _con_sucursal(polizas, sucursal, cuenta, moneda, importe)
    clave = {"fecha": lambda p: (p.fecha_economica, p.id), "-fecha": lambda p: (-p.fecha_economica.toordinal(), -p.id),
             "folio": lambda p: (p.tipo, p.ejercicio, p.numero), "importe": lambda p: (p.cargos, p.id),
             "-importe": lambda p: (-p.cargos, p.id)}.get(orden or "fecha")
    polizas.sort(key=clave or (lambda p: (p.fecha_economica, p.id)))
    return polizas


def _con_sucursal(polizas, sucursal, cuenta=None, moneda=None, importe=None):
    """Pólizas con una línea cuya sucursal EFECTIVA es la pedida (y que además cumple cuenta, moneda e importe de línea)."""
    from . import sucursales
    pref = prefijo(cuenta) if cuenta else None

    def cumple(l, p):
        if pref and not l.cuenta_id.startswith(pref):
            return False
        if moneda and l.moneda != moneda:
            return False
        return importe is None or importe in (l.debe, l.haber, l.importe_original) or p.cargos == importe
    if sucursal == "-":
        ids = {x.linea.id for x in sucursales.pendientes()}
        return [p for p in polizas if any(l.id in ids and cumple(l, p) for l in p.lineas.all())]
    lineas = [l for p in polizas for l in p.lineas.all() if l.cuenta.tipo == "resultados"]
    dist = sucursales.distribucion(lineas)
    return [p for p in polizas if any(dist.get(l.id, {}).get(sucursal) and cumple(l, p) for l in p.lineas.all())]


def totales_diario(polizas):
    return sum((p.cargos for p in polizas), CERO), sum((p.abonos for p in polizas), CERO)


# ── Balanza ─────────────────────────────────────────────────────────────────────────────────────────────
@dataclass
class Renglon:
    codigo: str
    corto: str
    nombre: str
    naturaleza: str
    afectable: bool
    inicial: Decimal
    debe: Decimal
    haber: Decimal

    @property
    def final(self):
        return self.inicial + self.debe - self.haber

    @property
    def contra_naturaleza(self):
        """Saldo final contrario a la naturaleza de la cuenta: se señala, no se oculta."""
        return (self.final < 0 and self.naturaleza == "deudora") or (self.final > 0 and self.naturaleza == "acreedora")


@dataclass
class Balanza:
    periodo: str
    nivel: int
    renglones: list = field(default_factory=list)
    inicial_d: Decimal = CERO
    inicial_a: Decimal = CERO
    debe: Decimal = CERO
    haber: Decimal = CERO
    final_d: Decimal = CERO
    final_a: Decimal = CERO

    @property
    def cuadra(self):
        return self.inicial_d == self.inicial_a and self.debe == self.haber and self.final_d == self.final_a

    @property
    def sin_movimientos(self):
        return not self.renglones


def balanza(periodo, nivel=3):
    """Balanza de comprobación del periodo a nivel 1, 2 o 3, calculada desde las líneas publicadas."""
    if nivel not in NIVELES:
        raise ValueError("La balanza se consulta a nivel 1, 2 o 3.")
    ini, fin = limites(periodo)
    with connection.cursor() as c:
        c.execute(f"""
            SELECT {_clave_nivel(nivel)} AS k,
                   coalesce(sum(l.debe - l.haber) FILTER (WHERE p.fecha_economica < %(ini)s
                                                          OR (p.tipo = 'apertura' AND p.periodo = %(per)s)), 0)::numeric(18,2),
                   coalesce(sum(l.debe) FILTER (WHERE p.fecha_economica >= %(ini)s AND p.tipo <> 'apertura'), 0)::numeric(18,2),
                   coalesce(sum(l.haber) FILTER (WHERE p.fecha_economica >= %(ini)s AND p.tipo <> 'apertura'), 0)::numeric(18,2)
            FROM poliza_linea l JOIN poliza p ON p.id = l.poliza_id
            WHERE p.fecha_economica <= %(fin)s
            GROUP BY 1 ORDER BY 1""", dict(ini=ini, fin=fin, per=periodo))
        filas = c.fetchall()
    cuentas = {x.codigo: x for x in Cuenta.objects.filter(codigo__in=[f[0] for f in filas])}
    b = Balanza(periodo=periodo, nivel=nivel)
    for k, inicial, debe, haber in filas:
        cta = cuentas.get(k)
        r = Renglon(codigo=k, corto=cta.codigo_corto if cta else k, nombre=cta.nombre if cta else "(cuenta fuera de catálogo)",
                    naturaleza=cta.naturaleza if cta else "deudora", afectable=bool(cta and cta.afectable),
                    inicial=inicial, debe=debe, haber=haber)
        b.renglones.append(r)
        b.inicial_d += max(r.inicial, CERO)
        b.inicial_a += max(-r.inicial, CERO)
        b.debe += r.debe
        b.haber += r.haber
        b.final_d += max(r.final, CERO)
        b.final_a += max(-r.final, CERO)
    return b


# ── Mayor y auxiliar ────────────────────────────────────────────────────────────────────────────────────
@dataclass
class Mayor:
    cuenta: Cuenta
    periodo: str
    inicial: Decimal
    movimientos: list
    debe: Decimal
    haber: Decimal

    @property
    def final(self):
        return self.inicial + self.debe - self.haber


def saldo(codigo, hasta=None, desde=None):
    """Saldo (cargos − abonos) de una cuenta de cualquier nivel, a una fecha, desde las líneas."""
    codigo = normalizar_codigo(codigo)
    sql, params = "SELECT coalesce(sum(l.debe - l.haber), 0)::numeric(18,2) FROM poliza_linea l JOIN poliza p ON p.id = l.poliza_id WHERE l.cuenta LIKE %s", \
        [prefijo(codigo) + "%"]
    if hasta is not None:
        sql += " AND p.fecha_economica <= %s"
        params.append(hasta)
    if desde is not None:
        sql += " AND p.fecha_economica >= %s"
        params.append(desde)
    with connection.cursor() as c:
        c.execute(sql, params)
        return c.fetchone()[0]


def mayor(codigo, periodo):
    """Mayor (cuenta acumulativa) o auxiliar (cuenta afectable) del periodo, con saldo corrido."""
    ini, fin = limites(periodo)
    a = auxiliar(codigo, ini, fin)
    return Mayor(cuenta=a.cuenta, periodo=periodo, inicial=a.inicial, movimientos=a.movimientos, debe=a.debe, haber=a.haber)


# ── F05.2 · Auxiliar con saldo corrido y saldo a una fecha (M11) ─────────────────────────────────────────
@dataclass
class Auxiliar:
    cuenta: Cuenta
    desde: date
    hasta: date
    inicial: Decimal
    movimientos: list
    debe: Decimal
    haber: Decimal
    sucursal: str | None = None          # filtro: código, «-» = sin sucursal, None = todas
    moneda: str | None = None            # filtro por moneda de la línea
    unidades: bool = False               # la cuenta lleva otra moneda: se muestran también sus unidades

    @property
    def final(self):
        return self.inicial + self.debe - self.haber

    @property
    def filtrado(self):
        return self.sucursal is not None or self.moneda is not None


def _lineas_de(codigo, hasta, sucursal=None, moneda=None):
    """Líneas de la cuenta hasta la fecha. Con `sucursal`, sólo la parte de cada línea que es de esa sucursal: la sucursal con
    que nació o la de su asignación vigente (F05.4), igual que el reporte por sucursal. «-» es lo que no tiene ninguna."""
    qs = PolizaLinea.objects.filter(cuenta__codigo__startswith=prefijo(codigo), poliza__fecha_economica__lte=hasta)
    if moneda:
        qs = qs.filter(moneda=moneda)
    qs = qs.select_related("poliza", "poliza__revierte_a", "cuenta", "tercero").order_by("poliza__fecha_economica", "poliza_id", "renglon")
    if not sucursal:
        return qs
    from . import sucursales
    lineas = list(qs)
    dist = sucursales.distribucion([l for l in lineas if l.cuenta.tipo == "resultados"])
    clave, out = (None if sucursal == "-" else sucursal), []
    for l in lineas:
        if l.id not in dist:                                   # tesorería: no lleva sucursal, ni propia ni asignada
            if sucursal == "-" and not l.sucursal or l.sucursal == sucursal:
                out.append(l)
            continue
        parte = dist[l.id].get(clave)
        if not parte:
            continue
        if abs(parte) != l.debe + l.haber:                     # asignada en partes: aquí va sólo la de esta sucursal
            l.importe_completo = l.debe + l.haber
            l.debe, l.haber = (abs(parte), CERO) if l.debe else (CERO, abs(parte))
        out.append(l)
    return out


def auxiliar(codigo, desde, hasta, sucursal=None, moneda=None):
    """Auxiliar de una cuenta entre dos fechas: saldo inicial, debe, haber y saldo corrido renglón por renglón.

    El saldo a una fecha es el mismo cálculo con `hasta` = esa fecha: siempre se reconstruye desde las líneas publicadas,
    así que una fecha pasada da lo que el libro decía ese día con lo que hoy está publicado hasta ese día.
    Una póliza revertida y su contrapartida aparecen las dos, enlazadas (`l.revertida_por`, `l.poliza.revierte_a`).
    La apertura fechada dentro del rango forma parte del saldo inicial, igual que en la balanza.
    """
    codigo = normalizar_codigo(codigo)
    cuenta = Cuenta.objects.get(codigo=codigo)
    inicial, debe, haber, movimientos = CERO, CERO, CERO, []
    for l in _lineas_de(codigo, hasta, sucursal, moneda):
        p = l.poliza
        if p.fecha_economica < desde or p.tipo == "apertura":
            inicial += l.debe - l.haber
        else:
            movimientos.append(l)
    contrapartidas = {p.revierte_a_id: p for p in Poliza.objects.filter(revierte_a__in={l.poliza_id for l in movimientos})}
    corrido = inicial
    for l in movimientos:
        corrido += l.debe - l.haber
        l.saldo = corrido
        l.revertida_por = contrapartidas.get(l.poliza_id)
        debe += l.debe
        haber += l.haber
    from . import sucursales
    asignadas = sucursales.asignaciones_de([l for l in movimientos if not l.sucursal]) if movimientos and sucursales.activa() else {}
    for l in movimientos:
        a = asignadas.get(l.id)
        # Lo que se ve y se exporta en la columna «Sucursal»: la propia, la asignación vigente o «Por asignar».
        l.sucursal_texto = l.sucursal or (f"asignada: {a.texto}" if a is not None else "")
    return Auxiliar(cuenta=cuenta, desde=desde, hasta=hasta, inicial=inicial, movimientos=movimientos, debe=debe, haber=haber,
                    sucursal=sucursal, moneda=moneda, unidades=cuenta.moneda != "MXN" or any(l.importe_original for l in movimientos))


@dataclass
class Cuadre:
    """Σ auxiliares = mayor: las subcuentas afectables de una cuenta acumulativa contra el saldo de la cuenta."""
    cuenta: Cuenta
    hasta: date
    mayor: Decimal
    subcuentas: list                     # [(Cuenta, saldo)] con saldo o movimientos
    fuera_de_catalogo: Decimal           # líneas bajo el prefijo cuya cuenta no es afectable del catálogo

    @property
    def suma(self):
        return sum((s for _, s in self.subcuentas), CERO)

    @property
    def cuadra(self):
        return self.suma == self.mayor and self.fuera_de_catalogo == 0


def cuadre_auxiliares(codigo, hasta):
    """Σ auxiliar = mayor (M11): suma, cuenta por cuenta, los auxiliares que cuelgan de `codigo` y la compara con su mayor."""
    codigo = normalizar_codigo(codigo)
    cuenta = Cuenta.objects.get(codigo=codigo)
    with connection.cursor() as c:
        c.execute("""SELECT l.cuenta, coalesce(sum(l.debe - l.haber), 0)::numeric(18,2), count(*)
                     FROM poliza_linea l JOIN poliza p ON p.id = l.poliza_id
                     WHERE l.cuenta LIKE %s AND p.fecha_economica <= %s GROUP BY 1 ORDER BY 1""", [prefijo(codigo) + "%", hasta])
        filas = c.fetchall()
    afectables = {x.codigo: x for x in Cuenta.objects.filter(codigo__in=[f[0] for f in filas], afectable=True)}
    subcuentas = [(afectables[k], s) for k, s, _ in filas if k in afectables]
    fuera = sum((s for k, s, _ in filas if k not in afectables), CERO)
    return Cuadre(cuenta=cuenta, hasta=hasta, mayor=saldo(codigo, hasta=hasta), subcuentas=subcuentas, fuera_de_catalogo=fuera)


# ── Efecto esperado de una propuesta (ficha de validación) ──────────────────────────────────────────────
def efecto_esperado(lineas):
    """Por cuenta: saldo publicado hoy, movimiento de la propuesta y saldo que quedaría. No escribe nada."""
    from .contabilidad import _canon_importe
    acumulado = {}
    for l in lineas:
        try:
            codigo = normalizar_codigo(l.get("cuenta"))
            d, h = Decimal(_canon_importe(l.get("debe")) or "0"), Decimal(_canon_importe(l.get("haber")) or "0")
        except Exception:
            continue
        a = acumulado.setdefault(codigo, [CERO, CERO])
        a[0] += d
        a[1] += h
    cuentas = {c.codigo: c for c in Cuenta.objects.filter(codigo__in=acumulado)}
    out = []
    for codigo, (d, h) in sorted(acumulado.items()):
        antes = saldo(codigo) if codigo in cuentas else CERO
        out.append(dict(codigo=codigo, cuenta=cuentas.get(codigo), antes=antes, debe=d, haber=h, despues=antes + d - h))
    return out


# ── Caché de saldos ─────────────────────────────────────────────────────────────────────────────────────
_SALDOS_DESDE_LINEAS = """
    SELECT p.periodo, l.cuenta, (p.tipo = 'apertura') AS apertura, sum(l.debe) AS debe, sum(l.haber) AS haber
    FROM poliza_linea l JOIN poliza p ON p.id = l.poliza_id GROUP BY 1, 2, 3"""


def verificar_saldos():
    """Compara la caché contra las líneas. Devuelve la lista de diferencias (vacía = la caché es fiel)."""
    with connection.cursor() as c:
        c.execute(f"""
            SELECT coalesce(s.periodo, x.periodo), coalesce(s.cuenta, x.cuenta), coalesce(s.apertura, x.apertura),
                   s.debe, s.haber, x.debe, x.haber
            FROM saldo_cuenta s FULL JOIN ({_SALDOS_DESDE_LINEAS}) x
                 ON x.periodo = s.periodo AND x.cuenta = s.cuenta AND x.apertura = s.apertura
            WHERE s.debe IS DISTINCT FROM x.debe OR s.haber IS DISTINCT FROM x.haber
            ORDER BY 1, 2, 3""")
        return [dict(periodo=r[0], cuenta=r[1], apertura=r[2], cache=(r[3], r[4]), lineas=(r[5], r[6])) for r in c.fetchall()]


def reconstruir_saldos():
    """Rehace la caché desde las líneas publicadas. Devuelve cuántos renglones quedaron."""
    with como_servicio_contable():
        with connection.cursor() as c:
            c.execute("DELETE FROM saldo_cuenta")
            c.execute(f"INSERT INTO saldo_cuenta (periodo, cuenta, apertura, debe, haber) {_SALDOS_DESDE_LINEAS}")
            return c.rowcount
