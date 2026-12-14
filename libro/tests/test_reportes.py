"""F11 · Reportes y paquete del dueño (M12 · M15 · A12 · A23 · biblia §10.4 y §10.5 · B-25 · B-28).

Pruebas obligatorias de la ficha:
  · Una venta con dos cobros cuenta una vez.
  · Exportación = pantalla = mayor.
  · GEN-VOL · concentración C-07 11.6 %, C-02 9.4 %, C-01 9.2 % (y «Costo pendiente · margen provisional»).
Y las del generador (sin SQL libre, máximo 24 columnas, agregación validada, «n/a», versión y contraste contra el mayor
antes de publicar), la nota ejecutiva (con y sin AG-08) y el rol del dueño (sólo lo publicado de su empresa).
"""
import io
import re
from datetime import date
from decimal import Decimal as D
from pathlib import Path
from unittest import mock

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import transaction
from django.db.utils import DatabaseError
from django.test import Client, SimpleTestCase, TestCase
from django.urls import get_resolver, reverse
from django.utils import timezone
from openpyxl import load_workbook

from despacho import ia
from despacho.contexto import contexto_empresa
from despacho.esquemas import PRIVILEGIOS
from despacho.models import Asignacion, BitacoraDespacho
from despacho.respaldo import TABLAS
from despacho.servicios import asignar
from despacho.tests.base import usuario
from libro import agentes, clasificacion, consultas, estados, expediente, exportar, parametros, reportes, terceros
from libro.agentes_simulado import ProveedorSimulado
from libro.contabilidad import contabilizar
from libro.expediente import ErrorExpediente
from libro.ingesta import registrar_cfdi
from libro.models import Bitacora, Entrega, Paquete, PlantillaReporte, Poliza, Propuesta, PropuestaIA, Tercero
from libro.reportes import ErrorReporte
from libro.sintetico import MERCADOS_DEL_VALLE, NOMBRES, RCN, concepto, gen_vol, uuid_sintetico, xml_cfdi

from .base import MIC, PER, SNO, Nucleo, ajustes, cliente, sql_dueno
from .test_cartera import BANCO, ENE, Base as BaseCartera, aplica, diciembre, enero
from .test_cierre import HOY, Base
from .test_expediente import cerrado_y_emitido
from .test_lotes_cobertura import f02

U = f"/e/{MIC}/{PER}"
YO = (SNO, NOMBRES[SNO])


def pesos(v):
    return D(str(v)).quantize(D("0.01"))


def hoja(datos):
    """Las hojas de un Excel exportado: {título: [renglones]}."""
    wb = load_workbook(io.BytesIO(datos))
    return {ws.title: [list(r) for r in ws.iter_rows(values_only=True)] for ws in wb.worksheets}


def pie(renglones):
    """El renglón de totales de una hoja exportada."""
    return next(r for r in renglones if r and r[0] == "Total")


def movimiento(cuenta, periodo):
    ini, fin = consultas.limites(periodo)
    return consultas.saldo(cuenta, hasta=fin, desde=ini)


# ══════════════════════════════════════════════════════════════════════════════ Una venta con dos cobros cuenta una vez
@ajustes
class VentaConDosCobros(BaseCartera, TestCase):
    @classmethod
    def setUpTestData(cls):
        diciembre(cls)
        enero(cls)

    def setUp(self):
        super().setUp()
        dos = xml_cfdi(uuid=uuid_sintetico("F11/V-070"), emisor=YO, receptor=MERCADOS_DEL_VALLE, fecha="2027-01-20T10:00:00", serie="V", folio="070",
                       conceptos=[concepto("Servicio en dos pagos", "86.21", iva="13.79")])
        with self.ctx(periodo=ENE):
            registrar_cfdi("V-070.xml", dos)
        self.valida("V-070")
        for n, importe in enumerate(("60.00", "40.00"), start=1):
            aplica(self, f"MB-7{n}", date(2027, 1, 20 + n), BANCO, [("V-070", importe)], ENE)

    def test_una_venta_con_dos_cobros_cuenta_una_vez_en_ventas_y_cobros(self):
        with self.ctx(periodo=ENE):
            r = reportes.ventas_cobros(ENE, nivel="detalle")
            suyas = [f for f in r.filas if f["folio"] == "V-070"]
            self.assertEqual(len(suyas), 1, "Una factura con dos cobros es un renglón")
            (f,) = suyas
            self.assertEqual((f["ventas"], f["facturado"], f["cobrado_mes"], f["cobrado_previos"], f["por_cobrar"]),
                             (D("86.21"), D("100.00"), D("100.00"), D("0.00"), D("0.00")))
            # Lo cobrado en enero de facturas de diciembre va en su columna: V-001 12,000.00 y V-002 400.00.
            previos = {x["folio"]: x["cobrado_previos"] for x in r.filas if x["cobrado_previos"]}
            self.assertEqual(previos, {"V-001": D("12000.00"), "V-002": D("400.00")})
            self.assertEqual(r.iva, "Ambos, rotulado")
            # Ventas sin IVA = mayor (cuentas de ingresos, movimiento de enero); por cobrar = cuentas de control.
            self.assertTrue(r.cuadra)
            self.assertEqual(r.totales["ventas"], -(movimiento("401-00-000", ENE) + movimiento("402-00-000", ENE)))
            self.assertEqual(r.totales["por_cobrar"], consultas.saldo("105-00-000"))
            resumen = reportes.ventas_cobros(ENE)
            valle = next(x for x in resumen.filas if x["rfc"] == MERCADOS_DEL_VALLE[0])
            self.assertEqual(resumen.totales, r.totales | {"documentos": resumen.totales["documentos"]})
            self.assertEqual(valle["_enlace"], ("reporte", "ventas_cobros", valle["_tercero"]))            # cada cifra abre su detalle
            del_cliente = reportes.fijo("ventas_cobros", ENE, tercero=valle["_tercero"])
            self.assertEqual(sum(x["ventas"] for x in del_cliente.filas), valle["ventas"])
            self.assertTrue(all(x["_enlace"][0] == "poliza" for x in del_cliente.filas))

    def test_el_generador_suma_el_total_del_documento_una_vez_aunque_tenga_dos_aplicaciones(self):
        definicion = dict(fuente="aplicaciones", columnas=["folio", "aplicaciones", "documentos", "total_documento", "importe"],
                          filtros=[["folio", "=", "V-070"]],
                          formulas=[dict(titulo="% cobrado", a="importe", op="%", b="total_documento")])
        with self.ctx(periodo=ENE):
            r = reportes.ejecutar(definicion, ENE)
            self.assertEqual(len(r.filas), 2)                                    # dos cobros: dos renglones del detalle…
            self.assertEqual(r.totales, dict(aplicaciones=2, documentos=1, total_documento=D("100.00"), importe=D("100.00"), f1=D("100.0")))
            agrupado = reportes.ejecutar(dict(definicion, columnas=["tercero", "aplicaciones", "documentos", "total_documento", "importe"],
                                              agrupar=["tercero"]), ENE)
            (g,) = agrupado.filas                                                 # …y una sola venta al agrupar por cliente
            self.assertEqual((g["aplicaciones"], g["documentos"], g["total_documento"], g["importe"], g["f1"]),
                             (2, 1, D("100.00"), D("100.00"), D("100.0")))
            self.assertIn("cuenta cada documento una vez", " ".join(agrupado.notas))
            self.assertEqual(g["_enlace"], ("grupo", {"tercero": MERCADOS_DEL_VALLE[1]}))
            detalle = reportes.ejecutar(dict(definicion, columnas=["tercero", "aplicaciones", "documentos", "total_documento", "importe"],
                                             agrupar=["tercero"]), ENE, abrir={"tercero": MERCADOS_DEL_VALLE[1]})
            self.assertEqual((len(detalle.filas), detalle.totales["importe"]), (2, D("100.00")))


