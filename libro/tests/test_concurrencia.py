"""RQ-40 · V-37 · Cierre y validación en competencia se serializan. V-36 · reintentos simultáneos. V-27 · partida bloqueada.

Pruebas con hilos y transacciones reales (TransactionTestCase): cada hilo usa su propia conexión.
"""
import threading
from datetime import date
from decimal import Decimal as D
from unittest import mock

from django.db import connection
from django.test import TransactionTestCase

from despacho.contexto import contexto_empresa
from despacho.esquemas import eliminar_todas_las_estructuras
from libro import contabilidad, periodos
from libro.contabilidad import Rechazo, clave_idempotente, contabilizar, huella_propuesta, linea, propuesta
from libro.models import Aplicacion, Bitacora, DocumentoCartera, Periodo, Poliza

from .base import BANCO, PER, RENTA, SNO, Nucleo, ajustes, nucleo

ESPERA = 20


@ajustes
class Competencia(Nucleo, TransactionTestCase):
    def setUp(self):
        nucleo(self)

    def tearDown(self):
        eliminar_todas_las_estructuras()

    def hilo(self, nombre, usuario_, rol, fn, salida):
        """Ejecuta fn dentro de su propio contexto de empresa y su propia conexión."""
        def cuerpo():
            try:
                with contexto_empresa(self.a, usuario_, rol, PER):
                    salida[nombre] = fn()
            except Exception as e:           # el resultado esperado puede ser un rechazo
                salida[nombre] = e
            finally:
                connection.close()
        t = threading.Thread(target=cuerpo, name=nombre, daemon=True)
        t.start()
        return t

    def validar(self, n, importe="100.00"):
        p = propuesta("diario", date(2026, 12, 5), f"Póliza {n}", ("MANUAL", f"hilo-{n}", 1), [linea(RENTA, debe=importe), linea(BANCO, haber=importe)],
                      evidencia="Soporte")
        return lambda: contabilizar(p, clave_idem=clave_idempotente(SNO, "HILO", n), huella_vista=huella_propuesta(p), rfc_ruta=SNO)

    def pausar(self, modulo, nombre_hilo, evento_bitacora):
        """Detiene al hilo indicado justo antes de escribir en bitácora: ya tiene bloqueado el periodo."""
        tomado, seguir, original = threading.Event(), threading.Event(), modulo.registrar

        def registrar(evento, *a, **k):
            if threading.current_thread().name == nombre_hilo and evento == evento_bitacora:
                tomado.set()
                assert seguir.wait(ESPERA), "La prueba no liberó al hilo"
            return original(evento, *a, **k)
        return mock.patch.object(modulo, "registrar", registrar), tomado, seguir

    def test_cierre_primero_la_validacion_espera_y_recibe_c03(self):
        salida = {}
        parche, tomado, seguir = self.pausar(periodos, "cierre", "PERIODO_CERRADO")
        with parche:
            t1 = self.hilo("cierre", self.contador, "contador", lambda: periodos.cerrar_periodo(PER, "Cierre mensual"), salida)
            self.assertTrue(tomado.wait(ESPERA))                    # el cierre ya tiene el periodo bloqueado
            t2 = self.hilo("validacion", self.aux_a, "auxiliar", self.validar(1), salida)
            t2.join(1.0)
            self.assertTrue(t2.is_alive(), "La validación debe esperar a que termine el cierre")
            self.assertNotIn("validacion", salida)
            seguir.set()
            t1.join(ESPERA), t2.join(ESPERA)
        self.assertEqual(salida["cierre"], 0)                       # cerró con 0 pólizas
        self.assertIsInstance(salida["validacion"], Rechazo)
        self.assertEqual((salida["validacion"].codigo, salida["validacion"].mensaje), ("C03", "Diciembre 2026 está cerrado. Solicita reapertura."))
        with contexto_empresa(self.a, self.contador, "contador", PER):
            self.assertEqual((Poliza.objects.count(), Periodo.objects.get(anio_mes=PER).estado), (0, "cerrado"))

    def test_validacion_primero_el_cierre_espera_y_la_poliza_entra(self):
        salida = {}
        parche, tomado, seguir = self.pausar(contabilidad, "validacion", "POLIZA_CONTABILIZADA")
        with parche:
            t1 = self.hilo("validacion", self.aux_a, "auxiliar", self.validar(1), salida)
            self.assertTrue(tomado.wait(ESPERA))                    # la póliza está escrita pero sin confirmar
            t2 = self.hilo("cierre", self.contador, "contador", lambda: periodos.cerrar_periodo(PER, "Cierre mensual"), salida)
            t2.join(1.0)
            self.assertTrue(t2.is_alive(), "El cierre debe esperar a que termine la validación")
            seguir.set()
            t1.join(ESPERA), t2.join(ESPERA)
        self.assertEqual((salida["validacion"].folio, salida["validacion"].nuevo), ("D-01", True))
        self.assertEqual(salida["cierre"], 1)                       # el cierre ya vio la póliza: quedó dentro del periodo cerrado
        with contexto_empresa(self.a, self.contador, "contador", PER):
            self.assertEqual((Poliza.objects.count(), Periodo.objects.get(anio_mes=PER).estado), (1, "cerrado"))
            eventos = list(Bitacora.objects.filter(evento__in=["POLIZA_CONTABILIZADA", "PERIODO_CERRADO"]).order_by("id").values_list("evento", flat=True))
            self.assertEqual(eventos, ["POLIZA_CONTABILIZADA", "PERIODO_CERRADO"])

    def test_reintentos_simultaneos_con_la_misma_clave_una_sola_poliza(self):
        """V-36 · Seis envíos a la vez de la misma decisión: un folio, una póliza."""
        salida, barrera = {}, threading.Barrier(6)
        fn = self.validar("misma")

        def a_la_vez():
            barrera.wait(ESPERA)
            return fn()
        hilos = [self.hilo(f"h{i}", self.aux_a, "auxiliar", a_la_vez, salida) for i in range(6)]
        for t in hilos:
            t.join(ESPERA)
        self.assertEqual({type(r).__name__ for r in salida.values()}, {"Resultado"}, salida)
        self.assertEqual({r.folio for r in salida.values()}, {"D-01"})
        self.assertEqual(sorted(r.nuevo for r in salida.values()), [False] * 5 + [True])
        with contexto_empresa(self.a, self.contador, "contador", PER):
            self.assertEqual(Poliza.objects.count(), 1)
            self.assertEqual(Bitacora.objects.filter(evento="POLIZA_REPETIDA").count(), 5)

    def test_validaciones_simultaneas_folios_consecutivos_sin_huecos(self):
        salida, barrera = {}, threading.Barrier(8)

        def a_la_vez(n):
            fn = self.validar(n)

            def cuerpo():
                barrera.wait(ESPERA)
                return fn()
            return cuerpo
        hilos = [self.hilo(f"h{i}", self.aux_a, "auxiliar", a_la_vez(i), salida) for i in range(8)]
        for t in hilos:
            t.join(ESPERA)
        self.assertEqual(sorted(r.folio for r in salida.values()), [f"D-{n:02d}" for n in range(1, 9)], salida)
        with contexto_empresa(self.a, self.contador, "contador", PER):
            from libro import consultas
            from despacho.bitacora import verificar
            self.assertTrue(consultas.balanza(PER, 1).cuadra)
            self.assertEqual(consultas.verificar_saldos(), [])
            self.assertTrue(verificar()["ok"])

    def test_dos_cobros_a_la_misma_partida_nunca_dejan_insoluto_negativo(self):
        """V-27 · C10 con la partida bloqueada: de dos aplicaciones de 1,500 a un documento de 2,000 sólo entra una."""
        with contexto_empresa(self.a, self.aux_a, "auxiliar", PER):
            _, doc = self.provision("V-080", "2000.00", "1724.14", "275.86")
        salida, barrera = {}, threading.Barrier(2)

        def cobrar(n):
            p = propuesta("ingreso", date(2026, 12, 8), f"Cobro {n}", ("COBRO", f"mov-{n}", 1, "V-080"),
                          [linea(BANCO, debe="1500.00"), linea(self.CXC, haber="1500.00", documento="V-080")], evidencia="Estado de cuenta",
                          aplicaciones=[dict(documento_id=doc.id, importe="1500.00", tercero_id=doc.tercero_id)])

            def cuerpo():
                barrera.wait(ESPERA)
                return contabilizar(p, clave_idem=clave_idempotente(SNO, "COBRO", n), huella_vista=huella_propuesta(p), rfc_ruta=SNO)
            return cuerpo
        hilos = [self.hilo(f"h{i}", self.aux_a, "auxiliar", cobrar(i), salida) for i in range(2)]
        for t in hilos:
            t.join(ESPERA)
        tipos = sorted(type(r).__name__ for r in salida.values())
        self.assertEqual(tipos, ["Rechazo", "Resultado"], salida)
        rechazo = next(r for r in salida.values() if isinstance(r, Rechazo))
        self.assertEqual((rechazo.codigo, rechazo.mensaje), ("C10", "Saldo 500.00 < 1,500.00; partida V-080."))
        with contexto_empresa(self.a, self.contador, "contador", PER):
            self.assertEqual(DocumentoCartera.objects.get(pk=doc.id).insoluto, D("500.00"))
            self.assertEqual(Aplicacion.objects.count(), 1)

    def test_f7_dos_operadores_aplican_8_000_a_una_factura_de_10_000(self):
        """F7 · F03A: cada operador validó su movimiento contra el saldo completo; con la partida bloqueada gana uno y el
        otro recibe C10 «Saldo 2,000.00 < 8,000.00». El IVA proporcional (DEC-41) y el control RQ-19 quedan íntegros."""
        from libro import cartera
        from libro.layout import confirmar_layout
        with contexto_empresa(self.a, self.aux_a, "auxiliar", PER):
            p = propuesta("diario", date(2026, 12, 5), "V-080 Refacciones del Centro (PPD)", ("PROVISION", "uuid-V-080", 1, "V-080"),
                          [linea(self.CXC, debe="10000.00", documento="V-080"), linea("401-01-000", haber="8620.69"), linea("209-01-000", haber="1379.31")],
                          evidencia="CFDI V-080",
                          altas=[dict(tipo="CXC", folio="V-080", tercero_id=self.cli_id, cuenta=self.CXC, total="10000.00", iva="1379.31", metodo="PPD",
                                      vence="2027-01-04")])
            contabilizar(p, clave_idem=clave_idempotente(SNO, "PROVISION", "V-080"), huella_vista=huella_propuesta(p), rfc_ruta=SNO)
            doc = DocumentoCartera.objects.get(folio="V-080")
            cobros = {}
            for mov in ("MB-0230", "MB-0231"):
                confirmar_layout(mov, [(doc.id, D("8000.00"))], "Layout del cliente")
                cobros[mov] = cartera.propuesta_de_aplicacion(mov, date(2026, 12, 8), BANCO, [(doc, "8000.00")])
            self.assertEqual(cobros["MB-0230"]["aplicaciones"][0]["iva"], "1103.45")
        salida, barrera = {}, threading.Barrier(2)

        def cobrar(mov):
            def cuerpo():
                barrera.wait(ESPERA)
                return contabilizar(cobros[mov], clave_idem=clave_idempotente(SNO, "COBRO", mov, 1), huella_vista=huella_propuesta(cobros[mov]),
                                    rfc_ruta=SNO)
            return cuerpo
        hilos = [self.hilo(mov, self.aux_a, "auxiliar", cobrar(mov), salida) for mov in cobros]
        for t in hilos:
            t.join(ESPERA)
        self.assertEqual(sorted(type(r).__name__ for r in salida.values()), ["Rechazo", "Resultado"], salida)
        rechazo = next(r for r in salida.values() if isinstance(r, Rechazo))
        self.assertEqual((rechazo.codigo, rechazo.mensaje), ("C10", "Saldo 2,000.00 < 8,000.00; partida V-080."))
        with contexto_empresa(self.a, self.contador, "contador", PER):
            doc = DocumentoCartera.objects.get(folio="V-080")
            (a,) = Aplicacion.objects.all()
            self.assertEqual((doc.insoluto, doc.iva_pendiente, a.importe, a.iva_trasladado, a.clase), (D("2000.00"), D("275.86"), D("8000.00"), D("1103.45"), "cobro"))
            self.assertEqual([c for c in cartera.verificar_control() if not c["coincide"]], [])
            self.assertEqual(Poliza.objects.filter(tipo="ingreso").count(), 1, "El movimiento del segundo operador queda identificado, sin póliza")
