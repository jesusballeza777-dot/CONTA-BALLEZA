"""F06 · Estados financieros (M10 · A50 · B-25 · DEC-36 · RQ-17 · RQ-34).

Aceptación, al centavo y por el camino real (cada póliza con su decisión):
  · MX-01: resultado 15,589.66; activo 51,800.00 = pasivo 6,210.34 + capital 45,589.66; flujo de operación 8,584.00 por
    ambos métodos = Δ efectivo; el traspaso de 1,000.00 a caja chica no aparece.
  · DIC-V4: operación 10,042.00 + financiamiento 50,000.00 = 60,042.00 = Δ efectivo (12,312.00 → 72,354.00);
    activo 95,530.00 = pasivo 64,180.00 + capital 31,350.00.
  · P3: operación 115,050.40, inversión (20,000.00) y efecto cambiario 4,103.20 en renglón aparte.
  · P2: «Costo pendiente · margen provisional» 3,000.00 no se emite; con AJ-01, (15,000.00).
  · Cambiar el rubro de una cuenta mueve la cifra de renglón y no el total.
"""
import re
from datetime import date

from django.db import transaction
from django.db.utils import DatabaseError
from django.test import TestCase, override_settings

from despacho.contexto import contexto_empresa
from despacho.servicios import confirmar_perfil, crear_empresa
from libro import catalogo, estados, parametros
from libro.contabilidad import linea
from libro.escenario_fx import p3
from libro.escenario_p2 import costo, p2
from libro.estados import ErrorEstados
from libro.models import Bitacora, EmisionEstado

from .base import MIC, PER, RCN, SNO, Nucleo, ajustes, cliente, nucleo, sql_dueno
from .test_bancos import BANCO, CAJA, COMISION, mx01_bancos, mx01_completo
from .test_bancos_dicv4 import dicv4
from .test_cartera import _ctx

ENE = "2027-01"
HOY = override_settings(FECHA_OPERATIVA="2027-01-08")           # diciembre de 2026 ya terminó
FEBRERO = override_settings(FECHA_OPERATIVA="2027-02-05")       # enero de 2027 ya terminó
A, B = f"/e/{SNO}/{PER}", f"/e/{MIC}/{PER}"
ACUMULADOS = "304-01-000"


def texto(r):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", r.content.decode()))


def res(c, columna="mes"):
    """{clave del renglón: importe} del estado de resultados."""
    return {r["clave"]: r[columna] for r in c["resultados"]["renglones"]}


def sit(c):
    """{clave del renglón: importe} de la situación financiera, por sección."""
    return {s["clave"]: {r["clave"]: r["importe"] for r in s["renglones"]} for s in c["situacion"]["secciones"]}


def directo(c):
    """{actividad: {concepto: importe}} del flujo directo."""
    return {a["clase"]: {r["concepto"]: r["importe"] for r in a["renglones"]} for a in c["flujo"]["directo"]}


def indirecto(c):
    return [(r["nombre"], r["importe"]) for r in c["flujo"]["indirecto"]]


def cuadres(c):
    return {q["clave"]: q["ok"] for q in c["cuadres"]}


TODO_OK = dict(balanza=True, ecuacion=True, capital=True, metodos=True, efectivo=True)


