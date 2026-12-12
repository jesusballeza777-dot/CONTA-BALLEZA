"""make demo-f09 · Papeles fiscales (§3 · §10.1 · §10.2 · M14 · A10 · A51 · DEC-11 · DEC-24 · DEC-25 · DEC-35 · RQ-36 · RQ-37 · RQ-41),
con datos sintéticos. El fiscalista valida un caso normal y uno discrepante. Nada se presenta desde la aplicación.

  1 Caso normal · Diciembre V4: el papel de IVA por flujo da 3,947.59 − 1,591.45 = 2,356.14 y nace «preliminar» (RQ-36).
  2 Parámetros con fuente, vigencia y firma: el contador propone, el fiscalista firma; nada vive en el código.
  3 El fiscalista revisa: el papel se congela con su huella. Retenciones e ISR provisional del mismo mes.
  4 Presentación humana: diciembre se cierra y el contador registra el acuse. «Revisado» no es «presentado».
  5 Caso discrepante · MX-01 con la falla F10: layout 5,800.00 y REP 5,000.00 → 110.34 de IVA en disputa y papel preliminar.
  6 RQ-36 · Enero de 2027: sin regla firmada para el ejercicio, el papel es preliminar.
  7 V-43 · Ingresos de 36.0, 41.5 y 48.5 millones: sin alerta, alerta al 80 % y alerta al 95 % con ISR con y sin factor.
  8 RQ-41 · GEN-VOL: los totales de control se suman por comprobante (343,999.94), no sobre el subtotal global (344,000.00).
  9 Barreras de la base, aislamiento por empresa y bitácoras.
"""
import logging
from datetime import date
from decimal import Decimal

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings

from despacho import bitacora as bit
from despacho.servicios import asignar
from libro import cartera, cierre, consultas, fiscal, informe
from libro.contabilidad import fm, linea
from libro.escenario_fx import Recorrido
from libro.escenario_mx01 import mx01
from libro.escenario_v4 import diciembre_v4
from libro.ingesta import registrar_cfdi
from libro.models import AcuseFiscal, Cierre, FuenteArchivo, Hallazgo, PapelFiscal, ParametroFiscal, Poliza
from libro.sintetico import NOMBRES, OPERADORA_SASB, gen_vol, p1, uuid_sintetico, xml_cfdi

from .demo_f02 import CLAVE
from .demo_f03a import plano
from .demo_f06 import DIC, ENE, MIC, RCN, SNO
from .demo_f07 import HOY, Command as F07

M, S, R = f"/e/{MIC}/{DIC}", f"/e/{SNO}/{DIC}", f"/e/{RCN}/{DIC}"
FUENTE = "Dato sintético de demostración · no es una fuente oficial"
# Valores de demostración: los propone una persona con su fuente y los firma el fiscalista. Ninguno vive en el código del sistema.
VALORES = {"perfil.regimen": "601", "iva.tasa_general": "16", "iva.ppd_sin_rep_acredita": "0", "iva.tarjeta_y_cheque": "1", "isr.tasa": "30",
           "isr.coeficiente_utilidad": "0.2", "isr.perdidas_pendientes": "0", "isr.fuente_ingresos": "1", "lisr.capx.umbral": "50000000",
           "lisr.capx.alerta_1": "80", "lisr.capx.alerta_2": "95", "lisr.capx.factor": "1.25"}
BM, V = "102-01-001", "401-01-000"


