"""Motor de LABORATORIO del Plan Maestro V6.
No es el sistema: es un modelo mínimo en Python para comprobar con código la aritmética y las reglas de diseño
(12 comprobaciones de contabilizar(), idempotencia, aplicación contra layout confirmado, saldos por documento)."""
from decimal import Decimal as D, ROUND_HALF_UP
import hashlib, json

def q(x): return D(str(x)).quantize(D("0.01"), ROUND_HALF_UP)
def fm(x):
    x = q(x); s = f"{abs(x):,.2f}"
    return f"({s})" if x < 0 else s

class Rechazo(Exception):
    def __init__(s, codigo, msg):
        s.codigo, s.msg = codigo, msg; super().__init__(f"{codigo}: {msg}")

CHK = []
def chk(caso, desc, esperado, obtenido):
    """Registra una comprobación: esperado (diseño) contra obtenido (cálculo del laboratorio)."""
    num = isinstance(esperado, (int, float, D)) and not isinstance(esperado, bool)
    if num:
        e, o = q(esperado), q(obtenido); ok = e == o; es, ob = f"{e:,.2f}", f"{o:,.2f}"
    else:
        ok = esperado == obtenido; es, ob = str(esperado), str(obtenido)
    CHK.append(dict(caso=caso, n=len(CHK) + 1, descripcion=desc, esperado=es, obtenido=ob, estado="OK" if ok else "DIFERENCIA"))
    return ok

def L(c, d=0, h=0, **k):
    return dict(c=c, d=q(d), h=q(h), **k)

RESERVADOS = ("ajuste", "valuacion", "cierre", "reclasificacion")
PREF = dict(diario="D", ingreso="I", egreso="E", apertura="AP", ajuste="AJ", valuacion="VA", cierre="CI", reclasificacion="RC")

