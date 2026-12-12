"""F06A · Activos fijos (biblia §9.6 · M26 · A20 · A47 · B-26 · RQ-27 · N-16 · HZ-19).

Aceptación, por el camino real (cada póliza con su decisión):
  · P3 con ficha: laptop de 20,000.00 a 48 meses → 47 × 416.67 + 416.51 = 20,000.00; enero y febrero una sola vez cada uno
    y las cifras de P3 no cambian (resultado de enero 204,974.53 · flujo 115,050.40 / (20,000.00) / 4,103.20).
  · RQ-27: recalcular o validar otra vez el mes = 0 efectos; la base lo impide además con un índice único.
  · Papel fiscal aparte (30 % → 500.00 al mes desde febrero): no toca el diario.
  · Baja y venta con resultado; el cobro de la venta es flujo de inversión por ambos métodos.
  · HZ-19: una empresa sin activos cierra con la declaración del contador.
"""
from datetime import date
from decimal import Decimal as D

from django.db import connection, transaction
from django.db.utils import DatabaseError
from django.test import TestCase, override_settings

from libro import activos, catalogo, consultas, dolares, estados, parametros
from libro.activos import ErrorActivo
from libro.contabilidad import clave_idempotente, contabilizar, huella_propuesta, linea, proponer_contrapartida
from libro.escenario_fx import ENE, FEB, p3
from libro.models import Activo, ActivoBaja, Bitacora, Depreciacion, Poliza, PolizaLinea

from .base import BANCO, CAPITAL, MIC, SNO, Nucleo, ajustes, cliente, nucleo, sql_dueno

HOY = override_settings(FECHA_OPERATIVA="2027-03-01")
EQUIPO, DEP_ACUM, DEPRECIACION, IVA_NC = "156-01-000", "171-07-000", "601-13-000", "209-01-000"
DIC, MAR = "2026-12", "2027-03"
POR_COBRAR, OTROS = "107-00-000", "704-00-000"


def lineas(poliza_id):
    return [(l.cuenta_id, f"{l.debe:.2f}", f"{l.haber:.2f}") for l in PolizaLinea.objects.filter(poliza_id=poliza_id).order_by("renglon")]


def negados(permiso):
    return Bitacora.objects.filter(evento="PERMISO_DENEGADO", detalle__permiso=permiso).count()


def revertir(empresa, poliza_id, fecha, motivo="Registrada por error"):
    esp = proponer_contrapartida(Poliza.objects.get(pk=poliza_id), fecha, motivo)
    return contabilizar(esp, clave_idem=clave_idempotente(empresa.rfc, "REVERSION", poliza_id), huella_vista=huella_propuesta(esp),
                        rfc_ruta=empresa.rfc)


def resultado(hasta, desde=None):
    return -sum((consultas.saldo(m, hasta=hasta, desde=desde) for m in ("401-00-000", "402-00-000", "601-00-000", "701-00-000", "702-00-000")), D(0))


