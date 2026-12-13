"""Contratos del marco común verificados sobre vistas y usuarios reales de prueba."""
from django.test import Client, TestCase
from lxml import html

from despacho.servicios import dar_acceso_dueno
from .base import MIC, PER, SNO, ajustes, cliente, nucleo

RAIZ = f"/e/{SNO}/{PER}/"


@ajustes
class Presentacion(TestCase):
    @classmethod
    def setUpTestData(cls):
        nucleo(cls)
        acceso, _ = dar_acceso_dueno(cls.a, "externo_qa", "ejemplo-sintetico-2026", cls.socio)
        cls.dueno = acceso.usuario

    def pagina(self, usuario, ruta):
        r = cliente(usuario).get(RAIZ + ruta)
        self.assertEqual(r.status_code, 200)
        pagina = html.fromstring(r.content.decode())
        ids = pagina.xpath("//@id")
        self.assertEqual(len(ids), len(set(ids)), ruta)
        for form in pagina.xpath('//form[@method="post"]'):
            self.assertTrue(form.xpath('.//input[@name="csrfmiddlewaretoken"]/@value'), ruta)
        return pagina

    def test_menu_por_funcion_y_ruta(self):
        for usuario, nomina, bitacora in ((self.aux_a, False, False), (self.contador, True, True),
                                         (self.socio, True, False), (self.fiscal, False, False)):
            with self.subTest(usuario=usuario.username):
                pagina = self.pagina(usuario, "balanza/")
                menu = pagina.get_element_by_id("modulos")
                self.assertEqual(menu.xpath('.//a[@class="on"]/@href'), [RAIZ + "balanza/"])
                destinos = menu.xpath('.//a/@href')
                self.assertEqual(len(destinos), len(set(destinos)))
                self.assertTrue(all(url.startswith(RAIZ) for url in destinos))
                self.assertEqual(RAIZ + "nomina/" in destinos, nomina)
                self.assertEqual(RAIZ + "bitacora/" in destinos, bitacora)
                self.assertNotIn(RAIZ + "sucursales/", destinos)

    def test_portal_sin_navegacion_interna(self):
        p = self.pagina(self.dueno, "dueno/")
        self.assertFalse(p.xpath('//nav|//*[@id="buscar_q"]|//script'))
        self.assertIn("PORTAL DEL DUEÑO", p.text_content())
        self.assertEqual(cliente(self.dueno).get(RAIZ + "balanza/").status_code, 403)

    def test_error_indistinguible_y_sin_contexto(self):
        c = cliente(self.aux_a)
        paginas = []
        for empresa in (MIC, "ZZZ010101AAA"):
            r = c.get(f"/e/{empresa}/{PER}/")
            self.assertEqual(r.status_code, 404)
            self.assertNotContains(r, empresa, status_code=404)
            paginas.append(html.fromstring(r.content.decode()).text_content())
        self.assertEqual(*paginas)

    def test_captura_accesible_y_f3(self):
        p = self.pagina(self.aux_a, "polizas/nueva/")
        self.assertEqual(p.get_element_by_id("captura").get("action"), RAIZ + "polizas/nueva/")
        self.assertIsNotNone(p.get_element_by_id("revisar").get("disabled"))
        q = p.get_element_by_id("f3_q")
        self.assertTrue(q.xpath("ancestor::label"))
        self.assertEqual(q.get("hx-get"), RAIZ + "cuentas/f3/")
        self.assertEqual(q.get("hx-target"), "#f3_res")
        self.assertEqual(q.get("hx-trigger"), "input changed delay:150ms, buscar")

    def test_filtros_consulta_y_descarga(self):
        p = self.pagina(self.contador, "polizas/?cuenta=102")
        self.assertEqual(p.get_element_by_id("filtros").get("method"), "get")
        self.assertTrue(p.xpath('//label/input[@name="cuenta" and @value="102-00-000"]'))
        self.assertIn("cuenta=102-00-000", p.get_element_by_id("exportar").get("href"))
        self.assertEqual(p.xpath('//form[@role="search"]/@action'), [RAIZ + "buscar/"])

    def test_salida_post_y_csrf(self):
        c = Client(enforce_csrf_checks=True)
        c.force_login(self.contador)
        p = html.fromstring(c.get(RAIZ).content.decode())
        self.assertTrue(p.xpath('//button[@form="salir" and @type="submit"]'))
        form = p.get_element_by_id("salir")
        self.assertEqual(form.get("method"), "post")
        self.assertEqual(c.post(form.get("action")).status_code, 403)
        self.assertRedirects(c.post(form.get("action"), dict(form.form_values())), "/entrar/")

    def test_errores_de_acceso(self):
        r = self.client.post("/entrar/", {"username": "ejemplo", "password": "invalida"})
        self.assertContains(r, 'class="errorlist')
        self.assertContains(r, 'for="id_password"')
        self.assertNotContains(r, 'id="modulos"')
