import os
"""Casos de continuidad: MX-01, USD-01, diciembre V4 corregido y estadística del nivel N2."""
import sys, copy, math
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from motor import *

OUT = {}
RFCS = ["SNO2001019X1", "MIC180522AB3", "RCN1905153K7", "TEC2103087Q2", "USD0101010AA1"]
AUX = dict(nombre="Auxiliar", rol="auxiliar", rfcs=RFCS)
CON = dict(nombre="Contador", rol="contador", rfcs=RFCS)

def catalogo():
    return {
        "101-01-000": ("Caja chica", "EF"), "102-01-001": ("Banco MXN 1", "EF"), "102-01-002": ("Banco MXN 2", "EF"), "102-02-001": ("Banco USD", "EF"),
        "113-01-000": ("IVA a favor", "AC"), "115-01-000": ("Inventario", "AC"), "118-01-000": ("IVA acreditable pagado", "AC"),
        "119-01-000": ("IVA pendiente de pago", "AC"), "173-01-000": ("Pagos anticipados", "AC"),
        "156-01-000": ("Equipo de cómputo", "AF"), "171-07-000": ("Dep. acumulada de equipo de cómputo", "DA"),
        "205-99-000": ("Depósitos por identificar", "PA"), "208-01-000": ("IVA trasladado cobrado", "PA"), "209-01-000": ("IVA trasladado no cobrado", "PA"),
        "216-04-000": ("ISR retenido por pagar", "PA"), "216-10-000": ("IVA retenido por pagar", "PA"),
        "301-01-000": ("Capital social", "CA"), "304-01-000": ("Resultados de ejercicios anteriores", "CA"),
        "401-01-000": ("Ventas 16 %", "IN"), "401-04-000": ("Ventas 0 %", "IN"), "401-07-000": ("Ventas exentas", "IN"), "402-01-000": ("Devoluciones y descuentos", "IN"),
        "501-01-000": ("Costo de ventas", "CO"),
        "601-02-000": ("Renta", "GA"), "601-03-000": ("Mantenimiento", "GA"), "601-04-000": ("Refacciones", "GA"), "601-05-000": ("Materiales", "GA"),
        "601-06-000": ("Combustibles", "GA"), "601-07-000": ("Papelería", "GA"), "601-08-000": ("Software y licencias", "GA"), "601-09-000": ("Servicios", "GA"),
        "601-10-000": ("Honorarios", "GA"), "601-11-000": ("Fletes", "GA"), "601-13-000": ("Depreciación", "GA"), "601-20-000": ("Comisiones bancarias", "GA"),
        "601-99-000": ("No deducibles", "GA"), "701-01-000": ("Pérdida cambiaria", "RF"), "702-01-000": ("Utilidad cambiaria", "RF")}

def P(tipo, fecha, concepto, evento, lineas, folio=None, **k):
    d = dict(tipo=tipo, fecha=fecha, concepto=concepto, evento=evento, lineas=lineas, evidencia=k.pop("evidencia", "XML / soporte"), **k)
    if folio: d["folio"] = folio
    return d

def intenta(lib, p, u, **k):
    try:
        lib.contabilizar(p, u, **k); return "PUBLICADA"
    except Rechazo as e:
        return e.codigo