# ══════════════════════════════════════════════════════════════════════════════ Diciembre V4: reportes, exportación y generador
@ajustes
@HOY
class ReportesDicV4(Base):
    def assertRep(self, codigo, fn, *a, **k):
        return self.assertError(codigo, fn, *a, clase=ErrorReporte, **k)

    def test_reportes_fijos_de_diciembre_cuadran_con_el_mayor(self):
        with self.con():
            polizas = Poliza.objects.count()
            v, c = reportes.ventas_cobros(PER), reportes.compras_pagos(PER)
            self.assertEqual({k: v.totales[k] for k in ("ventas", "facturado", "cobrado_mes", "cobrado_previos", "por_cobrar")},
                             dict(ventas=D("29500.00"), facturado=D("34800.00"), cobrado_mes=D("11020.00"), cobrado_previos=D("6000.00"),
                                  por_cobrar=D("17200.00")))
            self.assertEqual(v.totales["ventas"], -(movimiento("401-00-000", PER) + movimiento("402-00-000", PER)))
            self.assertEqual((v.totales["por_cobrar"], c.totales["por_pagar"]), (consultas.saldo("105-00-000"), -consultas.saldo("201-00-000")))
            self.assertEqual(c.totales["por_pagar"], D("4760.00"))
            self.assertEqual(c.totales["vencido"] + c.totales["vence_30"] + c.totales["vence_despues"], c.totales["por_pagar"])
            self.assertEqual(c.totales["pagado_mes"] + c.totales["pagado_previos"], D("13800.00"))
            self.assertTrue(v.cuadra and c.cuadra)
            # Cartera por antigüedad: con IVA, por documento con UUID y moneda, y su suma es la cuenta de control.
            for tipo, cuenta, signo in (("CXC", "105-00-000", 1), ("CXP", "201-00-000", -1)):
                a = reportes.antiguedad(tipo, PER, nivel="detalle")
                self.assertEqual((a.iva, a.totales["saldo"], a.cuadra), ("Con IVA", signo * consultas.saldo(cuenta), True))
                self.assertEqual(a.totales["saldo"], a.totales["por_vencer"] + sum(a.totales[f"t{i}"] for i in range(4)))
                self.assertTrue(a.filas and all(f["moneda"] == "MXN" for f in a.filas))
                if tipo == "CXC":                                               # A-101 viene de la apertura, sin CFDI; A-105 trae su UUID
                    self.assertEqual({f["folio"]: bool(f["uuid"]) for f in a.filas}, {"A-101": False, "A-105": True})
            self.assertEqual([c.titulo for c in reportes.antiguedad("CXC", PER).columnas][3:], ["Por vencer", "0–30", "31–60", "61–90", "Más de 90", "Saldo"])
            self.assertEqual((Poliza.objects.count(), PlantillaReporte.objects.count()), (polizas, 0))            # un reporte no escribe

    def test_concentracion_sin_iva_con_aviso_por_parametro(self):
        with self.con():
            r = reportes.concentracion(PER, "clientes")
            self.assertEqual((r.iva, r.totales["importe"], r.cuadra), ("Sin IVA", D("29500.00"), True))
            self.assertEqual(sum(f["importe"] for f in r.filas), D("29500.00"))
            self.assertEqual(r.filas[0]["parte"], reportes.porcentaje(r.filas[0]["importe"], D("29500.00")))
            self.assertEqual(r.filas[-1]["acumulado"], D("100.0"))
            self.assertTrue(any("supera el 30 % del parámetro" in a for a in r.avisos))
            self.assertTrue(reportes.concentracion(PER, "proveedores").avisos)
            parametros.definir("reportes.concentracion_aviso", 95, "Política del contador para esta empresa", date(2026, 12, 1))
            self.assertEqual(reportes.concentracion(PER, "clientes").avisos, [])                             # el umbral vive en la tabla
            self.assertRep("REP-LADO", reportes.concentracion, PER, "socios")
            vacio = reportes.concentracion("2027-03", "clientes")                                             # sin ventas: n/a, no cero por ciento
            self.assertEqual((vacio.filas, vacio.totales["importe"]), ([], D("0.00")))
            self.assertIn("n/a", vacio.notas[0])

    def test_margen_sin_iva_y_denominador_cero_es_na(self):
        with self.con():
            m = reportes.margen(PER)
            res = {estados._clave(x["clave"]): D(x["mes"]) for x in estados.calcular(PER).contenido["resultados"]["renglones"] if x["tipo"] == "rubro"}
            ventas, costo, bruta = m.filas
            self.assertEqual((m.iva, ventas["mes"], costo["mes"]), ("Sin IVA", D("29500.00"), -res.get("COSTO_DE_VENTAS", D("0.00"))))
            self.assertEqual((bruta["mes"], bruta["margen_mes"]), (ventas["mes"] - costo["mes"], reportes.porcentaje(ventas["mes"] - costo["mes"], ventas["mes"])))
            self.assertTrue(m.cuadra)
            cuerpo, _ = reportes.tabla(m)
            self.assertEqual(cuerpo[0][0][3][0], "")                              # el margen no aplica al renglón de ventas: celda vacía
        with self.con(periodo="2027-03"):
            vacio = reportes.margen("2027-03")
            self.assertIsNone(vacio.filas[2]["margen_mes"])
            self.assertEqual(reportes.tabla(vacio)[0][2][0][3][0], "n/a")         # ventas en cero: n/a, nunca 0 % ni un error

    def test_exportacion_igual_a_pantalla_igual_a_mayor(self):
        c = cliente(self.contador)
        with self.con():
            r = reportes.ventas_cobros(PER)
            mayor = dict(ventas=-(movimiento("401-00-000", PER) + movimiento("402-00-000", PER)), por_cobrar=consultas.saldo("105-00-000"))
        self.assertEqual((r.totales["ventas"], r.totales["por_cobrar"]), (mayor["ventas"], mayor["por_cobrar"]))
        # Pantalla
        html = c.get(f"{U}/reportes/ver/ventas_cobros/")
        pantalla = re.search(r'<tr class="tot" id="pie_reporte">(.*?)</tr>', html.content.decode(), re.S).group(1)
        en_pantalla = re.findall(r">([^<>]*)</td>", pantalla)[:8]                # la novena celda es la columna de enlaces
        esperado = ["Total", "", "5", "29,500.00", "34,800.00", "11,020.00", "6,000.00", "17,200.00"]
        self.assertEqual(en_pantalla, esperado)
        for texto in ('id="rotulo_iva">Ambos, rotulado', "Preliminar (periodo sin cierre liberado)", "Resumen por tercero", "✓ Cuadra", 'id="exportar_xlsx"'):
            self.assertContains(html, texto)
        # Excel: los mismos importes, como número exacto, con el encabezado que pide §10.4.
        x = c.get(f"{U}/reportes/ver/ventas_cobros/?formato=xlsx")
        self.assertEqual((x.status_code, x["Content-Type"], x["Content-Disposition"]),
                         (200, exportar.XLSX, f'attachment; filename="{MIC}_{PER}_ventas_cobros.xlsx"'))
        (renglones,) = hoja(x.content).values()
        cab = {r_[0]: r_[1] for r_ in renglones[:8]}
        self.assertEqual(cab, {"Razón social": "Mantenimiento Industrial Cumbres", "RFC": MIC, "Reporte": "Ventas y cobros",
                               "Periodo": "Diciembre 2026 · corte al 31/12/2026", "IVA": "Ambos, rotulado", "Filtros": "Resumen por tercero",
                               "Versión": "Preliminar (periodo sin cierre liberado)", "Fecha de emisión": "08/01/2027"})
        total = pie(renglones)
        self.assertEqual([total[2]] + [pesos(v) for v in total[3:8]], [5, D("29500.00"), D("34800.00"), D("11020.00"), D("6000.00"), D("17200.00")])
        self.assertEqual((pesos(total[3]), pesos(total[7])), (mayor["ventas"], mayor["por_cobrar"]))
        cuerpo = [r_ for r_ in renglones[10:] if r_ and isinstance(r_[3], (int, float)) and r_[0] != "Total" and r_[1]]
        self.assertEqual([(r_[0], pesos(r_[3])) for r_ in cuerpo[:len(r.filas)]], [(f["tercero"], f["ventas"]) for f in r.filas])
        self.assertTrue(any(r_[0] == "Contraste contra el mayor" for r_ in renglones))
        self.assertTrue(all(r_[3] == "Cuadra" for r_ in renglones if r_ and str(r_[0]).endswith("en el mayor")))
        # PDF: el mismo texto de la pantalla.
        p = c.get(f"{U}/reportes/ver/ventas_cobros/?formato=pdf")
        self.assertEqual((p.status_code, p["Content-Type"], p.content[:5]), (200, "application/pdf", b"%PDF-"))
        texto = exportar.texto_pdf(p.content)
        for trozo in esperado[3:] + ["Mantenimiento Industrial Cumbres", MIC, "Diciembre 2026", "Resumen por tercero", "Preliminar", "08/01/2027",
                                     "Cuadra"]:
            self.assertIn(trozo, texto)
        self.assertNotIn("NO CUADRA", texto)
        with self.con():
            eventos = list(Bitacora.objects.filter(evento="REPORTE_EXPORTADO").order_by("id").values_list("detalle", flat=True))
            self.assertEqual([(e["reporte"], e["formato"], e["periodo"]) for e in eventos], [("ventas_cobros", "xlsx", PER), ("ventas_cobros", "pdf", PER)])
        # El detalle por documento exporta lo que muestra, con su filtro en el encabezado.
        with self.con():
            acerero = Tercero.objects.get(nombre="Grupo Acerero del Norte").id
        (det,) = hoja(c.get(f"{U}/reportes/ver/ventas_cobros/?tercero={acerero}&formato=xlsx").content).values()
        self.assertEqual({r_[0]: r_[1] for r_ in det[:8]}["Filtros"], "Tercero: Grupo Acerero del Norte")
        self.assertEqual([pesos(v) for v in pie(det)[3:8]], [D("0.00"), D("0.00"), D("0.00"), D("6000.00"), D("5600.00")])

    def test_el_generador_no_admite_sql_ni_mas_de_24_columnas_y_valida_la_agregacion(self):
        campos = list(reportes.FUENTES["aplicaciones"]["campos"])
        medidas = ["importe", "iva"]
        formulas = [dict(titulo=f"F{n}", a="importe", op="+", b="iva") for n in range(11)]
        with self.con():
            polizas = Poliza.objects.count()
            self.assertEqual(len(campos), 14)
            self.assertRep("REP-DEF", reportes.validar, dict(fuente="diario", columnas=["debe"], sql="SELECT * FROM poliza"))
            self.assertRep("REP-DEF", reportes.validar, "SELECT 1")
            self.assertRep("REP-FUENTE", reportes.validar, dict(fuente="poliza; DROP TABLE poliza", columnas=["debe"]))
            self.assertRep("REP-CAMPO", reportes.validar, dict(fuente="diario", columnas=["debe", "l.haber FROM poliza_linea l --"]))
            self.assertRep("REP-COLS", reportes.validar, dict(fuente="diario", columnas=[]))
            self.assertRep("REP-COLS", reportes.validar, dict(fuente="aplicaciones", columnas=campos, formulas=formulas))          # 14 + 11 = 25
            self.assertEqual(len(reportes.validar(dict(fuente="aplicaciones", columnas=campos, formulas=formulas[:10]))["formulas"]), 10)  # 24: sí
            self.assertRep("REP-FILTRO", reportes.validar, dict(fuente="diario", columnas=["debe"], filtros=[["cuenta", "LIKE", "4%"]]))
            self.assertRep("REP-FILTRO", reportes.validar, dict(fuente="diario", columnas=["debe"], filtros=[["debe", ">", "1 OR 1=1"]]))
            self.assertRep("REP-FILTRO", reportes.validar, dict(fuente="diario", columnas=["debe"], filtros=[["fecha", "=", "ayer"]]))
            self.assertRep("REP-FILTRO", reportes.validar, dict(fuente="diario", columnas=["debe"], filtros=[["cuenta", ">", "401"]]))
            # El sistema valida la agregación.
            e = self.assertRep("REP-AGREGA", reportes.validar, dict(fuente="cartera", columnas=["tercero", "folio", "saldo"], agrupar=["tercero"]))
            self.assertEqual(e.mensaje, "«Folio» no se puede mostrar al agrupar por Tercero: no es una cifra que se sume ni parte de la agrupación.")
            self.assertRep("REP-AGREGA", reportes.validar, dict(fuente="cartera", columnas=["tercero", "saldo"], agrupar=["saldo"]))
            self.assertRep("REP-AGREGA", reportes.validar, dict(fuente="cartera", columnas=["tercero", "tipo"], agrupar=["tercero", "tipo"]))
            self.assertRep("REP-FORMULA", reportes.validar, dict(fuente="cartera", columnas=["tercero", "saldo"],
                                                                 formulas=[dict(titulo="x", a="saldo", op="/", b="tercero")]))
            self.assertRep("REP-FORMULA", reportes.validar, dict(fuente="cartera", columnas=["saldo"], formulas=[dict(titulo="x", a="saldo", op="^", b="2")]))
            self.assertRep("REP-FORMULA", reportes.validar, dict(fuente="cartera", columnas=["saldo"], formulas=[dict(titulo="x", a="saldo", op="/", b="total")]))
            self.assertRep("REP-ORDEN", reportes.validar, dict(fuente="cartera", columnas=["saldo"], orden=["total", "asc"]))
            # El valor de un filtro es un dato: se compara, no se ejecuta.
            r = reportes.ejecutar(dict(fuente="diario", columnas=["poliza", *medidas[:0], "debe"],
                                       filtros=[["concepto", "contiene", "'; DROP TABLE poliza; --"]]), PER)
            self.assertEqual((r.filas, Poliza.objects.count()), ([], polizas))
            # Denominador cero → n/a.
            r = reportes.ejecutar(dict(fuente="cartera", columnas=["tercero", "total", "vencido"], agrupar=["tercero"],
                                       formulas=[dict(titulo="Total entre vencido", a="total", op="/", b="vencido"),
                                                 dict(titulo="% vencido", a="vencido", op="%", b="total"),
                                                 dict(titulo="Vencido de más", a="f2", op="%", b="0")]), PER)
            self.assertTrue(all(f["f1"] is None and f["f2"] == D("0.0") and f["f3"] is None for f in r.filas))
            cuerpo, pie_ = reportes.tabla(r)
            self.assertEqual((cuerpo[0][0][3][0], cuerpo[0][0][4][0], cuerpo[0][0][5][0], pie_[3][0]), ("n/a", "0.0 %", "n/a", "n/a"))
            (xls,) = hoja(exportar.excel([r], self.b)).values()
            self.assertEqual(pie(xls)[3], "n/a")
            # Las cinco fuentes cuadran con el mayor en Diciembre V4.
            for fuente, f in reportes.FUENTES.items():
                rep = reportes.ejecutar(dict(fuente=fuente, columnas=list(f["campos"])), PER)
                self.assertTrue(rep.contraste and rep.cuadra, fuente)
            d = reportes.ejecutar(dict(fuente="diario", columnas=["mayor", "debe", "haber"], agrupar=["mayor"], orden=["debe", "desc"]), PER)
            self.assertEqual((d.totales["debe"], d.totales["haber"]), (D("179077.04"), D("179077.04")))       # la balanza de diciembre
            self.assertEqual([f["debe"] for f in d.filas], sorted((f["debe"] for f in d.filas), reverse=True))
            b = reportes.ejecutar(dict(fuente="balanza", columnas=["cuenta", "final"], filtros=[["cuenta", "empieza", "105"]]), PER)
            self.assertEqual(b.totales["final"], consultas.saldo("105-00-000"))
            self.assertIn("de los", b.notas[-1])
            self.assertEqual(Poliza.objects.count(), polizas)

    def test_plantilla_con_version_contraste_antes_de_publicar_y_barreras_de_la_base(self):
        definicion = dict(fuente="cartera", columnas=["tipo", "tercero", "documentos", "saldo", "vencido"], agrupar=["tipo", "tercero"],
                          formulas=[dict(titulo="% vencido", a="vencido", op="%", b="saldo")])
        with self.con("fiscalista"):
            self.assertRep("REP-PERMISO", reportes.guardar_borrador, "saldos_tercero", "Saldos por tercero", definicion)
        with self.con("auxiliar"):
            self.assertRep("REP-CLAVE", reportes.guardar_borrador, "ventas_cobros", "Otro", definicion)
            self.assertRep("REP-CLAVE", reportes.guardar_borrador, "X 1", "Otro", definicion)
            self.assertRep("REP-NOMBRE", reportes.guardar_borrador, "saldos_tercero", " ", definicion)
            b = reportes.guardar_borrador("saldos_tercero", "Saldos por tercero", definicion)
            self.assertEqual((b.version, b.estado, b.creada_rol, b.hash), (1, "borrador", "auxiliar",
                                                                          reportes.huella_plantilla("saldos_tercero", "Saldos por tercero", b.definicion)))
            self.assertEqual(reportes.guardar_borrador("saldos_tercero", "Saldos por tercero", definicion).id, b.id)       # idempotente
            self.assertEqual(Bitacora.objects.filter(evento="REPORTE_BORRADOR").count(), 1)
            self.assertRep("REP-PERMISO", reportes.publicar, b.id, b.hash, PER)                 # publicar es del contador
        with self.con():
            self.assertEqual(Bitacora.objects.filter(evento="PERMISO_DENEGADO", detalle__permiso="publicar_reporte").count(), 1)
            self.assertRep("REP-HUELLA", reportes.publicar, b.id, "0" * 64, PER)
            # A23 · un reporte se contrasta con el mayor antes de publicarse.
            roto = [dict(texto="Σ saldos por documento de clientes = sus cuentas de control en el mayor", reporte=D("17200.00"), mayor=D("17000.00"),
                         cuadra=False)]
            with mock.patch.dict(reportes.FUENTES["cartera"], {"contraste": lambda periodo, filas: roto}):
                e = self.assertRep("REP-CONTRASTE", reportes.publicar, b.id, b.hash, PER)
                self.assertIn("17,200.00 contra 17,000.00", e.mensaje)
            self.assertEqual(PlantillaReporte.objects.get(pk=b.id).estado, "borrador")
            p1 = reportes.publicar(b.id, b.hash, PER)
            self.assertEqual((p1.estado, p1.publicada_por, p1.contraste["periodo"], [c["cuadra"] for c in p1.contraste["renglones"]]),
                             ("publicada", "contador", PER, [True, True]))
            self.assertEqual(reportes.publicar(b.id, b.hash, PER).id, p1.id)                    # repetir no duplica
            r = reportes.correr(p1, PER)
            self.assertEqual(r.totales["saldo"], consultas.saldo("105-00-000") - consultas.saldo("201-00-000"))
            self.assertTrue(r.version.startswith("Plantilla v1 (publicada)"))
            # Lo publicado no se edita: se publica otra versión, con motivo.
            v2 = reportes.guardar_borrador("saldos_tercero", "Saldos por tercero", dict(definicion, columnas=["tipo", "tercero", "saldo", "vencido"]))
            self.assertEqual((v2.version, v2.estado), (2, "borrador"))
            self.assertRep("REP-MOTIVO", reportes.publicar, v2.id, v2.hash, PER)
            p2 = reportes.publicar(v2.id, v2.hash, PER, "Se quita el conteo de documentos")
            self.assertEqual([(x.version, x.estado) for x in reportes.historial("saldos_tercero")], [(2, "publicada"), (1, "sustituida")])
            self.assertEqual(reportes.publicada("saldos_tercero").id, p2.id)
            self.assertRep("REP-ESTADO", reportes.publicar, p1.id, p1.hash, PER)
            self.assertRep("REP-MOTIVO", reportes.retirar, p2.id, "")
            self.assertEqual(reportes.retirar(p2.id, "Ya no se usa").estado, "retirada")
            self.assertEqual((reportes.publicada("saldos_tercero"), reportes.plantillas()), (None, []))
            eventos = list(Bitacora.objects.filter(evento__startswith="REPORTE_").order_by("id").values_list("evento", flat=True))
            self.assertEqual(eventos, ["REPORTE_BORRADOR", "REPORTE_PUBLICADO", "REPORTE_BORRADOR", "REPORTE_PUBLICADO", "REPORTE_RETIRADO"])
        # Barreras de la propia base: ni borrar, ni editar lo publicado, ni nacer publicada, ni 25 columnas.
        for sql, params in (("DELETE FROM @.plantilla_reporte WHERE id = %s", [p1.id]),
                            ("UPDATE @.plantilla_reporte SET definicion = '{\"fuente\":\"diario\",\"columnas\":[\"debe\"]}' WHERE id = %s", [p1.id]),
                            ("UPDATE @.plantilla_reporte SET estado = 'publicada' WHERE id = %s", [p1.id]),
                            ("UPDATE @.plantilla_reporte SET version = 9 WHERE id = %s", [p1.id]),
                            ("TRUNCATE @.plantilla_reporte", None),
                            ("INSERT INTO @.plantilla_reporte (clave, nombre, version, estado, definicion, hash, creada_por, creada_rol, publicada_por) "
                             "VALUES ('directa', 'Directa', 1, 'publicada', '{\"fuente\":\"diario\",\"columnas\":[\"debe\"]}', %s, 'x', 'contador', 'x')",
                             ["a" * 64]),
                            ("INSERT INTO @.plantilla_reporte (clave, nombre, version, definicion, hash, creada_por, creada_rol) "
                             "VALUES ('ancha', 'Ancha', 1, %s, %s, 'x', 'contador')",
                             ['{"fuente":"diario","columnas":[' + ",".join(['"debe"'] * 25) + "]}", "a" * 64])):
            with self.assertRaises(DatabaseError, msg=sql), transaction.atomic():
                sql_dueno(self.b, sql, params)
        self.assertEqual(sql_dueno(self.b, "SELECT count(*) FROM @.plantilla_reporte")[0][0], 2)
        self.assertEqual(sql_dueno(self.a, "SELECT count(*) FROM @.plantilla_reporte")[0][0], 0)              # DEC-19: la otra empresa no las ve
        self.assertIn("plantilla_reporte", TABLAS)
        self.assertEqual(PRIVILEGIOS["plantilla_reporte"], "SELECT, INSERT, UPDATE")

    def test_pantallas_de_reportes_y_del_disenador(self):
        asignar(self.fiscal, self.b, "fiscalista", self.socio, desde=date(2025, 1, 1))
        con, aux, fis = cliente(self.contador), cliente(self.aux_b), cliente(self.fiscal)
        r = con.get(f"{U}/reportes/")
        for texto in ('id="t_catalogo"', "Balanza a nivel 1, 2 y 3", "Cartera por antigüedad · clientes", "Ventas y cobros", "Compras y pagos",
                      "Concentración · clientes", "Valuación cambiaria", "Ambos, rotulado", "Sin IVA", "Con IVA", 'id="disenar"', 'id="sin_plantillas"',
                      f'href="{U}/reportes/ver/ventas_cobros/"', f'href="{U}/balanza/"', ">Reportes</a>"):
            self.assertContains(r, texto)
        self.assertEqual(len(reportes.CATALOGO), 19)
        for e in reportes.CATALOGO:                                               # todo el catálogo abre
            url = reverse("libro:reporte", args=[MIC, PER, e.destino[1]]) if e.destino[0] == "reporte" else \
                reverse(f"libro:{e.destino[1]}", args=[MIC, PER, *e.destino[2:]])
            self.assertEqual(con.get(url).status_code, 200, e.clave)
        self.assertEqual(con.get(f"{U}/reportes/ver/no_existe/").status_code, 404)
        self.assertEqual(con.get(f"{U}/reportes/ver/ventas_cobros/?tercero=99999").status_code, 404)
        r = con.get(f"{U}/reportes/ver/concentracion_clientes/")
        self.assertContains(r, "supera el 30 % del parámetro")
        self.assertContains(r, 'id="rotulo_iva">Sin IVA')
        self.assertContains(con.get(f"{U}/reportes/ver/antiguedad_clientes/?nivel=detalle"), f"{U}/polizas/")       # el documento abre su póliza
        self.assertNotContains(fis.get(f"{U}/reportes/"), 'id="disenar"')
        self.assertNotContains(fis.get(f"{U}/reportes/disenar/"), 'id="f_disenar"')
        # Diseñador: vista previa con contraste, guardar, publicar, correr, abrir el detalle de un grupo y exportar.
        forma = dict(nombre="Cobranza por cliente", clave="cobranza_cliente", fuente="aplicaciones", columnas=["tercero", "documentos", "total_documento", "importe"],
                     agrupar=["tercero"], f1_campo="clase", f1_op="=", f1_valor="Cobro", x1_titulo="% cobrado", x1_a="importe", x1_op="%",
                     x1_b="total_documento", orden_campo="importe", orden_sentido="desc", accion="vista")
        r = aux.post(f"{U}/reportes/disenar/", forma)
        for texto in ('id="vista"', "Clase es Cobro", "% cobrado", "✓ Cuadra", 'id="definicion"', "17,020.00"):
            self.assertContains(r, texto)
        self.assertContains(aux.post(f"{U}/reportes/disenar/", dict(forma, columnas=["tercero", "folio", "importe"], x1_titulo="", x1_a="")),
                            "REP-AGREGA ·")
        self.assertContains(aux.post(f"{U}/reportes/disenar/", dict(forma, definicion_json='{"fuente": "diario", "columnas": ["debe"], "sql": "x"}')),
                            "REP-DEF ·")
        self.assertContains(fis.post(f"{U}/reportes/disenar/", dict(forma, accion="guardar"), follow=True), "REP-PERMISO ·")
        r = aux.post(f"{U}/reportes/disenar/", dict(forma, accion="guardar"), follow=True)
        self.assertContains(r, "Borrador de «cobranza_cliente» v1 guardado")
        self.assertContains(r, "La publica el contador.")
        with self.con():
            b = PlantillaReporte.objects.get()
        self.assertEqual(aux.get(f"{U}/reportes/plantilla/cobranza_cliente/").status_code, 404)             # sin publicar no se ofrece
        self.assertContains(aux.post(f"{U}/reportes/plantilla/accion/", dict(accion="publicar", plantilla=b.id, huella_vista=b.hash), follow=True),
                            "REP-PERMISO ·")
        r = con.post(f"{U}/reportes/plantilla/accion/", dict(accion="publicar", plantilla=b.id, huella_vista=b.hash), follow=True)
        for texto in ("publicada: su fuente cuadró con el mayor en diciembre 2026", "Plantilla v1 (publicada)", 'id="t_versiones"', "17,020.00",
                      "?abrir=1&amp;g_tercero="):
            self.assertContains(r, texto)
        with self.con():
            acerero = "Grupo Acerero del Norte"
        r = con.get(f"{U}/reportes/plantilla/cobranza_cliente/", dict(abrir=1, g_tercero=acerero))
        self.assertContains(r, "Tercero es Grupo Acerero del Norte")
        self.assertContains(r, 'id="volver"')
        x = con.get(f"{U}/reportes/plantilla/cobranza_cliente/?formato=xlsx")
        (renglones,) = hoja(x.content).values()
        self.assertEqual(pesos(pie(renglones)[3]), D("17020.00"))
        self.assertIn("Plantilla v1 (publicada)", {r_[0]: r_[1] for r_ in renglones[:8]}["Versión"])
        self.assertContains(con.get(f"{U}/reportes/"), f'href="{U}/reportes/plantilla/cobranza_cliente/"')
        # Otra empresa no ve la plantilla (DEC-19).
        self.assertEqual(con.get(f"/e/{SNO}/{PER}/reportes/plantilla/cobranza_cliente/").status_code, 404)


