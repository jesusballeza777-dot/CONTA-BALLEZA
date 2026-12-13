"""Mejoras de la simulación de diciembre 2026 (M01–M08): pruebas de cada caso sobre datos sintéticos.

Cada clase reproduce el problema que describe `docs/entrega/CONTA-BALLEZA_Mejoras_y_soluciones.pdf` y comprueba la
solución sin tocar reglas contables, permisos ni datos históricos."""
import hashlib
import importlib
import io
import re
from decimal import Decimal
from datetime import date, datetime, timezone as dt_timezone
from unittest import mock

from django.core.cache import cache
from django.test import TestCase
from openpyxl import load_workbook

from despacho.servicios import asignar
from despacho.tests.base import usuario
from libro import bancos, cierre, clasificacion, estados, expediente
from libro.ingesta import registrar_cfdi
from libro.sintetico import concepto, uuid_sintetico, xml_cfdi
from libro.contabilidad import clave_idempotente, contabilizar, huella_propuesta, linea, propuesta
from libro.escenario_v4 import A8, BANORTE, BB, BBVA, BN, DIC, E, I9, NC, TARJETA, TDC
from libro.models import (Bitacora, Conciliacion, CuentaBancaria, DocumentoCartera, Entrega, LayoutVersion, MovimientoBancario, Paquete, Poliza,
                          PolizaLinea,
                          Propuesta, Tercero)
from libro.sintetico import estado_csv

from .base import MIC, PER, SNO, Nucleo, ajustes, cliente
from .test_cartera import _ctx
from .test_cierre import HOY, Base, f9001, libera, publica
from .test_expediente import cerrado_y_emitido, paquete_publicado
from .test_pantallas import oculto
from .test_primera_factura import mx01

U = f"/e/{MIC}/{PER}"


class _Alto(Exception):
    pass


def dic_v4_hasta(obj, objetivo, despues=False):
    """El tramo inicial de Diciembre V4 (como en la simulación): recorre `diciembre_v4` hasta la primera llamada a
    `objetivo` («módulo.función») y se detiene antes de ella o, con `despues`, justo después. Devuelve lo que ésta dio."""
    from libro.escenario_v4 import diciembre_v4
    mx01(obj)
    with _ctx(obj, "contador", PER, obj.b):
        clasificacion.cargar_criterios_del_despacho()
    modulo, nombre = objetivo.rsplit(".", 1)
    real = getattr(importlib.import_module(modulo), nombre)

    def corta(*a, **k):
        raise _Alto(real(*a, **k) if despues else None)
    with mock.patch(objetivo, side_effect=corta):
        try:
            diciembre_v4(obj.b, obj.contador, obj.aux_b)
        except _Alto as alto:
            return alto.args[0]
    raise AssertionError(f"El recorrido no llegó a {objetivo}.")


def importa_cortes(obj):
    """Los tres estados de diciembre, como en la simulación (bbva, banorte y tarjeta)."""
    with _ctx(obj, "auxiliar", PER, obj.b):
        for movs, saldo, cuenta, nombre, extra in ((BBVA, "12312.00", BB, "bbva_dic.csv", {}), (BANORTE, "0.00", BN, "banorte_dic.csv", {}),
                                                   (TARJETA, "0.00", TDC, "tarjeta_dic.csv", {"signo": -1})):
            bancos.importar_corte(CuentaBancaria.objects.get(cuenta_id=cuenta), nombre, estado_csv(movs, saldo, **DIC, **extra))


def _bloque(html, id_):
    """El contenido del elemento con ese id, hasta el cierre que le corresponde (cuenta las etiquetas anidadas del mismo tipo)."""
    m = re.search(rf'<(\w+)[^>]*\bid="{re.escape(id_)}"[^>]*>', html)
    if m is None:
        return ""
    etiqueta, profundidad = m.group(1), 1
    for t in re.finditer(rf"<(/?){etiqueta}\b[^>]*>", html[m.end():]):
        profundidad += -1 if t.group(1) else 1
        if profundidad == 0:
            return html[m.end():m.end() + t.start()]
    return html[m.end():]


def _valor(r, nombre):
    """El valor con que se pintó un campo (sus atributos pueden ir en cualquier orden)."""
    import html as h
    return h.unescape(re.search(rf'name="{nombre}"[^>]*\bvalue="([^"]*)"', r.content.decode()).group(1))


def _texto(html):
    return re.sub(r"\s+([,.:;)])", r"\1", re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html))).strip()


class _ConDueno(Base):
    """Diciembre V4 con el dueño de Cumbres dado de alta en su portal."""

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.dueno = usuario("dueno_mic")
        asignar(cls.dueno, cls.b, "dueno", cls.socio)

    def setUp(self):
        cache.clear()

    def v2_aprobada(self):
        """Reapertura con las dos firmas (ya se publicó), F-9001 y cierre v2; el paquete v2 queda aprobado."""
        with self.con("auxiliar"):
            r = cierre.solicitar_reapertura(PER, "Llegó F-9001", "CFDI F-9001", "Resultado −2,000.00")
        with self.con():
            cierre.autorizar_reapertura(r.id)
        with self.con("socio"):
            cierre.cofirmar_reapertura(r.id)
        publica(self, f9001(self))
        libera(self)
        with self.con():
            estados.emitir(PER, estados.calcular(PER, "B3").hash, "B3", motivo="Reapertura por F-9001")
            p2 = expediente.preparar(PER, "Dueño", "Diciembre corregido: utilidad de 9,650.00.", "Se incluye la factura F-9001 en diciembre")
            return expediente.aprobar(p2.id, p2.hash)