# =============================================================== MX-01
def mx01():
    C = "MX-01"
    lib = Libro("SNO2001019X1", "Servicios Norte, S.A. de C.V.", catalogo())
    lib.cuenta("105-01-001", "Clientes · Operadora SASB", "AC"); lib.cuenta("201-01-001", "Proveedores · P-01", "PA")
    B, CJ, CL, PR, V, IP, IC, IA, IPC = "102-01-001", "101-01-000", "105-01-001", "201-01-001", "401-01-000", "209-01-000", "208-01-000", "118-01-000", "119-01-000"
    lib.contabilizar(P("apertura", "2026-11-30", "Apertura", ("APERTURA", "2026-12", 1), [L(B, 30000), L("301-01-000", 0, 30000)], "AP-00", flujo="int"), CON)
    # --- F01V: una factura, una decisión ---
    pv1 = P("diario", "2026-12-02", "V-001 Operadora SASB (PPD)", ("PROVISION", "UUID-V-001", 1),
            [L(CL, 12000, doc="V-001"), L(V, 0, "10344.83"), L(IP, 0, "1655.17")], "D-01",
            altas=[dict(folio="V-001", tipo="CXC", tercero="Operadora SASB", cuenta=CL, total=12000)])
    chk(C, "F01V · Antes de validar V-001: saldo de Clientes", 0, lib.saldo(CL))
    chk(C, "F01V · Antes de validar V-001: ventas", 0, -lib.saldo(V))
    fol, nuevo = lib.contabilizar(pv1, AUX, hash_visto=lib.hash(pv1))
    chk(C, "F01V · Tras validar sólo V-001: Clientes", 12000, lib.saldo(CL))
    chk(C, "F01V · Ventas", D("10344.83"), -lib.saldo(V))
    chk(C, "F01V · IVA trasladado no cobrado", D("1655.17"), -lib.saldo(IP))
    n = len(lib.polizas); fol2, nuevo2 = lib.contabilizar(pv1, AUX)
    chk(C, "F01V · Segunda carga del mismo XML: pólizas nuevas", 0, len(lib.polizas) - n)
    chk(C, "F01V · Segunda carga devuelve el mismo folio", "D-01", fol2)
    chk(C, "Mismo evento con otra clave → rechazo", "C05", intenta(lib, pv1, AUX, clave="otra-clave"))
    mal = P("diario", "2026-12-02", "descuadre", ("PRUEBA", "centavo", 1), [L(CL, 12000), L(V, 0, "11999.99")])
    chk(C, "Póliza con $0.01 de diferencia → rechazo", "C07", intenta(lib, mal, AUX))
    pv2 = P("diario", "2026-12-03", "V-002 Operadora SASB (PPD)", ("PROVISION", "UUID-V-002", 1),
            [L(CL, 12000, doc="V-002"), L(V, 0, "10344.83"), L(IP, 0, "1655.17")], "D-02",
            altas=[dict(folio="V-002", tipo="CXC", tercero="Operadora SASB", cuenta=CL, total=12000)])
    chk(C, "Propuesta modificada después de mostrarse → rechazo", "C12", intenta(lib, pv2, AUX, hash_visto="hash-viejo"))
    aj = P("ajuste", "2026-12-03", "ajuste", ("AJUSTE", "x", 1), [L(CL, 1), L(V, 0, 1)])
    chk(C, "Auxiliar intenta póliza de ajuste → rechazo", "C12", intenta(lib, aj, AUX))
    otro = Libro("MIC180522AB3", "Otra empresa", catalogo())
    chk(C, "Clave idempotente de otro RFC → rechazo", "C02", intenta(otro, P("diario", "2026-12-02", "x", ("X", 1, 1), [L(B, 1), L(V, 0, 1)]), AUX, clave=lib.polizas[1]["clave"]))
    chk(C, "Usuario sin permiso sobre el RFC → rechazo", "C01", intenta(lib, pv2, dict(nombre="Ajeno", rol="auxiliar", rfcs=["OTRO"])))
    lib.contabilizar(pv2, AUX)
    lib.contabilizar(P("diario", "2026-12-03", "G-001 servicio de P-01 (PPD)", ("PROVISION", "UUID-G-001", 1),
                       [L("601-09-000", 5000), L(IPC, 800), L(PR, 0, 5800, doc="G-001")], "D-03",
                       altas=[dict(folio="G-001", tipo="CXP", tercero="P-01", cuenta=PR, total=5800)]), AUX)
    # --- layout confirmado y cobro ---
    lib.layout_confirma("MB-01", [("V-002", 11600)]); lib.layout_confirma("MB-02", [("G-001", 2900)], autor="despacho")
    def cobro(doc):
        return P("ingreso", "2026-12-04", f"Cobro MB-01 aplicado a {doc}", ("COBRO", "MB-01", 1),
                 [L(B, 11600, mov="MB-01"), L(IP, 1600), L(CL, 0, 11600, doc=doc), L(IC, 0, 1600)], "I-01",
                 apl=[dict(doc=doc, imp=11600, mov="MB-01", tercero="Operadora SASB")], evidencia="original + layout v1")
    chk(C, "Cobro aplicado a V-001 cuando el layout dice V-002 → rechazo", "C11", intenta(lib, cobro("V-001"), AUX))
    # demostración HZ-14: si el folio equivocado se publicara, la balanza y la cuenta de control cuadran igual
    malo = copy.deepcopy(lib); malo.layout_confirma("MB-01", [("V-001", 11600)]); malo.polizas = list(malo.polizas)
    p_m = cobro("V-001"); p_m["evento"] = ("COBRO", "MB-01", "erróneo"); malo.contabilizar(p_m, AUX, clave="demo-hz14")
    lib.contabilizar(cobro("V-002"), AUX)
    chk(C, "HZ-14 · Cuenta 105 con folio correcto", 12400, lib.saldo(CL))
    chk(C, "HZ-14 · Cuenta 105 con folio equivocado (también cuadra)", 12400, malo.saldo(CL))
    chk(C, "HZ-14 · Sólo el saldo por documento lo delata: V-001 en el libro erróneo", 400, malo.docs["V-001"]["saldo"])
    lib.contabilizar(P("egreso", "2026-12-05", "Pago MB-02 a G-001", ("PAGO", "MB-02", 1),
                       [L(PR, 2900, doc="G-001"), L(IA, 400), L(B, 0, 2900, mov="MB-02"), L(IPC, 0, 400)], "E-01",
                       apl=[dict(doc="G-001", imp=2900, mov="MB-02", tercero="P-01")]), AUX)
    lib.contabilizar(P("diario", "2026-12-06", "Fondo fijo de caja chica (MB-03)", ("CAJA", "MB-03", 1), [L(CJ, 1000), L(B, 0, 1000, mov="MB-03")], "D-04", flujo="int"), AUX)
    lib.contabilizar(P("egreso", "2026-12-07", "Comisión bancaria con CFDI (MB-04)", ("COMISION", "MB-04", 1),
                       [L("601-20-000", 100), L(IA, 16), L(B, 0, 116, mov="MB-04")], "E-02"), AUX)
    d, h = "2026-12-01", "2026-12-31"
    tb, T = t_balanza(lib, "2026-12")
    chk(C, "Movimientos del mes por lado", 47416, T[2]); chk(C, "Movimientos: debe = haber", T[2], T[3])
    chk(C, "Saldos finales deudores", 56900, T[4]); chk(C, "Saldos finales acreedores", 56900, T[5])
    chk(C, "Banco final", 37584, lib.saldo(B)); chk(C, "Caja chica", 1000, lib.saldo(CJ))
    chk(C, "Efectivo y equivalentes", 38584, lib.efectivo())
    chk(C, "V-001 saldo", 12000, lib.docs["V-001"]["saldo"]); chk(C, "V-002 saldo", 400, lib.docs["V-002"]["saldo"])
    ok, tot = lib.control("CXC"); chk(C, "Σ documentos CxC = cuenta 105", 12400, tot); chk(C, "Submayor CxC = mayor", True, ok)
    ok, tot = lib.control("CXP"); chk(C, "G-001 saldo = cuenta 201", 2900, tot); chk(C, "Submayor CxP = mayor", True, ok)
    res = lib.resultado(d, h); chk(C, "Resultado antes de ISR", D("15589.66"), res)
    act = lib.clase(("EF", "AC", "AF", "DA")); pas = -lib.clase(("PA", "PF")); cap = -lib.clase(("CA",)) + lib.resultado()
    chk(C, "Activo", 51800, act); chk(C, "Pasivo", D("6210.34"), pas); chk(C, "Capital + resultado", D("45589.66"), cap); chk(C, "Activo = pasivo + capital", act, pas + cap)
    fd = lib.flujo_directo(d, h); fi = lib.flujo_indirecto(d, h)
    chk(C, "Flujo directo de operación", 8584, fd.get("op", 0)); chk(C, "Traspaso a caja se elimina (interno)", 0, fd.get("int", 0))
    chk(C, "Flujo indirecto de operación", 8584, fi["op"]); chk(C, "Δ efectivo del mes", 8584, lib.efectivo(h) - 30000)
    chk(C, "IVA ilustrativo: cobrado − acreditable", 1184, -lib.saldo(IC) - lib.saldo(IA))
    chk(C, "IVA del cobro: 11,600 ÷ 1.16 × 0.16", 1600, q(D(11600) / D("1.16") * D("0.16")))
    chk(C, "IVA del remanente de V-002", D("55.17"), D("1655.17") - 1600)
    # --- rectificación de la aplicación publicada (layout v2) ---
    r = copy.deepcopy(lib); npol = len(r.polizas)
    r.layout_confirma("MB-01", [("V-001", 11600)], version=2)
    r.rectifica("MB-01", "V-002", "V-001", CON, "el cliente corrige el folio en layout v2")
    chk(C, "Rectificación · pólizas nuevas", 0, len(r.polizas) - npol); chk(C, "Rectificación · banco no cambia", 37584, r.saldo(B))
    chk(C, "Rectificación · ventas no cambian", D("20689.66"), -r.saldo(V)); chk(C, "Rectificación · cuenta 105 no cambia", 12400, r.saldo(CL))
    chk(C, "Rectificación · V-002 vuelve a", 12000, r.docs["V-002"]["saldo"]); chk(C, "Rectificación · V-001 queda en", 400, r.docs["V-001"]["saldo"])
    chk(C, "Rectificación aprobada por auxiliar → rechazo", "R01", _try(lambda: copy.deepcopy(lib).rectifica("MB-01", "V-002", "V-001", AUX, "x")))
    # --- periodo cerrado y cierre anual ---
    c = copy.deepcopy(lib); c.cerrados.add("2026-12")
    chk(C, "Publicar en periodo cerrado → rechazo", "C03", intenta(c, P("diario", "2026-12-20", "tardía", ("PROVISION", "UUID-T", 1), [L(CL, 1), L(V, 0, 1)]), AUX))
    a = copy.deepcopy(lib)
    a.contabilizar(P("cierre", "2026-12-31", "Cierre anual: traspaso del resultado", ("CIERRE", "2026", 1),
                     [L(V, "20689.66"), L("601-09-000", 0, 5000), L("601-20-000", 0, 100), L("304-01-000", 0, "15589.66")], "CI-01", evidencia="balanza congelada"), CON)
    chk(C, "Cierre anual · resultados en cero", 0, a.resultado()); chk(C, "Cierre anual · resultado en 304", D("15589.66"), -a.saldo("304"))
    OUT["mx01"] = dict(polizas=t_polizas(lib), balanza=tb, cxc=t_docs(lib, "CXC", "Factura"), cxp=t_docs(lib, "CXP", "Factura"),
                       cierre=t_polizas(a, [a.polizas[-1]]), f01v=t_polizas(lib, lib.polizas[:2]))
    return lib