# ════════════════════════════════════════════════════════════════════ P3 con la ficha de la laptop
@HOY
@ajustes
class P3ConActivos(Nucleo, TestCase):
    """P3 (laboratorio): la laptop de E-02 con ficha; el contador valida la cuota de enero y la de febrero desde «Activos»."""

    @classmethod
    def setUpTestData(cls):
        nucleo(cls)
        cls.k = p3(cls.a, cls.contador, cls.aux_a, cls.fiscal, hasta="febrero", con_activos=True)
        cls.af = cls.k.laptop
        cls.con, cls.aux = cliente(cls.contador), cliente(cls.aux_a)

    def test_p3_no_cambia_y_cada_mes_se_registra_una_vez(self):
        """Aceptación F06A · enero y febrero, una cuota cada uno, con las mismas cifras de P3."""
        with self.ctx(rol="contador", periodo=FEB):
            for nombre, fecha, numero in (("D-05", date(2027, 1, 31), 1), ("D-06", date(2027, 2, 28), 2)):
                r = self.k.polizas[nombre]
                p = Poliza.objects.get(pk=r.poliza_id)
                self.assertEqual((p.tipo, p.fecha_economica, p.validado_rol), ("diario", fecha, "contador"))
                self.assertEqual(lineas(p.id), [(DEPRECIACION, "416.67", "0.00"), (DEP_ACUM, "0.00", "416.67")])
                d = Depreciacion.objects.get(poliza_id=p.id)
                self.assertEqual((d.activo_id, d.mes, d.numero, d.importe), (self.af.id, f"{fecha:%Y-%m}", numero, D("416.67")))
                self.assertIn(f"mes {numero} de 48", p.concepto)
            self.assertEqual(Depreciacion.objects.count(), 2)
            self.assertEqual(resultado(date(2027, 1, 31), desde=date(2027, 1, 1)), D("204974.53"))
            f = dolares.flujo_de_efectivo(date(2027, 1, 1), date(2027, 1, 31))
            self.assertEqual((f["operacion"], f["inversion"], f["financiamiento"], f["efecto_cambiario"]),
                             (D("115050.40"), D("-20000.00"), D("0.00"), D("4103.20")))
            self.assertEqual(consultas.saldo(DEP_ACUM, hasta=date(2027, 2, 28)), D("-833.34"))
            self.assertEqual(consultas.verificar_saldos(), [])

    def test_plan_47_cuotas_de_416_67_y_la_ultima_de_416_51(self):
        """Línea recta por vida útil: el último mes absorbe el residual de centavos. 47 × 416.67 + 416.51 = 20,000.00."""
        with self.ctx(rol="contador", periodo=FEB):
            plan = activos.plan(Activo.objects.get(pk=self.af.id))
        self.assertEqual(len(plan), 48)
        self.assertEqual({c.importe for c in plan[:47]}, {D("416.67")})
        self.assertEqual(plan[-1].importe, D("416.51"))
        self.assertEqual(sum(c.importe for c in plan), D("20000.00"))
        self.assertEqual((plan[0].mes, plan[0].numero, plan[-1].mes, plan[-1].numero, plan[-1].acumulada), ("2027-01", 1, "2030-12", 48, D("20000.00")))

    def test_rq27_repetir_el_mes_da_cero_efectos(self):
        """RQ-27 · la cuota es única por activo y mes: validar otra vez devuelve la póliza existente; otra póliza no entra."""
        with self.ctx(rol="contador", periodo=FEB):
            antes = self.conteos() + (Depreciacion.objects.count(),)
            q = next(x for x in activos.cuotas(FEB) if x.activo.id == self.af.id)
            self.assertEqual((q.publicada.poliza_id, q.cuota.numero, q.atrasadas), (self.k.polizas["D-06"].poliza_id, 2, []))
            r = activos.validar_cuota(FEB, self.af.id, q.huella, SNO)
            self.assertEqual((r.nuevo, r.folio), (False, self.k.polizas["D-06"].folio))
            self.assertEqual(self.conteos() + (Depreciacion.objects.count(),), antes)
            # La misma cuota con otra clave (otro clic, otra pantalla, una tarea): C05 y nada escrito.
            e = self.assertRechazo("C05", None, q.contenido, periodo=FEB)
            self.assertEqual(e.mensaje, f"AF-001 ya está contabilizado (depreciacion): {self.k.polizas['D-06'].folio}.")
            # Aun con otro evento de origen, la cuota del mes no se repite.
            otra = dict(q.contenido, evento=dict(q.contenido["evento"], origen="AF-001/otra-vez"))
            e = self.assertRechazo("C05", None, otra, periodo=FEB)
            self.assertEqual(e.mensaje, f"AF-001 ya tiene la cuota de febrero 2027: {self.k.polizas['D-06'].folio}.")
            self.assertEqual(Depreciacion.objects.count(), 2)
        # Y la base no admite una segunda cuota vigente del mismo activo y mes, ni al dueño.
        with self.assertRaises(DatabaseError), transaction.atomic():
            sql_dueno(self.a, "INSERT INTO @.depreciacion (activo_id, mes, numero, importe, poliza_id) "
                              "SELECT activo_id, mes, numero, importe, poliza_id FROM @.depreciacion WHERE mes = %s", [FEB])

    def test_la_cuota_no_se_captura_con_otro_importe_ni_en_otra_fecha(self):
        with self.ctx(rol="contador", periodo=MAR):
            q = next(x for x in activos.cuotas(MAR) if x.activo.id == self.af.id)
            self.assertEqual((q.publicada, q.cuota.importe, q.cuota.numero, q.version), (None, D("416.67"), 3, 1))
            mala = dict(q.contenido, lineas=[linea(DEPRECIACION, debe="500.00"), linea(DEP_ACUM, haber="500.00")],
                        depreciaciones=[dict(activo_id=self.af.id, mes=MAR, importe="500.00")])
            e = self.assertRechazo("C10", None, mala, periodo=MAR)
            self.assertEqual(e.mensaje, "La cuota 3 de 48 de AF-001 es 416.67, no 500.00.")
            self.assertRechazo("C04", None, dict(q.contenido, fecha="2027-03-15"), periodo=MAR)
            dos = dict(q.contenido, depreciaciones=q.contenido["depreciaciones"] * 2)
            self.assertRechazo("C10", "Cada cuota de depreciación es una póliza: una por activo y mes.", dos, periodo=MAR)

    def test_la_cuota_la_valida_el_contador(self):
        with self.ctx(rol="contador", periodo=MAR):
            q = next(x for x in activos.cuotas(MAR) if x.activo.id == self.af.id)
        with self.ctx(rol="auxiliar", periodo=MAR):
            antes = self.conteos()
            with self.assertRaises(Exception) as cm:
                activos.validar_cuota(MAR, self.af.id, q.huella, SNO)
            self.assertEqual((cm.exception.codigo, cm.exception.mensaje), ("C12", "La cuota de depreciación la valida el contador."))
            self.assertEqual(self.conteos(), antes)
        with self.ctx(rol="contador", periodo=MAR):
            # La huella es la de lo que se vio: con otra, C12.
            with self.assertRaises(Exception) as cm:
                activos.validar_cuota(MAR, self.af.id, "0" * 64, SNO)
            self.assertEqual(cm.exception.codigo, "C12")
            r = activos.validar_cuota(MAR, self.af.id, q.huella, SNO)
            self.assertTrue(r.nuevo)
            self.assertEqual(Depreciacion.objects.get(poliza_id=r.poliza_id).numero, 3)

    def test_papel_fiscal_aparte_500_al_mes_desde_febrero(self):
        """N-16 · 30 % anual sobre 20,000.00 por meses completos de uso: la laptop entró el 14/01, así que enero no deduce."""
        with self.ctx(rol="contador", periodo=FEB):
            a = Activo.objects.get(pk=self.af.id)
            self.assertEqual((a.tasa_fiscal, a.moi_deducible), (D("30.00"), D("20000.00")))
            self.assertIn("Art. 34", a.fuente_fiscal)
            antes = self.conteos()
            t = {r.mes: r for r in activos.tabla(a)}
            self.assertEqual((t[ENE].fiscal, t[FEB].fiscal, t[FEB].fiscal_acumulada, t[ENE].diferencia, t[FEB].diferencia),
                             (D("0.00"), D("500.00"), D("500.00"), D("416.67"), D("-83.33")))
            self.assertEqual(sum(r.fiscal for r in t.values()), D("20000.00"))
            self.assertEqual(max(m for m, r in t.items() if r.fiscal), "2030-05")          # 40 meses de 500.00
            p = activos.papel_fiscal(FEB)
            self.assertEqual((p["contable"], p["fiscal"], p["diferencia"], p["filas"][0]["meses"]), (D("833.34"), D("500.00"), D("333.34"), 1))
            self.assertIn("Preliminar", p["aviso"])
            self.assertEqual(self.conteos(), antes, "El papel fiscal no escribe nada")

    def test_catalogo_y_cuadre_contra_el_mayor(self):
        with self.ctx(rol="contador", periodo=FEB):
            fin = date(2027, 2, 28)
            x, = activos.catalogo_de_activos(fin)
            self.assertEqual((x["estado"], x["costo"], x["acumulada"], x["libros"]), ("En uso", D("20000.00"), D("833.34"), D("19166.66")))
            self.assertEqual([(c["cuenta"].codigo, c["libros"], c["fichas"], c["coincide"]) for c in activos.cuadre(fin)],
                             [(EQUIPO, D("20000.00"), D("20000.00"), True), (DEP_ACUM, D("833.34"), D("833.34"), True)])
            self.assertEqual(activos.candidatos(), [])
            self.assertEqual(activos.estado_para_cierre(FEB)["estado"], "al_corriente")
            m = activos.estado_para_cierre(MAR)
            self.assertEqual((m["estado"], len(m["cuotas"]), m["mensaje"]), ("pendiente", 1, "Activos fijos: 1 cuota(s) de depreciación sin validar."))

    def test_la_contrapartida_deja_la_cuota_pendiente_otra_vez(self):
        with self.ctx(rol="contador", periodo=FEB):
            d6 = self.k.polizas["D-06"]
            rev = revertir(self.a, d6.poliza_id, date(2027, 2, 28))
            d = Depreciacion.objects.get(poliza_id=d6.poliza_id)
            self.assertEqual(d.revertida_por_id, rev.poliza_id)
            self.assertEqual(consultas.saldo(DEP_ACUM, hasta=date(2027, 2, 28)), D("-416.67"))
            q = next(x for x in activos.cuotas(FEB) if x.activo.id == self.af.id)
            self.assertEqual((q.publicada, q.version), (None, 2))
            r = activos.validar_cuota(FEB, self.af.id, q.huella, SNO)
            self.assertTrue(r.nuevo)
            self.assertEqual((Depreciacion.objects.filter(mes=FEB).count(), Depreciacion.objects.filter(mes=FEB, revertida_por__isnull=True).count()), (2, 1))
            self.assertEqual(consultas.saldo(DEP_ACUM, hasta=date(2027, 2, 28)), D("-833.34"))

    def test_pantallas(self):
        u = f"/e/{SNO}/{FEB}/activos/"
        r = self.con.get(u)
        self.assertEqual(r.status_code, 200)
        for texto in ("AF-001", "Laptop de desarrollo", "✓ Publicada", "✓ coincide", "19,166.66", "833.34", "500.00", "333.34",
                      "Activos fijos al corriente", 'class="on">Activos'):
            self.assertContains(r, texto)
        self.assertNotContains(r, "Validar cuota</button>")
        r = self.con.get(f"/e/{SNO}/{MAR}/activos/")
        self.assertContains(r, "Validar cuota</button>")
        self.assertContains(r, "1 cuota(s) de depreciación sin validar")
        self.assertContains(self.aux.get(f"/e/{SNO}/{MAR}/activos/"), "La valida el contador")
        self.assertNotContains(self.aux.get(f"/e/{SNO}/{MAR}/activos/"), "Validar cuota</button>")
        r = self.con.get(f"{u}{self.af.id}/")
        for texto in ("AF-001 · Laptop de desarrollo", "48 meses", "416.51", "20,000.00", "30.00 % anual", "1 de 48", "48 de 48", "En uso",
                      "valor en libros 19,166.66"):
            self.assertContains(r, texto)
        # El auxiliar no valida: C12 en el mensaje y nada escrito.
        with self.ctx(rol="contador", periodo=MAR):
            q = next(x for x in activos.cuotas(MAR) if x.activo.id == self.af.id)
        datos = dict(accion="cuota", activo=self.af.id, huella=q.huella)
        r = self.aux.post(f"/e/{SNO}/{MAR}/activos/accion/", datos, follow=True)
        self.assertContains(r, "C12 · La cuota de depreciación la valida el contador.")
        r = self.con.post(f"/e/{SNO}/{MAR}/activos/accion/", datos, follow=True)
        self.assertContains(r, "Cuota validada: póliza")
        r = self.con.post(f"/e/{SNO}/{MAR}/activos/accion/", datos, follow=True)
        self.assertContains(r, "ya estaba publicada")
        self.assertContains(r, "0 efectos")
        with self.ctx(rol="contador", periodo=MAR):
            self.assertEqual(Depreciacion.objects.filter(mes=MAR).count(), 1)
        # Otra empresa: ni la ficha ni su liga.
        con_b = self.con.get(f"/e/{MIC}/{FEB}/activos/")
        self.assertContains(con_b, "Sin fichas de activo")
        self.assertNotContains(con_b, "AF-001")
        self.assertEqual(self.con.get(f"/e/{MIC}/{FEB}/activos/{self.af.id}/").status_code, 404)

    def test_barreras_de_la_base(self):
        """Un solo escritor: la cuota sólo la escribe contabilizar(); la ficha confirmada no se edita ni se borra."""
        with self.ctx(rol="contador", periodo=FEB):
            for sql in ("INSERT INTO depreciacion (activo_id, mes, numero, importe, poliza_id) SELECT activo_id, '2027-03', 3, importe, poliza_id "
                        "FROM depreciacion LIMIT 1", "UPDATE depreciacion SET importe = 1", "DELETE FROM depreciacion", "DELETE FROM activo",
                        "INSERT INTO activo_baja (activo_id, clase, fecha, costo, depreciacion_acumulada, valor_libros, precio, resultado, motivo, "
                        "poliza_id) SELECT activo_id, 'baja', '2027-02-28', 1, 0, 1, 0, -1, 'x', poliza_id FROM depreciacion LIMIT 1"):
                with self.assertRaises(DatabaseError, msg=sql) as cm, transaction.atomic():
                    with connection.cursor() as c:
                        c.execute(sql)
                self.assertIn("permission denied", str(cm.exception), sql)
            for sql, texto in (("UPDATE activo SET costo = 1", "no se edita"),
                               ("UPDATE activo SET estado = 'anulado', motivo_anulacion = 'x'", "ya tiene cuotas o baja publicadas")):
                with self.assertRaises(DatabaseError, msg=sql) as cm, transaction.atomic():
                    with connection.cursor() as c:
                        c.execute(sql)
                self.assertIn(texto, str(cm.exception))
        for sql in ("UPDATE @.depreciacion SET importe = 1", "DELETE FROM @.depreciacion", "TRUNCATE @.depreciacion", "TRUNCATE @.activo CASCADE",
                    "DELETE FROM @.activo", "UPDATE @.activo SET vida_meses = 12"):
            with self.assertRaises(DatabaseError, msg=sql), transaction.atomic():
                sql_dueno(self.a, sql)


