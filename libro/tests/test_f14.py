"""F14 · Las siete P1 (docs/fases/F14.md · prompt maestro): cédula de conciliación, lector bancario tolerante, layout con
candidatos y confirmación del cliente, cartera desde Excel, seguimiento de REP, ficha ágil con señales y muestreo.

Las cifras de aceptación salen del laboratorio (DIC-V4) y de la simulación de enero de 2027 (salida/insumos). Las decisiones
del contador que la ficha exige y que no están tomadas (pregunta 9, V-18, ficha ágil, decisión 10) se prueban como
parámetros «pendiente» que detienen con su código.
"""
import hashlib
import io
from datetime import date
from decimal import Decimal as D
from pathlib import Path

import openpyxl
from django.conf import settings
from django.core.cache import cache
from django.db import transaction
from django.test import TestCase, override_settings

from despacho.contexto import contexto_empresa
from despacho.servicios import confirmar_perfil, crear_empresa
from despacho.tests.base import usuario
from libro import bancos, buzon, catalogo, clasificacion, expediente, parametros, reportes
from libro.bancos import ErrorBanco
from libro.escenario_v4 import BB
from libro.models import Aplicacion, CuentaBancaria, FuenteArchivo, Insumo, LayoutVersion, MovimientoBancario
from libro.sintetico import NOMBRES, OPERADORA_SASB, RCN

from .base import PER, Nucleo, ajustes, cliente
from .test_bancos import importa, mx01_bancos
from .test_bancos_dicv4 import dicv4
from .test_cartera import _ctx

REPO = Path(settings.BASE_DIR)
INSUMOS = REPO / "docs" / "analisis" / "simulacion_enero_2027" / "salida" / "insumos"
HOY = override_settings(FECHA_OPERATIVA="2027-02-05")
INMEDIATA = override_settings(DESPACHO_COLA="inmediata")
ENE = "2027-01"
SEMANAS = ("0101-0701", "0801-1401", "1501-2101", "2201-3101")


class _Deshacer(Exception):
    pass


# ══════════════════════════════════════════════════════════════════════════════ F14.1 · Cédula de conciliación
@ajustes
class Cedula(Nucleo, TestCase):
    """MIC180522AB3, diciembre de 2026, BBVA: 16,334.00 − 4,640.00 (CH-0012) = 11,694.00, en pantalla, Excel, PDF y paquete."""

    @classmethod
    def setUpTestData(cls):
        dicv4(cls)

    def setUp(self):
        cache.clear()

    def ctx(self, rol="auxiliar"):
        return _ctx(self, rol, PER, self.b)

    def test_cedula_16334_menos_4640_igual_11694(self):
        with self.ctx():
            cb = CuentaBancaria.objects.get(cuenta_id=BB)
            resumen, detalle, extra = reportes.cedula_conciliacion(cb, PER)
            self.assertEqual([f["importe"] for f in resumen.filas],
                             [D("16334.00"), D("4640.00"), D("0.00"), D("11694.00"), D("11694.00"), D("0.00")])
            self.assertTrue(resumen.cuadra, "el saldo en libros se contrasta con el mayor, calculado aparte")
            transito = [f for f in detalle.filas if f["clase"].startswith("Cheque")]
            self.assertEqual([(f["referencia"], f["poliza"], f["importe"]) for f in transito], [("CH-0012", "E-06", D("4640.00"))])
            self.assertEqual(sum(1 for f in detalle.filas if f["clase"] == "Conciliado"), 10)
            c = bancos.conciliar(cb, PER)
            self.assertEqual((c["saldo_banco"], c["cheques"], c["conciliado"]), (resumen.filas[0]["importe"], resumen.filas[1]["importe"],
                                                                                  resumen.filas[3]["importe"]), "las mismas cifras de la pantalla")
            claves = [k for k, _ in extra]
            self.assertEqual(claves, ["Cuenta", "Revisó", "Huella"])
            self.assertEqual(dict(extra)["Revisó"], "Sin revisar")
        with self.ctx("contador"):
            bancos.marcar_revisada(CuentaBancaria.objects.get(cuenta_id=BB), PER)
            _, _, extra2 = reportes.cedula_conciliacion(CuentaBancaria.objects.get(cuenta_id=BB), PER)
            self.assertIn(self.contador.username, dict(extra2)["Revisó"])
            self.assertEqual(dict(extra2)["Huella"], dict(extra)["Huella"], "revisar no cambia las cifras ni su huella")

    def test_excel_y_pdf_iguales_a_la_pantalla(self):
        c = cliente(self.aux_b)
        with self.ctx():
            cb = CuentaBancaria.objects.get(cuenta_id=BB)
        base = f"/e/{self.b.rfc}/{PER}/reportes/conciliacion/"
        r = c.get(base)
        self.assertContains(r, "11,694.00")
        self.assertContains(r, cb.alias)
        x = c.get(f"{base}?cuenta={cb.id}&formato=xlsx")
        self.assertEqual(x.status_code, 200)
        wb = openpyxl.load_workbook(io.BytesIO(x.content), data_only=True)
        celdas = [v for h in wb.worksheets for fila in h.iter_rows(values_only=True) for v in fila if v is not None]
        textos = " ".join(str(v) for v in celdas)
        for esperado in (self.b.rfc, "Huella", "CH-0012", "Saldo conciliado"):
            self.assertIn(esperado, textos)
        self.assertTrue({D("16334.00"), D("4640.00"), D("11694.00")} <= {D(str(v)).quantize(D("0.01")) for v in celdas
                                                                           if isinstance(v, (int, float)) and not isinstance(v, bool)})
        p = c.get(f"{base}?cuenta={cb.id}&formato=pdf")
        self.assertEqual((p.status_code, p.content[:5]), (200, b"%PDF-"))
        from pypdf import PdfReader
        texto = " ".join(pg.extract_text() for pg in PdfReader(io.BytesIO(p.content)).pages)
        self.assertIn("11,694.00", texto)
        self.assertIn("16,334.00", texto)
        with self.ctx():
            from libro.models import Bitacora
            self.assertEqual(Bitacora.objects.filter(evento="REPORTE_EXPORTADO", detalle__reporte=f"conciliacion|{BB}").count(), 2)
        # una cuenta ajena o inexistente: 404 indistinguible
        self.assertEqual(c.get(f"{base}?cuenta=999999&formato=xlsx").status_code, 404)

    def test_la_cedula_entra_al_paquete_del_cierre(self):
        with self.ctx("contador"):
            r = expediente._reportes(PER)
            self.assertIn(f"conciliacion|{BB}|resumen", r)
            self.assertIn(f"conciliacion|{BB}|detalle", r)
            claves_cuentas = {k.split("|")[1] for k in r if k.startswith("conciliacion|")}
            self.assertEqual(claves_cuentas, {cb.cuenta_id for cb in reportes.cuentas_con_movimiento(PER)})

    def test_el_catalogo_manda_a_la_cedula_exportable(self):
        e = next(x for x in reportes.CATALOGO if x.clave == "conciliacion")
        self.assertEqual(e.destino, ("ruta", "reportes_conciliacion"))


