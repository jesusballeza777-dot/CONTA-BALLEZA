"""F10 · Contabilidad electrónica (biblia §3.1 N-10 · M14 · V-08): los XML del Anexo 24 en su versión 1.3.

Cinco documentos: catálogo de cuentas con código agrupador, balanza de comprobación (normal o complementaria) y, a
requerimiento, pólizas del periodo, auxiliar de cuentas y auxiliar de folios. Cada uno se arma del libro, se valida contra
el XSD y se cuadra contra la balanza antes de darse por bueno (V-08). Aquí sólo se construye y se valida: quién lo genera,
dónde queda y su acuse lo lleva `libro.envios`.

Los XSD viven en `libro/esquemas_sat/` con su manifiesto de huellas. Son copia de los que publica el SAT; el fiscalista
coteja la huella contra la versión oficial y se revisan al publicarse la RMF 2027. El archivo sale sin sello: la e.firma
no se custodia (DEC-03); la persona que presenta firma en el portal del SAT.

Sólo lectura: ningún XML se escribe en el diario y ninguna función llama a `contabilizar()`.
"""
import hashlib
import json
import re
import uuid as uuid_
from decimal import ROUND_HALF_UP, Decimal
from functools import lru_cache
from pathlib import Path

from lxml import etree

from . import consultas
from .models import Aplicacion, Cuenta, DocumentoCartera, DocumentoFiscal, EventoEconomico, Poliza, PolizaLinea

CERO = Decimal("0.00")
RAIZ = Path(__file__).resolve().parent / "esquemas_sat"
VERSION = "1.3"
ESQUEMA = "Anexo 24 · contabilidad electrónica 1.3"
BASE_NS = "http://www.sat.gob.mx/esquemas/ContabilidadE/1_3/"
XSI = "http://www.w3.org/2001/XMLSchema-instance"

# clase → nombre, sufijo del archivo (RFC + AAAA + MM + sufijo), XSD, prefijo y elemento raíz.
DOCUMENTOS = {
    "catalogo": dict(nombre="Catálogo de cuentas", sufijo="CT", xsd="CatalogoCuentas/CatalogoCuentas_1_3.xsd", prefijo="catalogocuentas", raiz="Catalogo"),
    "balanza": dict(nombre="Balanza de comprobación", sufijo="B", xsd="BalanzaComprobacion/BalanzaComprobacion_1_3.xsd", prefijo="BCE", raiz="Balanza"),
    "polizas": dict(nombre="Pólizas del periodo", sufijo="PL", xsd="PolizasPeriodo/PolizasPeriodo_1_3.xsd", prefijo="PLZ", raiz="Polizas"),
    "auxiliar_cuentas": dict(nombre="Auxiliar de cuentas", sufijo="XC", xsd="AuxiliarCtas/AuxiliarCtas_1_3.xsd", prefijo="AuxiliarCtas", raiz="AuxiliarCtas"),
    "auxiliar_folios": dict(nombre="Auxiliar de folios", sufijo="XF", xsd="AuxiliarFolios/AuxiliarFolios_1_3.xsd", prefijo="RepAux", raiz="RepAuxFol"),
}
A_REQUERIMIENTO = ("polizas", "auxiliar_cuentas", "auxiliar_folios")
SOLICITUDES = {"AF": "Acto de fiscalización", "FC": "Fiscalización compulsa", "DE": "Devolución", "CO": "Compensación"}


class ErrorEsquema(ValueError):
    """El XML no pasó la validación contra el XSD o el esquema guardado no es el del manifiesto."""

    def __init__(self, errores):
        self.errores = list(errores)
        super().__init__("; ".join(self.errores[:3]))


_NO_XML = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")


def _x(texto):
    """Texto libre (concepto, nombre de cuenta) sin los caracteres que XML 1.0 no admite: un carácter de control pegado
    desde un PDF no tumba la generación ni llega al archivo."""
    return _NO_XML.sub(" ", str(texto or ""))


def _s(x):
    return f"{Decimal(x).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP) + 0:.2f}"


def _ns(clase):
    return BASE_NS + DOCUMENTOS[clase]["xsd"].split("/")[0]


