"""F16 · Lo que necesita decisión previa (docs/fases/F16.md · docs/analisis/decisiones_automatizacion.md).

Las cinco entregas de la ola dependen de decisiones que siguen «pendiente» (D-09 a D-13). La ficha manda: «una entrega sin
decisión no se construye: se deja su capacidad apagada, una prueba de que está apagada y la nota en ESTADO.md». Aquí:

  · Con cada capacidad apagada, su ruta no existe (404) y sus canales del buzón se niegan con CAP-APAGADA; no hay tarea suya
    en la cola.
  · Prueba estática (DEC-03): no existe campo, columna, ajuste, modelo, formulario ni archivo para la e.firma, el certificado,
    la llave privada o la contraseña del SAT.
  · Y si alguien manda la e.firma por error, el sistema no la guarda: el original es inmutable y no se podría borrar después.
"""
import io
import re
import subprocess
import zipfile
from pathlib import Path

from django.apps import apps
from django.conf import settings
from django.db import connection
from django.test import TestCase, override_settings
from django.urls import Resolver404, get_resolver, resolve

from despacho import capacidades
from despacho.models import ROLES, BitacoraDespacho
from despacho.permisos import PERMISOS, puede
from libro import buzon
from libro.models import Bitacora, FuenteArchivo, Insumo
from libro.originales import EXT_EFIRMA, OriginalProhibido, guardar_original, material_de_efirma
from libro.sintetico import concepto, uuid_sintetico, xml_cfdi

from .base import PER, Nucleo, ajustes, cliente, nucleo

REPO = Path(settings.BASE_DIR)
INMEDIATA = override_settings(DESPACHO_COLA="inmediata")
F16 = {"descarga_sat_agente": "D-10", "banco_agregador": "D-11", "portal_cliente": "D-12"}

# Lo que delataría custodia de la e.firma o de las credenciales del SAT. «password» a secas no: es la contraseña de la persona
# en esta aplicación (Django la guarda con su derivación), no la del SAT.
PROHIBIDO = re.compile(r"e_?firma|\bfiel\b|_fiel\b|\bfiel_|certificado|llave_?privada|private_?key|clave_?privada|\bciec\b|contrasena_?sat"
                       r"|password_?sat|sat_?password|\bcsd\b|_csd\b|\bpfx\b|\bp12\b|archivo_?(key|cer)\b|token_?carga", re.I)

# Muestras sintéticas: no son llaves reales; sólo tienen la forma que el detector debe reconocer.
PEM_LLAVE = b"-----BEGIN ENCRYPTED PRIVATE KEY-----\nMIIFHDBOBgkqhkiG9w0BBQ0wQTApBgkqhkiG9w0BBQwwHAQI\n-----END ENCRYPTED PRIVATE KEY-----\n"
DER_LLAVE = b"\x30\x82\x05\x1c\x30\x4e" + bytes.fromhex("06092a864886f70d01050d") + b"\x30\x41" + b"\x00" * 64       # PBES2
DER_CER = b"\x30\x82\x06\x10\x30\x82\x03\xf8\xa0\x03\x02\x01\x02\x02\x14" + b"\x00" * 40 + bytes.fromhex("06092a864886f70d010101")


def _zip(**archivos):
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        for nombre, contenido in archivos.items():
            z.writestr(nombre.replace("__", "."), contenido)
    return b.getvalue()


def _xml(folio):
    return xml_cfdi(uuid=uuid_sintetico(f"F16/{folio}"), emisor=("SNO2001019X1", "SERVICIOS NORTE"), receptor=("TEC2103087Q2", "TECNOLOGIA REGIA"),
                    fecha="2026-12-10T10:00:00", serie="F", folio=folio, conceptos=[concepto("Servicio de prueba", "1000.00")])