# ════════════════════════════════════════════════════════════════════════════ MX-01
@ajustes
@HOY
class MX01Estados(Nucleo, TestCase):
    @classmethod
    def setUpTestData(cls):
        mx01_bancos(cls)
        mx01_completo(cls)
        cls.con, cls.aux, cls.soc, cls.fis = (cliente(u) for u in (cls.contador, cls.aux_a, cls.socio, cls.fiscal))

    def calc(self, presentacion="B3", periodo=PER):
        with _ctx(self, "contador", periodo):
            return estados.calcular(periodo, presentacion)

    # ── F06.2 · resultados y situación financiera
    def test_mx01_resultados_al_centavo(self):
        c = self.calc().contenido
        self.assertEqual(res(c), {"INGRESOS": "20689.66", "_COSTO_DE_VENTAS": "20689.66", "GASTOS_GENERALES": "-5100.00",
                                  "_GASTOS_GENERALES": "15589.66", "_RESULTADO": "15589.66"})
        gastos = next(r for r in c["resultados"]["renglones"] if r["clave"] == "GASTOS_GENERALES")
        self.assertEqual([(k["codigo"], k["mes"]) for k in gastos["cuentas"]], [("601-03-000", "-5000.00"), (COMISION, "-100.00")],
                         "cada renglón abre su detalle: gastos de operación (5,000.00) y comisiones bancarias (100.00)")
        self.assertEqual(res(c, "acumulado")["_RESULTADO"], "15589.66")
        self.assertEqual((c["resultados"]["provisional"], c["resultados"]["comparativo_periodo"], c["resultados"]["comparativo_con_datos"]),
                         (False, "2025-12", False))
        self.assertTrue(all(r["comparativo"] is None for r in c["resultados"]["renglones"]), "sin datos ≠ cero (regla 7)")

    def test_mx01_situacion_financiera_cuadra(self):
        e = self.calc()
        c = e.contenido
        self.assertEqual(sit(c), {
            "activo": {"EFECTIVO": "38584.00", "CLIENTES": "12400.00", "IMPUESTOS_POR_RECUPERAR": "816.00"},
            "pasivo": {"PROVEEDORES": "2900.00", "IMPUESTOS_POR_PAGAR": "3310.34"},
            "capital": {"CAPITAL_SOCIAL": "30000.00", "_RESULTADO": "15589.66"}})
        s = c["situacion"]
        self.assertEqual((s["activo"], s["pasivo"], s["capital"], s["pasivo_y_capital"]), ("51800.00", "6210.34", "45589.66", "51800.00"))
        self.assertEqual(cuadres(c), TODO_OK)
        self.assertEqual((e.bloqueos, e.emisible), ([], True))
        self.assertEqual((s["comparativo_con_datos"], s["secciones"][0]["comparativo"]), (False, None))

    # ── F06.3 · flujo directo e indirecto (RQ-34)
    def test_mx01_flujo_por_ambos_metodos_y_traspaso_a_caja_eliminado(self):
        c = self.calc().contenido
        f = c["flujo"]
        self.assertEqual(directo(c), {"operacion": {"Cobros a clientes": "11600.00", "Pagos a proveedores": "-2900.00", "Comisiones bancarias": "-116.00"}})
        self.assertEqual((f["totales_directo"], f["totales_indirecto"]),
                         (dict(operacion="8584.00", inversion="0.00", financiamiento="0.00"),) * 2)
        self.assertEqual(indirecto(c), [("Resultado del periodo", "15589.66"), ("Cuentas por cobrar a clientes", "-12400.00"),
                                        ("Impuestos por recuperar", "-816.00"), ("Proveedores", "2900.00"), ("Impuestos por pagar", "3310.34"),
                                        ("Flujo de operación (indirecto)", "8584.00")])
        self.assertEqual((f["inicial"], f["final"], f["variacion"], f["total"], f["efecto_cambiario"]),
                         ("30000.00", "38584.00", "8584.00", "8584.00", "0.00"))
        self.assertEqual([(p["folio"], p["importe"]) for p in f["internos"]], [("D-04", "1000.00")], "el traspaso a caja chica se elimina y se ve")
        self.assertNotIn("Caja chica", str(f["directo"]) + str(f["indirecto"]))
        self.assertEqual([(p["folio"], p["clase"], p["importe"]) for p in f["por_poliza"]],
                         [("I-01", "operacion", "11600.00"), ("E-01", "operacion", "-2900.00"), ("D-04", "interno", "1000.00"),
                          ("E-02", "operacion", "-116.00")])

    # ── F06.4 · cambios en el capital y notas
    def test_mx01_cambios_en_el_capital_y_notas(self):
        c = self.calc().contenido
        k = c["capital"]
        self.assertEqual([x["nombre"] for x in k["columnas"]], ["Capital social", "Resultados por cerrar"])
        self.assertEqual([(r["nombre"], r["valores"], r["total"]) for r in k["renglones"]], [
            ("Saldo al 30/11/2026", ["30000.00", "0.00"], "30000.00"),
            ("Aportaciones y otros movimientos del capital", ["0.00", "0.00"], "0.00"),
            ("Resultado del periodo", ["0.00", "15589.66"], "15589.66"),
            ("Saldo al 31/12/2026", ["30000.00", "15589.66"], "45589.66")])
        self.assertEqual(k["final"], c["situacion"]["capital"])
        self.assertEqual([n["titulo"] for n in c["notas"]], ["Bases de presentación", "Efectivo y equivalentes"])
        self.assertIn("mapa de rubros v1 (aprobado)", c["notas"][0]["texto"])
        self.assertIn("Caja chica 1,000.00; Banco MXN 1 37,584.00", c["notas"][1]["texto"])

    def test_cierre_del_ejercicio_traspasa_el_resultado_sin_cambiar_el_del_periodo(self):
        """La póliza de cierre (F07) mueve el resultado a capital: el estado de resultados del mes no cambia y todo sigue cuadrando."""
        sin_cierre = self.calc(periodo=ENE).contenido
        self.assertEqual((sit(sin_cierre)["capital"], sin_cierre["resultados"]["mes"]),
                         ({"CAPITAL_SOCIAL": "30000.00", "_ANTERIORES": "15589.66", "_RESULTADO": "0.00"}, "0.00"),
                         "en enero, sin póliza de cierre, el resultado de 2026 se ve «por cerrar»: no se pierde ni se mezcla con el de 2027")
        with _ctx(self, "contador"):
            self.val(self.pol([linea("401-01-000", debe="20689.66"), linea("601-03-000", haber="5000.00"), linea(COMISION, haber="100.00"),
                               linea(ACUMULADOS, haber="15589.66")], tipo="cierre", fecha=date(2026, 12, 31), concepto="Cierre del ejercicio 2026"),
                     periodo=PER)
        c = self.calc().contenido
        self.assertEqual((res(c)["_RESULTADO"], res(c, "acumulado")["_RESULTADO"]), ("15589.66", "15589.66"))
        self.assertEqual(sit(c)["capital"], {"CAPITAL_SOCIAL": "30000.00", "RESULTADOS_ACUMULADOS": "15589.66", "_RESULTADO": "0.00"})
        self.assertEqual((c["situacion"]["capital"], c["flujo"]["totales_indirecto"]["operacion"], cuadres(c)), ("45589.66", "8584.00", TODO_OK))
        k = c["capital"]
        self.assertEqual([x["nombre"] for x in k["columnas"]], ["Capital social", "Utilidades acumuladas", "Resultados por cerrar"])
        self.assertEqual([(r["nombre"], r["valores"], r["total"]) for r in k["renglones"]][2:], [
            ("Resultado del periodo", ["0.00", "0.00", "15589.66"], "15589.66"),
            ("Traspaso por cierre del ejercicio", ["0.00", "15589.66", "-15589.66"], "0.00"),
            ("Saldo al 31/12/2026", ["30000.00", "15589.66", "0.00"], "45589.66")])
        enero = self.calc(periodo=ENE).contenido
        self.assertEqual(sit(enero)["capital"], {"CAPITAL_SOCIAL": "30000.00", "RESULTADOS_ACUMULADOS": "15589.66", "_RESULTADO": "0.00"})
        self.assertEqual(cuadres(enero), TODO_OK)

    # ── F06.1 · mapa de rubros versionado
    def test_cambiar_el_rubro_mueve_la_cifra_de_renglon_y_no_el_total(self):
        antes = self.calc()
        with _ctx(self, "contador"):
            v = catalogo.asignar_rubro(COMISION, "RESULTADO_FINANCIERO", "N_RESULTADO_FINANCIERO", "Las comisiones bancarias van al RIF")
        e = self.calc()
        self.assertEqual((v.version, v.estado), (2, "borrador"))
        # Auditoría F05–F06 · rige el mapa aprobado: el borrador se avisa, pero no mueve las cifras ni impide emitir.
        self.assertEqual((e.hash, e.mapa.version, e.bloqueos), (antes.hash, 1, []))
        self.assertEqual(len(e.avisos), 1)
        self.assertIn("borrador del mapa de rubros (v2)", e.avisos[0])
        with _ctx(self, "contador"):
            catalogo.aprobar_mapa()
        e = self.calc()
        c = e.contenido
        self.assertEqual(res(c), {"INGRESOS": "20689.66", "_COSTO_DE_VENTAS": "20689.66", "GASTOS_GENERALES": "-5000.00",
                                  "_GASTOS_GENERALES": "15689.66", "RESULTADO_FINANCIERO": "-100.00", "_RESULTADO": "15589.66"})
        self.assertEqual((c["situacion"]["activo"], c["situacion"]["capital"], cuadres(c)), ("51800.00", "45589.66", TODO_OK))
        self.assertNotEqual(e.hash, antes.hash)
        self.assertEqual(e.huella_libro, antes.huella_libro, "el libro no cambió: sólo la presentación")
        self.assertEqual((e.bloqueos, e.avisos), ([], []))
        with _ctx(self, "contador"):
            em, nueva = estados.emitir(PER, e.hash)
            self.assertEqual((em.version, nueva, em.mapa_version_id), (1, True, 2))

    def test_cuenta_relevante_sin_rubro_bloquea_la_emision(self):
        with _ctx(self, "contador"):
            k = catalogo.crear_cuenta(codigo="650", nombre="Otros gastos por clasificar", tipo="resultados", naturaleza="deudora",
                                      agrupador_sat="613", clase_flujo="operacion")
            self.assertTrue(k.pendiente_mapeo)
            self.val(self.pol([linea(k.codigo, debe="250.00"), linea(BANCO, haber="250.00")], fecha=date(2026, 12, 20)), periodo=PER)
        e = self.calc()
        c = e.contenido
        self.assertEqual((res(c)["_SIN_RUBRO"], res(c)["_RESULTADO"]), ("-250.00", "15339.66"), "se ve en su renglón y el total sigue cuadrando")
        fila = next(r for r in c["resultados"]["renglones"] if r["clave"] == "_SIN_RUBRO")
        self.assertEqual(fila["nombre"], "Sin rubro (pendiente de mapeo)")
        self.assertEqual(cuadres(c), TODO_OK)
        self.assertEqual([k for k, _ in e.bloqueos], ["EST-RUBRO"])
        self.assertIn(f"1 cuenta(s) con saldo o movimientos sin rubro en esta presentación ({k.codigo} Otros gastos por clasificar). No se emite.",
                      e.bloqueos[0][1])
        with _ctx(self, "contador"):
            with self.assertRaises(ErrorEstados) as cm:
                estados.emitir(PER, e.hash)
            self.assertEqual(cm.exception.codigo, "EST-RUBRO")
            self.assertEqual(Bitacora.objects.filter(evento="ESTADOS_NO_EMITIDOS").latest("id").detalle["codigo"], "EST-RUBRO")
            # un rubro de otro estado financiero tampoco sirve: una cuenta de gasto no vive en la situación financiera
            catalogo.asignar_rubro(k.codigo, "CLIENTES", "N_CLIENTES", "Rubro equivocado a propósito")
            catalogo.aprobar_mapa()
            self.assertEqual([x for x, _ in estados.calcular(PER).bloqueos], ["EST-RUBRO"])
            catalogo.asignar_rubro(k.codigo, "GASTOS_GENERALES", "N_GASTOS_GENERALES", "Rubro correcto")
            catalogo.aprobar_mapa()
            e = estados.calcular(PER)
            self.assertEqual((e.bloqueos, res(e.contenido)["GASTOS_GENERALES"]), ([], "-5350.00"))

    def test_flujo_distinto_de_la_variacion_del_efectivo_no_se_emite(self):
        """La caja chica es efectivo. Si el mapa la saca del rubro de efectivo, el flujo ya no explica la variación: «revisar clases»."""
        with _ctx(self, "contador"):
            catalogo.asignar_rubro(CAJA, "PAGOS_ANTICIPADOS", "N_PAGOS_ANTICIPADOS", "Prueba: la caja fuera del efectivo")
            catalogo.aprobar_mapa()
        e = self.calc()
        f = e.contenido["flujo"]
        self.assertEqual((f["total"], f["variacion"], f["final"]), ("8584.00", "7584.00", "37584.00"))
        self.assertEqual(cuadres(e.contenido), dict(TODO_OK, efectivo=False))
        self.assertEqual(e.bloqueos, [("EST-FLUJO", "El flujo (8,584.00) ≠ variación del efectivo y equivalentes (7,584.00): no se emite; el contador "
                                                    f"corrige la clase de flujo de la cuenta en Cuentas. Cuentas donde la clase de flujo y el rubro no coinciden: {CAJA}.")])
        with _ctx(self, "contador"), self.assertRaises(ErrorEstados) as cm:
            estados.emitir(PER, e.hash)
        self.assertEqual(cm.exception.codigo, "EST-FLUJO")

    def test_periodo_sin_terminar_o_sin_datos_no_se_emite(self):
        with override_settings(FECHA_OPERATIVA="2026-12-20"):
            e = self.calc()
            self.assertEqual(e.bloqueos, [("EST-PERIODO", "Diciembre 2026 no ha terminado: los estados se emiten al cierre del mes.")])
        for dia, bloqueado in (("2026-12-31", True), ("2027-01-01", False)):       # el 31 aún se procesa al día siguiente (D+1)
            with override_settings(FECHA_OPERATIVA=dia):
                self.assertEqual([k for k, _ in self.calc().bloqueos], ["EST-PERIODO"] if bloqueado else [], dia)
        with _ctx(self, "contador", PER, self.b):
            e = estados.calcular(PER)
            self.assertEqual(e.bloqueos[0], ("EST-VACIO", "Sin datos: no hay pólizas publicadas hasta diciembre 2026."))
            self.assertEqual((e.contenido["situacion"]["activo"], e.contenido["resultados"]["mes"]), ("0.00", "0.00"))

    # ── DEC-36 · doble presentación NIF B-3
    def test_doble_presentacion_nif_b3_segun_parametros(self):
        with _ctx(self, "contador"):
            self.assertEqual([estados.presentaciones_permitidas(p) for p in (PER, ENE, "2028-01")], [["B3"], ["B3", "B3_2028"], ["B3_2028"]])
            p = parametros.vigente("nif_b3_2028.obligatoria_desde", date(2027, 1, 31))
            self.assertEqual((p.valor, "DEC-36" in p.fuente), ("2028", True))
        nueva = self.calc("B3_2028")
        c = nueva.contenido
        self.assertEqual([k for k, _ in nueva.bloqueos], ["EST-PRES"])
        self.assertEqual(nueva.bloqueos[0][1], "La presentación «Nueva NIF B-3 (2028)» no se puede usar en el ejercicio 2026 (DEC-36).")
        self.assertEqual(res(c), {"N_INGRESOS": "20689.66", "_COSTO_DE_VENTAS": "20689.66", "N_GASTOS_GENERALES": "-5100.00",
                                  "_GASTOS_GENERALES": "15589.66", "_RESULTADO": "15589.66"})
        self.assertEqual((c["situacion"]["activo"], c["flujo"]["totales_directo"]["operacion"], cuadres(c)), ("51800.00", "8584.00", TODO_OK))
        self.assertIn("El mapa de la nueva NIF B-3 es preliminar", c["notas"][0]["texto"])
        self.assertNotEqual(nueva.hash, self.calc().hash)
        with self.assertRaises(ErrorEstados) as cm, _ctx(self, "contador"):
            estados.calcular(PER, "B4")
        self.assertEqual(cm.exception.codigo, "EST-PRES")

    # ── F06.5 · emisión congelada con huella, mapa y aprobador; v2 con tabla de diferencias
    def test_emision_congelada_idempotente_y_v2_con_diferencias(self):
        e = self.calc()
        for rol in ("auxiliar", "socio", "fiscalista"):
            with _ctx(self, rol), self.assertRaises(ErrorEstados) as cm:
                estados.emitir(PER, e.hash)
            self.assertEqual((cm.exception.codigo, cm.exception.mensaje), ("EST-1", "Los estados financieros los aprueba y emite el contador."))
        with _ctx(self, "contador"):
            self.assertEqual(estados.marca(e)["texto"], "Borrador")
            with self.assertRaises(ErrorEstados) as cm:
                estados.emitir(PER, "0" * 64)
            self.assertEqual(cm.exception.codigo, "EST-HUELLA")
            self.assertEqual(EmisionEstado.objects.count(), 0)
            v1, nueva = estados.emitir(PER, e.hash, nota="Revisé presentación y notas.")
            self.assertEqual((v1.version, nueva, v1.estado, v1.hash, v1.huella_libro, v1.mapa_version_id, v1.aprobado_por, v1.presentacion,
                              v1.diferencias, v1.nota, v1.sustituye_id),
                             (1, True, "emitido", e.hash, e.huella_libro, 1, "contador", "B3", [], "Revisé presentación y notas.", None))
            self.assertEqual(v1.contenido, e.contenido, "la copia congelada es lo que el contador vio")
            b = Bitacora.objects.filter(evento="ESTADOS_EMITIDOS").latest("id")
            self.assertEqual((b.usuario, b.rol, b.detalle["version"], b.detalle["hash"], b.detalle["mapa_version"], b.detalle["resultado"],
                              b.detalle["activo"]), ("contador", "contador", 1, e.hash, 1, "15589.66", "51800.00"))
            # idempotencia: aprobar otra vez los mismos estados no crea otra versión
            otra, nueva = estados.emitir(PER, e.hash)
            self.assertEqual((otra.pk, nueva, EmisionEstado.objects.count(), Bitacora.objects.filter(evento="ESTADOS_EMITIDOS").count()),
                             (v1.pk, False, 1, 1))
            self.assertEqual(estados.marca(estados.calcular(PER))["texto"], "Emitido v1")
            # el libro cambia después (una póliza más de diciembre): el visor lo dice y la v1 sigue intacta
            self.val(self.pol([linea(COMISION, debe="50.00"), linea(BANCO, haber="50.00")], fecha=date(2026, 12, 30), concepto="Comisión omitida"),
                     periodo=PER)
            e2 = estados.calcular(PER)
            m = estados.marca(e2)
            self.assertEqual((m["texto"], m["difiere"], m["causa"]), ("Borrador · difiere de lo emitido v1", True, "el libro cambió después de la emisión"))
            self.assertEqual(EmisionEstado.objects.get(pk=v1.pk).contenido["resultados"]["mes"], "15589.66")
            with self.assertRaises(ErrorEstados) as cm:
                estados.emitir(PER, e2.hash)
            self.assertEqual((cm.exception.codigo, cm.exception.mensaje),
                             ("EST-MOTIVO", "Ya existe la emisión v1: di por qué se sustituye (reapertura, corrección, cambio de mapa)."))
            v2, nueva = estados.emitir(PER, e2.hash, motivo="Reapertura: faltaba una comisión de diciembre")
            v1 = EmisionEstado.objects.get(pk=v1.pk)
            self.assertEqual((v2.version, nueva, v2.sustituye_id, v2.motivo, v1.estado, v1.sustituido_en is not None),
                             (2, True, v1.pk, "Reapertura: faltaba una comisión de diciembre", "sustituido", True))
            self.assertEqual({(d["estado"], d["renglon"]): (d["antes"], d["ahora"], d["diferencia"]) for d in v2.diferencias}, {
                ("Resultados", "Gastos generales"): ("-5100.00", "-5150.00", "-50.00"),
                ("Resultados", "Utilidad de operación"): ("15589.66", "15539.66", "-50.00"),
                ("Resultados", "Resultado del periodo (antes de impuestos a la utilidad)"): ("15589.66", "15539.66", "-50.00"),
                ("Situación financiera", "Efectivo y equivalentes de efectivo"): ("38584.00", "38534.00", "-50.00"),
                ("Situación financiera", "Total activo"): ("51800.00", "51750.00", "-50.00"),
                ("Situación financiera", "Resultado del ejercicio"): ("15589.66", "15539.66", "-50.00"),
                ("Situación financiera", "Total capital contable"): ("45589.66", "45539.66", "-50.00"),
                ("Flujo de efectivo", "Operación"): ("8584.00", "8534.00", "-50.00"),
                ("Flujo de efectivo", "Variación del efectivo"): ("8584.00", "8534.00", "-50.00"),
                ("Cambios en el capital", "Capital al final"): ("45589.66", "45539.66", "-50.00")})
            self.assertEqual([(x.version, x.estado) for x in estados.emisiones(PER)], [(2, "emitido"), (1, "sustituido")])
            self.assertEqual((estados.vigente(PER).pk, estados.marca(estados.calcular(PER))["texto"]), (v2.pk, "Emitido v2"))
            self.assertEqual(Bitacora.objects.filter(evento="ESTADOS_EMITIDOS").latest("id").detalle["sustituye"], 1)

    def test_la_base_congela_la_emision(self):
        with _ctx(self, "contador"):
            v1, _ = estados.emitir(PER, estados.calcular(PER).hash)
        for sql, mensaje in (
                ("UPDATE @.emision_estado SET hash = repeat('a', 64)", "está congelada"),
                ("UPDATE @.emision_estado SET contenido = '{}'::jsonb", "está congelada"),
                ("UPDATE @.emision_estado SET aprobado_por = 'otro'", "está congelada"),
                ("DELETE FROM @.emision_estado", "no se borra"),
                ("TRUNCATE @.emision_estado", ""),
                ("INSERT INTO @.emision_estado (periodo, version, presentacion, mapa_version, hash, huella_libro, contenido, motivo, aprobado_por, sustituye_id) "
                 f"VALUES ('{PER}', 3, 'B3', 1, repeat('a', 64), repeat('b', 64), '{{}}', 'x', 'x', {v1.pk})", "debe ser la v2"),
                ("INSERT INTO @.emision_estado (periodo, version, presentacion, mapa_version, hash, huella_libro, contenido, motivo, aprobado_por, sustituye_id) "
                 f"VALUES ('{PER}', 2, 'B3', 1, repeat('a', 64), repeat('b', 64), '{{}}', 'x', 'x', {v1.pk})", "debe quedar sustituida antes"),
                ("INSERT INTO @.emision_estado (periodo, version, presentacion, mapa_version, hash, huella_libro, contenido, aprobado_por) "
                 "VALUES ('2026-11', 1, 'B3', 1, 'corta', repeat('b', 64), '{}', 'x')", "emision_estado_hash_check")):
            with self.assertRaises(DatabaseError) as cm, transaction.atomic():
                sql_dueno(self.a, sql)
            self.assertIn(mensaje, str(cm.exception), sql)
        # Auditoría F05–F06 · una emisión no queda «sustituida» sin la versión que la sustituye…
        with self.assertRaises(DatabaseError) as cm, transaction.atomic():
            sql_dueno(self.a, "UPDATE @.emision_estado SET estado = 'sustituido', sustituido_en = now()")
            sql_dueno(self.a, "SET CONSTRAINTS ALL IMMEDIATE")
        self.assertIn("no puede quedar sustituida sin la versión que la sustituye", str(cm.exception))
        # …y una sustituida de verdad tampoco vuelve a ser la vigente
        with _ctx(self, "contador"):
            self.val(self.pol([linea(COMISION, debe="50.00"), linea(BANCO, haber="50.00")], fecha=date(2026, 12, 30)), periodo=PER)
            v2, _ = estados.emitir(PER, estados.calcular(PER).hash, motivo="Comisión omitida")
        self.assertEqual(v2.version, 2)
        with self.assertRaises(DatabaseError) as cm, transaction.atomic():
            sql_dueno(self.a, f"UPDATE @.emision_estado SET estado = 'emitido', sustituido_en = NULL WHERE id = {v1.pk}")
        self.assertIn("está congelada", str(cm.exception))

    def test_aislamiento_por_empresa(self):
        with _ctx(self, "contador"):
            v1, _ = estados.emitir(PER, estados.calcular(PER).hash)
        with _ctx(self, "contador", PER, self.b):
            self.assertEqual((EmisionEstado.objects.count(), estados.vigente(PER), estados.emisiones()), (0, None, []), "DEC-19")
        self.assertEqual(self.con.get(f"{B}/estados/emision/{v1.pk}/").status_code, 404)
        self.assertNotIn("15,589.66", texto(self.con.get(f"{B}/estados/")))

    # ── B-25 · visor
    def test_visor_borrador_emitir_y_copia_congelada(self):
        r = self.con.get(f"{A}/estados/")
        t = texto(r)
        self.assertContains(r, '<span class="st rev" id="marca">Borrador</span>', html=True)
        for cifra in ("Ventas netas", "20,689.66", "(5,100.00)", "15,589.66", "38,584.00", "12,400.00", "816.00", "51,800.00", "2,900.00",
                      "3,310.34", "6,210.34", "45,589.66", "Cobros a clientes", "11,600.00", "(2,900.00)", "(116.00)", "8,584.00",
                      "Flujo de operación (indirecto)", "(12,400.00)", "Traspasos entre cuentas de efectivo, eliminados del flujo: D-04 1,000.00",
                      "sin datos", "Sin emisiones: los estados de este periodo son un borrador.", "Aprobar y emitir v1", "Ver mapa de rubros",
                      "El contador revisa presentación y notas antes de aprobar."):
            self.assertIn(cifra, t)
        self.assertContains(r, f'href="{A}/auxiliares/?cuenta={COMISION}"')          # cada renglón abre su detalle
        self.assertContains(r, f'href="{A}/cuentas/"')
        self.assertRegex(r.content.decode(), rf'href="{A}/polizas/\d+/">I-01</a>')
        self.assertContains(r, f'<a href="{A}/estados/" class="on">Estados</a>', html=True)
        self.assertNotIn("No se pueden emitir todavía", t)
        huella = re.search(r'name="huella" value="([0-9a-f]{64})"', r.content.decode()).group(1)
        # el auxiliar ve los estados, pero no el botón; si fuerza el envío, el servicio lo rechaza
        r = self.aux.get(f"{A}/estados/")
        self.assertNotContains(r, "Aprobar y emitir")
        self.assertContains(r, "Los estados los aprueba y emite el contador.")
        self.assertContains(self.aux.post(f"{A}/estados/emitir/", {"huella": huella}, follow=True), "EST-1 · Los estados financieros los aprueba y emite el contador.")
        self.assertContains(self.con.post(f"{A}/estados/emitir/", {"huella": "f" * 64}, follow=True), "EST-HUELLA")
        with _ctx(self):
            self.assertEqual(EmisionEstado.objects.count(), 0)
        r = self.con.post(f"{A}/estados/emitir/", {"huella": huella, "presentacion": "B3", "nota": "Sin salvedades."}, follow=True)
        with _ctx(self):
            em = EmisionEstado.objects.get()
        self.assertEqual(r.redirect_chain[-1][0], f"{A}/estados/emision/{em.pk}/")
        t = texto(r)
        for dato in ("Estados de diciembre 2026 emitidos: v1", "Emitido v1", "Copia congelada.", huella, "v1 · NIF B-3 vigente", "contador ·",
                     "Sin salvedades.", "15,589.66", "51,800.00"):
            self.assertIn(dato, t)
        self.assertNotIn("Aprobar y emitir", t)
        r = self.con.get(f"{A}/estados/")
        self.assertContains(r, '<span class="st ok" id="marca">Emitido v1</span>', html=True)
        self.assertContains(r, "Ya están emitidos como v1.")
        self.assertNotContains(r, 'name="huella"')
        self.assertContains(self.con.post(f"{A}/estados/emitir/", {"huella": huella}, follow=True), "Sin cambios: los estados ya estaban emitidos como v1.")
        # el libro cambia: el visor marca la diferencia y pide motivo para la v2
        with _ctx(self, "contador"):
            self.val(self.pol([linea(COMISION, debe="50.00"), linea(BANCO, haber="50.00")], fecha=date(2026, 12, 30)), periodo=PER)
        r = self.con.get(f"{A}/estados/")
        t = texto(r)
        for dato in ("Borrador · difiere de lo emitido v1", "Lo que ves ya no es lo emitido.", "el libro cambió después de la emisión",
                     "Gastos generales (5,100.00) (5,150.00) (50.00)", "Aprobar y emitir v2", "Motivo de la sustitución de la v1"):
            self.assertIn(dato, t)
        huella2 = re.search(r'name="huella" value="([0-9a-f]{64})"', r.content.decode()).group(1)
        self.assertContains(self.con.post(f"{A}/estados/emitir/", {"huella": huella2}, follow=True), "EST-MOTIVO")
        r = self.con.post(f"{A}/estados/emitir/", {"huella": huella2, "motivo": "Faltaba una comisión"}, follow=True)
        t = texto(r)
        for dato in ("emitidos: v2", "Sustituye a la v1 con 10 diferencia(s).", "Diferencias contra la v1", "Faltaba una comisión",
                     "Total activo 51,800.00 51,750.00 (50.00)"):
            self.assertIn(dato, t)
        self.assertRedirects(self.con.get(f"/e/{SNO}/{ENE}/estados/emision/{em.pk}/"), f"{A}/estados/emision/{em.pk}/")
        r = self.con.get(f"{A}/estados/emision/{em.pk}/")
        self.assertContains(r, "Sustituido · v1")
        self.assertIn("15,589.66", texto(r), "la v1 sigue viéndose como se aprobó")
        # la presentación 2028 se puede mirar, pero en 2026 no se emite
        r = self.con.get(f"{A}/estados/?presentacion=B3_2028")
        self.assertContains(r, "EST-PRES")
        self.assertContains(r, "Operación · Ingresos")


