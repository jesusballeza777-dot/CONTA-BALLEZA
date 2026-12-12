"""F12 · Paralelo con CONTPAQi, migración y nómina externa (M17, M18, M33 · A27, A30, A52 · V-40 · RQ-38 · DEC-01).

Pruebas obligatorias de la ficha:
  · Σ partidas = saldo de control al centavo (un centavo de diferencia → acta de diferencias, que no se firma).
  · El cobro de una partida migrada no crea venta (y su CFDI, si vuelve a entrar, no se provisiona de nuevo).
  · Apertura de 300 partidas sin perder UUID (V-40).
  · Restauración completa de un RFC: cuadran diario, documentos y permisos; la otra empresa no se toca.
Y las de aceptación de los módulos: M33 «una dispersión de 25,000 liquida el pasivo una sola vez», «sin provisión →
queda en conciliación; no se duplica gasto», V-16 «sólo totales; acceso por rol»; §17.2 «seis cierres conciliados y
respaldo restaurado con éxito», con la firma del contador y la decisión del socio.
"""
import io
import shutil
import tempfile
import zipfile
from datetime import date
from decimal import Decimal as D
from pathlib import Path

from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import DatabaseError, connection, transaction
from django.test import TestCase, TransactionTestCase, override_settings

from despacho.esquemas import eliminar_todas_las_estructuras, esquema_al_dia, ident
from despacho.models import Asignacion, BitacoraDespacho, PruebaRestauracion
from despacho.respaldo import respaldar, restaurar
from libro import bancos, cartera, catalogo, consultas, migracion, nomina, paralelo, preparacion, salida
from libro.contabilidad import clave_idempotente, contabilizar, huella_propuesta, linea, propuesta
from libro.ingesta import registrar_cfdi
from libro.models import (ActaApertura, Bitacora, Comparacion, CuentaBancaria, DocumentoCartera, EventoEconomico, FuenteArchivo,
                          LayoutVersion, MovimientoBancario, NominaExterna, Poliza, PolizaLinea, Propuesta, Tercero)
from libro.escenario_contpaqi import balanza_contpaqi, documentos_contpaqi, exportado
from libro.sintetico import NOMBRES, concepto, estado_csv, uuid_sintetico, xml_cfdi

from .base import BANCO, CAPITAL, IVA_C, IVA_NC, PER, RCN, RENTA, SNO, VENTAS, Nucleo, ajustes, cliente, nucleo, sql_dueno
from .test_cartera import _ctx, aplica
from .test_cierre import libera

CORTE = date(2026, 11, 30)
IVA_PP = "119-01-000"
CLIENTES, PROVEEDORES = "105-01-000", "201-01-000"
MESES = ["2026-12", "2027-01", "2027-02", "2027-03", "2027-04", "2027-05"]
JUNIO = override_settings(FECHA_OPERATIVA="2027-06-10")


def carga(obj, rol="auxiliar", empresa=None, **kw):
    balanza, partidas, datos = exportado(**kw)
    with _ctx(obj, rol, PER, empresa):
        acta = migracion.cargar("balanza_nov.csv", balanza, "partidas_nov.csv", partidas, CORTE)
    return acta, datos


def firma(obj, acta, nota="", empresa=None):
    with _ctx(obj, "contador", PER, empresa):
        return migracion.firmar(acta.id, acta.hash, nota)


def codigos(acta):
    return sorted({d["codigo"] for d in acta.diferencias})


