"""F01.1 · Catálogo 3-2-3 (M02): las siete reglas de alta, plantilla, importación de CONTPAQi y doble mapa NIF B-3 (DEC-36)."""
import io
from datetime import date

from django.db import DatabaseError, transaction
from django.test import TestCase

from libro import catalogo
from libro.catalogo import ErrorCatalogo, crear_cuenta, normalizar_codigo
from libro.contabilidad import linea
from libro.models import Bitacora, ControlTercero, Cuenta, EquivalenciaExterna, FuenteArchivo, MapaRubro, MapaVersion, Rubro

from .base import BANCO, PER, RENTA, Nucleo, ajustes, escenario, nucleo, sql_dueno

MAYOR = dict(tipo="resultados", naturaleza="deudora", agrupador_sat="610", clase_flujo="operacion")


@ajustes
class SieteReglas(Nucleo, TestCase):
    @classmethod
    def setUpTestData(cls):
        nucleo(cls)

    def rechazo(self, esperado, **datos):
        with self.assertRaises(ErrorCatalogo) as cm:
            crear_cuenta(**datos)
        self.assertEqual(cm.exception.codigo, esperado, cm.exception.mensaje)
        return cm.exception

    def test_mascara_3_2_3(self):
        for texto, esperado in (("105-01-001", "105-01-001"), ("10501001", "105-01-001"), ("105.01.001", "105-01-001"), ("105 01 001", "105-01-001"),
                                ("105", "105-00-000"), ("105-01", "105-01-000"), ("10501", "105-01-000")):
            self.assertEqual(normalizar_codigo(texto), esperado)
        for malo in ("", "1", "1050", "105-0", "ABC", "105-00-001", "000-01-000", "105-01-0011"):
            with self.subTest(malo), self.assertRaises(ErrorCatalogo) as cm:
                normalizar_codigo(malo)
            self.assertEqual(cm.exception.codigo, "CAT-2")
        self.assertEqual([catalogo.nivel_de(c) for c in ("102-00-000", "102-01-000", "102-01-001")], [1, 2, 3])
        self.assertEqual(catalogo.ancestros("102-01-001"), ["102-01-001", "102-01-000", "102-00-000"])

    def test_regla_1_naturaleza_y_tipo_heredados(self):
        with self.ctx(rol="contador"):
            self.rechazo("CAT-1", codigo="601-55", nombre="Capacitación", naturaleza="acreedora")
            self.rechazo("CAT-1", codigo="601-55", nombre="Capacitación", tipo="activo")
            self.rechazo("CAT-1", codigo="610", nombre="Otros gastos", agrupador_sat="610", clase_flujo="operacion")   # el mayor los define
            c = crear_cuenta(codigo="601-55", nombre="Capacitación")
            self.assertEqual((c.tipo, c.naturaleza, c.agrupador_sat, c.clase_flujo, c.nivel, c.padre_id, c.afectable),
                             ("resultados", "deudora", "601", "operacion", 2, "601-00-000", True))
            self.assertFalse(c.pendiente_mapeo)                                     # hereda el rubro de 601
            self.assertEqual(catalogo.rubro_efectivo(c.codigo), ("GASTOS_GENERALES", "N_GASTOS_GENERALES"))

    def test_regla_2_nivel_por_mascara_y_cuenta_superior(self):
        with self.ctx(rol="contador"):
            e = self.rechazo("CAT-2", codigo="610-01-001", nombre="Sin superior")
            self.assertIn("610-01-000", e.mensaje)
            self.rechazo("CAT-2", codigo="6101", nombre="Mal código")
            self.rechazo("CAT-2", codigo=BANCO, nombre="Repetida")
            crear_cuenta(codigo="610", nombre="Otros gastos", **MAYOR)
            crear_cuenta(codigo="610-01", nombre="Varios")
            c = crear_cuenta(codigo="610-01-001", nombre="Varios menores")
            self.assertEqual((c.nivel, c.padre_id), (3, "610-01-000"))
            # Sólo el último nivel es afectable: al recibir subcuenta, la superior queda acumulativa.
            self.assertEqual(list(Cuenta.objects.filter(codigo__startswith="610").values_list("codigo", "afectable")),
                             [("610-00-000", False), ("610-01-000", False), ("610-01-001", True)])
        with self.assertRaises(DatabaseError), transaction.atomic():                # la base repite la regla
            sql_dueno(self.a, "INSERT INTO @.cuenta (codigo, nombre, nivel, padre, tipo, naturaleza, afectable, agrupador_sat, clase_flujo, creada_por) "
                              "VALUES ('611-01-001', 'x', 2, NULL, 'activo', 'deudora', true, '611', 'operacion', 'x')")
        with self.assertRaises(DatabaseError), transaction.atomic():
            sql_dueno(self.a, "UPDATE @.cuenta SET afectable = true WHERE codigo = '610-01-000'")

    def test_regla_3_agrupador_del_sat_obligatorio(self):
        with self.ctx(rol="contador"):
            sin = dict(MAYOR, agrupador_sat=None)
            self.rechazo("CAT-3", codigo="610", nombre="Otros gastos", **sin)
            for malo in ("61", "610.1", "seiscientos", "610-01"):
                self.rechazo("CAT-3", codigo="610", nombre="Otros gastos", **dict(MAYOR, agrupador_sat=malo))
            self.rechazo("CAT-3", codigo="610", nombre="Otros gastos", **dict(MAYOR, clase_flujo="otra"))
            self.assertEqual(crear_cuenta(codigo="601-56", nombre="Limpieza", agrupador_sat="601.56").agrupador_sat, "601.56")

    def test_regla_4_sin_nombres_repetidos_bajo_la_misma_superior(self):
        with self.ctx(rol="contador"):
            self.rechazo("CAT-4", codigo="601-55", nombre="renta")                 # ya existe 601-02 Renta
            self.rechazo("CAT-4", codigo="601-55", nombre="  PAPELERIA ")           # sin acentos ni mayúsculas
            self.rechazo("CAT-4", codigo="601-55", nombre=" ")
            self.assertTrue(crear_cuenta(codigo="501-02", nombre="Renta"))           # bajo otra superior sí
            with self.assertRaises(ErrorCatalogo) as cm:
                catalogo.renombrar_cuenta("601-03-000", "Renta")
            self.assertEqual(cm.exception.codigo, "CAT-4")
            catalogo.renombrar_cuenta("601-03-000", "Mantenimiento de equipo")
            self.assertEqual(Cuenta.objects.get(codigo="601-03-000").nombre, "Mantenimiento de equipo")

    def test_regla_5_inactivar_en_vez_de_borrar(self):
        with self.ctx(rol="contador"):
            with self.assertRaises(ErrorCatalogo) as cm:
                catalogo.borrar_cuenta(RENTA)
            self.assertEqual(cm.exception.codigo, "CAT-5")
            with self.assertRaises(ErrorCatalogo) as cm:
                catalogo.cambiar_estado_cuenta("601-00-000", False)                 # con subcuentas activas
            self.assertEqual(cm.exception.codigo, "CAT-5")
            catalogo.cambiar_estado_cuenta(RENTA, False)
            self.assertEqual(Cuenta.objects.get(codigo=RENTA).estado, "inactiva")
            with self.assertRaises(DatabaseError), transaction.atomic():           # ni el rol web con SQL
                Cuenta.objects.filter(codigo=RENTA).delete()
        with self.ctx():
            self.assertRechazo("C06", "La cuenta 601-02-000 está inactiva.", self.simple())
            with self.assertRaises(ErrorCatalogo):
                catalogo.cambiar_estado_cuenta(RENTA, True)                         # sólo el contador reactiva
        with self.ctx(rol="contador"):
            catalogo.cambiar_estado_cuenta(RENTA, True)
        with self.ctx():
            self.assertTrue(self.val(self.simple()).nuevo)

    def test_regla_6_sin_subcuentas_sobre_cuentas_con_movimientos(self):
        with self.ctx():
            self.val(self.simple())                                                 # 601-02-000 Renta ya tiene movimientos
        with self.ctx(rol="contador"):
            e = self.rechazo("CAT-6", codigo="601-02-001", nombre="Renta de bodega")
            self.assertIn("reclasificar", e.mensaje)
            self.assertTrue(Cuenta.objects.get(codigo=RENTA).afectable)
        with self.assertRaises(DatabaseError) as cm, transaction.atomic():         # segunda barrera en la base
            sql_dueno(self.a, "INSERT INTO @.cuenta (codigo, nombre, nivel, padre, tipo, naturaleza, afectable, agrupador_sat, clase_flujo, creada_por) "
                              "VALUES ('601-02-001', 'x', 3, '601-02-000', 'resultados', 'deudora', true, '601', 'operacion', 'x')")
        self.assertIn("no admite subcuentas", str(cm.exception))
        with self.assertRaises(DatabaseError), transaction.atomic():               # con movimientos no cambia de naturaleza
            sql_dueno(self.a, "UPDATE @.cuenta SET naturaleza = 'acreedora' WHERE codigo = %s", [RENTA])

    def test_regla_7_resultados_solo_el_contador(self):
        with self.ctx(rol="auxiliar"):
            e = self.rechazo("CAT-7", codigo="601-55", nombre="Capacitación")
            self.assertIn("sólo el contador", e.mensaje)
            self.rechazo("CAT-7", codigo="401-08", nombre="Otros ingresos")
            c = crear_cuenta(codigo="102-01-003", nombre="Banco MXN 3")            # balance: el auxiliar sí puede
            self.assertEqual((c.tipo, c.creada_por), ("activo", "aux_a"))
            with self.assertRaises(ErrorCatalogo):
                crear_cuenta(codigo="102-01-004", nombre="Con rubro", rubro_b3="EFECTIVO", rubro_b3_2028="N_EFECTIVO")   # el rubro lo asigna el contador
        with self.ctx(rol="fiscalista"):
            self.rechazo("CAT-7", codigo="102-01-005", nombre="Banco MXN 5")
        with self.ctx(rol="contador"):
            self.assertEqual(crear_cuenta(codigo="601-55", nombre="Capacitación").tipo, "resultados")
            self.assertEqual(Bitacora.objects.filter(evento="CUENTA_ALTA").count(), 2 + 2)     # 2 de aquí + 2 subcuentas de terceros


