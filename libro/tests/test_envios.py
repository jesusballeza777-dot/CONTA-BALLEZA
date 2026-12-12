"""F10 · DIOT y contabilidad electrónica (biblia §3.1 N-09, N-10 · M14 · A25 · V-08 · V-09 · DEC-03 · DEC-40).

Pruebas obligatorias de la ficha, por el camino real (cada póliza con su decisión, cierre liberado por el contador):
  · XSD en verde: catálogo, balanza, pólizas, auxiliar de cuentas y auxiliar de folios validan contra el Anexo 24 v1.3.
  · XML = balanza (V-08): el XML ya escrito dice lo mismo que la balanza congelada del cierre; si no, no se genera.
  · DIOT = papel de IVA (V-09): 1,591.45 de diciembre V4 al centavo, por tercero; si no cuadra, no se genera.
  · Balanza reabierta → complementaria con fecha de modificación; la versión presentada se conserva con su acuse.

Nada se presenta desde la aplicación: se genera un archivo, una persona lo presenta fuera y se registra su acuse.
"""
import hashlib
import inspect
import shutil
import tempfile
from datetime import date
from decimal import Decimal as D
from pathlib import Path
from unittest import mock

from django.db import transaction
from django.db.utils import DatabaseError
from django.test import TestCase, override_settings
from lxml import etree

from despacho.respaldo import TABLAS
from despacho.servicios import asignar
from libro import cierre, consultas, diot, electronica, envios, fiscal, views_envios
from libro.diot import ErrorDiot
from libro.envios import ErrorEnvio
from libro.models import AcuseEnvio, Bitacora, Cuenta, EfectoExterno, EnvioSat, Poliza, Tercero
from libro.sintetico import NOMBRES, SERVICIOS_REGIO, concepto, uuid_sintetico, xml_cfdi

from .base import BANCO, MIC, PER, SNO, Nucleo, ajustes, cliente, sql_dueno
from .test_bancos_dicv4 import dicv4
from .test_cartera import _ctx, aplica, diciembre, entra, valida
from .test_cierre import A9, GASTO, S, f9001, libera, publica
from .test_fiscal import firmar_todo

HOY = override_settings(FECHA_OPERATIVA="2027-01-08")
B = f"/e/{MIC}/{PER}"
ORDEN = dict(tipo="AF", numero="ABC1234567/26")
NS = "{http://www.sat.gob.mx/esquemas/ContabilidadE/1_3/%s}"


def raiz(xml):
    return etree.fromstring(xml)


class Base(Nucleo):
    def con(self, rol="contador", periodo=PER, empresa=None):
        return _ctx(self, rol, periodo, empresa or self.b)

    def assertError(self, codigo, fn, *a, clase=ErrorEnvio, **k):
        with self.assertRaises(clase) as cm:
            fn(*a, **k)
        self.assertEqual(cm.exception.codigo, codigo, cm.exception.mensaje)
        return cm.exception

    def barrera(self, empresa, sql, params=None):
        with self.assertRaises(DatabaseError), transaction.atomic():
            sql_dueno(empresa, sql, params)

    def revisa_iva(self, empresa=None):
        with self.con("fiscalista", empresa=empresa):
            return fiscal.revisar("iva", PER, fiscal.papel("iva", PER)["hash"])


