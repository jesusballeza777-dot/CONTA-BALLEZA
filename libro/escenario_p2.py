"""P2 · Refacciones del Centro Norte, enero de 2027, con dos sucursales (biblia §15.5 · laboratorio P2 · M35).

Por el camino real y con datos sintéticos: cada CFDI entra por la ingesta, su propuesta se prepara sola y una persona
valida cada póliza; el banco se importa, se identifica renglón por renglón y cada cobro o pago se valida aparte.

    Sucursal A (CP 64000) · Sucursal B (CP 66220)
    D-01  04/01  V-101 Talleres Unidos (PPD) 23,200.00            la venta hereda A de su lugar de expedición
    D-02  06/01  NC-101 devolución sobre V-101 por 2,320.00       hereda A
    D-03  07/01  V-102 mostrador (PUE) 5,800.00                   hereda B
    D-04  08/01  C-201 mercancía para reventa 34,800.00           inventario: no es de resultados, no lleva sucursal
    D-05  09/01  G-301 renta 11,600.00                            regla de reparto 60/40 → 6,000.00 A y 4,000.00 B
    D-06  10/01  G-302 honorarios de persona física               nadie dijo de quién es → «Por asignar» 10,000.00
    I-01 … I-03, E-01 … E-03  banco de enero: 100,000.00 → 66,366.67
    AJ-01 31/01  costo de ventas 18,000.00 (10,800.00 A y 7,200.00 B), con reporte de almacén (sólo `hasta="costo"`)

Aceptación: ventas netas A 18,000.00 y B 5,000.00; renta A 6,000.00 y B 4,000.00; «Por asignar» 10,000.00; V-101 con
saldo 5,880.00; IVA cobrado de MB-302 2,068.97; resultado con costo pendiente 3,000.00 y, con el costo, (15,000.00).
"""
from datetime import date

from . import bancos, clasificacion, sucursales, terceros
from .contabilidad import linea
from .escenario_fx import Recorrido
from .models import CuentaBancaria, MovimientoBancario, Sucursal, Tercero
from .sintetico import NOMBRES, concepto, uuid_sintetico, xml_cfdi

ENE = "2027-01"
B, CAPITAL = "102-01-001", "301-01-000"
V, DEV, I9, I8, A8, A9 = "401-01-000", "402-01-000", "209-01-000", "208-01-000", "118-01-000", "119-01-000"
INVENTARIO, COSTO, RENTA, HONORARIOS, POR_IDENTIFICAR = "115-01-000", "501-01-000", "601-02-000", "601-10-000", "205-99-000"
ISR_RET, IVA_RET = "216-04-000", "216-10-000"
CP_A, CP_B = "64000", "66220"
TALLERES = ("TUN160415AB7", "TALLERES UNIDOS")
PUBLICO = ("XAXX010101000", "PUBLICO EN GENERAL")
AUTOPARTES = ("ABA150320CD4", "AUTOPARTES DEL BAJIO")
INMOBILIARIA = ("ICE140812EF9", "INMOBILIARIA CENTRO")
GARZA = ("GAGL800101AB3", "LUIS GARZA GARZA")
SUCURSALES = (("A", "Sucursal A · Centro"), ("B", "Sucursal B · Mostrador"))
REPARTO_RENTA = {"A": "60", "B": "40"}
BASE_REPARTO = "Contrato de arrendamiento: la sucursal A ocupa 60 % del local y la B 40 %"


def _u(ref):
    return uuid_sintetico(f"P2/{ref}")


def cfdi_p2(rfc_empresa):
    """Los seis CFDI de enero. El lugar de expedición de cada venta es el código postal de su sucursal."""
    yo = (rfc_empresa, NOMBRES.get(rfc_empresa, "REFACCIONES DEL CENTRO NORTE"))
    return {
        "V-101": ("V-101.xml", xml_cfdi(uuid=_u("V-101"), emisor=yo, receptor=TALLERES, fecha="2027-01-04T10:00:00", serie="V", folio="101", lugar=CP_A,
                                        conceptos=[concepto("Refacciones para taller", "20000.00", clave="25174800", unidad="H87")])),
        "NC-101": ("NC-101.xml", xml_cfdi(uuid=_u("NC-101"), emisor=yo, receptor=TALLERES, fecha="2027-01-06T11:00:00", serie="NC", folio="101", tipo="E",
                                          metodo="PUE", forma="15", relacionados=[("03", _u("V-101"))], lugar=CP_A,
                                          conceptos=[concepto("Devolución de refacciones de V-101", "2000.00", clave="25174800", unidad="H87")])),
        "V-102": ("V-102.xml", xml_cfdi(uuid=_u("V-102"), emisor=yo, receptor=PUBLICO, fecha="2027-01-07T09:30:00", serie="V", folio="102", metodo="PUE",
                                        forma="03", uso="S01", lugar=CP_B, conceptos=[concepto("Venta de mostrador", "5000.00", clave="25174800", unidad="H87")])),
        "C-201": ("C-201.xml", xml_cfdi(uuid=_u("C-201"), emisor=AUTOPARTES, receptor=yo, fecha="2027-01-08T12:00:00", serie="C", folio="201",
                                        conceptos=[concepto("Refacciones para reventa", "30000.00", clave="25174800", unidad="H87")])),
        "G-301": ("G-301.xml", xml_cfdi(uuid=_u("G-301"), emisor=INMOBILIARIA, receptor=yo, fecha="2027-01-09T09:00:00", serie="G", folio="301",
                                        conceptos=[concepto("Renta del local, enero de 2027", "10000.00", clave="80131500")])),
        "G-302": ("G-302.xml", xml_cfdi(uuid=_u("G-302"), emisor=GARZA, receptor=yo, fecha="2027-01-10T13:00:00", serie="G", folio="302",
                                        conceptos=[concepto("Honorarios por asesoría legal", "10000.00", clave="84111500", ret_isr="1000.00", ret_iva="1066.67")])),
    }