class Command(F07):
    help = "Demostración de F09: papeles fiscales; el fiscalista valida un caso normal y uno discrepante."

    def handle(self, *a, **o):
        logging.getLogger("django.request").setLevel(logging.ERROR)
        self.resultados = []
        with override_settings(FECHA_OPERATIVA=HOY):
            self.recorrido()
        total, buenos = len(self.resultados), sum(self.resultados)
        w = self.stdout.write
        w("\n" + "─" * 72)
        w((self.style.SUCCESS if total == buenos else self.style.ERROR)(f"F09 · {buenos} de {total} comprobaciones correctas"))
        w("\nNada se presenta desde la aplicación: el sistema prepara el papel, el fiscalista lo revisa, una persona presenta fuera de aquí "
          "y después se registra su acuse. No se guardan e.firma ni contraseñas del SAT.")
        w("\nPara verlo en el navegador (la demostración ocurre el 15/01/2027, por eso se fija la fecha operativa):")
        w(f"  DESPACHO_HOY={HOY} make run → http://127.0.0.1:8000{M}/fiscal/   (contraseña de todos: {CLAVE})")
        w("  1 fiscal · Cumbres, diciembre: IVA «Presentado» con su acuse (2,356.14); retenciones «Revisado»; ISR listo, sin revisar: márcalo revisado.")
        w(f"  2 fiscal · http://127.0.0.1:8000{S}/fiscal/iva/ : Servicios Norte — «Revisado v2»; abajo, la v1 sustituida y la decisión del REP en conflicto.")
        w(f"  3 fiscal · http://127.0.0.1:8000/e/{SNO}/{ENE}/fiscal/ : enero de 2027 sale «Preliminar»: nada está firmado para 2027 (RQ-36).")
        w(f"  4 fiscal · http://127.0.0.1:8000{R}/fiscal/isr/ : Centro Norte — alerta al 95 %, ISR con y sin factor y la decisión documentada.")
        w(f"  5 contador · http://127.0.0.1:8000{R}/madre/ : el aviso del umbral en la vista madre. En «Fiscal» propone parámetros; no puede firmarlos.")
        w(f"  6 contador · http://127.0.0.1:8000/e/{RCN}/{ENE}/fiscal/iva/ : totales de control de GEN-VOL sumados por comprobante (343,999.94).")
        if total != buenos:
            raise SystemExit(1)

    # ───────────────────────────────────────────────────────────────── utilidades
    def fis(self, empresa, periodo=DIC):
        return self.con(empresa, periodo, "fiscalista", "fiscal")

    def papel(self, empresa, clase="iva", periodo=DIC):
        with self.fis(empresa, periodo):
            return fiscal.papel(clase, periodo)

    def firmar_por_servicio(self, empresa, anio=2026, solo=None, **cambios):
        """El contador propone cada parámetro con su fuente y el fiscalista lo firma (lo mismo que hacen en pantalla)."""
        for clave, v in {**VALORES, **cambios}.items():
            if v is None or (solo and clave not in solo):
                continue
            with self.con(empresa, f"{anio}-12" if anio == 2026 else f"{anio}-01"):
                p = fiscal.proponer_parametro(clave, v, FUENTE, date(anio, 1, 5), date(anio, 1, 1))
            with self.fis(empresa, f"{anio}-12" if anio == 2026 else f"{anio}-01"):
                fiscal.firmar_parametro(p.id)

    def niega_fiscal(self, fn, *a, **k):
        try:
            fn(*a, **k)
        except fiscal.ErrorFiscal as e:
            return f"{e.codigo} · {e.mensaje}"
        return None

    def foto(self, empresa, periodo=DIC):
        with self.con(empresa, periodo):
            b = consultas.balanza(periodo)
            return Poliza.objects.count(), sum((r.debe for r in b.renglones), Decimal("0.00")), sum((r.final for r in b.renglones), Decimal("0.00"))

    def imprimir_faltantes(self, p):
        for f in p["faltantes"]:
            marca = "resuelto" if f["resolucion"] else ("DETIENE " if f["bloquea"] else "atender ")
            self.stdout.write(f"      [{marca}] {f['texto'][:150]}" + (f"  [{fm(f['importe'])}]" if f["importe"] else ""))

    # ════════════════════════════════════════════════════════════════════════════
    def recorrido(self):
        u = self.escenario()
        w = self.stdout.write
        con, fis, aux = self.cliente(u["contador"]), self.cliente(u["fiscal"]), self.cliente(u["aux_cumbres"])

        def rq19():
            malas = [x for x in cartera.verificar_control() if not x["coincide"]]
            assert not malas, malas

        # ───────────────────────────────────────────────────────────── 1 · Caso normal
        self.titulo("1 · Caso normal · Diciembre V4 (Mantenimiento Industrial Cumbres): IVA por flujo")
        diciembre_v4(self.mic, u["contador"], u["aux_cumbres"], tras_validar=rq19)
        asignar(u["fiscal"], self.mic, "fiscalista", u["francisco"], desde=date(2025, 1, 1))
        antes = self.foto(self.mic)
        p = self.papel(self.mic)
        c = p["cifras"]
        self.ok((c["cobrado"], c["pagado"], c["a_cargo"]) == ("3947.59", "1591.45", "2356.14"),
                "IVA efectivamente cobrado 3,947.59 − efectivamente pagado 1,591.45 = 2,356.14 a cargo (arts. 1-B y 5 LIVA)")
        suma = lambda lado: sum((Decimal(f["iva"]) for f in p["filas"] if f["lado"] == lado), Decimal("0.00"))
        self.ok((suma("trasladado"), suma("acreditable"), len(p["filas"])) == (Decimal("3947.59"), Decimal("1591.45"), 12),
                "Cada cifra es la suma de sus renglones: 12 renglones por documento, cada uno con la póliza que lo llevó al flujo")
        for x in p["puente"]:
            w(f"      {'✓' if x['cuadra'] else '✗'} {x['texto']}: papel {fm(x['papel'])} · libros {fm(x['libros'])}")
        self.ok(len(p["puente"]) == 4 and all(x["cuadra"] for x in p["puente"]),
                "Puente a libros: 208 y 118 (movimiento del mes), 209 y 119 (saldo = Σ por documento en cartera); los cuatro cuadran")
        detienen = sorted(f["clave"] for f in p["faltantes"] if f["bloquea"])
        self.imprimir_faltantes(p)
        self.ok(p["marca"] == "preliminar" and detienen == ["parametro|iva.ppd_sin_rep_acredita", "parametro|iva.tarjeta_y_cheque",
                                                            "parametro|iva.tasa_general", "perfil"],
                "RQ-36 · El papel nace «preliminar»: sin régimen ni tasa firmados para 2026 y con las decisiones 3 y 4 pendientes")
        r = con.get(f"{M}/fiscal/")
        self.ok(r.status_code == 200 and "Nada se presenta desde la aplicación" in plano(r) and "Perfil fiscal preliminar" in plano(r)
                and 'id="estado_iva">Preliminar' in r.content.decode(),
                "Pantalla «Fiscal»: los tres papeles en «Preliminar», con el aviso «Nada se presenta desde la aplicación»")

        # ───────────────────────────────────────────────────────────── 2 · Parámetros
        self.titulo("2 · Parámetros fiscales: fuente, fecha de consulta, vigencia y firma del fiscalista")
        r = aux.post(f"{M}/fiscal/accion/", dict(accion="proponer", clave="iva.tasa_general", valor="16", fuente=FUENTE, consultado_el="2026-01-05",
                                                 desde="2026-01-01"), follow=True)
        self.ok("FIS-PERMISO ·" in plano(r), "El auxiliar no propone parámetros")
        n = 0
        for clave, v in VALORES.items():
            r = con.post(f"{M}/fiscal/accion/", dict(accion="proponer", clave=clave, valor=v, fuente=FUENTE, consultado_el="2026-01-05",
                                                     desde="2026-01-01"), follow=True)
            n += "No cuenta para ningún papel hasta que lo firme el fiscalista" in plano(r)
        self.ok(n == 12 and self.papel(self.mic)["marca"] == "preliminar",
                "El contador propone los 12 valores con su fuente: sin la firma del fiscalista el papel sigue «preliminar»")
        with self.con(self.mic, DIC):
            ids = list(ParametroFiscal.objects.order_by("id").values_list("id", flat=True))
            msg = self.niega_fiscal(fiscal.proponer_parametro, "isr.tasa", "30", FUENTE, date(2026, 1, 5), date(2026, 6, 1), date(2027, 5, 31))
        r = con.post(f"{M}/fiscal/accion/", dict(accion="firmar", parametro=ids[0]), follow=True)
        self.ok("FIS-PERMISO ·" in plano(r), "El contador no firma: «Los parámetros fiscales los firma el fiscalista»")
        self.ok(msg and msg.startswith("FIS-PAR ·"), "Una vigencia que cruza de ejercicio se rechaza: cada enero se consulta la fuente y se firma", (msg or "")[:110])
        n = sum("firmado por fiscal" in plano(fis.post(f"{M}/fiscal/accion/", dict(accion="firmar", parametro=i), follow=True)) for i in ids)
        p = self.papel(self.mic)
        c = p["cifras"]
        self.ok(n == 12 and p["marca"] == "listo" and c["a_cargo"] == "2356.14",
                "El fiscalista firma los 12 desde la pantalla: el papel deja de ser preliminar y la cifra no cambia (2,356.14)")
        self.ok((c["sin_rep"], c["diferido"], c["a_cargo_con_diferido"], c["tarjeta"], c["cheques_en_transito"])
                == ("1103.45", "1103.45", "3459.59", "240.00", "640.00"),
                "Decisión 3 (DEC-11): 1,103.45 pagados a plazo sin REP quedan diferidos. Decisión 4: tarjeta 240.00 (DEC-24), cheque en tránsito 640.00 (DEC-25)")
        err = self.sql_dueno(self.mic, "UPDATE @.parametro_fiscal SET valor = 17 WHERE clave = 'iva.tasa_general'")
        self.ok(err and "no se edita" in err, "La base no deja editar un parámetro firmado", err or "")

        # ───────────────────────────────────────────────────────────── 3 · Revisión
        self.titulo("3 · El fiscalista revisa el caso normal: el papel se congela con su huella")
        r = con.post(f"{M}/fiscal/accion/", dict(accion="revisar", clase="iva", huella_vista=p["hash"]), follow=True)
        self.ok("FIS-PERMISO ·" in plano(r), "El contador no revisa: «El papel fiscal lo revisa el fiscalista»")
        r = fis.post(f"{M}/fiscal/accion/", dict(accion="revisar", clase="iva", huella_vista="0" * 64), follow=True)
        self.ok("FIS-HUELLA ·" in plano(r), "Revisar con la huella de otra cosa se rechaza: se aprueba lo que se vio")
        r = fis.post(f"{M}/fiscal/accion/", dict(accion="revisar", clase="iva", huella_vista=p["hash"], nota="Cotejado contra auxiliares de 208 y 118"),
                     follow=True)
        fis.post(f"{M}/fiscal/accion/", dict(accion="revisar", clase="iva", huella_vista=p["hash"]))
        with self.fis(self.mic):
            v1 = PapelFiscal.objects.get(clase="iva")
            una, integro, e = PapelFiscal.objects.count(), fiscal.integro(v1), fiscal.estado("iva", DIC)
        self.ok("versión 1 congelada con su huella" in plano(r) and (v1.version, v1.estado, v1.revisado_por, v1.hash, una, integro, e["marca"])
                == (1, "revisado", "fiscal", p["hash"], 1, True, "Revisado"),
                "«Marcar revisado»: versión 1 con la huella del papel que vio; repetir el clic no crea otra", f"huella {v1.hash[:16]}…")
        ret = self.papel(self.mic, "retenciones")
        self.ok((ret["marca"], ret["cifras"]["enterado"], ret["cifras"]["por_enterar"]) == ("listo", "3100.00", "0.00"),
                "Retenciones: en diciembre se enteraron 1,500.00 de ISR y 1,600.00 de IVA retenidos; por enterar 0.00")
        fis.post(f"{M}/fiscal/accion/", dict(accion="revisar", clase="retenciones", huella_vista=ret["hash"]))
        isr = self.papel(self.mic, "isr")
        ci = isr["cifras"]
        self.ok((ci["metodo"], ci["ingresos"], ci["coeficiente"], ci["utilidad_estimada"], ci["a_pagar"], ci["umbral"]["nivel"], isr["puente"][0]["cuadra"])
                == ("coeficiente", "29500.00", "0.2", "5900.00", "1770.00", "sin_alerta", True),
                "ISR provisional por perfil (régimen 601, coeficiente): 29,500.00 × 0.2 = 5,900.00 → 1,770.00; ingresos = estado de resultados")

        # ───────────────────────────────────────────────────────────── 4 · Presentación humana y acuse
        self.titulo("4 · Presentación humana: se cierra diciembre y el contador registra el acuse")
        acuse = dict(accion="acuse", clase="iva", numero_operacion="2701-000123", fecha="2027-01-17", presento="Lic. Robles", importe="2356.14")
        r = con.post(f"{M}/fiscal/accion/", acuse, follow=True)
        self.ok("FIS-ACUSE ·" in plano(r) and "no tiene un cierre liberado" in plano(r), "Sin cierre liberado no se registra el acuse: lo que sale, sale de un periodo cerrado")
        con.post(f"{M}/activos/accion/", dict(accion="declarar", clase="sin_activos"))
        self.documentar_todo(con)
        L = self.lista()
        con.post(f"{M}/cierre/accion/", dict(accion="liberar", confirmacion=DIC, huella_vista=L.huella))
        with self.con(self.mic, DIC):
            k = Cierre.objects.get()
        self.ok((k.cifras["resultado"], k.cifras["por_pagar"], k.cifras["por_cobrar"], k.fiscal) == ("11650.00", "4760.00", "17200.00", "preliminar")
                and {x.clave for x in L.fiscales} == {"rep"},
                "Cierre v1 de diciembre con las cifras aceptadas en F07 (11,650.00 · 4,760.00); queda un pendiente fiscal: el REP de A-102 y A-103")
        r = aux.post(f"{M}/fiscal/accion/", acuse, follow=True)
        self.ok("FIS-PERMISO ·" in plano(r), "El auxiliar no registra acuses")
        pdf = SimpleUploadedFile("acuse_iva_2026-12.pdf", b"%PDF-1.4\n% Acuse sintetico de demostracion: operacion 2701-000123\n", content_type="application/pdf")
        r = con.post(f"{M}/fiscal/accion/", dict(acuse, archivo=pdf), follow=True)
        con.post(f"{M}/fiscal/accion/", acuse)
        with self.con(self.mic, DIC):
            a = AcuseFiscal.objects.select_related("papel", "fuente").get()
            unico, efectos = AcuseFiscal.objects.count(), cierre.efectos_externos(DIC)
            marcas = {x["clase"]: x["marca"] for x in fiscal.resumen(DIC)}
            original = FuenteArchivo.objects.filter(pk=a.fuente_id, origen="acuse").exists()
        self.ok("La aplicación no presentó nada" in plano(r) and (a.numero_operacion, a.importe, a.presento, a.registrado_por, a.papel.estado, unico, original)
                == ("2701-000123", Decimal("2356.14"), "Lic. Robles", "contador", "presentado", 1, True),
                "Acuse 2701-000123 por 2,356.14 que presentó Lic. Robles: el papel pasa a «Presentado» y el PDF queda como original con su huella",
                f"huella del acuse {a.fuente.huella[:16]}…")
        self.ok(marcas == {"iva": "Presentado", "retenciones": "Revisado", "isr": "Preliminar"},
                "«Revisado» no es «presentado»: IVA presentado con acuse; retenciones revisadas sin acuse; ISR aún sin revisar")
        self.ok(any(x["clase"] == "declaracion_presentada" and "2701-000123" in x["referencia"] for x in efectos),
                "DEC-40 · La declaración presentada queda como efecto externo: reabrir diciembre pedirá también la firma del socio")
        r = fis.post(f"{M}/fiscal/accion/", dict(accion="presentar", clase="iva"), follow=True)
        self.ok("Acción desconocida" in plano(r) and self.foto(self.mic) == antes,
                "No existe «presentar»: proponer, firmar, revisar y registrar el acuse no crearon ni una póliza ni movieron un saldo",
                f"{antes[0]} pólizas · movimientos {fm(antes[1])}")

        # ───────────────────────────────────────────────────────────── 5 · Caso discrepante
        self.titulo("5 · Caso discrepante · MX-01 (Servicios Norte) con la falla F10: layout 5,800.00 y REP 5,000.00")
        k = mx01(self.sno, u["contador"], u["aux_norte"], tras_validar=rq19)
        self.firmar_por_servicio(self.sno)
        p = self.papel(self.sno)
        c = p["cifras"]
        self.ok((c["trasladado_documentos"], c["cobrado"], c["no_cobrado"], c["pagado"], c["pendiente_de_pago"], c["a_cargo"], p["marca"])
                == ("3310.34", "1600.00", "1710.34", "416.00", "400.00", "1184.00", "listo"),
                "MX-01 antes de la falla: en documentos 3,310.34 · cobrado 1,600.00 · por cobrar 1,710.34 · pagado 416.00 · por pagar 400.00 → 1,184.00")
        k.importa(BM, "bbva_2026-12-14.csv", [("MB-21", "2026-12-10", "SPEI RECIBIDO OPERADORA SASB OSA190312AB1", "0", "5800.00")], "37584.00", DIC,
                  fecha_ini="2026-12-08", fecha_fin="2026-12-14")
        k.banco("I-02", "MB-21", "cobro", DIC, aplicaciones=[("V-001", "5800.00")], origen="cliente", evidencia="Layout del cliente del 10/12/2026")

        def rep(folio, pagado, anterior):
            xml = xml_cfdi(uuid=uuid_sintetico(f"F09/P-{folio}"), emisor=(SNO, NOMBRES[SNO]), receptor=OPERADORA_SASB, fecha="2026-12-11T12:00:00",
                           serie="P", folio=folio, tipo="P", pagos=[dict(fecha="2026-12-10T11:00:00", monto=pagado, forma="03", documentos=[dict(
                               uuid=p1()["uuid"]["V-001"], serie="V", folio="001", parcialidad=1, saldo_anterior=anterior, pagado=pagado,
                               saldo_insoluto=f"{Decimal(anterior) - Decimal(pagado):.2f}")])])
            with self.con(self.sno, DIC, "auxiliar", "aux_norte"):
                return registrar_cfdi(f"P-{folio}.xml", xml)

        rep("090", "5000.00", "12000.00")
        p = self.papel(self.sno)
        c = p["cifras"]
        self.imprimir_faltantes(p)
        conflicto = next((f for f in p["faltantes"] if f["clave"] == "rep|V-001"), None)
        self.ok(conflicto is not None and (c["cobrado"], c["en_disputa"], conflicto["importe"], p["marca"]) == ("2400.00", "110.34", "110.34", "preliminar"),
                "El layout aplica 5,800.00 a V-001 y el REP ampara 5,000.00: 110.34 de IVA en disputa y el papel queda «preliminar»")
        self.ok(all(x["cuadra"] for x in p["puente"]), "Se publicó la aplicación del layout: cartera y banco siguen correctos y el puente a libros cuadra")
        with self.con(self.sno, DIC):
            Ls = cierre.lista(DIC)
            control = next((x for x in Ls.controles if x.clave == "fiscal|rep_conflicto"), None)
            _, huella_informe = informe.calcular()
        self.ok(control is not None and control.categoria == "fiscal" and not any(x.clave == "fiscal|rep_conflicto" for x in Ls.bloqueos),
                "La lista de cierre lo muestra como pendiente fiscal: no detiene el cierre contable (§10.6)", control.resultado[:110] if control else "")
        r = fis.get(f"{S}/fiscal/iva/")
        self.ok('id="preliminar"' in r.content.decode() and 'id="revisar"' not in r.content.decode() and "REP en conflicto en V-001" in plano(r),
                "En pantalla: «PRELIMINAR», el conflicto en la lista de faltantes y sin botón «Marcar revisado»")
        with self.fis(self.sno):
            msg = self.niega_fiscal(fiscal.revisar, "iva", DIC, p["hash"])
        self.ok(msg and msg.startswith("FIS-PRELIMINAR ·"), "Revisarlo así se rechaza", (msg or "")[:120])
        r = fis.post(f"{S}/fiscal/accion/", dict(accion="devolver", clase="iva", motivo="Confirmar con Operadora SASB si falta un REP por 800.00 o sobra aplicación"),
                     follow=True)
        with self.con(self.sno, DIC):
            h = Hallazgo.objects.filter(tipo="FIS").first()
            _, huella_despues = informe.calcular()
        self.ok("Papel devuelto al contador" in plano(r) and h is not None and h.creado_por == "fiscal" and huella_despues == huella_informe,
                "«Devolver»: nace un hallazgo para el contador con el motivo; el informe determinista D+1 no cambia (RQ-39)")
        r = con.post(f"{S}/fiscal/accion/", dict(accion="resolver", clase="iva", clave="rep|V-001", decision="falta_rep", motivo="Lo dijo el cliente"), follow=True)
        self.ok("FIS-PERMISO ·" in plano(r), "El contador no resuelve el faltante: la decisión fiscal es del fiscalista")
        r = fis.post(f"{S}/fiscal/accion/", dict(accion="resolver", clase="iva", clave="rep|V-001", decision="falta_rep",
                                                 motivo="El cliente confirma por correo del 14/01/2027 que emitirá un REP por 800.00"), follow=True)
        p = self.papel(self.sno)
        f = next(x for x in p["faltantes"] if x["clave"] == "rep|V-001")
        self.ok("Faltante resuelto por fiscal" in plano(r) and (p["marca"], p["cifras"]["en_disputa"], f["resolucion"]["decision"], f["resolucion"]["por"])
                == ("listo", "0.00", "falta_rep", "fiscal"),
                "El fiscalista resuelve con el cliente: «falta un REP por la diferencia», con su motivo y su nombre; el papel deja de ser preliminar")
        r = fis.post(f"{S}/fiscal/accion/", dict(accion="revisar", clase="iva", huella_vista=p["hash"], nota="Conflicto de REP documentado"), follow=True)
        self.ok("versión 1 congelada" in plano(r), "Ahora sí lo revisa: versión 1 con la decisión dentro del papel congelado")
        rep("091", "800.00", "7000.00")
        with self.fis(self.sno):
            e = fiscal.estado("iva", DIC)
            msg = self.niega_fiscal(fiscal.revisar, "iva", DIC, e["papel"]["hash"])
        self.ok(e["marca"] == "Revisado v1 · el libro cambió" and not e["al_dia"] and msg and msg.startswith("FIS-MOTIVO ·")
                and not any(x["clave"] == "rep|V-001" for x in e["papel"]["faltantes"]),
                "Llega el REP P-091 por 800.00: el conflicto desaparece y el papel de hoy ya no es el revisado; la versión nueva pide motivo")
        fis.post(f"{S}/fiscal/accion/", dict(accion="revisar", clase="iva", huella_vista=e["papel"]["hash"], motivo="Llegó el REP P-091 por 800.00"))
        with self.fis(self.sno):
            vs = fiscal.versiones("iva", DIC)
            ok = [(x.version, x.estado, fiscal.integro(x)) for x in vs]
        self.ok(ok == [(2, "revisado", True), (1, "sustituido", True)] and vs[0].cifras["a_cargo"] == "1984.00",
                "Versión 2 revisada con su motivo; la versión 1 se conserva íntegra como «sustituido»", "a cargo 2,400.00 − 416.00 = 1,984.00")

        # ───────────────────────────────────────────────────────────── 6 · RQ-36
        self.titulo("6 · RQ-36 · Enero de 2027: sin regla publicada y firmada para el ejercicio, el papel es «preliminar»")
        enero = self.papel(self.sno, "iva", ENE)
        motivo = next((f["texto"] for f in enero["faltantes"] if f["clave"] == "perfil"), "")
        self.ok(enero["marca"] == "preliminar" and "2027" in motivo, "Lo firmado para 2026 no vale en 2027: el perfil 2027 nace preliminar", motivo[:120])
        r = fis.get(f"/e/{SNO}/{ENE}/fiscal/")
        self.ok("Perfil fiscal preliminar" in plano(r) and r.content.decode().count('<span class="st blq">falta</span>') == 12,
                "La pantalla de enero muestra los 12 parámetros como «falta»: cada enero se consulta la fuente y se firma de nuevo")

        # ───────────────────────────────────────────────────────────── 7 · V-43
        self.titulo("7 · V-43 · Vigilancia del umbral de $50 millones (Refacciones del Centro Norte, ejercicio 2026)")
        self.firmar_por_servicio(self.rcn, **{"lisr.capx.factor": None})
        kr = Recorrido(self.rcn, u["contador"], u["aux_centro"])
        niveles = []
        for n, (periodo, fecha, importe) in enumerate((("2026-10", date(2026, 10, 31), "36000000.00"), ("2026-11", date(2026, 11, 30), "5500000.00"),
                                                       (DIC, date(2026, 12, 31), "7000000.00")), 1):
            kr.directa(f"V-{n}", "ingreso", fecha, f"Ventas acumuladas a {fecha:%m/%Y} (dato sintético)", ("MANUAL", f"F09-VENTAS-{n}", 1, "Ventas"),
                       [linea(BM, debe=importe), linea(V, haber=importe)], periodo, evidencia="Balanza del cliente (dato sintético)")
            with self.fis(self.rcn, periodo):
                x = fiscal.umbral(periodo)
            niveles.append((x["doce"], x["avance"], x["nivel"]))
            w(f"      {periodo}: {x['texto']}")
        self.ok(niveles == [("36000000.00", "72.0", "sin_alerta"), ("41500000.00", "83.0", "alerta_1"), ("48500000.00", "97.0", "alerta_2")],
                "36.0 millones → 72 % sin alerta · 41.5 millones → 83 % alerta al 80 % · 48.5 millones → 97 % alerta al 95 % (§10.2)")
        isr = self.papel(self.rcn, "isr")
        self.ok([(x["etiqueta"], x["a_pagar"]) for x in isr["cifras"]["calculos"]] == [("Sin factor del Capítulo X", "2910000.00")]
                and "parametro|lisr.capx.factor" not in [f["clave"] for f in isr["faltantes"]] and isr["marca"] == "preliminar",
                "Al 95 % el papel de ISR pide la decisión documentada; el factor del Capítulo X no está firmado y el sistema no lo inventa")
        self.firmar_por_servicio(self.rcn, solo=("lisr.capx.factor",))
        isr = self.papel(self.rcn, "isr")
        self.ok([(x["etiqueta"], x["base"], x["a_pagar"]) for x in isr["cifras"]["calculos"]]
                == [("Sin factor del Capítulo X", "9700000.00", "2910000.00"), ("Con factor del Capítulo X (1.25)", "12125000.00", "3637500.00")],
                "Con el factor firmado, el papel trae los dos cálculos: sin factor 2,910,000.00 y con factor 3,637,500.00")
        r = con.get(f"{R}/madre/")
        with self.con(self.rcn, DIC):
            control = next((x for x in cierre.lista(DIC).controles if x.clave == "fiscal|umbral"), None)
        self.ok('id="umbral_madre"' in r.content.decode() and control is not None and control.categoria == "fiscal",
                "El aviso aparece en la vista madre del contador y en la lista de cierre como pendiente fiscal")
        r = fis.post(f"{R}/fiscal/accion/", dict(accion="resolver", clase="isr", clave="capx", decision="aplica",
                                                 motivo="Los ingresos acumulables rebasarán el umbral en enero: se aplica el factor"), follow=True)
        isr = self.papel(self.rcn, "isr")
        self.ok("Faltante resuelto por fiscal" in plano(r) and (isr["marca"], isr["cifras"]["decision_capx"], isr["cifras"]["a_pagar"])
                == ("listo", "aplica", "3637500.00"),
                "Decisión documentada por el fiscalista («aplica el factor»): el papel queda listo con 3,637,500.00 a pagar")
        self.ok(isr["cifras"]["umbral"]["fuente_firmada"] and "ingresos contables" in isr["cifras"]["umbral"]["fuente"],
                "Decisión 8: la alerta usa los ingresos contables y lo dice; la fuente la firmó el fiscalista como parámetro")

        # ───────────────────────────────────────────────────────────── 8 · RQ-41
        self.titulo("8 · RQ-41 · GEN-VOL (enero de 2027): los totales de control se suman por comprobante")
        gv = gen_vol()
        with self.con(self.rcn, ENE, "auxiliar", "aux_centro"):
            for grupo in ("ventas", "compras"):
                for folio, _, xml in gv[grupo]:
                    registrar_cfdi(f"{folio}.xml", xml, preparar=False)
        t = self.papel(self.rcn, "iva", ENE)["control"]
        v, cm = t["ventas"], t["compras"]
        w(f"      Ventas  {v['n']:>3} CFDI · subtotal {fm(v['subtotal'])} · IVA {fm(v['iva'])}")
        w(f"      Compras {cm['n']:>3} CFDI · subtotal {fm(cm['subtotal'])} · IVA {fm(cm['iva'])} · ISR retenido {fm(cm['isr_retenido'])} · IVA retenido {fm(cm['iva_retenido'])}")
        self.ok((v["subtotal"], v["iva"], cm["subtotal"], cm["iva"], cm["isr_retenido"], cm["iva_retenido"])
                == ("3200000.00", "480000.00", "2150000.00", "343999.94", "10000.00", "12666.67"),
                "Totales de control de GEN-VOL al centavo: 3,200,000.00 · 480,000.00 · 2,150,000.00 · 343,999.94 · 10,000.00 · 12,666.67")
        self.ok(Decimal(cm["subtotal"]) * Decimal("0.16") == Decimal("344000.00") and cm["iva"] == "343999.94",
                "HZ-25 · Sobre el subtotal global serían 344,000.00; sumando el IVA de cada uno de los 150 CFDI son 343,999.94: no es una diferencia")
        self.ok((v["sin_poliza"], cm["sin_poliza"]) == (v["n"], cm["n"]),
                "«Lo que falta se ve»: el papel dice cuántos comprobantes del mes aún no tienen póliza publicada", f"{v['n']} ventas y {cm['n']} compras")

        # ───────────────────────────────────────────────────────────── 9 · Barreras
        self.titulo("9 · Barreras de la base, aislamiento por empresa y bitácoras")
        errores = [self.sql_dueno(self.mic, sql) for sql in (
            "UPDATE @.papel_fiscal SET cifras = '{}'::jsonb WHERE clase = 'iva'", "DELETE FROM @.papel_fiscal",
            "UPDATE @.papel_fiscal SET estado = 'presentado' WHERE clase = 'retenciones'", "UPDATE @.acuse_fiscal SET importe = 0",
            "DELETE FROM @.acuse_fiscal", "DELETE FROM @.parametro_fiscal", "UPDATE @.resolucion_fiscal SET motivo = 'otro motivo'")]
        self.ok(all(errores[:6]) and "exige el acuse" in errores[2],
                "La base rechaza editar o borrar un papel revisado, marcar «presentado» sin acuse y tocar acuses o parámetros", (errores[2] or "")[:70])
        with self.con(self.sno, DIC):
            ajenos = AcuseFiscal.objects.count()
        r = self.cliente(u["aux_cumbres"]).get(f"{S}/fiscal/")
        self.ok(ajenos == 0 and r.status_code == 404, "DEC-19: el acuse de Cumbres no existe en Servicios Norte y quien no tiene la empresa no entra")
        cadenas = []
        for empresa in (self.mic, self.sno, self.rcn):
            with self.con(empresa, DIC):
                cadenas.append(bit.verificar()["ok"])
        self.ok(all(cadenas) and bit.verificar(bit.TABLA_DESPACHO)["ok"], "Bitácoras íntegras: la de cada empresa y la del despacho")
        with self.con(self.mic, DIC):
            eventos = set(bit_eventos())
        self.ok({"PARAMETRO_FISCAL_PROPUESTO", "PARAMETRO_FISCAL_FIRMADO", "PAPEL_FISCAL_REVISADO", "ACUSE_FISCAL"} <= eventos,
                "Cada paso quedó en la bitácora de la empresa: propuesta, firma, revisión y acuse")


def bit_eventos():
    from libro.models import Bitacora
    return Bitacora.objects.filter(evento__regex="^(PARAMETRO_FISCAL|PAPEL_FISCAL|ACUSE_FISCAL|FALTANTE_FISCAL)").values_list("evento", flat=True)
