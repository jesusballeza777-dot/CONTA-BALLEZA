"""Auditoría F05–F06 · Una prueba de regresión por hallazgo corregido (ver docs/fases/ESTADO.md).

Consultas y búsqueda (C1–C13), sucursales (S1–S14), estados financieros (E1–E11) y barreras de la base (0013).
"""
import copy
from datetime import date
from decimal import Decimal as D
from unittest import mock

from django.db import transaction
from django.db.utils import DatabaseError
from django.test import TestCase, override_settings

from despacho.contexto import contexto_empresa
from despacho.servicios import confirmar_perfil, crear_empresa
from libro import busqueda, catalogo, consultas, estados, filtros, periodos, recorrido, sucursales
from libro.catalogo import ErrorCatalogo
from libro.contabilidad import clave_idempotente, contabilizar, huella_propuesta, linea, proponer_contrapartida
from libro.escenario_p2 import B, DEV, ENE, HONORARIOS, I9, RENTA, costo, p2
from libro.ingesta import registrar_cfdi
from libro.originales import ruta_absoluta
from libro.models import (Bitacora, Cuenta, DocumentoCartera, DocumentoFiscal, EmisionEstado, FiltroGuardado, MedicionRecorrido, Periodo, Poliza,
                          PolizaLinea, Propuesta, ReglaReparto, ResponsableDimension, Sucursal)
from libro.sintetico import NOMBRES, concepto, uuid_sintetico, xml_cfdi
from libro.sucursales import ErrorSucursal

from .base import BANCO as BANCO_BASE, CAPITAL, PER, RCN, SNO, Nucleo, ajustes, cliente, nucleo, sql_dueno
from .test_bancos import BANCO, CAJA, COMISION, mx01_bancos, mx01_completo
from .test_cartera import _ctx
from .test_lotes_cobertura import f02

FEB = "2027-02"
R = f"/e/{RCN}/{ENE}"
A = f"/e/{SNO}/{PER}"
INI, FIN = date(2027, 1, 1), date(2027, 1, 31)
EQUIPO, IVA_NP, VENTAS = "156-01-000", "119-01-000", "401-01-000"


def negados(permiso):
    return Bitacora.objects.filter(evento="PERMISO_DENEGADO", detalle__permiso=permiso).count()


def revertir(obj, poliza_id, fecha, empresa, motivo="Registrada por error"):
    """Publica la contrapartida de una póliza por el camino real (dentro del contexto ya abierto)."""
    esp = proponer_contrapartida(Poliza.objects.get(pk=poliza_id), fecha, motivo)
    return contabilizar(esp, clave_idem=clave_idempotente(empresa.rfc, "REVERSION", poliza_id), huella_vista=huella_propuesta(esp),
                        rfc_ruta=empresa.rfc)


