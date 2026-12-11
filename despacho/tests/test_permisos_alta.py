"""F00.2 y F00.6 · Permisos por función, alta de empresa y perfil con vigencias (M01, M16)."""
from datetime import date

from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import IntegrityError, connection, transaction
from django.test import TestCase

from despacho.contexto import contexto_empresa
from despacho.models import Empresa
from despacho.permisos import PERMISOS
from despacho.servicios import ErrorAlta, crear_empresa, nueva_vigencia_perfil, perfil_en
from libro.models import Periodo, PerfilVigencia

from .base import PER, SNO, ajustes, cliente, escenario


@ajustes
class Permisos(TestCase):
    @classmethod
    def setUpTestData(cls):
        escenario(cls)

    def test_matriz(self):
        self.assertEqual(PERMISOS["ver_bitacora"], {"contador"})
        self.assertEqual(PERMISOS["subir_original"], {"auxiliar", "contador"})

    def test_fiscalista_no_sube_originales(self):
        r = cliente(self.fiscal).post(f"/e/{SNO}/{PER}/originales/", {"archivo": SimpleUploadedFile("x.xml", b"<x/>")})
        self.assertEqual(r.status_code, 403)

    def test_auxiliar_no_ve_bitacora_y_contador_si(self):
        self.assertEqual(cliente(self.aux_a).get(f"/e/{SNO}/{PER}/bitacora/").status_code, 403)
        self.assertEqual(cliente(self.contador).get(f"/e/{SNO}/{PER}/bitacora/").status_code, 200)

    def test_permiso_denegado_queda_en_bitacora(self):
        cliente(self.aux_a).get(f"/e/{SNO}/{PER}/bitacora/")
        with contexto_empresa(self.a, self.contador, "contador"):
            from libro.models import Bitacora
            self.assertTrue(Bitacora.objects.filter(evento="PERMISO_DENEGADO", usuario="aux_a").exists())


@ajustes
class Alta(TestCase):
    @classmethod
    def setUpTestData(cls):
        escenario(cls, confirmar=False)

    def test_nace_por_confirmar_y_auxiliar_no_entra(self):
        self.assertEqual(self.a.estado, "por_confirmar")
        self.assertEqual(cliente(self.aux_a).get(f"/e/{SNO}/").status_code, 404)
        self.assertEqual(cliente(self.contador).get(f"/e/{SNO}/", follow=True).status_code, 200)

    def test_contador_confirma_por_la_pantalla(self):
        r = cliente(self.contador).post(f"/despacho/empresas/{SNO}/confirmar/")
        self.assertEqual(r.status_code, 302)
        self.assertEqual(Empresa.objects.get(rfc=SNO).estado, "activa")
        self.assertEqual(cliente(self.aux_a).get(f"/e/{SNO}/", follow=True).status_code, 200)

    def test_auxiliar_no_puede_confirmar(self):
        self.assertEqual(cliente(self.aux_a).post(f"/despacho/empresas/{SNO}/confirmar/").status_code, 404)
        self.assertEqual(Empresa.objects.get(rfc=SNO).estado, "por_confirmar")

    def test_socio_crea_por_formulario(self):
        r = cliente(self.socio).post("/despacho/empresas/nueva/", {
            "rfc": "rcn1905153k7", "razon_social": "Refacciones del Centro Norte", "regimen": "601",
            "vigente_desde": "2027-01-01", "moneda": "MXN", "sucursales": "A:Sucursal A, B:Sucursal B",
            "contador": self.contador.pk, "auxiliares": [self.aux_a.pk]})
        self.assertEqual(r.status_code, 302)
        e = Empresa.objects.get(rfc="RCN1905153K7")
        self.assertEqual((e.estado, e.esquema), ("por_confirmar", "e_rcn1905153k7"))
        with contexto_empresa(e, self.socio, "socio"):
            self.assertEqual(Periodo.objects.first().anio_mes, "2027-01")
            from libro.models import Sucursal
            self.assertEqual([s.codigo for s in Sucursal.objects.all()], ["A", "B"])

    def test_no_socio_no_crea(self):
        self.assertEqual(cliente(self.contador).get("/despacho/empresas/nueva/").status_code, 403)

    def test_rfc_invalido_y_duplicado(self):
        with self.assertRaises(ErrorAlta):
            crear_empresa(rfc="NO-ES-RFC", razon_social="X", regimen="601", vigente_desde=date(2026, 1, 1), creada_por=self.socio)
        with self.assertRaisesMessage(ErrorAlta, "actualizar constancia"):
            crear_empresa(rfc=SNO, razon_social="X", regimen="601", vigente_desde=date(2026, 1, 1), creada_por=self.socio)

    def test_campos_de_moneda_sucursal_fuente_y_version_existen(self):
        with connection.cursor() as c:
            c.execute("SELECT table_name, column_name FROM information_schema.columns WHERE table_schema = %s", [self.a.esquema])
            cols = set(c.fetchall())
        for esperado in [("poliza_linea", "moneda"), ("poliza_linea", "sucursal"), ("poliza_linea", "tipo_cambio"),
                         ("poliza", "fuente_id"), ("poliza", "version"), ("fuente_archivo", "version")]:
            self.assertIn(esperado, cols)


@ajustes
class Vigencias(TestCase):
    @classmethod
    def setUpTestData(cls):
        escenario(cls)

    def test_dos_vigencias_desde_el_mismo_dia_se_rechazan(self):
        with contexto_empresa(self.a, self.contador, "contador"):
            with self.assertRaises(IntegrityError):
                with transaction.atomic():
                    PerfilVigencia.objects.create(regimen="626", vigente_desde=date(2026, 1, 1), creado_por="x")

    def test_cambio_para_enero_conserva_diciembre(self):
        with contexto_empresa(self.a, self.contador, "contador"):
            nueva_vigencia_perfil("626", date(2027, 1, 1), "Cambio", self.contador)
            self.assertEqual(perfil_en(date(2026, 12, 31)).regimen, "601")
            self.assertEqual(perfil_en(date(2027, 1, 1)).regimen, "626")
            self.assertEqual(PerfilVigencia.objects.count(), 2)
