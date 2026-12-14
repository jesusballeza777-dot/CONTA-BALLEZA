"""Auditoría F13–F16 · pruebas de regresión de lo que la auditoría encontró y se corrigió.

Cada clase reutiliza el escenario de la fase que corrige (MX-01, Dic V4, el buzón de F13) y sólo corre sus pruebas nuevas.
Los identificadores (C1, C2, C3, C6, F2, F3, F4, F7b, R1, R2, R3, R4, R5, R7, R8, R9, R10, R12, S1–S8) son los del informe de la
auditoría en `docs/fases/ESTADO.md` (sección «Auditoría F13–F16»).
"""
import io
import zipfile
from datetime import date, datetime
from decimal import Decimal as D
from pathlib import Path
from unittest import mock

from django.test import TestCase, override_settings
from django.utils import timezone

from despacho.models import BitacoraDespacho
from libro import borradores, buzon, buzon_carpeta, buzon_correo, mapeos
from libro.models import Bitacora, BorradorMensaje, FuenteArchivo, Insumo
from libro.sintetico import concepto, uuid_sintetico

from . import test_f13 as f13
from . import test_f14 as f14
from . import test_f15 as f15
from .base import PER, Nucleo, cliente, nucleo
from .test_cartera import _ctx


def solo_propias(cls):
    """La subclase reutiliza el escenario y los ayudantes de su clase base, pero no vuelve a correr sus pruebas."""
    for base in cls.__mro__[1:]:
        for nombre in vars(base):
            if nombre.startswith("test") and nombre not in vars(cls):
                setattr(cls, nombre, None)
    return cls


def _zip(**miembros):
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        for nombre, contenido in miembros.items():
            z.writestr(nombre.replace("__", "."), contenido)
    return b.getvalue()


