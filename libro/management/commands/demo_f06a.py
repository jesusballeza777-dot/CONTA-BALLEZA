"""make demo-f06a · Activos fijos (M26 · biblia §9.6 · A20 · A47 · B-26 · RQ-27 · N-16 · HZ-19), con datos sintéticos.

  1 P3 por el camino real (Tecnología Regia, enero de 2027): la laptop de 20,000.00 llega como «compra de activo sin ficha».
  2 El contador confirma la ficha en la pantalla: valida la vida útil (48 meses) y la tasa fiscal (30 %).
  3 Línea recta: 47 × 416.67 + 416.51 = 20,000.00. El contador valida la cuota de enero; repetirla da 0 efectos (RQ-27).
  4 Febrero: una cuota, una póliza. P3 no cambia: resultado de enero 204,974.53 · flujo 115,050.40 / (20,000.00) / 4,103.20.
  5 Papel fiscal aparte: 500.00 al mes desde febrero (meses completos de uso). No toca el diario.
  6 Casos especiales (Servicios Norte): compra a medio mes, automóvil con tope de 175,000.00, mejora capitalizable.
  7 Venta con utilidad: sale costo y depreciación acumulada; el cobro es flujo de inversión por ambos métodos. Baja con pérdida.
  8 HZ-19: una empresa sin activos cierra con la declaración del contador (Cumbres).
  9 Barreras: permisos, aislamiento, base de datos y bitácora.
"""
import logging
from datetime import date
from decimal import Decimal as D

from django.test import override_settings

from despacho import bitacora as bit
from libro import activos, cartera, catalogo, consultas, dolares, estados
from libro.activos import ErrorActivo
from libro.contabilidad import Rechazo, clave_idempotente, contabilizar, fm, huella_propuesta, linea, propuesta
from libro.escenario_fx import FEB, p3, p3_febrero, p3_valuacion
from libro.models import Activo, Bitacora, Depreciacion, Poliza, PolizaLinea

from .demo_f02 import CLAVE
from .demo_f03a import plano
from .demo_f06 import DIC, ENE, MIC, SNO, TEC, Command as F06

HOY = "2027-03-01"                                 # fecha operativa de la demostración: enero y febrero ya terminaron
S, M, T = f"/e/{SNO}/{DIC}", f"/e/{MIC}/{DIC}", f"/e/{TEC}/{FEB}"
EQUIPO, DEP_ACUM, DEPRECIACION, CAPITAL, BANCO, IVA_NC = "156-01-000", "171-07-000", "601-13-000", "301-01-000", "102-01-001", "209-01-000"
POR_COBRAR, OTROS = "107-00-000", "704-00-000"


def resultado(hasta, desde):
    return -sum((consultas.saldo(m, hasta=hasta, desde=desde) for m in ("401-00-000", "402-00-000", "601-00-000", "701-00-000", "702-00-000")), D(0))