# ══════════════════════════════════════════════════════════════════════════════ F12.1 · Apertura (M17 · A52 · V-40)
@ajustes
class Apertura(Nucleo, TestCase):
    @classmethod
    def setUpTestData(cls):
        nucleo(cls)

    def error(self, codigo, fn, *a, **kw):
        with self.assertRaises(migracion.ErrorMigracion) as cm:
            fn(*a, **kw)
        self.assertEqual(cm.exception.codigo, codigo, cm.exception.mensaje)
        return cm.exception

    def test_suma_de_partidas_igual_al_saldo_de_control_al_centavo(self):
        """A52: Σ partidas = saldo de control → acta que se firma; un centavo de diferencia → acta de diferencias (vuelve)."""
        acta, datos = carga(self, descuadre="0.01")
        self.assertEqual((acta.estado, codigos(acta)), ("con_diferencias", ["MIG-CONTROL"]))
        r = next(x for x in acta.conciliacion if x["cuenta"] == CLIENTES)
        self.assertEqual((r["balanza"], r["partidas"], r["diferencia"], r["cuadra"]),
                         (f"{datos['CXC'] + D('0.01'):.2f}", f"{datos['CXC']:.2f}", "0.01", False))
        with self.ctx(rol="contador"):
            antes = self.conteos()
            e = self.error("MIG-DIFERENCIAS", migracion.firmar, acta.id, acta.hash)
            self.assertIn("no se firma", e.mensaje)
            self.assertEqual(self.conteos(), antes, "Un acta de diferencias no mueve saldos")
        # Corregido en CONTPAQi y cargado de nuevo: cuadra al centavo y sustituye al acta anterior.
        acta2, datos = carga(self)
        self.assertEqual((acta2.estado, acta2.version, acta2.diferencias), ("borrador", 2, []))
        self.assertTrue(all(x["cuadra"] for x in acta2.conciliacion))
        self.assertEqual({x["cuenta"]: (x["balanza"], x["partidas"]) for x in acta2.conciliacion},
                         {CLIENTES: (f"{datos['CXC']:.2f}",) * 2, IVA_NC: (f"{datos['IVA_CXC']:.2f}",) * 2,
                          PROVEEDORES: (f"{datos['CXP']:.2f}",) * 2, IVA_PP: (f"{datos['IVA_CXP']:.2f}",) * 2})
        with self.ctx():
            self.assertEqual(ActaApertura.objects.get(pk=acta.pk).estado, "sustituida")
            self.assertEqual(Poliza.objects.count(), 0, "Cargar no escribe en el diario")
            self.assertEqual(acta2.resumen["acumulativas"], 1, "La cuenta de mayor 102 no se carga: es la suma de sus subcuentas")
        firmada = firma(self, acta2)
        with self.ctx():
            self.assertEqual(firmada.estado, "firmada")
            p = firmada.poliza
            self.assertEqual((p.tipo, p.fecha_economica, p.periodo), ("apertura", CORTE, "2026-11"))
            self.assertEqual(consultas.saldo(CLIENTES, hasta=CORTE), datos["CXC"])
            self.assertEqual(consultas.saldo(PROVEEDORES, hasta=CORTE), -datos["CXP"])
            self.assertEqual(consultas.saldo(IVA_NC, hasta=CORTE), -datos["IVA_CXC"])
            self.assertEqual(consultas.saldo(IVA_PP, hasta=CORTE), datos["IVA_CXP"])
            self.assertEqual(consultas.saldo(CAPITAL, hasta=CORTE), -datos["capital"])
            self.assertTrue(all(c["coincide"] for c in cartera.verificar_control()))
            self.assertTrue(consultas.balanza(PER).cuadra)
            self.assertEqual(paralelo.etapa()["clave"], "paralelo")
            self.assertIn("CONTPAQi", paralelo.etapa()["oficial"])                       # DEC-01
            eventos = list(Bitacora.objects.filter(evento__in=("APERTURA_CARGADA", "APERTURA_FIRMADA")).values_list("evento", flat=True))
            self.assertEqual(sorted(eventos), ["APERTURA_CARGADA", "APERTURA_CARGADA", "APERTURA_FIRMADA"])

    def test_apertura_de_300_partidas_sin_perder_uuid(self):
        """V-40 · «Apertura por UUID = balanza de CONTPAQi»: 180 por cobrar de 12 clientes y 120 por pagar de 8 proveedores."""
        acta, datos = carga(self, n_cxc=180, n_cxp=120, clientes=12, proveedores=8, banco="250000.00")
        self.assertEqual((acta.estado, len(acta.partidas), acta.sin_uuid), ("borrador", 300, 0))
        self.assertEqual(len(set(datos["uuids"])), 300)
        firmada = firma(self, acta)
        with self.ctx():
            docs = list(DocumentoCartera.objects.all())
            self.assertEqual(len(docs), 300)
            self.assertEqual({str(d.uuid_cfdi) for d in docs}, set(datos["uuids"]), "Ninguna partida perdió su UUID")
            self.assertEqual({d.poliza_id for d in docs}, {firmada.poliza_id})
            self.assertEqual(sum(d.insoluto for d in docs if d.tipo == "CXC"), datos["CXC"])
            self.assertEqual(sum(d.insoluto for d in docs if d.tipo == "CXP"), datos["CXP"])
            self.assertEqual(sum(d.iva_pendiente for d in docs if d.tipo == "CXC"), datos["IVA_CXC"])
            self.assertEqual(consultas.saldo(CLIENTES, hasta=CORTE), datos["CXC"])
            self.assertEqual(consultas.saldo(PROVEEDORES, hasta=CORTE), -datos["CXP"])
            controles = cartera.verificar_control()
            self.assertEqual(len(controles), 20, "Una subcuenta por tercero: 12 clientes y 8 proveedores")
            self.assertTrue(all(c["coincide"] for c in controles))
            self.assertEqual(Tercero.objects.count(), 20)
            b = consultas.balanza(PER)
            self.assertTrue(b.cuadra)
            self.assertEqual(Poliza.objects.count(), 1)
            self.assertEqual(PolizaLinea.objects.count(), 300 + 4, "Una línea por partida más banco, IVA por pagar, IVA no cobrado y capital")
            # Parcialidades: la partida con la mitad cobrada conserva su total y nace con su saldo.
            d = DocumentoCartera.objects.get(folio="A-1006")
            self.assertEqual((d.total, d.insoluto, d.iva, d.iva_pendiente), (D("1166.96"), D("583.48"), D("160.96"), D("80.48")))
            # No hay segunda apertura ni segunda firma.
            self.error("MIG-APERTURA", migracion.cargar, "b.csv", b"x", "p.csv", b"x", CORTE)
        with self.ctx(rol="contador"):
            self.error("MIG-ACTA", migracion.firmar, firmada.id, firmada.hash)

    def test_partidas_sin_uuid_exigen_constancia_del_contador(self):
        """M17 · «Partidas sin UUID (se identifican por folio y tercero con acta)»."""
        acta, datos = carga(self, sin_uuid=("A-1001", "F-2004"))
        self.assertEqual((acta.estado, acta.sin_uuid), ("borrador", 2))
        with self.ctx(rol="contador"):
            self.error("MIG-SIN-UUID", migracion.firmar, acta.id, acta.hash)
            self.error("MIG-SIN-UUID", migracion.firmar, acta.id, acta.hash, "n/a")
            self.assertEqual(Poliza.objects.count(), 0)
        firmada = firma(self, acta, "Facturas de 2019 previas al CFDI 4.0; constan por folio en el auxiliar firmado")
        with self.ctx():
            self.assertEqual(firmada.estado, "firmada")
            self.assertEqual(sorted(DocumentoCartera.objects.filter(uuid_cfdi__isnull=True).values_list("folio", flat=True)), ["A-1001", "F-2004"])
            self.assertEqual(DocumentoCartera.objects.count(), 5)
        # La base no deja firmar un acta con partidas sin UUID y sin nota, ni borrar un acta.
        with self.assertRaises(DatabaseError), transaction.atomic():
            sql_dueno(self.a, "UPDATE @.acta_apertura SET nota_sin_uuid = '' WHERE id = %s", [firmada.id])
        with self.assertRaises(DatabaseError), transaction.atomic():
            sql_dueno(self.a, "DELETE FROM @.acta_apertura")
        with self.assertRaises(DatabaseError), transaction.atomic():
            sql_dueno(self.a, "UPDATE @.acta_apertura SET partidas = '[]'::jsonb WHERE id = %s", [firmada.id])

    def test_el_cobro_de_una_partida_migrada_no_crea_venta(self):
        """M17 · «El cobro de una partida migrada reduce su saldo sin crear venta» y su CFDI no se provisiona de nuevo."""
        # El CFDI de A-1001 ya había entrado antes de la apertura: su propuesta de provisión está viva.
        yo, rcn = (SNO, NOMBRES[SNO]), (RCN, NOMBRES[RCN])
        xml_1001 = xml_cfdi(uuid=uuid_sintetico("MIG/A-1001"), emisor=yo, receptor=rcn, fecha="2026-10-02T10:00:00", serie="A", folio="1001",
                            conceptos=[concepto("Servicio de mantenimiento", "1001.00")])
        with self.ctx():
            previa = registrar_cfdi("A-1001.xml", xml_1001).propuesta
            self.assertIsNotNone(previa)
            self.assertEqual(previa.evento_tipo, "PROVISION")
        acta, datos = carga(self)
        firma(self, acta)
        with self.ctx():
            detenida = Propuesta.objects.get(pk=previa.pk)
            self.assertEqual(detenida.estado, "obsoleta", "La propuesta viva de la partida migrada se detiene")
            self.assertIn("Partida de apertura", detenida.motivo)
            evento = Bitacora.objects.filter(evento="APERTURA_FIRMADA").latest("id")
            self.assertEqual(evento.detalle["propuestas_detenidas"], 1)
            d = DocumentoCartera.objects.get(folio="A-1000")
            self.assertEqual((d.total, d.insoluto, d.iva_pendiente), (D("1160.00"), D("1160.00"), D("160.00")))
            ventas_antes = consultas.saldo(VENTAS)
        cuenta_doc = d.cuenta_id
        r = aplica(self, "MB-90", date(2026, 12, 10), BANCO, [("A-1000", "580.00")])
        with self.ctx():
            d.refresh_from_db()
            self.assertEqual((d.insoluto, d.iva_pendiente), (D("580.00"), D("80.00")))
            lineas = {(l.cuenta_id, l.debe, l.haber) for l in PolizaLinea.objects.filter(poliza_id=r.poliza_id)}
            self.assertEqual(lineas, {(BANCO, D("580.00"), D("0.00")), (cuenta_doc, D("0.00"), D("580.00")),
                                      (IVA_NC, D("80.00"), D("0.00")), (IVA_C, D("0.00"), D("80.00"))})
            self.assertEqual(consultas.saldo(VENTAS), ventas_antes, "El cobro no toca ingresos")
            self.assertEqual(consultas.saldo(VENTAS), D("0.00"))
            self.assertFalse(EventoEconomico.objects.filter(tipo="PROVISION").exists(), "Ninguna venta nueva")
            self.assertEqual(DocumentoCartera.objects.count(), 5)
            # El CFDI de la partida vuelve a entrar (en la descarga del mes): no se provisiona de nuevo.
            xml_1000 = xml_cfdi(uuid=uuid_sintetico("MIG/A-1000"), emisor=yo, receptor=rcn, fecha="2026-09-01T10:00:00", serie="A", folio="1000",
                                conceptos=[concepto("Servicio de mantenimiento", "1000.00")])
            reg = registrar_cfdi("A-1000.xml", xml_1000)
            self.assertIsNone(reg.propuesta)
            self.assertIn("No se provisiona de nuevo (M17)", preparacion.por_que_sin_propuesta(reg.documento))
            self.assertIn("A-1000", preparacion.por_que_sin_propuesta(reg.documento))
            # …y volver a preparar el que estaba detenido tampoco lo revive.
            doc_1001 = Propuesta.objects.get(pk=previa.pk).documento
            self.assertIsNone(preparacion.preparar(doc_1001))
            self.assertFalse(Propuesta.objects.filter(evento_tipo="PROVISION", estado__in=preparacion.VIVAS).exists())
            self.assertTrue(all(c["coincide"] for c in cartera.verificar_control()))

    def test_lo_que_no_se_puede_cargar_se_explica(self):
        balanza, partidas, _ = exportado()
        with self.ctx(rol="fiscalista"):
            self.error("MIG-PERMISO", migracion.cargar, "b.csv", balanza, "p.csv", partidas, CORTE)
            self.assertEqual(Bitacora.objects.filter(evento="PERMISO_DENEGADO").latest("id").detalle, {"permiso": "cargar_migracion"})
        with self.ctx():
            self.error("MIG-CORTE", migracion.cargar, "b.csv", balanza, "p.csv", partidas, date(2026, 11, 29))
            self.error("MIG-FORMATO", migracion.cargar, "b.csv", balanza, "p.csv", b"", CORTE)
            self.error("MIG-FORMATO", migracion.cargar, "b.csv", b"cuenta,nombre\r\n102-01-001,Banco\r\n", "p.csv", partidas, CORTE)
            self.assertFalse(FuenteArchivo.objects.exists(), "Un archivo que no se pudo leer no deja acta")
            # Cuenta sin equivalencia, partida repetida, fecha posterior al corte y balanza descuadrada: acta de diferencias.
            mala = balanza.replace(b"301-01-000,Capital social", b"399-01-000,Capital de otro catalogo")
            repetidas = partidas + partidas.split(b"\r\n")[1] + b"\r\n"
            acta = migracion.cargar("b.csv", mala, "p.csv", repetidas, CORTE)
            self.assertEqual(acta.estado, "con_diferencias")
            self.assertEqual(codigos(acta), ["MIG-CONTROL", "MIG-CUADRE", "MIG-CUENTA", "MIG-REPETIDA"])
            tarde = partidas.replace(b"2026-09-01", b"2026-12-02")
            acta = migracion.cargar("b.csv", balanza, "p.csv", tarde, CORTE)
            self.assertEqual(codigos(acta), ["MIG-CONTROL", "MIG-FECHA"])
            self.assertEqual(len(acta.partidas), 4, "La fila mal formada no entra; las demás sí")
        # Partidas en dólares: se explican y se capturan aparte.
        acta, _ = carga(self, moneda="USD")
        self.assertEqual(codigos(acta), ["MIG-CONTROL", "MIG-MONEDA"])
        # El auxiliar carga, pero firma el contador; y se firma lo que se vio.
        acta, _ = carga(self)
        with self.ctx():
            self.error("MIG-PERMISO", migracion.firmar, acta.id, acta.hash)
        with self.ctx(rol="contador"):
            self.error("MIG-HUELLA", migracion.firmar, acta.id, "0" * 64)
        with self.ctx(rol="contador", periodo="2027-01"):
            self.error("MIG-PERIODO", migracion.firmar, acta.id, acta.hash)
        with self.ctx():
            self.assertEqual(Poliza.objects.count(), 0)

    def test_la_apertura_es_de_su_empresa(self):
        acta, _ = carga(self)
        firma(self, acta)
        with self.ctx(self.b):
            self.assertEqual((ActaApertura.objects.count(), DocumentoCartera.objects.count(), Poliza.objects.count()), (0, 0, 0))
            self.assertEqual(paralelo.etapa()["clave"], "sin_migracion")
        with self.ctx(self.b, rol="contador"):
            self.error("MIG-ACTA", migracion.firmar, acta.id, acta.hash)