# ══════════════════════════════════════════════════════════════════════════════ Lo no decidido, apagado
@ajustes
@INMEDIATA
class LoNoDecididoApagado(Nucleo, TestCase):
    @classmethod
    def setUpTestData(cls):
        nucleo(cls)

    def test_las_tres_capacidades_de_f16_nacen_apagadas_y_la_pantalla_lo_dice(self):
        estado = {c["clave"]: c for c in capacidades.estado()}
        for clave in F16:
            self.assertFalse(capacidades.encendida(clave), clave)
            self.assertEqual(estado[clave]["motivo"], "Nunca se ha encendido")
            with self.assertRaises(capacidades.ErrorCapacidad) as cm:
                capacidades.exigir(clave)
            self.assertEqual(cm.exception.codigo, "CAP-APAGADA")
        r = cliente(self.socio).get("/despacho/capacidades/")
        self.assertEqual(r.status_code, 200)
        for clave in F16:
            self.assertContains(r, capacidades.NOMBRES[clave])

    def test_sus_rutas_no_existen_para_nadie(self):
        rutas = [f"/api/buzon/{self.a.rfc}/", f"/e/{self.a.rfc}/{PER}/cliente/", f"/e/{self.a.rfc}/{PER}/cliente/subir/",
                 f"/e/{self.a.rfc}/{PER}/conectores/", "/despacho/tokens/", f"/despacho/empresas/{self.a.rfc}/cliente/",
                 f"/despacho/empresas/{self.a.rfc}/token/"]
        for ruta in rutas:
            with self.assertRaises(Resolver404, msg=ruta):
                resolve(ruta)
            for u in (self.socio, self.contador, self.aux_a):
                c = cliente(u)
                self.assertEqual(c.get(ruta).status_code, 404, ruta)
                self.assertEqual(c.post(ruta, {"canal": "agente_sat"}).status_code, 404, ruta)
        nombres = {p.name for p in get_resolver().url_patterns if getattr(p, "name", None)}
        for r in (get_resolver("libro.urls"), get_resolver("despacho.urls")):
            nombres |= {p.name for p in r.url_patterns if getattr(p, "name", None)}
        for prohibido in ("cliente", "portal_cliente", "token", "conector", "agregador", "agente_sat", "descarga_sat"):
            self.assertFalse([n for n in nombres if n == prohibido or n.startswith(prohibido + "_")], f"no hay ruta «{prohibido}»")

    def test_los_canales_del_buzon_se_niegan_sin_guardar_y_dejan_rastro(self):
        xml = _xml("16")
        for canal, clave in (("agente_sat", "descarga_sat_agente"), ("portal", "portal_cliente")):
            with self.ctx(rol="contador"):
                antes = (FuenteArchivo.objects.count(), Insumo.objects.count())
                with self.assertRaises(buzon.ErrorBuzon) as cm:
                    buzon.recibir("F-16.xml", xml, canal=canal)
                self.assertEqual(cm.exception.codigo, "CAP-APAGADA", canal)
                self.assertEqual((FuenteArchivo.objects.count(), Insumo.objects.count()), antes, "no se guardó nada")
                ultimo = Bitacora.objects.filter(evento="INSUMO_RECHAZADO").order_by("-id").first()
                self.assertEqual((ultimo.detalle["canal"], ultimo.detalle["codigo"]), (canal, "CAP-APAGADA"))
                self.assertEqual(ultimo.detalle["huella"], __import__("hashlib").sha256(xml).hexdigest())
            self.assertFalse(capacidades.encendida(clave))
        # El canal de carga sigue igual.
        with self.ctx(rol="contador"):
            i = buzon.recibir("F-16.xml", xml, canal="carga")
        with self.ctx(rol="contador"):
            self.assertEqual(Insumo.objects.get(pk=i.id).estado, "procesado")

    def test_ninguna_tarea_de_lo_no_decidido_en_la_cola_ni_rol_cliente(self):
        import libro.tareas_cola  # noqa: F401  (registra las tareas de empresa)
        from despacho.cola import REGISTRO
        from despacho.cola_tareas import app
        tareas = set(REGISTRO) | set(app.tasks)
        self.assertGreaterEqual(len(REGISTRO), 5, "el registro está cargado: la revisión no es vacía")
        self.assertIn("procesar_insumo", REGISTRO)
        for t in tareas:
            self.assertIsNone(re.search(r"sat|agregador|conector|portal|cliente|token", t, re.I), f"tarea «{t}» de una entrega no decidida")
        self.assertNotIn("cliente", dict(ROLES), "el rol cliente (F16.3) no existe mientras D-12 esté pendiente")
        self.assertFalse([p for p, roles in PERMISOS.items() if "cliente" in roles])
        self.assertFalse(any(puede("cliente", p) for p in PERMISOS))
        for ruta in ("libro/conectores", "herramientas/agente_sat"):
            self.assertFalse((REPO / ruta).exists(), f"{ruta} no se construye sin su decisión")

    def test_las_decisiones_siguen_pendientes_en_su_registro(self):
        texto = (REPO / "docs/analisis/decisiones_automatizacion.md").read_text(encoding="utf-8")
        for d in ("D-09", "D-10", "D-11", "D-12", "D-13"):
            seccion = texto.split(f"## {d} ")[1].split("\n## ")[0]
            self.assertIn("**Decisión:** pendiente", seccion, f"{d}: si se decide, esta prueba se reemplaza por la de su entrega")


