"""F07 · Cierre mensual (M13 · B-27), reapertura (M31 · DEC-40 · A57) y documento tardío (§10.7), sobre Diciembre V4.

Cifras de aceptación (laboratorio, casos1.py): diciembre cierra con resultado 11,650.00 y por pagar 4,760.00. Llega F-9001
de STM (28/12, 2,000 + 320 de IVA). Opción A: reapertura → v2 con resultado 9,650.00 y por pagar 7,080.00, y v1 se conserva.
Opción B: diciembre intacto y la póliza de enero rotulada «afectó periodo anterior».
"""
import threading
from datetime import date
from decimal import Decimal as D
from unittest import mock

from django.db import connection, transaction
from django.db.utils import DatabaseError
from django.test import TestCase, TransactionTestCase, override_settings

from despacho.contexto import contexto_empresa
from despacho.esquemas import eliminar_todas_las_estructuras
from despacho.respaldo import TABLAS
from libro import activos, bancos, cartera, cierre, clasificacion, consultas, contabilidad, estados, periodos, preparacion
from libro.cierre import ErrorCierre
from libro.contabilidad import Rechazo, clave_idempotente, contabilizar, huella_propuesta, linea, propuesta
from libro.escenario_v4 import YO
from libro.ingesta import registrar_cfdi
from libro.models import (Bitacora, Cierre, DocumentoCartera, DocumentoTardio, PendienteCierre, Periodo, Poliza, PolizaPeriodoAnterior,
                          Propuesta, Reapertura)
from libro.periodos import ErrorPeriodo
from libro.sintetico import concepto, uuid_sintetico, xml_cfdi

from .base import BANCO, MIC, PER, RENTA, SNO, Nucleo, ajustes, cliente, nucleo, sql_dueno
from .test_bancos_dicv4 import dicv4
from .test_cartera import _ctx

HOY = override_settings(FECHA_OPERATIVA="2027-01-08")
ENE = "2027-01"
G, S, A9, GASTO, V, I9 = "105-01-001", "201-01-001", "119-01-000", "601-03-000", "401-01-000", "209-01-000"
C03 = "Diciembre 2026 está cerrado. Solicita reapertura."


def preparar_cierre(obj, periodo=PER, empresa=None):
    """Lo que hace el contador antes de liberar: declara que no hay activos fijos, da sustento a la fuente ausente y
    documenta cada seguimiento. Devuelve la lista como queda."""
    empresa = empresa or obj.b
    with _ctx(obj, "contador", periodo, empresa):
        L = cierre.lista(periodo)
        if any(c.clave == "activos" and c.bloquea for c in L.controles):
            activos.declarar(periodo, "sin_activos", "La empresa no tiene activos fijos")
            L = cierre.lista(periodo)
        for c in L.bloqueos:
            if c.sustentable:
                cierre.documentar(periodo, c.clave, f"Fuente ausente con sustento: {c.control}", "Correo del cliente del 08/01/2027")
        for c in cierre.lista(periodo).por_documentar:
            cierre.documentar(periodo, c.clave, f"Revisado con el cliente: {c.control}")
        return cierre.lista(periodo)


def libera(obj, periodo=PER, empresa=None):
    empresa = empresa or obj.b
    L = preparar_cierre(obj, periodo, empresa)
    with _ctx(obj, "contador", periodo, empresa):
        return cierre.liberar(periodo, periodo, L.huella)


def f9001(obj, fecha=date(2026, 12, 28), **extra):
    """El documento tardío del laboratorio: F-9001 de STM, 2,000.00 + 320.00 de IVA, a plazo."""
    return propuesta("diario", fecha, "F-9001 PPD de Suministros Técnicos Mitras", ("PROVISION", "uuid-F-9001", 1, "F-9001"),
                     [linea(GASTO, debe="2000.00"), linea(A9, debe="320.00"), linea(S, haber="2320.00", documento="F-9001")],
                     evidencia="CFDI F-9001 recibido el 12/01/2027",
                     altas=[dict(tipo="CXP", folio="F-9001", tercero_id=obj.t["STM"], cuenta=S, total="2320.00", iva="320.00", metodo="PPD")], **extra)


def publica(obj, p, rol="auxiliar", periodo=PER, empresa=None, clave="F-9001"):
    empresa = empresa or obj.b
    with _ctx(obj, rol, periodo, empresa):
        return contabilizar(p, clave_idem=clave_idempotente(empresa.rfc, "F07", clave), huella_vista=huella_propuesta(p), rfc_ruta=empresa.rfc,
                            periodo=periodo)


def reabre(obj, periodo=PER, empresa=None):
    """Solicitud del auxiliar y firma del contador (sin efecto externo basta una)."""
    empresa = empresa or obj.b
    with _ctx(obj, "auxiliar", periodo, empresa):
        r = cierre.solicitar_reapertura(periodo, "Llegó F-9001 de STM fechada el 28/12", "CFDI F-9001 por 2,320.00",
                                        "Resultado −2,000.00; por pagar +2,320.00")
    with _ctx(obj, "contador", periodo, empresa):
        return cierre.autorizar_reapertura(r.id)


def eventos(*nombres):
    return list(Bitacora.objects.filter(evento__in=nombres).order_by("id").values_list("evento", flat=True))


class Base(Nucleo, TestCase):
    @classmethod
    def setUpTestData(cls):
        dicv4(cls)

    def con(self, rol="contador", periodo=PER, empresa=None):
        return _ctx(self, rol, periodo, empresa or self.b)

    def assertError(self, codigo, fn, *a, clase=ErrorCierre, **k):
        with self.assertRaises(clase) as cm:
            fn(*a, **k)
        self.assertEqual(cm.exception.codigo, codigo, cm.exception.mensaje)
        return cm.exception