@HOY
class M01SeparaPublicacionDeAcuse(_ConDueno):
    """M01 · Expediente: «publicado en el portal» no es «recibido». Sólo una entrega con acuse aparece como recibida."""

    def v1_publicada(self):
        """v1 por el portal al dueño y por correo al banco; el dueño acusa la v1 en su portal."""
        cerrado_y_emitido(self)
        with self.con():
            p1 = expediente.preparar(PER, "Dueño", "Diciembre cierra con utilidad de 11,650.00.")
            p1 = expediente.aprobar(p1.id, p1.hash)
            e_dueno = expediente.entregar(p1.id, "Dueño de Cumbres", "portal", "Portal de prueba")
            e_banco = expediente.entregar(p1.id, "Banco acreedor", "correo", "Asunto: paquete diciembre")
        self.assertEqual(cliente(self.dueno).post(f"{U}/dueno/acuse/", dict(entrega=e_dueno.id)).status_code, 302)
        return p1, e_dueno, e_banco

    def test_publicar_la_v2_por_el_portal_no_la_da_por_recibida_hasta_el_acuse_del_dueno(self):
        p1, e1_dueno, e1_banco = self.v1_publicada()
        p2 = self.v2_aprobada()
        c, d = cliente(self.contador), cliente(self.dueno)
        r = c.post(f"{U}/expediente/accion/", dict(accion="entregar", paquete=p2.id, destinatario="Dueño de Cumbres", medio="portal",
                                                   referencia="Portal de prueba, versión 2"))
        self.assertEqual(r.status_code, 302)
        with self.con():
            e2 = Entrega.objects.get(paquete_id=p2.id)
            e1_dueno, e1_banco = Entrega.objects.get(pk=e1_dueno.pk), Entrega.objects.get(pk=e1_banco.pk)
            eventos = Bitacora.objects.filter(evento="PAQUETE_ENTREGADO").count()
            # El hecho y su fecha no cambian; el texto automático de una publicación por el portal ya no afirma la recepción.
            self.assertEqual((e1_dueno.aviso_en, e1_dueno.aviso_por, e1_dueno.aviso_referencia),
                             (e2.publicada_en, "contador", "Se publicó la versión v2 en el portal"))
            self.assertIsNotNone(e1_dueno.recibida_en)                              # la v1 sí la acusó el dueño
            self.assertEqual((e2.recibida_en, e2.acuse_por, e1_banco.aviso_en), (None, None, None))
            v1_recibida = e1_dueno.recibida_en
        # Repetir el envío del formulario: 0 efectos.
        c.post(f"{U}/expediente/accion/", dict(accion="entregar", paquete=p2.id, destinatario="Dueño de Cumbres", medio="portal",
                                               referencia="Portal de prueba, versión 2"))
        with self.con():
            self.assertEqual((Entrega.objects.filter(paquete_id=p2.id).count(), Bitacora.objects.filter(evento="PAQUETE_ENTREGADO").count()),
                             (1, eventos))
        # Antes del acuse: ninguna etiqueta atribuye la recepción de la v2.
        h = c.get(f"{U}/expediente/").content.decode()
        self.assertNotIn("Recibió la versión v2", h)
        fila_v2, aviso_v1 = _texto(_bloque(h, f"hist_entrega_{e2.id}")), _texto(_bloque(h, f"hist_aviso_{e1_dueno.id}"))
        self.assertEqual(fila_v2, "Dueño de Cumbres · Portal · v2: publicada en el portal · Acuse pendiente")
        self.assertIn("Aviso: Se publicó la versión v2 en el portal el ", aviso_v1)
        self.assertTrue(aviso_v1.endswith("· v2 Acuse pendiente"), aviso_v1)
        self.assertNotIn("Texto registrado en el aviso", aviso_v1)                   # el texto guardado ya es el neutral
        self.assertIn("Dueño de Cumbres · Portal · v1: Recibida ", _texto(_bloque(h, f"hist_entrega_{e1_dueno.id}")))
        self.assertIn("(anotó dueno_mic)", _texto(_bloque(h, f"hist_entrega_{e1_dueno.id}")))
        self.assertIn("Banco acreedor · Correo · v1: publicada · Acuse pendiente", _texto(_bloque(h, f"hist_entrega_{e1_banco.id}")))
        self.assertEqual(_texto(_bloque(h, f"hist_aviso_{e1_banco.id}")), "Aviso: sin avisar")
        avisos = _texto(_bloque(h, "avisos_pendientes"))
        self.assertIn("1 entrega(s) de una versión que ya fue sustituida, sin aviso de la versión nueva.", avisos)
        self.assertIn("Versión entregada Acuse de esa versión", avisos)
        self.assertIn("Banco acreedor v1 · Correo · publicada", avisos)
        self.assertIn('<span class="st rev">Sin acuse</span> <span class="small" id="acuse_portal_', h)   # registro de entrega de la v2
        # El dueño confirma en su portal (dos veces: un solo acuse).
        for _ in range(2):
            self.assertEqual(d.post(f"{U}/dueno/acuse/", dict(entrega=e2.id)).status_code, 302)
        with self.con():
            e2, e1_dueno, e1_banco = (Entrega.objects.get(pk=x) for x in (e2.pk, e1_dueno.pk, e1_banco.pk))
            self.assertEqual((e2.acuse_por, e1_dueno.recibida_en, e1_banco.recibida_en), ("dueno_mic", v1_recibida, None))
            self.assertEqual(Bitacora.objects.filter(evento="PAQUETE_RECIBIDO", detalle__entrega=e2.id).count(), 1)
        h = c.get(f"{U}/expediente/").content.decode()
        fila_v2, aviso_v1 = _texto(_bloque(h, f"hist_entrega_{e2.id}")), _texto(_bloque(h, f"hist_aviso_{e1_dueno.id}"))
        hora = e2.recibida_en.astimezone().strftime("%d/%m/%Y")
        self.assertTrue(fila_v2.startswith(f"Dueño de Cumbres · Portal · v2: Recibida {hora}"), fila_v2)
        self.assertIn(f"· v2 Recibida {hora}", aviso_v1)
        self.assertIn("Banco acreedor · Correo · v1: publicada · Acuse pendiente", _texto(_bloque(h, f"hist_entrega_{e1_banco.id}")))
        # Un aviso que registró una persona se muestra con su constancia, tal cual.
        with self.con():
            expediente.avisar(e1_banco.id, "Llamada del 20/01/2027 a las 10:15")
        h = c.get(f"{U}/expediente/").content.decode()
        self.assertIn("Aviso: Llamada del 20/01/2027 a las 10:15 · contador ·", _texto(_bloque(h, f"hist_aviso_{e1_banco.id}")))
        self.assertNotIn('id="avisos_pendientes"', h)

    def test_la_referencia_automatica_anterior_se_describe_neutral_sin_reescribirla(self):
        p1, e1_dueno, _ = self.v1_publicada()
        p2 = self.v2_aprobada()
        anterior = lambda version, medio: f"Recibió la versión v{version} ({expediente.MEDIOS[medio].lower()})"   # texto de la versión previa
        with self.con(), mock.patch.object(expediente, "referencia_aviso", anterior):
            e2 = expediente.entregar(p2.id, "Dueño de Cumbres", "portal")
        with self.con():
            self.assertEqual(Entrega.objects.get(pk=e1_dueno.pk).aviso_referencia, "Recibió la versión v2 (portal)")   # no se sobrescribe
        h = cliente(self.contador).get(f"{U}/expediente/").content.decode()
        aviso = _bloque(h, f"hist_aviso_{e1_dueno.id}")
        visible = _texto(re.sub(r"<details.*?</details>", "", aviso, flags=re.S))
        self.assertIn("Se publicó la versión v2 en el portal", visible)
        self.assertIn("v2 Acuse pendiente", visible)
        self.assertNotIn("Recibió", visible)
        # La constancia original sigue accesible, rotulada como lo que es.
        self.assertIn("Texto registrado en el aviso", aviso)
        self.assertIn("«Recibió la versión v2 (portal)» · contador. Lo escribió el sistema al publicar la v2; no es un acuse.", _texto(aviso))
        self.assertEqual(_texto(_bloque(h, f"hist_entrega_{e2.id}")), "Dueño de Cumbres · Portal · v2: publicada en el portal · Acuse pendiente")

    def test_la_referencia_de_otros_medios_no_cambia(self):
        self.assertEqual(expediente.referencia_aviso(2, "correo"), "Recibió la versión v2 (correo)")
        self.assertEqual(expediente.referencia_aviso(3, "impreso"), "Recibió la versión v3 (impreso)")
        self.assertEqual(expediente.referencia_aviso(2, "portal"), "Se publicó la versión v2 en el portal")


