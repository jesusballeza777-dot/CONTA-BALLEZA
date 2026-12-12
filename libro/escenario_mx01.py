"""MX-01 por el camino real (biblia §15.5 · laboratorio MX-01 · perfil P1), con datos sintéticos.

Servicios Norte, diciembre de 2026: apertura de 30,000.00; V-001 y V-002 a Operadora SASB (12,000.00 cada una, PPD);
G-001 de Servicios Regio (5,800.00, PPD); y el corte bancario del 01 al 07/12 con sus cuatro movimientos:

    I-01  MB-01  cobro de 11,600.00 a V-002          E-01  MB-02  pago de 2,900.00 a G-001
    D-04  MB-03  fondeo de caja chica por 1,000.00   E-02  MB-04  comisión de 100.00 + IVA 16.00

Cada póliza pasa por `contabilizar()` con la decisión de una persona. Lo usan las pruebas de F06 y `make demo-f06`:
resultado 15,589.66; activo 51,800.00 = pasivo 6,210.34 + capital 45,589.66; flujo de operación 8,584.00.
"""
from datetime import date

from . import bancos, caja, terceros
from .contabilidad import linea
from .escenario_fx import Recorrido
from .models import FondoCaja, MovimientoBancario
from .sintetico import MX01_BANCO, OPERADORA_SASB, SERVICIOS_REGIO, p1

PER = "2026-12"
BANCO, CAJA, CAPITAL = "102-01-001", "101-01-000", "301-01-000"
COMISION, IVA_PAGADO = "601-20-000", "118-01-000"


def mx01(empresa, contador, auxiliar, tras_validar=None):
    """Recorre MX-01 en `empresa` (ya con catálogo, mapa aprobado y criterios del despacho). Devuelve el recorrido."""
    k = Recorrido(empresa, contador, auxiliar, tras_validar=tras_validar)
    with k.en("contador", PER):
        terceros.alta_tercero(rfc=OPERADORA_SASB[0], nombre="Operadora SASB", roles=("cliente",))
        terceros.alta_tercero(rfc=SERVICIOS_REGIO[0], nombre="Servicios Regio", roles=("proveedor",))
        bancos.alta_cuenta_bancaria(BANCO, "BBVA", "BBVA ···4471", "4471")
        caja.abrir_fondo("CAJA-01", CAJA, "Recepción", "1000.00")
    k.directa("AP-00", "apertura", date(2026, 11, 30), "Apertura", ("APERTURA", PER, 1, "Apertura"),
              [linea(BANCO, debe="30000.00"), linea(CAPITAL, haber="30000.00")], PER, rol="contador", evidencia="Balanza inicial firmada")
    docs = p1()
    for nombre, clave in (("D-01", "V-001"), ("D-02", "V-002"), ("D-03", "G-001")):
        k.entra(*docs[clave], PER)
        k.valida(nombre, clave, PER)
    k.importa(BANCO, "bbva_2026-12-07.csv", MX01_BANCO, "30000.00", PER, fecha_ini="2026-12-01", fecha_fin="2026-12-07")
    k.banco("I-01", "MB-01", "cobro", PER, aplicaciones=[("V-002", "11600.00")], origen="cliente",
            evidencia="Correo del cliente con la relación de pagos")
    k.banco("E-01", "MB-02", "pago", PER, aplicaciones=[("G-001", "2900.00")], evidencia="Comprobante de la transferencia")
    with k.en("auxiliar", PER):
        fondeo = caja.fondear(FondoCaja.objects.get(clave="CAJA-01"), MovimientoBancario.objects.get(mov_id="MB-03"),
                              "Vale de fondo fijo firmado por Recepción")
    k.publica("D-04", fondeo.propuesta, PER)
    k.banco("E-02", "MB-04", "comision", PER, desglose=[(COMISION, "100.00", "Comisión por manejo de cuenta"), (IVA_PAGADO, "16.00", "IVA de la comisión")],
            evidencia="CFDI de la comisión del banco")
    return k
