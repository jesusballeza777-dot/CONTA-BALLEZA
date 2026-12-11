"""F01V · Primera factura de punta a punta: XML → propuesta → validar sólo esa póliza → mayor y balanza → recarga sin efecto.

Cifras de aceptación del laboratorio MX-01 (biblia §15.2 y §16.3), al centavo.
"""
import html
import re
from datetime import date
from decimal import Decimal as D
from pathlib import Path

from django.conf import settings
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection, transaction
from django.db.utils import DatabaseError
from django.test import TestCase

from despacho.contexto import contexto_empresa
from libro import catalogo, consultas, preparacion, terceros
from libro.cfdi import ErrorCfdi, leer_cfdi
from libro.contabilidad import Rechazo, clave_idempotente, contabilizar, huella_propuesta, linea, propuesta
from libro.ingesta import registrar_cfdi
from libro.models import (Bitacora, DocumentoCartera, DocumentoFiscal, FuenteArchivo, Hallazgo, IngestaRechazo, Poliza, PolizaLinea, Propuesta,
                          Tercero)
from libro.periodos import cerrar_periodo
from libro.sintetico import NOMBRES, OPERADORA_SASB, SERVICIOS_REGIO, concepto, uuid_sintetico, v001, xml_cfdi

from .base import MIC, PER, SNO, Nucleo, ajustes, cliente, escenario, sql_dueno

A, B = f"/e/{SNO}/{PER}", f"/e/{MIC}/{PER}"
BANCO, CAPITAL, CLIENTE, VENTAS, VENTAS_0, VENTAS_EX, IVA_NC = ("102-01-001", "301-01-000", "105-01-001", "401-01-000", "401-04-000",
                                                               "401-07-000", "209-01-000")
FIXTURE = Path(settings.BASE_DIR) / "docs" / "anexos" / "casos" / "MX-01" / "V-001.xml"
EMISOR = (SNO, NOMBRES[SNO])


def oculto(r, nombre):
    return html.unescape(re.search(rf'name="{nombre}" value="([^"]*)"', r.content.decode()).group(1))


def venta(n, importe="10344.83", receptor=OPERADORA_SASB, fecha=None, metodo="PPD", conceptos=None, emisor=EMISOR):
    return xml_cfdi(uuid=uuid_sintetico(f"prueba/V-{n:03d}/{receptor[0]}"), emisor=emisor, receptor=receptor,
                    fecha=fecha or f"2026-12-{min(n + 1, 28):02d}T09:00:00", serie="V", folio=f"{n:03d}", metodo=metodo,
                    conceptos=conceptos or [concepto("Servicio de mantenimiento", importe)])


def mx01(obj):
    """Servicios Norte como en el laboratorio: catálogo, mapa aprobado, Operadora SASB en 105-01-001 y apertura de 30,000."""
    escenario(obj)
    for empresa in (obj.a, obj.b):
        with contexto_empresa(empresa, obj.contador, "contador", PER):
            catalogo.aplicar_plantilla("base")
            catalogo.aprobar_mapa()
    with contexto_empresa(obj.a, obj.contador, "contador", PER):
        obj.sasb_id = terceros.alta_tercero(rfc=OPERADORA_SASB[0], nombre="Operadora SASB", roles=("cliente",)).id
        p = propuesta("apertura", date(2026, 11, 30), "Apertura", ("APERTURA", PER, 1, "Apertura"),
                      [linea(BANCO, debe="30000.00"), linea(CAPITAL, haber="30000.00")], evidencia="Balanza inicial firmada")
        r = contabilizar(p, clave_idem=clave_idempotente(SNO, "APERTURA", PER, 1), huella_vista=huella_propuesta(p), rfc_ruta=SNO, periodo=PER)
        assert r.folio == "AP-00"


