"""F02 · CFDI en lote y cobertura diaria: ZIP y metadatos, cobertura por día y sentido, relaciones, cancelación posterior.

Fallas del laboratorio GEN-VOL: F1 (V-037 reimportada → 0 efectos), F2 (RFC ajeno → ING-RFC, sin propuesta) y
F9 (lote de 40 cortado en 23 → reintento: 17 nuevos y 23 reconocidos). Prototipo B-20 al pie de la letra.
"""
from datetime import date
from decimal import Decimal as D
from unittest import mock

from django.core.cache import cache
from django.db import connection, transaction
from django.db.models import Sum
from django.db.utils import DatabaseError
from django.test import TestCase

from despacho import calendario
from despacho.contexto import contexto_empresa
from despacho.models import DiaInhabil
from despacho.servicios import confirmar_perfil, crear_empresa
from libro import cancelaciones, catalogo, cobertura, consultas, lotes, metadatos, relaciones, terceros
from libro.contabilidad import Rechazo, contabilizar
from libro.ingesta import registrar_cfdi
from libro.models import (Bitacora, CfdiMetadato, CoberturaDia, DocumentoCartera, DocumentoFiscal, DocumentoRecarga, DocumentoRelacion,
                          FuenteArchivo, Hallazgo, IngestaLote, IngestaLoteItem, IngestaRechazo, MetadatoCarga, Poliza, Propuesta)
from libro.periodos import cerrar_periodo
from libro.sintetico import (COMERCIAL_DEL_VALLE, ENCABEZADO_METADATOS, NOMBRES, RCN, b20, concepto, fila_metadatos, gen_vol,
                             metadatos_sat, uuid_sintetico, xml_cfdi, zip_de)

from .base import MIC, PER, SNO, Nucleo, ajustes
from .test_primera_factura import mx01

D1, D9 = date(2026, 12, 1), date(2026, 12, 9)
HOY = date(2026, 12, 10)                       # fecha operativa D: se procesa el 09/12 (D−1 hábil)


def f02(obj):
    """MX-01 (SNO con Operadora SASB y AP-00) + Comercial del Valle como cliente + RCN (el RFC del caso GEN-VOL)."""
    mx01(obj)
    with contexto_empresa(obj.a, obj.contador, "contador", PER):
        terceros.alta_tercero(rfc=COMERCIAL_DEL_VALLE[0], nombre="Comercial del Valle", roles=("cliente",))
    obj.c = crear_empresa(rfc=RCN, razon_social="Refacciones del Centro Norte", regimen="601", vigente_desde=date(2027, 1, 1),
                          creada_por=obj.socio, contador=obj.contador, auxiliares=[obj.aux_a])
    confirmar_perfil(obj.c, obj.contador)
    with contexto_empresa(obj.c, obj.contador, "contador", "2027-01"):
        catalogo.aplicar_plantilla("base")
        catalogo.aprobar_mapa()