@ajustes
@HOY
class ListaDeCierre(Base):
    def test_cuatro_categorias_sobre_diciembre_v4(self):
        with self.con():
            L = cierre.lista(PER)
            por = {c.clave: c for c in L.controles}
            self.assertEqual([c.clave for c in L.bloqueos], ["activos"])                 # falta la ficha o la declaración (HZ-19)
            self.assertEqual({c.clave for c in L.fiscales}, {"rep", "perfil"})
            self.assertEqual(por["banco|102-01-001|transito"].categoria, "seguimiento")
            self.assertIn("CH-0012 4,640.00", por["banco|102-01-001|transito"].resultado)
            self.assertIn("1,500.00 en 205-99-000", por["por_identificar"].resultado)
            self.assertEqual((por["cobertura|emitido|sin_datos"].categoria, por["cierre_anual"].categoria), ("seguimiento", "seguimiento"))
            self.assertEqual({c.clave.split("|")[0] for c in L.controles if c.categoria == "aviso"}, {"estados", "concentracion"})
            self.assertEqual(por["balanza"].resultado, "Cuadra: cargos = abonos = 179,077.04 en 30 póliza(s); saldos finales 134,180.00.")
            self.assertEqual(por["cartera"].resultado, "Coincide en 7 subcuenta(s): por cobrar 17,200.00, por pagar 4,760.00.")
            self.assertEqual((por["balanza"].categoria, por["cartera"].categoria, por["layout"].categoria), ("ok", "ok", "ok"))
            self.assertEqual((L.estado, L.liberable, L.fiscal), ("En preparación", False, "preliminar"))
            self.assertEqual(L.cifras, dict(resultado="11650.00", resultado_acumulado="11350.00", activo="95530.00", pasivo="64180.00",
                                            capital="31350.00", por_cobrar="17200.00", por_pagar="4760.00", movimientos="179077.04", polizas=30))
            self.assertEqual(Cierre.objects.count() + PendienteCierre.objects.count(), 0)   # calcular la lista no escribe

    def test_un_bloqueo_de_integridad_no_se_documenta_y_no_deja_liberar(self):
        with self.con():
            L = cierre.lista(PER)
            e = self.assertError("CIE-1", cierre.liberar, PER, PER, L.huella)
            self.assertIn("1 bloqueo(s) de integridad", e.mensaje)
            self.assertError("CIE-DOC", cierre.documentar, PER, "activos", "Lo vemos después")
            self.assertEqual((Periodo.objects.get(anio_mes=PER).estado, Cierre.objects.count()), ("abierto", 0))
            self.assertEqual(Bitacora.objects.filter(evento="CIERRE_DETENIDO").first().detalle["codigo"], "CIE-1")

    def test_seguimiento_se_documenta_con_nombre_y_sin_documentar_no_se_libera(self):
        with self.con():
            activos.declarar(PER, "sin_activos", "La empresa no tiene activos fijos")
            L = cierre.lista(PER)
            self.assertEqual((L.bloqueos, len(L.por_documentar) > 0), ([], True))
            e = self.assertError("CIE-2", cierre.liberar, PER, PER, L.huella)
            self.assertIn("falta documentar", e.mensaje)
        with self.con("auxiliar"):
            self.assertError("CIE-PERMISO", cierre.documentar, PER, "por_identificar", "El cliente identifica el depósito en enero")
        with self.con():
            self.assertError("CIE-DOC", cierre.documentar, PER, "por_identificar", "  ")
            self.assertError("CIE-DOC", cierre.documentar, PER, "balanza", "No hay nada que documentar")
            d = cierre.documentar(PER, "por_identificar", "El cliente identifica el depósito en enero", "Correo del 05/01/2027")
            self.assertEqual((d.documentado_por, d.categoria), ("contador", "seguimiento"))
            self.assertEqual(cierre.documentar(PER, "por_identificar", "El cliente identifica el depósito en enero", "Correo del 05/01/2027").id, d.id)
            c = next(x for x in cierre.lista(PER).controles if x.clave == "por_identificar")
            self.assertEqual((c.documentado, c.por_documentar, c.efectiva), (True, False, "seguimiento"))
            self.assertEqual(Bitacora.objects.filter(evento="CIERRE_DOCUMENTADO").count(), 1)
            self.assertEqual(Bitacora.objects.filter(evento="PERMISO_DENEGADO", detalle__permiso="documentar_cierre").count(), 1)

    def test_factura_vencida_documentada_no_bloquea(self):
        """§10.6: una factura vencida reconocida es seguimiento, no integridad."""
        p = propuesta("diario", date(2026, 12, 2), "A-190 PPD vencida", ("PROVISION", "uuid-A-190", 1, "A-190"),
                      [linea(G, debe="1160.00", documento="A-190"), linea(V, haber="1000.00"), linea(I9, haber="160.00")], evidencia="CFDI A-190",
                      altas=[dict(tipo="CXC", folio="A-190", tercero_id=self.t["GAN"], cuenta=G, total="1160.00", iva="160.00", metodo="PPD",
                                  vence="2026-12-17")])
        publica(self, p, clave="A-190")
        with self.con():
            c = next(x for x in cierre.lista(PER).controles if x.clave == "vencidas|CXC")
            self.assertEqual((c.categoria, c.bloquea, c.por_documentar), ("seguimiento", False, True))
            self.assertIn("A-190 1,160.00 (14 día(s))", c.resultado)                      # vencida al 31/12
        L = preparar_cierre(self)
        with self.con():
            self.assertEqual((L.bloqueos, L.por_documentar, L.liberable), ([], [], True))
            c = cierre.liberar(PER, PER, L.huella)
            fila = next(x for x in c.lista if x["clave"] == "vencidas|CXC")
            self.assertEqual((fila["efectiva"], fila["documentado_por"]), ("seguimiento", "contador"))
            self.assertEqual((c.cifras["por_cobrar"], Periodo.objects.get(anio_mes=PER).estado), ("18360.00", "cerrado"))

    def test_descuadre_cartera_distinta_del_mayor_y_layout_bloquean(self):
        preparar_cierre(self)
        with self.con():
            self.assertTrue(cierre.lista(PER).liberable)
        # Una línea alterada por fuera del servicio (sólo posible quitando las barreras de la base): la póliza deja de cuadrar.
        with transaction.atomic():
            sql_dueno(self.b, "ALTER TABLE @.poliza_linea DISABLE TRIGGER USER")
            sql_dueno(self.b, "UPDATE @.poliza_linea SET debe = debe + 1 WHERE id = (SELECT min(id) FROM @.poliza_linea WHERE debe > 0 AND cuenta = %s)", [S])
        with self.con():
            L = cierre.lista(PER)
            claves = {c.clave: c for c in L.bloqueos}
            self.assertIn("balanza", claves)
            self.assertIn("descuadrada", claves["balanza"].resultado)
            self.assertIn("cartera", claves)                                             # y la subcuenta ya no es la suma de sus documentos
            self.assertIn("201-01-001", claves["cartera"].resultado)
            self.assertError("CIE-DOC", cierre.documentar, PER, "balanza", "Se corrige después", "Oficio")
            self.assertError("CIE-1", cierre.liberar, PER, PER, L.huella)
            self.assertEqual(Periodo.objects.get(anio_mes=PER).estado, "abierto")

    def test_aplicacion_distinta_del_layout_bloquea(self):
        L = preparar_cierre(self)
        with self.con(), mock.patch.object(bancos, "verificar_layout",
                                           return_value=["M-0105: I-03 aplicó a A-101 6,000.00 y el layout v2 dice A-102 6,000.00"]):
            L2 = cierre.lista(PER)
            self.assertEqual([(c.clave, c.sustentable) for c in L2.bloqueos], [("layout", False)])
            e = self.assertError("CIE-1", cierre.liberar, PER, PER, L.huella)
            self.assertIn("Aplicación = layout: M-0105", e.mensaje)

    def test_fuente_ausente_bloquea_hasta_que_el_contador_da_sustento(self):
        """Enero no tiene estado bancario: fuente esencial ausente. Con sustento documentado pasa a seguimiento."""
        libera(self)
        publica(self, propuesta("egreso", date(2027, 1, 5), "Comisión de enero", ("MANUAL", "ene-1", 1), [linea(RENTA, debe="100.00"),
                                                                                                           linea(BANCO, haber="100.00")],
                          evidencia="Estado de cuenta"), periodo=ENE, clave="ene-1")
        with self.con(periodo=ENE):
            L = cierre.lista(ENE)
            c = next(x for x in L.controles if x.clave == "banco|102-01-001|fuente")
            self.assertEqual((c.categoria, c.sustentable, c.bloquea), ("integridad", True, True))
            self.assertError("CIE-DOC", cierre.documentar, ENE, c.clave, "El banco no ha emitido el estado")          # sin sustento no
            cierre.documentar(ENE, c.clave, "El banco no ha emitido el estado", "Oficio del banco 2027/014")
            c = next(x for x in cierre.lista(ENE).controles if x.clave == "banco|102-01-001|fuente")
            self.assertEqual((c.categoria, c.efectiva, c.bloquea), ("integridad", "seguimiento", False))


