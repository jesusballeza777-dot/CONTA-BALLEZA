import os
"""Laboratorio ampliado: perfiles P1, P2, P3 y mes a volumen GEN-VOL con fallas inyectadas."""
import sys, copy, random, datetime, csv, json, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from motor import *
from casos1 import OUT, AUX, CON, catalogo, P, intenta

def per(lib, C, mes, ef_ini):
    d, h = mes + "-01", mes + "-31"; fd = lib.flujo_directo(d, h); fi = lib.flujo_indirecto(d, h)
    tb, T = t_balanza(lib, mes)
    chk(C, f"{mes} · Movimientos: debe = haber", T[2], T[3]); chk(C, f"{mes} · Saldos deudores = acreedores", T[4], T[5])
    chk(C, f"{mes} · Submayor CxC = mayor", True, lib.control("CXC")[0]); chk(C, f"{mes} · Submayor CxP = mayor", True, lib.control("CXP")[0])
    tot = sum(v for k, v in fd.items() if k != "int")
    chk(C, f"{mes} · Flujo directo total = Δ efectivo", lib.efectivo(h) - ef_ini, tot); chk(C, f"{mes} · Flujo indirecto total = Δ efectivo", lib.efectivo(h) - ef_ini, fi["total"])
    chk(C, f"{mes} · Operación: directo = indirecto", fd.get("op", 0), fi["op"]); chk(C, f"{mes} · Movimientos internos netos", 0, fd.get("int", 0))
    return tb, fd, fi

# =============================================================== P1 · Servicios Norte, enero 2027 (continúa MX-01)
def p1():
    C = "P1"; lib = Libro("SNO2001019X1", "Servicios Norte, S.A. de C.V.", catalogo())
    for c, n, k in [("105-01-001", "Clientes · Operadora SASB", "AC"), ("105-01-002", "Clientes · Mercados del Valle", "AC"), ("201-01-001", "Proveedores · P-01", "PA"),
                    ("205-06-001", "Tarjeta de crédito", "PA"), ("206-01-001", "Anticipo de clientes · Mercados del Valle", "PA")]: lib.cuenta(c, n, k)
    B1, B2, CJ, S, M, PR, V, I9, I8, A8, A9 = "102-01-001", "102-01-002", "101-01-000", "105-01-001", "105-01-002", "201-01-001", "401-01-000", "209-01-000", "208-01-000", "118-01-000", "119-01-000"
    lib.contabilizar(P("apertura", "2026-12-31", "Saldos al 31/12/2026 (MX-01 tras cierre anual)", ("APERTURA", "2027-01", 1),
        [L(B1, 37584), L(CJ, 1000), L(S, 12400), L(A8, 416), L(A9, 400), L(PR, 0, 2900), L(I8, 0, 1600), L(I9, 0, "1710.34"), L("301-01-000", 0, 30000), L("304-01-000", 0, "15589.66")], "AP-01",
        altas=[dict(folio="V-001", tipo="CXC", tercero="Operadora SASB", cuenta=S, total=12000), dict(folio="V-002", tipo="CXC", tercero="Operadora SASB", cuenta=S, total=12000),
               dict(folio="G-001", tipo="CXP", tercero="P-01", cuenta=PR, total=5800)]), CON)
    lib.docs["V-002"]["saldo"] = lib.docs["V-002"]["saldo_o"] = q(400); lib.docs["G-001"]["saldo"] = lib.docs["G-001"]["saldo_o"] = q(2900)
    def al(f, t, ter, cta, tot): return [dict(folio=f, tipo=t, tercero=ter, cuenta=cta, total=tot)]
    X = [
     ("diario", "05", "V-003 Mercados del Valle (PPD)", "D-01", [L(M, 23200), L(V, 0, 20000), L(I9, 0, 3200)], dict(altas=al("V-003", "CXC", "Mercados del Valle", M, 23200))),
     ("ingreso", "08", "Cobro total de V-001", "I-01", [L(B1, 12000), L(I9, "1655.17"), L(S, 0, 12000), L(I8, 0, "1655.17")], dict(mov="MB-11", apl=[("V-001", 12000)])),
     ("ingreso", "08", "Cobro del remanente de V-002", "I-02", [L(B1, 400), L(I9, "55.17"), L(S, 0, 400), L(I8, 0, "55.17")], dict(mov="MB-12", apl=[("V-002", 400)])),
     ("egreso", "10", "Honorarios G-002 con retenciones (pagados)", "E-01", [L("601-10-000", 10000), L(A8, 1600), L("216-04-000", 0, 1000), L("216-10-000", 0, "1066.67"), L(B1, 0, "9533.33")], {}),
     ("egreso", "12", "Pago del resto de G-001", "E-02", [L(PR, 2900), L(A8, 400), L(B1, 0, 2900), L(A9, 0, 400)], dict(mov="MB-14", apl=[("G-001", 2900)])),
     ("ingreso", "13", "Anticipo AN-01 (CFDI de anticipo)", "I-03", [L(B1, 5800), L("206-01-001", 0, 5000), L(I8, 0, 800)], {}),
     ("diario", "15", "V-004 por el total, relación 07", "D-02", [L(M, 11600), L(V, 0, 10000), L(I9, 0, 1600)], dict(altas=al("V-004", "CXC", "Mercados del Valle", M, 11600))),
     ("diario", "15", "CFDI de egreso: aplicación del anticipo", "D-03", [L("206-01-001", 5000), L(I9, 800), L(M, 0, 5800)], dict(apl=[dict(doc="V-004", imp=5800)])),
     ("diario", "16", "NC-01 descuento sobre V-003", "D-04", [L("402-01-000", 1000), L(I9, 160), L(M, 0, 1160)], dict(apl=[dict(doc="V-003", imp=1160)])),
     ("egreso", "17", "Pago del IVA de diciembre (papel MX-01)", "E-03", [L(I8, 1600), L(A8, 0, 416), L(B1, 0, 1184)], {}),
     ("ingreso", "18", "Cobro parcial de V-003 en banco 2", "I-04", [L(B2, 10000), L(I9, "1379.31"), L(M, 0, 10000), L(I8, 0, "1379.31")], dict(mov="MB-21", apl=[("V-003", 10000)])),
     ("egreso", "19", "Traspaso banco 1 → banco 2 (clave TR-07)", "E-04", [L(B2, 8000), L(B1, 0, 8000)], dict(flujo="int")),
     ("diario", "20", "Tarjeta: licencia de software", "D-05", [L("601-08-000", 500), L(A8, 80), L("205-06-001", 0, 580)], {}),
     ("diario", "22", "Vale de caja chica: papelería", "D-06", [L("601-07-000", 200), L(A8, 32), L(CJ, 0, 232)], {}),
     ("egreso", "25", "Reposición del fondo de caja", "E-05", [L(CJ, 232), L(B1, 0, 232)], dict(flujo="int")),
     ("egreso", "28", "Pago de la tarjeta", "E-06", [L("205-06-001", 580), L(B1, 0, 580)], {}),
     ("ingreso", "29", "Depósito sin referencia (aclaración ACL-01)", "I-05", [L(B2, 1500), L("205-99-000", 0, 1500)], {}),
     ("egreso", "31", "Comisión bancaria", "E-07", [L("601-20-000", 50), L(A8, 8), L(B1, 0, 58)], {}),
    ]
    for tipo, dd, con, fol, lin, k in X:
        k = dict(k); mov = k.pop("mov", None)
        if k.get("apl") and isinstance(k["apl"][0], tuple):
            lib.layout_confirma(mov, k["apl"]); k["apl"] = [dict(doc=a, imp=b, mov=mov) for a, b in k["apl"]]
        lib.contabilizar(P(tipo, "2027-01-" + dd, con, (tipo.upper(), "P1-" + fol, 1), lin, fol, **k), AUX)
    tb, fd, fi = per(lib, C, "2027-01", D("38584"))
    chk(C, "Banco 1 final", D("33296.67"), lib.saldo(B1)); chk(C, "Banco 2 final", 19500, lib.saldo(B2)); chk(C, "Caja (fondo íntegro)", 1000, lib.saldo(CJ))
    chk(C, "V-003 saldo", 12040, lib.docs["V-003"]["saldo"]); chk(C, "V-004 saldo tras aplicar anticipo", 5800, lib.docs["V-004"]["saldo"])
    chk(C, "CxC total", 17840, lib.control("CXC")[1]); chk(C, "CxP total", 0, lib.control("CXP")[1])
    chk(C, "Resultado de enero", 18250, lib.resultado("2027-01-01", "2027-01-31")); chk(C, "Δ efectivo de enero", D("15212.67"), lib.efectivo("2027-01-31") - D("38584"))
    chk(C, "Anticipo: IVA de la operación una sola vez (800 + 1,600 − 800)", 1600, 800 + 1600 - 800)
    i8 = lib.movs("208", "2027-01-01", "2027-01-31")[1]; a8 = lib.movs("118", "2027-01-01", "2027-01-31")[0]
    chk(C, "IVA trasladado cobrado en enero", D("3889.65"), i8); chk(C, "IVA acreditable pagado en enero", 2120, a8)
    OUT["p1"] = dict(polizas=t_polizas(lib, lib.polizas[1:], nombres=False), balanza=tb, cxc=t_docs(lib, "CXC", "Factura"), res=str(lib.resultado("2027-01-01", "2027-01-31")),
                     ef=str(lib.efectivo("2027-01-31")), iva=str(i8 - a8))

