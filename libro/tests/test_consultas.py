"""F05 · Consultas, auxiliares y sucursales (M09 · M11 · M35 · A22 · A29 · A40 · A49 · laboratorio P2).

Aceptación, al centavo y por el camino real (cada póliza con su decisión):
  · P2: renta 10,000.00 a 60/40 = 6,000.00 y 4,000.00; ventas netas A 18,000.00 y B 5,000.00; «Por asignar» 10,000.00.
  · Σ auxiliar = mayor; Σ documentos = cuenta de control; saldo a una fecha pasada.
  · El mismo folio en dos empresas: cada pestaña ve el suyo.
  · De la balanza al XML o al renglón bancario en 4 pantallas, con el instrumento que cuenta clics y segundos.
"""
import hashlib
import re
from datetime import date
from decimal import Decimal as D

from django.db import transaction
from django.db.utils import DatabaseError
from django.test import TestCase, override_settings

from despacho.contexto import contexto_empresa
from despacho.servicios import confirmar_perfil, crear_empresa
from libro import busqueda, cartera, catalogo, consultas, filtros, preparacion, recorrido, soporte, sucursales
from libro.catalogo import ErrorCatalogo
from libro.contabilidad import linea
from libro.escenario_p2 import (A8, A9, B, BASE_REPARTO, COSTO, DEV, ENE, HONORARIOS, I8, I9, INVENTARIO, ISR_RET, IVA_RET, POR_IDENTIFICAR, RENTA,
                                TALLERES, V, costo, p2)
from libro.ingesta import registrar_cfdi
from libro.models import (AsignacionDimension, Bitacora, DocumentoCartera, DocumentoFiscal, FiltroGuardado, MedicionRecorrido,
                          MovimientoBancario, Poliza, PolizaLinea, Propuesta, ReglaReparto)
from libro.sintetico import NOMBRES, concepto, uuid_sintetico, xml_cfdi
from libro.sucursales import ErrorSucursal

from .base import PER, RCN, SNO, Nucleo, ajustes, cliente, nucleo, sql_dueno

HOY = override_settings(FECHA_OPERATIVA="2027-02-05")
R = f"/e/{RCN}/{ENE}"                       # la pestaña de Refacciones del Centro Norte, enero de 2027
S = f"/e/{SNO}/{PER}"                       # la pestaña de Servicios Norte, diciembre de 2026
INI, FIN = date(2027, 1, 1), date(2027, 1, 31)
CXC_TALLERES, CXC_PUBLICO, CXP_AUTOPARTES, CXP_INMOBILIARIA, CXP_GARZA = "105-01-001", "105-01-002", "201-01-001", "201-01-002", "201-01-003"


def texto(r):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", r.content.decode()))


def lineas(r):
    return [(l.cuenta_id, f"{l.debe:.2f}", f"{l.haber:.2f}", l.sucursal) for l in PolizaLinea.objects.filter(poliza_id=r.poliza_id).order_by("renglon")]


