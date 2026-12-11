"""Datos sintéticos (CLAUDE.md): generador de CFDI 4.0 de prueba para fixtures, pruebas y demostraciones.

Los comprobantes que produce NO están timbrados: sello, certificado y PAC son textos de relleno. Sirven para
probar la ingesta con cifras exactas. Nunca se usa con datos de un cliente real.
"""
import uuid as uuidlib
from decimal import ROUND_HALF_UP, Decimal
from xml.sax.saxutils import quoteattr

CENT = Decimal("0.01")
NS = ('xmlns:cfdi="http://www.sat.gob.mx/cfd/4" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" '
      'xsi:schemaLocation="http://www.sat.gob.mx/cfd/4 http://www.sat.gob.mx/sitio_internet/cfd/4/cfdv40.xsd"')
NS_PAGOS = 'xmlns:pago20="http://www.sat.gob.mx/Pagos20"'
NS_TFD = 'xmlns:tfd="http://www.sat.gob.mx/TimbreFiscalDigital"'

# Terceros sintéticos del caso MX-01 (la biblia sólo da sus nombres).
OPERADORA_SASB = ("OSA190312AB1", "OPERADORA SASB")
SERVICIOS_REGIO = ("SRE170605KL9", "SERVICIOS REGIO")
NOMBRES = {"SNO2001019X1": "SERVICIOS NORTE", "MIC180522AB3": "MANTENIMIENTO INDUSTRIAL CUMBRES",
           "RCN1905153K7": "REFACCIONES DEL CENTRO NORTE", "TEC2103087Q2": "TECNOLOGIA REGIA"}


def uuid_sintetico(nombre):
    """UUID estable a partir de un nombre: el mismo caso produce siempre el mismo comprobante."""
    return uuidlib.uuid5(uuidlib.NAMESPACE_URL, f"sintetico:{nombre}")


def _d(x):
    return Decimal(str(x))


def _m(x):
    return f"{_d(x).quantize(CENT, ROUND_HALF_UP):.2f}"


def _a(**atributos):
    return " ".join(f"{k}={quoteattr(str(v))}" for k, v in atributos.items() if v is not None)


def concepto(descripcion, importe, tasa="0.160000", clave="80101500", iva=None, descuento=0, ret_isr=None, ret_iva=None, unidad="E48"):
    """Un concepto. `tasa`: "0.160000", "0.000000", "exento" o None (no objeto de impuesto). `iva`: importe exacto si se indica."""
    return dict(descripcion=descripcion, importe=_d(importe), tasa=tasa, clave=clave, iva=None if iva is None else _d(iva),
                descuento=_d(descuento), ret_isr=None if ret_isr is None else _d(ret_isr), ret_iva=None if ret_iva is None else _d(ret_iva),
                unidad=unidad)


