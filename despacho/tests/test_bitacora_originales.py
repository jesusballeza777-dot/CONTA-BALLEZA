"""F00.3 y F00.4 · Bitácora encadenada (V-15) y almacén de originales inmutable."""
import os
from pathlib import Path

from django.conf import settings
from django.db import DatabaseError, connection, transaction
from django.test import TestCase

from despacho import bitacora as bit
from despacho.contexto import contexto_empresa
from despacho.esquemas import ident
from libro.models import FuenteArchivo

from .base import ajustes, escenario, subir


@ajustes
class Bitacora(TestCase):
    @classmethod
    def setUpTestData(cls):
        escenario(cls)

    def test_cadena_integra(self):
        with contexto_empresa(self.a, self.contador, "contador"):
            for i in range(5):
                bit.registrar("EVENTO", {"i": i, "texto": "ñandú & acentos"})
            v = bit.verificar()
        self.assertTrue(v["ok"])
        self.assertGreaterEqual(v["total"], 7)

    def test_update_y_delete_bloqueados_aun_para_el_dueno(self):
        for sql in ("UPDATE {}.bitacora SET evento='X'", "DELETE FROM {}.bitacora"):
            with self.subTest(sql=sql), self.assertRaises(DatabaseError):
                with transaction.atomic():
                    with connection.cursor() as c:
                        c.execute(sql.format(ident(self.a.esquema)))

    def test_alteracion_detectada_en_el_registro_exacto(self):
        with contexto_empresa(self.a, self.contador, "contador"):
            ids = [bit.registrar("E", {"n": n}) for n in range(4)]
        esq = ident(self.a.esquema)
        with connection.cursor() as c:
            c.execute(f"ALTER TABLE {esq}.bitacora DISABLE TRIGGER bitacora_sin_cambios")
            c.execute(f"UPDATE {esq}.bitacora SET detalle = '{{\"n\": 99}}'::jsonb WHERE id = %s", [ids[2]])
            c.execute(f"ALTER TABLE {esq}.bitacora ENABLE TRIGGER bitacora_sin_cambios")
        with contexto_empresa(self.a, self.contador, "contador"):
            v = bit.verificar()
        self.assertEqual((v["ok"], v["roto_en"]), (False, ids[2]))

    def test_borrar_un_registro_tambien_se_detecta(self):
        with contexto_empresa(self.a, self.contador, "contador"):
            ids = [bit.registrar("E", {"n": n}) for n in range(3)]
        esq = ident(self.a.esquema)
        with connection.cursor() as c:
            c.execute(f"ALTER TABLE {esq}.bitacora DISABLE TRIGGER bitacora_sin_cambios")
            c.execute(f"DELETE FROM {esq}.bitacora WHERE id = %s", [ids[1]])
            c.execute(f"ALTER TABLE {esq}.bitacora ENABLE TRIGGER bitacora_sin_cambios")
        with contexto_empresa(self.a, self.contador, "contador"):
            self.assertEqual(bit.verificar()["roto_en"], ids[2])

    def test_bitacora_del_despacho_encadenada(self):
        bit.registrar_despacho("PRUEBA", {"x": 1})
        with connection.cursor() as c:
            self.assertTrue(bit.verificar_cadena(c, bit.TABLA_DESPACHO)["ok"])


@ajustes
class Originales(TestCase):
    @classmethod
    def setUpTestData(cls):
        escenario(cls)

    def test_mismo_contenido_cero_efectos(self):
        fa1, n1 = subir(self.a, self.aux_a, "V-001.xml", b"<a/>")
        fa2, n2 = subir(self.a, self.aux_a, "otro_nombre.xml", b"<a/>")
        self.assertEqual((n1, n2, fa1.id), (True, False, fa2.id))
        with contexto_empresa(self.a, self.contador, "contador"):
            self.assertEqual(FuenteArchivo.objects.count(), 1)

    def test_mismo_contenido_en_dos_empresas_queda_separado(self):
        fa_a, _ = subir(self.a, self.aux_a, "V-001.xml", b"<igual/>")
        fa_b, nuevo = subir(self.b, self.aux_b, "V-001.xml", b"<igual/>")
        self.assertTrue(nuevo)
        base = Path(settings.ORIGINALES_DIR)
        self.assertTrue((base / self.a.esquema / fa_a.ruta).exists())
        self.assertTrue((base / self.b.esquema / fa_b.ruta).exists())

    def test_archivo_de_solo_lectura_con_su_huella(self):
        import hashlib
        fa, _ = subir(self.a, self.aux_a, "estado.pdf", b"%PDF-1.4 sintetico")
        p = Path(settings.ORIGINALES_DIR) / self.a.esquema / fa.ruta
        self.assertEqual(hashlib.sha256(p.read_bytes()).hexdigest(), fa.huella)
        self.assertEqual(p.stat().st_mode & 0o222, 0)
        self.assertEqual(fa.tipo, "pdf")