# ══════════════════════════════════════════════════════════════════════════════ Ligas de comprobantes (C1, C2, C3)
@solo_propias
class LigasAuditoria(f15.ComprobantesLigados):

    def provision(self, doc):
        from libro.models import Propuesta
        with _ctx(self):
            return Propuesta.objects.filter(documento=doc, evento_tipo="PROVISION").exclude(estado__in=("obsoleta", "detenida")).get()

    def test_c2_el_cfdi_del_banco_que_no_cuadra_espera_su_liga_o_la_decision_del_contador(self):
        from libro import ligas_cfdi
        from libro.contabilidad import Rechazo, contabilizar
        self.rfc_banco()
        self.registra("banco-mal", f15._cfdi_banco("BC-1202", [concepto("Comisión por manejo de cuenta", "101.72", iva="14.28",
                                                                       clave="84121500")]))
        doc = self.doc("BC-1202")
        p = self.provision(doc)
        self.assertIn("CFDI del banco", p.pendiente, "sin liga no se valida a ciegas: el gasto estaría dos veces")
        with _ctx(self, "contador"):
            with self.assertRaises(Rechazo) as cm:
                contabilizar(p.contenido, clave_idem=p.clave_idem, huella_vista=p.hash, rfc_ruta=self.a.rfc, periodo=PER)
            self.assertEqual(cm.exception.codigo, "C12")
            self.assertEqual([d.id for d in ligas_cfdi.bancos_sin_ligar()], [doc.id])
        url = f"/e/{self.a.rfc}/{PER}/bancos/"
        with _ctx(self):
            cb = f15.bancos.CuentaBancaria.objects.get(cuenta_id="102-01-001")
        pantalla = cliente(self.contador).get(f"{url}{cb.id}/").content.decode()
        self.assertIn('id="cfdi_banco_sin_ligar"', pantalla)
        self.assertIn(f'id="aparte_{doc.id}"', pantalla)
        # El auxiliar no decide; el motivo es obligatorio; la decisión es una sola.
        with _ctx(self), self.assertRaises(ligas_cfdi.ErrorLiga) as cm:
            ligas_cfdi.provisionar_aparte(doc.id, "Servicio de custodia de valores")
        self.assertEqual(cm.exception.codigo, "LIG-PERMISO")
        with _ctx(self, "contador"), self.assertRaises(ligas_cfdi.ErrorLiga) as cm:
            ligas_cfdi.provisionar_aparte(doc.id, "corto")
        self.assertEqual(cm.exception.codigo, "LIG-MOTIVO")
        r = cliente(self.contador).post(f"{url}ligas/", {"accion": "aparte", "documento": doc.id, "volver": cb.id,
                                                         "motivo": "Servicio de custodia de valores, no son las comisiones"})
        self.assertEqual(r.status_code, 302)
        nueva = self.provision(doc)
        self.assertNotIn("CFDI del banco", nueva.pendiente)
        self.assertGreater(nueva.version, p.version)
        with _ctx(self, "contador"):
            self.assertTrue(Bitacora.objects.filter(evento="CFDI_BANCO_APARTE", detalle__documento=doc.id).exists())
            with self.assertRaises(ligas_cfdi.ErrorLiga) as cm:
                ligas_cfdi.provisionar_aparte(doc.id, "Otra vez la misma decisión")
            self.assertEqual(cm.exception.codigo, "LIG-ESTADO")
        self.assertNotIn('id="cfdi_banco_sin_ligar"', cliente(self.contador).get(f"{url}{cb.id}/").content.decode())

    def test_c2_anotar_el_rfc_del_banco_despues_detiene_lo_que_ya_estaba_preparado(self):
        self.registra("banco-mal", f15._cfdi_banco("BC-1203", [concepto("Comisión por manejo de cuenta", "101.72", iva="14.28",
                                                                       clave="84121500")]))
        doc = self.doc("BC-1203")
        self.assertNotIn("CFDI del banco", self.provision(doc).pendiente, "sin RFC anotado no se sabe que es del banco")
        self.rfc_banco()
        self.assertIn("CFDI del banco", self.provision(doc).pendiente)

    def test_c2_un_id_que_no_es_numero_es_404_no_500(self):
        r = cliente(self.contador).post(f"/e/{self.a.rfc}/{PER}/bancos/ligas/", {"accion": "rfc_banco", "cuenta_bancaria": "abc",
                                                                                  "rfc": "BBA830831LJ2"})
        self.assertEqual(r.status_code, 404)
        r = cliente(self.contador).post(f"/e/{self.a.rfc}/{PER}/bancos/ligas/", {"accion": "aparte", "documento": "1 OR 1=1",
                                                                                  "motivo": "Prueba de identificador"})
        self.assertEqual(r.status_code, 404)

    def test_c3_el_vale_con_otro_iva_no_ampara_ese_cfdi(self):
        self.registra("vale-iva", f15._cfdi_vale("PM-31", "200.00"))
        d = self.doc("PM-31")
        v = self.vale("VC-31", "232.00", "16.00", uuid=str(d.uuid))
        self.assertIsNone(v.liga, "IVA 16.00 en el vale, 32.00 en el CFDI: no es el mismo gasto")
        self.assertEqual([t for t, _ in self.vivas(d)], ["PROVISION"])

    def test_c3_un_uuid_no_ampara_dos_vales(self):
        from libro.bancos import ErrorBanco
        u = uuid_sintetico("f15/PM-32")
        self.vale("VC-32", "116.00", "16.00", uuid=str(u))
        with self.assertRaises(ErrorBanco) as cm:
            self.vale("VC-33", "116.00", "16.00", uuid=str(u))
        self.assertEqual(cm.exception.codigo, "CAJ-DATOS")

    def test_r3_lo_comprobado_fuera_del_candado_se_comprueba_otra_vez_dentro(self):
        """Dos «Ligar» a la vez: el segundo pasó la comprobación de afuera antes de que el primero terminara. Dentro del candado
        del CFDI se ve que ya ampara otro gasto y no se liga dos veces."""
        from libro import ligas_cfdi
        from libro.models import ComprobanteLigado
        self.registra("vale-r3", f15._cfdi_vale("PM-36", "100.00"))
        d = self.doc("PM-36")
        self.vale("VC-36", "116.00", "16.00", uuid=str(d.uuid))
        otro = self.vale("VC-37", "116.00", "16.00")
        with _ctx(self):
            self.assertEqual(ComprobanteLigado.objects.filter(documento_fiscal=d, estado="vigente").count(), 1)
            with self.assertRaises(ligas_cfdi.ErrorLiga) as cm:
                ligas_cfdi._crear(d, [("vale", None, otro, D("116.00"), D("16.00"))], ligas_cfdi._periodo(otro.fecha), "uuid", False)
            self.assertEqual(cm.exception.codigo, "LIG-CARRERA")
            self.assertEqual(ComprobanteLigado.objects.filter(documento_fiscal=d, estado="vigente").count(), 1)

    def test_c1_el_vale_no_deducible_con_rfc_se_liga_cuando_llega_su_cfdi(self):
        v = self.vale("VC-34", "116.00", "16.00", rfc_emisor=f15.PAPELERIA_SINT[0])
        self.assertTrue(v.no_deducible, "sin comprobante nace no deducible (DEC-34)")
        self.registra("vale-tarde", f15._cfdi_vale("PM-34", "100.00"))
        d = self.doc("PM-34")
        self.assertEqual(self.vivas(d), [], "su gasto ya está en el vale: el CFDI no se provisiona otra vez")

    def test_f2_un_ticket_una_nota_o_una_remision_no_son_comprobante(self):
        from libro.caja import _sin_comprobante
        for texto in ("Ticket OXXO", "TICKET", "Nota de venta 123", "Remisión 55", "sin fact.", "Pendiente", "No aplica"):
            self.assertTrue(_sin_comprobante(texto), texto)
        v = self.vale("VC-35", "580.00", "80.00", comprobante="Ticket OXXO")
        self.assertEqual((v.motivo, v.iva, v.no_deducible), ("sin comprobante fiscal", D("0.00"), D("580.00")),
                         "art. 5 fr. II LIVA: sin CFDI no hay IVA acreditable")

    def test_f7b_la_diot_cuadra_con_d08_no_acreditable(self):
        from libro import diot
        from .test_fiscal import firma, firmar_todo, propone
        firmar_todo(self)
        firma(self, propone(self, "comisiones.iva_sin_cfdi", "2"))
        with _ctx(self, "fiscalista"):
            d = diot.preparar(PER)
        self.assertTrue(d["cuadra"], d["cuadre"])