# ════════════════════════════════════════════════════════════════════════════ Anexo 24 · XSD en verde y XML = balanza
@ajustes
@HOY
class ContabilidadElectronica(Base, TestCase):
    @classmethod
    def setUpTestData(cls):
        dicv4(cls)
        asignar(cls.fiscal, cls.b, "fiscalista", cls.socio, desde=date(2025, 1, 1))

    def test_xsd_en_verde_los_cinco_documentos_del_anexo_24(self):
        libera(self)
        with self.con("fiscalista"):
            archivos = {}
            for clase, sol in (("catalogo", None), ("balanza", None), ("polizas", ORDEN), ("auxiliar_cuentas", ORDEN), ("auxiliar_folios", ORDEN)):
                p = envios.preparar(clase, PER, sol)
                self.assertEqual((p["lista"], p["errores"], p["detienen"], p["cuadra"]), (True, [], [], True), clase)
                self.assertEqual(electronica.validar(clase, p["contenido"]), [], f"{clase}: XSD en verde")
                self.assertEqual(p["esquema_hash"], hashlib.sha256((electronica.RAIZ / "ContabilidadE/1_3" / electronica.DOCUMENTOS[clase]["xsd"]).read_bytes()).hexdigest())
                archivos[clase] = p
            self.assertEqual({c: p["nombre_archivo"] for c, p in archivos.items()},
                             {"catalogo": f"{MIC}202612CT.xml", "balanza": f"{MIC}202612BN.xml", "polizas": f"{MIC}202612PL.xml",
                              "auxiliar_cuentas": f"{MIC}202612XC.xml", "auxiliar_folios": f"{MIC}202612XF.xml"})
            for clase, p in archivos.items():
                r = raiz(p["contenido"])
                self.assertEqual((r.get("Version"), r.get("RFC"), r.get("Mes"), r.get("Anio")), ("1.3", MIC, "12", "2026"), clase)
                # DEC-03 · el archivo sale sin sello: la e.firma no se custodia; firma quien presenta, en el portal.
                self.assertEqual((r.get("Sello"), r.get("noCertificado"), r.get("Certificado")), (None, None, None))
            cat = raiz(archivos["catalogo"]["contenido"])
            self.assertEqual((len(cat), archivos["catalogo"]["resumen"]["cuentas"]), (Cuenta.objects.count(), Cuenta.objects.count()))
            banco = next(x for x in cat if x.get("NumCta") == BANCO)
            self.assertEqual((banco.get("CodAgrup"), banco.get("SubCtaDe"), banco.get("Nivel"), banco.get("Natur")), ("102.01", "102-01-000", "3", "D"))
            self.assertEqual({x.get("Natur") for x in cat}, {"D", "A"})
            self.assertEqual((raiz(archivos["balanza"]["contenido"]).get("TipoEnvio"), raiz(archivos["balanza"]["contenido"]).get("FechaModBal")), ("N", None))
            pl = raiz(archivos["polizas"]["contenido"])
            self.assertEqual((pl.get("TipoSolicitud"), pl.get("NumOrden"), pl.get("NumTramite"), len(pl)), ("AF", "ABC1234567/26", None, 30))
            # Un XML alterado no pasa el esquema: agrupador fuera del catálogo del SAT, naturaleza inválida, RFC ausente.
            xml = archivos["catalogo"]["contenido"]
            self.assertTrue(electronica.validar("catalogo", xml.replace(b'CodAgrup="102.01"', b'CodAgrup="999.99"')))
            self.assertTrue(electronica.validar("catalogo", xml.replace(b'Natur="D"', b'Natur="X"', 1)))
            self.assertTrue(electronica.validar("balanza", archivos["balanza"]["contenido"].replace(f'RFC="{MIC}"'.encode(), b"")))
            self.assertTrue(electronica.validar("balanza", b"<esto no es xml"))
            # Solicitud a requerimiento: tipo y número con su forma; la devolución lleva número de trámite.
            for mala in (None, dict(tipo="ZZ", numero="ABC1234567/26"), dict(tipo="AF", numero="DE202612345678"), dict(tipo="DE", numero="ABC1234567/26")):
                p = envios.preparar("polizas", PER, mala)
                self.assertEqual((p["lista"], len(p["detienen"])), (False, 1), mala)
            p = envios.preparar("auxiliar_folios", PER, dict(tipo="de", numero="de202612345678"))
            r = raiz(p["contenido"])
            self.assertEqual((p["lista"], r.get("TipoSolicitud"), r.get("NumTramite"), r.get("NumOrden")), (True, "DE", "DE202612345678", None))

    def test_el_esquema_guardado_tiene_huella_y_uno_alterado_no_valida(self):
        man = electronica.manifiesto()
        self.assertEqual(len(man["archivos"]), 6)
        self.assertTrue(all(e["integro"] and len(e["sha256"]) == 64 and e["url_oficial"].startswith("http://www.sat.gob.mx/esquemas/ContabilidadE/1_3/")
                            for e in electronica.esquemas()))
        self.assertIn("coteja", man["advertencia"])
        libera(self)
        with tempfile.TemporaryDirectory() as tmp:
            copia = Path(tmp) / "esquemas_sat"
            shutil.copytree(electronica.RAIZ, copia)
            xsd = copia / "ContabilidadE/1_3/BalanzaComprobacion/BalanzaComprobacion_1_3.xsd"
            xsd.write_bytes(xsd.read_bytes().replace(b'use="required" fixed="1.3"', b'use="optional" fixed="1.3"'))
            with mock.patch.object(electronica, "RAIZ", copia), self.con("fiscalista"):
                self.assertFalse(all(e["integro"] for e in electronica.esquemas()))
                p = envios.preparar("balanza", PER)
                self.assertEqual((p["lista"], p["contenido"]), (False, None))
                self.assertIn("no es el del manifiesto", p["detienen"][0])
                self.assertError("ENV-DETENIDO", envios.generar, "balanza", PER)
                self.assertEqual(EnvioSat.objects.count(), 0)

    def test_v08_el_xml_es_la_balanza_del_cierre_o_no_se_genera(self):
        with self.con("fiscalista"):
            # Sin cierre liberado no hay balanza XML: la contabilidad electrónica sale del libro cerrado. El catálogo sí.
            p = envios.preparar("balanza", PER)
            self.assertEqual((p["lista"], p["contenido"]), (False, None))
            self.assertIn("no tiene un cierre liberado", p["detienen"][0])
            x = self.assertError("ENV-DETENIDO", envios.generar, "balanza", PER)
            self.assertIn("no se genera", x.mensaje)
            self.assertEqual((EnvioSat.objects.count(), Bitacora.objects.filter(evento="ENVIO_DETENIDO").count()), (0, 1))
            self.assertTrue(envios.preparar("catalogo", PER)["lista"])
            self.assertEqual(envios.estado("balanza", PER)["marca"], "Sin generar")
        c = libera(self)
        with self.con("fiscalista"):
            p = envios.preparar("balanza", PER)
            self.assertEqual([x["cuadra"] for x in p["cuadre"]], [True] * 7)
            self.assertEqual((p["cuadre"][0]["xml"], p["cuadre"][1]["xml"], p["cuadre"][3]["xml"]), ("179077.04", "179077.04", "134180.00"))
            # Comprobación independiente: del XML ya escrito a la balanza congelada, cuenta por cuenta, con el signo de su naturaleza.
            en_xml = {e.get("NumCta"): e for e in raiz(p["contenido"])}
            nat = dict(Cuenta.objects.values_list("codigo", "naturaleza"))
            for codigo, inicial, debe, haber, final in c.balanza["renglones"]:
                s = 1 if nat[codigo] == "deudora" else -1
                e = en_xml[codigo]
                self.assertEqual((D(e.get("SaldoIni")), D(e.get("Debe")), D(e.get("Haber")), D(e.get("SaldoFin"))),
                                 (s * D(inicial), D(debe), D(haber), s * D(final)), codigo)
            self.assertEqual(len(c.balanza["renglones"]), 31)
            hojas = {r[0]: D(r[4]) for r in c.balanza["renglones"]}
            self.assertEqual((en_xml["102-00-000"].get("SaldoFin"), sum(v for k, v in hojas.items() if k.startswith("102-"))), ("69354.00", D("69354.00")),
                             "la cuenta de mayor suma sus subcuentas")
            self.assertNotIn("102-00-000", hojas)
            self.assertEqual(en_xml["201-00-000"].get("SaldoFin"), "4760.00", "una acreedora con saldo acreedor va en positivo")
            self.assertEqual(sum(D(e.get("Debe")) for k, e in en_xml.items() if nat[k] and Cuenta.objects.get(pk=k).nivel == 1), D("179077.04"))
            # Un XML que no dice lo que la balanza no se genera (V-08): se altera un importe al escribirlo.
            real = electronica.xml_balanza

            def alterado(*a, **k):
                xml, resumen = real(*a, **k)
                return xml.replace(b'Debe="85120.00"', b'Debe="85120.01"'), resumen

            with mock.patch.object(electronica, "xml_balanza", alterado):
                malo = envios.preparar("balanza", PER)
                self.assertEqual((malo["errores"], malo["cuadra"], malo["lista"]), ([], False, False), "pasa el XSD pero no cuadra")
                x = self.assertError("ENV-CUADRE", envios.generar, "balanza", PER)
                self.assertIn("no cuadra con su origen", x.mensaje)
            self.assertEqual((EnvioSat.objects.count(), Bitacora.objects.filter(evento="ENVIO_DETENIDO").count()), (0, 2))
            e = envios.generar("balanza", PER)
            self.assertEqual((e.version, e.estado, e.tipo_envio, e.fecha_modificacion, e.generado_por, e.generado_rol, e.nombre_archivo),
                             (1, "generado", "N", None, "fiscal", "fiscalista", f"{MIC}202612BN.xml"))
            self.assertEqual((e.hash, e.bytes, e.origen, e.esquema), (hashlib.sha256(bytes(e.contenido)).hexdigest(), len(bytes(e.contenido)),
                                                                     dict(cierre_version=1, hash_balanza=c.hash_balanza), electronica.ESQUEMA))
            self.assertEqual(bytes(e.contenido), p["contenido"])
            self.assertEqual(envios.generar("balanza", PER).id, e.id, "generar otra vez lo mismo no crea otra versión")
            self.assertEqual((EnvioSat.objects.count(), Bitacora.objects.filter(evento="ENVIO_GENERADO").count()), (1, 1))
            self.assertEqual((envios.estado("balanza", PER)["marca"], envios.integro(e)), ("Generado v1", True))
            # Pólizas y auxiliar de cuentas: sus cargos y abonos son los movimientos de la balanza.
            pl = envios.preparar("polizas", PER, ORDEN)
            self.assertEqual((pl["resumen"]["polizas"], pl["resumen"]["debe"], pl["resumen"]["haber"], pl["cuadra"]), (30, "179077.04", "179077.04", True))
            t = NS % "PolizasPeriodo"
            xml = raiz(pl["contenido"])
            self.assertEqual(sum(D(x.get("Debe")) for x in xml.iter(t + "Transaccion")), D("179077.04"))
            self.assertEqual(len(list(xml.iter(t + "CompNal"))), pl["resumen"]["comprobantes"])
            folios = [x.get("NumUnIdenPol") for x in xml]
            self.assertEqual((len(folios), len(set(folios))), (30, 30), "cada póliza con su identificador único")
            ax = envios.preparar("auxiliar_cuentas", PER, ORDEN)
            bal = {r.codigo: r for r in consultas.balanza(PER).renglones}
            for cta in raiz(ax["contenido"]):
                r = bal[cta.get("NumCta")]
                s = 1 if r.naturaleza == "deudora" else -1
                self.assertEqual((D(cta.get("SaldoIni")), D(cta.get("SaldoFin")), sum(D(d.get("Debe")) for d in cta), sum(D(d.get("Haber")) for d in cta)),
                                 (s * r.inicial, s * r.final, r.debe, r.haber), cta.get("NumCta"))
            fo = envios.preparar("auxiliar_folios", PER, ORDEN)
            self.assertEqual((fo["resumen"]["comprobantes"], fo["cuadra"]), (pl["resumen"]["comprobantes"], True))
            a = envios.generar("polizas", PER, ORDEN)
            self.assertEqual((a.variante, a.solicitud, a.tipo_envio, a.version), ("ABC1234567/26", ORDEN, None, 1))
            otra = envios.generar("polizas", PER, dict(tipo="FC", numero="XYZ7654321/27"))
            self.assertEqual((otra.version, EnvioSat.objects.filter(clase="polizas").exclude(estado="sustituido").count()), (1, 2),
                             "cada requerimiento lleva su propio archivo")
        # Permisos: el auxiliar no genera ni descarga; el socio descarga.
        with self.con("auxiliar"):
            self.assertError("ENV-PERMISO", envios.generar, "catalogo", PER)
            self.assertError("ENV-PERMISO", envios.descargar, e.id)
            self.assertEqual(Bitacora.objects.filter(evento="PERMISO_DENEGADO", detalle__permiso="generar_envio").count(), 1)
        with self.con("socio"):
            self.assertEqual(bytes(envios.descargar(e.id).contenido), p["contenido"])
            self.assertEqual(Bitacora.objects.filter(evento="ENVIO_DESCARGADO").count(), 1)
        # Aislamiento: en la otra empresa esos archivos no existen.
        with _ctx(self, "contador", PER, self.a):
            self.assertEqual(EnvioSat.objects.count(), 0)
            self.assertError("ENV-ARCHIVO", envios.descargar, e.id)

    def test_balanza_reabierta_sale_complementaria_con_fecha_de_modificacion(self):
        libera(self)
        with self.con():
            cat = envios.generar("catalogo", PER)
            e1 = envios.generar("balanza", PER)
            self.assertEqual((e1.tipo_envio, e1.nombre_archivo), ("N", f"{MIC}202612BN.xml"))
            for malo in (("", date(2027, 1, 20), "Lic. Robles"), ("BAL-2701-0045", None, "Lic. Robles"), ("BAL-2701-0045", date(2027, 1, 20), "")):
                self.assertError("ENV-ACUSE", envios.registrar_acuse, e1.id, *malo)
            self.assertError("ENV-ACUSE", envios.registrar_acuse, 999999, "X", date(2027, 1, 20), "Lic. Robles")
        with self.con("auxiliar"):
            self.assertError("ENV-PERMISO", envios.registrar_acuse, e1.id, "BAL-2701-0045", date(2027, 1, 20), "Lic. Robles")
        with self.con():
            a = envios.registrar_acuse(e1.id, "BAL-2701-0045", date(2027, 1, 20), "Lic. Robles")
            self.assertEqual(envios.registrar_acuse(e1.id, "BAL-2701-0045", date(2027, 1, 20), "Lic. Robles").id, a.id, "repetir no duplica")
            self.assertError("ENV-ACUSE", envios.registrar_acuse, e1.id, "BAL-OTRO", date(2027, 1, 21), "Lic. Robles")
            envios.registrar_acuse(cat.id, "CAT-2701-0044", date(2027, 1, 20), "Lic. Robles")
            self.assertEqual((EnvioSat.objects.get(pk=e1.pk).estado, AcuseEnvio.objects.count(), envios.estado("balanza", PER)["marca"]),
                             ("presentado", 2, "Presentado v1"))
            # DEC-40 · la balanza enviada es un efecto externo; el catálogo no lleva cifras del periodo.
            ef = EfectoExterno.objects.get()
            self.assertEqual((ef.clase, ef.periodo, "BAL-2701-0045" in ef.referencia), ("balanza_enviada", PER, True))
            self.assertEqual(Bitacora.objects.filter(evento="ACUSE_ENVIO").count(), 2)
            self.assertEqual(Poliza.objects.exclude(tipo="apertura").count(), 30, "registrar el acuse no contabiliza nada")
        with self.con("auxiliar"):
            r = cierre.solicitar_reapertura(PER, "Llegó F-9001 de STM fechada el 28/12", "CFDI F-9001 por 2,320.00", "Resultado −2,000.00")
            self.assertEqual((r.requiere_socio, [x["clase"] for x in r.efectos]), (True, ["balanza_enviada"]))
        with self.con():
            cierre.autorizar_reapertura(r.id)
        with self.con("socio"):
            self.assertEqual(cierre.cofirmar_reapertura(r.id).estado, "reabierta")
        with self.con():
            p = envios.preparar("balanza", PER)
            self.assertEqual((p["lista"], p["contenido"]), (False, None), "con el periodo reabierto no sale nada")
            self.assertEqual(envios.estado("balanza", PER)["marca"], "Presentado v1 · el libro cambió")
        publica(self, f9001(self))
        v2 = libera(self)
        with self.con():
            p = envios.preparar("balanza", PER)
            hoy = date(2027, 1, 8)                                     # la fecha operativa de la prueba
            self.assertEqual((p["lista"], p["tipo_envio"], p["fecha_modificacion"], p["nombre_archivo"], p["errores"]),
                             (True, "C", hoy, f"{MIC}202612BC.xml", []), "balanza reabierta → complementaria con fecha de modificación")
            self.assertError("ENV-MOTIVO", envios.generar, "balanza", PER)
            e2 = envios.generar("balanza", PER, motivo="Reapertura por F-9001: cierre v2")
            r = raiz(bytes(e2.contenido))
            self.assertEqual((e2.version, e2.tipo_envio, e2.fecha_modificacion, e2.estado, e2.motivo, e2.origen),
                             (2, "C", hoy, "generado", "Reapertura por F-9001: cierre v2", dict(cierre_version=2, hash_balanza=v2.hash_balanza)))
            self.assertEqual((r.get("TipoEnvio"), r.get("FechaModBal")), ("C", hoy.isoformat()))
            self.assertEqual(electronica.validar("balanza", bytes(e2.contenido)), [])
            # La complementaria trae justo lo que cambió: F-9001 (2,000.00 de gasto, 320.00 de IVA por acreditar, 2,320.00 por pagar).
            antes = {x.get("NumCta"): x for x in raiz(bytes(e1.contenido))}
            cambios = {x.get("NumCta"): (D(x.get("Debe")) - D(antes[x.get("NumCta")].get("Debe")), D(x.get("Haber")) - D(antes[x.get("NumCta")].get("Haber")))
                       for x in r if (x.get("Debe"), x.get("Haber")) != (antes[x.get("NumCta")].get("Debe"), antes[x.get("NumCta")].get("Haber"))}
            hojas = {k: v for k, v in cambios.items() if k in (GASTO, A9, S)}
            self.assertEqual(hojas, {GASTO: (D("2000.00"), D("0.00")), A9: (D("320.00"), D("0.00")), S: (D("0.00"), D("2320.00"))})
            self.assertEqual({v for k, v in cambios.items() if k not in hojas} <= set(hojas.values()), True, "las demás son sus cuentas de mayor")
            # La versión presentada se conserva íntegra, con su acuse, y queda «sustituido».
            e1.refresh_from_db()
            self.assertEqual((e1.estado, e1.acuse.folio, envios.integro(e1), raiz(bytes(e1.contenido)).get("TipoEnvio")),
                             ("sustituido", "BAL-2701-0045", True, "N"))
            self.assertEqual([(v.version, v.estado, v.tipo_envio) for v in envios.versiones(PER, "balanza")], [(2, "generado", "C"), (1, "sustituido", "N")])
            self.assertError("ENV-ACUSE", envios.registrar_acuse, e1.id, "BAL-TARDE", date(2027, 2, 1), "Lic. Robles")
            envios.registrar_acuse(e2.id, "BAL-2702-0007", date(2027, 2, 3), "Lic. Robles")
            self.assertEqual(EfectoExterno.objects.filter(clase="balanza_enviada").count(), 2)
        b = self.b
        # Barreras de la base: lo generado no se edita ni se borra; «presentado» exige acuse; el acuse no se toca.
        self.barrera(b, "UPDATE @.envio_sat SET contenido = 'x'::bytea, bytes = 1")
        self.barrera(b, "UPDATE @.envio_sat SET cuadre = '[]'::jsonb")
        self.barrera(b, "UPDATE @.envio_sat SET estado = 'generado'")
        self.barrera(b, "DELETE FROM @.envio_sat")
        self.barrera(b, "TRUNCATE @.envio_sat CASCADE")
        self.barrera(b, "UPDATE @.acuse_envio SET folio = 'OTRO'")
        self.barrera(b, "DELETE FROM @.acuse_envio")
        fila = ("INSERT INTO @.envio_sat (periodo, clase, variante, version, estado, tipo_envio, fecha_modificacion, nombre_archivo, contenido, bytes, hash, "
                "esquema, esquema_hash, origen, cuadre, generado_por, generado_rol) VALUES ('2026-12', %s, %s, %s, %s, %s, %s, 'X.xml', 'abc'::bytea, 3, %s, "
                "'e', %s, '{}', '[]', 'x', %s)")
        h = hashlib.sha256(b"abc").hexdigest()
        self.barrera(b, fila, ["diot", "", 1, "presentado", None, None, h, "a" * 64, "contador"])               # nace «generado»
        self.barrera(b, fila, ["diot", "", 1, "generado", None, None, "b" * 64, "a" * 64, "contador"])          # la huella es la del contenido
        self.barrera(b, fila, ["diot", "", 1, "generado", None, None, h, "a" * 64, "auxiliar"])                 # sólo contador o fiscalista
        self.barrera(b, fila, ["balanza", "", 9, "generado", "C", None, h, "a" * 64, "contador"])               # complementaria sin fecha
        self.barrera(b, fila, ["polizas", "", 1, "generado", None, None, h, "a" * 64, "contador"])              # a requerimiento sin su número
        sql_dueno(b, fila, ["diot", "", 1, "generado", None, None, h, "a" * 64, "contador"])
        self.barrera(b, "UPDATE @.envio_sat SET estado = 'presentado' WHERE clase = 'diot'")                     # «presentado» exige acuse
        self.barrera(b, fila, ["diot", "", 2, "generado", None, None, h, "a" * 64, "contador"])                 # una sola vigente
        self.assertTrue({"envio_sat", "acuse_envio"} <= set(TABLAS), "el respaldo del RFC los lleva")