# ════════════════════════════════════════════════════════════════════ Consultas y sucursales · P2
@ajustes
@override_settings(FECHA_OPERATIVA="2027-02-05")
class ConsultasYSucursales(Nucleo, TestCase):
    """Refacciones del Centro Norte, enero de 2027 (laboratorio P2): dos sucursales, renta 60/40 y honorarios «Por asignar»."""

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
        cls.con, cls.aux, cls.soc = (cliente(u) for u in (cls.contador, cls.aux_a, cls.socio))

    def en(self, rol="auxiliar", periodo=ENE):
        return self.ctx(self.c, {"auxiliar": self.aux_a, "contador": self.contador, "socio": self.socio, "fiscalista": self.fiscal}[rol], rol, periodo)

    def pid(self, nombre):
        return self.k.polizas[nombre].poliza_id

    def honorarios(self):
        return PolizaLinea.objects.get(poliza_id=self.pid("D-06"), cuenta_id=HONORARIOS)

    # ── C1 · S4
    def test_c1_el_filtro_de_sucursal_es_la_sucursal_efectiva(self):
        """Una línea asignada después a A aparece al filtrar por A (diario y auxiliar), y ya no en «por asignar»."""
        with self.en():
            folios = lambda **kw: sorted(p.folio for p in consultas.diario(ENE, **kw))
            self.assertIn("D-06", folios(sucursal="-"))
            self.assertNotIn("D-06", folios(sucursal="A"))
            sucursales.asignar(self.honorarios().id, {"A": "7000.00", "B": "3000.00"}, "Asesoría: 70 % del contrato es de A")
            self.assertIn("D-06", folios(sucursal="A"))
            self.assertIn("D-06", folios(sucursal="B"))
            self.assertNotIn("D-06", folios(sucursal="-"))
            a = consultas.auxiliar(HONORARIOS, INI, FIN, sucursal="A")
            self.assertEqual([(l.poliza.folio, l.debe, l.importe_completo, l.sucursal_texto) for l in a.movimientos],
                             [("D-06", D("7000.00"), D("10000.00"), "asignada: A 7,000.00 · B 3,000.00")])
            self.assertEqual(consultas.auxiliar(HONORARIOS, INI, FIN, sucursal="B").debe, D("3000.00"))
            self.assertEqual(consultas.auxiliar(HONORARIOS, INI, FIN, sucursal="-").movimientos, [])
            # Sin filtro, el auxiliar es el mayor: la línea completa.
            self.assertEqual(consultas.auxiliar(HONORARIOS, INI, FIN).debe, D("10000.00"))

    # ── C2
    def test_c2_la_busqueda_dice_lo_que_no_cabe_y_muestra_lo_mas_reciente(self):
        with self.en(), mock.patch.object(busqueda, "LIMITE", 2):
            todas = list(DocumentoFiscal.objects.order_by("-fecha_emision", "-id").values_list("id", flat=True))
            self.assertGreater(len(todas), 2)
            r = busqueda.buscar(RCN)
            self.assertEqual(sorted(d.id for d in r.documentos), sorted(todas[:2]))       # las dos más recientes
            self.assertIn("Facturas", r.cortadas)
        with mock.patch.object(busqueda, "LIMITE", 2):
            html = self.con.get(f"{R}/buscar/?q={RCN}")
        self.assertContains(html, 'id="cortadas"')

    # ── C3
    def test_c3_la_medicion_parte_de_la_balanza_caduca_y_se_ve_en_toda_pantalla(self):
        self.con.post(f"{R}/recorrido/iniciar/", dict(origen=f"{R}/originales/1/ver/"))       # el propio destino no es origen
        with self.en("contador"):
            self.assertEqual(recorrido.en_curso().origen, f"{R}/balanza/")
        self.assertContains(self.con.get(f"{R}/polizas/"), 'id="midiendo_recorrido"')         # se ve fuera de la balanza
        with mock.patch.object(recorrido, "CADUCA_MIN", -1):                                    # ya pasó el plazo
            self.con.get(f"{R}/polizas/")
        with self.en("contador"):
            m = MedicionRecorrido.objects.get()
            self.assertEqual((m.estado, recorrido.en_curso(), recorrido.resumen()["mediciones"]), ("abandonada", None, 0))
            self.assertEqual(Bitacora.objects.filter(evento="RECORRIDO_CADUCADO").count(), 1)
        self.assertNotContains(self.con.get(f"{R}/polizas/"), 'id="midiendo_recorrido"')

    # ── C4
    def test_c4_un_caracter_nul_se_rechaza_con_400(self):
        for url in (f"{R}/buscar/?q=%00", f"{R}/polizas/?q=a%00b", f"{R}/auxiliares/?cuenta=%00"):
            self.assertEqual(self.con.get(url).status_code, 400, url)
        self.assertEqual(self.con.post(f"{R}/filtros/guardar/", dict(pantalla="polizas", nombre="x\x00", consulta="q=a")).status_code, 400)

    # ── C5
    def test_c5_cuenta_e_importe_los_cumple_la_misma_linea(self):
        with self.en():
            folios = lambda **kw: sorted(p.folio for p in consultas.diario(ENE, **kw))
            # I-02: banco 15,000.00 e IVA 2,068.97. «Banco de 2,068.97» no existe; «IVA de 2,068.97», sí.
            self.assertEqual(folios(cuenta=B, importe=D("2068.97")), [])
            self.assertEqual(folios(cuenta=I9, importe=D("2068.97")), ["I-02"])
            self.assertEqual(folios(cuenta=B, importe=D("15000.00")), ["I-02"])

    # ── C6
    def test_c6_el_csv_dice_que_incluye_la_apertura_fuera_del_rango(self):
        with self.en():
            fuera = [p for p in consultas.diario(ENE) if p.fecha_economica < INI]
        self.assertEqual([p.tipo for p in fuera], ["apertura"])
        csv = self.con.get(f"{R}/polizas/exportar.csv").content.decode("utf-8-sig").splitlines()
        self.assertEqual(csv[3], "# Rango: 2027-01-01 a 2027-01-31")
        nota = [x for x in csv if x.startswith('"# Fuera del rango') or x.startswith("# Fuera del rango")]
        self.assertEqual(len(nota), 1)
        self.assertIn(f"incluye además la apertura {fuera[0].folio} del 2026-12-31", nota[0])

    # ── C7
    def test_c7_un_original_alterado_no_se_entrega(self):
        with self.en("contador"):
            fa = DocumentoFiscal.objects.get(referencia="V-101").fuente
            ruta = ruta_absoluta(self.c, fa.ruta)
        url = f"{R}/originales/{fa.id}/ver/"
        self.assertEqual(self.con.get(url).status_code, 200)
        bueno = ruta.read_bytes()
        try:
            ruta.chmod(0o644)
            ruta.write_bytes(bueno.replace(b'Folio="101"', b'Folio="901"'))
            r = self.con.get(url)
            self.assertEqual(r.status_code, 409)
            self.assertIn("ya no coincide con la huella", r.content.decode())
            self.assertNotIn(b"Folio=", r.content)
            with self.en("contador"):
                self.assertEqual(Bitacora.objects.filter(evento="ORIGINAL_ALTERADO").latest("id").detalle["fuente"], fa.id)
        finally:
            ruta.write_bytes(bueno)
        self.assertEqual(self.con.get(url).status_code, 200)

    # ── C8
    def test_c8_una_consulta_que_no_cabe_no_se_guarda_a_medias(self):
        largo = "&".join(f"{k}={'x' * 80}" for k in ("q", "tercero", "cuenta", "sucursal", "moneda", "tipo", "importe", "desde"))
        with self.en():
            texto = "q=" + "ñ" * 80 + "&tercero=" + "ñ" * 80
            self.assertGreater(len(filtros.de_texto("polizas", texto)), filtros.MAX_CONSULTA)
            with self.assertRaises(ErrorCatalogo) as cm:
                filtros.guardar("polizas", "Muy largo", texto)
            self.assertEqual(cm.exception.codigo, "FIL-2")
            self.assertIn("demasiado larga", cm.exception.mensaje)
            self.assertEqual(FiltroGuardado.objects.count(), 0)
            self.assertEqual(filtros.recortar("a\x00b\x1f  c" + "z" * 200)[:6], "ab c" + "zz")
            self.assertEqual(len(filtros.recortar("z" * 200)), filtros.MAX_VALOR)
        self.assertTrue(largo)

    # ── C9 · S9
    def test_c9_la_negacion_de_permiso_queda_en_la_bitacora(self):
        """El rechazo revierte la transacción; el intento se registra después y no se pierde."""
        with self.en("socio"):
            antes = negados("guardar_filtro")
            with self.assertRaises(ErrorCatalogo) as cm:
                filtros.guardar("polizas", "Mío", "q=renta")
            self.assertEqual((cm.exception.codigo, negados("guardar_filtro")), ("FIL-1", antes + 1))
        with self.en():
            antes = negados("mantener_sucursales")
            with self.assertRaises(ErrorSucursal) as cm:
                sucursales.alta("C", "Sucursal C", date(2027, 2, 1))
            self.assertEqual((cm.exception.codigo, negados("mantener_sucursales")), ("SUC-1", antes + 1))
            self.assertFalse(Sucursal.objects.filter(codigo="C").exists())

    # ── C10
    def test_c10_las_tablas_de_f05_no_se_vacian(self):
        for tabla in ("filtro_guardado", "medicion_recorrido", "asignacion_dimension_parte", "documento_sucursal", "responsable_dimension",
                      "regla_reparto_parte"):
            with self.assertRaises(DatabaseError, msg=tabla), transaction.atomic():
                sql_dueno(self.c, f"TRUNCATE @.{tabla} CASCADE")

    # ── C11
    def test_c11_el_uuid_se_encuentra_sin_guiones(self):
        with self.en():
            d = DocumentoFiscal.objects.get(referencia="V-101")
            plano = str(d.uuid).replace("-", "")
            for q in (plano, plano.upper(), plano[4:20]):          # completo, en mayúsculas y un fragmento que cruza un guion
                r = busqueda.buscar(q)
                self.assertIn(d.id, [x.id for x in r.documentos], q)

    # ── C13
    def test_c13_el_orden_por_omision_no_es_un_filtro_activo(self):
        self.assertNotContains(self.con.get(f"{R}/polizas/?orden=fecha"), 'id="activos"')
        self.assertContains(self.con.get(f"{R}/polizas/?orden=importe"), 'id="activos"')

    # ── S1 · S13
    def test_s13_en_un_periodo_cerrado_no_se_asigna_ni_se_anula(self):
        with self.en():
            a = sucursales.asignar(self.honorarios().id, {"A": "10000.00"}, "Asesoría de A")
            sucursales.anular_asignacion(a.id, "Era de las dos")
            b = sucursales.asignar(self.honorarios().id, {"A": "5000.00", "B": "5000.00"}, "Asesoría de las dos")
        with self.en("contador"):
            periodos.cerrar_periodo(ENE, "Cierre de enero")
        with self.en():
            antes = sucursales.reporte(INI, FIN).resultado
            with self.assertRaises(ErrorSucursal) as cm:
                sucursales.anular_asignacion(b.id, "Otra opinión")
            self.assertEqual(cm.exception.codigo, "SUC-10")
            self.assertIn("01/2027 ya no está abierto", cm.exception.mensaje)
            self.assertEqual(sucursales.reporte(INI, FIN).resultado, antes)        # el reporte del mes cerrado no cambia

    # ── S2
    def test_s2_lo_revertido_en_otro_periodo_se_ve_y_no_se_pide_asignar(self):
        with self.en("contador"):
            o = self.val(self.pol([linea(HONORARIOS, debe="500.00"), linea(B, haber="500.00")], fecha=date(2027, 1, 28),
                                  concepto="Honorarios registrados por error"), empresa=self.c)
        with self.en("contador", FEB):
            revertir(self, o.poliza_id, date(2027, 2, 2), self.c)
        with self.en():
            rep = sucursales.reporte(INI, FIN)
            self.assertEqual((rep.por_asignar, rep.revertido), (D("10500.00"), D("500.00")))
            self.assertEqual([p.linea.poliza.folio for p in sucursales.pendientes(INI, FIN)], ["D-06"])
        self.assertContains(self.con.get(f"{R}/sucursales/"), 'id="revertido"')
        self.assertIn("pólizas revertidas en otro periodo", self.con.get(f"{R}/sucursales/exportar.csv").content.decode("utf-8-sig"))

    # ── S3
    def test_s3_la_nota_de_credito_del_proveedor_disminuye_el_gasto_en_sus_sucursales(self):
        yo = (RCN, NOMBRES.get(RCN, "REFACCIONES DEL CENTRO NORTE"))
        inmobiliaria = ("ICE140812EF9", "INMOBILIARIA CENTRO")
        self.k.entra("G-304.xml", xml_cfdi(uuid=uuid_sintetico("AUD3/G-304"), emisor=inmobiliaria, receptor=yo, fecha="2027-01-26T10:00:00",
                                            serie="G", folio="304", conceptos=[concepto("Renta de bodega adicional", "2000.00", clave="80131500")]))
        self.k.valida("D-07", "G-304")
        with self.en():
            renta = DocumentoFiscal.objects.get(referencia="G-304")
            self.assertEqual(sorted((l.debe, l.sucursal) for l in PolizaLinea.objects.filter(poliza_id=self.pid("D-07"), cuenta_id=RENTA)),
                             [(D("800.00"), "B"), (D("1200.00"), "A")])
            nc = registrar_cfdi("NC-R.xml", xml_cfdi(uuid=uuid_sintetico("AUD3/NC-R"), emisor=inmobiliaria, receptor=yo,
                                                      fecha="2027-01-28T10:00:00", serie="NC", folio="77", tipo="E", metodo="PUE", forma="15",
                                                      relacionados=[("01", str(renta.uuid))],
                                                      conceptos=[concepto("Bonificación sobre la renta de la bodega", "1000.00", clave="80131500")]))
            # Antes la nota abonaba 1,000.00 a la renta sin sucursal: el gasto de A y de B no bajaba y aparecía un «Por asignar» negativo.
            self.assertEqual(sorted((l["haber"], l.get("sucursal")) for l in nc.propuesta.contenido["lineas"] if l["cuenta"] == RENTA),
                             [("400.00", "B"), ("600.00", "A")])

    # ── S5
    def test_s5_una_devolucion_sola_no_vuelve_positivas_las_ventas(self):
        with self.en():
            f = Poliza.objects.get(pk=self.pid("D-02")).fecha_economica
            otras = PolizaLinea.objects.filter(poliza__fecha_economica=f, cuenta__tipo="resultados").exclude(cuenta_id=DEV)
            self.assertFalse(otras.exists(), "ese día sólo se publicó la devolución")
            rep = sucursales.reporte(f, f)
            ingresos = rep.seccion("INGRESOS")
            self.assertEqual((ingresos.signo, ingresos.totales["A"], rep.celda(DEV, "A"), rep.resultado["A"]),
                             (-1, D("-2000.00"), D("-2000.00"), D("-2000.00")))

    # ── S7
    def test_s7_la_regla_por_tercero_se_encuentra_y_no_se_aplica_una_que_no_rige(self):
        with self.en():
            garza = Propuesta.objects.get(poliza_id=self.pid("D-06")).documento.tercero_id
            self.assertIsNone(sucursales.pendientes(INI, FIN)[0].regla)
            regla = sucursales.proponer_regla(HONORARIOS, {"A": "50", "B": "50"}, INI, "El despacho atiende a las dos por igual", tercero_id=garza)
            general = sucursales.proponer_regla(HONORARIOS, {"A": "70", "B": "30"}, INI, "Honorarios en general: por ventas")
            with self.assertRaises(ErrorSucursal) as cm:
                sucursales.proponer_regla(HONORARIOS, {"A": "50", "B": "50"}, INI, "Tercero inexistente", tercero_id=999999)
            self.assertEqual((cm.exception.codigo, cm.exception.mensaje), ("SUC-6", "El tercero de la regla no existe en esta empresa."))
        with self.en("contador"):
            sucursales.aprobar_regla(regla.id)
            sucursales.aprobar_regla(general.id)
        with self.en():
            self.assertEqual(sucursales.pendientes(INI, FIN)[0].regla.id, regla.id)        # la línea no lleva tercero: se toma el del documento
            with self.assertRaises(ErrorSucursal) as cm:
                sucursales.asignar(self.honorarios().id, motivo="Con la regla general", regla_id=general.id)
            self.assertEqual((cm.exception.codigo, cm.exception.mensaje),
                             ("SUC-8", f"La regla #{general.id} no es la que rige esa línea al 10/01/2027: rige la #{regla.id}."))
            sucursales.asignar(self.honorarios().id, motivo="Con la regla del despacho", regla_id=regla.id)
            rep = sucursales.reporte(INI, FIN)
            self.assertEqual((rep.celda(HONORARIOS, "A"), rep.celda(HONORARIOS, "B"), rep.por_asignar), (D("5000.00"), D("5000.00"), D("0.00")))

    # ── S8
    def test_s8_el_reparto_nunca_deja_una_parte_negativa(self):
        cuartos = {s: D("25") for s in "ABCD"}
        # Antes: 0.01 a cada una (0.04) y la diferencia a una sola, que quedaba en −0.01.
        self.assertEqual(sucursales.repartir(D("0.02"), cuartos), [("A", D("0.01")), ("B", D("0.01"))])
        for importe in ("0.01", "0.03", "0.05", "1.00", "9999.99"):
            for pct in (cuartos, {"A": D("33.3333"), "B": D("33.3333"), "C": D("33.3334")}, {"A": D("99.99"), "B": D("0.01")}):
                partes = sucursales.repartir(D(importe), pct)
                self.assertEqual(sum(v for _, v in partes), D(importe), (importe, pct))
                self.assertTrue(all(v >= 0 for _, v in partes), (importe, partes))

    # ── S10
    def test_s10_lo_que_no_es_un_importe_se_rechaza_con_su_codigo(self):
        with self.en():
            for malo in ("NaN", "Infinity", "1e30", "abc"):
                with self.assertRaises(ErrorSucursal) as cm:
                    sucursales.asignar(self.honorarios().id, {"A": malo, "B": "1.00"}, "Prueba")
                self.assertEqual(cm.exception.codigo, "SUC-8", malo)
                with self.assertRaises(ErrorSucursal) as cm:
                    sucursales.proponer_regla(RENTA, {"A": malo, "B": "50"}, date(2027, 2, 1), "Prueba")
                self.assertEqual(cm.exception.codigo, "SUC-6", malo)
        with self.en("contador"):
            for codigo in ("Ñ1", "SUC-1", "É"):
                with self.assertRaises(ErrorSucursal) as cm:
                    sucursales.alta(codigo, "Sucursal rara", date(2027, 2, 1))
                self.assertEqual(cm.exception.codigo, "SUC-3", codigo)
        r = self.con.get(f"{R}/sucursales/?volver=%1F")
        self.assertEqual(r.status_code, 200)

    # ── S11 · S14
    def test_s11_s14_responsable_con_permiso_y_doble_clic_sin_duplicar(self):
        with self.en("contador"):
            linea_id = self.honorarios().id
            with self.assertRaises(ErrorSucursal) as cm:
                sucursales.nombrar_responsable(linea_id, "socio")          # el socio consulta: no puede resolver la línea
            self.assertEqual(cm.exception.codigo, "SUC-9")
            sucursales.nombrar_responsable(linea_id, "contador")
            sucursales.nombrar_responsable(linea_id, "contador")
            self.assertEqual(ResponsableDimension.objects.filter(linea_id=linea_id).count(), 1)
        with self.en():
            uno = sucursales.proponer_regla(RENTA, {"A": "50", "B": "50"}, date(2027, 2, 1), "Nuevo contrato")
            dos = sucursales.proponer_regla(RENTA, {"A": "50", "B": "50"}, date(2027, 2, 1), "Nuevo contrato")
            self.assertEqual((uno.id, ReglaReparto.objects.filter(estado="propuesta").count()), (dos.id, 1))

    # ── E4 · E8 (con P2)
    def test_e4_e8_un_mes_sin_costo_deja_provisional_al_siguiente_y_un_mes_vacio_no_se_emite(self):
        with self.en("contador", FEB):
            e = estados.calcular(FEB)
            claves = dict(e.bloqueos)
            self.assertEqual(claves["EST-VACIO"], "Sin datos: febrero 2027 no tiene ninguna póliza publicada. No se emite un estado en ceros.")
            self.assertIn("sin costo de ventas registrado (enero 2027)", claves["EST-COSTO"])
            self.assertTrue(e.contenido["resultados"]["provisional"])
        costo(self.k)
        with self.en("contador"):
            self.assertNotIn("EST-COSTO", dict(estados.calcular(ENE).bloqueos))
            revertir(self, self.pid("AJ-01"), date(2027, 1, 31), self.c, "El reporte de almacén estaba mal")
            # Un costo y su contrapartida no son «costo registrado»: el margen vuelve a ser provisional.
            self.assertIn("EST-COSTO", dict(estados.calcular(ENE).bloqueos))