@solo_propias
class CombinadaAuditoria(f15.PueCombinada):
    def test_c6_lo_que_ya_esta_en_libros_por_la_combinada_no_se_liga_otra_vez(self):
        from libro import ligas_cfdi
        from libro.models import DocumentoFiscal, Propuesta
        self.registra(*self.cfdis())
        self.banco()
        self.layout()
        self.decide(self.viva("MB-32"), "contador")
        with _ctx(self):
            doc = DocumentoFiscal.objects.get(uuid=uuid_sintetico("f15/G-101"))
            self.assertFalse(Propuesta.objects.filter(documento=doc, evento_tipo="PROVISION", estado="validada").exists(),
                             "la combinada no deja una provisión validada")
            self.assertTrue(ligas_cfdi._provision_publicada(doc), "pero el CFDI ya está en libros por su documento de cartera")


@solo_propias
class PapelesAuditoria(f15.PapelesDeTrabajo):
    def test_r5_un_corte_al_escribir_no_deja_un_zip_a_medias(self):
        import shutil
        import tempfile
        from libro import papeles
        from libro.models import ExpedientePapeles
        raiz = tempfile.mkdtemp(prefix="papeles_")
        self.addCleanup(shutil.rmtree, raiz, True)
        with override_settings(RESPALDOS_DIR=raiz):
            with mock.patch("libro.papeles.os.replace", side_effect=OSError("disco lleno")), _ctx(self, "contador", PER, self.b):
                e, _ = papeles.solicitar(PER)
            with _ctx(self, "contador", PER, self.b):
                e = ExpedientePapeles.objects.get(pk=e.id)
                self.assertEqual(e.estado, "error")
                self.assertIn("disco lleno", e.error)
                d = papeles.directorio()
            self.assertEqual(sorted(p.name for p in d.iterdir()), [], "ni un ZIP truncado con el nombre del bueno ni el temporal")
            # La persona pide otro y sale completo y verificable.
            with _ctx(self, "contador", PER, self.b):
                e2, nuevo = papeles.solicitar(PER)
            with _ctx(self, "contador", PER, self.b):
                e2 = ExpedientePapeles.objects.get(pk=e2.id)
                self.assertEqual((nuevo, e2.estado), (True, "listo"), e2.error)
                self.assertTrue(papeles.verificar(e2)[0])


@solo_propias
class SeguimientoAuditoria(f14.SeguimientoREP):
    def test_r8_sin_datos_no_es_llego_el_rep(self):
        from libro import seguimiento_rep
        from libro.models import SeguimientoRep
        from .test_fiscal import firmar_todo
        firmar_todo(self)
        self.seguir()
        sin_datos = {"faltantes": [{"clave": "funcion|iva_acreditable_pagado", "texto": "Falta la cuenta de función"}]}
        with mock.patch.object(seguimiento_rep.fiscal, "papel_iva", return_value=sin_datos):
            self.seguir()
        with _ctx(self, "auxiliar", "2026-12"):
            self.assertEqual(sorted(SeguimientoRep.objects.values_list("estado", flat=True)), ["abierto", "abierto"],
                             "el papel sin datos no dice que el REP llegó")
            self.assertFalse(Bitacora.objects.filter(evento="SEGUIMIENTO_REP_RECIBIDO").exists())