@HOY
class M04VersionQueVeElDueno(_ConDueno):
    """M04 · Portal: el dueño ve la última versión autorizada para él, con su versión, corte y fecha de publicación en el portal."""

    def publica_v1(self):
        cerrado_y_emitido(self)
        with self.con():
            p1 = expediente.preparar(PER, "Dueño", "Diciembre cierra con utilidad de 11,650.00.")
            p1 = expediente.aprobar(p1.id, p1.hash)
            with mock.patch("libro.expediente.timezone.now", return_value=datetime(2027, 1, 10, 17, 0, tzinfo=dt_timezone.utc)):
                expediente.entregar(p1.id, "Banco acreedor", "correo")                # primero por otro medio
            with mock.patch("libro.expediente.timezone.now", return_value=datetime(2027, 1, 12, 17, 0, tzinfo=dt_timezone.utc)):
                expediente.entregar(p1.id, "Dueño de Cumbres", "portal")
        return p1

    def descarga(self, d, p, archivo):
        """Lo que trae la descarga: el PDF por su huella; el Excel por sus celdas (sus metadatos llevan la hora de armado)."""
        x = d.get(f"{U}/dueno/paquete/{p.id}/{archivo}")
        self.assertEqual(x.status_code, 200)
        if archivo.endswith(".xlsx"):
            libro_ = load_workbook(io.BytesIO(x.content))
            self.estados_xlsx = [v for h in libro_.worksheets for fila in h.iter_rows() for v in (c.value for c in fila)
                                 if isinstance(v, str) and " · huella " in v]
            # El rótulo dice el estado de hoy del paquete (publicado/sustituido); cifras, versión y huella son las de la copia congelada.
            neutro = lambda v: re.sub(r"· (publicado|sustituido) ·", "· {estado} ·", v) if isinstance(v, str) else v   # noqa: E731
            return [(h.title, [tuple(neutro(c.value) for c in fila) for fila in h.iter_rows()]) for h in libro_.worksheets]
        return hashlib.sha256(x.content).hexdigest()

    def test_con_la_v2_interna_el_dueno_solo_ve_la_v1_autorizada_y_al_publicarla_la_v2_encabeza(self):
        p1 = self.publica_v1()
        d = cliente(self.dueno)
        huellas_v1 = {a: self.descarga(d, p1, a) for a in ("estados.pdf", "ventas_compras.xlsx")}
        self.assertEqual(huellas_v1, {a: self.descarga(d, p1, a) for a in ("estados.pdf", "ventas_compras.xlsx")})   # la copia congelada no varía
        p2 = self.v2_aprobada()                                                     # cierre v2 con 9,650.00, paquete aprobado sin publicar
        h = d.get(f"{U}/dueno/").content.decode()
        self.assertIn('<span class="st ok">Vigente en el portal · Última versión publicada</span>', h)
        self.assertEqual(_texto(_bloque(h, f"referencia_{p1.id}")),
                         "Diciembre 2026 · versión 1 · corte al 31/12/2026 · publicada en este portal el 12/01/2027")
        self.assertNotIn("10/01/2027", h)                                          # la fecha de la entrega por correo no es la del portal
        for interno in ("9,650.00", "versión 2", f'paquete_{p2.id}"', f"/paquete/{p2.id}/", "Reapertura", "reapertura", "F-9001", "firma",
                        "Borrador", "Aprobado", "por_cofirmar", "Banco acreedor"):
            self.assertNotIn(interno, h, interno)
        self.assertIn("11,650.00", h)
        for archivo in ("estados.pdf", "ventas_compras.xlsx"):
            self.assertEqual(d.get(f"{U}/dueno/paquete/{p2.id}/{archivo}").status_code, 404)     # ni descargas de lo no publicado
        # Se publica la v2 por el portal: encabeza; la v1 queda identificada como sustituida y sus descargas no cambian.
        with self.con(), mock.patch("libro.expediente.timezone.now", return_value=datetime(2027, 1, 20, 17, 0, tzinfo=dt_timezone.utc)):
            expediente.entregar(p2.id, "Dueño de Cumbres", "portal")
        h = d.get(f"{U}/dueno/").content.decode()
        self.assertLess(h.index(f'id="paquete_{p2.id}"'), h.index(f'id="paquete_{p1.id}"'))
        self.assertEqual(_texto(_bloque(h, f"referencia_{p2.id}")),
                         "Diciembre 2026 · versión 2 · corte al 31/12/2026 · publicada en este portal el 20/01/2027")
        self.assertIn("9,650.00", _bloque(h, f"paquete_{p2.id}"))
        self.assertEqual(_texto(_bloque(h, f"sustitucion_{p1.id}")),
                         "Lo sustituye la versión 2, publicada en este portal el 20/01/2027. Esta copia conserva sus cifras, su versión y su huella.")
        self.assertIn("11,650.00", _bloque(h, f"paquete_{p1.id}"))
        self.assertEqual(h.count("Vigente en el portal"), 1)
        self.assertEqual(huellas_v1, {a: self.descarga(d, p1, a) for a in ("estados.pdf", "ventas_compras.xlsx")})
        self.assertTrue(self.estados_xlsx and all(f"v1 · sustituido · huella {p1.hash[:20]}" in v for v in self.estados_xlsx), self.estados_xlsx)

    def test_sustituida_por_una_version_que_no_esta_en_el_portal(self):
        p1 = self.publica_v1()
        p2 = self.v2_aprobada()
        with self.con():
            expediente.entregar(p2.id, "Banco acreedor", "correo")                  # la v2 sólo salió por correo
        h = cliente(self.dueno).get(f"{U}/dueno/").content.decode()
        self.assertNotIn("Vigente en el portal", h)
        self.assertEqual(_texto(_bloque(h, f"sustitucion_{p1.id}")),
                         "La versión que lo sustituye todavía no se publica en este portal. Esta copia conserva sus cifras, su versión y su huella.")
        self.assertNotIn("9,650.00", h)
        self.assertEqual(cliente(self.dueno).get(f"/e/SNO2001019X1/{PER}/dueno/").status_code, 404)    # otra empresa no existe para él

    def test_sin_paquetes_y_solo_por_correo(self):
        d = cliente(self.dueno)
        self.assertContains(d.get(f"{U}/dueno/"), 'id="sin_paquetes"')
        cerrado_y_emitido(self)
        with self.con():
            p = expediente.preparar(PER, "Dueño", "Nota.")
            p = expediente.aprobar(p.id, p.hash)
            expediente.entregar(p.id, "Dueño de Cumbres", "correo")
        h = d.get(f"{U}/dueno/").content.decode()
        self.assertIn('id="sin_paquetes"', h)
        self.assertNotIn("11,650.00", h)


@HOY
class M05VuelveAlControlGuardado(Base):
    """M05 · Cierre: documentar un seguimiento regresa a ese control (ancla por su clave), con la confirmación y el siguiente."""

    def pendientes(self):
        with self.con():
            return [c.clave for c in cierre.lista(PER).controles if c.por_documentar]

    def documenta(self, c, clave, nota, evidencia=""):
        return c.post(f"{U}/cierre/accion/", dict(accion="documentar", clave=clave, nota=nota, evidencia=evidencia))

    def test_documentar_regresa_al_control_y_ofrece_el_siguiente_hasta_el_ultimo(self):
        from libro.views_cierre import _ancla
        c = cliente(self.contador)
        claves = self.pendientes()
        self.assertGreaterEqual(len(claves), 8)                                     # los seguimientos de la v1
        h = c.get(f"{U}/cierre/").content.decode()
        for clave in claves:                                                        # el ancla está en la fila de su clave, sea cual sea su posición
            self.assertRegex(h, rf'data-clave="{re.escape(clave)}"><td><b id="{_ancla(clave)}" class="ancla-control" tabindex="-1">')
        self.assertIn('<textarea name="nota" required minlength="5" rows="3"', h)
        hechas = []
        for n, clave in enumerate(list(claves)):
            nota = f"Revisado con el cliente el 14/01/2027.\nSeguimiento {n + 1}: queda como está."
            r = self.documenta(c, clave, nota, evidencia=f"Correo {n + 1}")
            ancla = _ancla(clave)
            self.assertEqual(r.status_code, 302)
            self.assertEqual(r["Location"], f"{U}/cierre/?documentado={ancla}#{ancla}")
            h = c.get(r["Location"]).content.decode()
            fila = _bloque(h, re.search(rf'<tr id="(c_\d+)" data-clave="{re.escape(clave)}"', h).group(1))
            self.assertIn('id="guardado" role="status" tabindex="-1">✓ Nota guardada', fila)
            self.assertIn("Seguimiento documentado: queda en el cierre con tu nombre.", h)
            restantes = self.pendientes()
            self.assertEqual(len(restantes), len(claves) - n - 1)
            if restantes:
                with self.con():
                    orden = [x.clave for x in cierre.lista(PER).controles]           # el orden de hoy, aunque haya cambiado
                i = orden.index(clave)
                siguiente = _ancla(next(k for k in orden[i + 1:] + orden[:i] if k in restantes))
                self.assertIn(f'href="#{siguiente}" id="ir_siguiente" data-abrir="1">Ir al siguiente control sin documentar</a>', fila)
            else:
                self.assertNotIn('id="ir_siguiente"', h)
                self.assertIn("✓ Nota guardada · No quedan controles sin documentar.", _texto(fila))
            hechas.append((clave, f"Correo {n + 1}"))
        # Autoría y una evidencia independiente por control.
        with self.con():
            docs = {c_.clave: c_.documentacion for c_ in cierre.lista(PER).controles if c_.clave in claves}
        self.assertEqual({k: (d.documentado_por, d.evidencia) for k, d in docs.items()}, {k: ("contador", e) for k, e in hechas})
        # La confirmación de periodo se sigue pidiendo: 2027-01 no libera diciembre.
        with self.con():
            L = cierre.lista(PER)
        self.assertContains(c.post(f"{U}/cierre/accion/", dict(accion="liberar", confirmacion="2027-01", huella_vista=L.huella), follow=True),
                            "CIE-CONFIRMA · Para liberar escribe el periodo tal cual: 2026-12.")
        with self.con():
            self.assertEqual(cierre.lista(PER).periodo_estado, "abierto")

    def test_nota_invalida_regresa_al_control_sin_guardar(self):
        from libro.views_cierre import _ancla
        c = cliente(self.contador)
        clave = self.pendientes()[0]
        r = self.documenta(c, clave, "   ")
        self.assertEqual(r["Location"], f"{U}/cierre/?revisar={_ancla(clave)}#{_ancla(clave)}")
        h = c.get(r["Location"]).content.decode()
        self.assertIn("CIE-DOC · Escribe qué se revisó y por qué se cierra así", h)
        self.assertIn('id="no_guardado" role="alert" tabindex="-1">✕ No se guardó la nota', h)
        self.assertIn(clave, self.pendientes())

    def test_si_el_control_ya_no_esta_se_resume_y_un_ancla_ajena_se_ignora(self):
        c = cliente(self.contador)
        n = len(self.pendientes())
        h = c.get(f"{U}/cierre/?documentado=ctl-000000000000").content.decode()
        self.assertIn(f"✓ Nota guardada. El control ya no está en la lista: quedan {n} controles sin documentar.", h)
        for raro in ("<b>x</b>", "javascript:alert(1)", "https://otro.example/"):
            h = c.get(f"{U}/cierre/", {"documentado": raro}).content.decode()
            self.assertNotIn('id="guardado"', h)
            self.assertNotIn(raro, h)
        # El auxiliar no documenta: el servidor lo niega y no queda nada.
        r = self.documenta(cliente(self.aux_b), self.pendientes()[0], "Lo reviso yo")
        self.assertIn("revisar=", r["Location"])
        self.assertEqual(len(self.pendientes()), n)


