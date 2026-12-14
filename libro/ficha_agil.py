"""F14.6 · MA-04 · Ficha ágil: comparar la propuesta con la última validada del mismo RFC y regla y resaltar sólo lo distinto.

    comparar(prop) → dict(decision, plegar, anterior, iguales, distinto, aviso, ...)

Reglas (docs/fases/F14.md):
- Sólo N1–N3 y aplicaciones de layout. Lo igual se PLIEGA, no se oculta: sigue en la página dentro de `<details>` con su resumen
  a la vista, y la huella que se valida (`huella_vista`) es la de la propuesta completa, plegada o no (se vio el resumen).
- Se resalta lo distinto: cuenta, IVA, importe contra el layout y tercero nuevo (sin validada anterior no se pliega nada).
- Una ficha con marca de AG-05 o AG-09 nunca se pliega.
- La decisión del contador sobre el diseño (`ficha.agil`) manda: «pendiente» → ficha completa con aviso; «completa» → ficha
  completa; «plegada» → se pliega lo igual.
- La línea «por qué esta ficha es igual a las anteriores» es determinista: enumera las tres últimas pólizas iguales.

Sigue siendo una decisión por póliza con usuario, hora y huella; ningún atajo valida más de una.
"""
import re
from decimal import Decimal, InvalidOperation

from . import parametros, senales
from .models import Cuenta, Propuesta

NIVELES_AGILES = ("N1", "N2", "N3")
EVENTOS_LAYOUT = ("COBRO", "PAGO")
_VERSION = re.compile(r"\s*\bv\d+\b|\b\d+ de \d+\b")
AVISO_PENDIENTE = ("Ficha completa: el diseño de la ficha ágil es una decisión del contador que está pendiente "
                   "(«ficha.agil» en Parámetros).")


def _regla(regla_version):
    """La regla sin sus números de versión: «N1 · regla 12 v3 · provisión de compra v1» ≈ «N1 · regla 12 · provisión de compra»."""
    return " ".join(_VERSION.sub("", regla_version or "").split())


def tercero_de(prop):
    """El tercero de la propuesta: el del CFDI o el de la aplicación del layout."""
    if prop.documento_id is not None:
        return prop.documento.tercero_id if prop.documento else None
    ids = {a.get("tercero_id") for a in prop.contenido.get("aplicaciones") or [] if a.get("tercero_id")}
    return ids.pop() if len(ids) == 1 else None


def _dec(x):
    try:
        return Decimal(str(x or 0))
    except (InvalidOperation, ValueError):
        return Decimal("0")


def _firma(prop, iva):
    """Lo que se compara: cuentas por lado, proporción del IVA sobre el total y, en un layout, aplicado contra movimiento."""
    lineas = prop.contenido.get("lineas") or []
    cuentas = sorted({(l.get("cuenta") or "", "D" if _dec(l.get("debe")) else "H") for l in lineas})
    total = _dec(prop.total) or sum((_dec(l.get("debe")) for l in lineas), Decimal("0"))
    iva_importe = sum((_dec(l.get("debe")) + _dec(l.get("haber")) for l in lineas if l.get("cuenta") in iva), Decimal("0"))
    proporcion = (iva_importe / total).quantize(Decimal("0.0001")) if total else Decimal("0")
    aplicado = sum((_dec(a.get("importe")) for a in prop.contenido.get("aplicaciones") or []), Decimal("0"))
    return dict(cuentas=cuentas, iva=proporcion, aplicado=aplicado, total=total)


def elegible(prop):
    return prop.nivel in NIVELES_AGILES or prop.evento_tipo in EVENTOS_LAYOUT and (prop.regla_version or "").startswith("Layout")


def anteriores(prop, n=3):
    """Las últimas n validadas del mismo tercero, evento y regla (sin contar versiones)."""
    tercero = tercero_de(prop)
    if tercero is None:
        return []
    regla = _regla(prop.regla_version)
    q = Propuesta.objects.filter(estado="validada", evento_tipo=prop.evento_tipo).exclude(pk=prop.pk).select_related("poliza", "documento")
    if prop.documento_id is not None:
        q = q.filter(documento__tercero_id=tercero, documento__rol=prop.documento.rol)
    else:
        q = q.filter(documento__isnull=True, contenido__aplicaciones__contains=[{"tercero_id": tercero}])
    out = []
    for p in q.order_by("-decidida_en", "-id")[:50]:
        if _regla(p.regla_version) == regla:
            out.append(p)
            if len(out) >= n:
                break
    return out


def comparar(prop):
    decision = parametros.decision("ficha.agil", prop.fecha)
    base = dict(decision=decision, plegar=False, anterior=None, iguales=[], distinto=[], aviso="", marcada=False, plegado={})
    if decision == parametros.PENDIENTE:
        base["aviso"] = AVISO_PENDIENTE
    if not elegible(prop):
        return base
    previas = anteriores(prop)
    iva = set(Cuenta.objects.filter(nombre__icontains="IVA").values_list("codigo", flat=True))
    ahora = _firma(prop, iva)
    distinto = []
    if not previas:
        distinto.append(("tercero", "Tercero sin una póliza validada con esta regla: se revisa completa."))
    else:
        antes = _firma(previas[0], iva)
        if ahora["cuentas"] != antes["cuentas"]:
            nuevas = sorted({c for c, _ in ahora["cuentas"]} - {c for c, _ in antes["cuentas"]})
            distinto.append(("cuenta", "Cuentas distintas a la última validada" + (f": {', '.join(nuevas)}" if nuevas else ".")))
        if ahora["iva"] != antes["iva"]:
            distinto.append(("iva", f"El IVA pesa {ahora['iva'] * 100:.2f} % del total; en la anterior, {antes['iva'] * 100:.2f} %."))
        if prop.contenido.get("aplicaciones") and ahora["aplicado"] != ahora["total"]:
            distinto.append(("importe", f"El layout aplica {ahora['aplicado']:,.2f} de un movimiento de {ahora['total']:,.2f}."))
    marcada = senales.hay_marca(prop)
    plegar = decision == "plegada" and bool(previas) and not marcada
    seccion_igual = plegar and not any(k in ("cuenta", "iva") for k, _ in distinto)
    return dict(base, plegar=plegar, anterior=previas[0] if previas else None, iguales=previas, distinto=distinto, marcada=marcada,
                plegado=dict(asiento=seccion_igual, clasificacion=seccion_igual, efecto=plegar))