# ══════════════════════════════════════════════════════════════════════════════ Acuses (F3, F4)
@solo_propias
class AcusesAuditoria(f15.HojaYAcuse):

    def cotejo(self, insumo):
        from libro import declaracion
        with _ctx(self, "contador", PER, self.b):
            return {x["insumo"].id: x["cotejo"] for x in declaracion.acuses_leidos(PER)}[insumo.id]

    def test_f3_el_acuse_de_otra_empresa_o_sin_rfc_no_se_registra_solo(self):
        self.revisa_y_cierra()
        ajeno = self.sube("acuse_ajeno.pdf", f15.acuse_pdf("2701AA11BB22", "2027-01-07", "3459.59", rfc=self.a.rfc))
        c = self.cotejo(ajeno)
        self.assertFalse(c["coincide"])
        self.assertTrue(any(self.a.rfc in x for x in c["diferencias"]), c["diferencias"])
        sin = self.sube("acuse_sin_rfc.pdf", f15.acuse_pdf("2701CC33DD44", "2027-01-07", "3459.59"))
        self.assertFalse(self.cotejo(sin)["coincide"])

    def test_f3_la_complementaria_no_se_toma_por_la_cantidad_de_la_hoja(self):
        self.revisa_y_cierra()
        comp = self.sube("acuse_comp.pdf", f15.acuse_pdf("2701EE55FF66", "2027-01-07", "3459.59", rfc=self.b.rfc, tipo="Complementaria"))
        c = self.cotejo(comp)
        self.assertFalse(c["coincide"])
        self.assertTrue(any("complementaria" in x for x in c["diferencias"]), c["diferencias"])

    def test_f4_impuesto_por_palabra_completa(self):
        from libro.declaracion import clase_de
        self.assertEqual([clase_de(t) for t in ("IVA mensual", "Pago definitivo de IVA", "ISR provisional", "Retenciones de ISR",
                                                  "Declaración definitiva", "Cuota privada")],
                         ["iva", "iva", "isr", "retenciones", None, None])


