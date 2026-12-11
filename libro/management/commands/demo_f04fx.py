"""make demo-f04fx · Dólares (M34 · biblia §9 · A07 · A54 · B-26 · DEC-37 · RQ-35), con datos sintéticos.

  1 Servicios Norte habilita los dólares; el contador registra el tipo contable (fuente y tres fechas) y el fiscalista el fiscal.
  2 USD-01: un pasivo de USD 1,000 a 17.00 y su pago parcial de USD 600 con 10,440.00 → pérdida realizada 240.00.
  3 Valuación de cierre en pantalla: sin tipo no hay valuación; el auxiliar no la valida (C12); el contador valida UNA
    partida (pérdida 280.00, pasivo 7,080.00) y repetirla son 0 pólizas.
  4 Enero liquida desde el valor valuado: utilidad 60.00 y pasivo 0.00. Invariante 240 + 280 − 60 = 460.00.
  5 DEC-37 con reversión el día 1 (Cumbres): mismo resultado acumulado.
  6 F3: una compra en dólares fechada el 01/01 sin tipo espera con C08; el contador registra el tipo y deja de esperar.
  7 Tecnología Regia (P3): enero con banco en dólares; tres valuaciones, tres decisiones; flujo con efecto cambiario.
  8 Febrero liquida lo valuado; tipo fiscal en papel aparte; aislamiento, privilegios y bitácora.

Quien valida provisiones, cobros y pagos es el auxiliar; las valuaciones, el contador. Reinicia los datos de demostración.
"""
import logging
import re
from datetime import date
from decimal import Decimal as D

from django.contrib.auth import get_user_model
from django.db import connection, transaction
from django.db.utils import DatabaseError
from django.test import override_settings

from despacho import bitacora as bit
from despacho.contexto import contexto_empresa
from despacho.esquemas import reiniciar_datos_de_demostracion
from despacho.models import PerfilUsuario
from despacho.servicios import confirmar_perfil, crear_empresa
from libro import bancos, cartera, catalogo, clasificacion, consultas, dolares, preparacion, terceros
from libro.contabilidad import Rechazo, contabilizar, fm, linea, propuesta, unidades_y_libros
from libro.escenario_fx import BM, BU, CLOUD, CXP_USD, DIC, ENE, FEB, PERDIDA, UTILIDAD, Recorrido, p3, p3_febrero, usd01
from libro.models import Bitacora, CuentaBancaria, DocumentoCartera, Poliza, PolizaLinea, Tercero, TipoCambio, Valuacion
from libro.sintetico import NOMBRES, concepto, uuid_sintetico, xml_cfdi

from .demo_f02 import CLAVE
from .demo_f03a import Command as F03A, plano

SNO, MIC, TEC = "SNO2001019X1", "MIC180522AB3", "TEC2103087Q2"
HOY = "2027-02-17"                                # fecha operativa de la demostración: febrero en curso, su cierre todavía no existe
S_DIC, S_ENE, T_ENE, T_FEB, M_ENE = f"/e/{SNO}/{DIC}", f"/e/{SNO}/{ENE}", f"/e/{TEC}/{ENE}", f"/e/{TEC}/{FEB}", f"/e/{MIC}/{ENE}"