# ══════════════════════════════════════════════════════════════════════════════ F14.2 · Lector bancario tolerante
@ajustes
@HOY
class LectorTolerante(TestCase):
    """Los cuatro BBVA crudos de enero (como los exporta la banca en línea) = sus limpios al centavo y a la huella de renglón."""

    @classmethod
    def setUpTestData(cls):
        cls.socio, cls.contador, cls.aux = usuario("socio", True), usuario("contador"), usuario("aux_centro")
        cls.e = crear_empresa(rfc=RCN, razon_social=NOMBRES[RCN], regimen="601", vigente_desde=date(2027, 1, 1), creada_por=cls.socio,
                              contador=cls.contador, auxiliares=[cls.aux])
        confirmar_perfil(cls.e, cls.contador)
        with contexto_empresa(cls.e, cls.contador, "contador", ENE):
            catalogo.aplicar_plantilla("base")
            catalogo.aprobar_mapa()
            clasificacion.cargar_criterios_del_despacho()
            bancos.alta_cuenta_bancaria("102-01-001", "BBVA", "BBVA ···4471", "4471", "banco")
            bancos.alta_cuenta_bancaria("102-01-002", "Banorte", "Banorte ···5521", "5521", "banco")

    def ctx(self, rol="auxiliar"):
        return contexto_empresa(self.e, self.aux if rol == "auxiliar" else self.contador, rol, ENE)

    def leer(self, cb, nombre):
        contenido = (INSUMOS / "bancos" / nombre).read_bytes()
        definicion = bancos.mapeo_vigente(cb.mapeo_clave).definicion
        lectura = bancos.leer_estado(nombre, contenido, definicion)
        return lectura, [(r["fecha_op"], r["descripcion"], r["cargo"], r["abono"], r["saldo_corrido"], r["huella"])
                         for r in bancos._renglones(cb, lectura, definicion)]

    def test_crudo_igual_a_limpio_al_centavo_y_a_la_huella(self):
        with self.ctx():
            cb = CuentaBancaria.objects.get(cuenta_id="102-01-001")
            totales = []
            for s in SEMANAS:
                crudo, rc = self.leer(cb, f"BBVA_4471_{s}.xlsx")
                limpio, rl = self.leer(cb, f"BBVA_4471_{s}_limpio.xlsx")
                self.assertEqual(rc, rl, s)
                for k in ("saldo_ini", "saldo_fin"):
                    self.assertEqual(D(str(crudo.meta[k])), D(str(limpio.meta[k])), f"{s} {k}")
                self.assertTrue(crudo.meta.get("sin_leer"), "lo que no se entiende se conserva, no rechaza")
                totales.append(len(rc))
            self.assertEqual(totales, [22, 21, 33, 51])

    def test_el_crudo_se_importa_y_el_original_es_el_del_banco(self):
        crudo = (INSUMOS / "bancos" / "BBVA_4471_0101-0701.xlsx").read_bytes()
        limpio = (INSUMOS / "bancos" / "BBVA_4471_0101-0701_limpio.xlsx").read_bytes()
        with self.ctx():
            cb = CuentaBancaria.objects.get(cuenta_id="102-01-001")
            r = bancos.importar_corte(cb, "BBVA_4471_0101-0701.xlsx", crudo)
            self.assertTrue(r.nuevo)
            self.assertEqual((r.nuevos, r.corte.fecha_ini, r.corte.fecha_fin), (22, date(2027, 1, 1), date(2027, 1, 7)))
            self.assertEqual(r.corte.hash_archivo, hashlib.sha256(crudo).hexdigest(), "se guarda el archivo tal como lo dio el banco")
            self.assertTrue(FuenteArchivo.objects.filter(huella=hashlib.sha256(crudo).hexdigest()).exists())
            huellas = list(MovimientoBancario.objects.filter(corte=r.corte).order_by("ordinal").values_list("huella", flat=True))
            # el limpio del mismo periodo es el mismo corte: no entra nada nuevo
            r2 = bancos.importar_corte(cb, "BBVA_4471_0101-0701_limpio.xlsx", limpio)
            self.assertEqual((r2.nuevo, r2.corte.id), (False, r.corte.id))
            self.assertEqual(list(MovimientoBancario.objects.filter(corte=r.corte).order_by("ordinal").values_list("huella", flat=True)), huellas)

    def test_terminacion_distinta_ban_cuenta_y_periodo_distinto_ban_periodo(self):
        crudo = (INSUMOS / "bancos" / "BBVA_4471_0801-1401.xlsx").read_bytes()
        with self.ctx():
            otra = CuentaBancaria.objects.get(cuenta_id="102-01-002")          # Banorte ···5521
            with self.assertRaises(ErrorBanco) as cm:
                bancos.importar_corte(otra, "BBVA_4471_0801-1401.xlsx", crudo)
            self.assertEqual(cm.exception.codigo, "BAN-CUENTA")
            cb = CuentaBancaria.objects.get(cuenta_id="102-01-001")
            # el banco escribe su periodo «del … al …» en una sola celda: se lee y se coteja con el de la carga
            wb = openpyxl.load_workbook(io.BytesIO(crudo))
            h = wb.active
            h["A4"], h["B4"] = "Periodo:", "del 08/01/2027 al 14/01/2027"
            h.delete_rows(5)
            salida = io.BytesIO()
            wb.save(salida)
            con_periodo = salida.getvalue()
            with self.assertRaises(ErrorBanco) as cm:
                bancos.importar_corte(cb, "BBVA_4471_0801-1401.xlsx", con_periodo, fecha_ini="2027-01-09", fecha_fin="2027-01-14")
            self.assertEqual(cm.exception.codigo, "BAN-PERIODO")
            with self.assertRaises(ErrorBanco) as cm:                   # «Desde»/«Hasta» del archivo contra lo tecleado: el original gobierna
                bancos.importar_corte(cb, "BBVA_4471_0801-1401.xlsx", crudo, fecha_ini="2027-01-09")
            self.assertEqual(cm.exception.codigo, "BAN-FECHA")
            self.assertFalse(MovimientoBancario.objects.exists(), "un rechazo no deja nada")
            p = bancos.probar_mapeo(cb, "x.xlsx", con_periodo)
            self.assertEqual((tuple(p["periodo"]), p["total"]), (("2027-01-08", "2027-01-14"), 21))

    def test_banorte_limpio_sigue_igual(self):
        contenido = (INSUMOS / "bancos" / "Banorte_5521_enero_limpio.xlsx").read_bytes()
        with self.ctx():
            cb = CuentaBancaria.objects.get(cuenta_id="102-01-002")
            p = bancos.probar_mapeo(cb, "Banorte_5521_enero_limpio.xlsx", contenido)
            self.assertTrue(p["cuadra"])
            self.assertEqual(p["sin_leer"], [])
            r = bancos.importar_corte(cb, "Banorte_5521_enero_limpio.xlsx", contenido, clase="definitivo")
            self.assertEqual(r.nuevos, p["total"])

    @INMEDIATA
    def test_por_el_buzon_el_crudo_ahora_se_procesa(self):
        crudo = (INSUMOS / "bancos" / "BBVA_4471_2201-3101.xlsx").read_bytes()
        with self.ctx():
            i = buzon.recibir("BBVA_4471_2201-3101.xlsx", crudo, canal="carga", periodo=ENE)
        with self.ctx():
            if Insumo.objects.get(pk=i.id).estado == "en_espera":
                buzon.completar(i.id, "estado_bancario", {"cuenta": "102-01-001", "clase": "corte"})
        with self.ctx():
            i = Insumo.objects.get(pk=i.id)
            self.assertEqual(i.estado, "procesado", f"{i.codigo} {i.motivo}")
            self.assertEqual(MovimientoBancario.objects.count(), 51)

    def test_pantalla_de_mapeos_probar_y_aprobar(self):
        c, k = cliente(self.aux), cliente(self.contador)
        base = f"/e/{RCN}/{ENE}/bancos/mapeos/"
        self.assertContains(c.get(base), "contrato")
        with self.ctx():
            cb = CuentaBancaria.objects.get(cuenta_id="102-01-001")
        crudo = (INSUMOS / "bancos" / "BBVA_4471_1501-2101.xlsx").read_bytes()
        from django.core.files.uploadedfile import SimpleUploadedFile
        r = c.post(base, {"accion": "probar", "cuenta_bancaria": cb.id, "archivo": SimpleUploadedFile("BBVA_4471_1501-2101.xlsx", crudo)})
        self.assertContains(r, "33")
        self.assertContains(r, "cuadra")
        with self.ctx():
            self.assertFalse(MovimientoBancario.objects.exists(), "probar no importa")
            fuente = FuenteArchivo.objects.get(huella=hashlib.sha256(crudo).hexdigest())
        # aprobar es del contador (mantener_bancos)
        r = c.post(base, {"accion": "aprobar", "cuenta_bancaria": cb.id, "fuente_id": fuente.id, "clave": "bbva_enlinea",
                          "fuente": "Estado BBVA en línea de enero"})
        self.assertEqual(r.status_code, 403)
        r = k.post(base, {"accion": "aprobar", "cuenta_bancaria": cb.id, "fuente_id": fuente.id, "clave": "bbva_enlinea",
                          "fuente": "Estado BBVA en línea de enero", "usar_en_cuenta": "1"}, follow=True)
        self.assertContains(r, "bbva_enlinea")
        with self.ctx("contador"):
            from libro.models import MapeoBancario
            m = MapeoBancario.objects.get(clave="bbva_enlinea")
            self.assertEqual(m.version, 1)
            self.assertEqual(CuentaBancaria.objects.get(pk=cb.id).mapeo_clave, "bbva_enlinea")
            # con el mapeo aprobado el mismo archivo da los mismos renglones que con el contrato
            p = bancos.probar_mapeo(CuentaBancaria.objects.get(pk=cb.id), "x.xlsx", crudo)
            self.assertEqual((p["total"], p["cuadra"]), (33, True))


