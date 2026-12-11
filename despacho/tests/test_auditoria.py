"""Auditoría F00 · pruebas de regresión de lo que encontró la revisión de la base (aislamiento, respaldo, arranque).

Cada prueba fija un hallazgo: si alguien deshace la corrección, la prueba lo dice.
"""
import json
import os
import re
import tarfile
import tempfile
from pathlib import Path
from unittest import mock

from django.conf import settings
from django.db import connection, transaction
from django.db.utils import DatabaseError
from django.test import TestCase, TransactionTestCase, override_settings

from despacho import respaldo as svc_respaldo
from despacho.contexto import contexto_empresa
from despacho.esquemas import (BaseConDatosReales, RFC_RE, eliminar_todas_las_estructuras, exigir_base_de_demostracion, ident, migrar_empresa,
                               nombre_esquema)
from despacho.models import BitacoraDespacho, Empresa, MigracionEmpresa
from despacho.respaldo import RespaldoInvalido, respaldar, restaurar, verificar_respaldo
from despacho.servicios import ErrorAlta, crear_empresa
from libro.originales import celda_csv, leer_carga

from .base import MIC, PER, SNO, ajustes, cliente, escenario, subir


def reempacar(archivo, tmp, cambiar=None, sin_firma=False, refirmar=False):
    """Desarma un respaldo, deja cambiar su manifiesto y lo vuelve a armar (como haría quien lo altera)."""
    with tarfile.open(archivo) as t:
        t.extractall(tmp, filter="data")
    ruta = Path(tmp, "manifiesto.json")
    man = json.loads(ruta.read_text())
    if cambiar:
        cambiar(man)
        ruta.write_text(json.dumps(man))
    if refirmar:
        Path(tmp, "firma.txt").write_text(svc_respaldo._firma(ruta.read_bytes()), encoding="ascii")
    malo = Path(tmp) / "otro.tar.gz"
    with tarfile.open(malo, "w:gz") as t:
        for p in ("manifiesto.json", "firma.txt", "esquema.dump", "originales"):
            if p == "firma.txt" and sin_firma:
                continue
            t.add(Path(tmp) / p, arcname=p)
    return malo


@ajustes
class RespaldoFirmado(TransactionTestCase):
    def setUp(self):
        escenario(self)
        self.fa, _ = subir(self.a, self.aux_a, "V-001.xml", b"<cfdi SNO/>")

    def tearDown(self):
        eliminar_todas_las_estructuras()

    def test_el_respaldo_nace_firmado_y_privado(self):
        archivo = respaldar(self.a)
        self.assertEqual(verificar_respaldo(archivo)["firma"], "valida")
        self.assertEqual(os.stat(archivo).st_mode & 0o077, 0, "El respaldo trae la contabilidad completa: sólo lo lee su dueño")

    def test_sin_firma_no_se_restaura_salvo_decision_explicita(self):
        archivo = respaldar(self.a)
        with tempfile.TemporaryDirectory() as tmp:
            sin = reempacar(archivo, tmp, sin_firma=True)
            self.assertEqual(verificar_respaldo(sin)["firma"], "ausente")
            with self.assertRaisesMessage(RespaldoInvalido, "La firma del respaldo es ausente"):
                restaurar(sin)
            self.assertEqual(restaurar(sin, aceptar_sin_firma=True)["firma"], "ausente")

    def test_manifiesto_alterado_tiene_firma_invalida(self):
        archivo = respaldar(self.a)
        with tempfile.TemporaryDirectory() as tmp:
            malo = reempacar(archivo, tmp, cambiar=lambda m: m.update(creado="2020-01-01T00:00:00"))
            self.assertEqual(verificar_respaldo(malo)["firma"], "invalida")
            with self.assertRaises(RespaldoInvalido):
                restaurar(malo)

    def test_ruta_de_original_fuera_del_almacen_se_rechaza(self):
        """Un manifiesto que apunta a ../../ no puede escribir fuera del almacén aunque venga bien firmado."""
        archivo = respaldar(self.a)
        for ruta in ("../../../../tmp/pwn", "/etc/cron.d/pwn", "ab/../../x"):
            with tempfile.TemporaryDirectory() as tmp:
                malo = reempacar(archivo, tmp, cambiar=lambda m: m["originales"][0].update(ruta=ruta), refirmar=True)
                with self.assertRaisesMessage(RespaldoInvalido, "huella o ruta inválida"):
                    restaurar(malo)

    def test_respaldo_de_otro_esquema_no_se_restaura_sobre_esta_empresa(self):
        archivo = respaldar(self.a)
        with tempfile.TemporaryDirectory() as tmp:
            malo = reempacar(archivo, tmp, cambiar=lambda m: m.update(rfc=MIC), refirmar=True)
            with self.assertRaises(RespaldoInvalido):
                restaurar(malo)
        with connection.cursor() as c:
            c.execute("SELECT count(*) FROM pg_namespace WHERE nspname LIKE %s", [nombre_esquema(MIC) + "\\_previo%"])
            self.assertEqual(c.fetchone()[0], 0, "La otra empresa no se tocó")

    def test_si_la_restauracion_falla_la_empresa_conserva_su_esquema(self):
        archivo = respaldar(self.a)
        with mock.patch("despacho.respaldo._restaurar_esquema", side_effect=RuntimeError("pg_restore falló")):
            with self.assertRaises(RuntimeError):
                restaurar(archivo)
        with connection.cursor() as c:
            c.execute("SELECT count(*) FROM pg_namespace WHERE nspname = %s", [self.a.esquema])
            self.assertEqual(c.fetchone()[0], 1, "El esquema anterior volvió a su nombre: la empresa no se queda sin datos")
        self.assertContains(cliente(self.aux_a).get(f"/e/{SNO}/{PER}/originales/"), self.fa.huella[:16])