def xml_cfdi(*, uuid, emisor, receptor, fecha, conceptos=(), serie="", folio="", tipo="I", metodo="PPD", forma="99", uso="G03",
             moneda="MXN", tipo_cambio=None, relacionados=(), pagos=(), version="4.0", lugar="64000"):
    """XML de un CFDI 4.0 sintético. `emisor` y `receptor`: (RFC, nombre). `fecha`: «AAAA-MM-DDTHH:MM:SS».

    relacionados: [(clave TipoRelacion, uuid), …].  pagos: [dict(fecha, monto, forma, documentos=[dict(uuid, serie, folio,
    parcialidad, saldo_anterior, pagado, saldo_insoluto)])] — sólo para tipo «P» (complemento de pagos 2.0).
    """
    lineas, tras, rets = [], {}, {}
    subtotal = descuento = Decimal("0")
    for c in conceptos:
        base = c["importe"] - c["descuento"]
        subtotal += c["importe"]
        descuento += c["descuento"]
        imp = []
        if c["tasa"] == "exento":
            imp.append(f'<cfdi:Traslados><cfdi:Traslado {_a(Base=_m(base), Impuesto="002", TipoFactor="Exento")}/></cfdi:Traslados>')
            tras.setdefault(("002", "Exento", None), [Decimal("0"), Decimal("0")])[0] += base
        elif c["tasa"] is not None:
            iva = c["iva"] if c["iva"] is not None else (base * _d(c["tasa"])).quantize(CENT, ROUND_HALF_UP)
            imp.append(f'<cfdi:Traslados><cfdi:Traslado {_a(Base=_m(base), Impuesto="002", TipoFactor="Tasa", TasaOCuota=c["tasa"], Importe=_m(iva))}/></cfdi:Traslados>')
            t = tras.setdefault(("002", "Tasa", c["tasa"]), [Decimal("0"), Decimal("0")])
            t[0] += base
            t[1] += iva
        ret = []
        for clave_imp, importe in (("001", c["ret_isr"]), ("002", c["ret_iva"])):
            if importe:
                tasa = (importe / base).quantize(Decimal("0.000001"), ROUND_HALF_UP)
                ret.append(f'<cfdi:Retencion {_a(Base=_m(base), Impuesto=clave_imp, TipoFactor="Tasa", TasaOCuota=f"{tasa:.6f}", Importe=_m(importe))}/>')
                rets[clave_imp] = rets.get(clave_imp, Decimal("0")) + importe
        if ret:
            imp.append("<cfdi:Retenciones>" + "".join(ret) + "</cfdi:Retenciones>")
        objeto = "01" if c["tasa"] is None and not ret else "02"
        atr = _a(ClaveProdServ=c["clave"], Cantidad="1", ClaveUnidad=c["unidad"], Descripcion=c["descripcion"], ValorUnitario=_m(c["importe"]),
                 Importe=_m(c["importe"]), Descuento=_m(c["descuento"]) if c["descuento"] else None, ObjetoImp=objeto)
        lineas.append(f"    <cfdi:Concepto {atr}>" + (f"<cfdi:Impuestos>{''.join(imp)}</cfdi:Impuestos>" if imp else "") + "</cfdi:Concepto>")

    total_tras = sum((v[1] for v in tras.values()), Decimal("0"))
    total_ret = sum(rets.values(), Decimal("0"))
    es_pago = tipo == "P"
    if es_pago:
        moneda, metodo, forma, uso = "XXX", None, None, "CP01"
        lineas = ['    <cfdi:Concepto ' + _a(ClaveProdServ="84111506", Cantidad="1", ClaveUnidad="ACT", Descripcion="Pago", ValorUnitario="0",
                                             Importe="0", ObjetoImp="01") + "/>"]
    total = subtotal - descuento + total_tras - total_ret
    cab = _a(Version=version, Serie=serie or None, Folio=folio or None, Fecha=fecha, Sello="SINTETICO", FormaPago=forma,
             NoCertificado="00000000000000000000", Certificado="SINTETICO", SubTotal="0" if es_pago else _m(subtotal),
             Descuento=_m(descuento) if descuento else None, Moneda=moneda, TipoCambio=tipo_cambio,
             Total="0" if es_pago else _m(total), TipoDeComprobante=tipo, Exportacion="01", MetodoPago=metodo, LugarExpedicion=lugar)
    x = ['<?xml version="1.0" encoding="UTF-8"?>', f"<cfdi:Comprobante {NS}{' ' + NS_PAGOS if es_pago else ''} {cab}>"]
    por_tipo = {}
    for clave_rel, u in relacionados:
        por_tipo.setdefault(clave_rel, []).append(u)
    for clave_rel, uuids in por_tipo.items():
        x.append(f'  <cfdi:CfdiRelacionados TipoRelacion="{clave_rel}">' + "".join(f'<cfdi:CfdiRelacionado UUID="{u}"/>' for u in uuids)
                 + "</cfdi:CfdiRelacionados>")
    x.append("  <cfdi:Emisor " + _a(Rfc=emisor[0], Nombre=emisor[1], RegimenFiscal="601") + "/>")
    x.append("  <cfdi:Receptor " + _a(Rfc=receptor[0], Nombre=receptor[1], DomicilioFiscalReceptor=lugar, RegimenFiscalReceptor="601", UsoCFDI=uso) + "/>")
    x.append("  <cfdi:Conceptos>")
    x.extend(lineas)
    x.append("  </cfdi:Conceptos>")
    if not es_pago and (tras or rets):
        x.append("  <cfdi:Impuestos " + _a(TotalImpuestosRetenidos=_m(total_ret) if rets else None,
                                           TotalImpuestosTrasladados=_m(total_tras) if any(k[1] == "Tasa" for k in tras) else None) + ">")
        if rets:
            x.append("    <cfdi:Retenciones>" + "".join(f'<cfdi:Retencion {_a(Impuesto=k, Importe=_m(v))}/>' for k, v in sorted(rets.items()))
                     + "</cfdi:Retenciones>")
        if tras:
            x.append("    <cfdi:Traslados>" + "".join(
                "<cfdi:Traslado " + _a(Base=_m(v[0]), Impuesto=k[0], TipoFactor=k[1], TasaOCuota=k[2], Importe=_m(v[1]) if k[1] == "Tasa" else None) + "/>"
                for k, v in sorted(tras.items(), key=lambda kv: str(kv[0]))) + "</cfdi:Traslados>")
        x.append("  </cfdi:Impuestos>")
    x.append("  <cfdi:Complemento>")
    if es_pago:
        monto = sum((_d(p["monto"]) for p in pagos), Decimal("0"))
        x.append('    <pago20:Pagos Version="2.0">')
        x.append("      <pago20:Totales " + _a(MontoTotalPagos=_m(monto)) + "/>")
        for p in pagos:
            x.append("      <pago20:Pago " + _a(FechaPago=p["fecha"], FormaDePagoP=p.get("forma", "03"), MonedaP="MXN", TipoCambioP="1", Monto=_m(p["monto"])) + ">")
            for d in p["documentos"]:
                x.append("        <pago20:DoctoRelacionado " + _a(
                    IdDocumento=d["uuid"], Serie=d.get("serie"), Folio=d.get("folio"), MonedaDR="MXN", EquivalenciaDR="1",
                    NumParcialidad=d.get("parcialidad", 1), ImpSaldoAnt=_m(d["saldo_anterior"]), ImpPagado=_m(d["pagado"]),
                    ImpSaldoInsoluto=_m(d["saldo_insoluto"]), ObjetoImpDR="02") + "/>")
            x.append("      </pago20:Pago>")
        x.append("    </pago20:Pagos>")
    x.append(f"    <tfd:TimbreFiscalDigital {NS_TFD} " + _a(Version="1.1", UUID=str(uuid), FechaTimbrado=fecha[:17] + "59" if fecha[17:] != "59" else fecha,
                                                              RfcProvCertif="AAA010101AAA", SelloCFD="SINTETICO", NoCertificadoSAT="00000000000000000000",
                                                              SelloSAT="SINTETICO") + "/>")
    x.append("  </cfdi:Complemento>")
    x.append("</cfdi:Comprobante>")
    return ("\n".join(x) + "\n").encode("utf8")