@ajustes
class Lotes(Nucleo, TestCase):
    @classmethod
    def setUpTestData(cls):
        f02(cls)
        cls.gv = gen_vol()
        cls.p = b20()

    def setUp(self):
        cache.clear()

    def rcn(self, rol="auxiliar"):
        return contexto_empresa(self.c, self.contador if rol == "contador" else self.aux_a, rol, "2027-01")

    def conteo(self):
        return (DocumentoFiscal.objects.count(), Propuesta.objects.count(), Poliza.objects.count(), DocumentoCartera.objects.count())

    def cargar_b20(self, dias=(7, 8, 9), metadatos_=True):
        """Carga en SNO los ZIP de los días indicados y, si se pide, V-001 y los metadatos del 01 al 09/12."""
        out = {}
        for d in dias:
            out[d] = lotes.procesar_zip(*self.p["zips"][d])
        if metadatos_:
            registrar_cfdi(*self.p["v001"])
            out["e"] = metadatos.cargar_metadatos(*self.p["meta_emitidos"], sentido="emitido", desde=D1, hasta=D9)
            out["r"] = metadatos.cargar_metadatos(*self.p["meta_recibidos"], sentido="recibido", desde=D1, hasta=D9)
        return out

    def doc(self, ref):
        return DocumentoFiscal.objects.get(referencia=ref)

    # ── F9 · lote interrumpido y reintento ──────────────────────────────────────────────────────────
    def test_f9_lote_de_40_cortado_en_23_reintento_17_nuevos_y_23_reconocidos(self):
        zip40 = zip_de([(f"{folio}.xml", xml) for folio, _, xml in self.gv["compras"][:40]])
        real, llamadas = registrar_cfdi, []

        def se_cae_en_el_24(*a, **k):
            llamadas.append(a[0])
            if len(llamadas) == 24:
                raise KeyboardInterrupt("caída del importador")          # el proceso muere: nadie alcanza a marcar el lote
            return real(*a, **k)

        with self.rcn():
            with mock.patch("libro.lotes.ingesta.registrar_cfdi", se_cae_en_el_24), self.assertRaises(KeyboardInterrupt):
                lotes.procesar_zip("recibidos_enero.zip", zip40)
            cortado = IngestaLote.objects.get()
            self.assertEqual((cortado.estado, cortado.intento, cortado.total, cortado.procesados, cortado.nuevos), ("en_proceso", 1, 40, 23, 23))
            self.assertEqual((DocumentoFiscal.objects.count(), IngestaLoteItem.objects.count()), (23, 23), "Lo hecho queda hecho; el 24 no dejó nada")
            self.assertIsNone(cortado.fuente_id)

            r = lotes.procesar_zip("recibidos_enero.zip", zip40)          # reintento del lote COMPLETO
            self.assertEqual((r.estado, r.lote.intento, r.lote.total, r.lote.nuevos, r.lote.duplicados, r.lote.rechazados),
                             ("completo", 2, 40, 17, 23, 0))
            self.assertEqual(r.texto, "lote de 40 archivos (intento 2): 17 nuevos · 23 reconocidos sin efecto · 0 aislados.")
            cortado.refresh_from_db()
            self.assertEqual((cortado.estado, cortado.procesados), ("interrumpido", 23))
            self.assertEqual(DocumentoFiscal.objects.count(), 40)
            self.assertEqual((FuenteArchivo.objects.filter(origen="cfdi").count(), FuenteArchivo.objects.filter(origen="cfdi_zip").count()), (40, 1))
            self.assertEqual(DocumentoRecarga.objects.count(), 23)
            self.assertEqual(r.lote.fuente.huella, r.lote.huella)
            self.assertEqual(list(Bitacora.objects.filter(evento__startswith="LOTE_").order_by("id").values_list("evento", flat=True)),
                             ["LOTE_INICIADO", "LOTE_INTERRUMPIDO", "LOTE_INICIADO", "LOTE_PROCESADO"])
            # Tercera carga: todo se reconoce.
            r = lotes.procesar_zip("recibidos_enero.zip", zip40)
            self.assertEqual((r.lote.intento, r.lote.nuevos, r.lote.duplicados), (3, 0, 40))
            self.assertEqual(r.texto, "lote de 40 archivos (intento 3): 40 reconocidos, 0 efectos.")
            self.assertEqual(DocumentoFiscal.objects.count(), 40)
            # F03: cada recibido tiene UN borrador (ni la interrupción ni las recargas lo duplican) y ninguno mueve saldos.
            self.assertEqual(Propuesta.objects.exclude(estado="obsoleta").count(), 40)
            self.assertEqual(Propuesta.objects.filter(estado="validada").count(), 0)
            esperado = sum(D(fila["neto"]) for _, fila, _ in self.gv["compras"][:40])
            self.assertEqual(DocumentoFiscal.objects.aggregate(t=Sum("total"))["t"], esperado)

    def test_una_falla_inesperada_deja_el_lote_interrumpido_y_lo_dice(self):
        zip5 = zip_de([(f"{folio}.xml", xml) for folio, _, xml in self.gv["compras"][:5]])
        real, n = registrar_cfdi, []

        def falla_en_el_3(*a, **k):
            n.append(1)
            if len(n) == 3:
                raise RuntimeError("disco lleno")
            return real(*a, **k)

        with self.rcn():
            with mock.patch("libro.lotes.ingesta.registrar_cfdi", falla_en_el_3):
                r = lotes.procesar_zip("lote.zip", zip5)
            self.assertEqual((r.estado, r.lote.estado, r.lote.procesados, r.lote.nota), ("interrumpido", "interrumpido", 2, "RuntimeError: disco lleno"))
            self.assertIn("interrumpido en 2 de 5", r.texto)
            self.assertIn("Vuelve a cargar el mismo ZIP", r.texto)
            r = lotes.procesar_zip("lote.zip", zip5)
            self.assertEqual((r.estado, r.lote.nuevos, r.lote.duplicados), ("completo", 3, 2))

    # ── F1 · documento duplicado ────────────────────────────────────────────────────────────────────
    def test_f1_v037_reimportada_cero_efectos_y_totales_de_control_del_laboratorio(self):
        ventas = self.gv["ventas"]
        v037 = next(xml for folio, _, xml in ventas if folio == "V-037")
        with self.rcn():
            r = lotes.procesar_zip("emitidos_enero.zip", zip_de([(f"{folio}.xml", xml) for folio, _, xml in ventas]))
            self.assertEqual((r.estado, r.lote.nuevos, r.lote.duplicados, r.lote.rechazados), ("completo", 100, 0, 0))
            tot = DocumentoFiscal.objects.filter(rol="emitido").aggregate(s=Sum("subtotal"), i=Sum("iva_trasladado"), t=Sum("total"))
            self.assertEqual((tot["s"], tot["i"], tot["t"]), (D("3200000.00"), D("480000.00"), D("3680000.00")), "Control GEN-VOL, al centavo")
            self.assertEqual(Propuesta.objects.count(), 100)
            # V-037 se valida (su cliente C-04 se confirma) y después se reimporta «el día 12».
            doc = self.doc("V-037")
            terceros.confirmar_tercero(doc.tercero, "cliente", "MXN")
        with self.rcn():
            from libro import preparacion
            prop = preparacion.preparar(DocumentoFiscal.objects.get(referencia="V-037"))
            self.assertEqual(prop.pendiente, "")
            hecha = contabilizar(prop.contenido, clave_idem=prop.clave_idem, huella_vista=prop.hash, rfc_ruta=RCN, periodo="2027-01")
            antes = self.conteo()
            r = registrar_cfdi("V-037.xml", v037)
            self.assertEqual((r.estado, r.texto), ("duplicado", "V-037: duplicado, 0 efectos."))
            self.assertEqual(self.conteo(), antes, "0 documentos, 0 propuestas, 0 pólizas nuevas")
            otra = contabilizar(prop.contenido, clave_idem=prop.clave_idem, huella_vista=prop.hash, rfc_ruta=RCN, periodo="2027-01")
            self.assertEqual((otra.folio, otra.nuevo), (hecha.folio, False), "contabilizar() devuelve el folio existente")
            self.assertEqual(Poliza.objects.count(), 1)
            self.assertEqual(CoberturaDia.objects.get(fecha=date(2027, 1, 23), sentido="emitido").duplicados, 1)

    # ── F2 · RFC ajeno ──────────────────────────────────────────────────────────────────────────────
    def test_f2_xml_con_rfc_receptor_ajeno_en_el_lote_de_recibidos_se_aisla_sin_propuesta(self):
        prov = self.gv["proveedores"]["P-04"]
        ajeno = xml_cfdi(uuid=uuid_sintetico("F2/ajeno"), emisor=prov, receptor=(MIC, NOMBRES[MIC]), fecha="2027-01-08T10:00:00", serie="C",
                         folio="999", conceptos=[concepto("Mercancía", "1500.00")])
        archivos = [(f"{folio}.xml", xml) for folio, _, xml in self.gv["compras"][:5]]
        archivos.insert(2, ("C-999.xml", ajeno))
        with self.rcn():
            r = lotes.procesar_zip("recibidos.zip", zip_de(archivos))
            self.assertEqual((r.estado, r.lote.total, r.lote.nuevos, r.lote.rechazados), ("completo", 6, 5, 1))
            item = IngestaLoteItem.objects.get(resultado="rechazado")
            self.assertEqual((item.orden, item.nombre, item.codigo, item.documento_id), (3, "C-999.xml", "ING-RFC", None))
            self.assertIn(f"no es de {RCN} ni para {RCN}: no pertenece a esta empresa.", item.mensaje)
            self.assertNotIn(prov[0], item.mensaje, "Auditoría: el motivo no copia el RFC de terceros ajenos al expediente de esta empresa")
            self.assertNotIn(MIC, item.mensaje)
            self.assertEqual(IngestaRechazo.objects.get().lote_id, r.lote.id)
            self.assertFalse(DocumentoFiscal.objects.filter(uuid=uuid_sintetico("F2/ajeno")).exists())
            # El ajeno no tiene propuesta; los propios, una cada uno (F03).
            self.assertEqual(Propuesta.objects.count(), DocumentoFiscal.objects.count())
            self.assertFalse(Propuesta.objects.filter(documento__isnull=True).exists())
            # El ZIP traía un XML de otra empresa: no entra al almacén de RCN. Cada XML propio es su original.
            self.assertIsNone(r.lote.fuente_id)
            self.assertIn("no se guarda en este almacén", r.lote.nota)
            self.assertEqual((FuenteArchivo.objects.filter(tipo="zip").count(), FuenteArchivo.objects.filter(origen="cfdi").count()), (0, 5))
        with contexto_empresa(self.b, self.contador, "contador", PER):
            self.assertEqual((DocumentoFiscal.objects.count(), IngestaRechazo.objects.count()), (0, 0), "A MIC no le llega nada por esta carga")

    def test_zip_con_xml_de_dos_empresas_cada_una_registra_solo_lo_suyo(self):
        de_sno = self.p["archivos"][7][:3]
        de_mic = [(f"M-{n}.xml", xml_cfdi(uuid=uuid_sintetico(f"dos/M-{n}"), emisor=(MIC, NOMBRES[MIC]), receptor=COMERCIAL_DEL_VALLE,
                                         fecha=f"2026-12-07T1{n}:00:00", serie="M", folio=str(n), conceptos=[concepto("Mantenimiento", "1000.00")]))
                  for n in (1, 2)]
        mezcla = zip_de(de_sno + de_mic)
        with self.ctx():
            r = lotes.procesar_zip("mezcla.zip", mezcla)
            self.assertEqual((r.lote.nuevos, r.lote.rechazados, r.lote.fuente_id), (3, 2, None))
            self.assertEqual(set(DocumentoFiscal.objects.values_list("emisor_rfc", flat=True)), {SNO})
            self.assertEqual(set(IngestaRechazo.objects.values_list("codigo", flat=True)), {"ING-RFC"})
        with self.ctx(self.b):
            r = lotes.procesar_zip("mezcla.zip", mezcla)
            self.assertEqual((r.lote.intento, r.lote.nuevos, r.lote.rechazados, r.lote.fuente_id), (1, 2, 3, None))
            self.assertEqual(set(DocumentoFiscal.objects.values_list("emisor_rfc", flat=True)), {MIC})
            self.assertEqual(FuenteArchivo.objects.filter(tipo="zip").count(), 0)
        with self.ctx():
            self.assertEqual((DocumentoFiscal.objects.count(), IngestaLote.objects.count()), (3, 1), "Cada empresa ve sólo su lote y sus documentos")

    def test_xml_corrupto_se_aisla_y_el_resto_del_lote_entra(self):
        buenos = self.p["archivos"][7][:2]
        archivos = [buenos[0], ("roto.xml", b"<cfdi:Comprobante Version=\"4.0\""), ("leeme.txt", b"hola"), ("otro.zip", zip_de([buenos[1]])),
                    ("__MACOSX/._V-002.xml", b"adorno"), buenos[1]]
        with self.ctx():
            r = lotes.procesar_zip("con_basura.zip", zip_de(archivos))
            self.assertEqual((r.estado, r.lote.total, r.lote.nuevos, r.lote.rechazados), ("completo", 5, 2, 3))
            self.assertEqual(list(IngestaLoteItem.objects.filter(resultado="rechazado").order_by("orden").values_list("nombre", "codigo")),
                             [("roto.xml", "ING-XML"), ("leeme.txt", "ING-TIPO"), ("otro.zip", "ING-TIPO")])
            self.assertIn("ZIP dentro del ZIP", IngestaLoteItem.objects.get(nombre="otro.zip").mensaje)
            self.assertIsNotNone(r.lote.fuente_id, "Sin XML ajenos, el ZIP se guarda como original")
            self.assertEqual(DocumentoFiscal.objects.count(), 2)

    def test_zip_ilegible_vacio_o_con_contrasena_se_rechaza_completo(self):
        with self.ctx():
            for contenido, texto in ((b"esto no es un zip", "no es un ZIP legible"), (zip_de([]), "no trae ningún archivo")):
                r = lotes.procesar_zip("malo.zip", contenido)
                self.assertEqual((r.estado, r.codigo), ("rechazado", "ING-ZIP"))
                self.assertIn(texto, r.mensaje)
            self.assertEqual((IngestaLote.objects.count(), FuenteArchivo.objects.filter(tipo="zip").count(), IngestaRechazo.objects.count()), (0, 0, 2))

    def test_fiscalista_y_socio_no_cargan_lotes_ni_metadatos(self):
        for rol in ("fiscalista", "socio"):
            with self.ctx(rol=rol):
                with self.assertRaises(PermissionError):
                    lotes.procesar_zip(*self.p["zips"][7])
                with self.assertRaises(PermissionError):
                    metadatos.cargar_metadatos(*self.p["meta_emitidos"], sentido="emitido", desde=D1, hasta=D9)

    # ── F02.3 · relaciones ──────────────────────────────────────────────────────────────────────────
    def test_rep_que_llega_antes_que_su_factura_queda_pendiente_y_se_vincula_al_llegar(self):
        por_nombre = dict(self.p["archivos"][7] + self.p["archivos"][8] + self.p["archivos"][9])
        with self.ctx():
            r = registrar_cfdi("P-001.xml", por_nombre["P-001.xml"])
            self.assertEqual((r.estado, r.documento.tipo, r.propuesta), ("nuevo", "P", None))
            rel = DocumentoRelacion.objects.get()
            self.assertEqual((rel.tipo, rel.uuid_destino, rel.destino_id, rel.vinculada_en), ("pago", self.p["uuid"]["V-002"], None, None))
            self.assertEqual((rel.datos["pagado"], rel.datos["parcialidad"], rel.datos["saldo_insoluto"]), ("5000.00", "1", "5440.00"))
            self.assertEqual([x.origen.referencia for x in relaciones.pendientes()], ["P-001"])
            self.assertTrue(Bitacora.objects.filter(evento="RELACION_REGISTRADA", detalle__pendiente_de_vinculacion=True).exists())
            # Llega la factura, en otra carga: se concilia sola.
            r = registrar_cfdi("V-002.xml", por_nombre["V-002.xml"])
            rel.refresh_from_db()
            self.assertEqual(rel.destino_id, r.documento.id)
            self.assertIsNotNone(rel.vinculada_en)
            self.assertEqual(relaciones.pendientes(), [])
            self.assertTrue(Bitacora.objects.filter(evento="RELACION_VINCULADA", detalle__destino="V-002").exists())
            # El REP no genera póliza ni propuesta: sólo la factura la tiene.
            self.assertEqual(list(Propuesta.objects.values_list("referencia", flat=True)), ["V-002"])
            salientes, entrantes = relaciones.de_documento(r.documento)
            self.assertEqual(([x.origen.referencia for x in entrantes], salientes), (["P-001"], []))

    def test_nota_de_credito_y_sustitucion_se_vinculan_en_cualquier_orden(self):
        por_nombre = dict(self.p["archivos"][7] + self.p["archivos"][8] + self.p["archivos"][9])
        with self.ctx():
            for nombre in ("NC-001.xml", "V-012.xml", "V-003.xml", "V-011.xml"):      # nota y sustituto llegan antes que sus destinos
                registrar_cfdi(nombre, por_nombre[nombre])
            self.assertEqual(sorted(DocumentoRelacion.objects.values_list("tipo", "clave_sat", "origen__referencia", "destino__referencia")),
                             [("nota", "01", "NC-001", "V-003"), ("sustitucion", "04", "V-012", "V-011")])
            self.assertEqual([d.referencia for d in relaciones.sustitutos(self.doc("V-011"))], ["V-012"])
            # Repetir la reconstrucción no duplica relaciones.
            self.assertEqual(relaciones.reconstruir(), 0)
            self.assertEqual(DocumentoRelacion.objects.count(), 2)
            # F03A · La nota de crédito ya tiene propuesta, pero no se puede validar: espera a que su factura tenga póliza (M24).
            nota = Propuesta.objects.exclude(estado="obsoleta").get(referencia="NC-001")
            self.assertEqual((nota.evento_tipo, nota.contenido["lineas"], nota.pendiente),
                             ("NOTA_CREDITO", [], "V-003 todavía no tiene póliza: valida primero su provisión; la nota reduce ese documento."))

    # ── F02.2 · cobertura por día y sentido ─────────────────────────────────────────────────────────
    def test_cobertura_del_prototipo_b20(self):
        with self.ctx():
            out = self.cargar_b20()
            self.assertEqual([(out[d].lote.total, out[d].lote.nuevos, out[d].lote.duplicados) for d in (7, 8, 9)], [(15, 15, 0), (16, 16, 0), (19, 17, 2)])
            self.assertEqual(out["e"].texto, "17 comprobantes emitidos según metadatos del 01/12/2026 al 09/12/2026 · 17 nuevos · 1 cancelación. "
                                             "V-011 cancelado: su propuesta se detuvo.")
            self.assertEqual(out["r"].texto, "33 comprobantes recibidos según metadatos del 01/12/2026 al 09/12/2026 · 33 nuevos.")
            dias = {x.fecha.day: x for x in cobertura.mes(PER, hoy=HOY)}
            fila = lambda n: ((dias[n].emitido.esperados, dias[n].recibido.esperados), (dias[n].emitido.encontrados, dias[n].recibido.encontrados),
                              dias[n].faltantes, dias[n].cancelados, dias[n].duplicados, dias[n].nombre)
            self.assertEqual(fila(7), ((6, 9), (6, 9), 0, 0, 0, "Completo"))
            self.assertEqual(fila(8), ((4, 11), (4, 11), 0, 1, 2, "Completo"))
            self.assertEqual(fila(9), ((5, 13), (5, 12), 1, 0, 0, "Parcial"))
            self.assertEqual((dias[10].nombre, dias[10].con_datos, dias[11].nombre), ("Sin datos", False, "—"))   # D se ve; mañana todavía no
            falta = dias[9].recibido.faltan[0]
            self.assertEqual((falta.uuid_corto, falta.contraparte_nombre, falta.monto, falta.estatus), ("…4C7E", "SERVICIOS REGIO", D("2320.00"), "vigente"))
            # «Sin datos» ≠ «Sin movimientos» ≠ día inhábil.
            self.assertEqual((dias[2].emitido.nombre, dias[2].recibido.nombre), ("Completo", "Sin movimientos"))
            self.assertEqual({n: dias[n].nombre for n in (1, 3, 4, 5, 6)},
                             {1: "Sin movimientos", 3: "Sin movimientos", 4: "Sin movimientos", 5: "Día inhábil", 6: "Día inhábil"})
            self.assertEqual((dias[5].emitido.motivo, dias[6].emitido.motivo), ("Sábado", "Domingo"))
            al_11 = {x.fecha.day: x for x in cobertura.mes(PER, hoy=date(2026, 12, 14))}
            self.assertEqual((al_11[10].nombre, al_11[11].nombre, al_11[12].nombre, al_11[12].emitido.motivo, al_11[14].nombre, al_11[15].nombre),
                             ("Sin datos", "Sin datos", "Día inhábil", "Sábado", "Sin datos", "—"))
            # §5.3 · fecha esperada D−1 hábil y fecha continua completa por sentido.
            with mock.patch("libro.cobertura.inicio_operacion", return_value=D1):
                e, r = cobertura.avance(hoy=HOY)
                self.assertEqual((e.esperada, e.continua, e.al_dia), (D9, D9, True))
                self.assertEqual((r.esperada, r.continua, r.al_dia, r.hueco.fecha, r.hueco.nombre), (D9, date(2026, 12, 8), False, D9, "Parcial"))
                # Llega el XML que faltaba: el día queda completo y la fecha continua avanza.
                self.assertEqual(registrar_cfdi(*self.p["faltante"]).estado, "nuevo")
                r = cobertura.avance(hoy=HOY)[1]
                self.assertEqual((r.continua, r.al_dia), (D9, True))
            self.assertEqual(cobertura.mes(PER, hoy=HOY)[8].nombre, "Completo")
            self.assertEqual(cobertura.verificar(D1, date(2026, 12, 31)), [], "cobertura_dia coincide con el cruce de origen")
            self.assertEqual(CoberturaDia.objects.get(fecha=date(2026, 12, 8), sentido="emitido").cancelados, 1)

    def test_un_hueco_intermedio_sigue_visible_aunque_lleguen_dias_posteriores(self):
        e8, r8 = [x for _, x in self.p["archivos"][8][:5]], [x for _, x in self.p["archivos"][8][5:]]
        with self.ctx():
            self.cargar_b20(dias=(8,), metadatos_=False)
            d8 = date(2026, 12, 8)
            metadatos.cargar_metadatos("e8.txt", metadatos_sat(e8), sentido="emitido", desde=d8, hasta=d8)
            metadatos.cargar_metadatos("r8.txt", metadatos_sat(r8), sentido="recibido", desde=d8, hasta=d8)
            dias = {x.fecha.day: x for x in cobertura.mes(PER, hoy=HOY)}
            self.assertEqual((dias[7].nombre, dias[8].nombre, dias[9].nombre), ("Sin datos", "Completo", "Sin datos"))
            with mock.patch("libro.cobertura.inicio_operacion", return_value=date(2026, 12, 7)):
                for a in cobertura.avance(hoy=HOY):
                    self.assertEqual((a.continua, a.hueco.fecha, a.hueco.nombre, a.al_dia), (None, date(2026, 12, 7), "Sin datos", False))
            self.assertFalse(CoberturaDia.objects.filter(fecha=date(2026, 12, 7)).exists(), "Un día sin información no se guarda: se ve como «Sin datos»")

    def test_xml_sin_metadatos_es_parcial_y_metadatos_en_cero_es_sin_movimientos(self):
        with self.ctx():
            self.cargar_b20(dias=(7,), metadatos_=False)
            dia = cobertura.mes(PER, hoy=HOY)[6]
            self.assertEqual((dia.nombre, dia.emitido.encontrados, dia.recibido.encontrados, dia.emitido.con_metadatos), ("Parcial", 6, 9, False))
            self.assertIn("faltan los metadatos del día", dia.emitido.motivo)
            vacio = (ENCABEZADO_METADATOS + "\r\n").encode()
            r = metadatos.cargar_metadatos("emitidos_03_04.txt", vacio, sentido="emitido", desde=date(2026, 12, 3), hasta=date(2026, 12, 4))
            self.assertEqual(r.texto, "0 comprobantes emitidos según metadatos del 03/12/2026 al 04/12/2026 · 0 nuevos.")
            dias = {x.fecha.day: x for x in cobertura.mes(PER, hoy=HOY)}
            self.assertEqual((dias[3].emitido.nombre, dias[3].recibido.nombre, dias[1].emitido.nombre), ("Sin movimientos", "Sin datos", "Sin datos"))
            self.assertEqual(CoberturaDia.objects.get(fecha=date(2026, 12, 3), sentido="emitido").estado, "sin_movimientos")
            # Un XML que los metadatos del día no traen deja el día en «Parcial»: no se puede dar por bueno.
            d7 = date(2026, 12, 7)
            metadatos.cargar_metadatos("e7.txt", metadatos_sat([x for _, x in self.p["archivos"][7][:5]]), sentido="emitido", desde=d7, hasta=d7)
            c = cobertura.calcular(d7, d7, hoy=HOY)[(d7, "emitido")]
            self.assertEqual((c.estado, c.esperados, c.encontrados, c.sin_metadato, [x.referencia for x in c.sobran]), ("parcial", 5, 5, 1, ["V-007"]))

    # ── F02.1 · metadatos ───────────────────────────────────────────────────────────────────────────
    def test_metadatos_rechazos_y_recarga(self):
        e7 = [x for _, x in self.p["archivos"][7][:6]]
        r7 = [x for _, x in self.p["archivos"][7][6:]]
        d7 = date(2026, 12, 7)
        ajena = fila_metadatos(xml_cfdi(uuid=uuid_sintetico("meta/ajena"), emisor=(MIC, NOMBRES[MIC]), receptor=COMERCIAL_DEL_VALLE,
                                        fecha="2026-12-07T10:00:00", conceptos=[concepto("x", "10.00")]))
        casos = [
            ("ING-RFC", metadatos_sat(e7, extra=[ajena]), "emitido", d7, d7, "Estos metadatos no pertenecen a esta empresa."),
            ("ING-SENTIDO", metadatos_sat(r7), "emitido", d7, d7, "es recibido y declaraste metadatos de emitidos"),
            ("ING-RANGO", metadatos_sat(e7), "emitido", date(2026, 12, 8), D9, "fuera del rango declarado (08/12/2026 a 09/12/2026)"),
            ("ING-RANGO", metadatos_sat(e7), "emitido", D9, d7, "desde ≤ hasta"),
            ("ING-META", b"folio,importe\n1,2\n", "emitido", d7, d7, "No es un archivo de metadatos del SAT"),
            ("ING-META", metadatos_sat(e7, extra=[fila_metadatos(e7[0])]), "emitido", d7, d7, "ya aparece en el renglón 2"),
            ("ING-META", metadatos_sat(e7).replace(b"~1~", b"~9~", 1), "emitido", d7, d7, "estatus desconocido"),
            ("ING-META", metadatos_sat(e7).replace(b".00~I~", b".005~I~", 1), "emitido", d7, d7, "más de dos decimales"),
            ("ING-META", b"", "emitido", d7, d7, "está vacío"),
        ]
        with self.ctx():
            for codigo, contenido, sentido, desde, hasta, texto in casos:
                r = metadatos.cargar_metadatos("meta.txt", contenido, sentido=sentido, desde=desde, hasta=hasta)
                self.assertEqual((r.estado, r.codigo), ("rechazado", codigo), r.mensaje)
                self.assertIn(texto, r.mensaje)
            self.assertEqual((MetadatoCarga.objects.count(), CfdiMetadato.objects.count(), FuenteArchivo.objects.count()), (0, 0, 0),
                             "Un archivo rechazado no deja metadatos ni entra al almacén")
            self.assertEqual(IngestaRechazo.objects.count(), len(casos))
            bueno = metadatos_sat(e7)
            r1 = metadatos.cargar_metadatos("e7.txt", bueno, sentido="emitido", desde=d7, hasta=d7)
            r2 = metadatos.cargar_metadatos("e7 (copia).txt", bueno, sentido="emitido", desde=d7, hasta=d7)
            self.assertEqual((r1.estado, r2.estado, r2.carga.id), ("nuevo", "duplicado", r1.carga.id))
            self.assertTrue(r2.texto.endswith("duplicado, 0 efectos."))
            self.assertEqual((MetadatoCarga.objects.count(), CfdiMetadato.objects.count(), FuenteArchivo.objects.filter(origen="metadatos").count()), (1, 6, 1))
            m = CfdiMetadato.objects.order_by("id").first()
            self.assertEqual((m.fecha_emision.isoformat(), m.dia, m.efecto, m.estatus), ("2026-12-07T11:15:00", d7, "I", "vigente"),
                             "La hora se conserva como viene en el archivo")
            # Como lo entrega el SAT: un ZIP con el .txt adentro.
            rs = metadatos.cargar_archivo("recibidos.zip", zip_de([("recibidos.txt", metadatos_sat(r7))]), sentido="recibido", desde=d7, hasta=d7)
            self.assertEqual([(x.estado, x.carga.filas) for x in rs], [("nuevo", 9)])

    # ── F02.4 · cancelación posterior ───────────────────────────────────────────────────────────────
    def test_cancelacion_antes_de_validar_detiene_la_propuesta(self):
        with self.ctx():
            self.cargar_b20(dias=(8, 9), metadatos_=False)
            prop = Propuesta.objects.get(referencia="V-011")
            self.assertEqual((prop.estado, prop.pendiente), ("preparada", ""))
            registrar_cfdi(*self.p["v001"])
            self.cargar_b20(dias=(7,), metadatos_=False)
            r = metadatos.cargar_metadatos(*self.p["meta_emitidos"], sentido="emitido", desde=D1, hasta=D9)
            self.assertEqual(r.cancelaciones, [{"referencia": "V-011", "uuid": str(self.p["uuid"]["V-011"]), "propuesta_detenida": True, "hallazgo": None}])
            doc = self.doc("V-011")
            self.assertEqual((doc.estado_sat, doc.cancelado_en.isoformat(), doc.cancelacion_carga_id), ("cancelado", "2026-12-09T12:30:00", r.carga.id))
            prop.refresh_from_db()
            self.assertEqual((prop.estado, prop.motivo), ("obsoleta", "CFDI cancelado en el SAT el 09/12/2026 (V-011)."))
            self.assertEqual(Hallazgo.objects.count(), 0)
            ev = Bitacora.objects.get(evento="CFDI_CANCELADO")
            self.assertEqual((ev.detalle["propuesta_detenida"], ev.detalle["poliza"], ev.detalle["sustituido_por"]),
                             (True, None, [{"referencia": "V-012", "uuid": str(self.p["uuid"]["V-012"])}]), "Se enlazan los UUID")
            # La propuesta detenida ya no se puede validar, ni con la huella que la persona tenía en pantalla.
            with self.assertRaises(Rechazo) as cm:
                contabilizar(prop.contenido, clave_idem=prop.clave_idem, huella_vista=prop.hash, rfc_ruta=SNO, periodo=PER)
            self.assertEqual(cm.exception.codigo, "C12")
            self.assertIn("V-011 está detenida", cm.exception.mensaje)
            self.assertEqual(Poliza.objects.count(), 1)
            # Idempotente: aplicar otra vez la cancelación no hace nada.
            self.assertIsNone(cancelaciones.aplicar_cancelacion(doc))
            self.assertEqual(Bitacora.objects.filter(evento="CFDI_CANCELADO").count(), 1)

    def test_cancelacion_despues_de_contabilizar_abre_hallazgo_con_periodos_afectados(self):
        with self.ctx():
            self.cargar_b20()
            prop = Propuesta.objects.get(referencia="V-004")
            hecha = contabilizar(prop.contenido, clave_idem=prop.clave_idem, huella_vista=prop.hash, rfc_ruta=SNO, periodo=PER)
            saldo = consultas.saldo("105-00-000")
            r = metadatos.cargar_metadatos(*self.p["meta_emitidos_corte2"], sentido="emitido", desde=D1, hasta=D9)
            self.assertEqual((r.carga.nuevos, r.carga.cancelaciones), (0, 1))
            self.assertTrue(r.texto.endswith("V-004 cancelado con póliza: se abrió un hallazgo."))
            h = Hallazgo.objects.get()
            self.assertEqual((h.tipo, h.severidad, h.estado, h.poliza.folio, h.documento.referencia), ("CFDI-CANCELADO", "alta", "abierto", hecha.folio, "V-004"))
            self.assertEqual(h.titulo, f"V-004 fue cancelado en el SAT el 10/12/2026 y ya tiene póliza {hecha.folio}")
            self.assertEqual(h.detalle["periodos_afectados"], [{"periodo": PER, "estado": "abierto", "polizas": [hecha.folio]}])
            self.assertEqual((h.detalle["uuid"], h.detalle["periodos_cerrados"]), (str(self.p["uuid"]["V-004"]), []))
            self.assertIn("La reversión la decide una persona", h.detalle["accion"])
            # Nada se revierte solo: la póliza, la cartera y los saldos siguen igual; la propuesta sigue «validada».
            self.assertEqual((consultas.saldo("105-00-000"), Poliza.objects.count()), (saldo, 2))
            prop.refresh_from_db()
            self.assertEqual((prop.estado, self.doc("V-004").estado_sat), ("validada", "cancelado"))
            self.assertEqual(CoberturaDia.objects.get(fecha=date(2026, 12, 7), sentido="emitido").cancelados, 1)
            self.assertEqual([x.fecha.day for x in cobertura.mes(PER, hoy=HOY) if x.emitido.cancelados], [7, 8])
            # El mismo archivo otra vez, o un tercer corte con la misma cancelación: no hay segundo hallazgo.
            self.assertEqual(metadatos.cargar_metadatos(*self.p["meta_emitidos_corte2"], sentido="emitido", desde=D1, hasta=D9).estado, "duplicado")
            metadatos.cargar_metadatos("corte3.txt", self.p["meta_emitidos_corte2"][1] + b"\r\n", sentido="emitido", desde=D1, hasta=D9)
            self.assertEqual((Hallazgo.objects.count(), Bitacora.objects.filter(evento="CFDI_CANCELADO").count()), (1, 2))   # V-011 y V-004

    def test_cancelacion_con_el_periodo_cerrado_lo_dice_en_el_hallazgo(self):
        with self.ctx():
            self.cargar_b20()
            prop = Propuesta.objects.get(referencia="V-004")
            contabilizar(prop.contenido, clave_idem=prop.clave_idem, huella_vista=prop.hash, rfc_ruta=SNO, periodo=PER)
        with self.ctx(rol="contador"):
            cerrar_periodo(PER, "Cierre de prueba")
        with self.ctx():
            metadatos.cargar_metadatos(*self.p["meta_emitidos_corte2"], sentido="emitido", desde=D1, hasta=D9)
            h = Hallazgo.objects.get()
            self.assertEqual((h.detalle["periodos_afectados"][0]["estado"], h.detalle["periodos_cerrados"]), ("cerrado", [PER]))
            self.assertIn(f"{PER} está cerrado: requiere reapertura.", h.detalle["accion"])

    def test_xml_que_llega_despues_de_su_cancelacion_nace_cancelado_y_sin_propuesta(self):
        with self.ctx():
            registrar_cfdi(*self.p["v001"])
            self.cargar_b20(dias=(7, 9), metadatos_=False)
            # Los metadatos llegan antes que el ZIP del día 08: V-011 ya viene cancelado y el 08 queda «Parcial».
            metadatos.cargar_metadatos(*self.p["meta_emitidos"], sentido="emitido", desde=D1, hasta=D9)
            self.assertEqual(cobertura.mes(PER, hoy=HOY)[7].emitido.faltantes, 3)             # V-009, V-010 y NC-001; V-008 venía repetido en el ZIP del 09
            self.cargar_b20(dias=(8,), metadatos_=False)
            doc = self.doc("V-011")
            self.assertEqual((doc.estado_sat, doc.cancelado_en.isoformat()), ("cancelado", "2026-12-09T12:30:00"))
            self.assertFalse(Propuesta.objects.filter(referencia="V-011").exists())
            self.assertEqual(cobertura.mes(PER, hoy=HOY)[7].emitido.nombre, "Completo")

    # ── Barreras de la base y calendario ────────────────────────────────────────────────────────────
    def test_la_base_protege_lotes_metadatos_relaciones_y_hallazgos(self):
        with self.ctx():
            self.cargar_b20()
            prop = Propuesta.objects.get(referencia="V-004")
            contabilizar(prop.contenido, clave_idem=prop.clave_idem, huella_vista=prop.hash, rfc_ruta=SNO, periodo=PER)
            metadatos.cargar_metadatos(*self.p["meta_emitidos_corte2"], sentido="emitido", desde=D1, hasta=D9)
            for sql in ("UPDATE documento_fiscal SET estado_sat = 'vigente' WHERE estado_sat = 'cancelado'",
                        "UPDATE documento_fiscal SET cancelado_en = now() WHERE estado_sat = 'cancelado'",
                        "UPDATE documento_fiscal SET total = 1 WHERE referencia = 'V-002'",
                        "UPDATE cfdi_metadato SET estatus = 'vigente' WHERE estatus = 'cancelado'", "UPDATE cfdi_metadato SET monto = 1",
                        "DELETE FROM cfdi_metadato", "DELETE FROM metadato_carga", "UPDATE metadato_carga SET hasta = hasta + 30",
                        "UPDATE ingesta_lote SET nuevos = 0, procesados = 0", "UPDATE ingesta_lote SET estado = 'en_proceso'",
                        "DELETE FROM ingesta_lote", "DELETE FROM ingesta_lote_item", "UPDATE ingesta_lote_item SET resultado = 'nuevo'",
                        "DELETE FROM documento_recarga", "DELETE FROM documento_relacion", "UPDATE documento_relacion SET destino_id = NULL, vinculada_en = NULL",
                        "UPDATE documento_relacion SET uuid_destino = gen_random_uuid()", "DELETE FROM hallazgo", "UPDATE hallazgo SET titulo = 'nada'",
                        "UPDATE hallazgo SET detalle = '{}'::jsonb"):
                with self.assertRaises(DatabaseError, msg=sql):
                    with transaction.atomic():
                        with connection.cursor() as c:
                            c.execute(sql)
            self.assertEqual((self.doc("V-004").estado_sat, Hallazgo.objects.get().estado), ("cancelado", "abierto"))

    def test_calendario_de_dias_inhabiles_con_fuente(self):
        self.assertEqual(calendario.habil_anterior(date(2026, 12, 10)), D9)
        self.assertEqual(calendario.habil_anterior(date(2026, 12, 14)), date(2026, 12, 11), "12/12 es sábado y Día del Empleado Bancario")
        self.assertEqual(calendario.habil_anterior(date(2027, 1, 4)), date(2026, 12, 31), "01/01/2027 es feriado")
        self.assertEqual(calendario.motivo_inhabil(date(2026, 4, 2)), "Jueves Santo")
        self.assertEqual(calendario.motivo_inhabil(date(2026, 11, 16)), "Revolución Mexicana (tercer lunes de noviembre)")
        self.assertIsNone(calendario.motivo_inhabil(date(2026, 12, 9)))
        d = DiaInhabil.objects.get(fecha=date(2026, 12, 25))
        self.assertEqual((d.motivo, d.estado), ("Navidad", "preliminar"))
        self.assertIn("CNBV", d.fuente)
        self.assertEqual(calendario.sembrar(), 0, "Sembrar otra vez no duplica")
        self.assertTrue(calendario.anio_cargado(2027) and not calendario.anio_cargado(2030))
        # Un feriado convierte el día sin comprobantes en «Día inhábil» y no interrumpe la fecha continua.
        with self.ctx():
            self.assertEqual(cobertura.mes("2027-01", hoy=date(2027, 2, 1))[0].nombre, "Día inhábil")
            self.assertEqual(cobertura.mes("2027-01", hoy=date(2027, 2, 1))[3].nombre, "Sin datos")

    def test_el_inicio_de_operacion_es_el_de_la_contabilidad_no_el_mes_de_la_apertura(self):
        """La póliza de apertura lleva fecha anterior al inicio; no obliga a cubrir ese mes (§5.3)."""
        from libro.models import Periodo
        with self.rcn("contador"):
            Periodo.objects.get_or_create(anio_mes="2026-12")                 # como el que abre una apertura fechada el 31/12
            self.assertEqual(cobertura.inicio_operacion(), date(2027, 1, 1))
            e, r = cobertura.avance(hoy=date(2026, 12, 10))                   # antes del inicio no se espera nada
            self.assertEqual((e.esperada, e.continua, e.al_dia, r.al_dia), (None, None, True, True))
            e, r = cobertura.avance(hoy=date(2027, 1, 5))
            self.assertEqual((e.esperada, e.continua, e.hueco.fecha, e.hueco.nombre, e.hueco.con_metadatos),
                             (date(2027, 1, 4), None, date(2027, 1, 1), "Día inhábil", False),
                             "Auditoría: un feriado sin metadatos no prueba nada; la continuidad empieza cuando los metadatos lo cubren")
        with self.ctx():
            self.assertEqual(cobertura.inicio_operacion(), date(2026, 1, 1))