# ════════════════════════════════════════════════════════════════════════════ Diciembre V4
@ajustes
@HOY
class DicV4Estados(Nucleo, TestCase):
    @classmethod
    def setUpTestData(cls):
        dicv4(cls)

    def test_dicv4_estados_al_centavo(self):
        with _ctx(self, "contador", PER, self.b):
            e = estados.calcular(PER)
            c, f = e.contenido, e.contenido["flujo"]
            self.assertEqual((res(c)["INGRESOS"], res(c)["GASTOS_GENERALES"], c["resultados"]["mes"], c["resultados"]["acumulado"]),
                             ("29500.00", "-17850.00", "11650.00", "11350.00"))
            self.assertEqual(sit(c), {
                "activo": {"EFECTIVO": "72354.00", "CLIENTES": "17200.00", "IMPUESTOS_POR_RECUPERAR": "5976.00"},
                "pasivo": {"PROVEEDORES": "4760.00", "OTRAS_CUENTAS_POR_PAGAR": "1500.00", "PRESTAMOS": "50000.00", "IMPUESTOS_POR_PAGAR": "7920.00"},
                "capital": {"CAPITAL_SOCIAL": "20000.00", "_RESULTADO": "11350.00"}})
            s = c["situacion"]
            self.assertEqual((s["activo"], s["pasivo"], s["capital"]), ("95530.00", "64180.00", "31350.00"))
            self.assertEqual((f["totales_directo"], f["totales_indirecto"]),
                             (dict(operacion="10042.00", inversion="0.00", financiamiento="50000.00"),) * 2)
            self.assertEqual((f["inicial"], f["final"], f["variacion"], f["total"]), ("12312.00", "72354.00", "60042.00", "60042.00"))
            self.assertEqual(directo(c)["financiamiento"], {"Préstamos recibidos": "50000.00"})
            self.assertEqual(directo(c)["operacion"]["Cobros a clientes"], "17020.00")
            self.assertEqual(directo(c)["operacion"]["Anticipos recibidos de clientes"], "11600.00")
            self.assertEqual(sorted((p["folio"], p["importe"]) for p in f["internos"]), [("D-10", "3000.00"), ("D-17", "698.00"), ("E-03", "5000.00")],
                             "traspaso entre bancos y fondeo de caja: internos, eliminados")
            self.assertEqual(indirecto(c)[-2:], [("Préstamos", "50000.00"), ("Flujo de financiamiento (indirecto)", "50000.00")])
            k = c["capital"]["renglones"]
            self.assertEqual((k[0]["valores"], k[-1]["valores"], k[-1]["total"]), (["20000.00", "-300.00"], ["20000.00", "11350.00"], "31350.00"))
            self.assertEqual((cuadres(c), e.bloqueos), (TODO_OK, []))
            em, nueva = estados.emitir(PER, e.hash)
            self.assertEqual((em.version, nueva, em.aprobado_por), (1, True, "contador"))
        with _ctx(self, "contador"):
            self.assertEqual(EmisionEstado.objects.count(), 0, "DEC-19: la otra empresa no ve la emisión")


