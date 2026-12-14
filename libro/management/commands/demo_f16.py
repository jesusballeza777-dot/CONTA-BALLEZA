"""make demo-f16 · Lo que necesita decisión previa (F16 · Ola 3), con datos sintéticos.

Las cinco entregas de la ola esperan su decisión (docs/analisis/decisiones_automatizacion.md: D-09 a D-13 «pendiente»). La
ficha manda: «una entrega sin decisión no se construye: se deja su capacidad apagada, una prueba de que está apagada y la nota
en ESTADO.md». La demostración enseña eso, y la defensa de DEC-03 que sí se construye: la e.firma no entra por ningún lado.

  1 Escenario: las cuatro empresas de las demostraciones; fecha operativa 05/02/2027.
  2 socio · /despacho/capacidades/: descarga del SAT por agente, agregador bancario y portal del cliente, apagadas.
  3 Sus rutas no existen (404 para todos) y los canales del buzón que usarían se niegan con CAP-APAGADA sin guardar nada.
  4 aux_centro · manda por error su e.firma al buzón y a «Originales»: no se guarda (BUZ-EFIRMA, ORI-EFIRMA); el CFDI del mismo
    envío sí.
  5 Prueba estática: ningún modelo, columna, ajuste, formulario ni archivo para la e.firma, el CSD o la contraseña del SAT.
"""
import hashlib
import io
import logging
import re
import subprocess
import zipfile
from pathlib import Path

from django.apps import apps
from django.conf import settings
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.test import override_settings
from django.urls import Resolver404, resolve

from despacho import capacidades
from despacho.cola import REGISTRO
from despacho.models import ROLES
from libro import buzon
from libro.models import Bitacora, FuenteArchivo, Insumo
from libro.originales import EXT_EFIRMA
from libro.sintetico import concepto, uuid_sintetico, xml_cfdi

from .demo_f02 import CLAVE
from .demo_f06 import Command as F06
from .demo_f06 import ENE, RCN

HOY = "2027-02-05"
R = f"/e/{RCN}/{ENE}"
BASE = Path(settings.BASE_DIR)
F16 = [("descarga_sat_agente", "D-10", "F16.1 · descarga del SAT con la e.firma en el equipo del cliente"),
       ("banco_agregador", "D-11", "F16.2 · conexión bancaria por agregador de sólo lectura"),
       ("portal_cliente", "D-12", "F16.3 · portal del cliente para insumos y aclaraciones")]
SIN_CAPACIDAD = [("D-09", "F16.4 · parámetros fiscales por perfil con una firma por juego"),
                 ("D-13", "F16.5 · alta de terceros por lote desde el catálogo del cliente")]
PROHIBIDO = re.compile(r"e_?firma|\bfiel\b|_fiel\b|\bfiel_|certificado|llave_?privada|private_?key|clave_?privada|\bciec\b|contrasena_?sat"
                       r"|password_?sat|sat_?password|\bcsd\b|_csd\b|\bpfx\b|\bp12\b|archivo_?(key|cer)\b|token_?carga", re.I)
# Muestras sintéticas con la forma de una llave y un certificado (no son llaves reales).
LLAVE = b"\x30\x82\x05\x1c\x30\x4e" + bytes.fromhex("06092a864886f70d01050d") + b"\x30\x41" + b"\x00" * 64
CER = b"\x30\x82\x06\x10\x30\x82\x03\xf8\xa0\x03\x02\x01\x02\x02\x14" + b"\x00" * 40 + bytes.fromhex("06092a864886f70d010101")


def _xml(folio):
    return xml_cfdi(uuid=uuid_sintetico(f"F16-demo/{folio}"), emisor=("TEC2103087Q2", "TECNOLOGIA REGIA"), receptor=(RCN, "REFACCIONES DEL CENTRO NORTE"),
                    fecha="2027-01-20T10:00:00", serie="T", folio=folio, conceptos=[concepto("Servicio de soporte", "1500.00")])


