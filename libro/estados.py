"""F06 · Estados financieros (M10 · biblia §10.3 · A50 · B-25 · DEC-36 · RQ-17 · RQ-34).

Los estados no se guardan: cada vez que se miran se reconstruyen desde las líneas publicadas y el mapa de rubros.

    1) cobertura del mapa      toda cuenta relevante tiene rubro en la presentación elegida; si no, no se emite
    2) cálculo                 resultados, situación financiera, flujo (directo e indirecto), cambios en el capital, notas
    3) cuadres                 activo = pasivo + capital · flujo directo = indirecto = Δ efectivo ± efecto cambiario
    4) aprobación              el contador aprueba lo que vio (su huella)
    5) emisión congelada       copia con huella, versión del mapa y aprobador: «Emitido vN»

Borrador → (Aprobado) → Emitido vN → Sustituido. Si el libro o el mapa cambian después, el visor lo dice y la vN+1
sustituye a la anterior con su tabla de diferencias. Lo emitido no se edita.

Reglas de presentación:
  · Doble mapa NIF B-3 (DEC-36): cada cuenta lleva rubro en la presentación vigente («B3») y en la nueva («B3_2028»).
    Desde qué ejercicio se puede adoptar la nueva y desde cuál obliga son parámetros con fuente y vigencia.
  · Clase de flujo por póliza: sale de las cuentas de su contrapartida (operación, inversión, financiamiento); un
    movimiento entre cuentas de efectivo es interno y se elimina; la valuación del efectivo en moneda extranjera es el
    efecto cambiario, en renglón aparte.
  · Costo pendiente: con inventario y ventas pero sin costo registrado, los resultados se rotulan «Costo pendiente ·
    margen provisional» y no se emiten. El sistema no inventa el costo.

Este módulo no escribe en el diario. Lo único que guarda es la emisión.
"""
import hashlib
import json
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal

from django.db import connection
from django.utils import timezone

from despacho import reloj
from despacho.bitacora import registrar, transaccion_empresa
from despacho.contexto import actual
from despacho.permisos import puede

from . import catalogo, consultas, parametros
from .contabilidad import fm, nombre_periodo
from .models import Cuenta, EmisionEstado, MapaVersion, Periodo, Poliza, Rubro

CERO = Decimal("0.00")
PRESENTACIONES = {"B3": "NIF B-3 vigente", "B3_2028": "Nueva NIF B-3 (2028)"}
SECCIONES = (("activo", "Activo"), ("pasivo", "Pasivo"), ("capital", "Capital contable"))
CLASES = (("operacion", "Operación"), ("inversion", "Inversión"), ("financiamiento", "Financiamiento"))
NOMBRE_CLASE = dict(CLASES, interno="Interno (entre cuentas de efectivo)", cambiario="Efecto cambiario", mixta="Mixta")
SIN_RUBRO = "_SIN_RUBRO"
# Subtotales del estado de resultados, después del rubro indicado (clave sin el prefijo de la presentación 2028).
SUBTOTALES = {"COSTO_DE_VENTAS": "Utilidad bruta", "GASTOS_GENERALES": "Utilidad de operación"}
# Concepto del flujo directo según el rubro de la contrapartida principal: (entra efectivo, sale efectivo).
CONCEPTOS = {"CLIENTES": ("Cobros a clientes", "Devoluciones a clientes"),
             "PROVEEDORES": ("Devoluciones de proveedores", "Pagos a proveedores"),
             "ANTICIPOS_DE_CLIENTES": ("Anticipos recibidos de clientes", "Anticipos devueltos a clientes"),
             "PAGOS_ANTICIPADOS": ("Pagos anticipados recuperados", "Pagos anticipados"),
             "IMPUESTOS_POR_RECUPERAR": ("Impuestos recuperados", "Impuestos pagados"),
             "IMPUESTOS_POR_PAGAR": ("Impuestos recuperados", "Impuestos pagados"),
             "PRESTAMOS": ("Préstamos recibidos", "Pagos de préstamos"),
             "PROPIEDADES_Y_EQUIPO": ("Venta de propiedades y equipo", "Adquisición de propiedades y equipo"),
             "CAPITAL_SOCIAL": ("Aportaciones de capital", "Reembolsos de capital")}
IMPUESTOS = ("IMPUESTOS_POR_RECUPERAR", "IMPUESTOS_POR_PAGAR")


class ErrorEstados(ValueError):
    def __init__(self, codigo, mensaje):
        super().__init__(mensaje)
        self.codigo, self.mensaje = codigo, mensaje


@dataclass
class Estados:
    periodo: str
    presentacion: str
    contenido: dict                         # todo lo que se muestra y se congela, con importes como texto
    hash: str                               # huella del contenido
    huella_libro: str                       # huella de la balanza a la fecha
    mapa: MapaVersion | None
    bloqueos: list = field(default_factory=list)      # [(código, mensaje)] que impiden emitir
    avisos: list = field(default_factory=list)        # lo que conviene saber y no impide emitir

    @property
    def emisible(self):
        return not self.bloqueos


def _s(x):
    return f"{Decimal(x).quantize(CERO):.2f}"


def _clave(rubro):
    """Clave del rubro sin el prefijo de la presentación 2028: N_INGRESOS → INGRESOS."""
    return rubro[2:] if rubro and rubro.startswith("N_") else rubro


def _ejercicio(periodo):
    return date(int(periodo[:4]), 1, 1)


def presentaciones_permitidas(periodo):
    """Qué presentación admite el ejercicio del periodo (DEC-36), según los parámetros vigentes a su cierre."""
    _, fin = consultas.limites(periodo)
    anticipable = parametros.entero("nif_b3_2028.anticipable_desde", fin)
    obligatoria = parametros.entero("nif_b3_2028.obligatoria_desde", fin)
    out = []
    if obligatoria is None or fin.year < obligatoria:
        out.append("B3")
    if anticipable is not None and fin.year >= anticipable:
        out.append("B3_2028")
    return out or ["B3"]