# ════════════════════════════════════════════════════════════════════════════ P3 · dólares
@ajustes
@FEBRERO
class P3Estados(Nucleo, TestCase):
    @classmethod
    def setUpTestData(cls):
        nucleo(cls)
        cls.k = p3(cls.a, cls.contador, cls.aux_a, cls.fiscal, hasta="valuacion")

    def test_p3_flujo_con_efecto_cambiario_en_renglon_aparte(self):
        with _ctx(self, "contador", ENE):
            e = estados.calcular(ENE)
            c, f = e.contenido, e.contenido["flujo"]
            self.assertEqual((f["totales_directo"], f["totales_indirecto"]),
                             (dict(operacion="115050.40", inversion="-20000.00", financiamiento="0.00"),) * 2)
            self.assertEqual((f["efecto_cambiario"], f["inicial"], f["final"], f["variacion"], f["total"]),
                             ("4103.20", "285000.00", "384153.60", "99153.60", "99153.60"))
            self.assertEqual(directo(c), {"operacion": {"Pagos anticipados": "-24081.60", "Impuestos pagados": "-3200.00", "Cobros a clientes": "142332.00"},
                                          "inversion": {"Adquisición de propiedades y equipo": "-20000.00"}})
            self.assertIn(("Menos: efecto por cambios en el valor del efectivo (se presenta aparte)", "-4103.20"), indirecto(c))
            self.assertIn(("Depreciación y amortización (no requirió efectivo)", "416.67"), indirecto(c))
            self.assertEqual([p["clase"] for p in f["por_poliza"] if p["folio"] == "E-02"], ["mixta"], "equipo (inversión) y su IVA (operación)")
            self.assertEqual([p["importe"] for p in f["por_poliza"] if p["clase"] == "cambiario"], ["4103.20"])
            self.assertEqual((c["resultados"]["mes"], res(c)["RESULTADO_FINANCIERO"]), ("204974.53", "8946.20"))
            s = c["situacion"]
            self.assertEqual((s["activo"], s["pasivo"], s["capital"]), ("533328.53", "43354.00", "489974.53"))
            # comparativo: cierre del ejercicio anterior (sólo la apertura) y, en resultados, «sin datos» de enero de 2026
            self.assertEqual((s["comparativo_fecha"], s["comparativo_con_datos"], [x["comparativo"] for x in s["secciones"]]),
                             ("2026-12-31", True, ["285000.00", "0.00", "285000.00"]))
            self.assertEqual((c["resultados"]["comparativo_periodo"], c["resultados"]["comparativo_con_datos"]), ("2026-01", False))
            self.assertEqual([n["titulo"] for n in c["notas"]], ["Bases de presentación", "Efectivo y equivalentes", "Efecto cambiario"])
            self.assertIn("Banco USD 166,521.60 (USD 9,408.00)", c["notas"][1]["texto"])
            self.assertEqual((cuadres(c), e.bloqueos), (TODO_OK, []))
            # adopción anticipada de la nueva NIF B-3 en 2027: se puede emitir con cualquiera de las dos presentaciones
            n = estados.calcular(ENE, "B3_2028")
            self.assertEqual((n.bloqueos, n.contenido["flujo"]["totales_directo"], n.contenido["resultados"]["mes"]),
                             ([], f["totales_directo"], "204974.53"))
            v1, _ = estados.emitir(ENE, n.hash, "B3_2028")
            self.assertEqual((v1.presentacion, estados.marca(n)["texto"]), ("B3_2028", "Emitido v1"))
            m = estados.marca(e)
            self.assertEqual((m["difiere"], m["causa"], m["diferencias"]), (True, "se emitió con la presentación «Nueva NIF B-3 (2028)»", []))