@ajustes
@HOY
class M02RecuperaLaCaptura(Nucleo, TestCase):
    """M02 · Bancos: un rechazo recuperable (LAY-SUMA) devuelve la ficha con los importes y la evidencia enviados."""

    @classmethod
    def setUpTestData(cls):
        dic_v4_hasta(cls, "libro.escenario_v4.estado_csv")
        importa_cortes(cls)

    def setUp(self):
        cache.clear()
        self.aux = cliente(self.aux_b)
        with _ctx(self, "auxiliar", PER, self.b):
            self.m = MovimientoBancario.objects.get(mov_id="M-0102")
            self.a102, self.a103 = (DocumentoCartera.objects.get(folio=f) for f in ("A-102", "A-103"))
        self.url = f"{U}/bancos/movimiento/{self.m.id}/identificar/"

    def envia(self, a102, a103, evidencia="Correo de Envases Plásticos con la relación de pagos", **extra):
        return self.aux.post(self.url, {"naturaleza": "cobro", "origen": "cliente", f"ap_{self.a102.id}": a102, f"ap_{self.a103.id}": a103,
                                        "evidencia": evidencia, **extra})

    def foto(self):
        with _ctx(self, "auxiliar", PER, self.b):
            return (Poliza.objects.count(), LayoutVersion.objects.filter(mov_id="M-0102").count(),
                    Propuesta.objects.filter(evento_origen="M-0102").exclude(estado="obsoleta").count())

    def test_un_centavo_de_menos_se_corrige_sin_recapturar_y_la_validacion_individual_da_una_poliza(self):
        antes = self.foto()
        r = self.envia("5,800.00", "2899.99")
        self.assertEqual(r.status_code, 200)                                        # la misma ficha, no una redirección vacía
        h = r.content.decode()
        caja_ = _texto(_bloque(h, "error_identificar"))
        self.assertIn("LAY-SUMA · Las aplicaciones suman 8,699.99 y el movimiento M-0102 es de 8,700.00 (diferencia 0.01).", caja_)
        self.assertIn("Falta aplicar 0.01 · Revisa los importes de este cobro.", caja_)
        self.assertIn('role="alert" tabindex="-1"', h)
        self.assertIn(f'name="ap_{self.a102.id}" size="14" inputmode="decimal" class="importe-captura" value="5,800.00"', h)
        self.assertIn(f'name="ap_{self.a103.id}" size="14" inputmode="decimal" class="importe-captura" value="2899.99"', h)
        self.assertIn('value="Correo de Envases Plásticos con la relación de pagos"', h)
        self.assertIn('<option value="cobro" selected>', h)
        self.assertIn('<option value="cliente" selected>', h)
        self.assertEqual(self.foto(), antes)                                         # nada se guardó
        self.assertNotIn("Plásticos", r.get("Location", "") + str(r.cookies))       # ni en la URL ni en cookies
        # Se corrige sólo A-103: el servidor revisa todo de nuevo y prepara UNA propuesta.
        self.assertEqual((_valor(r, f"ap_{self.a102.id}"), _valor(r, "evidencia")), ("5,800.00", "Correo de Envases Plásticos con la relación de pagos"))
        r = self.envia(_valor(r, f"ap_{self.a102.id}"), "2900.00", evidencia=_valor(r, "evidencia"))
        self.assertRedirects(r, f"{U}/bancos/movimiento/{self.m.id}/", fetch_redirect_response=False)
        self.assertEqual(self.foto(), (antes[0], 1, 1))
        r = self.envia("5800.00", "2900.00")                                         # doble envío: 0 efectos
        self.assertEqual(self.foto(), (antes[0], 1, 1))
        self.assertContains(self.aux.get(f"{U}/bancos/movimiento/{self.m.id}/"), "El layout ya estaba confirmado así: 0 efectos.")
        with _ctx(self, "auxiliar", PER, self.b):
            prop = Propuesta.objects.exclude(estado="obsoleta").get(evento_origen="M-0102")
            contabilizar(prop.contenido, clave_idem=prop.clave_idem, huella_vista=prop.hash, rfc_ruta=MIC, periodo=PER)
            self.assertEqual(Poliza.objects.count(), antes[0] + 1)
            self.assertEqual([(d.folio, d.insoluto) for d in DocumentoCartera.objects.filter(folio__in=("A-102", "A-103")).order_by("folio")],
                             [("A-102", 0), ("A-103", 0)])

    def test_un_exceso_se_explica_y_tambien_conserva_lo_capturado(self):
        r = self.envia("5800.00", "2900.01")
        caja_ = _texto(_bloque(r.content.decode(), "error_identificar"))
        self.assertIn("(diferencia 0.01)", caja_)
        self.assertIn("Sobran 0.01 · Revisa los importes de este cobro.", caja_)
        self.assertContains(r, 'class="importe-captura" value="2900.01"')

    def test_lo_enviado_se_devuelve_escapado_y_solo_para_documentos_ofrecidos(self):
        with _ctx(self, "auxiliar", PER, self.b):
            ajeno = DocumentoCartera.objects.get(folio="R-310")                     # un documento de proveedor: no se ofrece a un abono
        r = self.envia("5800.00", "2899.99", evidencia='<script>alert("x")</script> correo', **{f"ap_{ajeno.id}": "1.00"})
        h = r.content.decode()
        self.assertNotIn('<script>alert("x")</script>', h)
        self.assertIn("&lt;script&gt;alert(&quot;x&quot;)&lt;/script&gt; correo", h)
        self.assertNotIn(f'name="ap_{ajeno.id}"', h)
        self.assertIn("1 importe(s) eran para documentos que ya no se ofrecen a este movimiento y no se conservaron.",
                      _texto(_bloque(h, "error_identificar")))
        self.assertNotIn("R-310", _bloque(h, "error_identificar"))

    def test_si_el_saldo_cambia_entre_envios_el_servidor_lo_rechaza_y_no_revela_otros_datos(self):
        self.envia("5800.00", "2899.99")
        # Mientras tanto, una nota de crédito (con su decisión individual) deja A-103 sin saldo.
        with _ctx(self, "contador", PER, self.b):
            epa = Tercero.objects.get(rfc="EPA110202BB2")
            p = propuesta("diario", date(2026, 12, 4), "NC-03 sobre A-103", ("NOTA_CREDITO", "uuid-NC-03", 1, "NC-03"),
                          [linea(NC, debe="2500.00"), linea(I9, debe="400.00"), linea(E, haber="2900.00", documento="A-103")],
                          evidencia="CFDI NC-03", aplicaciones=[dict(documento_id=self.a103.id, importe="2900.00", tercero_id=epa.id, clase="nota",
                                                                      iva="400.00")])
            contabilizar(p, clave_idem=clave_idempotente(MIC, "NOTA_CREDITO", "NC-03", 1), huella_vista=huella_propuesta(p), rfc_ruta=MIC, periodo=PER)
        antes = self.foto()
        r = self.envia("5800.00", "2900.00")
        h = r.content.decode()
        self.assertEqual(r.status_code, 200)
        self.assertIn("LAY-SALDO", _texto(_bloque(h, "error_identificar")))
        self.assertNotIn(f'name="ap_{self.a103.id}"', h)                            # ya no se ofrece
        self.assertIn("1 importe(s) eran para documentos que ya no se ofrecen", h)
        self.assertEqual(self.foto(), antes)

    def test_sin_permiso_no_hay_ficha_ni_eco(self):
        r = cliente(self.socio).post(self.url, {"naturaleza": "cobro", "evidencia": "Correo secreto"})          # consulta, no identifica
        self.assertEqual(r.status_code, 403)
        self.assertNotContains(r, "Correo secreto", status_code=403)
        r = cliente(self.fiscal).post(self.url, {"naturaleza": "cobro", "evidencia": "Correo secreto"})         # no está asignado a MIC
        self.assertEqual(r.status_code, 404)
        self.assertNotContains(r, "Correo secreto", status_code=404)
        with _ctx(self, "auxiliar", PER, self.b):
            self.assertEqual(LayoutVersion.objects.filter(mov_id="M-0102").count(), 0)