# Renglón: (mov_id, fecha, descripción, cargo, abono). De 100,000.00 a 66,366.67.
BANCO_ENE = [
    ("MB-301", "2027-01-07", "DEPOSITO VENTAS DE MOSTRADOR", "0", "5800.00"),
    ("MB-302", "2027-01-15", "SPEI RECIBIDO TALLERES UNIDOS TUN160415AB7", "0", "15000.00"),
    ("MB-303", "2027-01-18", "SPEI ENVIADO AUTOPARTES DEL BAJIO", "34800.00", "0"),
    ("MB-304", "2027-01-20", "SPEI ENVIADO LUIS GARZA GARZA", "9533.33", "0"),
    ("MB-305", "2027-01-22", "SPEI ENVIADO INMOBILIARIA CENTRO", "11600.00", "0"),
    ("MB-306", "2027-01-28", "DEPOSITO EN EFECTIVO SIN REFERENCIA", "0", "1500.00"),
]


def p2(empresa, contador, auxiliar, hasta="enero", tras_validar=None):
    """P2 en `empresa` (con catálogo, mapa aprobado y las sucursales A y B). `hasta`: «documentos» · «enero» · «costo».
    Devuelve el recorrido con sus pólizas por nombre."""
    k = Recorrido(empresa, contador, auxiliar, tras_validar=tras_validar)
    docs = cfdi_p2(empresa.rfc)
    with k.en("contador"):
        clasificacion.cargar_criterios_del_despacho()
        if not CuentaBancaria.objects.filter(cuenta_id=B).exists():
            bancos.alta_cuenta_bancaria(B, "BBVA", "BBVA ···2210", "2210")
        if not sucursales.activa():
            sucursales.activar(date(2027, 1, 1))
        for codigo, cp in (("A", CP_A), ("B", CP_B)):
            if Sucursal.objects.get(codigo=codigo).lugar_expedicion != cp:
                sucursales.definir_lugar(codigo, cp)
    k.directa("apertura", "apertura", date(2026, 12, 31), "Saldos iniciales al 31/12/2026", ("APERTURA", "p2", 1),
              [linea(B, debe="100000.00"), linea(CAPITAL, haber="100000.00")], rol="contador", evidencia="Balanza firmada al 31/12/2026")
    # Regla de reparto de la renta: la propone el auxiliar con su base y la aprueba el contador (A29).
    with k.en("auxiliar"):
        regla = sucursales.proponer_regla(RENTA, REPARTO_RENTA, date(2027, 1, 1), BASE_REPARTO)
    with k.en("contador"):
        k.regla = sucursales.aprobar_regla(regla.id)

    def documento(nombre, clave, tercero, rol):
        k.entra(*docs[clave])
        with k.en("auxiliar"):
            t = Tercero.objects.get(rfc=tercero[0], nombre__iexact=tercero[1])
            if t.estado == "propuesto" or not t.roles.filter(rol=rol).exists():
                terceros.confirmar_tercero(t, rol)
        return k.valida(nombre, clave)

    documento("D-01", "V-101", TALLERES, "cliente")
    documento("D-02", "NC-101", TALLERES, "cliente")
    documento("D-03", "V-102", PUBLICO, "cliente")
    documento("D-04", "C-201", AUTOPARTES, "proveedor")
    documento("D-05", "G-301", INMOBILIARIA, "proveedor")
    documento("D-06", "G-302", GARZA, "proveedor")
    if hasta == "documentos":
        return k
    k.importa(B, "bbva_2027-01.csv", BANCO_ENE, "100000.00", fecha_ini="2027-01-01", fecha_fin="2027-01-31")
    k.banco("I-01", "MB-301", "cobro", aplicaciones=[("V-102", "5800.00")], evidencia="Corte de caja del mostrador del 07/01")
    k.banco("I-02", "MB-302", "cobro", aplicaciones=[("V-101", "15000.00")])
    k.banco("E-01", "MB-303", "pago", aplicaciones=[("C-201", "34800.00")], evidencia="Comprobante de transferencia")
    k.banco("E-02", "MB-304", "pago", aplicaciones=[("G-302", "9533.33")], evidencia="Comprobante de transferencia")
    k.banco("E-03", "MB-305", "pago", aplicaciones=[("G-301", "11600.00")], evidencia="Comprobante de transferencia")
    # Abono sin referencia: se pregunta y, sin respuesta, el contador lo lleva a «por identificar» (205-99).
    with k.en("auxiliar"):
        acl = bancos.pedir_aclaracion(MovimientoBancario.objects.get(mov_id="MB-306"), "Depósito en efectivo sin referencia: ¿de qué cliente es?")
    with k.en("contador"):
        r = bancos.aprobar_por_identificar(acl, "El cliente no respondió antes del cierre")
    k.publica("I-03", r.propuesta)
    if hasta == "enero":
        return k
    return costo(k)


def costo(k):
    """AJ-01 · El contador registra el costo de ventas con el reporte de almacén firmado: inventario final 12,000.00."""
    k.directa("AJ-01", "ajuste", date(2027, 1, 31), "Costo de ventas según reporte de almacén firmado (inventario final 12,000.00)",
              ("COSTO", "2027-01", 1), [linea(COSTO, debe="10800.00", sucursal="A"), linea(COSTO, debe="7200.00", sucursal="B"),
                                        linea(INVENTARIO, haber="18000.00")], rol="contador", evidencia="Reporte de almacén firmado al 31/01/2027")
    return k