@ajustes
@HOY
class Liberacion(Base):
    def test_liberar_pide_el_periodo_y_la_huella_y_congela(self):
        L = preparar_cierre(self)
        with self.con("auxiliar"):
            self.assertError("CIE-PERMISO", cierre.liberar, PER, PER, L.huella)
        with self.con():
            self.assertEqual(L.estado, "Conciliada")
            self.assertError("CIE-CONFIRMA", cierre.liberar, PER, "diciembre", L.huella)
            self.assertError("CIE-HUELLA", cierre.liberar, PER, PER, "0" * 64)
            self.assertEqual((Periodo.objects.get(anio_mes=PER).estado, Cierre.objects.count()), ("abierto", 0))
            c = cierre.liberar(PER, PER, L.huella)
            self.assertEqual((c.version, c.estado, c.fiscal, c.cerrado_por, c.hash_balanza), (1, "cerrado", "preliminar", "contador", L.hash_balanza))
            self.assertEqual((c.cifras["resultado"], c.cifras["por_pagar"], c.cifras["por_cobrar"], c.cifras["movimientos"], c.cifras["polizas"]),
                             ("11650.00", "4760.00", "17200.00", "179077.04", 30))
            self.assertEqual((c.balanza["debe"], c.balanza["haber"], c.balanza["final_d"]), ("179077.04", "179077.04", "134180.00"))
            self.assertEqual(len(c.lista), len(L.controles))
            self.assertEqual(Periodo.objects.get(anio_mes=PER).estado, "cerrado")
            self.assertTrue(cierre.integro(c))
            L2 = cierre.lista(PER)
            self.assertEqual((L2.estado, L2.integro, L2.liberable), ("Cerrada v1", True, False))
            self.assertError("CIE-ESTADO", cierre.liberar, PER, PER, L.huella)            # repetir el clic no crea otro cierre
            self.assertError("CIE-ESTADO", cierre.documentar, PER, "por_identificar", "Nota tardía")
            self.assertEqual(Cierre.objects.count(), 1)
            self.assertEqual(eventos("PERIODO_CERRADO", "CIERRE_LIBERADO"), ["PERIODO_CERRADO", "CIERRE_LIBERADO"])
            d = Bitacora.objects.get(evento="CIERRE_LIBERADO").detalle
            self.assertEqual((d["version"], d["hash_balanza"], d["fiscal"], d["sustituye"]), (1, c.hash_balanza, "preliminar", None))

    def test_periodo_cerrado_rechaza_polizas_con_c03_y_no_se_reabre_de_un_golpe(self):
        libera(self)
        with self.con("auxiliar"):
            self.assertRechazo("C03", C03, f9001(self), empresa=self.b)
        with self.con():
            self.assertRechazo("C03", C03, f9001(self), empresa=self.b)                   # tampoco el contador
            e = self.assertError("PER-CIERRE", periodos.reabrir_periodo, PER, "Corrección rápida", clase=ErrorPeriodo)
            self.assertIn("solicitud de reapertura", e.mensaje)
            self.assertEqual((Periodo.objects.get(anio_mes=PER).estado, Cierre.objects.get().estado), ("cerrado", "cerrado"))

    def test_barreras_de_la_base_sobre_el_cierre(self):
        c = libera(self)
        for sql in ("UPDATE @.cierre SET hash_balanza = repeat('0', 64) WHERE id = %s", "UPDATE @.cierre SET cifras = '{}'::jsonb WHERE id = %s",
                    "DELETE FROM @.cierre WHERE id = %s", "UPDATE @.cierre SET estado = 'sustituido' WHERE id = %s"):
            with self.assertRaises(DatabaseError, msg=sql), transaction.atomic():
                sql_dueno(self.b, sql, [c.id])
        with self.assertRaises(DatabaseError), transaction.atomic():                     # no nace un v2 sin reapertura
            sql_dueno(self.b, "INSERT INTO @.cierre (periodo, version, hash_balanza, balanza, lista, cifras, fiscal, cerrado_por, cerrado_en) "
                              "SELECT periodo, 2, hash_balanza, balanza, lista, cifras, fiscal, cerrado_por, cerrado_en FROM @.cierre WHERE id = %s", [c.id])
        d = sql_dueno(self.b, "SELECT id FROM @.pendiente_cierre ORDER BY id LIMIT 1")[0][0]
        for sql in ("UPDATE @.pendiente_cierre SET nota = 'otra' WHERE id = %s", "DELETE FROM @.pendiente_cierre WHERE id = %s"):
            with self.assertRaises(DatabaseError, msg=sql), transaction.atomic():
                sql_dueno(self.b, sql, [d])
        with self.con("auxiliar"):                                                        # el rol de la empresa no borra cierres
            with self.assertRaises(DatabaseError), transaction.atomic():
                Cierre.objects.all().delete()

    def test_aislamiento_el_cierre_de_una_empresa_no_existe_en_la_otra(self):
        libera(self)
        with self.con(empresa=self.a):
            self.assertEqual((Cierre.objects.count(), PendienteCierre.objects.count(), Periodo.objects.get(anio_mes=PER).estado), (0, 0, "abierto"))
            self.assertIsNone(cierre.vigente(PER))
        for tabla in ("cierre", "pendiente_cierre", "efecto_externo", "reapertura", "poliza_periodo_anterior", "documento_tardio",
                      "informe_diario", "hallazgo_resolucion", "paquete", "entrega"):
            self.assertIn(tabla, TABLAS)                                                  # y viajan en el respaldo del RFC

    def test_cierre_anual_propuesta_del_traspaso(self):
        with self.con():
            p = cierre.proponer_cierre_anual(2026)
            self.assertEqual((p["tipo"], p["fecha"], p["evento"]["tipo"], p["evento"]["origen"]), ("cierre", "2026-12-31", "CIERRE_ANUAL", "2026"))
            debe = sum((D(x.get("debe") or "0") for x in p["lineas"]), D("0"))
            haber = sum((D(x.get("haber") or "0") for x in p["lineas"]), D("0"))
            self.assertEqual(debe, haber)
            destino = [x for x in p["lineas"] if x["cuenta"].startswith("304")]
            self.assertEqual([(D(str(x.get("debe") or 0)), D(str(x["haber"]))) for x in destino], [(D("0"), D("11350.00"))])   # la utilidad acumulada va a capital
            self.assertEqual(Poliza.objects.filter(tipo="cierre").count(), 0)             # proponer no escribe


