"""F01V con transacciones reales: cargas y validaciones simultáneas de la misma factura, y respaldo de documentos y propuestas."""
import threading
from decimal import Decimal as D

from django.db import DatabaseError, connection, transaction
from django.test import TransactionTestCase

from despacho.contexto import contexto_empresa
from despacho.esquemas import eliminar_todas_las_estructuras, esquema_al_dia, ident
from despacho.respaldo import respaldar, restaurar, verificar_respaldo
from libro import consultas
from libro.contabilidad import contabilizar
from libro.ingesta import registrar_cfdi
from libro.models import Bitacora, CuentaFuncion, DocumentoCartera, DocumentoFiscal, FuenteArchivo, Poliza, Propuesta, Tercero

from .base import PER, SNO, Nucleo, ajustes
from .test_primera_factura import FIXTURE, mx01, venta

ESPERA = 20


@ajustes
class PrimeraFacturaEnCompetencia(Nucleo, TransactionTestCase):
    def setUp(self):
        mx01(self)

    def tearDown(self):
        eliminar_todas_las_estructuras()

    def a_la_vez(self, n, fn):
        """n hilos, cada uno con su conexión y su contexto de empresa, sueltos al mismo tiempo."""
        salida, barrera = {}, threading.Barrier(n)

        def cuerpo(i):
            try:
                with contexto_empresa(self.a, self.aux_a, "auxiliar", PER):
                    barrera.wait(ESPERA)
                    salida[i] = fn()
            except Exception as e:
                salida[i] = e
            finally:
                connection.close()
        hilos = [threading.Thread(target=cuerpo, args=(i,), daemon=True) for i in range(n)]
        for t in hilos:
            t.start()
        for t in hilos:
            t.join(ESPERA)
        return salida

    def test_la_misma_factura_cargada_a_la_vez_un_documento_y_una_propuesta(self):
        xml = FIXTURE.read_bytes()
        salida = self.a_la_vez(5, lambda: registrar_cfdi("V-001.xml", xml))
        self.assertEqual(sorted(getattr(r, "estado", repr(r)) for r in salida.values()), ["duplicado"] * 4 + ["nuevo"], salida)
        with self.ctx():
            self.assertEqual((DocumentoFiscal.objects.count(), Propuesta.objects.count(), FuenteArchivo.objects.filter(origen="cfdi").count()),
                             (1, 1, 1))
            self.assertEqual(Propuesta.objects.get().estado, "preparada")
            self.assertEqual(Poliza.objects.count(), 1, "Sólo la apertura: cargar no publica")

    def test_dos_facturas_del_mismo_rfc_nuevo_a_la_vez_un_solo_expediente(self):
        nuevo = ("TEC2103087Q2", "TECNOLOGIA REGIA")
        xmls = iter([(f"V-{n:03d}.xml", venta(n, importe="1000.00", receptor=nuevo)) for n in range(20, 24)])
        candado = threading.Lock()

        def cargar():
            with candado:
                nombre, contenido = next(xmls)
            return registrar_cfdi(nombre, contenido)
        salida = self.a_la_vez(4, cargar)
        self.assertEqual([getattr(r, "estado", repr(r)) for r in salida.values()], ["nuevo"] * 4, salida)
        with self.ctx():
            self.assertEqual(Tercero.objects.filter(rfc=nuevo[0]).count(), 1)
            self.assertEqual((DocumentoFiscal.objects.count(), Propuesta.objects.filter(estado="preparada").exclude(pendiente="").count()), (4, 4))

    def test_seis_validaciones_simultaneas_de_la_misma_propuesta_una_poliza(self):
        with self.ctx():
            registrar_cfdi("V-001.xml", FIXTURE.read_bytes())
            p = Propuesta.objects.get()
        salida = self.a_la_vez(6, lambda: contabilizar(p.contenido, clave_idem=p.clave_idem, huella_vista=p.hash, rfc_ruta=SNO, periodo=PER))
        self.assertEqual({type(r).__name__ for r in salida.values()}, {"Resultado"}, salida)
        self.assertEqual({r.folio for r in salida.values()}, {"D-01"})
        self.assertEqual(sorted(r.nuevo for r in salida.values()), [False] * 5 + [True])
        with self.ctx():
            self.assertEqual((Poliza.objects.count(), DocumentoCartera.objects.count()), (2, 1))
            self.assertEqual((consultas.saldo("105-00-000"), -consultas.saldo("401-00-000"), -consultas.saldo("209-00-000")),
                             (D("12000.00"), D("10344.83"), D("1655.17")))
            hecha = Propuesta.objects.get()
            self.assertEqual((hecha.estado, hecha.poliza.folio), ("validada", "D-01"))
            self.assertEqual(Bitacora.objects.filter(evento="POLIZA_CONTABILIZADA").count(), 2)       # AP-00 y D-01

    def test_respaldo_y_restauracion_conservan_documentos_propuestas_y_sus_barreras(self):
        with self.ctx():
            registrar_cfdi("V-001.xml", FIXTURE.read_bytes())
            registrar_cfdi("V-002.xml", venta(2, importe="1000.00"))
            p1 = Propuesta.objects.get(referencia="V-001")
            contabilizar(p1.contenido, clave_idem=p1.clave_idem, huella_vista=p1.hash, rfc_ruta=SNO, periodo=PER)
        archivo = respaldar(self.a)
        v = verificar_respaldo(archivo)
        self.assertTrue(v["ok"], v["errores"])
        self.assertEqual({k: v["conteos"][k] for k in ("documento_fiscal", "propuesta", "cuenta_funcion", "ingesta_rechazo", "poliza")},
                         {"documento_fiscal": 2, "propuesta": 2, "cuenta_funcion": 11, "ingesta_rechazo": 0, "poliza": 2})
        with connection.cursor() as c:
            c.execute(f"DROP SCHEMA {ident(self.a.esquema)} CASCADE")
        self.assertEqual(restaurar(archivo)["conteos"], v["conteos"])
        self.assertTrue(esquema_al_dia(self.a))
        with self.ctx():
            self.assertEqual(list(Propuesta.objects.order_by("referencia").values_list("referencia", "estado")),
                             [("V-001", "validada"), ("V-002", "preparada")])
            self.assertEqual(CuentaFuncion.objects.count(), 11)
            # Recargar tras restaurar sigue sin efecto, y la propuesta pendiente se valida con folio consecutivo.
            self.assertEqual(registrar_cfdi("V-001.xml", FIXTURE.read_bytes()).estado, "duplicado")
            p2 = Propuesta.objects.get(referencia="V-002")
            r = contabilizar(p2.contenido, clave_idem=p2.clave_idem, huella_vista=p2.hash, rfc_ruta=SNO, periodo=PER)
            self.assertEqual((r.folio, r.nuevo), ("D-02", True))
            self.assertEqual(consultas.saldo("105-00-000"), D("13160.00"))
            self.assertEqual(consultas.verificar_saldos(), [])
            # Los disparadores y permisos de F01V viajaron con el respaldo.
            for sql in ("DELETE FROM documento_fiscal", "UPDATE propuesta SET contenido = '{}'::jsonb", "DELETE FROM propuesta"):
                with self.assertRaises(DatabaseError, msg=sql), transaction.atomic(), connection.cursor() as c:
                    c.execute(sql)