@ajustes
class PrimeraFactura(Nucleo, TestCase):
    @classmethod
    def setUpTestData(cls):
        mx01(cls)

    def setUp(self):
        cache.clear()
        self.aux, self.con, self.fis, self.soc = cliente(self.aux_a), cliente(self.contador), cliente(self.fiscal), cliente(self.socio)

    # ── utilerías ───────────────────────────────────────────────────────────────────────────────────
    def cargar(self, contenido, nombre="V-001.xml", c=None, base=A, seguir=True):
        return (c or self.aux).post(f"{base}/facturas/", {"archivo": SimpleUploadedFile(nombre, contenido, content_type="text/xml")},
                                    follow=seguir)

    def validar(self, ficha, c=None, base=A):
        return (c or self.aux).post(f"{base}/bandeja/validar/", {"propuesta_id": oculto(ficha, "propuesta_id"),
                                                                 "huella_vista": oculto(ficha, "huella_vista")})

    def saldos(self):
        """Clientes (105), Ventas (401) e IVA no cobrado (209) como los lee la balanza, y el número de pólizas."""
        with self.ctx():
            return (consultas.saldo("105-00-000"), -consultas.saldo("401-00-000"), -consultas.saldo("209-00-000"), Poliza.objects.count())

    def conteo(self):
        with self.ctx():
            return (DocumentoFiscal.objects.count(), Propuesta.objects.count(), Poliza.objects.count(), PolizaLinea.objects.count(),
                    DocumentoCartera.objects.count(), FuenteArchivo.objects.count())

    # ── F01V.1 · el fixture y la lectura del XML ────────────────────────────────────────────────────
    def test_fixture_v001_trae_las_cifras_del_caso(self):
        self.assertEqual(FIXTURE.read_bytes(), v001(), "El fixture se reproduce con el generador sintético")
        c = leer_cfdi(FIXTURE.read_bytes())
        self.assertEqual((c.subtotal, c.iva_trasladado, c.total), (D("10344.83"), D("1655.17"), D("12000.00")))
        self.assertEqual((c.version, c.tipo, c.metodo_pago, c.moneda, c.referencia), ("4.0", "I", "PPD", "MXN", "V-001"))
        self.assertEqual((c.emisor_rfc, c.receptor_rfc, c.receptor_nombre), (SNO, OPERADORA_SASB[0], "OPERADORA SASB"))
        self.assertEqual(c.fecha.isoformat(), "2026-12-02T10:15:00")
        self.assertEqual(c.conceptos[0]["traslados"][0]["tasa"], "0.160000")

    def test_xml_ilegible_dtd_version_y_sin_timbre_se_aislan_con_su_codigo(self):
        bomba = (b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "aaaa"><!ENTITY b "&a;&a;&a;">]>'
                 b'<cfdi:Comprobante xmlns:cfdi="http://www.sat.gob.mx/cfd/4" Version="4.0">&b;</cfdi:Comprobante>')
        v33 = v001().replace(b"http://www.sat.gob.mx/cfd/4", b"http://www.sat.gob.mx/cfd/3").replace(b'Version="4.0"', b'Version="3.3"')
        sin_timbre = re.sub(rb"<tfd:TimbreFiscalDigital[^>]*/>", b"", v001())
        float_raro = v001().replace(b'Total="12000.00"', b'Total="1.2e4"')
        for contenido, codigo in ((b"esto no es xml", "ING-XML"), (b"<a><b></a>", "ING-XML"), (b"<factura/>", "ING-XML"), (bomba, "ING-XML"),
                                  (v33, "ING-VERSION"), (sin_timbre, "ING-UUID"), (float_raro, "ING-DATO"),
                                  (v001().replace(b'Total="12000.00"', b'Total="12000.001"'), "ING-DATO")):
            with self.assertRaises(ErrorCfdi) as cm:
                leer_cfdi(contenido)
            self.assertEqual(cm.exception.codigo, codigo, cm.exception.mensaje)
        antes = self.conteo()
        r = self.cargar(b"<a><b></a>", "roto.xml")
        self.assertContains(r, "roto.xml: ING-XML · El archivo no es un XML legible.")
        self.assertEqual(self.conteo(), antes, "Un XML corrupto no deja documento, propuesta ni original")
        with self.ctx():
            self.assertEqual(IngestaRechazo.objects.get().codigo, "ING-XML")

    # ── Cifras de aceptación (laboratorio MX-01, biblia §15.2) ──────────────────────────────────────
    def test_antes_de_validar_clientes_y_ventas_en_cero(self):
        self.assertEqual(self.saldos(), (D("0.00"), D("0.00"), D("0.00"), 1))
        r = self.cargar(FIXTURE.read_bytes())
        self.assertContains(r, "V-001.xml: V-001 registrado · propuesta preparada.")
        self.assertEqual(r.redirect_chain[-1][0].split("?")[0], f"{A}/bandeja/")
        self.assertEqual(self.saldos(), (D("0.00"), D("0.00"), D("0.00"), 1), "Preparar no autoriza: la balanza no cambia")
        with self.ctx():
            d = DocumentoFiscal.objects.get()
            self.assertEqual((d.rol, d.tipo, d.referencia, d.total, d.iva_trasladado, d.metodo_pago, d.estado_sat),
                             ("emitido", "I", "V-001", D("12000.00"), D("1655.17"), "PPD", "vigente"))
            self.assertEqual(d.fecha_emision.isoformat(), "2026-12-02T10:15:00", "La hora se conserva como viene en el XML")
            self.assertEqual((d.fecha_economica, d.tercero_id), (date(2026, 12, 2), self.sasb_id))
            self.assertEqual(d.fuente.huella, __import__("hashlib").sha256(FIXTURE.read_bytes()).hexdigest())
            p = Propuesta.objects.get()
            self.assertEqual((p.estado, p.version, p.pendiente, p.referencia, p.total), ("preparada", 1, "", "V-001", D("12000.00")))
            self.assertEqual(p.clave_idem, f"{SNO}|PROVISION|{d.uuid}|1")
            self.assertEqual(p.hash, huella_propuesta(p.contenido), "La huella sobrevive el viaje a la base")
        # B-16: origen (XML) a la izquierda del asiento, efecto esperado y un solo botón.
        self.assertContains(r, "V-001 · Origen (XML) y asiento propuesto")
        self.assertContains(r, "Subtotal · IVA 16 % · total")
        self.assertContains(r, "10,344.83 · 1,655.17 · <b>12,000.00</b>")
        self.assertContains(r, "PPD · G03")
        self.assertContains(r, '<span class="mono">105-01-001</span> Clientes · Operadora SASB')
        self.assertContains(r, '<span class="mono">401-01-000</span> Ventas 16 %')
        self.assertContains(r, '<span class="mono">209-01-000</span> IVA trasladado no cobrado')
        self.assertContains(r, "Efecto esperado en balanza")
        self.assertContains(r, "Validar esta póliza")
        self.assertContains(r, "No existe «validar todas»")
        self.assertEqual(r.content.decode().count('id="btn_validar"'), 1)
        self.assertNotRegex(r.content.decode(), r'id="btn_validar"\s+disabled')

    def test_validar_solo_v001_deja_las_tres_cifras_y_dos_polizas(self):
        ficha = self.cargar(FIXTURE.read_bytes())
        r = self.validar(ficha)
        self.assertEqual(r.status_code, 302)
        self.assertEqual(self.saldos(), (D("12000.00"), D("10344.83"), D("1655.17"), 2))
        with self.ctx():
            p = Poliza.objects.get(tipo="diario")
            self.assertEqual((p.folio, p.fecha_economica, p.concepto, p.validado_por, p.validado_rol),
                             ("D-01", date(2026, 12, 2), "V-001 Operadora SASB (PPD)", "aux_a", "auxiliar"))
            self.assertEqual([(l.cuenta_id, l.debe, l.haber, l.documento) for l in p.lineas.all()],
                             [(CLIENTE, D("12000.00"), D("0.00"), "V-001"), (VENTAS, D("0.00"), D("10344.83"), None),
                              (IVA_NC, D("0.00"), D("1655.17"), None)])
            cargos, abonos = consultas.totales_diario(consultas.diario(PER))
            self.assertEqual((cargos, abonos), (D("42000.00"), D("42000.00")), "Total del diario de la demostración vertical")
            doc = DocumentoCartera.objects.get()
            fiscal = DocumentoFiscal.objects.get()
            self.assertEqual((doc.tipo, doc.folio, doc.total, doc.insoluto, doc.cuenta_id, doc.tercero_id, doc.uuid_cfdi),
                             ("CXC", "V-001", D("12000.00"), D("12000.00"), CLIENTE, self.sasb_id, fiscal.uuid))
            prop = Propuesta.objects.get()
            self.assertEqual((prop.estado, prop.poliza_id, prop.decidida_por), ("validada", p.id, "aux_a"))
            self.assertEqual(p.huella_propuesta, prop.hash)
            self.assertEqual(p.fuente_id, fiscal.fuente_id, "La póliza apunta al original inmutable")
            b = consultas.balanza(PER, 1)
            self.assertTrue(b.cuadra)
            self.assertEqual(consultas.verificar_saldos(), [])
            self.assertTrue(Bitacora.objects.filter(evento="CFDI_REGISTRADO").exists() and Bitacora.objects.filter(evento="PROPUESTA_LISTA").exists())
        pagina = self.aux.get(r["Location"])
        self.assertContains(pagina, "Póliza D-01 publicada: V-001. Sólo esa.")
        self.assertContains(pagina, "No hay facturas por validar.")
        # Paso 5 de §16.3: el auxiliar del cliente y la balanza traen las tres cifras.
        self.assertContains(self.aux.get(f"{A}/auxiliares/?cuenta={CLIENTE}"), "12,000.00")
        bal = self.aux.get(f"{A}/balanza/?nivel=1").content.decode()
        for cifra in ("12,000.00", "10,344.83", "1,655.17"):
            self.assertIn(cifra, bal)

    def test_segunda_carga_duplicado_cero_efectos(self):
        self.validar(self.cargar(FIXTURE.read_bytes()))
        antes, saldos = self.conteo(), self.saldos()
        r = self.cargar(FIXTURE.read_bytes())
        self.assertContains(r, "V-001.xml: V-001: duplicado, 0 efectos.")
        self.assertEqual(self.conteo(), antes)
        self.assertEqual(self.saldos(), saldos)
        self.assertEqual(saldos, (D("12000.00"), D("10344.83"), D("1655.17"), 2))
        # El mismo UUID en un archivo que no es idéntico tampoco tiene efecto, y se avisa.
        r = self.cargar(FIXTURE.read_bytes() + b"\n", "V-001 (copia).xml")
        self.assertContains(r, "duplicado, 0 efectos. El archivo no es idéntico al original registrado: se conserva el primero")
        # Auditoría: el segundo archivo se guarda como original (para poder compararlo) y se abre un hallazgo; nada contable cambia.
        self.assertEqual(self.conteo(), antes[:5] + (antes[5] + 1,))
        self.assertEqual(self.saldos(), saldos)
        with self.ctx():
            self.assertEqual(Bitacora.objects.filter(evento="CFDI_DUPLICADO").count(), 2)
            h = Hallazgo.objects.get(tipo="CFDI-DIFERENTE")
            self.assertEqual((h.severidad, h.documento.referencia, h.detalle["diferencias"]), ("baja", "V-001", {}))
        # El mismo archivo distinto otra vez no abre un segundo hallazgo.
        self.cargar(FIXTURE.read_bytes() + b"\n", "V-001 (copia).xml")
        with self.ctx():
            self.assertEqual(Hallazgo.objects.filter(tipo="CFDI-DIFERENTE").count(), 1)

    def test_recarga_antes_de_validar_no_duplica_la_propuesta(self):
        self.cargar(FIXTURE.read_bytes())
        antes = self.conteo()
        self.cargar(FIXTURE.read_bytes())
        self.assertEqual(self.conteo(), antes)
        self.assertEqual(antes[:3], (1, 1, 1))

    def test_regresion_mx01_primeras_diez_comprobaciones(self):
        """Las diez primeras comprobaciones del laboratorio MX-01, por la ruta real: XML → propuesta → contabilizar()."""
        self.assertEqual(self.saldos()[0], D("0.00"))                                         # 1 · antes: Clientes
        self.assertEqual(self.saldos()[1], D("0.00"))                                         # 2 · antes: ventas
        ficha = self.cargar(FIXTURE.read_bytes())
        self.assertEqual(self.validar(ficha).status_code, 302)
        clientes, ventas, iva, _ = self.saldos()
        self.assertEqual(clientes, D("12000.00"))                                             # 3
        self.assertEqual(ventas, D("10344.83"))                                               # 4
        self.assertEqual(iva, D("1655.17"))                                                   # 5
        n = self.saldos()[3]
        self.cargar(FIXTURE.read_bytes())
        self.assertEqual(self.saldos()[3] - n, 0)                                             # 6 · segunda carga: 0 pólizas nuevas
        with self.ctx():
            prop = Propuesta.objects.get()
            r = contabilizar(prop.contenido, clave_idem=prop.clave_idem, huella_vista=prop.hash, rfc_ruta=SNO, periodo=PER)
            self.assertEqual((r.folio, r.nuevo), ("D-01", False))                             # 7 · mismo folio
            with self.assertRaises(Rechazo) as cm:
                contabilizar(prop.contenido, clave_idem=clave_idempotente(SNO, "otra-clave"), huella_vista=prop.hash, rfc_ruta=SNO, periodo=PER)
            self.assertEqual((cm.exception.codigo, cm.exception.mensaje), ("C05", "V-001 ya tiene provisión: D-01."))      # 8
            mal = self.pol([linea(CLIENTE, debe="12000.00"), linea(VENTAS, haber="11999.99")])
            with self.assertRaises(Rechazo) as cm:
                self.val(mal)
            self.assertEqual((cm.exception.codigo, cm.exception.mensaje),
                             ("C07", "Cargos 12,000.00 ≠ abonos 11,999.99 (diferencia 0.01)."))                           # 9
        ficha2 = self.cargar(venta(2, fecha="2026-12-03T11:00:00"), "V-002.xml")
        r = self.aux.post(f"{A}/bandeja/validar/", {"propuesta_id": oculto(ficha2, "propuesta_id"), "huella_vista": "0" * 64})
        self.assertEqual(r.status_code, 422)
        self.assertContains(r, "C12 · La propuesta cambió desde que la viste. Recarga.", status_code=422)                  # 10
        self.assertEqual(self.saldos()[3], 2)

    # ── F01V.3 · una decisión, una póliza ───────────────────────────────────────────────────────────
    def test_h66_diez_propuestas_no_cambian_la_balanza_y_validar_una_la_cambia_por_una_poliza(self):
        with self.ctx():
            antes = [(r.codigo, r.inicial, r.debe, r.haber, r.final) for r in consultas.balanza(PER, 3).renglones]
        for n in range(1, 11):
            self.cargar(venta(n, importe=f"{1000 * n}.00"), f"V-{n:03d}.xml", seguir=False)
        with self.ctx():
            self.assertEqual(Propuesta.objects.filter(estado="preparada").count(), 10)
            self.assertEqual([(r.codigo, r.inicial, r.debe, r.haber, r.final) for r in consultas.balanza(PER, 3).renglones], antes)
            self.assertEqual(Poliza.objects.count(), 1)
            cuarta = Propuesta.objects.get(referencia="V-004")
        bandeja = self.aux.get(f"{A}/bandeja/")
        self.assertContains(bandeja, '<b id="n_pendientes">10</b> pendientes')
        self.assertEqual(bandeja.content.decode().count('id="btn_validar"'), 1, "Un solo botón: una póliza a la vez")
        r = self.validar(self.aux.get(f"{A}/bandeja/?p={cuarta.id}"))
        self.assertEqual(r.status_code, 302)
        with self.ctx():
            self.assertEqual(Poliza.objects.count(), 2)
            self.assertEqual(Propuesta.objects.filter(estado="validada").count(), 1)
            self.assertEqual(Propuesta.objects.filter(estado="preparada").count(), 9)
            self.assertEqual(consultas.saldo("105-00-000"), D("4640.00"))
            self.assertEqual(-consultas.saldo("401-00-000"), D("4000.00"))
            self.assertEqual(-consultas.saldo("209-00-000"), D("640.00"))
        self.assertContains(self.aux.get(r["Location"]), '<b id="n_pendientes">9</b> pendientes')

    def test_no_existe_validar_todas(self):
        for n in (1, 2, 3):
            self.cargar(venta(n), f"V-{n:03d}.xml", seguir=False)
        with self.ctx():
            ids = list(Propuesta.objects.values_list("id", flat=True))
            vista = Propuesta.objects.get(referencia="V-002")
        for ruta in ("bandeja/validar-todas/", "bandeja/validar/todas/", "polizas/validar-todas/"):
            self.assertEqual(self.aux.post(f"{A}/{ruta}", {"propuesta_id": ids}).status_code, 404)
        # Aunque el navegador mande varias, se valida UNA: la de la ficha.
        r = self.aux.post(f"{A}/bandeja/validar/", {"propuesta_id": [vista.id], "ids": ids, "todas": "1", "huella_vista": vista.hash})
        self.assertEqual(r.status_code, 302)
        with self.ctx():
            self.assertEqual(Poliza.objects.filter(tipo="diario").count(), 1)
            self.assertEqual(list(Propuesta.objects.filter(estado="validada").values_list("referencia", flat=True)), ["V-002"])

    def test_doble_clic_no_crea_dos_folios(self):
        ficha = self.cargar(FIXTURE.read_bytes())
        r1, r2 = self.validar(ficha), self.validar(ficha)
        self.assertEqual((r1.status_code, r2.status_code), (302, 302))
        self.assertContains(self.aux.get(r2["Location"]), "D-01: V-001 ya estaba publicada; 0 efectos.")
        self.assertEqual(self.saldos(), (D("12000.00"), D("10344.83"), D("1655.17"), 2))

    # ── F01V.4 · C12 cuando el origen cambió; C05; C03 ──────────────────────────────────────────────
    def test_c12_la_propuesta_cambio_despues_de_verla(self):
        ficha = self.cargar(FIXTURE.read_bytes())
        with self.ctx(rol="contador"):
            f = preparacion.definir_funcion("venta.tasa.0.160000", "401-04-000", "Criterio del contador (prueba)")
            self.assertEqual(f.version, 2)
            v1, v2 = Propuesta.objects.order_by("version")
            self.assertEqual((v1.estado, v2.estado, v2.version), ("obsoleta", "preparada", 2))
            self.assertNotEqual(v1.hash, v2.hash)
        r = self.validar(ficha)                                      # la persona sigue viendo la v1
        self.assertEqual(r.status_code, 422)
        self.assertContains(r, "C12 · La propuesta v2 difiere de la que viste (v1). Recarga.", status_code=422)
        self.assertContains(r, "No se escribió nada.", status_code=422)
        self.assertEqual(self.saldos(), (D("0.00"), D("0.00"), D("0.00"), 1))
        # Al abrir la ficha vieja se muestra la vigente; revisada de nuevo, se valida.
        vieja = self.aux.get(f"{A}/bandeja/?p={v1.id}", follow=True)
        self.assertContains(vieja, "se preparó de nuevo (v2)")
        self.assertContains(vieja, '<span class="mono">401-04-000</span> Ventas 0 %')
        self.assertEqual(self.validar(vieja).status_code, 302)
        with self.ctx():
            self.assertEqual(-consultas.saldo("401-04-000"), D("10344.83"))
            self.assertEqual(Propuesta.objects.get(version=2).estado, "validada")
            self.assertEqual(Propuesta.objects.get(version=1).estado, "obsoleta")

    def test_c05_evento_ya_contabilizado_y_c03_periodo_cerrado(self):
        ficha = self.cargar(FIXTURE.read_bytes())
        ficha2 = self.cargar(venta(2, fecha="2026-12-03T11:00:00"), "V-002.xml")
        self.validar(ficha)
        with self.ctx():
            prop = Propuesta.objects.get(referencia="V-001")
            with self.assertRaises(Rechazo) as cm:
                contabilizar(prop.contenido, clave_idem=f"{SNO}|PROVISION|otra|1", huella_vista=prop.hash, rfc_ruta=SNO, periodo=PER)
            self.assertEqual(cm.exception.mensaje, "V-001 ya tiene provisión: D-01.")
        with self.ctx(rol="contador"):
            cerrar_periodo(PER, "Cierre de prueba")
        r = self.validar(ficha2)
        self.assertEqual(r.status_code, 422)
        self.assertContains(r, "C03 · Diciembre 2026 está cerrado. Solicita reapertura.", status_code=422)
        with self.ctx():
            p2 = Propuesta.objects.get(referencia="V-002")
            self.assertEqual((p2.estado, p2.error), ("preparada", "C03 · Diciembre 2026 está cerrado. Solicita reapertura."))
        self.assertRegex(self.aux.get(f"{A}/bandeja/").content.decode(), r'id="btn_validar"\s+disabled')

    # ── F01V.1 · control de RFC ─────────────────────────────────────────────────────────────────────
    def test_ing_rfc_xml_ajeno_se_aisla_sin_propuesta(self):
        ajeno = venta(88, emisor=(MIC, NOMBRES[MIC]), receptor=SERVICIOS_REGIO)
        antes = self.conteo()
        r = self.cargar(ajeno, "C-088.xml")
        self.assertContains(r, f"C-088.xml: ING-RFC · El XML (UUID …{str(uuid_sintetico('prueba/V-088/' + SERVICIOS_REGIO[0]))[-4:].upper()}) "
                               f"no es de {SNO} ni para {SNO}: no pertenece a esta empresa.")
        self.assertNotContains(r, SERVICIOS_REGIO[0])          # auditoría: ni el RFC ni el folio ajenos quedan en este expediente
        self.assertEqual(self.conteo(), antes, "Ni documento, ni propuesta, ni póliza, ni original en el almacén de la empresa")
        with self.ctx():
            x = IngestaRechazo.objects.get()
            self.assertEqual((x.codigo, x.nombre), ("ING-RFC", "C-088.xml"))
            self.assertTrue(Bitacora.objects.filter(evento="CFDI_AISLADO").exists())
        b = self.aux.get(f"{A}/bandeja/")
        self.assertContains(b, "✕ RFC ajeno")
        self.assertContains(b, "C-088.xml")

    def test_la_factura_de_una_empresa_no_aparece_en_la_otra(self):
        self.cargar(FIXTURE.read_bytes())
        with self.ctx(self.b):
            self.assertEqual((DocumentoFiscal.objects.count(), Propuesta.objects.count()), (0, 0))
        otro = cliente(self.aux_b)
        self.assertNotContains(otro.get(f"{B}/facturas/"), "V-001")
        self.assertContains(otro.get(f"{B}/facturas/"), "Sin datos:")
        with self.ctx():
            pid = Propuesta.objects.get().id
        self.assertEqual(otro.get(f"{B}/bandeja/?p={pid}").status_code, 404)
        self.assertEqual(otro.post(f"{B}/bandeja/validar/", {"propuesta_id": pid, "huella_vista": "x"}).status_code, 400)
        # El mismo XML cargado en la otra empresa es ajeno a ella.
        self.assertContains(self.cargar(FIXTURE.read_bytes(), c=otro, base=B), "ING-RFC")

    def test_recibido_se_registra_con_su_borrador_y_dice_que_le_falta(self):
        compra = xml_cfdi(uuid=uuid_sintetico("prueba/G-001"), emisor=SERVICIOS_REGIO, receptor=EMISOR, fecha="2026-12-03T12:00:00",
                          serie="G", folio="001", conceptos=[concepto("Servicio de limpieza", "5000.00")])
        r = self.cargar(compra, "G-001.xml")
        self.assertContains(r, "G-001.xml: G-001 registrado · propuesta preparada.")
        self.assertContains(r, "G-001 · Origen (XML) y asiento propuesto")
        self.assertContains(r, "Confirmar a SERVICIOS REGIO como proveedor · subcuenta 201-01-001")
        with self.ctx():
            d = DocumentoFiscal.objects.get()
            self.assertEqual((d.rol, d.total, d.tercero.rfc, d.tercero.estado), ("recibido", D("5800.00"), SERVICIOS_REGIO[0], "propuesto"))
            # F03: la compra tiene su borrador. Sin criterios ni historial queda «por clasificar»; no mueve saldos.
            p = Propuesta.objects.get()
            self.assertEqual((p.nivel, p.estado, p.exposicion), ("N6", "preparada", D("5800.00")))
            self.assertIn("Confirma a SERVICIOS REGIO (SRE170605KL9) como proveedor para asignarle su subcuenta.", p.pendiente)
            self.assertIn("Por clasificar: concepto 1 (clave 80101500, 5,000.00). Elige la cuenta con Editar (Alt+E).", p.pendiente)
            self.assertFalse(Poliza.objects.filter(tipo="diario").exists())

    # ── M03 · tercero nuevo: se propone y se confirma con un clic ───────────────────────────────────
    def test_rfc_nuevo_se_propone_y_al_confirmarlo_la_propuesta_queda_lista(self):
        nuevo = ("TEC2103087Q2", "TECNOLOGIA REGIA")
        ficha = self.cargar(venta(7, importe="2000.00", receptor=nuevo), "V-007.xml")
        with self.ctx():
            t = Tercero.objects.get(rfc=nuevo[0])
            self.assertEqual((t.estado, t.roles.count()), ("propuesto", 0))
            p = Propuesta.objects.get()
            self.assertIn("Confirma a TECNOLOGIA REGIA (TEC2103087Q2) como cliente", p.pendiente)
        self.assertContains(ficha, "Requiere dato.")
        self.assertContains(ficha, "✕ cuenta por definir")
        self.assertContains(ficha, "Confirmar a TECNOLOGIA REGIA como cliente · subcuenta 105-01-002")
        self.assertRegex(ficha.content.decode(), r'id="btn_validar"\s+disabled')
        r = self.validar(ficha)                                       # aunque se fuerce el envío, el servicio lo rechaza
        self.assertEqual(r.status_code, 422)
        self.assertContains(r, "C12 · A la propuesta de V-007 le falta: Confirma a TECNOLOGIA REGIA (TEC2103087Q2) como cliente", status_code=422)   # F03: dice qué falta
        self.assertEqual(self.saldos()[3], 1)
        r = self.aux.post(f"{A}/bandeja/confirmar-tercero/", {"propuesta_id": p.id}, follow=True)
        self.assertContains(r, "TECNOLOGIA REGIA confirmado como cliente con la subcuenta 105-01-002.")
        self.assertNotContains(r, "Requiere dato.")
        with self.ctx():
            self.assertEqual(Tercero.objects.get(rfc=nuevo[0]).estado, "activo")
            self.assertEqual(list(Propuesta.objects.order_by("version").values_list("version", "estado")), [(1, "obsoleta"), (2, "preparada")])
        self.assertEqual(self.validar(r).status_code, 302)
        with self.ctx():
            self.assertEqual(consultas.saldo("105-01-002"), D("2320.00"))

    # ── La regla: ventas por tasa, misma regla para PUE (DEC-38) ────────────────────────────────────
    def test_ventas_por_tasa_y_pue_con_iva_en_209(self):
        mixta = venta(20, metodo="PUE", conceptos=[concepto("Servicio gravado", "1000.00"), concepto("Libros", "500.00", tasa="0.000000"),
                                                   concepto("Enseñanza", "250.00", tasa="exento")])
        ficha = self.cargar(mixta, "V-020.xml")
        self.assertContains(ficha, "IVA 16 %")
        self.assertContains(ficha, "IVA 0 %")
        self.assertContains(ficha, "IVA exento")
        self.assertEqual(self.validar(ficha).status_code, 302)
        with self.ctx():
            p = Poliza.objects.get(tipo="diario")
            self.assertEqual(p.concepto, "V-020 Operadora SASB (PUE)")
            self.assertEqual(sorted((l.cuenta_id, l.debe, l.haber) for l in p.lineas.all()),
                             [(CLIENTE, D("1910.00"), D("0.00")), (IVA_NC, D("0.00"), D("160.00")), (VENTAS, D("0.00"), D("1000.00")),
                              (VENTAS_0, D("0.00"), D("500.00")), (VENTAS_EX, D("0.00"), D("250.00"))])
            self.assertEqual(consultas.saldo("208-01-000"), D("0.00"), "PUE: el IVA no pasa a «cobrado» hasta ligar el banco")

    def test_sin_cuenta_de_funcion_queda_por_clasificar(self):
        frontera = venta(30, conceptos=[concepto("Servicio en región fronteriza", "1000.00", tasa="0.080000")])
        ficha = self.cargar(frontera, "V-030.xml")
        self.assertContains(ficha, "Por clasificar: no hay cuenta de función para «Ventas con IVA 8 %» (venta.tasa.0.080000). La define el contador.")
        self.assertRegex(ficha.content.decode(), r'id="btn_validar"\s+disabled')
        with self.ctx(rol="auxiliar"):
            with self.assertRaises(catalogo.ErrorCatalogo) as cm:
                preparacion.definir_funcion("venta.tasa.0.080000", VENTAS, "intento del auxiliar")
            self.assertEqual(cm.exception.codigo, "CAT-7")
        with self.ctx(rol="contador"):
            preparacion.definir_funcion("venta.tasa.0.080000", VENTAS, "Criterio del contador (prueba)")
            p = Propuesta.objects.get(estado="preparada")
            self.assertEqual((p.version, p.pendiente), (2, ""))
            self.assertIn("venta.tasa.0.080000 v1", p.regla_version)

    def test_comprobante_en_dolares_y_con_retenciones_quedan_pendientes(self):
        usd = xml_cfdi(uuid=uuid_sintetico("prueba/V-040"), emisor=EMISOR, receptor=OPERADORA_SASB, fecha="2026-12-04T09:00:00", serie="V",
                       folio="040", moneda="USD", tipo_cambio="20.150000", conceptos=[concepto("Consultoría", "1000.00")])
        ret = venta(41, conceptos=[concepto("Flete", "1000.00", ret_iva="40.00")])
        # F04FX · un CFDI en dólares se reconoce al tipo contable registrado para su fecha (RQ-35), no al que trae el XML: sin él, espera (C08).
        r = self.cargar(usd, "V-040.xml")
        self.assertContains(r, "Pendiente: falta tipo de cambio de USD del 04/12/2026: el contador lo registra con su fuente y sus fechas (C08).")
        self.assertContains(r, "como cliente para asignarle su subcuenta")              # y el cliente aún no tiene subcuenta en dólares
        # F03: lo que retiene el cliente va a su cuenta de función; mientras el contador no la defina, la propuesta lo dice.
        self.assertContains(self.cargar(ret, "V-041.xml"),
                            "Por clasificar: no hay cuenta de función para «IVA que retienen los clientes» (venta.iva_retenido). La define el contador.")
        with self.ctx():
            self.assertEqual(Propuesta.objects.exclude(pendiente="").count(), 2)
            self.assertEqual(DocumentoFiscal.objects.get(referencia="V-041").iva_retenido, D("40.00"))

    # ── Permisos ────────────────────────────────────────────────────────────────────────────────────
    def test_fiscalista_y_socio_consultan_pero_no_cargan_ni_validan(self):
        ficha = self.cargar(FIXTURE.read_bytes())
        for c in (self.fis, self.soc):
            self.assertEqual(self.cargar(venta(2), "V-002.xml", c=c, seguir=False).status_code, 403)
            b = c.get(f"{A}/bandeja/")
            self.assertContains(b, "V-001 · Origen (XML) y asiento propuesto")
            self.assertRegex(b.content.decode(), r'id="btn_validar"\s+disabled')
            self.assertContains(b, "Tu función consulta; valida el auxiliar o el contador.")
            self.assertEqual(self.validar(ficha, c=c).status_code, 403)
            self.assertNotContains(c.get(f"{A}/facturas/"), 'id="carga"')
        self.assertEqual(self.conteo()[:3], (1, 1, 1))

    # ── Barreras de la base ─────────────────────────────────────────────────────────────────────────
    def test_la_base_protege_documentos_y_propuestas(self):
        self.cargar(FIXTURE.read_bytes())
        for sql in ("UPDATE @.documento_fiscal SET total = 1", "DELETE FROM @.documento_fiscal", "DELETE FROM @.propuesta",
                    "UPDATE @.propuesta SET contenido = '{}'::jsonb", "UPDATE @.propuesta SET hash = repeat('0', 64)",
                    "UPDATE @.propuesta SET estado = 'validada', poliza_id = (SELECT min(id) FROM @.poliza)",
                    "UPDATE @.propuesta SET estado = 'validada'", "DELETE FROM @.cuenta_funcion",
                    "UPDATE @.cuenta_funcion SET cuenta = '401-00-000', version = version + 1 WHERE funcion = 'venta.exento'",
                    "INSERT INTO @.propuesta (evento_tipo, evento_origen, version, clave_idem, hash, contenido, regla_version, referencia, "
                    "fecha, total, preparada_por) SELECT evento_tipo, evento_origen, 2, clave_idem, hash, contenido, regla_version, referencia, "
                    "fecha, total, 'x' FROM @.propuesta"):
            with self.assertRaises(DatabaseError, msg=sql):
                with transaction.atomic():
                    sql_dueno(self.a, sql)
        # El rol web no publica ni marca validada una propuesta por su cuenta.
        with self.ctx():
            for sql in ("INSERT INTO poliza (clave_idem, tipo, folio, fecha_economica, concepto, validado_por) VALUES ('x','diario','D-99','2026-12-02','x','x')",
                        "UPDATE propuesta SET estado = 'validada', poliza_id = 1"):
                with self.assertRaises(DatabaseError, msg=sql):
                    with transaction.atomic():
                        with connection.cursor() as c:
                            c.execute(sql)
            self.assertEqual(Propuesta.objects.get().estado, "preparada")

    def test_cuentas_de_funcion_en_pantalla_las_define_el_contador(self):
        r = self.con.get(f"{A}/cuentas/")
        self.assertContains(r, "Cuentas de función · preparación automática de propuestas (15)")
        self.assertContains(r, "Ventas con IVA 16 %")
        self.assertContains(r, '<span class="mono">209-01-000</span> IVA trasladado no cobrado')
        self.cargar(FIXTURE.read_bytes())
        r = self.con.post(f"{A}/cuentas/", {"accion": "funcion", "funcion": "venta.tasa.0.160000", "cuenta": "401-04", "fuente": "Criterio del contador"},
                          follow=True)
        self.assertContains(r, "Ventas con IVA 16 %: 401-04-000 (v2). Las propuestas sin validar se prepararon de nuevo.")
        r = self.con.post(f"{A}/cuentas/", {"accion": "funcion", "funcion": "venta.exento", "cuenta": "401", "fuente": "x"}, follow=True)
        self.assertContains(r, "CAT-2 · La cuenta 401-00-000 no existe, es acumulativa o está inactiva.")
        self.assertEqual(self.aux.post(f"{A}/cuentas/", {"accion": "funcion", "funcion": "venta.exento", "cuenta": VENTAS, "fuente": "x"},
                                       follow=True).status_code, 200)
        with self.ctx():
            from libro.models import CuentaFuncion
            self.assertEqual(CuentaFuncion.objects.get(funcion="venta.exento").cuenta_id, VENTAS_EX, "El auxiliar no cambia cuentas de función")
            self.assertEqual(Propuesta.objects.get(estado="preparada").version, 2)
            self.assertTrue(Bitacora.objects.filter(evento="FUNCION_DEFINIDA").exists())
        # Una empresa sin plantilla (catálogo importado) las toma de la plantilla sólo si sus cuentas existen.
        self.assertContains(self.aux.get(f"{A}/buscar/?q=V-001"), "OPERADORA SASB")

    def test_documento_de_otro_periodo_se_valida_desde_el_suyo(self):
        with self.ctx():
            from libro.models import Periodo
            self.assertTrue(Periodo.objects.filter(anio_mes="2026-11").exists())
        nov = venta(50, fecha="2026-11-20T10:00:00")
        r = self.cargar(nov, "V-050.xml")
        self.assertEqual(r.redirect_chain[-1][0].split("?")[0], f"/e/{SNO}/2026-11/bandeja/")
        with self.ctx():
            pid = Propuesta.objects.get().id
        desde_dic = self.aux.get(f"{A}/bandeja/?p={pid}")
        self.assertContains(desde_dic, "se valida desde su periodo (C04)")
        r = self.validar(desde_dic)
        self.assertEqual(r.status_code, 422)
        self.assertContains(r, "C04 · La fecha 20/11 no pertenece a diciembre.", status_code=422)
        self.assertEqual(self.validar(self.aux.get(f"/e/{SNO}/2026-11/bandeja/?p={pid}"), base=f"/e/{SNO}/2026-11").status_code, 302)
