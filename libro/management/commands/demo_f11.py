"""make demo-f11 · Reportes y paquete del dueño (M12 · M15 · A12 · A23 · §10.4 · §10.5 · B-25 · B-28), con datos sintéticos.
Francisco recibe el paquete como dueño.

  1 Diciembre V4: los reportes del catálogo dicen lo que dice el mayor. Con IVA la cartera; sin IVA las ventas; rotulado.
  2 Cada cifra abre su detalle: resumen por tercero → documentos → póliza. Concentración con aviso por parámetro; margen.
  3 Exportación = pantalla = mayor: Excel y PDF con RFC, razón social, periodo, filtros, versión y fecha de emisión.
  4 Generador: fuente declarada, sin SQL libre, máximo 24 columnas, agregación validada, «n/a» y una venta con dos aplicaciones cuenta una vez.
  5 Plantilla con versión: el auxiliar diseña, el contador publica después del contraste contra el mayor; v2 con motivo.
  6 Paquete v1 con la IA apagada: nota desde el borrador del sistema, reportes congelados, PDF y Excel de la copia aprobada.
  7 El dueño entra a su portal: sólo ve lo publicado de su empresa, descarga, acusa de recibido; nada interno, nada ajeno.
  8 Con la IA encendida: AG-08 en observación no se ofrece; el contador lo dictamina, lo evalúa y lo activa.
  9 Llega F-9001: reapertura con dos firmas, cierre v2, AG-08 redacta sobre el v2, el contador edita y aprueba; el v2 sustituye al v1.
 10 GEN-VOL (enero 2027): concentración C-07 11.6 %, C-02 9.4 %, C-01 9.2 %; margen «Costo pendiente».
 11 Barreras de la base, aislamiento por empresa y bitácoras.
"""
import io
import logging
import re
from datetime import date
from decimal import Decimal as D
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import override_settings
from openpyxl import load_workbook

from despacho import bitacora as bit
from despacho import ia
from despacho.models import Asignacion, BitacoraDespacho, PerfilUsuario
from despacho.servicios import asignar
from libro import agentes, cartera, cierre, consultas, estados, expediente, exportar, parametros, reportes, terceros
from libro.contabilidad import contabilizar, fm
from libro.escenario_v4 import diciembre_v4
from libro.ingesta import registrar_cfdi
from libro.models import Bitacora, Entrega, Paquete, PlantillaReporte, Poliza, Propuesta, PropuestaIA, Reapertura, Tercero
from libro.reportes import ErrorReporte
from libro.sintetico import RCN, gen_vol

from .demo_f02 import CLAVE
from .demo_f03a import plano
from .demo_f06 import DIC, ENE, MIC, SNO
from .demo_f07 import HOY, STM
from .demo_f08 import Command as F08

M, S, R = f"/e/{MIC}/{DIC}", f"/e/{SNO}/{DIC}", f"/e/{RCN}/{ENE}"
DUENO = "dueno_cumbres"


def hojas(datos):
    return {ws.title: [list(r) for r in ws.iter_rows(values_only=True)] for ws in load_workbook(io.BytesIO(datos)).worksheets}


def pie(renglones):
    return next(r for r in renglones if r and r[0] == "Total")


def pesos(v):
    return D(str(v)).quantize(D("0.01"))