@ajustes
class RolesYRutas(TestCase):
    @classmethod
    def setUpTestData(cls):
        escenario(cls)

    def test_el_rol_de_una_empresa_no_lee_usuarios_sesiones_ni_la_bitacora_del_despacho(self):
        for tabla in ("auth_user", "django_session", "despacho_bitacoradespacho"):
            with contexto_empresa(self.a, self.aux_a, "auxiliar"):
                with self.assertRaises(DatabaseError, msg=tabla):
                    with transaction.atomic(), connection.cursor() as c:
                        c.execute(f"SELECT count(*) FROM public.{ident(tabla)}")

    def test_el_rol_de_una_empresa_no_usa_secuencias_de_tablas_que_no_escribe(self):
        with contexto_empresa(self.a, self.aux_a, "auxiliar"):
            with self.assertRaises(DatabaseError):
                with transaction.atomic(), connection.cursor() as c:
                    c.execute("SELECT nextval('poliza_id_seq')")

    def test_un_periodo_invalido_en_la_ruta_es_404(self):
        c = cliente(self.aux_a)
        for malo in ("2026-13", "2026-00", "abcd-ef", "2026-1", "2026-12x"):
            self.assertEqual(c.get(f"/e/{SNO}/{malo}/").status_code, 404, malo)
        self.assertEqual(c.get(f"/e/{SNO}/{PER}/").status_code, 200)

    def test_confirmar_no_distingue_rfc_inexistente_de_rfc_ajeno(self):
        """Quien no tiene asignación recibe lo mismo exista o no la empresa: la pantalla no sirve para enumerar RFC."""
        c = cliente(self.aux_a)
        ajeno, inexistente = c.post(f"/despacho/empresas/{MIC}/confirmar/"), c.post("/despacho/empresas/XXX010101XX1/confirmar/")
        self.assertEqual((ajeno.status_code, inexistente.status_code), (404, 404))
        sin_token = lambda r: re.sub(rb'name="csrfmiddlewaretoken" value="[^"]*"', b"", r.content)      # noqa: E731
        self.assertEqual(sin_token(ajeno), sin_token(inexistente))
        self.assertEqual(BitacoraDespacho.objects.filter(evento="ACCESO_DENEGADO").count(), 2)

    def test_expresiones_de_rfc_no_aceptan_salto_de_linea_final(self):
        self.assertIsNone(RFC_RE.match(SNO + "\n"))
        with self.assertRaises(ValueError):
            ident("e_sno2001019x1\n")

    def test_dos_rfc_que_caen_en_el_mismo_esquema_no_se_dan_de_alta(self):
        """Ñ y & se escriben n e y en el nombre del esquema: PEÑ… y PEN… chocarían en la misma estructura."""
        from datetime import date
        Empresa.objects.create(rfc="PEN010101AB1", razon_social="Previa", esquema=nombre_esquema("PEÑ010101AB1"), estado="activa",
                               moneda_registro="MXN", creada_por="socio")
        with self.assertRaisesMessage(ErrorAlta, "choca con el esquema de otra empresa"):
            crear_empresa(rfc="PEÑ010101AB1", razon_social="Otra", regimen="601", vigente_desde=date(2026, 1, 1), creada_por=self.socio)

    def test_la_moneda_de_registro_es_mxn(self):
        from datetime import date
        with self.assertRaisesMessage(ErrorAlta, "moneda de registro es MXN"):
            crear_empresa(rfc="TEC2103087Q2", razon_social="Otra", regimen="601", vigente_desde=date(2026, 1, 1), creada_por=self.socio,
                          moneda="USD")

    def test_la_demostracion_no_borra_una_base_con_empresas_reales(self):
        Empresa.objects.create(rfc="REA010101AB1", razon_social="Cliente real", esquema="e_rea010101ab1", estado="activa",
                               moneda_registro="MXN", creada_por="socio")
        with mock.patch.dict(connection.settings_dict, {"NAME": "despacho"}), mock.patch.dict(os.environ, {"DESPACHO_DEMO_FORZAR": ""}):
            with self.assertRaisesMessage(BaseConDatosReales, "REA010101AB1"):
                exigir_base_de_demostracion()
        exigir_base_de_demostracion()                # en la base de pruebas sí corre

    def test_migrar_no_degrada_un_registro_ya_aplicado(self):
        antes = list(MigracionEmpresa.objects.filter(empresa=self.a).values_list("version", "estado", "aplicada_en"))
        self.assertEqual(migrar_empresa(self.a), (True, "al día"))
        self.assertEqual(list(MigracionEmpresa.objects.filter(empresa=self.a).values_list("version", "estado", "aplicada_en")), antes,
                         "Volver a migrar una empresa al día no aplica ni marca nada")

    def test_celdas_de_exportacion_no_son_formulas(self):
        self.assertEqual([celda_csv(x) for x in ("=1+1", "+52 81", "-5", "@SUM(A1)", "\tx", "Renta", "", None, 12)],
                         ["'=1+1", "'+52 81", "'-5", "'@SUM(A1)", "'\tx", "Renta", "", "", "12"])

    def test_la_carga_se_rechaza_por_tamano_antes_de_leerla(self):
        class Enorme:
            name, size = "x.bin", 10 ** 12

            def read(self, *a):
                raise AssertionError("No debe leerse un archivo que ya se sabe demasiado grande")
        self.assertIsNone(leer_carga(Enorme(), maximo=1024))


class Arranque(TestCase):
    def test_sin_debug_no_arranca_con_la_clave_de_desarrollo(self):
        import subprocess
        import sys
        env = {**os.environ, "DJANGO_DEBUG": "0", "DJANGO_SETTINGS_MODULE": "config.settings"}
        env.pop("DJANGO_SECRET_KEY", None)
        r = subprocess.run([sys.executable, "-c", "import django; django.setup()"], cwd=settings.BASE_DIR, env=env, capture_output=True, text=True)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("DJANGO_SECRET_KEY", r.stderr)

    @override_settings(DEBUG=False)
    def test_los_mensajes_viajan_en_la_sesion_no_en_una_cookie(self):
        self.assertEqual(settings.MESSAGE_STORAGE, "django.contrib.messages.storage.session.SessionStorage")
        self.assertTrue(settings.SESSION_COOKIE_HTTPONLY)