# ══════════════════════════════════════════════════════════════════════════════ DEC-03 · la e.firma no entra
@ajustes
@INMEDIATA
class EfirmaNoSeGuarda(Nucleo, TestCase):
    @classmethod
    def setUpTestData(cls):
        nucleo(cls)

    def test_detector_por_extension_pem_der_y_dentro_de_un_zip(self):
        for nombre in ("Mi_FIEL.key", "certificado.cer", "csd.PFX", "llave.p12", "llave.pem", "solicitud.req"):
            self.assertTrue(material_de_efirma(nombre, b"cualquier cosa"), nombre)
        self.assertIn("PEM", material_de_efirma("llave.txt", PEM_LLAVE))
        self.assertIn("DER", material_de_efirma("sin_extension", DER_LLAVE))
        self.assertIn("DER", material_de_efirma("archivo.bin", DER_CER))
        self.assertIn("Mi_FIEL.key", material_de_efirma("lote.zip", _zip(**{"F-1__xml": _xml("1"), "Mi_FIEL__key": DER_LLAVE})))
        # Lo de todos los días no se confunde: un CFDI trae su certificado en base64 dentro de un atributo.
        self.assertIn(b'Certificado="', _xml("2"))
        for nombre, contenido in (("F-2.xml", _xml("2")), ("lote.zip", _zip(**{"F-3__xml": _xml("3")})), ("estado.csv", b"fecha,importe\n"),
                                  ("estado.pdf", b"%PDF-1.4\n"), ("ticket.jpg", b"\xff\xd8\xff\xe0"), ("no_es_zip.zip", b"PK\x03\x04roto")):
            self.assertEqual(material_de_efirma(nombre, contenido), "", nombre)

    def test_guardar_original_lo_niega_sin_escribir_en_disco(self):
        with self.ctx():
            antes = FuenteArchivo.objects.count()
            for nombre, contenido in (("Mi_FIEL.key", DER_LLAVE), ("llave.txt", PEM_LLAVE), ("lote.zip", _zip(**{"a__cer": DER_CER}))):
                with self.assertRaises(OriginalProhibido) as cm:
                    guardar_original(nombre, contenido)
                self.assertEqual(cm.exception.codigo, "ORI-EFIRMA")
                self.assertIn("DEC-03", cm.exception.mensaje)
            self.assertEqual(FuenteArchivo.objects.count(), antes)
            self.assertEqual(Bitacora.objects.filter(evento="ORIGINAL_RECHAZADO", detalle__codigo="ORI-EFIRMA").count(), 3)
        carpeta = Path(settings.ORIGINALES_DIR) / self.a.esquema
        huella = __import__("hashlib").sha256(DER_LLAVE).hexdigest()
        self.assertFalse((carpeta / huella[:2] / huella).exists(), "ni un byte en disco")

    def test_el_buzon_la_rechaza_con_su_codigo_y_la_pantalla_lo_dice(self):
        with self.ctx():
            with self.assertRaises(buzon.ErrorBuzon) as cm:
                buzon.recibir("Mi_FIEL.key", DER_LLAVE, canal="carga")
            self.assertEqual(cm.exception.codigo, "BUZ-EFIRMA")
            self.assertFalse(FuenteArchivo.objects.exists())
            r = Bitacora.objects.filter(evento="INSUMO_RECHAZADO").order_by("-id").first()
            self.assertEqual(r.detalle["codigo"], "BUZ-EFIRMA")
        c = cliente(self.aux_a)
        from django.core.files.uploadedfile import SimpleUploadedFile
        r = c.post(f"/e/{self.a.rfc}/{PER}/buzon/subir/", {"archivos": [SimpleUploadedFile("csd.cer", DER_CER)]}, follow=True)
        self.assertContains(r, "BUZ-EFIRMA")
        with self.ctx():
            self.assertFalse(FuenteArchivo.objects.exists())

    def test_ninguna_pantalla_de_carga_la_guarda_ni_da_error_500(self):
        """Toda vista que recibe archivos, con el usuario que puede usarla: la llave se niega (con código) o la forma ni llega a
        guardar; nunca se guarda y nunca hay un error 500 (el middleware convierte ORI-EFIRMA en un aviso)."""
        from django.core.files.uploadedfile import SimpleUploadedFile
        rutas = []
        for p in get_resolver("libro.urls").url_patterns:
            vista = getattr(p.callback, "__wrapped__", p.callback)
            try:
                fuente = __import__("inspect").getsource(vista)
            except (OSError, TypeError):
                continue
            if "request.FILES" in fuente:
                kwargs = {k: 1 for k in p.pattern.converters}
                kwargs.update({k: PER for k in p.pattern.converters if k == "periodo"})
                rutas.append(p.name)
        self.assertGreaterEqual(len(rutas), 10, rutas)
        from django.urls import reverse
        for nombre in rutas:
            p = next(x for x in get_resolver("libro.urls").url_patterns if x.name == nombre)
            kwargs = {k: (PER if k == "periodo" else 1) for k in p.pattern.converters}
            url = reverse(f"libro:{nombre}", kwargs=dict(kwargs, rfc=self.a.rfc))
            for u in (self.contador, self.aux_a):
                archivo = SimpleUploadedFile("Mi_FIEL.key", DER_LLAVE)
                datos = {"archivo": archivo, "archivos": [SimpleUploadedFile("csd.cer", DER_CER)], "metadatos": SimpleUploadedFile("llave.pem", PEM_LLAVE),
                         "balanza": SimpleUploadedFile("b.key", DER_LLAVE), "partidas": SimpleUploadedFile("p.key", DER_LLAVE),
                         "accion": "subir"}
                r = cliente(u).post(url, datos)
                self.assertLess(r.status_code, 500, f"{nombre} · {u.username}")
        with self.ctx():
            self.assertFalse(FuenteArchivo.objects.exists(), "ninguna pantalla guardó la llave")
        # En la pantalla de originales, un envío con un CFDI y una llave: el CFDI se guarda, la llave no, y se dice por qué.
        r = cliente(self.aux_a).post(f"/e/{self.a.rfc}/{PER}/originales/", {"archivo": [SimpleUploadedFile("F-20.xml", _xml("20")),
                                                                                         SimpleUploadedFile("Mi_FIEL.key", DER_LLAVE)]}, follow=True)
        self.assertContains(r, "ORI-EFIRMA")
        self.assertContains(r, "F-20.xml registrado")
        with self.ctx():
            self.assertEqual(list(FuenteArchivo.objects.values_list("nombre", flat=True)), ["F-20.xml"])