class Command(F08):
    help = "Demostración de F11: reportes contra el mayor, generador, exportación y el paquete que recibe el dueño en su portal."

    def handle(self, *a, **o):
        logging.getLogger("django.request").setLevel(logging.ERROR)      # los 403/404 son parte de la demostración
        self.resultados = []
        with override_settings(FECHA_OPERATIVA=HOY, IA_PROVEEDOR="ninguno"):
            self.recorrido()
        total, buenos = len(self.resultados), sum(self.resultados)
        w = self.stdout.write
        w("\n" + "─" * 72)
        w((self.style.SUCCESS if total == buenos else self.style.ERROR)(f"F11 · {buenos} de {total} comprobaciones correctas"))
        w("\nNingún reporte escribe en el diario y nada se envía solo: el paquete se publica en el portal cuando una persona registra la entrega,")
        w("y «publicado» no es «recibido» hasta que el dueño acusa. La nota ejecutiva la aprueba el contador, la redacte quien la redacte.")
        w("\nPara verlo en el navegador (la demostración ocurre el 15/01/2027, por eso se fija la fecha operativa):")
        w(f"  DESPACHO_HOY={HOY} make run → http://127.0.0.1:8000/   (contraseña de todos: {CLAVE})")
        w(f"  1 {DUENO} · Francisco entra como dueño de Cumbres: llega directo a su portal. Paquete de diciembre v2 «Vigente» con sus cuatro cifras,")
        w("    la nota, los pendientes de su parte y tres documentos (PDF y Excel); abajo, el v1 «Sustituido». Pulsa «Acuso de recibido».")
        w(f"    Prueba http://127.0.0.1:8000{M}/polizas/ (403) y http://127.0.0.1:8000{S}/dueno/ (404): no ve nada interno ni de otro cliente.")
        w(f"  2 contador · http://127.0.0.1:8000{M}/reportes/ : el catálogo de §10.4 con su rótulo de IVA. Abre «Ventas y cobros»: resumen por")
        w("    tercero → documentos → póliza; al pie, el contraste contra el mayor. Exporta a Excel y a PDF.")
        w(f"  3 aux_cumbres · http://127.0.0.1:8000{M}/reportes/disenar/ : arma un reporte (fuente, columnas, filtros, agrupación, fórmulas),")
        w("    mira la vista previa con su contraste y guarda el borrador. Publicarlo es del contador.")
        w(f"  4 contador · http://127.0.0.1:8000{M}/expediente/ : paquete v2 «Publicado» con el origen de su nota (AG-08, con cambios del contador).")
        w(f"  5 contador · http://127.0.0.1:8000{R}/reportes/ver/concentracion_clientes/ : GEN-VOL, 11.6 % · 9.4 % · 9.2 %.")
        if total != buenos:
            raise SystemExit(1)

    # ───────────────────────────────────────────────────────────────── utilidades
    def rep(self, fn, *a, **k):
        try:
            fn(*a, **k)
        except ErrorReporte as e:
            return f"{e.codigo} · {e.mensaje}"
        return None

    def movimiento(self, cuenta, periodo=DIC):
        ini, fin = consultas.limites(periodo)
        return consultas.saldo(cuenta, hasta=fin, desde=ini)

    def imprimir(self, r, tope=8):
        cuerpo, pie_ = reportes.tabla(r)
        ancho = [30 if c.tipo == "texto" else max(len(c.titulo), 12) for c in r.columnas]

        def renglon(celdas):
            return "      " + "  ".join(f"{t[:a]:<{a}}" if c.tipo == "texto" else f"{t[:a]:>{a}}" for t, c, a in zip(celdas, r.columnas, ancho))
        self.stdout.write(renglon([c.titulo for c in r.columnas]))
        for celdas, _ in cuerpo[:tope]:
            self.stdout.write(renglon([t for t, _tipo in celdas]))
        if pie_:
            self.stdout.write(renglon([t for t, _tipo in pie_]))

    # ════════════════════════════════════════════════════════════════════════════
    def recorrido(self):
        u = self.escenario()
        U = get_user_model()
        u[DUENO] = U.objects.create_user(DUENO, password=CLAVE)
        PerfilUsuario.objects.create(usuario=u[DUENO], es_socio=False)
        asignar(u["fiscal"], self.mic, "fiscalista", u["francisco"], desde=date(2025, 1, 1))
        con, aux, fran, fis, due = (self.cliente(u[n]) for n in ("contador", "aux_cumbres", "francisco", "fiscal", DUENO))
        w = self.stdout.write
        # El socio le da acceso al dueño desde «Acceso del dueño»: sólo a su empresa. Se comprueba en el paso 7.
        acceso = f"/despacho/empresas/{MIC}/dueno/"
        sin_acceso = due.get(f"/e/{MIC}/").status_code
        a1 = con.post(acceso, dict(accion="dar", usuario=DUENO)).status_code
        a2 = fran.post(acceso, dict(accion="dar", usuario="aux_cumbres"), follow=True)
        a3 = fran.post(acceso, dict(accion="dar", usuario=DUENO), follow=True)
        fran.post(acceso, dict(accion="dar", usuario=DUENO), follow=True)

        def rq19():
            malas = [x for x in cartera.verificar_control() if not x["coincide"]]
            assert not malas, malas

        # ───────────────────────────────────────────────────────────── 1 · Reportes = mayor
        self.titulo("1 · Diciembre V4 (Mantenimiento Industrial Cumbres): los reportes del catálogo contra el mayor")
        diciembre_v4(self.mic, u["contador"], u["aux_cumbres"], tras_validar=rq19)
        with self.con(self.mic, DIC):
            polizas = Poliza.objects.count()
            v, k = reportes.ventas_cobros(DIC), reportes.compras_pagos(DIC)
            ingresos = -(self.movimiento("401-00-000") + self.movimiento("402-00-000"))
            cxc, cxp = consultas.saldo("105-00-000"), -consultas.saldo("201-00-000")
            ac, ap = reportes.antiguedad("CXC", DIC, nivel="detalle"), reportes.antiguedad("CXP", DIC, nivel="detalle")
            sin_escribir = Poliza.objects.count() == polizas and PlantillaReporte.objects.count() == 0
        self.imprimir(v)
        self.ok(v.iva == "Ambos, rotulado" and (v.totales["ventas"], v.totales["facturado"]) == (D("29500.00"), D("34800.00")) == (ingresos, D("34800.00")),
                "Ventas y cobros (ambos, rotulado): ventas 29,500.00 sin IVA = cuentas de ingresos del mayor; facturado 34,800.00 con IVA")
        self.ok((v.totales["cobrado_mes"], v.totales["cobrado_previos"], v.totales["por_cobrar"]) == (D("11020.00"), D("6000.00"), D("17200.00"))
                and v.totales["por_cobrar"] == cxc and v.cuadra,
                "Cobrado 11,020.00 de facturas del mes y 6,000.00 de meses previos; por cobrar 17,200.00 = cuentas de control", "✓ cuadra")
        self.ok((k.totales["por_pagar"], k.totales["pagado_mes"] + k.totales["pagado_previos"]) == (D("4760.00"), D("13800.00")) and k.totales["por_pagar"] == cxp
                and k.totales["vencido"] + k.totales["vence_30"] + k.totales["vence_despues"] == k.totales["por_pagar"] and k.cuadra,
                "Compras y pagos: pagado 13,800.00; por pagar 4,760.00 = control, repartido en vencido, vence en 30 días y después",
                f"compras sin IVA {fm(k.totales['compras'])} · facturado {fm(k.totales['facturado'])}")
        self.ok((ac.iva, ac.totales["saldo"], ap.totales["saldo"]) == ("Con IVA", cxc, cxp) and ac.cuadra and ap.cuadra
                and all(f["moneda"] == "MXN" for f in ac.filas + ap.filas),
                "Cartera por antigüedad (con IVA): por documento, con UUID y moneda; su suma es la cuenta de control (17,200.00 y 4,760.00)")
        self.ok(sin_escribir, "Un reporte se calcula del libro al abrirlo: no deja pólizas ni guarda nada", f"{polizas} pólizas antes y después")
        r = con.get(f"{M}/reportes/")
        t = r.content.decode()
        self.ok(r.status_code == 200 and all(x in t for x in ("Ventas y cobros", "Compras y pagos", "Concentración · clientes", "Cartera por antigüedad · clientes",
                                                               "Balanza a nivel 1, 2 y 3", "Valuación cambiaria", "Ambos, rotulado"))
                and len(reportes.CATALOGO) == 19 and t.count("Con IVA") >= 2 and t.count("Sin IVA") >= 3,
                "Pantalla «Reportes»: el catálogo de §10.4 completo, cada uno con su rótulo «Con IVA», «Sin IVA» o «Ambos, rotulado»",
                f"{len(reportes.CATALOGO)} entradas")

        # ───────────────────────────────────────────────────────────── 2 · Detalle, concentración, margen
        self.titulo("2 · Cada cifra abre su detalle; concentración con aviso por parámetro; margen")
        with self.con(self.mic, DIC):
            escobedo = Tercero.objects.get(nombre="Talleres Escobedo")
            suyo = reportes.fijo("ventas_cobros", DIC, tercero=escobedo.id)
            fila = next(f for f in v.filas if f["_tercero"] == escobedo.id)
            cc, cp = reportes.concentracion(DIC, "clientes"), reportes.concentracion(DIC, "proveedores")
            mg = reportes.margen(DIC)
        r1 = con.get(f"{M}/reportes/ver/ventas_cobros/")
        r2 = con.get(f"{M}/reportes/ver/ventas_cobros/?tercero={escobedo.id}")
        liga = re.search(rf'href="({M}/polizas/\d+/)"', r2.content.decode())
        r3 = con.get(liga.group(1)) if liga else None
        self.ok(f"?tercero={escobedo.id}" in r1.content.decode() and sum(f["ventas"] for f in suyo.filas) == fila["ventas"]
                and r3 is not None and r3.status_code == 200 and "Tercero: Talleres Escobedo" in plano(r2),
                "Resumen por tercero → sus documentos → la póliza de cada uno: la cifra del resumen es la suma de su detalle",
                f"Talleres Escobedo {fm(fila['ventas'])} en {len(suyo.filas)} documento(s)")
        self.imprimir(cc)
        self.ok(cc.iva == "Sin IVA" and cc.totales["importe"] == ingresos and cc.filas[0]["tercero"] == "Talleres Escobedo" and cc.filas[0]["parte"] == D("74.6")
                and any("Talleres Escobedo concentra 74.6 % de las ventas del mes: supera el 30 % del parámetro." in a for a in cc.avisos) and cp.avisos,
                "Concentración (sin IVA) sobre el total del mayor: Talleres Escobedo 74.6 % → aviso «supera el 30 %»; también en proveedores",
                cp.avisos[0][:70] if cp.avisos else "")
        with self.con(self.mic, ENE):
            parametros.definir("reportes.concentracion_aviso", 80, "Política del contador para Cumbres: un cliente ancla es normal", date(2027, 1, 1))
            enero = reportes.concentracion(ENE, "clientes")
            vacio = reportes.margen(ENE)
            sin_ventas = reportes.tabla(vacio)[0][2][0][3][0]
        self.ok(enero.avisos == [] and enero.filas == [] and "n/a" in enero.notas[0],
                "El 30 % es un parámetro con fuente y vigencia, no un número en el código; un mes sin ventas dice «n/a», no 0 %")
        self.ok(mg.iva == "Sin IVA" and mg.filas[0]["mes"] == D("29500.00") and mg.cuadra and sin_ventas == "n/a",
                "Margen bruto (sin IVA) sale de los estados; con ventas en cero el margen se muestra «n/a» (denominador cero)",
                f"diciembre {reportes.celda(mg.columnas[3], mg.filas[2]['margen_mes'])}")

        # ───────────────────────────────────────────────────────────── 3 · Exportación = pantalla = mayor
        self.titulo("3 · Exportación = pantalla = mayor")
        celdas = re.findall(r">([^<>]*)</td>", re.search(r'<tr class="tot" id="pie_reporte">(.*?)</tr>', r1.content.decode(), re.S).group(1))[:8]
        x = con.get(f"{M}/reportes/ver/ventas_cobros/?formato=xlsx")
        (hoja,) = hojas(x.content).values()
        cab = {f[0]: f[1] for f in hoja[:8]}
        total = pie(hoja)
        p = con.get(f"{M}/reportes/ver/ventas_cobros/?formato=pdf")
        texto = exportar.texto_pdf(p.content)
        self.ok(celdas == ["Total", "", "5", "29,500.00", "34,800.00", "11,020.00", "6,000.00", "17,200.00"]
                and [pesos(c) for c in total[3:8]] == [D("29500.00"), D("34800.00"), D("11020.00"), D("6000.00"), D("17200.00")]
                and all(c in texto for c in celdas[3:]) and (pesos(total[3]), pesos(total[7])) == (ingresos, cxc),
                "Pantalla, Excel y PDF dicen lo mismo que el mayor: 29,500.00 · 34,800.00 · 11,020.00 · 6,000.00 · 17,200.00",
                "en Excel los importes son números exactos")
        for nombre, valor in cab.items():
            w(f"      {nombre:<18}{valor}")
        self.ok(cab == {"Razón social": "Mantenimiento Industrial Cumbres, S.A. de C.V.", "RFC": MIC, "Reporte": "Ventas y cobros",
                        "Periodo": "Diciembre 2026 · corte al 31/12/2026", "IVA": "Ambos, rotulado", "Filtros": "Resumen por tercero",
                        "Versión": "Preliminar (periodo sin cierre liberado)", "Fecha de emisión": "15/01/2027"}
                and all(c in texto for c in (MIC, "Mantenimiento Industrial Cumbres", "Diciembre 2026", "Resumen por tercero", "Preliminar", "15/01/2027"))
                and p.content[:5] == b"%PDF-" and "NO CUADRA" not in texto,
                "El archivo lleva RFC, razón social, periodo, filtros, versión y fecha de emisión; sin cierre dice «Preliminar»")
        r = aux.get(f"{M}/reportes/ver/ventas_cobros/?formato=xlsx")
        with self.con(self.mic, DIC):
            exp = [(b.usuario, b.detalle["formato"]) for b in Bitacora.objects.filter(evento="REPORTE_EXPORTADO").order_by("id")]
        self.ok(exp == [("contador", "xlsx"), ("contador", "pdf"), ("aux_cumbres", "xlsx")] and r.status_code == 200,
                "Cada exportación queda en la bitácora de la empresa: quién, qué reporte, en qué formato, con qué filtros y de qué versión")

        # ───────────────────────────────────────────────────────────── 4 · Generador
        self.titulo("4 · Generador declarativo: sin SQL libre, máximo 24 columnas, agregación validada")
        campos = list(reportes.FUENTES["aplicaciones"]["campos"])
        formulas = [dict(titulo=f"F{n}", a="importe", op="+", b="iva") for n in range(11)]
        with self.con(self.mic, DIC):
            sql = self.rep(reportes.validar, dict(fuente="diario", columnas=["debe"], sql="SELECT * FROM poliza"))
            fuente = self.rep(reportes.validar, dict(fuente="poliza; DROP TABLE poliza", columnas=["debe"]))
            campo = self.rep(reportes.validar, dict(fuente="diario", columnas=["debe", "l.haber FROM poliza_linea l --"]))
            c25 = self.rep(reportes.validar, dict(fuente="aplicaciones", columnas=campos, formulas=formulas))
            c24 = self.rep(reportes.validar, dict(fuente="aplicaciones", columnas=campos, formulas=formulas[:10]))
            agrega = self.rep(reportes.validar, dict(fuente="cartera", columnas=["tercero", "folio", "saldo"], agrupar=["tercero"]))
            inyeccion = reportes.ejecutar(dict(fuente="diario", columnas=["poliza", "debe"],
                                               filtros=[["concepto", "contiene", "'; DROP TABLE poliza; --"]]), DIC)
            intacto = Poliza.objects.count() == polizas
            a103 = reportes.ejecutar(dict(fuente="aplicaciones", columnas=["folio", "clase", "aplicaciones", "documentos", "total_documento", "importe"],
                                          filtros=[["folio", "=", "A-103"]]), DIC)
            na = reportes.ejecutar(dict(fuente="cartera", columnas=["tercero", "total", "vencido"], agrupar=["tercero"],
                                        formulas=[dict(titulo="Total entre vencido", a="total", op="/", b="vencido")]), DIC)
            fuentes = {f: reportes.ejecutar(dict(fuente=f, columnas=list(d["campos"])), DIC) for f, d in reportes.FUENTES.items()}
            diario = fuentes["diario"]
        self.ok(sql and sql.startswith("REP-DEF ·") and "No hay SQL libre" in sql and fuente.startswith("REP-FUENTE ·") and campo.startswith("REP-CAMPO ·"),
                "La plantilla es una definición con lista cerrada de fuentes y campos: una llave «sql» o un campo inventado se rechazan", sql or "")
        self.ok(c25 and c25.startswith("REP-COLS ·") and c24 is None, "Máximo 24 columnas contando fórmulas: 25 se rechazan, 24 pasan", c25 or "")
        self.ok(agrega == "REP-AGREGA · «Folio» no se puede mostrar al agrupar por Tercero: no es una cifra que se sume ni parte de la agrupación.",
                "El sistema valida la agregación: no deja mezclar un detalle con un agrupado", agrega or "")
        self.ok(inyeccion.filas == [] and intacto, "El valor de un filtro es un dato que se compara, nunca texto que se ejecuta",
                f"«'; DROP TABLE poliza; --» → 0 renglones y {polizas} pólizas intactas")
        self.imprimir(a103)
        self.ok(len(a103.filas) == 2 and (a103.totales["aplicaciones"], a103.totales["documentos"], a103.totales["total_documento"]) == (2, 1, D("3480.00"))
                and a103.totales["importe"] == D("3480.00"),
                "Una factura con varias aplicaciones cuenta como una venta: A-103 (nota 580.00 + cobro 2,900.00) → 2 aplicaciones, 1 documento, 3,480.00 una vez")
        self.ok(all(f["f1"] is None for f in na.filas) and reportes.tabla(na)[0][0][0][3][0] == "n/a",
                "Denominador cero → «n/a»: total entre vencido, con vencido en cero, no es cero ni un error")
        self.ok(all(x.contraste and x.cuadra for x in fuentes.values()) and (diario.totales["debe"], diario.totales["haber"]) == (D("179077.04"), D("179077.04")),
                "Las cinco fuentes (diario, balanza, cartera, aplicaciones y banco) se contrastan con el mayor: diario 179,077.04 = 179,077.04",
                " · ".join(reportes.FUENTES))

        # ───────────────────────────────────────────────────────────── 5 · Plantillas con versión
        self.titulo("5 · Plantilla con versión: el auxiliar diseña, el contador publica tras el contraste")
        forma = dict(nombre="Cobranza por cliente", clave="cobranza_cliente", fuente="aplicaciones", columnas=["tercero", "documentos", "total_documento", "importe"],
                     agrupar=["tercero"], f1_campo="clase", f1_op="=", f1_valor="Cobro", x1_titulo="% cobrado", x1_a="importe", x1_op="%",
                     x1_b="total_documento", orden_campo="importe", orden_sentido="desc", accion="vista")
        r = aux.post(f"{M}/reportes/disenar/", forma)
        self.ok('id="vista"' in r.content.decode() and "Clase es Cobro" in plano(r) and "✓ Cuadra" in plano(r) and "17,020.00" in plano(r),
                "Diseñador: vista previa con su filtro, su fórmula y el contraste contra el mayor antes de guardar", "cobrado 17,020.00")
        r = aux.post(f"{M}/reportes/disenar/", dict(forma, accion="guardar"), follow=True)
        aux.post(f"{M}/reportes/disenar/", dict(forma, accion="guardar"), follow=True)
        with self.con(self.mic, DIC):
            b1 = PlantillaReporte.objects.get()
        r2 = aux.post(f"{M}/reportes/plantilla/accion/", dict(accion="publicar", plantilla=b1.id, huella_vista=b1.hash), follow=True)
        r3 = fis.post(f"{M}/reportes/disenar/", dict(forma, clave="otra_mia", accion="guardar"), follow=True)
        self.ok("Borrador de «cobranza_cliente» v1 guardado" in plano(r) and (b1.version, b1.estado, b1.creada_por) == (1, "borrador", "aux_cumbres")
                and "REP-PERMISO ·" in plano(r2) and "REP-PERMISO ·" in plano(r3) and aux.get(f"{M}/reportes/plantilla/cobranza_cliente/").status_code == 404,
                "El auxiliar guarda el borrador v1 (repetir no duplica); no lo publica, y el fiscalista no diseña. Sin publicar no se ofrece")
        roto = [dict(texto="Σ aplicaciones = lo aplicado en el mayor", reporte=D("17020.00"), mayor=D("17000.00"), cuadra=False)]
        with self.con(self.mic, DIC), mock.patch.dict(reportes.FUENTES["aplicaciones"], {"contraste": lambda periodo, filas: roto}):
            msg = self.rep(reportes.publicar, b1.id, b1.hash, DIC)
        self.ok(msg and msg.startswith("REP-CONTRASTE ·"), "A23 · Si la fuente no cuadra con el mayor, la plantilla no se publica", (msg or "")[:110])
        r = con.post(f"{M}/reportes/plantilla/accion/", dict(accion="publicar", plantilla=b1.id, huella_vista=b1.hash), follow=True)
        with self.con(self.mic, DIC):
            p1 = PlantillaReporte.objects.get()
        self.ok("publicada: su fuente cuadró con el mayor en diciembre 2026" in plano(r) and (p1.estado, p1.publicada_por, p1.contraste["periodo"]) == ("publicada", "contador", DIC)
                and all(c["cuadra"] for c in p1.contraste["renglones"]) and "Plantilla v1 (publicada)" in plano(r),
                "El contador la publica: queda el contraste con el que se publicó y el reporte ya corre con «Plantilla v1 (publicada)»")
        r = aux.post(f"{M}/reportes/disenar/", dict(forma, columnas=["tercero", "total_documento", "importe"], accion="guardar"), follow=True)
        with self.con(self.mic, DIC):
            b2 = PlantillaReporte.objects.get(version=2)
            sin_motivo = self.rep(reportes.publicar, b2.id, b2.hash, DIC)
        r = con.post(f"{M}/reportes/plantilla/accion/", dict(accion="publicar", plantilla=b2.id, huella_vista=b2.hash, motivo="Se quita el conteo de documentos"),
                     follow=True)
        with self.con(self.mic, DIC):
            versiones = [(x.version, x.estado) for x in reportes.historial("cobranza_cliente")]
        x = con.get(f"{M}/reportes/plantilla/cobranza_cliente/?formato=xlsx")
        (hoja,) = hojas(x.content).values()
        self.ok(sin_motivo and sin_motivo.startswith("REP-MOTIVO ·") and versiones == [(2, "publicada"), (1, "sustituida")] and 'id="t_versiones"' in r.content.decode()
                and "Plantilla v2 (publicada)" in {f[0]: f[1] for f in hoja[:8]}["Versión"] and pesos(pie(hoja)[2]) == D("17020.00"),
                "Lo publicado no se edita: la v2 pide motivo y sustituye a la v1, que queda en el historial; el Excel dice «Plantilla v2 (publicada)»")
        fallas = [self.sql_dueno(self.mic, s) for s in (
            f"UPDATE @.plantilla_reporte SET definicion = '{{\"fuente\":\"diario\",\"columnas\":[\"debe\"]}}' WHERE id = {p1.id}",
            f"DELETE FROM @.plantilla_reporte WHERE id = {p1.id}",
            "INSERT INTO @.plantilla_reporte (clave, nombre, version, estado, definicion, hash, creada_por, creada_rol, publicada_por) VALUES "
            f"('directa', 'Directa', 1, 'publicada', '{{\"fuente\":\"diario\",\"columnas\":[\"debe\"]}}', '{'a' * 64}', 'x', 'contador', 'x')",
            "INSERT INTO @.plantilla_reporte (clave, nombre, version, definicion, hash, creada_por, creada_rol) VALUES ('ancha', 'Ancha', 1, "
            f"'{{\"fuente\":\"diario\",\"columnas\":[{','.join(['\"debe\"'] * 25)}]}}', '{'a' * 64}', 'x', 'contador')")]
        self.ok(all(fallas), "La base tampoco deja editar ni borrar una plantilla publicada, nacer publicada ni llevar 25 columnas", (fallas[0] or "")[:80])

        # ───────────────────────────────────────────────────────────── 6 · Paquete v1 con la IA apagada
        self.titulo("6 · Cierre v1 y paquete del dueño v1, con la IA apagada")
        con.post(f"{M}/activos/accion/", dict(accion="declarar", clase="sin_activos"), follow=True)
        self.documentar_todo(con)
        L = self.lista()
        con.post(f"{M}/cierre/accion/", dict(accion="liberar", confirmacion=DIC, huella_vista=L.huella), follow=True)
        with self.con(self.mic, DIC):
            v1 = cierre.vigente(DIC)
            estados.emitir(DIC, estados.calcular(DIC, "B3").hash, "B3")
            borrador = expediente.borrador_nota(DIC)
            version = reportes.ventas_cobros(DIC).version
        r = con.get(f"{M}/expediente/")
        w(f"      {borrador['texto']}")
        self.ok(v1.version == 1 and v1.cifras["resultado"] == "11650.00" and version == "Cierre v1" and not ia.encendida() and borrador["origen"] == "plantilla"
                and "Borrador del sistema con las cifras del cierre (sin IA). Lo aprueba el contador." in plano(r) and "11,650.00" in borrador["texto"],
                "Cierre v1 liberado (11,650.00): los reportes ya dicen «Cierre v1». Sin IA, la nota parte de un borrador del sistema con cifras publicadas")
        nota1 = borrador["texto"] + " Queda un depósito de 1,500.00 por identificar y el cheque CH-0012 en tránsito."
        r = con.post(f"{M}/expediente/accion/", dict(accion="preparar", audiencia="Dueño", nota_ejecutiva=nota1, nota_base="plantilla"), follow=True)
        with self.con(self.mic, DIC):
            p1 = Paquete.objects.get()
        for m in p1.manifiesto:
            w(f"      {m['documento']:<50}{m['version']:<5}{m['formato']:<20}{m['hash'][:16]}…")
        vc = p1.contenido["reportes"]["ventas_cobros"]["totales"]
        # F14.1 · MA-08: las cédulas de conciliación de cada cuenta con movimiento entran solas al paquete (un renglón más en el manifiesto).
        with self.con(self.mic, DIC):
            cedulas = sorted(f"conciliacion|{cb.cuenta_id}|{parte}" for cb in reportes.cuentas_con_movimiento(DIC) for parte in ("detalle", "resumen"))
        self.ok("Borrador del paquete v1 listo" in plano(r) and p1.nota_origen == {"origen": "plantilla", "editada": True} and len(p1.manifiesto) == 9
                and bool(cedulas)
                and sorted(p1.contenido["reportes"]) == sorted(["antiguedad_clientes", "antiguedad_proveedores", "compras_pagos", "concentracion_clientes",
                                                                "concentracion_proveedores", "ventas_cobros"] + cedulas)
                and (vc["facturado"], vc["por_cobrar"]) == (p1.contenido["ventas_y_cobros"]["facturado"], p1.contenido["ventas_y_cobros"]["por_cobrar"]),
                "Paquete v1 (borrador): lleva copia congelada de seis reportes y de las cédulas de conciliación, tres renglones más en el manifiesto; "
                "la nota, «del sistema, con cambios»", f"{len(cedulas) // 2} cédula(s)")
        r = aux.post(f"{M}/expediente/accion/", dict(accion="aprobar", paquete=p1.id, huella_vista=p1.hash), follow=True)
        r2 = con.post(f"{M}/expediente/accion/", dict(accion="aprobar", paquete=p1.id, huella_vista=p1.hash), follow=True)
        with self.con(self.mic, DIC):
            p1.refresh_from_db()
            verif = [ok for _, ok in expediente.verificar(p1)]
            with mock.patch.object(reportes, "ventas_cobros", side_effect=AssertionError("no se recalcula")), \
                    mock.patch.object(estados, "calcular", side_effect=AssertionError("no se recalcula")):
                nombre, _, xlsx = expediente.archivo(p1, "ventas_compras", "xlsx")
                _, _, pdf_est = expediente.archivo(p1, "estados", "pdf")
        hs = hojas(xlsx)
        texto = exportar.texto_pdf(pdf_est)
        self.ok("EXP-PERMISO ·" in plano(r) and "Paquete v1 aprobado" in plano(r2) and p1.estado == "aprobado" and verif == [True] * 5,
                "La nota y el paquete los aprueba el contador (el auxiliar no puede); aprobado, cinco huellas lo comprueban, reportes incluidos")
        self.ok(list(hs) == ["Ventas y cobros", "Compras y pagos"] and [pesos(c) for c in pie(hs["Ventas y cobros"])[3:8]] ==
                [D("29500.00"), D("34800.00"), D("11020.00"), D("6000.00"), D("17200.00")]
                and {f[0]: f[1] for f in hs["Ventas y cobros"][:9]}["Versión"] == "Cierre v1"
                and all(c in texto for c in ("Estados financieros y nota ejecutiva", "Estado de resultados", "11,650.00", "CH-0012", p1.hash)),
                "B-28 · Sus documentos (PDF y Excel) se arman de la copia aprobada, no se recalculan: mismas cifras, versión «Cierre v1» y huella del paquete",
                nombre)
        r = aux.post(f"{M}/expediente/accion/", dict(accion="entregar", paquete=p1.id, destinatario="Banco acreedor", medio="correo",
                                                     referencia="Paquete de diciembre para la línea de crédito"), follow=True)
        vacio = due.get(f"{M}/dueno/")
        r = aux.post(f"{M}/expediente/accion/", dict(accion="entregar", paquete=p1.id, destinatario="Ing. Dueño de Cumbres", medio="portal",
                                                     referencia="Paquete de diciembre 2026"), follow=True)
        with self.con(self.mic, DIC):
            p1.refresh_from_db()
            e_banco, e_portal = Entrega.objects.order_by("id")
        self.ok('id="sin_paquetes"' in vacio.content.decode() and "publicado, todavía sin acuse de recibo" in plano(r) and p1.estado == "publicado"
                and e_portal.recibida_en is None,
                "Entregado por correo a un tercero no aparece en el portal del dueño; el auxiliar lo publica por el portal: «publicado», aún no «recibido»")

        # ───────────────────────────────────────────────────────────── 7 · El dueño
        self.titulo(f"7 · El dueño entra a su portal ({DUENO}): sólo lo publicado de su empresa")
        suyas = [(x.rol, x.empresa.rfc, x.asignada_por) for x in Asignacion.objects.filter(usuario=u[DUENO])]
        self.ok(sin_acceso == 404 and a1 == 403 and "ACC-3 ·" in plano(a2) and "entra al portal del dueño" in plano(a3) and suyas == [("dueno", MIC, "francisco")],
                "Francisco (socio) le dio el acceso en «Acceso del dueño»: una persona externa, una empresa. El contador no puede y nadie del despacho es dueño",
                "repetirlo no duplica")
        r = due.get(f"/e/{MIC}/", follow=True)
        t = plano(r)
        self.ok(r.redirect_chain and r.redirect_chain[-1][0] == f"{M}/dueno/" and "PORTAL DEL DUEÑO" in t and "Diciembre 2026 · versión 1" in t and "Vigente" in t
                and "11,650.00" in t and "CH-0012" in t and "Pendientes de su parte" in t
                and all(x not in r.content.decode() for x in (">Pólizas</a>", ">Bitácora</a>", ">Cierre</a>", ">Reportes</a>", "consulta.js", "t_manifiesto")),
                "Entra y llega directo a su portal: paquete de diciembre v1 «Vigente», cuatro cifras, la nota y los pendientes de su parte. Sin menú interno")
        x = due.get(f"{M}/dueno/paquete/{p1.id}/ventas_compras.xlsx")
        y = due.get(f"{M}/dueno/paquete/{p1.id}/estados.pdf")
        z = due.get(f"{M}/dueno/paquete/{p1.id}/cartera.pdf")
        cart = exportar.texto_pdf(z.content)
        self.ok(x.status_code == 200 and [pesos(c) for c in pie(hojas(x.content)["Ventas y cobros"])[3:8]] ==
                [D("29500.00"), D("34800.00"), D("11020.00"), D("6000.00"), D("17200.00")]
                and y.content[:5] == b"%PDF-" and all(c in cart for c in ("Cartera por antigüedad", "Concentración", "17,200.00", "4,760.00", "Talleres Escobedo")),
                "Descarga sus tres documentos: el Excel dice 29,500.00 · 34,800.00 · 17,200.00 — lo mismo que la pantalla del despacho y que el mayor")
        r0 = con.post(f"{M}/dueno/acuse/", dict(entrega=e_portal.id))
        r = due.post(f"{M}/dueno/acuse/", dict(entrega=e_portal.id), follow=True)
        due.post(f"{M}/dueno/acuse/", dict(entrega=e_portal.id), follow=True)
        r2 = due.post(f"{M}/dueno/acuse/", dict(entrega=e_banco.id), follow=True)
        with self.con(self.mic, DIC):
            e_portal.refresh_from_db()
            e_banco.refresh_from_db()
            acuses = [(b.usuario, b.rol) for b in Bitacora.objects.filter(evento="PAQUETE_RECIBIDO")]
            bajadas = Bitacora.objects.filter(evento="PAQUETE_DESCARGADO", rol="dueno").count()
        self.ok(r0.status_code == 403 and "Acuse registrado: recibiste el paquete v1 de diciembre 2026." in plano(r) and e_portal.acuse_por == DUENO
                and e_portal.recibida_en is not None and e_banco.recibida_en is None and acuses == [(DUENO, "dueno")] and "EXP-9 ·" in plano(r2) and bajadas == 3,
                "«Acuso de recibido» lo pulsa él (el despacho no acusa por él); repetir no duplica; sus tres descargas y su acuse quedan en la bitácora")
        negadas = [due.get(f"{M}/{ruta}").status_code for ruta in ("polizas/", "balanza/", "reportes/", "cierre/", "expediente/", "bitacora/", "hallazgos/",
                                                                    "agentes/", "fiscal/", "envios/", "bandeja/", f"expediente/paquete/{p1.id}/")]
        ajenas = [due.get(url).status_code for url in (f"/e/{SNO}/", f"{S}/dueno/", f"{S}/polizas/", f"/e/{RCN}/{ENE}/dueno/")]
        r = due.get("/")
        with self.con(self.mic, DIC):
            rastro = Bitacora.objects.filter(evento="PERMISO_DENEGADO", usuario=DUENO).count()
        self.ok(set(negadas) == {403} and set(ajenas) == {404} and rastro == len(negadas)
                and BitacoraDespacho.objects.filter(evento="ACCESO_DENEGADO", usuario=DUENO).count() == len(ajenas) + 1,   # + su intento antes de tener acceso
                "No ve cualquier dato interno (403 en doce pantallas, con rastro) ni de otro cliente (404: para él no existen)",
                f"{len(negadas)} × 403 · {len(ajenas)} × 404")
        self.ok("Mantenimiento Industrial Cumbres" in plano(r) and "Servicios Norte" not in plano(r) and 'id="ia_estado"' not in r.content.decode()
                and due.get("/despacho/ia/").status_code == 403,
                "En «Mis empresas» sólo aparece la suya, como «Dueño»; nada del despacho (ni el interruptor de IA)")
        r = fran.get(f"{M}/dueno/")
        self.ok(r.status_code == 200 and "Vista previa del despacho" in plano(r) and "Acuso de recibido" not in plano(r) and aux.get(f"{M}/dueno/").status_code == 403,
                "El socio y el contador pueden ver cómo queda el portal (vista previa, sin botón de acuse); el auxiliar no")

        # ───────────────────────────────────────────────────────────── 8 · AG-08
        self.titulo("8 · Con la IA encendida: AG-08 redacta en observación; el contador lo dictamina, lo evalúa y lo activa")
        fran.post("/despacho/ia/", dict(accion="encender", motivo="Piloto de la nota ejecutiva con Cumbres"), follow=True)
        with override_settings(IA_PROVEEDOR="simulado"):
            self.con_ag08(u, con, aux, fran, due, p1, e_portal, rq19)

    def con_ag08(self, u, con, aux, fran, due, p1, e_portal, rq19):
        w = self.stdout.write
        with self.con(self.mic, DIC):
            (n1,) = agentes.correr("AG-08", DIC)
            self.muestra(n1)
            ofrecido = (expediente.borrador_nota(DIC)["origen"], agentes.modo_de("AG-08"))
        self.ok(ia.encendida() and n1.resultado == "mostrada" and n1.clave == f"AG-08|{DIC}|v1" and ofrecido == ("plantilla", "observacion"),
                "AG-08 redacta sobre el cierre v1 y se registra, pero está en observación: en la pantalla de trabajo sigue el borrador del sistema")
        r = con.post(f"{M}/agentes/accion/", dict(accion="activar", agente="AG-08"), follow=True)
        self.ok("AGE-3 ·" in plano(r), "No se activa sin una evaluación aprobada", plano(r)[plano(r).find("AGE-3"):][:100])
        con.post(f"{M}/agentes/accion/", dict(accion="procede", propuesta=n1.id, motivo="Las cifras y el tono son correctos"), follow=True)
        r = con.post(f"{M}/agentes/accion/", dict(accion="evaluar", agente="AG-08"), follow=True)
        with self.con(self.mic, DIC):
            ev1 = agentes.Evaluacion.objects.filter(agente="AG-08").order_by("-id").first()
        # F13.8 · la evaluación también registra el umbral de descarte del verificador.
        self.ok(ev1 is not None and (ev1.casos, ev1.aciertos, ev1.aprobada) == (1, 1, False)
                and ev1.umbrales == dict(casos_minimos=20, acierto_minimo=80, descarte_maximo=20),
                "El contador dictamina su nota («procede») y lo evalúa: 1 de 1, pero el umbral del despacho pide 20 casos → sigue en observación")
        with self.con(self.mic, ENE):
            parametros.definir("ia.evaluacion.casos_minimos", 1, "Piloto de la nota ejecutiva acordado con el socio el 15/01/2027", date(2027, 1, 1))
        con.post(f"{M}/agentes/accion/", dict(accion="evaluar", agente="AG-08"), follow=True)
        r = con.post(f"{M}/agentes/accion/", dict(accion="activar", agente="AG-08"), follow=True)
        with self.con(self.mic, DIC):
            modo = agentes.modo_de("AG-08")
            ev2 = agentes.Evaluacion.objects.filter(agente="AG-08").order_by("-id").first()
        self.ok(modo == "activa" and ev2.aprobada and ev2.umbrales["casos_minimos"] == 1,
                "Para el piloto, el contador baja el umbral con su fuente y vigencia (parámetro, no código), evalúa otra vez y activa AG-08 en Cumbres")

        # ───────────────────────────────────────────────────────────── 9 · Reapertura, v2 y nota de AG-08
        self.titulo("9 · Llega F-9001 (28/12): reapertura con dos firmas, cierre v2 y paquete v2 con la nota de AG-08")
        prop = self.entra("F-9001.xml", self.cfdi(STM, "F", "9001", "2026-12-28T10:00:00", "2000.00", "Refacciones para prensa"))
        msg = self.niega(self.valida, prop, DIC)
        aux.post(f"{M}/cierre/accion/", dict(accion="solicitar", motivo="Llegó F-9001 de STM fechada el 28/12", evidencia="CFDI F-9001 por 2,320.00",
                                             diferencia_esperada="Resultado −2,000.00; por pagar +2,320.00"), follow=True)
        with self.con(self.mic, DIC):
            sol = Reapertura.objects.get()
        con.post(f"{M}/cierre/accion/", dict(accion="autorizar", reapertura=sol.id), follow=True)
        r = fran.post(f"{M}/cierre/accion/", dict(accion="cofirmar", reapertura=sol.id), follow=True)
        self.ok(msg == "C03 · Diciembre 2026 está cerrado. Solicita reapertura." and sol.requiere_socio and "Cofirmada: diciembre 2026 queda reabierto" in plano(r),
                "F-9001 no entra a un mes cerrado (C03); como el paquete ya se publicó, reabrir lleva dos firmas: contador y francisco (DEC-40)")
        self.valida(prop, DIC)
        self.documentar_todo(con)
        L = self.lista()
        con.post(f"{M}/cierre/accion/", dict(accion="liberar", confirmacion=DIC, huella_vista=L.huella), follow=True)
        with self.con(self.mic, DIC):
            v2 = cierre.vigente(DIC)
            rq19()
            estados.emitir(DIC, estados.calcular(DIC, "B3").hash, "B3", motivo="Reapertura por F-9001 de STM")
            k2 = reportes.compras_pagos(DIC)
            (n2,) = agentes.correr("AG-08", DIC)
            self.muestra(n2)
            b2 = expediente.borrador_nota(DIC)
        r = con.get(f"{M}/expediente/")
        self.ok((v2.version, v2.cifras["resultado"], v2.cifras["por_pagar"]) == (2, "9650.00", "7080.00") and k2.totales["por_pagar"] == D("7080.00") and k2.cuadra
                and k2.version == "Cierre v2",
                "Cierre v2: resultado 9,650.00 y por pagar 7,080.00; los reportes dicen «Cierre v2» y siguen cuadrando con el mayor")
        self.ok(n2.clave == f"AG-08|{DIC}|v2" and (b2["origen"], b2["propuesta"]) == ("AG-08", n2.id) and "9,650.00" in b2["texto"]
                and "Borrador de AG-08 (modelo, verificado contra el cierre v2). Lo aprueba el contador." in plano(r)
                and f'name="nota_base" value="{n2.id}"' in r.content.decode(),
                "AG-08, ya activo, redacta sobre el cierre v2 (cifras verificadas en el servidor) y la pantalla del expediente ofrece su borrador")
        nota2 = b2["texto"] + " Llegó tarde la factura F-9001 de Suministros Técnicos Mitras; por eso este paquete sustituye al anterior."
        r = con.post(f"{M}/expediente/accion/", dict(accion="preparar", audiencia="Dueño", motivo="Reapertura por F-9001 de STM", nota_ejecutiva=nota2,
                                                     nota_base=n2.id), follow=True)
        with self.con(self.mic, DIC):
            p2 = Paquete.objects.get(version=2)
            sin_decidir = PropuestaIA.objects.get(pk=n2.id).decision is None
        self.ok("Borrador del paquete v2 listo" in plano(r) and p2.nota_origen["origen"] == "AG-08" and p2.nota_origen["editada"] and sin_decidir
                and "Partió del borrador de AG-08" in plano(r) and "con cambios del contador" in plano(r),
                "El contador edita el borrador y prepara el paquete v2: queda dicho que partió de AG-08 con cambios. Guardar no decide nada")
        con.post(f"{M}/expediente/accion/", dict(accion="aprobar", paquete=p2.id, huella_vista=p2.hash), follow=True)
        r = aux.post(f"{M}/expediente/accion/", dict(accion="entregar", paquete=p2.id, destinatario="Ing. Dueño de Cumbres", medio="portal",
                                                     referencia="Paquete de diciembre 2026 corregido"), follow=True)
        with self.con(self.mic, DIC):
            p1.refresh_from_db()
            p2.refresh_from_db()
            d = PropuestaIA.objects.get(pk=n2.id)
            decisiones = Bitacora.objects.filter(evento="IA_DECISION", detalle__propuesta=n2.id).count()
            escribio = Bitacora.objects.filter(usuario__startswith="AG").count() + Poliza.objects.filter(validado_por__startswith="AG").count()
            verif = [ok for _, ok in expediente.verificar(p2)] + [ok for _, ok in expediente.verificar(p1)]
        self.ok((d.decision, d.decidida_por) == ("aceptada", "contador") and decisiones == 1 and escribio == 0 and p2.aprobado_por == "contador",
                "Al aprobar, la decisión humana queda registrada en la propuesta de AG-08 (IA_DECISION). El agente no aprobó, no publicó y no escribió",
                d.decision_motivo)
        self.ok((p1.estado, p2.estado) == ("sustituido", "publicado") and all(verif) and len(verif) == 10,
                "El paquete v2 se publica en el portal y sustituye al v1, que se conserva comprobable con sus propias huellas")
        r = due.get(f"{M}/dueno/")
        t = plano(r)
        x = due.get(f"{M}/dueno/paquete/{p2.id}/ventas_compras.xlsx")
        y = due.get(f"{M}/dueno/paquete/{p1.id}/estados.pdf")
        self.ok("Diciembre 2026 · versión 2" in t and "Sustituido por una versión posterior" in t and "9,650.00" in t and "F-9001" in t
                and pesos(pie(hojas(x.content)["Compras y pagos"])[7]) == D("7080.00") and y.status_code == 200,
                "El dueño ve el v2 «Vigente» (9,650.00; por pagar 7,080.00) y el v1 marcado «Sustituido», que todavía puede descargar")
        fran.post("/despacho/ia/", dict(accion="apagar", motivo="Fin del piloto de la demostración"), follow=True)
        with self.con(self.mic, DIC):
            apagada = expediente.borrador_nota(DIC)["origen"]
            igual = Paquete.objects.get(pk=p2.pk).hash == p2.hash and all(ok for _, ok in expediente.verificar(p2))
        self.ok(not ia.encendida() and apagada == "plantilla" and igual and due.get(f"{M}/dueno/").status_code == 200,
                "Francisco apaga la IA: todo sigue funcionando — el borrador vuelve a ser el del sistema y el paquete publicado no cambia")

        # ───────────────────────────────────────────────────────────── 10 · GEN-VOL
        self.titulo("10 · GEN-VOL (Refacciones del Centro Norte, enero 2027): concentración y margen provisional")
        gv = gen_vol()
        with self.con(self.rcn, ENE):
            for grupo, rol in (("proveedores", "proveedor"), ("clientes", "cliente")):
                for rfc, nombre in gv[grupo].values():
                    terceros.alta_tercero(rfc=rfc, nombre=nombre, roles=(rol,))
        with self.con(self.rcn, ENE, "auxiliar", "aux_centro"):
            for grupo in ("ventas", "compras"):
                for folio, _, xml in gv[grupo]:
                    registrar_cfdi(f"{folio}.xml", xml, cubrir=False)
            for prop in Propuesta.objects.filter(estado="preparada").order_by("fecha", "id"):          # una decisión, una póliza: 250 veces
                contabilizar(prop.contenido, clave_idem=prop.clave_idem, huella_vista=prop.hash, rfc_ruta=RCN, periodo=ENE)
        nombre = {c: par[1] for c, par in gv["clientes"].items()}
        with self.con(self.rcn, ENE):
            n = Poliza.objects.count()
            cc = reportes.concentracion(ENE, "clientes")
            cinco = reportes.concentracion(ENE, "clientes", limite=5)
            vv = reportes.ventas_cobros(ENE)
            mg = reportes.margen(ENE)
            inventario = consultas.saldo("115-01-000")
            resultado = D(estados.calcular(ENE).contenido["resultados"]["mes"])
        self.imprimir(cinco)
        primeros = [(f["tercero"], f["parte"], f["importe"]) for f in cc.filas[:5]]
        self.ok(n == 250 and cc.totales["importe"] == D("3200000.00") and cc.cuadra and vv.cuadra and vv.totales["ventas"] == D("3200000.00"),
                "250 pólizas validadas una por una: ventas sin IVA 3,200,000.00 = mayor", f"por cobrar {fm(vv.totales['por_cobrar'])} = control")
        self.ok(primeros[:3] == [(nombre["C-07"], D("11.6"), D("370682.16")), (nombre["C-02"], D("9.4"), D("301439.01")), (nombre["C-01"], D("9.2"), D("295999.87"))],
                "GEN-VOL · Concentración: C-07 11.6 % (370,682.16), C-02 9.4 % (301,439.01), C-01 9.2 % (295,999.87) — las cifras del laboratorio")
        self.ok(primeros[3:] == [(nombre["C-04"], D("8.0"), D("256358.80")), (nombre["C-08"], D("7.7"), D("245899.11"))] and cc.avisos == []
                and len(cinco.filas) == 6 and cinco.filas[5]["tercero"].startswith("Resto ("),
                "…C-04 8.0 % y C-08 7.7 %. Nadie supera 30 %: sin aviso. El paquete lleva los cinco principales y el resto en un renglón")
        self.ok(any(a.startswith("Costo pendiente · margen provisional") for a in mg.avisos) and inventario == D("1182794.74") and resultado == D("2232794.74"),
                "Margen: hay inventario (1,182,794.74) y ventas sin costo registrado → «Costo pendiente · margen provisional» (resultado 2,232,794.74)")
        r = self.cliente(u["contador"]).get(f"{R}/reportes/ver/concentracion_clientes/")
        self.ok(all(x in plano(r) for x in ("370,682.16", "11.6 %", "301,439.01", "9.4 %", "295,999.87", "9.2 %", "✓ Cuadra")),
                "La pantalla de concentración de GEN-VOL muestra las mismas cifras y su contraste contra el mayor")

        # ───────────────────────────────────────────────────────────── 11 · Barreras
        self.titulo("11 · Aislamiento por empresa, barreras de la base y bitácoras")
        r = con.get(f"{S}/reportes/plantilla/cobranza_cliente/")
        with self.con(self.sno, DIC):
            ajenas = (PlantillaReporte.objects.count(), Paquete.objects.count())
        self.ok(r.status_code == 404 and ajenas == (0, 0), "DEC-19 · La plantilla y los paquetes de Cumbres no existen en Servicios Norte")
        fallas = [self.sql_dueno(self.mic, s) for s in (
            f"UPDATE @.paquete SET nota_origen = '{{\"origen\":\"contador\"}}' WHERE id = {p2.id}",
            f"UPDATE @.paquete SET contenido = '{{}}' WHERE id = {p1.id}",
            f"UPDATE @.entrega SET acuse_por = 'otro' WHERE id = {e_portal.id}",
            "TRUNCATE @.plantilla_reporte")]
        self.ok(all(fallas), "La base no deja cambiar de quién fue la nota de un paquete aprobado, su contenido, un acuse ya dado ni vaciar las plantillas",
                (fallas[0] or "")[:90])
        with self.con(self.mic, DIC):
            vm = bit.verificar()
            eventos = {e: Bitacora.objects.filter(evento=e).count() for e in ("REPORTE_PUBLICADO", "REPORTE_EXPORTADO", "PAQUETE_DESCARGADO",
                                                                             "PAQUETE_RECIBIDO", "IA_DECISION")}
        with self.con(self.rcn, ENE):
            vr = bit.verificar()
        w("      " + " · ".join(f"{e} {n}" for e, n in eventos.items()))
        self.ok(vm["ok"] and vr["ok"] and bit.verificar(bit.TABLA_DESPACHO)["ok"] and eventos["REPORTE_PUBLICADO"] == 2 and eventos["PAQUETE_RECIBIDO"] == 1,
                f"Bitácoras íntegras: Cumbres ({vm['total']} registros), Centro Norte ({vr['total']}) y la del despacho")
