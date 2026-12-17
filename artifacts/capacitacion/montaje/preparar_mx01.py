"""Estado de arranque de la grabación · Servicios Norte (MX-01), diciembre de 2026, fecha operativa 08/12/2026.

Reutiliza la demostración F04 sin cambiar el producto: corre su escenario (empresa, catálogo, terceros, apertura de 30,000.00)
y se detiene antes de su paso 1. Luego, como en ese paso, el auxiliar valida V-001 y G-001 una por una y el contador registra
BBVA ···4471 y el fondo de caja; los metadatos de los recibidos del 01 al 07/12 ya están cargados. V-002, los metadatos de emitidos, el estado de BBVA y el layout del cliente quedan como archivos para subirlos en cámara.

Uso (sólo contra la base de grabación; reinicia sus datos):
  DB_NAME=grab_main ORIGINALES_DIR=… RESPALDOS_DIR=… python manage.py shell -c "exec(open('artifacts/capacitacion/montaje/preparar_mx01.py').read())"
"""
import os
from pathlib import Path

from django.conf import settings
from django.test import override_settings

from libro.management.commands.demo_f04 import A, BANCO, CAJA, DIC, Command as F04
from django.core.files.uploadedfile import SimpleUploadedFile

from libro.sintetico import MX01_BANCO, estado_csv, metadatos_sat, p1

assert settings.DATABASES["default"]["NAME"].startswith("grab_"), "Sólo contra una base de grabación (grab_*)"
INSUMOS = Path(os.environ.get("INSUMOS_DIR", "artifacts/capacitacion/montaje/insumos"))
INSUMOS.mkdir(parents=True, exist_ok=True)


class Alto(Exception):
    pass


class Prep(F04):
    def titulo(self, t):
        raise Alto(t)


c = Prep()
c.resultados = []
with override_settings(FECHA_OPERATIVA="2026-12-08"):
    try:
        c.recorrido()
    except Alto:
        pass
    u = c.u
    aux, con = c.cliente(u["aux_norte"]), c.cliente(u["contador"])
    P = p1()
    for clave in ("V-001", "G-001"):
        c.cargar(aux, A, P[clave])
        c.validar_en_pantalla(aux, A, clave, DIC)
    con.post(f"{A}/bancos/alta/", {"cuenta": BANCO, "banco": "BBVA", "alias": "BBVA ···4471", "terminacion": "4471", "tipo": "banco"}, follow=True)
    # Metadatos del SAT de los recibidos del 01 al 07/12 (G-001): ya los cargó el auxiliar ayer.
    aux.post(f"{A}/facturas/", {"metadatos": SimpleUploadedFile("metadatos_recibidos_2026-12-01_07.txt", metadatos_sat([P["G-001"][1]])),
                                "sentido": "recibido", "desde": "2026-12-01", "hasta": "2026-12-07"}, follow=True)
    con.post(f"{A}/bancos/caja/abrir/", {"clave": "CAJA-01", "cuenta": CAJA, "custodio": "Recepción", "monto": "1000.00"}, follow=True)

nombre, xml = P["V-002"]
(INSUMOS / nombre).write_bytes(xml)
(INSUMOS / "metadatos_emitidos_2026-12-01_07.txt").write_bytes(metadatos_sat([P["V-001"][1], P["V-002"][1]]))
movs = MX01_BANCO + [("MB-05", "2026-12-07", "DEPOSITO EN EFECTIVO SIN REFERENCIA", "0", "5000.00")]
(INSUMOS / "BBVA_4471_2026-12-01_07.csv").write_bytes(estado_csv(movs, "30000.00", fecha_ini="2026-12-01", fecha_fin="2026-12-07"))
(INSUMOS / "layout_servicios_norte_2026-12-07.csv").write_bytes(
    b"mov_id,linea,folio,importe_aplicado,evidencia\r\n"
    b"MB-01,1,V-002,11600.00,Correo de Servicios Norte del 07/12: el SPEI de Operadora SASB paga V-002\r\n"
    b"MB-02,1,G-001,2900.00,Correo de Servicios Norte del 07/12: transferencia a Servicios Regio por G-001\r\n"
    b"MB-05,1,,5000.00,Correo de Servicios Norte del 07/12: no saben de quien es el deposito\r\n")
print("Listo · insumos en", INSUMOS, sorted(p.name for p in INSUMOS.iterdir()))