# ════════════════════════════════════════════════════════════════════════════ P2 · costo pendiente
@ajustes
@FEBRERO
class P2Estados(Nucleo, TestCase):
    @classmethod
    def setUpTestData(cls):
        nucleo(cls)
        cls.c = crear_empresa(rfc=RCN, razon_social="Refacciones del Centro Norte", regimen="601", vigente_desde=date(2026, 1, 1),
                              creada_por=cls.socio, contador=cls.contador, auxiliares=[cls.aux_a], fiscalista=cls.fiscal,
                              sucursales=(("A", "Sucursal A · Centro"), ("B", "Sucursal B · Mostrador")))
        confirmar_perfil(cls.c, cls.contador)
        with contexto_empresa(cls.c, cls.contador, "contador", ENE):
            catalogo.aplicar_plantilla("base")
            catalogo.aprobar_mapa()
        cls.k = p2(cls.c, cls.contador, cls.aux_a, hasta="enero")
        cls.con = cliente(cls.contador)

    def en(self):
        return contexto_empresa(self.c, self.contador, "contador", ENE)

    def test_p2_costo_pendiente_margen_provisional_no_se_emite(self):
        with self.en():
            e = estados.calcular(ENE)
            c = e.contenido
            self.assertEqual((c["resultados"]["provisional"], c["resultados"]["mes"], res(c)["_COSTO_DE_VENTAS"]), (True, "3000.00", "23000.00"))
            self.assertEqual(sit(c)["activo"]["INVENTARIOS"], "30000.00")
            self.assertEqual(e.bloqueos, [("EST-COSTO", "Costo pendiente · margen provisional: hay inventario y ventas sin costo de ventas registrado (enero 2027). "
                                                        "No se emite hasta que el contador registre el costo con el reporte de almacén.")])
            self.assertIn("Costo pendiente · margen provisional", [n["titulo"] for n in c["notas"]])
            self.assertEqual(cuadres(c), TODO_OK)
            with self.assertRaises(ErrorEstados) as cm:
                estados.emitir(ENE, e.hash)
            self.assertEqual((cm.exception.codigo, EmisionEstado.objects.count()), ("EST-COSTO", 0))
        r = self.con.get(f"/e/{RCN}/{ENE}/estados/")
        self.assertContains(r, '<span class="st blq" id="provisional">Costo pendiente · margen provisional</span>', html=True)
        self.assertContains(r, "EST-COSTO")
        self.assertRegex(r.content.decode(), r"<button class=\"p\" disabled>Aprobar y emitir v1</button>")
        # AJ-01: el contador registra el costo con el reporte de almacén → (15,000.00), ya sin marca, y se emite
        costo(self.k)
        with self.en():
            e = estados.calcular(ENE)
            c = e.contenido
            self.assertEqual((c["resultados"]["provisional"], res(c)["COSTO_DE_VENTAS"], res(c)["_COSTO_DE_VENTAS"], c["resultados"]["mes"]),
                             (False, "-18000.00", "5000.00", "-15000.00"))
            self.assertEqual((sit(c)["activo"]["INVENTARIOS"], sit(c)["capital"]["_RESULTADO"], c["flujo"]["totales_directo"]["operacion"],
                              c["flujo"]["totales_indirecto"]["operacion"], c["flujo"]["variacion"]),
                             ("12000.00", "-15000.00", "-33633.33", "-33633.33", "-33633.33"))
            self.assertEqual((cuadres(c), e.bloqueos), (TODO_OK, []))
            v1, nueva = estados.emitir(ENE, e.hash)
            self.assertEqual((v1.version, nueva, v1.contenido["resultados"]["mes"]), (1, True, "-15000.00"))
        self.assertIn("(15,000.00)", texto(self.con.get(f"/e/{RCN}/{ENE}/estados/emision/{v1.pk}/")))
