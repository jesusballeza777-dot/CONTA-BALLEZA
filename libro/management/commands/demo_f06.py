"""make demo-f06 · Estados financieros (M10 · biblia §10.3 · A50 · B-25 · DEC-36 · RQ-17 · RQ-34), con datos sintéticos.

  1 MX-01 por el camino real: Servicios Norte, diciembre de 2026. Cada póliza con su decisión.
  2 Resultados y situación financiera: 15,589.66 · activo 51,800.00 = pasivo 6,210.34 + capital 45,589.66.
  3 Flujo de efectivo por ambos métodos = Δ efectivo; el traspaso a caja chica se elimina. Cambios en el capital y notas.
  4 Lo que impide emitir: cuenta sin rubro, flujo ≠ Δ efectivo, mes sin terminar. Nada de eso queda escrito.
  5 El contador aprueba lo que vio: emisión v1 congelada con huella, mapa y aprobador. Repetir no duplica.
  6 Cambiar el rubro de una cuenta mueve la cifra de renglón y no el total: mapa v2 → emisión v2 con tabla de diferencias.
  7 Diciembre V4: operación 10,042.00 + financiamiento 50,000.00 = 60,042.00; activo 95,530.00 = 64,180.00 + 31,350.00.
  8 P3 en dólares: operación 115,050.40, inversión (20,000.00) y efecto cambiario 4,103.20 en renglón aparte. Doble NIF B-3.
  9 P2: «Costo pendiente · margen provisional» no se emite; con el reporte de almacén, (15,000.00) y se emite.
 10 Barreras: permisos, aislamiento, base de datos y bitácora.
"""
import logging
import re
from datetime import date

from django.contrib.auth import get_user_model
from django.db import connection, transaction
from django.db.utils import DatabaseError
from django.test import override_settings

from despacho import bitacora as bit
from despacho.contexto import contexto_empresa
from despacho.esquemas import ident, reiniciar_datos_de_demostracion
from despacho.models import PerfilUsuario
from despacho.servicios import confirmar_perfil, crear_empresa
from libro import cartera, catalogo, clasificacion, estados, parametros
from libro.contabilidad import clave_idempotente, contabilizar, fm, huella_propuesta, linea, propuesta
from libro.escenario_fx import p3
from libro.escenario_mx01 import BANCO, CAJA, COMISION, mx01
from libro.escenario_p2 import SUCURSALES, costo, p2
from libro.escenario_v4 import diciembre_v4
from libro.estados import ErrorEstados
from libro.models import Bitacora, EmisionEstado, MapaVersion, Poliza

from .demo_f02 import CLAVE
from .demo_f03a import Command as F03A, plano

SNO, MIC, TEC, RCN = "SNO2001019X1", "MIC180522AB3", "TEC2103087Q2", "RCN1905153K7"
DIC, ENE = "2026-12", "2027-01"
HOY = "2027-02-05"                                # fecha operativa de la demostración: diciembre y enero ya terminaron
S, M, T, R = f"/e/{SNO}/{DIC}", f"/e/{MIC}/{DIC}", f"/e/{TEC}/{ENE}", f"/e/{RCN}/{ENE}"
TODO_OK = dict(balanza=True, ecuacion=True, capital=True, metodos=True, efectivo=True)


def res(c, columna="mes"):
    return {r["clave"]: r[columna] for r in c["resultados"]["renglones"]}


def sit(c):
    return {s["clave"]: {r["clave"]: r["importe"] for r in s["renglones"]} for s in c["situacion"]["secciones"]}


def directo(c):
    return {a["clase"]: {r["concepto"]: r["importe"] for r in a["renglones"]} for a in c["flujo"]["directo"]}


def cuadres(c):
    return {q["clave"]: q["ok"] for q in c["cuadres"]}