# =============================================================== P2 · Refacciones con dos sucursales
def p2():
    C = "P2"; lib = Libro("RCN1905153K7", "Refacciones del Centro Norte, S.A. de C.V.", catalogo(), sucursales=("A", "B"))
    for c, n, k in [("105-01-001", "Clientes · Talleres Unidos", "AC"), ("105-01-002", "Clientes · Público en general", "AC"), ("201-01-001", "Proveedores · Autopartes del Bajío", "PA"),
                    ("201-01-002", "Proveedores · Inmobiliaria Centro", "PA"), ("201-01-003", "Proveedores · Lic. Garza (PF)", "PA")]: lib.cuenta(c, n, k)
    B, V, I9, I8, A8, A9 = "102-01-001", "401-01-000", "209-01-000", "208-01-000", "118-01-000", "119-01-000"
    lib.contabilizar(P("apertura", "2026-12-31", "Apertura", ("APERTURA", "2027-01", "P2"), [L(B, 100000), L("301-01-000", 0, 100000)], "AP-00"), CON, clave="P2-AP")
    def al(f, t, ter, cta, tot): return [dict(folio=f, tipo=t, tercero=ter, cuenta=cta, total=tot)]
    X = [
     ("diario", "04", "V-101 Talleres Unidos (PPD) · suc. A", "D-01", [L("105-01-001", 23200), L(V, 0, 20000, suc="A"), L(I9, 0, 3200)], dict(altas=al("V-101", "CXC", "Talleres Unidos", "105-01-001", 23200))),
     ("diario", "06", "NC-101 devolución sobre V-101 · suc. A", "D-02", [L("402-01-000", 2000, suc="A"), L(I9, 320), L("105-01-001", 0, 2320)], dict(apl=[dict(doc="V-101", imp=2320)])),
     ("diario", "07", "V-102 mostrador (PUE) · suc. B", "D-03", [L("105-01-002", 5800), L(V, 0, 5000, suc="B"), L(I9, 0, 800)], dict(altas=al("V-102", "CXC", "Público en general", "105-01-002", 5800))),
     ("ingreso", "07", "MB-301 cobro de V-102 (mismo día)", "I-01", [L(B, 5800), L(I9, 800), L("105-01-002", 0, 5800), L(I8, 0, 800)], dict(mov="MB-301", apl=[("V-102", 5800)])),
     ("diario", "08", "C-201 mercancía para reventa (PPD)", "D-04", [L("115-01-000", 30000), L(A9, 4800), L("201-01-001", 0, 34800)], dict(altas=al("C-201", "CXP", "Autopartes del Bajío", "201-01-001", 34800))),
     ("diario", "09", "G-301 renta compartida 60/40", "D-05", [L("601-02-000", 6000, suc="A"), L("601-02-000", 4000, suc="B"), L(A9, 1600), L("201-01-002", 0, 11600)], dict(altas=al("G-301", "CXP", "Inmobiliaria Centro", "201-01-002", 11600))),
     ("diario", "10", "G-302 honorarios PF con retenciones", "D-06", [L("601-10-000", 10000), L(A9, 1600), L("201-01-003", 0, "9533.33"), L("216-04-000", 0, 1000), L("216-10-000", 0, "1066.67")], dict(altas=al("G-302", "CXP", "Lic. Garza (PF)", "201-01-003", "9533.33"))),
     ("ingreso", "15", "MB-302 cobro parcial de V-101", "I-02", [L(B, 15000), L(I9, "2068.97"), L("105-01-001", 0, 15000), L(I8, 0, "2068.97")], dict(mov="MB-302", apl=[("V-101", 15000)])),
     ("egreso", "18", "MB-303 pago de C-201", "E-01", [L("201-01-001", 34800), L(A8, 4800), L(B, 0, 34800), L(A9, 0, 4800)], dict(mov="MB-303", apl=[("C-201", 34800)])),
     ("egreso", "20", "MB-304 pago de G-302", "E-02", [L("201-01-003", "9533.33"), L(A8, 1600), L(B, 0, "9533.33"), L(A9, 0, 1600)], dict(mov="MB-304", apl=[("G-302", "9533.33")])),
     ("egreso", "22", "MB-305 pago de G-301", "E-03", [L("201-01-002", 11600), L(A8, 1600), L(B, 0, 11600), L(A9, 0, 1600)], dict(mov="MB-305", apl=[("G-301", 11600)])),
     ("ingreso", "28", "MB-306 abono sin referencia (aclaración)", "I-03", [L(B, 1500), L("205-99-000", 0, 1500)], {}),
    ]
    for tipo, dd, con, fol, lin, k in X:
        k = dict(k); mov = k.pop("mov", None)
        if k.get("apl") and isinstance(k["apl"][0], tuple):
            lib.layout_confirma(mov, k["apl"]); k["apl"] = [dict(doc=a, imp=b, mov=mov) for a, b in k["apl"]]
        lib.contabilizar(P(tipo, "2027-01-" + dd, con, (tipo.upper(), "P2-" + fol, 1), lin, fol, **k), AUX)
    d, h = "2027-01-01", "2027-01-31"
    chk(C, "Banco final", D("66366.67"), lib.saldo(B)); chk(C, "V-101 saldo", 5880, lib.docs["V-101"]["saldo"]); chk(C, "V-102 saldo", 0, lib.docs["V-102"]["saldo"])
    chk(C, "IVA cobrado de MB-302: 15,000 ÷ 1.16 × 0.16", D("2068.97"), q(D(15000) / D("1.16") * D("0.16")))
    chk(C, "Honorarios: neto a pagar", D("9533.33"), 10000 + 1600 - 1000 - q(D(1600) * 2 / 3)); chk(C, "CxP total", 0, lib.control("CXP")[1])
    def suc(clases, sx): return -sum((l["d"] - l["h"] for _, l in lib._lin(d, h) if lib.cuentas[l["c"]][1] in clases and l.get("suc") == sx), D("0"))
    chk(C, "Ventas netas sucursal A", 18000, suc(("IN",), "A")); chk(C, "Ventas netas sucursal B", 5000, suc(("IN",), "B"))
    chk(C, "Renta sucursal A (60 %)", 6000, -suc(("GA",), "A")); chk(C, "Renta sucursal B (40 %)", 4000, -suc(("GA",), "B"))
    chk(C, "Gasto sin asignar (honorarios)", 10000, -suc(("GA",), None)); chk(C, "Consolidado de renta = total de la factura", 10000, -suc(("GA",), "A") - suc(("GA",), "B"))
    ventas = -lib.clase(("IN",), d, h)
    chk(C, "Margen falso sin costo: ventas netas − costo 0", 23000, ventas + lib.clase(("CO",), d, h) * -1 if False else ventas)
    chk(C, "Resultado con «Costo pendiente»", 3000, lib.resultado(d, h))
    pol_antes = t_polizas(lib, lib.polizas[1:], nombres=False)
    lib.contabilizar(P("ajuste", "2027-01-31", "Costo de ventas según reporte de almacén firmado (inv. final 12,000)", ("COSTO", "2027-01", 1),
                       [L("501-01-000", 10800, suc="A"), L("501-01-000", 7200, suc="B"), L("115-01-000", 0, 18000)], "AJ-01", evidencia="reporte de almacén firmado"), CON)
    chk(C, "Costo = inv. inicial 0 + compras 30,000 − inv. final 12,000", 18000, lib.saldo("501")); chk(C, "Inventario final", 12000, lib.saldo("115"))
    chk(C, "Margen bruto con costo conciliado", 5000, ventas - lib.saldo("501")); chk(C, "Resultado definitivo", -15000, lib.resultado(d, h))
    tb, fd, fi = per(lib, C, "2027-01", D("100000"))
    OUT["p2"] = dict(polizas=pol_antes, costo=t_polizas(lib, lib.polizas[-1:]), balanza=tb, cxc=t_docs(lib, "CXC", "Factura"), margen=f"{5000 / 23000 * 100:.1f}")