@ajustes
@HOY
class P2(Nucleo, TestCase):
    @classmethod
    def setUpTestData(cls):
        nucleo(cls)
        cls.c = crear_empresa(rfc=RCN, razon_social="Refacciones del Centro Norte", regimen="601", vigente_desde=date(2026, 1, 1),
                              creada_por=cls.socio, contador=cls.contador, auxiliares=[cls.aux_a], fiscalista=cls.fiscal,
                              sucursales=(("A", "Sucursal A · Centro"), ("B", "Sucursal B · Mostrador")))
        confirmar_perfil(cls.c, cls.contador)
        with contexto_empresa(cls.c, cls.contador, "contador", ENE):
            catalogo.aplicar_plantilla("base")
            catalogo.aprobar_mapa()

        def rq19():
            malas = [x for x in cartera.verificar_control() if not x["coincide"]]
            assert not malas, malas
        cls.k = p2(cls.c, cls.contador, cls.aux_a, hasta="enero", tras_validar=rq19)
        cls.con, cls.aux, cls.soc = (cliente(u) for u in (cls.contador, cls.aux_a, cls.socio))

    def en(self, rol="auxiliar", periodo=ENE):
        return self.ctx(self.c, {"auxiliar": self.aux_a, "contador": self.contador, "socio": self.socio, "fiscalista": self.fiscal}[rol], rol, periodo)

    def L(self, nombre):
        return lineas(self.k.polizas[nombre])

    def pid(self, nombre):
        return self.k.polizas[nombre].poliza_id

    # ══════════════════════════════════════════════════════════════════ P2 · pólizas y cifras de aceptación
    def test_p2_polizas_al_centavo_con_su_sucursal(self):
        with self.en():
            self.assertEqual([self.k.polizas[n].folio for n in ("D-01", "D-02", "D-03", "D-04", "D-05", "D-06", "I-01", "I-02", "E-01", "E-02", "E-03", "I-03")],
                             ["D-01", "D-02", "D-03", "D-04", "D-05", "D-06", "I-01", "I-02", "E-01", "E-02", "E-03", "I-03"])
            # La venta hereda la sucursal de su lugar de expedición; el cliente y el IVA no llevan sucursal.
            self.assertEqual(self.L("D-01"), [(CXC_TALLERES, "23200.00", "0.00", None), (V, "0.00", "20000.00", "A"), (I9, "0.00", "3200.00", None)])
            self.assertEqual(self.L("D-02"), [(DEV, "2000.00", "0.00", "A"), (I9, "320.00", "0.00", None), (CXC_TALLERES, "0.00", "2320.00", None)])
            self.assertEqual(self.L("D-03"), [(CXC_PUBLICO, "5800.00", "0.00", None), (V, "0.00", "5000.00", "B"), (I9, "0.00", "800.00", None)])
            # La mercancía va a inventario: no es de resultados y no lleva sucursal.
            self.assertEqual(self.L("D-04"), [(INVENTARIO, "30000.00", "0.00", None), (A9, "4800.00", "0.00", None), (CXP_AUTOPARTES, "0.00", "34800.00", None)])
            # La renta se reparte 60/40 con la regla aprobada: Σ partes = importe del concepto.
            self.assertEqual(self.L("D-05"), [(RENTA, "6000.00", "0.00", "A"), (RENTA, "4000.00", "0.00", "B"), (A9, "1600.00", "0.00", None),
                                              (CXP_INMOBILIARIA, "0.00", "11600.00", None)])
            # Los honorarios no tienen sucursal conocida: quedan «Por asignar».
            self.assertEqual(self.L("D-06"), [(HONORARIOS, "10000.00", "0.00", None), (A9, "1600.00", "0.00", None), (CXP_GARZA, "0.00", "9533.33", None),
                                              (ISR_RET, "0.00", "1000.00", None), (IVA_RET, "0.00", "1066.67", None)])
            # Venta de A cobrada en la cuenta central: el banco es de tesorería, la venta conserva A.
            self.assertEqual(self.L("I-02"), [(B, "15000.00", "0.00", None), (I9, "2068.97", "0.00", None), (CXC_TALLERES, "0.00", "15000.00", None),
                                              (I8, "0.00", "2068.97", None)])
            self.assertEqual(self.L("I-01"), [(B, "5800.00", "0.00", None), (I9, "800.00", "0.00", None), (CXC_PUBLICO, "0.00", "5800.00", None),
                                              (I8, "0.00", "800.00", None)])
            self.assertEqual(self.L("E-02"), [(CXP_GARZA, "9533.33", "0.00", None), (A8, "1600.00", "0.00", None), (B, "0.00", "9533.33", None),
                                              (A9, "0.00", "1600.00", None)])
            self.assertEqual(self.L("I-03"), [(B, "1500.00", "0.00", None), (POR_IDENTIFICAR, "0.00", "1500.00", None)])

    def test_p2_cifras_de_aceptacion(self):
        with self.en():
            self.assertEqual(consultas.saldo(B, hasta=FIN), D("66366.67"))
            doc = lambda f: DocumentoCartera.objects.get(folio=f)
            self.assertEqual((doc("V-101").insoluto, doc("V-102").insoluto), (D("5880.00"), D("0.00")))
            self.assertEqual(sum(d.insoluto for d in DocumentoCartera.objects.filter(tipo="CXP")), D("0.00"))
            self.assertEqual(consultas.saldo("201-00-000", hasta=FIN), D("0.00"))
            self.assertEqual(-consultas.saldo(I8, hasta=FIN), D("2868.97"))            # 800.00 de V-102 + 2,068.97 de la parcialidad de V-101
            b = consultas.balanza(ENE, 1)
            self.assertTrue(b.cuadra)
            self.assertFalse(consultas.verificar_saldos())
            self.assertTrue(all(x["coincide"] for x in cartera.verificar_control()))

    def test_p2_resultados_por_sucursal_por_asignar_y_consolidado(self):
        with self.en():
            rep = sucursales.reporte(INI, FIN)
            self.assertEqual(rep.columnas, ["A", "B"])
            ingresos, gastos = rep.seccion("INGRESOS"), rep.seccion("GASTOS_GENERALES")
            self.assertEqual((ingresos.totales["A"], ingresos.totales["B"]), (D("18000.00"), D("5000.00")))            # ventas netas
            self.assertEqual((rep.celda(V, "A"), rep.celda(DEV, "A")), (D("20000.00"), D("-2000.00")))
            self.assertEqual((rep.celda(RENTA, "A"), rep.celda(RENTA, "B")), (D("6000.00"), D("4000.00")))
            self.assertEqual(rep.celda(RENTA, "A") + rep.celda(RENTA, "B"), D("10000.00"))                             # consolidado de renta = la factura
            self.assertEqual((rep.celda(HONORARIOS, None), gastos.totales[None], rep.por_asignar), (D("10000.00"),) * 3)
            self.assertEqual((rep.resultado["A"], rep.resultado["B"], rep.resultado[None]), (D("12000.00"), D("1000.00"), D("-10000.00")))
            # Sucursales + «Por asignar» = consolidado = resultado de la empresa («Costo pendiente»: 3,000.00).
            self.assertEqual(rep.consolidado, D("3000.00"))
            resultado = -sum((consultas.saldo(m, hasta=FIN, desde=INI) for m in ("401-00-000", "402-00-000", "501-00-000", "601-00-000")), D(0))
            self.assertEqual(rep.consolidado, resultado)
            self.assertEqual(sum(s.total for s in rep.secciones if s.signo == -1) - sum(s.total for s in rep.secciones if s.signo == 1), resultado)

    def test_p2_costo_con_reporte_de_almacen(self):
        costo(self.k)
        with self.en("contador"):
            self.assertEqual(self.L("AJ-01"), [(COSTO, "10800.00", "0.00", "A"), (COSTO, "7200.00", "0.00", "B"), (INVENTARIO, "0.00", "18000.00", None)])
            self.assertEqual((consultas.saldo(INVENTARIO, hasta=FIN), consultas.saldo("501-00-000", hasta=FIN)), (D("12000.00"), D("18000.00")))
            rep = sucursales.reporte(INI, FIN)
            ventas = rep.seccion("INGRESOS").total
            self.assertEqual(ventas - rep.seccion("COSTO_DE_VENTAS").total, D("5000.00"))                              # margen bruto
            self.assertEqual((rep.celda(COSTO, "A"), rep.celda(COSTO, "B")), (D("10800.00"), D("7200.00")))
            self.assertEqual(rep.consolidado, D("-15000.00"))                                                          # resultado definitivo
            self.assertEqual((rep.resultado["A"], rep.resultado["B"], rep.resultado[None]), (D("1200.00"), D("-6200.00"), D("-10000.00")))

    # ══════════════════════════════════════════════════════════════════ F05.4 · «Por asignar», reglas y herencia
    def test_por_asignar_se_asigna_completo_con_un_evento_y_la_poliza_no_cambia(self):
        with self.en():
            pend = sucursales.pendientes(INI, FIN)
            self.assertEqual([(p.linea.poliza.folio, p.linea.cuenta_id, p.importe, p.responsable, p.nombrado) for p in pend],
                             [("D-06", HONORARIOS, D("10000.00"), "aux_a", False)])
            linea_id, antes = pend[0].linea.id, self.L("D-06")
            # Σ asignaciones = importe original: una asignación parcial no entra (ni por el servicio ni por la base).
            with self.assertRaises(ErrorSucursal) as cm:
                sucursales.asignar(linea_id, {"A": "6000.00"}, "Asesoría del contrato de A")
            self.assertEqual((cm.exception.codigo, cm.exception.mensaje),
                             ("SUC-8", "Σ asignaciones 6,000.00 ≠ importe original 10,000.00: la línea se asigna completa."))
            with self.assertRaises(ErrorSucursal) as cm:
                sucursales.asignar(linea_id, {"A": "5000.00", "Z": "5000.00"}, "Mitad y mitad")
            self.assertEqual(cm.exception.codigo, "SUC-8")
            with self.assertRaises(ErrorSucursal) as cm:
                sucursales.asignar(linea_id, {"A": "10000.00"}, "")
            self.assertEqual(cm.exception.mensaje, "Indica el motivo de la asignación: queda junto a la línea y en la bitácora.")
            a = sucursales.asignar(linea_id, {"A": "7000.00", "B": "3000.00"}, "Asesoría: 70 % del contrato es de la sucursal A")
            self.assertEqual(sucursales.pendientes(INI, FIN), [])
            rep = sucursales.reporte(INI, FIN)
            self.assertEqual((rep.celda(HONORARIOS, "A"), rep.celda(HONORARIOS, "B"), rep.celda(HONORARIOS, None), rep.por_asignar),
                             (D("7000.00"), D("3000.00"), D("0.00"), D("0.00")))
            self.assertEqual(rep.consolidado, D("3000.00"))                    # asignar mueve la columna, no el total
            self.assertEqual(self.L("D-06"), antes)                            # lo publicado no se editó
            with self.assertRaises(ErrorSucursal) as cm:                       # ya asignada: se anula antes de registrar otra
                sucursales.asignar(linea_id, {"B": "10000.00"}, "Otra opinión")
            self.assertEqual(cm.exception.mensaje, "La línea ya está asignada: anula esa asignación, con motivo, antes de registrar otra.")
            with self.assertRaises(ErrorSucursal):
                sucursales.anular_asignacion(a.id, "")
            sucursales.anular_asignacion(a.id, "El contrato era de las dos por igual")
            self.assertEqual(len(sucursales.pendientes(INI, FIN)), 1)
            b = sucursales.asignar(linea_id, {"A": "5000.00", "B": "5000.00"}, "Asesoría para las dos sucursales por igual")
            self.assertEqual([(x.id, x.anulada_por) for x in AsignacionDimension.objects.order_by("id")], [(a.id, "aux_a"), (b.id, None)])
            self.assertEqual(list(Bitacora.objects.filter(evento__startswith="SUCURSAL_ASIGN").order_by("id").values_list("evento", flat=True)),
                             ["SUCURSAL_ASIGNADA", "SUCURSAL_ASIGNACION_ANULADA", "SUCURSAL_ASIGNADA"])
            # Una línea que nació con sucursal no se asigna: lo publicado no se edita.
            renta_a = PolizaLinea.objects.get(poliza_id=self.pid("D-05"), sucursal="A")
            with self.assertRaises(ErrorSucursal) as cm:
                sucursales.asignar(renta_a.id, {"B": "6000.00"}, "Era de B")
            self.assertIn("nació con la sucursal A", cm.exception.mensaje)
            banco = PolizaLinea.objects.get(poliza_id=self.pid("I-02"), cuenta_id=B)
            with self.assertRaises(ErrorSucursal) as cm:
                sucursales.asignar(banco.id, {"A": "15000.00"}, "Cobro de A")
            self.assertEqual(cm.exception.mensaje, "Sólo las líneas de resultados llevan sucursal: el banco, los clientes y el IVA son de tesorería.")

    def test_la_base_rechaza_una_asignacion_parcial_y_no_deja_editar_reglas_ni_asignaciones(self):
        with self.en():
            linea_id = sucursales.pendientes(INI, FIN)[0].linea.id
            regla = self.k.regla
        with self.assertRaises(DatabaseError) as cm, transaction.atomic():
            sql_dueno(self.c, "INSERT INTO @.asignacion_dimension (linea_id, motivo, asignado_por) VALUES (%s, 'x', 'x') RETURNING id", [linea_id])
            sql_dueno(self.c, "INSERT INTO @.asignacion_dimension_parte (asignacion_id, sucursal, importe) "
                              "SELECT max(id), 'A', 4000 FROM @.asignacion_dimension")
            sql_dueno(self.c, "SET CONSTRAINTS ALL IMMEDIATE")
        self.assertIn("≠ importe original", str(cm.exception))
        for sql, mensaje in (
                ("UPDATE @.regla_reparto SET motivo = 'otro' WHERE id = %s", "no se edita"),
                ("UPDATE @.regla_reparto SET estado = 'propuesta', decidida_por = NULL, decidida_en = NULL WHERE id = %s", "no pasa a"),
                ("DELETE FROM @.regla_reparto WHERE id = %s", "no se borra"),
                ("UPDATE @.regla_reparto_parte SET porcentaje = 90 WHERE regla_id = %s AND sucursal = 'A'", "no se editan"),
                ("DELETE FROM @.regla_reparto_parte WHERE regla_id = %s", "no se editan")):
            with self.assertRaises(DatabaseError) as cm, transaction.atomic():
                sql_dueno(self.c, sql, [regla.id])
            self.assertIn(mensaje, str(cm.exception), sql)
        for sql, mensaje in (("UPDATE @.dimension SET activa = false, vigente_desde = NULL, activada_por = NULL, activada_en = NULL", "sólo se activa"),
                             ("DELETE FROM @.dimension", "no se borra"), ("TRUNCATE @.asignacion_dimension CASCADE", "")):
            with self.assertRaises(DatabaseError) as cm, transaction.atomic():
                sql_dueno(self.c, sql)
            self.assertIn(mensaje, str(cm.exception), sql)

    def test_responsable_de_por_asignar(self):
        with self.en():
            linea_id = sucursales.pendientes(INI, FIN)[0].linea.id
            with self.assertRaises(ErrorSucursal) as cm:
                sucursales.nombrar_responsable(linea_id, "contador")
            self.assertEqual((cm.exception.codigo, cm.exception.mensaje), ("SUC-1", "El responsable de una línea «Por asignar» lo nombra el contador."))
        with self.en("contador"):
            with self.assertRaises(ErrorSucursal) as cm:
                sucursales.nombrar_responsable(linea_id, "nadie")
            self.assertEqual(cm.exception.codigo, "SUC-9")
            self.assertEqual(sucursales.personas(), ["aux_a", "contador", "socio"])      # quienes ya trabajan esta empresa
            sucursales.nombrar_responsable(linea_id, "contador")
            p = sucursales.pendientes(INI, FIN)[0]
            self.assertEqual((p.responsable, p.nombrado), ("contador", True))

    def test_regla_de_reparto_con_vigencia_no_mueve_lo_publicado(self):
        with self.en():
            self.assertEqual((self.k.regla.estado, self.k.regla.motivo, self.k.regla.propuesta_por, self.k.regla.decidida_por),
                             ("aprobada", BASE_REPARTO, "aux_a", "contador"))
            for partes, mensaje in (({"A": "60", "B": "30"}, "Los porcentajes suman 90 y deben sumar 100."),
                                    ({"A": "100"}, "Un reparto es entre dos sucursales o más: lo de una sola sucursal se dice en el documento."),
                                    ({"A": "50", "Z": "50"}, "Sucursal no vigente al 01/02/2027: Z.")):
                with self.assertRaises(ErrorSucursal) as cm:
                    sucursales.proponer_regla(RENTA, partes, date(2027, 2, 1), "Nuevo contrato")
                self.assertEqual((cm.exception.codigo, cm.exception.mensaje), ("SUC-6", mensaje))
            with self.assertRaises(ErrorSucursal) as cm:
                sucursales.proponer_regla(B, {"A": "50", "B": "50"}, date(2027, 2, 1), "El banco por mitades")
            self.assertEqual(cm.exception.mensaje, "El reparto se define para una cuenta afectable de resultados.")
            nueva = sucursales.proponer_regla(RENTA, {"A": "50", "B": "50"}, date(2027, 2, 1), "Nuevo contrato: mitad y mitad desde febrero")
            self.assertEqual(sucursales.regla_vigente(RENTA, date(2027, 2, 15)).id, self.k.regla.id)      # propuesta: todavía no rige
            with self.assertRaises(ErrorSucursal) as cm:
                sucursales.aprobar_regla(nueva.id)
            self.assertEqual((cm.exception.codigo, cm.exception.mensaje), ("SUC-1", "Las reglas de reparto las aprueba el contador."))
            antes = self.L("D-05")
        with self.en("contador"):
            sucursales.aprobar_regla(nueva.id)
            vieja = ReglaReparto.objects.get(pk=self.k.regla.id)
            self.assertEqual(vieja.vigente_hasta, date(2027, 1, 31))                                       # cierra el día previo
            self.assertEqual((sucursales.regla_vigente(RENTA, date(2027, 1, 31)).id, sucursales.regla_vigente(RENTA, date(2027, 2, 1)).id),
                             (vieja.id, nueva.id))
            self.assertEqual(self.L("D-05"), antes)                                                        # lo publicado no se mueve
            self.assertEqual(sucursales.repartir(D("100.01"), {"A": D("50"), "B": D("50")}), [("A", D("50.01")), ("B", D("50.00"))])        # Σ partes = importe: el centavo se ajusta en la parte mayor
            self.assertEqual(sucursales.repartir(D("10000.00"), {"A": D("33.3333"), "B": D("33.3333"), "C": D("33.3334")}),
                             [("A", D("3333.33")), ("B", D("3333.33")), ("C", D("3333.34"))])
            with self.assertRaises(ErrorSucursal):
                sucursales.aprobar_regla(nueva.id)                                                         # ya decidida

    def test_la_linea_hereda_la_sucursal_del_documento(self):
        yo = (RCN, NOMBRES.get(RCN, "REFACCIONES DEL CENTRO NORTE"))
        with self.en():
            v101 = DocumentoFiscal.objects.get(referencia="V-101")
            self.assertEqual(sucursales.del_documento(v101), ("A", "lugar de expedición"))
            # Una nota expedida en un lugar que no es de ninguna sucursal hereda la de su factura.
            nc = registrar_cfdi("NC-102.xml", xml_cfdi(uuid=uuid_sintetico("P2/NC-102"), emisor=yo, receptor=TALLERES, fecha="2027-01-20T10:00:00",
                                                        serie="NC", folio="102", tipo="E", metodo="PUE", forma="15", lugar="99999",
                                                        relacionados=[("01", str(v101.uuid))], conceptos=[concepto("Descuento sobre V-101", "100.00")]))
            self.assertEqual(sucursales.del_documento(nc.documento), ("A", "documento relacionado"))
            self.assertEqual([l.get("sucursal") for l in nc.propuesta.contenido["lineas"]], ["A", None, None])
            self.assertIn("sucursal A (documento relacionado)", nc.propuesta.regla_version)
            # Un gasto de una sola sucursal: lo dice una persona, con motivo, y la propuesta se prepara de nuevo.
            g = registrar_cfdi("G-303.xml", xml_cfdi(uuid=uuid_sintetico("P2/G-303"), emisor=("ICE140812EF9", "INMOBILIARIA CENTRO"), receptor=yo,
                                                      fecha="2027-01-25T10:00:00", serie="G", folio="303",
                                                      conceptos=[concepto("Honorarios de avalúo del local B", "1000.00", clave="84111500")]))
            self.assertEqual([l.get("sucursal") for l in g.propuesta.contenido["lineas"]], [None, None, None])
            with self.assertRaises(ErrorSucursal) as cm:
                sucursales.decir_del_documento(g.documento.id, "B", "")
            self.assertEqual(cm.exception.codigo, "SUC-4")
            sucursales.decir_del_documento(g.documento.id, "B", "El avalúo es del local de la sucursal B")
            viva = preparacion.propuesta_viva(g.documento)
            self.assertEqual(([l.get("sucursal") for l in viva.contenido["lineas"]], viva.version), (["B", None, None], 2))
            self.assertEqual(Propuesta.objects.get(pk=g.propuesta.pk).estado, "obsoleta")
            # Lo que dijo una persona gana a la regla de reparto de la cuenta.
            r = registrar_cfdi("G-304.xml", xml_cfdi(uuid=uuid_sintetico("P2/G-304"), emisor=("ICE140812EF9", "INMOBILIARIA CENTRO"), receptor=yo,
                                                      fecha="2027-01-26T10:00:00", serie="G", folio="304",
                                                      conceptos=[concepto("Renta de bodega adicional", "2000.00", clave="80131500")]))
            self.assertEqual([(l["cuenta"], l["debe"], l.get("sucursal")) for l in r.propuesta.contenido["lineas"][:2]],
                             [(RENTA, "1200.00", "A"), (RENTA, "800.00", "B")])
            sucursales.decir_del_documento(r.documento.id, "A", "La bodega es sólo de A")
            self.assertEqual([(l["cuenta"], l["debe"], l.get("sucursal")) for l in preparacion.propuesta_viva(r.documento).contenido["lineas"][:1]],
                             [(RENTA, "2000.00", "A")])
            # Un documento ya publicado no cambia de sucursal: su línea se asigna en «Por asignar».
            g302 = DocumentoFiscal.objects.get(referencia="G-302")
            with self.assertRaises(ErrorSucursal) as cm:
                sucursales.decir_del_documento(g302.id, "A", "Era de A")
            self.assertEqual(cm.exception.codigo, "SUC-5")

    def test_empresa_sin_sucursales_no_ve_la_dimension(self):
        with self.ctx(self.a, rol="contador"):
            self.assertFalse(sucursales.activa())
            self.assertEqual(sucursales.pendientes(), [])
            with self.assertRaises(ErrorSucursal) as cm:
                sucursales.activar(date(2026, 12, 1))
            self.assertEqual(cm.exception.mensaje, "Da de alta al menos dos sucursales antes de activar la dimensión.")
            with self.assertRaises(ErrorSucursal) as cm:
                sucursales.proponer_regla(RENTA, {"MTZ": "50", "X": "50"}, date(2026, 12, 1), "x")
            self.assertEqual(cm.exception.mensaje, "Esta empresa no lleva sucursales.")
        r = self.con.get(f"{S}/polizas/")
        self.assertNotContains(r, 'name="sucursal"')
        self.assertNotContains(r, f"{S}/sucursales/")                            # ni el menú ni la columna
        self.assertContains(self.con.get(f"{S}/sucursales/"), "Esta empresa no lleva sucursales.")
        self.assertContains(self.con.get(f"{R}/polizas/"), f'href="{R}/sucursales/"')
        with self.ctx(self.a, rol="auxiliar"):
            with self.assertRaises(ErrorSucursal) as cm:
                sucursales.alta("NTE", "Norte", date(2026, 12, 1))
            self.assertEqual(cm.exception.codigo, "SUC-1")
        with self.ctx(self.a, rol="contador"):
            sucursales.alta("NTE", "Norte", date(2026, 12, 1), "64000")
            with self.assertRaises(ErrorSucursal) as cm:
                sucursales.alta("SUR", "Sur", date(2026, 12, 1), "64000")
            self.assertIn("Otra sucursal ya usa el lugar de expedición 64000", cm.exception.mensaje)
            d = sucursales.activar(date(2026, 12, 1))
            self.assertEqual((d.activa, d.vigente_desde, d.activada_por), (True, date(2026, 12, 1), "contador"))
            with self.assertRaises(ErrorSucursal) as cm:
                sucursales.activar(date(2026, 12, 2))
            self.assertEqual(cm.exception.mensaje, "La dimensión ya está activa: no se activa dos veces.")

    # ══════════════════════════════════════════════════════════════════ F05.2 · Auxiliar, saldo a una fecha y cuadres
    def test_sigma_auxiliar_igual_a_mayor_en_todas_las_cuentas(self):
        with self.en():
            from libro.models import Cuenta
            bal = consultas.balanza(ENE, 3)
            self.assertTrue(bal.cuadra)
            self.assertGreaterEqual(len(bal.renglones), 12)
            for r in bal.renglones:                                           # cada auxiliar llega al saldo de su renglón de balanza
                a = consultas.auxiliar(r.codigo, INI, FIN)
                self.assertEqual((a.inicial, a.debe, a.haber, a.final), (r.inicial, r.debe, r.haber, r.final), r.codigo)
                self.assertEqual(a.movimientos[-1].saldo if a.movimientos else a.inicial, r.final, r.codigo)
            acumulativas = [c.codigo for c in Cuenta.objects.filter(afectable=False)]
            con_saldo = 0
            for codigo in acumulativas:                                       # Σ auxiliares = mayor, cuenta por cuenta
                c = consultas.cuadre_auxiliares(codigo, FIN)
                self.assertTrue(c.cuadra, codigo)
                self.assertEqual((c.suma, c.fuera_de_catalogo), (consultas.saldo(codigo, hasta=FIN), D("0.00")), codigo)
                con_saldo += bool(c.subcuentas)
            self.assertGreaterEqual(con_saldo, 10)
            c = consultas.cuadre_auxiliares("105-00-000", FIN)
            self.assertEqual([(x.codigo, s) for x, s in c.subcuentas], [(CXC_TALLERES, D("5880.00")), (CXC_PUBLICO, D("0.00"))])
            self.assertEqual((c.suma, c.mayor), (D("5880.00"), D("5880.00")))
            # El mayor de una cuenta acumulativa trae las líneas de todas sus subcuentas, con el mismo saldo.
            m = consultas.auxiliar("105-00-000", INI, FIN)
            self.assertEqual((len(m.movimientos), m.final), (5, D("5880.00")))
        r = self.con.get(f"{R}/auxiliares/?cuenta=105-00-000")
        self.assertContains(r, 'id="cuadre"')
        self.assertIn("✓ Coincide Al 31/01/2027: Σ de 2 auxiliares 5,880.00 D · mayor 5,880.00 D", texto(r))
        self.assertIn("✓ Coincide Al 31/01/2027: documentos con saldo 5,880.00 · mayor 5,880.00 (RQ-19)", texto(r))      # Σ documentos = control
        r = self.con.get(f"{R}/auxiliares/?cuenta={CXC_TALLERES}")
        self.assertNotContains(r, 'id="cuadre"')                             # un auxiliar no se compara consigo mismo
        self.assertContains(r, 'id="control"')
        self.assertContains(self.con.get(f"{R}/auxiliares/?cuenta=999-99-999"), "La cuenta «999-99-999» no existe en esta empresa.")

    def test_saldo_a_una_fecha_pasada_y_saldo_corrido(self):
        with self.en():
            a = consultas.auxiliar(B, INI, FIN)
            self.assertEqual((a.inicial, a.debe, a.haber, a.final), (D("100000.00"), D("22300.00"), D("55933.33"), D("66366.67")))
            self.assertEqual([(l.poliza.folio, l.saldo) for l in a.movimientos],
                             [(self.k.polizas[n].folio, D(s)) for n, s in (("I-01", "105800.00"), ("I-02", "120800.00"), ("E-01", "86000.00"),
                                                                           ("E-02", "76466.67"), ("E-03", "64866.67"), ("I-03", "66366.67"))])
            self.assertEqual(consultas.auxiliar(B, INI, date(2027, 1, 15)).final, D("120800.00"))
            self.assertEqual(consultas.auxiliar(B, INI, date(2027, 1, 14)).final, D("105800.00"))
            self.assertEqual(consultas.auxiliar(B, INI, date(2026, 12, 31)).final, D("100000.00"))
            self.assertEqual(consultas.auxiliar(CXC_TALLERES, INI, date(2027, 1, 5)).final, D("23200.00"))          # antes de la nota y del cobro
            self.assertEqual(consultas.auxiliar(CXC_TALLERES, INI, date(2027, 1, 6)).final, D("20880.00"))
            # Por sucursal: sólo lo filtrado, y se dice que no es el saldo de la cuenta.
            ra = consultas.auxiliar(RENTA, INI, FIN, sucursal="A")
            self.assertEqual((ra.final, ra.filtrado, consultas.auxiliar(RENTA, INI, FIN, sucursal="B").final), (D("6000.00"), True, D("4000.00")))
            self.assertEqual(consultas.auxiliar(HONORARIOS, INI, FIN, sucursal="-").final, D("10000.00"))
        r = self.con.get(f"{R}/auxiliares/?cuenta={B}&al=2027-01-15")
        t = texto(r)
        self.assertIn("Saldo al 15/01/2027", t)
        self.assertIn("Del 01/01/2027 al 15/01/2027 · reconstruido desde las líneas publicadas hasta ese día.", t)
        self.assertRegex(r.content.decode(), r'id="saldo_final">\s*120,800\.00 D')
        self.assertNotIn(self.k.polizas["E-01"].folio + "<", r.content.decode())           # lo posterior al corte no aparece
        r = self.con.get(f"{R}/auxiliares/?cuenta={B}&al=31-01-2027")
        self.assertContains(r, "«31-01-2027» no es una fecha: se muestra el periodo completo.")
        r = self.con.get(f"{R}/auxiliares/?cuenta={RENTA}&sucursal=B")
        self.assertIn("Filtros activos: Sucursal: B El saldo de abajo es sólo de lo filtrado, no el de la cuenta.", texto(r))
        self.assertRegex(r.content.decode(), r'id="saldo_final">\s*4,000\.00 D')
        self.assertContains(self.con.get(f"{R}/auxiliares/?cuenta={RENTA}&sucursal=Z"), "La sucursal «Z» no existe en esta empresa: no se aplicó.")
        # Exportar respeta el corte y lo imprime.
        r = self.con.get(f"{R}/auxiliares/exportar.csv?cuenta={B}&al=2027-01-15")
        csv_ = r.content.decode("utf-8-sig").splitlines()
        self.assertEqual(csv_[:6], [f"# RFC: {RCN}", "# Razón social: Refacciones del Centro Norte", f"# Periodo: {ENE}",
                                    "# Cuenta: 102-01-001 " + csv_[3].split("102-01-001 ")[1], "# Rango: 2027-01-01 a 2027-01-15",
                                    "# Moneda: importes en MXN"])
        self.assertEqual(csv_[6], "# Filtros: cuenta=102-01-001; al=2027-01-15")
        self.assertEqual(csv_[-1], ",,Movimientos y saldo final,,,,,,20800.00,0.00,120800.00")
        self.assertEqual(len([x for x in csv_ if x.startswith("2027-01-")]), 2)
        self.assertEqual(self.con.get(f"{R}/auxiliares/exportar.csv?cuenta=999-99-999").status_code, 404)

    def test_poliza_revertida_y_su_contrapartida_aparecen_enlazadas(self):
        with self.en("contador"):
            p = self.pol([linea(B, debe="100.00", documento="DEP-X"), linea(POR_IDENTIFICAR, haber="100.00")], fecha=date(2027, 1, 29),
                         concepto="Depósito registrado por error")
            o = self.val(p, empresa=self.c)
            from libro.contabilidad import clave_idempotente, contabilizar, huella_propuesta, propuesta
            esp = propuesta("diario", date(2027, 1, 30), f"Contrapartida de {o.folio}", ("REVERSION", str(o.poliza_id), 1),
                            [linea(B, haber="100.00", documento="DEP-X"), linea(POR_IDENTIFICAR, debe="100.00")],
                            evidencia="El depósito era de otra empresa", revierte_a=o.poliza_id)
            c = contabilizar(esp, clave_idem=clave_idempotente(RCN, "REVERSION", o.poliza_id), huella_vista=huella_propuesta(esp), rfc_ruta=RCN)
            a = consultas.auxiliar(B, INI, FIN)
            par = [l for l in a.movimientos if l.poliza_id in (o.poliza_id, c.poliza_id)]
            self.assertEqual([(l.poliza.folio, l.debe, l.haber, l.revertida_por.folio if l.revertida_por else None,
                               l.poliza.revierte_a.folio if l.poliza.revierte_a_id else None) for l in par],
                             [(o.folio, D("100.00"), D("0.00"), c.folio, None), (c.folio, D("0.00"), D("100.00"), None, o.folio)])
            self.assertEqual(a.final, D("66366.67"))                           # las dos se ven y el saldo no cambia
        t = texto(self.con.get(f"{R}/auxiliares/?cuenta={B}"))
        self.assertIn(f"{o.folio} revertida por {c.folio}", t)
        self.assertIn(f"{c.folio} revierte a {o.folio}", t)

    # ══════════════════════════════════════════════════════════════════ F05.1 · Búsqueda universal
    def test_busqueda_por_folio_uuid_importe_con_y_sin_iva_y_rfc(self):
        def nombres(lista):
            return sorted(x.folio for x in lista)

        def pol(*ns):
            return sorted(self.k.polizas[n].folio for n in ns)
        with self.en():
            v101 = DocumentoFiscal.objects.get(referencia="V-101")
            d01 = self.k.polizas["D-01"]
            r = busqueda.buscar(d01.folio.lower())                             # folio de póliza, sin importar mayúsculas
            self.assertEqual([(p.id, p.motivos) for p in r.polizas], [(d01.poliza_id, ["folio de la póliza"])])
            r = busqueda.buscar("V-101")                                       # folio del comprobante
            self.assertEqual([(d.referencia, d.motivos) for d in r.documentos], [("V-101", ["folio del comprobante"])])
            self.assertEqual([(c.folio, c.motivos) for c in r.cartera], [("V-101", ["folio del documento"])])
            self.assertEqual(nombres(r.polizas), pol("D-01", "D-02", "I-02"))  # la provisión, la nota y el cobro que lo mueven
            self.assertEqual(r.criterios, ["folio", "texto"])
            r = busqueda.buscar(str(v101.uuid)[:13])                           # fragmento de UUID
            self.assertEqual(r.criterios, ["folio", "UUID", "texto"])
            self.assertEqual([(d.referencia, d.motivos) for d in r.documentos], [("V-101", ["UUID"])])
            self.assertIn(d01.folio, nombres(r.polizas))
            self.assertEqual(busqueda.buscar(str(v101.uuid).upper()).documentos[0].referencia, "V-101")
            r = busqueda.buscar("23,200.00")                                   # importe con IVA
            self.assertEqual([(d.referencia, d.motivos) for d in r.documentos], [("V-101", ["total (con impuestos)"])])
            self.assertEqual([(c.folio, c.motivos) for c in r.cartera], [("V-101", ["total del documento"])])
            self.assertEqual([(p.folio, p.motivos) for p in r.polizas], [(d01.folio, ["importe de una línea", "total de la póliza"])])
            r = busqueda.buscar("$20000")                                      # el mismo comprobante por su importe sin IVA
            self.assertEqual([(d.referencia, d.motivos) for d in r.documentos], [("V-101", ["subtotal (sin IVA)"])])
            self.assertEqual([(p.folio, p.motivos) for p in r.polizas], [(d01.folio, ["importe de una línea"])])
            r = busqueda.buscar("2068.97")                                     # IVA cobrado de MB-302
            self.assertEqual([(p.folio, p.motivos) for p in r.polizas], [(self.k.polizas["I-02"].folio, ["importe de una línea"])])
            r = busqueda.buscar("5,880.00")                                    # saldo insoluto de V-101
            self.assertEqual([(c.folio, c.motivos) for c in r.cartera], [("V-101", ["saldo insoluto"])])
            r = busqueda.buscar("15000")
            self.assertEqual([(m.mov_id, m.motivos) for m in r.movimientos], [("MB-302", ["importe del movimiento"])])
            r = busqueda.buscar("tun160415ab7")                                # RFC
            self.assertEqual(r.criterios, ["folio", "RFC", "texto"])
            self.assertEqual([(d.referencia, d.motivos) for d in r.documentos], [("V-101", ["RFC del receptor"]), ("NC-101", ["RFC del receptor"])])
            self.assertEqual([c.folio for c in r.cartera], ["V-101"])
            self.assertEqual([(m.mov_id, m.motivos) for m in r.movimientos], [("MB-302", ["RFC en la descripción del banco", "descripción del banco"])])
            self.assertEqual([t.rfc for t in r.terceros], ["TUN160415AB7"])
            r = busqueda.buscar("MB-302")                                      # del renglón bancario a su póliza
            self.assertEqual([(m.mov_id, m.motivos) for m in r.movimientos], [("MB-302", ["identificador del movimiento"])])
            self.assertEqual([(p.folio, p.motivos) for p in r.polizas], [(self.k.polizas["I-02"].folio, ["línea con la referencia MB-302", "aplica el movimiento MB-302", "concepto"])])
            for vacio in ("", "   "):
                self.assertEqual(busqueda.buscar(vacio).total, 0)              # vacío no es «todo»
            self.assertEqual(busqueda.buscar("no-existe-9911").total, 0)
            self.assertEqual((busqueda.como_importe("1,234.5"), busqueda.como_importe("(500)"), busqueda.como_importe("12a"), busqueda.como_importe("1.234")),
                             (D("1234.50"), D("500.00"), None, None))
            self.assertEqual((busqueda.como_uuid("12000000"), busqueda.como_uuid("12ab0000"), busqueda.como_rfc(" tun160415ab7 ")),
                             (None, "12ab0000", "TUN160415AB7"))
            self.assertEqual(busqueda.buscar("EXPORTACION", rol="auxiliar").eventos, [])       # la bitácora no es de todos
        r = self.con.get(f"{R}/buscar/?q=23,200.00")
        t = texto(r)
        self.assertContains(r, 'id="q_buscar"')
        self.assertIn("«23,200.00» se buscó como folio, importe, texto · 3 resultados.", t)
        self.assertIn("20,000.00 23,200.00 total (con impuestos)", t)
        self.assertIn("total (con impuestos)", t)
        self.assertIn("importe de una línea · total de la póliza", t)
        self.assertContains(self.con.get(f"{R}/buscar/?q=no-existe-9911"), "Sin resultados")
        self.assertContains(self.con.get(f"{R}/polizas/"), 'id="buscar_q"')                  # «/» lleva a la búsqueda desde cualquier pantalla
        self.assertContains(self.con.get(f"{R}/polizas/"), "libro/consulta.js")

    def test_el_mismo_folio_en_dos_empresas_cada_pestana_ve_el_suyo(self):
        with self.ctx(self.a, rol="auxiliar", periodo=ENE):
            p = self.simple("777.00", fecha=date(2027, 1, 4), concepto="Renta de enero de Servicios Norte")
            sno = self.val(p, periodo=ENE)
        with self.en():
            rcn = Poliza.objects.get(folio=sno.folio)                          # el mismo folio existe en las dos empresas
            self.assertNotEqual(rcn.concepto, "Renta de enero de Servicios Norte")
            self.assertEqual([(x.id, x.concepto) for x in busqueda.buscar(sno.folio).polizas], [(rcn.id, rcn.concepto)])
            self.assertEqual(busqueda.buscar("777.00").total, 0)               # el importe de la otra empresa aquí no existe
            self.assertEqual(busqueda.buscar("Servicios Norte").polizas, [])
        with self.ctx(self.a, rol="auxiliar", periodo=ENE):
            self.assertEqual([(x.id, x.concepto) for x in busqueda.buscar(sno.folio).polizas], [(sno.poliza_id, "Renta de enero de Servicios Norte")])
            self.assertEqual(busqueda.buscar("V-101").total, 0)
            self.assertEqual(busqueda.buscar("TUN160415AB7").total, 0)
            self.assertEqual(busqueda.buscar("23,200.00").total, 0)
        s_ene = f"/e/{SNO}/{ENE}"
        en_rcn, en_sno = self.con.get(f"{R}/buscar/?q={sno.folio}"), self.con.get(f"{s_ene}/buscar/?q={sno.folio}")
        self.assertContains(en_rcn, rcn.concepto)
        self.assertNotContains(en_rcn, "Renta de enero de Servicios Norte")
        self.assertContains(en_sno, "Renta de enero de Servicios Norte")
        self.assertNotContains(en_sno, rcn.concepto)
        self.assertContains(en_rcn, f"{R}/polizas/{rcn.id}/")
        self.assertContains(en_sno, f"{s_ene}/polizas/{sno.poliza_id}/")
        self.assertNotContains(en_sno, RCN)
        # Los filtros y el diario también: la misma consulta en cada pestaña da lo de su empresa.
        self.assertEqual(texto(self.con.get(f"{s_ene}/polizas/?q=Talleres")).count("Talleres Unidos"), 0)
        cli_b = cliente(self.aux_b)                                            # sin asignación en RCN: no entra, busque lo que busque
        self.assertIn(cli_b.get(f"{R}/buscar/?q={sno.folio}").status_code, (403, 404))

    # ══════════════════════════════════════════════════════════════════ F05.1 · Filtros visibles, guardables y exportación
    def test_filtros_del_diario_visibles_y_en_la_ruta(self):
        def folios(**kw):
            return [p.folio for p in consultas.diario(ENE, **kw)]

        def pol(*ns):
            return [self.k.polizas[n].folio for n in ns]
        with self.en():
            self.assertEqual(len(folios()), 13)                               # doce de enero y la apertura del periodo
            self.assertEqual(folios(tercero="talleres"), pol("D-01", "D-02", "I-02"))
            self.assertEqual(folios(tercero="TUN160415AB7"), pol("D-01", "D-02", "I-02"))
            self.assertEqual(folios(tipo="egreso"), pol("E-01", "E-02", "E-03"))
            self.assertEqual(folios(sucursal="A"), pol("D-01", "D-02", "D-05"))
            self.assertEqual(folios(sucursal="B"), pol("D-03", "D-05"))
            self.assertEqual(folios(sucursal="-"), pol("D-06"))               # lo que está «Por asignar»
            self.assertEqual(folios(cuenta=RENTA), pol("D-05"))
            self.assertEqual(folios(cuenta="601"), pol("D-05", "D-06"))       # una cuenta de cualquier nivel
            self.assertEqual(folios(importe=D("15000.00")), pol("I-02"))
            self.assertEqual(folios(desde=date(2027, 1, 20), hasta=date(2027, 1, 22)), pol("E-02", "E-03"))
            self.assertEqual(folios(tipo="egreso", tercero="garza"), pol("E-02"))            # los filtros se suman
            self.assertEqual(folios(tipo="egreso", orden="-importe"), pol("E-01", "E-03", "E-02"))
            self.assertEqual(folios(tipo="ingreso", orden="-fecha"), pol("I-03", "I-02", "I-01"))
            self.assertEqual(folios(moneda="MXN", tipo="ingreso"), pol("I-01", "I-02", "I-03"))
            self.assertEqual(folios(q="v-102"), pol("D-03", "I-01"))
        # La ruta de ejemplo de A49: …/polizas?cliente=…  Lo que acota la lista se ve en pantalla.
        r = self.con.get(f"{R}/polizas/?cliente=TALLERES&tipo=ingreso")
        t = texto(r)
        self.assertIn("Filtros activos: Tipo: Ingreso × Tercero: TALLERES × Quitar todos", t)
        self.assertIn("Total · 1 póliza 17,068.97 17,068.97", t)
        self.assertContains(r, 'href="?tercero=TALLERES" title="Quitar este filtro"')        # quitar «Tipo» deja el otro
        self.assertContains(r, f'href="{R}/polizas/exportar.csv?tipo=ingreso&amp;tercero=TALLERES"')
        self.assertContains(r, "Exportar CSV con estos filtros")
        # Un filtro ilegible no se aplica y se avisa: nunca «todo» en silencio.
        r = self.con.get(f"{R}/polizas/?tipo=egreso&sucursal=Z&desde=2026-12-01&importe=abc&orden=azar&cuenta=x&moneda=EUR")
        for aviso in ("La sucursal «Z» no existe en esta empresa: no se aplicó.", "«abc» no es un importe: no se aplicó.",
                      "«Desde 2026-12-01» no es una fecha de 2027-01: no se aplicó. Para otro mes cambia el periodo de la ruta.",
                      "Orden «azar» desconocido: se usó la fecha.", "Cuenta «x» ilegible: no se aplicó.",
                      "La moneda «EUR» no está habilitada en esta empresa: no se aplicó."):
            self.assertContains(r, aviso)
        self.assertIn("Filtros activos: Tipo: Egreso × Quitar todos", texto(r))
        self.assertIn("Total · 3 pólizas", texto(r))
        r = self.con.get(f"{R}/polizas/?sucursal=-")
        self.assertIn("Filtros activos: Sucursal: Por asignar ×", texto(r))
        self.assertContains(self.con.get(f"{R}/polizas/?q=zzz-nada"), "Sin pólizas con ese filtro.")
        self.assertContains(self.con.get(f"{R}/polizas/?tipo=bogus"), "Tipo de póliza «bogus» desconocido: no se aplicó.")

    def test_filtros_guardables_por_rol_sin_empresa_ni_periodo(self):
        r = self.aux.post(f"{R}/filtros/guardar/", dict(pantalla="polizas", nombre="  Egresos   de A ",
                                                        consulta=f"tipo=egreso&sucursal=A&rfc={SNO}&periodo=2026-12&empresa=9&x=1"))
        self.assertRedirects(r, f"{R}/polizas/?tipo=egreso&sucursal=A", fetch_redirect_response=False)
        with self.en():
            f = FiltroGuardado.objects.get()
            self.assertEqual((f.pantalla, f.rol, f.nombre, f.consulta, f.creado_por), ("polizas", "auxiliar", "Egresos de A", "tipo=egreso&sucursal=A", "aux_a"))
        self.aux.post(f"{R}/filtros/guardar/", dict(pantalla="polizas", nombre="egresos de a", consulta="sucursal=A&tipo=egreso"))     # idempotente
        r = self.aux.post(f"{R}/filtros/guardar/", dict(pantalla="polizas", nombre="Egresos de A", consulta="tipo=ingreso"), follow=True)
        self.assertContains(r, "FIL-3 · Ya hay un filtro «Egresos de A» para tu función: retíralo o usa otro nombre.")
        r = self.aux.post(f"{R}/filtros/guardar/", dict(pantalla="polizas", nombre="Vacío", consulta="rfc=X"), follow=True)
        self.assertContains(r, "FIL-2 · No hay filtros activos que guardar.")
        r = self.aux.post(f"{R}/filtros/guardar/", dict(pantalla="auxiliar", nombre="Banco al 15", consulta=f"cuenta={B}&al=2027-01-15"))
        self.assertRedirects(r, f"{R}/auxiliares/?cuenta={B}&al=2027-01-15", fetch_redirect_response=False)
        with self.en():
            self.assertEqual(FiltroGuardado.objects.count(), 2)
            self.assertEqual([x.nombre for x in filtros.del_rol("polizas")], ["Egresos de A"])
        with self.en("contador"):
            self.assertEqual(filtros.del_rol("polizas"), [])                   # cada función ve los suyos
        # El filtro guardado se aplica al periodo y a la empresa de la ruta en que se use.
        r = self.aux.get(f"{R}/polizas/")
        self.assertContains(r, '<a href="?tipo=egreso&amp;sucursal=A">Egresos de A</a>')
        self.assertNotContains(self.con.get(f"{R}/polizas/"), "Egresos de A")
        self.assertNotContains(self.aux.get(f"{S}/polizas/"), "Egresos de A")                # en otra empresa no existe
        self.assertContains(self.aux.get(f"{R}/auxiliares/"), "Banco al 15")
        # El socio consulta: no guarda filtros (FIL-1) ni por la pantalla ni por el servicio.
        self.assertEqual(self.soc.post(f"{R}/filtros/guardar/", dict(pantalla="polizas", nombre="x", consulta="tipo=egreso")).status_code, 403)
        with self.en("socio"), self.assertRaises(ErrorCatalogo) as cm:
            filtros.guardar("polizas", "x", "tipo=egreso")
        self.assertEqual(cm.exception.codigo, "FIL-1")
        # Retirar: sólo los de la propia función; el registro queda (quién y cuándo).
        r = self.con.post(f"{R}/filtros/{f.id}/retirar/", follow=True)
        self.assertContains(r, "FIL-2 · El filtro no existe para tu función o ya estaba retirado.")
        r = self.aux.post(f"{R}/filtros/{f.id}/retirar/", follow=True)
        self.assertContains(r, "Filtro «Egresos de A» retirado.")
        with self.en():
            f = FiltroGuardado.objects.get(pk=f.id)
            self.assertEqual((f.retirado_por, f.retirado_en is not None, filtros.del_rol("polizas")), ("aux_a", True, []))
            self.assertEqual(list(Bitacora.objects.filter(evento__startswith="FILTRO_").order_by("id").values_list("evento", flat=True)),
                             ["FILTRO_GUARDADO", "FILTRO_GUARDADO", "FILTRO_RETIRADO"])
        for sql in ("DELETE FROM @.filtro_guardado", "UPDATE @.filtro_guardado SET consulta = 'tipo=diario'"):
            with self.assertRaises(DatabaseError), transaction.atomic():
                sql_dueno(self.c, sql)

    def test_exportar_imprime_filtros_rango_moneda_y_rfc(self):
        r = self.con.get(f"{R}/polizas/exportar.csv?tipo=egreso&desde=2027-01-20&proveedor=garza&x=1")
        self.assertEqual(r["Content-Type"], "text/csv; charset=utf-8")
        self.assertRegex(r["Content-Disposition"], rf'^attachment; filename="polizas_{RCN}_{ENE}_\d{{8}}_\d{{4}}\.csv"$')
        csv_ = r.content.decode("utf-8-sig").splitlines()
        self.assertEqual(csv_[:5], [f"# RFC: {RCN}", "# Razón social: Refacciones del Centro Norte", f"# Periodo: {ENE}",
                                    "# Rango: 2027-01-20 a 2027-01-31", "# Moneda: importes en MXN"])
        self.assertEqual(csv_[5], "# Filtros: Tipo=Egreso; Tercero=garza; Desde=20/01/2027")
        self.assertRegex(csv_[6], r"^# Generado: \d{4}-\d\d-\d\d \d\d:\d\d por contador$")
        self.assertEqual(csv_[7], "poliza,fecha,tipo,concepto,cuenta,nombre,sucursal,documento,moneda,importe_original,tipo_cambio,debe,haber")
        e02 = self.k.polizas["E-02"].folio
        self.assertEqual([x.split(",")[0] for x in csv_[8:-1]], [e02] * 4)
        self.assertEqual(csv_[-1], "TOTALES,,,1 pólizas,,,,,,,,11133.33,11133.33")
        todo = self.con.get(f"{R}/polizas/exportar.csv").content.decode("utf-8-sig").splitlines()
        self.assertEqual((todo[3], todo[5]), ("# Rango: 2027-01-01 a 2027-01-31", "# Filtros: (ninguno)"))
        self.assertIn(",601-02-000,", "\n".join(x for x in todo if ",A," in x))                 # la sucursal viaja en su columna
        with self.en():
            ev = Bitacora.objects.filter(evento="EXPORTACION").order_by("id").first()
            self.assertEqual(ev.detalle, {"reporte": "polizas", "filtros": {"periodo": ENE, "consulta": "tipo=egreso&tercero=garza&desde=2027-01-20"},
                                          "renglones": 4})
        self.assertNotIn(RCN, self.con.get(f"{S}/polizas/exportar.csv").content.decode("utf-8-sig"))      # cada pestaña exporta lo suyo

    # ══════════════════════════════════════════════════════════════════ F05.3 · De la cifra al soporte, con el instrumento
    def _href(self, r, patron):
        m = re.search(rf'href="([^"]*{patron}[^"]*)"', r.content.decode())
        self.assertIsNotNone(m, patron)
        return m.group(1).replace("&amp;", "&")

    def test_de_la_balanza_al_xml_en_cuatro_pantallas_con_medicion(self):
        r = self.con.get(f"{R}/balanza/")
        self.assertContains(r, 'id="sin_mediciones"')
        self.assertIn("Sin mediciones: nadie ha medido todavía este recorrido en esta empresa. La meta no se da por cumplida.", texto(r))
        self.assertIn("en 4 clics y 60 segundos", texto(r))
        with self.en("contador"):
            self.assertEqual((recorrido.metas(), recorrido.resumen()["mediciones"]), ((4, 60), 0))
        r = self.con.post(f"{R}/recorrido/iniciar/", dict(origen=f"{R}/balanza/"))
        self.assertRedirects(r, f"{R}/balanza/", fetch_redirect_response=False)
        r = self.con.get(f"{R}/balanza/")                                      # la pantalla de partida no cuenta
        self.assertIn("Midiendo desde las", texto(r))
        self.con.get(f"{R}/balanza/", HTTP_HX_REQUEST="true")                  # ni las consultas parciales
        with self.en("contador"):
            self.assertEqual(recorrido.en_curso().clics, 0)
        r = self.con.get(self._href(r, r"auxiliares/\?cuenta=401-00-000"))     # 1 · balanza → mayor de Ventas
        self.assertIn("mayor (incluye sus subcuentas)", texto(r))
        r = self.con.get(f"{R}/auxiliares/" + self._href(r, rf"\?cuenta={V}"))  # 2 · mayor → auxiliar
        self.assertIn("auxiliar", texto(r))
        d01 = self.k.polizas["D-01"]
        r = self.con.get(self._href(r, rf"/polizas/{d01.poliza_id}/"))         # 3 · auxiliar → póliza
        self.assertContains(r, 'id="soporte"')
        self.assertIn("XML de V-101", texto(r))
        with self.en("contador"):
            self.assertEqual((recorrido.en_curso().clics, recorrido.en_curso().estado), (3, "en_curso"))
            fa = DocumentoFiscal.objects.get(referencia="V-101").fuente
        url = self._href(r, r"/originales/\d+/ver/")
        self.assertEqual(url, f"{R}/originales/{fa.id}/ver/")
        x = self.con.get(url)                                                  # 4 · póliza → XML tal como se recibió
        self.assertEqual((x.status_code, x["Content-Type"], x["X-Content-Type-Options"], x["Content-Security-Policy"]),
                         (200, "text/plain; charset=utf-8", "nosniff", "default-src 'none'; sandbox"))
        self.assertEqual((hashlib.sha256(x.content).hexdigest(), x["X-Original-Huella"]), (fa.huella, fa.huella))      # el original, byte por byte
        self.assertIn(b'Folio="101"', x.content)
        with self.en("contador"):
            m = MedicionRecorrido.objects.get()
            self.assertEqual((m.usuario, m.rol, m.origen, m.estado, m.destino, m.clics, len(m.pasos)),
                             ("contador", "contador", f"{R}/balanza/", "terminada", "xml", 4, 4))
            self.assertEqual([p["ruta"].split("?")[0].rsplit("/", 2)[-2] for p in m.pasos], ["auxiliares", "auxiliares", str(d01.poliza_id), "ver"])
            self.assertLess(m.segundos, D("60"))
            self.assertIsNone(recorrido.en_curso())
            self.assertEqual(recorrido.resumen(), dict(mediciones=1, cumplen=1, meta_clics=4, meta_segundos=60, personas=["contador"]))
            ev = Bitacora.objects.filter(evento="RECORRIDO_MEDIDO").get()
            self.assertEqual((ev.detalle["clics"], ev.detalle["destino"]), (4, "xml"))
        t = texto(self.con.get(f"{R}/balanza/"))
        self.assertIn("contador (contador) XML del comprobante 4", t)
        self.assertIn("✓ dentro", t)
        self.con.get(f"{R}/polizas/")                                          # sin medición en curso, navegar no cuenta nada
        with self.en("contador"):
            self.assertEqual(MedicionRecorrido.objects.get().clics, 4)
        # El original de otra empresa no existe en esta pestaña.
        self.assertEqual(self.con.get(f"{S}/originales/{fa.id}/ver/").status_code, 404)
        self.assertEqual(self.con.get(f"{R}/originales/999999/ver/").status_code, 404)

    def test_de_la_balanza_al_renglon_bancario_y_una_medicion_fuera_de_meta(self):
        self.aux.post(f"{R}/recorrido/iniciar/", dict(origen="https://otro.sitio/"))             # un origen ajeno se ignora
        with self.en():
            self.assertEqual(recorrido.en_curso().origen, f"{R}/balanza/")
        r = self.aux.get(f"{R}/balanza/")
        r = self.aux.get(self._href(r, r"auxiliares/\?cuenta=102-00-000"))     # 1
        r = self.aux.get(f"{R}/auxiliares/" + self._href(r, rf"\?cuenta={B}"))  # 2
        i02 = self.k.polizas["I-02"]
        r = self.aux.get(self._href(r, rf"/polizas/{i02.poliza_id}/"))         # 3
        self.assertIn("Renglón MB-302 del estado de", texto(r))
        with self.en():
            mov = MovimientoBancario.objects.get(mov_id="MB-302")
            s = soporte.de_poliza(Poliza.objects.get(pk=i02.poliza_id))
            self.assertEqual([(x.clase, x.titulo.split(" del estado")[0]) for x in s], [("xml", "XML de V-101"), ("banco", "Renglón MB-302")])
            self.assertEqual(s[1].fuente.id, mov.corte.fuente_id)
            # Una captura manual con evidencia en texto no tiene original enlazado: se dice, no se inventa.
            self.assertEqual(soporte.de_poliza(Poliza.objects.get(pk=self.k.polizas["apertura"].poliza_id)), [])
        r = self.aux.get(self._href(r, rf"/bancos/movimiento/{mov.id}/"))      # 4 · el renglón bancario
        self.assertEqual(r.status_code, 200)
        self.assertIn("MB-302", texto(r))
        with self.en():
            m = MedicionRecorrido.objects.get(estado="terminada")
            self.assertEqual((m.usuario, m.destino, m.clics), ("aux_a", "banco", 4))
        # Una persona que da vueltas: la medición lo dice, no lo esconde.
        self.aux.post(f"{R}/recorrido/iniciar/", dict(origen=f"{R}/balanza/?nivel=3"))
        for ruta in (f"{R}/balanza/?nivel=3", f"{R}/polizas/", f"{R}/auxiliares/", f"{R}/auxiliares/?cuenta={B}", f"{R}/polizas/{i02.poliza_id}/",
                     f"{R}/bancos/movimiento/{mov.id}/"):
            self.assertEqual(self.aux.get(ruta).status_code, 200, ruta)
        with self.en():
            fuera = recorrido.recientes(5)[0]
            self.assertEqual((fuera.clics, fuera.destino, fuera.en_clics, fuera.cumple), (5, "banco", False, False))
            self.assertEqual(recorrido.resumen(), dict(mediciones=2, cumplen=1, meta_clics=4, meta_segundos=60, personas=["aux_a"]))
        self.assertIn("✕ fuera · clics", texto(self.aux.get(f"{R}/balanza/")))
        # Empezar otra abandona la anterior; abandonar no cuenta para la meta.
        self.aux.post(f"{R}/recorrido/iniciar/", dict(origen=f"{R}/balanza/"))
        self.aux.post(f"{R}/recorrido/iniciar/", dict(origen=f"{R}/balanza/"))
        r = self.aux.post(f"{R}/recorrido/abandonar/", follow=True)
        self.assertContains(r, "Medición abandonada: no cuenta para la meta.")
        with self.en():
            self.assertEqual(sorted(MedicionRecorrido.objects.values_list("estado", flat=True)), ["abandonada", "abandonada", "terminada", "terminada"])
            self.assertEqual(recorrido.resumen()["mediciones"], 2)
        for sql in ("DELETE FROM @.medicion_recorrido", "UPDATE @.medicion_recorrido SET clics = 1, segundos = 1 WHERE estado = 'terminada'"):
            with self.assertRaises(DatabaseError), transaction.atomic():
                sql_dueno(self.c, sql)

    # ══════════════════════════════════════════════════════════════════ F05.4 · Pantalla de sucursales
    def test_pantalla_de_sucursales_reporte_asignacion_y_exportacion(self):
        r = self.con.get(f"{R}/sucursales/")
        t = texto(r)
        for trozo in ("401-01-000 Ventas 16 % 20,000.00 5,000.00 25,000.00", "Ventas netas 18,000.00 5,000.00 23,000.00",
                      "601-02-000 Renta 6,000.00 4,000.00 10,000.00", "601-10-000 Honorarios 10,000.00 10,000.00",
                      "Resultado (ingresos − costos − gastos) 12,000.00 1,000.00 (10,000.00) 3,000.00",
                      "Sucursales + «Por asignar» = consolidado.", "Por asignar · 1 línea · 10,000.00", "aux_a (validó la póliza)",
                      "A 60 % / B 40 % 01/01/2027 – vigente " + BASE_REPARTO + " propuso aux_a ✓ Aprobada contador"):
            self.assertIn(trozo, t, trozo)
        for ancla in ('id="reporte"', 'id="por_asignar"', 'id="reglas"', 'id="lista"', 'id="consolidado"', 'id="exportar"'):
            self.assertContains(r, ancla)
        with self.en():
            linea_id = sucursales.pendientes(INI, FIN)[0].linea.id
        # El auxiliar asigna desde la pantalla; una suma incompleta se rechaza con su código.
        r = self.aux.post(f"{R}/sucursales/accion/", dict(accion="asignar", linea=linea_id, imp_A="6000.00", imp_B="", motivo="Asesoría"), follow=True)
        self.assertContains(r, "SUC-8 · Σ asignaciones 6,000.00 ≠ importe original 10,000.00: la línea se asigna completa.")
        r = self.aux.post(f"{R}/sucursales/accion/", dict(accion="asignar", linea=linea_id, imp_A="6000.00", imp_B="4000.00",
                                                          motivo="Asesoría del contrato de renta: mismo reparto"), follow=True)
        self.assertEqual(r.status_code, 200)
        with self.en():
            self.assertEqual(sucursales.pendientes(INI, FIN), [])
            a = AsignacionDimension.objects.get()
            self.assertEqual((a.asignado_por, sorted((p.sucursal, p.importe) for p in a.partes.all())),
                             ("aux_a", [("A", D("6000.00")), ("B", D("4000.00"))]))
        t = texto(self.con.get(f"{R}/sucursales/"))
        self.assertIn("Por asignar · 0 líneas · 0.00 ✓ Ninguna línea de resultados del rango está sin sucursal.", t)
        self.assertIn("601-10-000 Honorarios 6,000.00 4,000.00 10,000.00", t)
        self.assertIn("asignada: A 6,000.00 · B 4,000.00", texto(self.con.get(f"{R}/polizas/{self.pid('D-06')}/")))
        # El socio consulta el reporte y no opera.
        self.assertEqual(self.soc.get(f"{R}/sucursales/").status_code, 200)
        r = self.soc.post(f"{R}/sucursales/accion/", dict(accion="anular", asignacion=a.id, motivo="x"), follow=True)
        self.assertContains(r, "SUC-1")
        # Exportación: filtros, rango, moneda y RFC; Σ columnas = consolidado.
        r = self.con.get(f"{R}/sucursales/exportar.csv")
        csv_ = r.content.decode("utf-8-sig").splitlines()
        self.assertEqual(csv_[:3], [f"# RFC: {RCN}", "# Razón social: Refacciones del Centro Norte", f"# Periodo: {ENE}"])
        self.assertIn("# Rango: 2027-01-01 a 2027-01-31", csv_)
        self.assertIn("# Moneda: importes en MXN", csv_)
        self.assertEqual(csv_[-4:], ["601-02-000,Renta,6000.00,4000.00,0.00,10000.00", "601-10-000,Honorarios,6000.00,4000.00,0.00,10000.00",
                                     ",TOTAL Gastos generales,12000.00,8000.00,0.00,20000.00", ",RESULTADO,6000.00,-3000.00,0.00,3000.00"])
        # La ficha del comprobante dice de qué sucursal es y por qué.
        with self.en():
            v102 = DocumentoFiscal.objects.get(referencia="V-102")
        self.assertIn("Sucursal B (lugar de expedición) · expedido en CP 66220", texto(self.con.get(f"{R}/facturas/{v102.id}/")))