class Command(F03A):
    help = "Demostración de F04FX: tipos de cambio, liquidación con diferencia realizada, valuación de cierre y flujo con efecto cambiario."

    def handle(self, *a, **o):
        logging.getLogger("django.request").setLevel(logging.ERROR)      # los 403/404 son parte de la demostración
        self.resultados = []
        with override_settings(FECHA_OPERATIVA=HOY):
            self.recorrido()
        total, buenos = len(self.resultados), sum(self.resultados)
        self.stdout.write("\n" + "─" * 72)
        estilo = self.style.SUCCESS if total == buenos else self.style.ERROR
        self.stdout.write(estilo(f"F04FX · {buenos} de {total} comprobaciones correctas"))
        self.stdout.write("\nPara verlo en el navegador (la demostración ocurre el 17/02/2027, por eso se fija la fecha operativa):")
        self.stdout.write(f"  DESPACHO_HOY={HOY} make run → http://127.0.0.1:8000{T_ENE}/dolares/   (contraseña de todos: {CLAVE})")
        self.stdout.write("  1 contador · Tecnología Regia, enero → Bancos → Dólares: las tres partidas valuadas (VA-01, VA-02, VA-03), el flujo con su")
        self.stdout.write("    renglón «efecto por cambios en el valor del efectivo» (4,103.20) y el papel del IVA al tipo fiscal (240.00)")
        self.stdout.write(f"  2 contador · http://127.0.0.1:8000{T_FEB}/dolares/ : febrero aún no tiene tipo de cierre → «sin datos», no cero")
        self.stdout.write(f"  3 aux_norte · http://127.0.0.1:8000{S_ENE}/bandeja/ : C-900 (compra en dólares del 01/01) ya tiene tipo y espera su validación")
        self.stdout.write(f"  4 contador · http://127.0.0.1:8000{S_DIC}/dolares/ : USD-01 valuada en diciembre (VA-01, pérdida 280.00); el auxiliar sólo consulta")
        if total != buenos:
            raise SystemExit(1)

    # ───────────────────────────────────────────────────────────────── utilidades
    def escenario(self):
        U = get_user_model()
        reiniciar_datos_de_demostracion()
        u = {}
        for nombre, socio in [("francisco", True), ("contador", False), ("aux_norte", False), ("aux_cumbres", False), ("aux_regia", False), ("fiscal", False)]:
            u[nombre] = U.objects.create_user(nombre, password=CLAVE)
            PerfilUsuario.objects.create(usuario=u[nombre], es_socio=socio)
        self.sno = crear_empresa(rfc=SNO, razon_social="Servicios Norte, S.A. de C.V.", regimen="601", vigente_desde=date(2026, 12, 1),
                                 creada_por=u["francisco"], contador=u["contador"], auxiliares=[u["aux_norte"]], fiscalista=u["fiscal"])
        self.mic = crear_empresa(rfc=MIC, razon_social="Mantenimiento Industrial Cumbres, S.A. de C.V.", regimen="601",
                                 vigente_desde=date(2025, 1, 1), creada_por=u["francisco"], contador=u["contador"], auxiliares=[u["aux_cumbres"]])
        self.tec = crear_empresa(rfc=TEC, razon_social="Tecnología Regia, S.A. de C.V.", regimen="601", vigente_desde=date(2027, 1, 1),
                                 creada_por=u["francisco"], contador=u["contador"], auxiliares=[u["aux_regia"]], fiscalista=u["fiscal"])
        for empresa in (self.sno, self.mic, self.tec):
            confirmar_perfil(empresa, u["contador"])
            with contexto_empresa(empresa, u["contador"], "contador", ENE):
                catalogo.aplicar_plantilla("base")
                catalogo.aprobar_mapa()
                clasificacion.cargar_criterios_del_despacho()
        self.u = u
        return u

    def L(self, r, periodo, empresa):
        return self.lineas(r, periodo, empresa)

    def imprimir(self, nombre, r, periodo, empresa):
        with self.en("contador", "contador", periodo, empresa):
            pz = Poliza.objects.get(pk=r.poliza_id)
            self.stdout.write(f"      {pz.folio} · {pz.fecha_economica:%d/%m/%Y} · {pz.concepto[:86]}")
            for l in PolizaLinea.objects.filter(poliza=pz).order_by("renglon"):
                fx = f"   {l.moneda} {fm(l.importe_original)} × {dolares.fmt_tc(l.tipo_cambio)} ({dolares.NOMBRE_FUENTE[l.tc_fuente]})" if l.importe_original else ""
                self.stdout.write(f"        {l.cuenta_id}  {fm(l.debe) if l.debe else '':>12}  {fm(l.haber) if l.haber else '':>12}{fx}")

    def saldos(self, folio, periodo, empresa):
        d = self.doc(folio, periodo, empresa)
        return f"{d.insoluto:.2f}", f"{d.insoluto_original:.2f}"

    @staticmethod
    def formulario(pagina, clave):
        """Lo que la pantalla trae oculto en el botón «Validar valuación» de UNA partida."""
        m = re.search(rf'name="partida" value="{re.escape(clave)}"><input type="hidden" name="huella" value="([0-9a-f]+)"', pagina.content.decode())
        return {"partida": clave, "huella": m.group(1)} if m else None

    def cambiario(self, empresa, periodo=ENE, **kw):
        with self.en("contador", "contador", periodo, empresa):
            return consultas.saldo(PERDIDA, **kw) + consultas.saldo(UTILIDAD, **kw)

    # ══════════════════════════════════════════════════════════════════════ Recorrido
    def recorrido(self):
        u = self.escenario()
        aux, con, fran, fis, reg = (self.cliente(u[n]) for n in ("aux_norte", "contador", "francisco", "fiscal", "aux_regia"))

        # ───────────────────────────────────────────────────────────── 1 · habilitar dólares y tipos de cambio
        self.titulo("1 · Servicios Norte habilita los dólares; el tipo de cambio entra con fuente, tres fechas y finalidad (RQ-35)")
        r0 = plano(con.get(f"{S_DIC}/dolares/"))
        negado = aux.post(f"{S_DIC}/dolares/habilitar/", {}).status_code
        r = plano(con.post(f"{S_DIC}/dolares/habilitar/", {}, follow=True))
        self.ok("no tiene habilitados los dólares" in r0 and negado == 403 and "105-02-000 Clientes USD" in r and "201-02-000 Proveedores USD" in r
                and "cambiaria.perdida → 701-01-000" in r,
                "El contador habilita USD (el auxiliar no puede): cuentas de control por tercero 105-02 y 201-02 y resultado cambiario 701/702")
        tipo = {"fecha": "2026-12-05", "valor": "17.0000", "referencia": "DOF del 07/12/2026", "finalidad": "contable"}
        negado = aux.post(f"{S_DIC}/dolares/tipo/", tipo).status_code
        inhabil = plano(con.post(f"{S_DIC}/dolares/tipo/", tipo, follow=True))
        r = plano(con.post(f"{S_DIC}/dolares/tipo/", {**tipo, "determinacion": "2026-12-04"}, follow=True))
        self.ok(negado == 403 and "TC-FECHA" in inhabil and "es inhábil" in inhabil
                and "Tipo contable de USD del 05/12/2026: 17.00 (FIX publicado; determinado el 04/12, publicado el 07/12)" in r,
                "El 05/12 es sábado: el contador dice de qué día hábil es el tipo (determinado el 04/12, publicado el 07/12, usado el 05/12)")
        repetido = plano(con.post(f"{S_DIC}/dolares/tipo/", {**tipo, "determinacion": "2026-12-04"}, follow=True))
        sin_motivo = plano(con.post(f"{S_DIC}/dolares/tipo/", {**tipo, "valor": "17.0500", "determinacion": "2026-12-04"}, follow=True))
        futuro = plano(con.post(f"{S_DIC}/dolares/tipo/", {**tipo, "fecha": "2027-02-18"}, follow=True))
        self.ok("0 efectos" in repetido and "TC-MOTIVO" in sin_motivo and "TC-FECHA" in futuro,
                "Repetirlo son 0 efectos; cambiarlo exige motivo (no se edita, se sustituye); una fecha futura no tiene tipo")
        f_contable = plano(fis.post(f"{S_DIC}/dolares/tipo/", {**tipo, "fecha": "2026-12-15"}, follow=True))
        f_fiscal = plano(fis.post(f"{S_DIC}/dolares/tipo/", {"fecha": "2026-12-15", "valor": "17.3800", "referencia": "DOF del 14/12/2026", "finalidad": "fiscal"},
                                  follow=True))
        self.ok("TC-PERMISO" in f_contable and "Tipo fiscal de USD del 15/12/2026: 17.38 (DOF; determinado el 11/12, publicado el 14/12)" in f_fiscal,
                "El fiscalista registra el tipo fiscal (DOF del día hábil anterior, art. 20 CFF) y no puede registrar el contable")

        # ───────────────────────────────────────────────────────────── 2 · USD-01: reconocimiento y pago parcial
        self.titulo("2 · USD-01: pasivo de USD 1,000.00 a 17.00 y pago de USD 600.00 con 10,440.00 del banco en pesos")
        k = usd01(self.sno, u["contador"], u["aux_norte"], hasta="pago")
        for nombre in ("pasivo", "pago"):
            self.imprimir(nombre, k.polizas[nombre], DIC, self.sno)
        self.ok(self.L(k.polizas["pago"], DIC, self.sno) == [(CXP_USD, "10200.00", "0.00"), (PERDIDA, "240.00", "0.00"), (BM, "0.00", "10440.00")],
                "El pago saca 10,200.00 del pasivo (USD 600 a su valor en libros, 17.00) y reconoce 240.00 de pérdida cambiaria realizada")
        self.ok(self.saldos("USD-01", DIC, self.sno) == ("6800.00", "400.00"), "El pasivo queda en 6,800.00 = USD 400.00: unidades y pesos a la vista")
        with self.en(periodo=DIC):
            fx = dict(moneda="USD", importe_original="100.00", tipo_cambio="17.200000", tc_fuente="FIX")
            p = propuesta("diario", date(2026, 12, 10), "Compra en dólares sin tipo registrado", ("PROVISION", "demo-c08", 1, "X-1"),
                          [linea("601-08-000", debe="1720.00", **fx), linea(CXP_USD, haber="1720.00", documento="X-1", **fx)], evidencia="Invoice X-1",
                          altas=[dict(tipo="CXP", folio="X-1", tercero_id=k.tercero_id, cuenta=CXP_USD, total="1720.00", total_original="100.00")])
            from libro.contabilidad import clave_idempotente, huella_propuesta
            cod, msg = self.rechazo(lambda: contabilizar(p, clave_idem=clave_idempotente(SNO, "PROVISION", "demo-c08", 1), huella_vista=huella_propuesta(p),
                                                        rfc_ruta=SNO, periodo=DIC))
        self.ok(cod == "C08" and "no hay tipo contable registrado para el 10/12/2026" in msg,
                "Una línea «FIX» con un tipo que nadie registró para su fecha → C08: el tipo no se inventa en la póliza", msg)

        # ───────────────────────────────────────────────────────────── 3 · valuación de cierre en pantalla
        self.titulo("3 · Valuación al 31/12 en pantalla (B-26): una partida, una decisión del contador")
        r = plano(con.get(f"{S_DIC}/dolares/"))
        self.ok("Falta el tipo de cierre del 31/12/2026" in r and "sin datos" in r and "Sin tipo de cierre" in r,
                "Sin tipo de cierre registrado la partida dice «sin datos»: no hay valuación ni cero inventado")
        con.post(f"{S_DIC}/dolares/tipo/", {"fecha": "2026-12-31", "valor": "17.7000", "referencia": "DOF del 04/01/2027", "finalidad": "contable"})
        pagina = con.get(f"{S_DIC}/dolares/")
        r = plano(pagina)
        with self.en("contador", "contador", DIC):
            clave = f"DOC-{DocumentoCartera.objects.get(folio='USD-01').id}"
        form = self.formulario(pagina, clave)
        self.stdout.write("      Proveedor · Hosting Global LLC · USD-01")
        self.stdout.write("        saldo USD 400.00 · valor en libros 6,800.00 · tipo de cierre 17.70 (FIX publicado) · valor valuado 7,080.00 · pérdida 280.00")
        self.ok(all(t in r for t in ("USD 400.00", "6,800.00", "17.70 · FIX publicado", "7,080.00", "Pérdida por valuación", "280.00")) and form is not None,
                "La pantalla muestra saldo USD 400.00, libros 6,800.00, tipo 17.70 con su fuente, valuado 7,080.00 y pérdida 280.00")
        ve_aux = aux.get(f"{S_DIC}/dolares/")
        negado = aux.post(f"{S_DIC}/dolares/valuar/", form).status_code
        self.ok("la valida el contador (C12)" in plano(ve_aux) and "btn_valuar" not in ve_aux.content.decode() and negado == 403,
                "El auxiliar la ve pero no la valida: la valuación está reservada al contador (C12)")
        cambiada = plano(con.post(f"{S_DIC}/dolares/valuar/", {**form, "huella": "0" * 64}, follow=True))
        r = plano(con.post(f"{S_DIC}/dolares/valuar/", form, follow=True))
        with self.en("contador", "contador", DIC):
            va = Poliza.objects.get(folio="VA-01")
            n = Poliza.objects.count()
        self.imprimir("valuacion", type("R", (), {"poliza_id": va.id}), DIC, self.sno)
        self.ok("C12 · La propuesta cambió desde que la viste" in cambiada and "Valuación publicada: VA-01. Sólo esa partida." in r
                and self.saldos("USD-01", DIC, self.sno) == ("7080.00", "400.00"),
                "El contador valida la que vio (con su huella): VA-01, pérdida 280.00; el pasivo queda en 7,080.00 y sigue en USD 400.00")
        r = plano(con.post(f"{S_DIC}/dolares/valuar/", form, follow=True))
        with self.en("contador", "contador", DIC):
            n2, vals = Poliza.objects.count(), Valuacion.objects.count()
        self.ok("0 pólizas nuevas" in r and (n2, vals) == (n, 1), "Repetir la valuación en el mismo mes: 0 pólizas nuevas (única por partida y mes)")

        # ───────────────────────────────────────────────────────────── 4 · enero parte del valor valuado
        self.titulo("4 · Enero: se pagan los USD 400.00 restantes con 7,020.00 (el mes parte del valor valuado, DEC-37 sin reversión)")
        k.importa(BM, "bbva_2027-01.csv", [("FX-0201", "2027-01-20", "SPEI ENVIADO HOSTING GLOBAL USD 400.00", "7020.00", "0")], "39560.00", ENE,
                  fecha_ini="2027-01-01", fecha_fin="2027-01-31")
        k.banco("liquidacion", "FX-0201", "pago", ENE, aplicaciones=[("USD-01", "400.00")])
        self.imprimir("liquidacion", k.polizas["liquidacion"], ENE, self.sno)
        self.ok(self.L(k.polizas["liquidacion"], ENE, self.sno) == [(CXP_USD, "7080.00", "0.00"), (BM, "0.00", "7020.00"), (UTILIDAD, "0.00", "60.00")]
                and self.saldos("USD-01", ENE, self.sno) == ("0.00", "0.00"),
                "Utilidad cambiaria de 60.00 en enero; el pasivo queda en 0.00 en pesos y en dólares")
        total = self.cambiario(self.sno)
        self.ok(total == D("460.00") == (D("10440.00") + D("7020.00")) - D("17000.00"),
                "Invariante: 240.00 + 280.00 − 60.00 = 460.00 = (10,440.00 + 7,020.00) − 17,000.00", f"resultado cambiario acumulado {fm(total)}")

        # ───────────────────────────────────────────────────────────── 5 · DEC-37 con reversión
        self.titulo("5 · DEC-37 · la otra política (Cumbres): valuación con reversión el día 1 → mismo resultado acumulado")
        km = usd01(self.mic, u["contador"], u["aux_cumbres"], hasta="enero", con_reversion=True)
        for nombre in ("valuacion", "reversion", "liquidacion"):
            self.imprimir(nombre, km.polizas[nombre], ENE, self.mic)
        enero = self.cambiario(self.mic, desde=date(2027, 1, 1))
        self.ok(self.L(km.polizas["liquidacion"], ENE, self.mic) == [(CXP_USD, "6800.00", "0.00"), (PERDIDA, "220.00", "0.00"), (BM, "0.00", "7020.00")]
                and enero == D("-60.00") and self.cambiario(self.mic) == D("460.00"),
                "Reversión de 280.00 el 01/01 y pérdida de 220.00 al pagar: enero neto +60.00 y acumulado 460.00, igual que sin reversión")
        r = plano(con.get(f"{M_ENE}/dolares/"))
        self.ok("con reversión el día 1 del mes siguiente" in r and "Reversiones del día 1" in r,
                "La política queda con fuente y vigencia por empresa, elegida por el contador; la pantalla la dice")

        # ───────────────────────────────────────────────────────────── 6 · F3: sin tipo, la propuesta espera
        self.titulo("6 · F3 · compra en dólares fechada el 01/01/2027 sin tipo de cambio: espera con C08")
        xml = xml_cfdi(uuid=uuid_sintetico("demo-f04fx/C-900"), emisor=CLOUD, receptor=(SNO, NOMBRES[SNO]), fecha="2027-01-01T10:00:00", serie="C", folio="900",
                       moneda="USD", tipo_cambio="17.900000", conceptos=[concepto("Suscripción de servicios en la nube", "500.00", clave="43231500")])
        self.cargar(aux, S_ENE, ("C-900.xml", xml))
        with self.en(periodo=ENE):
            t = Tercero.objects.get(rfc=CLOUD[0])
            terceros.confirmar_tercero(t, "proveedor", "USD")
            preparacion.actualizar_del_tercero(t)
        prop = self.prop("C-900", ENE)
        with self.en(periodo=ENE):
            cod, msg = self.rechazo(lambda: contabilizar(prop.contenido, clave_idem=prop.clave_idem, huella_vista=prop.hash, rfc_ruta=SNO, periodo=ENE))
        ficha = plano(aux.get(f"{S_ENE}/bandeja/", {"p": prop.id}))
        self.ok(prop.pendiente.startswith("Pendiente: falta tipo de cambio de USD del 01/01/2027") and "falta tipo de cambio" in ficha
                and (cod, msg) == ("C08", "Línea en USD sin tipo de cambio o sin fuente."),
                "La propuesta de C-900 dice «Pendiente: falta tipo de cambio» y no se puede validar: C08 (el tipo que trae el XML es dato, no fuente)")
        r = plano(con.post(f"{S_ENE}/dolares/tipo/", {"fecha": "2027-01-01", "valor": "17.1000", "referencia": "DOF del 04/01/2027", "finalidad": "contable",
                                                    "determinacion": "2026-12-31"}, follow=True))
        prop = self.prop("C-900", ENE)
        self.ok("1 propuesta(s) que lo esperaban se prepararon de nuevo" in r and prop.pendiente == "" and "USD a 17.10 (FIX publicado)" in prop.contenido["concepto"],
                "El contador registra el tipo que corresponde usar el 01/01 (inhábil): la propuesta deja de esperar y queda «Por validar» a 17.10")

        # ───────────────────────────────────────────────────────────── 7 · P3: enero con banco en dólares
        self.titulo("7 · Tecnología Regia (P3) · enero 2027 con banco en dólares: cada póliza con su decisión")
        kt = p3(self.tec, u["contador"], u["aux_regia"], u["fiscal"], hasta="enero")
        for nombre in ("D-01", "E-01", "I-01", "I-02"):
            self.imprimir(nombre, kt.polizas[nombre], ENE, self.tec)
        self.ok(self.L(kt.polizas["I-01"], ENE, self.tec) == [(BU, "101500.00", "0.00"), ("209-01-000", "13760.00", "0.00"), ("105-02-001", "0.00", "99760.00"),
                                                              ("208-01-000", "0.00", "13760.00"), (UTILIDAD, "0.00", "1740.00")],
                "I-01 · cobro parcial de V-301 en el banco en dólares: USD 5,800 a 17.50 = 101,500.00; el cliente sale a 17.20 (99,760.00); utilidad 1,740.00")
        self.ok(self.L(kt.polizas["I-02"], ENE, self.tec)[-1] == (UTILIDAD, "0.00", "464.00") and self.saldos("V-302", ENE, self.tec) == ("0.00", "0.00"),
                "I-02 · V-302 cobrada en pesos (40,832.00 = USD 2,320 a 17.60): utilidad 464.00 y la factura queda en cero")
        base = f"{T_ENE}/dolares"
        sin = plano(con.get(f"{base}/"))
        domingo = plano(con.post(f"{base}/tipo/", {"fecha": "2027-01-31", "valor": "17.7000", "referencia": "DOF del 01/02/2027", "finalidad": "contable"}, follow=True))
        pagina = con.post(f"{base}/tipo/", {"fecha": "2027-01-31", "valor": "17.7000", "referencia": "DOF del 01/02/2027", "finalidad": "contable",
                                            "determinacion": "2027-01-29"}, follow=True)
        self.ok("Falta el tipo de cierre del 31/01/2027" in sin and "TC-FECHA" in domingo and pagina.content.decode().count('class="btn_valuar') == 3,
                "El 31/01 es domingo: se usa el tipo determinado el viernes 29 (17.70). Tres partidas esperan, cada una con su botón")
        with self.en("contador", "contador", ENE, self.tec):
            claves = {p.referencia: p.clave for p in dolares.partidas(ENE)}
        esperados = (("V-301", "VA-01", 2), ("C-301", "VA-02", 1), (BU, "VA-03", 0))
        bien = True
        for ref, folio, quedan in esperados:
            pagina = con.get(f"{base}/")
            pagina = con.post(f"{base}/valuar/", self.formulario(pagina, claves[ref]), follow=True)
            bien = bien and f"Valuación publicada: {folio}. Sólo esa partida." in plano(pagina) and pagina.content.decode().count('class="btn_valuar') == quedan
        with self.en("contador", "contador", ENE, self.tec):
            vs = [(v.documento.folio if v.documento_id else v.cuenta_id, f"{v.unidades:.2f}", f"{v.valor_libros:.2f}", f"{v.valor_valuado:.2f}", f"{v.diferencia:.2f}")
                  for v in Valuacion.objects.order_by("id")]
            for v in Valuacion.objects.select_related("poliza").order_by("id"):
                self.stdout.write(f"      {v.poliza.folio} · {v.documento.folio if v.documento_id else v.cuenta_id}: {v.moneda} {fm(v.unidades)} × {dolares.fmt_tc(v.tipo_cambio)}"
                                  f" = {fm(v.valor_valuado)}; en libros {fm(v.valor_libros)}; diferencia {fm(v.diferencia)}")
        self.ok(bien and vs == [("V-301", "5800.00", "99760.00", "102660.00", "2900.00"), ("C-301", "580.00", "10005.00", "10266.00", "261.00"),
                                (BU, "9408.00", "162418.40", "166521.60", "4103.20")],
                "Tres valuaciones, tres decisiones: V-301 +2,900.00, C-301 −261.00 (pérdida) y el banco en dólares +4,103.20")
        fin = date(2027, 1, 31)
        with self.en("contador", "contador", ENE, self.tec):
            usd = unidades_y_libros(BU, fin)
            mxn = consultas.saldo(BM, hasta=fin)
            res = -sum((consultas.saldo(m, hasta=fin, desde=date(2027, 1, 1)) for m in ("401-00-000", "601-00-000", "701-00-000", "702-00-000")), D(0))
            f = dolares.flujo_de_efectivo(date(2027, 1, 1), fin)
            conc = bancos.conciliar(CuentaBancaria.objects.get(cuenta_id=BU), ENE)
            papel = {x["documento"].folio: x for x in dolares.papel_fiscal(ENE)}
        self.ok(usd == (D("9408.00"), D("166521.60")) and mxn == D("217632.00"),
                "Banco en dólares: USD 9,408.00 valuados en 166,521.60; banco en pesos 217,632.00", f"{fm(usd[0])} · {fm(usd[1])} · {fm(mxn)}")
        self.ok(res == D("204974.53"), "Resultado de enero: 204,974.53", fm(res))
        self.stdout.write("      Flujo de efectivo de enero (NIF B-2)")
        for nombre, clave_f in (("Efectivo al inicio", "inicial"), ("Operación", "operacion"), ("Inversión", "inversion"), ("Financiamiento", "financiamiento"),
                                ("Efecto por cambios en el valor del efectivo", "efecto_cambiario"), ("Efectivo al final", "final")):
            self.stdout.write(f"        {nombre:<46}{fm(f[clave_f]) if f[clave_f] >= 0 else '(' + fm(-f[clave_f]) + ')':>14}")
        self.ok((f["operacion"], f["inversion"], f["efecto_cambiario"]) == (D("115050.40"), D("-20000.00"), D("4103.20")) and f["final"] == f["libros"],
                "Flujo: operación 115,050.40, inversión (20,000.00) y, en renglón aparte, efecto cambiario 4,103.20; el final coincide con libros")
        r = plano(con.get(f"{base}/"))
        self.ok(all(t in r for t in ("115,050.40", "(20,000.00)", "Efecto por cambios en el valor del efectivo", "4,103.20", "Coincide con el efectivo en libros")),
                "La pantalla de dólares muestra el flujo con el efecto cambiario separado de la operación")
        self.ok((conc["saldo_banco"], conc["libros"], conc["diferencia"]) == (D("9408.00"), D("9408.00"), D("0.00")),
                "La cuenta en dólares se concilia en dólares: el banco dice USD 9,408.00 y los libros USD 9,408.00")
        uno, dos = papel["V-301"], papel["V-302"]
        self.ok((uno["iva_unidades"], uno["iva_libros"], uno["iva_fiscal"], uno["diferencia"]) == (D("800.00"), D("13760.00"), D("14000.00"), D("240.00"))
                and dos["fiscal"] is None and "14,000.00" in r and "sin datos" in r,
                "Tipo fiscal en papel aparte: IVA cobrado USD 800 × 17.50 (DOF) = 14,000.00 contra 13,760.00 en libros → 240.00; donde falta, «sin datos»")

        # ───────────────────────────────────────────────────────────── 8 · febrero, aislamiento, privilegios y bitácora
        self.titulo("8 · Febrero liquida lo valuado; aislamiento por empresa, privilegios y bitácora")
        p3_febrero(kt)
        for nombre in ("I-03", "E-03"):
            self.imprimir(nombre, kt.polizas[nombre], FEB, self.tec)
        liquidadas = all(self.saldos(fo, FEB, self.tec) == ("0.00", "0.00") for fo in ("V-301", "V-302", "C-301"))
        self.ok((PERDIDA, "1450.00", "0.00") in self.L(kt.polizas["I-03"], FEB, self.tec) and (UTILIDAD, "0.00", "58.00") in self.L(kt.polizas["E-03"], FEB, self.tec)
                and liquidadas,
                "I-03 cobra V-301 a 17.45 (pérdida 1,450.00 contra 102,660.00 valuados); E-03 paga C-301 (utilidad 58.00): todo queda liquidado")
        r = plano(con.get(f"{T_FEB}/dolares/"))
        self.ok("Falta el tipo de cierre del 28/02/2027" in r and "USD 15,208.00" in r and "sin datos" in r,
                "Febrero sigue abierto: el banco tiene USD 15,208.00 y su valuación dice «sin datos» hasta que exista el tipo de cierre")
        self.ok(reg.get(f"{S_ENE}/dolares/").status_code == 404 and aux.get(f"{T_ENE}/dolares/").status_code == 404
                and "166,521.60" not in plano(con.get(f"{S_ENE}/dolares/")) and fran.get(f"{T_ENE}/dolares/").status_code == 200
                and fran.post(f"{T_ENE}/dolares/valuar/", {}).status_code == 403,
                "Cada auxiliar sólo entra a su empresa (404 en la otra); el socio consulta y no valúa")
        negados = 0
        with self.en("aux_regia", "auxiliar", ENE, self.tec):
            for sql in ("UPDATE tipo_cambio SET valor = 18", "DELETE FROM tipo_cambio", "UPDATE valuacion SET diferencia = 1", "DELETE FROM valuacion",
                        "UPDATE documento_cartera SET insoluto_original = 1 WHERE total_original IS NOT NULL",
                        "INSERT INTO valuacion (periodo, fecha, cuenta, moneda, unidades, valor_libros, tipo_cambio, tipo_cambio_id, valor_valuado, diferencia, "
                        "politica, poliza_id) SELECT periodo, fecha, cuenta, moneda, unidades, valor_libros, tipo_cambio, tipo_cambio_id, valor_valuado, diferencia, "
                        "politica, poliza_id FROM valuacion"):
                try:
                    with transaction.atomic(), connection.cursor() as cur:
                        cur.execute(sql)
                except DatabaseError:
                    negados += 1
        self.ok(negados == 6, "El rol web no edita ni borra tipos de cambio ni valuaciones, ni escribe una valuación por fuera de contabilizar()")
        cuadran, cadenas, total_ev = True, True, 0
        eventos = set()
        for empresa in (self.sno, self.mic, self.tec):
            with self.en("contador", "contador", ENE, empresa):
                cuadran = cuadran and consultas.balanza(FEB, 1).cuadra and consultas.verificar_saldos() == [] \
                    and not [c for c in cartera.verificar_control() if not c["coincide"]]
                cadena = bit.verificar()
                cadenas, total_ev = cadenas and cadena["ok"], total_ev + cadena["total"]
                eventos |= set(Bitacora.objects.values_list("evento", flat=True))
        self.ok(cuadran, "Las tres balanzas cuadran, los saldos coinciden con las líneas y cada submayor de tercero es igual a su mayor (RQ-19)")
        self.ok(cadenas and {"MONEDA_HABILITADA", "TIPO_CAMBIO_REGISTRADO", "LAYOUT_CONFIRMADO"} <= eventos,
                "La bitácora encadenada está íntegra y registra la habilitación de la moneda y cada tipo de cambio", f"{total_ev} eventos")
        with self.en("contador", "contador", ENE, self.tec):
            tipos = TipoCambio.objects.count()
        try:
            rech = None
            with self.en("contador", "contador", FEB, self.tec):
                dolares.registrar_tipo("USD", date(2027, 2, 28), "17.9000", referencia="DOF", determinacion=date(2027, 2, 26))
        except dolares.ErrorDolares as e:
            rech = e.codigo
        with self.en("contador", "contador", ENE, self.tec):
            self.ok(rech == "TC-FECHA" and TipoCambio.objects.count() == tipos,
                    "Hoy es 17/02: el tipo del 28/02 todavía no existe y no se puede registrar por adelantado (TC-FECHA)")


__all__ = ["Command", "Recorrido", "Rechazo"]
