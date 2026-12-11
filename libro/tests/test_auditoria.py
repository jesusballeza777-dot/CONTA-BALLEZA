"""Auditoría F01–F02 · pruebas de regresión de lo que encontró la revisión del núcleo contable y de la ingesta.

Cada prueba fija un hallazgo: si alguien deshace la corrección, la prueba lo dice.
"""
import json
import re
import struct
from datetime import date
from decimal import Decimal as D
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from django.conf import settings
from django.core.cache import cache
from django.db import transaction
from django.db.utils import DatabaseError
from django.test import TestCase, TransactionTestCase, override_settings

from despacho.contexto import contexto_empresa
from despacho.esquemas import eliminar_todas_las_estructuras
from despacho.servicios import nueva_vigencia_perfil
from libro import cobertura, consultas, lotes, metadatos, preparacion
from libro.cfdi import ErrorCfdi, leer_cfdi
from libro.contabilidad import clave_idempotente, huella_propuesta, linea, proponer_contrapartida
from libro.ingesta import registrar_cfdi
from libro.models import (Bitacora, CoberturaDia, FuenteArchivo, Hallazgo, IngestaLote, IngestaLoteItem, MetadatoCarga, PerfilVigencia,
                          Periodo, Poliza, Propuesta)
from libro.sintetico import NOMBRES, concepto, metadatos_sat, uuid_sintetico, v001, xml_cfdi, zip_de

from .base import BANCO, BANCO_USD, CAPITAL, PER, RENTA, SNO, Nucleo, ajustes, cliente, nucleo, sql_dueno
from .test_lotes_cobertura import D1, D9, f02
from .test_primera_factura import oculto, venta

A = f"/e/{SNO}/{PER}"
YO = (SNO, NOMBRES[SNO])