# ════════════════════════════════════════════════════════════════════════════ DIOT = papel de IVA (V-09) · diciembre V4
@ajustes
@HOY
class DiotDicV4(Base, TestCase):
    @classmethod
    def setUpTestData(cls):
        dicv4(cls)
        asignar(cls.fiscal, cls.b, "fiscalista", cls.socio, desde=date(2025, 1, 1))

    def clasifica(self):
        with self.con():
            for rfc, operacion in (("FLI140505EE5", "02"), ("RIG130404DD4", "02")):
                diot.clasificar_tercero(Tercero.objects.get(rfc=rfc).id, "04", operacion)

    def test_v09_diot_igual_al_papel_de_iva_1591_45(self):
        firmar_todo(self, empresa=self.b)
        with self.con("fiscalista"):
            d = diot.preparar(PER)
            self.assertEqual((d["lista"], d["papel"], d["detienen"][0]["clave"]), (False, None, "papel"))
            self.assertIn("no está revisado", envios.preparar("diot", PER)["detienen"][0])
            self.assertError("ENV-DETENIDO", envios.generar, "diot", PER)
        v = self.revisa_iva()
        with self.con("fiscalista"):
            d = diot.preparar(PER)
            self.assertEqual(sorted(f["clave"] for f in d["detienen"]),
                             sorted(["sin_tercero"] + [f"clasificar|{Tercero.objects.get(rfc=r).id}" for r in ("FLI140505EE5", "RIG130404DD4")]))
            self.assertEqual((d["cuadra"], d["lista"]), (True, False), "cuadra con el papel, pero hay decisiones pendientes: no se genera")
            # El tipo de tercero y de operación se capturan una vez en el tercero (M03): contador o fiscalista, con coherencia.
            fli = Tercero.objects.get(rfc="FLI140505EE5")
            self.assertEqual((fli.diot_tipo_tercero, diot.propuesta_tipo(fli)), (None, "04"))
            for malo in (("99", "02"), ("04", "99"), ("15", "87"), ("04", "07"), ("04", "")):
                self.assertError("DIOT-TERCERO", diot.clasificar_tercero, fli.id, *malo, clase=ErrorDiot)
            self.assertError("DIOT-TERCERO", diot.clasificar_tercero, 999999, "04", "02", clase=ErrorDiot)
        with self.con("auxiliar"):
            self.assertError("DIOT-PERMISO", diot.clasificar_tercero, fli.id, "04", "02", clase=ErrorDiot)
        self.clasifica()
        self.clasifica()
        with self.con():
            self.assertEqual(Bitacora.objects.filter(evento="TERCERO_DIOT").count(), 2, "capturar lo mismo otra vez no deja otro evento")
            # Los renglones sin tercero los decide el fiscalista, con motivo.
            self.assertError("DIOT-PERMISO", diot.resolver, PER, "sin_tercero", "global", "Gastos menores con tarjeta y caja", clase=ErrorDiot)
        with self.con("fiscalista"):
            self.assertError("DIOT-FALTANTE", diot.resolver, PER, "sin_tercero", "otra", "Gastos menores", clase=ErrorDiot)
            self.assertError("DIOT-FALTANTE", diot.resolver, PER, "no_existe", "global", "Gastos menores", clase=ErrorDiot)
            self.assertError("DIOT-MOTIVO", diot.resolver, PER, "sin_tercero", "global", "no", clase=ErrorDiot)
            diot.resolver(PER, "sin_tercero", "global", "Tarjeta, caja chica y comisión: gastos menores sin CFDI de tercero")
            d = diot.preparar(PER)
            self.assertEqual((d["lista"], d["detienen"], d["papel"]["version"], d["papel"]["hash"]), (True, [], 1, v.hash))
            # V-09 · universo idéntico al papel: 7 renglones del papel, 1,591.45 al centavo, por tercero.
            papel = fiscal.papel("iva", PER)
            self.assertEqual([(c["xml"], c["libro"], c["cuadra"]) for c in d["cuadre"]],
                             [("1591.45", "1591.45", True), ("488.00", "488.00", True), ("7", "7", True)])
            self.assertEqual((papel["cifras"]["pagado"], papel["cifras"]["acreditable"], papel["cifras"]["diferido"]), ("1591.45", "488.00", "1103.45"))
            self.assertEqual([(g["nombre"], g["rfc"], g["tipo_tercero"], g["tipo_operacion"], str(g["valor"]), str(g["iva"]), str(g["iva_acreditable"]),
                               str(g["iva_diferido"]), len(g["partidas"])) for g in d["renglones"]],
                             [("Ferretería Lincoln", "FLI140505EE5", "04", "02", "1000.00", "160.00", "160.00", "0.00", 1),
                              ("Proveedor global", "", "15", "87", "2050.00", "328.00", "328.00", "0.00", 4),
                              ("Refacciones Ind. Guadalupe", "RIG130404DD4", "04", "02", "6896.55", "1103.45", "0.00", "1103.45", 2)])
            self.assertEqual(sum(D(str(g["iva"])) for g in d["renglones"]), D(papel["cifras"]["pagado"]))
            e = envios.generar("diot", PER)
            self.assertEqual((e.version, e.estado, e.tipo_envio, e.nombre_archivo, e.esquema, e.esquema_hash, e.origen),
                             (1, "generado", None, f"DIOT_{MIC}_202612.txt", diot.LAYOUT, diot.HUELLA_LAYOUT,
                              dict(papel="iva", papel_version=1, papel_hash=v.hash)))
            # El archivo ya escrito: tres renglones de 54 campos separados por «|», importes en pesos sin decimales.
            lineas = diot.leer(bytes(e.contenido))
            self.assertEqual(([len(x) for x in lineas], bytes(e.contenido).count(b"\r\n")), ([54, 54, 54], 3))
            lleno = lambda x: {i + 1: v for i, v in enumerate(x) if v}
            self.assertEqual(lleno(lineas[0]), {1: "04", 2: "02", 3: "FLI140505EE5", 12: "1000", 22: "160", 54: "01"})
            self.assertEqual(lleno(lineas[1]), {1: "15", 2: "87", 12: "2050", 22: "328", 54: "01"})
            # Decisión 3 firmada (DEC-11): el IVA pagado a plazo sin REP se difiere → «no acreditable · no cumple con requisitos».
            self.assertEqual(lleno(lineas[2]), {1: "04", 2: "02", 3: "RIG130404DD4", 12: "6897", 37: "1103", 54: "01"})
            self.assertEqual((e.resumen["iva"], e.resumen["en_pesos"], e.resumen["redondeo"]), ("1591.45", 1591, "-0.45"))
            self.assertEqual(envios.generar("diot", PER).id, e.id)
            self.assertEqual(envios.estado("diot", PER)["marca"], "Generado v1")
            # X1 (auditoría 4) · Con diciembre abierto el acuse no se registra: lo que sale del despacho sale de un periodo cerrado.
            x = self.assertError("ENV-ACUSE", envios.registrar_acuse, e.id, "DIOT-2701-0099", date(2027, 1, 17), "Lic. Robles")
            self.assertIn("no tiene un cierre liberado", x.mensaje)
        libera(self)
        with self.con("fiscalista"):
            # El acuse de la presentación humana: efecto externo «declaración presentada» (DEC-40).
            a = envios.registrar_acuse(e.id, "DIOT-2701-0099", date(2027, 1, 17), "Lic. Robles")
            self.assertEqual((a.registrado_por, EnvioSat.objects.get(pk=e.pk).estado, EfectoExterno.objects.get().clase), ("fiscal", "presentado", "declaracion_presentada"))

    def test_diot_distinta_del_papel_no_se_genera(self):
        firmar_todo(self, empresa=self.b)
        self.revisa_iva()
        self.clasifica()
        with self.con("fiscalista"):
            diot.resolver(PER, "sin_tercero", "global", "Gastos menores sin CFDI de tercero")
            self.assertTrue(envios.preparar("diot", PER)["lista"])
            real = diot._partidas

            def incompleta(*a, **k):
                # Un renglón del papel se queda fuera de la DIOT. Es uno con tercero: quitar uno «sin tercero» cambiaría el
                # importe que ampara la decisión del fiscalista y la DIOT se detendría antes, por ese faltante (F8, auditoría 4).
                todas = real(*a, **k)
                fuera = next(p for p in todas if p["tercero"] is not None)
                return [p for p in todas if p is not fuera]

            with mock.patch.object(diot, "_partidas", incompleta):
                d = diot.preparar(PER)
                self.assertEqual(([c["cuadra"] for c in d["cuadre"]], d["lista"]), ([False, False, False], False))
                x = self.assertError("ENV-CUADRE", envios.generar, "diot", PER)
                self.assertIn("no cuadra con su origen", x.mensaje)
                self.assertIn("papel", x.mensaje)
            self.assertEqual((EnvioSat.objects.count(), Bitacora.objects.filter(evento="ENVIO_DETENIDO").count()), (0, 1))
            e = envios.generar("diot", PER)
        # El libro cambia después de revisar el papel: la DIOT generada ya no es la de hoy y no se genera otra de un papel sin revisar.
        publica(self, f9001(self))
        with self.con("fiscalista"):
            p = envios.preparar("diot", PER)
            self.assertEqual(p["lista"], False)
            self.assertIn("ya no es el que revisó el fiscalista", p["detienen"][0])
            self.assertEqual(envios.estado("diot", PER)["marca"], "Generado v1 · el libro cambió")
            self.assertError("ENV-DETENIDO", envios.generar, "diot", PER, motivo="El libro cambió")
            v2 = fiscal.revisar("iva", PER, fiscal.papel("iva", PER)["hash"], motivo="Llegó F-9001 de STM")
            p = envios.preparar("diot", PER)
            self.assertEqual((p["lista"], p["origen"]["papel_version"], p["hash"] == e.hash), (True, 2, True),
                             "F-9001 sigue sin pagarse: el archivo es el mismo aunque el papel sea otra versión")
            self.assertEqual((envios.generar("diot", PER).id, v2.version), (e.id, 2))