# ══════════════════════════════════════════════════════════════════════════════ Esquemas con huella
@lru_cache(maxsize=1)
def manifiesto():
    return json.loads((RAIZ / "MANIFIESTO.json").read_text(encoding="utf-8"))


def esquemas():
    """Cada XSD guardado con su huella de hoy y la del manifiesto: si alguien lo tocó, se ve y no se valida con él."""
    out = []
    for a in manifiesto()["archivos"]:
        ruta = RAIZ / "ContabilidadE" / "1_3" / a["archivo"]
        hoy = hashlib.sha256(ruta.read_bytes()).hexdigest() if ruta.exists() else ""
        out.append(dict(a, hoy=hoy, integro=hoy == a["sha256"]))
    return out


def huella_esquema(clase):
    """Huella del XSD con que se valida esa clase de documento (la que el fiscalista coteja contra la oficial)."""
    archivo = DOCUMENTOS[clase]["xsd"]
    e = next((x for x in esquemas() if x["archivo"] == archivo), None)
    if e is None or not e["integro"] or not all(x["integro"] for x in esquemas()):
        raise ErrorEsquema([f"El esquema {archivo} no es el del manifiesto: no se valida con un XSD alterado."])
    return e["sha256"]


@lru_cache(maxsize=None)
def _xsd(clase):
    parser = etree.XMLParser(resolve_entities=False, no_network=True)
    return etree.XMLSchema(etree.parse(str(RAIZ / "ContabilidadE" / "1_3" / DOCUMENTOS[clase]["xsd"]), parser))


def validar(clase, xml):
    """Errores de esquema del XML (lista vacía = válido contra el XSD 1.3 del Anexo 24)."""
    huella_esquema(clase)
    try:
        doc = etree.fromstring(xml, etree.XMLParser(resolve_entities=False, no_network=True))
    except etree.XMLSyntaxError as e:
        return [f"XML mal formado: {e}"]
    xsd = _xsd(clase)
    if xsd.validate(doc):
        return []
    return [f"línea {e.line}: {e.message}" for e in xsd.error_log]


def _raiz(clase, rfc, periodo, **extra):
    d = DOCUMENTOS[clase]
    ns = _ns(clase)
    raiz = etree.Element(f"{{{ns}}}{d['raiz']}", nsmap={d["prefijo"]: ns, "xsi": XSI})
    raiz.set(f"{{{XSI}}}schemaLocation", f"{ns} {BASE_NS}{d['xsd']}")
    raiz.set("Version", VERSION)
    raiz.set("RFC", rfc)
    raiz.set("Mes", periodo[5:7])
    raiz.set("Anio", periodo[:4])
    for k, v in extra.items():
        if v not in (None, ""):
            raiz.set(k, str(v))
    return raiz, ns


def _bytes(raiz):
    return etree.tostring(raiz, xml_declaration=True, encoding="UTF-8", pretty_print=True)


def nombre_archivo(clase, rfc, periodo, tipo_envio=None):
    """RFC + ejercicio + mes + clave del documento (CT, BN, BC, PL, XC, XF), como lo pide el Anexo 24."""
    sufijo = DOCUMENTOS[clase]["sufijo"] + ((tipo_envio or "N") if clase == "balanza" else "")
    return f"{rfc}{periodo[:4]}{periodo[5:7]}{sufijo}.xml"


def _solicitud(solicitud):
    """TipoSolicitud con su número de orden (AF, FC) o de trámite (DE, CO)."""
    tipo = (solicitud or {}).get("tipo", "")
    out = dict(TipoSolicitud=tipo)
    if tipo in ("AF", "FC"):
        out["NumOrden"] = solicitud.get("numero", "")
    else:
        out["NumTramite"] = solicitud.get("numero", "")
    return out


def _natural(importe, naturaleza):
    """El saldo se expresa conforme a la naturaleza de la cuenta: negativo = saldo de naturaleza inversa."""
    return importe if naturaleza == "deudora" else -importe