YO = (MIC, "MANTENIMIENTO INDUSTRIAL CUMBRES")


@HOY
class M03PropuestasEnPeriodoCerrado(Base):
    """M03 · Por validar: el contador nombra lo que mide y la ficha explica qué impide publicar (C03), sin habilitar nada."""

    def carga(self, folio, importe):
        xml = xml_cfdi(uuid=uuid_sintetico(f"M03/{folio}"), emisor=("STM120303CC3", "SUMINISTROS TECNICOS MITRAS"), receptor=YO,
                       fecha="2026-12-28T10:00:00", serie="F", folio=folio[2:], conceptos=[concepto("Refacciones para prensa", importe)])
        with self.con("auxiliar"):
            prop = registrar_cfdi(f"{folio}.xml", xml).propuesta
            return clasificacion.corregir(prop, 0, "601-03-000", "factura").propuesta     # sólo para esta factura (N4)

    def bandeja(self, c, qs=""):
        return c.get(f"{U}/bandeja/{qs}", follow=True).content.decode()

    def datos(self, c, prop):
        r = c.get(f"{U}/bandeja/?p={prop.id}", follow=True)
        return {"propuesta_id": oculto(r, "propuesta_id"), "huella_vista": oculto(r, "huella_vista")}

    def test_con_la_v1_publicada_la_propuesta_queda_preparada_y_c03_hasta_la_segunda_firma(self):
        paquete_publicado(self)                                                     # v1 cerrada y entregada: la reapertura pide dos firmas
        prop = self.carga("F-9001", "2000.00")
        self.assertFalse(prop.pendiente, prop.pendiente)
        aux, fis = cliente(self.aux_b), cliente(self.socio)
        h = self.bandeja(aux, f"?p={prop.id}")
        self.assertIn('(<b id="n_listas">1</b> propuesta preparada · Periodo cerrado (C03))', h)
        self.assertNotIn("lista para validar", h)
        self.assertIn('id="restriccion_periodo"><b>Periodo cerrado.</b> No recibe pólizas (C03).', h)
        ficha = _texto(_bloque(h, "restriccion_ficha"))
        self.assertTrue(ficha.startswith("Propuesta preparada · Periodo cerrado (C03). Diciembre 2026 está cerrado"), ficha)
        self.assertIn(f'href="/e/{MIC}/{PER}/cierre/#reapertura" id="ir_reapertura">Solicitar la reapertura de diciembre 2026</a>', h)
        self.assertRegex(h, r'id="btn_validar"\s+disabled aria-describedby="restriccion_ficha"')
        # Quien sólo consulta ve la misma restricción y ningún enlace para solicitar.
        h = self.bandeja(fis, f"?p={prop.id}")
        self.assertIn('(<b id="n_listas">1</b> propuesta preparada · Periodo cerrado (C03))', h)
        self.assertNotIn('id="ir_reapertura"', h)
        self.assertIn("La reapertura la solicita el auxiliar o el contador.", _texto(_bloque(h, "restriccion_ficha")))
        # Un POST directo (lo que haría Alt+V con el botón habilitado a la fuerza) lo rechaza el servidor: C03, nada se escribe.
        datos = self.datos(aux, prop)
        polizas = self.cuenta_polizas()
        r = aux.post(f"{U}/bandeja/validar/", datos)
        self.assertEqual(r.status_code, 422)
        self.assertIn("C03 · Diciembre 2026 está cerrado. Solicita reapertura.", r.content.decode())
        self.assertEqual(self.cuenta_polizas(), polizas)
        # Solicitud y primera firma: diciembre sigue cerrado.
        with self.con("auxiliar"):
            sol = cierre.solicitar_reapertura(PER, "Llegó F-9001", "CFDI F-9001", "Resultado −2,000.00")
            self.assertTrue(sol.requiere_socio)
        with self.con():
            cierre.autorizar_reapertura(sol.id)
        h = self.bandeja(aux, f"?p={prop.id}")
        self.assertIn("propuesta preparada · Periodo cerrado (C03)", h)
        self.assertIn('id="ir_reapertura">Ver la solicitud de reapertura de diciembre 2026</a>', h)
        self.assertRegex(h, r'id="btn_validar"\s+disabled')
        self.assertEqual(aux.post(f"{U}/bandeja/validar/", datos).status_code, 422)
        self.assertEqual(self.cuenta_polizas(), polizas)
        # Con la firma del socio se reabre: la ficha se evalúa de nuevo (función, periodo, estado y huella).
        with self.con("socio"):
            cierre.cofirmar_reapertura(sol.id)
        h = self.bandeja(aux, f"?p={prop.id}")
        self.assertIn('(<b id="n_listas">1</b> lista para validar)', h)
        self.assertNotIn('id="restriccion_ficha"', h)
        self.assertNotRegex(h, r'id="btn_validar"\s+disabled')
        self.assertIn('(<b id="n_listas">1</b> propuesta preparada · tu función consulta)', self.bandeja(fis, f"?p={prop.id}"))
        datos = self.datos(aux, prop)
        self.assertEqual(aux.post(f"{U}/bandeja/validar/", {**datos, "huella_vista": "otra"}).status_code, 422)   # huella vieja: C12
        self.assertEqual(aux.post(f"{U}/bandeja/validar/", datos).status_code, 302)
        aux.post(f"{U}/bandeja/validar/", datos)                                    # repetir: 0 efectos
        self.assertEqual(self.cuenta_polizas(), polizas + 1)

    def test_cero_una_o_varias_con_filtros(self):
        libera(self)
        h = self.bandeja(cliente(self.aux_b), "?todo=1")
        self.assertIn('(<b id="n_listas">0</b> propuestas preparadas · Periodo cerrado (C03))', h)
        self.carga("F-9001", "2000.00")
        self.carga("F-9002", "500.00")
        aux = cliente(self.aux_b)
        self.assertIn('<b id="n_pendientes">2</b> pendientes (<b id="n_listas">2</b> propuestas preparadas · Periodo cerrado (C03))',
                      self.bandeja(aux, "?todo=1"))
        self.assertIn('2</b> pendientes en este filtro (<b id="n_listas">2</b> propuestas preparadas · Periodo cerrado (C03))',
                      self.bandeja(aux, "?sentido=compras"))
        self.assertIn('0</b> pendientes en este filtro (<b id="n_listas">0</b> propuestas preparadas · Periodo cerrado (C03))',
                      self.bandeja(aux, "?sentido=ventas"))

    def cuenta_polizas(self):
        with self.con():
            return Poliza.objects.count()