@ajustes
@HOY
class DocumentoTardioA(Base):
    """§10.7 opción A · Reapertura → F-9001 en su fecha → cierre v2 con tabla de diferencias; v1 se conserva."""

    def test_reapertura_v2_con_9650_y_7080_y_v1_conservada(self):
        v1 = libera(self)
        with self.con():
            e1, _ = estados.emitir(PER, estados.calcular(PER, "B3").hash, "B3")
        with self.con("auxiliar"):
            self.assertRechazo("C03", C03, f9001(self), empresa=self.b)
            self.assertError("REA-2", cierre.solicitar_reapertura, PER, "Llegó F-9001", "", "")
            r = cierre.solicitar_reapertura(PER, "Llegó F-9001 de STM fechada el 28/12", "CFDI F-9001 por 2,320.00",
                                            "Resultado −2,000.00; por pagar +2,320.00")
            self.assertEqual((r.estado, r.requiere_socio, r.solicitada_por, r.solicitada_rol), ("solicitada", False, "aux_b", "auxiliar"))
            self.assertError("REA-3", cierre.solicitar_reapertura, PER, "Otra vez", "CFDI", "Igual")
            self.assertError("CIE-PERMISO", cierre.autorizar_reapertura, r.id)
            self.assertEqual(cierre.lista(PER).estado, "Reapertura solicitada")
        with self.con():
            self.assertEqual(Periodo.objects.get(anio_mes=PER).estado, "cerrado")         # pedir no reabre
            r = cierre.autorizar_reapertura(r.id)                                         # nada salió del despacho: una firma
            self.assertEqual((r.estado, r.autorizada_por, r.cofirmada_por), ("reabierta", "contador", None))
            self.assertEqual((Periodo.objects.get(anio_mes=PER).estado, Cierre.objects.get(pk=v1.pk).estado), ("abierto", "reabierto"))
            L = cierre.lista(PER)
            self.assertEqual((L.cierre, L.anterior.id, L.estado), (None, v1.id, "Reabierta · Conciliada"))
            self.assertEqual(eventos("REAPERTURA_SOLICITADA", "REAPERTURA_AUTORIZADA", "REAPERTURA_EJECUTADA", "PERIODO_REABIERTO"),
                             ["REAPERTURA_SOLICITADA", "REAPERTURA_AUTORIZADA", "PERIODO_REABIERTO", "REAPERTURA_EJECUTADA"])
        res = publica(self, f9001(self))
        self.assertTrue(res.nuevo)
        with self.con():
            L = cierre.lista(PER)
            c = next(x for x in L.controles if x.clave == "estados|emision")
            self.assertEqual((c.efectiva, c.por_documentar), ("seguimiento", True))       # la emisión v1 ya no es el libro
            self.assertFalse(L.liberable)
        v2 = libera(self)
        with self.con():
            v1.refresh_from_db()
            self.assertEqual((v2.version, v2.estado, v2.sustituye_id, v2.motivo), (2, "cerrado", v1.id, "Llegó F-9001 de STM fechada el 28/12"))
            self.assertEqual((v2.cifras["resultado"], v2.cifras["por_pagar"], v2.cifras["polizas"]), ("9650.00", "7080.00", 31))
            self.assertEqual((v1.estado, v1.cifras["resultado"], v1.cifras["por_pagar"], v1.cifras["polizas"]), ("sustituido", "11650.00", "4760.00", 30))
            self.assertNotEqual(v1.hash_balanza, v2.hash_balanza)
            difs = {d["concepto"]: (d["antes"], d["ahora"], d["diferencia"]) for d in v2.diferencias}
            self.assertEqual(difs["Resultado del mes"], ("11650.00", "9650.00", "-2000.00"))
            self.assertEqual(difs["Cuentas por pagar"], ("4760.00", "7080.00", "2320.00"))
            self.assertEqual(difs["Movimientos del mes"], ("179077.04", "181397.04", "2320.00"))
            cuentas = {d["concepto"].split()[0]: d["diferencia"] for d in v2.diferencias if d["clase"] == "cuenta"}
            self.assertEqual(cuentas, {GASTO: "2000.00", A9: "320.00", S: "-2320.00"})
            r.refresh_from_db()
            self.assertEqual((r.estado, r.cierre_nuevo_id, Periodo.objects.get(anio_mes=PER).estado), ("cerrada", v2.id, "cerrado"))
            self.assertEqual([(x.version, x.estado) for x in cierre.historial(PER)], [(1, "sustituido"), (2, "cerrado")])
            self.assertEqual((cierre.lista(PER).estado, cierre.vigente(PER).id), ("Cerrada v2", v2.id))
            # Los estados emitidos con el cierre v1 se sustituyen con motivo: v2 de la emisión con su tabla de diferencias.
            e2, nueva = estados.emitir(PER, estados.calcular(PER, "B3").hash, "B3", motivo="Reapertura por F-9001")
            e1.refresh_from_db()
            self.assertEqual((nueva, e2.version, e1.estado, e2.contenido["resultados"]["mes"], e1.contenido["resultados"]["mes"]),
                             (True, 2, "sustituido", "9650.00", "11650.00"))
            self.assertEqual(Bitacora.objects.get(evento="CIERRE_LIBERADO", detalle__version=2).detalle["sustituye"], 1)

    def test_rechazar_la_solicitud_deja_el_periodo_cerrado(self):
        libera(self)
        with self.con("auxiliar"):
            self.assertError("REA-1", cierre.solicitar_reapertura, ENE, "Enero", "CFDI", "Nada")
            r = cierre.solicitar_reapertura(PER, "Llegó F-9001", "CFDI F-9001", "Resultado −2,000.00")
            self.assertError("CIE-PERMISO", cierre.rechazar_reapertura, r.id, "No procede")
        with self.con():
            self.assertError("REA-2", cierre.rechazar_reapertura, r.id, "")
            r = cierre.rechazar_reapertura(r.id, "Importe menor: se registra en enero")
            self.assertEqual((r.estado, r.resuelta_por, Periodo.objects.get(anio_mes=PER).estado), ("rechazada", "contador", "cerrado"))
            self.assertError("REA-4", cierre.autorizar_reapertura, r.id)
            self.assertEqual(cierre.lista(PER).estado, "Cerrada v1")
        with self.con("auxiliar"):                                                        # puede volver a pedirse
            self.assertEqual(cierre.solicitar_reapertura(PER, "Llegó otra", "CFDI F-9002", "Por pagar +100.00").estado, "solicitada")