@ajustes
class PlantillaYMapa(Nucleo, TestCase):
    @classmethod
    def setUpTestData(cls):
        escenario(cls)

    def test_plantilla_base_y_doble_mapa(self):
        with self.ctx(rol="auxiliar"):
            with self.assertRaises(ErrorCatalogo):
                catalogo.aplicar_plantilla("base")                                  # la elige el contador
        with self.ctx(rol="contador"):
            n = catalogo.aplicar_plantilla("base")
            self.assertEqual((n, Cuenta.objects.count()), (71, 71))
            self.assertEqual(Cuenta.objects.filter(nivel=1).count(), 25)
            self.assertEqual(Cuenta.objects.filter(nivel=1, afectable=True).count(), 0)
            for c in Cuenta.objects.exclude(nivel=1):
                self.assertEqual((c.tipo, c.naturaleza), (c.padre.tipo, c.padre.naturaleza), c.codigo)
            self.assertEqual(Cuenta.objects.filter(codigo__in=["105-01-000", "201-01-000", "205-02-000"], afectable=False).count(), 3)
            self.assertEqual(sorted(ControlTercero.objects.values_list("rol", "cuenta_padre_id")),
                             [("anticipo_cliente", "206-01-000"), ("cliente", "105-01-000"), ("proveedor", "201-01-000"), ("socio", "205-02-000")])
            # DEC-36 · cada cuenta mapeada lleva rubro en las dos presentaciones.
            v = MapaVersion.objects.get()
            self.assertEqual((v.version, v.estado), (1, "borrador"))
            presentacion = dict(Rubro.objects.values_list("clave", "presentacion"))
            for m in MapaRubro.objects.all():
                self.assertEqual((presentacion[m.rubro_b3_id], presentacion[m.rubro_b3_2028_id]), ("B3", "B3_2028"))
            self.assertEqual(catalogo.cuentas_sin_mapa(), [])
            self.assertEqual(catalogo.rubro_efectivo("102-01-001"), ("EFECTIVO", "N_EFECTIVO"))
            self.assertEqual(catalogo.rubro_efectivo("205-02-000"), ("PRESTAMOS", "N_PRESTAMOS"))      # la subcuenta difiere del mayor
            with self.assertRaises(ErrorCatalogo):
                catalogo.aplicar_plantilla("base")                                  # sólo sobre catálogo vacío
        with self.ctx(self.b, rol="contador"):
            self.assertEqual(Cuenta.objects.count(), 0)                             # la otra empresa sigue sin catálogo

    def test_versiones_del_mapa_borrador_aprobado_sustituido(self):
        with self.ctx(rol="contador"):
            catalogo.aplicar_plantilla("base")
        with self.ctx(rol="auxiliar"):
            with self.assertRaises(ErrorCatalogo):
                catalogo.aprobar_mapa()
            with self.assertRaises(ErrorCatalogo):
                catalogo.asignar_rubro("601-20-000", "RESULTADO_FINANCIERO", "N_RESULTADO_FINANCIERO")
        with self.ctx(rol="contador"):
            v1 = catalogo.aprobar_mapa()
            self.assertEqual((v1.version, v1.estado, v1.aprobado_por), (1, "aprobado", "contador"))
            with self.assertRaises(ErrorCatalogo):
                catalogo.aprobar_mapa()                                             # no hay borrador
            with self.assertRaises(ErrorCatalogo):
                catalogo.asignar_rubro("601-20-000", "N_RESULTADO_FINANCIERO", "RESULTADO_FINANCIERO")    # presentaciones cruzadas
            v2 = catalogo.asignar_rubro("601-20-000", "RESULTADO_FINANCIERO", "N_RESULTADO_FINANCIERO", "Comisiones al RIF")
            self.assertEqual((v2.version, v2.estado), (2, "borrador"))
            self.assertEqual(catalogo.rubro_efectivo("601-20-000"), ("RESULTADO_FINANCIERO", "N_RESULTADO_FINANCIERO"))
            self.assertEqual(catalogo.rubro_efectivo("601-02-000"), ("GASTOS_GENERALES", "N_GASTOS_GENERALES"))   # el resto se copió
            self.assertEqual(catalogo.rubro_efectivo("601-20-000", version=v1), ("GASTOS_GENERALES", "N_GASTOS_GENERALES"))   # v1 no cambió
            catalogo.aprobar_mapa()
            self.assertEqual(list(MapaVersion.objects.values_list("version", "estado")), [(1, "sustituido"), (2, "aprobado")])
            self.assertEqual(Bitacora.objects.filter(evento="MAPA_APROBADO").count(), 2)

    def test_cuenta_sin_rubro_queda_pendiente_de_mapeo(self):
        with self.ctx(rol="contador"):
            catalogo.aplicar_plantilla("base")
            catalogo.aprobar_mapa()
            crear_cuenta(codigo="610", nombre="Otros gastos", **MAYOR)
            c = crear_cuenta(codigo="610-01", nombre="Varios")
            self.assertTrue(c.pendiente_mapeo)
            self.assertEqual([x.codigo for x in catalogo.cuentas_sin_mapa()], ["610-01-000"])
            catalogo.asignar_rubro("610-00-000", "GASTOS_GENERALES", "N_GASTOS_GENERALES")
            self.assertEqual(catalogo.cuentas_sin_mapa(), [])
            self.assertFalse(Cuenta.objects.get(codigo="610-01-000").pendiente_mapeo)
            con = crear_cuenta(codigo="611", nombre="Gastos de venta", rubro_b3="GASTOS_GENERALES", rubro_b3_2028="N_GASTOS_GENERALES",
                               **dict(MAYOR, agrupador_sat="602"))
            self.assertFalse(con.pendiente_mapeo)