# ══════════════════════════════════════════════════════════════════════════════ Buzón (S1, S2, S5, R1, R4)
@f13.ajustes
@f13.INMEDIATA
@f13.HOY
class BuzonAuditoria(Nucleo, TestCase):
    @classmethod
    def setUpTestData(cls):
        nucleo(cls)

    def test_s1_nul_y_controles_en_el_nombre_no_tumban_la_recepcion(self):
        with self.ctx():
            i = buzon.recibir("F\x00-10\u202e.xml", f13._xml_de(self.a.rfc, "Servicios Norte", "910"), canal="carga",
                              asunto="Facturas\x00 de la semana")
        with self.ctx():
            i = Insumo.objects.select_related("fuente").get(pk=i.id)
            self.assertNotIn("\x00", i.fuente.nombre)
            self.assertNotIn("\u202e", i.fuente.nombre)
            self.assertNotIn("\x00", i.asunto)
            self.assertEqual(i.estado, "procesado", i.motivo)

    def test_s2_un_zip_con_todos_sus_cfdi_ajenos_no_se_guarda(self):
        otro = lambda folio: f13._xml_de("TEC2103087Q2", "Tecnología", folio, receptor=("RCN1905153K7", "Refacciones"))
        with self.ctx():
            with self.assertRaises(buzon.ErrorBuzon) as cm:
                buzon.recibir("ajenos.zip", _zip(**{"A-1__xml": otro("921"), "A-2__xml": otro("922")}))
            self.assertEqual(cm.exception.codigo, "BUZ-AJENO")
        with self.ctx():
            self.assertFalse(FuenteArchivo.objects.exists())
            self.assertEqual(buzon.rechazos_recientes()[0]["codigo"], "BUZ-AJENO")

    def test_s5_un_zip_que_declara_mas_de_lo_que_se_descomprime_no_se_abre(self):
        from libro.originales import zip_razonable
        z = _zip(**{"a__txt": b"x" * 5000})
        self.assertTrue(zip_razonable(z))
        self.assertFalse(zip_razonable(z, tope=100))
        self.assertFalse(zip_razonable(b"PK\x03\x04roto"))
        with mock.patch("libro.originales._PRESUPUESTO", 100), mock.patch("libro.originales.zip_razonable.__defaults__", (100,)):
            self.assertIsNone(buzon._tabla_de("libro.xlsx", _zip(**{"xl/workbook__xml": b"<w/>", "xl/hoja__xml": b"y" * 5000})))
            with self.assertRaises(mapeos.ErrorMapeo):
                mapeos.tabla(_zip(**{"xl/workbook__xml": b"<w/>", "xl/hoja__xml": b"y" * 5000}))

    def test_r1_un_error_inesperado_deja_el_insumo_en_espera_con_su_codigo(self):
        # El proceso corre al salir del contexto (la cola difiere lo encolado): el simulacro envuelve al contexto completo.
        with mock.patch("libro.buzon._procesar", side_effect=RuntimeError("se cayó el importador")), self.ctx():
            i = buzon.recibir("F-930.xml", f13._xml_de(self.a.rfc, "Servicios Norte", "930"), canal="carga")
        with self.ctx():
            i = Insumo.objects.get(pk=i.id)
            self.assertEqual((i.estado, i.codigo), ("en_espera", "BUZ-ERROR"))
            self.assertIn("se cayó el importador", i.motivo)
            # Ya con el importador sano, una persona lo completa y se procesa.
            i = buzon.completar(i.id, tipo="cfdi_xml")
            self.assertEqual(i.estado, "procesado", i.motivo)

    def test_r1_la_pasada_de_cada_10_minutos_no_se_atora_con_uno_que_falla(self):
        with self.ctx(), override_settings(DESPACHO_COLA="procrastinate"), mock.patch("despacho.cola.encolar"):
            a = buzon.recibir("F-931.xml", f13._xml_de(self.a.rfc, "Servicios Norte", "931"), canal="carga")
            b = buzon.recibir("F-932.xml", f13._xml_de(self.a.rfc, "Servicios Norte", "932"), canal="carga")
        reales = buzon._procesar

        def falla_el_primero(insumo):
            if insumo.id == a.id:
                raise RuntimeError("original ilegible")
            return reales(insumo)
        with self.ctx(), mock.patch("libro.buzon._procesar", side_effect=falla_el_primero):
            r = buzon.procesar_pendientes()
        self.assertEqual((r["procesados"], r["en_espera"]), (1, 1))
        with self.ctx():
            self.assertEqual(Insumo.objects.get(pk=a.id).codigo, "BUZ-ERROR")
            self.assertEqual(Insumo.objects.get(pk=b.id).estado, "procesado")


    def test_r4_un_lote_interrumpido_se_retoma_y_al_tercer_intento_lo_ve_una_persona(self):
        from types import SimpleNamespace as NS
        for intento, folio, esperado in ((1, "950", "clasificado"), (3, "951", "en_espera")):
            r = NS(estado="interrumpido", codigo="", mensaje="", resultados=[],
                   lote=NS(id=None, total=1, nuevos=0, duplicados=0, rechazados=0, intento=intento))
            z = _zip(**{f"F-{folio}__xml": f13._xml_de(self.a.rfc, "Servicios Norte", folio)})
            with mock.patch("libro.lotes.procesar_zip", return_value=r), self.ctx():
                i = buzon.recibir(f"lote_{folio}.zip", z)
            with self.ctx():
                i = Insumo.objects.get(pk=i.id)
                self.assertEqual((i.estado, i.codigo), (esperado, "ING-ZIP"), i.motivo)


# ══════════════════════════════════════════════════════════════════════════════ e.firma en ZIP (DEC-03 · S7)
class EfirmaEnZip(TestCase):
    def test_zip_anidado_miembro_renombrado_y_comprimidos_opacos(self):
        from libro.originales import material_de_efirma
        from .test_f16 import DER_LLAVE
        self.assertTrue(material_de_efirma("lote.zip", _zip(**{"interno__zip": _zip(**{"FIEL__key": DER_LLAVE})})), "un ZIP dentro de otro")
        self.assertTrue(material_de_efirma("lote.zip", _zip(**{"foto__jpg": DER_LLAVE})), "una llave con otro nombre")
        self.assertTrue(material_de_efirma("respaldo.7z", b"7z\xbc\xaf\x27\x1c" + b"\x00" * 20), "un 7z no se puede revisar: no entra")
        self.assertTrue(material_de_efirma("datos.bin", b"basura" + _zip(**{"FIEL__key": DER_LLAVE})), "bytes antes del ZIP")
        tres = _zip(**{"n1__zip": _zip(**{"n2__zip": _zip(**{"n3__zip": _zip(**{"a__txt": b"x"})})})})
        self.assertTrue(material_de_efirma("hondo.zip", tres), "más profundo de lo que se revisa: no entra")
        self.assertEqual(material_de_efirma("lote.zip", _zip(**{"F-1__xml": b"<cfdi/>"})), "")