@ajustes
@HOY
class DocumentoTardioB(Base):
    """§10.7 opción B · El documento se registra en el periodo abierto; diciembre queda intacto y la póliza va rotulada."""

    def test_poliza_de_enero_rotulada_y_diciembre_intacto(self):
        v1 = libera(self)
        motivo = "F-9001 llegó el 12/01: importe menor, no se reabre"
        p = f9001(self, fecha=date(2027, 1, 8), afecta_periodo=dict(periodo=PER, motivo=motivo))
        with self.con("auxiliar", ENE):
            e = self.assertRechazo("C12", None, p, empresa=self.b, periodo=ENE)
            self.assertIn("lo valida el contador", e.mensaje)
        with self.con(periodo=ENE):
            self.assertRechazo("C12", None, f9001(self, fecha=date(2027, 1, 8), afecta_periodo=dict(periodo=PER, motivo="")), empresa=self.b, periodo=ENE)
            self.assertRechazo("C04", None, f9001(self, fecha=date(2027, 1, 8), afecta_periodo=dict(periodo=ENE, motivo=motivo)), empresa=self.b,
                               periodo=ENE)
            self.assertRechazo("C04", None, f9001(self, fecha=date(2027, 1, 8), afecta_periodo=dict(periodo="2026-11", motivo=motivo)), empresa=self.b,
                               periodo=ENE)                                               # noviembre no está cerrado
        res = publica(self, p, rol="contador", periodo=ENE)
        with self.con(periodo=ENE):
            pol = Poliza.objects.get(pk=res.poliza_id)
            x = PolizaPeriodoAnterior.objects.get()
            self.assertEqual((pol.periodo, pol.fecha_economica, x.poliza_id, x.periodo, x.motivo), (ENE, date(2027, 1, 8), pol.id, PER, motivo))
            self.assertEqual(Bitacora.objects.filter(evento="POLIZA_CONTABILIZADA").first().detalle["afecta_periodo"], [PER, motivo])
            # Diciembre intacto: mismo cierre, misma balanza, mismas cifras.
            L = cierre.lista(PER)
            self.assertEqual((L.cierre.id, L.integro, L.cifras["resultado"], L.cifras["por_pagar"], L.cifras["polizas"]),
                             (v1.id, True, "11650.00", "4760.00", 30))
            self.assertEqual(Cierre.objects.count(), 1)
            self.assertEqual([c.resultado for c in L.controles if c.clave.startswith("posterior|")],
                             [f"{pol.folio} del 08/01/2027 afectó a diciembre 2026: {motivo}. Este periodo queda intacto."])
            self.assertEqual([c.categoria for c in cierre.lista(ENE).controles if c.clave.startswith("anterior|")], ["aviso"])
            # El saldo por pagar aparece en enero, no al 31 de diciembre.
            self.assertEqual(sum((f.saldo for f in cartera.filas("CXP", date(2026, 12, 31))), D("0")), D("4760.00"))
            self.assertEqual(sum((f.saldo for f in cartera.filas("CXP", date(2027, 1, 31))), D("0")), D("7080.00"))
        r = cliente(self.contador).get(f"/e/{MIC}/{ENE}/polizas/{res.poliza_id}/")
        self.assertContains(r, 'id="afecta_periodo"')
        self.assertContains(r, "Afectó periodo anterior · 2026-12")
        # El rótulo lo escribe contabilizar(): el rol de la empresa no puede ponerlo ni quitarlo por su cuenta.
        with self.con(periodo=ENE):
            with self.assertRaises(DatabaseError), transaction.atomic():
                PolizaPeriodoAnterior.objects.all().delete()
            otra = Poliza.objects.exclude(pk=res.poliza_id).first()
            with self.assertRaises(DatabaseError), transaction.atomic():
                with connection.cursor() as c:
                    c.execute("INSERT INTO poliza_periodo_anterior (poliza_id, periodo, motivo) VALUES (%s, %s, 'x')", [otra.id, PER])
        with self.assertRaises(DatabaseError), transaction.atomic():
            sql_dueno(self.b, "UPDATE @.poliza_periodo_anterior SET motivo = 'otro'")

    def test_cfdi_tardio_el_contador_decide_registrarlo_en_enero(self):
        libera(self)
        with self.con():
            antes = next(c for c in cierre.lista(PER).controles if c.clave == "cobertura|recibido|sin_datos").resultado
        xml = xml_cfdi(uuid=uuid_sintetico("F07/F-9001"), emisor=("STM120303CC3", "SUMINISTROS TECNICOS MITRAS"), receptor=YO,
                       fecha="2026-12-28T10:00:00", serie="F", folio="9001", conceptos=[concepto("Refacciones para prensa", "2000.00")])
        with self.con("auxiliar", ENE):
            prop = registrar_cfdi("F-9001.xml", xml).propuesta                            # el comprobante entra aunque su mes ya cerró
            self.assertEqual((prop.fecha, prop.total), (date(2026, 12, 28), D("2320.00")))
            prop = clasificacion.corregir(prop, 0, GASTO, "factura").propuesta
            self.assertFalse(prop.pendiente, prop.pendiente)
            with self.assertRaises(Rechazo) as cm:
                contabilizar(prop.contenido, clave_idem=prop.clave_idem, huella_vista=prop.hash, rfc_ruta=MIC, periodo=PER)
            self.assertEqual((cm.exception.codigo, cm.exception.mensaje), ("C03", C03))
            self.assertEqual([p.referencia for p in cierre.tardios(PER)], [prop.referencia])
        with self.con():                                                                  # que llegue un XML no cubre el día: sigue sin metadatos
            c = next(c for c in cierre.lista(PER).controles if c.clave == "cobertura|recibido|sin_datos")
            self.assertEqual((c.resultado, c.documentado), (antes, True))
        with self.con("auxiliar", ENE):
            self.assertError("CIE-PERMISO", cierre.registrar_en_periodo_actual, prop.documento_id, date(2027, 1, 8), "Importe menor")
            sol = cierre.solicitar_reapertura(PER, "Llegó F-9001", "CFDI F-9001", "Resultado −2,000.00")
        with self.con(periodo=ENE):
            self.assertError("TAR-3", cierre.registrar_en_periodo_actual, prop.documento_id, date(2026, 12, 31), "Importe menor")
            self.assertError("TAR-4", cierre.registrar_en_periodo_actual, prop.documento_id, date(2027, 1, 8), " ")
            t = cierre.registrar_en_periodo_actual(prop.documento_id, date(2027, 1, 8), "Importe menor: no se reabre diciembre", reapertura_id=sol.id)
            self.assertError("TAR-5", cierre.registrar_en_periodo_actual, prop.documento_id, date(2027, 1, 9), "Otra vez")
            sol.refresh_from_db()
            self.assertEqual((sol.estado, sol.resuelta_por, sol.motivo_resolucion), ("en_periodo_actual", "contador", "Importe menor: no se reabre diciembre"))
            nueva = t.propuesta
            self.assertEqual((nueva.fecha, nueva.contenido["fecha"], nueva.contenido["afecta_periodo"]["periodo"]), (date(2027, 1, 8), "2027-01-08", PER))
            self.assertIn("registrado en periodo posterior", nueva.regla_version)
            self.assertEqual(Propuesta.objects.get(pk=prop.pk).estado, "obsoleta")
            self.assertEqual(preparacion.preparar(nueva.documento).id, nueva.id)          # preparar de nuevo no cambia nada
        with self.con("auxiliar", ENE):
            with self.assertRaises(Rechazo) as cm:
                contabilizar(nueva.contenido, clave_idem=nueva.clave_idem, huella_vista=nueva.hash, rfc_ruta=MIC, periodo=ENE)
            self.assertEqual(cm.exception.codigo, "C12")
        with self.con(periodo=ENE):
            res = contabilizar(nueva.contenido, clave_idem=nueva.clave_idem, huella_vista=nueva.hash, rfc_ruta=MIC, periodo=ENE)
            pol = Poliza.objects.get(pk=res.poliza_id)
            self.assertEqual((pol.periodo, pol.periodo_anterior.periodo, pol.periodo_anterior.reapertura_id), (ENE, PER, sol.id))
            self.assertEqual((DocumentoCartera.objects.get(folio="F-9001").fecha, DocumentoTardio.objects.get().decidido_por), (date(2027, 1, 8), "contador"))
            L = cierre.lista(PER)
            self.assertEqual((L.estado, L.integro, L.cifras["resultado"], L.cifras["por_pagar"]), ("Cerrada v1", True, "11650.00", "4760.00"))
            self.assertEqual(cierre.tardios(PER), [])
        for sql in ("UPDATE @.documento_tardio SET fecha = '2027-02-01'", "DELETE FROM @.documento_tardio"):
            with self.assertRaises(DatabaseError, msg=sql), transaction.atomic():
                sql_dueno(self.b, sql)

    def test_resolver_la_solicitud_en_el_periodo_abierto(self):
        libera(self)
        with self.con("auxiliar"):
            r = cierre.solicitar_reapertura(PER, "Llegó F-9001", "CFDI F-9001", "Resultado −2,000.00")
            self.assertError("CIE-PERMISO", cierre.resolver_en_periodo_actual, r.id, "Importe menor")
        with self.con():
            self.assertError("TAR-4", cierre.resolver_en_periodo_actual, r.id, "")
            r = cierre.resolver_en_periodo_actual(r.id, "Importe menor: se registra en enero con el rótulo")
            self.assertEqual((r.estado, Periodo.objects.get(anio_mes=PER).estado, cierre.lista(PER).estado), ("en_periodo_actual", "cerrado", "Cerrada v1"))