CSV_CONTPAQI = """Código,Nombre,Tipo,Cuenta superior,Agrupador,Moneda
10000000,Caja,Activo Deudora,,101,MXN
10001000,Caja chica,A,10000000,101.01,
10200000,Bancos,Activo Deudora,,102,
102-01-000,Bancos nacionales,Activo Deudora,102-00-000,102.01,
102-01-001,BBVA 0123,Activo Deudora,102-01-000,102.01,MXN
102-02-000,Bancos extranjeros,Activo Deudora,102-00-000,102.02,USD
201-00-000,Proveedores,Pasivo Acreedora,,201,
201-01-000,Proveedores nacionales,D,201-00-000,201.01,
401-00-000,Ingresos,Resultados Acreedora,,401,
401-01-000,Ventas 16 %,H,401-00-000,401.01,
10200000,Bancos repetida,Activo Deudora,,102,
105-01-001,Cliente sin superior,Activo Deudora,105-01-000,105.01,
601-00-000,Gastos generales,Resultados Deudora,,6O1,
602-00-000,Gastos de venta,Gasto raro,,602,
1234,Código corto,Activo Deudora,,101,
102-01-002,Otro banco,Activo Deudora,101-00-000,102.01,
102-01-003,BBVA 0123,Activo Deudora,102-01-000,102.01,
102-01-004,Naturaleza distinta,Pasivo Acreedora,102-01-000,102.01,
"""