# ══════════════════════════════════════════════════════════════════════════════ Paquete del dueño: reportes congelados, nota y portal
def activar_ag08(obj):
    """Deja AG-08 activo con una evaluación aprobada sobre un caso ya dictaminado (umbrales de piloto)."""
    with obj.con():
        parametros.definir("ia.evaluacion.casos_minimos", 1, "Piloto de la prueba", date(2027, 1, 1))
        parametros.definir("ia.evaluacion.acierto_minimo", 1, "Piloto de la prueba", date(2027, 1, 1))
        # La evaluación sólo cuenta lo que redactó el modelo de hoy (auditoría F06A–F12 · G4): el caso dictaminado es una
        # nota «mostrada», no una versión determinista.
        (extra,) = agentes.casos_ag08(PER)
        extra.clave = "AG-08|dictaminado"
        p = agentes._procesar(agentes.AGENTES["AG-08"], extra, ProveedorSimulado(), "manual", "observacion")
        assert p.resultado == "mostrada", p.resultado
        PropuestaIA.objects.filter(pk=p.pk).update(decision="aceptada", decidida_por="contador", decidida_en=p.creado_en)
        assert agentes.evaluar("AG-08").aprobada
        agentes.activar("AG-08")


@ajustes
@HOY
class PaqueteConReportes(Base):
    def setUp(self):
        cache.clear()

    def assertExp(self, codigo, fn, *a, **k):
        return self.assertError(codigo, fn, *a, clase=ErrorExpediente, **k)

    def test_el_paquete_lleva_los_reportes_congelados_y_sus_archivos_salen_de_esa_copia(self):
        cerrado_y_emitido(self)
        with self.con():
            p = expediente.preparar(PER, "Dueño", "Diciembre cierra con utilidad de 11,650.00.")
            # F14.1 · MA-08 · además de los seis reportes de F11, la cédula (resumen y detalle) de cada cuenta con movimiento.
            cedulas = sorted(f"conciliacion|{cb.cuenta_id}|{parte}" for cb in reportes.cuentas_con_movimiento(PER) for parte in ("detalle", "resumen"))
            self.assertTrue(cedulas)
            self.assertEqual(sorted(p.contenido["reportes"]), sorted(["antiguedad_clientes", "antiguedad_proveedores", "compras_pagos",
                                                                      "concentracion_clientes", "concentracion_proveedores", "ventas_cobros"] + cedulas))
            v = p.contenido["reportes"]["ventas_cobros"]
            self.assertEqual((v["totales"]["facturado"], v["totales"]["por_cobrar"], v["version"]),
                             (p.contenido["ventas_y_cobros"]["facturado"], p.contenido["ventas_y_cobros"]["por_cobrar"], "Cierre v1"))
            self.assertEqual(D(v["totales"]["cobrado_mes"]) + D(v["totales"]["cobrado_previos"]), D(p.contenido["ventas_y_cobros"]["cobrado"]))
            k = p.contenido["reportes"]["compras_pagos"]
            self.assertEqual((k["totales"]["facturado"], k["totales"]["por_pagar"]),
                             (p.contenido["compras_y_pagos"]["recibido"], p.contenido["compras_y_pagos"]["por_pagar"]))
            self.assertEqual(D(k["totales"]["pagado_mes"]) + D(k["totales"]["pagado_previos"]), D(p.contenido["compras_y_pagos"]["pagado"]))
            self.assertLessEqual(len(p.contenido["reportes"]["concentracion_clientes"]["filas"]), 6)          # cinco principales y el resto
            self.assertEqual([(m["documento"], m["formato"]) for m in p.manifiesto[6:]],
                             [("Reporte · Ventas y cobros · compras y pagos", "PDF y Excel"),
                              ("Reporte · Cartera por antigüedad y concentración", "PDF y Excel"),
                              ("Reporte · Cédulas de conciliación bancaria", "PDF y Excel")])          # F14.1
            self.assertTrue(all(ok for _, ok in expediente.verificar(p)))
            self.assertEqual(len(expediente.verificar(p)), 5)
            p = expediente.aprobar(p.id, p.hash)
            self.assertEqual([d["clave"] for d in expediente.documentos(p)], ["estados", "ventas_compras", "cartera", "conciliacion"])
            # Los archivos salen de la copia congelada: aunque el cálculo cambiara, el paquete entrega lo que se aprobó.
            with mock.patch.object(reportes, "ventas_cobros", side_effect=AssertionError("no se recalcula")), \
                    mock.patch.object(estados, "calcular", side_effect=AssertionError("no se recalcula")):
                nombre, tipo, datos = expediente.archivo(p, "ventas_compras", "xlsx")
                hojas = hoja(datos)
                self.assertEqual((nombre, tipo, list(hojas)), (f"{MIC}_{PER}_paquete_v1_ventas_compras.xlsx", exportar.XLSX, ["Ventas y cobros", "Compras y pagos"]))
                self.assertEqual([pesos(x) for x in pie(hojas["Ventas y cobros"])[3:8]],
                                 [D("29500.00"), D("34800.00"), D("11020.00"), D("6000.00"), D("17200.00")])
                cab = {r_[0]: r_[1] for r_ in hojas["Ventas y cobros"][:9]}
                self.assertEqual((cab["RFC"], cab["Versión"], cab["Fecha de emisión"], cab["Paquete"]),
                                 (MIC, "Cierre v1", timezone.localtime(p.aprobado_en).strftime("%d/%m/%Y"), f"v1 · aprobado · huella {p.hash}"))
                _, _, pdf_ = expediente.archivo(p, "cartera", "pdf")
                texto = exportar.texto_pdf(pdf_)
                for trozo in ("Cartera por antigüedad", "clientes", "Concentración", "17,200.00", "4,760.00", "Cierre v1", MIC):
                    self.assertIn(trozo, texto)
                _, tipo, est = expediente.archivo(p, "estados", "pdf")
                texto = exportar.texto_pdf(est)
                for trozo in ("Estados financieros y nota ejecutiva", "Diciembre cierra con utilidad de 11,650.00.", "Estado de resultados", "29,500.00",
                              "Flujo de efectivo", "Cambios en el capital contable", p.emision.hash, p.hash, "contador"):
                    self.assertIn(trozo, texto)
            self.assertExp("EXP-ARCHIVO", expediente.archivo, p, "estados", "xlsx")
            self.assertExp("EXP-ARCHIVO", expediente.archivo, p, "bitacora", "pdf")
            self.assertEqual(Bitacora.objects.filter(evento="PAQUETE_DESCARGADO").count(), 3)
        # A23 · si un reporte no cuadra con el mayor, el paquete no se arma.
        with self.con(), transaction.atomic():
            malo = reportes.ventas_cobros(PER)
            malo.contraste[0]["cuadra"] = False
            with mock.patch.object(reportes, "ventas_cobros", return_value=malo):
                self.assertExp("EXP-CONTRASTE", expediente._reportes, PER)
            transaction.set_rollback(True)
        con = cliente(self.contador)
        r = con.get(f"{U}/expediente/paquete/{p.id}/")
        for texto in ('id="t_documentos"', 'id="rep_ventas_cobros"', 'id="rep_concentracion_clientes"', "Pendientes de su parte",
                      f"{U}/expediente/paquete/{p.id}/archivo/ventas_compras.xlsx", "Reporte · Ventas y cobros · compras y pagos"):
            self.assertContains(r, texto)
        x = con.get(f"{U}/expediente/paquete/{p.id}/archivo/estados.pdf")
        self.assertEqual((x.status_code, x.content[:5]), (200, b"%PDF-"))
        self.assertEqual(con.get(f"{U}/expediente/paquete/{p.id}/archivo/estados.xlsx").status_code, 404)

    def test_nota_ejecutiva_sin_ia_parte_del_borrador_del_sistema_y_la_aprueba_el_contador(self):
        with self.con():
            self.assertIsNone(expediente.borrador_nota(PER))                       # sin cierre no hay cifras publicadas
        cerrado_y_emitido(self)
        self.assertFalse(ia.encendida())
        with self.con():
            b = expediente.borrador_nota(PER)
            self.assertEqual((b["origen"], b["texto"]), ("plantilla", "En diciembre 2026 las ventas fueron de 29,500.00 sin IVA y el resultado del mes "
                             "fue de 11,650.00. Se cobraron 17,020.00 y quedan 17,200.00 por cobrar. Se pagaron 13,800.00 a proveedores y quedan "
                             "4,760.00 por pagar."))
            p = expediente.preparar(PER, "Dueño", b["texto"], nota_base="plantilla")
            self.assertEqual(p.nota_origen, {"origen": "plantilla", "editada": False})
            p = expediente.preparar(PER, "Dueño", b["texto"] + " El cliente principal es Talleres Escobedo.", nota_base="plantilla")
            self.assertEqual(p.nota_origen, {"origen": "plantilla", "editada": True})
            p = expediente.preparar(PER, "Dueño", "Nota del contador.")
            self.assertEqual((p.nota_origen, p.version), ({"origen": "contador"}, 1))
            self.assertExp("EXP-NOTA", expediente.preparar, PER, "Dueño", "Nota", nota_base="999999")
            p = expediente.aprobar(p.id, p.hash)
            self.assertEqual(Bitacora.objects.filter(evento="PAQUETE_APROBADO").get().detalle["nota"], {"origen": "contador"})
            self.assertEqual(PropuestaIA.objects.count(), 0)
        r = cliente(self.contador).get(f"{U}/expediente/")
        self.assertContains(r, 'id="nota_origen">La escribió el contador.')
        with self.assertRaises(DatabaseError), transaction.atomic():               # aprobado: de dónde salió la nota ya no cambia
            sql_dueno(self.b, "UPDATE @.paquete SET nota_origen = '{\"origen\":\"AG-08\"}' WHERE id = %s", [p.id])

    def test_nota_ejecutiva_con_ag08_activo_el_borrador_es_del_agente_y_la_decision_del_contador(self):
        cerrado_y_emitido(self)
        ia.encender(self.socio, "Piloto de la nota ejecutiva")
        con = cliente(self.contador)
        with ia.usar(ProveedorSimulado()):
            with self.con():
                (nota,) = agentes.correr("AG-08", PER)
                self.assertEqual((nota.resultado, nota.clave), ("mostrada", f"AG-08|{PER}|v1"))
                # En observación el borrador del agente no se ofrece en la pantalla de trabajo: sigue el del sistema.
                self.assertEqual(expediente.borrador_nota(PER)["origen"], "plantilla")
            activar_ag08(self)
            with self.con():
                b = expediente.borrador_nota(PER)
                self.assertEqual((b["origen"], b["propuesta"], b["texto"]), ("AG-08", nota.id, nota.contenido["texto"]))
            r = con.get(f"{U}/expediente/")
            self.assertContains(r, "Borrador de AG-08 (modelo, verificado contra el cierre v1). Lo aprueba el contador.")
            self.assertContains(r, f'name="nota_base" value="{nota.id}"')
            self.assertContains(r, nota.contenido["texto"])
            r = con.post(f"{U}/expediente/accion/", dict(accion="preparar", audiencia="Dueño", nota_base=nota.id,
                                                         nota_ejecutiva=nota.contenido["texto"] + " Seguimos al pendiente de la cobranza."), follow=True)
            self.assertContains(r, "Partió del borrador de AG-08")
            self.assertContains(r, "con cambios del contador")
            with self.con():
                p = Paquete.objects.get()
                self.assertEqual(p.nota_origen, {"origen": "AG-08", "propuesta": nota.id, "modelo": nota.modelo, "resultado": "mostrada", "editada": True})
                self.assertIsNone(PropuestaIA.objects.get(pk=nota.id).decision)       # guardar el borrador no decide nada
                p = expediente.aprobar(p.id, p.hash)
                d = PropuestaIA.objects.get(pk=nota.id)
                self.assertEqual((d.decision, d.decidida_por, d.decision_motivo),
                                 ("aceptada", "contador", "Nota ejecutiva del paquete v1, con cambios del contador."))
                self.assertEqual(Bitacora.objects.filter(evento="IA_DECISION", detalle__propuesta=nota.id).count(), 1)
                self.assertEqual(Bitacora.objects.filter(evento="PAQUETE_APROBADO").get().detalle["nota"]["origen"], "AG-08")
                self.assertTrue(all(ok for _, ok in expediente.verificar(p)))
        # Con la IA apagada todo sigue igual: el paquete aprobado no cambia y el borrador vuelve a ser el del sistema.
        ia.apagar(self.socio, "Fin del piloto")
        with self.con():
            self.assertEqual(expediente.borrador_nota(PER)["origen"], "plantilla")
            self.assertEqual(Paquete.objects.get().hash, p.hash)