@ajustes
@HOY
class Firmas(Base):
    """DEC-40 · Una firma si nada salió del despacho; dos (contador y socio, personas distintas) con efecto externo."""

    def test_con_declaracion_presentada_la_reapertura_lleva_dos_firmas(self):
        libera(self)
        with self.con("auxiliar"):
            self.assertError("CIE-PERMISO", cierre.registrar_efecto, PER, "declaracion_presentada", "Acuse 2027-000123", date(2027, 1, 17))
        with self.con("fiscalista"):
            self.assertError("CIE-EFE", cierre.registrar_efecto, PER, "otra", "Acuse", date(2027, 1, 17))
            self.assertError("CIE-EFE", cierre.registrar_efecto, PER, "declaracion_presentada", "", date(2027, 1, 17))
            self.assertError("CIE-EFE", cierre.registrar_efecto, ENE, "declaracion_presentada", "Acuse", date(2027, 1, 17))
            e = cierre.registrar_efecto(PER, "declaracion_presentada", "Acuse 2027-000123", date(2027, 1, 17))
            self.assertEqual(cierre.registrar_efecto(PER, "declaracion_presentada", "Acuse 2027-000123", date(2027, 1, 17)).id, e.id)
            self.assertEqual(Bitacora.objects.filter(evento="EFECTO_EXTERNO").count(), 1)
        with self.con("auxiliar"):
            r = cierre.solicitar_reapertura(PER, "Llegó F-9001", "CFDI F-9001", "Resultado −2,000.00")
            self.assertEqual((r.requiere_socio, [x["clase"] for x in r.efectos]), (True, ["declaracion_presentada"]))
        with self.con("socio"):
            self.assertError("REA-4", cierre.cofirmar_reapertura, r.id)                   # primero autoriza el contador
        with self.con():
            r = cierre.autorizar_reapertura(r.id)
            self.assertEqual((r.estado, r.autorizada_por, Periodo.objects.get(anio_mes=PER).estado), ("por_cofirmar", "contador", "cerrado"))
            self.assertError("CIE-PERMISO", cierre.cofirmar_reapertura, r.id)             # el contador no pone la segunda firma
            self.assertEqual(cierre.lista(PER).estado, "Autorizada · falta la firma del socio")
        with self.con("socio"):
            r = cierre.cofirmar_reapertura(r.id)
            self.assertEqual((r.estado, r.cofirmada_por, Periodo.objects.get(anio_mes=PER).estado), ("reabierta", "socio", "abierto"))
            b = Bitacora.objects.get(evento="PERIODO_REABIERTO")
            self.assertEqual((b.usuario, b.rol), ("socio", "socio"))
            self.assertEqual(Bitacora.objects.get(evento="REAPERTURA_EJECUTADA").detalle["firmas"], ["contador", "socio"])

    def test_las_dos_firmas_son_de_dos_personas(self):
        libera(self)
        with self.con("fiscalista"):
            cierre.registrar_efecto(PER, "balanza_enviada", "Acuse balanza 2026-12", date(2027, 1, 20))
        with self.con("auxiliar"):
            r = cierre.solicitar_reapertura(PER, "Llegó F-9001", "CFDI F-9001", "Resultado −2,000.00")
        with contexto_empresa(self.b, self.socio, "contador", PER):                       # la misma persona, con las dos funciones
            cierre.autorizar_reapertura(r.id)
        with self.con("socio"):
            self.assertError("REA-5", cierre.cofirmar_reapertura, r.id)
            self.assertEqual(Periodo.objects.get(anio_mes=PER).estado, "cerrado")
        # La base sostiene lo mismo aunque alguien salte el servicio.
        with self.assertRaises(DatabaseError), transaction.atomic():
            sql_dueno(self.b, "UPDATE @.reapertura SET estado = 'reabierta' WHERE id = %s", [r.id])            # falta la cofirma
        with self.assertRaises(DatabaseError), transaction.atomic():
            sql_dueno(self.b, "UPDATE @.reapertura SET cofirmada_por = autorizada_por, cofirmada_en = now() WHERE id = %s", [r.id])
        with self.assertRaises(DatabaseError), transaction.atomic():
            sql_dueno(self.b, "UPDATE @.reapertura SET estado = 'solicitada' WHERE id = %s", [r.id])           # no hay marcha atrás
        with self.con("socio"):
            r = cierre.rechazar_reapertura(r.id, "No procede: la balanza ya se envió")    # a quien le falta firmar puede rechazar
            self.assertEqual(r.estado, "rechazada")

    def test_efecto_que_aparece_despues_de_solicitar_tambien_pide_al_socio(self):
        libera(self)
        with self.con("auxiliar"):
            r = cierre.solicitar_reapertura(PER, "Llegó F-9001", "CFDI F-9001", "Resultado −2,000.00")
            self.assertFalse(r.requiere_socio)
        with self.con("fiscalista"):
            cierre.registrar_efecto(PER, "declaracion_presentada", "Acuse 2027-000123", date(2027, 1, 17))
        with self.con():
            r = cierre.autorizar_reapertura(r.id)
            self.assertEqual((r.estado, r.requiere_socio, Periodo.objects.get(anio_mes=PER).estado), ("por_cofirmar", True, "cerrado"))

    def test_salida_de_un_mes_posterior_queda_retenida(self):
        """M31 · Enero ya cerró; al reabrir diciembre, lo que salga de enero se retiene hasta volver a cerrar ambos."""
        libera(self)
        publica(self, propuesta("egreso", date(2027, 1, 5), "Comisión de enero", ("MANUAL", "ene-1", 1), [linea(RENTA, debe="100.00"),
                                                                                                           linea(BANCO, haber="100.00")],
                          evidencia="Estado de cuenta"), periodo=ENE, clave="ene-1")
        with override_settings(FECHA_OPERATIVA="2027-02-05"):
            libera(self, ENE)
            with self.con(periodo=ENE):
                self.assertEqual(cierre.retenida(ENE), "")
            r = reabre(self)
            with self.con(periodo=ENE):
                self.assertEqual([x["clase"] for x in r.efectos], ["cierre_posterior"])
                self.assertEqual(cierre.salidas_posteriores(PER), [dict(periodo=ENE, version=1, publicado=False)])
                self.assertIn("Diciembre 2026 está reabierto", cierre.retenida(ENE))
                self.assertEqual(Bitacora.objects.get(evento="REAPERTURA_EJECUTADA").detalle["salidas_retenidas"], [ENE])
            publica(self, f9001(self))
            libera(self)
            with self.con(periodo=ENE):
                L = cierre.lista(ENE)                                                     # la balanza congelada de enero ya no es el libro
                self.assertEqual((L.integro, cierre.vigente(ENE).version), (False, 1))
                self.assertIn("ya no es la que se congeló en el cierre v1", cierre.retenida(ENE))
                self.assertEqual(consultas.balanza(ENE, 3).cuadra, True)