# ══════════════════════════════════════════════════════════════════════════════ Canales de correo y carpeta (R7, S4, S5, S6)
@solo_propias
class CanalesAuditoria(f13.Canales):

    def imap(self, crudos):
        class Imap:
            guardados = []

            def uid(self, cmd, *a):
                if cmd == "search":
                    return "OK", [b" ".join(sorted(crudos))]
                if cmd == "fetch":
                    return "OK", [(b"x", crudos[a[0]])]
                if cmd == "store":
                    Imap.guardados.append((a[0], a[2]))
                    return "OK", []
        return Imap

    def test_r7_un_mensaje_que_truena_no_detiene_a_los_demas(self):
        from despacho import capacidades
        capacidades.mover(self.socio, "buzon_correo", True, "Piloto del buzón de correo")
        crudos = {b"1": self.mensaje(adjuntos=[("F-940.xml", f13._xml_de(self.a.rfc, "Servicios Norte", "940"))]),
                  b"2": self.mensaje(adjuntos=[("F-941.xml", f13._xml_de(self.a.rfc, "Servicios Norte", "941"))])}
        Imap = self.imap(crudos)
        reales = buzon_correo.procesar_mensaje

        def falla_el_primero(crudo):
            if crudo == crudos[b"1"]:
                raise ValueError("encabezado imposible")
            return reales(crudo)
        with mock.patch("libro.buzon_correo.procesar_mensaje", side_effect=falla_el_primero):
            r = buzon_correo.leer(conexion=Imap())
        self.assertEqual([x["estado"] for x in r], ["error", "recibido"])
        self.assertEqual(Imap.guardados, [(b"1", f"({buzon_correo.MARCA_ERROR})"), (b"2", r"(\Seen)")])
        self.assertTrue(BitacoraDespacho.objects.filter(evento="CORREO_ERROR").exists())

    def test_r7_lo_cancelado_no_ocupa_el_turno_de_los_demas(self):
        from despacho import capacidades
        capacidades.mover(self.socio, "buzon_correo", True, "Piloto del buzón de correo")
        crudos = {b"1": self.mensaje(para="insumos+MIC180522AB3@despacho.invalid"),
                  b"2": self.mensaje(adjuntos=[("F-942.xml", f13._xml_de(self.a.rfc, "Servicios Norte", "942"))])}
        Imap = self.imap(crudos)
        r = buzon_correo.leer(limite=1, conexion=Imap())
        self.assertEqual([x["estado"] for x in r], ["cancelada", "recibido"])
        self.assertEqual(Imap.guardados, [(b"2", r"(\Seen)")])

    def test_s3_el_remitente_solo_manda_los_tipos_que_tiene_autorizados(self):
        from libro.models import DocumentoFiscal
        with self.ctx(rol="contador"):
            buzon.alta_remitente("banco@cliente.invalid", "Banco del cliente", tipos=["estado_bancario"])
            antes = DocumentoFiscal.objects.count()
        r = buzon_correo.procesar_mensaje(self.mensaje(de="banco@cliente.invalid",
                                                       adjuntos=[("F-945.xml", f13._xml_de(self.a.rfc, "Servicios Norte", "945"))]))
        self.assertEqual(r["estado"], "recibido")
        with self.ctx():
            i = Insumo.objects.get()
            self.assertEqual((i.estado, i.codigo), ("rechazado", "BUZ-REMITENTE"))
            self.assertIn("autorizado sólo para", i.motivo)
            self.assertEqual(DocumentoFiscal.objects.count(), antes, "un CFDI de quien sólo manda estados bancarios no entra")

    def test_s4_con_dmarc_exigido_sin_dmarc_pass_no_entra(self):
        adj = [("F-943.xml", f13._xml_de(self.a.rfc, "Servicios Norte", "943"))]
        with override_settings(DESPACHO_BUZON_EXIGE_DMARC=True):
            self.assertEqual(buzon_correo.procesar_mensaje(self.mensaje(adjuntos=adj))["estado"], "rechazado")
            ok = buzon_correo.procesar_mensaje(self.mensaje(adjuntos=adj, autenticacion="mx.despacho.invalid; dmarc=pass header.from=cliente.invalid"))
            self.assertEqual(ok["estado"], "recibido")

    def test_s1_asunto_y_adjunto_con_nul_entran_sin_romper_la_lectura(self):
        m = self.mensaje(adjuntos=[("F-944\x00.xml", f13._xml_de(self.a.rfc, "Servicios Norte", "944"))])
        r = buzon_correo.procesar_mensaje(m.replace(b"Subject: Facturas", b"Subject: Fact\x00uras"))
        self.assertEqual(r["estado"], "recibido")

    def test_s5_s6_la_carpeta_mide_antes_de_leer_y_no_sigue_enlaces(self):
        import shutil
        import tempfile
        from despacho import capacidades
        raiz = Path(tempfile.mkdtemp(prefix="buzon_carpeta_"))
        self.addCleanup(shutil.rmtree, raiz, True)
        (raiz / self.a.rfc).mkdir()
        (raiz / self.a.rfc / "grande.xml").write_bytes(b"x" * 64)
        secreto = raiz / "fuera.txt"
        secreto.write_bytes(b"no debe entrar")
        (raiz / self.a.rfc / "enlace.xml").symlink_to(secreto)
        capacidades.mover(self.socio, "buzon_carpeta", True, "Piloto de la carpeta compartida")
        with mock.patch.object(buzon, "MAX_BYTES", 32):
            r = buzon_carpeta.leer(raiz, fecha=date(2027, 2, 5))
        self.assertEqual((r[self.a.rfc]["recibidos"], r[self.a.rfc]["rechazados"]), (0, 1))
        self.assertTrue((raiz / self.a.rfc / "rechazados" / "2027-02-05" / "grande.xml").is_file())
        self.assertTrue((raiz / self.a.rfc / "enlace.xml").is_symlink(), "el enlace no se sigue ni se mueve")
        with self.ctx():
            self.assertFalse(FuenteArchivo.objects.exists())
            self.assertEqual(buzon.rechazos_recientes()[0]["codigo"], "BUZ-TAMANO")