# ══════════════════════════════════════════════════════════════════════════════ F12.2 · Paralelo y transición (A27 · §17.2)
def venta(obj, folio, periodo=PER, total="1160.00", base="1000.00", iva="160.00"):
    """Una venta a crédito del mes (la provisión directa: el camino del CFDI ya se probó en F03)."""
    with _ctx(obj, "auxiliar", periodo):
        p = propuesta("diario", date(int(periodo[:4]), int(periodo[5:]), 10), f"Provisión {folio}", ("PROVISION", f"uuid-{folio}", 1, folio),
                      [linea(obj.CXC, debe=total, documento=folio), linea(VENTAS, haber=base), linea(IVA_NC, haber=iva)],
                      evidencia="CFDI de la venta",
                      altas=[dict(tipo="CXC", folio=folio, tercero_id=obj.cli_id, cuenta=obj.CXC, total=total, iva=iva, metodo="PPD")])
        return contabilizar(p, clave_idem=clave_idempotente(SNO, "PROVISION", folio, 1), huella_vista=huella_propuesta(p), rfc_ruta=SNO,
                            periodo=periodo)


@ajustes
@JUNIO
class Paralelo(Nucleo, TestCase):
    @classmethod
    def setUpTestData(cls):
        nucleo(cls)
        acta, cls.datos = carga(cls)
        cls.acta = firma(cls, acta)
        venta(cls, "V-900")
        cls.dic = libera(cls, PER, cls.a)

    def error(self, codigo, fn, *a, **kw):
        with self.assertRaises(paralelo.ErrorParalelo) as cm:
            fn(*a, **kw)
        self.assertEqual(cm.exception.codigo, codigo, cm.exception.mensaje)
        return cm.exception

    def compara(self, periodo=PER, rol="auxiliar", cambios=None, sin=(), saldos=None):
        with self.ctx(rol=rol, periodo=periodo):
            return paralelo.comparar(periodo, "balanza.csv", balanza_contpaqi(periodo, cambios), "documentos.csv",
                                     documentos_contpaqi(periodo, sin, saldos))

    def mes(self, periodo):
        """Un mes completo del paralelo: movimiento, cierre liberado, comparación idéntica y firma del contador."""
        if periodo != PER:
            venta(self, f"V-{periodo}", periodo, "2320.00", "2000.00", "320.00")
            libera(self, periodo, self.a)
        comp = self.compara(periodo)
        with self.ctx(rol="contador", periodo=periodo):
            self.assertEqual(comp.diferencias, [])
            return paralelo.firmar(comp.id, paralelo.estado_de(comp)["huella"])

    def test_el_paralelo_compara_dos_cierres(self):
        with self.ctx(periodo="2027-01"):
            e = self.error("PAR-CIERRE", paralelo.comparar, "2027-01", "b.csv", b"x", "d.csv", b"x")
            self.assertIn("todavía no tiene cierre liberado", e.mensaje)
            self.error("PAR-PERIODO", paralelo.comparar, "2026-11", "b.csv", b"x", "d.csv", b"x")
            self.error("PAR-FORMATO", paralelo.comparar, PER, "b.csv", b"", "d.csv", b"")
        with self.ctx(self.b):
            self.error("PAR-ETAPA", paralelo.comparar, PER, "b.csv", b"x", "d.csv", b"x")
        with self.ctx(rol="fiscalista"):
            self.error("PAR-PERMISO", paralelo.comparar, PER, "b.csv", b"x", "d.csv", b"x")
        with self.ctx():
            self.assertEqual(Comparacion.objects.count(), 0)
            m = paralelo.meses("2027-01")
            self.assertEqual([(x["periodo"], x["marca"]) for x in m], [(PER, "sin comparar"), ("2027-01", "sin cierre liberado")])

    def test_comparacion_identica_se_firma_sin_diferencias(self):
        comp = self.compara()
        with self.ctx(rol="contador"):
            est = paralelo.estado_de(comp)
            self.assertEqual((comp.diferencias, est["firmable"], est["marca"]), ([], True, "listo para firmar"))
            self.assertEqual((comp.cierre_version, comp.cierre_hash), (self.dic.version, self.dic.hash_balanza))
            cuentas = {c[0]: (c[2], c[3], c[4]) for c in comp.cuentas}
            total = self.datos["CXC"] + D("1160.00")
            self.assertEqual(cuentas[CLIENTES], (f"{total:.2f}", f"{total:.2f}", "0.00"), "Las subcuentas de terceros se comparan en su control")
            self.assertNotIn(self.CXC, cuentas)
            self.assertEqual(len(comp.documentos), 6)
            firmada = paralelo.firmar(comp.id, est["huella"])
            self.assertEqual((firmada.estado, firmada.firmada_por), ("firmada", "contador"))
            self.assertEqual(paralelo.firmar(comp.id, "otra").hash_firma, firmada.hash_firma, "Repetir el clic no firma dos veces")
            self.assertEqual(Bitacora.objects.filter(evento="PARALELO_FIRMADO").count(), 1)
            self.assertEqual([m["periodo"] for m in paralelo.racha()], [PER])

    def test_cada_diferencia_se_clasifica_y_el_contador_firma(self):
        """A27 · M17 · «Diferencia → error propio, criterio aprobado, fecha o dato faltante»."""
        # CONTPAQi trae una renta de 500 que el sistema no tiene, V-900 con otro saldo y A-1002 que allá ya se cobró.
        comp = self.compara(cambios={RENTA: "500.00", BANCO: "-500.00"}, sin=("A-1002",), saldos={"V-900": "1000.00"})
        claves = sorted(d["clave"] for d in comp.diferencias)
        uuid_1002 = str(uuid_sintetico("MIG/A-1002"))
        self.assertEqual(claves, sorted([f"C|{BANCO}", f"C|{RENTA}", f"D|{uuid_1002}", f"D|CXC|{RCN}|V-900"]))
        por = {d["clave"]: d for d in comp.diferencias}
        self.assertEqual((por[f"C|{RENTA}"]["contpaqi"], por[f"C|{RENTA}"]["sistema"], por[f"C|{RENTA}"]["diferencia"]), ("500.00", "0.00", "500.00"))
        self.assertEqual(por[f"D|{uuid_1002}"]["descripcion"], "Abierto en el sistema y no en CONTPAQi (CXC)")
        self.assertEqual((por[f"D|CXC|{RCN}|V-900"]["contpaqi"], por[f"D|CXC|{RCN}|V-900"]["sistema"]), ("1000.00", "1160.00"))
        with self.ctx(rol="contador"):
            self.error("PAR-SIN-CLASIFICAR", paralelo.firmar, comp.id, paralelo.estado_de(comp)["huella"])
        with self.ctx():
            self.error("PAR-CRITERIO", paralelo.clasificar, comp.id, f"C|{RENTA}", "criterio_aprobado", "Allá se provisiona la renta")
            self.error("PAR-NOTA", paralelo.clasificar, comp.id, f"C|{RENTA}", "fecha", "corta")
            self.error("PAR-CLASE", paralelo.clasificar, comp.id, f"C|{RENTA}", "redondeo", "Diferencia por redondeo del mes")
            self.error("PAR-DIFERENCIA", paralelo.clasificar, comp.id, "C|999-99-999", "fecha", "No existe esa diferencia aquí")
            paralelo.clasificar(comp.id, f"C|{RENTA}", "error_propio", "Falta registrar la renta de diciembre en el sistema")
            paralelo.clasificar(comp.id, f"C|{BANCO}", "error_propio", "Mismo movimiento: el pago de la renta")
            paralelo.clasificar(comp.id, f"D|{uuid_1002}", "fecha", "CONTPAQi registró el cobro el 31/12; el banco lo trae el 02/01")
            comp = paralelo.clasificar(comp.id, f"D|CXC|{RCN}|V-900", "dato_faltante", "Falta la nota de crédito de 160.00 del cliente")
            self.error("PAR-PERMISO", paralelo.firmar, comp.id, paralelo.estado_de(comp)["huella"])
        with self.ctx(rol="contador"):
            est = paralelo.estado_de(comp)
            self.assertEqual((est["sin_clasificar"], est["por_corregir"], est["firmable"], est["marca"]), (0, 3, False, "3 por corregir"))
            e = self.error("PAR-PENDIENTE", paralelo.firmar, comp.id, est["huella"])
            self.assertIn("no se firma un mes con un error conocido", e.mensaje)
        # Se corrige: CONTPAQi quita la renta mal capturada y manda la nota; se compara de nuevo. Lo que no cambió hereda su clase.
        comp2 = self.compara(sin=("A-1002",))
        self.assertEqual((comp2.version, [d["clave"] for d in comp2.diferencias]), (2, [f"D|{uuid_1002}"]))
        self.assertEqual(comp2.clasificaciones[f"D|{uuid_1002}"]["clase"], "fecha")
        self.assertEqual(comp2.resumen["heredadas"], 1)
        with self.ctx(rol="contador"):
            self.assertEqual(Comparacion.objects.get(pk=comp.pk).estado, "sustituida")
            self.error("PAR-ESTADO", paralelo.clasificar, comp.id, f"C|{RENTA}", "fecha", "La anterior ya no se clasifica")
            est = paralelo.estado_de(comp2)
            self.assertTrue(est["firmable"])
            self.error("PAR-HUELLA", paralelo.firmar, comp2.id, "0" * 64)
            # El contador puede decir «criterio aprobado»; cambia la huella de lo que firma.
            comp2 = paralelo.clasificar(comp2.id, f"D|{uuid_1002}", "criterio_aprobado", "Se reconoce el cobro en la fecha del banco (DEC-32)")
            self.error("PAR-HUELLA", paralelo.firmar, comp2.id, est["huella"])
            firmada = paralelo.firmar(comp2.id, paralelo.estado_de(comp2)["huella"])
            self.assertEqual(firmada.estado, "firmada")
            self.assertTrue(paralelo.estado_de(firmada)["conciliado"])
            self.error("PAR-ESTADO", paralelo.clasificar, comp2.id, f"D|{uuid_1002}", "fecha", "Ya firmada, no se clasifica")
            self.assertEqual(Bitacora.objects.filter(evento="DIFERENCIA_CLASIFICADA").count(), 5)
        # La base tampoco deja mover lo firmado.
        with self.assertRaises(DatabaseError), transaction.atomic():
            sql_dueno(self.a, "UPDATE @.comparacion SET clasificaciones = '{}'::jsonb WHERE id = %s", [comp2.id])
        with self.assertRaises(DatabaseError), transaction.atomic():
            sql_dueno(self.a, "DELETE FROM @.comparacion")

    def test_seis_cierres_conciliados_respaldo_restaurado_y_decision_del_socio(self):
        """§17.2 · A52 · DEC-01: seis cierres conciliados → acta de transición con la firma del contador y la decisión del socio."""
        for p in MESES[:5]:
            self.mes(p)
        with self.ctx(rol="contador", periodo="2027-05"):
            req = paralelo.requisitos()
            self.assertEqual((req["van"], req["requeridos"], req["cumple"]), (5, 6, False))
            e = self.error("PAR-REQUISITOS", paralelo.proponer_transicion)
            self.assertIn("Van 5 de 6 cierres conciliados", e.mensaje)
        self.mes(MESES[5])
        with self.ctx(rol="contador", periodo="2027-05"):
            e = self.error("PAR-REQUISITOS", paralelo.proponer_transicion)
            self.assertIn("respaldo de la empresa restaurado con éxito", e.mensaje)
        # Una restauración con diferencias no cuenta; una exitosa, sí (la prueba real está en la clase Salida).
        base = dict(empresa=self.a, archivo="respaldo_SNO2001019X1_x.tar.gz", huella="a" * 64, conteos={"poliza": 8}, originales=14, por="socio")
        PruebaRestauracion.objects.create(ok=False, firma="valida", errores=["La póliza D-03 no cuadra"], **base)
        with self.ctx(rol="contador", periodo="2027-05"):
            self.error("PAR-REQUISITOS", paralelo.proponer_transicion)
        PruebaRestauracion.objects.create(ok=True, firma="valida", bitacora_cabeza="b" * 64, **base)
        with self.ctx(periodo="2027-05"):
            self.error("PAR-PERMISO", paralelo.proponer_transicion)
        # Dos personas: quien propone no decide.
        with self.ctx(usuario_=self.socio, rol="contador", periodo="2027-05"):
            acta = paralelo.proponer_transicion()
            self.assertEqual((acta.estado, acta.oficial_desde, [c["periodo"] for c in acta.cierres]), ("propuesta", "2027-06", MESES))
            self.error("PAR-PROPUESTA", paralelo.proponer_transicion)
        with self.ctx(rol="contador", periodo="2027-05"):
            self.error("PAR-PERMISO", paralelo.decidir_transicion, acta.id, True, "", acta.hash)
        with self.ctx(rol="socio", periodo="2027-05"):
            self.error("PAR-FIRMAS", paralelo.decidir_transicion, acta.id, True, "", acta.hash)
        with self.assertRaises(DatabaseError), transaction.atomic():
            sql_dueno(self.a, "UPDATE @.acta_transicion SET estado = 'aprobada', decidida_por = propuesta_por, decidida_en = now() WHERE id = %s",
                      [acta.id])
        with self.ctx(usuario_=self.contador, rol="socio", periodo="2027-05"):
            self.error("PAR-NOTA", paralelo.decidir_transicion, acta.id, False, "no", acta.hash)
            rechazada = paralelo.decidir_transicion(acta.id, False, "La propuso el socio: debe firmarla el contador", acta.hash)
            self.assertEqual(rechazada.estado, "rechazada")
            self.assertEqual(paralelo.etapa()["clave"], "paralelo")
        with self.ctx(rol="contador", periodo="2027-05"):
            acta = paralelo.proponer_transicion()
            self.assertEqual((acta.version, acta.propuesta_por, acta.restauracion["polizas"]), (2, "contador", 8))
        with self.ctx(rol="socio", periodo="2027-05"):
            self.error("PAR-HUELLA", paralelo.decidir_transicion, acta.id, True, "", "0" * 64)
            aprobada = paralelo.decidir_transicion(acta.id, True, "", acta.hash)
            self.assertEqual((aprobada.estado, aprobada.decidida_por), ("aprobada", "socio"))
            e = paralelo.etapa()
            self.assertEqual(e["clave"], "transicion")
            self.assertIn("Este sistema, desde junio 2027", e["oficial"])
            texto = paralelo.texto_acta(aprobada)
            self.assertIn("ACTA DE TRANSICIÓN v2", texto)
            self.assertIn("Cierres conciliados y firmados (6):", texto)
            self.assertIn("Propone (contador): contador", texto)
            self.assertIn("Aprueba (socio): socio", texto)
            self.assertEqual(len(paralelo.meses()), 6, "Desde la transición ya no hay meses de paralelo")
            self.error("PAR-ACTA", paralelo.decidir_transicion, acta.id, True, "", acta.hash)
            eventos = list(Bitacora.objects.filter(evento__startswith="TRANSICION_").order_by("id").values_list("evento", flat=True))
            self.assertEqual(eventos, ["TRANSICION_PROPUESTA", "TRANSICION_RECHAZADA", "TRANSICION_PROPUESTA", "TRANSICION_APROBADA"])
        with self.ctx(rol="contador", periodo="2027-06"):
            self.error("PAR-ETAPA", paralelo.comparar, "2027-06", "b.csv", b"x", "d.csv", b"x")
            self.error("PAR-ETAPA", paralelo.proponer_transicion)
        # Un acta decidida no se mueve ni se borra.
        with self.assertRaises(DatabaseError), transaction.atomic():
            sql_dueno(self.a, "UPDATE @.acta_transicion SET oficial_desde = '2027-01' WHERE id = %s", [aprobada.id])
        with self.assertRaises(DatabaseError), transaction.atomic():
            sql_dueno(self.a, "DELETE FROM @.acta_transicion")


