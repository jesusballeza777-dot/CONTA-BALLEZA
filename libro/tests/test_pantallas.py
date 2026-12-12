"""F01.4–F01.5 · Pantallas: cuentas, terceros, captura manual (B-23), ficha de validación, diario, auxiliares y balanza."""
import html
import json
import re
from datetime import date

from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase

from libro.contabilidad import linea
from libro.models import Bitacora, Cuenta, Poliza, Tercero

from .base import BANCO, CAPITAL, MIC, PER, RCN, RENTA, SNO, Nucleo, ajustes, cliente, escenario, nucleo

A, B = f"/e/{SNO}/{PER}", f"/e/{MIC}/{PER}"


def oculto(r, nombre):
    return html.unescape(re.search(rf'name="{nombre}" value="([^"]*)"', r.content.decode()).group(1))


def captura(clave, lineas, tipo="diario", fecha="2026-12-05", concepto="Renta de diciembre", evidencia="Contrato de arrendamiento", **extra):
    n = len(lineas)
    d = {"clave": clave, "tipo": tipo, "fecha": fecha, "concepto": concepto, "evidencia": evidencia,
         "cuenta": [l[0] for l in lineas], "debe": [l[1] for l in lineas], "haber": [l[2] for l in lineas], "concepto_linea": [""] * n,
         "importe_original": [l[3] if len(l) > 3 else "" for l in lineas], "tipo_cambio": [l[4] if len(l) > 4 else "" for l in lineas],
         "tc_fuente": [l[5] if len(l) > 5 else "" for l in lineas]}
    d.update(extra)
    return d


