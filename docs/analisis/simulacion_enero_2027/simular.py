"""Simulación de enero de 2027 de Refacciones del Centro Norte (RCN1905153K7), operada por personas.

El volumen es el del laboratorio GEN-VOL de la biblia: 100 ventas, 150 compras y 120 movimientos aplicados. A eso se suman
hechos de la vida diaria que el laboratorio no trae:
  - los REP de lo cobrado y pagado en parcialidades (PPD);
  - compras con la clave genérica 01010101;
  - caja chica con vales;
  - una segunda cuenta bancaria, con su traspaso, comisiones e IVA y un depósito sin referencia;
  - la relación de CxC y CxP que manda el cliente.

Cada acción humana pasa por la pantalla que usaría una persona: Django test Client contra una base desechable `sim_*`.
Lo que hoy se hace fuera del sistema (portal del SAT, banca en línea, correo, Excel) se anota aparte. Cada acción lleva su
tiempo estimado con un modelo de operador tipo KLM (ver TIEMPOS y LECTURA): son estimaciones para comparar, no mediciones.

Desde F14 la simulación usa los caminos nuevos: el estado bancario se sube por el buzón tal como lo da el banco (sin limpiarlo
en Excel), la plantilla del layout se baja en Excel con candidatos (AG-02 determinista), la relación de cartera del cliente se
compara desde su Excel y deja el borrador del correo, la cédula de conciliación se exporta, la ficha ágil pliega lo igual a la
última validada y, con la IA en observación (SIM_IA=simulado, por omisión), AG-05 y AG-09 marcan la ficha antes de validar.
Las decisiones del contador que F14 deja pendientes (ficha ágil y muestreo) se toman al inicio como SUPUESTOS rotulados de la
simulación; la evidencia de la confirmación del cliente (pregunta 9) y la tolerancia de redondeo (decisión 10) siguen pendientes.

Desde F15 la jornada es la rutina D+1: CFDI, estado bancario y layout de la tesorería entran juntos y después se abre
«Por validar»; un CFDI PUE pagado el mismo día sale en UNA propuesta combinada que valida el contador (DEC-38). Las reglas
bancarias, las cuentas de función del costo y el RFC de cada banco se dejan aprobados en el arranque (una vez, como supuesto
rotulado del estado estable: los aprueba el contador con el histórico del cliente). La relación de vales y el reporte de almacén
entran por el buzón, el CFDI mensual de cada banco se liga a sus comisiones, los acuses se leen por reglas y se cotejan contra la
hoja del papel revisado, la DIOT parte de la sugerencia por tercero y los seguimientos del cierre parten de su borrador.
SIM_ORDEN=semanal corre el mismo mes con el orden anterior (cada CFDI se valida antes de que llegue su banco): sirve para
comprobar que la balanza, la cartera y el papel de IVA salen idénticos al centavo con y sin la propuesta combinada.

Datos sintéticos siempre. No se envía nada al SAT ni a terceros.

Uso (desde la raíz del repositorio, con una base desechable):
    DB_NAME=sim_enero ORIGINALES_DIR=/tmp/x/o RESPALDOS_DIR=/tmp/x/r DESPACHO_HOY=2027-02-05 DESPACHO_IA_PROVEEDOR=ninguno \\
        python docs/analisis/simulacion_enero_2027/simular.py [carpeta_de_salida]
    SIM_IA=ninguno corre el mismo mes con la IA apagada (sin señales): todo debe funcionar igual.
"""
import csv
import html
import io
import json
import os
import re
import sys
import time
from collections import Counter, defaultdict
from datetime import date
from decimal import Decimal as D
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO))
os.chdir(REPO)
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
if not os.environ.get("DB_NAME", "").startswith("sim_"):
    sys.exit("La simulación sólo corre en una base desechable cuyo nombre empiece con «sim_» (DB_NAME).")

import django  # noqa: E402

django.setup()

import openpyxl  # noqa: E402
from django.contrib.auth import get_user_model  # noqa: E402
from django.core.files.uploadedfile import SimpleUploadedFile  # noqa: E402
from django.core.management import call_command  # noqa: E402
from django.db.models import Sum  # noqa: E402
from django.test import Client  # noqa: E402
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side  # noqa: E402
from openpyxl.utils import get_column_letter  # noqa: E402

from despacho.contexto import contexto_empresa  # noqa: E402
from despacho.models import PerfilUsuario  # noqa: E402
from despacho.servicios import confirmar_perfil, crear_empresa, dar_acceso_dueno  # noqa: E402
from libro import bancos, catalogo, cierre, clasificacion, consultas, fiscal as fiscal_  # noqa: E402
from libro.contabilidad import clave_idempotente, contabilizar, huella_propuesta, linea, propuesta  # noqa: E402
from libro.models import (AclaracionBancaria, BorradorMensaje, ComparacionExterna, CuentaBancaria, DocumentoCartera,  # noqa: E402
                          DocumentoFiscal, Entrega, EnvioSat, FondoCaja, FuenteArchivo, Insumo, MovimientoBancario, Muestra, MuestraPoliza,
                          Paquete, Poliza, PolizaLinea, Propuesta, Rectificacion, ReglaBanco, ReglaClasificacion, SeguimientoRep,
                          SenalPropuesta, Tercero)
from libro.sintetico import NOMBRES, RCN, concepto, gen_vol, metadatos_sat, uuid_sintetico, xml_cfdi, zip_de  # noqa: E402

SALIDA = Path(sys.argv[1] if len(sys.argv) > 1 else REPO / "docs/analisis/simulacion_enero_2027/salida").resolve()
PER = "2027-01"
BASE = f"/e/{RCN}/{PER}"
YO = (RCN, NOMBRES[RCN])
CLAVE = "x"
BBVA, BANORTE, CAJA, CAPITAL = "102-01-001", "102-01-002", "101-01-000", "301-01-000"
IVA_ACRED_PAGADO = "118-01-000"
VIVAS = ("preparada", "en_revision", "devuelta")
SEMANAS = [(date(2027, 1, 1), date(2027, 1, 7)), (date(2027, 1, 8), date(2027, 1, 14)), (date(2027, 1, 15), date(2027, 1, 21)),
           (date(2027, 1, 22), date(2027, 1, 31))]

# ════════════════════════════════════════════════════════════════════ Modelo de tiempo (segundos de operador)
# Valores tipo KLM (Card, Moran y Newell) redondeados para trabajo de oficina. No son mediciones de personas: sirven para
# comparar dónde se va el tiempo y cuánto ahorraría cada mejora con la misma vara. La sensibilidad se reporta a ±30 %.
TIEMPOS = {
    "pantalla": 2.5,      # abrir una pantalla y ubicarse
    "clic": 1.3,          # apuntar y hacer clic (o atajo de teclado)
    "corto": 4.0,         # capturar un campo corto (importe, folio, fecha, cuenta)
    "texto": 12.0,        # redactar una evidencia o nota de una línea
    "lista": 3.0,         # elegir en una lista desplegable
    "archivo": 10.0,      # elegir un archivo en el diálogo del sistema operativo
    "descarga": 6.0,      # descargar y guardar un archivo en la carpeta del cliente
}
# Lectura y decisión de una ficha antes de validarla (lo que más pesa), por tipo de propuesta.
LECTURA = {"venta": 15.0, "cfdi_regla": 18.0, "cfdi_n3": 25.0, "cfdi_manual": 45.0, "banco_layout": 20.0, "banco_manual": 25.0,
           "caja": 40.0, "otra": 25.0,
           "combinada": 30.0}    # F15.1 · la ficha combinada se lee como la del CFDI más la del renglón del banco, menos lo repetido
# F14.6 · MA-04 · Una ficha plegada (lo igual a la última validada del mismo RFC y regla) se lee en menos tiempo. El factor sale del
# modelo del análisis (MA-04: 35 % menos de lectura). Una ficha con una cuenta o un IVA distinto, de un tercero nuevo o con una marca
# de la IA no se pliega y se lee completa.
FACTOR_PLEGADA = 0.65
# Supuestos de la simulación para las decisiones que F14 deja al contador (docs/analisis/decisiones_automatizacion.md). NO son la
# decisión: el contador la toma en «Parámetros». Sin ellos la ficha sale completa y la muestra se detiene (MUE-PENDIENTE).
SUPUESTOS_F14 = {"ficha.agil": "plegada", "muestreo.porcentaje": "5", "muestreo.criterio": "ponderado"}
FUENTE_SUPUESTO = "Supuesto de la simulación F14 · decisión pendiente del contador (docs/analisis/decisiones_automatizacion.md)"
IA_SIM = os.environ.get("SIM_IA", "simulado")
if IA_SIM not in ("simulado", "ninguno"):
    sys.exit("SIM_IA es «simulado» (IA en observación desde el día 1) o «ninguno» (IA apagada).")
# F15.1 · «d1»: CFDI, banco y layout entran juntos y después se valida (rutina D+1; PUE del mismo día → propuesta combinada).
# «semanal»: el orden anterior (los CFDI se validan antes de que llegue el banco), para comparar al centavo.
ORDEN = os.environ.get("SIM_ORDEN", "d1")
if ORDEN not in ("d1", "semanal"):
    sys.exit("SIM_ORDEN es «d1» (rutina D+1 con propuesta combinada) o «semanal» (cada CFDI se valida antes que su banco).")
# F15 · Lo que el contador deja aprobado en el arranque con el histórico del cliente (una vez; supuesto rotulado del estado estable).
FUENTE_F15 = "Supuesto de la simulación F15 · arranque con el histórico del cliente (lo aprueba el contador una vez)"
REGLAS_F15 = [("COMISION", "comision", "601-20-000", False), ("IVA COMISION", "comision", "118-01-000", False),
              ("RETIRO EFECTIVO FONDO FIJO", "fondeo", None, True), ("RETIRO REPOSICION CAJA CHICA", "reposicion", None, True)]
FUNCIONES_F15 = [("costo.ventas", "501-01-000"), ("inventario.mercancia", "115-01-000")]
BANCOS_RFC = {"102-01-001": ("BSU830831AB1", "BANCO SINTETICO UNO"), "102-01-002": ("BSD920315CD2", "BANCO SINTETICO DOS")}


class Bitacora:
    """Registro de acciones humanas: una fila por acción, con rol, módulo, tipo y segundos estimados."""

    def __init__(self):
        self.filas, self.semana = [], 0

    def anota(self, rol, usuario, modulo, tarea, tipo, segundos, detalle="", url="", estado="", dentro=True):
        self.filas.append(dict(n=len(self.filas) + 1, semana=self.semana, rol=rol, usuario=usuario, modulo=modulo, tarea=tarea, tipo=tipo,
                               dentro_del_sistema="sí" if dentro else "no", segundos=round(segundos, 1), estado=estado, url=url,
                               detalle=str(detalle)[:300]))


BIT = Bitacora()
COMPROBACIONES = []
HALLAZGOS = []        # lo que la simulación encontró al operar (fricciones, rechazos, huecos), para el análisis


def comprueba(ok, que, dato=""):
    COMPROBACIONES.append(dict(ok=bool(ok), que=que, dato=str(dato)))
    print(("  ✓ " if ok else "  ✗ ") + que + (f" · {dato}" if dato else ""))


def hallazgo(clave, texto, dato=""):
    HALLAZGOS.append(dict(clave=clave, texto=texto, dato=str(dato)[:400]))


def t(pantalla=1, clic=0, corto=0, texto=0, lista=0, archivo=0, descarga=0, lectura=0.0):
    return (pantalla * TIEMPOS["pantalla"] + clic * TIEMPOS["clic"] + corto * TIEMPOS["corto"] + texto * TIEMPOS["texto"]
            + lista * TIEMPOS["lista"] + archivo * TIEMPOS["archivo"] + descarga * TIEMPOS["descarga"] + lectura)


def formularios(contenido):
    return [m.group(0) for m in re.finditer(r"<form\b[^>]*>.*?</form>", contenido, re.S)]


def ocultos(contenido, accion=None, form_id=None, contiene=None):
    """Campos ocultos del formulario que lleva `accion` (o el id, o un texto): lo que la página trae y la persona envía."""
    for f in formularios(contenido):
        if accion and not re.search(rf'name="accion" value="{re.escape(accion)}"', f):
            continue
        if form_id and f'id="{form_id}"' not in f[:500]:
            continue
        if contiene and contiene not in f:
            continue
        datos = {}
        for i in re.finditer(r"<input\b[^>]*>", f):
            tag = i.group(0)
            if 'type="hidden"' not in tag:
                continue
            n, v = re.search(r'name="([^"]*)"', tag), re.search(r'value="([^"]*)"', tag)
            if n and n.group(1) != "csrfmiddlewaretoken":
                datos[n.group(1)] = html.unescape(v.group(1)) if v else ""
        return datos
    return None