# ══════════════════════════════════════════════════════════════════════════════ Lectura del libro
def _saldos(desde, hasta, ejercicio):
    """Por cuenta, desde las líneas publicadas hasta `hasta`:
    inicial (antes de `desde`, más la apertura), mes (sin apertura ni cierre), cierre, acumulado del ejercicio y final."""
    with connection.cursor() as c:
        c.execute("""
            SELECT l.cuenta,
                   coalesce(sum(CASE WHEN p.fecha_economica < %(d)s OR p.tipo = 'apertura' THEN l.debe - l.haber END), 0)::numeric(18,2),
                   coalesce(sum(CASE WHEN p.fecha_economica >= %(d)s AND p.tipo NOT IN ('apertura', 'cierre') THEN l.debe - l.haber END), 0)::numeric(18,2),
                   coalesce(sum(CASE WHEN p.fecha_economica >= %(d)s AND p.tipo = 'cierre' THEN l.debe - l.haber END), 0)::numeric(18,2),
                   coalesce(sum(CASE WHEN p.fecha_economica >= %(e)s AND p.tipo <> 'cierre' THEN l.debe - l.haber END), 0)::numeric(18,2),
                   coalesce(sum(CASE WHEN p.fecha_economica < %(e)s THEN l.debe - l.haber END), 0)::numeric(18,2),
                   coalesce(sum(l.debe - l.haber), 0)::numeric(18,2),
                   count(*) FILTER (WHERE p.fecha_economica >= %(d)s AND p.tipo <> 'apertura')
            FROM poliza_linea l JOIN poliza p ON p.id = l.poliza_id
            WHERE p.fecha_economica <= %(h)s GROUP BY l.cuenta""", {"d": desde, "h": hasta, "e": ejercicio})
        return {k: dict(inicial=i, mes=m, cierre=ci, acumulado=a, anteriores=an, final=f, lineas=n) for k, i, m, ci, a, an, f, n in c.fetchall()}


def _por_mes(desde, hasta):
    """(periodo, cuenta, cargos − abonos) de las cuentas de resultados entre dos fechas, sin apertura ni cierre."""
    with connection.cursor() as c:
        c.execute("SELECT p.periodo, l.cuenta, sum(l.debe - l.haber)::numeric(18,2) FROM poliza_linea l JOIN poliza p ON p.id = l.poliza_id "
                  "JOIN cuenta k ON k.codigo = l.cuenta WHERE k.tipo = 'resultados' AND p.fecha_economica BETWEEN %s AND %s "
                  "AND p.tipo NOT IN ('apertura', 'cierre') GROUP BY p.periodo, l.cuenta", [desde, hasta])
        return c.fetchall()


def _hay_polizas(desde, hasta):
    return Poliza.objects.filter(fecha_economica__range=(desde, hasta)).exclude(tipo="apertura").exists()


def _huella_libro(hasta):
    with connection.cursor() as c:
        c.execute("SELECT l.cuenta, sum(l.debe)::numeric(18,2), sum(l.haber)::numeric(18,2), count(*) FROM poliza_linea l "
                  "JOIN poliza p ON p.id = l.poliza_id WHERE p.fecha_economica <= %s GROUP BY l.cuenta ORDER BY l.cuenta", [hasta])
        filas = [[k, str(d), str(h), n] for k, d, h, n in c.fetchall()]
    return hashlib.sha256(json.dumps(filas, separators=(",", ":")).encode()).hexdigest()


def _por_poliza(desde, hasta):
    """Neto por cuenta de cada póliza del rango (sin apertura ni cierre), en orden de fecha."""
    with connection.cursor() as c:
        c.execute("SELECT p.id, p.folio, p.tipo, p.fecha_economica, p.concepto, p.revierte_a, l.cuenta, sum(l.debe - l.haber)::numeric(18,2) "
                  "FROM poliza_linea l JOIN poliza p ON p.id = l.poliza_id "
                  "WHERE p.fecha_economica BETWEEN %s AND %s AND p.tipo NOT IN ('apertura', 'cierre') "
                  "GROUP BY p.id, p.folio, p.tipo, p.fecha_economica, p.concepto, p.revierte_a, l.cuenta "
                  "ORDER BY p.fecha_economica, p.id, l.cuenta", [desde, hasta])
        out = {}
        for pid, folio, tipo, fecha, concepto, revierte, cuenta, neto in c.fetchall():
            out.setdefault(pid, dict(id=pid, folio=folio, tipo=tipo, fecha=fecha, concepto=concepto, revierte=revierte is not None,
                                     lineas=[]))["lineas"].append((cuenta, neto))
        return list(out.values())


def _de_cartera(desde, hasta):
    """Por póliza del rango, lo que liquida de documentos de cartera: [(importe en libros con el signo de su cuenta de control,
    póliza que dio de alta el documento, cuenta de control)]. Con esto el pago de un activo comprado a crédito se presenta
    en inversión (NIF B-2), no como «pago a proveedores»."""
    with connection.cursor() as c:
        c.execute("SELECT a.poliza_id, CASE WHEN d.tipo = 'CXC' THEN -a.importe ELSE a.importe END, d.poliza_id, d.cuenta "
                  "FROM aplicacion a JOIN documento_cartera d ON d.id = a.documento_id JOIN poliza p ON p.id = a.poliza_id "
                  "JOIN poliza o ON o.id = d.poliza_id "
                  # Un saldo inicial entra por la apertura contra capital: de dónde vino no se sabe, y se queda en operación.
                  "WHERE p.fecha_economica BETWEEN %s AND %s AND a.clase <> 'iva_cheque' AND a.importe <> 0 AND d.poliza_id <> a.poliza_id "
                  "AND o.tipo <> 'apertura'", [desde, hasta])
        filas = c.fetchall()
        origenes = sorted({o for _, _, o, _ in filas})
        lineas = {}
        if origenes:
            c.execute("SELECT poliza_id, cuenta, sum(debe - haber)::numeric(18,2) FROM poliza_linea WHERE poliza_id = ANY(%s) "
                      "GROUP BY poliza_id, cuenta", [origenes])
            for pid, cuenta, neto in c.fetchall():
                lineas.setdefault(pid, []).append((cuenta, neto))
    out = {}
    for pid, importe, origen, control in filas:
        out.setdefault(pid, []).append((importe, lineas.get(origen, []), control))
    return out