@ajustes
@HOY
class M06ConciliacionExplicaElCero(Nucleo, TestCase):
    """M06 · Conciliación: la diferencia en dinero, los movimientos sin póliza y la cobertura del estado se leen juntos.

    Como en la simulación: la tarjeta ···9015 trae tres cargos (1,160.00, 580.00 y 450.00) y el pago de 2,190.00 que los
    compensa; aquí su estado llega primero al 26/12. Banorte no tiene estado y BBVA tiene sus movimientos sin identificar."""

    @classmethod
    def setUpTestData(cls):
        dic_v4_hasta(cls, "libro.escenario_v4.estado_csv")
        with _ctx(cls, "auxiliar", PER, cls.b):
            bancos.importar_corte(CuentaBancaria.objects.get(cuenta_id=BB), "bbva_dic.csv", estado_csv(BBVA, "12312.00", **DIC))
            bancos.importar_corte(CuentaBancaria.objects.get(cuenta_id=TDC), "tarjeta_1.csv",
                                  estado_csv(TARJETA, "0.00", fecha_ini="2026-12-01", fecha_fin="2026-12-26", signo=-1))
            cls.tdc, cls.bbva, cls.bn = (CuentaBancaria.objects.get(cuenta_id=c).id for c in (TDC, BB, BN))

    def setUp(self):
        cache.clear()
        self.aux, self.contador_c = cliente(self.aux_b), cliente(self.contador)

    def pagina(self, quien, ruta=""):
        r = quien.get(f"{U}/bancos/{ruta}")
        self.assertEqual(r.status_code, 200)
        return r.content.decode()

    def completa_corte(self):
        with _ctx(self, "auxiliar", PER, self.b):
            bancos.importar_corte(CuentaBancaria.objects.get(pk=self.tdc), "tarjeta_2.csv",
                                  estado_csv([], "0.00", fecha_ini="2026-12-27", fecha_fin="2026-12-31", signo=-1))

    def registra_tarjeta(self):
        """Las cuatro pólizas, cada una validada por separado (como en Diciembre V4): tres cargos y el pago desde BBVA."""
        def identifica(mov_id, naturaleza, desglose, **kw):
            with _ctx(self, "auxiliar", PER, self.b):
                return bancos.identificar(MovimientoBancario.objects.get(mov_id=mov_id), naturaleza, desglose=desglose, **kw)

        def publica(lay):
            with _ctx(self, "auxiliar", PER, self.b):
                prop = Propuesta.objects.get(pk=lay.propuesta.pk)
                contabilizar(prop.contenido, clave_idem=prop.clave_idem, huella_vista=prop.hash, rfc_ruta=MIC, periodo=PER)
        publica(identifica("T-01", "tarjeta", [("601-06-000", "1000.00", "Gasolina G-5521"), (A8, "160.00", "IVA")], evidencia="CFDI G-5521"))
        publica(identifica("T-02", "tarjeta", [("601-08-000", "500.00", "Software SW-901"), (A8, "80.00", "IVA")], evidencia="CFDI SW-901"))
        publica(identifica("T-03", "tarjeta", [("601-99-000", "450.00", "Restaurante sin CFDI")], evidencia="Voucher; sin CFDI"))
        publica(identifica("M-0207", "traspaso", [(TDC, "2190.00", "Pago de la tarjeta ···9015")], clave="TDC-DIC", evidencia="Estado de la tarjeta"))
        identifica("T-04", "traspaso", [(BB, "2190.00", "Pago recibido de BBVA")], clave="TDC-DIC", evidencia="Estado de la tarjeta")

    def test_tarjeta_9015_diferencia_cero_con_cuatro_movimientos_sin_poliza(self):
        with _ctx(self, "contador", PER, self.b):
            c = bancos.conciliar(CuentaBancaria.objects.get(pk=self.tdc), PER)
        self.assertEqual((c["saldo_banco"], c["libros"], c["diferencia"], len(c["sin_poliza"]), c["cuadra"], c["completo"]),
                         (Decimal("0.00"), Decimal("0.00"), Decimal("0.00"), 4, False, False))
        h = self.pagina(self.contador_c)
        fila = _texto(_bloque(h, f"cb_{self.tdc}"))
        self.assertIn("! Diferencia 0.00 · 4 movimientos sin póliza · falta el estado al 31/12", fila)
        self.assertNotIn("Cuadra · por revisar", fila)
        self.assertNotIn('<span class="st ok">0.00</span>', _bloque(h, f"cb_{self.tdc}"))        # un cero con pendientes no se pinta como resuelto
        self.assertIn(f'/bancos/{self.tdc}/conciliacion/#sin_poliza" id="conciliacion_{self.tdc}"', h)
        h = self.pagina(self.contador_c, f"{self.tdc}/")
        self.assertEqual(_texto(_bloque(h, "resumen_conciliacion")),
                         "Diferencia 0.00 · 4 movimientos sin póliza · Estado al 26/12/2026 · falta el estado al 31/12/2026")
        self.assertIn(f'href="/e/{MIC}/{PER}/bancos/{self.tdc}/conciliacion/#sin_poliza" class="ir_sin_poliza"', h)
        h = self.pagina(self.contador_c, f"{self.tdc}/conciliacion/")
        self.assertEqual(_texto(_bloque(h, "estado_conciliacion")), "! Diferencia 0.00 · 4 movimientos sin póliza · falta el estado al 31/12")
        self.assertIn('href="#sin_poliza" class="ir_sin_poliza"', h)
        motivos = _texto(_bloque(h, "no_revisable"))
        self.assertIn("4 movimientos del banco sin póliza: se compensan entre sí, por eso la diferencia es 0.00, pero cada uno necesita su póliza.", motivos)
        self.assertIn("El estado llega al 26/12/2026: falta el estado al 31/12/2026.", motivos)
        self.assertNotIn('id="btn_revisar"', h)
        self.assertEqual(len(re.findall(r"<tr><td>\d\d/12</td>", _bloque(h, "sin_poliza"))), 4)
        # El servidor sigue negando la revisión aunque alguien la pida directo.
        r = self.contador_c.post(f"{U}/bancos/{self.tdc}/conciliacion/revisar/", follow=True)
        self.assertContains(r, "CON-DIF")
        with _ctx(self, "contador", PER, self.b):
            self.assertFalse(Conciliacion.objects.filter(cuenta_bancaria_id=self.tdc).exists())

    def test_completar_el_corte_no_basta_sin_polizas_y_con_ellas_se_habilita_la_revision_del_contador(self):
        self.completa_corte()
        h = self.pagina(self.contador_c, f"{self.tdc}/conciliacion/")
        self.assertEqual(_texto(_bloque(h, "estado_conciliacion")), "! Diferencia 0.00 · 4 movimientos sin póliza")
        self.assertIn("Estado al 31/12/2026: cubre el periodo", _texto(_bloque(h, "resumen_conciliacion")))
        self.assertNotIn('id="btn_revisar"', h)
        self.registra_tarjeta()
        h = self.pagina(self.contador_c, f"{self.tdc}/conciliacion/")
        self.assertEqual(_texto(_bloque(h, "estado_conciliacion")), "Cuadra · por revisar")
        self.assertEqual(_texto(_bloque(h, "resumen_conciliacion")),
                         "Diferencia 0.00 · Todos los movimientos tienen póliza · Estado al 31/12/2026: cubre el periodo")
        self.assertIn('id="btn_revisar"', h)
        self.assertNotIn('id="no_revisable"', h)
        h = self.pagina(self.aux, f"{self.tdc}/conciliacion/")                                        # el auxiliar ve el estado, no la acción
        self.assertIn("Cuadra · por revisar", h)
        self.assertNotIn('id="btn_revisar"', h)
        self.assertIn("La conciliación la revisa el contador.", h)
        self.assertEqual(self.aux.post(f"{U}/bancos/{self.tdc}/conciliacion/revisar/").status_code, 403)
        self.contador_c.post(f"{U}/bancos/{self.tdc}/conciliacion/revisar/")
        h = self.pagina(self.contador_c)
        self.assertEqual(_texto(_bloque(h, f"conciliacion_{self.tdc}")), "✓ Revisada")
        self.assertIn('<span class="st ok">0.00</span>', _bloque(h, f"cb_{self.tdc}"))

    def test_revision_desactualizada_se_dice_junto_al_estado_actual(self):
        self.completa_corte()
        self.registra_tarjeta()
        self.contador_c.post(f"{U}/bancos/{self.tdc}/conciliacion/revisar/")
        with _ctx(self, "contador", PER, self.b):                     # un cargo en libros que el banco aún no trae: queda en tránsito
            p = propuesta("diario", date(2026, 12, 30), "Cargo de la tarjeta aún no en el estado", ("MANUAL", "m06-transito", 1),
                          [linea("601-99-000", debe="100.00"), linea(TDC, haber="100.00")], evidencia="Voucher")
            contabilizar(p, clave_idem=clave_idempotente(MIC, "MANUAL", "m06-transito", 1), huella_vista=huella_propuesta(p), rfc_ruta=MIC, periodo=PER)
        h = self.pagina(self.contador_c, f"{self.tdc}/conciliacion/")
        self.assertTrue(_texto(_bloque(h, "estado_conciliacion")).startswith("! Cambió desde la revisión de contador"))
        self.assertTrue(_texto(_bloque(h, "estado_conciliacion")).endswith("· Cuadra · por revisar"))
        self.assertIn('id="btn_revisar"', h)                                                         # se revisa de nuevo, con las cifras nuevas
        fila = _texto(_bloque(self.pagina(self.aux), f"conciliacion_{self.tdc}"))
        self.assertEqual(fila, "! Cambió desde la revisión · Cuadra · por revisar")

    def test_diferencia_distinta_de_cero_y_cuenta_sin_estado(self):
        h = self.pagina(self.aux)
        bbva = _texto(_bloque(h, f"conciliacion_{self.bbva}"))
        self.assertRegex(bbva, r"^✕ No cuadra · diferencia [\d,().]+ · \d+ movimientos sin póliza$")
        self.assertNotIn("Cuadra · por revisar", bbva)
        banorte = _texto(_bloque(h, f"cb_{self.bn}"))
        self.assertIn("✕ sin estado", banorte)
        self.assertIn("✕ Sin estado bancario al 31/12", banorte)
        self.assertNotIn("No cuadra", banorte)                                                     # sin original no hay diferencia que juzgar
        h = self.pagina(self.aux, f"{self.bn}/")
        self.assertEqual(_texto(_bloque(h, "resumen_conciliacion")),
                         "Diferencia — · Movimientos: sin datos · Sin estado bancario hasta el 31/12/2026")
        h = self.pagina(self.contador_c, f"{self.bn}/conciliacion/")
        self.assertIn("No hay estado bancario hasta el 31/12/2026.", _texto(_bloque(h, "no_revisable")))
        self.assertNotIn('id="btn_revisar"', h)
        h = self.pagina(self.contador_c, f"{self.bbva}/conciliacion/")
        motivos = _texto(_bloque(h, "no_revisable"))
        self.assertRegex(motivos, r"Diferencia de [\d,().]+ entre el saldo conciliado y los libros\.")
        self.assertNotIn("se compensan entre sí", motivos)

    def test_otra_empresa_no_ve_la_conciliacion(self):
        intruso = cliente(self.aux_a)
        self.assertEqual(intruso.get(f"{U}/bancos/{self.tdc}/conciliacion/").status_code, 404)


