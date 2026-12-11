"""F02 con transacciones reales: el mismo ZIP cargado a la vez, REP y factura que llegan juntos, y respaldo de lotes y cobertura."""
import threading
from datetime import date

from django.db import DatabaseError, connection, transaction
from django.test import TransactionTestCase

from despacho.contexto import contexto_empresa
from despacho.esquemas import eliminar_todas_las_estructuras, esquema_al_dia, ident
from despacho.respaldo import respaldar, restaurar, verificar_respaldo
from libro import cobertura, lotes, metadatos
from libro.contabilidad import contabilizar
from libro.ingesta import registrar_cfdi
from libro.models import DocumentoFiscal, DocumentoRelacion, Hallazgo, IngestaLote, Propuesta
from libro.sintetico import b20

from .base import PER, SNO, Nucleo, ajustes
from .test_lotes_cobertura import D1, D9, f02

ESPERA = 30


@ajustes
class LotesEnCompetencia(Nucleo, TransactionTestCase):
    def setUp(self):
        f02(self)
        self.p = b20()

    def tearDown(self):
        eliminar_todas_las_estructuras()

    def a_la_vez(self, funciones):
        salida, barrera = {}, threading.Barrier(len(funciones))

        def cuerpo(i, fn):
            try:
                with contexto_empresa(self.a, self.aux_a, "auxiliar", PER):
                    barrera.wait(ESPERA)
                    salida[i] = fn()
            except Exception as e:
                salida[i] = e
            finally:
                connection.close()
        hilos = [threading.Thread(target=cuerpo, args=(i, fn), daemon=True) for i, fn in enumerate(funciones)]
        for t in hilos:
            t.start()
        for t in hilos:
            t.join(ESPERA)
        return salida

    def test_el_mismo_zip_cargado_dos_veces_a_la_vez_registra_cada_xml_una_sola_vez(self):
        nombre, contenido = self.p["zips"][7]
        salida = self.a_la_vez([lambda: lotes.procesar_zip(nombre, contenido)] * 2)
        self.assertEqual({type(r).__name__ for r in salida.values()}, {"ResultadoLote"}, salida)
        with self.ctx():
            self.assertEqual(DocumentoFiscal.objects.count(), 15)
            self.assertEqual(Propuesta.objects.count(), 15)                 # F03: 6 ventas y 9 compras, una propuesta por documento
            intentos = list(IngestaLote.objects.order_by("intento"))
            self.assertEqual([l.intento for l in intentos], [1, 2])
            self.assertEqual(intentos[-1].estado, "completo")
            self.assertEqual(sum(l.nuevos for l in intentos), 15, "Entre los dos intentos, cada XML entró una vez")
            r = lotes.procesar_zip(nombre, contenido)
            self.assertEqual((r.lote.intento, r.lote.nuevos, r.lote.duplicados), (3, 0, 15))

    def test_rep_y_factura_que_llegan_a_la_vez_quedan_vinculados(self):
        archivos = dict(self.p["archivos"][7] + self.p["archivos"][8] + self.p["archivos"][9])
        pares = [("P-001.xml", "V-002.xml"), ("NC-001.xml", "V-003.xml"), ("V-012.xml", "V-011.xml")]
        for origen, destino in pares:
            salida = self.a_la_vez([lambda n=origen: registrar_cfdi(n, archivos[n]), lambda n=destino: registrar_cfdi(n, archivos[n])])
            self.assertEqual([getattr(r, "estado", repr(r)) for r in salida.values()], ["nuevo", "nuevo"], salida)
        with self.ctx():
            self.assertEqual(sorted(DocumentoRelacion.objects.values_list("origen__referencia", "destino__referencia")),
                             [("NC-001", "V-003"), ("P-001", "V-002"), ("V-012", "V-011")], "Ninguna quedó pendiente de vinculación")

    def test_respaldo_y_restauracion_conservan_lotes_metadatos_cobertura_y_hallazgos(self):
        with self.ctx():
            for d in (7, 8, 9):
                lotes.procesar_zip(*self.p["zips"][d])
            registrar_cfdi(*self.p["v001"])
            metadatos.cargar_metadatos(*self.p["meta_emitidos"], sentido="emitido", desde=D1, hasta=D9)
            metadatos.cargar_metadatos(*self.p["meta_recibidos"], sentido="recibido", desde=D1, hasta=D9)
            prop = Propuesta.objects.get(referencia="V-004")
            contabilizar(prop.contenido, clave_idem=prop.clave_idem, huella_vista=prop.hash, rfc_ruta=SNO, periodo=PER)
            metadatos.cargar_metadatos(*self.p["meta_emitidos_corte2"], sentido="emitido", desde=D1, hasta=D9)
        archivo = respaldar(self.a)
        v = verificar_respaldo(archivo)
        self.assertTrue(v["ok"], v["errores"])
        esperado = {"ingesta_lote": 3, "ingesta_lote_item": 50, "documento_recarga": 2, "metadato_carga": 3, "cfdi_metadato": 50,
                    "documento_relacion": 3, "hallazgo": 1, "cobertura_dia": 18, "documento_fiscal": 49}
        self.assertEqual({k: v["conteos"][k] for k in esperado}, esperado)
        with connection.cursor() as c:
            c.execute(f"DROP SCHEMA {ident(self.a.esquema)} CASCADE")
        self.assertEqual(restaurar(archivo)["conteos"], v["conteos"])
        self.assertTrue(esquema_al_dia(self.a))
        with self.ctx():
            self.assertEqual(cobertura.verificar(D1, date(2026, 12, 31)), [])
            dia9 = cobertura.mes(PER, hoy=date(2026, 12, 10))[8]
            self.assertEqual((dia9.recibido.esperados, dia9.recibido.encontrados, dia9.nombre), (13, 12, "Parcial"))
            self.assertEqual(Hallazgo.objects.get().detalle["periodos_afectados"][0]["periodo"], PER)
            # Tras restaurar: recargar un ZIP sigue sin duplicar y el XML que faltaba completa el día.
            r = lotes.procesar_zip(*self.p["zips"][8])
            self.assertEqual((r.lote.intento, r.lote.nuevos, r.lote.duplicados), (2, 0, 16))
            self.assertEqual(registrar_cfdi(*self.p["faltante"]).estado, "nuevo")
            self.assertEqual(cobertura.mes(PER, hoy=date(2026, 12, 10))[8].nombre, "Completo")
            # Los disparadores de F02 viajaron con el respaldo.
            for sql in ("UPDATE documento_fiscal SET estado_sat = 'vigente' WHERE estado_sat = 'cancelado'", "DELETE FROM ingesta_lote_item",
                        "UPDATE cfdi_metadato SET estatus = 'vigente' WHERE estatus = 'cancelado'", "DELETE FROM hallazgo"):
                with self.assertRaises(DatabaseError, msg=sql), transaction.atomic(), connection.cursor() as c:
                    c.execute(sql)
