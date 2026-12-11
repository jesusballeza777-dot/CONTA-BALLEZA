"""Diciembre de la V4, corregido (biblia §15.4 · laboratorio DIC-V4), por el camino real y con datos sintéticos.

Una empresa con dos cuentas de banco, una tarjeta, caja chica, un préstamo del socio, un anticipo, un traspaso, un
depósito sin identificar y un cheque en tránsito. Lo usan las pruebas de F04 y `make demo-f04`: cada póliza pasa por
`contabilizar()` con la decisión de una persona, una por una; aquí no hay atajos al diario.

Cifras que deja: BBVA 16,334.00 en el banco − 4,640.00 en tránsito = 11,694.00 en libros; Banorte 57,660.00; caja
chica 3,000.00; tarjeta 0.00; 30 pólizas; movimientos 179,077.04; balanza 134,180.00.
"""
from datetime import date
from decimal import Decimal as D

from despacho.contexto import contexto_empresa

from . import bancos, caja, catalogo, preparacion, terceros
from .contabilidad import clave_idempotente, contabilizar, huella_propuesta, linea, propuesta
from .ingesta import registrar_cfdi
from .models import CuentaBancaria, DocumentoCartera, FondoCaja, MovimientoBancario, Propuesta
from .sintetico import CLAVE_ANTICIPO, NOMBRES, concepto, estado_csv, uuid_sintetico, xml_cfdi

MIC, PER = "MIC180522AB3", "2026-12"
BB, BN, CJ, TDC = "102-01-001", "102-01-002", "101-01-000", "205-06-001"
G, E, T, S, R, F = "105-01-001", "105-01-002", "105-01-003", "201-01-001", "201-01-002", "201-01-003"
V, NC, I9, I8, A8, A9, ANT, SOCIO = "401-01-000", "402-01-000", "209-01-000", "208-01-000", "118-01-000", "119-01-000", "206-01-001", "205-02-001"
TES = ("TES120417QA8", "TALLERES ESCOBEDO")
YO = (MIC, NOMBRES[MIC])
u = lambda ref: uuid_sintetico(f"DIC-V4/{ref}")                                                      # noqa: E731
CFDI = {
    "AN-01": ("AN-01.xml", xml_cfdi(uuid=u("AN-01"), emisor=YO, receptor=TES, fecha="2026-12-09T10:00:00", serie="AN", folio="01", metodo="PUE",
                                    forma="03", conceptos=[concepto("Anticipo del bien o servicio", "10000.00", clave=CLAVE_ANTICIPO, unidad="ACT")])),
    "A-105": ("A-105.xml", xml_cfdi(uuid=u("A-105"), emisor=YO, receptor=TES, fecha="2026-12-18T10:00:00", serie="A", folio="105",
                                    relacionados=[("07", u("AN-01"))], conceptos=[concepto("Mantenimiento mayor a prensas", "20000.00")])),
    "EG-01": ("EG-01.xml", xml_cfdi(uuid=u("EG-01"), emisor=YO, receptor=TES, fecha="2026-12-18T10:05:00", serie="EG", folio="01", tipo="E",
                                    metodo="PUE", forma="30", relacionados=[("07", u("A-105"))],
                                    conceptos=[concepto("Aplicación de anticipo", "10000.00", clave=CLAVE_ANTICIPO, unidad="ACT")])),
}
BBVA = [("M-0101", "2026-12-02", "RETIRO FONDO FIJO DE CAJA", "3000.00", "0"), ("M-0102", "2026-12-04", "SPEI RECIBIDO ENVASES PLASTICOS", "0", "8700.00"),
        ("M-0104", "2026-12-09", "SPEI RECIBIDO TALLERES ESCOBEDO ANTICIPO", "0", "11600.00"),
        ("M-0105", "2026-12-10", "SPEI RECIBIDO GRUPO ACERERO", "0", "6000.00"), ("M-0203", "2026-12-12", "SPEI ENVIADO REFACCIONES IND", "8000.00", "0"),
        ("M-0204", "2026-12-15", "TRASPASO A BANORTE 8830", "5000.00", "0"), ("M-0205", "2026-12-17", "PAGO REFERENCIADO SAT", "3100.00", "0"),
        ("M-0206", "2026-12-22", "RETIRO REPOSICION CAJA", "698.00", "0"), ("M-0207", "2026-12-26", "PAGO TARJETA 9015", "2190.00", "0"),
        ("M-0209", "2026-12-31", "COMISION MAS IVA", "290.00", "0")]