# ══════════════════════════════════════════════════════════════════════════════ F14.3 · Layout con candidatos
MOVS = [("MB-21", "2026-12-08", "SPEI RECIBIDO OPERADORA SASB", "0", "12000.00"),           # empate: V-001 y V-002
        ("MB-22", "2026-12-08", "SPEI ENVIADO SERVICIOS REGIO", "5800.00", "0"),           # único: G-001
        ("MB-23", "2026-12-08", "DEPOSITO CHEQUE", "0", "333.33"),                          # sin candidato
        ("MB-24", "2026-12-08", "SPEI RECIBIDO OPERADORA SASB", "0", "24000.00"),           # combinación: V-001 + V-002
        ("MB-25", "2026-12-08", "SPEI RECIBIDO PAGO V-001", "0", "12000.00")]               # desempate por folio


def _plantilla(contenido):
    wb = openpyxl.load_workbook(io.BytesIO(contenido))
    h = wb["Aplicaciones"]
    filas = [list(f) for f in h.iter_rows(values_only=True)]
    return wb, filas[1], filas[2:]


def _devolver(wb, cambios):
    """El cliente escribe en la plantilla: {(mov_id, linea): {columna: valor}}."""
    h = wb["Aplicaciones"]
    encabezado = [c.value for c in h[2]]
    for fila in h.iter_rows(min_row=3):
        clave = (fila[0].value, fila[1].value)
        for col, valor in cambios.get(clave, {}).items():
            fila[encabezado.index(col)].value = valor
    salida = io.BytesIO()
    wb.save(salida)
    return salida.getvalue()


@ajustes
class Candidatos(Nucleo, TestCase):
    @classmethod
    def setUpTestData(cls):
        mx01_bancos(cls)
        importa(cls, movs=MOVS, fecha_ini="2026-12-08", fecha_fin="2026-12-08")

    def setUp(self):
        cache.clear()

    def test_puntaje_determinista_marca_unico_empate_y_sin_candidato(self):
        with _ctx(self):
            marcas = {m: bancos.puntaje_candidatos(MovimientoBancario.objects.get(mov_id=m)) for m, *_ in MOVS}
            self.assertEqual({m: p["marca"] for m, p in marcas.items()},
                             {"MB-21": "empate", "MB-22": "unico", "MB-23": "sin_candidato", "MB-24": "unico", "MB-25": "unico"})
            self.assertEqual([c["doc"].folio for c in marcas["MB-22"]["candidatos"]], ["G-001"])
            self.assertEqual(sorted(c["doc"].folio for c in marcas["MB-24"]["candidatos"]), ["V-001", "V-002"])
            self.assertEqual([c["doc"].folio for c in marcas["MB-25"]["candidatos"]], ["V-001"])
            self.assertIn("folio en la referencia", marcas["MB-25"]["motivo"])
            self.assertEqual(marcas["MB-21"]["candidatos"], [], "empate: no propone")
            self.assertIn("V-001, V-002", marcas["MB-21"]["motivo"])
            self.assertEqual(Aplicacion.objects.count(), 0, "el puntaje nunca aplica")

    def test_similitud_del_nombre_con_umbral_en_parametro(self):
        importa(self, movs=[("MB-31", "2026-12-09", "SPEI ENVIADO SERV REGIO", "5000.00", "0")], saldo_ini="72533.33",
                fecha_ini="2026-12-09", fecha_fin="2026-12-09", nombre="bbva_2026-12-09.csv")
        with _ctx(self):
            m = MovimientoBancario.objects.get(mov_id="MB-31")
            sin = bancos.puntaje_candidatos(m)
            self.assertEqual(sin["marca"], "sin_candidato")
            self.assertIn("Ninguna factura", sin["motivo"], "sin parámetro sólo cuenta el nombre literal")
        with _ctx(self, "contador"):
            parametros.definir("layout.similitud_nombre", "0.80", "Política del despacho (prueba)", date(2026, 12, 1))
        with _ctx(self):
            con = bancos.puntaje_candidatos(MovimientoBancario.objects.get(mov_id="MB-31"))
            self.assertEqual(con["marca"], "sin_candidato", "nombrado pero con otro importe: no es único")
            self.assertIn("La única factura abierta de Servicios Regio es G-001", con["motivo"])
            self.assertIn("diferencia 800.00", con["motivo"])

    def test_plantilla_excel_empates_primero_y_confirma_vacia(self):
        r = cliente(self.aux_a).get(f"/e/{self.a.rfc}/{PER}/bancos/{self.cb_id()}/plantilla.xlsx")
        self.assertEqual(r.status_code, 200)
        self.assertIn(".xlsx", r["Content-Disposition"])
        wb, encabezado, filas = _plantilla(r.content)
        self.assertEqual(tuple(encabezado), bancos.COLUMNAS_PLANTILLA)
        self.assertIn("Instrucciones", wb.sheetnames)
        i = {c: encabezado.index(c) for c in encabezado}
        marcas = [f[i["marca"]] for f in filas]
        self.assertEqual(marcas[:2], ["empate", "sin_candidato"])
        self.assertTrue(all(m == "unico" for m in marcas[2:]))
        self.assertTrue(all(f[i["confirma"]] in (None, "") for f in filas))
        self.assertTrue(all(f[i["folio"]] in (None, "") and f[i["uuid"]] in (None, "") for f in filas), "el sistema no llena por el cliente")
        mb24 = [f for f in filas if f[0] == "MB-24"]
        self.assertEqual(sorted(f[i["candidato_folio"]] for f in mb24), ["V-001", "V-002"])
        # el CSV de siempre sigue (contrato F04) y trae las mismas marcas como información
        texto = cliente(self.aux_a).get(f"/e/{self.a.rfc}/{PER}/bancos/{self.cb_id()}/plantilla.csv").content.decode("utf-8-sig")
        self.assertIn("marca", texto.splitlines()[1])

    def cb_id(self):
        with _ctx(self):
            return CuentaBancaria.objects.get(cuenta_id="102-01-001").id

    def descargar(self):
        with _ctx(self):
            contenido, n, conteo = bancos.plantilla_layout_excel(CuentaBancaria.objects.get(cuenta_id="102-01-001"), PER)
        self.assertEqual((n, conteo), (5, {"empate": 1, "sin_candidato": 1, "unico": 3}))
        return contenido

    def test_sin_decision_de_evidencia_nada_se_aplica(self):
        wb, _, _ = _plantilla(self.descargar())
        devuelto = _devolver(wb, {("MB-22", 1): {"confirma": "sí", "autor": "Tesorería del cliente"}})
        with _ctx(self):
            res = bancos.importar_archivo_layout("plantilla_devuelta.xlsx", devuelto)
            por = {x["mov_id"]: x for x in res}
            self.assertEqual(por["MB-22"]["estado"], "rechazado")
            self.assertIn("LAY-EVIDENCIA", por["MB-22"]["mensaje"])
            self.assertEqual(por["MB-21"]["estado"], "sin_confirmar")
            self.assertFalse(LayoutVersion.objects.exists())

    def test_confirmados_se_aplican_sin_confirmar_no_y_repetir_no_duplica(self):
        with _ctx(self, "contador"):
            parametros.definir("layout.evidencia_confirmacion", "columna", "Decisión del contador (prueba, pregunta 9)", date(2026, 12, 1))
        wb, _, _ = _plantilla(self.descargar())
        devuelto = _devolver(wb, {("MB-22", 1): {"confirma": "Sí", "autor": "Tesorería del cliente"},
                                  ("MB-21", 1): {"confirma": "si", "folio": "V-002", "importe_aplicado": "12000.00", "autor": "Tesorería"},
                                  ("MB-24", 1): {"confirma": "no"}, ("MB-24", 2): {"confirma": ""}})
        with _ctx(self):
            res = {x["mov_id"]: x for x in bancos.importar_archivo_layout("plantilla_devuelta.xlsx", devuelto)}
            self.assertEqual({k: v["estado"] for k, v in res.items()},
                             {"MB-21": "confirmado", "MB-22": "confirmado", "MB-23": "sin_confirmar", "MB-24": "no_confirmado",
                              "MB-25": "sin_confirmar"})
            self.assertEqual([a.documento.folio for a in LayoutVersion.objects.get(mov_id="MB-21").aplicaciones.all()], ["V-002"], "en el empate decide el cliente")
            lay = LayoutVersion.objects.get(mov_id="MB-22")
            self.assertEqual((lay.origen, lay.version), ("cliente", 1))
            self.assertIn("Tesorería del cliente", lay.evidencia)
            self.assertIn("columna «confirma»", lay.evidencia)
            self.assertFalse(LayoutVersion.objects.filter(mov_id__in=["MB-23", "MB-24"]).exists(), "sin confirmar: por identificar")
            antes = LayoutVersion.objects.count()
            otra = {x["mov_id"]: x["estado"] for x in bancos.importar_archivo_layout("plantilla_devuelta.xlsx", devuelto)}
            self.assertEqual((otra["MB-21"], otra["MB-22"]), ("sin_cambio", "sin_cambio"))
            self.assertEqual(LayoutVersion.objects.count(), antes, "repetir el layout devuelto no duplica")

    def test_contradecir_al_candidato_vale(self):
        with _ctx(self, "contador"):
            parametros.definir("layout.evidencia_confirmacion", "columna", "Decisión del contador (prueba, pregunta 9)", date(2026, 12, 1))
        wb, _, _ = _plantilla(self.descargar())
        devuelto = _devolver(wb, {("MB-25", 1): {"confirma": "sí", "folio": "V-002", "rfc_tercero": OPERADORA_SASB[0], "autor": "Tesorería"}})
        with _ctx(self):
            r = {x["mov_id"]: x for x in bancos.importar_archivo_layout("plantilla_devuelta.xlsx", devuelto)}["MB-25"]
            self.assertEqual(r["estado"], "confirmado", r["mensaje"])
            self.assertIn("manda el cliente", r["mensaje"])
            lay = LayoutVersion.objects.get(mov_id="MB-25")
            self.assertEqual([a.documento.folio for a in lay.aplicaciones.all()], ["V-002"])

    def test_evidencia_correo_exige_el_buzon_de_correo(self):
        with _ctx(self, "contador"):
            parametros.definir("layout.evidencia_confirmacion", "correo", "Decisión del contador (prueba, pregunta 9)", date(2026, 12, 1))
            with self.assertRaises(Exception) as cm:
                parametros.definir("layout.evidencia_confirmacion", "telefono", "x", date(2026, 12, 2))
            self.assertEqual(getattr(cm.exception, "codigo", ""), "PAR-3")
        wb, _, _ = _plantilla(self.descargar())
        devuelto = _devolver(wb, {("MB-22", 1): {"confirma": "sí", "autor": "Tesorería"}})
        with _ctx(self):
            r = bancos.importar_archivo_layout("plantilla_devuelta.xlsx", devuelto, canal="carga")
            self.assertIn("LAY-EVIDENCIA", next(x for x in r if x["mov_id"] == "MB-22")["mensaje"])
            r = bancos.importar_archivo_layout("plantilla_devuelta.xlsx", devuelto, canal="correo")
            self.assertEqual(next(x for x in r if x["mov_id"] == "MB-22")["estado"], "confirmado")

    def test_confirma_con_texto_raro_se_rechaza_y_un_csv_sin_confirma_sigue_el_contrato(self):
        with _ctx(self, "contador"):
            parametros.definir("layout.evidencia_confirmacion", "columna", "Decisión del contador (prueba, pregunta 9)", date(2026, 12, 1))
        wb, _, _ = _plantilla(self.descargar())
        devuelto = _devolver(wb, {("MB-22", 1): {"confirma": "aplicar todo"}})
        with _ctx(self):
            r = next(x for x in bancos.importar_archivo_layout("p.xlsx", devuelto) if x["mov_id"] == "MB-22")
            self.assertEqual(r["estado"], "rechazado")
            self.assertIn("LAY-DATOS", r["mensaje"])
            res = bancos.importar_archivo_layout("layout.csv", b"mov_id,linea,folio,importe_aplicado,evidencia\r\nMB-22,1,G-001,5800.00,Correo del 08/12\r\n")
            self.assertEqual(res[0]["estado"], "confirmado", "el layout del contrato no necesita «confirma»")

    def test_ia_apagada_la_plantilla_funciona_igual(self):
        with override_settings(IA_PROVEEDOR="ninguno"):
            self.descargar()