@ajustes
@HOY
class PortalDelDueno(Base):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.dueno = usuario("dueno_mic")
        asignar(cls.dueno, cls.b, "dueno", cls.socio)

    def setUp(self):
        cache.clear()

    def publica_por_portal(self, medio="portal"):
        cerrado_y_emitido(self)
        with self.con():
            p = expediente.preparar(PER, "Dueño", "Diciembre cierra con utilidad de 11,650.00.")
            p = expediente.aprobar(p.id, p.hash)
            en = expediente.entregar(p.id, "Ing. Dueño de MIC", medio, "Publicado en el portal")
            return Paquete.objects.get(pk=p.pk), en

    def test_el_dueno_solo_ve_los_paquetes_publicados_por_el_portal_y_acusa_recibo(self):
        d = cliente(self.dueno)
        r = d.get(f"/e/{MIC}/", follow=True)
        self.assertEqual(r.redirect_chain[-1][0], f"/e/{MIC}/{PER}/dueno/")
        self.assertContains(r, 'id="sin_paquetes"')
        self.assertContains(r, "PORTAL DEL DUEÑO")
        for interno in (">Pólizas</a>", ">Bitácora</a>", ">Cierre</a>", ">Reportes</a>", 'id="buscar_q"', "consulta.js"):
            self.assertNotContains(r, interno)
        cerrado_y_emitido(self)
        with self.con():
            p = expediente.preparar(PER, "Dueño", "Diciembre cierra con utilidad de 11,650.00.")
        self.assertEqual(d.get(f"{U}/dueno/paquete/{p.id}/estados.pdf").status_code, 404)                     # un borrador no sale del despacho
        with self.con():
            p = expediente.aprobar(p.id, p.hash)
            expediente.entregar(p.id, "Banco del Norte", "correo", "Paquete para el crédito")
        self.assertContains(d.get(f"{U}/dueno/"), 'id="sin_paquetes"')              # entregado por correo a un tercero: no está en su portal
        self.assertEqual(d.get(f"{U}/dueno/paquete/{p.id}/estados.pdf").status_code, 404)
        with self.con("auxiliar"):
            en = expediente.entregar(p.id, "Ing. Dueño de MIC", "portal", "Publicado en el portal")
        r = d.get(f"{U}/dueno/")
        for texto in (f'id="paquete_{p.id}"', "Diciembre 2026 · versión 1", "Vigente", "Diciembre cierra con utilidad de 11,650.00.", "11,650.00",
                      "Estados financieros y nota ejecutiva", "Ventas y cobros · compras y pagos", "Cartera por antigüedad y concentración",
                      "Pendientes de su parte", "Acuso de recibido", p.hash, f"{U}/dueno/paquete/{p.id}/ventas_compras.xlsx"):
            self.assertContains(r, texto)
        for interno in ("hallazgo", "Bitácora", "lista de cierre", "t_manifiesto"):
            self.assertNotContains(r, interno)
        x = d.get(f"{U}/dueno/paquete/{p.id}/ventas_compras.xlsx")
        self.assertEqual((x.status_code, x.content[:2]), (200, b"PK"))
        self.assertEqual([pesos(v) for v in pie(hoja(x.content)["Ventas y cobros"])[3:8]],
                         [D("29500.00"), D("34800.00"), D("11020.00"), D("6000.00"), D("17200.00")])
        self.assertEqual(d.get(f"{U}/dueno/paquete/{p.id}/estados.pdf").content[:5], b"%PDF-")
        self.assertEqual(d.get(f"{U}/dueno/paquete/{p.id}/bitacora.pdf").status_code, 404)
        # «Publicado» no es «recibido» hasta que el dueño acusa.
        with self.con():
            self.assertIsNone(Entrega.objects.get(pk=en.id).recibida_en)
        self.assertEqual(cliente(self.contador).post(f"{U}/dueno/acuse/", dict(entrega=en.id)).status_code, 403)     # el despacho no acusa por él
        r = d.post(f"{U}/dueno/acuse/", dict(entrega=en.id), follow=True)
        self.assertContains(r, "Acuse registrado: recibiste el paquete v1 de diciembre 2026.")
        self.assertContains(r, "✓ Recibido")
        d.post(f"{U}/dueno/acuse/", dict(entrega=en.id))                            # repetir: 0 efectos
        with self.con():
            e = Entrega.objects.get(pk=en.id)
            self.assertEqual((e.acuse, e.acuse_por, e.recibida_en is not None), ("Acuse en el portal por dueno_mic", "dueno_mic", True))
            recibido = Bitacora.objects.filter(evento="PAQUETE_RECIBIDO")
            self.assertEqual([(b.usuario, b.rol, b.detalle["acuse"]) for b in recibido], [("dueno_mic", "dueno", "portal")])
            descargas = Bitacora.objects.filter(evento="PAQUETE_DESCARGADO", rol="dueno")
            self.assertEqual(sorted(b.detalle["archivo"] for b in descargas), [f"{MIC}_{PER}_paquete_v1_estados.pdf", f"{MIC}_{PER}_paquete_v1_ventas_compras.xlsx"])
            correo = Entrega.objects.get(medio="correo")
        self.assertContains(d.post(f"{U}/dueno/acuse/", dict(entrega=correo.id), follow=True), "EXP-9 ·")     # el acuse del portal es sólo del portal
        # El contador puede ver cómo queda el portal, sin acusar.
        r = cliente(self.contador).get(f"{U}/dueno/")
        self.assertContains(r, "Vista previa del despacho")
        self.assertNotContains(r, "Acuso de recibido")
        self.assertEqual(cliente(self.aux_b).get(f"{U}/dueno/").status_code, 403)

    def test_el_dueno_no_ve_nada_interno_ni_de_otra_empresa(self):
        p, en = self.publica_por_portal()
        d = cliente(self.dueno)
        libres = {"inicio_empresa", "dueno", "dueno_archivo", "dueno_acuse"}
        valores = dict(periodo=PER, clave="clientes", formato="pdf", clase="iva", accion="aprobar", codigo="105-00-000")
        vistas = 0
        for patron in get_resolver("libro.urls").url_patterns:
            if patron.name in libres:
                continue
            kwargs = {k: valores.get(k, 1) for k in patron.pattern.converters}
            url = f"/e/{MIC}/" + patron.pattern.format(**kwargs) if False else reverse(f"libro:{patron.name}", kwargs=dict(kwargs, rfc=MIC))
            for metodo in (d.get, d.post):
                self.assertEqual(metodo(url).status_code, 403, f"{patron.name} · {url}")
            vistas += 1
        self.assertGreater(vistas, 100)
        with self.con():
            negados = Bitacora.objects.filter(evento="PERMISO_DENEGADO", usuario="dueno_mic", rol="dueno").count()
        self.assertEqual(negados, vistas * 2)                                       # cada intento deja rastro
        # Otra empresa no existe para él (DEC-19): ni su portal.
        antes = BitacoraDespacho.objects.filter(evento="ACCESO_DENEGADO").count()
        for url in (f"/e/{SNO}/", f"/e/{SNO}/{PER}/dueno/", f"/e/{SNO}/{PER}/polizas/", f"/e/{SNO}/{PER}/dueno/paquete/{p.id}/estados.pdf"):
            self.assertEqual(d.get(url).status_code, 404, url)
        self.assertEqual(BitacoraDespacho.objects.filter(evento="ACCESO_DENEGADO").count(), antes + 4)
        # En el portafolio sólo aparece su empresa, como dueño, y nada del despacho.
        r = d.get("/")
        self.assertContains(r, "Mantenimiento Industrial Cumbres")
        self.assertContains(r, "Dueño")
        for interno in ("Servicios Norte", 'id="ia_estado"', "Nueva empresa"):
            self.assertNotContains(r, interno)
        self.assertEqual(d.get(reverse("interruptor_ia")).status_code, 403)
        # Ni el dueño ni nadie escribe en el diario desde el portal: los servicios internos le niegan el permiso.
        with contexto_empresa(self.b, self.dueno, "dueno", PER):
            self.assertError("EXP-PERMISO", expediente.entregar, p.id, "Yo", "portal", clase=ErrorExpediente)
            self.assertError("EXP-PERMISO", expediente.preparar, PER, "Dueño", "Nota", clase=ErrorExpediente)
            self.assertError("REP-PERMISO", reportes.guardar_borrador, "mio_propio", "Mío", dict(fuente="diario", columnas=["debe"]), clase=ErrorReporte)

    def test_el_socio_da_y_retira_el_acceso_del_dueno_y_nadie_del_despacho_puede_ser_dueno(self):
        socio, con = cliente(self.socio), cliente(self.contador)
        url = f"/despacho/empresas/{MIC}/dueno/"
        r = socio.get(url)
        self.assertContains(r, "dueno_mic")                                         # el acceso que ya existe
        self.assertEqual(con.get(url).status_code, 403)                             # sólo el socio
        self.assertEqual(cliente(self.dueno).get(url).status_code, 404)             # para el dueño no existe
        self.assertEqual(socio.get("/despacho/empresas/XXX010101AAA/dueno/").status_code, 404)
        self.assertContains(socio.get("/"), f'href="{url}"')
        self.assertNotContains(con.get("/"), f'href="{url}"')
        for usuario_, clave, codigo in (("X", "una-clave-larga", "ACC-1"), ("nueva_duena", "corta", "ACC-2"), ("nueva_duena", "1234567890", "ACC-2"),
                                        ("nueva_duena", "soy-nueva_duena", "ACC-2"), ("contador", "", "ACC-3"), ("socio", "", "ACC-3"),
                                        ("aux_a", "", "ACC-3")):
            self.assertContains(socio.post(url, dict(accion="dar", usuario=usuario_, clave=clave), follow=True), f"{codigo} ·")
        r = socio.post(url, dict(accion="dar", usuario="Nueva_Duena", clave="portal-cumbres-2027"), follow=True)
        self.assertContains(r, "«nueva_duena» entra al portal del dueño")
        self.assertContains(r, "Se creó su usuario")
        socio.post(url, dict(accion="dar", usuario="nueva_duena", clave=""), follow=True)                    # repetir: 0 efectos
        nueva = get_user_model().objects.get(username="nueva_duena")
        self.assertEqual([(a.rol, a.empresa_id, a.asignada_por) for a in Asignacion.objects.filter(usuario=nueva)], [("dueno", self.b.id, "socio")])
        self.assertTrue(nueva.check_password("portal-cumbres-2027") and not nueva.is_staff)
        creado = BitacoraDespacho.objects.get(evento="USUARIO_CREADO")
        self.assertEqual(creado.detalle, {"usuario": "nueva_duena", "clase": "dueño", "rfc": MIC})          # la contraseña no se registra
        d = Client()
        self.assertTrue(d.login(username="nueva_duena", password="portal-cumbres-2027"))
        self.assertContains(d.get(f"/e/{MIC}/", follow=True), "PORTAL DEL DUEÑO")
        self.assertEqual(d.get(f"/e/{SNO}/").status_code, 404)
        # La misma persona puede ser dueña de otra empresa; el contador no puede dar accesos.
        self.assertContains(socio.post(f"/despacho/empresas/{SNO}/dueno/", dict(accion="dar", usuario="nueva_duena"), follow=True), "entra al portal")
        self.assertEqual(con.post(url, dict(accion="dar", usuario="otro_mas", clave="portal-cumbres-2027")).status_code, 403)
        self.assertEqual(BitacoraDespacho.objects.filter(evento="PERMISO_DENEGADO", detalle__permiso="acceso_dueno").count(), 2)
        # Retirar: la asignación queda revocada, no borrada, y el portal deja de existir para esa persona.
        r = socio.post(url, dict(accion="quitar", usuario="nueva_duena"), follow=True)
        self.assertContains(r, "Acceso retirado")
        self.assertContains(socio.post(url, dict(accion="quitar", usuario="nueva_duena"), follow=True), "ACC-5 ·")
        a = Asignacion.objects.get(usuario=nueva, empresa=self.b)
        self.assertTrue(a.revocada_en is not None and not a.vigente())
        self.assertEqual(d.get(f"/e/{MIC}/").status_code, 404)
        self.assertEqual(d.get(f"/e/{SNO}/", follow=True).status_code, 200)

    def test_paquete_sustituido_sigue_visible_marcado_y_el_vigente_es_el_nuevo(self):
        p, en = self.publica_por_portal()
        with self.con():
            self.assertEqual([x.id for x in expediente.publicados_en_portal()], [p.id])
            Paquete.objects.filter(pk=p.pk).update(estado="sustituido", sustituido_en=p.publicado_en)
        r = cliente(self.dueno).get(f"{U}/dueno/")
        self.assertContains(r, "Sustituido por una versión posterior")
        self.assertNotContains(r, '<span class="st ok">Vigente</span>')
        self.assertEqual(cliente(self.dueno).get(f"{U}/dueno/paquete/{p.id}/estados.pdf").status_code, 200)   # lo que recibió sigue siendo comprobable


