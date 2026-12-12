"""make demo-f07 · Cierre, vista madre, reapertura y expediente (M13 · M15 · M19 · M31 · DEC-40 · RQ-40 · V-37), con datos sintéticos.

  1 Diciembre V4 (Mantenimiento Industrial Cumbres) y su lista de cierre: integridad, fiscal, seguimiento y aviso.
  2 El contador declara «sin activos» y documenta cada seguimiento con su nombre. El auxiliar no puede.
  3 Liberar pide escribir el periodo y la huella de lo que se vio: cierre v1 con 11,650.00 y 4,760.00. Después, C03.
  4 Informe D+1 determinista (sin IA): misma huella, no duplica. Recorrido del hallazgo. Vista madre del contador.
  5 Expediente: paquete del dueño v1 · Borrador → Aprobado → Publicado; «publicado» no es «recibido».
  6 Llega F-9001 (28/12): C03. El auxiliar solicita reapertura; con paquete publicado lleva dos firmas: contador y socio.
  7 Opción A: se valida en su fecha y se libera v2: 9,650.00 y 7,080.00, con tabla de diferencias. El v1 se conserva.
  8 El paquete v2 sustituye al v1 con historial y aviso a quien recibió la versión anterior.
  9 Opción B: F-9002 se registra en enero; la póliza queda rotulada «afectó periodo anterior» y diciembre, intacto.
 10 Barreras: permisos, aislamiento, base de datos y bitácora.
"""
import logging
from datetime import date
from decimal import Decimal as D

from django.test import override_settings

from despacho import bitacora as bit
from libro import cartera, cierre, clasificacion, estados, expediente, informe, periodos
from libro.cierre import ErrorCierre
from libro.contabilidad import Rechazo, contabilizar, fm
from libro.escenario_v4 import YO, diciembre_v4
from libro.expediente import ErrorExpediente
from libro.informe import ErrorInforme
from libro.ingesta import registrar_cfdi
from libro.models import Bitacora, Cierre, Entrega, Hallazgo, InformeDiario, Paquete, Periodo, Poliza, Propuesta, Reapertura
from libro.periodos import ErrorPeriodo
from libro.sintetico import concepto, uuid_sintetico, xml_cfdi

from .demo_f02 import CLAVE
from .demo_f03a import plano
from .demo_f06 import DIC, ENE, MIC, Command as F06

HOY = "2027-01-15"                                 # fecha operativa de la demostración: diciembre ya terminó
M, MJ = f"/e/{MIC}/{DIC}", f"/e/{MIC}/{ENE}"
GASTO = "601-03-000"
STM, FLI = ("STM120303CC3", "SUMINISTROS TECNICOS MITRAS"), ("FLI140505EE5", "FERRETERIA LINCOLN")
ERRORES = (ErrorCierre, ErrorInforme, ErrorExpediente, ErrorPeriodo, Rechazo)