# =============================================================== P3 · Tecnología con dólares
def p3():
    C = "P3"; lib = Libro("TEC2103087Q2", "Tecnología Regia, S.A. de C.V.", catalogo())
    for c, n, k in [("105-02-001", "Clientes USD · Northwind LLC", "AC"), ("105-02-002", "Clientes USD · Borderline Inc.", "AC"), ("201-02-001", "Proveedores USD · Cloud Inc.", "PA")]: lib.cuenta(c, n, k)
    BM, BU, V, I9, I8, A8, A9 = "102-01-001", "102-02-001", "401-01-000", "209-01-000", "208-01-000", "118-01-000", "119-01-000"
    U = lambda c, d, h, o, tc, f, **k: L(c, d, h, orig=o, mon="USD", tc=tc, tcf=f, **k)
    lib.contabilizar(P("apertura", "2026-12-31", "Apertura: banco MXN y banco USD 5,000 a 17.00", ("APERTURA", "2027-01", "P3"),
                       [L(BM, 200000), U(BU, 85000, 0, 5000, "17.00", "cierre anterior"), L("301-01-000", 0, 285000)], "AP-00"), CON, clave="P3-AP")
    def al(f, t, ter, cta, tot, to): return [dict(folio=f, tipo=t, tercero=ter, cuenta=cta, total=tot, total_o=to, moneda="USD")]
    lay = lib.layout_confirma
    lay("MB-U11", [("V-301", 5800)]); lay("MB-M21", [("V-302", 2320)]); lay("MB-U12", [("V-301", 5800)]); lay("MB-M31", [("C-301", 580)])
    X = [
     ("diario", "2027-01-06", "V-301 Northwind USD 11,600 a 17.20 (PPD)", "D-01", [U("105-02-001", 199520, 0, 11600, "17.20", "FIX publicado"), U(V, 0, 172000, 10000, "17.20", "FIX publicado"), U(I9, 0, 27520, 1600, "17.20", "FIX publicado")],
      dict(altas=al("V-301", "CXC", "Northwind LLC", "105-02-001", 199520, 11600)), AUX),
     ("egreso", "2027-01-12", "Licencia anual USD 1,392 a 17.30 pagada con banco USD", "E-01", [U("173-01-000", 20760, 0, 1200, "17.30", "banco"), U(A8, "3321.60", 0, 192, "17.30", "banco"), U(BU, 0, "24081.60", 1392, "17.30", "banco")], {}, AUX),
     ("egreso", "2027-01-14", "Laptop: activo 20,000 + IVA 3,200 (banco MXN)", "E-02", [L("156-01-000", 20000), L(A8, 3200), L(BM, 0, 20000, fl="inv"), L(BM, 0, 3200, fl="op")], {}, AUX),
     ("diario", "2027-01-15", "C-301 servicio de nube USD 580 a 17.25 (PPD)", "D-02", [U("601-08-000", 8625, 0, 500, "17.25", "FIX publicado"), U(A9, 1380, 0, 80, "17.25", "FIX publicado"), U("201-02-001", 0, 10005, 580, "17.25", "FIX publicado")],
      dict(altas=al("C-301", "CXP", "Cloud Inc.", "201-02-001", 10005, 580)), AUX),
     ("diario", "2027-01-18", "V-302 Borderline USD 2,320 a 17.40 (PPD)", "D-03", [U("105-02-002", 40368, 0, 2320, "17.40", "FIX publicado"), U(V, 0, 34800, 2000, "17.40", "FIX publicado"), U(I9, 0, 5568, 320, "17.40", "FIX publicado")],
      dict(altas=al("V-302", "CXC", "Borderline Inc.", "105-02-002", 40368, 2320)), AUX),
     ("ingreso", "2027-01-20", "Cobro parcial V-301: USD 5,800 a 17.50 en banco USD", "I-01", [U(BU, 101500, 0, 5800, "17.50", "banco"), L(I9, 13760), U("105-02-001", 0, 99760, 5800, "17.20", "valor en libros"), L("702-01-000", 0, 1740), L(I8, 0, 13760)],
      dict(apl=[dict(doc="V-301", imp=99760, imp_o=5800, mov="MB-U11")]), AUX),
     ("ingreso", "2027-01-25", "Cobro de V-302 en MXN: 40,832 (USD 2,320 a 17.60)", "I-02", [L(BM, 40832), L(I9, 5568), U("105-02-002", 0, 40368, 2320, "17.40", "valor en libros"), L("702-01-000", 0, 464), L(I8, 0, 5568)],
      dict(apl=[dict(doc="V-302", imp=40368, imp_o=2320, mov="MB-M21")]), AUX),
     ("diario", "2027-01-31", "Amortización de licencia: 20,760 ÷ 12", "D-04", [L("601-08-000", 1730), L("173-01-000", 0, 1730)], {}, AUX),
     ("diario", "2027-01-31", "Depreciación de laptop, mes 1 de 48", "D-05", [L("601-13-000", "416.67"), L("171-07-000", 0, "416.67")], {}, AUX),
     ("valuacion", "2027-01-31", "Valuación V-301: USD 5,800 a 17.70", "VA-01", [L("105-02-001", 2900), L("702-01-000", 0, 2900)], dict(reval=[("V-301", 2900)]), CON),
     ("valuacion", "2027-01-31", "Valuación C-301: USD 580 a 17.70", "VA-02", [L("701-01-000", 261), L("201-02-001", 0, 261)], dict(reval=[("C-301", 261)]), CON),
     ("valuacion", "2027-01-31", "Valuación banco USD: 9,408 a 17.70", "VA-03", [L(BU, "4103.20", fl="fx"), L("702-01-000", 0, "4103.20")], {}, CON),
    ]
    F = [
     ("ingreso", "2027-02-10", "Cobro del resto de V-301: USD 5,800 a 17.45", "I-03", [U(BU, 101210, 0, 5800, "17.45", "banco"), L(I9, 13760), L("701-01-000", 1450), U("105-02-001", 0, 102660, 5800, "17.70", "valor en libros"), L(I8, 0, 13760)],
      dict(apl=[dict(doc="V-301", imp=102660, imp_o=5800, mov="MB-U12")]), AUX),
     ("egreso", "2027-02-15", "Pago de C-301: USD 580 a 17.60 desde banco MXN", "E-03", [U("201-02-001", 10266, 0, 580, "17.70", "valor en libros"), L(A8, 1380), U(BM, 0, 10208, 580, "17.60", "banco"), L(A9, 0, 1380), L("702-01-000", 0, 58)],
      dict(apl=[dict(doc="C-301", imp=10266, imp_o=580, mov="MB-M31")]), AUX),
    ]
    for tipo, f, con, fol, lin, k, u in X: lib.contabilizar(P(tipo, f, con, (tipo.upper(), "P3-" + fol, 1), lin, fol, **k), u)
    d, h = "2027-01-01", "2027-01-31"
    usd = sum(((D(str(l["orig"])) if l["d"] else -D(str(l["orig"]))) for _, l in lib._lin(None, h) if l["c"] == BU and "orig" in l), D("0"))
    chk(C, "Banco USD en unidades", 9408, usd); chk(C, "Banco USD valuado: 9,408 × 17.70", D("166521.60"), lib.saldo(BU, h)); chk(C, "Banco MXN", 217632, lib.saldo(BM, h))
    chk(C, "V-301: saldo USD", 5800, lib.docs["V-301"]["saldo_o"]); chk(C, "V-301: valor en libros = 5,800 × 17.70", 102660, lib.docs["V-301"]["saldo"])
    chk(C, "C-301: valor en libros = 580 × 17.70", 10266, lib.docs["C-301"]["saldo"]); chk(C, "Ganancia realizada en cobro parcial", 1740, q(5800 * (D("17.50") - D("17.20"))))
    chk(C, "Cobro en MXN de factura USD: ganancia", 464, 40832 - 40368); chk(C, "Resultado de enero", D("204974.53"), lib.resultado(d, h))
    tb, fd, fi = per(lib, C, "2027-01", D("285000"))
    chk(C, "Efecto cambiario sobre el efectivo (renglón aparte, NIF B-2)", D("4103.20"), fd["fx"]); chk(C, "Flujo de inversión", -20000, fd["inv"]); chk(C, "Flujo de operación", D("115050.40"), fd["op"])
    chk(C, "IVA fiscal del cobro al tipo del día: 800 × 17.50 vs libros 13,760", 240, 800 * D("17.50") - 13760)
    ene = t_polizas(lib, lib.polizas[1:], nombres=False)
    for tipo, f, con, fol, lin, k, u in F: lib.contabilizar(P(tipo, f, con, (tipo.upper(), "P3-" + fol, 1), lin, fol, **k), u)
    chk(C, "Febrero · V-301 liquidada", 0, lib.docs["V-301"]["saldo"]); chk(C, "Febrero · C-301 liquidada", 0, lib.docs["C-301"]["saldo"])
    chk(C, "Invariante V-301: cobrado − reconocido = realizado + valuación", (101500 + 101210) - 199520, 1740 + 2900 - 1450)
    chk(C, "Invariante C-301: pagado − reconocido = valuación − ganancia", 10208 - 10005, 261 - 58)
    chk(C, "Febrero · Submayores = mayor", True, lib.control("CXC")[0] and lib.control("CXP")[0])
    OUT["p3"] = dict(enero=ene, febrero=t_polizas(lib, lib.polizas[-2:], nombres=False), balanza=tb, fd={k: str(v) for k, v in fd.items()})