@ajustes
class Pantallas(Nucleo, TestCase):
    @classmethod
    def setUpTestData(cls):
        nucleo(cls)

    def setUp(self):
        cache.clear()
        self.aux, self.con, self.fis = cliente(self.aux_a), cliente(self.contador), cliente(self.fiscal)

    def flujo(self, c, lineas, **kw):
        """Captura → ficha → validar, como lo hace la persona. Devuelve (ficha, respuesta de validar)."""
        clave = oculto(c.get(f"{A}/polizas/nueva/"), "clave")
        ficha = c.post(f"{A}/polizas/nueva/", captura(clave, lineas, **kw))
        return ficha, c.post(f"{A}/polizas/validar/", {"propuesta": oculto(ficha, "propuesta"), "clave": oculto(ficha, "clave"),
                                                        "huella_vista": oculto(ficha, "huella_vista")})

    # ── Captura manual y ficha ──────────────────────────────────────────────────────────────────────
    def test_captura_ficha_y_validacion_individual(self):
        r = self.aux.get(f"{A}/polizas/nueva/")
        self.assertContains(r, "Cargos <b id=\"t_cargos\">0.00</b> · Abonos <b id=\"t_abonos\">0.00</b> · Diferencia <b id=\"t_dif\">0.00</b>")
        for tecla in ("<kbd>Ins</kbd>", "<kbd>F3</kbd>", "<kbd>Alt</kbd>+<kbd>V</kbd>"):
            self.assertContains(r, tecla)
        self.assertContains(r, "libro/captura.js")
        self.assertTrue(oculto(r, "clave").startswith(f"{SNO}|MANUAL|"))
        self.assertNotContains(r, 'value="ajuste"')                         # los tipos reservados no se ofrecen al auxiliar
        ficha, r = self.flujo(self.aux, [("601-02", "12,000.00", ""), ("10201001", "", "12000"), ("", "", "")])
        self.assertContains(ficha, "Validar esta póliza")
        self.assertContains(ficha, "Efecto esperado en balanza")
        self.assertContains(ficha, "601-02-000</span> Renta")
        self.assertNotRegex(ficha.content.decode(), r'id="btn_validar"\s+disabled')
        self.assertEqual(r.status_code, 302)
        with self.ctx():
            p = Poliza.objects.get()
            self.assertEqual((p.folio, p.validado_por, p.concepto, p.evidencia), ("D-01", "aux_a", "Renta de diciembre", "Contrato de arrendamiento"))
            self.assertEqual(p.huella_propuesta, oculto(ficha, "huella_vista"))
        detalle = self.aux.get(r["Location"])
        self.assertContains(detalle, "D-01 · Diario")
        self.assertContains(detalle, "Póliza D-01 publicada.")
        self.assertContains(detalle, "12,000.00")

    def test_doble_envio_de_la_misma_ficha_no_duplica(self):
        ficha, r1 = self.flujo(self.aux, [(RENTA, "500.00", ""), (BANCO, "", "500.00")])
        datos = {"propuesta": oculto(ficha, "propuesta"), "clave": oculto(ficha, "clave"), "huella_vista": oculto(ficha, "huella_vista")}
        r2 = self.aux.post(f"{A}/polizas/validar/", datos, follow=True)
        self.assertEqual(r2.redirect_chain[-1][0], r1["Location"])
        self.assertContains(r2, "ya estaba publicada; 0 efectos")
        with self.ctx():
            self.assertEqual(Poliza.objects.count(), 1)

    def test_rechazos_regresan_con_codigo_cifra_y_accion(self):
        casos = [
            ([(RENTA, "12000.00", ""), (BANCO, "", "11999.99")], {}, "C07 · Cargos 12,000.00 ≠ abonos 11,999.99 (diferencia 0.01)."),
            ([("601-55", "100.00", ""), (BANCO, "", "100.00")], {}, "C06 · La cuenta 601-55 no existe o es acumulativa."),
            ([(RENTA, "100.00", ""), (BANCO, "", "100.00")], {"fecha": "2027-01-02"}, "C04 · La fecha 02/01 no pertenece a diciembre."),
            ([(RENTA, "100.00", ""), (BANCO, "", "100.00")], {"evidencia": ""}, "C12 · Falta la evidencia mínima de la póliza."),
            ([("102-02-001", "1725.00", ""), (CAPITAL, "", "1725.00")], {}, "C08 · Línea en USD sin tipo de cambio o sin fuente."),
            ([(RENTA, "100.00", ""), (BANCO, "", "100.00")], {"tipo": "ajuste"}, "C12 · La póliza de ajuste está reservada al contador."),
        ]
        for lineas, extra, esperado in casos:
            with self.subTest(esperado):
                ficha, r = self.flujo(self.aux, lineas, **extra)
                self.assertEqual(r.status_code, 422)
                self.assertContains(r, esperado, status_code=422)
                self.assertContains(r, "No se escribió nada.", status_code=422)
                self.assertContains(r, 'id="captura"', status_code=422)      # regresa a la captura con lo capturado
                self.assertEqual(oculto(r, "clave"), oculto(ficha, "clave"))
        with self.ctx():
            self.assertEqual(Poliza.objects.count(), 0)
        descuadrada, _ = self.flujo(self.aux, casos[0][0])
        self.assertRegex(descuadrada.content.decode(), r'id="btn_validar"\s+disabled')     # la ficha no deja validar con diferencia
        self.assertContains(descuadrada, "Sólo se valida con diferencia 0.00")

    def test_moneda_extranjera_desde_la_captura(self):
        _, r = self.flujo(self.aux, [("102-02-001", "1725.00", "", "100.00", "17.25", "banco"), (CAPITAL, "", "1725.00")])
        self.assertEqual(r.status_code, 302)
        self.assertContains(self.aux.get(r["Location"]), "USD 100.00 × 17.250000 (banco)")
        # F04FX · «FIX» es el tipo publicado: sin registro en la tabla de tipos de cambio la captura regresa con C08 (RQ-35).
        _, r = self.flujo(self.aux, [("102-02-001", "1725.00", "", "100.00", "17.25", "FIX"), (CAPITAL, "", "1725.00")])
        self.assertContains(r, "no hay tipo contable registrado para el", status_code=422)

    def test_c12_si_la_propuesta_cambia_despues_de_verla(self):
        clave = oculto(self.aux.get(f"{A}/polizas/nueva/"), "clave")
        ficha = self.aux.post(f"{A}/polizas/nueva/", captura(clave, [(RENTA, "100.00", ""), (BANCO, "", "100.00")]))
        p = json.loads(oculto(ficha, "propuesta"))
        p["lineas"][0]["debe"] = p["lineas"][1]["haber"] = "900.00"
        r = self.aux.post(f"{A}/polizas/validar/", {"propuesta": json.dumps(p), "clave": clave, "huella_vista": oculto(ficha, "huella_vista")})
        self.assertContains(r, "C12 · La propuesta cambió desde que la viste. Recarga.", status_code=422)

    def test_c02_clave_de_otra_empresa_desde_el_navegador(self):
        clave_mic = oculto(self.con.get(f"{B}/polizas/nueva/"), "clave")
        self.assertTrue(clave_mic.startswith(f"{MIC}|"))
        ficha = self.con.post(f"{A}/polizas/nueva/", captura(clave_mic, [(RENTA, "100.00", ""), (BANCO, "", "100.00")]))
        r = self.con.post(f"{A}/polizas/validar/", {"propuesta": oculto(ficha, "propuesta"), "clave": clave_mic, "huella_vista": oculto(ficha, "huella_vista")})
        self.assertContains(r, "C02 · La clave pertenece a otra empresa.", status_code=422)

    def test_propuesta_del_navegador_no_puede_traer_efectos_de_cartera(self):
        clave = oculto(self.aux.get(f"{A}/polizas/nueva/"), "clave")
        ficha = self.aux.post(f"{A}/polizas/nueva/", captura(clave, [(self.CXC, "100.00", ""), ("401-01-000", "", "100.00")]))
        p = json.loads(oculto(ficha, "propuesta"))
        p["altas"] = [dict(tipo="CXC", folio="V-1", tercero_id=self.cli_id, cuenta=self.CXC, total="100.00")]
        p["fuente_id"] = 1
        r = self.aux.post(f"{A}/polizas/validar/", {"propuesta": json.dumps(p), "clave": clave, "huella_vista": oculto(ficha, "huella_vista")})
        # La captura manual no da de alta documentos; y desde F03A la subcuenta de un tercero no se mueve sin documento (RQ-19).
        self.assertContains(r, "C10 · La subcuenta 105-01-001 quedaría en 100.00 y sus documentos suman 0.00 (RQ-19).", status_code=422)
        with self.ctx():
            from libro.models import DocumentoCartera
            self.assertEqual((Poliza.objects.count(), DocumentoCartera.objects.count()), (0, 0))
        self.assertEqual(self.aux.post(f"{A}/polizas/validar/", {"propuesta": "{no es json", "clave": clave, "huella_vista": "x"}).status_code, 400)

    def test_editar_regresa_a_la_captura_con_lo_capturado(self):
        clave = oculto(self.aux.get(f"{A}/polizas/nueva/"), "clave")
        ficha = self.aux.post(f"{A}/polizas/nueva/", captura(clave, [(RENTA, "350.10", ""), (BANCO, "", "350.10")]))
        r = self.aux.post(f"{A}/polizas/nueva/", {"accion": "editar", "propuesta": oculto(ficha, "propuesta"), "clave": clave})
        self.assertContains(r, 'name="debe" class="imp" inputmode="decimal" value="350.10"')
        self.assertContains(r, 'value="601-02-000"')
        self.assertEqual(oculto(r, "clave"), clave)

    def test_no_existe_validar_todas_y_sin_permiso_no_se_captura(self):
        """Regla 2 · Una propuesta = una decisión humana."""
        _, r = self.flujo(self.aux, [(RENTA, "100.00", ""), (BANCO, "", "100.00")])
        for url in ("/polizas/", "/polizas/nueva/", r["Location"][len(A):], "/balanza/", "/auxiliares/"):
            r = self.aux.get(A + url)
            self.assertEqual(r.status_code, 200, url)
            self.assertNotIn("validar todas", r.content.decode().lower())
        for c in (self.fis, cliente(self.socio)):
            self.assertEqual(c.get(f"{A}/polizas/nueva/").status_code, 403)
            self.assertEqual(c.post(f"{A}/polizas/validar/", {"propuesta": "{}", "clave": "x", "huella_vista": "x"}).status_code, 403)
            self.assertEqual(c.get(f"{A}/polizas/").status_code, 200)         # consultar sí
            self.assertNotContains(c.get(f"{A}/polizas/"), "Nueva póliza manual")
        self.assertEqual(cliente(self.aux_b).get(f"{A}/polizas/").status_code, 404)     # auxiliar de otra empresa: «no existe»
        with self.ctx(rol="contador"):
            self.assertEqual(Bitacora.objects.filter(evento="PERMISO_DENEGADO").count(), 4)

    # ── Diario, auxiliares y balanza ────────────────────────────────────────────────────────────────
    def test_de_la_balanza_al_auxiliar_y_a_la_poliza(self):
        """B-23 · Balanza nivel 1 → auxiliar → póliza."""
        r = self.aux.get(f"{A}/balanza/")
        self.assertContains(r, "Sin movimientos: no hay pólizas publicadas hasta 2026-12")
        self.assertNotContains(r, "Cuadrada")
        self.flujo(self.aux, [(BANCO, "30000.00", ""), (CAPITAL, "", "30000.00")], tipo="apertura", fecha="2026-11-30",
                   concepto="Apertura", evidencia="Acta constitutiva")
        self.flujo(self.aux, [(RENTA, "12000.00", ""), (BANCO, "", "12000.00")])
        r = self.aux.get(f"{A}/balanza/")
        txt = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", r.content.decode()))
        self.assertIn("102 Bancos 30,000.00 D 0.00 12,000.00 18,000.00 D", txt)
        self.assertIn("301 Capital social 30,000.00 A 0.00 0.00 30,000.00 A", txt)
        self.assertIn("Totales 30,000.00 = 30,000.00 12,000.00 12,000.00 30,000.00 = 30,000.00", txt)
        self.assertContains(r, "✓ Cuadrada")
        self.assertContains(r, f'href="{A}/auxiliares/?cuenta=102-00-000"')
        self.assertContains(self.aux.get(f"{A}/balanza/?nivel=3"), "102-01-001")
        self.assertContains(self.aux.get(f"{A}/balanza/?nivel=9"), "Balanza · nivel 1")
        aux = self.aux.get(f"{A}/auxiliares/?cuenta=102-01-001")
        txt = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", aux.content.decode()))
        self.assertIn("Saldo inicial 30,000.00 D", txt)
        self.assertIn("D-01 Renta de diciembre 12,000.00 18,000.00 D", txt)
        with self.ctx():
            d01 = Poliza.objects.get(folio="D-01").id
        self.assertContains(aux, f'href="{A}/polizas/{d01}/"')
        self.assertContains(self.aux.get(f"{A}/auxiliares/?cuenta=102"), "mayor (incluye sus subcuentas)")
        self.assertContains(self.aux.get(f"{A}/auxiliares/"), "102-01-001")
        self.assertContains(self.aux.get(f"{A}/auxiliares/?cuenta=999"), "no existe en esta empresa")
        diario = self.aux.get(f"{A}/polizas/")
        self.assertContains(diario, "AP-00")
        self.assertContains(diario, "Total · 2 pólizas")
        self.assertContains(self.aux.get(f"{A}/polizas/?tipo=apertura"), "Total · 1 póliza<")
        self.assertContains(self.aux.get(f"{A}/buscar/?q=D-01"), f'{A}/polizas/{d01}/')
        # La otra empresa no ve nada de esto.
        otra = self.con.get(f"{B}/balanza/")
        self.assertContains(otra, "Sin movimientos")
        self.assertContains(self.con.get(f"{B}/polizas/"), "Sin movimientos: no hay pólizas publicadas en 2026-12.")
        self.assertEqual(self.con.get(f"{B}/polizas/{d01}/").status_code, 404)

    def test_exportacion_de_balanza_lleva_rfc_periodo_y_nivel(self):
        self.flujo(self.aux, [(RENTA, "100.00", ""), (BANCO, "", "100.00")])
        r = self.aux.get(f"{A}/balanza/exportar.csv?nivel=2")
        txt = r.content.decode("utf-8-sig")
        self.assertRegex(r["Content-Disposition"], rf'balanza_{SNO}_{PER}_n2_\d+_\d+\.csv')
        for esperado in (f"# RFC: {SNO}", "# Periodo: 2026-12", "# Filtros: nivel=2", "102-01,Bancos MXN,0.00,0.00,100.00,-100.00", "TOTALES"):
            self.assertIn(esperado, txt)
        with self.ctx(rol="contador"):
            self.assertEqual(Bitacora.objects.filter(evento="EXPORTACION").first().detalle["reporte"], "balanza")

    def test_periodo_cerrado_se_ve_y_no_ofrece_captura(self):
        from libro.periodos import cerrar_periodo
        with self.ctx(rol="contador"):
            cerrar_periodo(PER, "Cierre de prueba")
        r = self.aux.get(f"{A}/polizas/")
        self.assertContains(r, "LIBRO CERRADO")
        self.assertContains(r, "Periodo CERRADO")
        self.assertNotContains(r, "Nueva póliza manual")
        _, r = self.flujo(self.aux, [(RENTA, "100.00", ""), (BANCO, "", "100.00")])
        self.assertContains(r, "C03 · Diciembre 2026 está cerrado. Solicita reapertura.", status_code=422)

    def test_contrapartida_la_propone_y_valida_el_contador(self):
        _, r = self.flujo(self.aux, [(RENTA, "12000.00", ""), (BANCO, "", "12000.00")])
        url = r["Location"]
        self.assertNotContains(self.aux.get(url), "Proponer contrapartida")
        self.assertEqual(self.aux.post(url + "contrapartida/", {"fecha": "2026-12-06", "motivo": "x"}).status_code, 403)
        self.assertContains(self.con.get(url), "Proponer contrapartida")
        self.assertContains(self.con.post(url + "contrapartida/", {"fecha": "2026-12-06", "motivo": " "}, follow=True), "Indica el motivo")
        ficha = self.con.post(url + "contrapartida/", {"fecha": "2026-12-06", "motivo": "Importe equivocado"})
        self.assertContains(ficha, "Contrapartida propuesta")
        self.assertContains(ficha, "Contrapartida de D-01: Importe equivocado")
        r = self.con.post(f"{A}/polizas/validar/", {"propuesta": oculto(ficha, "propuesta"), "clave": oculto(ficha, "clave"),
                                                     "huella_vista": oculto(ficha, "huella_vista")}, follow=True)
        self.assertContains(r, "Póliza D-02 publicada.")
        self.assertContains(r, "Revierte a")
        original = self.con.get(url)
        self.assertContains(original, "Revertida por")
        self.assertNotContains(original, "Proponer contrapartida")
        self.assertContains(self.con.get(f"{A}/balanza/"), "✓ Cuadrada")

    # ── Cuentas ─────────────────────────────────────────────────────────────────────────────────────
    def test_pantalla_de_cuentas(self):
        r = self.aux.get(f"{A}/cuentas/")
        for esperado in ("73 de 73 cuentas", "102-01-001", "Banco MXN 1", "Efectivo y equivalentes de efectivo", "Σ Acumulativa", "✓ Afectable",
                         "Mapa de rubros <b>v1</b>", "✓ Aprobado", "Ver auxiliar", "Nueva cuenta"):
            self.assertContains(r, esperado)
        self.assertNotContains(r, "Importar catálogo de CONTPAQi")          # eso es del contador
        self.assertContains(self.con.get(f"{A}/cuentas/"), "Importar catálogo de CONTPAQi")
        self.assertNotContains(self.fis.get(f"{A}/cuentas/"), "Nueva cuenta")
        self.assertContains(self.aux.get(f"{A}/cuentas/?q=banco"), "6 de 73 cuentas")
        self.assertContains(self.aux.get(f"{A}/cuentas/?q=60107"), "1 de 73 cuentas")
        r = self.aux.post(f"{A}/cuentas/", {"accion": "alta", "codigo": "601-55", "nombre": "Capacitación"}, follow=True)
        self.assertContains(r, "CAT-7 · 601-55-000 es una cuenta de resultados: sólo el contador las crea.")
        r = self.con.post(f"{A}/cuentas/", {"accion": "alta", "codigo": "601-55", "nombre": "Capacitación"}, follow=True)
        self.assertContains(r, "Cuenta 601-55-000 Capacitación dada de alta.")
        r = self.con.post(f"{A}/cuentas/", {"accion": "alta", "codigo": "610", "nombre": "Otros gastos", "tipo": "resultados",
                                            "naturaleza": "deudora", "agrupador_sat": "610", "clase_flujo": "operacion"}, follow=True)
        self.assertContains(r, "pendiente de mapeo")
        self.assertContains(r, "1 cuenta sin rubro")
        self.assertEqual(self.fis.post(f"{A}/cuentas/", {"accion": "alta", "codigo": "102-01-009", "nombre": "X"}, follow=True).status_code, 200)
        with self.ctx():
            self.assertFalse(Cuenta.objects.filter(codigo="102-01-009").exists())

    def test_ficha_de_cuenta_rubro_e_inactivacion(self):
        url = f"{A}/cuentas/610-00-000/"
        self.con.post(f"{A}/cuentas/", {"accion": "alta", "codigo": "610", "nombre": "Otros gastos", "tipo": "resultados",
                                        "naturaleza": "deudora", "agrupador_sat": "610", "clase_flujo": "operacion"})
        self.assertContains(self.con.get(url), "Pendiente de mapeo")
        r = self.aux.post(url, {"accion": "rubro", "rubro_b3": "GASTOS_GENERALES", "rubro_b3_2028": "N_GASTOS_GENERALES"}, follow=True)
        self.assertContains(r, "CAT-MAPA")
        r = self.con.post(url, {"accion": "rubro", "rubro_b3": "GASTOS_GENERALES", "rubro_b3_2028": "N_GASTOS_GENERALES"}, follow=True)
        self.assertContains(r, "mapa v2 (borrador)")
        self.assertContains(self.con.get(f"{A}/cuentas/"), "Aprobar mapa v2")
        self.assertContains(self.con.post(f"{A}/cuentas/", {"accion": "aprobar_mapa"}, follow=True), "Mapa de rubros v2 aprobado.")
        self.assertContains(self.con.post(url, {"accion": "inactivar"}, follow=True), "✕ Inactiva")
        self.assertContains(self.con.post(url, {"accion": "borrar"}, follow=True), "CAT-5")
        self.assertContains(self.con.post(url, {"accion": "renombrar", "nombre": "Gastos diversos"}, follow=True), "Gastos diversos")
        self.assertEqual(self.con.get(f"{A}/cuentas/999-99-999/").status_code, 404)
        self.assertContains(self.aux.get(f"{A}/cuentas/105-01-001/"), "Refacciones del Centro")

    def test_f3_solo_cuentas_afectables_y_consulta_de_cuenta(self):
        r = self.aux.get(f"{A}/cuentas/f3/?q=102")
        self.assertContains(r, 'data-codigo="102-01-001"')
        self.assertNotContains(r, 'data-codigo="102-01-000"')                # acumulativa
        self.assertContains(self.aux.get(f"{A}/cuentas/f3/?q=papel"), 'data-codigo="601-07-000"')
        self.assertContains(self.aux.get(f"{A}/cuentas/f3/?q=zzz"), "Sin cuentas afectables")
        j = self.aux.get(f"{A}/cuentas/consulta/?codigo=10501001").json()
        self.assertEqual((j["ok"], j["codigo"], j["tercero"], j["moneda"]), (True, "105-01-001", "Refacciones del Centro", "MXN"))
        self.assertEqual(self.aux.get(f"{A}/cuentas/consulta/?codigo=102-02-001").json()["moneda"], "USD")
        self.assertFalse(self.aux.get(f"{A}/cuentas/consulta/?codigo=102").json()["ok"])
        self.assertFalse(self.aux.get(f"{A}/cuentas/consulta/?codigo=abc").json()["ok"])

    def test_importacion_desde_la_pantalla(self):
        csv = "codigo,nombre,tipo,superior,agrupador\n610-00-000,Otros gastos,Resultados Deudora,,610\n610-01-000,Varios,G,610-00-000,61X\n"
        r = self.con.post(f"{A}/cuentas/", {"accion": "importar", "archivo": SimpleUploadedFile("cat.csv", csv.encode())}, follow=True)
        self.assertContains(r, "cat.csv: 1 cuentas importadas, 1 filas aisladas.")
        self.assertContains(r, "Fila 3 · 610-01-000: Agrupador del SAT inválido")

    # ── Terceros ────────────────────────────────────────────────────────────────────────────────────
    def test_pantallas_de_terceros(self):
        r = self.aux.get(f"{A}/terceros/?rol=cliente")
        self.assertContains(r, "<h1>Clientes</h1>")
        self.assertContains(r, "Refacciones del Centro")
        self.assertNotContains(r, "Tecnología Empresarial")
        self.assertContains(self.aux.get(f"{A}/terceros/?rol=proveedor"), "201-01-001")
        r = self.aux.post(f"{A}/terceros/?rol=cliente", {"rfc": "aaa010101aaa", "nombre": "Cliente Nuevo", "roles": ["cliente", "proveedor"],
                                                         "alias": "CTE-7"}, follow=True)
        self.assertContains(r, "Cliente Nuevo dado de alta con cliente 105-01-002, proveedor 201-01-002.")
        self.assertContains(r, "CTE-7")
        r = self.aux.post(f"{A}/terceros/", {"rfc": RCN, "nombre": "Duplicado", "roles": ["cliente"]}, follow=True)
        self.assertContains(r, "TER-DUPLICADO")
        self.assertContains(r, "<h1>Refacciones del Centro</h1>")          # lleva al expediente que ya existe
        ficha = f"{A}/terceros/{self.cli_id}/"
        self.assertContains(self.aux.post(ficha, {"accion": "alias", "alias": "Refa Centro"}, follow=True), "Refa Centro")
        self.assertContains(self.aux.post(ficha, {"accion": "rol", "rol": "proveedor"}, follow=True), "Rol proveedor con subcuenta 201-01-003.")
        self.assertContains(self.aux.post(ficha, {"accion": "renombrar", "nombre": "Otro"}, follow=True), "TER-PERMISO")
        self.assertContains(self.con.post(ficha, {"accion": "renombrar", "nombre": "Refacciones del Centro SA"}, follow=True), "Razón social anterior")
        self.assertContains(self.fis.post(f"{A}/terceros/", {"rfc": "BBB010101BBB", "nombre": "X"}, follow=True), "TER-PERMISO")
        self.assertEqual(self.aux.get(f"{A}/terceros/9999/").status_code, 404)
        self.assertContains(self.aux.get(f"{A}/terceros/?q=cte-7"), "Cliente Nuevo")
        self.assertContains(self.aux.get(f"{A}/buscar/?q=Refacciones"), f"{A}/terceros/{self.cli_id}/")

    def test_menu_activo_y_fases_pendientes_apagadas(self):
        r = self.aux.get(f"{A}/")
        for enlace in ("facturas/", "bandeja/", "polizas/", "terceros/?rol=cliente", "terceros/?rol=proveedor", "cuentas/", "auxiliares/",
                       "balanza/", "bancos/", "estados/", "cierre/", "madre/", "agentes/", "fiscal/", "envios/"):
            self.assertContains(r, f'href="{A}/{enlace}"')
        self.assertNotContains(r, '<span class="off"')                 # con F07 ya no queda ninguna fase apagada en el menú


