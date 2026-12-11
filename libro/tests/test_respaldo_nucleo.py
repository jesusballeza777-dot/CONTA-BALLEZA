"""RQ-38 con el núcleo contable: el respaldo de un RFC trae su catálogo, terceros y diario, y al restaurar
el diario sigue teniendo un solo escritor (los dos roles recuperan exactamente sus privilegios)."""
from datetime import date
from decimal import Decimal as D

from django.db import DatabaseError, connection, transaction
from django.test import TransactionTestCase

from despacho.contexto import contexto_empresa
from despacho.esquemas import archivos_migracion, eliminar_todas_las_estructuras, esquema_al_dia, ident, migrar_empresa
from despacho.models import MigracionEmpresa
from despacho.respaldo import respaldar, restaurar, verificar_respaldo
from libro import consultas
from libro.contabilidad import linea
from libro.models import Cuenta, Poliza, Tercero

from .base import BANCO, CAPITAL, PER, Nucleo, ajustes, nucleo


@ajustes
class RespaldoDelNucleo(Nucleo, TransactionTestCase):
    def setUp(self):
        nucleo(self)

    def tearDown(self):
        eliminar_todas_las_estructuras()

    def test_respaldo_y_restauracion_conservan_diario_y_privilegios(self):
        with self.ctx():
            self.val(self.pol([linea(BANCO, debe="30000.00"), linea(CAPITAL, haber="30000.00")], tipo="apertura", fecha=date(2026, 11, 30),
                              evento=("APERTURA", PER, 1, "Apertura")))
            self.val(self.simple("12000.00"))
            self.provision("V-001", "11600.00", "10000.00", "1600.00")
        with self.ctx(self.b):
            self.val(self.simple("777.00"), empresa=self.b)
        archivo = respaldar(self.a)
        v = verificar_respaldo(archivo)
        self.assertTrue(v["ok"], v["errores"])
        self.assertEqual({k: v["conteos"][k] for k in ("cuenta", "tercero", "poliza", "poliza_linea", "evento_economico", "documento_cartera")},
                         {"cuenta": 73, "tercero": 2, "poliza": 3, "poliza_linea": 7, "evento_economico": 3, "documento_cartera": 1})
        with connection.cursor() as c:
            c.execute(f"DROP SCHEMA {ident(self.a.esquema)} CASCADE")               # se pierde la empresa A
        r = restaurar(archivo)
        self.assertEqual(r["conteos"], v["conteos"])
        self.assertTrue(esquema_al_dia(self.a))
        with self.ctx():
            b = consultas.balanza(PER, 1)
            self.assertTrue(b.cuadra)
            self.assertEqual([(x.corto, x.final) for x in b.renglones][:3],
                             [("102", D("18000.00")), ("105", D("11600.00")), ("209", D("-1600.00"))])
            self.assertEqual(consultas.verificar_saldos(), [])
            self.assertEqual((Cuenta.objects.count(), Tercero.objects.count(), Poliza.objects.count()), (73, 2, 3))
            # Tras restaurar, el rol web sigue sin poder escribir el diario…
            with self.assertRaises(DatabaseError) as cm, transaction.atomic(), connection.cursor() as c:
                c.execute("UPDATE periodo SET estado = 'cerrado'")
            self.assertIn("permission denied", str(cm.exception))
            # …y el servicio contable sigue publicando, con folio consecutivo e idempotencia intactos.
            self.assertEqual(self.val(self.simple("50.00")).folio, "D-03")
            # Los disparadores de inmutabilidad viajaron con el respaldo.
        with self.assertRaises(DatabaseError), transaction.atomic(), connection.cursor() as c:
            c.execute(f"UPDATE {ident(self.a.esquema)}.poliza SET concepto = 'alterado'")
        with self.ctx(self.b):
            self.assertEqual(consultas.saldo("102"), D("-777.00"))                  # la otra empresa no se tocó

    def test_migracion_0002_se_aplica_a_una_empresa_que_venia_de_f00(self):
        """V-32 · Una empresa con sólo 0001_base recibe 0002_nucleo sin perder nada."""
        aplicadas = sorted(MigracionEmpresa.objects.filter(empresa=self.a, estado="ok").values_list("version", flat=True))
        self.assertEqual(aplicadas[:2], ["0001_base", "0002_nucleo"])
        self.assertEqual(aplicadas, [a.stem for a in archivos_migracion()], "Todas las migraciones de empresa, en orden")
        ok, detalle = migrar_empresa(self.a)                                        # repetir no hace nada
        self.assertEqual((ok, detalle), (True, "al día"))