# ══════════════════════════════════════════════════════════════════════════════ F14.4 · Cartera del cliente desde Excel
def _excel_cliente(renglones, corte="31/01/2027", titulo="Mercados del Valle · Cuentas por cobrar"):
    """La relación tal como la saca el sistema del cliente: título, fecha, un renglón vacío, encabezado con «Saldo al …», renglones
    (uno sin UUID: venta de mostrador) y renglón de total."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append([titulo])
    ws.append([f"Saldos al {corte}"])
    ws.append([])
    ws.append(["Folio", "Fecha", "RFC", "Nombre", "UUID", "Total", f"Saldo al {corte}"])
    total = D("0.00")
    for folio, uuid, saldo in renglones:
        ws.append([folio, "2027-01-15", "MDV", "Mercados del Valle", str(uuid or ""), float(D(saldo)), float(D(saldo))])
        total += D(saldo)
    ws.append(["Total", None, None, None, None, None, float(total)])
    salida = io.BytesIO()
    wb.save(salida)
    return salida.getvalue()


@ajustes
class CarteraExcel(Nucleo, TestCase):
    """F14.4 · MA-09: la relación del cliente en Excel da las mismas diferencias que su CSV; la de redondeo se rotula y no se
    absorbe; lo que su sistema trae sin UUID es una diferencia «sin CFDI»; el borrador lleva cada renglón con su UUID."""

    @classmethod
    def setUpTestData(cls):
        from .test_cartera import diciembre, enero
        diciembre(cls)
        enero(cls)

    def setUp(self):
        cache.clear()

    def relaciones(self, v4="11600.00"):
        from libro.sintetico import uuid_sintetico
        from .test_cartera import P1, csv_agente
        u = P1["uuid"]
        desconocido = uuid_sintetico("F03A/agente/no-existe")
        filas = [("V-003", u["V-003"], "12040.00"), ("V-004", u["V-004"], v4), ("V-999", desconocido, "2500.00")]
        return csv_agente(*[(x[1], x[0], x[2]) for x in filas]), _excel_cliente(filas + [("V-101", "", "348.00")])

    def compara(self, nombre, contenido):
        from libro import cartera
        from libro.models import Tercero
        from libro.sintetico import MERCADOS_DEL_VALLE
        with _ctx(self, "auxiliar", ENE):
            valle = Tercero.objects.get(rfc=MERCADOS_DEL_VALLE[0])
            comp, _ = cartera.comparar_externa(nombre, contenido, "CXC", date(2027, 1, 31), valle)
            return comp

    def test_excel_igual_que_csv_mas_el_renglon_sin_cfdi(self):
        csv_, xlsx = self.relaciones()
        c, x = self.compara("agente.csv", csv_), self.compara("Cuentas_por_cobrar_cliente.xlsx", xlsx)
        clave = lambda d: [(f["uuid"], f["clase"], f.get("saldo_despacho"), f["saldo_externo"]) for f in d]
        self.assertEqual(clave(x.detalle)[:3], clave(c.detalle)[:3], "mismas diferencias por UUID")
        self.assertEqual((x.detalle[3]["clase"], x.detalle[3]["folio_externo"], x.detalle[3]["sin_cfdi"]),
                         ("no_registrada_por_nosotros", "V-101", True))
        self.assertIn("sin UUID", x.detalle[3]["nota"])
        self.assertEqual((x.coinciden, x.diferentes, x.solo_externo, x.saldo_externo - c.saldo_externo), (1, 1, 2, D("348.00")))
        with _ctx(self, "auxiliar", ENE):
            from libro.models import Bitacora
            lecturas = [b.detalle.get("lectura") for b in Bitacora.objects.filter(evento="COMPARACION_EXTERNA").order_by("id")]
        self.assertEqual(lecturas, ["CSV", "Excel · alias"])

    def test_total_con_formula_sin_calcular_se_lee_sin_cuadre_y_se_dice(self):
        """Un Excel generado por un programa (fórmula =SUMA sin valor guardado) no se rechaza por su renglón de total: se lee sin
        cuadre contra él y la lectura lo dice. Un total con valor que no cuadra sigue rechazándose; en vales el total es obligatorio."""
        from libro import cartera, mapeos
        from libro.agentes import Descartada
        from .test_cartera import P1
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.append(["Relación del cliente"])
        ws.append(["Folio", "UUID", "Saldo al 31/01/2027"])
        ws.append(["V-003", str(P1["uuid"]["V-003"]), 12040])
        ws.append(["Total", None, "=SUM(C3:C3)"])
        b = io.BytesIO()
        wb.save(b)
        x = self.compara("con_formula.xlsx", b.getvalue())
        self.assertEqual([(f["folio"], f["clase"]) for f in x.detalle][:1], [("V-003", "coincide")])
        self.assertIn("sin total de control", x.lectura)
        filas = mapeos.tabla(b.getvalue())
        d = mapeos.por_alias(filas, "cartera")
        filas[3][2] = "99999.00"
        with self.assertRaises(Descartada):
            mapeos.aplicar(d, filas, "cartera")
        vales = [["Folio", "Total"], ["V-01", "100.00"], ["Total", ""]]
        with self.assertRaises(Descartada) as cm:
            mapeos.aplicar(dict(fila_encabezado=0, columnas={"folio": "Folio", "total": "Total"}, marca_total="total"), vales, "vales")
        self.assertIn("no trae valor", str(cm.exception))

    def test_excel_sin_encabezado_reconocible_cmp_mapeo_y_el_mapeo_recordado_manda(self):
        from libro import cartera, mapeos
        from libro.models import MapeoArchivo, Tercero
        from libro.sintetico import MERCADOS_DEL_VALLE
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.append(["Doc", "Clave fiscal", "Pendiente"])
        from .test_cartera import P1
        ws.append(["V-003", str(P1["uuid"]["V-003"]), 12040])
        ws.append(["Suma", None, 12040])
        b = io.BytesIO()
        wb.save(b)
        with _ctx(self, "auxiliar", ENE):
            valle = Tercero.objects.get(rfc=MERCADOS_DEL_VALLE[0])
            with self.assertRaises(cartera.ErrorCartera) as cm:
                cartera.comparar_externa("raro.xlsx", b.getvalue(), "CXC", date(2027, 1, 31), valle)
            self.assertEqual(cm.exception.codigo, "CMP-MAPEO")
        with _ctx(self, "contador", ENE):
            valle = Tercero.objects.get(rfc=MERCADOS_DEL_VALLE[0])
            definicion = dict(fila_encabezado=0, columnas={"folio": "Doc", "uuid": "Clave fiscal", "saldo": "Pendiente"}, marca_total="suma")
            mapeos.aprobar_mapeo("cartera_valle", "cartera", definicion, "Relación de Mercados del Valle", tercero=valle, contenido=b.getvalue())
            self.assertEqual(MapeoArchivo.objects.filter(tipo="cartera", tercero=valle).count(), 1)
        with _ctx(self, "auxiliar", ENE):
            valle = Tercero.objects.get(rfc=MERCADOS_DEL_VALLE[0])
            comp, _ = cartera.comparar_externa("raro.xlsx", b.getvalue(), "CXC", date(2027, 1, 31), valle)
            self.assertEqual([(f["folio"], f["clase"]) for f in comp.detalle], [("V-003", "coincide"), ("V-004", "no_registrada_por_ellos")])

    def test_tolerancia_pendiente_definida_rotula_y_no_absorbe(self):
        from libro import parametros
        csv_, _ = self.relaciones(v4="5800.01")
        c = self.compara("agente_centavo.csv", csv_)
        f = next(x for x in c.detalle if x["folio"] == "V-004")
        self.assertEqual((f["clase"], f["rotulo"]), ("importe_distinto", "Importe distinto por 0.01 (tolerancia pendiente: decisión 10)"))
        with _ctx(self, "contador", ENE):
            parametros.definir("redondeo.tolerancia", "0.05", "Decisión 10 del contador · dato sintético de prueba", date(2027, 1, 1))
        c2 = self.compara("agente_centavo_2.csv", csv_.replace(b"\n", b"\r\n"))
        f = next(x for x in c2.detalle if x["folio"] == "V-004")
        self.assertEqual((f["clase"], f["rotulo"]), ("importe_distinto", "Importe distinto · dentro de tolerancia (0.01 ≤ 0.05)"))
        self.assertEqual(c2.diferentes, 1, "rotular no absorbe: la diferencia sigue en la cuenta")

    def test_borrador_de_diferencias_con_uuid_y_sin_cfdi(self):
        from libro import borradores
        _, xlsx = self.relaciones()
        x = self.compara("Cuentas_por_cobrar_cliente.xlsx", xlsx)
        with _ctx(self, "auxiliar", ENE):
            b, nuevo = borradores.preparar_diferencias(x.id)
            self.assertTrue(nuevo)
            self.assertIn("UUID", b.cuerpo)
            self.assertIn("V-101", b.cuerpo)
            self.assertIn("sin CFDI", b.cuerpo)
            self.assertEqual(b.estado, "borrador", "lo envía una persona")
            self.assertEqual(borradores.preparar_diferencias(x.id)[1], False, "repetir no duplica")

    def test_comparar_en_pantalla_deja_el_borrador_y_no_lo_envia(self):
        """La persona compara la relación en «Cartera»: con diferencias queda el borrador del correo (uno por comparación, aunque
        repita la carga). No sale solo. Quien sólo consulta no compara (403)."""
        from django.core.files.uploadedfile import SimpleUploadedFile
        from libro.models import BorradorMensaje
        from .base import SNO
        aux, fis = cliente(self.aux_a), cliente(self.fiscal)
        _, xlsx = self.relaciones()
        url = f"/e/{SNO}/{ENE}/cartera/clientes/comparar/"
        datos = lambda: {"corte": "2027-01-31", "archivo": SimpleUploadedFile("Cuentas_por_cobrar_cliente.xlsx", xlsx)}
        r = aux.post(url, datos(), follow=True)
        self.assertContains(r, "Borrador del correo de diferencias listo")
        self.assertContains(r, "el sistema no lo manda")
        r = aux.post(url, datos(), follow=True)
        self.assertContains(r, "ya estaba listo")
        with _ctx(self, "contador", ENE):
            (b,) = BorradorMensaje.objects.filter(tipo="diferencias_cartera")
            self.assertEqual((b.estado, b.enviado_por), ("borrador", None))
            self.assertIn("V-101", b.cuerpo)
        self.assertEqual(fis.post(url, datos()).status_code, 403)

    @INMEDIATA
    def test_tarea_semanal_compara_la_ultima_relacion_del_buzon(self):
        from libro import cartera
        from libro.models import BorradorMensaje, ComparacionExterna
        with _ctx(self, "contador", ENE):
            self.assertEqual(cartera.comparar_ultimas()["CXC"]["estado"], "sin_relacion")
        _, xlsx = self.relaciones()
        with _ctx(self, "auxiliar", ENE):
            i = buzon.recibir("Cuentas_por_cobrar_cliente_31-01-2027.xlsx", xlsx, canal="carga",
                              datos={"tipo_cartera": "CXC", "corte": "2027-01-31"})
        with _ctx(self, "contador", ENE):
            i = Insumo.objects.get(pk=i.id)
            self.assertEqual(i.estado, "procesado", i.motivo)
            n = ComparacionExterna.objects.count()
            r = cartera.comparar_ultimas()
            self.assertEqual((r["CXC"]["estado"], r["CXP"]["estado"], ComparacionExterna.objects.count()), ("borrador", "sin_relacion", n))
            self.assertEqual(BorradorMensaje.objects.get(pk=r["CXC"]["borrador"]).tipo, "diferencias_cartera")
            self.assertFalse(cartera.comparar_ultimas()["CXC"]["nuevo"], "la tarea de la semana siguiente no duplica")


# ══════════════════════════════════════════════════════════════════════════════ F14.5 · Seguimiento de REP pendientes
@ajustes
@override_settings(FECHA_OPERATIVA="2027-01-08")
class SeguimientoREP(Nucleo, TestCase):
    """F14.5 · MA-20: un seguimiento por tercero con el IVA detenido; V-001 en disputa por 110.34 (layout 5,800.00 contra REP
    5,000.00, A10); el papel de IVA no cambia; cerrar es del fiscalista; el REP que llega deja el seguimiento «recibido»."""

    @classmethod
    def setUpTestData(cls):
        from .test_bancos import mx01_completo
        mx01_bancos(cls)
        mx01_completo(cls)

    def setUp(self):
        cache.clear()

    def papel(self):
        from libro import fiscal
        with _ctx(self, "fiscalista", "2026-12"):
            return fiscal.papel("iva", "2026-12")

    def seguir(self, rol="auxiliar"):
        from libro import seguimiento_rep
        with _ctx(self, rol, "2026-12"):
            return {(s.tercero.nombre, s.tipo): s for s in seguimiento_rep.actualizar("2026-12")}

    def rep_recibido_g001(self):
        from libro.ingesta import registrar_cfdi
        from libro.sintetico import SERVICIOS_REGIO, p1, uuid_sintetico, xml_cfdi
        from despacho.tests.base import SNO
        xml = xml_cfdi(uuid=uuid_sintetico("F14/REP-G001"), emisor=SERVICIOS_REGIO, receptor=(SNO, NOMBRES[SNO]), fecha="2026-12-11T12:00:00",
                       serie="RP", folio="77", tipo="P", pagos=[dict(fecha="2026-12-10T11:00:00", monto="2900.00", forma="03", documentos=[dict(
                           uuid=p1()["uuid"]["G-001"], serie="G", folio="001", parcialidad=1, saldo_anterior="2900.00", pagado="2900.00",
                           saldo_insoluto="0.00")])])
        with _ctx(self, "auxiliar", "2026-12"):
            registrar_cfdi("RP-77.xml", xml)

    def test_abre_por_tercero_con_iva_detenido_y_no_cambia_el_papel(self):
        from .test_fiscal import firmar_todo
        from libro.models import SeguimientoRep
        firmar_todo(self)
        antes = self.papel()
        s = self.seguir()
        despues = self.papel()
        self.assertEqual((antes["hash"], antes["cifras"]), (despues["hash"], despues["cifras"]), "el papel de IVA no cambia")
        self.assertEqual(sorted((k[1], [d["folio"] for d in v.documentos], str(v.iva_detenido), v.estado) for k, v in s.items()),
                         [("CXC", ["V-002"], "0.00", "abierto"), ("CXP", ["G-001"], "400.00", "abierto")])
        self.assertEqual(self.seguir(), s, "repetir no duplica")
        with _ctx(self, "auxiliar", "2026-12"):
            self.assertEqual(SeguimientoRep.objects.count(), 2)

    def test_v001_en_disputa_110_34_y_recordatorio_por_tercero(self):
        from .test_fiscal import MX01Fiscal, firmar_todo
        from libro import seguimiento_rep
        from libro.models import BorradorMensaje
        firmar_todo(self)
        MX01Fiscal.cobro_de_v001(self)
        MX01Fiscal.rep(self, "090", "5000.00", "12000.00")
        s = self.seguir()
        cxc = next(v for k, v in s.items() if k[1] == "CXC")
        self.assertEqual((cxc.estado, str(cxc.iva_detenido)), ("en_disputa", "110.34"))
        v001 = next(d for d in cxc.documentos if d["folio"] == "V-001")
        self.assertEqual((v001["clase"], v001["aplicado"], v001["en_rep"]), ("conflicto", "5800.00", "5000.00"))
        with _ctx(self, "auxiliar", "2026-12"):
            nuevos = seguimiento_rep.preparar_recordatorios("2026-12", "2027-01")
            self.assertEqual(len(nuevos), 2)
            b = next(x for x in nuevos if "Operadora" in x.asunto)
            self.assertIn("diferencia 800.00", b.cuerpo)
            self.assertEqual((b.tipo, b.estado), ("rep_pendiente", "borrador"))
            self.assertEqual(seguimiento_rep.preparar_recordatorios("2026-12", "2027-01"), [], "el mismo mes no duplica")
            self.assertEqual(BorradorMensaje.objects.filter(tipo="rep_pendiente").count(), 2)

    def test_cerrar_solo_el_fiscalista_con_motivo_y_el_rep_que_llega_lo_deja_recibido(self):
        from .test_fiscal import firmar_todo
        from libro import seguimiento_rep
        from libro.seguimiento_rep import ErrorSeguimiento
        firmar_todo(self)
        s = self.seguir()
        cxc, cxp = (next(v for k, v in s.items() if k[1] == t) for t in ("CXC", "CXP"))
        for rol, codigo, motivo in (("auxiliar", "SEG-PERMISO", "El cliente no emitirá el REP"), ("contador", "SEG-PERMISO", "El cliente no emitirá el REP"),
                                    ("fiscalista", "SEG-MOTIVO", "no")):
            with _ctx(self, rol, "2026-12"):
                with self.assertRaises(ErrorSeguimiento) as cm:
                    seguimiento_rep.cerrar(cxc.id, motivo)
                self.assertEqual(cm.exception.codigo, codigo)
        with _ctx(self, "fiscalista", "2026-12"):
            c = seguimiento_rep.cerrar(cxc.id, "El cliente emite REP global en febrero; se vigila en el papel de enero")
            self.assertEqual((c.estado, c.cerrado_por), ("cerrado", self.fiscal.username))
        self.rep_recibido_g001()
        with _ctx(self, "auxiliar", "2026-12"):
            seguimiento_rep.actualizar("2026-12")
            from libro.models import SeguimientoRep
            self.assertEqual((SeguimientoRep.objects.get(pk=cxp.id).estado, str(SeguimientoRep.objects.get(pk=cxp.id).iva_detenido)), ("recibido", "0.00"))
            self.assertEqual(SeguimientoRep.objects.get(pk=cxc.id).estado, "cerrado", "lo cerrado no cambia")
        with _ctx(self, "fiscalista", "2026-12"):
            with self.assertRaises(ErrorSeguimiento) as cm:
                seguimiento_rep.cerrar(cxp.id, "Ya llegó el REP de Servicios Regio")
            self.assertEqual(cm.exception.codigo, "SEG-ESTADO")

    def test_un_cerrado_no_se_reabre_ni_en_la_base(self):
        from .test_fiscal import firmar_todo
        from libro import seguimiento_rep
        from .base import sql_dueno
        from django.db.utils import DatabaseError
        firmar_todo(self)
        s = self.seguir()
        cxc = next(v for k, v in s.items() if k[1] == "CXC")
        with _ctx(self, "fiscalista", "2026-12"):
            seguimiento_rep.cerrar(cxc.id, "El cliente emite REP global en febrero de 2027")
        for sql in ("UPDATE seguimiento_rep SET estado='abierto' WHERE id=%s", "DELETE FROM seguimiento_rep WHERE id=%s"):
            with self.subTest(sql=sql), self.assertRaises(DatabaseError), transaction.atomic():
                sql_dueno(self.a, sql, [cxc.id])

    def test_pantalla_y_permisos(self):
        from .test_fiscal import firmar_todo
        firmar_todo(self)
        base = f"/e/{self.a.rfc}/2026-12/cartera/rep/"
        aux, fis, soc = cliente(self.aux_a), cliente(self.fiscal), cliente(self.socio)
        self.assertEqual(aux.post(base, {"accion": "actualizar"}).status_code, 302)
        r = aux.get(base)
        self.assertContains(r, "G-001")
        self.assertContains(r, "400.00")
        self.assertEqual(soc.post(base, {"accion": "actualizar"}).status_code, 403)
        from libro.models import SeguimientoRep
        with _ctx(self, "auxiliar", "2026-12"):
            sid = SeguimientoRep.objects.order_by("id").first().id
        self.assertEqual(aux.post(base, {"accion": "cerrar", "seguimiento": sid, "motivo": "Lo cierro yo como auxiliar"}).status_code, 403)
        self.assertEqual(fis.post(base, {"accion": "cerrar", "seguimiento": "abc", "motivo": "Motivo suficiente"}).status_code, 404)
        self.assertEqual(fis.post(base, {"accion": "cerrar", "seguimiento": 999999, "motivo": "Motivo suficiente"}).status_code, 404)
        self.assertEqual(fis.post(base, {"accion": "cerrar", "seguimiento": sid, "motivo": "Decisión del fiscalista con soporte"}).status_code, 302)

    def test_programacion_dias_habiles_1_a_5(self):
        from libro.tareas_cola import habil_del_mes, programar_seguimiento_rep
        self.assertEqual([habil_del_mes(date(2027, 2, d)) for d in (1, 2, 5, 6, 8, 9)], [None, 1, 4, None, 5, 6])
        self.assertIn("omitido", programar_seguimiento_rep(date(2027, 2, 9)))
        self.assertIn("omitido", programar_seguimiento_rep(date(2027, 2, 6)))


# ══════════════════════════════════════════════════════════════════════════════ F14.6 · Ficha ágil, señales y muestreo
from .test_clasificacion import Base as _BaseClas, compra as _compra, f03 as _f03  # noqa: E402

FUENTE_DEC = "Decisión del contador · dato sintético de prueba"
A_SNO = "/e/SNO2001019X1/2026-12"


@ajustes
class FichaAgil(_BaseClas, TestCase):
    """MA-04: lo igual a la última validada del mismo RFC y regla se pliega (no se oculta); la huella es la de la propuesta
    completa; una petición valida una póliza; sin la decisión del contador la ficha sale completa con aviso."""

    @classmethod
    def setUpTestData(cls):
        _f03(cls)

    def decidir(self, clave, valor, desde=date(2026, 12, 1)):
        with self.ctx(rol="contador"):
            parametros.definir(clave, valor, FUENTE_DEC, desde)

    def tres_papelerias(self):
        self.criterios()
        for n in (1, 2, 3):
            self.registrar(n, importe=f"{1000 + n}.00")
        self.publicar(self.viva("G-001"))
        self.publicar(self.viva("G-002"))
        return self.viva("G-003")

    def ficha(self, prop, c=None):
        return (c or self.aux).get(f"{A_SNO}/bandeja/?p={prop.id}")

    def test_sin_decision_ficha_completa_con_aviso(self):
        prop = self.tres_papelerias()
        r = self.ficha(prop)
        self.assertContains(r, 'id="aviso_agil"')
        self.assertContains(r, "decisión del contador que está pendiente")
        self.assertNotContains(r, 'class="pliegue"')
        self.assertContains(r, 'id="comparacion"')
        self.assertContains(r, "Igual que:")

    def test_plegada_pliega_lo_igual_y_valida_con_la_huella_completa(self):
        self.decidir("ficha.agil", "plegada")
        prop = self.tres_papelerias()
        r = self.ficha(prop)
        for i in ("pliegue_asiento", "pliegue_clasificacion", "pliegue_efecto", "btn_desplegar", "sin_distinto"):
            self.assertContains(r, f'id="{i}"')
        self.assertContains(r, '<table id="asiento">', msg_prefix="plegado no es oculto: el asiento sigue en la página")
        self.assertContains(r, "Validar esta póliza")
        self.assertEqual(oculto_(r, "huella_vista"), prop.hash, "la huella incluye lo plegado")
        dos = self.aux.post(f"{A_SNO}/bandeja/validar/", {"propuesta_id": [prop.id, prop.id], "huella_vista": prop.hash})
        self.assertEqual(dos.status_code, 400)
        ok = self.aux.post(f"{A_SNO}/bandeja/validar/", {"propuesta_id": prop.id, "huella_vista": oculto_(r, "huella_vista"),
                                                         "abierta": oculto_(r, "abierta")})
        self.assertEqual(ok.status_code, 302)
        with self.ctx():
            from libro.models import Propuesta
            self.assertEqual(Propuesta.objects.get(pk=prop.id).estado, "validada")
            self.assertEqual(Propuesta.objects.filter(estado="validada").count(), 3, "una petición, una póliza")

    def test_tercero_nuevo_y_cuenta_distinta_no_se_pliegan(self):
        from libro.sintetico import SERVICIOS_REGIO
        self.decidir("ficha.agil", "plegada")
        self.tres_papelerias()
        regio = self.registrar(30, proveedor=SERVICIOS_REGIO)
        r = self.ficha(regio)
        self.assertContains(r, "Tercero sin una póliza validada con esta regla")
        self.assertNotContains(r, 'class="pliegue"')
        otra = self.registrar(31, clave="43231500", conceptos=None)
        r = self.ficha(otra)
        if "pliegue_asiento" in r.content.decode():
            self.fail("una cuenta distinta no pliega el asiento")

    def test_opcion_no_permitida_par_3(self):
        from libro.catalogo import ErrorCatalogo
        with self.ctx(rol="contador"):
            with self.assertRaises(ErrorCatalogo) as cm:
                parametros.definir("ficha.agil", "toda", FUENTE_DEC, date(2026, 12, 1))
            self.assertEqual(cm.exception.codigo, "PAR-3")

    def test_no_existe_ruta_ni_atajo_que_valide_mas_de_una(self):
        from libro import urls
        nombres = sorted(p.name for p in urls.urlpatterns if p.name and "valid" in p.name)
        self.assertEqual(nombres, ["bandeja_validar", "poliza_validar"])
        self.assertFalse(any(x in str(p.pattern) for p in urls.urlpatterns for x in ("todas", "lote/validar", "validar_todas")))
        js = (REPO / "libro" / "static" / "libro" / "bandeja.js").read_text()
        self.assertIn("Ningún atajo publica más de una póliza", js)
        self.assertNotIn("querySelectorAll(\"form#validar", js)

    def test_ia_apagada_ficha_agil_funciona_y_no_hay_senales(self):
        from despacho.models import TrabajoCola
        from libro import senales
        self.decidir("ficha.agil", "plegada")
        prop = self.tres_papelerias()
        self.assertEqual(senales.disponibles(), ())
        self.assertFalse(TrabajoCola.objects.filter(nombre="senales_propuesta").exists())
        r = self.ficha(prop)
        self.assertContains(r, 'id="pliegue_asiento"')
        self.assertNotContains(r, "⚑")

    def test_pantalla_parametros_decide_con_fuente_y_vigencia(self):
        """Las decisiones «opción» se toman en pantalla (no sólo por código): el contador elige de la lista, con fuente y fecha; el
        auxiliar las ve pero no las cambia; una opción inventada no entra."""
        url = f"{A_SNO}/parametros/"
        r = self.aux.get(url)
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, 'id="decision_fichaagil"')
        self.assertContains(r, "MA-04 · diseño de la ficha ágil")
        self.assertContains(r, '<span class="st blq">pendiente</span>')
        self.assertNotContains(r, "parametros/definir/", msg_prefix="el auxiliar no ve el formulario")
        datos = {"parametro": "ficha.agil", "valor": "plegada", "desde": "2026-12-01", "fuente": FUENTE_DEC}
        self.assertEqual(self.aux.post(f"{url}definir/", datos).status_code, 403)
        c = self.con.get(url)
        self.assertContains(c, '<option value="plegada">plegada</option>')
        r = self.con.post(f"{url}definir/", dict(datos, valor="toda"), follow=True)
        self.assertContains(r, "PAR-3")
        r = self.con.post(f"{url}definir/", datos, follow=True)
        self.assertContains(r, "ficha.agil: plegada desde el 01/12/2026")
        with self.ctx():
            self.assertEqual(parametros.decision("ficha.agil", date(2026, 12, 15)), "plegada")
            self.assertEqual(parametros.decision("ficha.agil", date(2026, 11, 30)), "pendiente", "no cambia hacia atrás")
        r = self.con.post(f"{url}definir/", dict(datos, desde="2026-13-01"), follow=True)
        self.assertContains(r, "PAR-3")


def oculto_(respuesta, nombre):
    import re
    m = re.search(rf'name="{nombre}" value="([^"]*)"', respuesta.content.decode())
    return m.group(1) if m else None


@ajustes
@INMEDIATA
class Senales(_BaseClas, TestCase):
    """MA-05: AG-05 marca, antes de validar, la cuenta que el proveedor nunca había usado; la ficha marcada no se pliega y sube
    en la cola de quien ve la marca (en observación, el contador). La marca no cambia la propuesta, su huella ni su Wilson."""

    @classmethod
    def setUpTestData(cls):
        _f03(cls)

    def historial(self):
        self.criterios()
        for n in range(1, 6):
            self.publicar(self.registrar(n, importe=f"{1000 + n}.00"))

    def test_ag05_marca_la_cuenta_atipica_antes_de_validar(self):
        from despacho import ia
        from libro.agentes_simulado import ProveedorSimulado
        from libro.models import Propuesta, PropuestaIA, SenalPropuesta
        with self.ctx(rol="contador"):
            parametros.definir("ficha.agil", "plegada", FUENTE_DEC, date(2026, 12, 1))
        self.historial()
        ia.encender(self.socio, "Piloto de señales F14.6")
        with ia.usar(ProveedorSimulado()):
            igual = self.registrar(6, importe="1006.00")
            atipica = self.registrar(7, conceptos=[__import__("libro.sintetico", fromlist=["concepto"]).concepto(
                "Mantenimiento de instalaciones", "100.00", clave="72102900")])
            with self.ctx():
                self.assertEqual(SenalPropuesta.objects.filter(propuesta_id=igual.id).count(), 0)
                (s,) = SenalPropuesta.objects.filter(propuesta_id=atipica.id)
                p = PropuestaIA.objects.get(pk=s.propuesta_ia_id)
                self.assertEqual((s.agente, p.resultado, p.verificada, p.modo), ("AG-05", "mostrada", True, "observacion"))
                antes = Propuesta.objects.get(pk=atipica.id)
                self.assertEqual((antes.hash, antes.confianza, antes.exposicion), (atipica.hash, atipica.confianza, atipica.exposicion))
            # En observación, la marca la ve el contador; el auxiliar no (F08): para él la ficha sólo no se pliega.
            con = self.con.get(f"{A_SNO}/bandeja/?p={atipica.id}")
            self.assertContains(con, "⚑ AG-05")
            self.assertContains(con, "601-03-000")
            self.assertNotContains(con, 'class="pliegue"')
            aux = self.aux.get(f"{A_SNO}/bandeja/?p={atipica.id}")
            self.assertNotContains(aux, "⚑ AG-05")
            self.assertNotContains(aux, 'class="pliegue"', msg_prefix="una ficha marcada nunca se pliega")
            self.assertContains(self.aux.get(f"{A_SNO}/bandeja/?p={igual.id}"), 'class="pliegue"')
            # Sube en la cola del contador aunque su exposición sea menor; la del auxiliar sigue por exposición.
            self.assertLess(atipica.exposicion, igual.exposicion)
            from .test_clasificacion import re_refs
            self.assertEqual(re_refs(self.con.get(f"{A_SNO}/bandeja/?todo=1"))[0], "G-007")
            self.assertEqual(re_refs(self.aux.get(f"{A_SNO}/bandeja/?todo=1"))[0], "G-006")
        # Con la IA apagada la marca ya no se ve ni ordena, y nada falla.
        ia.apagar(self.socio, "Fin del piloto de señales")
        self.assertNotContains(self.con.get(f"{A_SNO}/bandeja/?p={atipica.id}"), "⚑ AG-05")

    def test_la_propuesta_nacida_sin_historial_se_marca_cuando_el_historial_alcanza(self):
        """La compra atípica llega en la misma semana que las habituales (todas nacen sin historial): al validar las habituales, una
        por una, el historial del proveedor alcanza el mínimo y AG-05 la marca ANTES de que alguien la valide. Repetir no duplica."""
        from despacho import ia
        from despacho.models import TrabajoCola
        from libro import senales, sintetico
        from libro.agentes_simulado import ProveedorSimulado
        from libro.models import SenalPropuesta
        self.criterios()
        ia.encender(self.socio, "Piloto de señales F14.6")
        with ia.usar(ProveedorSimulado()):
            habituales = [self.registrar(n, importe=f"{1000 + n}.00") for n in range(1, 6)]
            atipica = self.registrar(7, conceptos=[sintetico.concepto("Mantenimiento de instalaciones", "100.00", clave="72102900")])
            self.assertEqual(atipica.referencia, "G-007")
            with self.ctx():
                self.assertFalse(SenalPropuesta.objects.filter(propuesta_id=atipica.id).exists(), "sin historial AG-05 no opina")
            for n, ref in enumerate([p.referencia for p in habituales], 1):
                self.publicar(self.viva(ref))
                with self.ctx():
                    viva = self.viva("G-007")
                    marcada = SenalPropuesta.objects.filter(propuesta_id=viva.id, agente="AG-05").exists()
                self.assertEqual(marcada, n >= 5, f"tras {n} compras validadas del proveedor")
            self.assertEqual(viva.estado in ("preparada", "en_revision", "devuelta"), True, "nadie la ha validado")
            self.assertContains(self.con.get(f"{A_SNO}/bandeja/?p={viva.id}"), "⚑ AG-05")
            # Con el mismo historial, volver a mirar no encola ni marca de nuevo.
            def cuenta():
                trabajos = TrabajoCola.objects.filter(nombre="senales_propuesta").count()      # cola del despacho: fuera del contexto
                with self.ctx():
                    return trabajos, SenalPropuesta.objects.count()
            antes = cuenta()
            with self.ctx():
                senales.al_cambiar_historial(viva.documento.tercero)
            self.assertEqual(cuenta(), antes)


@ajustes
class Muestreo(_BaseClas, TestCase):
    """V-18: la muestra semanal sale con la decisión del contador (pendiente → MUE-PENDIENTE), es reproducible por semana y RFC,
    se revisa póliza por póliza sólo por el contador y lleva el indicador de ajustes por cada 100."""

    @classmethod
    def setUpTestData(cls):
        _f03(cls)
        with contexto_empresa(cls.a, cls.contador, "contador", PER):
            clasificacion.cargar_criterios_del_despacho()
        from libro.contabilidad import contabilizar
        from libro.ingesta import registrar_cfdi
        from libro import preparacion
        for n in range(1, 11):
            nombre, xml = _compra(n, importe=f"{1000 * n}.00", dia=1 + n % 5)
            with contexto_empresa(cls.a, cls.aux_a, "auxiliar", PER):
                prop = registrar_cfdi(nombre, xml).propuesta
                contabilizar(prop.contenido, clave_idem=prop.clave_idem, huella_vista=prop.hash, rfc_ruta=cls.a.rfc, periodo=PER)
                preparacion.actualizar_del_tercero(prop.documento.tercero)

    def setUp(self):
        cache.clear()
        self.con = cliente(self.contador)

    def test_pendiente_bloquea_con_su_codigo_y_la_tarea_lo_deja_dicho(self):
        from despacho.cola import encolar
        from libro import muestreo
        from libro.models import Bitacora, Muestra
        with self.ctx(rol="contador"):
            with self.assertRaises(muestreo.ErrorMuestreo) as cm:
                muestreo.elegir(date(2026, 12, 3))
            self.assertEqual(cm.exception.codigo, "MUE-PENDIENTE")
        with INMEDIATA:
            t = encolar("muestreo_semanal", self.a.rfc, self.contador, clave_idem="2026-W48", fecha="2026-12-03")
        self.assertEqual((t.estado, t.resultado["codigo"]), ("terminada", "MUE-PENDIENTE"))
        with self.ctx(rol="contador"):
            self.assertEqual((Muestra.objects.count(), Bitacora.objects.filter(evento="MUESTRA_DETENIDA").count()), (0, 1))
        self.assertContains(self.con.get(f"{A_SNO}/muestreo/"), 'id="mue_pendiente"')

    def test_reproducible_por_semana_y_rfc_y_revision_por_poliza(self):
        from libro import muestreo
        from libro.models import MuestraPoliza
        with self.ctx(rol="contador"):
            parametros.definir("muestreo.porcentaje", "30", FUENTE_DEC, date(2026, 12, 1))
            parametros.definir("muestreo.criterio", "ponderado", FUENTE_DEC, date(2026, 12, 1))
            semana, lunes, domingo = muestreo.semana_de(date(2026, 12, 3))
            props = muestreo.universo(lunes, domingo)
            s = muestreo.semilla(self.a.rfc, semana)
            esperada = sorted(p.poliza_id for p, _, _ in muestreo.sortear(props, "ponderado", 3, s))
            self.assertEqual(esperada, sorted(p.poliza_id for p, _, _ in muestreo.sortear(props, "ponderado", 3, s)), "misma semilla, misma muestra")
            self.assertNotEqual(s, muestreo.semilla("MIC180522AB3", semana))
            m, nueva = muestreo.elegir(date(2026, 12, 3))
            self.assertEqual((m.semana, m.universo, m.elegidas, nueva), (semana, 10, 3, True))
            self.assertEqual(sorted(MuestraPoliza.objects.filter(muestra=m).values_list("poliza_id", flat=True)), esperada)
            self.assertEqual(muestreo.elegir(date(2026, 12, 5))[0].id, m.id, "la misma semana no se elige dos veces")
            pesos = {p.poliza_id: (peso, motivos) for p, peso, motivos in muestreo._pesos(props, "ponderado")}
            primera = min(pesos)
            self.assertEqual(pesos[primera][1][:1], ["tercero nuevo"], "la primera póliza de Papelería Mitras es de tercero nuevo")
            self.assertTrue(all(peso >= 1 for peso, _ in pesos.values()))
            primero = MuestraPoliza.objects.filter(muestra=m).order_by("id").first()
        with self.ctx(rol="auxiliar"):
            with self.assertRaises(muestreo.ErrorMuestreo) as cm:
                muestreo.revisar(primero.id, "sin_observacion")
            self.assertEqual(cm.exception.codigo, "MUE-PERMISO")
        with self.ctx(rol="contador"):
            with self.assertRaises(muestreo.ErrorMuestreo) as cm:
                muestreo.revisar(primero.id, "ajuste", "mal")
            self.assertEqual(cm.exception.codigo, "MUE-NOTA")
            muestreo.revisar(primero.id, "ajuste", "La cuenta debió ser 601-05; contrapartida enlazada")
            with self.assertRaises(muestreo.ErrorMuestreo) as cm:
                muestreo.revisar(primero.id, "sin_observacion")
            self.assertEqual(cm.exception.codigo, "MUE-REVISADA")
            otro = MuestraPoliza.objects.filter(muestra=m).exclude(pk=primero.pk).first()
            muestreo.revisar(otro.id, "sin_observacion")
            self.assertEqual(muestreo.indicador(), dict(revisadas=2, ajustes=1, por_100=D("50.0")))
        r = self.con.get(f"{A_SNO}/muestreo/")
        self.assertContains(r, "50.0")
        self.assertContains(r, semana)
        self.assertEqual(cliente(self.aux_a).get(f"{A_SNO}/muestreo/").status_code, 403)

    def test_la_muestra_no_se_cambia_ni_en_la_base(self):
        from django.db.utils import DatabaseError
        from libro import muestreo
        from .base import sql_dueno
        with self.ctx(rol="contador"):
            parametros.definir("muestreo.porcentaje", "20", FUENTE_DEC, date(2026, 12, 1))
            parametros.definir("muestreo.criterio", "uniforme", FUENTE_DEC, date(2026, 12, 1))
            m, _ = muestreo.elegir(date(2026, 12, 3))
        for sql in ("UPDATE muestra SET elegidas = 0 WHERE id=%s", "DELETE FROM muestra_poliza WHERE muestra_id=%s",
                    "UPDATE muestra_poliza SET peso = 9 WHERE muestra_id=%s"):
            with self.subTest(sql=sql), self.assertRaises(DatabaseError), transaction.atomic():
                sql_dueno(self.a, sql, [m.id])