class Libro:
    IDEM = {}   # registro global de claves idempotentes: clave -> (rfc, folio)

    def __init__(s, rfc, nombre, cuentas, sucursales=()):
        s.rfc, s.nombre, s.cuentas, s.sucursales = rfc, nombre, dict(cuentas), tuple(sucursales)
        s.polizas, s.eventos, s.docs, s.apl, s.layout = [], set(), {}, [], {}
        s.cerrados, s.bitacora, s.rectif, s.n, s.xml = set(), [], [], {}, {}

    def cuenta(s, cod, nombre, clase): s.cuentas[cod] = (nombre, clase)
    def hash(s, p): return hashlib.sha256(json.dumps(p, sort_keys=True, default=str).encode()).hexdigest()[:12]

    # ---- ingesta de CFDI (control de RFC y UUID) ----
    def ingesta(s, uuid, rol, rfc_empresa_en_xml):
        if rfc_empresa_en_xml != s.rfc: raise Rechazo("ING-RFC", f"el XML {uuid} pertenece a {rfc_empresa_en_xml}, no a {s.rfc}")
        if (uuid, rol) in s.xml: return "duplicado"
        s.xml[(uuid, rol)] = True; return "nuevo"

    # ---- layout bancario confirmado ----
    def layout_confirma(s, mov, apps, version=1, autor="cliente"):
        s.layout[mov] = dict(version=version, apps=[(d, q(i)) for d, i in apps], confirmado=True, autor=autor)

    # ---- único servicio que publica el diario ----
    def contabilizar(s, p, usuario, clave=None, hash_visto=None, rfc_ruta=None):
        rfc_ruta = rfc_ruta or s.rfc
        clave = clave or f"{s.rfc}|" + "|".join(map(str, p["evento"]))
        if s.rfc not in usuario["rfcs"] or rfc_ruta != s.rfc or usuario["rol"] not in ("auxiliar", "contador"):
            raise Rechazo("C01", "usuario, rol o RFC de la ruta no autorizados")
        if clave in Libro.IDEM:
            dueno, fol = Libro.IDEM[clave]
            if dueno != s.rfc: raise Rechazo("C02", "la clave idempotente pertenece a otro RFC")
            s.bitacora.append(("REPETIDA", clave, fol)); return fol, False
        per = p["fecha"][:7]
        if per in s.cerrados: raise Rechazo("C03", f"periodo {per} cerrado")
        if p.get("periodo", per) != per: raise Rechazo("C04", "fecha económica fuera del periodo de trabajo")
        ev = tuple(p["evento"])
        if ev in s.eventos: raise Rechazo("C05", f"evento {ev} ya contabilizado")
        for l in p["lineas"]:
            if l["c"] not in s.cuentas: raise Rechazo("C06", f"cuenta {l['c']} inexistente o no afectable")
        td = sum(l["d"] for l in p["lineas"]); th = sum(l["h"] for l in p["lineas"])
        for l in p["lineas"]:
            if (l["d"] > 0) == (l["h"] > 0): raise Rechazo("C07", f"línea con ambos lados o en cero en {l['c']}")
        if td != th: raise Rechazo("C07", f"cargos {fm(td)} ≠ abonos {fm(th)} (diferencia {fm(td - th)})")
        for l in p["lineas"]:
            if "orig" in l:
                if not l.get("tc") or not l.get("tcf"): raise Rechazo("C08", f"línea en {l.get('mon','USD')} sin tipo de cambio o sin fuente")
                if q(D(str(l["orig"])) * D(str(l["tc"]))) != l["d"] + l["h"]: raise Rechazo("C08", "equivalente MXN ≠ original × tipo")
            if l.get("suc") and l["suc"] not in s.sucursales: raise Rechazo("C09", f"sucursal {l['suc']} no vigente")
        for a in p.get("apl", []):
            d = s.docs.get(a["doc"])
            if not d: raise Rechazo("C10", f"documento {a['doc']} inexistente")
            if a.get("tercero") and a["tercero"] != d["tercero"]: raise Rechazo("C10", f"{a['doc']} pertenece a otro tercero")
            if d["saldo"] - q(a["imp"]) < 0 or d["saldo_o"] - q(a.get("imp_o", a["imp"])) < 0:
                raise Rechazo("C10", f"saldo {fm(d['saldo_o'])} < {fm(a.get('imp_o', a['imp']))}; partida {a['doc']}")
        for a in p.get("apl", []):
            if a.get("mov"):
                lay = s.layout.get(a["mov"])
                if not lay or not lay["confirmado"]: raise Rechazo("C11", f"movimiento {a['mov']} sin layout confirmado")
                if (a["doc"], q(a.get("imp_o", a["imp"]))) not in lay["apps"]:
                    raise Rechazo("C11", f"aplicación a {a['doc']} por {fm(a.get('imp_o', a['imp']))} no coincide con el layout v{lay['version']}")
        if hash_visto is not None and hash_visto != s.hash(p): raise Rechazo("C12", "la propuesta cambió desde que se mostró; recargar")
        if not p.get("evidencia"): raise Rechazo("C12", "falta la evidencia mínima del tipo de póliza")
        if p["tipo"] in RESERVADOS and usuario["rol"] != "contador": raise Rechazo("C12", f"la póliza de {p['tipo']} está reservada al contador")
        fol = p.get("folio")
        if not fol:
            pf = PREF[p["tipo"]]; s.n[pf] = s.n.get(pf, 0) + 1; fol = f"{pf}-{s.n[pf]:04d}"
        pol = dict(p); pol["folio"] = fol; pol["usuario"] = usuario["nombre"]; pol["clave"] = clave
        s.polizas.append(pol); s.eventos.add(ev); Libro.IDEM[clave] = (s.rfc, fol)
        for d in p.get("altas", []):
            d = dict(d); d.setdefault("moneda", "MXN"); d.setdefault("total_o", d["total"]); d["total"] = q(d["total"]); d["total_o"] = q(d["total_o"])
            d["saldo"], d["saldo_o"] = d["total"], d["total_o"]; d["fecha"] = p["fecha"]; s.docs[d["folio"]] = d
        for a in p.get("apl", []):
            d = s.docs[a["doc"]]; d["saldo"] -= q(a["imp"]); d["saldo_o"] -= q(a.get("imp_o", a["imp"]))
            s.apl.append(dict(doc=a["doc"], imp=q(a["imp"]), imp_o=q(a.get("imp_o", a["imp"])), mov=a.get("mov"), poliza=fol, fecha=p["fecha"],
                              version=s.layout[a["mov"]]["version"] if a.get("mov") else None))
        for doc, delta in p.get("reval", []): s.docs[doc]["saldo"] += q(delta)
        s.bitacora.append(("PUBLICA", clave, fol)); return fol, True

    # ---- rectificación de una aplicación publicada (evento del submayor, sin póliza si no cambia cuenta ni IVA) ----
    def rectifica(s, mov, doc_ant, doc_nuevo, usuario, motivo):
        if usuario["rol"] != "contador": raise Rechazo("R01", "la rectificación la aprueba el contador")
        a = next(x for x in s.apl if x["mov"] == mov and x["doc"] == doc_ant)
        da, dn = s.docs[doc_ant], s.docs[doc_nuevo]
        if da["tercero"] != dn["tercero"] or da["cuenta"] != dn["cuenta"]: raise Rechazo("R02", "cambia tercero o cuenta: requiere póliza de reclasificación")
        if dn["saldo"] - a["imp"] < 0: raise Rechazo("R03", "el documento destino no tiene saldo suficiente")
        da["saldo"] += a["imp"]; da["saldo_o"] += a["imp_o"]; dn["saldo"] -= a["imp"]; dn["saldo_o"] -= a["imp_o"]
        a["doc"] = doc_nuevo; a["version"] = s.layout[mov]["version"]
        s.rectif.append(dict(mov=mov, de=doc_ant, a=doc_nuevo, importe=a["imp"], aprobo=usuario["nombre"], motivo=motivo))

    # ---- consultas ----
    def _lin(s, desde=None, hasta=None):
        for p in s.polizas:
            if (desde is None or p["fecha"] >= desde) and (hasta is None or p["fecha"] <= hasta):
                for l in p["lineas"]: yield p, l
    def saldo(s, pref, hasta=None, desde=None):
        return sum((l["d"] - l["h"] for _, l in s._lin(desde, hasta) if l["c"].startswith(pref)), D("0"))
    def movs(s, pref, desde, hasta):
        d = sum((l["d"] for _, l in s._lin(desde, hasta) if l["c"].startswith(pref)), D("0"))
        h = sum((l["h"] for _, l in s._lin(desde, hasta) if l["c"].startswith(pref)), D("0"))
        return d, h
    def balanza(s, per, nivel=3):
        ini, fin = per + "-01", per + "-31"; filas = {}
        for p in s.polizas:
            for l in p["lineas"]:
                k = l["c"] if nivel == 3 else l["c"][:6] if nivel == 2 else l["c"][:3]
                f = filas.setdefault(k, [D("0"), D("0"), D("0")])
                if p["fecha"] < ini or p["tipo"] == "apertura" and p["fecha"][:7] == per: f[0] += l["d"] - l["h"]
                elif p["fecha"] <= fin: f[1] += l["d"]; f[2] += l["h"]
        return [(k, v[0], v[1], v[2], v[0] + v[1] - v[2]) for k, v in sorted(filas.items())]
    def clase(s, clases, desde=None, hasta=None):
        return sum((l["d"] - l["h"] for _, l in s._lin(desde, hasta) if s.cuentas[l["c"]][1] in clases), D("0"))
    def resultado(s, desde=None, hasta=None): return -s.clase(("IN", "CO", "GA", "RF"), desde, hasta)
    def efectivo(s, hasta=None): return s.clase(("EF",), None, hasta)
    def flujo_directo(s, desde, hasta):
        r = {}
        for p, l in s._lin(desde, hasta):
            if s.cuentas[l["c"]][1] == "EF":
                t = l.get("fl") or p.get("flujo", "op"); r[t] = r.get(t, D("0")) + l["d"] - l["h"]
        return r
    def flujo_indirecto(s, desde, hasta):
        res = s.resultado(desde, hasta); fx = s.flujo_directo(desde, hasta).get("fx", D("0"))
        op = res - s.clase(("AC",), desde, hasta) - s.clase(("PA",), desde, hasta) - s.clase(("DA",), desde, hasta) - fx
        inv = -s.clase(("AF",), desde, hasta); fin = -s.clase(("PF", "CA"), desde, hasta)
        return dict(resultado=res, op=op, inv=inv, fin=fin, fx=fx, total=op + inv + fin + fx)
    def cartera(s, tipo):
        return [d for d in s.docs.values() if d["tipo"] == tipo]
    def control(s, tipo):
        """Σ saldos por documento contra la cuenta de control en el mayor, por subcuenta."""
        dif = {}
        for d in s.cartera(tipo): dif[d["cuenta"]] = dif.get(d["cuenta"], D("0")) + d["saldo"]
        sg = 1 if tipo == "CXC" else -1
        return all(sg * s.saldo(c) == v for c, v in dif.items()), sum(dif.values(), D("0"))