@ajustes
@HOY
class Pantallas(Base):
    def setUp(self):
        self.c, self.x, self.s = cliente(self.contador), cliente(self.aux_b), cliente(self.socio)
        self.u = f"/e/{MIC}/{PER}/cierre/"

    def test_recorrido_del_contador_en_pantalla(self):
        r = self.c.get(self.u)
        for texto in ('id="estado_cierre">En preparación', '<b id="n_bloqueos">1</b>', 'id="no_liberable"', "Lista de cierre", "Activos fijos",
                      "Bloqueo de integridad", "sin documentar"):
            self.assertContains(r, texto)
        self.assertNotContains(r, 'id="f_liberar"')
        r = self.x.get(self.u)
        self.assertContains(r, 'id="solo_contador"')
        self.assertNotContains(r, "Documentar seguimiento")
        self.assertContains(self.x.post(f"{self.u}accion/", dict(accion="documentar", clave="por_identificar", nota="Lo identifica el cliente"), follow=True),
                            "CIE-PERMISO ·")
        self.assertContains(self.c.post(f"{self.u}accion/", dict(accion="documentar", clave="por_identificar", nota="Lo identifica el cliente en enero"),
                                        follow=True), "Seguimiento documentado")
        L = preparar_cierre(self)
        r = self.c.get(self.u)
        for texto in ('id="estado_cierre">Conciliada', '<b id="n_bloqueos">0</b>', 'id="por_congelar"', 'id="f_liberar"', L.huella,
                      "Para liberar escribe el periodo", "11,650.00", "4,760.00"):
            self.assertContains(r, texto)
        self.assertContains(self.c.post(f"{self.u}accion/", dict(accion="liberar", confirmacion="si", huella_vista=L.huella), follow=True), "CIE-CONFIRMA ·")
        self.assertContains(self.x.post(f"{self.u}accion/", dict(accion="liberar", confirmacion=PER, huella_vista=L.huella), follow=True), "CIE-PERMISO ·")
        r = self.c.post(f"{self.u}accion/", dict(accion="liberar", confirmacion=PER, huella_vista=L.huella), follow=True)
        for texto in ("Diciembre 2026 cerrado · cierre v1", 'id="estado_cierre">Cerrada v1', 'id="congelado"', 'id="integro"', L.hash_balanza,
                      'id="solicitar"', "Preliminar"):
            self.assertContains(r, texto)
        self.assertNotContains(r, 'id="f_liberar"')
        # Efecto externo, solicitud del auxiliar, firma del contador y cofirma del socio.
        self.assertContains(self.c.post(f"{self.u}accion/", dict(accion="efecto", clase="declaracion_presentada", referencia="Acuse 2027-000123",
                                                                 fecha="2027-01-17"), follow=True), "Efecto externo anotado")
        r = self.x.post(f"{self.u}accion/", dict(accion="solicitar", motivo="Llegó F-9001 de STM", evidencia="CFDI F-9001 por 2,320.00",
                                                 diferencia_esperada="Resultado −2,000.00"), follow=True)
        for texto in ("lleva la firma del contador y la del socio", 'id="solicitud_viva"', 'id="estado_cierre">Reapertura solicitada', "Acuse 2027-000123"):
            self.assertContains(r, texto)
        self.assertNotContains(r, "Autorizar reapertura")
        with self.con():
            rid = Reapertura.objects.get().id
        r = self.c.post(f"{self.u}accion/", dict(accion="autorizar", reapertura=rid), follow=True)
        self.assertContains(r, "Falta la firma del socio: el periodo sigue cerrado")
        self.assertNotContains(r, "Cofirmar y reabrir")
        self.assertContains(self.s.get(self.u), "Cofirmar y reabrir")
        r = self.s.post(f"{self.u}accion/", dict(accion="cofirmar", reapertura=rid), follow=True)
        for texto in ("Cofirmada: diciembre 2026 queda reabierto", 'id="reabierto"', "El cierre v1 se conserva", 'id="t_historial"'):
            self.assertContains(r, texto)
        with self.con():
            self.assertEqual((Periodo.objects.get(anio_mes=PER).estado, Cierre.objects.get().estado), ("abierto", "reabierto"))

    def test_otra_empresa_no_entra_y_el_menu_lleva_al_cierre(self):
        self.assertIn(cliente(self.aux_a).get(self.u).status_code, (403, 404))
        self.assertIn(cliente(self.aux_a).post(f"{self.u}accion/", dict(accion="liberar")).status_code, (403, 404))
        r = self.c.get(f"/e/{MIC}/{PER}/")
        self.assertContains(r, f'href="/e/{MIC}/{PER}/cierre/"')
        self.assertContains(r, f'href="/e/{MIC}/{PER}/madre/"')
        self.assertEqual(self.c.get(f"/e/{MIC}/{PER}/cierre/accion/").status_code, 405)

    def test_tardio_en_pantalla(self):
        libera(self)
        xml = xml_cfdi(uuid=uuid_sintetico("F07/F-9001"), emisor=("STM120303CC3", "SUMINISTROS TECNICOS MITRAS"), receptor=YO,
                       fecha="2026-12-28T10:00:00", serie="F", folio="9001", conceptos=[concepto("Refacciones para prensa", "2000.00")])
        with self.con("auxiliar", ENE):
            prop = registrar_cfdi("F-9001.xml", xml).propuesta
        r = self.c.get(self.u)
        for texto in ('id="t_tardios"', "C03 · periodo cerrado", "Registrar en 2027-01 (opción B)"):
            self.assertContains(r, texto)
        self.assertNotContains(self.x.get(self.u), "Registrar en 2027-01 (opción B)")
        r = self.c.post(f"{self.u}accion/", dict(accion="tardio", documento=prop.documento_id, fecha="2027-01-08", motivo="Importe menor: no se reabre"),
                        follow=True)
        self.assertContains(r, "se registrará el 08/01/2027 con el rótulo «afectó periodo anterior»")
        self.assertContains(r, "Se registra el 08/01/2027")


