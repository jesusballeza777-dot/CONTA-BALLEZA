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