class Command(F06):
    help = "Demostración de F07: lista de cierre, liberación, informe D+1, vista madre, reapertura con dos firmas y paquete del dueño."

    def handle(self, *a, **o):
        logging.getLogger("django.request").setLevel(logging.ERROR)      # los 403/404 son parte de la demostración
        self.resultados = []
        with override_settings(FECHA_OPERATIVA=HOY):
            self.recorrido()
        total, buenos = len(self.resultados), sum(self.resultados)
        self.stdout.write("\n" + "─" * 72)
        estilo = self.style.SUCCESS if total == buenos else self.style.ERROR
        self.stdout.write(estilo(f"F07 · {buenos} de {total} comprobaciones correctas"))
        self.stdout.write("\nNada se envía solo: el paquete y los avisos se registran cuando una persona los entregó. La nota ejecutiva la escribe el contador.")
        self.stdout.write("\nPara verlo en el navegador (la demostración ocurre el 15/01/2027, por eso se fija la fecha operativa):")
        self.stdout.write(f"  DESPACHO_HOY={HOY} make run → http://127.0.0.1:8000{M}/cierre/   (contraseña de todos: {CLAVE})")
        self.stdout.write("  1 contador · Cumbres, diciembre: «Cerrada v2». Abajo, el historial con el v1 conservado y la tabla de diferencias (11,650.00 → 9,650.00).")
        self.stdout.write("    Pulsa «Solicitar reapertura»: como el paquete ya se publicó, pedirá las dos firmas. Entra como francisco para cofirmar.")
        self.stdout.write(f"  2 contador · http://127.0.0.1:8000{M}/expediente/ : paquete v2 «Publicado»; en el historial, el v1 «Sustituido» con su aviso.")
        self.stdout.write(f"  3 contador · http://127.0.0.1:8000{MJ}/madre/ : vista madre — cobertura por fuente, hallazgos e informe D+1. Cambia a «Mes».")
        self.stdout.write(f"  4 contador · http://127.0.0.1:8000{MJ}/hallazgos/ : confirma, descarta con motivo o verifica; «Verificar» se detiene si la regla aún lo observa.")
        self.stdout.write(f"  5 contador · http://127.0.0.1:8000{MJ}/polizas/ : la póliza de F-9002 trae el rótulo «Afectó periodo anterior · 2026-12».")
        self.stdout.write(f"  6 aux_cumbres · http://127.0.0.1:8000{M}/cierre/ : ve la lista y puede solicitar reapertura; no libera ni documenta.")
        self.stdout.write("  La tarea diaria del informe: python manage.py informe_d1   (la programación a las 06:00 es del despliegue)")
        if total != buenos:
            raise SystemExit(1)

    # ───────────────────────────────────────────────────────────────── utilidades
    def niega(self, fn, *a, **k):
        try:
            fn(*a, **k)
        except ERRORES as e:
            return f"{e.codigo} · {e.mensaje}"
        return None

    def aux(self, periodo=DIC):
        return self.con(self.mic, periodo, "auxiliar", "aux_cumbres")

    def lista(self):
        with self.con(self.mic, DIC):
            return cierre.lista(DIC)

    def documentar_todo(self, c):
        """El contador documenta cada seguimiento desde la pantalla, uno por uno."""
        n = 0
        for x in self.lista().por_documentar:
            r = c.post(f"{M}/cierre/accion/", dict(accion="documentar", clave=x.clave, nota=f"Revisado con el cliente el 14/01/2027: {x.control}"), follow=True)
            n += "Seguimiento documentado" in plano(r)
        return n

    def cfdi(self, emisor, serie, folio, fecha, importe, descripcion):
        return xml_cfdi(uuid=uuid_sintetico(f"F07/{serie}-{folio}"), emisor=emisor, receptor=YO, fecha=fecha, serie=serie, folio=folio,
                        conceptos=[concepto(descripcion, importe)])

    def entra(self, nombre, xml):
        """El auxiliar registra el comprobante y clasifica su concepto: queda una propuesta lista para validar."""
        with self.aux(ENE):
            prop = registrar_cfdi(nombre, xml).propuesta
            return clasificacion.corregir(prop, 0, GASTO, "factura").propuesta

    def valida(self, prop, periodo, rol="auxiliar"):
        with (self.aux(periodo) if rol == "auxiliar" else self.con(self.mic, periodo)):
            prop = Propuesta.objects.get(pk=prop.pk)
            return contabilizar(prop.contenido, clave_idem=prop.clave_idem, huella_vista=prop.hash, rfc_ruta=MIC, periodo=periodo)

    def imprimir_lista(self, L):
        for c in L.controles:
            marca = {"ok": "✓", "integridad": "✗", "fiscal": "§", "seguimiento": "•", "aviso": "i"}[c.efectiva]
            doc = "  [documentado]" if c.documentado else ""
            self.stdout.write(f"      {marca} {c.nombre_categoria:<22}{c.control:<30}{c.resultado[:92]}{doc}")

    # ════════════════════════════════════════════════════════════════════════════
    def recorrido(self):
        u = self.escenario()
        con, aux, fran = self.cliente(u["contador"]), self.cliente(u["aux_cumbres"]), self.cliente(u["francisco"])
        w = self.stdout.write

        def rq19():
            malas = [x for x in cartera.verificar_control() if not x["coincide"]]
            assert not malas, malas

        # ───────────────────────────────────────────────────────────── 1 · Lista de cierre
        self.titulo("1 · Diciembre V4 (Mantenimiento Industrial Cumbres) y su lista de cierre")
        diciembre_v4(self.mic, u["contador"], u["aux_cumbres"], tras_validar=rq19)
        L = self.lista()
        self.imprimir_lista(L)
        por = {c.clave: c for c in L.controles}
        self.ok(por["balanza"].resultado == "Cuadra: cargos = abonos = 179,077.04 en 30 póliza(s); saldos finales 134,180.00."
                and "por cobrar 17,200.00, por pagar 4,760.00" in por["cartera"].resultado and por["layout"].categoria == "ok",
                "Integridad en verde: balanza 179,077.04 = 179,077.04, cartera = mayor (17,200.00 / 4,760.00) y aplicación = layout")
        self.ok([c.clave for c in L.bloqueos] == ["activos"], "Un bloqueo de integridad: activos fijos sin ficha ni declaración (HZ-19)",
                por["activos"].resultado)
        self.ok({c.clave for c in L.fiscales} == {"rep", "perfil"} and L.fiscal == "preliminar",
                "Dos pendientes fiscales (REP de A-102 y A-103; perfil preliminar): no impiden cerrar; lo fiscal queda «preliminar»")
        self.ok("CH-0012 4,640.00" in por["banco|102-01-001|transito"].resultado and "1,500.00" in por["por_identificar"].resultado
                and por["cobertura|emitido|sin_datos"].categoria == "seguimiento",
                "Seguimientos: cheque CH-0012 en tránsito 4,640.00, depósito por identificar 1,500.00 y días sin metadatos del SAT («Sin datos» ≠ cero)")
        self.ok(sorted(c.clave.split("|")[0] for c in L.controles if c.categoria == "aviso") == ["concentracion", "concentracion", "estados"],
                "Avisos: Talleres Escobedo concentra 67.4 % de lo por cobrar; Grupo Acerero, 32.6 %; estados sin emitir")
        r = con.get(f"{M}/cierre/")
        self.ok(r.status_code == 200 and "En preparación" in plano(r) and "No se puede liberar todavía" in plano(r) and 'id="f_liberar"' not in r.content.decode(),
                "La pantalla dice «En preparación» y no ofrece liberar")
        with self.con(self.mic, DIC):
            msg = self.niega(cierre.liberar, DIC, DIC, L.huella)
            nada = (Cierre.objects.count(), Periodo.objects.get(anio_mes=DIC).estado)
        self.ok(msg and msg.startswith("CIE-1 ·") and nada == (0, "abierto"), "Liberar así se rechaza y no escribe nada", (msg or "")[:110])

        # ───────────────────────────────────────────────────────────── 2 · Declarar y documentar
        self.titulo("2 · El contador declara «sin activos» y documenta cada seguimiento")
        r = con.post(f"{M}/activos/accion/", dict(accion="declarar", clase="sin_activos"), follow=True)
        self.ok("Declaración registrada desde diciembre 2026" in plano(r) and not self.lista().bloqueos,
                "Con la declaración del contador el bloqueo desaparece: 0 bloqueos de integridad")
        pendientes = len(self.lista().por_documentar)
        huella = self.lista().huella
        with self.con(self.mic, DIC):
            msg = self.niega(cierre.liberar, DIC, DIC, huella)
        self.ok(msg and msg.startswith("CIE-2 ·"), f"Con {pendientes} seguimientos sin documentar tampoco se libera", (msg or "")[:120])
        r = aux.post(f"{M}/cierre/accion/", dict(accion="documentar", clave="por_identificar", nota="El cliente lo identifica en enero"), follow=True)
        self.ok("CIE-PERMISO ·" in plano(r), "El auxiliar no documenta: «Los seguimientos del cierre los documenta el contador»")
        hechos = self.documentar_todo(con)
        L = self.lista()
        self.ok(hechos == pendientes and L.liberable and L.estado == "Conciliada" and all(c.documentacion.documentado_por == "contador"
                                                                                           for c in L.controles if c.efectiva == "seguimiento"),
                f"El contador documenta los {hechos}, uno por uno: cada nota queda con su nombre → «Conciliada»")

        # ───────────────────────────────────────────────────────────── 3 · Liberar
        self.titulo("3 · Liberar: escribir el periodo, la huella de lo que se vio y la balanza congelada")
        r = con.get(f"{M}/cierre/")
        self.ok("Qué se va a congelar" in plano(r) and L.huella in r.content.decode() and "11,650.00" in plano(r),
                "La pantalla muestra qué se congela (balanza, cifras, seguimientos) antes de pedir la confirmación")
        r = con.post(f"{M}/cierre/accion/", dict(accion="liberar", confirmacion="si", huella_vista=L.huella), follow=True)
        self.ok("CIE-CONFIRMA ·" in plano(r), "Un «sí» no basta: hay que escribir 2026-12")
        r = aux.post(f"{M}/cierre/accion/", dict(accion="liberar", confirmacion=DIC, huella_vista=L.huella), follow=True)
        self.ok("CIE-PERMISO ·" in plano(r), "El auxiliar no libera")
        r = con.post(f"{M}/cierre/accion/", dict(accion="liberar", confirmacion=DIC, huella_vista=L.huella), follow=True)
        with self.con(self.mic, DIC):
            v1 = Cierre.objects.get()
            estado = Periodo.objects.get(anio_mes=DIC).estado
            integro = cierre.integro(v1)
        self.ok("Diciembre 2026 cerrado · cierre v1" in plano(r) and (v1.version, v1.cerrado_por, v1.fiscal, estado) == (1, "contador", "preliminar", "cerrado"),
                "Cierre v1 liberado por el contador; lo fiscal «preliminar»", f"balanza {v1.hash_balanza[:16]}…")
        self.ok((v1.cifras["resultado"], v1.cifras["por_pagar"], v1.cifras["por_cobrar"], v1.cifras["movimientos"], v1.cifras["polizas"])
                == ("11650.00", "4760.00", "17200.00", "179077.04", 30) and integro,
                "Cifras congeladas: resultado 11,650.00 · por pagar 4,760.00 · por cobrar 17,200.00 · 30 pólizas; la balanza congelada es la del libro")
        r = con.post(f"{M}/cierre/accion/", dict(accion="liberar", confirmacion=DIC, huella_vista=L.huella), follow=True)
        with self.con(self.mic, DIC):
            uno = Cierre.objects.count()
            msg = self.niega(periodos.reabrir_periodo, DIC, "Corrección rápida")
        self.ok("CIE-ESTADO ·" in plano(r) and uno == 1, "Repetir el clic no crea otro cierre")
        self.ok(msg and msg.startswith("PER-CIERRE ·"), "Un periodo con cierre liberado no se reabre de un golpe: pasa por su solicitud", (msg or "")[:100])

        # ───────────────────────────────────────────────────────────── 4 · Informe D+1, hallazgos y vista madre
        self.titulo("4 · Informe D+1 determinista, recorrido del hallazgo y vista madre")
        r = aux.post(f"{MJ}/madre/accion/", follow=True)
        self.ok("HAL-PERMISO ·" in plano(r), "El informe lo genera el contador (o la tarea de las 06:00 con su usuario)")
        r = con.post(f"{MJ}/madre/accion/", follow=True)
        with self.con(self.mic, ENE):
            inf = InformeDiario.objects.get()
            hs = [(h["clave"], h["severidad"], h["expuesto"]) for h in inf.contenido["hallazgos"]]
        for h in inf.contenido["hallazgos"]:
            w(f"      {h['severidad']:<6}{h['titulo'][:84]:<86}{fm(h['expuesto']) if h['expuesto'] else 'sin cifra':>10}")
        self.ok("Informe D+1 del 15/01/2027 generado (v1): 4 hallazgo(s) sin cerrar, 2 alto(s)." in plano(r)
                and hs == [("COB|emitido|2025-01-01", "alta", None), ("COB|recibido|2025-01-01", "alta", None), ("REP|A-102", "media", "5800.00"),
                           ("REP|A-103", "media", "3480.00")],
                "Reglas fijas, sin IA: 2 altos (sin metadatos del SAT) y 2 medios (REP vencidos por 9,280.00)", f"huella {inf.hash[:16]}…")
        r = con.post(f"{MJ}/madre/accion/", follow=True)
        with self.con(self.mic, ENE):
            cuenta = (InformeDiario.objects.count(), Hallazgo.objects.count(), informe.calcular()[1] == inf.hash)
        self.ok("ya estaba generado con estas mismas entradas (v1)" in plano(r) and cuenta == (1, 4, True),
                "Repetirlo con las mismas entradas da la misma huella: 1 informe, 4 hallazgos, nada duplicado")
        with self.con(self.mic, ENE):
            h = Hallazgo.objects.get(clave="REP|A-102")
        r1 = con.post(f"{MJ}/hallazgos/{h.id}/accion/", dict(accion="confirmar", asignado_a="aux_cumbres"), follow=True)
        r2 = aux.post(f"{MJ}/hallazgos/{h.id}/accion/", dict(accion="resolver", motivo="Se pidió el REP a Envases Plásticos por correo"), follow=True)
        r3 = con.post(f"{MJ}/hallazgos/{h.id}/accion/", dict(accion="verificar"), follow=True)
        self.ok("Hallazgo confirmado." in plano(r1) and "Marcado resuelto" in plano(r2) and "HAL-4 ·" in plano(r3),
                "Abierto → Confirmado (contador) → Resuelto (auxiliar); «Verificar» se detiene: la regla aún lo observa (HAL-4)")
        r4 = con.post(f"{MJ}/hallazgos/{h.id}/accion/", dict(accion="devolver", motivo="El REP todavía no llega"), follow=True)
        with self.con(self.mic, ENE):
            otro = Hallazgo.objects.get(clave="COB|recibido|2025-01-01")
        r5 = con.post(f"{MJ}/hallazgos/{otro.id}/accion/", dict(accion="descartar", motivo="La empresa no recibía CFDI antes de noviembre de 2026"), follow=True)
        with self.con(self.mic, ENE):
            pasos = [(p.de, p.a, p.por) for p in h.pasos.order_by("id")]
            vivos = len(informe.hallazgos("vivos"))
            v2inf, nuevo = informe.generar()
        self.ok("Devuelto" in plano(r4) and "descartado con motivo" in plano(r5) and vivos == 3
                and pasos == [("abierto", "confirmado", "contador"), ("confirmado", "resuelto", "aux_cumbres"), ("resuelto", "confirmado", "contador")],
                "Devuelto con motivo; otro, descartado con motivo (no se borra): cada paso queda con quién y por qué")
        self.ok(nuevo and v2inf.version == 2 and v2inf.hash != inf.hash, "Cambiaron las entradas (estados de los hallazgos): nace el informe v2; el v1 se conserva")
        with override_settings(FECHA_OPERATIVA="2026-12-31"):
            r = con.get(f"{M}/madre/?rango=mes")
        self.ok('<b id="t_validadas">28</b>' in r.content.decode() and '<b id="t_bancos">18/18</b>' in r.content.decode(),
                "Vista madre de diciembre (vista el 31/12): 28 pólizas validadas por el auxiliar y 18 de 18 renglones bancarios identificados")
        r = con.get(f"{MJ}/madre/")
        self.ok("Cobertura por fuente" in plano(r) and "Sin datos" in plano(r) and "El último estado llega al 31/12/2026" in plano(r)
                and '<b id="t_bancos">Sin datos</b>' in r.content.decode(),
                "Vista madre del 15/01: cobertura por fuente — CFDI «Sin datos», bancos hasta el 31/12; lo que falta se ve, no se muestra como cero")

        # ───────────────────────────────────────────────────────────── 5 · Paquete del dueño
        self.titulo("5 · Expediente: paquete del dueño v1")
        with self.con(self.mic, DIC):
            falta = [c for c, _ in expediente.requisitos(DIC)]
            e1, _ = estados.emitir(DIC, estados.calcular(DIC, "B3").hash, "B3")
        self.ok(falta == ["EXP-2"] and e1.version == 1, "El paquete sale del periodo cerrado y de la emisión congelada: primero el contador emite los estados (v1)")
        r = con.post(f"{M}/expediente/accion/", dict(accion="preparar", audiencia="Dueño", nota_ejecutiva="Diciembre cierra con utilidad de 11,650.00. "
                     "Queda un depósito de 1,500.00 por identificar y el cheque CH-0012 en tránsito."), follow=True)
        with self.con(self.mic, DIC):
            p1 = Paquete.objects.get()
        self.ok("Borrador del paquete v1 listo" in plano(r) and p1.contenido["kpis"] == dict(ventas="29500.00", resultado="11650.00", efectivo="72354.00",
                                                                                              por_cobrar="17200.00"),
                "Cuatro cifras: ventas 29,500.00 · resultado 11,650.00 · efectivo 72,354.00 · por cobrar 17,200.00")
        for m in p1.manifiesto:
            w(f"      {m['documento']:<38}{m['version']:<5}{m['aprobo'] or '—':<10}{m['formato']:<20}{m['hash'][:16]}…")
        r = con.post(f"{M}/expediente/accion/", dict(accion="aprobar", paquete=p1.id, huella_vista=p1.hash), follow=True)
        self.ok("Paquete v1 aprobado: su contenido quedó congelado. Aún no se ha entregado a nadie." in plano(r), "Aprobado por el contador: congelado, todavía en el despacho")
        r = aux.post(f"{M}/expediente/accion/", dict(accion="entregar", paquete=p1.id, destinatario="Ing. Dueño de Cumbres", medio="correo",
                                                     referencia="Paquete de diciembre 2026"), follow=True)
        aux.post(f"{M}/expediente/accion/", dict(accion="entregar", paquete=p1.id, destinatario="Banco acreedor", medio="impreso"), follow=True)
        with self.con(self.mic, DIC):
            p1.refresh_from_db()
            e_dueno, e_banco = Entrega.objects.order_by("id")
            verif = [ok for _, ok in expediente.verificar(p1)]
        self.ok("publicado, todavía sin acuse de recibo" in plano(r) and p1.estado == "publicado" and (e_dueno.recibida_en, e_banco.recibida_en) == (None, None),
                "El auxiliar registra dos entregas (dueño por correo, banco impreso): «Publicado», y ninguna «recibida» todavía")
        r = aux.post(f"{M}/expediente/accion/", dict(accion="acusar", entrega=e_dueno.id, acuse="Respondió el correo el 14/01/2027"), follow=True)
        with self.con(self.mic, DIC):
            recibidas = [bool(x.recibida_en) for x in Entrega.objects.order_by("id")]
        self.ok("registrado: recibido" in plano(r) and recibidas == [True, False], "El dueño acusa recibo: «Recibido»; el banco sigue «publicado, sin acuse»")
        self.ok(verif == [True] * 4, "RQ-38 · Las huellas comprueban que el paquete es el aprobado, sus estados la emisión congelada y su balanza la del cierre")
        r = con.get(f"{M}/expediente/paquete/{p1.id}/")
        self.ok("Paquete del dueño" in plano(r) and "Talleres Escobedo" in plano(r) and "Lista de cierre" not in plano(r) and "Hallazgo" not in plano(r),
                "Lo que viaja: cifras, estados, nota, concentración y pendientes del cliente. La auditoría interna no viaja")

        # ───────────────────────────────────────────────────────────── 6 · Documento tardío y reapertura con dos firmas
        self.titulo("6 · Llega F-9001 de STM (28/12 · 2,000.00 + 320.00): C03, solicitud y dos firmas")
        prop = self.entra("F-9001.xml", self.cfdi(STM, "F", "9001", "2026-12-28T10:00:00", "2000.00", "Refacciones para prensa"))
        msg = self.niega(self.valida, prop, DIC)
        self.ok(msg == "C03 · Diciembre 2026 está cerrado. Solicita reapertura.", "El comprobante entra, pero su póliza no: " + (msg or ""))
        r = con.get(f"{M}/cierre/")
        self.ok("Documentos que llegaron después del cierre" in plano(r) or 'id="t_tardios"' in r.content.decode(),
                "La pantalla de cierre lo lista como documento que llegó después, con los dos caminos (reabrir o registrar en el periodo abierto)")
        r = aux.post(f"{M}/cierre/accion/", dict(accion="solicitar", motivo="Llegó F-9001 de STM fechada el 28/12", evidencia="CFDI F-9001 por 2,320.00",
                                                 diferencia_esperada="Resultado −2,000.00; por pagar +2,320.00"), follow=True)
        with self.con(self.mic, DIC):
            sol = Reapertura.objects.get()
        self.ok("lleva la firma del contador y la del socio" in plano(r) and sol.requiere_socio and sol.solicitada_por == "aux_cumbres"
                and {x["clase"] for x in sol.efectos} == {"paquete_publicado"},
                "El auxiliar solicita con evidencia y diferencia esperada; el sistema encuentra el efecto externo (paquete publicado) → dos firmas")
        r = con.post(f"{M}/cierre/accion/", dict(accion="autorizar", reapertura=sol.id), follow=True)
        with self.con(self.mic, DIC):
            estado = Periodo.objects.get(anio_mes=DIC).estado
        self.ok("Falta la firma del socio: el periodo sigue cerrado" in plano(r) and estado == "cerrado", "El contador autoriza: el periodo sigue cerrado hasta la segunda firma")
        r = con.post(f"{M}/cierre/accion/", dict(accion="cofirmar", reapertura=sol.id), follow=True)
        self.ok("CIE-PERMISO ·" in plano(r), "El contador no puede poner la segunda firma: es del socio, y de otra persona (DEC-40)")
        falla = self.sql_dueno(self.mic, f"UPDATE @.reapertura SET estado = 'reabierta' WHERE id = {sol.id}")
        self.ok(falla is not None and "falta la firma del socio" in falla, "Tampoco por fuera del sistema: la base rechaza «reabierta» sin la cofirma", (falla or "")[:90])
        r = fran.post(f"{M}/cierre/accion/", dict(accion="cofirmar", reapertura=sol.id), follow=True)
        with self.con(self.mic, DIC):
            sol.refresh_from_db()
            v1.refresh_from_db()
            estado = Periodo.objects.get(anio_mes=DIC).estado
            quien = Bitacora.objects.filter(evento="PERIODO_REABIERTO").first()
        self.ok("Cofirmada: diciembre 2026 queda reabierto" in plano(r) and (sol.autorizada_por, sol.cofirmada_por, estado) == ("contador", "francisco", "abierto")
                and (quien.usuario, quien.rol) == ("francisco", "socio"),
                "El socio cofirma: diciembre queda reabierto. Firmas: contador y francisco")
        self.ok((v1.estado, v1.cifras["resultado"]) == ("reabierto", "11650.00") and "El cierre v1 se conserva" in plano(r),
                "El cierre v1 no se toca: queda «reabierto», con sus 11,650.00 y su balanza congelada")

        # ───────────────────────────────────────────────────────────── 7 · Opción A: v2
        self.titulo("7 · Opción A: F-9001 en su fecha y cierre v2 con tabla de diferencias")
        res = self.valida(prop, DIC)
        with self.con(self.mic, DIC):
            pol = Poliza.objects.get(pk=res.poliza_id)
            rq19()
        self.ok((pol.fecha_economica, pol.periodo) == (date(2026, 12, 28), DIC), f"F-9001 se valida en diciembre con su fecha: {pol.folio} del 28/12/2026")
        L = self.lista()
        emision = next(c for c in L.controles if c.clave == "estados|emision")
        self.ok(emision.efectiva == "seguimiento" and emision.por_documentar and not L.liberable,
                "La lista lo nota: «la emisión v1 ya no coincide con el libro» es un seguimiento nuevo sin documentar")
        self.documentar_todo(con)
        L = self.lista()
        r = con.post(f"{M}/cierre/accion/", dict(accion="liberar", confirmacion=DIC, huella_vista=L.huella), follow=True)
        with self.con(self.mic, DIC):
            v2 = cierre.vigente(DIC)
            v1.refresh_from_db()
            sol.refresh_from_db()
            rq19()
        for d in v2.diferencias:
            w(f"      {d['concepto'][:52]:<54}{fm(d['antes']):>13}{fm(d['ahora']):>13}{fm(d['diferencia']):>12}")
        difs = {d["concepto"]: (d["antes"], d["ahora"], d["diferencia"]) for d in v2.diferencias}
        self.ok("cierre v2" in plano(r) and (v2.version, v2.cifras["resultado"], v2.cifras["por_pagar"], v2.cifras["polizas"]) == (2, "9650.00", "7080.00", 31),
                "Cierre v2: resultado 9,650.00 · por pagar 7,080.00 · 31 pólizas")
        self.ok(difs["Resultado del mes"] == ("11650.00", "9650.00", "-2000.00") and difs["Cuentas por pagar"] == ("4760.00", "7080.00", "2320.00"),
                "Tabla de diferencias v1 → v2: resultado −2,000.00; por pagar +2,320.00; y las tres cuentas que se movieron")
        self.ok((v1.estado, v1.cifras["resultado"], v1.cifras["por_pagar"], v2.sustituye_id, sol.estado) == ("sustituido", "11650.00", "4760.00", v1.id, "cerrada")
                and v1.hash_balanza != v2.hash_balanza,
                "El v1 se conserva completo («sustituido»): 11,650.00 y 4,760.00, con su propia balanza congelada")
        r = con.get(f"{M}/cierre/")
        self.ok("Cerrada v2" in plano(r) and 'id="t_historial"' in r.content.decode() and "11,650.00" in plano(r) and "9,650.00" in plano(r),
                "La pantalla compara v1 con v2: historial y diferencias a la vista")

        # ───────────────────────────────────────────────────────────── 8 · Paquete v2
        self.titulo("8 · El paquete v2 sustituye al v1, con historial y aviso")
        with self.con(self.mic, DIC):
            falta = [c for c, _ in expediente.requisitos(DIC)]
            e2, _ = estados.emitir(DIC, estados.calcular(DIC, "B3").hash, "B3", motivo="Reapertura por F-9001 de STM")
            msg = self.niega(expediente.preparar, DIC, "Dueño", "Diciembre corregido.")
        self.ok(falta == ["EXP-2"] and e2.version == 2 and e2.contenido["resultados"]["mes"] == "9650.00",
                "La emisión v1 ya no corresponde al cierre v2: los estados se emiten de nuevo (v2, con motivo)")
        self.ok(msg and msg.startswith("EXP-MOTIVO ·"), "El paquete que sustituye a uno publicado pide motivo", (msg or "")[:90])
        r = con.post(f"{M}/expediente/accion/", dict(accion="preparar", audiencia="Dueño", motivo="Reapertura por F-9001 de STM",
                                                     nota_ejecutiva="Diciembre corregido: llegó F-9001 y la utilidad es de 9,650.00."), follow=True)
        with self.con(self.mic, DIC):
            p2 = Paquete.objects.get(version=2)
        con.post(f"{M}/expediente/accion/", dict(accion="aprobar", paquete=p2.id, huella_vista=p2.hash), follow=True)
        pd = {d["concepto"]: (d["antes"], d["ahora"]) for d in p2.diferencias}
        self.ok(pd["Resultado"] == ("11650.00", "9650.00") and pd["Compras y pagos · por pagar"] == ("4760.00", "7080.00") and p2.sustituye_id == p1.id,
                "Paquete v2 con su tabla de diferencias contra el v1: resultado 11,650.00 → 9,650.00; por pagar 4,760.00 → 7,080.00")
        r = aux.post(f"{M}/expediente/accion/", dict(accion="entregar", paquete=p2.id, destinatario="Ing. Dueño de Cumbres", medio="correo",
                                                     referencia="Paquete de diciembre 2026 · versión 2"), follow=True)
        with self.con(self.mic, DIC):
            p1.refresh_from_db()
            pend = expediente.avisos_pendientes(DIC)
            e_dueno.refresh_from_db()
        self.ok(p1.estado == "sustituido" and p1.contenido["kpis"]["resultado"] == "11650.00" and e_dueno.aviso_referencia == "Recibió la versión v2 (correo)",
                "Entregado el v2 al dueño: el v1 queda «Sustituido» (se conserva) y esa entrega es su aviso")
        self.ok([x.destinatario for x in pend] == ["Banco acreedor"] and "Aviso pendiente" in plano(r),
                "El banco recibió el v1 y nadie le ha avisado: la pantalla lo dice")
        r = aux.post(f"{M}/expediente/accion/", dict(accion="avisar", entrega=pend[0].id, referencia="Llamada del 15/01/2027 a las 10:15"), follow=True)
        with self.con(self.mic, DIC):
            sin_aviso = expediente.avisos_pendientes(DIC)
            versiones = [(x.version, x.estado) for x in expediente.paquetes(DIC)]
        self.ok("Aviso de sustitución a Banco acreedor registrado" in plano(r) and sin_aviso == [] and versiones == [(2, "publicado"), (1, "sustituido")],
                "Aviso registrado con su constancia. Historial: v2 «Publicado», v1 «Sustituido»")

        # ───────────────────────────────────────────────────────────── 9 · Opción B
        self.titulo("9 · Opción B: F-9002 (30/12 · 500.00 + 80.00) se registra en enero y diciembre queda intacto")
        prop2 = self.entra("F-9002.xml", self.cfdi(FLI, "F", "9002", "2026-12-30T12:00:00", "500.00", "Tornillería"))
        msg = self.niega(self.valida, prop2, DIC)
        self.ok(msg == "C03 · Diciembre 2026 está cerrado. Solicita reapertura.", "Otra factura tardía: " + (msg or ""))
        r = aux.post(f"{M}/cierre/accion/", dict(accion="tardio", documento=prop2.documento_id, fecha="2027-01-15", motivo="Importe menor"), follow=True)
        self.ok("CIE-PERMISO ·" in plano(r), "Registrarla en el periodo abierto lo decide el contador, no el auxiliar")
        r = con.post(f"{M}/cierre/accion/", dict(accion="tardio", documento=prop2.documento_id, fecha="2027-01-15",
                                                 motivo="Importe menor (580.00): no amerita reabrir diciembre otra vez"), follow=True)
        with self.con(self.mic, ENE):
            nueva = Propuesta.objects.exclude(estado="obsoleta").get(documento_id=prop2.documento_id)
        self.ok("se registrará el 15/01/2027 con el rótulo «afectó periodo anterior»" in plano(r)
                and (nueva.fecha, nueva.contenido["afecta_periodo"]["periodo"]) == (date(2027, 1, 15), DIC),
                "La decisión queda con su motivo; la propuesta se prepara de nuevo con fecha 15/01/2027 y el rótulo")
        msg = self.niega(self.valida, nueva, ENE)
        self.ok(msg and msg.startswith("C12 ·"), "El auxiliar no la valida: " + (msg or "")[:95])
        res2 = self.valida(nueva, ENE, rol="contador")
        with self.con(self.mic, ENE):
            pol2 = Poliza.objects.get(pk=res2.poliza_id)
            rotulo = (pol2.periodo, pol2.periodo_anterior.periodo, pol2.periodo_anterior.motivo)
            Ld = cierre.lista(DIC)
            cxp = [sum((f.saldo for f in cartera.filas("CXP", corte)), D("0")) for corte in (date(2026, 12, 31), date(2027, 1, 31))]
            rq19()
        self.ok(rotulo == (ENE, DIC, "Importe menor (580.00): no amerita reabrir diciembre otra vez"),
                f"La valida el contador: {pol2.folio} en enero, rotulada «afectó periodo anterior · 2026-12»")
        self.ok((Ld.estado, Ld.integro, Ld.cifras["resultado"], Ld.cifras["por_pagar"]) == ("Cerrada v2", True, "9650.00", "7080.00")
                and cxp == [D("7080.00"), D("7660.00")],
                "Diciembre intacto: sigue «Cerrada v2» con 9,650.00 y 7,080.00; los 580.00 aparecen en enero (por pagar 7,660.00)")
        r = con.get(f"{MJ}/polizas/{pol2.id}/")
        self.ok("Afectó periodo anterior · 2026-12" in plano(r), "La póliza muestra su rótulo y el motivo")
        aviso = [c for c in Ld.controles if c.clave.startswith("posterior|")]
        self.ok(len(aviso) == 1 and aviso[0].categoria == "aviso" and "Este periodo queda intacto" in aviso[0].resultado,
                "Y en diciembre queda un aviso: una póliza de enero le corresponde", aviso[0].resultado[:100] if aviso else "")

        # ───────────────────────────────────────────────────────────── 10 · Barreras
        self.titulo("10 · Barreras: permisos, aislamiento, base de datos y bitácora")
        aux_norte = self.cliente(u["aux_norte"])
        self.ok(aux_norte.get(f"{M}/cierre/").status_code in (403, 404) and aux_norte.get(f"{M}/expediente/").status_code in (403, 404)
                and aux_norte.get(f"{M}/madre/").status_code in (403, 404),
                "El auxiliar de otra empresa no entra al cierre, al expediente ni a la vista madre de Cumbres")
        with self.con(self.sno, DIC):
            ajeno = (Cierre.objects.count(), Paquete.objects.count(), Hallazgo.objects.count(), Periodo.objects.get(anio_mes=DIC).estado)
        self.ok(ajeno == (0, 0, 0, "abierto"), "En Servicios Norte no existe nada de esto: cada RFC, su esquema")
        fallas = [self.sql_dueno(self.mic, sql) for sql in (
            f"UPDATE @.cierre SET cifras = '{{}}'::jsonb WHERE id = {v1.id}", f"DELETE FROM @.cierre WHERE id = {v1.id}",
            f"UPDATE @.paquete SET nota_ejecutiva = 'otra' WHERE id = {p1.id}", "DELETE FROM @.entrega",
            "UPDATE @.hallazgo SET estado = 'verificado' WHERE clave = 'REP|A-103'", "UPDATE @.poliza_periodo_anterior SET motivo = 'otro'",
            "DELETE FROM @.pendiente_cierre", "UPDATE @.informe_diario SET hash = repeat('0', 64)")]
        self.ok(all(fallas), "La base no deja editar ni borrar: cierre, paquete aprobado, entregas, hallazgos sin anotación, rótulo, documentación e informe",
                f"{sum(1 for f in fallas if f)} de {len(fallas)} intentos rechazados")
        with self.con(self.mic, DIC):
            cadena = bit.verificar()["ok"]
            ev = list(Bitacora.objects.filter(evento__in=("CIERRE_LIBERADO", "REAPERTURA_SOLICITADA", "REAPERTURA_AUTORIZADA", "REAPERTURA_COFIRMADA",
                                                          "REAPERTURA_EJECUTADA", "PAQUETE_SUSTITUIDO", "DOCUMENTO_TARDIO")).order_by("id")
                      .values_list("evento", flat=True))
        self.ok(cadena and ev == ["CIERRE_LIBERADO", "REAPERTURA_SOLICITADA", "REAPERTURA_AUTORIZADA", "REAPERTURA_COFIRMADA", "REAPERTURA_EJECUTADA",
                                  "CIERRE_LIBERADO", "PAQUETE_SUSTITUIDO", "DOCUMENTO_TARDIO"],
                "Bitácora íntegra, con la historia completa: liberado → solicitada → autorizada → cofirmada → reabierta → liberado v2 → paquete sustituido → tardío")
