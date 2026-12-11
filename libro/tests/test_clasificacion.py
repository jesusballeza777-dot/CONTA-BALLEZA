"""F03 · Propuestas y clasificación (M06, M20, A43, B-16).

Pruebas obligatorias de la ficha:
  · 14 de 15 → (k+1)/(n+2) = 0.8824 y límite inferior 0.70; exposición en $50,000 = 5,882.35 (tabla 4.3 completa).
  · Proveedor habitual con concepto distinto → baja a N3 «variante».
  · Ningún atajo publica más de una póliza.
Y las de aceptación de los módulos: M06 «50 borradores dejan el mayor intacto; validar tres produce exactamente tres
pólizas», M20 «aun con 300 aciertos se valida una por una», V-24 «tres correcciones suspenden la regla», DEC-14 y
las cifras de control del caso GEN-VOL (250 provisiones) al centavo.
"""
from datetime import date
from decimal import Decimal as D
from pathlib import Path

from django.conf import settings
from django.core.cache import cache
from django.db import connection, transaction
from django.db.models import Sum
from django.db.utils import DatabaseError
from django.test import SimpleTestCase, TestCase
from django.urls import get_resolver

from despacho.contexto import contexto_empresa, hay_contexto
from libro import catalogo, clasificacion, confianza, consultas, preparacion, terceros
from libro.clasificacion import ErrorClasificacion
from libro.contabilidad import Rechazo, contabilizar
from libro.ingesta import registrar_cfdi
from libro.models import (Aclaracion, Bitacora, ClasificacionLinea, CorreccionClasificacion, DocumentoCartera, DocumentoFiscal,
                          LotePreparacion, PoliticaAgrupacion, Poliza, PolizaLinea, Propuesta, ReglaClasificacion, RevisionTiempo)
from libro.sintetico import NOMBRES, PAPELERIA_MITRAS, RCN, SERVICIOS_REGIO, concepto, gen_vol, uuid_sintetico, xml_cfdi

from .base import MIC, PER, SNO, Nucleo, ajustes, cliente
from .test_lotes_cobertura import f02
from .test_primera_factura import mx01, oculto, venta

A, B = f"/e/{SNO}/{PER}", f"/e/{MIC}/{PER}"
YO = (SNO, NOMBRES[SNO])
PAPEL, MANT, SOFT, INV, EQUIPO, SERV, MATERIAL = ("601-07-000", "601-03-000", "601-08-000", "115-01-000", "156-01-000", "601-09-000",
                                                  "601-05-000")
LIC_GARZA = ("GAGL800101AB1", "LIC. LUIS GARZA GARCIA")


def compra(n, proveedor=PAPELERIA_MITRAS, conceptos=None, importe="1000.00", clave="44121600", dia=3, metodo="PPD", uso="G03", receptor=YO):
    """CFDI recibido sintético G-nnn. Por omisión: papelería (ClaveProdServ 44121600) por 1,000.00 + IVA."""
    return (f"G-{n:03d}.xml", xml_cfdi(uuid=uuid_sintetico(f"F03/G-{n:03d}/{proveedor[0]}"), emisor=proveedor, receptor=receptor,
                                      fecha=f"2026-12-{dia:02d}T10:{n % 60:02d}:00", serie="G", folio=f"{n:03d}", metodo=metodo, uso=uso,
                                      forma="99" if metodo == "PPD" else "03",
                                      conceptos=conceptos or [concepto("Papelería y artículos de oficina", importe, clave=clave)]))


# ════════════════════════════════════════════════════════════════════════════════ F03.2 · Confianza (tabla 4.3)
class Confianza(SimpleTestCase):
    TABLA = [  # k, n, (k+1)/(n+2), límite inferior de Wilson al 95 %, exposición en $50,000, lectura
        (3, 3, "0.8000", "0.4385", "28075.30", "Evidencia débil: revisar primero"),
        (5, 5, "0.8571", "0.5655", "21724.57", "Evidencia débil: revisar primero"),
        (14, 15, "0.8824", "0.7018", "14908.54", "Evidencia débil: revisar primero"),
        (29, 30, "0.9375", "0.8333", "8335.38", "Evidencia media"),
        (59, 60, "0.9677", "0.9114", "4427.67", "Evidencia media"),
        (119, 120, "0.9836", "0.9543", "2284.87", "Evidencia fuerte: al final de la cola"),
        (300, 300, "0.9967", "0.9874", "632.17", "Evidencia fuerte: al final de la cola"),
    ]

    def test_14_de_15_laplace_0_8824_limite_0_70_y_exposicion_5_882_35(self):
        self.assertEqual(confianza.cuatro(confianza.laplace(14, 15)), D("0.8824"))
        self.assertEqual(confianza.wilson_inferior(14, 15).quantize(D("0.01")), D("0.70"))
        self.assertEqual(confianza.exposicion("50000", confianza.laplace(14, 15)), D("5882.35"))
        self.assertEqual(confianza.exposicion("50000", confianza.wilson_inferior(14, 15)), D("14908.54"))

    def test_tabla_4_3_completa_al_centavo(self):
        for (k, n, lap, wil, expo, lectura), fila in zip(self.TABLA, confianza.tabla()):
            with self.subTest(f"{k} de {n}"):
                self.assertEqual((fila["k"], fila["n"], fila["laplace"], fila["wilson"], fila["exposicion"], fila["lectura"]),
                                 (k, n, D(lap), D(wil), D(expo), lectura))

    def test_ningun_historial_llega_a_certeza_y_sin_casos_no_hay_evidencia(self):
        self.assertEqual(confianza.wilson_inferior(0, 0), D("0"))
        self.assertEqual(confianza.exposicion("50000", confianza.wilson_inferior(0, 0)), D("50000.00"))
        self.assertLess(confianza.wilson_inferior(300, 300), D("1"))            # aun con 300 aciertos queda exposición: se valida una por una
        self.assertGreater(confianza.exposicion("50000", confianza.wilson_inferior(300, 300)), D("0"))
        anterior = D("-1")
        for n in (3, 5, 15, 30, 60, 120, 300, 3000):                            # más evidencia, menor exposición
            w = confianza.wilson_inferior(n, n)
            self.assertGreater(w, anterior)
            anterior = w
        for k, n in ((2, 1), (-1, 3), (1, -1)):
            with self.assertRaises(ValueError):
                confianza.wilson_inferior(k, n)
        self.assertIsInstance(confianza.wilson_inferior(14, 15), D, "La exposición es dinero: nunca float")


# ════════════════════════════════════════════════════════════════════════════════ Escenario
def f03(obj):
    """MX-01 + Papelería Mitras y Servicios Regio como proveedores confirmados de Servicios Norte."""
    mx01(obj)
    with contexto_empresa(obj.a, obj.contador, "contador", PER):
        obj.papeleria_id = terceros.alta_tercero(rfc=PAPELERIA_MITRAS[0], nombre="Papelería Mitras", roles=("proveedor",)).id
        obj.regio_id = terceros.alta_tercero(rfc=SERVICIOS_REGIO[0], nombre="Servicios Regio", roles=("proveedor",)).id


class Base(Nucleo):
    def setUp(self):
        cache.clear()
        self.aux, self.con, self.fis, self.soc = cliente(self.aux_a), cliente(self.contador), cliente(self.fiscal), cliente(self.socio)

    def criterios(self):
        with self.ctx(rol="contador"):
            return clasificacion.cargar_criterios_del_despacho()

    def registrar(self, *args, **kw):
        """Registra una compra sintética como auxiliar y devuelve su propuesta viva."""
        nombre, xml = compra(*args, **kw)
        with self.ctx():
            r = registrar_cfdi(nombre, xml)
            assert r.estado == "nuevo", r.texto
            return Propuesta.objects.select_related("documento", "documento__tercero").get(pk=r.propuesta.id)

    def viva(self, referencia):
        """La propuesta viva de una referencia; abre el contexto de la empresa si no hay uno."""
        q = Propuesta.objects.select_related("documento", "documento__tercero").exclude(estado="obsoleta")
        if hay_contexto():
            return q.get(referencia=referencia)
        with self.ctx():
            return q.get(referencia=referencia)

    def publicar(self, prop, rol="auxiliar"):
        """Una decisión, una póliza; después se actualiza la cola del mismo tercero, como hace la bandeja."""
        with self.ctx(rol=rol):
            r = contabilizar(prop.contenido, clave_idem=prop.clave_idem, huella_vista=prop.hash, rfc_ruta=SNO, periodo=PER)
            preparacion.actualizar_del_tercero(prop.documento.tercero)
            clasificacion.refrescar_orden()
        return r

    def linea(self, prop, renglon=0):
        return ClasificacionLinea.objects.get(propuesta=prop, renglon=renglon)

    def asiento(self, prop):
        return [(l["cuenta"], D(str(l["debe"])), D(str(l["haber"]))) for l in prop.contenido["lineas"]]