# ══════════════════════════════════════════════════════════════════════════════ F12.4 · Nómina externa (M33 · A30 · V-16)
SUELDOS, PATRONALES, ISR_SAL, CUOTAS, POR_PAGAR = "601-21-000", "601-22-000", "216-01-000", "205-10-000", "205-11-000"
Q1, Q2 = "NOM-2026-12-Q1", "NOM-2026-12-Q2"
MOVS = [("M-N1", "2026-12-15", "DISPERSION NOMINA Q1", "25000.00", "0"), ("M-N2", "2026-12-16", "DISPERSION NOMINA", "25000.00", "0"),
        ("M-N3", "2026-12-30", "DISPERSION NOMINA Q2 PARCIAL", "18000.00", "0")]


def resumen_csv(percepciones="30000.00", patronales="6000.00", isr="3200.00", obreras="1800.00", neto="25000.00", otras=None):
    return (f"concepto,importe\r\nPercepciones,{percepciones}\r\nCuotas patronales,{patronales}\r\nISR retenido,{isr}\r\n"
            f"Cuotas obreras,{obreras}\r\n" + (f"Otras deducciones,{otras}\r\n" if otras else "") + f"Neto a pagar,{neto}\r\n").encode("utf8")


def cuentas_de_nomina(obj):
    """Lo que hace el contador una vez: da de alta las cuentas de la nómina y las liga a su función."""
    with _ctx(obj, "contador"):
        for codigo, nombre in ((SUELDOS, "Sueldos y salarios"), (PATRONALES, "Cuotas patronales"), (ISR_SAL, "ISR retenido por salarios"),
                               (CUOTAS, "Cuotas de seguridad social por pagar"), (POR_PAGAR, "Sueldos por pagar")):
            catalogo.crear_cuenta(codigo=codigo, nombre=nombre)
        for funcion, cuenta in (("nomina.sueldos", SUELDOS), ("nomina.cuotas_patronales", PATRONALES), ("nomina.isr_retenido", ISR_SAL),
                                ("nomina.cuotas_por_pagar", CUOTAS), ("nomina.por_pagar", POR_PAGAR)):
            preparacion.definir_funcion(funcion, cuenta, "Criterio del contador, 01/12/2026")