@ajustes
class NucleoAuditado(Nucleo, TestCase):
    @classmethod
    def setUpTestData(cls):
        f02(cls)

    def setUp(self):
        cache.clear()

    def rcn(self, rol="contador", periodo="2027-01"):
        return contexto_empresa(self.c, self.contador if rol == "contador" else self.aux_a, rol, periodo)

    # ── N1 · el mes anterior al inicio sólo recibe la apertura ──────────────────────────────────────
    def test_c04_el_mes_que_abre_la_apertura_no_recibe_otra_poliza(self):
        with self.rcn():
            ap = self.pol([linea(BANCO, debe="500.00"), linea(CAPITAL, haber="500.00")], tipo="apertura", fecha=date(2026, 12, 31),
                          evento=("APERTURA", "2027-01", 1, "Apertura"))
            self.assertEqual(self.val(ap, empresa=self.c, periodo="2027-01").folio, "AP-00")
            self.assertTrue(Periodo.objects.get(anio_mes="2026-12").solo_apertura)
            e = self.assertRechazo("C04", None, self.simple(fecha=date(2026, 12, 15)), empresa=self.c, periodo="2026-12")
            self.assertIn("sólo recibe la póliza de apertura", e.mensaje)
        # La marca no se quita ni siendo dueño de la base.
        with self.assertRaisesMessage(DatabaseError, "no cambia de mes ni de naturaleza"), transaction.atomic():
            sql_dueno(self.c, "UPDATE @.periodo SET solo_apertura = false WHERE anio_mes = '2026-12'")
        with self.assertRaisesMessage(DatabaseError, "sólo recibe la apertura"), transaction.atomic():
            sql_dueno(self.c, "INSERT INTO @.poliza (clave_idem, tipo, folio, ejercicio, numero, periodo, fecha_economica, concepto, evidencia, "
                              "huella_propuesta, validado_por, validado_rol) VALUES ('x|1', 'diario', 'D-99', 2026, 99, '2026-12', "
                              "'2026-12-15', 'x', 'x', repeat('a', 64), 'x', 'contador')")
        with self.rcn():
            # El primer periodo de trabajo sí recibe pólizas y su diario muestra la apertura.
            self.assertEqual(self.val(self.simple(fecha=date(2027, 1, 5)), empresa=self.c, periodo="2027-01").folio, "D-01")
            self.assertEqual([p.folio for p in consultas.diario("2027-01")], ["AP-00", "D-01"])

    # ── N2 · la apertura no se repite en el diario del mes siguiente ────────────────────────────────
    def test_la_apertura_de_un_mes_con_operaciones_pertenece_solo_a_ese_mes(self):
        with self.ctx(rol="contador"):
            self.assertEqual([p.folio for p in consultas.diario(PER)], ["AP-00"], "Noviembre sólo tiene la apertura: se ve en diciembre")
            self.val(self.simple(fecha=date(2026, 11, 20)), periodo="2026-11")
            self.assertEqual([p.folio for p in consultas.diario("2026-11")], ["D-01", "AP-00"])
            self.assertEqual([p.folio for p in consultas.diario(PER)], [], "Noviembre ya tiene operaciones: su apertura no se repite en diciembre")
            self.assertEqual(consultas.totales_diario(consultas.diario(PER)), (D("0.00"), D("0.00")))

    # ── N3 · lo pendiente impide validar aunque el asiento cuadre ───────────────────────────────────
    def test_c12_una_propuesta_con_pendiente_no_se_valida_aunque_cuadre(self):
        with self.ctx():
            p = self.simple("250.00", evento=("PROVISION", "uuid-pendiente", 1, "X-1"))
            clave = clave_idempotente(SNO, "PROVISION", "uuid-pendiente", 1)
            Propuesta.objects.create(evento_tipo="PROVISION", evento_origen="uuid-pendiente", version=1, clave_idem=clave, hash=huella_propuesta(p),
                                     contenido=json.loads(json.dumps(p, default=str)), regla_version="prueba", referencia="X-1",
                                     fecha=date(2026, 12, 5), total=D("250.00"), pendiente="Confirma al tercero.", preparada_por="aux_a")
            p = Propuesta.objects.get(clave_idem=clave).contenido
            e = self.assertRechazo("C12", None, p, clave=clave)
            self.assertEqual(e.mensaje, "A la propuesta de X-1 le falta: Confirma al tercero.")

    # ── N4 · un evento preparado sólo se valida desde su propuesta ──────────────────────────────────
    def test_c05_el_evento_de_una_propuesta_viva_no_se_publica_con_otra_clave(self):
        with self.ctx():
            r = registrar_cfdi("V-050.xml", venta(50))
            ev = r.propuesta.contenido["evento"]
            falsa = self.simple("10.00", evento=(ev["tipo"], ev["origen"], 1, "V-050"))
            e = self.assertRechazo("C05", None, falsa)
            self.assertEqual(e.mensaje, "V-050 ya tiene una propuesta preparada (v1): se valida desde su ficha.")

    def test_la_captura_manual_no_acepta_eventos_de_otro_origen(self):
        c = cliente(self.aux_a)
        ficha = c.post(f"{A}/polizas/nueva/", {"clave": oculto(c.get(f"{A}/polizas/nueva/"), "clave"), "tipo": "diario", "fecha": "2026-12-05",
                                               "concepto": "Renta", "evidencia": "Contrato", "cuenta": [RENTA, BANCO], "concepto_linea": ["", ""],
                                               "debe": ["100.00", ""], "haber": ["", "100.00"]})
        clave = oculto(ficha, "clave")
        p = json.loads(oculto(ficha, "propuesta"))
        p["evento"] = {"tipo": "PROVISION", "origen": str(uuid_sintetico("MX-01/V-001")), "version": 1, "referencia": "V-001"}
        antes = self.conteo_polizas()
        r = c.post(f"{A}/polizas/validar/", {"propuesta": json.dumps(p), "clave": clave, "huella_vista": huella_propuesta(p)})
        self.assertEqual((r.status_code, self.conteo_polizas()), (400, antes))
        with self.ctx():
            self.assertTrue(Bitacora.objects.filter(evento="CONTABILIZAR_DENEGADO", detalle__motivo="evento ajeno a la captura manual").exists())

    def conteo_polizas(self):
        with self.ctx():
            return Poliza.objects.count()

    # ── N12 · moneda de la cuenta ───────────────────────────────────────────────────────────────────
    def test_c08_una_cuenta_en_dolares_no_recibe_una_linea_en_pesos(self):
        with self.ctx():
            e = self.assertRechazo("C08", None, self.pol([linea(BANCO_USD, debe="100.00"), linea(CAPITAL, haber="100.00")]))
            self.assertEqual(e.mensaje, f"La cuenta {BANCO_USD} se lleva en USD: la línea 1 viene en MXN.")
            self.val(self.pol([linea(BANCO_USD, debe="171.00", moneda="USD", importe_original="10.00", tipo_cambio="17.1", tc_fuente="pactado"),
                               linea(CAPITAL, haber="171.00")]))
        with self.assertRaisesMessage(DatabaseError, "ya tiene movimientos"), transaction.atomic():
            sql_dueno(self.a, "UPDATE @.cuenta SET moneda = 'MXN' WHERE codigo = %s", [BANCO_USD])

    # ── N13 · importes escritos de forma inequívoca ─────────────────────────────────────────────────
    def test_c07_importes_ambiguos_o_desmedidos_se_rechazan_con_codigo(self):
        with self.ctx():
            for malo, texto in (("1e30", "ilegible"), ("1500,50", "ilegible"), ("1,5", "ilegible"), ("12,34.00", "ilegible"), ("NaN", "ilegible"),
                                ("99999999999999999", "demasiado grande"), ("١٢٣", "ilegible")):
                e = self.assertRechazo("C07", None, self.simple(malo))
                self.assertIn(texto, e.mensaje, malo)
            r = self.val(self.simple("1,500.50"))
            self.assertEqual(Poliza.objects.get(pk=r.poliza_id).lineas.first().debe, D("1500.50"), "La coma de miles bien puesta sí se acepta")
            self.assertEqual(huella_propuesta(self.simple("1e30"))[:0], "", "La huella nunca falla con un importe ilegible")

    # ── N14 · contrapartida ─────────────────────────────────────────────────────────────────────────
    def test_la_contrapartida_no_se_fecha_antes_ni_se_revierte(self):
        with self.ctx(rol="contador"):
            r = self.val(self.simple("700.00", fecha=date(2026, 12, 10)))
            original = Poliza.objects.get(pk=r.poliza_id)
            e = self.assertRechazo("C04", None, proponer_contrapartida(original, date(2026, 12, 9), "Error de captura"),
                                   clave=clave_idempotente(SNO, "REVERSION", original.id))
            self.assertIn("no puede fecharse antes", e.mensaje)
            rev = self.val(proponer_contrapartida(original, date(2026, 12, 11), "Error de captura"),
                           clave=clave_idempotente(SNO, "REVERSION", original.id))
            contra = Poliza.objects.get(pk=rev.poliza_id)
            e = self.assertRechazo("C12", None, proponer_contrapartida(contra, date(2026, 12, 12), "Deshacer"),
                                   clave=clave_idempotente(SNO, "REVERSION", contra.id))
            self.assertEqual(e.mensaje, f"{contra.folio} es una contrapartida: no se revierte.")

    def test_la_contrapartida_en_moneda_extranjera_es_espejo_tambien_en_su_valuacion(self):
        with self.ctx(rol="contador"):
            usd = dict(moneda="USD", importe_original="100.00", tipo_cambio="17.250000", tc_fuente="pactado")
            r = self.val(self.pol([linea(BANCO_USD, debe="1725.00", **usd), linea(CAPITAL, haber="1725.00")]))
            original = Poliza.objects.get(pk=r.poliza_id)
            p = proponer_contrapartida(original, date(2026, 12, 6), "Error")
            for l in p["lineas"]:
                if l["cuenta"] == BANCO_USD:
                    l.update(importe_original=D("75.00"), tipo_cambio=D("23.000000"))          # mismo equivalente, otra valuación
            e = self.assertRechazo("C12", None, p, clave=clave_idempotente(SNO, "REVERSION", original.id))
            self.assertIn("espejo exacto", e.mensaje)

    # ── N9 · redondeo del reparto de ventas ─────────────────────────────────────────────────────────
    def test_el_reparto_de_ventas_redondea_medio_centavo_hacia_arriba(self):
        tasa = lambda t: [{"impuesto": "002", "factor": "Tasa", "tasa": t}]                     # noqa: E731
        doc = SimpleNamespace(subtotal=D("15.01"), descuento=D("0"), conceptos=[
            {"importe": "10.005", "descuento": "0", "traslados": tasa("0.160000")}, {"importe": "5.005", "descuento": "0", "traslados": tasa("0.000000")}])
        ventas, falta = preparacion._ventas_por_funcion(doc)
        self.assertEqual((ventas, falta), ({"venta.tasa.0.160000": D("10.00"), "venta.tasa.0.000000": D("5.01")}, ""))

    # ── N10 · importes del CFDI sin pérdida ─────────────────────────────────────────────────────────
    def test_el_cfdi_no_se_redondea_ni_se_desborda_en_silencio(self):
        xml = v001()
        self.assertEqual(leer_cfdi(xml).total, D("12000.00"))
        casos = ((b'Total="12000.00"', b'Total="123456789012345.00"', "Importe ilegible en Total"),
                 (b' TasaOCuota="0.160000"', b"", "no trae TasaOCuota"),
                 (b'TipoFactor="Tasa"', b'TipoFactor="Rara"', "Tipo de factor desconocido"))
        for viejo, nuevo, texto in casos:
            self.assertIn(viejo, xml)
            with self.assertRaises(ErrorCfdi) as cm:
                leer_cfdi(xml.replace(viejo, nuevo))
            self.assertEqual(cm.exception.codigo, "ING-DATO")
            self.assertIn(texto, cm.exception.mensaje)
        # El impuesto a nivel comprobante va a dos decimales: el que trae tres no se registra «casi igual».
        iva = re.search(rb'<cfdi:Impuestos TotalImpuestosTrasladados="[^"]*">.*?Importe="([0-9.]+)"', xml, re.S)
        self.assertIsNotNone(iva)
        alterado = xml[:iva.start(1)] + iva.group(1) + b"4" + xml[iva.end(1):]
        with self.assertRaises(ErrorCfdi) as cm:
            leer_cfdi(alterado)
        self.assertIn("más de dos decimales", cm.exception.mensaje)

    # ── N5 / N15 · reglas que se sostenían por convención ───────────────────────────────────────────
    def test_solo_los_modulos_previstos_toman_el_rol_del_servicio_contable(self):
        usan = sorted(p.name for p in Path(settings.BASE_DIR, "libro").glob("*.py") if "como_servicio_contable(" in p.read_text())
        self.assertEqual(usan, ["consultas.py", "contabilidad.py", "periodos.py"],
                         "Regla 1: sólo contabilizar(), el control del periodo y la reconstrucción de la caché escriben lo publicado")
        for p in Path(settings.BASE_DIR, "libro").glob("*.py"):
            self.assertNotIn("@transaction.atomic", p.read_text(), f"{p.name}: los servicios usan @transaccion_empresa (orden único de candados)")

    def test_lo_publicado_no_se_vacia(self):
        for tabla in ("bitacora", "poliza", "poliza_linea", "evento_economico", "fuente_archivo", "documento_fiscal", "propuesta"):
            with self.assertRaisesMessage(DatabaseError, "no se vacía"), transaction.atomic():
                sql_dueno(self.a, f"TRUNCATE @.{tabla} CASCADE")

    def test_el_perfil_con_vigencia_no_se_reescribe(self):
        with self.ctx(rol="contador"):
            with self.assertRaisesMessage(DatabaseError, "no se edita"), transaction.atomic():
                PerfilVigencia.objects.update(regimen="626")
            nueva = nueva_vigencia_perfil("626", date(2027, 1, 1), "Cambio de régimen", self.contador)      # cerrar y abrir sí se puede
            self.assertEqual(PerfilVigencia.objects.exclude(pk=nueva.pk).get().vigente_hasta, date(2027, 1, 1))
            with self.assertRaisesMessage(DatabaseError, "ya quedaron registrados"), transaction.atomic():
                PerfilVigencia.objects.exclude(pk=nueva.pk).update(vigente_hasta=date(2028, 1, 1))
        with self.assertRaisesMessage(DatabaseError, "no se borra"), transaction.atomic():
            sql_dueno(self.a, "DELETE FROM @.perfil_vigencia")

    def test_detener_no_toca_una_propuesta_ya_validada(self):
        with self.ctx():
            r = registrar_cfdi("V-051.xml", venta(51))
            prop = r.propuesta
            self.val(prop.contenido, clave=prop.clave_idem)
            self.assertFalse(preparacion.detener(Propuesta.objects.get(pk=prop.pk), "CFDI cancelado"))
            self.assertEqual(Propuesta.objects.get(pk=prop.pk).estado, "validada")