# ══════════════════════════════════════════════════════════════════════════════ Borradores (R2, S8, R9)
@solo_propias
class BorradoresAuditoria(f13.Borradores):

    def seguimiento(self):
        with self.ctx():
            b, _ = borradores._guardar(dict(clave=f"seguimiento|{PER}|prueba|abc", periodo=PER, destinatario="", asunto="Seguimiento del cierre",
                                            cuerpo="Diferencia de 1,234.50 en bancos: se revisa en el periodo siguiente.",
                                            cifras=[dict(nombre="cifra_1", valor="1234.50")], citas=[]), "seguimiento")
        return b

    def test_r2_lo_enviado_no_renace_con_la_misma_clave(self):
        b = self.borrador()
        with self.ctx():
            borradores.marcar_enviado(b.id, "copiado", borradores.huella(b.asunto, b.cuerpo))
            otro, nuevo = borradores._guardar(dict(clave="prueba|1", periodo=PER, destinatario="", asunto="Aclaración del depósito",
                                                   cuerpo="Recibimos un depósito por 1,234.50. ¿De qué factura es?",
                                                   cifras=[dict(nombre="importe", valor="1234.50")], citas=[]), "aclaracion")
            self.assertEqual((otro.id, otro.estado, nuevo), (b.id, "enviado", False))
            self.assertEqual(BorradorMensaje.objects.filter(clave="prueba|1").count(), 1)

    def test_r2_lo_descartado_no_renace_salvo_el_seguimiento_que_pide_el_contador(self):
        datos = dict(clave="prueba|2", periodo=PER, destinatario="", asunto="Aclaración del depósito",
                     cuerpo="Recibimos un depósito por 1,234.50. ¿De qué factura es?", cifras=[dict(nombre="importe", valor="1234.50")], citas=[])
        with self.ctx():
            b, _ = borradores._guardar(datos, "aclaracion")
            borradores.descartar(b.id, "Ya lo aclaró por teléfono")
            otra, nuevo = borradores._guardar(datos, "aclaracion")
            self.assertEqual((otra.id, otra.estado, nuevo), (b.id, "descartado", False), "la tarea no lo vuelve a ofrecer")
        s = self.seguimiento()
        with self.ctx(rol="contador"):
            borradores.descartar(s.id, "Pido otra redacción")
            otro, nuevo = borradores._guardar(dict(clave=s.clave, periodo=PER, destinatario="", asunto=s.asunto, cuerpo=s.cuerpo,
                                                   cifras=s.cifras, citas=[]), "seguimiento")
            self.assertTrue(nuevo, "una nota interna que el contador vuelve a pedir")
            self.assertNotEqual(otro.id, s.id)

    def test_s8_un_seguimiento_lo_edita_el_contador_y_no_se_envia(self):
        b = self.seguimiento()
        with self.ctx():
            with self.assertRaises(borradores.ErrorBorrador) as cm:
                borradores.editar(b.id, b.asunto, b.cuerpo + " Revisado.")
            self.assertEqual(cm.exception.codigo, "BOR-PERMISO")
            with self.assertRaises(borradores.ErrorBorrador) as cm:
                borradores.descartar(b.id, "No me corresponde")
            self.assertEqual(cm.exception.codigo, "BOR-PERMISO")
        with self.ctx(rol="contador"):
            with self.assertRaises(borradores.ErrorBorrador) as cm:
                borradores.marcar_enviado(b.id, "copiado", borradores.huella(b.asunto, b.cuerpo))
            self.assertEqual(cm.exception.codigo, "BOR-ESTADO")
            self.assertEqual(borradores.editar(b.id, b.asunto, b.cuerpo + " Revisado.").estado, "editado")
        with self.ctx():
            self.assertEqual(Bitacora.objects.filter(evento="PERMISO_DENEGADO", detalle__permiso="documentar_cierre").count(), 2,
                             "R9: la negación sobrevive al ROLLBACK de la transacción del servicio")

    def test_un_identificador_que_no_es_numero_no_es_500(self):
        r = cliente(self.aux_a).post(f"/e/{self.a.rfc}/{PER}/borradores/accion/", {"accion": "descartar", "borrador": "1x", "motivo": "x"})
        self.assertEqual(r.status_code, 404)