@ajustes
class SinCatalogo(Nucleo, TestCase):
    @classmethod
    def setUpTestData(cls):
        escenario(cls)

    def test_lo_que_falta_se_ve(self):
        """Regla 7 · «Sin catálogo» ≠ «sin movimientos» ≠ cero."""
        con, aux = cliente(self.contador), cliente(self.aux_a)
        self.assertContains(aux.get(f"{A}/cuentas/"), "Sin catálogo.")
        self.assertNotContains(aux.get(f"{A}/cuentas/"), "Aplicar plantilla base")
        self.assertContains(aux.get(f"{A}/polizas/"), "Sin catálogo.")
        self.assertNotContains(aux.get(f"{A}/polizas/"), "Nueva póliza manual")
        self.assertContains(aux.get(f"{A}/balanza/"), "Sin catálogo.")
        self.assertContains(aux.post(f"{A}/cuentas/", {"accion": "plantilla"}, follow=True), "CAT-7")
        r = con.post(f"{A}/cuentas/", {"accion": "plantilla", "plantilla": "base"}, follow=True)
        self.assertContains(r, "Plantilla aplicada: 71 cuentas y mapa de rubros v1 en borrador.")
        self.assertContains(r, "! Borrador")
        self.assertContains(aux.get(f"{A}/polizas/"), "Nueva póliza manual")
        self.assertContains(con.get(f"{B}/cuentas/"), "Sin catálogo.")       # la otra empresa sigue sin catálogo
