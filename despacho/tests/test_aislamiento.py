"""F00.1 · Fuga A/B = 0 en consulta, búsqueda, exportación, caché y tareas (V-13, V-31, V-42, RQ-25)."""
import re

from django.core.cache import cache
from django.db import DatabaseError, connection, transaction
from django.test import TestCase

from despacho.bitacora import verificar
from despacho.contexto import SinEmpresa, cache_get, contexto_empresa
from despacho.esquemas import ident
from despacho.models import BitacoraDespacho
from despacho.servicios import revocar
from despacho.tareas import ejecutar_tarea
from libro.models import FuenteArchivo

from .base import MIC, PER, SNO, ajustes, cliente, escenario, subir


@ajustes
class Aislamiento(TestCase):
    @classmethod
    def setUpTestData(cls):
        escenario(cls)
        cls.fa_a, _ = subir(cls.a, cls.aux_a, "V-001.xml", b"<cfdi folio='V-001' emisor='SNO'/>")
        subir(cls.a, cls.aux_a, "estado.csv", b"fecha,abono\n2026-12-04,11600\n")
        cls.fa_b, _ = subir(cls.b, cls.aux_b, "V-001.xml", b"<cfdi folio='V-001' emisor='MIC'/>")

    def setUp(self):
        cache.clear()

    def test_ruta_ajena_e_inexistente_responden_igual(self):
        c = cliente(self.aux_a)
        r1, r2 = c.get(f"/e/{MIC}/{PER}/"), c.get("/e/XAX010101AB1/")
        quitar = lambda r: re.sub(r'value="[^"]+"', "", r.content.decode())
        self.assertEqual((r1.status_code, r2.status_code), (404, 404))
        self.assertEqual(quitar(r1), quitar(r2))
        self.assertEqual(BitacoraDespacho.objects.filter(evento="ACCESO_DENEGADO").count(), 2)

    def test_ruta_propia_si_entra(self):
        self.assertEqual(cliente(self.aux_a).get(f"/e/{SNO}/{PER}/").status_code, 200)
        self.assertEqual(cliente(self.aux_a).get(f"/e/{SNO.lower()}/{PER}/").status_code, 200)

    def test_busqueda_solo_ve_su_empresa(self):
        txt = cliente(self.contador).get(f"/e/{SNO}/{PER}/buscar/", {"q": "V-001"}).content.decode()
        self.assertIn(self.fa_a.huella, txt)
        self.assertNotIn(self.fa_b.huella, txt)

    def test_exportacion_lleva_rfc_y_no_mezcla(self):
        r = cliente(self.contador).get(f"/e/{MIC}/{PER}/originales/exportar.csv")
        txt = r.content.decode("utf-8-sig")
        self.assertIn(MIC, r["Content-Disposition"])
        self.assertIn(f"# RFC: {MIC}", txt)
        self.assertIn(self.fa_b.huella, txt)
        self.assertNotIn(self.fa_a.huella, txt)

    def test_cache_con_llave_por_rfc(self):
        c = cliente(self.contador)
        ta = re.search(r"<b>(\d+)</b><span>Originales", c.get(f"/e/{SNO}/{PER}/").content.decode()).group(1)
        tb = re.search(r"<b>(\d+)</b><span>Originales", c.get(f"/e/{MIC}/{PER}/").content.decode()).group(1)
        self.assertEqual((ta, tb), ("2", "1"))
        with contexto_empresa(self.b, self.contador, "contador"):
            self.assertEqual(cache_get("total_originales"), 1)

    def test_cache_sin_contexto_falla(self):
        with self.assertRaises(SinEmpresa):
            cache_get("total_originales")

    def test_rol_de_bd_no_lee_otro_esquema(self):
        with contexto_empresa(self.a, self.contador, "contador"):
            with self.assertRaises(DatabaseError) as e:
                with transaction.atomic():
                    with connection.cursor() as c:
                        c.execute(f"SELECT count(*) FROM {ident(self.b.esquema)}.fuente_archivo")
        self.assertIn("permission denied", str(e.exception))

    def test_rol_de_bd_no_borra_originales_ni_escribe_polizas(self):
        with contexto_empresa(self.a, self.contador, "contador"):
            for sql in ("DELETE FROM fuente_archivo", "UPDATE fuente_archivo SET nombre = 'x'",
                        "INSERT INTO poliza (clave_idem, tipo, folio, fecha_economica, concepto, validado_por) VALUES ('k','diario','D-1','2026-12-01','x','y')"):
                with self.subTest(sql=sql), self.assertRaises(DatabaseError):
                    with transaction.atomic():
                        with connection.cursor() as c:
                            c.execute(sql)

    def test_fuera_de_contexto_no_hay_tablas_de_empresa(self):
        with self.assertRaises(DatabaseError):
            with transaction.atomic():
                FuenteArchivo.objects.count()

    def test_contexto_anidado_prohibido(self):
        with contexto_empresa(self.a, self.contador, "contador"):
            with self.assertRaises(RuntimeError):
                with contexto_empresa(self.b, self.contador, "contador"):
                    pass
            self.assertEqual(FuenteArchivo.objects.count(), 2)

    def test_asignacion_vencida_o_revocada(self):
        from datetime import date
        from despacho.models import Asignacion
        Asignacion.objects.filter(usuario=self.aux_a).update(vigente_hasta=date(2020, 1, 1))
        self.assertEqual(cliente(self.aux_a).get(f"/e/{SNO}/{PER}/").status_code, 404)
        revocar(self.aux_b, self.b, por=self.socio)
        self.assertEqual(cliente(self.aux_b).get(f"/e/{MIC}/{PER}/").status_code, 404)

    def test_tarea_con_permiso_revocado_no_escribe(self):
        from despacho.bitacora import registrar
        with contexto_empresa(self.b, self.contador, "contador"):
            antes = verificar()["total"]
        revocar(self.aux_b, self.b, por=self.socio)
        res = ejecutar_tarea(MIC, self.aux_b, "prueba", lambda ctx: (ctx.verificar(), registrar("X", {}))[1])
        self.assertIsNone(res)
        with contexto_empresa(self.b, self.contador, "contador"):
            self.assertEqual(verificar()["total"], antes)
        self.assertTrue(BitacoraDespacho.objects.filter(evento="TAREA_CANCELADA").exists())

    def test_tarea_con_permiso_escribe_en_su_empresa(self):
        from despacho.bitacora import registrar
        ejecutar_tarea(SNO, self.aux_a, "prueba", lambda ctx: (ctx.verificar(), registrar("TAREA_OK", {}))[1])
        with contexto_empresa(self.a, self.contador, "contador"):
            from libro.models import Bitacora
            self.assertTrue(Bitacora.objects.filter(evento="TAREA_OK").exists())
        with contexto_empresa(self.b, self.contador, "contador"):
            self.assertFalse(Bitacora.objects.filter(evento="TAREA_OK").exists())

    def test_periodo_inexistente(self):
        self.assertEqual(cliente(self.aux_a).get(f"/e/{SNO}/2031-01/").status_code, 404)

    def test_sin_sesion_pide_entrar(self):
        from django.test import Client
        r = Client().get(f"/e/{SNO}/{PER}/")
        self.assertEqual(r.status_code, 302)
        self.assertIn("/entrar/", r["Location"])