# ══════════════════════════════════════════════════════════════════════════════ GEN-VOL: concentración y margen provisional
@ajustes
class ConcentracionGenVol(Nucleo, TestCase):
    @classmethod
    def setUpTestData(cls):
        f02(cls)
        cls.gv = gen_vol()
        with contexto_empresa(cls.c, cls.contador, "contador", "2027-01"):
            clasificacion.cargar_criterios_del_despacho()
            for grupo, rol in (("proveedores", "proveedor"), ("clientes", "cliente")):
                for rfc, nombre in cls.gv[grupo].values():
                    terceros.alta_tercero(rfc=rfc, nombre=nombre, roles=(rol,))
        with contexto_empresa(cls.c, cls.aux_a, "auxiliar", "2027-01"):
            for grupo in ("ventas", "compras"):
                for folio, _, xml in cls.gv[grupo]:
                    registrar_cfdi(f"{folio}.xml", xml, cubrir=False)
            for p in Propuesta.objects.filter(estado="preparada").order_by("fecha", "id"):
                contabilizar(p.contenido, clave_idem=p.clave_idem, huella_vista=p.hash, rfc_ruta=RCN, periodo="2027-01")     # una decisión, una póliza

    def setUp(self):
        cache.clear()

    def test_gen_vol_concentracion_c07_11_6_c02_9_4_c01_9_2(self):
        nombre = {k: v[1] for k, v in self.gv["clientes"].items()}
        with contexto_empresa(self.c, self.contador, "contador", "2027-01"):
            self.assertEqual(Poliza.objects.count(), 250)
            r = reportes.concentracion("2027-01", "clientes")
            self.assertEqual((r.iva, r.totales["importe"], r.cuadra), ("Sin IVA", D("3200000.00"), True))
            self.assertEqual([(f["tercero"], f["parte"], f["importe"]) for f in r.filas[:5]],
                             [(nombre["C-07"], D("11.6"), D("370682.16")), (nombre["C-02"], D("9.4"), D("301439.01")),
                              (nombre["C-01"], D("9.2"), D("295999.87")), (nombre["C-04"], D("8.0"), D("256358.80")),
                              (nombre["C-08"], D("7.7"), D("245899.11"))])
            self.assertEqual(r.avisos, [])                                        # nadie supera 30 %
            self.assertEqual(r.filas[-1]["acumulado"], D("100.0"))
            paquete = reportes.concentracion("2027-01", "clientes", limite=5)     # §10.5 · los cinco principales
            self.assertEqual((len(paquete.filas), paquete.filas[5]["tercero"], paquete.filas[5]["importe"]),
                             (6, f"Resto ({len(r.filas) - 5} clientes)", D("3200000.00") - sum(f["importe"] for f in r.filas[:5])))
            v = reportes.ventas_cobros("2027-01")
            self.assertEqual((v.totales["ventas"], v.totales["facturado"], v.totales["por_cobrar"], v.totales["documentos"]),
                             (D("3200000.00"), D("3680000.00"), D("3680000.00"), 100))
            self.assertTrue(v.cuadra)
            k = reportes.compras_pagos("2027-01")
            self.assertEqual((k.totales["compras"], k.totales["documentos"], k.cuadra), (D("2150000.00"), 150, True))
            self.assertEqual(reportes.concentracion("2027-01", "proveedores").totales["importe"], D("2150000.00"))
            # Costo pendiente: hay inventario (1,182,794.74) y ventas sin costo de ventas; el margen se dice provisional.
            m = reportes.margen("2027-01")
            self.assertEqual((m.filas[0]["mes"], m.filas[1]["mes"], m.filas[2]["margen_mes"]), (D("3200000.00"), D("0.00"), D("100.0")))
            self.assertTrue(any(a.startswith("Costo pendiente · margen provisional") for a in m.avisos))
            self.assertEqual(consultas.saldo("115-01-000"), D("1182794.74"))
            self.assertEqual(D(estados.calcular("2027-01").contenido["resultados"]["mes"]), D("2232794.74"))    # resultado con costo pendiente
        r = cliente(self.contador).get(f"/e/{RCN}/2027-01/reportes/ver/concentracion_clientes/")
        for texto in ("370,682.16", "11.6 %", "301,439.01", "9.4 %", "295,999.87", "9.2 %", "3,200,000.00", "✓ Cuadra"):
            self.assertContains(r, texto)
        self.assertContains(cliente(self.contador).get(f"/e/{RCN}/2027-01/reportes/ver/margen/"), "Costo pendiente · margen provisional")