def faltantes(contenido):
    """Los «faltantes» de un papel fiscal o de la DIOT: clave, si tiene formulario para decidir y sus opciones."""
    salida = []
    for m in re.finditer(r'id="falta_\d+" data-clave="([^"]*)">(.*?)(?=id="falta_\d+" data-clave=|<h2|\Z)', contenido, re.S):
        bloque = m.group(2)
        opciones = re.findall(r'<option value="([^"]*)">([^<]*)</option>', bloque)
        texto = html.unescape(re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", bloque.split("<form")[0]))).strip()
        salida.append(dict(clave=html.unescape(m.group(1)), opciones=opciones, decidible='value="resolver"' in bloque, texto=texto[:240]))
    return salida


def mensajes(contenido):
    """Los avisos que el sistema muestra tras una acción (éxito, aviso, error), como los lee la persona."""
    bloque = re.search(r'<ul class="msgs"[^>]*>(.*?)</ul>', contenido, re.S)
    if not bloque:
        return []
    return [html.unescape(re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", x))).strip() for x in re.findall(r"<li[^>]*>(.*?)</li>", bloque.group(1), re.S)]


class Persona:
    """Una persona con su sesión: cada GET o POST que hace queda en la bitácora con su tiempo estimado."""

    def __init__(self, usuario, rol):
        self.usuario, self.rol = usuario, rol
        self.c = Client()
        self.c.force_login(get_user_model().objects.get(username=usuario))

    def url(self, ruta):
        return ruta if ruta.startswith("/") else f"{BASE}/{ruta}"

    def ver(self, ruta, modulo, tarea, segundos=None, lectura=0.0, anotar=True, **get):
        r = self.c.get(self.url(ruta), get or None)
        if anotar:
            BIT.anota(self.rol, self.usuario, modulo, tarea, "consulta", segundos if segundos is not None else t(lectura=lectura), url=ruta,
                      estado=r.status_code)
        if r.status_code != 200:
            print(f"    ! {self.usuario} GET {ruta} → {r.status_code}")
        return r

    def baja(self, ruta, modulo, tarea, destino, **get):
        """Descarga un archivo y lo guarda en la carpeta del cliente (reportes/)."""
        r = self.c.get(self.url(ruta), get or None)
        BIT.anota(self.rol, self.usuario, modulo, tarea, "descarga", t(pantalla=0, clic=1, descarga=1), url=ruta, estado=r.status_code,
                  detalle=destino)
        if r.status_code == 200:
            p = SALIDA / "reportes" / destino
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(b"".join(r.streaming_content) if getattr(r, "streaming", False) else r.content)
        else:
            print(f"    ! descarga {ruta} → {r.status_code}")
            hallazgo("descarga", f"No se pudo descargar {ruta}", r.status_code)
        return r

    def envia(self, ruta, datos, modulo, tarea, segundos, tipo="captura", archivos=None, detalle="", seguir=True):
        payload = dict(datos)
        for k, (nombre, contenido) in (archivos or {}).items():
            payload[k] = SimpleUploadedFile(nombre, contenido)
        r = self.c.post(self.url(ruta), payload, follow=seguir)
        msg = " | ".join(m for m in mensajes(r.content.decode(errors="replace")) if not RESTO.match(m)) if seguir else ""
        BIT.anota(self.rol, self.usuario, modulo, tarea, tipo, segundos, detalle=detalle or msg, url=ruta, estado=r.status_code)
        if r.status_code >= 400:
            print(f"    ! {self.usuario} POST {ruta} → {r.status_code} {msg[:200]}")
        return r, msg


INV_INICIAL = D("1600000.00")     # inventario al 31/12/2026 en la balanza de apertura (dato sintético)


def acuse_pdf(folio, fecha, importe, concepto, rfc):
    """El acuse que da el portal del SAT (sintético, con capa de texto como los de docs/anexos/evaluacion/AG-11)."""
    from reportlab.pdfgen import canvas
    b = io.BytesIO()
    c = canvas.Canvas(b)
    for i, txt in enumerate(("SERVICIO DE ADMINISTRACION TRIBUTARIA (documento sintetico)", "Acuse de recibo de la declaracion",
                             f"RFC {rfc}", f"Numero de operacion {folio}", f"Fecha de presentacion {fecha}", "Ejercicio 2027 Periodo Enero",
                             f"Concepto {concepto} · Tipo Normal", f"Importe a cargo {importe}")):
        c.drawString(72, 760 - 18 * i, txt)
    c.save()
    return b.getvalue()
RESTO = re.compile(r"^Póliza \S+ publicada: \S+\. Sólo esa\.$")


def fuera(rol, usuario, modulo, tarea, minutos, detalle=""):
    """Trabajo que hoy ocurre fuera del sistema (portal del SAT, banca en línea, correo, Excel)."""
    BIT.anota(rol, usuario, modulo, tarea, "fuera del sistema", minutos * 60, detalle=detalle, dentro=False)


# ════════════════════════════════════════════════════════════════════ Estilo de los Excel que se entregan
AZUL, GRIS = PatternFill("solid", fgColor="1F3A5F"), PatternFill("solid", fgColor="EEF1F5")
FINO = Side(style="thin", color="C8CED6")
MXN = '#,##0.00;[Red]-#,##0.00'


ARIAL = "Arial"


def hoja(wb, titulo, encabezado, filas, anchos=None, formatos=None, nota=None, primera=False):
    """Una hoja con título, encabezado azul y renglones alternados. Un texto que empieza con «=» es fórmula (recalcula en Excel).
    Devuelve la hoja; `h.primer_renglon` es el renglón del primer dato."""
    h = wb.active if primera else wb.create_sheet(titulo)
    h.title = titulo
    r0 = 1
    notas = ([nota] if isinstance(nota, str) else list(nota)) if nota else []
    for i, n in enumerate(notas):
        h.cell(row=r0 + i, column=1, value=n).font = Font(name=ARIAL, bold=i == 0, size=12 if i == 0 else 10, color="1F3A5F" if i == 0 else "444444")
    r0 += len(notas) + (1 if notas else 0)
    for j, e in enumerate(encabezado, 1):
        c = h.cell(row=r0, column=j, value=e)
        c.font, c.fill, c.alignment = Font(name=ARIAL, bold=True, color="FFFFFF"), AZUL, Alignment(horizontal="center", vertical="center", wrap_text=True)
    for i, f in enumerate(filas, r0 + 1):
        for j, v in enumerate(f, 1):
            c = h.cell(row=i, column=j, value=float(v) if isinstance(v, D) else v)
            c.border, c.font = Border(bottom=FINO), Font(name=ARIAL, size=10, bold=isinstance(f[0], str) and f[0].startswith("Total"))
            if formatos and j - 1 < len(formatos) and formatos[j - 1]:
                c.number_format = formatos[j - 1]
            if (i - r0) % 2 == 0:
                c.fill = GRIS
    for j, a in enumerate(anchos or [], 1):
        h.column_dimensions[get_column_letter(j)].width = a
    h.freeze_panes = h.cell(row=r0 + 1, column=1)
    h.primer_renglon = r0 + 1
    return h


def guarda(wb, carpeta, nombre):
    p = SALIDA / carpeta / nombre
    p.parent.mkdir(parents=True, exist_ok=True)
    wb.save(p)
    return p


def xlsx_bytes(wb):
    b = io.BytesIO()
    wb.save(b)
    return b.getvalue()


# ════════════════════════════════════════════════════════════════════ El mundo del cliente (datos sintéticos)
class Mundo:
    """Lo que ocurre en la empresa durante enero: CFDI, banco, caja chica y sus propias relaciones de CxC y CxP."""

    def __init__(self):
        self.gv = gen_vol()
        base = REPO / "docs/anexos/casos/GEN-VOL"
        self.aplicaciones = list(csv.DictReader(open(base / "aplicaciones.csv", encoding="utf8")))
        self.compras_csv = list(csv.DictReader(open(base / "compras.csv", encoding="utf8")))
        self.clientes, self.proveedores = self.gv["clientes"], self.gv["proveedores"]
        self.ventas = {f: (r, x) for f, r, x in self.gv["ventas"]}
        self.compras = {f: (r, x) for f, r, x in self.gv["compras"]}
        self.uuid = lambda folio: str(uuid_sintetico(f"GEN-VOL/{folio}"))
        self._extras()
        self._reps()
        self._bancos()
        self._caja()

    def _extras(self):
        """Compras con clave genérica 01010101: la clave de producto no dice qué es, así que una persona las clasifica."""
        extras = [("X-001", "2027-01-05", "P-05", "Servicio de jardinería de enero", "2800.00"),
                  ("X-002", "2027-01-06", "P-09", "Mantenimiento a equipo de aire acondicionado", "4500.00"),
                  ("X-003", "2027-01-12", "P-05", "Servicio de jardinería adicional", "1200.00"),
                  ("X-004", "2027-01-13", "P-12", "Material de limpieza", "1850.00"),
                  ("X-005", "2027-01-18", "P-09", "Mantenimiento correctivo a aire acondicionado", "3200.00"),
                  ("X-006", "2027-01-20", "P-12", "Material de limpieza", "1640.00"),
                  ("X-007", "2027-01-26", "P-05", "Servicio de jardinería, poda", "950.00"),
                  ("X-008", "2027-01-27", "P-12", "Material de limpieza y sanitizante", "2210.00")]
        self.cuenta_extra = {"jardinería": "601-03-000", "aire acondicionado": "601-03-000", "limpieza": "601-07-000"}
        self.extras = {}
        for folio, fecha, prov, desc, sub in extras:
            serie, num = folio.split("-")
            x = xml_cfdi(uuid=uuid_sintetico(f"SIM-ENE/{folio}"), emisor=self.proveedores[prov], receptor=YO, fecha=f"{fecha}T12:00:00",
                         serie=serie, folio=num, metodo="PUE", forma="03", conceptos=[concepto(desc, sub, clave="01010101", unidad="E48")])
            self.extras[folio] = (dict(folio=folio, fecha=fecha, tercero=prov, descripcion=desc, subtotal=D(sub)), x)

    def _reps(self):
        """REP (complemento de pago 2.0) de cada cobro o pago de un documento PPD. Dos proveedores no lo emiten (hallazgo fiscal)."""
        self.reps_emitidos, self.reps_recibidos, self.sin_rep = [], [], []
        omitidos = {"P-17", "P-31"}
        pagado_doc, parcialidad = defaultdict(D), Counter()
        for a in sorted(self.aplicaciones, key=lambda x: (x["fecha"], x["mov_id"])):
            doc_folio = a["documento"]
            es_venta = doc_folio.startswith("V-")
            fila = (self.ventas if es_venta else self.compras)[doc_folio][0]
            if fila["metodo"] != "PPD":
                continue
            total = D(fila["total"] if es_venta else fila["neto"])
            pagado = D("5000.00") if doc_folio == "V-090" else D(a["importe_aplicado"])     # F10 · REP por 5,000; el banco aplica 5,800
            if not es_venta and fila["tercero"] in omitidos:
                self.sin_rep.append(doc_folio)
                continue
            anterior = total - pagado_doc[doc_folio]
            pagado_doc[doc_folio] += pagado
            parcialidad[doc_folio] += 1
            serie, folio = doc_folio.split("-")
            emisor = YO if es_venta else self.proveedores[fila["tercero"]]
            receptor = self.clientes[fila["tercero"]] if es_venta else YO
            rep_folio = f"{'RP' if es_venta else 'PP'}-{a['mov_id'][3:]}"
            x = xml_cfdi(uuid=uuid_sintetico(f"SIM-ENE/REP/{doc_folio}/{a['mov_id']}"), emisor=emisor, receptor=receptor,
                         fecha=f"{a['fecha']}T18:00:00", serie=rep_folio.split("-")[0], folio=rep_folio.split("-")[1], tipo="P",
                         pagos=[dict(fecha=f"{a['fecha']}T12:00:00", monto=f"{pagado:.2f}", forma="03",
                                     documentos=[dict(uuid=self.uuid(doc_folio), serie=serie, folio=folio, parcialidad=parcialidad[doc_folio],
                                                      saldo_anterior=f"{anterior:.2f}", pagado=f"{pagado:.2f}",
                                                      saldo_insoluto=f"{max(anterior - pagado, D('0')):.2f}")])])
            (self.reps_emitidos if es_venta else self.reps_recibidos).append((rep_folio, a["fecha"], x))

    def _bancos(self):
        """Estado de BBVA (los 120 movimientos del laboratorio + caja, traspaso y comisiones) y de Banorte."""
        movs = []
        for a in self.aplicaciones:
            folio = a["documento"]
            if folio.startswith("V-"):
                nombre = self.clientes[self.ventas[folio][0]["tercero"]][1]
                movs.append([a["mov_id"], a["fecha"], f"SPEI RECIBIDO {nombre}", D("0"), D(a["importe_aplicado"])])
            else:
                nombre = self.proveedores[self.compras[folio][0]["tercero"]][1]
                movs.append([a["mov_id"], a["fecha"], f"SPEI ENVIADO {nombre}", D(a["importe_aplicado"]), D("0")])
        self.vales_total = D("3544.00")
        movs += [["MB-9001", "2027-01-04", "RETIRO EFECTIVO FONDO FIJO CAJA", D("5000.00"), D("0")],
                 ["MB-9002", "2027-01-11", "TRASPASO A CUENTA BANORTE 5521", D("200000.00"), D("0")],
                 ["MB-9003", "2027-01-29", "RETIRO REPOSICION CAJA CHICA", self.vales_total, D("0")],
                 ["MB-9004", "2027-01-31", "COMISION TRANSFERENCIAS SPEI", D("600.00"), D("0")],
                 ["MB-9005", "2027-01-31", "IVA COMISION TRANSFERENCIAS SPEI", D("96.00"), D("0")],
                 ["MB-9006", "2027-01-31", "COMISION MANEJO DE CUENTA", D("350.00"), D("0")],
                 ["MB-9007", "2027-01-31", "IVA COMISION MANEJO DE CUENTA", D("56.00"), D("0")]]
        movs.sort(key=lambda m: (m[1], m[0]))
        self.bbva = movs
        self.bbva_saldo_ini = D("1500000.00")
        self.banorte = [["NB-0001", "2027-01-11", "TRASPASO RECIBIDO BBVA 4471", D("0"), D("200000.00")],
                        ["NB-0002", "2027-01-25", "DEPOSITO EN EFECTIVO SIN REFERENCIA", D("0"), D("3000.00")],
                        ["NB-0003", "2027-01-31", "COMISION SERVICIO BANCA ELECTRONICA", D("199.00"), D("0")],
                        ["NB-0004", "2027-01-31", "IVA COMISION SERVICIO BANCA ELECTRONICA", D("31.84"), D("0")]]

    def _caja(self):
        self.vales = [("V-01", "2027-01-05", "Papelería para mostrador", "601-07-000", "580.00", "80.00", "CFDI PAP-1201"),
                      ("V-02", "2027-01-08", "Gasolina camioneta de reparto", "601-06-000", "928.00", "128.00", "CFDI GAS-88123"),
                      ("V-03", "2027-01-12", "Comida con cliente", "601-99-000", "650.00", "0", ""),
                      ("V-04", "2027-01-15", "Mensajería a cliente", "601-11-000", "348.00", "48.00", "CFDI MSJ-4410"),
                      ("V-05", "2027-01-19", "Artículos de limpieza", "601-07-000", "232.00", "32.00", "CFDI LIM-3001"),
                      ("V-06", "2027-01-22", "Estacionamiento", "601-99-000", "120.00", "0", ""),
                      ("V-07", "2027-01-26", "Taxis del personal", "601-99-000", "280.00", "0", ""),
                      ("V-08", "2027-01-28", "Refacción menor para montacargas", "601-04-000", "406.00", "56.00", "CFDI REF-7781")]
        assert sum(D(v[4]) for v in self.vales) == self.vales_total

    # ── Los archivos que el cliente manda o que se bajan del SAT, por semana
    def cfdi_de_semana(self, i, sentido):
        ini, fin = SEMANAS[i]

        def dentro(f):
            return ini <= date.fromisoformat(f[:10]) <= fin
        if sentido == "emitido":
            xs = [(f"{f}.xml", x) for f, (r, x) in self.ventas.items() if dentro(r["fecha"])]
            xs += [(f"{n}.xml", x) for n, fch, x in self.reps_emitidos if dentro(fch)]
        else:
            xs = [(f"{f}.xml", x) for f, (r, x) in self.compras.items() if dentro(r["fecha"])]
            xs += [(f"{f}.xml", x) for f, (r, x) in self.extras.items() if dentro(r["fecha"])]
            xs += [(f"{n}.xml", x) for n, fch, x in self.reps_recibidos if dentro(fch)]
        return sorted(xs)

    def estado_banco_excel(self, movs, saldo_ini, ini, fin, cuenta, titular, banco="BBVA", limpio=False):
        """Estado de cuenta como lo exporta la banca en línea (encabezado del banco, número de cuenta, saldos y movimientos).
        `limpio`: lo que queda después de que la persona borra en Excel los renglones que el sistema no acepta."""
        wb = openpyxl.Workbook()
        h = wb.active
        h.title = "Movimientos"
        if not limpio:
            h.append([f"{banco} · Estado de cuenta en línea"])
            h.append(["Titular", titular])
            h.append(["Cuenta", cuenta])
        h.append(["Desde", ini.isoformat()])
        h.append(["Hasta", fin.isoformat()])
        h.append(["Saldo anterior", float(saldo_ini)])
        sel = [m for m in movs if ini <= date.fromisoformat(m[1]) <= fin]
        fin_saldo = saldo_ini + sum(m[4] - m[3] for m in sel)
        h.append(["Saldo final", float(fin_saldo)])
        h.append(["No. operacion", "Fecha operacion", "Concepto", "Referencia", "Cargo", "Abono", "Saldo"])
        saldo = saldo_ini
        for m in sel:
            saldo += m[4] - m[3]
            h.append([m[0], m[1], m[2], "", float(m[3]), float(m[4]), float(saldo)])
        return xlsx_bytes(wb), fin_saldo, sel

    def layout_excel(self, mov_ids, version=1):
        """Layout de identificación bancaria (contrato §8.1, hoja «Aplicaciones») que llena la tesorería del cliente."""
        wb = openpyxl.Workbook()
        filas = []
        for a in self.aplicaciones:
            if a["mov_id"] not in mov_ids:
                continue
            folio = a["documento"]
            if a["mov_id"] == "MB-0201":
                folio = "V-061" if version == 1 else "V-062"           # F5 · la tesorería se equivoca de factura en la v1
            es_v = folio.startswith("V-")
            terc = (self.ventas if es_v else self.compras)[folio][0]["tercero"]
            rfc = (self.clientes if es_v else self.proveedores)[terc][0]
            filas.append([a["mov_id"], 1, rfc, self.uuid(folio), folio, D(a["importe_aplicado"]), "MXN", "", "", "", "cliente",
                          "Tesorería RCN (C. Garza)", version, f"Relación de cobros y pagos de tesorería, v{version}"])
        hoja(wb, "Aplicaciones", ["mov_id", "linea", "rfc_tercero", "uuid", "folio", "importe_aplicado", "moneda_doc", "equivalencia",
                                  "saldo_anterior", "saldo_posterior", "origen", "autor", "version", "evidencia"], filas,
             anchos=[10, 6, 16, 38, 9, 14, 8, 8, 10, 10, 9, 22, 8, 40], formatos=[None, None, None, None, None, MXN], primera=True)
        return wb, len(filas)

    OPERACION_DIOT = {"115-01-000": "02", "601-04-000": "02", "601-05-000": "02", "601-06-000": "02", "601-07-000": "02", "601-10-000": "03",
                      "601-02-000": "06"}

    def tipo_operacion_diot(self, rfc):
        """Lo que la persona sabe del proveedor (qué le compra la empresa) → tipo de operación de la DIOT."""
        codigo = next((k for k, v in self.proveedores.items() if v[0] == rfc), None)
        cuentas = Counter(r["cuenta"] for r in self.compras_csv if r["tercero"] == codigo)
        if not cuentas:
            return "85"
        cuenta = cuentas.most_common(1)[0][0]
        return self.OPERACION_DIOT.get(cuenta, "85")

    def empate_diot(self, rfc):
        """¿La regla de la persona («lo que más le compra», por número de facturas) empata entre tipos de operación distintos? Entonces
        lo que elige depende del orden en que lee las facturas: no hay una sola respuesta que comparar."""
        codigo = next((k for k, v in self.proveedores.items() if v[0] == rfc), None)
        por_op = Counter(self.OPERACION_DIOT.get(r["cuenta"], "85") for r in self.compras_csv if r["tercero"] == codigo)
        top = por_op.most_common(2)
        return len(top) == 2 and top[0][1] == top[1][1]


# ════════════════════════════════════════════════════════════════════ La simulación
class Simulacion:
    def __init__(self):
        self.m = Mundo()
        SALIDA.mkdir(parents=True, exist_ok=True)
        for sub in ("insumos", "papeles", "reportes"):
            (SALIDA / sub).mkdir(exist_ok=True)
        self.medidas = {}
        self.reloj = time.time()

    def paso(self, texto):
        print(f"[{time.time() - self.reloj:7.1f} s] {texto}", flush=True)

    # ── 0 · Alta de la empresa (una vez; no es parte de la jornada del mes)
    def alta(self):
        self.paso("0 · Alta de la empresa, usuarios, catálogo, criterios y apertura (una vez)")
        call_command("migrate", verbosity=0)
        U = get_user_model()
        self.u = {}
        for nombre, socio in [("francisco", True), ("contador", False), ("aux_rcn", False), ("fiscal", False)]:
            self.u[nombre] = U.objects.create_user(nombre, password=CLAVE)
            PerfilUsuario.objects.create(usuario=self.u[nombre], es_socio=socio)
        self.e = crear_empresa(rfc=RCN, razon_social="Refacciones del Centro Norte, S.A. de C.V.", regimen="601", vigente_desde=date(2027, 1, 1),
                               creada_por=self.u["francisco"], contador=self.u["contador"], auxiliares=[self.u["aux_rcn"]], fiscalista=self.u["fiscal"])
        confirmar_perfil(self.e, self.u["contador"])
        dar_acceso_dueno(self.e, "dueno_rcn", "Portal-Enero-2027", self.u["francisco"])
        with contexto_empresa(self.e, self.u["contador"], "contador", PER):
            catalogo.aplicar_plantilla("base")
            catalogo.aprobar_mapa()
            clasificacion.cargar_criterios_del_despacho()
            p = propuesta("apertura", date(2026, 12, 31), "Apertura · balanza inicial firmada", ("APERTURA", PER, 1, "Apertura"),
                          [linea(BBVA, debe="1500000.00"), linea("115-01-000", debe=str(INV_INICIAL)), linea(CAPITAL, haber=str(D("1500000.00") + INV_INICIAL))], evidencia="Balanza al 31/12/2026 firmada por el dueño")
            contabilizar(p, clave_idem=clave_idempotente(RCN, "APERTURA", PER, 1), huella_vista=huella_propuesta(p), rfc_ruta=RCN, periodo=PER)
        self.aux, self.con = Persona("aux_rcn", "auxiliar"), Persona("contador", "contador")
        self.fis, self.dueno = Persona("fiscal", "fiscalista"), Persona("dueno_rcn", "dueño")
        BIT.semana = 0
        self.con.envia("bancos/alta/", dict(cuenta=BBVA, banco="BBVA", alias="BBVA ···4471", terminacion="4471", tipo="banco"), "Bancos",
                       "Alta de la cuenta BBVA (una vez)", t(corto=3, lista=1, clic=1))
        self.con.envia("bancos/alta/", dict(cuenta=BANORTE, banco="Banorte", alias="Banorte ···5521", terminacion="5521", tipo="banco"),
                       "Bancos", "Alta de la cuenta Banorte (una vez)", t(corto=3, lista=1, clic=1))
        self.con.envia("bancos/caja/abrir/", dict(clave="CAJA-01", cuenta=CAJA, custodio="Mostrador", monto="5000.00"), "Caja chica",
                       "Abrir el fondo fijo de caja (una vez)", t(corto=4, clic=1))
        with self.ctx("contador"):
            self.cb = {c.cuenta_id: c for c in CuentaBancaria.objects.all()}
            self.fondo = FondoCaja.objects.get(clave="CAJA-01")
        comprueba(set(self.cb) == {BBVA, BANORTE}, "Dos cuentas bancarias dadas de alta desde la pantalla")
        # F14 · Las decisiones del contador se toman en «Parámetros», con fuente y vigencia. Aquí, rotuladas como supuesto de la simulación.
        self.con.ver("parametros/", "Parámetros", "Revisar las decisiones pendientes del contador (una vez)", lectura=30)
        for clave, valor in SUPUESTOS_F14.items():
            r, msg = self.con.envia("parametros/definir/", dict(parametro=clave, valor=valor, desde="2027-01-01", fuente=FUENTE_SUPUESTO), "Parámetros",
                                    f"Decidir «{clave}» = {valor} (una vez · supuesto de la simulación)", t(pantalla=0, lista=1, corto=1, texto=1, clic=1),
                                    tipo="decisión")
            print(f"  Supuesto F14 · {msg[:140]}")
        from libro import parametros
        with self.ctx("contador"):
            vigentes = {k: parametros.decision(k, date(2027, 1, 15)) for k in list(SUPUESTOS_F14) + ["layout.evidencia_confirmacion", "redondeo.tolerancia"]}
        self.medidas["decisiones_f14"] = dict(vigentes, rotulo=FUENTE_SUPUESTO)
        print(f"  Decisiones F14 (supuestos de la simulación): {vigentes}")
        self.arranque_f15()
        if IA_SIM == "simulado":
            from django.conf import settings
            from despacho import ia
            settings.IA_PROVEEDOR = "simulado"
            ia.encender(self.u["francisco"], "Simulación F14: IA en observación desde el día 1 (señales antes de validar)")
        self.medidas["ia_sim"] = IA_SIM

    def arranque_f15(self):
        """F15 · Una vez, con el histórico del cliente: cuentas de función del costo (F15.6), RFC con que factura cada banco (F15.3) y
        reglas por concepto del banco que propone el auxiliar y aprueba el contador (F15.2). Supuesto rotulado: el estado estable."""
        for funcion, cuenta in FUNCIONES_F15:
            r, msg = self.con.envia("cuentas/", dict(accion="funcion", funcion=funcion, cuenta=cuenta, fuente=FUENTE_F15), "Cuentas",
                                    f"Definir la cuenta de función {funcion} (una vez)", t(lista=2, texto=1, clic=1), tipo="decisión")
            print(f"  Función {funcion}: {msg[:120]}")
        for cuenta, (rfc, _) in BANCOS_RFC.items():
            r, msg = self.con.envia("bancos/ligas/", dict(accion="rfc_banco", cuenta_bancaria=self.cb[cuenta].id, rfc=rfc), "Bancos",
                                    f"Anotar el RFC con que factura el banco de {cuenta} (una vez)", t(pantalla=0, corto=1, clic=1), tipo="captura")
        self.aux.ver("bancos/reglas/", "Bancos", "Abrir las reglas por concepto del banco (una vez)", lectura=10)
        for patron, naturaleza, cuenta, con_fondo in REGLAS_F15:
            datos = dict(accion="proponer", patron=patron, sentido="cargo", naturaleza=naturaleza, evidencia=FUENTE_F15)
            if cuenta:
                datos["cuenta"] = cuenta
            if con_fondo:
                datos["fondo"] = self.fondo.id
            self.aux.envia("bancos/reglas/", datos, "Bancos", f"Proponer la regla «{patron}» (una vez)", t(pantalla=0, corto=1, lista=2, texto=1, clic=1),
                           tipo="captura")
        with self.ctx("contador"):
            borradores = list(ReglaBanco.objects.filter(estado="borrador").order_by("id").values_list("id", "patron"))
        for rid, patron in borradores:
            r, msg = self.con.envia("bancos/reglas/", dict(accion="aprobar", regla=rid), "Bancos", f"Aprobar la regla «{patron}» (una vez)",
                                    t(pantalla=0, clic=1, lectura=20), tipo="decisión")
        with self.ctx("contador"):
            aprobadas = list(ReglaBanco.objects.filter(estado="aprobada").values_list("patron", flat=True))
        self.medidas["arranque_f15"] = dict(reglas=aprobadas, funciones=[f for f, _ in FUNCIONES_F15], bancos=BANCOS_RFC, rotulo=FUENTE_F15,
                                            orden=ORDEN)
        print(f"  Arranque F15: {len(aprobadas)} reglas bancarias aprobadas · orden «{ORDEN}»")
        comprueba(len(aprobadas) == len(REGLAS_F15), "F15.2 · Las reglas por concepto del banco las propone el auxiliar y las aprueba el contador",
                  ", ".join(aprobadas))

    def ctx(self, rol="auxiliar"):
        nombre = {"auxiliar": "aux_rcn", "contador": "contador", "fiscalista": "fiscal"}[rol]
        return contexto_empresa(self.e, self.u[nombre], rol, PER)

    # ── 1 · Rutina D+1 de comprobantes (cada semana)
    def comprobantes(self, i):
        ini, fin = SEMANAS[i]
        for sentido in ("emitido", "recibido"):
            xs = self.m.cfdi_de_semana(i, sentido)
            meta = metadatos_sat([x for n, x in xs])
            if i == 1 and sentido == "emitido":
                xs.append(("V-037 (2).xml", self.m.ventas["V-037"][1]))       # F1 · V-037 vuelve a venir en el ZIP de la semana 2
            if i == 2 and sentido == "recibido":
                ajeno = xml_cfdi(uuid=uuid_sintetico("SIM-ENE/AJENO"), emisor=self.m.proveedores["P-03"], receptor=("TEC2103087Q2", "TECNOLOGIA REGIA"),
                                 fecha="2027-01-16T10:00:00", serie="Z", folio="9", conceptos=[concepto("Servicio", "1000.00")])
                xs.append(("Z-9.xml", ajeno))                                       # F2 · XML de otra empresa mezclado en el lote
            zipb = zip_de(xs)
            nombre_zip = f"CFDI_{sentido}s_{ini:%d%m}-{fin:%d%m}.zip"
            carpeta = SALIDA / "insumos" / "cfdi"
            carpeta.mkdir(parents=True, exist_ok=True)
            (carpeta / nombre_zip).write_bytes(zipb)
            (carpeta / f"metadatos_{sentido}s_{ini:%d%m}-{fin:%d%m}.txt").write_bytes(meta)
            fuera("auxiliar", "aux_rcn", "Comprobantes", f"Descargar del portal del SAT los CFDI {sentido}s y sus metadatos ({ini:%d/%m}–{fin:%d/%m})",
                  6, "Fuera del sistema por DEC-03/DEC-39: la aplicación no custodia e.firma ni contraseña del SAT")
            r, msg = self.aux.envia("facturas/", dict(sentido=sentido, desde=ini.isoformat(), hasta=fin.isoformat()), "Comprobantes",
                                    f"Cargar ZIP y metadatos de {sentido}s", t(archivo=2, lista=1, corto=2, clic=1), tipo="carga",
                                    archivos={"archivo": (nombre_zip, zipb), "metadatos": (f"metadatos_{sentido}s.txt", meta)})
            print(f"  semana {i + 1} · {sentido}s: {len(xs)} XML · {msg[:220]}")
            if "rechaz" in msg.lower() or "ING-" in msg:
                hallazgo("cfdi_rechazo", f"Semana {i + 1} {sentido}s: el lote trae rechazos que la persona debe leer", msg[:300])
        self.aux.ver("facturas/", "Comprobantes", "Revisar la cobertura del periodo por día y sentido", lectura=20)

    def bandeja(self, etiqueta, persona=None, solo_combinadas=False):
        """Valida, una por una, las propuestas que la bandeja tiene listas: lo que hace una persona, ficha por ficha. La propuesta
        combinada PUE la valida el contador (DEC-38): el auxiliar la ve rotulada y la deja en la bandeja del contador."""
        from libro import pue_combinada
        persona = persona or self.aux
        n = Counter()
        vistas = set()
        for _ in range(4):           # tras confirmar terceros, clasificar o aprobar reglas, las propuestas se preparan de nuevo
            with self.ctx("contador"):
                filas = list(Propuesta.objects.filter(estado__in=VIVAS).order_by("-exposicion", "fecha", "id").values_list("id", "contenido", "fecha"))
                vivas = []
                for p, contenido, fecha in filas:
                    if p in vistas:
                        continue
                    combinada = pue_combinada.es_combinada(contenido or {})
                    if solo_combinadas and not combinada:
                        continue
                    if combinada and not pue_combinada.puede_validar(persona.rol, fecha):
                        continue
                    vivas.append(p)
            if not vivas:
                break
            persona.ver("bandeja/", "Por validar", f"Abrir la bandeja ({etiqueta})", lectura=6)
            for pid in vivas:
                vistas.add(pid)
                n[self.validar(pid, persona)] += 1
        return n

    def validar(self, pid, persona):
        r = persona.c.get(f"{BASE}/bandeja/", {"p": pid})
        txt = r.content.decode(errors="replace")
        with self.ctx("contador"):
            prop = Propuesta.objects.select_related("documento", "documento__tercero").get(pk=pid)
        if prop.estado not in VIVAS:
            return "ya_no_viva"
        lectura = self._lectura(prop)
        # Tercero nuevo: un clic para confirmarlo con su rol y subcuenta (M03)
        if "bandeja/confirmar-tercero/" in txt and prop.documento is not None:
            rfc_t = prop.documento.tercero.rfc if prop.documento.tercero else ""
            persona.envia("bandeja/confirmar-tercero/", dict(propuesta_id=pid), "Por validar", f"Confirmar tercero nuevo {rfc_t}",
                          t(pantalla=0, clic=1, lectura=8), tipo="decisión", seguir=False)
            prop = self._viva(prop)
            if prop is None:
                return "tercero_confirmado_sin_viva"
            r = persona.c.get(f"{BASE}/bandeja/", {"p": prop.id})
            txt = r.content.decode(errors="replace")
        # Sin clasificación posible (N6): la persona lee el concepto, elige la cuenta y propone la regla RFC + clave
        if prop.nivel == "N6" and prop.documento is not None:
            cuenta, desc = self._cuenta_para(prop)
            h = ocultos(txt, form_id="corregir") or {}
            if not h:
                hallazgo("n6_sin_formulario", f"{prop.referencia} está por clasificar y la ficha no ofrece corregir", persona.rol)
                return "n6_sin_formulario"
            # F15.8 · N5 sin IA: las cuentas que el RFC ya usó y las de conceptos parecidos, con un botón «Usar …».
            sugeridas = re.findall(r'name="sugerida_0" value="([^"]+)"', txt)
            n5 = cuenta in sugeridas
            self.medidas.setdefault("n5", Counter())["sugerida" if n5 else ("otra" if sugeridas else "sin sugerencia")] += 1
            persona.envia("bandeja/corregir/", dict(h, cuenta_0=cuenta, alcance_0="rfc_clave"), "Por validar",
                          f"Clasificar {prop.referencia} en {cuenta} (regla RFC + ClaveProdServ)" + (" · sugerida (N5)" if n5 else ""),
                          t(pantalla=0, clic=2, lectura=20) if n5 else t(pantalla=0, corto=1, lista=1, clic=1, lectura=30),
                          tipo="decisión", detalle=desc, seguir=False)
            prop = self._viva(prop)
            if prop is None:
                return "clasificada_sin_viva"
            r = persona.c.get(f"{BASE}/bandeja/", {"p": prop.id})
            txt = r.content.decode(errors="replace")
            lectura = "cfdi_manual"
        h = ocultos(txt, form_id="validar")
        if not h or re.search(r'id="btn_validar"[^>]*disabled', txt) or prop.pendiente:
            BIT.anota(persona.rol, persona.usuario, "Por validar", f"Revisar {prop.referencia}: aún no se puede validar", "consulta",
                      t(pantalla=0, lectura=15), detalle=(prop.pendiente or prop.error or "botón deshabilitado")[:200])
            return "detenida"
        # F14.6 · Ficha ágil: si lo igual a la última validada viene plegado, la lectura baja según el modelo del análisis (MA-04).
        plegada = 'id="pliegue_asiento"' in txt
        self._senal(prop, persona, txt, plegada)
        persona.envia("bandeja/validar/", h, "Por validar", f"Validar {prop.referencia} ({prop.evento_tipo})",
                      t(pantalla=1, clic=1, lectura=LECTURA[lectura] * (FACTOR_PLEGADA if plegada else 1)), tipo="decisión",
                      detalle=lectura + (" · plegada" if plegada else ""), seguir=False)
        self.medidas.setdefault("fichas", Counter())[f"{lectura} · {'plegada' if plegada else 'completa'}"] += 1
        with self.ctx("contador"):
            p2 = Propuesta.objects.get(pk=prop.id)
        if p2.estado == "validada":
            return "validada"
        hallazgo("validar_rechazo", f"{prop.referencia} no se validó", p2.error[:200])
        return "rechazada"

    def _senal(self, prop, persona, txt, plegada):
        """F14.6 · MA-05 · ¿La IA marcó la ficha ANTES de validarla? Qué agente, si se plegó y quién ve la marca."""
        with self.ctx("contador"):
            marcas = sorted(set(SenalPropuesta.objects.filter(propuesta_id=prop.id).values_list("agente", flat=True)))
        if not marcas:
            return
        vista = self.con.c.get(f"{BASE}/bandeja/", {"p": prop.id}).content.decode(errors="replace")    # comprobación: sin tiempo
        self.medidas.setdefault("senales", []).append(dict(
            referencia=prop.referencia, propuesta=prop.id, documento=prop.documento_id, agentes=marcas, plegada=plegada,
            ve_contador=all(f"⚑ {a}" in vista for a in marcas), ve_quien_valida="⚑" in txt, valida=persona.rol))

    def _viva(self, prop):
        with self.ctx("contador"):
            return (Propuesta.objects.filter(evento_tipo=prop.evento_tipo, evento_origen=prop.evento_origen, estado__in=VIVAS)
                    .select_related("documento", "documento__tercero").order_by("-id").first())

    def _lectura(self, prop):
        from libro import pue_combinada
        if prop.evento_tipo in ("COBRO", "PAGO"):
            return "combinada" if pue_combinada.es_combinada(prop.contenido or {}) else "banco_layout"
        if prop.evento_tipo == "CONSUMO_CAJA":
            return "caja"
        if prop.evento_tipo in bancos.EVENTOS_BANCO:
            return "banco_manual"
        if prop.documento is not None:
            if prop.documento.rol == "emitido":
                return "venta"
            return "cfdi_regla" if prop.nivel in ("N1", "N2") else "cfdi_manual" if prop.nivel in ("N4", "N5", "N6") else "cfdi_n3"
        return "otra"

    def _cuenta_para(self, prop):
        folio = f"{prop.documento.serie}-{prop.documento.folio}"
        desc = self.m.extras.get(folio, ({"descripcion": prop.referencia},))[0]["descripcion"]
        for k, v in self.m.cuenta_extra.items():
            if k in desc.lower():
                return v, desc
        return "601-09-000", desc

    def reglas(self):
        """El contador revisa los borradores de regla que dejaron las correcciones y aprueba cada uno."""
        with self.ctx("contador"):
            borradores = [(r.id, f"{r.rfc} + {r.clave_prod_serv}", r.cuenta.codigo)
                          for r in ReglaClasificacion.objects.filter(estado="borrador").select_related("cuenta")]
        if not borradores:
            return
        self.con.ver("reglas/", "Reglas", "Revisar los borradores de regla", lectura=20)
        for rid, cond, cta in borradores:
            r, msg = self.con.envia(f"reglas/{rid}/aprobar/", {}, "Reglas", f"Aprobar la regla «{cond} → {cta}»", t(pantalla=0, clic=1, lectura=25),
                                    tipo="decisión")
            print(f"  Regla: {msg[:160]}")

    # ── 2 · Bancos: estado, layout del cliente e identificación manual
    def banco_semana(self, i):
        ini, fin = SEMANAS[i]
        cb = self.cb[BBVA]
        saldo_ini = self.m.bbva_saldo_ini + sum(m[4] - m[3] for m in self.m.bbva if date.fromisoformat(m[1]) < ini)
        carpeta = SALIDA / "insumos" / "bancos"
        carpeta.mkdir(parents=True, exist_ok=True)
        nombre = f"BBVA_4471_{ini:%d%m}-{fin:%d%m}.xlsx"
        crudo, _, sel = self.m.estado_banco_excel(self.m.bbva, saldo_ini, ini, fin, "0112334471", YO[1])
        (carpeta / nombre).write_bytes(crudo)
        fuera("auxiliar", "aux_rcn", "Bancos", f"Bajar de la banca en línea el estado BBVA {ini:%d/%m}–{fin:%d/%m}", 3,
              "No hay conexión con el banco: el cliente comparte un acceso de consulta o manda el archivo")
        # F14.2 · MA-01 · El estado se sube al buzón tal como lo dio el banco: el lector tolerante lee el título, el titular y la cuenta
        # como metadatos, coteja la terminación y guarda el original crudo. Ya no se borran renglones en Excel.
        r, msg = self.aux.envia("buzon/subir/", {}, "Bancos", f"Subir al buzón el estado BBVA {ini:%d/%m}–{fin:%d/%m} tal como sale del banco",
                                t(archivo=1, clic=1), tipo="carga", archivos={"archivos": (nombre, crudo)})
        import hashlib
        with self.ctx("contador"):
            ins = Insumo.objects.select_related("fuente").filter(fuente__huella=hashlib.sha256(crudo).hexdigest()).order_by("-id").first()
            estado = (ins.estado, ins.tipo, ins.codigo, ins.motivo[:160]) if ins else ("sin insumo", "", "", "")
            movs = MovimientoBancario.objects.filter(cuenta_bancaria=cb, mov_id__in=[m[0] for m in sel]).count()
        self.medidas.setdefault("buzon_bancos", []).append(dict(semana=i + 1, archivo=nombre, estado=estado[0], tipo=estado[1], codigo=estado[2],
                                                               movimientos=movs, esperados=len(sel)))
        print(f"  semana {i + 1} · BBVA crudo por el buzón: {estado[0]} ({estado[1]}) {estado[2]} · {movs} de {len(sel)} movimientos · {msg[:120]}")
        if estado[0] != "procesado":
            hallazgo("buzon_banco", f"Semana {i + 1}: el estado crudo no se procesó por el buzón", " · ".join(str(x) for x in estado))
        # F14.3 · MA-02 · Plantilla prellenada en Excel con candidatos (único, empate, sin candidato) para la tesorería del cliente
        self.aux.baja(f"bancos/{cb.id}/plantilla.xlsx", "Bancos", "Descargar la plantilla del layout para el cliente (Excel con candidatos)",
                      f"bancos/plantilla_layout_BBVA_{ini:%d%m}-{fin:%d%m}.xlsx")
        fuera("auxiliar", "aux_rcn", "Bancos", "Mandar la plantilla a la tesorería del cliente y dar seguimiento hasta recibir el layout", 5,
              "Sin la evidencia mínima decidida (pregunta 9) la columna «confirma» no aplica nada: la tesorería sigue mandando su layout")
        con_doc = {m[0] for m in sel if not m[0].startswith("MB-9")}
        self.medir_candidatos(con_doc, i + 1)
        wb, n = self.m.layout_excel(con_doc, version=1)
        p = guarda(wb, "insumos/bancos", f"Layout_identificacion_BBVA_{ini:%d%m}-{fin:%d%m}_v1.xlsx")
        r, msg = self.aux.envia(f"bancos/{cb.id}/layout/", {}, "Bancos", f"Cargar el layout de la tesorería ({n} renglones)", t(archivo=1, clic=1),
                                tipo="carga", archivos={"archivo": (p.name, p.read_bytes())})
        print(f"           layout v1 ({n}): {msg[:240]}")
        self.medidas.setdefault("layouts", []).append(dict(semana=i + 1, renglones=n, mensaje=msg[:300]))

    def medir_candidatos(self, mov_ids, semana):
        """F14.3 · ¿Qué propone la plantilla ANTES de que la tesorería mande su layout? El puntaje determinista de AG-02
        (`bancos.puntaje_candidatos`) contra la factura que la tesorería termina aplicando (en MB-0201, la correcta es V-062)."""
        correcto = defaultdict(set)
        for a in self.m.aplicaciones:
            correcto[a["mov_id"]].add(a["documento"])
        cuenta = self.medidas.setdefault("candidatos", {"total": Counter(), "semanas": []})
        res = Counter()
        with self.ctx("contador"):
            for mid in sorted(mov_ids):
                h = bancos.hecho_por_clave(mid)
                if h is None:
                    continue
                p = bancos.puntaje_candidatos(h, fecha=date(2027, 1, 31))
                folios = {c["doc"].folio for c in p["candidatos"]}
                ok = correcto[mid] if mid != "MB-0201" else {"V-062"}
                if p["marca"] == "unico":
                    cat = "unico y correcto" if folios == ok else "unico pero equivocado"
                else:
                    cat = p["marca"]
                res[cat] += 1
                if mid == "MB-0201":
                    self.medidas["mb0201"] = dict(marca=p["marca"], candidatos=sorted(folios), motivo=p["motivo"][:200])
                if cat != "unico y correcto":
                    cuenta.setdefault("detalle", []).append(dict(mov=mid, categoria=cat, motivo=p["motivo"][:200], correcto=sorted(ok)))
        cuenta["total"].update(res)
        cuenta["semanas"].append(dict(semana=semana, **res))

    def identificar(self, persona, mov_id, datos, tarea, segundos):
        with self.ctx("contador"):
            mov = MovimientoBancario.objects.filter(mov_id=mov_id).first()
            lay = bancos.layout_vigente(mov_id) if mov is not None else None
        if mov is None:
            print(f"    ! {mov_id} no está en el estado")
            return None
        if lay is not None:
            # F15.2 · Nació con su propuesta (regla aprobada o traspaso entre cuentas propias): se valida en «Por validar», no se identifica.
            self.medidas.setdefault("nacen_con_propuesta", {})[mov_id] = f"{lay.naturaleza} · {lay.preparo}"
            return "con propuesta"
        persona.ver(f"bancos/movimiento/{mov.id}/", "Bancos", f"Abrir {mov_id}", lectura=8)
        r, msg = persona.envia(f"bancos/movimiento/{mov.id}/identificar/", dict(datos, origen="despacho"), "Bancos", tarea, segundos, tipo="decisión")
        if "LAY-" in msg or "CAJ-" in msg or "BAN-" in msg:
            hallazgo("identificar_rechazo", f"{mov_id}: {tarea}", msg[:300])
        print(f"    {mov_id}: {msg[:170]}")
        return msg

    def identificar_a_mano(self):
        """Lo que el layout no cubre: fondeo de caja, traspaso entre cuentas, comisiones con su IVA y el depósito sin referencia."""
        cbb, cbn = self.cb[BBVA], self.cb[BANORTE]
        a = self.aux
        # F15.2 · Banorte llega primero: con sus dos cuentas importadas, el traspaso se reconoce solo (dos piernas, una propuesta).
        # F14.2 · El definitivo también se importa tal como lo da el banco (antes: 3 min de los 6 eran limpiarlo en Excel)
        contenido, _, sel = self.m.estado_banco_excel(self.m.banorte, D("0"), date(2027, 1, 1), date(2027, 1, 31), "0654325521", YO[1],
                                                      banco="Banorte")
        (SALIDA / "insumos" / "bancos" / "Banorte_5521_enero.xlsx").write_bytes(contenido)
        fuera("auxiliar", "aux_rcn", "Bancos", "Bajar de la banca en línea el estado Banorte de enero", 3)
        r, msg = a.envia(f"bancos/{cbn.id}/importar/", dict(clase="definitivo"), "Bancos", "Importar el estado definitivo de Banorte tal como sale del banco",
                         t(archivo=1, lista=1, clic=1), tipo="carga", archivos={"archivo": ("Banorte_5521_enero.xlsx", contenido)})
        print(f"  Banorte: {msg[:160]}")
        self.identificar(a, "MB-9001", dict(naturaleza="caja", fondo=self.fondo.id, caja_accion="fondeo", evidencia="Vale de fondo fijo firmado por el custodio"),
                         "Identificar el fondeo de caja chica", t(pantalla=0, lista=3, texto=1, clic=1))
        self.identificar(a, "MB-9002", dict(naturaleza="traspaso", otra=cbn.id, clave="TR-ENE-01", evidencia="Instrucción de tesorería del 11/01"),
                         "Identificar el traspaso BBVA → Banorte", t(pantalla=0, lista=2, corto=1, texto=1, clic=1))
        for mov_id, cuenta, imp, conc in (("MB-9004", "601-20-000", "600.00", "Comisión SPEI"), ("MB-9005", IVA_ACRED_PAGADO, "96.00", "IVA comisión SPEI"),
                                          ("MB-9006", "601-20-000", "350.00", "Comisión manejo de cuenta"),
                                          ("MB-9007", IVA_ACRED_PAGADO, "56.00", "IVA comisión manejo de cuenta")):
            self.identificar(a, mov_id, dict(naturaleza="comision", d_cuenta_1=cuenta, d_importe_1=imp, d_concepto_1=conc,
                                             evidencia="Estado de cuenta BBVA de enero"),
                             f"Identificar {conc}", t(pantalla=0, lista=1, corto=3, texto=1, clic=1))
        self.identificar(a, "NB-0001", dict(naturaleza="traspaso", otra=cbb.id, clave="TR-ENE-01", evidencia="Instrucción de tesorería del 11/01"),
                         "Identificar el otro lado del traspaso (Banorte)", t(pantalla=0, lista=2, corto=1, texto=1, clic=1))
        for mov_id, cuenta, imp, conc in (("NB-0003", "601-20-000", "199.00", "Comisión banca electrónica"),
                                          ("NB-0004", IVA_ACRED_PAGADO, "31.84", "IVA comisión banca electrónica")):
            self.identificar(a, mov_id, dict(naturaleza="comision", d_cuenta_1=cuenta, d_importe_1=imp, d_concepto_1=conc,
                                             evidencia="Estado de cuenta Banorte de enero"),
                             f"Identificar {conc} (Banorte)", t(pantalla=0, lista=1, corto=3, texto=1, clic=1))
        with self.ctx("contador"):
            mov = MovimientoBancario.objects.get(mov_id="NB-0002")
        a.ver(f"bancos/movimiento/{mov.id}/", "Bancos", "Abrir NB-0002", lectura=8)
        r, msg = a.envia(f"bancos/movimiento/{mov.id}/aclarar/", dict(motivo="Depósito en efectivo de 3,000.00 sin referencia: ¿de qué cliente es?"),
                         "Bancos", "Pedir aclaración del depósito sin referencia", t(pantalla=0, texto=1, clic=1), tipo="decisión")
        print(f"    NB-0002: {msg[:160]}")
        fuera("auxiliar", "aux_rcn", "Bancos", "Preguntar al cliente por el depósito sin referencia y dar seguimiento por correo", 5)
        # El estado definitivo de BBVA al cierre del mes
        ini, fin = date(2027, 1, 1), date(2027, 1, 31)
        contenido, _, sel = self.m.estado_banco_excel(self.m.bbva, self.m.bbva_saldo_ini, ini, fin, "0112334471", YO[1])
        (SALIDA / "insumos" / "bancos" / "BBVA_4471_enero_definitivo.xlsx").write_bytes(contenido)
        fuera("auxiliar", "aux_rcn", "Bancos", "Bajar de la banca en línea el estado definitivo de BBVA de enero", 2)
        r, msg = a.envia(f"bancos/{cbb.id}/importar/", dict(clase="definitivo"), "Bancos", "Importar el estado definitivo de BBVA tal como sale del banco",
                         t(archivo=1, lista=1, clic=1), tipo="carga", archivos={"archivo": ("BBVA_4471_enero_definitivo.xlsx", contenido)})
        print(f"  BBVA definitivo: {msg[:200]}")

    def caja_chica(self):
        """El custodio manda la relación de vales en Excel; el auxiliar los captura uno por uno, propone el consumo y, validado,
        identifica la reposición en el banco."""
        wb = openpyxl.Workbook()
        # Los totales van escritos (como queda un Excel que alguien guardó): una fórmula sin calcular no es un total (F15.4).
        hoja(wb, "Vales", ["Folio", "Fecha", "Concepto", "Cuenta sugerida", "Total", "IVA", "Comprobante"],
             [[v[0], v[1], v[2], v[3], D(v[4]), D(v[5]), v[6] or "SIN COMPROBANTE"] for v in self.m.vales]
             + [["Total", "", f"{len(self.m.vales)} vales", "", sum(D(v[4]) for v in self.m.vales), sum(D(v[5]) for v in self.m.vales), ""]],
             anchos=[8, 11, 36, 15, 12, 10, 18],
             formatos=[None, None, None, None, MXN, MXN], nota=["Refacciones del Centro Norte · Relación de vales de caja chica · enero 2027",
                                                                 "Custodio: Mostrador · Fondo fijo 5,000.00"], primera=True)
        p = guarda(wb, "insumos", "Vales_caja_chica_enero_2027.xlsx")
        # F15.4 · MA-21 · La relación entra por el buzón: un vale por renglón con capturar_vale() (DEC-34 intacto); Σ = total o nada.
        r, msg = self.aux.envia("buzon/subir/", {}, "Caja chica", "Subir al buzón la relación de vales del custodio", t(archivo=1, clic=1),
                                tipo="carga", archivos={"archivos": (p.name, p.read_bytes())})
        from libro.models import ValeCaja
        with self.ctx("contador"):
            vales = {v.folio: v for v in ValeCaja.objects.filter(fondo=self.fondo)}
        self.medidas["vales"] = dict(importados=len(vales), no_deducibles=sorted(f for f, v in vales.items() if v.motivo),
                                     iva=str(sum((v.iva for v in vales.values()), D("0"))))
        print(f"  Relación de vales por el buzón: {len(vales)} vales · {msg[:140]}")
        comprueba(len(vales) == len(self.m.vales) and sum((v.iva for v in vales.values()), D("0")) == D("216.00"),
                  "F15.4 · La relación de vales del custodio da sus 8 vales por el buzón (IVA 216.00; sin CFDI o combustible en efectivo, no deducible)",
                  ", ".join(self.medidas["vales"]["no_deducibles"]))
        self.aux.ver("bancos/caja/", "Caja chica", "Revisar los vales importados", lectura=20)
        r, msg = self.aux.envia(f"bancos/caja/{self.fondo.id}/consumo/", dict(fecha="2027-01-29"), "Caja chica", "Proponer el consumo de los vales",
                                t(corto=1, clic=1), tipo="captura")
        print(f"  Caja chica: {msg[:170]}")
        n = self.bandeja("consumo de caja")
        if n.get("detenida"):
            n2 = self.bandeja("consumo de caja (contador)", self.con)
            print(f"  Consumo de caja: auxiliar {dict(n)} · contador {dict(n2)}")
        # F15.2 · Con el consumo validado, la regla de reposición ya puede proponer MB-9003: un clic para volver a aplicar las reglas.
        r, msg = self.aux.envia("bancos/reglas/", dict(accion="aplicar"), "Bancos", "Aplicar las reglas a lo pendiente (reposición de caja)",
                                t(pantalla=1, clic=1), tipo="captura")
        print(f"  Reglas sobre lo pendiente: {msg[:160]}")
        self.identificar(self.aux, "MB-9003", dict(naturaleza="caja", fondo=self.fondo.id, caja_accion="reposicion", evidencia="Vales V-01 a V-08 revisados"),
                         "Identificar la reposición de caja", t(pantalla=0, lista=3, texto=1, clic=1))
        n = self.bandeja("reposición de caja")
        print(f"  Bandeja (reposición): {dict(n)}")

    def rectificacion_f5(self):
        """F5 · Llega la v2 del layout de MB-0201: la factura correcta es V-062. Se rectifica con la aprobación del contador."""
        cb = self.cb[BBVA]
        wb, n = self.m.layout_excel({"MB-0201"}, version=2)
        p = guarda(wb, "insumos/bancos", "Layout_identificacion_BBVA_MB-0201_v2.xlsx")
        fuera("auxiliar", "aux_rcn", "Bancos", "Recibir de la tesorería la corrección del layout (v2) de MB-0201", 3)
        r, msg = self.aux.envia(f"bancos/{cb.id}/layout/", {}, "Bancos", "Cargar el layout v2 de MB-0201", t(archivo=1, clic=1), tipo="carga",
                                archivos={"archivo": (p.name, p.read_bytes())})
        print(f"  F5 · layout v2: {msg[:220]}")
        with self.ctx("contador"):
            rect = Rectificacion.objects.filter(estado="pendiente").first()
        if rect is None:
            comprueba(False, "F5 · La v2 del layout abre una rectificación pendiente", msg[:200])
            return
        r = self.con.ver(f"bancos/rectificacion/{rect.id}/", "Bancos", "Revisar la rectificación de MB-0201 (contador)", lectura=45)
        h = ocultos(r.content.decode(), form_id="aprobar") or {}
        r, msg = self.con.envia(f"bancos/rectificacion/{rect.id}/aprobar/", dict(h, motivo="Layout v2 de la tesorería: la factura correcta es V-062"),
                                "Bancos", "Aprobar la rectificación (contador)", t(pantalla=0, texto=1, clic=1), tipo="decisión")
        print(f"  F5 · aprobación: {msg[:200]}")
        with self.ctx("contador"):
            comprueba(Rectificacion.objects.filter(pk=rect.pk, estado="aprobada").exists(), "F5 · Rectificación de MB-0201 aprobada por el contador")

    # ── 3 · Cierre del mes
    def conciliaciones(self):
        for clave, cb in self.cb.items():
            self.aux.ver(f"bancos/{cb.id}/conciliacion/", "Conciliación", f"Revisar la conciliación de {cb.alias}", lectura=60)
        with self.ctx("contador"):
            acl = AclaracionBancaria.objects.filter(estado="abierta").first()
        if acl is not None:
            self.con.ver(f"bancos/movimiento/{acl.movimiento_id}/", "Bancos", "Revisar la aclaración vencida (contador)", lectura=20)
            r, msg = self.con.envia(f"bancos/aclaracion/{acl.id}/por-identificar/", dict(motivo="El cliente no respondió antes del cierre"), "Bancos",
                                    "Mandar el depósito a «por identificar» (contador)", t(pantalla=0, texto=1, clic=1), tipo="decisión")
            print(f"  Por identificar: {msg[:160]}")

    def revisar_conciliaciones(self):
        for clave, cb in self.cb.items():
            self.con.ver(f"bancos/{cb.id}/conciliacion/", "Conciliación", f"Revisar la conciliación de {cb.alias} (contador)", lectura=45)
            r, msg = self.con.envia(f"bancos/{cb.id}/conciliacion/revisar/", {}, "Conciliación", f"Marcar revisada la conciliación de {cb.alias}",
                                    t(pantalla=0, clic=1), tipo="decisión")
            print(f"  Conciliación {cb.alias}: {msg[:220]}")
            # F14.1 · MA-08 · La cédula sale del sistema (Excel y PDF, con huella) y entra sola al paquete del cierre
            ced = f"cedulas/Cedula_conciliacion_{cb.banco}_enero_2027"
            rx = self.aux.baja("reportes/conciliacion/", "Conciliación", f"Bajar la cédula de conciliación de {cb.alias} (Excel)", f"{ced}.xlsx",
                               cuenta=cb.id, formato="xlsx")
            self.aux.baja("reportes/conciliacion/", "Conciliación", f"Bajar la cédula de conciliación de {cb.alias} (PDF)", f"{ced}.pdf",
                          cuenta=cb.id, formato="pdf")
            with self.ctx("contador"):
                c = bancos.conciliar(cb, PER)
            numeros = set()
            if rx.status_code == 200:
                wbc = openpyxl.load_workbook(io.BytesIO(rx.content), data_only=True)
                for fila in wbc.worksheets[0].iter_rows(values_only=True):
                    numeros |= {D(str(v)).quantize(D("0.01")) for v in fila if isinstance(v, (int, float)) and not isinstance(v, bool)}
            comprueba(rx.status_code == 200 and {c["saldo_banco"], c["libros"], c["diferencia"]} <= numeros,
                      f"F14.1 · La cédula exportada de {cb.alias} trae las cifras de la pantalla", f"banco {c['saldo_banco']} · libros {c['libros']}")
            self.medidas[f"conciliacion_{clave}"] = dict(saldo_banco=str(c["saldo_banco"]), libros=str(c["libros"]), diferencia=str(c["diferencia"]),
                                                          cuadra=c["cuadra"], completo=c["completo"], cheques=str(c["cheques"]),
                                                          depositos=str(c["depositos"]), sin_poliza=len(c["sin_poliza"]),
                                                          revisada=c["revisada"] is not None)
            comprueba(c["cuadra"] and c["revisada"] is not None, f"Conciliación de {cb.alias} cuadra y queda revisada", f"diferencia {c['diferencia']}")

    def cartera_externa(self):
        """El cliente manda su CxC y su CxP en Excel. Desde F14.4 (MA-09) se compara por UUID desde ese mismo Excel (alias de columnas o
        el mapeo aprobado del cliente) y la comparación deja el borrador del correo de diferencias; lo revisa y lo envía una persona."""
        with self.ctx("contador"):
            docs = list(DocumentoCartera.objects.select_related("tercero").order_by("tipo", "folio"))
        filas = {"CXC": [], "CXP": []}
        for d in docs:
            if d.insoluto == 0:
                continue
            saldo = d.insoluto
            if d.folio == "V-073":
                saldo = D("0.00")            # F6 · el cliente lo da por cobrado; el despacho conserva 0.01
            if d.folio == "V-005":
                saldo = D("0.00")            # cobro del 31/01 que el banco refleja el 01/02 (partida en tránsito del cliente)
            if d.folio in ("X-007", "X-008"):
                continue                     # el cliente aún no captura esas compras en su sistema
            filas[d.tipo].append([d.folio, d.fecha, d.tercero.rfc, d.tercero.nombre, str(d.uuid_cfdi or ""), d.total, saldo])
        filas["CXC"].append(["V-101", date(2027, 1, 31), "CLX000101V99", "CLIENTE DE MOSTRADOR", "", D("4640.00"), D("4640.00")])   # sin CFDI aún
        self.cartera_cliente = filas
        for tipo, nombre in (("CXC", "Cuentas_por_cobrar"), ("CXP", "Cuentas_por_pagar")):
            wb = openpyxl.Workbook()
            u = 4 + len(filas[tipo])
            hoja(wb, "Antigüedad", ["Folio", "Fecha", "RFC", "Nombre", "UUID", "Total", "Saldo al 31/01/2027"],
                 filas[tipo] + [["Total", None, "", f"{len(filas[tipo])} documentos", "", f"=SUM(F5:F{u})", f"=SUM(G5:G{u})"]],
                 anchos=[9, 11, 16, 34, 38, 14, 16], formatos=[None, "dd/mm/yyyy", None, None, None, MXN, MXN],
                 nota=[f"Refacciones del Centro Norte · {nombre.replace('_', ' ')} al 31/01/2027", "Reporte del sistema administrativo del cliente"],
                 primera=True)
            px = guarda(wb, "insumos", f"{nombre}_cliente_31-01-2027.xlsx")
            clave = "clientes" if tipo == "CXC" else "proveedores"
            r, msg = self.aux.envia(f"cartera/{clave}/comparar/", dict(corte="2027-01-31"), "Cartera", f"Comparar por UUID la relación de {clave} (su Excel)",
                                    t(archivo=1, corto=1, clic=1), tipo="carga", archivos={"archivo": (px.name, px.read_bytes())})
            self.aux.ver(f"cartera/{clave}/", "Cartera", f"Revisar las diferencias de {clave} contra el cliente", lectura=120, corte="2027-01-31")
            print(f"  Cartera {clave}: {msg[:220]}")
            self.medidas[f"comparacion_{clave}"] = msg[:300]
            with self.ctx("contador"):
                comp = ComparacionExterna.objects.filter(tipo=tipo).order_by("-id").first()
                difs = sorted((x.get("folio") or x.get("folio_externo") or "", x["clase"], x.get("rotulo", "")) for x in (comp.detalle if comp else [])
                              if x["clase"] != "coincide")
                bor = BorradorMensaje.objects.filter(tipo="diferencias_cartera", estado__in=("borrador", "editado")).order_by("-id").first()
            self.medidas[f"diferencias_{clave}"] = difs
            # V-005: el cobro del 31/01 que el banco refleja el 01/02 no está en el libro de enero; sin la aplicación posterior al corte
            # el sistema no tiene la segunda fecha para llamarla «en tránsito» (§8.6) y la deja como importe distinto, igual que el
            # papel de la línea base (salida/papeles/Conciliacion_clientes_31-01-2027.xlsx: «Diferencia» 42,585.15).
            esperado = ({("V-005", "importe_distinto"), ("V-073", "importe_distinto"), ("V-101", "no_registrada_por_nosotros")} if tipo == "CXC"
                        else {("X-007", "no_registrada_por_ellos"), ("X-008", "no_registrada_por_ellos")})
            papel = ({"V-005": D("42585.15"), "V-073": D("0.01"), "V-101": D("-4640.00")} if tipo == "CXC"
                     else {"X-007": D("1102.00"), "X-008": D("2563.60")})
            with self.ctx("contador"):
                obtenidas = {(x.get("folio") or x.get("folio_externo")): D(x.get("saldo_despacho") or "0") - D(x.get("saldo_externo") or "0")
                             for x in (comp.detalle if comp else []) if x["clase"] != "coincide"}
            comprueba({d[:2] for d in difs} == esperado and obtenidas == papel,
                      f"F14.4 · La relación de {clave} desde su Excel da las diferencias del papel de la línea base",
                      "; ".join(f"{f} {c} {obtenidas.get(f)}{(' · ' + r) if r else ''}" for f, c, r in difs))
            # El borrador del correo ya trae la lista por UUID: la persona lo lee, lo pega en su correo y deja constancia (no sale solo)
            r = self.aux.ver("borradores/", "Cartera", f"Revisar el borrador del correo de diferencias de {clave}", lectura=60)
            if bor is not None:
                h = ocultos(r.content.decode(), contiene=f'name="borrador" value="{bor.id}"') or {}
                fuera("auxiliar", "aux_rcn", "Cartera", f"Explicar al cliente por correo las diferencias de {clave} (pegar el borrador y enviarlo)", 2)
                self.aux.envia("borradores/accion/", dict(h, accion="enviado", medio="copiado"), "Cartera", f"Marcar enviado el correo de {clave}",
                               t(pantalla=0, lista=1, clic=1), tipo="captura")
                with self.ctx("contador"):
                    enviado = BorradorMensaje.objects.filter(pk=bor.id, estado="enviado").exists()
                comprueba(enviado, f"F14.4 · El borrador de diferencias de {clave} lo envía una persona y queda con su huella", bor.asunto[:80])
            else:
                hallazgo("cartera_borrador", f"La comparación de {clave} no dejó el borrador del correo", msg[:200])

    def reportes_y_auxiliares(self):
        a, c = self.aux, self.con
        a.ver("balanza/", "Reportes", "Revisar la balanza", lectura=60)
        a.baja("balanza/exportar.csv", "Reportes", "Bajar la balanza de comprobación", "balanza_enero_2027.csv")
        a.baja("polizas/exportar.csv", "Reportes", "Bajar el diario de pólizas", "polizas_enero_2027.csv")
        with self.ctx("contador"):
            top_c = (DocumentoCartera.objects.filter(tipo="CXC").values("tercero_id", "cuenta_id").annotate(s=Sum("total")).order_by("-s").first())
            top_p = (DocumentoCartera.objects.filter(tipo="CXP").values("tercero_id", "cuenta_id").annotate(s=Sum("total")).order_by("-s").first())
        cuentas = [BBVA, BANORTE, CAJA, "115-01-000", "119-01-000", "209-01-000", "208-01-000", "216-04-000", "216-10-000"]
        cuentas += [x["cuenta_id"] for x in (top_c, top_p) if x]
        for cuenta in cuentas:
            a.baja("auxiliares/exportar.csv", "Reportes", f"Bajar el auxiliar de {cuenta}", f"auxiliares/auxiliar_{cuenta}_enero_2027.csv", cuenta=cuenta)
        a.baja("originales/exportar.csv", "Reportes", "Bajar la relación de originales", "originales_enero_2027.csv")
        for clave, x in (("clientes", top_c), ("proveedores", top_p)):
            if x:
                a.baja(f"cartera/{clave}/{x['tercero_id']}/exportar.csv", "Reportes", f"Bajar el estado de cuenta del principal de {clave}",
                       f"estado_de_cuenta_principal_{clave}.csv", corte="2027-01-31")
        for clave in ("antiguedad_clientes", "antiguedad_proveedores", "ventas_cobros", "compras_pagos", "concentracion_clientes",
                      "concentracion_proveedores", "margen"):
            c.ver(f"reportes/ver/{clave}/", "Reportes", f"Revisar el reporte {clave}", lectura=30)
            for fmt in ("xlsx", "pdf"):
                c.baja(f"reportes/ver/{clave}/", "Reportes", f"Exportar {clave} a {fmt}", f"{clave}_enero_2027.{fmt}", formato=fmt)

    def costo_de_ventas(self):
        """El cliente manda su reporte de almacén; el contador captura la póliza de costo en «Pólizas · nueva» y la valida (una decisión)."""
        with self.ctx("contador"):
            entradas = sum((l.debe - l.haber for l in PolizaLinea.objects.filter(cuenta_id="115-01-000", poliza__fecha_economica__gte=date(2027, 1, 1),
                                                                                  poliza__fecha_economica__lte=date(2027, 1, 31))), D("0"))
            ventas = sum((l.haber - l.debe for l in PolizaLinea.objects.filter(cuenta__codigo__startswith="401", poliza__fecha_economica__lte=date(2027, 1, 31))),
                         D("0"))
        costo = (ventas * D("0.68")).quantize(D("0.01"))                    # lo que reporta el almacén del cliente (dato sintético)
        final = INV_INICIAL + entradas - costo
        wb = openpyxl.Workbook()
        hoja(wb, "Almacén", ["Concepto", "Importe"], [["Inventario inicial al 31/12/2026", INV_INICIAL], ["Entradas por compras de enero", entradas],
                                                     ["Mercancía disponible", INV_INICIAL + entradas], ["Costo de lo vendido (salidas valuadas)", costo],
                                                     ["Inventario final según conteo físico al 31/01/2027", final]],
             anchos=[52, 18], formatos=[None, MXN], primera=True,
             nota=["Reporte de almacén · enero 2027 (lo manda el cliente)", f"{YO[1]} · RFC {YO[0]} · firmado por el encargado de almacén",
                   "Dato sintético de la simulación"])
        destino = SALIDA / "insumos" / "Reporte_almacen_enero_2027.xlsx"
        wb.save(destino)
        fuera("auxiliar", "aux_rcn", "Costo de ventas", "Pedir al cliente el reporte de almacén firmado", 3,
              "El sistema no tiene inventario perpetuo: sin reporte de almacén el margen queda provisional (EST-COSTO)")
        # F15.6 · MA-16 · El reporte entra por el buzón: costo = inicial + entradas − final, con su cotejo contra el auxiliar 115 a la vista.
        r, msg = self.aux.envia("costo/reporte/", {}, "Costo de ventas", "Subir el reporte de almacén", t(archivo=1, clic=1), tipo="carga",
                                archivos={"archivo": (destino.name, destino.read_bytes())})
        r = self.con.ver("costo/", "Costo de ventas", "Revisar la propuesta de costo y su cotejo contra el libro", lectura=60)
        from libro import costo as costo_
        with self.ctx("contador"):
            res = costo_.resumen(PER)
            viva = res["viva"]
            cotejo = res["cotejo"] or {}
        n = self.bandeja("costo de ventas (contador)", self.con) if viva is not None else {}
        with self.ctx("contador"):
            pol = costo_.poliza_vigente(PER)
            costo_501 = sum((l.debe for l in pol.lineas.filter(cuenta_id="501-01-000")), D("0")) if pol is not None else None
            from libro import estados as estados_
            bloqueos = [c_ for c_, _ in estados_.calcular(PER).bloqueos]
        msg = f"Propuesta {viva.total:,.2f} · cotejo {'cuadra' if cotejo.get('ok') else 'con diferencias'} · bandeja {dict(n)}" if viva else msg
        comprueba(costo_501 == costo and "EST-COSTO" not in bloqueos,
                  "F15.6 · El costo de ventas sale del reporte de almacén igual que la captura manual y EST-COSTO deja de bloquear",
                  f"{costo:,.2f} · {pol.folio if pol else 'sin póliza'}")
        print(f"  Costo de ventas: {costo:,.2f} (ventas netas {ventas:,.2f}; margen {(1 - costo / ventas) * 100:.1f} %) · {msg[:120]}")
        self.medidas["costo_ventas"] = dict(inventario_inicial=str(INV_INICIAL), entradas=str(entradas), costo=str(costo), inventario_final=str(final),
                                            ventas_netas=str(ventas), mensaje=msg[:200])

    def cierre_contable(self):
        c = self.con
        r, msg = c.envia("activos/accion/", dict(accion="declarar", clase="sin_activos", texto="La empresa no adquirió ni dio de baja activos en enero"),
                         "Activos", "Declarar «sin activos» del mes", t(texto=1, clic=1), tipo="decisión")
        r = c.ver("estados/", "Estados financieros", "Revisar estados financieros, notas y cuadres", lectura=180)
        h = ocultos(r.content.decode(), form_id="emitir")
        if h:
            r, msg = c.envia("estados/emitir/", dict(h, nota="Revisé presentación, notas y cuadres. Sin salvedades."), "Estados financieros",
                             "Emitir los estados financieros (congelados)", t(pantalla=0, texto=1, clic=1), tipo="decisión")
            print(f"  Estados: {msg[:200]}")
        else:
            hallazgo("estados", "La pantalla de estados no ofrece emitir", "")
        c.ver("cierre/", "Cierre", "Revisar la lista de cierre", lectura=120)
        with self.ctx("contador"):
            L = cierre.lista(PER)
            por_doc = [(x.clave, x.control, x.resultado, x.categoria) for x in L.por_documentar]
            bloqueos = [(x.clave, x.control, x.resultado) for x in L.bloqueos]
            controles = [dict(clave=x.clave, control=x.control, resultado=x.resultado, categoria=x.categoria) for x in L.controles]
        self.medidas["lista_cierre"] = dict(controles=controles, bloqueos=bloqueos, por_documentar=[x[:3] for x in por_doc])
        for b in bloqueos:
            hallazgo("cierre_bloqueo", f"Bloqueo de integridad: {b[1]}", b[2])
        # F15.11 · MA-23 · Cada seguimiento trae su texto propuesto con sus cifras; el contador lo lee, lo ajusta si hace falta y lo aprueba.
        if por_doc:
            c.envia("cierre/accion/", dict(accion="borradores_seguimiento"), "Cierre", "Preparar el texto de los seguimientos", t(pantalla=0, clic=1),
                    tipo="captura")
        from libro import borradores
        with self.ctx("contador"):
            vivos = borradores.seguimientos(PER)
            textos = {x.clave: vivos.get(borradores.clave_seguimiento(PER, x)) for x in cierre.lista(PER).por_documentar}
        for clave, control, resultado, cat in por_doc:
            b = textos.get(clave)
            if b is not None:
                c.envia("cierre/accion/", dict(accion="documentar", clave=clave, nota=b.cuerpo, borrador=b.id, evidencia="Papel de trabajo de enero"),
                        "Cierre", f"Aprobar el seguimiento propuesto «{control[:50]}»", t(pantalla=0, clic=1, lectura=40), tipo="decisión")
            else:
                c.envia("cierre/accion/", dict(accion="documentar", clave=clave, nota=f"Revisado con el auxiliar ({resultado[:80]}): queda en seguimiento",
                                               evidencia="Papel de trabajo de enero"), "Cierre", f"Documentar el seguimiento «{control[:50]}»",
                        t(pantalla=0, texto=2, clic=1, lectura=40), tipo="decisión")
        self.medidas["seguimientos"] = dict(por_documentar=len(por_doc), con_borrador=sum(1 for x in textos.values() if x is not None))
        r = c.ver("cierre/", "Cierre", "Volver a la lista de cierre antes de liberar", lectura=30)
        h = ocultos(r.content.decode(), form_id="f_liberar") or {}
        r, msg = c.envia("cierre/accion/", dict(h, confirmacion=PER), "Cierre", "Liberar el cierre de enero", t(pantalla=0, corto=1, clic=1, lectura=20),
                         tipo="decisión")
        print(f"  Cierre: {len(por_doc)} seguimientos documentados, {len(bloqueos)} bloqueos · {msg[:220]}")
        with self.ctx("contador"):
            L = cierre.lista(PER)
            self.medidas["cierre"] = dict(seguimientos=len(por_doc), bloqueos=len(bloqueos), mensaje=msg[:300], estado=L.periodo_estado)
        comprueba(self.medidas["cierre"]["estado"] != "abierto", "Cierre de enero liberado por el contador", self.medidas["cierre"]["estado"])
        c.ver("madre/", "Vista madre", "Revisar el informe D+1 y la vista madre", lectura=120)

    def fiscal(self):
        """Parámetros 2027 (cada ejercicio), papeles, DIOT, contabilidad electrónica y acuses de lo que una persona presenta fuera."""
        valores = {"perfil.regimen": "601", "iva.tasa_general": "16", "iva.ppd_sin_rep_acredita": "0", "iva.tarjeta_y_cheque": "1", "isr.tasa": "30",
                   "isr.coeficiente_utilidad": "0.2", "isr.perdidas_pendientes": "0", "isr.fuente_ingresos": "1", "lisr.capx.umbral": "50000000",
                   "lisr.capx.alerta_1": "80", "lisr.capx.alerta_2": "95", "lisr.capx.factor": "1.25"}
        fuente = "Dato sintético de la simulación · no es una fuente oficial"
        self.con.ver("fiscal/", "Fiscal", "Abrir el resumen fiscal y los parámetros del ejercicio", lectura=30)
        for clave, v in valores.items():
            r, msg = self.con.envia("fiscal/accion/", dict(accion="proponer", clave=clave, valor=v, fuente=fuente, consultado_el="2027-01-05",
                                                         desde="2027-01-01", hasta="2027-12-31"), "Fiscal", f"Proponer el parámetro {clave} (cada ejercicio)",
                                    t(pantalla=0, lista=1, corto=4, texto=1, clic=1, lectura=20), tipo="captura")
            if "FIS-" in msg:
                hallazgo("fiscal_parametro", f"Parámetro {clave} rechazado", msg[:200])
        r = self.fis.ver("fiscal/", "Fiscal", "Revisar los parámetros propuestos (fiscalista)", lectura=60)
        ids = list(dict.fromkeys(re.findall(r'name="parametro" value="(\d+)"', r.content.decode())))
        for pid in ids:
            self.fis.envia("fiscal/accion/", dict(accion="firmar", parametro=pid), "Fiscal", "Firmar un parámetro (fiscalista)",
                           t(pantalla=0, clic=1, lectura=25), tipo="decisión")
        print(f"  Fiscal: {len(valores)} parámetros propuestos, {len(ids)} firmados")
        estado = {}
        for clase in ("iva", "retenciones", "isr"):
            r = self.fis.ver(f"fiscal/{clase}/", "Fiscal", f"Revisar el papel de {clase}", lectura=300 if clase == "iva" else 150)
            txt = r.content.decode()
            pend = faltantes(txt)
            for f in pend:
                if f["decidible"] and f["opciones"]:
                    self.fis.envia("fiscal/accion/", dict(accion="resolver", clase=clase, clave=f["clave"], decision=f["opciones"][0][0],
                                                          motivo="Revisado contra CFDI y auxiliar: decisión del fiscalista"), "Fiscal",
                                   f"Decidir un faltante del papel de {clase}", t(pantalla=0, lista=1, texto=1, clic=1, lectura=45), tipo="decisión")
            r = self.fis.ver(f"fiscal/{clase}/", "Fiscal", f"Volver al papel de {clase}", lectura=20)
            txt = r.content.decode()
            h = ocultos(txt, form_id="revisar")
            if h:
                rr, msg = self.fis.envia("fiscal/accion/", dict(h, accion="revisar", nota="Cotejado contra auxiliares y CFDI"), "Fiscal",
                                         f"Marcar revisado y congelar el papel de {clase}", t(pantalla=0, texto=1, clic=1), tipo="decisión")
            else:
                msg = "sin formulario de revisión"
            restan = faltantes(txt)
            marca = re.search(r"(Preliminar[^<]{0,120}|Revisado[^<]{0,80})", txt)
            estado[clase] = dict(faltantes=[(x["clave"], x["texto"][:160], [o[1] for o in x["opciones"]]) for x in pend],
                                 restan=[x["clave"] for x in restan if x["decidible"]], marca=marca.group(1) if marca else "", mensaje=msg[:200])
            print(f"  Papel {clase}: {len(pend)} faltantes · {estado[clase]['marca'][:90]} · {msg[:120]}")
        self.medidas["fiscal"] = estado
        # DIOT: tipo de tercero y de operación por proveedor (una vez por tercero), decisiones y generación
        r = self.con.ver("envios/diot/", "DIOT", "Abrir la hoja de la DIOT", lectura=60)
        txt = r.content.decode()
        terceros_pend = list(dict.fromkeys(re.findall(r'id="clasificar_(\d+)"', txt)))
        from libro import diot as diot_
        cotejo_diot = []
        for tid in terceros_pend:
            with self.ctx("contador"):
                tr = Tercero.objects.get(pk=tid)
                sug = diot_.sugerencia(tr)
            op = self.m.tipo_operacion_diot(tr.rfc)
            igual = (sug["tipo_tercero"], sug["tipo_operacion"]) == ("04", op)
            cotejo_diot.append(dict(rfc=tr.rfc, persona=op, sugerencia=sug["tipo_operacion"], igual=igual, empate=self.m.empate_diot(tr.rfc),
                                    mixto=bool(sug.get("mixto")), razon=sug["razones"][-1][:220]))
            # F15.9 · Si la sugerencia es lo que la persona elegiría, la usa con un clic; si no, elige en las dos listas como antes.
            self.con.envia("envios/accion/", dict(accion="clasificar", destino="diot", tercero=tid, tipo_tercero="04", tipo_operacion=op), "DIOT",
                           f"Clasificar el tercero DIOT {tr.rfc} ({op})" + (" · sugerencia" if igual else ""),
                           t(pantalla=0, clic=1, lectura=8) if igual else t(pantalla=0, lista=2, clic=1, lectura=10), tipo="captura", seguir=False)
        claros = [x for x in cotejo_diot if not x["empate"]]
        empates = [x for x in cotejo_diot if x["empate"]]
        self.medidas["diot_sugerencia"] = dict(terceros=len(cotejo_diot), iguales=sum(x["igual"] for x in cotejo_diot),
                                               distintas=[x for x in cotejo_diot if not x["igual"]], empates=empates,
                                               mixtos=sum(x["mixto"] for x in cotejo_diot))
        comprueba(claros and all(x["igual"] for x in claros),
                  f"F15.9 · Los {len(claros)} proveedores con una elección clara salen con la sugerencia DIOT que la persona eligió a mano",
                  f"{sum(x['igual'] for x in claros)} de {len(claros)} · {len(empates)} con empate 1–1 entre tipos de operación (la persona "
                  f"elige; la sugerencia va por importe y lo dice): " + ", ".join(f"{x['rfc']} persona {x['persona']} · sugerencia {x['sugerencia']}"
                                                                                for x in empates))
        if empates:
            hallazgo("diot_empate", f"{len(empates)} proveedores con 1 y 1 facturas de distinto tipo de operación: la DIOT lleva un tipo por "
                     f"tercero; lo decide el fiscalista", "fiscalista")
        r = self.fis.ver("envios/diot/", "DIOT", "Revisar la DIOT contra el papel de IVA (fiscalista)", lectura=180)
        pend = faltantes(r.content.decode())
        for f in pend:
            if f["decidible"] and f["opciones"]:
                self.fis.envia("envios/accion/", dict(accion="resolver", destino="diot", clave=f["clave"], decision=f["opciones"][0][0],
                                                      motivo="Revisado contra el papel de IVA: decisión del fiscalista"), "DIOT", "Decidir un faltante de la DIOT",
                               t(pantalla=0, lista=1, texto=1, clic=1, lectura=45), tipo="decisión")
        r, msg = self.fis.envia("envios/accion/", dict(accion="generar", clase="diot", destino="diot"), "DIOT", "Generar la DIOT", t(clic=1),
                                tipo="decisión")
        print(f"  DIOT: {len(terceros_pend)} terceros clasificados, {len(pend)} faltantes · {msg[:220]}")
        self.medidas["diot"] = dict(terceros_clasificados=len(terceros_pend), faltantes=[(x["clave"], x["texto"][:160]) for x in pend], mensaje=msg[:300])
        for clase in ("catalogo", "balanza"):
            r, msg = self.fis.envia("envios/accion/", dict(accion="generar", clase=clase), "Contabilidad electrónica", f"Generar el XML de {clase}",
                                    t(clic=1, lectura=20), tipo="decisión")
            print(f"  Contabilidad electrónica {clase}: {msg[:180]}")
            self.medidas[f"xml_{clase}"] = msg[:300]
        with self.ctx("fiscalista"):
            envios_ = list(EnvioSat.objects.order_by("id").values_list("id", "clase", "nombre_archivo"))
        for eid, clase, archivo in envios_:
            self.fis.baja(f"envios/{eid}/descargar/", "SAT", f"Descargar el archivo de {clase}", f"sat/{archivo}")
            fuera("fiscalista", "fiscal", "SAT", f"Presentar {clase} en el portal del SAT y guardar el acuse (fuera del sistema)", 12 if clase == "diot" else 8,
                  "Nada se presenta desde la aplicación (DEC-03)")
            r, msg = self.fis.envia("envios/accion/", dict(accion="acuse", envio=eid, folio=f"SIM-{clase.upper()}-0001", fecha="2027-02-14",
                                                           presento="Lic. Robles (fiscalista)"),
                                    "SAT", f"Registrar el acuse de {clase}", t(corto=3, archivo=1, clic=1), tipo="captura",
                                    archivos={"archivo": (f"acuse_{clase}.pdf", b"%PDF-1.4 acuse sintetico de la simulacion")})
            print(f"  Acuse {clase}: {msg[:160]}")
        # F15.5 · MA-15 · La hoja de captura sale del papel revisado: el fiscalista la descarga y captura en el portal con ella.
        from libro import declaracion
        hojas = {}
        for clase in ("iva", "isr", "retenciones"):
            self.fis.baja(f"fiscal/{clase}/hoja/", "Fiscal", f"Descargar la hoja de captura de {clase}", f"fiscal/hoja_{clase}.xlsx", formato="xlsx")
            with self.ctx("fiscalista"):
                try:
                    hojas[clase] = declaracion.hoja(clase, PER)
                except fiscal_.ErrorFiscal as e:
                    hojas[clase] = None
                    hallazgo("hoja_captura", f"Sin hoja de captura de {clase}", f"{e.codigo} · {e.mensaje[:160]}")
        fuera("fiscalista", "fiscal", "Fiscal", "Capturar y presentar la declaración provisional de ISR e IVA en el portal del SAT", 25,
              "Se captura en el SAT con la hoja de captura de cada papel revisado (en el orden del formulario)")
        nombres = {"iva": "IVA mensual", "isr": "ISR provisional", "retenciones": "Retenciones ISR e IVA"}
        leidos = {}
        for clase in ("iva", "isr", "retenciones"):
            h = hojas.get(clase)
            if h is None or h["a_pagar"] is None:
                continue
            pdf = acuse_pdf(f"SIM{clase.upper()}0001", "2027-02-05", f"{h['a_pagar']:.2f}", nombres[clase], RCN)
            (SALIDA / "insumos" / f"acuse_{clase}_enero_2027.pdf").write_bytes(pdf)
            self.con.envia("buzon/subir/", {}, "Fiscal", f"Subir al buzón el acuse de {clase}", t(archivo=1, clic=1), tipo="carga",
                           archivos={"archivos": (f"acuse_{clase}_enero_2027.pdf", pdf)})
        with self.ctx("fiscalista"):
            for x in declaracion.acuses_leidos(PER):
                leidos[x["cotejo"]["clase"]] = x
        for clase in ("iva", "isr", "retenciones"):
            x = leidos.get(clase)
            if x is not None and x["cotejo"]["coincide"]:
                r, msg = self.fis.envia("fiscal/accion/", dict(accion="acuse_leido", insumo=x["insumo"].id, presento="Lic. Robles (fiscalista)"), "Fiscal",
                                        f"Confirmar el acuse leído de la declaración ({clase})", t(pantalla=0, clic=1, lectura=15), tipo="decisión")
            else:
                if x is not None:
                    hallazgo("acuse_no_coincide", f"El acuse de {clase} no coincide con su hoja", " ".join(x["cotejo"]["diferencias"])[:200])
                r, msg = self.fis.envia("fiscal/accion/", dict(accion="acuse", clase=clase, numero_operacion=f"SIM{clase.upper()}0001",
                                                             fecha="2027-02-05", presento="Lic. Robles (fiscalista)", importe="0"), "Fiscal",
                                        f"Registrar a mano el acuse de la declaración ({clase})", t(corto=4, archivo=1, clic=1), tipo="captura",
                                        archivos={"archivo": (f"acuse_{clase}.pdf", b"%PDF-1.4 acuse sintetico de la simulacion")})
            print(f"  Acuse declaración {clase}: {msg[:160]}")
        from libro.models import AcuseFiscal
        with self.ctx("fiscalista"):
            por_buzon = AcuseFiscal.objects.filter(fuente__isnull=False, papel__periodo=PER).count()
        self.medidas["acuses_leidos"] = dict(por_buzon=por_buzon, leidos=sorted(leidos), hojas={k: (str(v["a_pagar"]) if v else None) for k, v in hojas.items()})
        comprueba(por_buzon >= 1 and all(leidos[k]["cotejo"]["coincide"] for k in leidos),
                  "F15.5 · Los acuses llegan por el buzón, se leen por reglas y coinciden con la hoja del papel revisado antes de registrarse",
                  f"{por_buzon} registrado(s) desde su lectura: {', '.join(sorted(leidos))}")

    def paquete(self):
        c = self.con
        c.ver("expediente/", "Expediente", "Revisar los requisitos del paquete del dueño", lectura=45)
        r, msg = c.envia("expediente/accion/", dict(accion="preparar", audiencia="Dueño", nota_ejecutiva=(
            "Enero cerró con utilidad. La cartera vencida está bajo control; hay un depósito de 3,000.00 por identificar y dos proveedores "
            "sin REP. Recomendamos pedir los REP antes del día 5.")), "Expediente", "Preparar el paquete del dueño y redactar la nota ejecutiva",
                         t(lista=1, texto=4, clic=1, lectura=90), tipo="captura")
        print(f"  Paquete: {msg[:200]}")
        r = c.ver("expediente/", "Expediente", "Revisar el paquete antes de aprobar", lectura=90)
        h = ocultos(r.content.decode(), accion="aprobar")
        if not h:
            hallazgo("paquete", "El expediente no ofrece aprobar el paquete", msg[:200])
            self.medidas["paquete"] = msg[:300]
            return
        r, msg = c.envia("expediente/accion/", dict(h, accion="aprobar"), "Expediente", "Aprobar el paquete", t(pantalla=0, clic=1), tipo="decisión")
        r, msg = c.envia("expediente/accion/", dict(accion="entregar", paquete=h["paquete"], destinatario="Dueño de RCN", medio="portal",
                                                    referencia="Portal del dueño"), "Expediente", "Publicar el paquete en el portal del dueño",
                         t(corto=2, lista=1, clic=1), tipo="decisión")
        print(f"  Publicación: {msg[:200]}")
        r = self.dueno.ver(f"{BASE}/dueno/", "Portal del dueño", "Abrir el portal y leer el paquete", lectura=240)
        h = ocultos(r.content.decode(), contiene='name="entrega"')
        if h:
            self.dueno.envia(f"{BASE}/dueno/acuse/", h, "Portal del dueño", "Acusar de recibido", t(pantalla=0, clic=1), tipo="decisión")
        with self.ctx("contador"):
            recibido = Entrega.objects.filter(recibida_en__isnull=False).exists()
            self.medidas["paquete"] = dict(paquetes=Paquete.objects.count(), recibido=recibido)
        comprueba(recibido, "El dueño acusó de recibido el paquete en su portal")

    # ── Recorrido completo
    def correr(self):
        self.alta()
        for i in range(4):
            BIT.semana = i + 1
            self.mi_dia(i)
            self.paso(f"Semana {i + 1} ({SEMANAS[i][0]:%d/%m}–{SEMANAS[i][1]:%d/%m}) · comprobantes")
            self.comprobantes(i)
            if ORDEN == "semanal":
                n = self.bandeja(f"comprobantes semana {i + 1}")
                print(f"  Bandeja (comprobantes): {dict(n)}")
                self.reglas()
                n = self.bandeja(f"después de aprobar reglas, semana {i + 1}")
                if n:
                    print(f"  Bandeja (tras reglas): {dict(n)}")
            self.paso(f"Semana {i + 1} · bancos")
            self.banco_semana(i)
            n = self.bandeja(f"{'comprobantes y ' if ORDEN == 'd1' else ''}banco semana {i + 1}")
            print(f"  Bandeja ({'D+1' if ORDEN == 'd1' else 'banco'}): {dict(n)}")
            if ORDEN == "d1":
                self.reglas()
                n = self.bandeja(f"después de aprobar reglas, semana {i + 1}")
                if n:
                    print(f"  Bandeja (tras reglas): {dict(n)}")
                n = self.bandeja(f"combinadas PUE de la semana {i + 1} (DEC-38)", self.con, solo_combinadas=True)
                print(f"  Bandeja del contador (combinadas PUE): {dict(n)}")
        BIT.semana = 5
        self.paso("Cierre de mes · identificación manual, caja chica y rectificación")
        self.identificar_a_mano()
        n = self.bandeja("identificación manual")
        print(f"  Bandeja (manual): {dict(n)}")
        self.cfdi_bancos()
        self.caja_chica()
        self.rectificacion_f5()
        self.conciliaciones()
        n = self.bandeja("por identificar y pendientes")
        print(f"  Bandeja (pendientes): {dict(n)}")
        n = self.bandeja("lo que sólo decide el contador", self.con)
        print(f"  Bandeja (contador): {dict(n)}")
        self.muestreo()
        self.revisar_conciliaciones()
        self.paso("Cierre de mes · cartera, reportes y cierre")
        self.cartera_externa()
        self.cifras()
        self.costo_de_ventas()
        self.reportes_y_auxiliares()
        self.cierre_contable()
        BIT.semana = 6
        self.paso("Fiscal y SAT (primera quincena de febrero)")
        self.fiscal()
        self.seguimiento_rep()
        self.paso("Paquete del dueño")
        self.paquete()
        self.papeles()
        self.decisiones()
        self.foto_f15()
        self.f16()
        self.ia_en_observacion()
        self.escribe()
        self.paso("Fin")

    def mi_dia(self, i):
        """F15.10 · «Mi día»: el auxiliar abre su cola del despacho al empezar la semana (una sola vista, por RFC)."""
        r = self.aux.ver("/despacho/mi-dia/", "Mi día", "Abrir «Mi día» al empezar la semana", lectura=10)
        txt = r.content.decode(errors="replace")
        rfcs = re.findall(r'id="empresa_([A-Z0-9&Ñ]+)"', txt)
        total = re.search(r'id="mi_dia_total"><b>(\d+)</b>', txt)
        self.medidas.setdefault("mi_dia", []).append(dict(semana=i + 1, empresas=rfcs, pendientes=int(total.group(1)) if total else None))
        if i == 0:
            comprueba(r.status_code == 200 and rfcs == [RCN], "F15.10 · «Mi día» de aux_rcn muestra sólo su empresa, calculada en su esquema",
                      ", ".join(rfcs))

    def cfdi_bancos(self):
        """F15.3 · El CFDI mensual de cada banco llega en febrero y se liga solo a las comisiones del mes (RFC + mes + IVA)."""
        def cfdi(cuenta, conceptos, folio):
            emisor = BANCOS_RFC[cuenta]
            return (f"{emisor[0]}_{folio}.xml", xml_cfdi(uuid=uuid_sintetico(f"SIM-ENE/BANCO/{folio}"), emisor=emisor, receptor=YO,
                                                       fecha="2027-01-31T23:00:00", serie="CB", folio=folio, metodo="PUE", forma="03", uso="G03",
                                                       conceptos=[concepto(d, i, clave="84121500") for d, i in conceptos]))
        xs = [cfdi(BBVA, [("Comisión por transferencias SPEI", "600.00"), ("Comisión por manejo de cuenta", "350.00")], "ENE27-01"),
              cfdi(BANORTE, [("Comisión por servicio de banca electrónica", "199.00")], "ENE27-02")]
        carpeta = SALIDA / "insumos" / "cfdi"
        for n, x in xs:
            (carpeta / n).write_bytes(x)
        fuera("auxiliar", "aux_rcn", "Comprobantes", "Bajar del portal del banco el CFDI de comisiones de enero (dos bancos)", 2)
        r, msg = self.aux.envia("buzon/subir/", {}, "Comprobantes", "Subir al buzón los CFDI de comisiones de los bancos", t(archivo=1, clic=1),
                                tipo="carga", archivos={"archivos": xs[0]})
        r, msg2 = self.aux.envia("buzon/subir/", {}, "Comprobantes", "Subir al buzón el CFDI de comisiones de Banorte", t(archivo=1, clic=1),
                                 tipo="carga", archivos={"archivos": xs[1]})
        from libro.models import ComprobanteLigado
        with self.ctx("contador"):
            ligas = list(ComprobanteLigado.objects.filter(estado="vigente", origen="comision").values_list("mov_id", "iva"))
            vivas = Propuesta.objects.filter(documento__emisor_rfc__in=[v[0] for v in BANCOS_RFC.values()], estado__in=VIVAS).count()
        iva = sum((v for _, v in ligas), D("0"))
        self.medidas["ligas_comisiones"] = dict(movimientos=sorted(m for m, _ in ligas), iva=str(iva), provisiones_vivas=vivas)
        print(f"  CFDI de los bancos: {len(ligas)} comisiones ligadas · IVA {iva:,.2f} · {msg[:100]} | {msg2[:100]}")
        comprueba(iva == D("183.84") and vivas == 0, "F15.3 · Los 183.84 de IVA de comisiones quedan ligados a los CFDI de los bancos (sin provisión)",
                  f"{len(ligas)} movimientos · {iva:,.2f}")

    def f16(self):
        """F16 · Lo no decidido sigue apagado y la e.firma no entra (DEC-03). Es una revisión, no trabajo de nadie: no suma minutos."""
        from despacho import capacidades
        from libro import buzon
        apagadas = [c for c in ("descarga_sat_agente", "banco_agregador", "portal_cliente") if not capacidades.encendida(c)]
        llave = b"\x30\x82\x05\x1c\x30\x4e" + bytes.fromhex("06092a864886f70d01050d") + b"\x00" * 64      # forma de una llave (sintética)
        codigos = []
        with self.ctx("auxiliar"):
            antes = FuenteArchivo.objects.count()
            for nombre, canal in (("FIEL_cliente.key", "carga"), ("CFDI.xml", "agente_sat"), ("CFDI.xml", "portal")):
                try:
                    buzon.recibir(nombre, llave if nombre.endswith(".key") else b"<x/>", canal=canal)
                    codigos.append("guardado")
                except buzon.ErrorBuzon as e:
                    codigos.append(e.codigo)
            guardados = FuenteArchivo.objects.count() - antes
        comprueba(len(apagadas) == 3 and codigos == ["BUZ-EFIRMA", "CAP-APAGADA", "CAP-APAGADA"] and guardados == 0,
                  "F16 · Lo no decidido sigue apagado (agente SAT, agregador, portal) y la e.firma no se guarda (DEC-03)",
                  f"{', '.join(apagadas)} · {', '.join(codigos)} · {guardados} archivos guardados")
        self.medidas["f16"] = dict(apagadas=apagadas, rechazos=codigos, guardados=guardados)

    def foto_f15(self):
        """F15.1 · Lo que debe salir idéntico con y sin la propuesta combinada: saldo por cuenta, cartera, aplicaciones y papel de IVA."""
        from libro.models import Aplicacion
        with self.ctx("fiscalista"):
            saldos = (PolizaLinea.objects.values("cuenta_id").annotate(d=Sum("debe"), h=Sum("haber")).order_by("cuenta_id"))
            netos = {x["cuenta_id"]: str(x["d"] - x["h"]) for x in saldos if x["d"] - x["h"]}
            docs = sorted([d.folio, d.tipo, str(d.total), str(d.insoluto), str(d.iva), str(d.iva_pendiente)] for d in DocumentoCartera.objects.all())
            apls = sorted([a.documento.folio, str(a.importe), str(a.iva_trasladado), a.clase, a.mov_id or "", str(a.fecha_efecto)]
                          for a in Aplicacion.objects.select_related("documento"))
            papel = fiscal_.papel_iva(PER)
            validadas = Propuesta.objects.filter(estado="validada").count()
            from libro import pue_combinada
            combinadas = sum(1 for c in Propuesta.objects.filter(estado="validada", evento_tipo__in=("COBRO", "PAGO")).values_list("contenido", flat=True)
                             if pue_combinada.es_combinada(c or {}))
        foto = dict(netos=netos, docs=docs, aplicaciones=apls, papel_iva=papel["cifras"], decisiones=validadas, combinadas=combinadas)
        (SALIDA / "foto_f15.json").write_text(json.dumps(foto, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
        self.medidas["foto_f15"] = dict(decisiones=validadas, combinadas=combinadas, orden=ORDEN)
        print(f"  Foto F15 ({ORDEN}): {validadas} decisiones · {combinadas} combinadas · {len(netos)} cuentas con saldo")
        nacen = self.medidas.get("nacen_con_propuesta", {})
        esperados = {"MB-9001", "MB-9002", "MB-9003", "MB-9004", "MB-9005", "MB-9006", "MB-9007", "NB-0001", "NB-0003", "NB-0004"}
        comprueba(set(nacen) == esperados, "F15.2 · Comisiones, su IVA, el traspaso (dos piernas), el fondeo y la reposición de caja nacen con propuesta",
                  f"{len(set(nacen) & esperados)} de {len(esperados)} · NB-0002 (sin referencia) sigue en aclaración")
        if ORDEN == "d1":
            comprueba(combinadas == 89, "F15.1 · Los 89 cobros y pagos de CFDI PUE del mismo día salen en propuesta combinada (los valida el contador)",
                      combinadas)

    def ia_en_observacion(self):
        """Después del mes (hecho todo con la IA apagada), el socio enciende la IA en observación con el proveedor simulado y el
        contador corre los agentes sobre enero: qué cubren hoy, qué observan y dónde se abstienen. Nada de esto escribe en el diario."""
        from django.conf import settings
        from despacho import ia
        from libro.models import PropuestaIA
        self.paso("IA en observación (proveedor simulado) sobre el mes ya cerrado")
        settings.IA_PROVEEDOR = "simulado"
        if not ia.encendida():                       # con SIM_IA=simulado ya estaba encendida desde el día 1
            ia.encender(self.u["francisco"], "Simulación: comparar el mes con y sin IA (observación)")
        r, msg = self.con.envia("agentes/accion/", dict(accion="analizar"), "Agentes", "Correr los agentes de IA sobre enero (observación)",
                                t(clic=1, lectura=10), tipo="consulta")
        self.con.ver("agentes/", "Agentes", "Leer lo que observaron los agentes", lectura=120)
        with self.ctx("contador"):
            filas = list(PropuestaIA.objects.order_by("id").values_list("agente", "resultado", "clave", "contenido", "motivo"))
        por = defaultdict(Counter)
        ejemplos = defaultdict(list)
        for agente, resultado, clave, contenido, motivo in filas:
            por[agente][resultado] += 1
            if len(ejemplos[agente]) < 4:
                texto = (contenido or {}).get("titulo") or (contenido or {}).get("texto") or motivo or ""
                ejemplos[agente].append(f"{resultado} · {clave} · {str(texto)[:160]}")
        self.medidas["ia"] = dict(mensaje=msg[:300], por_agente={k: dict(v) for k, v in por.items()}, ejemplos=dict(ejemplos))
        # F14.6 · Lo que AG-05 observa sobre el mes cerrado, ¿ya estaba marcado en la ficha antes de validar?
        atipicas = {int(clave.split("|")[2]) for agente, resultado, clave, _, _ in filas
                    if agente == "AG-05" and resultado == "mostrada" and clave.startswith("AG-05|atipica|")}
        previas = {x["documento"] for x in self.medidas.get("senales", []) if "AG-05" in x["agentes"] and x["documento"]}
        # Antes de validar, AG-05 sólo puede comparar contra lo ya validado. ¿Cuántos conceptos del mismo proveedor estaban validados
        # cuando se validó cada atípica? (el orden de las pólizas es el orden de las decisiones; el mínimo es `ia.ag05.historial_minimo`)
        from libro import parametros
        from libro.models import ClasificacionLinea
        historial = {}
        with self.ctx("contador"):
            minimo = parametros.entero("ia.ag05.historial_minimo", date(2027, 1, 31)) or 5
            for p in Propuesta.objects.filter(documento_id__in=atipicas, estado="validada").select_related("documento"):
                historial[p.documento_id] = dict(
                    referencia=p.documento.referencia, poliza=p.poliza_id,
                    conceptos_previos=ClasificacionLinea.objects.filter(propuesta__estado="validada", propuesta__poliza_id__lt=p.poliza_id,
                                                                         propuesta__documento__emisor_rfc=p.documento.emisor_rfc)
                    .exclude(propuesta__documento_id=p.documento_id).count())
        alcanzables = {d for d, h in historial.items() if h["conceptos_previos"] >= minimo}
        self.medidas["ag05_cotejo"] = dict(despues_del_cierre=sorted(atipicas), antes_de_validar=sorted(previas),
                                           no_marcadas_antes=sorted(atipicas - previas), solo_antes=sorted(previas - atipicas),
                                           minimo=minimo, historial_al_validar={str(k): v for k, v in sorted(historial.items())},
                                           con_historial_suficiente=sorted(alcanzables))
        if IA_SIM == "simulado":
            comprueba(bool(alcanzables) and alcanzables <= previas,
                      "F14.6 · Toda cuenta atípica cuyo proveedor ya tenía historial al validarla estaba marcada en su ficha antes de validar",
                      f"{len(alcanzables & previas)} de {len(alcanzables)} con historial ≥ {minimo}; {len(atipicas & previas)} de {len(atipicas)} "
                      "del análisis posterior al cierre")
            sin = sorted(atipicas - alcanzables)
            if sin:
                hallazgo("AG05-SIN-HISTORIAL",
                         f"{len(sin)} de {len(atipicas)} cuentas atípicas que AG-05 ve después del cierre no podían marcarse antes de validar: "
                         f"su proveedor tenía menos de {minimo} conceptos validados en ese momento (el sistema arranca en enero sin historial "
                         "previo; el análisis posterior ya ve el mes completo). La meta de F14.6 «las 5 marcadas antes» no se alcanza en el "
                         "primer mes.", "; ".join(f"{historial[d]['referencia']}: {historial[d]['conceptos_previos']} previos" for d in sin if d in historial))
        print(f"  IA: {msg[:160]}")
        for k in sorted(por):
            print(f"    {k}: {dict(por[k])}")
        ia.apagar(self.u["francisco"], "Fin de la observación de la simulación")
        settings.IA_PROVEEDOR = "ninguno"

    # ── F14.6 · V-18 · Muestra del contador
    def muestreo(self):
        """La tarea de los lunes 07:00 elige la muestra de la semana anterior (sin persona); el contador la revisa póliza por póliza.
        Con el supuesto de la simulación (5 %, ponderado): más peso a terceros nuevos, a lo que marcó AG-05 y a Wilson bajo."""
        from datetime import timedelta
        from libro import muestreo as mu
        from libro.tareas_cola import programar_muestreo
        lunes = sorted({mu.semana_de(date(2027, 1, 1) + timedelta(days=k))[1] for k in range(31)})
        for lu in lunes:
            programar_muestreo(lu + timedelta(days=7))             # la tarea programada (cola inmediata en la simulación)
        with self.ctx("contador"):
            muestras = list(Muestra.objects.order_by("semana"))
            por_revisar = list(MuestraPoliza.objects.filter(resultado__isnull=True).select_related("poliza").order_by("muestra__semana", "id"))
            antes = mu.indicador()
        self.con.ver("muestreo/", "Muestra", "Abrir la muestra de la semana", lectura=20)
        marcadas = {x["propuesta"] for x in self.medidas.get("senales", []) if "AG-05" in x["agentes"]}
        for mp in por_revisar:
            self.con.ver(f"polizas/{mp.poliza_id}/", "Muestra", f"Revisar la póliza {mp.poliza.folio} de la muestra", lectura=45)
            self.con.envia("muestreo/accion/", dict(accion="revisar", muestra_poliza=mp.id, resultado="sin_observacion", nota=""), "Muestra",
                           f"Registrar la revisión de {mp.poliza.folio}", t(pantalla=0, clic=1), tipo="decisión")
        with self.ctx("contador"):
            ind = mu.indicador()
            pol_marcadas = list(Propuesta.objects.filter(id__in=marcadas, poliza__isnull=False).values_list("poliza_id", flat=True))
            con_marca = MuestraPoliza.objects.filter(poliza_id__in=pol_marcadas).count()
            self.medidas["muestreo"] = dict(semanas=[dict(semana=m.semana, universo=m.universo, elegidas=m.elegidas, porcentaje=str(m.porcentaje),
                                                         criterio=m.criterio) for m in muestras],
                                            revisadas=ind["revisadas"], ajustes=ind["ajustes"], por_100=ind["por_100"], antes=antes,
                                            elegidas_con_marca_ag05=con_marca)
        print(f"  Muestra: {sum(m.elegidas for m in muestras)} de {sum(m.universo for m in muestras)} pólizas en {len(muestras)} semanas · "
              f"{ind['revisadas']} revisadas · {ind['ajustes']} ajustes · {con_marca} con marca de AG-05")
        comprueba(muestras and ind["revisadas"] == sum(m.elegidas for m in muestras) and all(m.elegidas >= 1 for m in muestras if m.universo),
                  "F14.6 · La muestra semanal del contador se elige y se revisa completa (supuesto: 5 % ponderado)",
                  f"{ind['revisadas']} pólizas en {len(muestras)} semanas")

    # ── F14.5 · MA-20 · Seguimiento de REP pendientes
    def seguimiento_rep(self):
        """Días hábiles 1 a 5 a las 09:00 la tarea abre o actualiza el seguimiento por tercero y prepara el recordatorio; el auxiliar lo
        revisa y lo envía. El papel de IVA no cambia. C-141 y C-142 (proveedores sin REP) y V-090 (REP por 5,000.00 de 5,800.00)."""
        from libro.tareas_cola import programar_seguimiento_rep
        with self.ctx("fiscalista"):
            antes = fiscal_.papel("iva", PER)
        out = programar_seguimiento_rep(date(2027, 2, 5))
        with self.ctx("fiscalista"):
            despues = fiscal_.papel("iva", PER)
            segs = list(SeguimientoRep.objects.filter(periodo=PER).order_by("tipo", "id"))
            resumen = [dict(tipo=x.tipo, estado=x.estado, iva=str(x.iva_detenido), folios=[d["folio"] for d in x.documentos]) for x in segs]
            borr = list(BorradorMensaje.objects.filter(tipo="rep_pendiente").order_by("id").values_list("id", "asunto"))
        self.medidas["seguimiento_rep"] = dict(tarea=out, seguimientos=resumen, borradores=len(borr))
        print(f"  Seguimiento REP: {out} · {resumen}")
        cxp = [x for x in resumen if x["tipo"] == "CXP"]
        cxc = [x for x in resumen if x["tipo"] == "CXC"]
        comprueba(sorted(f for x in cxp for f in x["folios"]) == ["C-141", "C-142"] and sum(D(x["iva"]) for x in cxp) == D("1600.00"),
                  "F14.5 · C-141 y C-142 abren seguimiento de REP con 1,600.00 de IVA detenido", "; ".join(f"{x['folios']} {x['iva']}" for x in cxp))
        comprueba(any(x["estado"] == "en_disputa" and x["iva"] == "110.34" and "V-090" in x["folios"] for x in cxc),
                  "F14.5 · V-090 queda en disputa con 110.34 (REP por 5,000.00 contra 5,800.00 aplicados)", "; ".join(f"{x['folios']} {x['estado']} {x['iva']}" for x in cxc))
        comprueba((antes["hash"], antes["cifras"]) == (despues["hash"], despues["cifras"]), "F14.5 · La tarea de seguimiento no cambia el papel de IVA",
                  antes["hash"][:12])
        self.aux.ver("cartera/rep/", "Cartera", "Revisar los seguimientos de REP del mes", lectura=60)
        r = self.aux.ver("borradores/", "Cartera", "Revisar los recordatorios de REP", lectura=30 * max(len(borr), 1))
        for bid, asunto in borr:
            h = ocultos(r.content.decode(), contiene=f'name="borrador" value="{bid}"') or {}
            fuera("auxiliar", "aux_rcn", "Cartera", f"Pedir el REP por correo ({asunto[:60]})", 1)
            self.aux.envia("borradores/accion/", dict(h, accion="enviado", medio="copiado"), "Cartera", "Marcar enviado el recordatorio de REP",
                           t(pantalla=0, lista=1, clic=1), tipo="captura")

    # ── F14.6 · Cada póliza, una decisión
    def decisiones(self):
        with self.ctx("contador"):
            validadas = Propuesta.objects.filter(estado="validada").count()
            polizas = Poliza.objects.filter(fecha_economica__gte=date(2027, 1, 1)).exclude(tipo="apertura").count()
            manuales = Poliza.objects.filter(fecha_economica__gte=date(2027, 1, 1), propuestas__isnull=True).exclude(tipo="apertura").count()
        ok = [r for r in BIT.filas if r["url"].endswith("validar/") and r["tipo"] == "decisión" and str(r["estado"]) in ("200", "302")]
        en_bandeja = sum(1 for r in ok if r["url"].endswith("bandeja/validar/"))
        capturas = sum(1 for r in ok if r["url"].endswith("polizas/validar/"))
        self.medidas["decisiones"] = dict(validaciones=len(ok), en_bandeja=en_bandeja, capturas_manuales=capturas, propuestas_validadas=validadas,
                                          polizas=polizas, polizas_sin_propuesta=manuales,
                                          plegadas=sum(v for k, v in self.medidas.get("fichas", {}).items() if k.endswith("plegada")))
        # Dos caminos, los dos de una póliza por petición: «Por validar» (una propuesta) y la captura manual del contador (D-262, costo de
        # ventas con el reporte de almacén firmado). Ninguno recibe una lista.
        comprueba(len(ok) == polizas and en_bandeja == validadas and capturas == manuales,
                  "F14.6 · Cada póliza sale de una decisión individual (una petición por póliza, sin lotes)",
                  f"{len(ok)} validaciones ({en_bandeja} en «Por validar» · {capturas} captura manual) · {validadas} propuestas validadas · {polizas} pólizas")

    # ── Cifras finales
    def cifras(self):
        print("\n── Cifras")
        with self.ctx("contador"):
            s = consultas.saldo
            lineas = PolizaLinea.objects.filter(poliza__fecha_economica__gte=date(2027, 1, 1)).exclude(poliza__tipo="apertura")
            tot = lineas.aggregate(d=Sum("debe"), h=Sum("haber"))

            def lab(tipo, pref):
                return DocumentoCartera.objects.filter(tipo=tipo, folio__startswith=pref).aggregate(x=Sum("insoluto"))["x"]
            cifras = dict(polizas_enero=Poliza.objects.filter(fecha_economica__gte=date(2027, 1, 1)).exclude(tipo="apertura").count(),
                          renglones=lineas.count(), debe=str(tot["d"]), haber=str(tot["h"]), documentos_fiscales=DocumentoFiscal.objects.count(),
                          propuestas=dict(Counter(Propuesta.objects.values_list("estado", flat=True))), bbva=str(s(BBVA)), banorte=str(s(BANORTE)),
                          caja=str(s(CAJA)), cxc=str(DocumentoCartera.objects.filter(tipo="CXC").aggregate(x=Sum("insoluto"))["x"]),
                          cxp=str(DocumentoCartera.objects.filter(tipo="CXP").aggregate(x=Sum("insoluto"))["x"]),
                          cxc_laboratorio=str(lab("CXC", "V-")), cxp_laboratorio=str(lab("CXP", "C-")), inventario=str(s("115-01-000") - INV_INICIAL),
                          v073=str(DocumentoCartera.objects.get(folio="V-073").insoluto),
                          por_identificar=str(s("205-99-000")))
        self.medidas["cifras"] = cifras
        for k, v in cifras.items():
            print(f"  {k}: {v}")
        comprueba(cifras["debe"] == cifras["haber"], "Debe = Haber en enero", cifras["debe"])
        comprueba(cifras["cxc_laboratorio"] == "2044754.49", "CxC de los documentos del laboratorio = resultados_esperados.json (2,044,754.49)",
                  cifras["cxc_laboratorio"])
        comprueba(cifras["cxp_laboratorio"] == "1185357.86", "CxP de los documentos del laboratorio = resultados_esperados.json (1,185,357.86)",
                  cifras["cxp_laboratorio"])
        comprueba(cifras["inventario"] == "1182794.74", "Inventario (compras de mercancía) = 1,182,794.74 del laboratorio", cifras["inventario"])
        comprueba(cifras["v073"] == "0.01", "F6 · V-073 conserva 0.01 de saldo: no se cancela solo", cifras["v073"])
        esperado = self.m.bbva_saldo_ini + sum(m[4] - m[3] for m in self.m.bbva)
        comprueba(D(cifras["bbva"]) == esperado, "Saldo de BBVA en libros = saldo final del estado del banco", f"{cifras['bbva']} vs {esperado}")
        esperado_n = sum(m[4] - m[3] for m in self.m.banorte)
        comprueba(D(cifras["banorte"]) == esperado_n, "Saldo de Banorte en libros = saldo final del estado del banco", f"{cifras['banorte']} vs {esperado_n}")
        comprueba(D(cifras["caja"]) == D("5000.00"), "Caja chica repuesta: el fondo vuelve a 5,000.00", cifras["caja"])

    # ── Papeles de trabajo que la persona arma en Excel (lo que el sistema no exporta)
    def papeles(self):
        # F15.7 · MA-17 · El expediente de papeles del periodo en un clic (se arma en la cola, con su manifiesto de huellas).
        r, msg = self.con.envia("cierre/papeles/", {}, "Cierre", "Pedir el expediente de papeles de trabajo (ZIP)", t(clic=1), tipo="captura")
        from libro import papeles as papeles_
        from libro.models import ExpedientePapeles
        with self.ctx("contador"):
            e = ExpedientePapeles.objects.filter(periodo=PER).order_by("-id").first()
            ok = papeles_.verificar(e)[0] if e is not None and e.estado == "listo" else False
        if e is not None and ok:
            self.con.baja(f"cierre/papeles/{e.id}/", "Cierre", "Descargar el expediente de papeles (ZIP)", f"papeles/{e.nombre}")
        self.medidas["expediente_papeles"] = dict(estado=e.estado if e else None, archivos=(e.manifiesto or {}).get("archivos") if e else None,
                                                  tamano=e.tamano if e else None)
        comprueba(ok, "F15.7 · El expediente de papeles de enero sale en ZIP con su manifiesto verificado",
                  f"{(e.manifiesto or {}).get('archivos')} archivos · {e.tamano:,} bytes" if e and e.tamano else msg[:120])
        with self.ctx("contador"):
            for clave, cb in self.cb.items():
                c = bancos.conciliar(cb, PER)
                wb = openpyxl.Workbook()
                k = 5                       # primer renglón de datos: dos notas, un renglón en blanco y el encabezado
                resumen = [["Saldo según estado de cuenta al 31/01/2027", c["saldo_banco"]],
                           ["(−) Cheques y cargos en tránsito", c["cheques"]],
                           ["(+) Depósitos en tránsito", c["depositos"]],
                           ["(=) Saldo conciliado", f"=B{k}-B{k + 1}+B{k + 2}"],
                           [f"Saldo según libros (auxiliar {clave})", c["libros"]],
                           ["Diferencia (debe ser cero)", f"=B{k + 3}-B{k + 4}"],
                           ["Movimientos del banco sin póliza", len(c["sin_poliza"])],
                           ["Movimientos conciliados", c["n_conciliados"]],
                           ["Resultado", "Cuadra" if c["cuadra"] else "No cuadra"],
                           ["Revisada por el contador", c["revisada"].revisada_por if c["revisada"] else "pendiente"]]
                h1 = hoja(wb, "Conciliación", ["Concepto", "Importe"], resumen, anchos=[50, 20], formatos=[None, MXN],
                          nota=[f"Refacciones del Centro Norte · Conciliación bancaria {cb.alias} · enero 2027",
                                "Cédula armada por el auxiliar a partir de la pantalla «Conciliación» (el sistema no la exporta)"], primera=True)
                assert h1.primer_renglon == k
                comprueba(c["diferencia"] == c["conciliado"] - c["libros"] and c["conciliado"] == c["saldo_banco"] - c["cheques"] + c["depositos"],
                          f"La cédula de {cb.alias} reproduce con fórmulas la conciliación del sistema", c["diferencia"])
                det = []
                for x in c["conciliados"]:
                    m = x["mov"]
                    det.append([m.mov_id, m.fecha_op, m.descripcion, m.cargo, m.abono, "conciliado", x["poliza"].folio])
                for x in c["sin_poliza"]:
                    m = x["mov"]
                    det.append([m.mov_id, m.fecha_op, m.descripcion, m.cargo, m.abono, "sin póliza", ""])
                n_det = len(det)
                det.append(["Total", None, f"{n_det} movimientos", f"=SUM(D2:D{n_det + 1})", f"=SUM(E2:E{n_det + 1})", "", ""])
                hoja(wb, "Detalle", ["Mov.", "Fecha", "Descripción", "Cargo", "Abono", "Estado", "Póliza"], det, anchos=[10, 11, 44, 14, 14, 14, 14],
                     formatos=[None, "dd/mm/yyyy", None, MXN, MXN])
                guarda(wb, "papeles", f"Conciliacion_bancaria_{cb.banco}_enero_2027.xlsx")
            # Conciliación de cartera: sistema contra la relación del cliente, por UUID
            for tipo, nombre in (("CXC", "clientes"), ("CXP", "proveedores")):
                sis = {str(d.uuid_cfdi): d for d in DocumentoCartera.objects.filter(tipo=tipo).select_related("tercero") if d.uuid_cfdi}
                cli = {f[4]: f for f in self.cartera_cliente[tipo] if f[4]}
                filas = []
                for u in sorted(set(sis) | set(cli), key=lambda x: (sis[x].folio if x in sis else cli[x][0])):
                    d, f = sis.get(u), cli.get(u)
                    s_sis = d.insoluto if d else D("0")
                    s_cli = f[6] if f else D("0")
                    if f is None and s_sis == 0:
                        continue
                    dif = s_sis - s_cli
                    estado = ("Coincide" if dif == 0 and d and f else "Sólo en el despacho" if f is None else "Sólo en el cliente" if d is None
                              else "Diferencia")
                    filas.append([d.folio if d else f[0], d.tercero.nombre if d else f[3], u, s_sis, s_cli, dif, estado])
                for f in self.cartera_cliente[tipo]:
                    if not f[4]:
                        filas.append([f[0], f[3], "(sin UUID)", D("0"), f[6], -f[6], "Sólo en el cliente · sin CFDI"])
                n = Counter(x[6] for x in filas)
                k = 5
                for i, x in enumerate(filas):
                    x[5] = f"=D{k + i}-E{k + i}"          # la diferencia se calcula en la hoja
                u = k + len(filas) - 1
                filas.append(["Total", f"{len(filas)} documentos", "", f"=SUM(D{k}:D{u})", f"=SUM(E{k}:E{u})", f"=SUM(F{k}:F{u})", ""])
                wb = openpyxl.Workbook()
                hoja(wb, "Conciliación", ["Folio", "Tercero", "UUID", "Saldo despacho", "Saldo cliente", "Diferencia", "Resultado"], filas,
                     anchos=[9, 34, 38, 15, 15, 13, 28], formatos=[None, None, None, MXN, MXN, MXN],
                     nota=[f"Conciliación de {nombre} al 31/01/2027 · despacho contra el reporte del cliente, por UUID",
                           " · ".join(f"{k}: {v}" for k, v in sorted(n.items()))], primera=True)
                guarda(wb, "papeles", f"Conciliacion_{nombre}_31-01-2027.xlsx")
                self.medidas[f"conciliacion_cartera_{nombre}"] = dict(n)

    def escribe(self):
        campos = ["n", "semana", "rol", "usuario", "modulo", "tarea", "tipo", "dentro_del_sistema", "segundos", "estado", "url", "detalle"]
        with open(SALIDA / "bitacora_acciones.csv", "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=campos)
            w.writeheader()
            w.writerows(BIT.filas)
        (SALIDA / "medidas.json").write_text(json.dumps(dict(medidas=self.medidas, comprobaciones=COMPROBACIONES, hallazgos=HALLAZGOS,
                                                             tiempos=TIEMPOS, lectura=LECTURA), ensure_ascii=False, indent=1, default=str),
                                             encoding="utf-8")
        print(f"\nBitácora: {len(BIT.filas)} acciones · {sum(1 for c in COMPROBACIONES if c['ok'])} de {len(COMPROBACIONES)} comprobaciones · "
              f"{len(HALLAZGOS)} hallazgos")


if __name__ == "__main__":
    Simulacion().correr()