def v001():
    """casos/MX-01/V-001.xml: la venta de la demostración vertical F01V (biblia §15.2)."""
    return xml_cfdi(uuid=uuid_sintetico("MX-01/V-001"), emisor=("SNO2001019X1", NOMBRES["SNO2001019X1"]), receptor=OPERADORA_SASB,
                    fecha="2026-12-02T10:15:00", serie="V", folio="001", metodo="PPD", forma="99", uso="G03",
                    conceptos=[concepto("Servicio de mantenimiento, diciembre de 2026", "10344.83")])


# ════════════════════════════════════════════════════════════════════ F02 · ZIP, metadatos del SAT y GEN-VOL
def zip_de(archivos):
    """ZIP determinista (mismo contenido → misma huella) con [(nombre, bytes), …] en ese orden."""
    import io
    import zipfile
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for nombre, contenido in archivos:
            info = zipfile.ZipInfo(nombre, date_time=(2026, 12, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            z.writestr(info, contenido)
    return buf.getvalue()


ENCABEZADO_METADATOS = ("Uuid~RfcEmisor~NombreEmisor~RfcReceptor~NombreReceptor~RfcPac~FechaEmision~FechaCertificacionSat~Monto~"
                        "EfectoComprobante~Estatus~FechaCancelacion")


def fila_metadatos(xml, cancelado=None):
    """Renglón de metadatos que corresponde a un XML sintético. `cancelado`: «AAAA-MM-DD HH:MM:SS» si el SAT lo reporta cancelado."""
    from .cfdi import leer_cfdi
    c = leer_cfdi(xml)
    return "~".join([str(c.uuid).upper(), c.emisor_rfc, c.emisor_nombre, c.receptor_rfc, c.receptor_nombre, "AAA010101AAA",
                     c.fecha.strftime("%Y-%m-%d %H:%M:%S"), (c.fecha_timbrado or c.fecha).strftime("%Y-%m-%d %H:%M:%S"),
                     f"{c.total:.2f}", c.tipo, "0" if cancelado else "1", cancelado or ""])


def metadatos_sat(xmls=(), cancelados=None, extra=()):
    """Archivo de metadatos (texto separado por «~») para los XML dados. `cancelados`: {uuid: fecha}. `extra`: renglones ya armados."""
    from .cfdi import leer_cfdi
    cancelados = {str(k).lower(): v for k, v in (cancelados or {}).items()}
    filas = [fila_metadatos(x, cancelados.get(str(leer_cfdi(x).uuid))) for x in xmls]
    return ("\r\n".join([ENCABEZADO_METADATOS, *filas, *extra]) + "\r\n").encode("utf8")


RCN = "RCN1905153K7"
DIR_GEN_VOL = "docs/anexos/casos/GEN-VOL"


# Cuenta esperada por el laboratorio → (descripción, ClaveProdServ, unidad) del concepto sintético.
CONCEPTOS_GEN_VOL = {
    "115-01-000": ("Refacciones automotrices para venta", "25174800", "H87"),
    "601-02-000": ("Renta de local comercial", "80131500", "E48"),
    "601-03-000": ("Mantenimiento de instalaciones", "72102900", "E48"),
    "601-04-000": ("Refacciones para unidades propias", "25172100", "H87"),
    "601-05-000": ("Materiales de ferretería", "31162800", "H87"),
    "601-06-000": ("Gasolina", "15101514", "LTR"),
    "601-07-000": ("Papelería y artículos de oficina", "44121600", "H87"),
    "601-08-000": ("Licencias de software", "43231500", "E48"),
    "601-10-000": ("Honorarios profesionales", "84111500", "E48"),
    "601-11-000": ("Servicio de flete", "78101800", "E48"),
}


def tercero_gen_vol(codigo, persona_fisica=False):
    """(RFC, nombre) sintético y estable para un tercero del caso GEN-VOL: «C-07» o «P-12»."""
    n = int(codigo.split("-")[1])
    letra = chr(65 + (n - 1) % 26)
    fecha = f"{(80 if persona_fisica else 15) + n % 9:02d}{1 + n % 12:02d}{1 + n % 28:02d}"
    if codigo.startswith("C"):
        return f"CL{letra}{fecha}V{n:02d}", f"CLIENTE {n:02d} DEL NORTE"
    if persona_fisica:
        return f"PRF{letra}{fecha}H{n:02d}", f"PROFESIONISTA {n:02d} REGIOMONTANO"
    return f"PR{letra}{fecha}P{n:02d}", f"PROVEEDOR {n:02d} REGIOMONTANO"


def gen_vol(base=None):
    """El mes a volumen del laboratorio (casos/GEN-VOL) convertido en CFDI 4.0 sintéticos de RCN1905153K7.

    Devuelve {"ventas": [(folio, renglón, xml)], "compras": [(folio, renglón, xml)], "clientes": {código: (RFC, nombre)},
    "proveedores": {…}}. Los importes son los del CSV, al centavo (el IVA se toma del CSV, no se recalcula).
    """
    import csv
    from pathlib import Path

    from django.conf import settings
    carpeta = Path(base or settings.BASE_DIR) / DIR_GEN_VOL
    ventas = list(csv.DictReader(open(carpeta / "ventas.csv", encoding="utf8")))
    compras = list(csv.DictReader(open(carpeta / "compras.csv", encoding="utf8")))
    empresa = (RCN, NOMBRES[RCN])
    fisicas = {r["tercero"] for r in compras if r["tipo"] == "hon"}
    clientes = {t: tercero_gen_vol(t) for t in sorted({r["tercero"] for r in ventas})}
    proveedores = {t: tercero_gen_vol(t, t in fisicas) for t in sorted({r["tercero"] for r in compras})}
    out = {"ventas": [], "compras": [], "clientes": clientes, "proveedores": proveedores}
    tasas = {"16": "0.160000", "0": "0.000000", "EX": "exento"}
    for i, r in enumerate(ventas):
        hora = f"{9 + i % 9:02d}:{(i * 7) % 60:02d}:00"
        serie, folio = r["folio"].split("-")
        xml = xml_cfdi(uuid=uuid_sintetico(f"GEN-VOL/{r['folio']}"), emisor=empresa, receptor=clientes[r["tercero"]],
                       fecha=f"{r['fecha']}T{hora}", serie=serie, folio=folio, metodo=r["metodo"], forma="99" if r["metodo"] == "PPD" else "03",
                       conceptos=[concepto("Refacciones automotrices", r["subtotal"], tasas[r["tasa"]], clave="25174800",
                                           iva=r["iva"] if r["tasa"] == "16" else None, unidad="H87")])
        out["ventas"].append((r["folio"], r, xml))
    # El concepto de cada compra corresponde a la cuenta que el laboratorio espera (columna «cuenta» de compras.csv):
    # así el motor de clasificación (F03) se prueba contra las cifras del caso sin que la cuenta viaje en el XML.
    for i, r in enumerate(compras):
        hora = f"{8 + i % 10:02d}:{(i * 11) % 60:02d}:00"
        serie, folio = r["folio"].split("-")
        xml = xml_cfdi(uuid=uuid_sintetico(f"GEN-VOL/{r['folio']}"), emisor=proveedores[r["tercero"]], receptor=empresa,
                       fecha=f"{r['fecha']}T{hora}", serie=serie, folio=folio, metodo=r["metodo"], forma="99" if r["metodo"] == "PPD" else "03",
                       conceptos=[concepto(CONCEPTOS_GEN_VOL[r["cuenta"]][0], r["subtotal"], iva=r["iva"], clave=CONCEPTOS_GEN_VOL[r["cuenta"]][1],
                                           unidad=CONCEPTOS_GEN_VOL[r["cuenta"]][2],
                                           ret_isr=r["ret_isr"] if Decimal(r["ret_isr"]) else None,
                                           ret_iva=r["ret_iva"] if Decimal(r["ret_iva"]) else None)])
        out["compras"].append((r["folio"], r, xml))
    return out


SNO = "SNO2001019X1"
COMERCIAL_DEL_VALLE = ("CVA180820QX4", "COMERCIAL DEL VALLE")
PAPELERIA_MITRAS = ("PMI160311TZ2", "PAPELERIA MITRAS")
ENERGIA_DEL_NORESTE = ("ENO150727LM8", "ENERGIA DEL NORESTE")


# Qué vende cada proveedor del prototipo B-20: (descripción, ClaveProdServ). La energía no tiene criterio: queda «por clasificar».
CONCEPTOS_B20 = {SERVICIOS_REGIO[0]: ("Servicio de mantenimiento a instalaciones", "72102900"),
                 PAPELERIA_MITRAS[0]: ("Papelería y artículos de oficina", "44121600"),
                 ENERGIA_DEL_NORESTE[0]: ("Suministro de energía eléctrica", "83101800")}


def b20():
    """Los días 07, 08 y 09 de diciembre de 2026 de Servicios Norte, como en el prototipo B-20 «Facturas y cobertura».

        07/12  emitidos 6 · recibidos 9    completo
        08/12  emitidos 4 · recibidos 11   completo · 1 cancelado (V-011) · 2 duplicados (vuelven a llegar en el ZIP del 09)
        09/12  emitidos 5 · recibidos 13   parcial: falta el XML de G-033 (Servicios Regio, 2,320.00, UUID …4C7E)

    Relaciones: NC-001 (nota de crédito de V-003), V-012 sustituye a V-011 (cancelado) y el REP P-001 paga V-002.
    Devuelve un dict con los ZIP por día, los metadatos por sentido (rango 01–09/12, incluyen V-001 del caso MX-01),
    un segundo corte de metadatos con V-004 cancelado después (cancelación posterior) y el XML faltante.
    """
    yo = (SNO, NOMBRES[SNO])
    u = lambda ref: uuid_sintetico(f"B-20/{ref}")

    def venta(n, dia, importe, cliente=OPERADORA_SASB, metodo="PPD", relacionados=(), hora="10:00:00"):
        return (f"V-{n:03d}.xml", xml_cfdi(uuid=u(f"V-{n:03d}"), emisor=yo, receptor=cliente, fecha=f"2026-12-{dia:02d}T{hora}", serie="V",
                                         folio=f"{n:03d}", metodo=metodo, forma="99" if metodo == "PPD" else "03", relacionados=relacionados,
                                         conceptos=[concepto("Servicio de mantenimiento", importe)]))

    def compra(n, dia, importe, proveedor, uuid=None):
        return (f"G-{n:03d}.xml", xml_cfdi(uuid=uuid or u(f"G-{n:03d}"), emisor=proveedor, receptor=yo, fecha=f"2026-12-{dia:02d}T{8 + n % 9:02d}:30:00",
                                         serie="G", folio=f"{n:03d}", conceptos=[concepto(*CONCEPTOS_B20[proveedor[0]][:1], importe,
                                                                                         clave=CONCEPTOS_B20[proveedor[0]][1])]))

    proveedores = (SERVICIOS_REGIO, PAPELERIA_MITRAS, ENERGIA_DEL_NORESTE)
    e07 = [venta(n, 7, f"{8000 + 500 * n}.00", OPERADORA_SASB if n % 2 == 0 else COMERCIAL_DEL_VALLE, hora=f"{9 + n % 8:02d}:15:00")
           for n in range(2, 8)]
    r07 = [compra(n, 7, f"{900 + 150 * n}.00", proveedores[n % 3]) for n in range(1, 10)]
    nota = ("NC-001.xml", xml_cfdi(uuid=u("NC-001"), emisor=yo, receptor=COMERCIAL_DEL_VALLE, fecha="2026-12-08T13:00:00", serie="NC", folio="001",
                                    tipo="E", metodo="PUE", forma="15", relacionados=[("01", u("V-003"))],
                                    conceptos=[concepto("Bonificación sobre V-003", "1000.00")]))
    e08 = [venta(8, 8, "15000.00"), venta(9, 8, "7200.00", COMERCIAL_DEL_VALLE, "PUE"), venta(10, 8, "3100.00"), nota,
           venta(11, 8, "9800.00", COMERCIAL_DEL_VALLE)]                      # V-011: se cancelará y V-012 la sustituye
    r08 = [compra(n, 8, f"{700 + 120 * n}.00", proveedores[n % 3]) for n in range(10, 21)]
    total_v002 = Decimal("9000.00") * Decimal("1.16")
    rep = ("P-001.xml", xml_cfdi(uuid=u("P-001"), emisor=yo, receptor=OPERADORA_SASB, fecha="2026-12-09T12:00:00", serie="P", folio="001", tipo="P",
                                  pagos=[dict(fecha="2026-12-09T11:40:00", monto="5000.00", forma="03", documentos=[dict(
                                      uuid=u("V-002"), serie="V", folio="002", parcialidad=1, saldo_anterior=total_v002, pagado="5000.00",
                                      saldo_insoluto=total_v002 - Decimal("5000.00"))])]))
    e09 = [venta(12, 9, "9800.00", COMERCIAL_DEL_VALLE, relacionados=[("04", u("V-011"))]), venta(13, 9, "4300.00"),
           venta(14, 9, "12750.00", COMERCIAL_DEL_VALLE), venta(15, 9, "2600.00", metodo="PUE"), rep]
    r09 = [compra(n, 9, f"{600 + 110 * n}.00", proveedores[n % 3]) for n in range(21, 33)]
    falta_uuid = uuidlib.UUID(str(u("G-033"))[:-4] + "4c7e")
    falta = compra(33, 9, "2000.00", SERVICIOS_REGIO, uuid=falta_uuid)        # 2,000.00 + IVA 320.00 = 2,320.00
    v001_xml = v001()
    emitidos = [v001_xml] + [x for _, x in e07 + e08 + e09]
    recibidos = [x for _, x in r07 + r08 + r09] + [falta[1]]
    cancelada, posterior = "2026-12-09 12:30:00", "2026-12-10 16:45:00"
    return {
        "zips": {7: ("cfdi_2026-12-07.zip", zip_de(e07 + r07)), 8: ("cfdi_2026-12-08.zip", zip_de(e08 + r08)),
                 9: ("cfdi_2026-12-09.zip", zip_de(e09 + r09 + [e08[0], r08[0]]))},          # el del 09 repite V-008 y G-010
        "archivos": {7: e07 + r07, 8: e08 + r08, 9: e09 + r09},
        "meta_emitidos": ("metadatos_emitidos_2026-12-01_09.txt", metadatos_sat(emitidos, {u("V-011"): cancelada})),
        "meta_recibidos": ("metadatos_recibidos_2026-12-01_09.txt", metadatos_sat(recibidos)),
        "meta_emitidos_corte2": ("metadatos_emitidos_2026-12-01_09_corte2.txt",
                                 metadatos_sat(emitidos, {u("V-011"): cancelada, u("V-004"): posterior})),
        "faltante": falta, "v001": ("V-001.xml", v001_xml), "desde": "2026-12-01", "hasta": "2026-12-09",
        "clientes": (OPERADORA_SASB, COMERCIAL_DEL_VALLE), "proveedores": proveedores,
        "uuid": {k: u(k) for k in ("V-002", "V-003", "V-004", "V-011", "V-012", "NC-001", "P-001")} | {"G-033": falta_uuid},
    }


# ── F03A · Cartera: el perfil P1 del laboratorio (Servicios Norte, enero de 2027) y la nota NC-02 de diciembre V4 ───────────────
MERCADOS_DEL_VALLE = ("MVA150909HJ2", "MERCADOS DEL VALLE")
EMPACADORA_PALMAS = ("EPA140203RT5", "EMPACADORA PALMAS")
CLAVE_ANTICIPO = "84111506"


def p1():
    """Los CFDI del perfil P1 (biblia §15.5 · A46): diciembre de MX-01 y enero de 2027 con anticipo y nota de crédito.

        V-001  02/12  12,000.00  Operadora SASB (PPD)          V-002  03/12  12,000.00  Operadora SASB (PPD)
        G-001  03/12   5,800.00  Servicios Regio (PPD, recibido)
        V-003  05/01  23,200.00  Mercados del Valle (PPD)      AN-01  13/01   5,800.00  anticipo (5,000 + IVA 800)
        V-004  15/01  11,600.00  por el total, relación 07 con AN-01
        EG-01  15/01   5,800.00  egreso de aplicación del anticipo (forma de pago 30, relación 07 con V-004)
        NC-01  16/01   1,160.00  nota de crédito sobre V-003 (relación 01)
        P-002  06/12  REP de la parcialidad de 11,600.00 de V-002 (para el eje fiscal)

    Devuelve dict(nombre → (archivo, xml)) y «uuid» con los UUID por folio.
    """
    yo = (SNO, NOMBRES[SNO])
    u = lambda ref: uuid_sintetico(f"P1/{ref}")
    servicio = lambda texto, importe: [concepto(texto, importe)]
    docs = {
        "V-001": ("V-001.xml", v001()),
        "V-002": ("V-002.xml", xml_cfdi(uuid=u("V-002"), emisor=yo, receptor=OPERADORA_SASB, fecha="2026-12-03T11:00:00", serie="V", folio="002",
                                        conceptos=[concepto("Servicio de mantenimiento, segunda quincena", "10344.83")])),
        "G-001": ("G-001.xml", xml_cfdi(uuid=u("G-001"), emisor=SERVICIOS_REGIO, receptor=yo, fecha="2026-12-03T16:20:00", serie="G", folio="001",
                                        conceptos=[concepto("Servicio de mantenimiento a instalaciones", "5000.00", clave="72102900")])),
        "V-003": ("V-003.xml", xml_cfdi(uuid=u("V-003"), emisor=yo, receptor=MERCADOS_DEL_VALLE, fecha="2027-01-05T10:00:00", serie="V", folio="003",
                                        conceptos=servicio("Servicio de mantenimiento, enero de 2027", "20000.00"))),
        "AN-01": ("AN-01.xml", xml_cfdi(uuid=u("AN-01"), emisor=yo, receptor=MERCADOS_DEL_VALLE, fecha="2027-01-13T09:30:00", serie="AN", folio="01",
                                        metodo="PUE", forma="03", conceptos=[concepto("Anticipo del bien o servicio", "5000.00", clave=CLAVE_ANTICIPO,
                                                                                      unidad="ACT")])),
        "V-004": ("V-004.xml", xml_cfdi(uuid=u("V-004"), emisor=yo, receptor=MERCADOS_DEL_VALLE, fecha="2027-01-15T10:00:00", serie="V", folio="004",
                                        relacionados=[("07", u("AN-01"))], conceptos=servicio("Proyecto de mantenimiento mayor", "10000.00"))),
        "EG-01": ("EG-01.xml", xml_cfdi(uuid=u("EG-01"), emisor=yo, receptor=MERCADOS_DEL_VALLE, fecha="2027-01-15T10:05:00", serie="EG", folio="01",
                                        tipo="E", metodo="PUE", forma="30", relacionados=[("07", u("V-004"))],
                                        conceptos=[concepto("Aplicación de anticipo", "5000.00", clave=CLAVE_ANTICIPO, unidad="ACT")])),
        "NC-01": ("NC-01.xml", xml_cfdi(uuid=u("NC-01"), emisor=yo, receptor=MERCADOS_DEL_VALLE, fecha="2027-01-16T12:00:00", serie="NC", folio="01",
                                        tipo="E", metodo="PUE", forma="15", relacionados=[("01", u("V-003"))],
                                        conceptos=[concepto("Descuento sobre V-003", "1000.00", clave="84111506", unidad="ACT")])),
        "P-002": ("P-002.xml", xml_cfdi(uuid=u("P-002"), emisor=yo, receptor=OPERADORA_SASB, fecha="2026-12-06T12:00:00", serie="P", folio="002", tipo="P",
                                        pagos=[dict(fecha="2026-12-05T11:00:00", monto="11600.00", forma="03", documentos=[dict(
                                            uuid=u("V-002"), serie="V", folio="002", parcialidad=1, saldo_anterior="12000.00", pagado="11600.00",
                                            saldo_insoluto="400.00")])])),
    }
    docs["uuid"] = {k: (uuid_sintetico("MX-01/V-001") if k == "V-001" else u(k)) for k in docs}
    return docs


def nc02(emisor=("MIC180522AB3", NOMBRES["MIC180522AB3"])):
    """Diciembre V4 (biblia §15.4): A-103 por 3,480.00 y su nota NC-02 por 580.00, que la deja en 2,900.00 (M24)."""
    u = lambda ref: uuid_sintetico(f"DIC-V4/{ref}")
    return {
        "A-103": ("A-103.xml", xml_cfdi(uuid=u("A-103"), emisor=emisor, receptor=EMPACADORA_PALMAS, fecha="2026-12-02T10:00:00", serie="A", folio="103",
                                        conceptos=[concepto("Mantenimiento a línea de empaque", "3000.00")])),
        "NC-02": ("NC-02.xml", xml_cfdi(uuid=u("NC-02"), emisor=emisor, receptor=EMPACADORA_PALMAS, fecha="2026-12-03T10:00:00", serie="NC", folio="02",
                                        tipo="E", metodo="PUE", forma="15", relacionados=[("01", u("A-103"))],
                                        conceptos=[concepto("Descuento sobre A-103", "500.00")])),
        "uuid": {"A-103": u("A-103"), "NC-02": u("NC-02")},
    }


# ════════════════════════════════════════════════════════════════════ F04 · Estados bancarios sintéticos
# Renglón: (mov_id, fecha AAAA-MM-DD, descripción, cargo, abono). MX-01: corte del 01 al 07/12, de 30,000.00 a 37,584.00.
MX01_BANCO = [
    ("MB-01", "2026-12-04", "SPEI RECIBIDO OPERADORA SASB OSA190312AB1", "0", "11600.00"),
    ("MB-02", "2026-12-05", "SPEI ENVIADO SERVICIOS REGIO", "2900.00", "0"),
    ("MB-03", "2026-12-06", "RETIRO EN VENTANILLA FONDO FIJO", "1000.00", "0"),
    ("MB-04", "2026-12-07", "COMISION POR MANEJO DE CUENTA MAS IVA", "116.00", "0"),
]


def _corrido(movs, saldo_ini, signo=1):
    saldo, salida = Decimal(str(saldo_ini)), []
    for m in movs:
        saldo += signo * (Decimal(str(m[4])) - Decimal(str(m[3])))
        salida.append(saldo)
    return salida


def estado_csv(movs, saldo_ini, saldo_fin=None, fecha_ini=None, fecha_fin=None, ids=True, saldos=True, signo=1, meta=()):
    """Corte bancario en CSV: renglones del corte (saldo_ini, saldo_fin, fechas) y después los movimientos."""
    corrido = _corrido(movs, saldo_ini, signo)
    fin = saldo_fin if saldo_fin is not None else (corrido[-1] if corrido else Decimal(str(saldo_ini)))
    lineas = [f"saldo_ini,{Decimal(str(saldo_ini)):.2f}", f"saldo_fin,{Decimal(str(fin)):.2f}"]
    if fecha_ini:
        lineas.append(f"fecha_ini,{fecha_ini}")
    if fecha_fin:
        lineas.append(f"fecha_fin,{fecha_fin}")
    lineas += [f"{k},{v}" for k, v in meta]
    lineas.append(",".join((["mov_id"] if ids else []) + ["fecha_op", "descripcion", "cargo", "abono"] + (["saldo_corrido"] if saldos else [])))
    for m, s in zip(movs, corrido):
        celdas = ([m[0]] if ids else []) + [m[1], m[2], f"{Decimal(str(m[3])):.2f}", f"{Decimal(str(m[4])):.2f}"] + ([f"{s:.2f}"] if saldos else [])
        lineas.append(",".join(celdas))
    return ("\n".join(lineas) + "\n").encode("utf8")


def estado_xlsx(movs, saldo_ini, fecha_ini, fecha_fin, rfc, cuenta, banco="BBVA", aplicaciones=(), saldo_fin=None, naturalezas=None, signo=1):
    """Contrato de tres hojas (biblia §8.1): Cortes, Movimientos y Aplicaciones. Los importes van como números de Excel."""
    import io

    import openpyxl
    corrido = _corrido(movs, saldo_ini, signo)
    fin = saldo_fin if saldo_fin is not None else (corrido[-1] if corrido else Decimal(str(saldo_ini)))
    wb = openpyxl.Workbook()
    h = wb.active
    h.title = "Cortes"
    h.append(["corte_id", "rfc", "cuenta", "banco", "moneda", "fecha_ini", "fecha_fin", "saldo_ini", "saldo_fin", "origen", "hash_archivo",
              "version_mapeo", "preparo", "confirmo"])
    h.append([f"{rfc}|{cuenta}|{fecha_ini}|{fecha_fin}", rfc, cuenta, banco, "MXN", fecha_ini, fecha_fin, float(Decimal(str(saldo_ini))), float(fin),
              "Excel", "", "contrato v1", "cliente", "cliente"])
    h = wb.create_sheet("Movimientos")
    h.append(["mov_id", "fecha_op", "fecha_valor", "referencia", "descripcion", "cargo", "abono", "saldo_corrido", "importe_original", "moneda",
              "naturaleza"])
    for m, s in zip(movs, corrido):
        h.append([m[0], m[1], "", "", m[2], float(Decimal(str(m[3]))), float(Decimal(str(m[4]))), float(s), "", "MXN",
                  (naturalezas or {}).get(m[0], "pendiente")])
    h = wb.create_sheet("Aplicaciones")
    h.append(["mov_id", "linea", "rfc_tercero", "uuid", "folio", "importe_aplicado", "moneda_doc", "equivalencia", "saldo_anterior",
              "saldo_posterior", "origen", "autor", "version", "evidencia"])
    for a in aplicaciones:
        h.append(list(a))
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _pdf(lineas):
    """PDF mínimo de texto (Courier 8), una línea por renglón: basta para probar el adaptador sin dependencias."""
    por_pagina = 80
    paginas = [lineas[i:i + por_pagina] for i in range(0, max(len(lineas), 1), por_pagina)]
    objetos = [None, None, b"<< /Type /Font /Subtype /Type1 /BaseFont /Courier /Encoding /WinAnsiEncoding >>"]
    hijos = []
    for pagina in paginas:
        cuerpo = ["BT /F1 8 Tf 9 TL 30 760 Td"]
        for l in pagina:
            t = l.encode("latin-1", "replace").decode("latin-1").replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
            cuerpo.append(f"({t}) Tj T*")
        cuerpo.append("ET")
        flujo = "\n".join(cuerpo).encode("latin-1")
        objetos.append(b"<< /Length %d >>\nstream\n" % len(flujo) + flujo + b"\nendstream")
        n_flujo = len(objetos)
        objetos.append(b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 3 0 R >> >> /Contents %d 0 R >>" % n_flujo)
        hijos.append(len(objetos))
    objetos[0] = b"<< /Type /Catalog /Pages 2 0 R >>"
    objetos[1] = b"<< /Type /Pages /Kids [" + b" ".join(b"%d 0 R" % n for n in hijos) + b"] /Count %d >>" % len(hijos)
    salida, posiciones = bytearray(b"%PDF-1.4\n"), []
    for n, o in enumerate(objetos, start=1):
        posiciones.append(len(salida))
        salida += b"%d 0 obj\n" % n + o + b"\nendobj\n"
    xref = len(salida)
    salida += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objetos) + 1)
    for p in posiciones:
        salida += b"%010d 00000 n \n" % p
    salida += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objetos) + 1, xref)
    return bytes(salida)