@ajustes
class PolizaPublicadaCerrada(Nucleo, TransactionTestCase):
    """Necesita transacciones reales: la barrera distingue la transacción que publicó la póliza de cualquier otra posterior."""

    def setUp(self):
        nucleo(self)

    def tearDown(self):
        eliminar_todas_las_estructuras()

    def test_una_poliza_publicada_no_recibe_mas_lineas(self):
        with self.ctx():
            r = self.val(self.simple("300.00"))
        with self.assertRaisesMessage(DatabaseError, "ya está publicada"):
            sql_dueno(self.a, "INSERT INTO @.poliza_linea (poliza_id, renglon, cuenta, debe, haber, moneda, concepto) VALUES "
                              "(%s, 3, %s, 50, 0, 'MXN', 'extra'), (%s, 4, %s, 0, 50, 'MXN', 'extra')", [r.poliza_id, RENTA, r.poliza_id, BANCO])
        with self.ctx():
            self.assertEqual(Poliza.objects.get(pk=r.poliza_id).lineas.count(), 2)
            self.assertEqual(consultas.verificar_saldos(), [])


@ajustes
@override_settings(FECHA_OPERATIVA="2026-12-10")
class IngestaAuditada(Nucleo, TestCase):
    @classmethod
    def setUpTestData(cls):
        f02(cls)

    def setUp(self):
        cache.clear()

    def meta(self, xmls=(), **kw):
        return metadatos.cargar_metadatos("meta.txt", metadatos_sat(xmls), **{"sentido": "emitido", "desde": D9, "hasta": D9, **kw})

    # ── F02-1 · el rango declarado tiene tope y se puede anular ─────────────────────────────────────
    def test_ing_rango_solo_dias_terminados_y_a_lo_mas_un_anio(self):
        with self.ctx():
            r = self.meta(desde=D9, hasta=date(2026, 12, 10))
            self.assertEqual((r.estado, r.codigo), ("rechazado", "ING-RANGO"))
            self.assertIn("sólo se declaran días terminados (hasta el 09/12/2026)", r.mensaje)
            r = self.meta(desde=date(2025, 1, 1), hasta=D9)
            self.assertEqual(r.codigo, "ING-RANGO")
            self.assertIn("el máximo por carga es 366", r.mensaje)
            self.assertEqual(MetadatoCarga.objects.count(), 0)

    def test_el_contador_anula_una_carga_y_su_rango_deja_de_contar(self):
        with self.ctx():
            carga = self.meta(desde=D1, hasta=D9).carga
            self.assertEqual(CoberturaDia.objects.get(fecha=D9, sentido="emitido").estado, "sin_movimientos")
            with self.assertRaises(PermissionError):
                metadatos.anular_carga(carga.id, "El rango era de otro mes")
            self.assertEqual(carga.anulada_en, None)
        with self.ctx(rol="contador"):
            with self.assertRaises(metadatos.ErrorMeta):
                metadatos.anular_carga(carga.id, "corto")
            anulada = metadatos.anular_carga(carga.id, "El rango era de otro mes")
            self.assertEqual((anulada.anulada_por, anulada.anulada_motivo), ("contador", "El rango era de otro mes"))
            fila = CoberturaDia.objects.get(fecha=D9, sentido="emitido")
            self.assertEqual((fila.estado, fila.con_metadatos), ("sin_datos", False), "«Sin movimientos» vuelve a ser «Sin datos»")
            self.assertEqual(cobertura.verificar(D1, D9), [])
            self.assertEqual(Bitacora.objects.filter(evento="METADATOS_ANULADOS").count(), 1)
            self.assertEqual(metadatos.anular_carga(carga.id, "El rango era de otro mes").id, carga.id, "Repetir el clic no hace nada")
            self.assertEqual(Bitacora.objects.filter(evento="METADATOS_ANULADOS").count(), 1)
        for sql, texto in (("UPDATE @.metadato_carga SET anulada_en = NULL, anulada_por = NULL, anulada_motivo = NULL", "sólo puede anularse"),
                           ("UPDATE @.metadato_carga SET hasta = hasta + 30", "no se edita"), ("DELETE FROM @.metadato_carga", "no se borra")):
            with self.assertRaisesMessage(DatabaseError, texto), transaction.atomic():
                sql_dueno(self.a, sql)
        with self.ctx():
            # El mismo archivo con el mismo rango se puede volver a declarar después de anular.
            self.assertEqual(self.meta(desde=D1, hasta=D9).estado, "nuevo")
        r = cliente(self.contador).post(f"{A}/facturas/metadatos/{carga.id}/anular/", {"motivo": "Otra vez, ya anulada"}, follow=True)
        self.assertContains(r, "✕ Anulada")
        self.assertEqual(cliente(self.aux_a).post(f"{A}/facturas/metadatos/{carga.id}/anular/", {"motivo": "No me toca hacerlo"}).status_code, 403)

    # ── F02-2 · un día inhábil sin metadatos no prueba nada ─────────────────────────────────────────
    def test_la_fecha_continua_no_salta_un_fin_de_semana_sin_metadatos(self):
        hoy = date(2026, 12, 10)
        with mock.patch("libro.cobertura.inicio_operacion", return_value=date(2026, 12, 4)), self.ctx():
            self.meta(desde=date(2026, 12, 4), hasta=date(2026, 12, 4))
            self.meta(desde=date(2026, 12, 7), hasta=D9)
            e = cobertura.avance(hoy)[0]
            self.assertEqual((e.continua, e.hueco.fecha, e.hueco.nombre, e.hueco.con_metadatos),
                             (date(2026, 12, 4), date(2026, 12, 5), "Día inhábil", False))
            self.assertEqual(cobertura.rango_sugerido(hoy), (date(2026, 12, 4), D9), "Se sugiere declarar desde el primer hueco de cualquier sentido")
            self.meta(desde=date(2026, 12, 5), hasta=date(2026, 12, 6))
            e = cobertura.avance(hoy)[0]
            self.assertEqual((e.continua, e.al_dia), (D9, True), "Con metadatos del sábado y el domingo, la continuidad llega a D−1")
            with mock.patch("libro.cobertura.calcular", wraps=cobertura.calcular) as recalculo:
                cobertura.avance(hoy)                # se lee de cobertura_dia: no se recalcula el historial en cada pantalla
            self.assertEqual([c.args[:2] for c in recalculo.call_args_list], [(date(2026, 12, 4), date(2026, 12, 4))],
                             "Sólo se calcula a detalle el día que rompe la continuidad (aquí, el primero de recibidos)")

    # ── F02-3 · ZIP de metadatos: todo o nada ───────────────────────────────────────────────────────
    def test_zip_de_metadatos_se_acepta_completo_o_no_se_acepta(self):
        bueno, malo = metadatos_sat([venta(60, fecha="2026-12-09T10:00:00")]), b"esto no es un archivo de metadatos\n"
        with self.ctx():
            r = metadatos.cargar_archivo("meta.zip", zip_de([("a.txt", bueno), ("b.txt", malo)]), sentido="emitido", desde=D9, hasta=D9)
            self.assertEqual([(x.estado, x.codigo) for x in r], [("rechazado", "ING-META")])
            self.assertIn("b.txt:", r[0].mensaje)
            self.assertIn("No se registró ningún archivo del ZIP.", r[0].mensaje)
            self.assertEqual((MetadatoCarga.objects.count(), FuenteArchivo.objects.count()), (0, 0))
            otro = metadatos_sat([venta(61, fecha="2026-12-09T11:00:00")])
            r = metadatos.cargar_archivo("meta.zip", zip_de([("a.txt", bueno), ("b.txt", otro)]), sentido="emitido", desde=D9, hasta=D9)
            self.assertEqual([x.estado for x in r], ["nuevo", "nuevo"])
            self.assertEqual(sorted(FuenteArchivo.objects.values_list("origen", flat=True)), ["metadatos", "metadatos", "metadatos_zip"])
            self.assertEqual(CoberturaDia.objects.get(fecha=D9, sentido="emitido").esperados, 2)

    # ── F02-9 · lectura del archivo de metadatos ────────────────────────────────────────────────────
    def test_metadatos_solo_bom_o_con_separadores_exoticos(self):
        with self.ctx():
            r = metadatos.cargar_metadatos("bom.txt", b"\xef\xbb\xbf", sentido="emitido", desde=D9, hasta=D9)
            self.assertEqual((r.codigo, "está vacío" in r.mensaje), ("ING-META", True))
            xml = venta(62, fecha="2026-12-09T10:00:00")
            raro = metadatos_sat([xml]).replace(NOMBRES[SNO].encode(), "Servicios Norte\x0bSA".encode())
            self.assertEqual(len(metadatos.leer_metadatos(raro)), 1, "Un separador exótico dentro del nombre no parte el renglón")

    # ── F02-5 · CFDI emitido a sí misma (traslado) ──────────────────────────────────────────────────
    def test_un_cfdi_de_traslado_propio_cuenta_en_emitidos_y_en_recibidos(self):
        xml = xml_cfdi(uuid=uuid_sintetico("auditoria/T-001"), emisor=YO, receptor=YO, fecha="2026-12-09T08:00:00", serie="T", folio="001",
                       tipo="T", metodo=None, conceptos=[concepto("Traslado de mercancía", "0.00", tasa=None)])
        with self.ctx():
            r = registrar_cfdi("T-001.xml", xml)
            self.assertEqual((r.estado, r.documento.rol), ("nuevo", "emitido"))
            for sentido in ("emitido", "recibido"):
                self.assertEqual(self.meta([xml], sentido=sentido).estado, "nuevo", sentido)
                celda = cobertura.calcular(D9, D9)[(D9, sentido)]
                self.assertEqual((celda.estado, celda.esperados, celda.encontrados, celda.faltantes, celda.sin_metadato), ("completo", 1, 1, 0, 0))
            self.assertEqual(cobertura.verificar(D9, D9), [])

    # ── F02-4 / F02-7 · un archivo malo no bloquea el lote; un ZIP hostil no da error 500 ───────────
    def test_un_archivo_que_falla_dos_veces_se_aisla_y_el_lote_termina(self):
        archivos = [(f"V-{n:03d}.xml", venta(n)) for n in (70, 71, 72)]
        contenido = zip_de(archivos)
        real = registrar_cfdi

        def veneno(nombre, datos, **kw):
            if nombre == "V-071.xml":
                raise RuntimeError("falla inesperada del proceso")
            return real(nombre, datos, **kw)

        with self.ctx(), mock.patch("libro.ingesta.registrar_cfdi", side_effect=veneno):
            r1 = lotes.procesar_zip("lote.zip", contenido)
            self.assertEqual((r1.estado, r1.lote.procesados), ("interrumpido", 1), "La primera falla corta el lote: puede ser pasajera")
            r2 = lotes.procesar_zip("lote.zip", contenido)
            self.assertEqual((r2.estado, r2.lote.intento, r2.lote.nuevos, r2.lote.duplicados, r2.lote.rechazados), ("completo", 2, 1, 1, 1))
            item = IngestaLoteItem.objects.get(lote=r2.lote, resultado="rechazado")
            self.assertEqual((item.orden, item.nombre, item.codigo), (2, "V-071.xml", "ING-ERROR"))
            self.assertIn("provocó dos veces un error inesperado", item.mensaje)

    def test_zip_hostil_se_rechaza_con_ing_zip(self):
        bueno = zip_de([("V-080.xml", venta(80))])
        fin = bueno.rfind(b"PK\x05\x06")
        inflado = bueno[:fin + 8] + struct.pack("<HH", 60000, 60000) + bueno[fin + 12:]
        with self.ctx():
            r = lotes.procesar_zip("inflado.zip", inflado)
            self.assertEqual((r.estado, r.codigo), ("rechazado", "ING-ZIP"))
            self.assertIn("declara 60,000 archivos", r.mensaje)
            with mock.patch("libro.lotes.zipfile.ZipFile", side_effect=OverflowError("directorio central imposible")):
                r = lotes.procesar_zip("raro.zip", bueno)
            self.assertEqual((r.estado, r.codigo), ("rechazado", "ING-ZIP"))
            self.assertEqual(IngestaLote.objects.count(), 0)

    # ── N7 · mismo UUID, otro contenido ─────────────────────────────────────────────────────────────
    def test_mismo_uuid_con_otro_total_abre_un_hallazgo_de_severidad_alta(self):
        with self.ctx():
            registrar_cfdi("V-090.xml", venta(90, "1000.00"))
            r = registrar_cfdi("V-090 (2).xml", venta(90, "9000.00"))
            self.assertEqual(r.estado, "duplicado")
            h = Hallazgo.objects.get(tipo="CFDI-DIFERENTE")
            self.assertEqual((h.severidad, h.detalle["diferencias"]["Total"]), ("alta", ["1160.00", "10440.00"]))
            self.assertTrue(FuenteArchivo.objects.filter(pk=h.detalle["original_nuevo"], origen="cfdi_distinto").exists())
            self.assertEqual(Propuesta.objects.get(evento_origen=str(r.documento.uuid)).total, D("1160.00"), "Se conserva el primero")
        r = cliente(self.contador).get(f"{A}/hallazgos/")
        self.assertContains(r, "llegó otro XML con el mismo UUID y contenido distinto")
        self.assertContains(r, "registrado 1160.00 · archivo nuevo 10440.00")

    # ── F02-10 / F02-13 · nada queda invisible en pantalla ──────────────────────────────────────────
    def test_los_comprobantes_de_otros_periodos_siempre_se_anuncian(self):
        with self.ctx():
            registrar_cfdi("V-095.xml", venta(95, fecha="2028-03-05T10:00:00"))            # un mes sin periodo contable abierto
            self.assertFalse(Periodo.objects.filter(anio_mes="2028-03").exists())
        c = cliente(self.aux_a)
        r = c.get(f"{A}/facturas/")
        self.assertContains(r, 'id="fuera"')
        self.assertContains(r, '<a href="?mes=2028-03#documentos">2028-03</a> <span class="st rev">sin periodo contable</span> (1)')
        self.assertNotContains(r, ">V-095<")
        self.assertContains(c.get(f"{A}/facturas/?mes=2028-03"), ">V-095<")
        self.assertEqual(c.get(f"/e/{SNO}/2028-03/facturas/").status_code, 404, "La ruta de un periodo que la empresa no tiene sigue sin existir")

    def test_la_lista_de_comprobantes_se_pagina(self):
        with self.ctx(), mock.patch("libro.views_documentos.POR_PAGINA", 2):
            for n in (96, 97, 98):
                registrar_cfdi(f"V-{n:03d}.xml", venta(n, fecha="2026-12-09T10:00:00"))
        with mock.patch("libro.views_documentos.POR_PAGINA", 2):
            r = cliente(self.aux_a).get(f"{A}/facturas/")
            self.assertContains(r, "Página 1 de 2 · 3 comprobantes.")
            self.assertContains(cliente(self.aux_a).get(f"{A}/facturas/?pag=2"), "Página 2 de 2")