# ════════════════════════════════════════════════════════════════════════════ DIOT · retenciones, exentos y tasa 0 % (MX-01)
@ajustes
@HOY
class DiotMX01(Base, TestCase):
    @classmethod
    def setUpTestData(cls):
        diciembre(cls)
        yo, regio = (SNO, NOMBRES[SNO]), SERVICIOS_REGIO
        cls.docs = {
            "H-010": ("H-010.xml", xml_cfdi(uuid=uuid_sintetico("F10/H-010"), emisor=regio, receptor=yo, fecha="2026-12-09T10:00:00", serie="H", folio="010",
                                             conceptos=[concepto("Honorarios de mantenimiento", "10000.00", clave="72102900", ret_isr="1000.00", ret_iva="1066.67")])),
            "X-020": ("X-020.xml", xml_cfdi(uuid=uuid_sintetico("F10/X-020"), emisor=regio, receptor=yo, fecha="2026-12-10T10:00:00", serie="X", folio="020",
                                             conceptos=[concepto("Manuales técnicos impresos", "2000.00", tasa="0.000000"),
                                                        concepto("Capacitación exenta", "1000.00", tasa="exento")])),
            "N-030": ("N-030.xml", xml_cfdi(uuid=uuid_sintetico("F10/N-030"), emisor=regio, receptor=yo, fecha="2026-12-11T10:00:00", serie="N", folio="030",
                                             conceptos=[concepto("Cuota de recuperación", "500.00", tasa=None)]))}
        for ref in cls.docs:
            entra(cls, ref, docs=cls.docs)
            valida(cls, ref)
        aplica(cls, "MB-11", date(2026, 12, 15), BANCO, [("H-010", "9533.33")])
        aplica(cls, "MB-12", date(2026, 12, 16), BANCO, [("X-020", "1500.00")])
        aplica(cls, "MB-13", date(2026, 12, 17), BANCO, [("N-030", "500.00")])

    def test_iva_retenido_exentos_tasa_cero_y_base_del_comprobante(self):
        firmar_todo(self, **{"iva.ppd_sin_rep_acredita": "1"})
        self.revisa_iva(self.a)
        with self.con(empresa=self.a):
            regio = Tercero.objects.get(rfc=SERVICIOS_REGIO[0])
            diot.clasificar_tercero(regio.id, "04", "03")
            d = diot.preparar(PER)
            (sd,) = d["detienen"]
            self.assertEqual((sd["clave"], sd["importe"]), ("sin_desglose", "500.00"), "el comprobante sin impuestos desglosados lo decide el fiscalista")
        with self.con("fiscalista", empresa=self.a):
            diot.resolver(PER, "sin_desglose", "no_objeto", "Cuota no objeto del IVA según el contrato")
            d = diot.preparar(PER)
            self.assertEqual((d["lista"], [c["cuadra"] for c in d["cuadre"]]), (True, [True, True, True]))
            (g,) = d["renglones"]
            # G-001: 2,900.00 pagados de 5,800.00 → base 2,500.00 e IVA 400.00; H-010: base 10,000.00, IVA 1,600.00, IVA retenido 1,066.67.
            self.assertEqual((str(g["valor"]), str(g["iva"]), str(g["iva_acreditable"]), str(g["iva_retenido"])), ("12500.00", "2000.00", "2000.00", "1066.67"))
            self.assertEqual(sorted((p["documento"], str(p["base"]), str(p["iva"]), p["origen_base"]) for p in g["partidas"]),
                             [("G-001", "2500.00", "400.00", "del comprobante, en proporción al IVA pagado"),
                              ("H-010", "10000.00", "1600.00", "del comprobante, en proporción al IVA pagado")])
            # X-020: se pagó la mitad (1,500.00 de 3,000.00) → 1,000.00 a tasa 0 % y 500.00 exentos; N-030: 500.00 no objeto por decisión.
            self.assertEqual((str(g["tasa_cero"]), str(g["exento"]), str(g["no_objeto"])), ("1000.00", "500.00", "500.00"))
            e = envios.generar("diot", PER)
            (linea,) = diot.leer(bytes(e.contenido))
            self.assertEqual({i + 1: v for i, v in enumerate(linea) if v},
                             {1: "04", 2: "03", 3: SERVICIOS_REGIO[0], 12: "12500", 22: "2000", 48: "1067", 50: "500", 51: "1000", 52: "500", 54: "01"})
            self.assertEqual(fiscal.papel("iva", PER)["cifras"]["pagado"], "2000.00")
            diot.resolver(PER, "sin_desglose", "omitir", "El fiscalista decide no informarla")
            self.assertEqual(diot.leer(diot.preparar(PER)["texto"])[0][51], "", "la última decisión es la que vale")
        # En enero no hay IVA pagado: «sin operaciones» no es un archivo vacío.
        with self.con("fiscalista", "2027-01", self.a):
            p = envios.preparar("diot", "2027-01")
            self.assertEqual((p["lista"], p["contenido"]), (False, None))

    def test_layout_de_54_campos_en_cinco_secciones(self):
        self.assertEqual(len(diot.CAMPOS), 54)
        secciones = [s for _, s, _ in diot.CAMPOS]
        self.assertEqual([(s, secciones.count(s)) for s in dict.fromkeys(secciones)],
                         [("Datos del tercero", 7), ("Valor de los actos o actividades pagados", 10), ("IVA acreditable", 10),
                          ("IVA no acreditable", 20), ("Datos adicionales", 7)])
        self.assertEqual([n for n, _, _ in diot.CAMPOS], list(range(1, 55)))
        self.assertEqual(len(diot.HUELLA_LAYOUT), 64)