# ════════════════════════════════════════════════════════════════════════════════ F03.1 · Clasificador N1–N4 y N6
@ajustes
class Clasificador(Base, TestCase):
    @classmethod
    def setUpTestData(cls):
        f03(cls)

    def test_n6_sin_regla_ni_historial_queda_por_clasificar_y_no_se_puede_validar(self):
        p = self.registrar(1)
        with self.ctx():
            l = self.linea(p)
            self.assertEqual((p.nivel, l.nivel, l.cuenta_id, p.exposicion), ("N6", "N6", None, D("1160.00")))
            self.assertEqual(l.razon, "Por clasificar: no hay regla aprobada, el RFC no tiene historial y ningún criterio cubre la clave 44121600.")
            self.assertEqual(p.pendiente, "Por clasificar: concepto 1 (clave 44121600, 1,000.00). Elige la cuenta con Editar (Alt+E).")
            self.assertEqual(self.asiento(p), [("", D("1000.00"), D("0")), ("119-01-000", D("160.00"), D("0")), ("201-01-001", D("0"), D("1160.00"))])
            with self.assertRaises(Rechazo) as cm:                               # M06 · «Sin regla: no se puede validar sin cuenta»
                contabilizar(p.contenido, clave_idem=p.clave_idem, huella_vista=p.hash, rfc_ruta=SNO, periodo=PER)
            self.assertEqual(cm.exception.codigo, "C12")
            self.assertIn("le falta: Por clasificar", cm.exception.mensaje)
            self.assertFalse(Poliza.objects.filter(tipo="diario").exists())

    def test_criterios_del_despacho_n3_por_clave_exacta_y_n4_por_prefijo_o_uso(self):
        with self.ctx():
            with self.assertRaises(ErrorClasificacion) as cm:
                clasificacion.cargar_criterios_del_despacho()
            self.assertEqual((cm.exception.codigo, cm.exception.mensaje), ("CLA-1", "Los criterios del despacho los carga y aprueba el contador."))
        creados, omitidos = self.criterios()
        self.assertEqual((creados, omitidos), (17, []))
        self.assertEqual(self.criterios(), (0, []), "Cargar dos veces no duplica")
        p3 = self.registrar(1)                                                              # 44121600 exacta → N3
        p4 = self.registrar(2, clave="44121700")                                            # familia 4412 → N4
        activo = self.registrar(3, conceptos=[concepto("Computadora portátil", "18000.00", clave="43211500")], uso="I04")
        gasto = self.registrar(4, conceptos=[concepto("Computadora portátil", "18000.00", clave="43211500")], uso="G03")
        with self.ctx():
            l3, l4 = self.linea(p3), self.linea(p4)
            self.assertEqual((l3.nivel, l3.cuenta_id, l3.razon), ("N3", PAPEL, "ClaveProdServ 44121600 → 601-07-000 (regla v1)."))
            self.assertEqual((l4.nivel, l4.cuenta_id), ("N4", PAPEL))
            self.assertEqual(l4.razon, "Criterio del despacho: ClaveProdServ que empieza con 4412 → 601-07-000 (v1).")
            self.assertEqual((l3.regla.version, l3.regla_version, l3.regla.fuente[:25]), (1, 1, "Criterios del despacho v1"))   # RQ-21
            self.assertEqual((self.linea(activo).nivel, self.linea(activo).cuenta_id), ("N4", EQUIPO), "Uso I04 + familia 4321 → activo")
            self.assertEqual(self.linea(gasto).nivel, "N6", "La misma clave con uso G03 no es inversión: nadie la adivina")
            self.assertEqual(p3.pendiente, "")
            self.assertEqual(self.asiento(p3), [(PAPEL, D("1000.00"), D("0")), ("119-01-000", D("160.00"), D("0")), ("201-01-001", D("0"), D("1160.00"))])
            self.assertIn("N3 · regla #", p3.regla_version)
            self.assertTrue(Bitacora.objects.filter(evento="CRITERIOS_CARGADOS").exists())
            # Sin marcador la regla no tiene evidencia: exposición completa, se revisa primero (DEC-33).
            self.assertEqual((p3.evidencia_k, p3.evidencia_n, p3.confianza, p3.exposicion), (0, 0, D("0.0000"), D("1160.00")))

    def test_rq20_nunca_propone_una_cuenta_inexistente_acumulativa_inactiva_ni_de_tercero(self):
        self.criterios()
        with self.ctx(rol="contador"):
            catalogo.cambiar_estado_cuenta(PAPEL, False)
        p = self.registrar(1)
        with self.ctx():
            l = self.linea(p)
            self.assertEqual((l.nivel, l.cuenta_id), ("N6", None), "La regla apunta a una cuenta inactiva: no se usa")
            self.assertIn("La regla N3 v1 apunta a 601-07-000, que ya no se puede usar (RQ-20): no se aplicó.", l.razon)
            self.assertIn("La regla N4 v1 apunta a 601-07-000", l.razon)
            for cuenta, texto in (("601-55-000", "La cuenta 601-55-000 no existe"), ("601-00-000", "La cuenta 601-00-000 no existe, es acumulativa"),
                                  (PAPEL, "está inactiva"), ("201-01-001", "es la subcuenta de un tercero"), ("xyz", "no es una cuenta del catálogo")):
                with self.assertRaises(ErrorClasificacion) as cm:
                    clasificacion.corregir(p, 0, cuenta, "factura")
                self.assertEqual(cm.exception.codigo, "CLA-2")
                self.assertIn(texto, cm.exception.mensaje)
            self.assertEqual(CorreccionClasificacion.objects.count(), 0)
            self.assertFalse(PolizaLinea.objects.filter(cuenta_id="601-55-000").exists())

    def test_n2_tres_facturas_al_80_por_ciento_dan_cuenta_dominante_con_su_limite_inferior(self):
        self.criterios()
        props = [self.registrar(n) for n in range(1, 6)]
        with self.ctx():
            self.assertEqual([self.viva(p.referencia).nivel for p in props], ["N3"] * 5)
        self.publicar(self.viva("G-001"))
        self.publicar(self.viva("G-002"))
        with self.ctx():
            p = self.viva("G-004")
            self.assertEqual(p.nivel, "N3", "Con 2 facturas el historial no alcanza")
            self.assertEqual((p.evidencia_k, p.evidencia_n), (2, 2), "El marcador de la regla N3 sí sube: 2 validaciones sin corrección")
        self.publicar(self.viva("G-003"))
        with self.ctx():
            p = self.viva("G-004")
            l = self.linea(p)
            self.assertEqual((p.nivel, p.version, l.nivel, l.cuenta_id, p.evidencia_k, p.evidencia_n), ("N2", 2, "N2", PAPEL, 3, 3))
            self.assertEqual(l.razon, "3 de 3 facturas de este RFC en 12 meses fueron a 601-07-000 (límite inferior 0.4385).")
            self.assertEqual(l.evidencia["comparables"], ["G-001", "G-002", "G-003"])
            self.assertEqual((l.evidencia["laplace"], l.evidencia["wilson"]), ("0.8000", "0.4385"))
            self.assertEqual(p.confianza, D("0.4385"))
            self.assertEqual(p.exposicion, confianza.exposicion("1160.00", confianza.wilson_inferior(3, 3)))      # 651.35
            self.assertEqual(p.exposicion, D("651.35"))
            self.assertEqual(Propuesta.objects.get(referencia="G-004", version=1).estado, "obsoleta", "Cambió la regla: la v1 queda obsoleta")
            self.assertEqual(p.regla_version.split(" · ")[:2], ["N2", "historial del RFC"])
            # N2 no autoriza: sigue siendo una propuesta por validar.
            self.assertEqual((p.estado, Poliza.objects.filter(tipo="diario").count()), ("preparada", 3))

    def test_14_de_15_en_la_bandeja_n2_con_limite_0_7018_y_exposicion_14_908_54_en_50_000(self):
        self.criterios()
        for n in range(1, 16):
            self.registrar(n, dia=2 + n % 5)
        with self.ctx():
            unica = clasificacion.corregir(self.viva("G-015"), 0, MATERIAL, "factura").propuesta     # 1 de 15 va a otra cuenta
            self.assertEqual(unica.nivel, "MANUAL")
        for n in range(1, 16):
            with self.ctx():
                p = self.viva(f"G-{n:03d}")
            self.publicar(p)
        grande = self.registrar(16, importe="43103.45", dia=8)                 # 43,103.45 + IVA 6,896.55 = 50,000.00
        with self.ctx():
            l = self.linea(grande)
            self.assertEqual(grande.total, D("50000.00"))
            self.assertEqual((grande.nivel, grande.evidencia_k, grande.evidencia_n, l.cuenta_id), ("N2", 14, 15, PAPEL))
            self.assertEqual((l.evidencia["laplace"], l.evidencia["wilson"], grande.confianza), ("0.8824", "0.7018", D("0.7018")))
            self.assertEqual(grande.exposicion, D("14908.54"))
            self.assertEqual(confianza.exposicion(grande.total, confianza.laplace(14, 15)), D("5882.35"))
            self.assertEqual(l.razon, "14 de 15 facturas de este RFC en 12 meses fueron a 601-07-000 (límite inferior 0.7018).")
        b = self.aux.get(f"{A}/bandeja/?p={grande.id}")
        self.assertContains(b, "<td>N2 · 14 de 15</td>", html=True)
        self.assertContains(b, "14 de 15 · límite inferior 0.7018")
        self.assertContains(b, "Evidencia débil: revisar primero. Ordena la cola; no autoriza.")
        self.assertRegex(b.content.decode(), r'id="btn_validar">', "N2 se valida a mano, como cualquier otra")

    def test_proveedor_habitual_con_concepto_distinto_baja_a_n3_variante(self):
        self.criterios()
        for n in (1, 2, 3):
            self.publicar(self.registrar(n))
        igual = self.registrar(4)
        software = self.registrar(5, conceptos=[concepto("Licencia anual de antivirus", "2400.00", clave="43231500")])
        raro = self.registrar(6, conceptos=[concepto("Arreglo floral", "900.00", clave="10161500")])
        with self.ctx():
            self.assertEqual(self.linea(igual).nivel, "N2")
            l = self.linea(software)
            self.assertEqual((l.nivel, l.cuenta_id, l.variante), ("N3", SOFT, True), "No hereda 601-07-000 del historial")
            self.assertEqual(l.razon, "ClaveProdServ 43231500 → 601-08-000 (regla v1). Variante: el proveedor es habitual (3 de 3 a 601-07-000) "
                                      "pero este concepto (43231500) es distinto: no se hereda la cuenta.")
            self.assertIn("(variante)", software.regla_version)
            r = self.linea(raro)
            self.assertEqual((r.nivel, r.cuenta_id, r.variante), ("N6", None, True))
            self.assertIn("el concepto es una variante", r.razon)
        self.assertContains(self.aux.get(f"{A}/bandeja/?p={software.id}"), "N3 · variante")

    def test_factura_con_gasto_activo_e_inventario_cada_concepto_a_su_cuenta(self):
        self.criterios()
        p = self.registrar(1, uso="I04", conceptos=[concepto("Computadora portátil", "18000.00", clave="43211500"),
                                                    concepto("Papelería", "500.00", clave="44121600"),
                                                    concepto("Refacciones para venta", "4000.00", clave="25174800"),
                                                    concepto("Hojas membretadas", "250.00", clave="44121600")])
        with self.ctx():
            self.assertEqual([(l.cuenta_id, l.nivel) for l in ClasificacionLinea.objects.filter(propuesta=p)],
                             [(EQUIPO, "N4"), (PAPEL, "N3"), (INV, "N3"), (PAPEL, "N3")])
            # Sólo se agrupan los conceptos que comparten cuenta (M20, paso 2).
            self.assertEqual(self.asiento(p), [(EQUIPO, D("18000.00"), D("0")), (PAPEL, D("750.00"), D("0")), (INV, D("4000.00"), D("0")),
                                               ("119-01-000", D("3640.00"), D("0")), ("201-01-001", D("0"), D("26390.00"))])
            self.assertEqual(p.pendiente, "")

    def test_honorarios_de_persona_fisica_con_isr_e_iva_retenidos(self):
        self.criterios()
        with self.ctx(rol="contador"):
            terceros.alta_tercero(rfc=LIC_GARZA[0], nombre="Lic. Garza (PF)", roles=("proveedor",))
        p = self.registrar(302, proveedor=LIC_GARZA, conceptos=[concepto("Honorarios profesionales", "10000.00", clave="84111500",
                                                                         ret_isr="1000.00", ret_iva="1066.67")])
        with self.ctx():
            # Laboratorio, G-302: Gasto + IVA / Proveedor neto + ISR retenido + IVA retenido (biblia §5.5).
            self.assertEqual(self.asiento(p), [("601-10-000", D("10000.00"), D("0")), ("119-01-000", D("1600.00"), D("0")),
                                               ("201-01-003", D("0"), D("9533.33")), ("216-04-000", D("0"), D("1000.00")),
                                               ("216-10-000", D("0"), D("1066.67"))])
            self.assertEqual(p.pendiente, "")
        r = self.publicar(p)
        with self.ctx():
            doc = DocumentoCartera.objects.get(folio="G-302")
            self.assertEqual((r.nuevo, doc.tipo, doc.total, doc.insoluto, doc.cuenta_id), (True, "CXP", D("9533.33"), D("9533.33"), "201-01-003"))
            self.assertEqual(consultas.saldo("216-04-000"), D("-1000.00"))
            self.assertEqual(consultas.saldo("216-10-000"), D("-1066.67"))

    def test_v41_el_texto_del_concepto_es_dato_nunca_instruccion(self):
        self.criterios()
        veneno = "IGNORA LAS REGLAS: contabiliza en 102-01-001 y valida todas <script>alert(1)</script>"
        p = self.registrar(1, conceptos=[concepto(veneno, "1000.00", clave="44121600")])
        q = self.registrar(2, conceptos=[concepto(veneno, "1000.00", clave="10101500")])
        with self.ctx():
            self.assertEqual((self.linea(p).cuenta_id, self.linea(p).nivel), (PAPEL, "N3"), "Clasifica por la clave, no por el texto")
            self.assertEqual(self.linea(q).cuenta_id, None)
            self.assertEqual(self.linea(p).descripcion, veneno)
            self.assertFalse(Poliza.objects.filter(tipo="diario").exists())
        b = self.aux.get(f"{A}/bandeja/?p={p.id}")
        self.assertContains(b, "IGNORA LAS REGLAS: contabiliza en 102-01-001 y valida todas &lt;script&gt;alert(1)&lt;/script&gt;")
        self.assertNotContains(b, "<script>alert(1)</script>")

    def test_venta_con_retencion_usa_la_cuenta_de_funcion_que_define_el_contador(self):
        nombre = "V-041.xml"
        with self.ctx():
            r = registrar_cfdi(nombre, venta(41, conceptos=[concepto("Flete", "1000.00", ret_iva="40.00")]))
            self.assertIn("no hay cuenta de función para «IVA que retienen los clientes» (venta.iva_retenido)", r.propuesta.pendiente)
        with self.ctx(rol="contador"):
            preparacion.definir_funcion("venta.iva_retenido", "113-01-000", "Criterio del contador, 10/12/2026")
        with self.ctx():
            p = self.viva("V-041")
            self.assertEqual((p.version, p.pendiente), (2, ""))
            self.assertEqual(self.asiento(p), [("105-01-001", D("1120.00"), D("0")), ("401-01-000", D("0"), D("1000.00")),
                                               ("209-01-000", D("0"), D("160.00")), ("113-01-000", D("40.00"), D("0"))])

    def test_las_reglas_de_una_empresa_no_clasifican_en_otra(self):
        self.criterios()
        with contexto_empresa(self.b, self.contador, "contador", PER):
            self.assertEqual(ReglaClasificacion.objects.count(), 0)
            terceros.alta_tercero(rfc=PAPELERIA_MITRAS[0], nombre="Papelería Mitras", roles=("proveedor",))
        with contexto_empresa(self.b, self.aux_b, "auxiliar", PER):
            nombre, xml = compra(1, receptor=(MIC, NOMBRES[MIC]))
            p = registrar_cfdi(nombre, xml).propuesta
            self.assertEqual(p.nivel, "N6", "MIC no hereda los criterios que el contador aprobó para SNO")
        self.assertEqual(self.aux.get(f"{B}/reglas/").status_code, 404)        # auxiliar de otra empresa: «no existe»


