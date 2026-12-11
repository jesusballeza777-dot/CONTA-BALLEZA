"""F00.5 · Respaldo y restauración de un RFC (RQ-38) y V-32 · migraciones por empresa reanudables."""
import json
import os
import shutil
import tarfile
import tempfile
from pathlib import Path

from django.conf import settings
from django.db import connection
from django.test import TransactionTestCase, override_settings

from despacho import bitacora as bit
from despacho.contexto import contexto_empresa
from despacho.esquemas import eliminar_todas_las_estructuras, esquema_al_dia, ident, migrar_empresa
from despacho.models import MigracionEmpresa
from despacho.respaldo import RespaldoInvalido, respaldar, restaurar, verificar_respaldo
from libro.models import FuenteArchivo

from .base import MIC, PER, ajustes, cliente, escenario, subir


class ConEsquemas(TransactionTestCase):
    def tearDown(self):
        eliminar_todas_las_estructuras()


@ajustes
class Respaldo(ConEsquemas):
    def setUp(self):
        escenario(self)
        self.fa, _ = subir(self.a, self.aux_a, "V-001.xml", b"<cfdi SNO/>")
        subir(self.b, self.aux_b, "V-001.xml", b"<cfdi MIC/>")

    def cabeza(self, empresa):
        with connection.cursor() as c:
            return bit.verificar_cadena(c, f"{ident(empresa.esquema)}.bitacora")

    def test_respaldo_verificado_en_base_aislada(self):
        v = verificar_respaldo(respaldar(self.a))
        self.assertTrue(v["ok"], v["errores"])
        self.assertEqual(v["conteos"]["fuente_archivo"], 1)

    def test_restauracion_tras_perdida_no_toca_la_otra_empresa(self):
        archivo = respaldar(self.a)
        antes_b = self.cabeza(self.b)
        with connection.cursor() as c:
            c.execute(f"DROP SCHEMA {ident(self.a.esquema)} CASCADE")
        ruta = Path(settings.ORIGINALES_DIR) / self.a.esquema / self.fa.ruta
        os.chmod(ruta, 0o644)
        ruta.unlink()
        r = restaurar(archivo)
        self.assertIsNone(r["esquema_previo"])
        self.assertTrue(self.cabeza(self.a)["ok"])
        self.assertTrue(ruta.exists())
        self.assertEqual(self.cabeza(self.b), antes_b)
        self.assertTrue(esquema_al_dia(self.a))
        r = cliente(self.aux_a).get(f"/e/{self.a.rfc}/{PER}/originales/")
        self.assertContains(r, self.fa.huella[:16])

    def test_restaurar_conserva_el_esquema_anterior_renombrado(self):
        archivo = respaldar(self.a)
        with contexto_empresa(self.a, self.contador, "contador"):
            bit.registrar("DESPUES_DEL_RESPALDO", {})
        r = restaurar(archivo)
        self.assertTrue(r["esquema_previo"].startswith(self.a.esquema + "_previo_"))
        with contexto_empresa(self.a, self.contador, "contador"):
            from libro.models import Bitacora
            self.assertFalse(Bitacora.objects.filter(evento="DESPUES_DEL_RESPALDO").exists())

    def test_respaldo_alterado_se_rechaza(self):
        archivo = respaldar(self.a)
        with tempfile.TemporaryDirectory() as tmp:
            with tarfile.open(archivo) as t:
                t.extractall(tmp, filter="data")
            m = json.loads(Path(tmp, "manifiesto.json").read_text())
            m["conteos"]["fuente_archivo"] = 5
            Path(tmp, "manifiesto.json").write_text(json.dumps(m))
            malo = Path(tmp) / "malo.tar.gz"
            with tarfile.open(malo, "w:gz") as t:
                for p in ("manifiesto.json", "esquema.dump", "originales"):
                    t.add(Path(tmp) / p, arcname=p)
            self.assertFalse(verificar_respaldo(malo)["ok"])
            with self.assertRaises(RespaldoInvalido):
                restaurar(malo)


@ajustes
class MigracionesPorEmpresa(ConEsquemas):
    def setUp(self):
        escenario(self)
        self.dir = tempfile.mkdtemp()
        shutil.copy(Path(settings.EMPRESA_SQL_DIR) / "0001_base.sql", self.dir)
        Path(self.dir, "0002_prueba.sql").write_text("CREATE TABLE prueba_v32 (id int);")

    def test_falla_en_una_empresa_no_detiene_a_las_demas_y_se_reanuda(self):
        with connection.cursor() as c:  # provoca el choque sólo en MIC
            c.execute(f"CREATE TABLE {ident(self.b.esquema)}.prueba_v32 (x int)")
        with override_settings(EMPRESA_SQL_DIR=self.dir):
            ok_a, _ = migrar_empresa(self.a)
            ok_b, detalle = migrar_empresa(self.b)
            self.assertTrue(ok_a)
            self.assertFalse(ok_b)
            self.assertIn("0002_prueba", detalle)
            self.assertEqual(MigracionEmpresa.objects.get(empresa=self.b, version="0002_prueba").estado, "error")
            self.assertEqual(cliente(self.aux_b).get(f"/e/{MIC}/{PER}/").status_code, 503)
            with connection.cursor() as c:
                c.execute(f"DROP TABLE {ident(self.b.esquema)}.prueba_v32")
            self.assertTrue(migrar_empresa(self.b)[0])
            self.assertTrue(esquema_al_dia(self.b))
            self.assertEqual(MigracionEmpresa.objects.filter(empresa=self.a, version="0001_base").count(), 1)