# ══════════════════════════════════════════════════════════════════════════════ F10.1 · Catálogo de cuentas
def cuentas_del_catalogo(fin):
    """Las cuentas que van al catálogo: las activas y las inactivas que tienen movimientos hasta el fin del periodo."""
    con_mov = set(PolizaLinea.objects.filter(poliza__fecha_economica__lte=fin).values_list("cuenta_id", flat=True).distinct())
    cuentas = list(Cuenta.objects.all().order_by("codigo"))
    usadas = set(con_mov)
    por_codigo = {c.codigo: c for c in cuentas}
    for codigo in con_mov:                                   # los ancestros de una cuenta con movimientos también van
        c = por_codigo.get(codigo)
        while c is not None and c.padre_id:
            usadas.add(c.padre_id)
            c = por_codigo.get(c.padre_id)
    return [c for c in cuentas if c.estado == "activa" or c.codigo in usadas]


def xml_catalogo(rfc, periodo):
    _, fin = consultas.limites(periodo)
    raiz, ns = _raiz("catalogo", rfc, periodo)
    cuentas = cuentas_del_catalogo(fin)
    for c in cuentas:
        e = etree.SubElement(raiz, f"{{{ns}}}Ctas")
        e.set("CodAgrup", c.agrupador_sat)
        e.set("NumCta", c.codigo)
        e.set("Desc", _x(c.nombre)[:400])
        if c.padre_id:
            e.set("SubCtaDe", c.padre_id)
        e.set("Nivel", str(c.nivel))
        e.set("Natur", "D" if c.naturaleza == "deudora" else "A")
    return _bytes(raiz), dict(cuentas=len(cuentas), afectables=sum(1 for c in cuentas if c.afectable),
                              codigos=[c.codigo for c in cuentas])


# ══════════════════════════════════════════════════════════════════════════════ F10.1 · Balanza de comprobación
def renglones_balanza(congelada):
    """De la balanza congelada del cierre (cuentas de detalle) a los renglones del XML: cada cuenta y sus acumulativas."""
    cuentas = {c.codigo: c for c in Cuenta.objects.all()}
    acum = {}
    for codigo, inicial, debe, haber, final in congelada["renglones"]:
        valores = [Decimal(inicial), Decimal(debe), Decimal(haber), Decimal(final)]
        clave, vistos = codigo, set()
        while clave and clave not in vistos:
            vistos.add(clave)
            a = acum.setdefault(clave, [CERO, CERO, CERO, CERO, False])
            for i in range(4):
                a[i] += valores[i]
            a[4] = a[4] or clave == codigo
            c = cuentas.get(clave)
            clave = c.padre_id if c is not None else None
    out = []
    for codigo in sorted(acum):
        inicial, debe, haber, final, hoja = acum[codigo]
        c = cuentas.get(codigo)
        nat = c.naturaleza if c is not None else "deudora"
        out.append(dict(cuenta=codigo, nivel=c.nivel if c is not None else 3, hoja=hoja, naturaleza=nat, inicial=inicial, debe=debe, haber=haber,
                        final=final, saldo_ini=_natural(inicial, nat), saldo_fin=_natural(final, nat), en_catalogo=c is not None))
    return out


def xml_balanza(rfc, periodo, congelada, tipo_envio="N", fecha_modificacion=None):
    """Balanza XML desde la balanza congelada del cierre. Complementaria (C) lleva la fecha de la última modificación."""
    raiz, ns = _raiz("balanza", rfc, periodo, TipoEnvio=tipo_envio,
                     FechaModBal=fecha_modificacion.isoformat() if tipo_envio == "C" and fecha_modificacion else None)
    renglones = renglones_balanza(congelada)
    for r in renglones:
        e = etree.SubElement(raiz, f"{{{ns}}}Ctas")
        e.set("NumCta", r["cuenta"])
        e.set("SaldoIni", _s(r["saldo_ini"]))
        e.set("Debe", _s(r["debe"]))
        e.set("Haber", _s(r["haber"]))
        e.set("SaldoFin", _s(r["saldo_fin"]))
    return _bytes(raiz), dict(cuentas=len(renglones), hojas=sum(1 for r in renglones if r["hoja"]))