@ajustes
class NominaDeFuera(Nucleo, TestCase):
    @classmethod
    def setUpTestData(cls):
        nucleo(cls)
        cuentas_de_nomina(cls)
        with _ctx(cls, "contador"):
            bancos.alta_cuenta_bancaria(BANCO, "BBVA", "BBVA ···4471", "4471")
        with _ctx(cls, "auxiliar"):
            cls.val(cls, cls.pol(cls, [linea(BANCO, debe="100000.00"), linea(CAPITAL, haber="100000.00")], tipo="apertura", fecha=CORTE,
                                 evento=("APERTURA", PER, 1, "Apertura")))
            bancos.importar_corte(CuentaBancaria.objects.get(cuenta_id=BANCO), "bbva_dic.csv",
                                  estado_csv(MOVS, "100000.00", fecha_ini="2026-12-01", fecha_fin="2026-12-31"))

    def error(self, codigo, fn, *a, clase=nomina.ErrorNomina, **kw):
        with self.assertRaises(clase) as cm:
            fn(*a, **kw)
        self.assertEqual(cm.exception.codigo, codigo, cm.exception.mensaje)
        return cm.exception

    def registra(self, clave=Q1, fecha=date(2026, 12, 15), **kw):
        with self.ctx(rol="contador"):
            return nomina.registrar_resumen(clave, fecha, "Primera quincena de diciembre 2026", f"{clave}.csv", resumen_csv(**kw))

    def aprueba(self, n):
        with self.ctx(rol="contador"):
            return nomina.aprobar(n.id, nomina.ficha(n)["huella"])[1]

    def identifica(self, mov, clave, rol="auxiliar"):
        with self.ctx(rol=rol):
            return bancos.identificar(MovimientoBancario.objects.get(mov_id=mov), "nomina", clave=clave,
                                      evidencia="Layout de dispersión del cliente")

    def publica(self, r):
        with self.ctx():
            prop = Propuesta.objects.get(pk=r.propuesta.pk)
            self.assertFalse(prop.pendiente, prop.pendiente)
            return self.val(prop.contenido, clave=prop.clave_idem, huella=prop.hash)

    def test_solo_totales_y_acceso_por_rol(self):
        """V-16 · «Sólo totales; acceso por rol»: un archivo con datos por persona se rechaza y no se guarda."""
        por_persona = "nombre,rfc,concepto,importe\r\nJuan Pérez,PEPJ800101AB1,Percepciones,15000.00\r\n".encode("utf8")
        renglones = "concepto,importe\r\nPercepciones,30000.00\r\nJuan Pérez López,12000.00\r\nNeto a pagar,30000.00\r\n".encode("utf8")
        with self.ctx(rol="contador"):
            fecha = date(2026, 12, 15)
            e = self.error("NOM-PERSONA", nomina.registrar_resumen, Q1, fecha, "Primera quincena", "q1.csv", por_persona)
            self.assertIn("únicamente totales (V-16)", e.mensaje)
            self.error("NOM-PERSONA", nomina.registrar_resumen, Q1, fecha, "Primera quincena", "q1.csv", renglones)
            e = self.error("NOM-CUADRE", nomina.registrar_resumen, Q1, fecha, "Primera quincena", "q1.csv", resumen_csv(neto="25000.01"))
            self.assertIn("diferencia (0.01)", e.mensaje)
            self.error("NOM-CLAVE", nomina.registrar_resumen, "Q1", fecha, "Primera quincena", "q1.csv", resumen_csv())
            self.error("NOM-FECHA", nomina.registrar_resumen, Q1, date(2027, 1, 15), "Primera quincena", "q1.csv", resumen_csv())
            self.error("NOM-IMPORTE", nomina.registrar_resumen, Q1, fecha, "Primera quincena", "q1.csv", resumen_csv(isr="-3200.00"))
            self.assertFalse(FuenteArchivo.objects.filter(origen="nomina_resumen").exists(), "Lo rechazado no se conserva")
            self.assertEqual(NominaExterna.objects.count(), 0)
        for rol in ("auxiliar", "fiscalista"):
            with self.ctx(rol=rol):
                self.error("NOM-PERMISO", nomina.registrar_resumen, Q1, date(2026, 12, 15), "Primera quincena", "q1.csv", resumen_csv())
                self.assertEqual(Bitacora.objects.filter(evento="PERMISO_DENEGADO").latest("id").detalle, {"permiso": "registrar_nomina"})
        n = self.registra()
        with self.ctx(rol="contador"):
            self.assertEqual((n.percepciones, n.cuotas_patronales, n.isr_retenido, n.cuotas_obreras, n.neto),
                             (D("30000.00"), D("6000.00"), D("3200.00"), D("1800.00"), D("25000.00")))
            self.assertTrue(nomina.integra(n))
            self.error("NOM-DUPLICADA", nomina.registrar_resumen, Q1, date(2026, 12, 15), "Primera quincena", "q1.csv", resumen_csv())
            self.assertEqual(nomina.estado_de(n)["clave"], "registrada")
        with self.ctx():
            self.error("NOM-PERMISO", nomina.aprobar, n.id, "x")
            self.error("NOM-PERMISO", nomina.retirar, n.id, "No corresponde a esta empresa")
        # La base no deja un resumen que no cuadre ni borrar uno.
        with self.assertRaises(DatabaseError), transaction.atomic():
            sql_dueno(self.a, "UPDATE @.nomina_externa SET neto = neto + 1")
        with self.assertRaises(DatabaseError), transaction.atomic():
            sql_dueno(self.a, "DELETE FROM @.nomina_externa")

    def test_sin_provision_el_egreso_queda_en_conciliacion(self):
        """M33 · «Sin provisión → queda en conciliación; no se duplica gasto»."""
        e = self.error("NOM-SIN-PROVISION", self.identifica, "M-N1", Q1, clase=bancos.ErrorBanco)
        self.assertIn("se queda en conciliación", e.mensaje)
        n = self.registra()                                 # registrado pero sin aprobar: sigue sin provisión
        self.error("NOM-SIN-PROVISION", self.identifica, "M-N1", Q1, clase=bancos.ErrorBanco)
        self.error("NOM-CLAVE", self.identifica, "M-N1", None, clase=bancos.ErrorBanco)
        with self.ctx(rol="contador"):
            self.assertFalse(LayoutVersion.objects.exists())
            self.assertFalse(Propuesta.objects.exists())
            self.assertEqual(consultas.saldo(SUELDOS), D("0.00"))
            self.assertEqual(Poliza.objects.count(), 1)
            # Y el gasto no entra por el banco: el desglose a la cuenta de sueldos no se admite para «nómina».
            with self.assertRaises(bancos.ErrorBanco) as cm:
                bancos.identificar(MovimientoBancario.objects.get(mov_id="M-N1"), "nomina", clave=Q1, desglose=[(SUELDOS, "25000.00", "Nómina")],
                                   evidencia="Layout del cliente")
            self.assertEqual(cm.exception.codigo, "NOM-SIN-PROVISION")
            retirada = nomina.retirar(n.id, "Se cargó el resumen de otra empresa")
            self.assertEqual(nomina.estado_de(retirada)["clave"], "retirada")
            self.error("NOM-RETIRADA", nomina.aprobar, n.id, "x")

    def test_una_dispersion_de_25000_liquida_el_pasivo_una_sola_vez(self):
        """M33 · A30: el contador aprueba la provisión, el layout identifica la dispersión y el egreso liquida el pasivo."""
        n = self.registra()
        with self.ctx(rol="contador"):
            f = nomina.ficha(n)
            self.assertEqual([(l["cuenta"], str(l.get("debe") or ""), str(l.get("haber") or "")) for l in f["contenido"]["lineas"]],
                             [(SUELDOS, "30000.00", ""), (PATRONALES, "6000.00", ""), (ISR_SAL, "", "3200.00"), (CUOTAS, "", "7800.00"),
                              (POR_PAGAR, "", "25000.00")])
            self.error("NOM-POLIZA", nomina.aprobar, n.id, "0" * 64)
            self.assertEqual(Poliza.objects.count(), 1)
        r = self.aprueba(n)
        self.assertTrue(r.nuevo)
        self.assertFalse(self.aprueba(n).nuevo, "Aprobar dos veces no provisiona dos veces")
        with self.ctx(rol="contador"):
            self.assertEqual((consultas.saldo(SUELDOS), consultas.saldo(PATRONALES), consultas.saldo(POR_PAGAR)),
                             (D("30000.00"), D("6000.00"), D("-25000.00")))
            e = nomina.estado_de(n)
            self.assertEqual((e["clave"], e["por_pagar"], e["dispersado"]), ("provisionada", D("25000.00"), D("0.00")))
            self.assertEqual(nomina.abiertas(), [dict(clave=Q1, fecha=date(2026, 12, 15), por_pagar=D("25000.00"))])
            self.error("NOM-PROVISIONADA", nomina.retirar, n.id, "Ya no se puede retirar con provisión")
        with self.assertRaises(DatabaseError), transaction.atomic():
            sql_dueno(self.a, "UPDATE @.nomina_externa SET estado = 'retirada', motivo_retiro = 'por fuera' WHERE clave = %s", [Q1])
        # El layout identifica la dispersión: M-N1 de 25,000.00 contra NOM-2026-12-Q1.
        ident_1 = self.identifica("M-N1", Q1)
        # Otro egreso igual, con la misma clave, antes de publicar el primero: el pasivo ya está comprometido.
        e = self.error("NOM-LIQUIDADA", self.identifica, "M-N2", Q1, clase=bancos.ErrorBanco)
        self.assertIn("la liquidó una vez", e.mensaje)
        pago = self.publica(ident_1)
        with self.ctx(rol="contador"):
            self.assertEqual({(l.cuenta_id, l.debe, l.haber, l.documento) for l in PolizaLinea.objects.filter(poliza_id=pago.poliza_id)},
                             {(POR_PAGAR, D("25000.00"), D("0.00"), Q1), (BANCO, D("0.00"), D("25000.00"), "M-N1")})
            e = nomina.estado_de(n)
            self.assertEqual((e["clave"], e["por_pagar"], e["dispersado"], len(e["dispersiones"])), ("liquidada", D("0.00"), D("25000.00"), 1))
            self.assertEqual(nomina.abiertas(), [])
            self.assertEqual(consultas.saldo(POR_PAGAR), D("0.00"))
            self.assertEqual(consultas.saldo(SUELDOS), D("30000.00"), "El egreso no duplica el gasto")
        # Con el primero ya en libros, el segundo sigue sin poder liquidar la misma nómina…
        self.error("NOM-LIQUIDADA", self.identifica, "M-N2", Q1, clase=bancos.ErrorBanco)
        # …y aunque alguien arme la póliza a mano, contabilizar() no deja pagar de más el pasivo.
        with self.ctx(rol="contador"):
            p = self.pol([linea(POR_PAGAR, debe="25000.00", documento=Q1), linea(BANCO, haber="25000.00")], tipo="egreso",
                         fecha=date(2026, 12, 16), concepto="Segunda dispersión de la misma nómina")
            x = self.assertRechazo("C10", None, p)
            self.assertIn(f"La nómina {Q1} quedaría pagada de más por 25,000.00", x.mensaje)
            self.assertEqual(Poliza.objects.count(), 3, "Apertura, provisión y una sola dispersión")
            self.assertEqual(consultas.saldo(BANCO), D("75000.00"))

    def test_dispersion_parcial_y_egreso_que_excede(self):
        n = self.registra(Q2, date(2026, 12, 30))
        self.aprueba(n)
        self.publica(self.identifica("M-N3", Q2))
        with self.ctx(rol="contador"):
            e = nomina.estado_de(n)
            self.assertEqual((e["clave"], e["por_pagar"], e["dispersado"]), ("parcial", D("7000.00"), D("18000.00")))
        e = self.error("NOM-EXCEDE", self.identifica, "M-N2", Q2, clase=bancos.ErrorBanco)
        self.assertIn("tiene 7,000.00 por pagar y el egreso es de 25,000.00", e.mensaje)

    def test_falta_la_cuenta_de_funcion(self):
        """Las cuentas de la nómina las define el contador: sin la de un total con importe no hay póliza que aprobar."""
        n = self.registra(otras="500.00", neto="24500.00")
        with self.ctx(rol="contador"):
            f = nomina.ficha(n)
            self.assertIsNone(f["contenido"])
            self.assertIn("«nomina.otras_deducciones»", f["falta"])
            self.error("NOM-FUNCION", nomina.aprobar, n.id, "x")
            self.assertEqual(Poliza.objects.count(), 1)
            catalogo.crear_cuenta(codigo="205-12-000", nombre="Otras deducciones por pagar")
            preparacion.definir_funcion("nomina.otras_deducciones", "205-12-000", "Criterio del contador, 15/12/2026")
            self.assertTrue(nomina.aprobar(n.id, nomina.ficha(n)["huella"])[1].nuevo)
            self.assertEqual((consultas.saldo("205-12-000"), consultas.saldo(POR_PAGAR)), (D("-500.00"), D("-24500.00")))