# ---- presentación ----
def t_polizas(lib, pols=None, nombres=True):
    h = ['<table class="lab pol"><thead><tr><th>Póliza</th><th>Fecha</th><th>Concepto</th><th>Cuenta</th><th class="r">Debe</th><th class="r">Haber</th></tr></thead><tbody>']
    for p in (pols or lib.polizas):
        n = len(p["lineas"])
        for i, l in enumerate(p["lineas"]):
            nom = lib.cuentas[l["c"]][0] if nombres else ""
            ex = f' <span class="dim">· {l["suc"]}</span>' if l.get("suc") else ""
            ex += f' <span class="dim">· {l["mon"]} {fm(l["orig"])} × {l["tc"]}</span>' if "orig" in l else ""
            pre = f'<td rowspan="{n}" class="pf">{p["folio"]}</td><td rowspan="{n}">{p["fecha"][8:]}/{p["fecha"][5:7]}</td><td rowspan="{n}">{p["concepto"]}</td>' if i == 0 else ""
            h.append(f'<tr{" class=g" if i == 0 else ""}>{pre}<td>{l["c"]} {nom}{ex}</td><td class="r">{fm(l["d"]) if l["d"] else ""}</td><td class="r">{fm(l["h"]) if l["h"] else ""}</td></tr>')
    td = sum(l["d"] for p in (pols or lib.polizas) for l in p["lineas"])
    h.append(f'<tr class="tot"><td colspan="4">Total</td><td class="r">{fm(td)}</td><td class="r">{fm(td)}</td></tr></tbody></table>')
    return "".join(h)