BANORTE = [("N-0101", "2026-12-03", "DEPOSITO SOCIO CONTRATO P-01", "0", "50000.00"), ("N-0103", "2026-12-05", "SPEI RECIBIDO TALLERES ESCOBEDO", "0", "2320.00"),
           ("N-0202", "2026-12-11", "SPEI ENVIADO FERRETERIA LINCOLN", "1160.00", "0"), ("N-0204", "2026-12-15", "TRASPASO DE BBVA 4471", "0", "5000.00"),
           ("N-0106", "2026-12-29", "DEPOSITO EN EFECTIVO SIN REFERENCIA", "0", "1500.00")]
TARJETA = [("T-01", "2026-12-05", "GASOLINERA G-5521", "1160.00", "0"), ("T-02", "2026-12-12", "SOFTWARE SW-901", "580.00", "0"),
           ("T-03", "2026-12-19", "RESTAURANTE", "450.00", "0"), ("T-04", "2026-12-26", "SU PAGO GRACIAS", "0", "2190.00")]
DIC = dict(fecha_ini="2026-12-01", fecha_fin="2026-12-31")


def _mov(mov_id):
    return MovimientoBancario.objects.get(mov_id=mov_id)


def _doc(folio):
    return DocumentoCartera.objects.get(folio=folio)