def _try(f):
    try: f(); return "OK"
    except Rechazo as e: return e.codigo

# =============================================================== USD-01
def usd01():
    C = "USD-01"
    lib = Libro("USD0101010AA1", "Caso didáctico USD-01", catalogo()); lib.cuenta("201-02-001", "Proveedores USD · Cloud Inc.", "PA")
    PR, B = "201-02-001", "102-01-001"
    lib.contabilizar(P("apertura", "2026-11-30", "Apertura", ("APERTURA", "2026-12", 1), [L(B, 50000), L("301-01-000", 0, 50000)], "AP-00"), CON)
    lib.contabilizar(P("diario", "2026-12-05", "Factura USD 1,000 a 17.00", ("PROVISION", "UUID-C-USD", 1),
                       [L("601-08-000", 17000, orig=1000, mon="USD", tc="17.00", tcf="pactado"), L(PR, 0, 17000, orig=1000, mon="USD", tc="17.00", tcf="pactado")], "D-01",
                       altas=[dict(folio="C-USD", tipo="CXP", tercero="Cloud Inc.", cuenta=PR, total=17000, total_o=1000, moneda="USD")]), AUX)
    sin_tc = P("diario", "2026-12-05", "USD sin tipo", ("PROVISION", "UUID-SIN-TC", 1), [L("601-08-000", 17000, orig=1000, mon="USD"), L(PR, 0, 17000)])
    chk(C, "Línea en USD sin tipo de cambio → rechazo", "C08", intenta(lib, sin_tc, AUX))
    lib.layout_confirma("MB-U1", [("C-USD", 600)])
    lib.contabilizar(P("egreso", "2026-12-15", "Pago USD 600 a 17.40 desde banco MXN", ("PAGO", "MB-U1", 1),
                       [L(PR, 10200, orig=600, mon="USD", tc="17.00", tcf="valor en libros"), L("701-01-000", 240),
                        L(B, 0, 10440, orig=600, mon="USD", tc="17.40", tcf="banco", mov="MB-U1")], "E-01",
                       apl=[dict(doc="C-USD", imp=10200, imp_o=600, mov="MB-U1")]), AUX)
    chk(C, "Pérdida realizada en el pago", 240, lib.saldo("701")); chk(C, "Pasivo tras el pago (MXN)", 6800, lib.docs["C-USD"]["saldo"])
    chk(C, "Pasivo tras el pago (USD)", 400, lib.docs["C-USD"]["saldo_o"])
    val = P("valuacion", "2026-12-31", "Valuación USD 400 a 17.70", ("VALUACION", "C-USD", "2026-12"), [L("701-01-000", 280), L(PR, 0, 280)], "VA-01",
            reval=[("C-USD", 280)], evidencia="tipo de cierre aprobado")
    chk(C, "Valuación preparada por auxiliar → rechazo", "C12", intenta(lib, val, AUX))
    lib.contabilizar(val, CON); n = len(lib.polizas); lib.contabilizar(val, CON)
    chk(C, "Repetir la valuación: pólizas nuevas", 0, len(lib.polizas) - n)
    chk(C, "Pérdida por valuación", 280, lib.saldo("701") - 240); chk(C, "Pasivo final de diciembre (MXN)", 7080, -lib.saldo(PR))
    chk(C, "Pasivo valuado = USD 400 × 17.70", 7080, q(D(400) * D("17.70")))
    dic = t_polizas(lib, lib.polizas[1:])
    lib.layout_confirma("MB-U2", [("C-USD", 400)])
    lib.contabilizar(P("egreso", "2027-01-20", "Liquidación USD 400 a 17.55 (sin reversar la valuación)", ("PAGO", "MB-U2", 1),
                       [L(PR, 7080, orig=400, mon="USD", tc="17.70", tcf="valor en libros"), L(B, 0, 7020, orig=400, mon="USD", tc="17.55", tcf="banco", mov="MB-U2"),
                        L("702-01-000", 0, 60)], "E-02", apl=[dict(doc="C-USD", imp=7080, imp_o=400, mov="MB-U2")]), AUX)
    chk(C, "Mes 2 · Ganancia realizada", 60, -lib.saldo("702")); chk(C, "Mes 2 · Pasivo en MXN", 0, lib.saldo(PR)); chk(C, "Mes 2 · Pasivo en USD", 0, lib.docs["C-USD"]["saldo_o"])
    pagado = 10440 + 7020
    chk(C, "Invariante: resultado cambiario acumulado = pagado − reconocido", pagado - 17000, lib.saldo("701") + lib.saldo("702"))
    chk(C, "Alternativa con reversión: +280 − (7,020 − 6,800) = mismo neto", 60, 280 - (7020 - 6800))
    OUT["usd01"] = dict(dic=dic, ene=t_polizas(lib, lib.polizas[-1:]))
    return lib