# ══════════════════════════════════════════════════════════════════════════════ Permisos y robustez varias (R9, R10, R12)
@f13.ajustes
@f13.INMEDIATA
@f13.HOY
class Varios(Nucleo, TestCase):
    @classmethod
    def setUpTestData(cls):
        nucleo(cls)

    def test_r9_la_negacion_dentro_de_un_servicio_transaccional_queda_en_la_bitacora(self):
        with self.ctx():
            with self.assertRaises(buzon.ErrorBuzon):
                buzon.alta_remitente("tesoreria@cliente.invalid", "Tesorería")
            self.assertEqual(Bitacora.objects.filter(evento="PERMISO_DENEGADO", detalle__permiso="mantener_buzon").count(), 1)

    def test_r10_mi_dia_cuenta_el_dia_en_la_hora_local(self):
        from libro import mi_dia
        tarde = timezone.make_aware(datetime(2027, 2, 3, 19, 0))       # 01:00 del 4 en UTC
        self.assertEqual(mi_dia._dia(tarde), date(2027, 2, 3))
        import datetime as dt
        self.assertEqual(mi_dia._dia(tarde.astimezone(dt.timezone.utc)), date(2027, 2, 3))
        self.assertEqual(tarde.astimezone(dt.timezone.utc).date(), date(2027, 2, 4), "lo que hacía antes: otro día")

    def test_r10_una_empresa_sin_migrar_no_tumba_mi_dia(self):
        reales = __import__("despacho.esquemas", fromlist=["esquema_al_dia"]).esquema_al_dia
        with mock.patch("despacho.esquemas.esquema_al_dia", side_effect=lambda e: False if e.rfc == self.a.rfc else reales(e)):
            r = cliente(self.contador).get("/despacho/mi-dia/")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, f'id="aviso_{self.a.rfc}"')

    def test_r12_aprobar_el_mismo_mapeo_no_crea_otra_version(self):
        definicion = dict(encabezado=1, columnas=dict(folio="Folio", fecha="Fecha", total="Total"))
        with self.ctx(rol="contador"):
            m1 = mapeos.aprobar_mapeo("relacion_vales", "vales", definicion, "Relación del cliente")
            m2 = mapeos.aprobar_mapeo("relacion_vales", "vales", definicion, "Relación del cliente")
            self.assertEqual((m1.id, m1.version), (m2.id, 1))
            m3 = mapeos.aprobar_mapeo("relacion_vales", "vales", dict(definicion, encabezado=2), "Relación del cliente")
            self.assertEqual(m3.version, 2)


@solo_propias
class ReglasAuditoria(f15.ReglasBancarias):
    def test_r12_la_misma_regla_no_nace_dos_veces(self):
        from libro import reglas_banco
        from .test_bancos import COMISION
        self.proponer("Comisión manejo", "comision", COMISION)
        with self.assertRaises(reglas_banco.ErrorRegla) as cm:
            self.proponer("COMISION MANEJO", "comision", COMISION)
        self.assertEqual(cm.exception.codigo, "RB-DUPLICADA")