@ajustes
class ImportacionContpaqi(Nucleo, TestCase):
    @classmethod
    def setUpTestData(cls):
        escenario(cls)

    def test_importa_lo_bueno_y_aisla_cada_fila_con_su_motivo(self):
        with self.ctx(rol="auxiliar"):
            with self.assertRaises(ErrorCatalogo):
                catalogo.importar_contpaqi("catalogo.csv", CSV_CONTPAQI.encode())
        with self.ctx(rol="contador"):
            r = catalogo.importar_contpaqi("catalogo.csv", CSV_CONTPAQI.encode())
            self.assertEqual(r["creadas"], ["100-00-000", "102-00-000", "201-00-000", "401-00-000", "100-01-000", "102-01-000", "102-02-000",
                                            "201-01-000", "401-01-000", "102-01-001"])
            motivos = {fila: motivo for fila, _, motivo in r["aisladas"]}
            self.assertEqual(sorted(motivos), [12, 13, 14, 15, 16, 17, 18, 19])
            self.assertIn("repetido", motivos[12])
            self.assertIn("cuenta superior", motivos[13])
            self.assertIn("Agrupador", motivos[14])
            self.assertIn("no reconocido", motivos[15])
            self.assertIn("máscara", motivos[16])
            self.assertIn("no corresponde", motivos[17])
            self.assertIn("Ya existe una cuenta llamada", motivos[18])
            self.assertIn("hereda", motivos[19])
            c = Cuenta.objects.get(codigo="102-01-001")
            self.assertEqual((c.nombre, c.tipo, c.naturaleza, c.agrupador_sat, c.clase_flujo, c.afectable, c.nivel),
                             ("BBVA 0123", "activo", "deudora", "102.01", "efectivo", True, 3))
            self.assertEqual(Cuenta.objects.get(codigo="102-02-000").moneda, "USD")
            self.assertEqual(list(Cuenta.objects.filter(afectable=False).values_list("codigo", flat=True)),
                             ["100-00-000", "102-00-000", "102-01-000", "201-00-000", "401-00-000"])
            self.assertEqual(sorted(EquivalenciaExterna.objects.values_list("codigo_externo", "cuenta_id")),
                             [("10000000", "100-00-000"), ("10001000", "100-01-000"), ("10200000", "102-00-000")])
            # El archivo queda como original inmutable, y las importadas esperan rubro.
            self.assertEqual(FuenteArchivo.objects.get().origen, "catalogo_contpaqi")
            self.assertEqual(len(catalogo.cuentas_sin_mapa()), 5)
            ev = Bitacora.objects.filter(evento="CATALOGO_IMPORTADO").first()
            self.assertEqual((ev.detalle["creadas"], len(ev.detalle["aisladas"])), (10, 8))
            # Repetir la carga no duplica nada (regla 6 de CLAUDE.md).
            r2 = catalogo.importar_contpaqi("catalogo.csv", CSV_CONTPAQI.encode())
            self.assertEqual((r2["creadas"], Cuenta.objects.count(), FuenteArchivo.objects.count()), ([], 10, 1))

    def test_importa_excel(self):
        from openpyxl import Workbook
        wb = Workbook()
        ws = wb.active
        for fila in (["Código", "Nombre", "Tipo", "Superior", "Agrupador SAT"], ["101-00-000", "Caja", "A", None, 101],
                     ["101-01-000", "Caja chica", "A", "101-00-000", "101.01"], ["301-00-000", "Capital social", "Capital Acreedora", "", "301"]):
            ws.append(fila)
        buf = io.BytesIO()
        wb.save(buf)
        with self.ctx(rol="contador"):
            r = catalogo.importar_contpaqi("catalogo.xlsx", buf.getvalue())
            self.assertEqual((r["creadas"], r["aisladas"]), (["101-00-000", "301-00-000", "101-01-000"], []))
            self.assertEqual(Cuenta.objects.get(codigo="301-00-000").clase_flujo, "financiamiento")
            with self.assertRaises(ErrorCatalogo):
                catalogo.importar_contpaqi("otro.csv", b"a,b\n1,2\n")              # sin las columnas obligatorias