def cuadre_balanza(xml, congelada, codigos_catalogo=None):
    """V-08 · El XML de la balanza dice lo mismo que la balanza congelada del cierre. Lee el XML ya escrito, no lo que se
    quiso escribir. Devuelve la lista de comprobaciones (texto, xml, libro, cuadra)."""
    doc = etree.fromstring(xml, etree.XMLParser(resolve_entities=False, no_network=True))
    cuentas = {c.codigo: c for c in Cuenta.objects.all()}
    en_xml = {}
    for e in doc:
        en_xml[e.get("NumCta")] = tuple(Decimal(e.get(k)) for k in ("SaldoIni", "Debe", "Haber", "SaldoFin"))
    hojas = {r[0]: r for r in congelada["renglones"]}
    difieren = []
    for codigo, (_, inicial, debe, haber, final) in hojas.items():
        nat = cuentas[codigo].naturaleza if codigo in cuentas else "deudora"
        esperado = (_natural(Decimal(inicial), nat), Decimal(debe), Decimal(haber), _natural(Decimal(final), nat))
        if en_xml.get(codigo) != esperado:
            difieren.append(codigo)
    debe = sum((v[1] for k, v in en_xml.items() if k in hojas), CERO)
    haber = sum((v[2] for k, v in en_xml.items() if k in hojas), CERO)
    deudor = sum((max(Decimal(r[4]), CERO) for r in hojas.values()), CERO)
    acreedor = sum((max(-Decimal(r[4]), CERO) for r in hojas.values()), CERO)
    nivel1 = [k for k in en_xml if k in cuentas and cuentas[k].nivel == 1]
    debe1, haber1 = sum((en_xml[k][1] for k in nivel1), CERO), sum((en_xml[k][2] for k in nivel1), CERO)
    out = [
        dict(texto="Cargos del XML (cuentas de detalle) = cargos de la balanza del cierre", xml=_s(debe), libro=congelada["debe"],
             cuadra=debe == Decimal(congelada["debe"])),
        dict(texto="Abonos del XML (cuentas de detalle) = abonos de la balanza del cierre", xml=_s(haber), libro=congelada["haber"],
             cuadra=haber == Decimal(congelada["haber"])),
        dict(texto="Cargos = abonos en el XML", xml=_s(debe), libro=_s(haber), cuadra=debe == haber),
        dict(texto="Saldos finales deudores = acreedores", xml=_s(deudor), libro=_s(acreedor),
             cuadra=deudor == acreedor and deudor == Decimal(congelada["final_d"]) and acreedor == Decimal(congelada["final_a"])),
        dict(texto="Cuentas de mayor (nivel 1) = suma de sus cuentas de detalle", xml=f"{_s(debe1)} · {_s(haber1)}", libro=f"{_s(debe)} · {_s(haber)}",
             cuadra=debe1 == debe and haber1 == haber),
        dict(texto="Cada cuenta de detalle con el mismo saldo inicial, cargos, abonos y saldo final", xml=str(len(hojas) - len(difieren)),
             libro=str(len(hojas)), cuadra=not difieren, detalle=", ".join(difieren[:8])),
    ]
    if codigos_catalogo is not None:
        fuera = sorted(set(en_xml) - set(codigos_catalogo))
        out.append(dict(texto="Toda cuenta de la balanza está en el catálogo de cuentas", xml=str(len(en_xml) - len(fuera)), libro=str(len(en_xml)),
                        cuadra=not fuera, detalle=", ".join(fuera[:8])))
    return out


# ══════════════════════════════════════════════════════════════════════════════ F10.2 · Pólizas y auxiliares a requerimiento
def _polizas(periodo):
    """Las pólizas que forman los movimientos del periodo en la balanza: por fecha económica, sin la apertura."""
    ini, fin = consultas.limites(periodo)
    return list(Poliza.objects.filter(fecha_economica__range=(ini, fin)).exclude(tipo="apertura").order_by("fecha_economica", "id"))


def _identificador(p, periodo):
    return p.folio if str(p.ejercicio) == periodo[:4] else f"{p.ejercicio}/{p.folio}"