# ════════════════════════════════════════════════════════════════════ La vida de un activo
@HOY
@ajustes
class Vida(Nucleo, TestCase):
    @classmethod
    def setUpTestData(cls):
        nucleo(cls)
        cls.con, cls.aux = cliente(cls.contador), cliente(cls.aux_a)

    def compra(self, importe="12000.00", fecha=date(2026, 12, 1), concepto="Servidor de respaldo"):
        """Una compra de activo ya publicada (aportación en especie: no mueve efectivo). Devuelve la línea candidata."""
        r = self.val(self.pol([linea(EQUIPO, debe=importe, concepto=concepto), linea(CAPITAL, haber=importe)], fecha=fecha, concepto=concepto),
                     periodo=f"{fecha:%Y-%m}")
        return next(l for l in activos.candidatos() if l.poliza_id == r.poliza_id)

    def ficha(self, l, **kw):
        datos = dict(descripcion="Servidor de respaldo", categoria="computo", fecha_uso=l.poliza.fecha_economica, vida_meses=12, tasa_fiscal="30")
        datos.update(kw)
        return activos.confirmar_ficha(linea_id=l.id, **datos)

    def cuota(self, a, periodo):
        q = next(x for x in activos.cuotas(periodo) if x.activo.id == a.id)
        return activos.validar_cuota(periodo, a.id, q.huella, SNO)

    def cuentas_de_venta(self):
        """Lo que el contador da de alta para vender un activo: la cuenta por cobrar (inversión) y la de otros resultados."""
        catalogo.crear_cuenta(codigo=POR_COBRAR, nombre="Deudores por venta de activo fijo", tipo="activo", naturaleza="deudora", agrupador_sat="107",
                              clase_flujo="inversion", rubro_b3="OTRAS_CUENTAS_POR_COBRAR", rubro_b3_2028="N_OTRAS_CUENTAS_POR_COBRAR")
        catalogo.crear_cuenta(codigo=OTROS, nombre="Otros ingresos y gastos", tipo="resultados", naturaleza="deudora", agrupador_sat="704",
                              clase_flujo="operacion", rubro_b3="GASTOS_GENERALES", rubro_b3_2028="N_GASTOS_GENERALES")
        catalogo.aprobar_mapa()

    def test_ficha_la_confirma_el_contador_con_vida_util_y_tasa_fiscal(self):
        with self.ctx(rol="contador"):
            l = self.compra()
        with self.ctx(rol="auxiliar"):
            antes = negados("mantener_activos")
            with self.assertRaises(ErrorActivo) as cm:
                self.ficha(l)
            self.assertEqual(cm.exception.codigo, "ACT-1")
        with self.ctx(rol="contador"):
            self.assertEqual(negados("mantener_activos"), antes + 1)
            for kw, codigo, texto in ((dict(tasa_fiscal="35"), "ACT-4", "supera el máximo de 30 %"), (dict(tasa_fiscal=""), "ACT-4", "Valida la tasa fiscal"),
                                      (dict(vida_meses=0), "ACT-3", "Vida útil en meses"), (dict(valor_residual="12000.00"), "ACT-3", "valor residual"),
                                      (dict(fecha_uso=date(2026, 11, 30)), "ACT-3", "no empieza antes de la adquisición"),
                                      (dict(categoria="barco"), "ACT-3", "categoría"), (dict(descripcion="  "), "ACT-3", "Describe")):
                with self.assertRaises(ErrorActivo, msg=kw) as cm:
                    self.ficha(l, **kw)
                self.assertEqual(cm.exception.codigo, codigo, cm.exception.mensaje)
                self.assertIn(texto, cm.exception.mensaje)
            self.assertEqual(Activo.objects.count(), 0)
            a = self.ficha(l)
            self.assertEqual((a.clave, a.costo, a.vida_meses, a.primer_mes, a.cuenta_id, a.cuenta_depreciacion_id, a.cuenta_gasto_id, a.confirmado_por),
                             ("AF-001", D("12000.00"), 12, DIC, EQUIPO, DEP_ACUM, DEPRECIACION, "contador"))
            self.assertEqual(Bitacora.objects.filter(evento="ACTIVO_CONFIRMADO", detalle__activo="AF-001", detalle__vida_meses=12).count(), 1)
            # El mismo clic dos veces no crea otra ficha; otra ficha sobre la misma compra, tampoco.
            self.assertEqual(self.ficha(l).id, a.id)
            with self.assertRaises(ErrorActivo) as cm:
                self.ficha(l, descripcion="Otro nombre")
            self.assertEqual((cm.exception.codigo, cm.exception.mensaje), ("ACT-2", "Esa línea ya tiene la ficha AF-001."))
            self.assertEqual((Activo.objects.count(), activos.candidatos()), (1, []))

    def test_compra_a_medio_mes_y_politica_de_inicio(self):
        """Caso especial M26 · compra a medio mes: la política contable (parámetro con fuente) dice si el primer mes deprecia."""
        with self.ctx(rol="contador"):
            l = self.compra(fecha=date(2026, 12, 15))
            self.assertEqual(activos.primer_mes_por_politica(date(2026, 12, 15)), DIC)
            a = self.ficha(l)
            self.assertEqual((a.primer_mes, activos.primer_mes_fiscal(a), activos.plan(a)[0].importe), (DIC, "2027-01", D("1000.00")))
            self.assertEqual((activos.fiscal_del_mes(a, DIC), activos.fiscal_del_mes(a, "2027-01")), (D("0.00"), D("300.00")))
            parametros.definir("activos.inicio_depreciacion", "1", "Política contable de la empresa: mes siguiente al de inicio de uso", date(2026, 12, 1))
            self.assertEqual(activos.primer_mes_por_politica(date(2026, 12, 15)), "2027-01")
            l2 = self.compra("6000.00", date(2026, 12, 20), "Impresora")
            b = self.ficha(l2, descripcion="Impresora", vida_meses=6)
            self.assertEqual((b.clave, b.primer_mes, [c.mes for c in activos.plan(b)][-1]), ("AF-002", "2027-01", "2027-06"))
            self.assertEqual([q.activo.clave for q in activos.cuotas(DIC)], ["AF-001"])

    def test_activo_sin_cfdi_con_tope_de_automovil(self):
        """Caso especial M26 · activo sin CFDI: lo respalda la evidencia; N-16 · el automóvil deduce hasta 175,000.00."""
        with self.ctx(rol="contador"):
            antes = self.conteos()
            datos = dict(descripcion="Camioneta de reparto", categoria="automovil", fecha_uso=date(2026, 12, 1), vida_meses=48, tasa_fiscal="25",
                         costo="400000.00", fecha_adquisicion=date(2026, 12, 1), cuenta=EQUIPO)
            with self.assertRaises(ErrorActivo) as cm:
                activos.confirmar_ficha(**datos)
            self.assertEqual((cm.exception.codigo, cm.exception.mensaje),
                             ("ACT-3", "Un activo sin póliza de compra necesita su evidencia (contrato, avalúo, acta)."))
            with self.assertRaises(ErrorActivo) as cm:
                activos.confirmar_ficha(evidencia="Contrato de compraventa del 01/12/2026", moi_deducible="200000.00", **datos)
            self.assertIn("no pasa de 175,000.00", cm.exception.mensaje)
            a = activos.confirmar_ficha(evidencia="Contrato de compraventa del 01/12/2026", **datos)
            self.assertEqual((a.poliza_id, a.moi_deducible, a.tasa_fiscal), (None, D("175000.00"), D("25.00")))
            self.assertEqual(self.conteos(), antes, "La ficha no escribe el diario")
            p = activos.papel_fiscal(DIC)["filas"][0]
            self.assertEqual((p["no_deducible"], p["fiscal"]), (D("225000.00"), D("3645.83")))
            # Lo que falta se ve: la ficha sin su costo en el libro descuadra contra el mayor.
            c, = activos.cuadre(date(2026, 12, 31))
            self.assertEqual((c["cuenta"].codigo, c["libros"], c["fichas"], c["diferencia"], c["coincide"]),
                             (EQUIPO, D("0.00"), D("400000.00"), D("-400000.00"), False))

    def test_activo_que_ya_venia_depreciandose(self):
        with self.ctx(rol="contador"):
            datos = dict(descripcion="Mobiliario de oficina", categoria="mobiliario", fecha_uso=date(2026, 6, 1), vida_meses=24, tasa_fiscal="10",
                         costo="24000.00", fecha_adquisicion=date(2026, 6, 1), cuenta=EQUIPO, evidencia="Balanza firmada al 30/11/2026")
            with self.assertRaises(ErrorActivo):
                activos.confirmar_ficha(meses_previos=6, **datos)                      # faltan los pesos ya depreciados
            a = activos.confirmar_ficha(meses_previos=6, depreciacion_previa="6000.00", **datos)
            plan = activos.plan(a)
            self.assertEqual((a.primer_mes, len(plan), plan[0].numero, plan[0].total, plan[0].importe, plan[-1].mes, plan[-1].acumulada),
                             (DIC, 18, 7, 24, D("1000.00"), "2028-05", D("24000.00")))
            self.assertEqual(activos.costo_y_acumulada(a, date(2026, 12, 31)), (D("24000.00"), D("6000.00")))

    def test_mejora_capitalizable_recalcula_lo_pendiente(self):
        with self.ctx(rol="contador"):
            a = self.ficha(self.compra())
            self.cuota(a, DIC)
        with self.ctx(rol="auxiliar", periodo="2027-01"):
            with self.assertRaises(ErrorActivo) as cm:
                activos.registrar_mejora(a.id, importe="1100.00", fecha=date(2027, 1, 10), evidencia="Factura de la ampliación de memoria")
            self.assertEqual(cm.exception.codigo, "ACT-1")
        with self.ctx(rol="contador", periodo="2027-01"):
            with self.assertRaises(ErrorActivo) as cm:
                activos.registrar_mejora(a.id, importe="1100.00", fecha=date(2026, 12, 10), evidencia="Factura", desde_mes=DIC)
            self.assertIn("ya tiene publicada la cuota de diciembre 2026", cm.exception.mensaje)
            m = activos.registrar_mejora(a.id, importe="1100.00", fecha=date(2027, 1, 10), evidencia="Factura de la ampliación de memoria")
            self.assertEqual(m.desde_mes, "2027-01")
            a = Activo.objects.get(pk=a.id)
            plan = activos.plan(a)
            self.assertEqual(([c.importe for c in plan], sum(c.importe for c in plan)), ([D("1000.00")] + [D("1100.00")] * 11, D("13100.00")))
            self.assertEqual(activos.costo_y_acumulada(a, date(2027, 1, 31)), (D("13100.00"), D("1000.00")))
            r = self.cuota(a, "2027-01")
            self.assertEqual(lineas(r.poliza_id), [(DEPRECIACION, "1100.00", "0.00"), (DEP_ACUM, "0.00", "1100.00")])
            # Una mejora que alarga la vida: lo pendiente se reparte en los meses que quedan más los que agrega.
            activos.registrar_mejora(a.id, importe="2000.00", fecha=date(2027, 2, 5), evidencia="Factura del disco", meses_adicionales=2)
            plan = activos.plan(Activo.objects.get(pk=a.id))
            self.assertEqual((len(plan), plan[2].importe, plan[2].total, sum(c.importe for c in plan)), (14, D("1083.33"), 14, D("15100.00")))

    def test_anular_la_ficha(self):
        with self.ctx(rol="contador"):
            l = self.compra()
            a = self.ficha(l)
            with self.assertRaises(ErrorActivo):
                activos.anular_ficha(a.id, " ")
            # La compra de una ficha confirmada no se revierte sola: dejaría una ficha sin costo en el libro.
            with self.assertRaises(Exception) as cm:
                revertir(self.a, l.poliza_id, date(2026, 12, 31))
            self.assertEqual(cm.exception.codigo, "C10")
            self.assertIn("es la compra de la ficha AF-001", cm.exception.mensaje)
            self.cuota(a, DIC)
            with self.assertRaises(ErrorActivo) as cm:
                activos.anular_ficha(a.id, "La vida útil era de 36 meses")
            self.assertEqual((cm.exception.codigo, cm.exception.mensaje),
                             ("ACT-5", "AF-001 ya tiene cuotas o baja publicadas: primero se revierten con su contrapartida."))
            d = Depreciacion.objects.get(activo=a)
            revertir(self.a, d.poliza_id, date(2026, 12, 31))
            x = activos.anular_ficha(a.id, "La vida útil era de 36 meses")
            self.assertEqual((x.estado, activos.estado_de(x), [c.id for c in activos.candidatos()], activos.cuotas(DIC)), ("anulado", "Anulada", [l.id], []))
            b = self.ficha(l, vida_meses=36)
            self.assertEqual((b.clave, activos.plan(b)[0].importe), ("AF-002", D("333.33")))

    def test_baja_sin_venta_con_perdida(self):
        """Caso especial M26 · baja: salen costo y depreciación acumulada; la pérdida es el valor en libros."""
        fin = date(2026, 12, 31)
        with self.ctx(rol="contador"):
            a = self.ficha(self.compra())
            self.cuota(a, DIC)
            self.cuentas_de_venta()
            with self.assertRaises(ErrorActivo) as cm:
                activos.proponer_baja(a.id, "baja", fin, "Equipo dañado: acta de baja del 31/12/2026")
            self.assertIn("Cuenta de resultados de la baja o venta", cm.exception.mensaje)
            b = activos.proponer_baja(a.id, "baja", fin, "Equipo dañado: acta de baja del 31/12/2026", cuenta_resultado=OTROS)
            self.assertEqual((b["costo"], b["acumulada"], b["valor_libros"], b["precio"], b["resultado"]),
                             (D("12000.00"), D("1000.00"), D("11000.00"), D("0.00"), D("-11000.00")))
        with self.ctx(rol="auxiliar"):
            with self.assertRaises(Exception) as cm:
                activos.validar_baja(a.id, "baja", fin, "Equipo dañado: acta de baja del 31/12/2026", b["huella"], SNO, DIC, cuenta_resultado=OTROS)
            self.assertEqual((cm.exception.codigo, cm.exception.mensaje), ("C12", "La baja o venta de un activo la valida el contador."))
        with self.ctx(rol="contador"):
            r = activos.validar_baja(a.id, "baja", fin, "Equipo dañado: acta de baja del 31/12/2026", b["huella"], SNO, DIC, cuenta_resultado=OTROS)
            self.assertEqual(lineas(r.poliza_id), [(DEP_ACUM, "1000.00", "0.00"), (OTROS, "11000.00", "0.00"), (EQUIPO, "0.00", "12000.00")])
            x = ActivoBaja.objects.get(activo=a)
            self.assertEqual((x.clase, x.costo, x.depreciacion_acumulada, x.valor_libros, x.resultado), ("baja", D("12000.00"), D("1000.00"),
                                                                                                         D("11000.00"), D("-11000.00")))
            self.assertEqual((consultas.saldo(EQUIPO, hasta=fin), consultas.saldo(DEP_ACUM, hasta=fin), activos.estado_de(a)), (D("0.00"), D("0.00"), "Baja"))
            self.assertEqual((activos.cuotas("2027-01"), activos.cuadre(fin), activos.estado_para_cierre("2027-01")["estado"]), ([], [], "al_corriente"))
            with self.assertRaises(ErrorActivo) as cm:
                activos.proponer_baja(a.id, "baja", fin, "Otra vez", cuenta_resultado=OTROS)
            self.assertEqual(cm.exception.mensaje, f"AF-001 ya se dio de baja: {r.folio}.")
            # La contrapartida devuelve el activo al uso.
            revertir(self.a, r.poliza_id, fin)
            self.assertEqual((activos.estado_de(Activo.objects.get(pk=a.id)), consultas.saldo(EQUIPO, hasta=fin)), ("En uso", D("12000.00")))
            self.assertEqual(activos.proponer_baja(a.id, "baja", fin, "Ahora sí", cuenta_resultado=OTROS)["version"], 2)

    def test_venta_con_utilidad_y_cobro_como_flujo_de_inversion(self):
        """Caso especial M26 · venta: resultado = precio − valor en libros; el cobro es flujo de inversión por ambos métodos."""
        with self.ctx(rol="contador"):
            a = self.ficha(self.compra("20000.00"), vida_meses=20)
            self.cuota(a, DIC)
            self.cuentas_de_venta()
        dia = date(2027, 1, 15)
        with self.ctx(rol="contador", periodo="2027-01"):
            kw = dict(precio="21000.00", iva="3360.00", cuenta_resultado=OTROS)
            with self.assertRaises(ErrorActivo) as cm:                      # la venta no entra directo al banco
                activos.proponer_baja(a.id, "venta", dia, "CFDI de venta A-900", cuenta_por_cobrar=BANCO, **kw)
            self.assertIn("Cuenta por cobrar de la venta", cm.exception.mensaje)
            b = activos.proponer_baja(a.id, "venta", dia, "CFDI de venta A-900", cuenta_por_cobrar=POR_COBRAR, **kw)
            self.assertEqual((b["valor_libros"], b["resultado"]), (D("19000.00"), D("2000.00")))
            r = activos.validar_baja(a.id, "venta", dia, "CFDI de venta A-900", b["huella"], SNO, "2027-01", cuenta_por_cobrar=POR_COBRAR, **kw)
            self.assertEqual(lineas(r.poliza_id), [(DEP_ACUM, "1000.00", "0.00"), (POR_COBRAR, "24360.00", "0.00"), (EQUIPO, "0.00", "20000.00"),
                                                   (IVA_NC, "0.00", "3360.00"), (OTROS, "0.00", "2000.00")])
            self.assertEqual(activos.estado_de(a), "Vendido")
            # Repetir la venta: la misma póliza, 0 efectos.
            antes = self.conteos()
            otra = contabilizar(b["contenido"], clave_idem=clave_idempotente(SNO, "BAJA_ACTIVO", "AF-001", 1), huella_vista=b["huella"], rfc_ruta=SNO)
            self.assertEqual((otra.nuevo, otra.folio, self.conteos()), (False, r.folio, antes))
            c = estados.calcular("2027-01").contenido["flujo"]
            self.assertEqual((c["totales_directo"]["inversion"], c["totales_indirecto"]["inversion"], c["totales_directo"]["operacion"],
                              c["totales_indirecto"]["operacion"]), ("0.00", "0.00", "0.00", "0.00"))
            # El cobro se identifica contra la cuenta por cobrar de inversión.
            self.val(self.pol([linea(BANCO, debe="24360.00"), linea(POR_COBRAR, haber="24360.00")], tipo="ingreso", fecha=date(2027, 1, 20),
                              concepto="Cobro de la venta de AF-001"), periodo="2027-01")
            e = estados.calcular("2027-01")
            c = e.contenido["flujo"]
            self.assertEqual((c["totales_directo"]["inversion"], c["totales_indirecto"]["inversion"], c["totales_directo"]["operacion"],
                              c["totales_indirecto"]["operacion"]), ("24360.00", "24360.00", "0.00", "0.00"))
            inversion = next(x for x in c["directo"] if x["clase"] == "inversion")
            self.assertEqual([(x["concepto"], x["importe"]) for x in inversion["renglones"]], [("Deudores por venta de activo fijo", "24360.00")])
            self.assertEqual([b for b in e.bloqueos if b[0] == "EST-FLUJO"], [])

    def test_pantalla_confirmar_ficha_y_venta(self):
        with self.ctx(rol="contador"):
            l = self.compra()
            self.cuentas_de_venta()
        u = f"/e/{SNO}/{DIC}/activos/"
        r = self.con.get(u)
        for texto in ("Compras de activo sin ficha", "Servidor de respaldo", "12,000.00", "Confirmar ficha", "1 compra(s) de activo sin ficha",
                      "computo 30 %"):
            self.assertContains(r, texto)
        self.assertNotContains(self.aux.get(u), "<summary>Confirmar ficha</summary>")
        datos = dict(accion="confirmar", linea=l.id, descripcion="Servidor de respaldo", categoria="computo", fecha_uso="2026-12-01", vida_meses="12",
                     tasa_fiscal="30", valor_residual="0.00", cuenta_gasto=DEPRECIACION)
        r = self.aux.post(f"{u}accion/", datos, follow=True)
        self.assertContains(r, "ACT-1 · La ficha de un activo (vida útil y tasa fiscal) la confirma el contador.")
        r = self.con.post(f"{u}accion/", dict(datos, tasa_fiscal="40"), follow=True)
        self.assertContains(r, "ACT-4 · La tasa fiscal 40 % supera el máximo de 30 %")
        r = self.con.post(f"{u}accion/", datos, follow=True)
        self.assertContains(r, "Ficha AF-001 confirmada: 12 meses de vida útil y tasa fiscal de 30 % validadas por contador.")
        self.assertContains(r, "AF-001 · Servidor de respaldo")
        with self.ctx(rol="contador"):
            a = Activo.objects.get()
        # Vista previa de la venta y validación con su huella.
        q = dict(baja="venta", fecha="2026-12-31", precio="12500.00", iva="2000.00", cuenta_por_cobrar=POR_COBRAR, cuenta_resultado=OTROS,
                 motivo="CFDI de venta A-901")
        r = self.con.get(f"{u}{a.id}/", q)
        for texto in ('id="previa_baja"', "12,000.00", "500.00", "Utilidad", "Validar venta"):
            self.assertContains(r, texto)
        self.assertNotContains(self.aux.get(f"{u}{a.id}/", q), "Validar venta")
        with self.ctx(rol="contador"):
            b = activos.proponer_baja(a.id, "venta", date(2026, 12, 31), "CFDI de venta A-901", precio="12500.00", iva="2000.00",
                                      cuenta_por_cobrar=POR_COBRAR, cuenta_resultado=OTROS)
        datos = dict(accion="baja", activo=a.id, clase="venta", fecha="2026-12-31", precio="12500.00", iva="2000.00", cuenta_por_cobrar=POR_COBRAR,
                     cuenta_resultado=OTROS, motivo="CFDI de venta A-901", huella=b["huella"])
        r = self.con.post(f"{u}accion/", dict(datos, huella="0" * 64), follow=True)
        self.assertContains(r, "C12 ·")
        r = self.con.post(f"{u}accion/", datos, follow=True)
        self.assertContains(r, "Venta publicada: póliza")
        self.assertContains(r, "Vendido el 31/12/2026")
        self.assertEqual(self.con.post(f"{u}accion/", dict(accion="nada")).status_code, 404)