@ajustes
@HOY
class M07OrigenDelConsumoDeCaja(Nucleo, TestCase):
    """M07 · Por validar: el rótulo del origen sale del tipo de evento. El consumo DC-01 de caja chica muestra su fondo y sus
    vales (V-01 348.00 y V-02 350.00); la reposición M-0206, el fondeo y el traspaso siguen con su renglón del banco; el
    anticipo y las facturas, con su XML. Ni el contenido ni la huella de la propuesta cambian."""

    @classmethod
    def setUpTestData(cls):
        cls.consumo = dic_v4_hasta(cls, "libro.caja.proponer_consumo", despues=True)

    def setUp(self):
        cache.clear()
        self.aux, self.contador_c = cliente(self.aux_b), cliente(self.contador)

    def ficha(self, quien, prop):
        r = quien.get(f"{U}/bandeja/?p={prop.id}")
        self.assertEqual(r.status_code, 200)
        return r

    def prop(self, **filtro):
        with _ctx(self, "auxiliar", PER, self.b):
            return Propuesta.objects.exclude(estado="obsoleta").select_related("documento").get(**filtro)

    def test_dc01_muestra_el_fondo_y_los_vales_y_se_valida_igual(self):
        antes = self.prop(pk=self.consumo.pk)
        self.assertEqual((antes.referencia, antes.total, antes.estado), ("DC-01", Decimal("698.00"), "preparada"))
        r = self.ficha(self.contador_c, antes)
        h = r.content.decode()
        self.assertEqual(_texto(_bloque(h, "titulo_ficha")), "DC-01 · Caja chica · Consumo de vales V-01 y V-02 · asiento propuesto")
        self.assertNotIn("banco y layout", _bloque(h, "titulo_ficha"))
        self.assertNotIn('id="origen_banco"', h)
        caja_ = _bloque(h, "origen_caja")
        self.assertIn("CAJA-01", _texto(caja_))
        self.assertIn(f"#vales_", caja_)
        vales = _texto(_bloque(h, "vales_consumo"))
        for esperado in ("V-01 18/12/2026 Papelería CFDI P-881 348.00 por reponer", "V-02 19/12/2026 Comida del personal ! sin comprobante",
                         "Total de los vales 698.00"):
            self.assertIn(esperado, vales)
        self.assertIn("Vales V-01, V-02", _texto(caja_))                       # la evidencia registrada en la propuesta, tal cual
        # Lo que se ve no toca la propuesta: misma huella y mismo contenido; la decisión es la de siempre, una póliza.
        self.assertEqual((self.prop(pk=antes.pk).hash, self.prop(pk=antes.pk).contenido), (antes.hash, antes.contenido))
        self.assertEqual(oculto(r, "huella_vista"), antes.hash)
        envio = {"propuesta_id": oculto(r, "propuesta_id"), "huella_vista": oculto(r, "huella_vista")}
        self.assertEqual(self.contador_c.post(f"{U}/bandeja/validar/", envio).status_code, 302)
        self.contador_c.post(f"{U}/bandeja/validar/", envio)                     # el segundo clic no publica otra
        with _ctx(self, "contador", PER, self.b):
            pol = Propuesta.objects.get(pk=antes.pk).poliza
            self.assertEqual(Propuesta.objects.get(pk=antes.pk).estado, "validada")
            self.assertEqual(Poliza.objects.filter(concepto__contains="consumo DC-01").count(), 1)
            self.assertEqual(sum(l.haber for l in PolizaLinea.objects.filter(poliza=pol)), Decimal("698.00"))
        h = self.ficha(self.aux, antes).content.decode()                          # ya validada: el mismo rótulo, con su folio
        self.assertIn("Caja chica · Consumo de vales V-01 y V-02", _texto(_bloque(h, "titulo_ficha")))
        self.assertIn("✓ Validada", h)

    def test_la_reposicion_m0206_y_el_fondeo_conservan_su_renglon_del_banco(self):
        with _ctx(self, "contador", PER, self.b):
            p = Propuesta.objects.get(pk=self.consumo.pk)
            contabilizar(p.contenido, clave_idem=p.clave_idem, huella_vista=p.hash, rfc_ruta=MIC, periodo=PER)
        from libro import caja as svc_caja
        from libro.models import FondoCaja
        with _ctx(self, "auxiliar", PER, self.b):
            r = svc_caja.reponer(FondoCaja.objects.get(clave="CAJA-01"), MovimientoBancario.objects.get(mov_id="M-0206"), "Vales V-01 y V-02")
        h = self.ficha(self.aux, r.propuesta).content.decode()
        self.assertEqual(_texto(_bloque(h, "titulo_ficha")), "M-0206 · Origen (banco y layout) y asiento propuesto")
        banco = _texto(_bloque(h, "origen_banco"))
        self.assertIn("RETIRO REPOSICION CAJA", banco)
        self.assertIn("cargo 698.00", banco)
        self.assertNotIn('id="origen_caja"', h)
        for origen in ("M-0101", "TR-01"):                                       # fondeo y traspaso (M-0204), ya validados
            h = self.ficha(self.aux, self.prop(evento_origen=origen)).content.decode()
            self.assertEqual(_texto(_bloque(h, "titulo_ficha")), f"{origen} · Origen (banco y layout) y asiento propuesto")
            self.assertIn(f"/bancos/movimiento/", _bloque(h, "origen_banco"))
            self.assertNotIn('id="origen_caja"', h)

    def test_anticipo_y_factura_siguen_con_su_xml_y_lo_desconocido_es_neutral(self):
        for folio in ("AN-01", "A-105", "EG-01"):                                # anticipo, factura y aplicación del anticipo
            p = self.prop(referencia=folio)
            h = self.ficha(self.aux, p).content.decode()
            self.assertIn(f"{p.referencia} · Origen (XML) y asiento propuesto", _texto(_bloque(h, "titulo_ficha")))
            self.assertNotIn('id="origen_caja"', h)
        with _ctx(self, "contador", PER, self.b):                                 # un evento que la pantalla no conoce
            c = propuesta("diario", "2026-12-20", "Evento sin origen conocido", ("OTRO_EVENTO", "X-01", 1, "X-01"),
                          [linea("601-99-000", debe="10.00"), linea("101-01-000", haber="10.00")])
            x = Propuesta.objects.create(documento=None, evento_tipo="OTRO_EVENTO", evento_origen="X-01", version=1,
                                         clave_idem=clave_idempotente(MIC, "OTRO_EVENTO", "X-01", 1), hash=huella_propuesta(c), contenido=c,
                                         regla_version="prueba", referencia="X-01", fecha=date(2026, 12, 20), total=Decimal("10.00"),
                                         preparada_por="aux_b", nivel="N1", exposicion=Decimal("10.00"))
        h = self.ficha(self.aux, x).content.decode()
        self.assertEqual(_texto(_bloque(h, "titulo_ficha")), "X-01 · Origen y asiento propuesto")
        self.assertNotIn("banco y layout", _bloque(h, "titulo_ficha"))
        self.assertNotIn('id="origen_banco"', h)
        self.assertNotIn('id="origen_caja"', h)

    def test_la_evidencia_de_caja_no_sale_de_la_empresa(self):
        self.assertEqual(cliente(self.aux_a).get(f"{U}/bandeja/?p={self.consumo.id}").status_code, 404)
        self.assertEqual(cliente(self.fiscal).get(f"{U}/bandeja/?p={self.consumo.id}").status_code, 404)
        h = self.ficha(cliente(self.socio), self.consumo).content.decode()     # el socio consulta: ve el origen, no valida
        self.assertIn("Caja chica · Consumo de vales V-01 y V-02", h)
        self.assertRegex(h, r'id="btn_validar"\s+disabled')