class Command(F03A):
    help = "Demostración de F06: estados financieros con mapa de rubros, flujo por ambos métodos y emisión congelada."

    def handle(self, *a, **o):
        logging.getLogger("django.request").setLevel(logging.ERROR)      # los 403/404 son parte de la demostración
        self.resultados = []
        with override_settings(FECHA_OPERATIVA=HOY):
            self.recorrido()
        total, buenos = len(self.resultados), sum(self.resultados)
        self.stdout.write("\n" + "─" * 72)
        estilo = self.style.SUCCESS if total == buenos else self.style.ERROR
        self.stdout.write(estilo(f"F06 · {buenos} de {total} comprobaciones correctas"))
        self.stdout.write("\nEl contador revisa presentación y notas: la redacción final de las notas y la validación del mapa de la nueva NIF B-3 son suyas.")
        self.stdout.write("\nPara verlo en el navegador (la demostración ocurre el 05/02/2027, por eso se fija la fecha operativa):")
        self.stdout.write(f"  DESPACHO_HOY={HOY} make run → http://127.0.0.1:8000{S}/estados/   (contraseña de todos: {CLAVE})")
        self.stdout.write("  1 contador · Servicios Norte, diciembre: «Emitido v2». Abre un renglón para ver sus cuentas; en «Emisiones» abre la v1 congelada.")
        self.stdout.write(f"  2 contador · http://127.0.0.1:8000{M}/estados/ : Diciembre V4, emitido v1; «Clase de flujo por póliza» muestra los internos eliminados.")
        self.stdout.write(f"  3 contador · http://127.0.0.1:8000{T}/estados/ : P3 en dólares, BORRADOR — revísalo y pulsa «Aprobar y emitir v1».")
        self.stdout.write(f"    Cambia la presentación a «Nueva NIF B-3 (2028)»: en 2027 se puede adoptar; en {S}/estados/ (2026) no.")
        self.stdout.write(f"  4 contador · http://127.0.0.1:8000{R}/estados/ : P2 con el costo ya registrado, emitido v1 con (15,000.00).")
        self.stdout.write(f"  5 aux_norte · http://127.0.0.1:8000{S}/estados/ : ve los estados, pero no el botón de aprobar.")
        if total != buenos:
            raise SystemExit(1)

    # ───────────────────────────────────────────────────────────────── utilidades
    def escenario(self):
        U = get_user_model()
        reiniciar_datos_de_demostracion()
        u = {}
        for nombre, socio in [("francisco", True), ("contador", False), ("aux_norte", False), ("aux_cumbres", False), ("aux_regia", False),
                              ("aux_centro", False), ("fiscal", False)]:
            u[nombre] = U.objects.create_user(nombre, password=CLAVE)
            PerfilUsuario.objects.create(usuario=u[nombre], es_socio=socio)
        f = u["francisco"]
        self.sno = crear_empresa(rfc=SNO, razon_social="Servicios Norte, S.A. de C.V.", regimen="601", vigente_desde=date(2026, 12, 1),
                                 creada_por=f, contador=u["contador"], auxiliares=[u["aux_norte"]], fiscalista=u["fiscal"])
        self.mic = crear_empresa(rfc=MIC, razon_social="Mantenimiento Industrial Cumbres, S.A. de C.V.", regimen="601", vigente_desde=date(2025, 1, 1),
                                 creada_por=f, contador=u["contador"], auxiliares=[u["aux_cumbres"]])
        self.tec = crear_empresa(rfc=TEC, razon_social="Tecnología Regia, S.A. de C.V.", regimen="601", vigente_desde=date(2027, 1, 1),
                                 creada_por=f, contador=u["contador"], auxiliares=[u["aux_regia"]], fiscalista=u["fiscal"])
        self.rcn = crear_empresa(rfc=RCN, razon_social="Refacciones del Centro Norte, S.A. de C.V.", regimen="601", vigente_desde=date(2026, 1, 1),
                                 creada_por=f, contador=u["contador"], auxiliares=[u["aux_centro"]], fiscalista=u["fiscal"], sucursales=SUCURSALES)
        for empresa in (self.sno, self.mic, self.tec, self.rcn):
            confirmar_perfil(empresa, u["contador"])
            with contexto_empresa(empresa, u["contador"], "contador", ENE):
                catalogo.aplicar_plantilla("base")
                catalogo.aprobar_mapa()
                clasificacion.cargar_criterios_del_despacho()
        self.u = u
        return u

    def con(self, empresa, periodo, rol="contador", nombre=None):
        return self.en(nombre or ("contador" if rol == "contador" else "francisco"), rol, periodo, empresa)

    def calc(self, empresa, periodo, presentacion="B3"):
        with self.con(empresa, periodo):
            return estados.calcular(periodo, presentacion)

    def no_emite(self, empresa, periodo, huella, **kw):
        try:
            with self.con(empresa, periodo, kw.pop("rol", "contador"), kw.pop("nombre", None)):
                estados.emitir(periodo, huella, **kw)
        except ErrorEstados as x:
            return x.codigo
        return None

    def sql_dueno(self, empresa, sql):
        """SQL como dueño de la base, fuera de todo contexto, para probar las barreras de la propia base."""
        try:
            with transaction.atomic(), connection.cursor() as c:
                c.execute(sql.replace("@.", ident(empresa.esquema) + "."))
            return None
        except DatabaseError as e:
            return str(e).splitlines()[0]

    def imprimir(self, c):
        """Los estados como los ve el contador, en texto."""
        w = self.stdout.write
        w(f"      ESTADO DE RESULTADOS · {c['periodo']}" + ("   «Costo pendiente · margen provisional»" if c["resultados"]["provisional"] else ""))
        for r in c["resultados"]["renglones"]:
            w(f"        {r['nombre'][:58]:<58}{fm(r['mes']):>14}")
            for k in r["cuentas"]:
                w(f"            {k['codigo']} {k['nombre'][:42]:<42}{fm(k['mes']):>14}")
        w(f"      SITUACIÓN FINANCIERA al {c['situacion']['fecha']}")
        for s in c["situacion"]["secciones"]:
            for r in s["renglones"]:
                w(f"        {r['nombre'][:58]:<58}{fm(r['importe']):>14}")
            w(f"        {'Total ' + s['nombre'].lower():<58}{fm(s['total']):>14}")
        f = c["flujo"]
        w("      FLUJO DE EFECTIVO · método directo")
        for a in f["directo"]:
            for r in a["renglones"]:
                w(f"        {r['concepto'][:58]:<58}{fm(r['importe']):>14}   {', '.join(p['folio'] for p in r['polizas'])}")
            w(f"        {'Flujo de ' + a['nombre'].lower():<58}{fm(a['total']):>14}")
        if f["efecto_cambiario"] != "0.00":
            w(f"        {'Efecto por cambios en el valor del efectivo':<58}{fm(f['efecto_cambiario']):>14}")
        w(f"        {'Efectivo al inicio ' + fm(f['inicial']) + ' → al final ' + fm(f['final']):<58}{fm(f['variacion']):>14}")
        w("      FLUJO DE EFECTIVO · método indirecto")
        for r in f["indirecto"]:
            w(f"        {r['nombre'][:58]:<58}{fm(r['importe']):>14}")
        if f["internos"]:
            w("      Traspasos internos eliminados: " + ", ".join(f"{p['folio']} {fm(p['importe'])}" for p in f["internos"]))

    # ════════════════════════════════════════════════════════════════════════════
    def recorrido(self):
        u = self.escenario()
        con, aux, fran = self.cliente(u["contador"]), self.cliente(u["aux_norte"]), self.cliente(u["francisco"])

        def rq19():
            malas = [x for x in cartera.verificar_control() if not x["coincide"]]         # dentro del contexto de quien validó
            assert not malas, malas

        # ───────────────────────────────────────────────────────────── 1 · MX-01
        self.titulo("1 · MX-01 por el camino real: Servicios Norte, diciembre de 2026 — cada póliza con su decisión")
        k = mx01(self.sno, u["contador"], u["aux_norte"], tras_validar=rq19)
        with self.con(self.sno, DIC):
            folios = list(Poliza.objects.order_by("id").values_list("folio", flat=True))
        self.ok(folios == ["AP-00", "D-01", "D-02", "D-03", "I-01", "E-01", "D-04", "E-02"] and len(k.polizas) == 8,
                "8 pólizas, cada una validada por una persona (apertura, 3 CFDI, cobro, pago, fondeo de caja y comisión)", " · ".join(folios))

        # ───────────────────────────────────────────────────────────── 2 · resultados y situación
        self.titulo("2 · Resultados y situación financiera, reconstruidos desde las líneas publicadas y el mapa de rubros v1")
        e = self.calc(self.sno, DIC)
        c = e.contenido
        self.imprimir(c)
        self.ok(res(c) == {"INGRESOS": "20689.66", "_COSTO_DE_VENTAS": "20689.66", "GASTOS_GENERALES": "-5100.00", "_GASTOS_GENERALES": "15589.66",
                           "_RESULTADO": "15589.66"}, "Resultado 15,589.66 = ventas 20,689.66 − gastos de operación 5,000.00 − comisiones bancarias 100.00")
        self.ok(sit(c) == {"activo": {"EFECTIVO": "38584.00", "CLIENTES": "12400.00", "IMPUESTOS_POR_RECUPERAR": "816.00"},
                           "pasivo": {"PROVEEDORES": "2900.00", "IMPUESTOS_POR_PAGAR": "3310.34"},
                           "capital": {"CAPITAL_SOCIAL": "30000.00", "_RESULTADO": "15589.66"}},
                "Efectivo 38,584.00 · Clientes 12,400.00 · IVA por acreditar 816.00 · Proveedores 2,900.00 · IVA trasladado 3,310.34")
        s = c["situacion"]
        self.ok((s["activo"], s["pasivo"], s["capital"]) == ("51800.00", "6210.34", "45589.66") and s["activo"] == s["pasivo_y_capital"],
                "Activo 51,800.00 = pasivo 6,210.34 + capital 45,589.66")
        self.ok(all(r["comparativo"] is None for r in c["resultados"]["renglones"]) and not s["comparativo_con_datos"],
                "Comparativo con diciembre de 2025: «sin datos», no cero (regla 7)")

        # ───────────────────────────────────────────────────────────── 3 · flujo, capital y notas
        self.titulo("3 · Flujo de efectivo por ambos métodos, cambios en el capital y notas")
        f = c["flujo"]
        self.ok(directo(c) == {"operacion": {"Cobros a clientes": "11600.00", "Pagos a proveedores": "-2900.00", "Comisiones bancarias": "-116.00"}},
                "Directo: cobros a clientes 11,600.00, pagos a proveedores (2,900.00), comisiones (116.00)")
        self.ok(f["totales_directo"] == f["totales_indirecto"] == dict(operacion="8584.00", inversion="0.00", financiamiento="0.00"),
                "Operación 8,584.00 por el método directo y por el indirecto",
                "15,589.66 − 12,400.00 − 816.00 + 2,900.00 + 3,310.34 = 8,584.00")
        self.ok((f["inicial"], f["final"], f["variacion"], f["total"]) == ("30000.00", "38584.00", "8584.00", "8584.00"),
                "Flujo = Δ efectivo: 30,000.00 → 38,584.00 (banco 37,584.00 + caja 1,000.00)")
        self.ok([(p["folio"], p["importe"]) for p in f["internos"]] == [("D-04", "1000.00")] and "Caja" not in str(f["directo"]) + str(f["indirecto"]),
                "El traspaso de 1,000.00 a caja chica no aparece en el flujo: es interno y se lista aparte (RQ-34)")
        self.ok([(p["folio"], p["clase"]) for p in f["por_poliza"]] == [("I-01", "operacion"), ("E-01", "operacion"), ("D-04", "interno"), ("E-02", "operacion")],
                "Clase de flujo por póliza, desde las cuentas de su contrapartida", "I-01, E-01 y E-02 operación · D-04 interno")
        kc = c["capital"]
        self.ok([r["total"] for r in kc["renglones"]] == ["30000.00", "0.00", "15589.66", "45589.66"] and kc["final"] == s["capital"],
                "Cambios en el capital: 30,000.00 + resultado 15,589.66 = 45,589.66 = capital de la situación financiera")
        self.ok([n["titulo"] for n in c["notas"]] == ["Bases de presentación", "Efectivo y equivalentes"] and cuadres(c) == TODO_OK and e.emisible,
                "Notas desde el propio libro y los cinco cuadres en verde: se puede emitir", c["notas"][1]["texto"][:70] + "…")

        # ───────────────────────────────────────────────────────────── 4 · lo que impide emitir
        self.titulo("4 · Lo que impide emitir (se prueba y se deshace: nada de esto queda escrito)")
        with transaction.atomic():
            with self.con(self.sno, DIC):
                nueva = catalogo.crear_cuenta(codigo="650", nombre="Otros gastos por clasificar", tipo="resultados", naturaleza="deudora",
                                              agrupador_sat="613", clase_flujo="operacion")
                p = propuesta("diario", date(2026, 12, 20), "Gasto en una cuenta nueva", ("MANUAL", "demo-sin-rubro", 1),
                              [linea(nueva.codigo, debe="250.00"), linea(BANCO, haber="250.00")], evidencia="Recibo")
                contabilizar(p, clave_idem=clave_idempotente(SNO, "MANUAL", "demo-sin-rubro", 1), huella_vista=huella_propuesta(p), rfc_ruta=SNO, periodo=DIC)
                x = estados.calcular(DIC)
            transaction.set_rollback(True)
        self.ok([b[0] for b in x.bloqueos] == ["EST-RUBRO"] and res(x.contenido)["_SIN_RUBRO"] == "-250.00" and cuadres(x.contenido) == TODO_OK,
                "Cuenta relevante sin rubro: se ve en «Sin rubro (pendiente de mapeo)», los totales cuadran y NO se emite", x.bloqueos[0][1][:96] + "…")
        with transaction.atomic():
            with self.con(self.sno, DIC):
                catalogo.asignar_rubro(CAJA, "PAGOS_ANTICIPADOS", "N_PAGOS_ANTICIPADOS", "Demostración: la caja fuera del efectivo")
                catalogo.aprobar_mapa()
                x = estados.calcular(DIC)
            transaction.set_rollback(True)
        self.ok(x.bloqueos and x.bloqueos[0][0] == "EST-FLUJO" and x.contenido["flujo"]["variacion"] == "7584.00",
                "Flujo 8,584.00 ≠ Δ efectivo 7,584.00 (la caja mapeada fuera del efectivo): no se emite, «revisa las clases de flujo»")
        with override_settings(FECHA_OPERATIVA="2026-12-20"):
            x = self.calc(self.sno, DIC)
        self.ok([b[0] for b in x.bloqueos] == ["EST-PERIODO"], "Con el mes sin terminar (20/12) se ven como borrador y no se emiten", x.bloqueos[0][1])
        with self.con(self.sno, DIC):
            limpio = (MapaVersion.objects.count(), Poliza.objects.count(), estados.calcular(DIC).hash == e.hash)
        self.ok(limpio == (1, 8, True), "Después de las tres pruebas el libro y el mapa están como estaban", "mapa v1 · 8 pólizas · misma huella")

        # ───────────────────────────────────────────────────────────── 5 · emisión congelada
        self.titulo("5 · El contador aprueba lo que vio: emisión v1 congelada con huella, mapa y aprobador")
        pag = con.get(f"{S}/estados/")
        t = plano(pag)
        self.ok("Borrador" in t and "Aprobar y emitir v1" in t and "Sin emisiones" in t, "El visor marca «Borrador» y ofrece «Aprobar y emitir v1» al contador")
        huella = re.search(r'name="huella" value="([0-9a-f]{64})"', pag.content.decode()).group(1)
        self.ok(huella == e.hash, "La pantalla lleva oculta la huella de lo que muestra", huella[:16] + "…")
        pa = aux.get(f"{S}/estados/")
        self.ok("Aprobar y emitir" not in plano(pa) and "EST-1" in plano(aux.post(f"{S}/estados/emitir/", {"huella": huella}, follow=True))
                and self.no_emite(self.sno, DIC, huella, rol="socio") == "EST-1",
                "El auxiliar y el socio ven los estados pero no los emiten", "EST-1 · los aprueba y emite el contador")
        self.ok("EST-HUELLA" in plano(con.post(f"{S}/estados/emitir/", {"huella": "0" * 64}, follow=True)),
                "Con una huella que no es la de lo que se ve, no se emite (EST-HUELLA)")
        r = con.post(f"{S}/estados/emitir/", {"huella": huella, "presentacion": "B3", "nota": "Revisé presentación y notas. Sin salvedades."}, follow=True)
        with self.con(self.sno, DIC):
            v1 = EmisionEstado.objects.get()
            b = Bitacora.objects.filter(evento="ESTADOS_EMITIDOS").latest("id")
        self.ok((v1.version, v1.estado, v1.hash, v1.mapa_version_id, v1.aprobado_por, v1.presentacion) == (1, "emitido", huella, 1, "contador", "B3")
                and v1.contenido == c, "Emitido v1: copia congelada idéntica a lo que vio, con huella, mapa v1 y aprobador",
                f"{v1.hash[:16]}… · aprobó {v1.aprobado_por}")
        self.ok("Copia congelada." in plano(r) and "Emitido v1" in plano(r) and "Sin salvedades." in plano(r),
                "La página de la emisión muestra la copia, su huella y la nota del contador")
        self.ok((b.usuario, b.detalle["version"], b.detalle["hash"], b.detalle["resultado"]) == ("contador", 1, huella, "15589.66"),
                "La bitácora registra ESTADOS_EMITIDOS con versión, huella y resultado")
        r = con.post(f"{S}/estados/emitir/", {"huella": huella}, follow=True)
        with self.con(self.sno, DIC):
            n = (EmisionEstado.objects.count(), Bitacora.objects.filter(evento="ESTADOS_EMITIDOS").count())
        self.ok(n == (1, 1) and "Sin cambios" in plano(r), "Aprobar otra vez los mismos estados no crea otra versión (idempotencia)")
        self.ok('id="marca">Emitido v1<' in con.get(f"{S}/estados/").content.decode(), "El visor ahora marca «Emitido v1»")

        # ───────────────────────────────────────────────────────────── 6 · mapa v2 → emisión v2
        self.titulo("6 · Cambiar el rubro de una cuenta mueve la cifra de renglón y no el total: mapa v2 → emisión v2")
        with self.con(self.sno, DIC):
            mv = catalogo.asignar_rubro(COMISION, "RESULTADO_FINANCIERO", "N_RESULTADO_FINANCIERO", "Las comisiones bancarias se presentan en el RIF")
        e2 = self.calc(self.sno, DIC)
        t = plano(con.get(f"{S}/estados/"))
        self.ok((mv.version, mv.estado) == (2, "borrador") and (e2.hash, e2.mapa.version, e2.bloqueos) == (e.hash, 1, []) and len(e2.avisos) == 1
                and "borrador del mapa de rubros (v2) sin aprobar" in t and "Emitido v1" in t,
                "El cambio abre el mapa v2 en borrador: los estados siguen con el mapa aprobado v1, lo avisan y lo emitido no «difiere»")
        with self.con(self.sno, DIC):
            catalogo.aprobar_mapa()
            m = estados.marca(estados.calcular(DIC))
        e2 = self.calc(self.sno, DIC)
        c2 = e2.contenido
        self.ok((res(c2)["GASTOS_GENERALES"], res(c2)["_GASTOS_GENERALES"], res(c2)["RESULTADO_FINANCIERO"], res(c2)["_RESULTADO"])
                == ("-5000.00", "15689.66", "-100.00", "15589.66") and c2["situacion"]["activo"] == "51800.00" and e2.huella_libro == e.huella_libro,
                "Aprobado el mapa v2, las comisiones (100.00) pasan de «Gastos generales» al «Resultado integral de financiamiento»; "
                "el resultado sigue en 15,589.66", "gastos (5,000.00) · utilidad de operación 15,689.66 · RIF (100.00)")
        t = plano(con.get(f"{S}/estados/"))
        self.ok(m["texto"] == "Borrador · difiere de lo emitido v1" and m["causa"] == "el mapa de rubros cambió después de la emisión"
                and "Lo que ves ya no es lo emitido." in t and "Aprobar y emitir v2" in t,
                "Con el mapa v2 aprobado el visor avisa: «Borrador · difiere de lo emitido v1» (el mapa cambió; el libro no)")
        e2 = self.calc(self.sno, DIC)
        self.ok(self.no_emite(self.sno, DIC, e2.hash) == "EST-MOTIVO", "La v2 exige motivo (EST-MOTIVO)")
        r = con.post(f"{S}/estados/emitir/", {"huella": e2.hash, "motivo": "Cambio de presentación: comisiones bancarias al RIF (mapa v2)"}, follow=True)
        with self.con(self.sno, DIC):
            v2 = estados.vigente(DIC)
            v1 = EmisionEstado.objects.get(pk=v1.pk)
        difs = {d["renglon"]: (d["antes"], d["ahora"], d["diferencia"]) for d in v2.diferencias}
        for d in v2.diferencias:
            self.stdout.write(f"      {d['estado']:<12}{d['renglon'][:44]:<44}{fm(d['antes']):>12}{fm(d['ahora']):>12}{fm(d['diferencia']):>11}")
        self.ok((v2.version, v2.mapa_version_id, v2.sustituye_id, v1.estado) == (2, 2, v1.pk, "sustituido") and difs == {
            "Gastos generales": ("-5100.00", "-5000.00", "100.00"), "Utilidad de operación": ("15589.66", "15689.66", "100.00"),
            "Resultado integral de financiamiento": ("0.00", "-100.00", "-100.00")},
            "Emitido v2 con el mapa v2; la v1 queda «Sustituida» y la tabla de diferencias trae sólo los tres renglones que se movieron")
        self.ok("Diferencias contra la v1" in plano(r) and v1.contenido == c and "15,589.66" in plano(con.get(f"{S}/estados/emision/{v1.pk}/")),
                "La v1 sigue viéndose tal como se aprobó: lo emitido no se edita")

        # ───────────────────────────────────────────────────────────── 7 · Diciembre V4
        self.titulo("7 · Diciembre V4 (Mantenimiento Industrial Cumbres): préstamo, traspasos, tarjeta y caja")
        diciembre_v4(self.mic, u["contador"], u["aux_cumbres"], tras_validar=rq19)
        e4 = self.calc(self.mic, DIC)
        c4, f4 = e4.contenido, e4.contenido["flujo"]
        self.imprimir(c4)
        self.ok((f4["totales_directo"], f4["totales_indirecto"]) == (dict(operacion="10042.00", inversion="0.00", financiamiento="50000.00"),) * 2,
                "Operación 10,042.00 + financiamiento 50,000.00, por ambos métodos")
        self.ok((f4["inicial"], f4["final"], f4["variacion"], f4["total"]) == ("12312.00", "72354.00", "60042.00", "60042.00"),
                "= 60,042.00 = Δ efectivo (12,312.00 → 72,354.00)")
        s4 = c4["situacion"]
        self.ok((s4["activo"], s4["pasivo"], s4["capital"]) == ("95530.00", "64180.00", "31350.00"), "Activo 95,530.00 = pasivo 64,180.00 + capital 31,350.00")
        self.ok((c4["resultados"]["mes"], c4["resultados"]["acumulado"]) == ("11650.00", "11350.00"), "Resultado de diciembre 11,650.00; acumulado 11,350.00")
        self.ok(sorted(p["folio"] for p in f4["internos"]) == ["D-10", "D-17", "E-03"],
                "El traspaso entre bancos y los dos retiros para caja chica se eliminan del flujo", "E-03 5,000.00 · D-10 3,000.00 · D-17 698.00")
        with self.con(self.mic, DIC):
            em4, _ = estados.emitir(DIC, e4.hash)
        self.ok((em4.version, cuadres(c4)) == (1, TODO_OK), "Cinco cuadres en verde → emitido v1")

        # ───────────────────────────────────────────────────────────── 8 · P3 dólares
        self.titulo("8 · P3 (Tecnología Regia, enero de 2027): banco en dólares y doble presentación NIF B-3")
        p3(self.tec, u["contador"], u["aux_regia"], u["fiscal"], hasta="valuacion", tras_validar=rq19)
        e3 = self.calc(self.tec, ENE)
        c3, f3 = e3.contenido, e3.contenido["flujo"]
        self.imprimir(c3)
        self.ok((f3["totales_directo"], f3["totales_indirecto"]) == (dict(operacion="115050.40", inversion="-20000.00", financiamiento="0.00"),) * 2,
                "Operación 115,050.40 e inversión (20,000.00), por ambos métodos")
        self.ok((f3["efecto_cambiario"], f3["variacion"], f3["total"]) == ("4103.20", "99153.60", "99153.60"),
                "Efecto cambiario 4,103.20 en renglón aparte: 115,050.40 − 20,000.00 + 4,103.20 = 99,153.60 = Δ efectivo")
        self.ok([x["comparativo"] for x in c3["situacion"]["secciones"]] == ["285000.00", "0.00", "285000.00"] and not c3["resultados"]["comparativo_con_datos"],
                "Comparativo: situación al 31/12/2026 (285,000.00 de apertura); resultados de enero de 2026 «sin datos»")
        with self.con(self.tec, ENE):
            permitidas = [estados.presentaciones_permitidas(p) for p in (DIC, ENE, "2028-01")]
            fuente = parametros.vigente("nif_b3_2028.anticipable_desde", date(2027, 1, 31)).fuente
        self.ok(permitidas == [["B3"], ["B3", "B3_2028"], ["B3_2028"]],
                "DEC-36 por parámetros: 2026 sólo la vigente · 2027 cualquiera de las dos (adopción anticipada) · 2028 sólo la nueva", fuente[:70] + "…")
        n3 = self.calc(self.tec, ENE, "B3_2028")
        self.ok(n3.emisible and "N_INGRESOS" in res(n3.contenido) and n3.contenido["resultados"]["mes"] == c3["resultados"]["mes"] == "204974.53"
                and n3.contenido["situacion"]["activo"] == c3["situacion"]["activo"],
                "La misma contabilidad con la nueva NIF B-3: otros renglones, mismo resultado 204,974.53 y mismo activo")
        self.ok([b[0] for b in self.calc(self.sno, DIC, "B3_2028").bloqueos][:1] == ["EST-PRES"],
                "En 2026 la nueva presentación se puede mirar, pero no emitir (EST-PRES)")
        with self.con(self.tec, ENE):
            sin = EmisionEstado.objects.count()
        self.ok(sin == 0 and e3.emisible, "P3 se deja en BORRADOR para que el contador lo apruebe en el navegador")

        # ───────────────────────────────────────────────────────────── 9 · P2 costo pendiente
        self.titulo("9 · P2 (Refacciones del Centro Norte): «Costo pendiente · margen provisional»")
        k2 = p2(self.rcn, u["contador"], u["aux_centro"], hasta="enero", tras_validar=rq19)
        e5 = self.calc(self.rcn, ENE)
        c5 = e5.contenido
        t = plano(con.get(f"{R}/estados/"))
        self.ok(c5["resultados"]["provisional"] and c5["resultados"]["mes"] == "3000.00" and sit(c5)["activo"]["INVENTARIOS"] == "30000.00",
                "Con inventario 30,000.00 y ventas sin costo registrado: resultado 3,000.00 con la marca «margen provisional»")
        self.ok([b[0] for b in e5.bloqueos] == ["EST-COSTO"] and self.no_emite(self.rcn, ENE, e5.hash) == "EST-COSTO"
                and "Costo pendiente · margen provisional" in t and "EST-COSTO" in t, "No se emite formalmente: el sistema no inventa el costo")
        costo(k2)
        e5 = self.calc(self.rcn, ENE)
        c5 = e5.contenido
        self.ok((c5["resultados"]["provisional"], res(c5)["COSTO_DE_VENTAS"], res(c5)["_COSTO_DE_VENTAS"], c5["resultados"]["mes"])
                == (False, "-18000.00", "5000.00", "-15000.00") and sit(c5)["activo"]["INVENTARIOS"] == "12000.00",
                "AJ-01 con el reporte de almacén: costo (18,000.00), utilidad bruta 5,000.00, resultado (15,000.00), inventario 12,000.00")
        with self.con(self.rcn, ENE):
            em5, _ = estados.emitir(ENE, e5.hash, nota="Costo según reporte de almacén firmado al 31/01/2027.")
        self.ok((em5.version, em5.contenido["resultados"]["mes"], cuadres(c5)) == (1, "-15000.00", TODO_OK), "Ya sin marca y con los cuadres en verde → emitido v1")

        # ───────────────────────────────────────────────────────────── 10 · barreras
        self.titulo("10 · Barreras: permisos, aislamiento, base de datos y bitácora")
        errores = [self.sql_dueno(self.sno, sql) for sql in (
            "UPDATE @.emision_estado SET contenido = '{}'::jsonb WHERE version = 2",
            "UPDATE @.emision_estado SET hash = repeat('a', 64) WHERE version = 2",
            "UPDATE @.emision_estado SET estado = 'emitido', sustituido_en = NULL WHERE version = 1",
            "DELETE FROM @.emision_estado", "TRUNCATE @.emision_estado")]
        self.ok(all(errores), "Ni el dueño de la base edita, revive, borra o vacía una emisión", errores[0])
        salto = self.sql_dueno(self.sno, "INSERT INTO @.emision_estado (periodo, version, presentacion, mapa_version, hash, huella_libro, contenido, motivo, "
                                         f"aprobado_por, sustituye_id) VALUES ('{DIC}', 4, 'B3', 2, repeat('a', 64), repeat('b', 64), '{{}}', 'x', 'x', {v2.pk})")
        self.ok(salto and "debe ser la v3" in salto, "La base no acepta saltarse una versión", salto)
        with self.con(self.mic, DIC):
            ajenas = list(EmisionEstado.objects.values_list("version", flat=True))
        self.ok(ajenas == [1] and con.get(f"{M}/estados/emision/{v2.pk}/").status_code == 404 and "15,589.66" not in plano(con.get(f"{M}/estados/")),
                "Aislamiento (DEC-19): cada empresa ve sólo sus emisiones; la v2 de Servicios Norte no existe en Cumbres (404)")
        self.ok(fran.get(f"{S}/estados/").status_code == 200 and "Aprobar y emitir" not in plano(fran.get(f"{T}/estados/")),
                "El socio consulta los estados de cualquier empresa; no ve el botón de aprobar")
        cadenas = []
        for empresa in (self.sno, self.mic, self.tec, self.rcn):
            with self.con(empresa, ENE):
                cadenas.append(bit.verificar()["ok"])
        with self.con(self.sno, DIC):
            eventos = list(Bitacora.objects.filter(evento__in=("ESTADOS_EMITIDOS", "ESTADOS_NO_EMITIDOS", "MAPA_APROBADO")).order_by("id")
                           .values_list("evento", flat=True))
        self.ok(all(cadenas), "La bitácora de las cuatro empresas conserva su cadena de huellas")
        self.ok(eventos.count("ESTADOS_EMITIDOS") == 2 and eventos.count("ESTADOS_NO_EMITIDOS") >= 2 and eventos.count("MAPA_APROBADO") == 2,
                "Quedan registradas las dos emisiones, los intentos rechazados y las dos aprobaciones del mapa", " · ".join(eventos))