# ════════════════════════════════════════════════════════════════════ Estados financieros · MX-01
def directo(c):
    return {a["clase"]: {r["concepto"]: r["importe"] for r in a["renglones"]} for a in c["flujo"]["directo"]}


def cuadres(c):
    return {q["clave"]: q["ok"] for q in c["cuadres"]}


TODO_OK = dict(balanza=True, ecuacion=True, capital=True, metodos=True, efectivo=True)
CIERRE = [("401-01-000", "debe", "20689.66"), ("601-03-000", "haber", "5000.00"), (COMISION, "haber", "100.00"), ("304-01-000", "haber", "15589.66")]


@ajustes
@override_settings(FECHA_OPERATIVA="2027-01-08")
class Estados(Nucleo, TestCase):
    """Servicios Norte, diciembre de 2026 (MX-01): resultado 15,589.66, activo 51,800.00, flujo 8,584.00."""

    @classmethod
    def setUpTestData(cls):
        mx01_bancos(cls)
        mx01_completo(cls)
        cls.con, cls.aux = cliente(cls.contador), cliente(cls.aux_a)

    def calc(self, presentacion="B3", periodo=PER):
        with _ctx(self, "contador", periodo):
            return estados.calcular(periodo, presentacion)

    def cierre(self, fecha):
        return self.pol([linea(k, **{lado: importe}) for k, lado, importe in CIERRE], tipo="cierre", fecha=fecha, concepto="Cierre del ejercicio 2026")

    # ── E1
    def test_e1_el_pago_de_un_activo_comprado_a_credito_es_de_inversion(self):
        """NIF B-2 · El equipo se compra a crédito (sin efectivo) y se paga después: el pago es inversión, no «pago a proveedores»."""
        with _ctx(self, "contador"):
            g = DocumentoCartera.objects.filter(tipo="CXP").first()            # el proveedor de MX-01 y su subcuenta de control
            cxp, proveedor = g.cuenta_id, g.tercero_id
            self.val(self.pol([linea(EQUIPO, debe="10000.00"), linea(IVA_NP, debe="1600.00"), linea(cxp, haber="11600.00", documento="EQ-1")],
                              fecha=date(2026, 12, 10), concepto="Compra de equipo a crédito", evento=("PROVISION", "uuid-EQ-1", 1, "EQ-1"),
                              altas=[dict(tipo="CXP", folio="EQ-1", tercero_id=proveedor, cuenta=cxp, total="11600.00")]))
            d = DocumentoCartera.objects.get(folio="EQ-1")
            sin_pago = estados.calcular(PER).contenido["flujo"]
            self.assertEqual(sin_pago["totales_directo"], dict(operacion="8584.00", inversion="0.00", financiamiento="0.00"))
            self.val(self.pol([linea(cxp, debe="11600.00", documento="EQ-1"), linea(BANCO, haber="11600.00")], tipo="egreso",
                              fecha=date(2026, 12, 20), concepto="Pago de EQ-1", evento=("PAGO", "pago-EQ-1", 1, "EQ-1"),
                              aplicaciones=[dict(documento_id=d.id, importe="11600.00", tercero_id=d.tercero_id)]))
        e = self.calc()
        f = e.contenido["flujo"]
        # 10,000.00 del equipo a inversión; los 1,600.00 de su IVA siguen en operación (8,584.00 − 1,600.00).
        self.assertEqual((f["totales_directo"], f["totales_indirecto"]),
                         (dict(operacion="6984.00", inversion="-10000.00", financiamiento="0.00"),) * 2)
        self.assertEqual(directo(e.contenido)["inversion"], {"Adquisición de propiedades y equipo": "-10000.00"})
        self.assertEqual((cuadres(e.contenido), e.bloqueos), (TODO_OK, []))
        self.assertIn(("Más: pagos y cobros de lo adquirido o vendido a crédito", "-10000.00"),
                      [(r["nombre"], r["importe"]) for r in f["indirecto"]])

    # ── E3
    def test_e3_la_poliza_de_cierre_se_fecha_el_31_de_diciembre(self):
        with _ctx(self, "contador", "2027-01"):
            e = self.assertRechazo("C04", None, self.cierre(date(2027, 1, 31)), periodo="2027-01")
            self.assertEqual(e.mensaje, "La póliza de cierre se fecha el último día del ejercicio (31/12/2026), no el 31/01/2027.")
        with _ctx(self, "contador"):
            self.val(self.cierre(date(2026, 12, 31)), periodo=PER)

    # ── E5
    def test_e5_la_clase_de_flujo_la_corrige_el_contador_y_las_de_resultados_son_de_operacion(self):
        with _ctx(self, "auxiliar"):
            with self.assertRaises(ErrorCatalogo) as cm:
                catalogo.cambiar_clase_flujo(CAJA, "operacion", "Prueba")
            self.assertEqual(cm.exception.codigo, "CAT-7")
        with _ctx(self, "contador"):
            for args, codigo in (((COMISION, "inversion", "Prueba"), "CAT-3"), ((CAJA, "operacion", ""), "CAT-3"), ((CAJA, "otra", "x"), "CAT-3"),
                                 (("999-99-999", "operacion", "x"), "CAT-2")):
                with self.assertRaises(ErrorCatalogo) as cm:
                    catalogo.cambiar_clase_flujo(*args)
                self.assertEqual(cm.exception.codigo, codigo, args)
            with self.assertRaises(ErrorCatalogo) as cm:
                catalogo.crear_cuenta(codigo="601-90-000", nombre="Gasto mal clasificado", clase_flujo="inversion")
            self.assertEqual(cm.exception.codigo, "CAT-3")
            catalogo.cambiar_clase_flujo(CAJA, "operacion", "Prueba: la caja chica fuera del efectivo")
        e = self.calc()
        self.assertEqual([k for k, _ in e.bloqueos], ["EST-FLUJO"])
        self.assertIn("el contador corrige la clase de flujo de la cuenta en Cuentas", e.bloqueos[0][1])
        # …y lo corrige desde la pantalla de la cuenta, con motivo.
        r = self.con.get(f"{A}/cuentas/{CAJA}/")
        self.assertContains(r, 'id="clase_flujo"')
        self.assertNotContains(self.con.get(f"{A}/cuentas/{COMISION}/"), 'id="clase_flujo"')
        self.con.post(f"{A}/cuentas/{CAJA}/", dict(accion="clase_flujo", clase_flujo="efectivo", motivo="La caja chica es efectivo"))
        e = self.calc()
        self.assertEqual((e.bloqueos, e.contenido["flujo"]["total"]), ([], "8584.00"))
        with _ctx(self, "contador"):
            self.assertEqual([(b.detalle["antes"], b.detalle["despues"]) for b in Bitacora.objects.filter(evento="CUENTA_CLASE_FLUJO").order_by("id")],
                             [("efectivo", "operacion"), ("operacion", "efectivo")])

    # ── E6
    def test_e6_entre_dos_presentaciones_se_ven_las_cifras_que_cambiaron(self):
        antes = self.calc("B3").contenido
        self.assertEqual(estados.diferencias(antes, self.calc("B3_2028").contenido), [], "sólo cambió la presentación")
        with _ctx(self, "contador"):
            self.val(self.pol([linea(COMISION, debe="50.00"), linea(BANCO, haber="50.00")], fecha=date(2026, 12, 30)), periodo=PER)
        difs = {(d["estado"], d["renglon"]): d["diferencia"] for d in estados.diferencias(antes, self.calc("B3_2028").contenido)}
        self.assertEqual(difs[("Situación financiera", "Total activo")], "-50.00")
        self.assertEqual(difs[("Flujo de efectivo", "Operación")], "-50.00")
        self.assertEqual({v for v in difs.values()}, {"-50.00"})
        self.assertNotIn(("Resultados", "Gastos generales"), difs)          # los renglones propios de cada presentación no se comparan

    # ── E7
    def test_e7_las_mismas_cifras_son_la_misma_emision_aunque_el_mapa_se_apruebe_de_nuevo(self):
        with _ctx(self, "contador"):
            v1, nueva = estados.emitir(PER, estados.calcular(PER).hash)
            self.assertEqual((v1.version, nueva), (1, True))
            # Una cuenta sin movimientos cambia de rubro: hay mapa v2, pero ninguna cifra se mueve.
            catalogo.asignar_rubro("601-02-000", "RESULTADO_FINANCIERO", "N_RESULTADO_FINANCIERO", "La renta financiera va al RIF")
            catalogo.aprobar_mapa()
            e = estados.calcular(PER)
            self.assertEqual((e.mapa.version, estados.marca(e)["texto"]), (2, "Emitido v1"))
            otra, nueva = estados.emitir(PER, e.hash)
            self.assertEqual((otra.pk, nueva, EmisionEstado.objects.count()), (v1.pk, False, 1))

    # ── E9
    def test_e9_el_reverso_de_un_pago_es_menos_pago_no_otro_concepto(self):
        with _ctx(self, "contador"):
            efectivos = catalogo.rubros_efectivos()
            cuenta = Cuenta.objects.filter(afectable=True, clase_flujo="operacion", codigo__in=[k for k, v in efectivos.items()
                                                                                                if v[0] == "IMPUESTOS_POR_PAGAR"]).order_by("codigo").first()
            o = self.val(self.pol([linea(cuenta.codigo, debe="300.00"), linea(BANCO, haber="300.00")], tipo="egreso", fecha=date(2026, 12, 21),
                                  concepto="Pago de impuestos registrado por error"), periodo=PER)
            self.assertEqual(directo(estados.calcular(PER).contenido)["operacion"]["Impuestos pagados"], "-300.00")
            revertir(self, o.poliza_id, date(2026, 12, 22), self.a)
            op = directo(estados.calcular(PER).contenido)["operacion"]
            self.assertNotIn("Impuestos recuperados", op)                   # antes: «Impuestos pagados −300.00» e «Impuestos recuperados 300.00»
            self.assertEqual(D(op.get("Impuestos pagados", "0.00")), D("0.00"))
            self.assertEqual(estados.calcular(PER).contenido["flujo"]["total"], "8584.00")

    # ── E8
    def test_e8_un_mes_sin_polizas_no_se_emite_en_ceros(self):
        e = self.calc(periodo="2027-01")
        self.assertEqual(dict(e.bloqueos)["EST-VACIO"], "Sin datos: enero 2027 no tiene ninguna póliza publicada. No se emite un estado en ceros.")

    # ── E11
    def test_e11_dos_rubros_con_el_mismo_nombre_en_activo_y_pasivo_no_se_confunden(self):
        antes = self.calc().contenido
        for s in antes["situacion"]["secciones"]:
            for r in s["renglones"]:
                if r["clave"] in ("IMPUESTOS_POR_RECUPERAR", "IMPUESTOS_POR_PAGAR"):
                    r["nombre"] = "Impuestos"                                # el mismo nombre en activo y en pasivo
        ahora = copy.deepcopy(antes)
        pasivo = next(s for s in ahora["situacion"]["secciones"] if s["clave"] == "pasivo")
        next(r for r in pasivo["renglones"] if r["clave"] == "IMPUESTOS_POR_PAGAR")["importe"] = "3410.34"
        self.assertEqual(estados.diferencias(antes, ahora),
                         [dict(estado="Situación financiera", renglon="Impuestos", antes="3310.34", ahora="3410.34", diferencia="100.00")])

    # ── Regla 5 · la copia congelada
    def test_la_copia_congelada_se_coteja_con_su_huella(self):
        with _ctx(self, "contador"):
            v1, _ = estados.emitir(PER, estados.calcular(PER).hash)
            self.assertTrue(estados.integra(v1))
            v1.contenido["resultados"]["mes"] = "99999.99"                  # una copia distinta de la aprobada ya no da la huella
            self.assertFalse(estados.integra(v1))
        r = self.con.get(f"{A}/estados/emision/{v1.pk}/")
        self.assertContains(r, 'id="integra"')
        self.assertNotContains(r, 'id="alterada"')

    # ── S1 · S6 · S12
    def test_s1_s6_s12_el_reporte_por_sucursal_no_cuenta_el_cierre_y_dice_lo_anterior_a_la_dimension(self):
        with _ctx(self, "contador"):
            sucursales.alta("N", "Norte", date(2026, 12, 1))
            sucursales.alta("S", "Sur", date(2026, 12, 1))
            with self.assertRaises(ErrorSucursal) as cm:
                sucursales.activar(date(2031, 1, 1))                         # un error de dedo: la activación no se deshace
            self.assertEqual(cm.exception.codigo, "SUC-2")
            self.assertIn("no cae en ningún periodo de la empresa", cm.exception.mensaje)
            sucursales.activar(date(2026, 12, 15))
            desde, hasta = date(2026, 12, 1), date(2026, 12, 31)
            rep = sucursales.reporte(desde, hasta)
            self.assertEqual(rep.consolidado, D("15589.66"))
            self.assertNotEqual(rep.antes, D("0.00"))
            antes = (rep.antes, rep.por_asignar, rep.consolidado)
            self.val(self.cierre(hasta), periodo=PER)                         # el cierre cancela resultados contra capital
            rep = sucursales.reporte(desde, hasta)
            self.assertEqual((rep.antes, rep.por_asignar, rep.consolidado), antes)
            with self.assertRaises(ErrorSucursal) as cm:
                sucursales.asignar(PolizaLinea.objects.filter(poliza__tipo="cierre", cuenta__tipo="resultados").first().id, {"N": "1.00"}, "x")
            self.assertEqual(cm.exception.codigo, "SUC-7")
        csv = self.con.get(f"{A}/sucursales/exportar.csv").content.decode("utf-8-sig")
        self.assertIn("ANTES DE LLEVAR SUCURSALES", csv)
        self.assertIn("RESULTADO DE LA EMPRESA EN EL RANGO", csv)
        self.assertIn("15589.66", csv.split("RESULTADO DE LA EMPRESA EN EL RANGO")[1])