@ajustes
class M08InicioSinAvisosDeFases(Nucleo, TestCase):
    """M08 · Inicio: ya no anuncia bancos, reportes y cierre como fases futuras; dice que los accesos son los de la función y
    cada acceso lleva a una pantalla que existe y que esa función puede abrir."""

    @classmethod
    def setUpTestData(cls):
        from .base import nucleo
        nucleo(cls)
        cls.dueno = usuario("dueno_sno")
        asignar(cls.dueno, cls.a, "dueno", cls.socio)
        cls.sin = usuario("sin_asignacion")

    def setUp(self):
        cache.clear()

    def test_cada_funcion_ve_la_nota_y_sus_accesos_llevan_a_destinos_reales(self):
        for u, rol in ((self.aux_a, "auxiliar"), (self.contador, "contador"), (self.fiscal, "fiscalista"), (self.socio, "socio")):
            c = cliente(u)
            r = c.get(f"/e/{SNO}/{PER}/")
            self.assertEqual(r.status_code, 200, rol)
            h = r.content.decode()
            self.assertNotIn("llegan en las fases siguientes", h)
            self.assertNotIn("Nota histórica", h)
            self.assertEqual(_texto(_bloque(h, "operacion_diaria")),
                             f"Operación diaria · Accesos según tu función. Arriba están los accesos de tu función ({rol}); el menú «Módulos» "
                             "lleva a todo lo de la empresa. Las acciones que tu función no permite no se ofrecen, y el servidor las niega "
                             "aunque se pidan directo.")
            self.assertEqual(h.count('id="operacion_diaria"'), 1)
            self.assertIn(f"Permisos de {rol}", h)                                    # lo demás del inicio sigue igual
            self.assertIn("Esta empresa no lleva sucursales", h)
            self.assertIn("Perfil fiscal", h)
            accesos = re.search(r'<section class="accesos">(.*?)</section>', h, re.S).group(1)
            destinos = re.findall(r'href="([^"]+)"', accesos)
            self.assertTrue(destinos, rol)
            for d in destinos:
                self.assertEqual(c.get(d.replace("&amp;", "&")).status_code, 200, f"{rol} → {d}")

    def test_el_dueno_va_a_su_portal_y_quien_no_esta_asignado_no_ve_la_empresa(self):
        r = cliente(self.dueno).get(f"/e/{SNO}/")
        self.assertEqual(r.status_code, 302)
        self.assertIn(f"/e/{SNO}/", r["Location"])
        self.assertTrue(r["Location"].endswith("/dueno/"))
        c = cliente(self.sin)
        self.assertEqual(c.get(f"/e/{SNO}/").status_code, 404)
        self.assertEqual(c.get(f"/e/{SNO}/{PER}/").status_code, 404)
        self.assertEqual(cliente(self.aux_a).get(f"/e/{MIC}/{PER}/").status_code, 404)      # otra empresa: igual que inexistente