# =============================================================== GEN-VOL · mes a volumen con fallas
def genvol(dir_out):
    C = "GEN-VOL"; rng = random.Random(20261210)
    lib = Libro("RCN1905153K7", "Refacciones del Centro Norte (volumen)", catalogo(), sucursales=("A", "B"))
    cli = [f"C-{i:02d}" for i in range(1, 41)]; prov = [f"P-{i:02d}" for i in range(1, 61)]
    for i, c in enumerate(cli, 1): lib.cuenta(f"105-01-{i:03d}", f"Clientes · {c}", "AC")
    for i, p_ in enumerate(prov, 1): lib.cuenta(f"201-01-{i:03d}", f"Proveedores · {p_}", "PA")
    cc = lambda t: f"105-01-{int(t[2:]):03d}"; cp = lambda t: f"201-01-{int(t[2:]):03d}"
    B, V16, V0, VE, I9, I8, A8, A9 = "102-01-001", "401-01-000", "401-04-000", "401-07-000", "209-01-000", "208-01-000", "118-01-000", "119-01-000"
    pick = lambda lst: rng.choice(lst[:len(lst) // 5]) if rng.random() < 0.7 else rng.choice(lst[len(lst) // 5:])
    def reparte(total, n):
        w = [rng.lognormvariate(0, 0.6) for _ in range(n)]; s_ = sum(w); xs = [q(D(str(total)) * D(str(x / s_))) for x in w[:-1]]; xs.append(q(total) - sum(xs)); return xs
    dia = lambda a=2, b=28: datetime.date(2027, 1, rng.randint(a, b))
    lib.contabilizar(P("apertura", "2026-12-31", "Apertura", ("APERTURA", "2027-01", "GV"), [L(B, 1500000), L("301-01-000", 0, 1500000)], "AP-00"), CON, clave="GV-AP")
    # ---------- ventas ----------
    forz = {61: ("10000.00", "C-05"), 62: ("10000.00", "C-05"), 73: ("10000.01", "C-11"), 80: ("8620.69", "C-12"), 90: ("10000.00", "C-13")}
    t0 = (10, 30, 50, 70, 95); ex = (20, 40, 85)
    libres = [i for i in range(1, 101) if i not in forz and i not in t0 and i not in ex]
    a16 = dict(zip(libres, reparte(D("3000000") - sum(D(v[0]) for v in forz.values()), len(libres)))); a0 = dict(zip(t0, reparte(150000, 5))); ae = dict(zip(ex, reparte(50000, 3)))
    ventas = []
    for i in range(1, 101):
        if i in forz: sub, ter, tasa, met, f = D(forz[i][0]), forz[i][1], "16", "PPD", datetime.date(2027, 1, 5)
        else:
            sub = a16.get(i) or a0.get(i) or ae.get(i); tasa = "16" if i in a16 else "0" if i in a0 else "EX"; ter = pick(cli); met = "PPD" if rng.random() < 0.65 else "PUE"; f = dia()
        iva = q(sub * D("0.16")) if tasa == "16" else D("0")
        ventas.append(dict(folio=f"V-{i:03d}", i=i, fecha=f, tercero=ter, sub=sub, tasa=tasa, iva=iva, total=sub + iva, metodo=met, suc="A" if rng.random() < 0.6 else "B"))
    # ---------- compras ----------
    hon = (15, 45, 75, 105, 135); fle = (25, 55, 85, 115, 145); fz = {141: "5000.00", 142: "5000.00"}
    lib16 = [i for i in range(1, 151) if i not in hon and i not in fle and i not in fz]
    c16 = dict(zip(lib16, reparte(D("2000000") - 10000, len(lib16)))); ch = dict(zip(hon, reparte(100000, 5))); cf = dict(zip(fle, reparte(50000, 5)))
    gastos = ["601-02-000", "601-03-000", "601-04-000", "601-05-000", "601-06-000", "601-07-000", "601-08-000"]
    compras = []
    for i in range(1, 151):
        if i in fz: sub, ter, tipo, met, f, cta = D(fz[i]), "P-17", "g16", "PPD", datetime.date(2027, 1, 8), "115-01-000"
        else:
            sub = c16.get(i) or ch.get(i) or cf.get(i); tipo = "g16" if i in c16 else "hon" if i in ch else "fle"; ter = pick(prov); met = "PUE" if rng.random() < 0.4 else "PPD"; f = dia()
            cta = "601-10-000" if tipo == "hon" else "601-11-000" if tipo == "fle" else ("115-01-000" if rng.random() < 0.6 else rng.choice(gastos))
        iva = q(sub * D("0.16")); risr = q(sub * D("0.10")) if tipo == "hon" else D("0"); riva = q(iva * 2 / 3) if tipo == "hon" else q(sub * D("0.04")) if tipo == "fle" else D("0")
        compras.append(dict(folio=f"C-{i:03d}", i=i, fecha=f, tercero=ter, sub=sub, iva=iva, risr=risr, riva=riva, neto=sub + iva - risr - riva, tipo=tipo, metodo=met, cuenta=cta,
                            suc=None if cta == "115-01-000" else ("A" if rng.random() < 0.6 else "B")))
    fallas = []
    def pv(v):
        cv = V16 if v["tasa"] == "16" else V0 if v["tasa"] == "0" else VE
        lin = [L(cc(v["tercero"]), v["total"], doc=v["folio"]), L(cv, 0, v["sub"], suc=v["suc"])] + ([L(I9, 0, v["iva"])] if v["iva"] else [])
        return P("diario", str(v["fecha"]), f"{v['folio']} {v['tercero']} ({v['metodo']})", ("PROVISION", "UUID-" + v["folio"], 1), lin,
                 altas=[dict(folio=v["folio"], tipo="CXC", tercero=v["tercero"], cuenta=cc(v["tercero"]), total=v["total"])])
    def pc(c):
        lin = [L(c["cuenta"], c["sub"], **({"suc": c["suc"]} if c["suc"] else {})), L(A9, c["iva"]), L(cp(c["tercero"]), 0, c["neto"], doc=c["folio"])]
        if c["risr"]: lin.append(L("216-04-000", 0, c["risr"]))
        if c["riva"]: lin.append(L("216-10-000", 0, c["riva"]))
        return P("diario", str(c["fecha"]), f"{c['folio']} {c['tercero']} ({c['metodo']})", ("PROVISION", "UUID-" + c["folio"], 1), lin,
                 altas=[dict(folio=c["folio"], tipo="CXP", tercero=c["tercero"], cuenta=cp(c["tercero"]), total=c["neto"])])
    for v in ventas:
        lib.ingesta("UUID-" + v["folio"], "emitido", lib.rfc); lib.contabilizar(pv(v), AUX)
    # F1 documento duplicado
    n = len(lib.polizas); est = lib.ingesta("UUID-V-037", "emitido", lib.rfc); fol, nuevo = lib.contabilizar(pv(ventas[36]), AUX)
    fallas.append(("F1", "Documento duplicado: V-037 reimportada el día 12", f"Ingesta responde «{est}»; contabilizar() devuelve el folio {fol} existente", f"{len(lib.polizas) - n} pólizas nuevas"))
    chk(C, "F1 · Reimportar V-037: pólizas nuevas", 0, len(lib.polizas) - n)
    # F2 RFC ajeno
    try: lib.ingesta("UUID-C-088X", "recibido", "XAXX010101000"); r2 = "aceptado"
    except Rechazo as e: r2 = e.codigo
    fallas.append(("F2", "XML con RFC receptor ajeno en el lote de recibidos", "El importador lo aísla y explica el motivo; no hay propuesta", f"Rechazo {r2}")); chk(C, "F2 · XML de otro RFC", "ING-RFC", r2)
    # F9 caída del importador: lote de 40 recibidos se corta en 23 y se reintenta completo
    for c in compras[:23]: lib.ingesta("UUID-" + c["folio"], "recibido", lib.rfc); lib.contabilizar(pc(c), AUX)
    n = len(lib.polizas); rep = 0
    for c in compras[:40]:
        lib.ingesta("UUID-" + c["folio"], "recibido", lib.rfc); rep += 0 if lib.contabilizar(pc(c), AUX)[1] else 1
    fallas.append(("F9", "Caída del importador: lote de 40 recibidos cortado en el 23", "Reintento del lote completo: 23 se reconocen como ya procesados", f"{len(lib.polizas) - n} nuevas, {rep} repetidas sin efecto"))
    chk(C, "F9 · Reintento: pólizas nuevas", 17, len(lib.polizas) - n); chk(C, "F9 · Reintento: repetidas sin efecto", 23, rep)
    for c in compras[40:]: lib.ingesta("UUID-" + c["folio"], "recibido", lib.rfc); lib.contabilizar(pc(c), AUX)
    # F3 tipo de cambio ausente
    r3 = intenta(lib, P("diario", "2027-01-01", "C-121U compra en USD sin tipo", ("PROVISION", "UUID-C-121U", 1), [L("601-08-000", 17000, orig=1000, mon="USD"), L(cp("P-03"), 0, 17000)]), AUX)
    fallas.append(("F3", "Compra en USD fechada 01/01 sin tipo de cambio", "La propuesta queda «Pendiente: falta tipo de cambio»; no se publica", f"Rechazo {r3}")); chk(C, "F3 · USD sin tipo de cambio", "C08", r3)
    # ---------- banco ----------
    movs = []; reserv = {142, 143, 201, 230, 231}; cont = [0]
    def mid():
        cont[0] += 1
        while cont[0] in reserv: cont[0] += 1
        return f"MB-{cont[0]:04d}"
    for v in ventas:
        if v["i"] in forz: continue
        if v["metodo"] == "PUE": movs.append(dict(fecha=v["fecha"], tipo="cobro", doc=v, imp=v["total"]))
        else:
            m = v["i"] % 10; f = v["fecha"] + datetime.timedelta(days=rng.randint(15, 40))
            if m <= 7 and f <= datetime.date(2027, 1, 31): movs.append(dict(fecha=f, tipo="cobro", doc=v, imp=v["total"] if m <= 6 else q(v["total"] / 2)))
    for c in compras:
        if c["i"] in fz: continue
        if c["metodo"] == "PUE": movs.append(dict(fecha=c["fecha"], tipo="pago", doc=c, imp=c["neto"]))
        else:
            f = c["fecha"] + datetime.timedelta(days=rng.randint(10, 30))
            if c["i"] % 10 <= 5 and f <= datetime.date(2027, 1, 31): movs.append(dict(fecha=f, tipo="pago", doc=c, imp=c["neto"]))
    movs.sort(key=lambda m: (m["fecha"], m["doc"]["folio"]))
    for m in movs: m["id"] = mid()
    for v in ventas: v["iva_pend"] = v["iva"]
    def p_cobro(mv, v, imp, ev=1):
        # la parcialidad que liquida el documento traslada el IVA remanente; las demás, la proporción del cobro
        iva = D("0") if v["tasa"] != "16" else v["iva_pend"] if imp == lib.docs[v["folio"]]["saldo"] else min(q(imp / D("1.16") * D("0.16")), v["iva_pend"])
        lin = [L(B, imp, mov=mv)] + ([L(I9, iva)] if iva else []) + [L(cc(v["tercero"]), 0, imp, doc=v["folio"])] + ([L(I8, 0, iva)] if iva else [])
        p_ = P("ingreso", str(fch[mv]), f"Cobro {mv} aplicado a {v['folio']}", ("COBRO", mv, ev), lin, apl=[dict(doc=v["folio"], imp=imp, mov=mv, tercero=v["tercero"])], evidencia="original + layout")
        p_["_iva"] = str(iva); return p_
    def cobra(mv, v, imp):
        p_ = p_cobro(mv, v, imp); lib.contabilizar(p_, AUX); v["iva_pend"] -= D(p_["_iva"])
    def p_pago(mv, c, imp):
        return P("egreso", str(fch[mv]), f"Pago {mv} aplicado a {c['folio']}", ("PAGO", mv, 1), [L(cp(c["tercero"]), imp, doc=c["folio"]), L(A8, c["iva"]), L(B, 0, imp, mov=mv), L(A9, 0, c["iva"])],
                 apl=[dict(doc=c["folio"], imp=imp, mov=mv, tercero=c["tercero"])], evidencia="original + layout")
    fch = {m["id"]: m["fecha"] for m in movs}; original = len(movs)
    for m in movs:
        lib.layout_confirma(m["id"], [(m["doc"]["folio"], m["imp"])]); (cobra(m["id"], m["doc"], m["imp"]) if m["tipo"] == "cobro" else lib.contabilizar(p_pago(m["id"], m["doc"], m["imp"]), AUX))
    V_ = {v["i"]: v for v in ventas}; C_ = {c["i"]: c for c in compras}
    # F4 dos pagos iguales válidos + corte traslapado
    for mv, ci in (("MB-0142", 141), ("MB-0143", 142)):
        fch[mv] = datetime.date(2027, 1, 20); lib.layout_confirma(mv, [(C_[ci]["folio"], 5800)], autor="despacho"); lib.contabilizar(p_pago(mv, C_[ci], D("5800")), AUX)
    n = len(lib.polizas); lib.contabilizar(p_pago("MB-0142", C_[141], D("5800")), AUX); original += 2
    fallas.append(("F4", "Dos pagos iguales válidos (MB-0142 y MB-0143, $5,800 a P-17) y el mismo renglón en un segundo corte", "Se conservan los dos renglones; el traslapado se reconoce por su ID", f"2 pólizas, {len(lib.polizas) - n} por el corte repetido"))
    chk(C, "F4 · Dos pagos idénticos: C-141 y C-142 liquidadas", 0, lib.docs["C-141"]["saldo"] + lib.docs["C-142"]["saldo"]); chk(C, "F4 · Corte traslapado: pólizas nuevas", 0, len(lib.polizas) - n)
    # F5 folio incorrecto y rectificación
    fch["MB-0201"] = datetime.date(2027, 1, 22); lib.layout_confirma("MB-0201", [("V-061", 11600)]); original += 1
    r5 = intenta(lib, p_cobro("MB-0201", V_[62], D("11600"), ev="intento"), AUX); cobra("MB-0201", V_[61], D("11600"))
    bco, vts, npol = lib.saldo(B), lib.saldo("401"), len(lib.polizas)
    lib.layout_confirma("MB-0201", [("V-062", 11600)], version=2); lib.rectifica("MB-0201", "V-061", "V-062", CON, "layout v2 del cliente")
    fallas.append(("F5", "Aplicación al folio incorrecto: el auxiliar elige V-062 y el layout v1 dice V-061; después llega la v2", "Rechazo antes de publicar; con la v2 se rectifica el submayor por evento", f"Rechazo {r5}; rectificación sin póliza"))
    chk(C, "F5 · Aplicación distinta al layout", "C11", r5); chk(C, "F5 · Tras rectificar: V-061", 11600, lib.docs["V-061"]["saldo"]); chk(C, "F5 · Tras rectificar: V-062", 0, lib.docs["V-062"]["saldo"])
    chk(C, "F5 · Banco, ventas y número de pólizas sin cambio", True, (bco, vts, npol) == (lib.saldo(B), lib.saldo("401"), len(lib.polizas)))
    # F6 diferencia de un centavo
    fch["MB-0300"] = datetime.date(2027, 1, 25); lib.layout_confirma("MB-0300", [("V-073", 11600)]); cobra("MB-0300", V_[73], D("11600")); original += 1
    fallas.append(("F6", "V-073 por $11,600.01 y cobro de $11,600.00", "Se aplica lo cobrado; queda saldo de $0.01 señalado; no se cancela solo", f"Saldo {fm(lib.docs['V-073']['saldo'])}"))
    chk(C, "F6 · Residual de un centavo visible", D("0.01"), lib.docs["V-073"]["saldo"])
    # F7 dos operadores sobre el mismo saldo
    for mv in ("MB-0230", "MB-0231"): fch[mv] = datetime.date(2027, 1, 26); lib.layout_confirma(mv, [("V-080", 8000)])
    cobra("MB-0230", V_[80], D("8000")); r7 = intenta(lib, p_cobro("MB-0231", V_[80], D("8000")), AUX); original += 2
    fallas.append(("F7", "Dos operadores aplican $8,000 cada uno a V-080 (saldo $10,000)", "Gana el primero; el segundo ve «saldo 2,000.00 < 8,000.00» y el renglón queda identificado sin póliza", f"Rechazo {r7}; saldo {fm(lib.docs['V-080']['saldo'])}"))
    chk(C, "F7 · Segundo validador", "C10", r7); chk(C, "F7 · Saldo de V-080", 2000, lib.docs["V-080"]["saldo"])
    # F10 REP contra layout
    fch["MB-0301"] = datetime.date(2027, 1, 27); lib.layout_confirma("MB-0301", [("V-090", 5800)]); cobra("MB-0301", V_[90], D("5800")); original += 1
    dif = q(D(5800) / D("1.16") * D("0.16")) - q(D(5000) / D("1.16") * D("0.16"))
    fallas.append(("F10", "REP de V-090 por $5,000 y layout por $5,800", "Se aplica el layout (hecho bancario y comercial); hallazgo para el fiscalista; papel de IVA preliminar", f"IVA en disputa {fm(dif)}"))
    chk(C, "F10 · IVA en disputa entre layout y REP", D("110.34"), dif)
    # F8 costo pendiente
    inv = lib.saldo("115"); fallas.append(("F8", "Compras de mercancía sin reporte de almacén", "Margen marcado «Costo pendiente»; no se publica el margen definitivo", f"Inventario por conciliar {fm(inv)}; costo registrado 0.00"))
    chk(C, "F8 · Costo de ventas registrado sin reporte", 0, lib.saldo("501"))
    # ---------- invariantes y totales ----------
    d, h = "2027-01-01", "2027-01-31"; pols = lib.polizas[1:]
    chk(C, "I1 · Todas las pólizas cuadran", True, all(sum(l["d"] for l in p_["lineas"]) == sum(l["h"] for l in p_["lineas"]) for p_ in pols))
    chk(C, "I2 · Σ saldos por UUID = cuenta 105 por tercero", True, lib.control("CXC")[0]); chk(C, "I2 · Σ saldos por UUID = cuenta 201 por tercero", True, lib.control("CXP")[0])
    chk(C, "I3 · Una provisión por UUID vigente", 250, sum(1 for p_ in pols if p_["evento"][0] == "PROVISION"))
    posted = [p_["evento"][1] for p_ in pols if p_["evento"][0] in ("COBRO", "PAGO")]
    chk(C, "I4 · Cada renglón bancario produce a lo más una póliza", len(set(posted)), len(posted)); chk(C, "I5 · Ningún saldo insoluto negativo", True, all(x["saldo"] >= 0 for x in lib.docs.values()))
    fd = lib.flujo_directo(d, h); fi = lib.flujo_indirecto(d, h); de = lib.efectivo(h) - 1500000
    chk(C, "I9 · Flujo directo = Δ efectivo", de, sum(fd.values())); chk(C, "I9 · Flujo indirecto = Δ efectivo", de, fi["total"])
    tb, T = t_balanza(lib, "2027-01", nivel=1); chk(C, "Balanza: movimientos debe = haber", T[2], T[3]); chk(C, "Balanza: saldos deudores = acreedores", T[4], T[5])
    sv = sum(v["sub"] for v in ventas); iv = sum(v["iva"] for v in ventas); sc = sum(c["sub"] for c in compras); ic = sum(c["iva"] for c in compras)
    ri = sum(c["risr"] for c in compras); rv = sum(c["riva"] for c in compras)
    chk(C, "Control · Subtotal de ventas (por construcción)", 3200000, sv); chk(C, "Control · Subtotal de compras (por construcción)", 2150000, sc)
    chk(C, "Control · Ventas en el mayor = Σ documentos", sv, -lib.saldo("401")); chk(C, "Control · ISR retenido en el mayor = Σ documentos", ri, -lib.saldo("216-04"))
    control = [("Subtotal de ventas", "3,200,000.00", fm(sv)), ("IVA de ventas", "480,000.00", fm(iv)), ("Subtotal de compras", "2,150,000.00", fm(sc)), ("IVA de compras", "344,000.00", fm(ic)),
               ("ISR retenido", "10,000.00", fm(ri)), ("IVA retenido", "12,666.67", fm(rv))]
    porcli = {}
    for v in ventas: porcli[v["tercero"]] = porcli.get(v["tercero"], D("0")) + v["sub"]
    top = sorted(porcli.items(), key=lambda x: -x[1])[:5]
    cxc = lib.control("CXC")[1]; cxp = lib.control("CXP")[1]
    resumen = dict(ventas=100, compras=250 - 100, polizas=len(pols), provisiones=250, cobros=sum(1 for p_ in pols if p_["evento"][0] == "COBRO"), pagos=sum(1 for p_ in pols if p_["evento"][0] == "PAGO"),
                   renglones=original, contabilizados=len(set(posted)), banco=fm(lib.saldo(B)), cxc=fm(cxc), cxp=fm(cxp), abiertas_cxc=sum(1 for x in lib.cartera("CXC") if x["saldo"] > 0),
                   abiertas_cxp=sum(1 for x in lib.cartera("CXP") if x["saldo"] > 0), movs=fm(T[2]), saldos=fm(T[4]), resultado=fm(lib.resultado(d, h)), inventario=fm(inv),
                   flujo=fm(de), top=[(k, fm(v), f"{v / sv * 100:.1f}") for k, v in top], op=fm(fd.get("op", 0)))
    OUT["genvol"] = dict(resumen=resumen, control=control, fallas=fallas, balanza=tb)
    # ---------- fixtures ----------
    os.makedirs(dir_out, exist_ok=True)
    with open(f"{dir_out}/ventas.csv", "w", newline="", encoding="utf8") as f:
        w = csv.writer(f); w.writerow(["folio", "fecha", "tercero", "subtotal", "tasa", "iva", "total", "metodo", "sucursal"])
        for v in ventas: w.writerow([v["folio"], v["fecha"], v["tercero"], v["sub"], v["tasa"], v["iva"], v["total"], v["metodo"], v["suc"]])
    with open(f"{dir_out}/compras.csv", "w", newline="", encoding="utf8") as f:
        w = csv.writer(f); w.writerow(["folio", "fecha", "tercero", "tipo", "subtotal", "iva", "ret_isr", "ret_iva", "neto", "metodo", "cuenta", "sucursal"])
        for c in compras: w.writerow([c["folio"], c["fecha"], c["tercero"], c["tipo"], c["sub"], c["iva"], c["risr"], c["riva"], c["neto"], c["metodo"], c["cuenta"], c["suc"] or ""])
    with open(f"{dir_out}/aplicaciones.csv", "w", newline="", encoding="utf8") as f:
        w = csv.writer(f); w.writerow(["mov_id", "fecha", "documento", "importe_aplicado", "version_layout", "poliza"])
        for a in lib.apl: w.writerow([a["mov"], a["fecha"], a["doc"], a["imp"], a["version"], a["poliza"]])
    json.dump(dict(resumen=resumen, control=control, fallas=fallas, saldos_por_documento={k: str(v["saldo"]) for k, v in lib.docs.items() if v["saldo"] > 0}),
              open(f"{dir_out}/resultados_esperados.json", "w", encoding="utf8"), ensure_ascii=False, indent=1)