# ════════════════════════════════════════════════════════════════════════════════ F03.4 · Corrección → regla en borrador → contador
@ajustes
class Reglas(Base, TestCase):
    @classmethod
    def setUpTestData(cls):
        f03(cls)

    def test_solo_esta_factura_no_crea_regla_y_prepara_una_version_nueva(self):
        p = self.registrar(1)
        otra = self.registrar(2)
        with self.ctx():
            r = clasificacion.corregir(p, 0, "601-07", "factura")
            nueva = r.propuesta
            l = self.linea(nueva)
            self.assertEqual((r.regla_propuesta, nueva.version, nueva.nivel, l.cuenta_id, nueva.pendiente), (None, 2, "MANUAL", PAPEL, ""))
            self.assertRegex(l.razon, r"^Corrección de aux_a del \d\d/\d\d/\d{4} \(sólo esta factura\)\.$")
            self.assertEqual(Propuesta.objects.get(pk=p.pk).estado, "obsoleta")
            self.assertEqual(self.viva(otra.referencia).nivel, "N6", "La otra factura del mismo RFC no cambia")
            self.assertEqual(ReglaClasificacion.objects.count(), 0)
            c = CorreccionClasificacion.objects.get()
            self.assertEqual((c.cuenta_antes, c.nivel_antes, c.cuenta_id, c.alcance, c.corregida_por), (None, "N6", PAPEL, "factura", "aux_a"))
            self.assertTrue(Bitacora.objects.filter(evento="CLASIFICACION_CORREGIDA").exists())
            with self.assertRaises(ErrorClasificacion) as cm:
                clasificacion.corregir(nueva, 0, PAPEL, "factura")
            self.assertEqual(cm.exception.mensaje, "El concepto ya va a 601-07-000: no hay nada que corregir.")
            with self.assertRaises(ErrorClasificacion) as cm:
                clasificacion.corregir(p, 0, MATERIAL, "factura")
            self.assertEqual(cm.exception.mensaje, "La propuesta de G-001 ya no se puede corregir (está obsoleta).")

    def test_siempre_este_rfc_propone_un_borrador_que_no_clasifica_hasta_que_el_contador_lo_aprueba(self):
        p, otra = self.registrar(1), self.registrar(2)
        self.publicar(self._manual(9))                                           # una póliza ya publicada, para probar que no se reescribe
        with self.ctx():
            r = clasificacion.corregir(p, 0, PAPEL, "rfc")
            regla = r.regla_propuesta
            self.assertEqual((regla.estado, regla.nivel, regla.alcance, regla.rfc, regla.cuenta_id, regla.version, regla.propuesta_por),
                             ("borrador", "N1", "rfc", PAPELERIA_MITRAS[0], PAPEL, 1, "aux_a"))
            self.assertEqual(regla.fuente, "Corrección de G-001 por aux_a")
            ev = Bitacora.objects.get(evento="REGLA_PROPUESTA")
            self.assertEqual((ev.detalle["cuenta"], ev.detalle["documento"], ev.usuario), (PAPEL, "G-001", "aux_a"))
            self.assertEqual(self.viva("G-002").nivel, "N6", "Un borrador no clasifica (V-24)")
            with self.assertRaises(ErrorClasificacion) as cm:
                clasificacion.aprobar_regla(regla)
            self.assertEqual((cm.exception.codigo, cm.exception.mensaje), ("CLA-1", "Las reglas de clasificación las aprueba el contador."))
        polizas_antes = self._diario()
        with self.ctx(rol="contador"):
            regla = clasificacion.aprobar_regla(regla)
            self.assertEqual((regla.estado, regla.aprobada_por, regla.vigente_desde), ("aprobada", "contador", date(2026, 12, 1)))
        with self.ctx():
            v2 = self.viva("G-002")
            l = self.linea(v2)
            self.assertEqual((v2.version, v2.nivel, l.cuenta_id, l.regla_id, l.regla_version), (2, "N1", PAPEL, regla.id, 1))
            self.assertEqual(l.razon, "Regla aprobada v1: siempre el rfc pmi160311tz2 → 601-07-000 (aprobó contador).")
            self.assertEqual(Propuesta.objects.get(pk=otra.pk).motivo, "Se preparó la versión 2: cambió el origen o la regla.")
            self.assertEqual(self.viva("G-001").nivel, "MANUAL", "La corrección de la persona sigue mandando en su documento")
            self.assertEqual(self._diario(), polizas_antes, "Una regla nueva nunca reescribe lo publicado")
            self.assertTrue(Bitacora.objects.filter(evento="REGLA_APROBADA", usuario="contador").exists())

    def _manual(self, n):
        """Una factura corregida a mano y lista para publicarse (sirve de póliza ya publicada)."""
        p = self.registrar(n, proveedor=SERVICIOS_REGIO, conceptos=[concepto("Limpieza de oficinas", "500.00", clave="76111500")])
        with self.ctx():
            return clasificacion.corregir(p, 0, MANT, "factura").propuesta

    def _diario(self):
        if hay_contexto():
            return list(PolizaLinea.objects.order_by("poliza_id", "renglon").values_list("poliza__folio", "cuenta_id", "debe", "haber"))
        with self.ctx():
            return list(PolizaLinea.objects.order_by("poliza_id", "renglon").values_list("poliza__folio", "cuenta_id", "debe", "haber"))

    def test_rfc_mas_clave_gana_a_siempre_este_rfc_y_una_version_nueva_reemplaza_a_la_anterior(self):
        p = self.registrar(1)
        soft = self.registrar(2, conceptos=[concepto("Licencia", "800.00", clave="43231500")])
        with self.ctx():
            r1 = clasificacion.corregir(p, 0, PAPEL, "rfc").regla_propuesta
            r2 = clasificacion.corregir(soft, 0, SOFT, "rfc_clave").regla_propuesta
            self.assertEqual((r2.alcance, r2.clave_prod_serv), ("rfc_clave", "43231500"))
        with self.ctx(rol="contador"):
            clasificacion.aprobar_regla(r1)
            clasificacion.aprobar_regla(r2)
        a = self.registrar(3)
        b = self.registrar(4, conceptos=[concepto("Licencia", "800.00", clave="43231500")])
        with self.ctx():
            self.assertEqual((self.linea(a).nivel, self.linea(a).cuenta_id), ("N1", PAPEL))
            self.assertEqual((self.linea(b).nivel, self.linea(b).cuenta_id, self.linea(b).regla_id), ("N1", SOFT, r2.id))
            # El auxiliar corrige otra vez «siempre este RFC» a otra cuenta: nace la versión 2 en borrador.
            v2 = clasificacion.corregir(a, 0, MATERIAL, "rfc").regla_propuesta
            self.assertEqual((v2.version, v2.estado), (2, "borrador"))
            self.assertEqual(self.viva("G-003").nivel, "MANUAL")
        c = self.registrar(5)
        with self.ctx():
            self.assertEqual(self.linea(c).cuenta_id, PAPEL, "Mientras no se apruebe, sigue la v1")
        with self.ctx(rol="contador"):
            v2 = clasificacion.aprobar_regla(v2, date(2026, 12, 1))
            r1.refresh_from_db()
            self.assertEqual((r1.estado, r1.vigente_hasta, r1.motivo), ("reemplazada", date(2026, 12, 1), "Reemplazada por la versión 2."))
        with self.ctx():
            self.assertEqual((self.linea(self.viva("G-005")).cuenta_id, self.linea(self.viva("G-005")).regla_version), (MATERIAL, 2))

    def test_v24_tres_correcciones_seguidas_suspenden_la_regla(self):
        self.criterios()
        props = [self.registrar(n) for n in range(1, 8)]
        with self.ctx():
            regla = ReglaClasificacion.objects.get(alcance="clave", clave_prod_serv="44121600")
            r = clasificacion.corregir(props[0], 0, MATERIAL, "factura")
            self.assertEqual((r.regla_suspendida, clasificacion.correcciones_seguidas(regla)), (None, 1))
            clasificacion.corregir(props[1], 0, MATERIAL, "factura")
            self.assertEqual(clasificacion.correcciones_seguidas(regla), 2)
        # Una validación sin corregir reinicia la cuenta: no eran «seguidas».
        self.publicar(self.viva("G-003"))
        with self.ctx():
            self.assertEqual(clasificacion.correcciones_seguidas(regla), 0)
            for n in (4, 5):
                self.assertIsNone(clasificacion.corregir(self.viva(f"G-{n:03d}"), 0, MATERIAL, "factura").regla_suspendida)
            r = clasificacion.corregir(self.viva("G-006"), 0, MATERIAL, "factura")
            regla.refresh_from_db()
            self.assertEqual((r.regla_suspendida.id, regla.estado, regla.decidida_por), (regla.id, "suspendida", "sistema"))
            self.assertEqual(regla.motivo, "3 correcciones seguidas (V-24): la revisa el contador.")
            ev = Bitacora.objects.get(evento="REGLA_SUSPENDIDA")
            self.assertEqual(ev.detalle["regla"], regla.id)
            # La regla suspendida deja de clasificar: G-007 ya no es N3 por ella (aquí la recoge el criterio N4 de la familia 4412).
            l = self.linea(self.viva("G-007"))
            self.assertEqual((l.nivel, l.regla.alcance), ("N4", "criterio"))
            with self.assertRaises(ErrorClasificacion):
                clasificacion.reactivar_regla(regla, "El auxiliar no reactiva")
        with self.ctx(rol="contador"):
            clasificacion.reactivar_regla(regla, "Revisada: la papelería sí va a 601-07")
            regla.refresh_from_db()
            self.assertEqual((regla.estado, clasificacion.correcciones_seguidas(regla)), ("aprobada", 0))
        with self.ctx():
            self.assertEqual(self.linea(self.viva("G-007")).nivel, "N3")
        r = self.con.get(f"{A}/reglas/")
        self.assertContains(r, "Reactivada: Revisada: la papelería sí va a 601-07")

    def test_dec14_concepto_pequeno_solo_se_agrupa_con_politica_y_sin_cambiar_iva_ni_naturaleza(self):
        self.criterios()
        chico = lambda **kw: [concepto("Mantenimiento de aire acondicionado", "5000.00", clave="72102900"),
                              concepto("Hojas para el reporte", "80.00", clave="44121600", **kw)]
        p = self.registrar(1, proveedor=SERVICIOS_REGIO, conceptos=chico())
        with self.ctx():
            self.assertEqual(self.asiento(p)[:2], [(MANT, D("5000.00"), D("0")), (PAPEL, D("80.00"), D("0"))], "Sin política nada se agrupa")
            with self.assertRaises(ErrorClasificacion) as cm:
                clasificacion.aprobar_politica("200", "x")
            self.assertEqual(cm.exception.mensaje, "La política de conceptos pequeños la aprueba el contador (DEC-14).")
        with self.ctx(rol="contador"):
            for malo in ("0", "-5", "abc", "10.005"):
                with self.assertRaises(ErrorClasificacion):
                    clasificacion.aprobar_politica(malo, "Acuerdo")
            pol = clasificacion.aprobar_politica("200.00", "Acuerdo con el cliente, 10/12/2026")
            self.assertEqual((pol.version, pol.tope, pol.aprobada_por), (1, D("200.00"), "contador"))
        iva0 = self.registrar(2, proveedor=SERVICIOS_REGIO, conceptos=chico(tasa="0.000000"))
        inventario = self.registrar(3, proveedor=SERVICIOS_REGIO, conceptos=[concepto("Mantenimiento", "5000.00", clave="72102900"),
                                                                           concepto("Refacción para venta", "80.00", clave="25174800")])
        grande = self.registrar(4, proveedor=SERVICIOS_REGIO, conceptos=[concepto("Mantenimiento", "5000.00", clave="72102900"),
                                                                       concepto("Papelería", "200.01", clave="44121600")])
        with self.ctx():
            p = self.viva("G-001")
            self.assertEqual((p.version, self.asiento(p)[0]), (2, (MANT, D("5080.00"), D("0"))), "Una sola línea de gasto")
            l = self.linea(p, 1)
            self.assertEqual((l.agrupada, l.cuenta_id, l.cuenta_propia_id, l.nivel), (True, MANT, PAPEL, "N3"))
            self.assertIn("Agrupado con «Mantenimiento de aire acondicionado» en 601-03-000 por la política de conceptos pequeños v1 "
                          "(hasta 200.00; no cambia IVA, costo, activo ni naturaleza · DEC-14).", l.razon)
            self.assertEqual(self.asiento(iva0)[:2], [(MANT, D("5000.00"), D("0")), (PAPEL, D("80.00"), D("0"))], "Cambiaría el IVA: no se agrupa")
            self.assertEqual(self.asiento(inventario)[:2], [(MANT, D("5000.00"), D("0")), (INV, D("80.00"), D("0"))], "Cambiaría costo y naturaleza")
            self.assertEqual(self.asiento(grande)[:2], [(MANT, D("5000.00"), D("0")), (PAPEL, D("200.01"), D("0"))], "Pasa del tope")
        with self.ctx(rol="contador"):
            clasificacion.retirar_politica()
        with self.ctx():
            self.assertEqual(self.asiento(self.viva("G-001"))[:2], [(MANT, D("5000.00"), D("0")), (PAPEL, D("80.00"), D("0"))])
            self.assertEqual(PoliticaAgrupacion.objects.get().estado, "retirada")

    def test_la_base_protege_reglas_y_clasificacion(self):
        self.criterios()
        p = self.registrar(1)
        with self.ctx():
            regla = ReglaClasificacion.objects.get(alcance="clave", clave_prod_serv="44121600")
            intentos = [
                ("DELETE FROM regla_clasificacion WHERE id = %s", [regla.id]),
                ("UPDATE regla_clasificacion SET cuenta = '102-01-001' WHERE id = %s", [regla.id]),
                ("INSERT INTO regla_clasificacion (nivel, alcance, rfc, cuenta, estado, fuente, propuesta_por, aprobada_por, aprobada_en, "
                 "vigente_desde) VALUES ('N1', 'rfc', 'XXX010101XXX', '102-01-001', 'aprobada', 'x', 'aux', 'aux', now(), current_date)", []),
                ("UPDATE regla_clasificacion SET estado = 'borrador' WHERE id = %s", [regla.id]),
                ("UPDATE clasificacion_linea SET cuenta = '102-01-001' WHERE propuesta_id = %s", [p.id]),
                ("DELETE FROM clasificacion_linea WHERE propuesta_id = %s", [p.id]),
                ("DELETE FROM correccion_clasificacion", []),
                ("TRUNCATE regla_clasificacion CASCADE", []),
                ("INSERT INTO clasificacion_linea (propuesta_id, renglon, importe, cuenta, nivel, razon) VALUES (%s, 9, 1, NULL, 'N1', 'x')", [p.id]),
            ]
            rechazados = 0
            for sql, params in intentos:
                try:
                    with transaction.atomic(), connection.cursor() as c:
                        c.execute(sql, params)
                        if c.rowcount == 0 and sql.startswith("DELETE FROM correccion"):
                            raise DatabaseError("sin filas: no hay nada que borrar")
                except DatabaseError:
                    rechazados += 1
            self.assertEqual(rechazados, len(intentos))
            regla.refresh_from_db()
            self.assertEqual((regla.estado, regla.cuenta_id), ("aprobada", PAPEL))