# ══════════════════════════════════════════════════════════════════════════════ Cálculo
def calcular(periodo, presentacion="B3"):
    """Los cinco estados del periodo en la presentación pedida, con sus cuadres y lo que impide emitirlos. No escribe."""
    if presentacion not in PRESENTACIONES:
        raise ErrorEstados("EST-PRES", "Presentación desconocida: usa la NIF B-3 vigente o la nueva de 2028.")
    idx = 0 if presentacion == "B3" else 1
    desde, hasta = consultas.limites(periodo)
    ejercicio = _ejercicio(periodo)
    # Rige el mapa APROBADO. Un borrador abierto (basta dar de alta una cuenta con rubro) no cambia lo emitido ni impide
    # emitir: sus cambios cuentan cuando el contador lo aprueba. Sin ninguno aprobado, se muestra el borrador y no se emite.
    borrador = catalogo.mapa_vigente()
    mapa = MapaVersion.objects.filter(estado="aprobado").order_by("-version").first() or borrador
    efectivos = catalogo.rubros_efectivos(mapa) if mapa else {}
    rubros = {r.clave: r for r in Rubro.objects.filter(presentacion=presentacion)}
    cuentas = {c.codigo: c for c in Cuenta.objects.all()}
    S = _saldos(desde, hasta, ejercicio)
    comp_periodo = f"{ejercicio.year - 1}-{periodo[5:7]}"
    comp_desde, comp_hasta = consultas.limites(comp_periodo)
    comp_cierre = ejercicio - timedelta(days=1)
    C = _saldos(comp_desde, comp_hasta, _ejercicio(comp_periodo)) if _hay_polizas(comp_desde, comp_hasta) else None
    hay_cierre_previo = Poliza.objects.filter(fecha_economica__lte=comp_cierre).exists()
    K = _saldos(ejercicio, comp_cierre, _ejercicio(comp_periodo)) if hay_cierre_previo else None
    bloqueos = []

    def rubro_de(codigo, estado_financiero):
        """Rubro de la cuenta en esta presentación, o SIN_RUBRO si falta o es de otro estado financiero."""
        par = efectivos.get(codigo)
        r = rubros.get(par[idx]) if par else None
        return r.clave if r is not None and r.estado_financiero == estado_financiero else SIN_RUBRO

    def nombre(codigo):
        k = cuentas.get(codigo)
        return k.nombre if k else "(cuenta fuera del catálogo)"

    def tipo(codigo):
        k = cuentas.get(codigo)
        return k.tipo if k else None

    de_resultados = sorted(k for k in S if tipo(k) == "resultados")
    de_situacion = sorted(k for k in S if tipo(k) in ("activo", "pasivo", "capital"))
    fuera = sorted(k for k in S if tipo(k) is None)
    sin_rubro = []                                                     # cuentas relevantes sin rubro: bloquean la emisión
    for k in de_resultados + de_situacion:
        v = S[k]
        if (v["mes"] or v["acumulado"] or v["final"] or v["inicial"]) and \
                rubro_de(k, "resultados" if tipo(k) == "resultados" else "situacion") == SIN_RUBRO:
            sin_rubro.append(k)

    # ── Estado de resultados: mes, acumulado y comparativo (mismo mes del ejercicio anterior)
    def bloque_resultados():
        por = {}
        for k in de_resultados:
            v = S[k]
            if not (v["mes"] or v["acumulado"]):
                continue
            r = por.setdefault(rubro_de(k, "resultados"), dict(mes=CERO, acumulado=CERO, cuentas=[]))
            r["mes"] -= v["mes"]
            r["acumulado"] -= v["acumulado"]
            r["cuentas"].append(dict(codigo=k, nombre=nombre(k), mes=_s(-v["mes"]), acumulado=_s(-v["acumulado"])))
        comp = {}
        if C is not None:
            for k, v in C.items():
                if tipo(k) == "resultados" and v["mes"]:
                    comp[rubro_de(k, "resultados")] = comp.get(rubro_de(k, "resultados"), CERO) - v["mes"]
        orden = [r.clave for r in sorted(rubros.values(), key=lambda r: r.orden) if r.estado_financiero == "resultados"]
        renglones, t_mes, t_acu, t_comp = [], CERO, CERO, CERO
        for clave in orden + ([SIN_RUBRO] if SIN_RUBRO in por or SIN_RUBRO in comp else []):
            r = por.get(clave, dict(mes=CERO, acumulado=CERO, cuentas=[]))
            c = comp.get(clave, CERO)
            t_mes, t_acu, t_comp = t_mes + r["mes"], t_acu + r["acumulado"], t_comp + c
            if r["mes"] or r["acumulado"] or c or clave in orden[:1]:
                renglones.append(dict(clave=clave, tipo="rubro", nombre=rubros[clave].nombre if clave in rubros else "Sin rubro (pendiente de mapeo)",
                                      mes=_s(r["mes"]), acumulado=_s(r["acumulado"]), comparativo=_s(c) if C is not None else None,
                                      cuentas=r["cuentas"]))
            if _clave(clave) in SUBTOTALES:
                renglones.append(dict(clave="_" + _clave(clave), tipo="subtotal", nombre=SUBTOTALES[_clave(clave)], mes=_s(t_mes), acumulado=_s(t_acu),
                                      comparativo=_s(t_comp) if C is not None else None, cuentas=[]))
        renglones.append(dict(clave="_RESULTADO", tipo="total", nombre="Resultado del periodo (antes de impuestos a la utilidad)", mes=_s(t_mes),
                              acumulado=_s(t_acu), comparativo=_s(t_comp) if C is not None else None, cuentas=[]))
        return renglones, t_mes, t_acu

    res_renglones, resultado_mes, resultado_acum = bloque_resultados()

    # ── Costo pendiente (biblia §7): inventario y ventas sin costo registrado → margen provisional
    def clave_b3(codigo):
        par = efectivos.get(codigo)
        return par[0] if par else None
    # Se mira cada mes del ejercicio hasta este, no sólo el último: un mes con ventas y sin costo deja provisional el
    # acumulado de los siguientes aunque ellos sí traigan costo. El costo cuenta por su importe neto (un costo y su
    # contrapartida no son «costo registrado») y sin la póliza de cierre.
    inventario = sum((S[k]["final"] for k in de_situacion if clave_b3(k) == "INVENTARIOS"), CERO)
    sin_costo = []
    if inventario:
        por_mes = {}
        for per, cuenta, neto in _por_mes(ejercicio, hasta):
            r = clave_b3(cuenta)
            if r in ("INGRESOS", "COSTO_DE_VENTAS"):
                m = por_mes.setdefault(per, dict(INGRESOS=CERO, COSTO_DE_VENTAS=CERO))
                m[r] += neto
        sin_costo = sorted(per for per, m in por_mes.items() if m["INGRESOS"] and not m["COSTO_DE_VENTAS"])
    provisional = bool(sin_costo)

    # ── Situación financiera al cierre del periodo y comparativo al cierre del ejercicio anterior
    signo = {"activo": 1, "pasivo": -1, "capital": -1}
    no_cerrado = -sum((S[k]["final"] - S[k]["anteriores"] for k in de_resultados), CERO)
    anteriores = -sum((S[k]["anteriores"] for k in de_resultados), CERO)
    secciones, totales, totales_comp = [], {}, {}
    orden_sit = [r.clave for r in sorted(rubros.values(), key=lambda r: r.orden) if r.estado_financiero == "situacion"]
    for clave_sec, nombre_sec in SECCIONES:
        por, comp = {}, {}
        for k in de_situacion:
            if tipo(k) != clave_sec or not S[k]["final"]:
                continue
            r = por.setdefault(rubro_de(k, "situacion"), dict(importe=CERO, cuentas=[]))
            r["importe"] += signo[clave_sec] * S[k]["final"]
            r["cuentas"].append(dict(codigo=k, nombre=nombre(k), importe=_s(signo[clave_sec] * S[k]["final"])))
        if K is not None:
            for k, v in K.items():
                if tipo(k) == clave_sec and v["final"]:
                    comp[rubro_de(k, "situacion")] = comp.get(rubro_de(k, "situacion"), CERO) + signo[clave_sec] * v["final"]
        renglones, total, total_c = [], CERO, CERO
        for clave in orden_sit + [SIN_RUBRO]:
            if clave not in por and clave not in comp:
                continue
            r = por.get(clave, dict(importe=CERO, cuentas=[]))
            total, total_c = total + r["importe"], total_c + comp.get(clave, CERO)
            renglones.append(dict(clave=clave, nombre=rubros[clave].nombre if clave in rubros else "Sin rubro (pendiente de mapeo)",
                                  importe=_s(r["importe"]), comparativo=_s(comp.get(clave, CERO)) if K is not None else None, cuentas=r["cuentas"]))
        if clave_sec == "capital":
            comp_res = -sum((v["final"] for k, v in K.items() if tipo(k) == "resultados"), CERO) if K is not None else CERO
            if anteriores:
                renglones.append(dict(clave="_ANTERIORES", nombre="Resultados de ejercicios anteriores por cerrar", importe=_s(anteriores),
                                      comparativo=None, cuentas=[]))
            renglones.append(dict(clave="_RESULTADO", nombre="Resultado del ejercicio", importe=_s(no_cerrado),
                                  comparativo=_s(comp_res) if K is not None else None, cuentas=[]))
            total, total_c = total + anteriores + no_cerrado, total_c + comp_res
        totales[clave_sec], totales_comp[clave_sec] = total, total_c
        secciones.append(dict(clave=clave_sec, nombre=nombre_sec, renglones=renglones, total=_s(total), comparativo=_s(total_c) if K is not None else None))
    activo, pasivo, capital = totales["activo"], totales["pasivo"], totales["capital"]

    # ── Flujo de efectivo: directo por póliza, indirecto desde el resultado (NIF B-2 · RQ-34)
    def clase(codigo):
        k = cuentas.get(codigo)
        return k.clase_flujo if k else "operacion"

    directo = {c: {} for c, _ in CLASES}                              # clase → concepto → {importe, polizas}
    fx, internos, por_poliza = CERO, [], []
    sin_efectivo = dict(inversion=CERO, financiamiento=CERO)          # operaciones que no movieron efectivo, por clase
    traslado = dict(inversion=CERO, financiamiento=CERO)              # pagos y cobros de cartera que son de inversión o financiamiento
    de_cartera = _de_cartera(desde, hasta)
    for p in _por_poliza(desde, hasta):
        ef = sum((n for k, n in p["lineas"] if clase(k) == "efectivo"), CERO)
        otras = [(k, n) for k, n in p["lineas"] if clase(k) != "efectivo" and n]
        if ef == 0:
            mov = sum((n for k, n in p["lineas"] if clase(k) == "efectivo" and n > 0), CERO)
            if mov and not otras:
                internos.append(dict(id=p["id"], folio=p["folio"], concepto=p["concepto"], importe=_s(mov)))
                por_poliza.append(dict(id=p["id"], folio=p["folio"], fecha=p["fecha"].isoformat(), concepto=p["concepto"], clase="interno", importe=_s(mov)))
            for k, n in otras:
                if clase(k) in sin_efectivo:
                    sin_efectivo[clase(k)] += n
            continue
        if p["tipo"] == "valuacion":
            fx += ef
            por_poliza.append(dict(id=p["id"], folio=p["folio"], fecha=p["fecha"].isoformat(), concepto=p["concepto"], clase="cambiario", importe=_s(ef)))
            for k, n in otras:                                        # la misma valuación puede tocar un préstamo o un activo fijo: no es efectivo
                if clase(k) in sin_efectivo:
                    sin_efectivo[clase(k)] += n
            continue
        clases_p = []

        def anota(c, importe, principal):
            par = CONCEPTOS.get(clave_b3(principal))
            # El reverso de un cobro es menos cobro (no una «devolución a clientes»): toma el concepto de la póliza que revierte.
            entra = (importe > 0) != p["revierte"]
            concepto = (par[0] if entra else par[1]) if par else nombre(principal)
            d = directo[c].setdefault(concepto, dict(importe=CERO, polizas=[]))
            d["importe"] += importe
            d["polizas"].append(dict(id=p["id"], folio=p["folio"], importe=_s(importe)))
            if c not in clases_p:
                clases_p.append(c)

        # Lo que esta póliza liquida de un documento cuyo origen fue de inversión o financiamiento (un activo comprado a
        # crédito) se presenta en esa actividad, en la proporción en que el documento nació de ella.
        movido = CERO
        for importe_ctrl, origen, control in de_cartera.get(p["id"], ()):
            base = -sum((n for k, n in origen if k == control), CERO)
            if not base:
                continue
            for c in ("inversion", "financiamiento"):
                de_c = [(k, n) for k, n in origen if clase(k) == c and k != control]
                fraccion = min(max(sum((n for _, n in de_c), CERO) / base, Decimal(0)), Decimal(1))
                parte = (-importe_ctrl * fraccion).quantize(CERO)
                if parte:
                    anota(c, parte, max(de_c, key=lambda x: (abs(x[1]), x[0]))[0])
                    traslado[c] += parte
                    movido += parte
        for c, _ in CLASES:
            lineas_c = [(k, n) for k, n in otras if clase(k) == c]
            importe = -sum((n for _, n in lineas_c), CERO) - (movido if c == "operacion" else CERO)
            if not importe:
                continue
            principales = [x for x in lineas_c if clave_b3(x[0]) not in IMPUESTOS] or lineas_c
            if not principales:
                continue
            anota(c, importe, max(principales, key=lambda x: (abs(x[1]), x[0]))[0])
        por_poliza.append(dict(id=p["id"], folio=p["folio"], fecha=p["fecha"].isoformat(), concepto=p["concepto"],
                               clase=clases_p[0] if len(clases_p) == 1 else "mixta", importe=_s(ef)))
    dir_tot = {c: sum((d["importe"] for d in directo[c].values()), CERO) for c, _ in CLASES}

    def ajustes_indirecto(c):
        """Variación del periodo de las cuentas de balance de la clase `c`, por rubro: −(cargos − abonos)."""
        por = {}
        for k in de_situacion:
            if clase(k) == c and S[k]["mes"]:
                r = rubro_de(k, "situacion")
                por[r] = por.get(r, CERO) - S[k]["mes"]
        def etiqueta(r):
            if c == "operacion" and _clave(r) == "PROPIEDADES_Y_EQUIPO":
                return "Depreciación y amortización (no requirió efectivo)"
            return rubros[r].nombre if r in rubros else "Sin rubro (pendiente de mapeo)"
        return [dict(nombre=etiqueta(r), importe=_s(v))
                for r, v in sorted(por.items(), key=lambda x: orden_sit.index(x[0]) if x[0] in orden_sit else 999) if v], sum(por.values(), CERO)

    aj_op, sum_op = ajustes_indirecto("operacion")
    aj_inv, sum_inv = ajustes_indirecto("inversion")
    aj_fin, sum_fin = ajustes_indirecto("financiamiento")
    no_efectivo = sin_efectivo["inversion"] + sin_efectivo["financiamiento"]
    trasladado = traslado["inversion"] + traslado["financiamiento"]
    ind_tot = dict(operacion=resultado_mes + sum_op - fx - no_efectivo - trasladado, inversion=sum_inv + sin_efectivo["inversion"] + traslado["inversion"],
                   financiamiento=sum_fin + sin_efectivo["financiamiento"] + traslado["financiamiento"])
    indirecto = [dict(nombre="Resultado del periodo", importe=_s(resultado_mes), tipo="base")] + [dict(a, tipo="ajuste") for a in aj_op]
    if fx:
        indirecto.append(dict(nombre="Menos: efecto por cambios en el valor del efectivo (se presenta aparte)", importe=_s(-fx), tipo="ajuste"))
    if no_efectivo:
        indirecto.append(dict(nombre="Menos: operaciones de inversión o financiamiento que no movieron efectivo", importe=_s(-no_efectivo), tipo="ajuste"))
    if trasladado:
        indirecto.append(dict(nombre="Menos: pagos y cobros de inversiones o financiamientos a crédito (se presentan en su actividad)",
                              importe=_s(-trasladado), tipo="ajuste"))
    indirecto.append(dict(nombre="Flujo de operación (indirecto)", importe=_s(ind_tot["operacion"]), tipo="total"))
    for c, etiqueta, aj in (("inversion", "Inversión", aj_inv), ("financiamiento", "Financiamiento", aj_fin)):
        if aj or sin_efectivo[c] or traslado[c]:
            indirecto += [dict(a, tipo="ajuste") for a in aj]
            if sin_efectivo[c]:
                indirecto.append(dict(nombre="Más: operaciones que no movieron efectivo", importe=_s(sin_efectivo[c]), tipo="ajuste"))
            if traslado[c]:
                indirecto.append(dict(nombre="Más: pagos y cobros de lo adquirido o vendido a crédito", importe=_s(traslado[c]), tipo="ajuste"))
            indirecto.append(dict(nombre=f"Flujo de {etiqueta.lower()} (indirecto)", importe=_s(ind_tot[c]), tipo="total"))

    # Efectivo y equivalentes según el mapa (rubro EFECTIVO de la situación financiera) y según la clase de flujo.
    en_rubro = {k for k in de_situacion if _clave(rubro_de(k, "situacion")) == "EFECTIVO"}
    por_clase = {k for k in de_situacion if clase(k) == "efectivo"}
    ef_ini = sum((S[k]["inicial"] for k in en_rubro), CERO)
    ef_fin = sum((S[k]["final"] for k in en_rubro), CERO)
    flujo_total = sum(dir_tot.values(), CERO) + fx
    flujo = dict(
        directo=[dict(clase=c, nombre=n, total=_s(dir_tot[c]),
                      renglones=[dict(concepto=k, importe=_s(v["importe"]), polizas=v["polizas"]) for k, v in directo[c].items()])
                 for c, n in CLASES if directo[c]],
        indirecto=indirecto, totales_directo={c: _s(dir_tot[c]) for c, _ in CLASES}, totales_indirecto={c: _s(ind_tot[c]) for c, _ in CLASES},
        efecto_cambiario=_s(fx), total=_s(flujo_total), inicial=_s(ef_ini), final=_s(ef_fin), variacion=_s(ef_fin - ef_ini),
        internos=internos, por_poliza=por_poliza)

    # ── Cambios en el capital contable
    col = {}
    for k in de_situacion:
        if tipo(k) == "capital" and (S[k]["inicial"] or S[k]["mes"] or S[k]["cierre"] or S[k]["final"]):
            r = rubro_de(k, "situacion")
            x = col.setdefault(r, dict(inicial=CERO, mes=CERO, cierre=CERO, final=CERO))
            for campo in x:
                x[campo] -= S[k][campo]
    res_col = dict(inicial=-sum((S[k]["inicial"] for k in de_resultados), CERO), mes=CERO,
                   cierre=-sum((S[k]["cierre"] for k in de_resultados), CERO), final=-sum((S[k]["final"] for k in de_resultados), CERO))
    claves_cap = [r for r in orden_sit + [SIN_RUBRO] if r in col]
    columnas = [dict(clave=r, nombre=rubros[r].nombre if r in rubros else "Sin rubro (pendiente de mapeo)") for r in claves_cap] \
        + [dict(clave="_RESULTADOS", nombre="Resultados por cerrar")]

    def fila(nombre_, campo, resultado=None):
        valores = [col[r][campo] for r in claves_cap] + [res_col[campo] if resultado is None else resultado]
        return dict(nombre=nombre_, valores=[_s(v) for v in valores], total=_s(sum(valores, CERO)))
    cap_renglones = [fila(f"Saldo al {desde - timedelta(days=1):%d/%m/%Y}", "inicial"), fila("Aportaciones y otros movimientos del capital", "mes", CERO),
                     dict(nombre="Resultado del periodo", valores=[_s(CERO)] * len(claves_cap) + [_s(resultado_mes)], total=_s(resultado_mes))]
    if any(col[r]["cierre"] for r in claves_cap) or res_col["cierre"]:
        cap_renglones.append(fila("Traspaso por cierre del ejercicio", "cierre"))
    cap_renglones.append(fila(f"Saldo al {hasta:%d/%m/%Y}", "final"))
    capital_final = sum((col[r]["final"] for r in claves_cap), CERO) + res_col["final"]

    # ── Cuadres (paso 3 de A50)
    balanza = sum((v["final"] for v in S.values()), CERO)
    cuadres = [
        dict(clave="balanza", nombre="La balanza cuadra: cargos = abonos", ok=balanza == 0, detalle=f"diferencia {fm(balanza)}"),
        dict(clave="ecuacion", nombre="Activo = pasivo + capital", ok=activo == pasivo + capital,
             detalle=f"{fm(activo)} = {fm(pasivo)} + {fm(capital)}"),
        dict(clave="capital", nombre="Cambios en el capital = capital de la situación financiera", ok=capital_final == capital,
             detalle=f"{fm(capital_final)} = {fm(capital)}"),
        dict(clave="metodos", nombre="Flujo directo = flujo indirecto, por actividad", ok=all(dir_tot[c] == ind_tot[c] for c, _ in CLASES),
             detalle=" · ".join(f"{n.lower()} {fm(dir_tot[c])} = {fm(ind_tot[c])}" for c, n in CLASES)),
        dict(clave="efectivo", nombre="Flujo = variación del efectivo y equivalentes (con el efecto cambiario aparte)",
             ok=flujo_total == ef_fin - ef_ini and en_rubro == por_clase,
             detalle=f"{fm(flujo_total)} = {fm(ef_fin)} − {fm(ef_ini)}"),
    ]

    # ── Lo que impide emitir (decisiones de M10)
    avisos = []
    if not S:
        bloqueos.append(("EST-VACIO", f"Sin datos: no hay pólizas publicadas hasta {nombre_periodo(periodo)}."))
    elif not Poliza.objects.filter(periodo=periodo).exists():
        # Regla 7 · «sin datos» no es cero: un mes sin una sola póliza (la captura D+1 puede venir atrasada) no se emite en ceros.
        bloqueos.append(("EST-VACIO", f"Sin datos: {nombre_periodo(periodo)} no tiene ninguna póliza publicada. No se emite un estado en ceros."))
    if Periodo.objects.filter(anio_mes=periodo, solo_apertura=True).exists():
        bloqueos.append(("EST-PERIODO", f"{nombre_periodo(periodo).capitalize()} es anterior al inicio de la contabilidad: sólo recibe la "
                                        "apertura y no tiene estados que emitir."))
    if hasta >= reloj.hoy():                                          # el último día todavía se procesa al día siguiente (rutina D+1)
        bloqueos.append(("EST-PERIODO", f"{nombre_periodo(periodo).capitalize()} no ha terminado: los estados se emiten al cierre del mes."))
    if presentacion not in presentaciones_permitidas(periodo):
        bloqueos.append(("EST-PRES", f"La presentación «{PRESENTACIONES[presentacion]}» no se puede usar en el ejercicio {hasta.year} (DEC-36)."))
    if mapa is None or mapa.estado != "aprobado":
        bloqueos.append(("EST-MAPA", "El mapa de rubros está en borrador: el contador lo aprueba antes de emitir."))
    elif borrador is not None and borrador.version != mapa.version:
        avisos.append(f"Hay un borrador del mapa de rubros (v{borrador.version}) sin aprobar: estos estados usan el mapa aprobado "
                      f"v{mapa.version}. Los cambios del borrador cuentan cuando el contador lo apruebe.")
    if sin_rubro or fuera:
        lista = ", ".join(f"{k} {nombre(k)}" for k in (sin_rubro + fuera)[:8]) + ("…" if len(sin_rubro + fuera) > 8 else "")
        bloqueos.append(("EST-RUBRO", f"Pendiente de mapeo: {len(sin_rubro + fuera)} cuenta(s) con saldo o movimientos sin rubro en esta presentación ({lista}). No se emite."))
    if not (cuadres[0]["ok"] and cuadres[1]["ok"] and cuadres[2]["ok"]):
        bloqueos.append(("EST-CUADRE", f"Activo {fm(activo)} ≠ pasivo {fm(pasivo)} + capital {fm(capital)}: no se emite."))
    if not cuadres[4]["ok"]:
        difieren = sorted(en_rubro ^ por_clase)
        pista = f" Cuentas donde la clase de flujo y el rubro no coinciden: {', '.join(difieren)}." if difieren else ""
        bloqueos.append(("EST-FLUJO", f"El flujo ({fm(flujo_total)}) ≠ variación del efectivo y equivalentes ({fm(ef_fin - ef_ini)}): "
                                      f"no se emite; el contador corrige la clase de flujo de la cuenta en Cuentas.{pista}"))
    elif not cuadres[3]["ok"]:
        # El total sí da la variación del efectivo: lo que no coincide es el reparto por actividad entre los dos métodos.
        cual = "; ".join(f"{n.lower()} {fm(dir_tot[c])} (directo) ≠ {fm(ind_tot[c])} (indirecto)" for c, n in CLASES if dir_tot[c] != ind_tot[c])
        raras = sorted(k for k in de_resultados if clase(k) != "operacion" and (S[k]["mes"]))
        pista = f" Cuentas de resultados con clase distinta de operación: {', '.join(raras)}." if raras else ""
        bloqueos.append(("EST-FLUJO", f"El flujo directo y el indirecto no coinciden por actividad: {cual}. No se emite; el contador corrige "
                                      f"la clase de flujo de la cuenta en Cuentas.{pista}"))
    if provisional:
        meses = ", ".join(nombre_periodo(x) for x in sin_costo)
        bloqueos.append(("EST-COSTO", f"Costo pendiente · margen provisional: hay inventario y ventas sin costo de ventas registrado ({meses}). "
                                      "No se emite hasta que el contador registre el costo con el reporte de almacén."))

    contenido = dict(
        rfc=actual().rfc, periodo=periodo, desde=desde.isoformat(), hasta=hasta.isoformat(), presentacion=presentacion,
        mapa_version=mapa.version if mapa else None, moneda=actual().empresa.moneda_registro,
        resultados=dict(renglones=res_renglones, provisional=provisional, mes=_s(resultado_mes), acumulado=_s(resultado_acum),
                        comparativo_periodo=comp_periodo, comparativo_con_datos=C is not None),
        situacion=dict(fecha=hasta.isoformat(), comparativo_fecha=comp_cierre.isoformat(), comparativo_con_datos=K is not None, secciones=secciones,
                       activo=_s(activo), pasivo=_s(pasivo), capital=_s(capital), pasivo_y_capital=_s(pasivo + capital)),
        flujo=flujo, capital=dict(columnas=columnas, renglones=cap_renglones, final=_s(capital_final)),
        cuadres=cuadres)
    contenido["notas"] = _notas(contenido, mapa, S, cuentas, de_situacion, hasta, provisional, sin_rubro + fuera)
    canon = json.dumps(contenido, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return Estados(periodo=periodo, presentacion=presentacion, contenido=contenido, hash=hashlib.sha256(canon.encode()).hexdigest(),
                   huella_libro=_huella_libro(hasta), mapa=mapa, bloqueos=bloqueos, avisos=avisos)


def _notas(contenido, mapa, S, cuentas, de_situacion, hasta, provisional, sin_rubro):
    """Notas que salen del propio libro. La redacción final es del contador (su nota se guarda con la emisión)."""
    notas = []
    pres = PRESENTACIONES[contenido["presentacion"]]
    base = (f"Estados preparados desde las pólizas publicadas hasta el {hasta:%d/%m/%Y}, en {contenido['moneda']}, con la presentación «{pres}»"
            + (f" y el mapa de rubros v{mapa.version} ({mapa.estado})." if mapa else " y sin mapa de rubros."))
    if contenido["presentacion"] == "B3_2028":
        base += " El mapa de la nueva NIF B-3 es preliminar: lo valida el contador (DEC-36)."
    notas.append(dict(titulo="Bases de presentación", texto=base))
    efectivo = [(k, S[k]["final"]) for k in de_situacion if cuentas[k].clase_flujo == "efectivo" and S[k]["final"]]
    if efectivo:
        partes = []
        for k, v in efectivo:
            extra = ""
            if cuentas[k].moneda != contenido["moneda"]:
                from .contabilidad import unidades_y_libros
                unidades, _ = unidades_y_libros(k, hasta)
                extra = f" ({cuentas[k].moneda} {fm(unidades)})"
            partes.append(f"{cuentas[k].nombre} {fm(v)}{extra}")
        notas.append(dict(titulo="Efectivo y equivalentes", texto="; ".join(partes) + ". La caja forma parte del efectivo; los traspasos entre estas "
                                                                                   "cuentas se eliminan del flujo."))
    if contenido["flujo"]["efecto_cambiario"] != "0.00":
        notas.append(dict(titulo="Efecto cambiario", texto=f"La valuación del efectivo en moneda extranjera, {fm(contenido['flujo']['efecto_cambiario'])}, "
                                                           "se presenta en renglón aparte del flujo: no es operación, inversión ni financiamiento."))
    if provisional:
        notas.append(dict(titulo="Costo pendiente · margen provisional",
                          texto="No se ha recibido el reporte de almacén o de costos: las compras de mercancía siguen en inventario, el costo de "
                                "ventas es cero y el resultado es provisional. El sistema no inventa el costo."))
    if sin_rubro:
        notas.append(dict(titulo="Cuentas pendientes de mapeo", texto="Se muestran en el renglón «Sin rubro» para que los totales cuadren: "
                                                                      + ", ".join(sin_rubro[:8]) + ("…" if len(sin_rubro) > 8 else "") + "."))
    contrarias = [k for k in de_situacion if S[k]["final"] and cuentas[k].afectable
                  and (S[k]["final"] > 0) != (cuentas[k].naturaleza == "deudora")]
    if contrarias:
        notas.append(dict(titulo="Saldos contrarios a su naturaleza", texto=", ".join(f"{k} {cuentas[k].nombre} ({fm(S[k]['final'])})" for k in contrarias[:8])
                          + ("…" if len(contrarias) > 8 else "") + ". Se presentan dentro de su rubro con signo contrario; el contador decide si se reclasifican."))
    return notas


# ══════════════════════════════════════════════════════════════════════════════ Emisión congelada (F06.5)
def emisiones(periodo=None):
    qs = EmisionEstado.objects.all()
    return list(qs.filter(periodo=periodo) if periodo else qs)


def vigente(periodo):
    return EmisionEstado.objects.filter(periodo=periodo, estado="emitido").first()


def _plano(contenido, comunes=False):
    """Cifras clave de unos estados: {(estado, renglón): importe}. Con esto se arma la tabla de diferencias.
    `comunes`: sólo lo que se llama igual en las dos presentaciones (de resultados, el total), para comparar una con otra."""
    out = {}
    for r in contenido["resultados"]["renglones"]:
        if not comunes or r["clave"] == "_RESULTADO":
            out[("Resultados", r["nombre"])] = r["mes"]
    for s in contenido["situacion"]["secciones"]:
        for r in s["renglones"]:
            # La sección forma parte de la clave: un rubro con el mismo nombre en activo y en pasivo son dos renglones.
            out[("Situación financiera", s["clave"], r["nombre"])] = r["importe"]
        out[("Situación financiera", f"Total {s['nombre'].lower()}")] = s["total"]
    f = contenido["flujo"]
    for c, n in CLASES:
        out[("Flujo de efectivo", n)] = f["totales_directo"][c]
    out[("Flujo de efectivo", "Efecto cambiario")] = f["efecto_cambiario"]
    out[("Flujo de efectivo", "Variación del efectivo")] = f["variacion"]
    out[("Cambios en el capital", "Capital al final")] = contenido["capital"]["final"]
    return out


def diferencias(antes, ahora):
    """Tabla de diferencias entre dos contenidos: sólo los renglones que cambiaron. Entre dos presentaciones distintas se
    comparan las cifras que no dependen de la presentación (resultado, situación financiera, flujo y capital): un cambio
    de presentación no esconde que las cifras también cambiaron."""
    otra = antes.get("presentacion") != ahora.get("presentacion")
    a, b = _plano(antes, otra), _plano(ahora, otra)
    filas = []
    for clave in list(a) + [k for k in b if k not in a]:
        x, y = Decimal(a.get(clave, "0.00")), Decimal(b.get(clave, "0.00"))
        if x != y:
            filas.append(dict(estado=clave[0], renglon=clave[-1], antes=_s(x), ahora=_s(y), diferencia=_s(y - x)))
    return filas


def _cifras(contenido):
    """El contenido sin lo que no es cifra (versión del mapa y redacción de las notas): dos emisiones con las mismas
    cifras son la misma emisión aunque el mapa se haya aprobado de nuevo sin mover nada."""
    return json.dumps({k: v for k, v in contenido.items() if k not in ("mapa_version", "notas")}, sort_keys=True, ensure_ascii=False,
                      separators=(",", ":"))


def integra(emision):
    """La copia congelada sigue siendo la que se aprobó: su contenido da la misma huella con que se emitió (regla 5)."""
    canon = json.dumps(emision.contenido, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canon.encode()).hexdigest() == emision.hash


def marca(e):
    """«Borrador», «Emitido vN» o «Borrador · difiere de lo emitido»: lo que el visor pone junto al título."""
    v = vigente(e.periodo)
    if v is None:
        return dict(texto="Borrador", emision=None, difiere=False, diferencias=[], causa="")
    if v.hash == e.hash or (v.presentacion == e.presentacion and _cifras(v.contenido) == _cifras(e.contenido)):
        return dict(texto=f"Emitido v{v.version}", emision=v, difiere=False, diferencias=[], causa="")
    if v.presentacion != e.presentacion:
        causa = f"se emitió con la presentación «{PRESENTACIONES[v.presentacion]}»"
    elif v.huella_libro != e.huella_libro:
        causa = "el libro cambió después de la emisión"
    elif v.mapa_version_id != (e.mapa.version if e.mapa else None):
        causa = "el mapa de rubros cambió después de la emisión"
    else:
        causa = "el cálculo cambió después de la emisión"
    return dict(texto=f"Borrador · difiere de lo emitido v{v.version}", emision=v, difiere=True,
                diferencias=diferencias(v.contenido, e.contenido), causa=causa)


def emitir(periodo, huella_vista, presentacion="B3", motivo="", nota=""):
    """El contador aprueba lo que vio y el sistema lo congela: Emitido vN. Devuelve (emisión, nueva).

    Repetir con los mismos estados no crea otra versión. Si ya hay una emisión y los estados cambiaron, la nueva la
    sustituye, exige motivo y guarda la tabla de diferencias. El rechazo queda en la bitácora (fuera de la transacción
    que se deshace).
    """
    if not puede(actual().rol, "emitir_estados"):
        registrar("PERMISO_DENEGADO", {"permiso": "emitir_estados", "periodo": periodo})
        raise ErrorEstados("EST-1", "Los estados financieros los aprueba y emite el contador.")
    r = _emitir(periodo, str(huella_vista or ""), presentacion, motivo, nota)
    if isinstance(r, ErrorEstados):
        registrar("ESTADOS_NO_EMITIDOS", {"periodo": periodo, "presentacion": presentacion, "codigo": r.codigo})
        raise r
    return r


@transaccion_empresa
def _emitir(periodo, huella_vista, presentacion, motivo, nota):
    ctx = actual()
    e = calcular(periodo, presentacion)
    if e.bloqueos:
        return ErrorEstados(*e.bloqueos[0])
    if huella_vista != e.hash:
        return ErrorEstados("EST-HUELLA", "Los estados cambiaron desde que los viste: revísalos de nuevo antes de aprobar.")
    previa = EmisionEstado.objects.select_for_update().filter(periodo=periodo, estado="emitido").first()
    if previa is not None and (previa.hash == e.hash or (previa.presentacion == presentacion and _cifras(previa.contenido) == _cifras(e.contenido))):
        return previa, False                                # idempotente: mismas cifras, misma emisión
    motivo, nota = " ".join(str(motivo or "").split()), str(nota or "").strip()[:4000]
    difs = []
    if previa is not None:
        if not motivo:
            return ErrorEstados("EST-MOTIVO", f"Ya existe la emisión v{previa.version}: di por qué se sustituye (reapertura, corrección, cambio de mapa).")
        difs = diferencias(previa.contenido, e.contenido)     # también si cambió la presentación: las cifras pueden haber cambiado
        EmisionEstado.objects.filter(pk=previa.pk).update(estado="sustituido", sustituido_en=timezone.now())
    nueva = EmisionEstado.objects.create(
        periodo=periodo, version=(previa.version + 1) if previa else 1, presentacion=presentacion, mapa_version_id=e.mapa.version, hash=e.hash,
        huella_libro=e.huella_libro, contenido=e.contenido, diferencias=difs, motivo=motivo, nota=nota, sustituye=previa,
        aprobado_por=ctx.nombre_usuario, emitido_en=timezone.now())
    registrar("ESTADOS_EMITIDOS", {"periodo": periodo, "version": nueva.version, "presentacion": presentacion, "mapa_version": e.mapa.version,
                                  "hash": e.hash, "sustituye": previa.version if previa else None, "diferencias": len(difs),
                                  "resultado": e.contenido["resultados"]["mes"], "activo": e.contenido["situacion"]["activo"]})
    return nueva, True


__all__ = ["ErrorEstados", "Estados", "calcular", "emitir", "emisiones", "vigente", "marca", "diferencias", "integra",
           "presentaciones_permitidas"]