# ══════════════════════════════════════════════════════════════════════════════ F12.3 · Respaldo y salida (M18 · RQ-38)
@ajustes
class Salida(Nucleo, TransactionTestCase):
    def setUp(self):
        nucleo(self)
        self.tmp = Path(tempfile.mkdtemp(prefix="f12-"))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)
        eliminar_todas_las_estructuras()

    def libro(self):
        """Empresa A con apertura migrada (5 partidas con UUID), un cobro y una póliza de diario; empresa B con una póliza."""
        acta, datos = carga(self)
        firma(self, acta)
        aplica(self, "MB-90", date(2026, 12, 10), BANCO, [("A-1000", "580.00")])
        with self.ctx():
            self.val(self.simple("1200.00"))
        with self.ctx(self.b):
            self.val(self.simple("777.00"), empresa=self.b)
        return datos

    def foto(self, empresa):
        with self.ctx(empresa):
            return dict(polizas=Poliza.objects.count(), lineas=PolizaLinea.objects.count(), documentos=DocumentoCartera.objects.count(),
                        saldos=sorted((d.folio, str(d.uuid_cfdi), d.insoluto) for d in DocumentoCartera.objects.all()),
                        originales=FuenteArchivo.objects.count(), cabeza=Bitacora.objects.latest("id").hash,
                        balanza=[(r.codigo, r.final) for r in consultas.balanza(PER).renglones])

    def test_restauracion_completa_de_un_rfc(self):
        """M18 · «Recuperar un solo RFC»: cuadran diario, documentos y permisos; la otra empresa no se toca."""
        self.libro()
        antes_a, antes_b = self.foto(self.a), self.foto(self.b)
        asignaciones = sorted(Asignacion.objects.filter(empresa=self.a).values_list("usuario__username", "rol"))
        self.assertEqual((antes_a["polizas"], antes_a["documentos"]), (3, 5))
        prueba = salida.probar_restauracion(self.a, self.socio, destino=self.tmp)
        self.assertTrue(prueba.ok, prueba.errores)
        self.assertEqual((prueba.firma, prueba.conteos["poliza"], prueba.conteos["documento_cartera"], prueba.por), ("valida", 3, 5, "socio"))
        self.assertEqual(prueba.bitacora_cabeza, antes_a["cabeza"])
        self.assertEqual(BitacoraDespacho.objects.filter(evento="RESTAURACION_PROBADA").count(), 1)
        self.assertEqual(self.foto(self.a), antes_a, "La restauración de prueba no toca la base de trabajo")
        with self.ctx(rol="contador"):
            self.assertEqual(paralelo.restauracion_exitosa().id, prueba.id, "La empresa ve la constancia de su restauración")
        with self.ctx(self.b, rol="contador"):
            self.assertIsNone(paralelo.restauracion_exitosa(), "…y no la de otra empresa")
        # Se pierde la empresa A y se recupera sólo ese RFC desde su respaldo.
        archivo = self.tmp / prueba.archivo
        with connection.cursor() as c:
            c.execute(f"DROP SCHEMA {ident(self.a.esquema)} CASCADE")
        r = restaurar(archivo)
        self.assertEqual((r["rfc"], r["firma"]), (SNO, "valida"))
        self.assertTrue(esquema_al_dia(self.a))
        self.assertEqual(self.foto(self.a), antes_a, "Diario, documentos, originales y bitácora quedan como estaban")
        self.assertEqual(self.foto(self.b), antes_b, "La otra empresa no cambió")
        self.assertEqual(sorted(Asignacion.objects.filter(empresa=self.a).values_list("usuario__username", "rol")), asignaciones)
        with self.ctx():
            self.assertTrue(all(c["coincide"] for c in cartera.verificar_control()))
            self.assertEqual(consultas.verificar_saldos(), [])
            self.assertEqual(ActaApertura.objects.get().estado, "firmada")
            # Permisos de base: el rol web sigue sin escribir el diario y el servicio contable sigue publicando.
            with self.assertRaises(DatabaseError) as cm, transaction.atomic(), connection.cursor() as c:
                c.execute("UPDATE poliza SET concepto = 'x'")
            self.assertIn("permission denied", str(cm.exception))
            self.assertTrue(self.val(self.simple("50.00")).nuevo)
        # Un respaldo de otra empresa no sirve como prueba de ésta; uno alterado no se da por exitoso.
        with self.assertRaises(salida.SalidaInvalida):
            salida.probar_restauracion(self.b, self.socio, archivo=archivo)

    def test_expediente_de_salida_verificable(self):
        """RQ-38 · «Expediente de salida verificable por RFC, con manifiesto y huellas»."""
        self.libro()
        archivo = salida.expediente_de_salida(self.a, self.socio, destino=self.tmp)
        self.assertTrue(archivo.name.startswith(f"expediente_salida_{SNO}_"))
        self.assertEqual(oct(archivo.stat().st_mode)[-3:], "600")
        v = salida.verificar_expediente(archivo)
        self.assertTrue(v["ok"], v["errores"])
        self.assertEqual((v["rfc"], v["firma"]), (SNO, "valida"))
        self.assertEqual((v["conteos"]["polizas"], v["conteos"]["documentos_cartera"], v["conteos"]["originales"]), (3, 5, 2))
        self.assertEqual(v["conteos"]["permisos"], Asignacion.objects.filter(empresa=self.a).count())
        with zipfile.ZipFile(archivo) as z:
            nombres = set(z.namelist())
            self.assertTrue({"LEEME.txt", "manifiesto.json", "firma.txt", "contabilidad/catalogo.csv", "contabilidad/polizas.csv",
                             "contabilidad/polizas_lineas.csv", "cartera/documentos.csv", "cartera/aplicaciones.csv", "fiscal/comprobantes.csv",
                             "terceros.csv", "bitacora.csv", "permisos.csv", "originales/indice.csv"} <= nombres, sorted(nombres))
            self.assertTrue(any(n.startswith("respaldo/respaldo_") for n in nombres))
            self.assertTrue(any(n.startswith("contabilidad/balanza_") for n in nombres))
            polizas = z.read("contabilidad/polizas.csv").decode("utf-8-sig")
            docs = z.read("cartera/documentos.csv").decode("utf-8-sig")
            todo = b"".join(z.read(n) for n in nombres if n.endswith((".csv", ".txt", ".json")))
        self.assertIn("AP-00,apertura,2026-11-30", polizas)
        self.assertIn(str(uuid_sintetico("MIG/A-1002")), docs)
        self.assertNotIn(b"MIC180522AB3", todo, "El expediente de una empresa no trae nada de otra")
        ev = BitacoraDespacho.objects.filter(evento="EXPEDIENTE_SALIDA").get()
        self.assertEqual((ev.detalle["rfc"], ev.detalle["archivo"]), (SNO, archivo.name))
        self.assertEqual([x["clase"] for x in salida.archivos_de(self.a, self.tmp)], ["expediente"])
        self.assertEqual(salida.archivos_de(self.b, self.tmp), [])
        # Un expediente alterado se detecta: un importe cambiado en el diario exportado.
        alterado = self.tmp / "alterado.zip"
        with zipfile.ZipFile(archivo) as z, zipfile.ZipFile(alterado, "w") as w:
            for n in z.namelist():
                dato = z.read(n)
                if n == "contabilidad/polizas_lineas.csv":
                    dato = dato.replace(b"1200.00", b"1900.00", 1)
                w.writestr(n, dato)
        v = salida.verificar_expediente(alterado)
        self.assertFalse(v["ok"])
        self.assertIn("La huella de contabilidad/polizas_lineas.csv no coincide con el manifiesto.", v["errores"])
        # …y uno con el manifiesto rehecho ya no trae la firma del despacho.
        rehecho = self.tmp / "rehecho.zip"
        with zipfile.ZipFile(archivo) as z, zipfile.ZipFile(rehecho, "w") as w:
            for n in z.namelist():
                dato = z.read(n)
                if n == "manifiesto.json":
                    dato = dato.replace(b'"generado_por": "socio"', b'"generado_por": "otro"')
                w.writestr(n, dato)
        self.assertEqual(salida.verificar_expediente(rehecho)["firma"], "invalida")
        with self.assertRaises(salida.SalidaInvalida):
            salida.verificar_expediente(io.BytesIO(b"no es un zip"))

    def test_panel_de_respaldos_del_socio(self):
        """M18 · «Panel de respaldos y restauraciones de prueba»: sólo el socio; cada acción queda en la bitácora del despacho."""
        self.libro()
        panel = self.tmp / "panel"                         # el directorio de respaldos de la suite lo comparten otras pruebas
        panel.mkdir()
        with self.settings(RESPALDOS_DIR=panel):
            self._panel()

    def _panel(self):
        self.assertEqual(cliente(self.contador).get("/despacho/respaldos/").status_code, 403)
        self.assertEqual(cliente(self.contador).post("/despacho/respaldos/", {"rfc": SNO, "accion": "probar"}).status_code, 403)
        self.assertEqual(PruebaRestauracion.objects.count(), 0)
        c = cliente(self.socio)
        r = c.get("/despacho/respaldos/")
        self.assertContains(r, "sin probar")
        self.assertContains(cliente(self.socio).get("/"), 'id="liga_respaldos"')
        self.assertNotContains(cliente(self.contador).get("/"), 'id="liga_respaldos"')
        r = c.post("/despacho/respaldos/", {"rfc": SNO, "accion": "probar"}, follow=True)
        self.assertContains(r, "Restauración de prueba de SNO2001019X1 exitosa")
        self.assertContains(r, "✓ exitosa")
        prueba = PruebaRestauracion.objects.get()
        self.assertTrue(prueba.ok)
        r = c.post("/despacho/respaldos/", {"rfc": SNO, "accion": "expediente"}, follow=True)
        self.assertContains(r, "Expediente de salida de SNO2001019X1 armado y verificado")
        nombres = [a["nombre"] for a in salida.archivos_de(self.a)]
        self.assertEqual(sorted(a["clase"] for a in salida.archivos_de(self.a)), ["expediente", "respaldo"])
        for n in nombres:
            d = c.get(f"/despacho/respaldos/{n}/descargar/")
            self.assertEqual(d.status_code, 200)
            self.assertIn(n, d["Content-Disposition"])
            d.close()
            self.assertEqual(cliente(self.contador).get(f"/despacho/respaldos/{n}/descargar/").status_code, 403)
        self.assertEqual(c.get("/despacho/respaldos/respaldo_XXX010101AAA_1.tar.gz/descargar/").status_code, 404)
        self.assertEqual(c.get("/despacho/respaldos/..%2Fmanage.py/descargar/").status_code, 404)
        self.assertContains(c.post("/despacho/respaldos/", {"rfc": "NOEXISTE", "accion": "probar"}, follow=True), "La empresa no existe.")
        eventos = list(BitacoraDespacho.objects.filter(evento__in=("RESTAURACION_PROBADA", "EXPEDIENTE_SALIDA", "RESPALDO_DESCARGADO",
                                                                   "PERMISO_DENEGADO")).values_list("evento", flat=True))
        self.assertEqual((eventos.count("RESTAURACION_PROBADA"), eventos.count("EXPEDIENTE_SALIDA"), eventos.count("RESPALDO_DESCARGADO")),
                         (1, 1, 2))
        self.assertGreaterEqual(eventos.count("PERMISO_DENEGADO"), 4)

    def test_respaldo_trae_las_tablas_del_paralelo(self):
        self.libro()
        archivo = respaldar(self.a, self.tmp)
        from despacho.respaldo import verificar_respaldo
        v = verificar_respaldo(archivo)
        self.assertTrue(v["ok"], v["errores"])
        self.assertEqual((v["conteos"]["acta_apertura"], v["conteos"]["comparacion"], v["conteos"]["acta_transicion"],
                          v["conteos"]["nomina_externa"]), (1, 0, 0, 0))


