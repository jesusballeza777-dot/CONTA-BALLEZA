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
from django.db.models import Prefetch, Q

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
def diario(periodo, tipo=None, q=None):
    """Pólizas del periodo con sus líneas.

    El primer periodo de trabajo muestra también la apertura fechada el último día del mes anterior (los saldos con que
    se recibe la empresa), siempre que ese mes no tenga ninguna otra póliza. Una apertura fechada dentro de un mes con
    operaciones pertenece sólo a ese mes: no se repite en el diario del siguiente.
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
                       | Q(lineas__documento__iexact=q)).distinct()
    polizas = list(qs.select_related("revierte_a").prefetch_related(
        Prefetch("lineas", queryset=PolizaLinea.objects.select_related("cuenta", "tercero").order_by("renglon"))))
    for p in polizas:
        p.cargos = sum((l.debe for l in p.lineas.all()), CERO)
        p.abonos = sum((l.haber for l in p.lineas.all()), CERO)
    return polizas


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
    codigo = normalizar_codigo(codigo)
    cuenta = Cuenta.objects.get(codigo=codigo)
    ini, fin = limites(periodo)
    lineas = (PolizaLinea.objects.filter(cuenta__codigo__startswith=prefijo(codigo), poliza__fecha_economica__lte=fin)
              .select_related("poliza", "cuenta", "tercero").order_by("poliza__fecha_economica", "poliza_id", "renglon"))
    inicial, debe, haber, movimientos = CERO, CERO, CERO, []
    for l in lineas:
        p = l.poliza
        if p.fecha_economica < ini or (p.tipo == "apertura" and p.periodo == periodo):
            inicial += l.debe - l.haber
        else:
            movimientos.append(l)
    corrido = inicial
    for l in movimientos:
        corrido += l.debe - l.haber
        l.saldo = corrido
        debe += l.debe
        haber += l.haber
    return Mayor(cuenta=cuenta, periodo=periodo, inicial=inicial, movimientos=movimientos, debe=debe, haber=haber)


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