# ════════════════════════════════════════════════════════════════════ HZ-19 · sin activos, declaración del contador
@HOY
@ajustes
class Declaracion(Nucleo, TestCase):
    @classmethod
    def setUpTestData(cls):
        nucleo(cls)
        cls.con, cls.aux = cliente(cls.contador), cliente(cls.aux_b)

    def test_hz19_sin_activos_cierra_con_la_declaracion_del_contador(self):
        with self.ctx(self.b, rol="contador"):
            e = activos.estado_para_cierre(DIC)
            self.assertEqual((e["estado"], e["mensaje"]), ("sin_declarar", "La empresa no tiene fichas de activo: falta la declaración del contador "
                                                                           "«sin activos fijos» (HZ-19)."))
        with self.ctx(self.b, rol="auxiliar"):
            with self.assertRaises(ErrorActivo) as cm:
                activos.declarar(DIC, "sin_activos")
            self.assertEqual(cm.exception.codigo, "ACT-1")
        with self.ctx(self.b, rol="contador"):
            d = activos.declarar(DIC, "sin_activos")
            self.assertEqual((d.texto, d.declarada_por, activos.declarar(DIC, "sin_activos").id), ("La empresa no tiene activos fijos.", "contador", d.id))
            self.assertEqual(Bitacora.objects.filter(evento="ACTIVOS_DECLARACION").count(), 1)
            for per in (DIC, "2027-01", "2027-06"):                       # vale desde ese periodo mientras no se retire
                self.assertEqual(activos.estado_para_cierre(per)["estado"], "declarado", per)
            self.assertEqual(activos.estado_para_cierre("2026-11")["estado"], "sin_declarar")
            with self.assertRaises(ErrorActivo):
                activos.declarar(DIC, "conciliacion_externa", "Cédula de activos del despacho, revisada por el contador el 31/12/2026")
            with self.assertRaises(ErrorActivo):
                activos.retirar_declaracion(d.id, "")
            activos.retirar_declaracion(d.id, "La empresa compró equipo")
            self.assertEqual(activos.estado_para_cierre(DIC)["estado"], "sin_declarar")
            with self.assertRaises(ErrorActivo):
                activos.retirar_declaracion(d.id, "Otra vez")
        with self.assertRaises(DatabaseError), transaction.atomic():
            sql_dueno(self.b, "DELETE FROM @.declaracion_activos")
        with self.assertRaises(DatabaseError), transaction.atomic():
            sql_dueno(self.b, "UPDATE @.declaracion_activos SET texto = 'otro'")

    def test_con_una_compra_en_el_libro_no_se_declara_sin_activos(self):
        with self.ctx(rol="contador"):
            self.val(self.pol([linea(EQUIPO, debe="9000.00"), linea(CAPITAL, haber="9000.00")], fecha=date(2026, 12, 3)))
            with self.assertRaises(ErrorActivo) as cm:
                activos.declarar(DIC, "sin_activos")
            self.assertEqual(cm.exception.mensaje, "No se puede declarar «sin activos fijos»: hay 0 ficha(s) y 1 compra(s) de activo sin ficha en el libro.")
            e = activos.estado_para_cierre(DIC)
            self.assertEqual((e["estado"], e["mensaje"]), ("pendiente", "Activos fijos: 1 compra(s) de activo sin ficha."))
            with self.assertRaises(ErrorActivo):
                activos.declarar(DIC, "conciliacion_externa", "Muy corto")
            activos.declarar(DIC, "conciliacion_externa", "Cédula de activos del despacho, revisada por el contador el 31/12/2026")
            self.assertEqual(activos.estado_para_cierre(DIC)["estado"], "declarado")
        # Aislamiento: la otra empresa no ve ni la compra ni la declaración.
        with self.ctx(self.b, rol="contador"):
            self.assertEqual((activos.candidatos(), activos.declaracion(DIC), Activo.objects.count()), ([], None, 0))

    def test_pantalla_declaracion(self):
        u = f"/e/{MIC}/{DIC}/activos/"
        r = self.con.get(u)
        for texto in ("Sin fichas de activo", "Sin declaración vigente", "falta la declaración del contador", "Declarar desde 2026-12"):
            self.assertContains(r, texto)
        self.assertNotContains(self.aux.get(u), "Declarar desde")
        r = self.aux.post(f"{u}accion/", dict(accion="declarar", clase="sin_activos"), follow=True)
        self.assertContains(r, "ACT-1 ·")
        r = self.con.post(f"{u}accion/", dict(accion="declarar", clase="sin_activos"), follow=True)
        self.assertContains(r, "Declaración registrada desde diciembre 2026")
        self.assertContains(r, 'id="declaracion_vigente"')
        self.assertContains(r, "Sin activos fijos: La empresa no tiene activos fijos.")
        with self.ctx(self.b, rol="contador"):
            d = activos.declaracion(DIC)
        r = self.con.post(f"{u}accion/", dict(accion="retirar", declaracion=d.id, motivo="Se compró equipo"), follow=True)
        self.assertContains(r, "Declaración de diciembre 2026 retirada.")
        self.assertContains(r, "Sin declaración vigente")