# ══════════════════════════════════════════════════════════════════════════════ Pantallas
def archivo(nombre, contenido):
    return SimpleUploadedFile(nombre, contenido, content_type="text/csv")


@ajustes
@JUNIO
class Pantallas(Nucleo, TestCase):
    @classmethod
    def setUpTestData(cls):
        nucleo(cls)
        cuentas_de_nomina(cls)

    def setUp(self):
        self.url = f"/e/{SNO}/{PER}"
        self.aux, self.con, self.soc, self.fis = (cliente(u) for u in (self.aux_a, self.contador, self.socio, self.fiscal))

    def test_apertura_comparacion_y_firma_desde_la_pantalla(self):
        r = self.aux.get(f"{self.url}/paralelo/")
        self.assertContains(r, 'id="etapa_sin_migracion"')
        self.assertContains(r, 'id="form_apertura"')
        self.assertNotContains(self.fis.get(f"{self.url}/paralelo/"), 'id="form_apertura"')
        self.assertEqual(self.aux.get(f"{self.url}/paralelo/mes/").status_code, 404)
        self.assertEqual(self.aux.get(f"{self.url}/paralelo/plantilla/partidas.csv").content.decode(),
                         "tipo,rfc,nombre,folio,uuid,fecha,vence,total,saldo,iva,iva pendiente,metodo\r\n")
        self.assertEqual(self.aux.get(f"{self.url}/paralelo/plantilla/otra.csv").status_code, 404)
        # El auxiliar carga con un centavo de diferencia: acta de diferencias.
        balanza, partidas, _ = exportado(descuadre="0.01")
        r = self.aux.post(f"{self.url}/paralelo/accion/", {"accion": "cargar_apertura", "corte": "2026-11-30", "balanza": archivo("b.csv", balanza),
                                                           "partidas": archivo("p.csv", partidas)}, follow=True)
        self.assertContains(r, "Acta de diferencias v1")
        self.assertContains(r, "✗ no cuadra")
        self.assertContains(r, "MIG-CONTROL")
        self.assertNotContains(self.con.get(f"{self.url}/paralelo/"), 'id="form_firmar_apertura"')
        # Corregido: cuadra al centavo; el auxiliar no ve la firma, el contador sí (y sólo en el primer periodo).
        balanza, partidas, _ = exportado()
        r = self.aux.post(f"{self.url}/paralelo/accion/", {"accion": "cargar_apertura", "corte": "2026-11-30", "balanza": archivo("b.csv", balanza),
                                                           "partidas": archivo("p.csv", partidas)}, follow=True)
        self.assertContains(r, "Σ partidas = saldo de control, al centavo")
        self.assertContains(r, 'id="firma_del_contador"')
        self.assertContains(r, 'id="etapa_apertura"')
        self.assertContains(self.con.get(f"/e/{SNO}/2027-01/paralelo/"), 'id="firma_en_su_periodo"')
        r = self.con.get(f"{self.url}/paralelo/")
        self.assertContains(r, 'id="form_firmar_apertura"')
        with self.ctx():
            acta = migracion.acta_en_curso()
        mala = self.con.post(f"{self.url}/paralelo/accion/", {"accion": "firmar_apertura", "acta": acta.id, "huella": "0" * 64}, follow=True)
        self.assertContains(mala, "MIG-HUELLA")
        r = self.aux.post(f"{self.url}/paralelo/accion/", {"accion": "firmar_apertura", "acta": acta.id, "huella": acta.hash}, follow=True)
        self.assertContains(r, "MIG-PERMISO")
        r = self.con.post(f"{self.url}/paralelo/accion/", {"accion": "firmar_apertura", "acta": acta.id, "huella": acta.hash}, follow=True)
        self.assertContains(r, "Acta de apertura v2 firmada: póliza AP-00 con 5 partidas")
        self.assertContains(r, 'id="acta_firmada"')
        self.assertContains(r, "El libro oficial sigue en CONTPAQi")
        self.assertContains(r, "0 de 6")
        self.assertNotContains(r, 'id="form_apertura"')
        # El mes: sin cierre no hay comparación; con cierre, se compara, se clasifica y firma el contador.
        self.assertContains(self.aux.get(f"{self.url}/paralelo/mes/"), 'id="sin_cierre"')
        libera(self, PER, self.a)
        r = self.aux.get(f"{self.url}/paralelo/mes/")
        self.assertContains(r, "Sin comparar.")
        with self.ctx():
            b, d = balanza_contpaqi(PER, {RENTA: "500.00", BANCO: "-500.00"}), documentos_contpaqi(PER)
        r = self.aux.post(f"{self.url}/paralelo/accion/", {"accion": "comparar", "balanza": archivo("b.csv", b), "documentos": archivo("d.csv", d)},
                          follow=True)
        self.assertContains(r, "2 diferencia(s); cada una se clasifica con su nota")
        self.assertContains(r, "2 diferencias por clasificar")
        self.assertNotContains(r, '<option value="criterio_aprobado"')
        self.assertContains(self.con.get(f"{self.url}/paralelo/mes/"), '<option value="criterio_aprobado"')
        with self.ctx():
            comp = paralelo.vigente(PER)
        for cuenta in (RENTA, BANCO):
            r = self.aux.post(f"{self.url}/paralelo/accion/", {"accion": "clasificar", "comparacion": comp.id, "clave": f"C|{cuenta}", "clase": "fecha",
                                                               "nota": "CONTPAQi registró la renta de enero en diciembre"}, follow=True)
            self.assertContains(r, "Diferencia clasificada como «fecha»")
        self.assertContains(r, 'id="firma_el_contador"')
        r = self.con.get(f"{self.url}/paralelo/mes/")
        self.assertContains(r, 'id="form_firmar_mes"')
        with self.ctx():
            huella = paralelo.estado_de(paralelo.vigente(PER))["huella"]
        r = self.con.post(f"{self.url}/paralelo/accion/", {"accion": "firmar_mes", "comparacion": comp.id, "huella": huella}, follow=True)
        self.assertContains(r, "conciliado y firmado por contador: van 1 cierre(s) del paralelo")
        self.assertContains(r, 'id="firmado"')
        r = self.soc.get(f"{self.url}/paralelo/")
        self.assertContains(r, "1 de 6")
        self.assertContains(r, "conciliado y firmado")
        self.assertNotContains(r, 'id="form_proponer"')
        self.assertEqual(self.soc.get(f"{self.url}/paralelo/transicion/99/acta.txt").status_code, 404)
        # Otra empresa no ve nada de ésta, ni se entra a ésta sin asignación.
        self.assertEqual(self.aux.get(f"/e/MIC180522AB3/{PER}/paralelo/").status_code, 404)
        self.assertContains(cliente(self.aux_b).get(f"/e/MIC180522AB3/{PER}/paralelo/"), 'id="etapa_sin_migracion"')

    def test_nomina_solo_la_ven_contador_y_socio(self):
        for c in (self.aux, self.fis):
            self.assertEqual(c.get(f"{self.url}/nomina/").status_code, 403)
            self.assertEqual(c.post(f"{self.url}/nomina/accion/", {"accion": "registrar"}).status_code, 403)
            self.assertNotContains(c.get(f"{self.url}/"), f"{self.url}/nomina/")
        self.assertContains(self.con.get(f"{self.url}/"), f"{self.url}/nomina/")
        r = self.soc.get(f"{self.url}/nomina/")
        self.assertContains(r, 'id="sin_nominas"')
        self.assertNotContains(r, 'id="form_registrar"')
        self.assertContains(self.con.get(f"{self.url}/nomina/"), 'id="form_registrar"')
        por_persona = "nombre,concepto,importe\r\nJuan Pérez,Percepciones,15000.00\r\n".encode("utf8")
        datos = {"accion": "registrar", "clave": Q1, "fecha": "2026-12-15", "descripcion": "Primera quincena de diciembre 2026"}
        r = self.con.post(f"{self.url}/nomina/accion/", dict(datos, resumen=archivo("q1.csv", por_persona)), follow=True)
        self.assertContains(r, "NOM-PERSONA")
        r = self.con.post(f"{self.url}/nomina/accion/", dict(datos, resumen=archivo("q1.csv", resumen_csv())), follow=True)
        self.assertContains(r, f"Resumen de {Q1} registrado: sólo totales")
        self.assertContains(r, f'id="propuesta_{Q1}"')
        self.assertContains(r, "Sin provisión")
        with self.ctx(rol="contador"):
            n = NominaExterna.objects.get()
            huella = nomina.ficha(n)["huella"]
        r = self.con.post(f"{self.url}/nomina/accion/", {"accion": "aprobar", "nomina": n.id, "huella": huella}, follow=True)
        self.assertContains(r, f"Provisión de {Q1} publicada con la póliza D-01")
        self.assertContains(r, "Provisionada, por dispersar")
        self.assertContains(r, 'id="tabla_abiertas"')
        r = self.con.post(f"{self.url}/nomina/accion/", {"accion": "aprobar", "nomina": n.id, "huella": huella}, follow=True)
        self.assertContains(r, "ya estaba publicada (D-01)")
        self.assertNotContains(self.soc.get(f"{self.url}/nomina/"), f'id="form_retirar_{Q1}"')
        with self.ctx(rol="contador"):
            self.assertEqual(Poliza.objects.count(), 1)
            self.assertEqual(Bitacora.objects.filter(evento="PERMISO_DENEGADO", detalle__permiso="ver_nomina").count(), 4)