class EstaticaEfirma(TestCase):
    """Prueba estática de la ficha F16: no existe campo, ajuste, modelo, formulario ni archivo para la e.firma, el certificado,
    la llave privada o la contraseña del SAT (DEC-03). Si una entrega futura los necesitara, esta prueba la detiene."""

    def test_ningun_modelo_ni_campo(self):
        for modelo in apps.get_models():
            self.assertIsNone(PROHIBIDO.search(modelo.__name__), modelo.__name__)
            self.assertIsNone(PROHIBIDO.search(modelo._meta.db_table), modelo._meta.db_table)
            for campo in modelo._meta.get_fields():
                for texto in (campo.name, getattr(campo, "column", "") or "", str(getattr(campo, "verbose_name", "") or "")):
                    self.assertIsNone(PROHIBIDO.search(texto), f"{modelo.__name__}.{campo.name}")

    def test_ninguna_columna_en_el_sql_versionado_ni_en_la_base(self):
        for sql in sorted((REPO / "despacho/sql").rglob("*.sql")):
            codigo = "\n".join(l.split("--")[0] for l in sql.read_text(encoding="utf-8").splitlines())     # sin comentarios
            self.assertIsNone(PROHIBIDO.search(codigo), sql.name)
        with connection.cursor() as c:
            c.execute("SELECT table_schema, table_name, column_name FROM information_schema.columns "
                      "WHERE table_schema NOT IN ('pg_catalog', 'information_schema')")
            for esquema, tabla, columna in c.fetchall():
                self.assertIsNone(PROHIBIDO.search(f"{tabla}.{columna}"), f"{esquema}.{tabla}.{columna}")

    def test_ningun_ajuste_ni_variable(self):
        for nombre in dir(settings):
            if nombre.isupper():
                self.assertIsNone(PROHIBIDO.search(nombre), nombre)
                self.assertIsNone(re.search(r"(^|_)(EFIRMA|FIEL|CIEC|CERTIFICADO|LLAVE|PRIVATE_KEY|CSD)(_|$)|SAT_(PASSWORD|CLAVE|CONTRASENA)", nombre),
                                  nombre)
        for ruta in ("config/settings.py", "Makefile"):
            texto = (REPO / ruta).read_text(encoding="utf-8")
            self.assertIsNone(re.search(r"DESPACHO_(EFIRMA|FIEL|CIEC|SAT_PASSWORD|SAT_CLAVE|CERTIFICADO|LLAVE)", texto), ruta)

    def test_ningun_formulario_la_pide(self):
        for plantilla in sorted(REPO.glob("*/templates/**/*.html")):
            texto = plantilla.read_text(encoding="utf-8")
            for nombre in re.findall(r'name="([^"]+)"', texto):
                self.assertIsNone(PROHIBIDO.search(nombre), f"{plantilla.name}: campo «{nombre}»")
            for acepta in re.findall(r'accept="([^"]+)"', texto):
                self.assertFalse(any(e in acepta.lower() for e in EXT_EFIRMA), f"{plantilla.name} acepta {acepta}")
            for m in re.finditer(r'type="password"[^>]*name="([^"]+)"|name="([^"]+)"[^>]*type="password"', texto):
                self.assertIn((m[1] or m[2]), {"clave", "password", "password1", "password2", "old_password", "new_password1",
                                               "new_password2"}, f"{plantilla.name}: sólo la contraseña de la persona en esta aplicación")

    def test_ningun_archivo_de_llave_en_el_repositorio(self):
        r = subprocess.run(["git", "ls-files"], cwd=REPO, capture_output=True, text=True, check=False)
        archivos = r.stdout.splitlines() if r.returncode == 0 else [str(p.relative_to(REPO)) for p in REPO.rglob("*") if p.is_file()]
        self.assertTrue(archivos)
        self.assertFalse([a for a in archivos if a.lower().endswith(EXT_EFIRMA)])

    def test_bitacora_del_despacho_sin_rastro_de_credenciales(self):
        self.assertFalse(BitacoraDespacho.objects.filter(evento__icontains="EFIRMA").exists())