@ajustes
@HOY
class CierreYValidacionEnCompetencia(Nucleo, TransactionTestCase):
    """RQ-40 · V-37 · La liberación y una validación que compite se atienden una tras otra."""
    ESPERA = 20

    def setUp(self):
        nucleo(self)
        with contexto_empresa(self.a, self.aux_a, "auxiliar", PER):
            self.val(self.simple())
        self.L = preparar_cierre(self, PER, self.a)
        assert self.L.liberable, [(c.clave, c.resultado) for c in self.L.bloqueos + self.L.por_documentar]

    def tearDown(self):
        eliminar_todas_las_estructuras()

    def hilo(self, nombre, usuario_, rol, fn, salida):
        def cuerpo():
            try:
                with contexto_empresa(self.a, usuario_, rol, PER):
                    salida[nombre] = fn()
            except Exception as e:
                salida[nombre] = e
            finally:
                connection.close()
        t = threading.Thread(target=cuerpo, name=nombre, daemon=True)
        t.start()
        return t

    def validar(self):
        p = propuesta("diario", date(2026, 12, 20), "Póliza que compite", ("MANUAL", "hilo-1", 1), [linea(RENTA, debe="100.00"), linea(BANCO, haber="100.00")],
                      evidencia="Soporte")
        return lambda: contabilizar(p, clave_idem=clave_idempotente(SNO, "HILO", 1), huella_vista=huella_propuesta(p), rfc_ruta=SNO)

    def pausar(self, modulo, nombre_hilo, evento_bitacora):
        tomado, seguir, original = threading.Event(), threading.Event(), modulo.registrar

        def registrar(evento, *a, **k):
            if threading.current_thread().name == nombre_hilo and evento == evento_bitacora:
                tomado.set()
                assert seguir.wait(self.ESPERA), "La prueba no liberó al hilo"
            return original(evento, *a, **k)
        return mock.patch.object(modulo, "registrar", registrar), tomado, seguir

    def test_liberacion_primero_la_validacion_espera_y_recibe_c03(self):
        salida = {}
        parche, tomado, seguir = self.pausar(cierre, "cierre", "CIERRE_LIBERADO")
        with parche:
            t1 = self.hilo("cierre", self.contador, "contador", lambda: cierre.liberar(PER, PER, self.L.huella), salida)
            self.assertTrue(tomado.wait(self.ESPERA))               # la balanza ya se congeló; falta confirmar
            t2 = self.hilo("validacion", self.aux_a, "auxiliar", self.validar(), salida)
            t2.join(1.0)
            self.assertTrue(t2.is_alive(), "La validación debe esperar a que termine la liberación")
            seguir.set()
            t1.join(self.ESPERA), t2.join(self.ESPERA)
        self.assertEqual((salida["cierre"].version, salida["cierre"].cifras["polizas"]), (1, 1))
        self.assertIsInstance(salida["validacion"], Rechazo)
        self.assertEqual((salida["validacion"].codigo, salida["validacion"].mensaje), ("C03", C03))
        with contexto_empresa(self.a, self.contador, "contador", PER):
            self.assertEqual((Poliza.objects.count(), Periodo.objects.get(anio_mes=PER).estado), (1, "cerrado"))
            self.assertTrue(cierre.integro(Cierre.objects.get()))   # la balanza congelada es la del libro: nada entró después

    def test_validacion_primero_la_liberacion_ve_la_poliza_y_se_detiene(self):
        salida = {}
        parche, tomado, seguir = self.pausar(contabilidad, "validacion", "POLIZA_CONTABILIZADA")
        with parche:
            t1 = self.hilo("validacion", self.aux_a, "auxiliar", self.validar(), salida)
            self.assertTrue(tomado.wait(self.ESPERA))               # la póliza está escrita pero sin confirmar
            t2 = self.hilo("cierre", self.contador, "contador", lambda: cierre.liberar(PER, PER, self.L.huella), salida)
            t2.join(1.0)
            self.assertTrue(t2.is_alive(), "La liberación debe esperar a que termine la validación")
            seguir.set()
            t1.join(self.ESPERA), t2.join(self.ESPERA)
        self.assertTrue(salida["validacion"].nuevo)
        self.assertIsInstance(salida["cierre"], ErrorCierre)        # lo que el contador vio ya no es el libro: no se congela a ciegas
        self.assertEqual(salida["cierre"].codigo, "CIE-HUELLA")
        with contexto_empresa(self.a, self.contador, "contador", PER):
            self.assertEqual((Poliza.objects.count(), Periodo.objects.get(anio_mes=PER).estado, Cierre.objects.count()), (2, "abierto", 0))
            self.assertEqual(Bitacora.objects.filter(evento="CIERRE_DETENIDO").first().detalle["codigo"], "CIE-HUELLA")
            L = cierre.lista(PER)                                   # vuelve a mirar y libera: la póliza queda dentro
            c = cierre.liberar(PER, PER, L.huella)
            self.assertEqual((c.cifras["polizas"], Periodo.objects.get(anio_mes=PER).estado), (2, "cerrado"))