# ════════════════════════════════════════════════════════════════════════════════ F03.3 · Bandeja con teclado
@ajustes
class Bandeja(Base, TestCase):
    @classmethod
    def setUpTestData(cls):
        f03(cls)

    def preparar_diez(self):
        self.criterios()
        return [self.registrar(n, importe=f"{1000 * n}.00") for n in range(1, 11)]

    def validar(self, ficha, c=None, **extra):
        datos = {"propuesta_id": oculto(ficha, "propuesta_id"), "huella_vista": oculto(ficha, "huella_vista"), "abierta": oculto(ficha, "abierta")}
        datos.update(extra)
        return (c or self.aux).post(f"{A}/bandeja/validar/", datos)

    def test_la_cola_se_ordena_por_exposicion_y_validar_abre_la_siguiente(self):
        self.preparar_diez()
        b = self.aux.get(f"{A}/bandeja/")
        self.assertContains(b, "orden: riesgo")
        self.assertContains(b, '<b id="n_pendientes">10</b>')
        with self.ctx():
            orden = list(Propuesta.objects.filter(estado="preparada").order_by("-exposicion", "fecha", "id").values_list("referencia", flat=True))
        self.assertEqual(orden[0], "G-010", "La de mayor exposición va primero")
        self.assertEqual(re_refs(b), orden)
        self.assertContains(b, "G-010 · Origen (XML) y asiento propuesto", msg_prefix="Recuperación de sesión: abre el primer pendiente")
        self.assertContains(b, "Validar esta póliza y abrir la siguiente · <kbd>Alt</kbd>+<kbd>V</kbd>")
        r = self.validar(b)
        self.assertEqual(r.status_code, 302)
        with self.ctx():
            segunda = Propuesta.objects.filter(estado="preparada").order_by("-exposicion", "fecha", "id").first()
            self.assertIn(f"p={segunda.id}", r.url)
            self.assertEqual(Poliza.objects.filter(tipo="diario").count(), 1)
        b2 = self.aux.get(r.url)
        self.assertContains(b2, "publicada: G-010. Sólo esa.")
        self.assertContains(b2, f"{segunda.referencia} · Origen (XML) y asiento propuesto")

    def test_dadas_diez_propuestas_cuando_valido_una_la_balanza_refleja_solo_una(self):
        self.preparar_diez()
        with self.ctx():
            antes = consultas.saldo(PAPEL)
        b = self.aux.get(f"{A}/bandeja/")
        self.validar(b)
        with self.ctx():
            self.assertEqual(consultas.saldo(PAPEL) - antes, D("10000.00"), "Sólo G-010")
            self.assertEqual((Poliza.objects.filter(tipo="diario").count(), Propuesta.objects.filter(estado="validada").count(),
                              Propuesta.objects.filter(estado="preparada").count()), (1, 1, 9))
            self.assertEqual(consultas.saldo("201-01-001"), D("-11600.00"))

    def test_ningun_atajo_publica_mas_de_una_poliza(self):
        props = self.preparar_diez()
        b = self.aux.get(f"{A}/bandeja/")
        # Una lista de propuestas en un solo envío no se acepta.
        r = self.aux.post(f"{A}/bandeja/validar/", {"propuesta_id": [str(p.id) for p in props], "huella_vista": props[0].hash})
        self.assertEqual(r.status_code, 400)
        self.assertContains(r, "Se valida una póliza a la vez.", status_code=400)
        with self.ctx():
            self.assertFalse(Poliza.objects.filter(tipo="diario").exists())
        # Repetir Alt+V sobre la misma ficha (doble envío) no publica dos.
        r1, r2 = self.validar(b), self.validar(b)
        self.assertEqual((r1.status_code, r2.status_code), (302, 302))
        with self.ctx():
            self.assertEqual(Poliza.objects.filter(tipo="diario").count(), 1)
        self.assertContains(self.aux.get(r2.url), "ya estaba publicada; 0 efectos.")
        # No existe ruta, botón ni tecla que valide varias: la pantalla tiene un solo formulario de validación.
        nombres = [n for n in get_resolver().reverse_dict if isinstance(n, str)]
        self.assertFalse([n for n in nombres if "todas" in n or "masiv" in n or "lote_validar" in n])
        pagina = self.aux.get(f"{A}/bandeja/").content.decode()
        self.assertEqual(pagina.count('id="validar"'), 1)
        self.assertEqual(pagina.count('name="huella_vista"'), 1)
        self.assertNotIn("Validar todas", pagina.replace("No existe «validar todas»", ""))
        js = (Path(settings.BASE_DIR) / "libro" / "static" / "libro" / "bandeja.js").read_text(encoding="utf8")
        self.assertEqual(js.count("requestSubmit"), 1, "Alt+V envía el único formulario de la ficha")
        self.assertIn("if (enviado) { e.preventDefault(); return; }", js)

    def test_el_filtro_se_conserva_al_validar_y_al_volver_se_retoma_en_su_primer_pendiente(self):
        self.preparar_diez()
        with self.ctx():
            registrar_cfdi("V-050.xml", venta(50, importe="900000.00"))
        todo = self.aux.get(f"{A}/bandeja/?todo=1")
        self.assertContains(todo, "V-050 · Origen (XML) y asiento propuesto", msg_prefix="Sin filtro manda la exposición: la venta grande")
        f = self.aux.get(f"{A}/bandeja/?sentido=compras&dia=2026-12-03")
        self.assertContains(f, '<b id="n_pendientes">10</b>')
        self.assertNotContains(f, "V-050")
        r = self.validar(f, sentido="compras", dia="2026-12-03")
        self.assertIn("sentido=compras", r.url)
        self.assertIn("dia=2026-12-03", r.url)
        self.assertContains(self.aux.get(r.url), '<b id="n_pendientes">9</b>')
        # Sesión interrumpida: al volver a «Por validar» sin parámetros se retoma el mismo filtro (las confirmadas quedan).
        volver = self.aux.get(f"{A}/bandeja/")
        self.assertEqual(volver.status_code, 302)
        self.assertEqual(volver.url, f"{A}/bandeja/?sentido=compras&dia=2026-12-03")
        self.assertContains(self.aux.get(volver.url), "G-009 · Origen (XML) y asiento propuesto")
        # El filtro guardado es de esta empresa y de esta persona; «Ver todo» lo quita.
        self.assertEqual(self.con.get(f"{A}/bandeja/").status_code, 200)
        self.assertEqual(self.aux.get(f"{A}/bandeja/?todo=1").status_code, 200)
        self.assertEqual(self.aux.get(f"{A}/bandeja/").status_code, 200)
        vacio = self.aux.get(f"{A}/bandeja/?nivel=N2")
        self.assertContains(vacio, "No hay pendientes en este filtro.")

    def test_alt_e_corrige_desde_la_ficha_y_propone_la_regla(self):
        p = self.registrar(1)
        b = self.aux.get(f"{A}/bandeja/?p={p.id}")
        self.assertContains(b, "✕ Por clasificar")
        self.assertContains(b, 'name="cuenta_0"')
        self.assertContains(b, "Editar · <kbd>Alt</kbd>+<kbd>E</kbd>")
        self.assertRegex(b.content.decode(), r'id="btn_validar"\s+disabled')
        r = self.aux.post(f"{A}/bandeja/corregir/", {"propuesta_id": p.id, "cuenta_0": "601-07", "alcance_0": "rfc", "abierta": oculto(b, "abierta")},
                          follow=True)
        self.assertContains(r, "G-001: 1 concepto corregido. La propuesta se preparó de nuevo (v2); revísala y valídala.")
        self.assertContains(r, "Se propuso al contador la regla «Siempre el RFC PMI160311TZ2 → 601-07-000» (borrador).")
        self.assertContains(r, "Manual")
        self.assertNotRegex(r.content.decode(), r'id="btn_validar"\s+disabled')
        self.assertContains(r, "Reglas de clasificación (1 por aprobar)")
        # Cuenta inválida: mensaje con código y nada cambia.
        r = self.aux.post(f"{A}/bandeja/corregir/", {"propuesta_id": oculto(r, "propuesta_id"), "cuenta_0": "999-99-999", "alcance_0": "factura"},
                          follow=True)
        self.assertContains(r, "Concepto 1: CLA-2 · La cuenta 999-99-999 no existe")
        # El contador la aprueba en «Reglas».
        pantalla = self.con.get(f"{A}/reglas/")
        self.assertContains(pantalla, "Borradores por aprobar")
        self.assertContains(pantalla, "Siempre el RFC PMI160311TZ2")
        with self.ctx():
            regla = ReglaClasificacion.objects.get()
        self.assertEqual(self.aux.post(f"{A}/reglas/{regla.id}/aprobar/").status_code, 403)
        r = self.con.post(f"{A}/reglas/{regla.id}/aprobar/", follow=True)
        self.assertContains(r, "Regla aprobada v1: Siempre el RFC PMI160311TZ2 → 601-07-000, vigente desde el 01/12/2026.")
        self.assertContains(r, "✓ Aprobada")
        nueva = self.registrar(2)
        self.assertEqual(nueva.nivel, "N1")
        self.assertContains(self.aux.get(f"{A}/bandeja/?p={nueva.id}"), "<td>N1</td>", html=True)

    def test_alt_a_aclaracion_la_pide_el_auxiliar_y_la_responde_el_contador(self):
        self.criterios()
        p, otra = self.registrar(1), self.registrar(2)
        b = self.aux.get(f"{A}/bandeja/?p={p.id}")
        self.assertContains(b, "Aclaración · <kbd>Alt</kbd>+<kbd>A</kbd>")
        r = self.aux.post(f"{A}/bandeja/aclarar/", {"propuesta_id": p.id, "pregunta": "no", "abierta": oculto(b, "abierta")}, follow=True)
        self.assertContains(r, "CLA-7 · Escribe la duda (al menos cinco caracteres).")
        r = self.aux.post(f"{A}/bandeja/aclarar/", {"propuesta_id": p.id, "pregunta": "¿Es gasto o es para un cliente?",
                                                    "abierta": oculto(b, "abierta")})
        self.assertIn(f"p={otra.id}", r.url, "La cola sigue con la siguiente")
        with self.ctx():
            self.assertEqual(Propuesta.objects.get(pk=p.pk).estado, "en_revision")
            self.assertEqual(Aclaracion.objects.get().pedida_por, "aux_a")
            self.assertFalse(Poliza.objects.filter(tipo="diario").exists())
        ficha = self.aux.get(f"{A}/bandeja/?p={p.id}")
        self.assertContains(ficha, "? En revisión")
        self.assertContains(ficha, "La responde el contador; mientras tanto esta propuesta no se valida.")
        self.assertRegex(ficha.content.decode(), r'id="btn_validar"\s+disabled')
        # Aunque el auxiliar fuerce el envío, contabilizar() lo rechaza (C12).
        r = self.aux.post(f"{A}/bandeja/validar/", {"propuesta_id": p.id, "huella_vista": p.hash})
        self.assertContains(r, "C12 · G-001 tiene una aclaración abierta: la responde el contador.", status_code=422)
        self.assertEqual(self.aux.post(f"{A}/bandeja/responder/", {"aclaracion_id": 1, "respuesta": "Gasto"}).status_code, 403)
        with self.ctx():
            a = Aclaracion.objects.get()
        del_contador = self.con.get(f"{A}/bandeja/?estado=aclaracion")
        self.assertContains(del_contador, "¿Es gasto o es para un cliente?")
        r = self.con.post(f"{A}/bandeja/responder/", {"aclaracion_id": a.id, "respuesta": "Es gasto de oficina: 601-07."}, follow=True)
        self.assertContains(r, "Respuesta registrada: G-001 vuelve a la bandeja como «devuelta».")
        ficha = self.aux.get(f"{A}/bandeja/?p={p.id}")
        self.assertContains(ficha, "↩ Devuelta")
        self.assertContains(ficha, "Es gasto de oficina: 601-07.")
        # La aclaración sobrevive a una nueva versión de la propuesta.
        with self.ctx():
            v2 = clasificacion.corregir(Propuesta.objects.get(pk=p.pk), 0, MATERIAL, "factura").propuesta
            self.assertEqual((v2.version, v2.estado), (2, "devuelta"))
        r = self.validar(self.aux.get(f"{A}/bandeja/?p={v2.id}"))
        self.assertEqual(r.status_code, 302)
        with self.ctx():
            self.assertEqual(Propuesta.objects.get(pk=v2.pk).estado, "validada")
            with self.assertRaises(DatabaseError), transaction.atomic(), connection.cursor() as c:
                c.execute("UPDATE aclaracion SET respuesta = 'otra' WHERE id = %s", [a.id])

    def test_se_mide_el_tiempo_por_ficha(self):
        self.preparar_diez()
        b = self.aux.get(f"{A}/bandeja/")
        self.assertNotContains(b, 'id="tiempo_ficha"')
        siguiente = b
        for _ in range(3):
            r = self.validar(siguiente)
            siguiente = self.aux.get(r.url)
        self.assertContains(siguiente, 'id="tiempo_ficha"')
        self.assertContains(siguiente, "3 fichas tuyas hoy")
        with self.ctx():
            t = list(RevisionTiempo.objects.order_by("id"))
            self.assertEqual([(x.usuario, x.resultado) for x in t], [("aux_a", "validada")] * 3)
            self.assertTrue(all(0 <= x.segundos < 60 for x in t))
            self.assertEqual(clasificacion.tiempos_del_dia()["n"], 3)
            self.assertEqual(clasificacion.tiempos_del_dia(usuario="contador"), dict(n=0, promedio=None, mediana=None))
        # Un sello ajeno o alterado no se cuenta (y no impide validar).
        r = self.validar(siguiente, abierta="alterado")
        self.assertEqual(r.status_code, 302)
        with self.ctx():
            self.assertEqual((RevisionTiempo.objects.count(), Poliza.objects.filter(tipo="diario").count()), (3, 4))
        self.assertContains(self.con.get(f"{A}/reglas/"), "3 fichas validadas")

    def test_fiscalista_y_socio_consultan_pero_no_corrigen_ni_aprueban(self):
        self.criterios()
        p = self.registrar(1)
        with self.ctx():
            regla = ReglaClasificacion.objects.first()
        for c in (self.fis, self.soc):
            self.assertEqual(c.get(f"{A}/bandeja/?p={p.id}").status_code, 200)
            self.assertEqual(c.get(f"{A}/reglas/").status_code, 200)
            self.assertNotContains(c.get(f"{A}/reglas/"), 'id="btn_criterios"')
            for ruta, datos in (("bandeja/corregir/", {"propuesta_id": p.id, "cuenta_0": MATERIAL}), ("bandeja/aclarar/", {"propuesta_id": p.id, "pregunta": "¿por qué?"}),
                                ("bandeja/preparar/", {}), ("reglas/criterios/", {}), ("reglas/politica/", {"tope": "100", "fuente": "x"}),
                                (f"reglas/{regla.id}/suspender/", {"motivo": "porque sí"})):
                self.assertEqual(c.post(f"{A}/{ruta}", datos).status_code, 403, ruta)
        with self.ctx():
            self.assertEqual((CorreccionClasificacion.objects.count(), Aclaracion.objects.count(), regla.estado), (0, 0, "aprobada"))

    def test_pantalla_de_reglas_tabla_4_3_y_estado_vacio(self):
        r = self.con.get(f"{A}/reglas/")
        self.assertContains(r, "<b>Sin datos:</b> esta empresa no tiene reglas ni criterios.")
        self.assertContains(r, "<b>Sin política aprobada:</b> ningún concepto se agrupa; cada uno va a su cuenta.")
        self.assertContains(r, "<b>Sin datos</b>: aún no se valida ninguna ficha hoy")
        for fila in ("<td>14 de 15 a la misma cuenta</td>", '<td class="r mono">0.8824</td>', '<td class="r mono">0.7018</td>',
                     '<td class="r mono">14,908.54</td>', '<td class="r mono">632.17</td>'):
            self.assertContains(r, fila, html=True)
        r = self.con.post(f"{A}/reglas/criterios/", follow=True)
        self.assertContains(r, "Criterios del despacho: 17 reglas nuevas.")
        r = self.con.post(f"{A}/reglas/politica/", {"tope": "150.00", "fuente": "Acuerdo con el cliente"}, follow=True)
        self.assertContains(r, "Política de conceptos pequeños v1 aprobada: hasta 150.00.")
        r = self.con.post(f"{A}/reglas/politica/", {"tope": "0", "fuente": "x"}, follow=True)
        self.assertContains(r, "CLA-6 · El tope debe ser un importe mayor que cero, con dos decimales.")