# =============================================================== Diciembre V4 corregido
def dicv4():
    C = "DIC-V4"
    lib = Libro("MIC180522AB3", "Mantenimiento Industrial Cumbres, S.A. de C.V.", catalogo())
    for c, n, k in [("105-01-001", "Clientes · Grupo Acerero del Norte", "AC"), ("105-01-002", "Clientes · Envases Plásticos Apodaca", "AC"), ("105-01-003", "Clientes · Talleres Escobedo", "AC"),
                    ("201-01-001", "Proveedores · Suministros Técnicos Mitras", "PA"), ("201-01-002", "Proveedores · Refacciones Ind. Guadalupe", "PA"), ("201-01-003", "Proveedores · Ferretería Lincoln", "PA"),
                    ("205-02-001", "Préstamo del socio", "PF"), ("205-06-001", "Tarjeta de crédito ···9015", "PA"), ("206-01-001", "Anticipo de clientes · Talleres Escobedo", "PA")]:
        lib.cuenta(c, n, k)
    BB, BN, CJ = "102-01-001", "102-01-002", "101-01-000"
    lib.cuentas[BB] = ("BBVA ···4471", "EF"); lib.cuentas[BN] = ("Banorte ···8830", "EF")
    G, E, T, S, R, F = "105-01-001", "105-01-002", "105-01-003", "201-01-001", "201-01-002", "201-01-003"
    lib.contabilizar(P("apertura", "2026-11-30", "Saldos de noviembre v2", ("APERTURA", "2026-12", 1),
        [L(BB, 12312), L(G, 11600), L("118-01-000", 3088), L("119-01-000", 160), L("601-03-000", 5000), L("601-10-000", 15000), L("601-20-000", 300),
         L(S, 0, 1160), L("216-04-000", 0, 1500), L("216-10-000", 0, 1600), L("209-01-000", 0, 1600), L("208-01-000", 0, 1600), L("301-01-000", 0, 20000), L("401-01-000", 0, 20000)], "AP-00",
        altas=[dict(folio="A-101", tipo="CXC", tercero="GAN", cuenta=G, total=23200), dict(folio="F-8790", tipo="CXP", tercero="STM", cuenta=S, total=1160)]), CON)
    lib.docs["A-101"]["saldo"] = lib.docs["A-101"]["saldo_o"] = q(11600)   # partida abierta migrada con saldo insoluto
    def alta(f, t, ter, cta, tot): return [dict(folio=f, tipo=t, tercero=ter, cuenta=cta, total=tot)]
    V, NC, I9, I8, A8, A9 = "401-01-000", "402-01-000", "209-01-000", "208-01-000", "118-01-000", "119-01-000"
    X = [
     ("diario", "12-01", "A-102 PPD", "D-0101", [L(E, 5800), L(V, 0, 5000), L(I9, 0, 800)], dict(altas=alta("A-102", "CXC", "EPA", E, 5800))),
     ("diario", "12-02", "A-103 PPD", "D-0102", [L(E, 3480), L(V, 0, 3000), L(I9, 0, 480)], dict(altas=alta("A-103", "CXC", "EPA", E, 3480))),
     ("diario", "12-03", "NC-02 descuento sobre A-103", "D-0103", [L(NC, 500), L(I9, 80), L(E, 0, 580)], dict(apl=[dict(doc="A-103", imp=580)])),
     ("diario", "12-05", "A-104 PUE (IVA en 209 hasta ligar banco)", "D-0104", [L(T, 2320), L(V, 0, 2000), L(I9, 0, 320)], dict(altas=alta("A-104", "CXC", "TES", T, 2320))),
     ("diario", "12-01", "F-8840 PPD", "D-0105", [L("601-03-000", 4000), L(A9, 640), L(S, 0, 4640)], dict(altas=alta("F-8840", "CXP", "STM", S, 4640))),
     ("diario", "12-06", "R-310 PPD", "D-0106", [L("601-04-000", 3000), L(A9, 480), L(R, 0, 3480)], dict(altas=alta("R-310", "CXP", "RIG", R, 3480))),
     ("diario", "12-07", "R-322 PPD", "D-0107", [L("601-04-000", 5000), L(A9, 800), L(R, 0, 5800)], dict(altas=alta("R-322", "CXP", "RIG", R, 5800))),
     ("diario", "12-11", "FL-77 PUE (IVA en 119 hasta ligar banco)", "D-0108", [L("601-05-000", 1000), L(A9, 160), L(F, 0, 1160)], dict(altas=alta("FL-77", "CXP", "FLI", F, 1160))),
     ("diario", "12-18", "A-105 total, relación 07", "D-0109", [L(T, 23200), L(V, 0, 20000), L(I9, 0, 3200)], dict(altas=alta("A-105", "CXC", "TES", T, 23200))),
     ("diario", "12-18", "NC-01 aplicación del anticipo", "D-0110", [L("206-01-001", 10000), L(I9, 1600), L(T, 0, 11600)], dict(apl=[dict(doc="A-105", imp=11600)])),
     ("diario", "12-20", "F-8851 PPD", "D-0111", [L("601-03-000", 2000), L(A9, 320), L(S, 0, 2320)], dict(altas=alta("F-8851", "CXP", "STM", S, 2320))),
     ("diario", "12-05", "Tarjeta: gasolina G-5521", "D-0112", [L("601-06-000", 1000), L(A8, 160), L("205-06-001", 0, 1160)], {}),
     ("diario", "12-12", "Tarjeta: software SW-901", "D-0113", [L("601-08-000", 500), L(A8, 80), L("205-06-001", 0, 580)], {}),
     ("diario", "12-19", "Tarjeta: restaurante sin CFDI", "D-0114", [L("601-99-000", 450), L("205-06-001", 0, 450)], {}),
     ("egreso", "12-02", "Fondo de caja chica", "E-0101", [L(CJ, 3000), L(BB, 0, 3000)], dict(flujo="int")),
     ("ingreso", "12-03", "Préstamo del socio (contrato P-01)", "I-0101", [L(BN, 50000), L("205-02-001", 0, 50000)], dict(flujo="fin")),
     ("ingreso", "12-04", "Cobro EPA: A-102 y A-103", "I-0102", [L(BB, 8700), L(I9, 1200), L(E, 0, 8700), L(I8, 0, 1200)], dict(mov="M-0102", apl=[("A-102", 5800), ("A-103", 2900)])),
     ("ingreso", "12-05", "Cobro A-104 (contado)", "I-0103", [L(BN, 2320), L(I9, 320), L(T, 0, 2320), L(I8, 0, 320)], dict(mov="M-0103", apl=[("A-104", 2320)])),
     ("ingreso", "12-09", "Anticipo AN-01 de Talleres Escobedo", "I-0104", [L(BB, 11600), L("206-01-001", 0, 10000), L(I8, 0, 1600)], {}),
     ("ingreso", "12-10", "Cobro parcial A-101 (parcialidad 2)", "I-0105", [L(BB, 6000), L(I9, "827.59"), L(G, 0, 6000), L(I8, 0, "827.59")], dict(mov="M-0105", apl=[("A-101", 6000)])),
     ("egreso", "12-11", "Pago FL-77 (contado)", "E-0102", [L(F, 1160), L(A8, 160), L(BN, 0, 1160), L(A9, 0, 160)], dict(mov="M-0202", apl=[("FL-77", 1160)])),
     ("egreso", "12-12", "Pago RIG: R-310 y R-322 parcial", "E-0103", [L(R, 8000), L(A8, "1103.45"), L(BB, 0, 8000), L(A9, 0, "1103.45")], dict(mov="M-0203", apl=[("R-310", 3480), ("R-322", 4520)])),
     ("egreso", "12-15", "Traspaso BBVA → Banorte (clave TR-01)", "E-0104", [L(BN, 5000), L(BB, 0, 5000)], dict(flujo="int")),
     ("egreso", "12-17", "Entero de retenciones de noviembre", "E-0105", [L("216-04-000", 1500), L("216-10-000", 1600), L(BB, 0, 3100)], {}),
     ("diario", "12-20", "Vales de caja chica (consumo)", "DC-01", [L("601-07-000", 300), L(A8, 48), L("601-99-000", 350), L(CJ, 0, 698)], {}),
     ("egreso", "12-22", "Reposición del fondo de caja", "E-0106R", [L(CJ, 698), L(BB, 0, 698)], dict(flujo="int")),
     ("egreso", "12-26", "Pago de la tarjeta ···9015", "E-0107", [L("205-06-001", 2190), L(BB, 0, 2190)], {}),
     ("ingreso", "12-29", "Depósito no identificado", "I-0106", [L(BN, 1500), L("205-99-000", 0, 1500)], {}),
     ("egreso", "12-30", "Cheque 0012 a STM por F-8840 (en tránsito)", "E-0108", [L(S, 4640), L(BB, 0, 4640)], dict(mov="M-0208", apl=[("F-8840", 4640)])),
     ("egreso", "12-31", "Comisión bancaria", "E-0109", [L("601-20-000", 250), L(A8, 40), L(BB, 0, 290)], {}),
    ]
    for tipo, f, con, fol, lin, k in X:
        k = dict(k); mov = k.pop("mov", None)
        if "apl" in k and k["apl"] and isinstance(k["apl"][0], tuple):
            lib.layout_confirma(mov, k["apl"]); k["apl"] = [dict(doc=d_, imp=i_, mov=mov) for d_, i_ in k["apl"]]
        lib.contabilizar(P(tipo, "2026-" + f, con, (tipo.upper(), fol, 1), lin, fol, **k), CON if fol == "DC-01" else AUX)
    d, h = "2026-12-01", "2026-12-31"
    tb, T = t_balanza(lib, "2026-12")
    chk(C, "Pólizas de diciembre V6 (29 + 1 por separar la caja)", 30, len(lib.polizas) - 1)
    chk(C, "Movimientos V6 por lado", D("179077.04"), T[2]); chk(C, "Movimientos: debe = haber", T[2], T[3])
    chk(C, "Regresión V4: movimientos originales = V6 − 698 − 480", D("177899.04"), T[2] - 698 - 480)
    chk(C, "Balanza final deudora", 134180, T[4]); chk(C, "Balanza final acreedora", 134180, T[5])
    ok, tot = lib.control("CXC"); chk(C, "CxC por documento = cuenta 105", 17200, tot); chk(C, "Submayor CxC = mayor", True, ok)
    ok, tot = lib.control("CXP"); chk(C, "CxP por documento = cuenta 201", 4760, tot); chk(C, "Submayor CxP = mayor", True, ok)
    chk(C, "A-101 saldo", 5600, lib.docs["A-101"]["saldo"]); chk(C, "A-105 saldo", 11600, lib.docs["A-105"]["saldo"]); chk(C, "R-322 saldo", 1280, lib.docs["R-322"]["saldo"])
    chk(C, "BBVA en libros", 11694, lib.saldo(BB)); chk(C, "BBVA: banco 16,334 − cheque en tránsito 4,640", 11694, 16334 - 4640)
    chk(C, "Banorte", 57660, lib.saldo(BN)); chk(C, "Caja chica (fondo íntegro tras reposición)", 3000, lib.saldo(CJ))
    chk(C, "Tarjeta saldada", 0, lib.saldo("205-06")); chk(C, "Anticipo aplicado", 0, lib.saldo("206-01"))
    chk(C, "Resultado de diciembre", 11650, lib.resultado(d, h)); chk(C, "Resultado acumulado", 11350, lib.resultado())
    act = lib.clase(("EF", "AC")); pas = -lib.clase(("PA", "PF")); cap = -lib.clase(("CA",)) + lib.resultado()
    chk(C, "Activo", 95530, act); chk(C, "Pasivo", 64180, pas); chk(C, "Capital", 31350, cap)
    fd = lib.flujo_directo(d, h); fi = lib.flujo_indirecto(d, h)
    chk(C, "Flujo directo · operación", 10042, fd["op"]); chk(C, "Flujo directo · financiamiento (préstamo, NIF B-2)", 50000, fd["fin"])
    chk(C, "Flujo directo · movimientos internos netos", 0, fd["int"])
    chk(C, "Flujo indirecto · operación", 10042, fi["op"]); chk(C, "Flujo indirecto · financiamiento", 50000, fi["fin"])
    chk(C, "Δ efectivo y equivalentes (incluye caja)", 60042, lib.efectivo(h) - 12312)
    chk(C, "Efectivo final = caja 3,000 + BBVA 11,694 + Banorte 57,660", 72354, lib.efectivo(h))
    i8 = lib.movs("208", d, h)[1]; a8 = lib.movs("118", d, h)[0]
    chk(C, "IVA trasladado cobrado del mes", D("3947.59"), i8); chk(C, "IVA acreditable pagado del mes", D("1591.45"), a8); chk(C, "IVA a cargo del mes", D("2356.14"), i8 - a8)
    chk(C, "IVA del cheque en tránsito sigue en 119 (DEC-25)", 640, lib.saldo("119") - 160 - 320 - D("176.55"))
    # reposición en enero: el efectivo total no cambia
    chk(C, "Si la reposición cae en enero: caja 2,302 + BBVA 12,392 + Banorte = mismo efectivo", 72354, 2302 + 12392 + 57660)
    # documento tardío: factura del 28/12 por 2,000 + 320 que llega el 12/01
    tard = lambda fecha: P("diario", fecha, "F-9001 servicio del 28/12 (llegó 12/01)", ("PROVISION", "UUID-F-9001", 1),
                           [L("601-03-000", 2000), L(A9, 320), L(S, 0, 2320)], "D-0115", altas=alta("F-9001", "CXP", "STM", S, 2320))
    a = copy.deepcopy(lib); a.cerrados.add("2026-12")
    chk(C, "Tardío · publicar en diciembre cerrado → rechazo", "C03", intenta(a, tard("2026-12-28"), AUX))
    a.cerrados.discard("2026-12"); a.contabilizar(tard("2026-12-28"), AUX, clave="reapertura-v2")
    chk(C, "Tardío · opción A (reapertura v2): resultado de diciembre", 9650, a.resultado(d, h)); chk(C, "Tardío · opción A: CxP", 7080, a.control("CXP")[1])
    b = copy.deepcopy(lib); b.cerrados.add("2026-12"); b.contabilizar(tard("2027-01-12"), AUX, clave="enero-marca")
    chk(C, "Tardío · opción B (enero, «afectó periodo anterior»): diciembre intacto", 11650, b.resultado(d, h))
    OUT["dicv4"] = dict(polizas=t_polizas(lib, lib.polizas[1:], nombres=False), balanza=tb, cxc=t_docs(lib, "CXC", "Factura"), cxp=t_docs(lib, "CXP", "Factura"),
                        fd={k: str(v) for k, v in fd.items()}, fi={k: str(v) for k, v in fi.items()})
    return lib