def comprobantes(polizas):
    """{póliza: [comprobante]} · los CFDI que respaldan cada póliza: el de su evento, el de sus documentos de cartera y el de
    sus aplicaciones (el documento que se cobra o paga y su REP). Sin CFDI registrado, se toma lo que dice la cartera."""
    ids = [p.id for p in polizas]
    por, vistos = {i: [] for i in ids}, set()

    def agrega(pid, uuid, tercero_id=None, respaldo=None):
        if uuid and (pid, str(uuid)) not in vistos:
            vistos.add((pid, str(uuid)))
            por[pid].append(dict(uuid=str(uuid), tercero_id=tercero_id, respaldo=respaldo))

    for ev in EventoEconomico.objects.filter(poliza_id__in=ids):
        try:
            agrega(ev.poliza_id, uuid_.UUID(str(ev.origen)))
        except (ValueError, AttributeError, TypeError):
            pass
    for d in DocumentoCartera.objects.filter(poliza_id__in=ids).select_related("tercero").order_by("id"):
        agrega(d.poliza_id, d.uuid_cfdi, d.tercero_id, d)
    for a in Aplicacion.objects.filter(poliza_id__in=ids).select_related("documento", "documento__tercero").order_by("id"):
        agrega(a.poliza_id, a.documento.uuid_cfdi, a.documento.tercero_id, a.documento)
        agrega(a.poliza_id, a.uuid_cfdi, a.documento.tercero_id, None)
    todos = {c["uuid"] for cs in por.values() for c in cs}
    cfdi = {str(d.uuid): d for d in DocumentoFiscal.objects.filter(uuid__in=todos).order_by("id")}
    for cs in por.values():
        for c in cs:
            d, r = cfdi.get(c["uuid"]), c.pop("respaldo")
            if d is not None:
                c.update(rfc=d.contraparte_rfc, total=d.total, moneda=d.moneda, tipo_cambio=d.tipo_cambio, tercero_id=c["tercero_id"] or d.tercero_id)
            elif r is not None:
                c.update(rfc=r.tercero.rfc, total=r.total_original if r.total_original is not None else r.total, moneda=r.moneda, tipo_cambio=None)
            else:
                c.update(rfc=None, total=None, moneda="MXN", tipo_cambio=None)
    return {pid: [c for c in cs if c["rfc"] and c["total"] is not None] for pid, cs in por.items()}


def _comprobante(padre, etiqueta, c):
    e = etree.SubElement(padre, etiqueta)
    e.set("UUID_CFDI", c["uuid"].upper())
    e.set("RFC", c["rfc"])
    e.set("MontoTotal", _s(c["total"]))
    if c["moneda"] and c["moneda"] != "MXN":
        e.set("Moneda", c["moneda"])
        if c["tipo_cambio"]:
            e.set("TipCamb", str(Decimal(c["tipo_cambio"]).quantize(Decimal("0.00001"), rounding=ROUND_HALF_UP)))
    return e


def xml_polizas(rfc, periodo, solicitud):
    raiz, ns = _raiz("polizas", rfc, periodo, **_solicitud(solicitud))
    polizas = _polizas(periodo)
    lineas = {}
    for l in PolizaLinea.objects.filter(poliza_id__in=[p.id for p in polizas]).select_related("cuenta").order_by("poliza_id", "renglon"):
        lineas.setdefault(l.poliza_id, []).append(l)
    comp = comprobantes(polizas)
    debe = haber = CERO
    n_comp = 0
    for p in polizas:
        e = etree.SubElement(raiz, f"{{{ns}}}Poliza")
        e.set("NumUnIdenPol", _identificador(p, periodo))
        e.set("Fecha", p.fecha_economica.isoformat())
        e.set("Concepto", (_x(p.concepto).strip() or f"Póliza {p.folio}")[:300])
        propias = lineas.get(p.id, [])
        pendientes = list(comp.get(p.id, []))
        nodos = []
        for l in propias:
            t = etree.SubElement(e, f"{{{ns}}}Transaccion")
            t.set("NumCta", l.cuenta_id)
            t.set("DesCta", _x(l.cuenta.nombre)[:100])
            t.set("Concepto", (_x(l.concepto).strip() or _x(p.concepto).strip() or f"Póliza {p.folio}")[:200])
            t.set("Debe", _s(l.debe))
            t.set("Haber", _s(l.haber))
            nodos.append((l, t))
            debe += l.debe
            haber += l.haber
        for c in pendientes:                                  # el comprobante va en la transacción de su tercero; si no, en la primera
            destino = next((t for l, t in nodos if c["tercero_id"] and l.tercero_id == c["tercero_id"]), nodos[0][1] if nodos else None)
            if destino is not None:
                _comprobante(destino, f"{{{ns}}}CompNal", c)
                n_comp += 1
    return _bytes(raiz), dict(polizas=len(polizas), debe=_s(debe), haber=_s(haber), comprobantes=n_comp)