def diciembre_v4(empresa, contador, auxiliar, tras_validar=None):
    """Recorre diciembre en `empresa` (ya con catálogo, mapa aprobado y criterios). `tras_validar()` se llama dentro del
    contexto después de cada póliza (las pruebas verifican ahí RQ-19). Devuelve terceros, la propuesta del anticipo y la partida."""
    rfc_e = empresa.rfc                               # (el recorrido usa «rfc» para los terceros)
    salida = {}

    def en(rol="auxiliar"):
        return contexto_empresa(empresa, contador if rol == "contador" else auxiliar, rol, PER)

    def hecho():
        if tras_validar is not None:
            tras_validar()

    def directa(fecha, concepto_, evento, lineas, rol="auxiliar", **extra):
        """Una póliza con su decisión (las provisiones: el camino del CFDI ya se demostró en F03 y F03A)."""
        with en(rol):
            p = propuesta("diario" if evento[0] != "APERTURA" else "apertura", fecha, concepto_, evento, lineas, evidencia="CFDI o balanza firmada", **extra)
            r = contabilizar(p, clave_idem=clave_idempotente(rfc_e, evento[0], evento[1], 1), huella_vista=huella_propuesta(p), rfc_ruta=rfc_e, periodo=PER)
            hecho()
            return r

    def venta(folio, tercero_id, cuenta, total, iva, dia, metodo="PPD"):
        base = D(total) - D(iva)
        return directa(date(2026, 12, dia), f"{folio} {metodo}", ("PROVISION", f"uuid-{folio}", 1, folio),
                       [linea(cuenta, debe=total, documento=folio), linea(V, haber=f"{base:.2f}"), linea(I9, haber=iva)],
                       altas=[dict(tipo="CXC", folio=folio, tercero_id=tercero_id, cuenta=cuenta, total=total, iva=iva, metodo=metodo)])

    def compra(folio, tercero_id, cuenta, gasto, total, iva, dia, metodo="PPD"):
        base = D(total) - D(iva)
        return directa(date(2026, 12, dia), f"{folio} {metodo}", ("PROVISION", f"uuid-{folio}", 1, folio),
                       [linea(gasto, debe=f"{base:.2f}"), linea(A9, debe=iva), linea(cuenta, haber=total, documento=folio)],
                       altas=[dict(tipo="CXP", folio=folio, tercero_id=tercero_id, cuenta=cuenta, total=total, iva=iva, metodo=metodo)])

    def importa(movs, saldo_ini, cuenta, nombre, **kw):
        with en():
            return bancos.importar_corte(CuentaBancaria.objects.get(cuenta_id=cuenta), nombre, estado_csv(movs, saldo_ini, **kw))

    def identifica(mov_id, naturaleza, aplicaciones=(), desglose=(), evidencia="Correo del cliente con la relación de pagos", **kw):
        with en():
            pares = [(_doc(f), D(i)) for f, i in aplicaciones]
            return bancos.identificar(_mov(mov_id), naturaleza, aplicaciones=pares, desglose=desglose, evidencia=evidencia, **kw)

    def publica(prop, rol="auxiliar"):
        """Una propuesta, su huella, una decisión: lo que hace «Validar esta póliza»."""
        with en(rol):
            prop = Propuesta.objects.get(pk=prop.pk)
            assert not prop.pendiente, prop.pendiente
            r = contabilizar(prop.contenido, clave_idem=prop.clave_idem, huella_vista=prop.hash, rfc_ruta=rfc_e, periodo=PER)
            hecho()
            return r

    def pub(r):
        return publica(r.propuesta)

    def entra(clave):
        nombre, xml = CFDI[clave]
        with en():
            return registrar_cfdi(nombre, xml).propuesta

    def valida(referencia):
        with en():
            prop = Propuesta.objects.exclude(estado="obsoleta").select_related("documento", "documento__tercero").get(referencia=referencia)
            prop = preparacion.preparar(prop.documento) or prop
            assert not prop.pendiente, f"{referencia}: {prop.pendiente}"
            r = contabilizar(prop.contenido, clave_idem=prop.clave_idem, huella_vista=prop.hash, rfc_ruta=rfc_e, periodo=PER)
            preparacion.actualizar_relacionados(prop.documento)
            hecho()
            return r

    with en("contador"):
        t = {}
        for clave, rfc, nombre, rol in (("GAN", "GAN100101AA1", "Grupo Acerero del Norte", "cliente"), ("EPA", "EPA110202BB2", "Envases Plásticos Apodaca", "cliente"),
                                        ("TES", TES[0], "Talleres Escobedo", "cliente"), ("STM", "STM120303CC3", "Suministros Técnicos Mitras", "proveedor"),
                                        ("RIG", "RIG130404DD4", "Refacciones Ind. Guadalupe", "proveedor"), ("FLI", "FLI140505EE5", "Ferretería Lincoln", "proveedor")):
            t[clave] = terceros.alta_tercero(rfc=rfc, nombre=nombre, roles=(rol,)).id
        socio = terceros.alta_tercero(rfc="XAXX010101000", nombre="Socio Francisco B.", roles=("socio",))
        salida["t"] = t
        catalogo.crear_cuenta(codigo=TDC, nombre="Tarjeta de crédito ···9015", moneda="MXN", afectable=True)
        bancos.alta_cuenta_bancaria(BB, "BBVA", "BBVA ···4471", "4471")
        bancos.alta_cuenta_bancaria(BN, "Banorte", "Banorte ···8830", "8830")
        bancos.alta_cuenta_bancaria(TDC, "BBVA", "Tarjeta ···9015", "9015", tipo="tarjeta")
        caja.abrir_fondo("CAJA-01", CJ, "Recepción", "3000.00")
        caja.registrar_prestamo("P-01", socio, "50000.00", date(2026, 12, 3), "Contrato de mutuo P-01 del 03/12/2026", condiciones="Sin intereses, a 12 meses")
    # Apertura: saldos de noviembre, con A-101 migrada con saldo insoluto (23,200 de total, 11,600 por cobrar) y F-8790 por pagar.
    directa(date(2026, 11, 30), "Saldos de noviembre v2", ("APERTURA", PER, 1), [
        linea(BB, debe="12312.00"), linea(G, debe="11600.00", documento="A-101"), linea(A8, debe="3088.00"), linea(A9, debe="160.00"),
        linea("601-03-000", debe="5000.00"), linea("601-10-000", debe="15000.00"), linea("601-20-000", debe="300.00"),
        linea(S, haber="1160.00", documento="F-8790"), linea("216-04-000", haber="1500.00"), linea("216-10-000", haber="1600.00"),
        linea(I9, haber="1600.00"), linea(I8, haber="1600.00"), linea("301-01-000", haber="20000.00"), linea(V, haber="20000.00")], rol="contador",
        altas=[dict(tipo="CXC", folio="A-101", tercero_id=t["GAN"], cuenta=G, total="23200.00", insoluto="11600.00", iva="3200.00", iva_pendiente="1600.00",
                    fecha="2026-11-10"),
               dict(tipo="CXP", folio="F-8790", tercero_id=t["STM"], cuenta=S, total="1160.00", iva="160.00", fecha="2026-11-20")])
    # Provisiones del mes
    venta("A-102", t["EPA"], E, "5800.00", "800.00", 1)
    venta("A-103", t["EPA"], E, "3480.00", "480.00", 2)
    with en():
        a103 = _doc("A-103")
    directa(date(2026, 12, 3), "NC-02 descuento sobre A-103", ("NOTA_CREDITO", "uuid-NC-02", 1, "NC-02"),
             [linea(NC, debe="500.00"), linea(I9, debe="80.00"), linea(E, haber="580.00", documento="A-103")],
             aplicaciones=[dict(documento_id=a103.id, importe="580.00", tercero_id=t["EPA"], clase="nota", iva="80.00")])
    venta("A-104", t["TES"], T, "2320.00", "320.00", 5, "PUE")
    compra("F-8840", t["STM"], S, "601-03-000", "4640.00", "640.00", 1)
    compra("R-310", t["RIG"], R, "601-04-000", "3480.00", "480.00", 6)
    compra("R-322", t["RIG"], R, "601-04-000", "5800.00", "800.00", 7)
    compra("FL-77", t["FLI"], F, "601-05-000", "1160.00", "160.00", 11, "PUE")
    compra("F-8851", t["STM"], S, "601-03-000", "2320.00", "320.00", 20)
    # Los tres estados del mes
    importa(BBVA, "12312.00", BB, nombre="bbva_dic.csv", **DIC)
    importa(BANORTE, "0.00", BN, nombre="banorte_dic.csv", **DIC)
    importa(TARJETA, "0.00", TDC, nombre="tarjeta_dic.csv", signo=-1, **DIC)
    with en():
        fondo = FondoCaja.objects.get(clave="CAJA-01")
        r = caja.fondear(fondo, _mov("M-0101"), "Vale de fondo fijo firmado")
    pub(r)                                                                                           # fondo de caja 3,000
    pub(identifica("N-0101", "prestamo", clave="P-01", evidencia="Contrato de mutuo P-01"))   # préstamo del socio 50,000
    pub(identifica("M-0102", "cobro", [("A-102", "5800.00"), ("A-103", "2900.00")]))      # cobro EPA 8,700
    pub(identifica("N-0103", "cobro", [("A-104", "2320.00")]))                            # cobro de contado
    # Anticipo de Talleres Escobedo: su CFDI y el renglón del banco que lo respalda
    entra("AN-01")
    r = identifica("M-0104", "anticipo", clave=str(u("AN-01")), evidencia="CFDI AN-01 y ficha de depósito")
    salida["prop_anticipo"] = r.propuesta
    pub(r)
    pub(identifica("M-0105", "cobro", [("A-101", "6000.00")]))                            # parcialidad 2 de A-101
    pub(identifica("N-0202", "pago", [("FL-77", "1160.00")]))
    pub(identifica("M-0203", "pago", [("R-310", "3480.00"), ("R-322", "4520.00")]))
    pub(identifica("M-0204", "traspaso", desglose=[(BN, "5000.00", "Traspaso a Banorte")], clave="TR-01", evidencia="Instrucción del cliente"))
    identifica("N-0204", "traspaso", desglose=[(BB, "5000.00", "Traspaso de BBVA")], clave="TR-01", evidencia="Instrucción del cliente")
    pub(identifica("M-0205", "impuestos", desglose=[("216-04-000", "1500.00", "ISR retenido de noviembre"), ("216-10-000", "1600.00", "IVA retenido de noviembre")],
                   evidencia="Acuse de la declaración de noviembre"))
    for folio in ("A-105", "EG-01"):                                                                 # factura por el total y aplicación del anticipo
        entra(folio)
        valida(folio)
    # Tarjeta: tres cargos (uno sin CFDI → no deducible) y su pago desde BBVA
    pub(identifica("T-01", "tarjeta", desglose=[("601-06-000", "1000.00", "Gasolina G-5521"), (A8, "160.00", "IVA")], evidencia="CFDI G-5521"))
    pub(identifica("T-02", "tarjeta", desglose=[("601-08-000", "500.00", "Software SW-901"), (A8, "80.00", "IVA")], evidencia="CFDI SW-901"))
    pub(identifica("T-03", "tarjeta", desglose=[("601-99-000", "450.00", "Restaurante sin CFDI")], evidencia="Voucher; sin CFDI"))
    pub(identifica("M-0207", "traspaso", desglose=[(TDC, "2190.00", "Pago de la tarjeta ···9015")], clave="TDC-DIC", evidencia="Estado de la tarjeta"))
    identifica("T-04", "traspaso", desglose=[(BB, "2190.00", "Pago recibido de BBVA")], clave="TDC-DIC", evidencia="Estado de la tarjeta")
    # Caja chica: consumo con vales (uno sin comprobante) y reposición
    with en():
        caja.capturar_vale(fondo, "V-01", date(2026, 12, 18), "Papelería", "601-07-000", "348.00", iva="48.00", comprobante="CFDI P-881")
        caja.capturar_vale(fondo, "V-02", date(2026, 12, 19), "Comida del personal", "601-07-000", "350.00")
        consumo = caja.proponer_consumo(fondo, date(2026, 12, 20), "DC-01")
    publica(consumo, "contador")
    with en():
        r = caja.reponer(fondo, _mov("M-0206"), "Vales V-01 y V-02")
    pub(r)
    # Depósito sin identificar: aclaración y, con la aprobación del contador, a 205-99
    with en():
        acl = bancos.pedir_aclaracion(_mov("N-0106"), "Depósito en efectivo sin referencia: ¿de qué cliente es?")
    with en("contador"):
        r = bancos.aprobar_por_identificar(acl, "El cliente no respondió antes del cierre")
    pub(r)
    # Cheque 0012 a STM por F-8840, entregado el 30/12: el banco aún no lo refleja
    with en():
        salida["partida"], r = bancos.emitir_cheque(CuentaBancaria.objects.get(cuenta_id=BB), "0012", date(2026, 12, 30), "4640.00",
                                              [(_doc("F-8840"), D("4640.00"))], "Póliza cheque 0012 firmada de recibido")
    pub(r)
    pub(identifica("M-0209", "comision", desglose=[("601-20-000", "250.00", "Comisión"), (A8, "40.00", "IVA")], evidencia="CFDI del banco"))
    return salida