# ════════════════════════════════════════════════════════════════════ La negación anidada
@ajustes
class PermisoDenegado(Nucleo, TestCase):
    @classmethod
    def setUpTestData(cls):
        nucleo(cls)

    def test_c9_una_sola_negacion_aunque_los_servicios_se_aniden(self):
        """El rastro se escribe una vez, al salir de la transacción más externa."""
        from despacho.bitacora import transaccion_empresa

        @transaccion_empresa
        def interno():
            e = ErrorCatalogo("X-1", "No puedes")
            e.permiso_denegado = {"permiso": "prueba_anidada"}
            raise e

        @transaccion_empresa
        def externo():
            Bitacora.objects.count()
            interno()

        with self.ctx(rol="socio"):
            with self.assertRaises(ErrorCatalogo):
                externo()
            self.assertEqual(negados("prueba_anidada"), 1)


# ════════════════════════════════════════════════════════════════════ El mes de la apertura
@ajustes
@override_settings(FECHA_OPERATIVA="2027-01-08")
class PeriodoDeApertura(Nucleo, TestCase):
    @classmethod
    def setUpTestData(cls):
        f02(cls)

    def test_e10_el_mes_que_solo_recibe_la_apertura_no_tiene_estados_que_emitir(self):
        with contexto_empresa(self.c, self.contador, "contador", "2027-01"):
            ap = self.pol([linea(BANCO_BASE, debe="500.00"), linea(CAPITAL, haber="500.00")], tipo="apertura", fecha=date(2026, 12, 31),
                          evento=("APERTURA", "2027-01", 1, "Apertura"))
            self.val(ap, empresa=self.c, periodo="2027-01")
            self.assertTrue(Periodo.objects.get(anio_mes="2026-12").solo_apertura)
        with contexto_empresa(self.c, self.contador, "contador", "2026-12"):
            e = estados.calcular("2026-12")
            self.assertIn(("EST-PERIODO", "Diciembre 2026 es anterior al inicio de la contabilidad: sólo recibe la apertura y no tiene estados "
                                          "que emitir."), e.bloqueos)
            with self.assertRaises(estados.ErrorEstados):
                estados.emitir("2026-12", e.hash)
            self.assertEqual(EmisionEstado.objects.count(), 0)