MAYOR = {"101": "Caja", "102": "Bancos", "105": "Clientes", "113": "IVA a favor", "115": "Inventarios", "118": "IVA acreditable pagado", "119": "IVA pendiente de pago",
         "156": "Equipo de cómputo", "171": "Depreciación acumulada", "173": "Pagos anticipados", "201": "Proveedores", "205": "Acreedores diversos", "206": "Anticipos de clientes",
         "208": "IVA trasladado cobrado", "209": "IVA trasladado no cobrado", "216": "Impuestos retenidos", "301": "Capital social", "304": "Resultados anteriores",
         "401": "Ingresos", "402": "Devoluciones y descuentos", "501": "Costo de ventas", "601": "Gastos generales", "701": "Pérdida cambiaria", "702": "Utilidad cambiaria"}

def t_balanza(lib, per, nivel=3):
    rows = lib.balanza(per, nivel)
    h = ['<table class="lab"><thead><tr><th>Cuenta</th><th class="r">Inicial</th><th class="r">Debe</th><th class="r">Haber</th><th class="r">Final</th></tr></thead><tbody>']
    T = [D("0")] * 6
    for k, i, d, a, f in rows:
        nom = MAYOR.get(k, "") if nivel == 1 else lib.cuentas[k][0] if k in lib.cuentas else next((v[0].split(" · ")[0] for c, v in sorted(lib.cuentas.items()) if c.startswith(k)), "")
        sal = lambda x: (fm(x) + " D") if x > 0 else (fm(-x) + " A") if x < 0 else "0.00"
        h.append(f'<tr><td>{k} {nom}</td><td class="r">{sal(i)}</td><td class="r">{fm(d)}</td><td class="r">{fm(a)}</td><td class="r">{sal(f)}</td></tr>')
        T[0] += max(i, 0); T[1] += max(-i, 0); T[2] += d; T[3] += a; T[4] += max(f, 0); T[5] += max(-f, 0)
    h.append(f'<tr class="tot"><td>Totales</td><td class="r">{fm(T[0])} = {fm(T[1])}</td><td class="r">{fm(T[2])}</td><td class="r">{fm(T[3])}</td><td class="r">{fm(T[4])} = {fm(T[5])}</td></tr></tbody></table>')
    return "".join(h), T

def t_docs(lib, tipo, titulo="Documento"):
    h = [f'<table class="lab"><thead><tr><th>{titulo}</th><th>Tercero</th><th class="r">Total</th><th class="r">Aplicado</th><th class="r">Saldo</th><th>Estado</th></tr></thead><tbody>']
    tot = D("0")
    for d in lib.cartera(tipo):
        mon = "" if d["moneda"] == "MXN" else f' <span class="dim">{d["moneda"]} {fm(d["saldo_o"])}</span>'
        est = "Pagada" if d["saldo_o"] == 0 else "Pendiente" if d["saldo_o"] == d["total_o"] else "Parcial"
        h.append(f'<tr><td class="pf">{d["folio"]}</td><td>{d["tercero"]}</td><td class="r">{fm(d["total"])}</td><td class="r">{fm(d["total"] - d["saldo"])}</td><td class="r"><b>{fm(d["saldo"])}</b>{mon}</td><td>{est}</td></tr>')
        tot += d["saldo"]
    h.append(f'<tr class="tot"><td colspan="4">Total = cuenta de control</td><td class="r">{fm(tot)}</td><td></td></tr></tbody></table>')
    return "".join(h)