# ══════════════════════════════════════════════════════════════════════════════ Guardas
class Guardas(SimpleTestCase):
    def test_los_reportes_no_escriben_en_el_diario_ni_llevan_sql(self):
        base = Path(settings.BASE_DIR) / "libro"
        for nombre in ("reportes.py", "exportar.py", "views_reportes.py"):
            texto = (base / nombre).read_text(encoding="utf-8")
            for prohibido in ("contabilizar(", "como_servicio_contable(", "como_agente(", "cursor(", ".raw(", ".extra(", "execute(", "RawSQL",
                              "@transaction.atomic", "urlopen", "requests."):
                self.assertNotIn(prohibido, texto, f"{nombre} no debe contener «{prohibido}»")
        self.assertEqual(reportes.MAX_COLUMNAS, 24)
        self.assertEqual(set(reportes.FUENTES), {"diario", "balanza", "cartera", "aplicaciones", "banco"})
        from despacho.permisos import ENTRADA, PERMISOS
        self.assertNotIn("dueno", PERMISOS["ver"] | PERMISOS["exportar"] | PERMISOS["buscar"])
        self.assertEqual({p for p, roles in PERMISOS.items() if "dueno" in roles}, {"ver_paquete_publicado", "acusar_recibo"})
        self.assertEqual((PERMISOS["publicar_reporte"], PERMISOS["disenar_reporte"]), ({"contador"}, {"auxiliar", "contador"}))
        self.assertIn("dueno", ENTRADA["activa"])
        self.assertNotIn("dueno", ENTRADA["por_confirmar"] | ENTRADA["borrador"] | ENTRADA["suspendida"])