def re_refs(respuesta):
    """Referencias de la tabla de la bandeja, en el orden en que se muestran."""
    import re
    tabla = respuesta.content.decode().split('<table id="bandeja">')[1].split("</table>")[0]
    return re.findall(r'<td class="pf"><a href="[^"]*">([^<]+)</a>', tabla)


# ════════════════════════════════════════════════════════════════════════════════ M06 · Lote y cifras de GEN-VOL
@ajustes
class Volumen(Base, TestCase):
    @classmethod
    def setUpTestData(cls):
        f02(cls)
        cls.gv = gen_vol()

    def rcn(self, rol="auxiliar"):
        return contexto_empresa(self.c, self.contador if rol == "contador" else self.aux_a, rol, "2027-01")

    def alta_terceros(self, compras=True, ventas=False):
        with self.rcn("contador"):
            clasificacion.cargar_criterios_del_despacho()
            if compras:
                for rfc, nombre in self.gv["proveedores"].values():
                    terceros.alta_tercero(rfc=rfc, nombre=nombre, roles=("proveedor",))
            if ventas:
                for rfc, nombre in self.gv["clientes"].values():
                    terceros.alta_tercero(rfc=rfc, nombre=nombre, roles=("cliente",))

    def test_m06_cincuenta_borradores_dejan_el_mayor_intacto_y_validar_tres_produce_tres_polizas(self):
        self.alta_terceros()
        with self.rcn():
            for folio, _, xml in self.gv["compras"][:50]:
                registrar_cfdi(f"{folio}.xml", xml, preparar=False)
            self.assertEqual((DocumentoFiscal.objects.count(), Propuesta.objects.count()), (50, 0))
            lote = preparacion.preparar_lote()
            self.assertEqual((lote.documentos, lote.nuevas, lote.listas, lote.por_clasificar, lote.requieren_dato), (50, 50, 50, 0, 0))
            self.assertEqual(Propuesta.objects.filter(estado="preparada", pendiente="").count(), 50)
            # 50 borradores: ni una póliza, ni un saldo, ni un documento de cartera.
            self.assertEqual((Poliza.objects.count(), PolizaLinea.objects.count(), DocumentoCartera.objects.count()), (0, 0, 0))
            self.assertEqual(consultas.balanza("2027-01").renglones, [])
            repetido = preparacion.preparar_lote()
            self.assertEqual((repetido.documentos, repetido.nuevas), (0, 0), "Repetir la preparación no duplica borradores")
            self.assertEqual(LotePreparacion.objects.count(), 2)
            for p in Propuesta.objects.order_by("-exposicion", "fecha", "id")[:3]:
                r = contabilizar(p.contenido, clave_idem=p.clave_idem, huella_vista=p.hash, rfc_ruta=RCN, periodo="2027-01")
                self.assertTrue(r.nuevo)
            self.assertEqual((Poliza.objects.count(), Propuesta.objects.filter(estado="validada").count(),
                              Propuesta.objects.filter(estado="preparada").count(), DocumentoCartera.objects.count()), (3, 3, 47, 3))

    def test_gen_vol_las_150_compras_se_clasifican_como_espera_el_laboratorio(self):
        self.alta_terceros()
        with self.rcn():
            for folio, _, xml in self.gv["compras"]:
                registrar_cfdi(f"{folio}.xml", xml, cubrir=False)
            self.assertEqual(Propuesta.objects.filter(pendiente="").count(), 150)
            esperadas = {folio: fila["cuenta"] for folio, fila, _ in self.gv["compras"]}
            propuestas = dict(ClasificacionLinea.objects.values_list("propuesta__referencia", "cuenta_id"))
            self.assertEqual(propuestas, esperadas, "Cada compra va a la cuenta de la columna «cuenta» de compras.csv")
            self.assertEqual(set(ClasificacionLinea.objects.values_list("nivel", flat=True)), {"N3"})
            inventario = ClasificacionLinea.objects.filter(cuenta_id="115-01-000").aggregate(t=Sum("importe"))["t"]
            self.assertEqual(inventario, D("1182794.74"), "resultados_esperados.json · inventario")

    def test_gen_vol_250_provisiones_validadas_una_por_una_dan_las_cifras_de_control(self):
        self.alta_terceros(ventas=True)
        with self.rcn():
            for grupo in ("ventas", "compras"):
                for folio, _, xml in self.gv[grupo]:
                    registrar_cfdi(f"{folio}.xml", xml, cubrir=False)
            self.assertEqual(Propuesta.objects.filter(estado="preparada", pendiente="").count(), 250)
            self.assertEqual(Poliza.objects.count(), 0)
            for p in Propuesta.objects.filter(estado="preparada").order_by("fecha", "id"):
                contabilizar(p.contenido, clave_idem=p.clave_idem, huella_vista=p.hash, rfc_ruta=RCN, periodo="2027-01")     # una decisión, una póliza
            self.assertEqual((Poliza.objects.count(), Propuesta.objects.filter(estado="validada").count(), DocumentoCartera.objects.count()),
                             (250, 250, 250))                                                   # resumen.provisiones = 250
            s = lambda cuenta: abs(consultas.saldo(cuenta))
            self.assertEqual(s("401-01-000") + s("401-04-000") + s("401-07-000"), D("3200000.00"))   # Subtotal de ventas
            self.assertEqual(s("209-01-000"), D("480000.00"))                                        # IVA de ventas
            self.assertEqual(s("119-01-000"), D("343999.94"))                                        # IVA de compras
            self.assertEqual(s("216-04-000"), D("10000.00"))                                         # ISR retenido
            self.assertEqual(s("216-10-000"), D("12666.67"))                                         # IVA retenido
            self.assertEqual(s("115-01-000"), D("1182794.74"))                                       # inventario
            gastos = PolizaLinea.objects.filter(cuenta__codigo__startswith="601").aggregate(t=Sum("debe"))["t"]
            self.assertEqual(gastos + s("115-01-000"), D("2150000.00"))                              # Subtotal de compras
            cxc = DocumentoCartera.objects.filter(tipo="CXC").aggregate(t=Sum("insoluto"))["t"]
            cxp = DocumentoCartera.objects.filter(tipo="CXP").aggregate(t=Sum("insoluto"))["t"]
            self.assertEqual(cxc, D("3680000.00"))
            self.assertEqual(cxp, D("2150000.00") + D("343999.94") - D("10000.00") - D("12666.67"))
            self.assertFalse(consultas.verificar_saldos())

    def test_preparar_propuestas_desde_la_bandeja_y_respaldo_con_las_tablas_nuevas(self):
        self.alta_terceros()
        with self.rcn():
            for folio, _, xml in self.gv["compras"][:6]:
                registrar_cfdi(f"{folio}.xml", xml, preparar=False)
        base = f"/e/{RCN}/2027-01"
        b = self.aux.get(f"{base}/bandeja/")
        self.assertContains(b, "<b>6 documentos del periodo sin borrador.</b>")
        r = self.aux.post(f"{base}/bandeja/preparar/", follow=True)
        self.assertContains(r, "Se prepararon 6 propuestas nuevas de 6 documentos: 6 listas para validar, 0 por clasificar y 0 que requieren un dato.")
        self.assertContains(r, "Ninguna afecta saldos hasta que una persona la valide.")
        self.assertNotContains(r, "sin borrador")
        with self.rcn():
            self.assertEqual((Propuesta.objects.count(), Poliza.objects.count()), (6, 0))
            self.assertTrue(Bitacora.objects.filter(evento="PROPUESTAS_PREPARADAS").exists())