# ════════════════════════════════════════════════════════════════════════════ Pantallas
@ajustes
@HOY
class Pantallas(Base, TestCase):
    @classmethod
    def setUpTestData(cls):
        dicv4(cls)
        asignar(cls.fiscal, cls.b, "fiscalista", cls.socio, desde=date(2025, 1, 1))

    def test_recorrido_del_fiscalista_y_del_contador(self):
        fis, con, aux = cliente(self.fiscal), cliente(self.contador), cliente(self.aux_b)
        r = fis.get(f"{B}/envios/")
        self.assertContains(r, "Nada se presenta desde la aplicación")
        self.assertContains(r, 'id="salida_retenida"')
        self.assertContains(r, 'id="estado_balanza">Sin generar')
        self.assertContains(r, 'id="detiene_balanza"')
        self.assertContains(r, 'id="generar_catalogo"')
        self.assertNotContains(r, 'id="generar_balanza"')
        self.assertContains(r, 'id="t_esquemas"')
        self.assertContains(r, "BalanzaComprobacion/BalanzaComprobacion_1_3.xsd")
        self.assertContains(r, "íntegro", count=6)
        firmar_todo(self, empresa=self.b)
        self.revisa_iva()
        libera(self)
        r = fis.get(f"{B}/envios/")
        self.assertNotContains(r, 'id="salida_retenida"')
        self.assertContains(r, 'id="generar_balanza"')
        self.assertContains(r, f"{MIC}202612BN.xml")
        self.assertContains(r, 'id="detiene_diot"')
        r = fis.post(f"{B}/envios/accion/", dict(accion="generar", clase="balanza"), follow=True)
        self.assertContains(r, "La aplicación no lo envía")
        with self.con():
            e = EnvioSat.objects.get(clase="balanza")
        self.assertContains(r, f'id="descargar_{e.id}"')
        self.assertContains(r, 'id="estado_balanza">Generado v1')
        self.assertContains(r, f'id="form_acuse_{e.id}"')
        # La hoja de la DIOT: capturar el tipo en el tercero, resolver y generar.
        r = fis.get(f"{B}/envios/diot/")
        self.assertContains(r, 'id="estado_diot">Sin generar')
        self.assertContains(r, 'id="no_generable"')
        self.assertContains(r, "detiene la DIOT", count=3)
        for rfc in ("FLI140505EE5", "RIG130404DD4"):
            with self.con():
                t = Tercero.objects.get(rfc=rfc)
            r = fis.post(f"{B}/envios/accion/", dict(accion="clasificar", destino="diot", tercero=t.id, tipo_tercero="04", tipo_operacion="02"), follow=True)
            self.assertContains(r, "Se reutiliza en las DIOT siguientes")
        r = con.post(f"{B}/envios/accion/", dict(accion="resolver", destino="diot", clave="sin_tercero", decision="global", motivo="Gastos menores"), follow=True)
        self.assertContains(r, "DIOT-PERMISO")
        r = fis.post(f"{B}/envios/accion/", dict(accion="resolver", destino="diot", clave="sin_tercero", decision="global",
                                                 motivo="Gastos menores sin CFDI de tercero"), follow=True)
        self.assertContains(r, 'id="generar_diot"')
        self.assertContains(r, 'id="total_iva">1,591.45')
        self.assertContains(r, "[37] 1103")
        r = fis.post(f"{B}/envios/accion/", dict(accion="generar", clase="diot", destino="diot"), follow=True)
        self.assertContains(r, 'id="estado_diot">Generado v1')
        self.assertContains(r, 'id="vigente"')
        with self.con():
            d = EnvioSat.objects.get(clase="diot")
        # Descarga: el archivo tal como se generó, con su nombre y su huella; el auxiliar no descarga.
        r = con.get(f"{B}/envios/{e.id}/descargar/")
        self.assertEqual((r.status_code, r["Content-Disposition"], r["X-Huella"], r.content), (200, f'attachment; filename="{MIC}202612BN.xml"', e.hash, bytes(e.contenido)))
        r = con.get(f"{B}/envios/{d.id}/descargar/")
        self.assertEqual((r["Content-Type"], r.content.count(b"\r\n")), ("text/plain; charset=utf-8", 3))
        self.assertEqual(aux.get(f"{B}/envios/{e.id}/descargar/").status_code, 403)
        self.assertEqual(con.get(f"{B}/envios/999999/descargar/").status_code, 404)
        self.assertEqual(cliente(self.contador).get(f"/e/{SNO}/{PER}/envios/{e.id}/descargar/").status_code, 404, "en la otra empresa ese archivo no existe")
        r = aux.get(f"{B}/envios/")
        self.assertEqual(r.status_code, 200)
        self.assertNotContains(r, f'id="descargar_{e.id}"')
        self.assertNotContains(r, f'id="form_acuse_{e.id}"')
        self.assertContains(r, "sin acuse: no consta como presentado")
        # A requerimiento y acuse con su archivo.
        r = con.post(f"{B}/envios/accion/", dict(accion="generar", clase="polizas", tipo="AF", numero="mal"), follow=True)
        self.assertContains(r, "ENV-DETENIDO")
        r = con.post(f"{B}/envios/accion/", dict(accion="generar", clase="polizas", tipo="AF", numero="ABC1234567/26"), follow=True)
        self.assertContains(r, f"{MIC}202612PL.xml")
        from django.core.files.uploadedfile import SimpleUploadedFile
        r = con.post(f"{B}/envios/accion/", dict(accion="acuse", envio=e.id, folio="BAL-2701-0045", fecha="2027-01-20", presento="Lic. Robles",
                                                 archivo=SimpleUploadedFile("acuse_balanza.pdf", b"%PDF-1.4 acuse sintetico")), follow=True)
        self.assertContains(r, "La aplicación no presentó nada")
        self.assertContains(r, 'id="estado_balanza">Presentado v1')
        self.assertContains(r, "acuse_balanza.pdf")
        self.assertContains(con.get(f"{B}/cierre/"), "BAL-2701-0045")
        r = con.post(f"{B}/envios/accion/", dict(accion="otra"), follow=True)
        self.assertContains(r, "Acción desconocida")
        self.assertEqual(con.get(f"{B}/envios/accion/").status_code, 405)


# ════════════════════════════════════════════════════════════════════════════ Guardas de la fase
class Guardas(TestCase):
    MODULOS = (electronica, diot, envios, views_envios)

    def test_nada_se_presenta_ni_se_contabiliza_desde_los_modulos_de_envios(self):
        for m in self.MODULOS:
            fuente = inspect.getsource(m)
            for prohibido in ("contabilizar(", "como_servicio_contable(", "como_agente(", "import requests", "urllib", "http.client", "import socket",
                              "smtplib", "transaction.atomic"):
                self.assertNotIn(prohibido, fuente.replace("`contabilizar()`", "").replace("a `contabilizar()`", ""), f"{m.__name__}: {prohibido}")

    def test_ninguna_tasa_vive_en_los_modulos_de_envios(self):
        import re
        for m in (electronica, diot, envios):
            fuente = inspect.getsource(m)
            self.assertIsNone(re.search(r"Decimal\(\"0\.(16|08|30)\"\)|\b0\.16\b|\* ?16\b", fuente), m.__name__)