class Command(F06):
    help = "Demostración de F16: lo no decidido queda apagado y probado; la e.firma no se guarda (DEC-03)."

    def handle(self, *a, **o):
        logging.getLogger("django.request").setLevel(logging.ERROR)      # los 404 son parte de la demostración
        self.resultados = []
        with override_settings(FECHA_OPERATIVA=HOY, DESPACHO_COLA="inmediata"):
            self.recorrido()
        total, buenos = len(self.resultados), sum(self.resultados)
        w = self.stdout.write
        w("\n" + "─" * 72)
        w((self.style.SUCCESS if total == buenos else self.style.ERROR)(f"F16 · {buenos} de {total} comprobaciones correctas"))
        w("\nNada de F16 se construyó sin su decisión: las capacidades quedan apagadas y la e.firma no entra por ninguna pantalla.")
        w("\nPara verlo en el navegador (la demostración ocurre el 05/02/2027):")
        w(f"  DESPACHO_HOY={HOY} make run   (contraseña de todos: {CLAVE})")
        w("  1 francisco (socio) · http://127.0.0.1:8000/despacho/capacidades/ : las tres capacidades de F16, apagadas.")
        w(f"  2 aux_centro · http://127.0.0.1:8000{R}/buzon/ : el rechazo BUZ-EFIRMA con su huella; la llave no se guardó.")
        w(f"  3 aux_centro · http://127.0.0.1:8000{R}/originales/ : el CFDI del envío guardado; la llave, no.")
        if total != buenos:
            raise SystemExit(1)

    def recorrido(self):
        u = self.escenario()
        socio, con, aux = (self.cliente(u[x]) for x in ("francisco", "contador", "aux_centro"))
        rcn = self.rcn

        # ───────────────────────────────────────────────────────────── 1 · Escenario
        self.titulo("1 · Escenario: las empresas de las demostraciones, fecha operativa 05/02/2027")
        texto = (BASE / "docs/analisis/decisiones_automatizacion.md").read_text(encoding="utf-8")
        pendientes = [d for d in ("D-09", "D-10", "D-11", "D-12", "D-13")
                      if "**Decisión:** pendiente" in texto.split(f"## {d} ")[1].split("\n## ")[0]]
        self.ok(pendientes == ["D-09", "D-10", "D-11", "D-12", "D-13"],
                "Las cinco decisiones de F16 siguen «pendiente» en su registro: ninguna entrega se construye", ", ".join(pendientes))

        # ───────────────────────────────────────────────────────────── 2 · Capacidades
        self.titulo("2 · francisco (socio) · /despacho/capacidades/: lo que toca a terceros nace apagado")
        r = socio.get("/despacho/capacidades/")
        estado = {c["clave"]: c for c in capacidades.estado()}
        for clave, d, que in F16:
            self.ok(r.status_code == 200 and capacidades.NOMBRES[clave] in r.content.decode() and not estado[clave]["encendida"]
                    and estado[clave]["motivo"] == "Nunca se ha encendido", f"{que}: apagada ({d} pendiente)", capacidades.NOMBRES[clave])
        for d, que in SIN_CAPACIDAD:
            self.stdout.write(f"    · {que}: sin construir ({d} pendiente; no toca a terceros, no lleva interruptor)")
        import despacho.cola_tareas  # noqa: F401  (registra las periódicas)
        import libro.tareas_cola  # noqa: F401  (registra las de empresa)
        self.ok("cliente" not in dict(ROLES) and len(REGISTRO) >= 5
                and not [t for t in REGISTRO if re.search(r"sat|agregador|conector|portal|cliente|token", t)],
                "No existe el rol «cliente» ni tarea alguna de lo no decidido en la cola", f"{len(REGISTRO)} tareas registradas")

        # ───────────────────────────────────────────────────────────── 3 · Rutas y canales
        self.titulo("3 · Sus rutas no existen y sus canales del buzón se niegan sin guardar")
        rutas = [f"/api/buzon/{RCN}/", f"{R}/cliente/", f"{R}/conectores/", f"/despacho/empresas/{RCN}/token/"]
        codigos = []
        for ruta in rutas:
            try:
                resolve(ruta)
                codigos.append("existe")
            except Resolver404:
                codigos.extend(c.get(ruta).status_code for c in (socio, con, aux))
        self.ok(set(codigos) == {404}, "Token de carga, portal del cliente y conectores: 404 para el socio, el contador y el auxiliar",
                " · ".join(rutas))
        xml = _xml("1601")
        negados = []
        for canal in ("agente_sat", "portal"):
            with self.en("aux_centro", "auxiliar", ENE, rcn):
                antes = (FuenteArchivo.objects.count(), Insumo.objects.count())
                negados.append(self.niega(buzon.recibir, "T-1601.xml", xml, canal=canal))
                despues = (FuenteArchivo.objects.count(), Insumo.objects.count())
        with self.en("aux_centro", "auxiliar", ENE, rcn):
            rastro = list(Bitacora.objects.filter(evento="INSUMO_RECHAZADO", detalle__codigo="CAP-APAGADA").values_list("detalle__canal", flat=True))
        self.ok(negados == ["CAP-APAGADA", "CAP-APAGADA"] and antes == despues and sorted(rastro) == ["agente_sat", "portal"],
                "Los canales «agente_sat» y «portal» del buzón se niegan con CAP-APAGADA: nada guardado, el intento queda en la bitácora",
                f"huella {hashlib.sha256(xml).hexdigest()[:12]}…")

        # ───────────────────────────────────────────────────────────── 4 · La e.firma no entra
        self.titulo("4 · aux_centro · manda por error su e.firma: el sistema no la guarda (DEC-03)")
        r = aux.post(f"{R}/buzon/subir/", {"archivos": [SimpleUploadedFile("Mi_FIEL.key", LLAVE), SimpleUploadedFile("csd.cer", CER)]}, follow=True)
        txt = r.content.decode()
        with self.en("aux_centro", "auxiliar", ENE, rcn):
            guardados = FuenteArchivo.objects.count()
            rechazos = list(Bitacora.objects.filter(evento="INSUMO_RECHAZADO", detalle__codigo="BUZ-EFIRMA").values_list("detalle__nombre", flat=True))
        self.ok("BUZ-EFIRMA" in txt and guardados == 0 and sorted(rechazos) == ["Mi_FIEL.key", "csd.cer"],
                "Buzón: la llave y el certificado se rechazan con BUZ-EFIRMA; queda su nombre y huella, no el archivo", ", ".join(sorted(rechazos)))
        b = io.BytesIO()
        with zipfile.ZipFile(b, "w") as z:
            z.writestr("T-1602.xml", _xml("1602"))
            z.writestr("respaldo/FIEL_empresa.key", LLAVE)
        r = aux.post(f"{R}/buzon/subir/", {"archivos": [SimpleUploadedFile("lote_enero.zip", b.getvalue())]}, follow=True)
        with self.en("aux_centro", "auxiliar", ENE, rcn):
            guardados = FuenteArchivo.objects.count()
        self.ok("BUZ-EFIRMA" in r.content.decode() and "FIEL_empresa.key" in r.content.decode() and guardados == 0,
                "Un ZIP que trae una llave dentro tampoco se guarda (el original sería inmutable: no se podría borrar después)")
        r = aux.post(f"{R}/originales/", {"archivo": [SimpleUploadedFile("T-1603.xml", _xml("1603")), SimpleUploadedFile("Mi_FIEL.key", LLAVE)]},
                     follow=True)
        with self.en("aux_centro", "auxiliar", ENE, rcn):
            nombres = list(FuenteArchivo.objects.values_list("nombre", flat=True))
        self.ok("ORI-EFIRMA" in r.content.decode() and nombres == ["T-1603.xml"],
                "«Originales»: del mismo envío, el CFDI se guarda y la llave se niega con ORI-EFIRMA", ", ".join(nombres))
        carpeta = Path(settings.ORIGINALES_DIR) / rcn.esquema
        huella = hashlib.sha256(LLAVE).hexdigest()
        self.ok(not (carpeta / huella[:2] / huella).exists(), "Ni un byte de la llave en la carpeta de originales", f"huella {huella[:12]}…")

        # ───────────────────────────────────────────────────────────── 5 · Prueba estática
        self.titulo("5 · Prueba estática: no hay dónde guardar la e.firma, el CSD ni la contraseña del SAT")
        campos = [f"{m.__name__}.{c.name}" for m in apps.get_models() for c in m._meta.get_fields()
                  if PROHIBIDO.search(c.name) or PROHIBIDO.search(m.__name__)]
        with connection.cursor() as c:
            c.execute("SELECT table_schema || '.' || table_name || '.' || column_name FROM information_schema.columns "
                      "WHERE table_schema NOT IN ('pg_catalog', 'information_schema')")
            columnas = [x for (x,) in c.fetchall() if PROHIBIDO.search(x.split(".", 1)[1])]
            c.execute("SELECT count(*), count(DISTINCT table_schema) FROM information_schema.columns "
                      "WHERE table_schema NOT IN ('pg_catalog', 'information_schema')")
            revisadas, esquemas = c.fetchone()
        ajustes = [n for n in dir(settings) if n.isupper() and re.search(r"(^|_)(EFIRMA|FIEL|CIEC|CERTIFICADO|LLAVE|PRIVATE_KEY|CSD)(_|$)", n)]
        formularios = [f"{p.name}:{n}" for p in BASE.glob("*/templates/**/*.html") for n in re.findall(r'name="([^"]+)"', p.read_text(encoding="utf-8"))
                       if PROHIBIDO.search(n)]
        r = subprocess.run(["git", "ls-files"], cwd=BASE, capture_output=True, text=True, check=False)
        llaves = [a for a in r.stdout.splitlines() if a.lower().endswith(EXT_EFIRMA)]
        self.ok(not (campos or columnas or ajustes or formularios or llaves),
                "Ningún modelo, columna, ajuste, campo de formulario ni archivo del repositorio para la e.firma o el CSD",
                f"{len(apps.get_models())} modelos · {revisadas} columnas en {esquemas} esquemas · {len(r.stdout.splitlines())} archivos")

    def niega(self, fn, *a, **k):
        try:
            fn(*a, **k)
        except Exception as e:                                   # noqa: BLE001 — se muestra el código del rechazo
            return getattr(e, "codigo", type(e).__name__)
        return None