def xml_auxiliar_cuentas(rfc, periodo, solicitud):
    ini, fin = consultas.limites(periodo)
    raiz, ns = _raiz("auxiliar_cuentas", rfc, periodo, **_solicitud(solicitud))
    bal = {r.codigo: r for r in consultas.balanza(periodo).renglones}
    polizas = {p.id: p for p in _polizas(periodo)}
    por_cuenta = {}
    for l in PolizaLinea.objects.filter(poliza_id__in=list(polizas)).select_related("cuenta").order_by("cuenta_id", "poliza__fecha_economica", "poliza_id", "renglon"):
        por_cuenta.setdefault(l.cuenta_id, []).append(l)
    debe = haber = CERO
    for codigo in sorted(por_cuenta):
        lineas = por_cuenta[codigo]
        c, r = lineas[0].cuenta, bal.get(codigo)
        inicial = r.inicial if r is not None else CERO
        final = r.final if r is not None else CERO
        e = etree.SubElement(raiz, f"{{{ns}}}Cuenta")
        e.set("NumCta", codigo)
        e.set("DesCta", _x(c.nombre)[:100])
        e.set("SaldoIni", _s(_natural(inicial, c.naturaleza)))
        e.set("SaldoFin", _s(_natural(final, c.naturaleza)))
        for l in lineas:
            p = polizas[l.poliza_id]
            d = etree.SubElement(e, f"{{{ns}}}DetalleAux")
            d.set("Fecha", p.fecha_economica.isoformat())
            d.set("NumUnIdenPol", _identificador(p, periodo))
            d.set("Concepto", (_x(l.concepto).strip() or _x(p.concepto).strip() or f"Póliza {p.folio}")[:200])
            d.set("Debe", _s(l.debe))
            d.set("Haber", _s(l.haber))
            debe += l.debe
            haber += l.haber
    return _bytes(raiz), dict(cuentas=len(por_cuenta), debe=_s(debe), haber=_s(haber))


def xml_auxiliar_folios(rfc, periodo, solicitud):
    raiz, ns = _raiz("auxiliar_folios", rfc, periodo, **_solicitud(solicitud))
    polizas = _polizas(periodo)
    comp = comprobantes(polizas)
    n_pol = n_comp = 0
    for p in polizas:
        propios = comp.get(p.id, [])
        if not propios:
            continue
        e = etree.SubElement(raiz, f"{{{ns}}}DetAuxFol")
        e.set("NumUnIdenPol", _identificador(p, periodo))
        e.set("Fecha", p.fecha_economica.isoformat())
        n_pol += 1
        for c in propios:
            x = etree.SubElement(e, f"{{{ns}}}ComprNal")
            x.set("UUID_CFDI", c["uuid"].upper())
            x.set("MontoTotal", _s(c["total"]))
            x.set("RFC", c["rfc"])
            if c["moneda"] and c["moneda"] != "MXN":
                x.set("Moneda", c["moneda"])
                if c["tipo_cambio"]:
                    x.set("TipCamb", str(Decimal(c["tipo_cambio"]).quantize(Decimal("0.00001"), rounding=ROUND_HALF_UP)))
            n_comp += 1
    return _bytes(raiz), dict(polizas=n_pol, comprobantes=n_comp, sin_comprobante=len(polizas) - n_pol)


def cuadre_movimientos(resumen, periodo):
    """Los cargos y abonos de las pólizas (o del auxiliar) del XML son los movimientos de la balanza del periodo."""
    b = consultas.balanza(periodo)
    return [dict(texto="Cargos del XML = cargos de la balanza del periodo", xml=resumen["debe"], libro=_s(b.debe), cuadra=Decimal(resumen["debe"]) == b.debe),
            dict(texto="Abonos del XML = abonos de la balanza del periodo", xml=resumen["haber"], libro=_s(b.haber), cuadra=Decimal(resumen["haber"]) == b.haber)]