def estado_pdf(movs, saldo_ini, fecha_ini, fecha_fin, titulo="BANCO SINTETICO, S.A.", saldo_fin=None, omitir=()):
    """Estado de cuenta en PDF con el formato del mapeo «contrato»: ID, fecha, descripción, cargo, abono y saldo."""
    corrido = _corrido(movs, saldo_ini)
    fin = saldo_fin if saldo_fin is not None else (corrido[-1] if corrido else Decimal(str(saldo_ini)))
    dma = lambda f: f"{f[8:10]}/{f[5:7]}/{f[0:4]}"                                                  # noqa: E731
    lineas = [titulo, "ESTADO DE CUENTA", f"PERIODO DEL {dma(fecha_ini)} AL {dma(fecha_fin)}", f"SALDO ANTERIOR {Decimal(str(saldo_ini)):,.2f}",
              "ID FECHA DESCRIPCION CARGO ABONO SALDO"]
    for m, s in zip(movs, corrido):
        if m[0] in omitir:
            continue
        cargo, abono = Decimal(str(m[3])), Decimal(str(m[4]))
        lineas.append(f"{m[0]} {dma(m[1])} {m[2]} {f'{cargo:,.2f}' if cargo else '-'} {f'{abono:,.2f}' if abono else '-'} {s:,.2f}")
    lineas += [f"SALDO FINAL {Decimal(str(fin)):,.2f}", "Este documento es sintetico y no corresponde a ninguna cuenta real."]
    return _pdf(lineas)