class Command(F06):
    help = "Demostración de F06A: ficha del activo, cuota mensual única, papel fiscal, baja y venta, y declaración «sin activos»."

    def handle(self, *a, **o):
        logging.getLogger("django.request").setLevel(logging.ERROR)      # los 403/404 son parte de la demostración
        self.resultados = []
        with override_settings(FECHA_OPERATIVA=HOY):
            self.recorrido()
        total, buenos = len(self.resultados), sum(self.resultados)
        self.stdout.write("\n" + "─" * 72)
        estilo = self.style.SUCCESS if total == buenos else self.style.ERROR
        self.stdout.write(estilo(f"F06A · {buenos} de {total} comprobaciones correctas"))
        self.stdout.write("\nEl contador valida vida útil y tasa fiscal de cada ficha: el sistema propone el máximo de la tabla de parámetros y él decide.")
        self.stdout.write("\nPara verlo en el navegador (la demostración ocurre el 01/03/2027, por eso se fija la fecha operativa):")
        self.stdout.write(f"  DESPACHO_HOY={HOY} make run → http://127.0.0.1:8000/e/{TEC}/2027-03/activos/   (contraseña de todos: {CLAVE})")
        self.stdout.write("  1 contador · Tecnología Regia, marzo: la cuota 3 de 48 de la laptop está «Por validar» — pulsa «Validar cuota» y repítelo: 0 efectos.")
        self.stdout.write("    Abre AF-001: la tabla trae lo contable y lo fiscal lado a lado, 48 meses, y la última cuota de 416.51.")
        self.stdout.write(f"  2 contador · http://127.0.0.1:8000/e/{SNO}/2027-01/activos/ : la camioneta con su mejora y su tope fiscal; el servidor «Vendido».")
        self.stdout.write("    Queda un proyector como «compra de activo sin ficha»: confirma su ficha (vida útil y tasa fiscal las validas tú).")
        self.stdout.write(f"  3 contador · http://127.0.0.1:8000{M}/activos/ : Cumbres no tiene activos; la declaración del contador está vigente (HZ-19).")
        self.stdout.write(f"  4 aux_regia · http://127.0.0.1:8000/e/{TEC}/2027-03/activos/ : ve la cuota, pero no el botón de validar.")
        if total != buenos:
            raise SystemExit(1)

    # ───────────────────────────────────────────────────────────────── utilidades
    def lineas_de(self, poliza_id):
        return [(l.cuenta_id, f"{l.debe:.2f}", f"{l.haber:.2f}") for l in PolizaLinea.objects.filter(poliza_id=poliza_id).order_by("renglon")]

    def directa(self, empresa, periodo, fecha, concepto, origen, lineas, tipo="diario", evidencia="Papel de trabajo firmado por el contador"):
        with self.con(empresa, periodo):
            p = propuesta(tipo, fecha, concepto, ("MANUAL", origen, 1), lineas, evidencia=evidencia)
            return contabilizar(p, clave_idem=clave_idempotente(empresa.rfc, "MANUAL", origen, 1), huella_vista=huella_propuesta(p),
                                rfc_ruta=empresa.rfc, periodo=periodo)

    def niega(self, fn):
        try:
            fn()
        except (ErrorActivo, Rechazo) as e:
            return f"{e.codigo} · {e.mensaje}"
        return None

    def cuota_en_pantalla(self, c, rfc, periodo, activo_id):
        """Lo que hace el contador: abre «Activos», ve la cuota del mes y pulsa «Validar cuota» (con la huella de lo que vio)."""
        with self.en("contador", "contador", periodo, self.empresas[rfc]):
            q = next(x for x in activos.cuotas(periodo) if x.activo.id == activo_id)
        return c.post(f"/e/{rfc}/{periodo}/activos/accion/", dict(accion="cuota", activo=activo_id, huella=q.huella), follow=True)

    # ════════════════════════════════════════════════════════════════════════════
    def recorrido(self):
        u = self.escenario()
        self.empresas = {SNO: self.sno, MIC: self.mic, TEC: self.tec}
        con, aux, fran = self.cliente(u["contador"]), self.cliente(u["aux_regia"]), self.cliente(u["francisco"])
        w = self.stdout.write

        def rq19():
            malas = [x for x in cartera.verificar_control() if not x["coincide"]]
            assert not malas, malas

        # ───────────────────────────────────────────────────────────── 1 · P3: la compra llega sin ficha
        self.titulo("1 · P3 por el camino real (Tecnología Regia, enero de 2027): la laptop llega como compra de activo sin ficha")
        k = p3(self.tec, u["contador"], u["aux_regia"], u["fiscal"], hasta="enero", tras_validar=rq19, con_activos="en_pantalla")
        with self.con(self.tec, ENE):
            compras = activos.candidatos()
            cierre = activos.estado_para_cierre(ENE)
            sin_cuota = Depreciacion.objects.count()
        l = compras[0]
        self.ok(len(compras) == 1 and (l.poliza.folio, l.cuenta_id, l.debe) == (k.polizas["E-02"].folio, EQUIPO, D("20000.00")),
                "La póliza del banco E-02 cargó 20,000.00 a Equipo de cómputo: el libro ya trae un activo y todavía no hay ficha",
                f"{l.poliza.folio} · {l.cuenta_id} · {fm(l.debe)}")
        self.ok((cierre["estado"], cierre["mensaje"]) == ("pendiente", "Activos fijos: 1 compra(s) de activo sin ficha.") and sin_cuota == 0,
                "Lo que falta se ve: para el cierre de enero, «1 compra(s) de activo sin ficha» (no «al corriente», no cero)")
        r = con.get(f"/e/{TEC}/{ENE}/activos/")
        self.ok(r.status_code == 200 and "Compras de activo sin ficha" in plano(r) and "Laptop de desarrollo" in plano(r),
                "La pantalla «Activos» la lista con su póliza y un formulario para confirmar la ficha")

        # ───────────────────────────────────────────────────────────── 2 · El contador confirma la ficha
        self.titulo("2 · El contador confirma la ficha: valida la vida útil y la tasa fiscal")
        datos = dict(accion="confirmar", linea=l.id, descripcion="Laptop de desarrollo", categoria="computo", fecha_uso="2027-01-14", vida_meses="48",
                     tasa_fiscal="30", valor_residual="0.00", cuenta_gasto=DEPRECIACION)
        r = aux.post(f"/e/{TEC}/{ENE}/activos/accion/", datos, follow=True)
        with self.con(self.tec, ENE):
            fichas = Activo.objects.count()
            negado = Bitacora.objects.filter(evento="PERMISO_DENEGADO", detalle__permiso="mantener_activos").count()
        self.ok("ACT-1 · La ficha de un activo (vida útil y tasa fiscal) la confirma el contador." in plano(r) and fichas == 0 and negado == 1,
                "El auxiliar no confirma la ficha: ACT-1, nada escrito y el intento queda en la bitácora")
        r = con.post(f"/e/{TEC}/{ENE}/activos/accion/", dict(datos, tasa_fiscal="35"), follow=True)
        self.ok("ACT-4 · La tasa fiscal 35 % supera el máximo de 30 % para equipo de cómputo" in plano(r),
                "Una tasa fiscal mayor que el máximo vigente no pasa (N-16): 35 % contra 30 % del art. 34 LISR, con su fuente")
        r = con.post(f"/e/{TEC}/{ENE}/activos/accion/", datos, follow=True)
        with self.con(self.tec, ENE):
            a = Activo.objects.get()
            ev = Bitacora.objects.filter(evento="ACTIVO_CONFIRMADO").values_list("detalle", flat=True).first()
        k.laptop = a
        self.ok("Ficha AF-001 confirmada: 48 meses de vida útil y tasa fiscal de 30 % validadas por contador" in plano(r)
                and (a.costo, a.vida_meses, a.tasa_fiscal, a.primer_mes, a.poliza_id) == (D("20000.00"), 48, D("30.00"), ENE, l.poliza_id),
                "Ficha AF-001: costo 20,000.00 de E-02, en uso desde el 14/01/2027, 48 meses, 30 % fiscal", a.fuente_fiscal[:60] + "…")
        self.ok(ev["vida_meses"] == 48 and ev["tasa_fiscal"] == "30" and a.confirmado_por == "contador",
                "La decisión queda con nombre y hora en la ficha y en la bitácora (ACTIVO_CONFIRMADO)")
        r = con.post(f"/e/{TEC}/{ENE}/activos/accion/", datos, follow=True)
        with self.con(self.tec, ENE):
            fichas = Activo.objects.count()
        self.ok(fichas == 1, "El mismo clic otra vez no crea una segunda ficha")

        # ───────────────────────────────────────────────────────────── 3 · Línea recta y cuota de enero
        self.titulo("3 · Línea recta por vida útil: 47 × 416.67 + 416.51 = 20,000.00 — y la cuota de enero, una sola vez")
        with self.con(self.tec, ENE):
            plan = activos.plan(a)
        w(f"      {'Mes':<10}{'Cuota':>10}{'Importe':>12}{'Acumulada':>14}")
        for c in plan[:3] + plan[-2:]:
            w(f"      {c.mes:<10}{str(c.numero) + ' de ' + str(c.total):>10}{fm(c.importe):>12}{fm(c.acumulada):>14}")
            if c.numero == 3:
                w("      …")
        self.ok(len(plan) == 48 and {c.importe for c in plan[:47]} == {D("416.67")} and plan[-1].importe == D("416.51")
                and sum(c.importe for c in plan) == D("20000.00"),
                "48 cuotas: 47 de 416.67 y la última de 416.51; el último mes absorbe el residual de centavos", "47 × 416.67 + 416.51 = 20,000.00")
        with self.con(self.tec, ENE, "auxiliar", "aux_regia"):
            q = next(x for x in activos.cuotas(ENE) if x.activo.id == a.id)
        r = self.cuota_en_pantalla(aux, TEC, ENE, a.id)
        self.ok("C12 · La cuota de depreciación la valida el contador." in plano(r), "El auxiliar ve la cuota, pero no la valida (C12)")
        r = self.cuota_en_pantalla(con, TEC, ENE, a.id)
        with self.con(self.tec, ENE):
            d = Depreciacion.objects.get()
            p = Poliza.objects.get(pk=d.poliza_id)
            lin = self.lineas_de(p.id)
        k.polizas["D-05"] = p
        self.ok("Cuota validada: póliza" in plano(r) and (p.tipo, p.fecha_economica, p.validado_rol, d.mes, d.numero) == ("diario", date(2027, 1, 31), "contador", ENE, 1)
                and lin == [(DEPRECIACION, "416.67", "0.00"), (DEP_ACUM, "0.00", "416.67")],
                f"El contador valida la cuota de enero: {p.folio} del 31/01/2027, 416.67 a Depreciación contra Depreciación acumulada", p.concepto)
        with self.con(self.tec, ENE):
            antes = (Poliza.objects.count(), Depreciacion.objects.count())
        r = self.cuota_en_pantalla(con, TEC, ENE, a.id)
        with self.con(self.tec, ENE):
            despues = (Poliza.objects.count(), Depreciacion.objects.count())
            otra = dict(q.contenido, evento=dict(q.contenido["evento"], origen="AF-001/otra-vez"))
            c05 = self.niega(lambda: contabilizar(otra, clave_idem=clave_idempotente(TEC, "OTRA", 1), huella_vista=huella_propuesta(otra), rfc_ruta=TEC,
                                                  periodo=ENE))
        self.ok("ya estaba publicada" in plano(r) and "0 efectos" in plano(r) and antes == despues,
                "RQ-27 · validar otra vez enero no genera otra póliza: 0 efectos", f"{antes[0]} pólizas y {antes[1]} cuota antes y después")
        self.ok(c05 == f"C05 · AF-001 ya tiene la cuota de enero 2027: {p.folio}.", "Y una póliza distinta con la misma cuota tampoco entra", c05)
        dup = self.sql_dueno(self.tec, "INSERT INTO @.depreciacion (activo_id, mes, numero, importe, poliza_id) "
                                       "SELECT activo_id, mes, numero, importe, poliza_id FROM @.depreciacion")
        self.ok(dup and "depreciacion_unica" in dup, "La base lo impide además con un índice único por activo y mes, incluso al dueño", dup)

        # ───────────────────────────────────────────────────────────── 4 · Febrero y las cifras de P3
        self.titulo("4 · Valuación de enero, febrero y su cuota: las cifras de P3 no cambian")
        p3_valuacion(k)
        k.con_activos = False                                              # la cuota de febrero se valida abajo, en la pantalla
        p3_febrero(k)
        r = self.cuota_en_pantalla(con, TEC, FEB, a.id)
        with self.con(self.tec, FEB):
            cuotas = [(x.mes, x.numero, x.importe, x.poliza.folio, x.poliza.fecha_economica) for x in Depreciacion.objects.order_by("mes")]
            res_ene = resultado(date(2027, 1, 31), date(2027, 1, 1))
            f = dolares.flujo_de_efectivo(date(2027, 1, 1), date(2027, 1, 31))
            acum = -consultas.saldo(DEP_ACUM, hasta=date(2027, 2, 28))
            cuadre = [(c["cuenta"].codigo, c["libros"], c["fichas"], c["coincide"]) for c in activos.cuadre(date(2027, 2, 28))]
            cierre_feb, cierre_mar = activos.estado_para_cierre(FEB), activos.estado_para_cierre("2027-03")
            saldos = consultas.verificar_saldos()
        self.ok("Cuota validada: póliza" in plano(r) and [(m, n, i) for m, n, i, _, _ in cuotas] == [(ENE, 1, D("416.67")), (FEB, 2, D("416.67"))]
                and cuotas[1][4] == date(2027, 2, 28),
                "Enero y febrero: una cuota y una póliza cada uno", " · ".join(f"{m} {fol} {fm(i)}" for m, _, i, fol, _ in cuotas))
        self.ok(res_ene == D("204974.53"), "P3 · resultado de enero 204,974.53: el mismo que con la depreciación capturada a mano", fm(res_ene))
        self.ok((f["operacion"], f["inversion"], f["financiamiento"], f["efecto_cambiario"]) == (D("115050.40"), D("-20000.00"), D("0.00"), D("4103.20")),
                "P3 · flujo de enero: operación 115,050.40 · inversión (20,000.00) · efecto cambiario 4,103.20")
        self.ok(acum == D("833.34") and cuadre == [(EQUIPO, D("20000.00"), D("20000.00"), True), (DEP_ACUM, D("833.34"), D("833.34"), True)] and saldos == [],
                "Σ fichas = mayor: costo 20,000.00 y depreciación acumulada 833.34 coinciden cuenta por cuenta")
        self.ok(cierre_feb["estado"] == "al_corriente" and (cierre_mar["estado"], len(cierre_mar["cuotas"])) == ("pendiente", 1),
                "Para el cierre: febrero «al corriente»; marzo «1 cuota(s) de depreciación sin validar» (queda para el navegador)", cierre_feb["mensaje"])

        # ───────────────────────────────────────────────────────────── 5 · Papel fiscal aparte
        self.titulo("5 · Papel fiscal aparte (N-16): 30 % anual por meses completos de uso — no toca el diario")
        with self.con(self.tec, FEB):
            antes = Poliza.objects.count()
            t = {x.mes: x for x in activos.tabla(a)}
            pf = activos.papel_fiscal(FEB)
            despues = Poliza.objects.count()
        w(f"      {'Mes':<10}{'Contable':>12}{'Fiscal':>12}{'Diferencia':>14}")
        for m in (ENE, FEB, "2027-03", "2030-05", "2030-06", "2030-12"):
            x = t[m]
            w(f"      {m:<10}{fm(x.cuota.importe if x.cuota else 0):>12}{fm(x.fiscal):>12}{fm(x.diferencia):>14}")
        self.ok((t[ENE].fiscal, t[FEB].fiscal) == (D("0.00"), D("500.00")) and sum(x.fiscal for x in t.values()) == D("20000.00") and t["2030-06"].fiscal == 0,
                "La laptop entró el 14/01: enero no deduce; desde febrero, 20,000.00 × 30 % ÷ 12 = 500.00 al mes, 40 meses")
        self.ok((pf["contable"], pf["fiscal"], pf["diferencia"]) == (D("833.34"), D("500.00"), D("333.34")) and antes == despues,
                "Papel de diferencias a febrero: contable 833.34 − fiscal 500.00 = 333.34. Ninguna póliza nueva", pf["aviso"][:70] + "…")
        r = con.get(f"{T}/activos/{a.id}/")
        self.ok(all(x in plano(r) for x in ("416.51", "500.00", "48 de 48", "30.00 % anual", "valor en libros 19,166.66")),
                "La ficha muestra la tabla contable y la fiscal lado a lado, con el valor en libros a la fecha (19,166.66)")

        # ───────────────────────────────────────────────────────────── 6 · Casos especiales
        self.titulo("6 · Casos especiales (Servicios Norte, diciembre de 2026): medio mes, automóvil con tope y mejora")
        cs = self.cliente(u["contador"])
        self.directa(self.sno, DIC, date(2026, 12, 1), "Saldos iniciales", "apertura-f06a", [linea(BANCO, debe="100000.00"), linea(CAPITAL, haber="100000.00")])
        for origen, fecha, importe, texto in (("servidor", date(2026, 12, 15), "12000.00", "Servidor de respaldo"),
                                              ("camioneta", date(2026, 12, 1), "400000.00", "Camioneta de reparto"),
                                              ("impresora", date(2026, 12, 20), "6000.00", "Impresora láser")):
            self.directa(self.sno, DIC, fecha, f"Aportación en especie: {texto}", origen, [linea(EQUIPO, debe=importe, concepto=texto), linea(CAPITAL, haber=importe)],
                         evidencia="Acta de asamblea y avalúo")
        with self.con(self.sno, DIC):
            por = {x.concepto: x for x in activos.candidatos()}
            srv = activos.confirmar_ficha(linea_id=por["Servidor de respaldo"].id, descripcion="Servidor de respaldo", categoria="computo",
                                          fecha_uso=date(2026, 12, 15), vida_meses=12, tasa_fiscal="30")
            cam = activos.confirmar_ficha(linea_id=por["Camioneta de reparto"].id, descripcion="Camioneta de reparto", categoria="automovil",
                                          fecha_uso=date(2026, 12, 1), vida_meses=48, tasa_fiscal="25")
            sin_evidencia = self.niega(lambda: activos.confirmar_ficha(descripcion="Escritorio", categoria="mobiliario", fecha_uso=date(2026, 12, 1),
                                                                       vida_meses=120, tasa_fiscal="10", costo="5000.00",
                                                                       fecha_adquisicion=date(2026, 12, 1), cuenta=EQUIPO))
            politica = activos.primer_mes_por_politica(date(2026, 12, 15))
            pfs = {x["activo"].clave: x for x in activos.papel_fiscal(DIC)["filas"]}
        self.ok((srv.primer_mes, politica, activos.primer_mes_fiscal(srv)) == (DIC, DIC, ENE),
                "Compra a medio mes (15/12): por política contable (parámetro con fuente) diciembre ya deprecia; lo fiscal empieza en enero")
        self.ok((cam.moi_deducible, pfs["AF-002"]["no_deducible"], pfs["AF-002"]["fiscal"]) == (D("175000.00"), D("225000.00"), D("3645.83")),
                "Automóvil de 400,000.00: el papel fiscal deduce sobre 175,000.00 (art. 36 LISR) al 25 % → 3,645.83 al mes; 225,000.00 no deducibles")
        self.ok(sin_evidencia == "ACT-3 · Un activo sin póliza de compra necesita su evidencia (contrato, avalúo, acta).",
                "Un activo sin CFDI ni póliza de compra sólo entra con su evidencia", sin_evidencia)
        for activo in (srv, cam):
            self.cuota_en_pantalla(cs, SNO, DIC, activo.id)
        self.directa(self.sno, ENE, date(2027, 1, 10), "Caja refrigerada de la camioneta", "mejora-camioneta",
                     [linea(EQUIPO, debe="24000.00", concepto="Caja refrigerada"), linea(BANCO, haber="24000.00")], evidencia="Factura de la caja refrigerada")
        self.directa(self.sno, ENE, date(2027, 1, 12), "Aportación en especie: Proyector", "proyector",
                     [linea(EQUIPO, debe="9000.00", concepto="Proyector de sala"), linea(CAPITAL, haber="9000.00")], evidencia="Acta de asamblea y avalúo")
        with self.con(self.sno, ENE):
            mejora = next(x for x in activos.candidatos() if x.concepto == "Caja refrigerada")
            m = activos.registrar_mejora(cam.id, linea_id=mejora.id)
            plan_cam = activos.plan(Activo.objects.get(pk=cam.id))
            tarde = self.niega(lambda: activos.registrar_mejora(cam.id, importe="1.00", fecha=date(2026, 12, 5), evidencia="x", desde_mes=DIC))
        self.ok(m.desde_mes == ENE and [c.importe for c in plan_cam[:3]] == [D("8333.33"), D("8843.97"), D("8843.97")]
                and sum(c.importe for c in plan_cam) == D("424000.00"),
                "Mejora capitalizable de 24,000.00 (su póliza, ligada a la ficha) desde enero: la cuota pasa de 8,333.33 a 8,843.97 y el plan suma 424,000.00",
                "(400,000.00 − 8,333.33 + 24,000.00) ÷ 47")
        self.ok(tarde and "lo publicado no se recalcula" in tarde, "La mejora no reescribe un mes ya publicado", tarde)

        # ───────────────────────────────────────────────────────────── 7 · Venta y baja
        self.titulo("7 · Venta con utilidad y baja con pérdida: salen costo y depreciación acumulada")
        with self.con(self.sno, ENE):
            catalogo.crear_cuenta(codigo=POR_COBRAR, nombre="Deudores por venta de activo fijo", tipo="activo", naturaleza="deudora", agrupador_sat="107",
                                  clase_flujo="inversion", rubro_b3="OTRAS_CUENTAS_POR_COBRAR", rubro_b3_2028="N_OTRAS_CUENTAS_POR_COBRAR")
            catalogo.crear_cuenta(codigo=OTROS, nombre="Otros ingresos y gastos", tipo="resultados", naturaleza="deudora", agrupador_sat="704",
                                  clase_flujo="operacion", rubro_b3="GASTOS_GENERALES", rubro_b3_2028="N_GASTOS_GENERALES")
            catalogo.aprobar_mapa()
            al_banco = self.niega(lambda: activos.proponer_baja(srv.id, "venta", date(2027, 1, 15), "CFDI A-900", precio="12500.00", iva="2000.00",
                                                                cuenta_por_cobrar=BANCO, cuenta_resultado=OTROS))
            b = activos.proponer_baja(srv.id, "venta", date(2027, 1, 15), "CFDI de venta A-900", precio="12500.00", iva="2000.00",
                                      cuenta_por_cobrar=POR_COBRAR, cuenta_resultado=OTROS)
        datos = dict(accion="baja", activo=srv.id, clase="venta", fecha="2027-01-15", precio="12500.00", iva="2000.00", cuenta_por_cobrar=POR_COBRAR,
                     cuenta_resultado=OTROS, motivo="CFDI de venta A-900", huella=b["huella"])
        r = cs.post(f"/e/{SNO}/{ENE}/activos/accion/", datos, follow=True)
        with self.con(self.sno, ENE):
            venta = Poliza.objects.filter(concepto__startswith="Venta de AF-001").get()
            lin = self.lineas_de(venta.id)
            estado = activos.estado_de(Activo.objects.get(pk=srv.id))
        self.ok((b["costo"], b["acumulada"], b["valor_libros"], b["resultado"]) == (D("12000.00"), D("1000.00"), D("11000.00"), D("1500.00")),
                "Venta del servidor en 12,500.00: valor en libros 12,000.00 − 1,000.00 = 11,000.00 → utilidad 1,500.00")
        self.ok("Venta publicada: póliza" in plano(r) and estado == "Vendido"
                and lin == [(DEP_ACUM, "1000.00", "0.00"), (POR_COBRAR, "14500.00", "0.00"), (EQUIPO, "0.00", "12000.00"), (IVA_NC, "0.00", "2000.00"),
                            (OTROS, "0.00", "1500.00")],
                f"{venta.folio}: sale el costo y la depreciación acumulada; quedan 14,500.00 por cobrar y la utilidad en resultados",
                " · ".join(f"{c} {d if d != '0.00' else '(' + h + ')'}" for c, d, h in lin))
        self.ok(al_banco and "Cuenta por cobrar de la venta" in al_banco, "La venta no entra directo al banco: el depósito se identifica después en Bancos")
        self.directa(self.sno, ENE, date(2027, 1, 20), "Cobro de la venta de AF-001", "cobro-venta", [linea(BANCO, debe="14500.00"), linea(POR_COBRAR, haber="14500.00")],
                     tipo="ingreso", evidencia="Estado de cuenta: depósito del comprador")
        with self.con(self.sno, ENE):
            e = estados.calcular(ENE)
        fl = e.contenido["flujo"]
        inv = next(x for x in fl["directo"] if x["clase"] == "inversion")
        renglones = {x["concepto"]: x["importe"] for x in inv["renglones"]}
        self.ok(fl["totales_directo"]["inversion"] == fl["totales_indirecto"]["inversion"] == "-9500.00"
                and renglones.get("Deudores por venta de activo fijo") == "14500.00" and sorted(renglones.values()) == ["-24000.00", "14500.00"]
                and not [x for x in e.bloqueos if x[0] == "EST-FLUJO"],
                "El cobro de 14,500.00 es flujo de inversión, junto a los (24,000.00) de la mejora: (9,500.00) por el método directo y por el indirecto (RQ-34)",
                " · ".join(f"{k} {fm(v)}" for k, v in renglones.items()))
        with self.con(self.sno, ENE):
            por = {x.concepto: x for x in activos.candidatos()}
            imp = activos.confirmar_ficha(linea_id=por["Impresora láser"].id, descripcion="Impresora láser", categoria="computo",
                                          fecha_uso=date(2026, 12, 20), vida_meses=24, tasa_fiscal="30", primer_mes=ENE)
            bb = activos.proponer_baja(imp.id, "baja", date(2027, 1, 25), "Acta de baja: equipo dañado sin reparación", cuenta_resultado=OTROS)
            rb = activos.validar_baja(imp.id, "baja", date(2027, 1, 25), "Acta de baja: equipo dañado sin reparación", bb["huella"], SNO, ENE,
                                      cuenta_resultado=OTROS)
            lin = self.lineas_de(rb.poliza_id)
            otra_vez = self.niega(lambda: activos.proponer_baja(imp.id, "baja", date(2027, 1, 25), "Otra vez", cuenta_resultado=OTROS))
            cuadre = [(c["cuenta"].codigo, c["libros"], c["fichas"], c["coincide"]) for c in activos.cuadre(date(2027, 1, 31))]
        self.ok(bb["resultado"] == D("-6000.00") and lin == [(OTROS, "6000.00", "0.00"), (EQUIPO, "0.00", "6000.00")],
                "Baja sin venta de la impresora (sin cuotas todavía): pérdida de 6,000.00, su valor en libros")
        self.ok(otra_vez == f"ACT-9 · AF-003 ya se dio de baja: {rb.folio}.", "Un activo se da de baja una sola vez", otra_vez)
        with self.con(self.sno, ENE):
            sueltas = [(x.concepto, x.debe) for x in activos.candidatos()]
            cierre = activos.estado_para_cierre(ENE)
        # El proyector de 9,000.00 está en el mayor y todavía no tiene ficha: el cuadre y la lista de cierre lo dicen.
        self.ok(cuadre == [(EQUIPO, D("433000.00"), D("424000.00"), False), (DEP_ACUM, D("8333.33"), D("8333.33"), True)]
                and sueltas == [("Proyector de sala", D("9000.00"))],
                "Lo que falta se ve: el mayor trae 433,000.00 y las fichas 424,000.00 — la diferencia es el proyector de 9,000.00, sin ficha",
                f"mayor {fm(cuadre[0][1])} ≠ fichas {fm(cuadre[0][2])}")
        self.ok(cierre["estado"] == "pendiente" and cierre["mensaje"] == "Activos fijos: 1 compra(s) de activo sin ficha y 1 cuota(s) de depreciación sin validar.",
                "Para el cierre de enero en Servicios Norte: falta la ficha del proyector y la cuota de enero de la camioneta", cierre["mensaje"])

        # ───────────────────────────────────────────────────────────── 8 · HZ-19
        self.titulo("8 · HZ-19: una empresa sin activos cierra con la declaración del contador (Cumbres)")
        cm = self.cliente(u["contador"])
        with self.con(self.mic, DIC):
            antes = activos.estado_para_cierre(DIC)
        ac = self.cliente(u["aux_cumbres"])
        r = ac.post(f"{M}/activos/accion/", dict(accion="declarar", clase="sin_activos"), follow=True)
        self.ok(antes["estado"] == "sin_declarar" and "ACT-1" in plano(r),
                "«Sin fichas» no es «sin activos»: falta la declaración, y el auxiliar no puede hacerla", antes["mensaje"])
        r = cm.post(f"{M}/activos/accion/", dict(accion="declarar", clase="sin_activos"), follow=True)
        with self.con(self.mic, DIC):
            ahora, luego = activos.estado_para_cierre(DIC), activos.estado_para_cierre("2027-02")
            d = activos.declaracion(DIC)
        self.ok("Declaración registrada desde diciembre 2026" in plano(r) and (ahora["estado"], luego["estado"], d.declarada_por) == ("declarado",) * 2 + ("contador",),
                "El contador declara «la empresa no tiene activos fijos»: vale desde diciembre mientras no se retire", ahora["mensaje"])
        with self.con(self.sno, DIC):
            no = self.niega(lambda: activos.declarar(DIC, "sin_activos"))
        self.ok(no and "No se puede declarar «sin activos fijos»" in no, "Con fichas o compras de activo en el libro, «sin activos» no se puede declarar", no)

        # ───────────────────────────────────────────────────────────── 9 · Barreras
        self.titulo("9 · Barreras: permisos, aislamiento, base de datos y bitácora")
        errores = [self.sql_dueno(self.tec, sql) for sql in (
            "UPDATE @.depreciacion SET importe = 1", "DELETE FROM @.depreciacion", "TRUNCATE @.depreciacion",
            "UPDATE @.activo SET vida_meses = 12", "DELETE FROM @.activo", "TRUNCATE @.activo CASCADE",
            "UPDATE @.activo SET estado = 'anulado', motivo_anulacion = 'x'")]
        self.ok(all(errores), "Ni el dueño de la base edita, borra o vacía una cuota o una ficha; una ficha con cuotas no se anula", errores[0])
        with self.con(self.mic, DIC):
            ajenas = (Activo.objects.count(), Depreciacion.objects.count())
        self.ok(ajenas == (0, 0) and con.get(f"{M}/activos/{a.id}/").status_code == 404 and "AF-001" not in plano(con.get(f"{M}/activos/")),
                "Aislamiento (DEC-19): Cumbres no ve fichas ni cuotas de otra empresa; la ficha de Tecnología Regia no existe ahí (404)")
        r = fran.get(f"/e/{TEC}/2027-03/activos/")
        self.ok(r.status_code == 200 and "Validar cuota</button>" not in r.content.decode() and "Validar cuota</button>" in con.get(f"/e/{TEC}/2027-03/activos/").content.decode(),
                "El socio consulta los activos de cualquier empresa; el botón «Validar cuota» sólo lo ve el contador")
        cadenas = []
        for empresa in (self.sno, self.mic, self.tec):
            with self.con(empresa, ENE):
                cadenas.append(bit.verificar()["ok"])
        with self.con(self.sno, ENE):
            eventos = list(Bitacora.objects.filter(evento__in=("ACTIVO_CONFIRMADO", "ACTIVO_MEJORA")).values_list("evento", flat=True))
        self.ok(all(cadenas) and eventos.count("ACTIVO_CONFIRMADO") == 3 and eventos.count("ACTIVO_MEJORA") == 1,
                "La bitácora de las tres empresas conserva su cadena de huellas, con cada ficha y cada mejora")