# =============================================================== Confianza del nivel N2
def n2():
    C = "N2"; z = 1.96; filas = []
    for k, n in [(3, 3), (5, 5), (14, 15), (29, 30), (59, 60), (119, 120), (300, 300)]:
        lap = (k + 1) / (n + 2); p = k / n
        wil = (p + z * z / (2 * n) - z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))) / (1 + z * z / n)
        filas.append((k, n, lap, wil, 50000 * (1 - wil)))
    chk(C, "(14+1)/(15+2)", D("0.88"), q(15 / 17)); chk(C, "Límite inferior de Wilson 95 % con 14/15", D("0.70"), q(filas[2][3]))
    chk(C, "Exposición con Laplace: 50,000 × (1 − 0.8824)", D("5882.35"), q(50000 * (1 - 15 / 17)))
    h = ['<table class="lab"><thead><tr><th>Historial del RFC</th><th class="r">(k+1)/(n+2)</th><th class="r">Límite inferior Wilson 95 %</th><th class="r">Exposición en factura de $50,000</th><th>Lectura</th></tr></thead><tbody>']
    for k, n, lap, wil, ex in filas:
        lec = "Evidencia débil: revisar primero" if wil < 0.8 else "Evidencia media" if wil < 0.95 else "Evidencia fuerte: al final de la cola"
        h.append(f'<tr><td>{k} de {n} a la misma cuenta</td><td class="r">{lap:.4f}</td><td class="r">{wil:.4f}</td><td class="r">{fm(ex)}</td><td>{lec}</td></tr>')
    OUT["n2"] = "".join(h) + "</tbody></table>"
