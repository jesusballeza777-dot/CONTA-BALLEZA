"""make demo-f03a · Cartera: cuentas por cobrar y por pagar (M21, M22, M24, M25 · A45, A46 · B-22) con datos sintéticos.

Servicios Norte recorre diciembre de 2026 (MX-01) y enero de 2027 (perfil P1 del laboratorio):

  1 Diciembre: V-001, V-002 y G-001 se validan una por una; una parcialidad de 11,600.00 y un pago de 2,900.00.
  2 Francisco (socio) consulta el estado de cuenta de Operadora SASB al 31/12/2026: es el prototipo B-22.
  3 Enero: V-003, cobros de V-001 y V-002, anticipo AN-01, factura por el total V-004, egreso de aplicación y NC-01.
  4 V-29 (egreso contra 402), nota mayor que el saldo y RQ-19 estricto: los tres se rechazan sin escribir nada.
  5 Francisco vuelve al 31/12/2026: los cobros de enero no cambiaron ese estado de cuenta; al 31/01/2027 es 0.00.
  6 El contador revisa el IVA proporcional: 1,600.00 + 55.17 = 1,655.17 y 800 + 1,600 − 800 = 1,600.
  7 Antigüedad, PPD sin REP, disputa y comparación externa por UUID con la relación del agente de cobranza.
  8 Cumbres: NC-02 de 580.00 deja A-103 en 2,900.00 (segunda carga: 0 efectos) y F7, dos operadores sobre V-080.

Los cobros y pagos entran con su layout confirmado; el estado bancario y la conciliación llegan con F04. Quien
valida es aux_norte (auxiliar): Francisco es socio y sólo consulta. Reinicia los datos de demostración.
"""
import logging
import re
from datetime import date
from decimal import Decimal as D

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection, transaction
from django.db.utils import DatabaseError
from django.test import override_settings

from despacho import bitacora as bit
from despacho.contexto import contexto_empresa
from despacho.esquemas import reiniciar_datos_de_demostracion
from despacho.models import PerfilUsuario
from despacho.servicios import confirmar_perfil, crear_empresa
from libro import cartera, catalogo, clasificacion, consultas, terceros
from libro.contabilidad import Rechazo, clave_idempotente, contabilizar, fm, huella_propuesta, linea, propuesta
from libro.layout import confirmar_layout
from libro.models import Aplicacion, Bitacora, ComparacionExterna, DocumentoCartera, Poliza, PolizaLinea, Propuesta, Tercero
from libro.sintetico import MERCADOS_DEL_VALLE, NOMBRES, OPERADORA_SASB, SERVICIOS_REGIO, concepto, nc02, p1, uuid_sintetico, xml_cfdi

from .demo_f02 import CLAVE, Command as F02, texto

SNO, MIC = "SNO2001019X1", "MIC180522AB3"
DIC, ENE = "2026-12", "2027-01"
HOY = "2027-02-05"                                # fecha operativa de la demostración: enero de 2027 ya terminó
A_DIC, A_ENE, B_DIC = f"/e/{SNO}/{DIC}", f"/e/{SNO}/{ENE}", f"/e/{MIC}/{DIC}"
BANCO, BANCO_2, CAPITAL = "102-01-001", "102-01-002", "301-01-000"
SASB, VALLE, REGIO, ANT = "105-01-001", "105-01-002", "201-01-001", "206-01-001"
VENTAS, DEV, IVA_NC, IVA_C, IVA_PEND, IVA_PAG = "401-01-000", "402-01-000", "209-01-000", "208-01-000", "119-01-000", "118-01-000"


def plano(r):
    return " ".join(texto(r.content.decode()).split())


class Command(F02):
    help = "Demostración de F03A: estado de cuenta a dos fechas, IVA proporcional, nota de crédito, anticipo y comparación por UUID."

    def handle(self, *a, **o):
        logging.getLogger("django.request").setLevel(logging.ERROR)      # los 403/404/422 son parte de la demostración
        self.resultados = []
        with override_settings(FECHA_OPERATIVA=HOY):
            self.recorrido()
        total, buenos = len(self.resultados), sum(self.resultados)
        self.stdout.write("\n" + "─" * 72)
        estilo = self.style.SUCCESS if total == buenos else self.style.ERROR
        self.stdout.write(estilo(f"F03A · {buenos} de {total} comprobaciones correctas"))
        self.stdout.write("\nPara verlo en el navegador (la demostración ocurre el 05/02/2027, por eso se fija la fecha operativa):")
        self.stdout.write(f"  DESPACHO_HOY={HOY} make run → http://127.0.0.1:8000{A_ENE}/cartera/clientes/   (contraseña de todos: {CLAVE})")
        self.stdout.write("  1 francisco (socio) · Clientes → «Cuentas por cobrar» → Operadora SASB: cambia la fecha de corte al 31/12/2026 y al 31/01/2027")
        self.stdout.write("  2 contador · Mercados del Valle: cada parcialidad con su IVA; V-004 con el anticipo aplicado; «Exportar estado de cuenta»")
        self.stdout.write("  3 aux_norte · «Por validar» en enero: NC-03 muestra el saldo de V-004 antes y después; NC-09 excede el saldo y no se valida")
        self.stdout.write("  4 aux_norte · Mercados del Valle → «Comparar por UUID» con un CSV «uuid,folio,saldo»; marca un documento «en disputa»")
        self.stdout.write(f"  5 aux_cumbres · http://127.0.0.1:8000{B_DIC}/cartera/clientes/ : A-103 en 2,900.00 y V-080 en 2,000.00; no ve Servicios Norte")
        if total != buenos:
            raise SystemExit(1)

    # ───────────────────────────────────────────────────────────────── utilidades
    def escenario(self):
        """Servicios Norte como en MX-01 (apertura de 30,000.00, Operadora SASB, Servicios Regio) y Cumbres con su plantilla."""
        U = get_user_model()
        reiniciar_datos_de_demostracion()
        u = {}
        for nombre, socio in [("francisco", True), ("contador", False), ("aux_norte", False), ("aux_cumbres", False), ("fiscal", False)]:
            u[nombre] = U.objects.create_user(nombre, password=CLAVE)
            PerfilUsuario.objects.create(usuario=u[nombre], es_socio=socio)
        self.sno = crear_empresa(rfc=SNO, razon_social="Servicios Norte, S.A. de C.V.", regimen="601", vigente_desde=date(2026, 12, 1),
                                 creada_por=u["francisco"], contador=u["contador"], auxiliares=[u["aux_norte"]], fiscalista=u["fiscal"])
        self.mic = crear_empresa(rfc=MIC, razon_social="Mantenimiento Industrial Cumbres, S.A. de C.V.", regimen="601",
                                 vigente_desde=date(2025, 1, 1), creada_por=u["francisco"], contador=u["contador"], auxiliares=[u["aux_cumbres"]])
        for empresa in (self.sno, self.mic):
            confirmar_perfil(empresa, u["contador"])
            with contexto_empresa(empresa, u["contador"], "contador", DIC):
                catalogo.aplicar_plantilla("base")
                catalogo.aprobar_mapa()
                clasificacion.cargar_criterios_del_despacho()
        with contexto_empresa(self.sno, u["contador"], "contador", DIC):
            self.sasb_id = terceros.alta_tercero(rfc=OPERADORA_SASB[0], nombre="Operadora SASB", roles=("cliente",)).id
            self.regio_id = terceros.alta_tercero(rfc=SERVICIOS_REGIO[0], nombre="Servicios Regio", roles=("proveedor",)).id
            p = propuesta("apertura", date(2026, 11, 30), "Apertura", ("APERTURA", DIC, 1, "Apertura"),
                          [linea(BANCO, debe="30000.00"), linea(CAPITAL, haber="30000.00")], evidencia="Balanza inicial firmada")
            contabilizar(p, clave_idem=clave_idempotente(SNO, "APERTURA", DIC, 1), huella_vista=huella_propuesta(p), rfc_ruta=SNO, periodo=DIC)
        self.u = u
        return u

    def en(self, nombre="aux_norte", rol="auxiliar", periodo=ENE, empresa=None):
        return contexto_empresa(empresa or self.sno, self.u[nombre], rol, periodo)

    def cargar(self, c, base, archivo):
        """La persona sube el XML en «Facturas»."""
        nombre, xml = archivo
        return c.post(f"{base}/facturas/", {"archivo": [SimpleUploadedFile(nombre, xml, content_type="text/xml")], "sentido": "", "desde": "", "hasta": ""},
                      follow=True)

    def prop(self, referencia, periodo=ENE, empresa=None, nombre="aux_norte"):
        with self.en(nombre, periodo=periodo, empresa=empresa):
            return Propuesta.objects.exclude(estado="obsoleta").get(referencia=referencia)

    def validar_en_pantalla(self, c, base, referencia, periodo=ENE, empresa=None, nombre="aux_norte"):
        """«Validar esta póliza»: se abre la ficha de UNA propuesta y se envía lo que esa ficha trae oculto. Devuelve (ficha, respuesta)."""
        ficha = c.get(f"{base}/bandeja/", {"p": self.prop(referencia, periodo, empresa, nombre).id})
        r = c.post(f"{base}/bandeja/validar/", {"propuesta_id": self.oculto(ficha, "propuesta_id"), "huella_vista": self.oculto(ficha, "huella_vista"),
                                                "abierta": self.oculto(ficha, "abierta")}, follow=True)
        return ficha, r

    def aplicar(self, mov, fecha, banco, aplicaciones, periodo=ENE, empresa=None, nombre="aux_norte"):
        """Movimiento identificado: layout confirmado → propuesta con IVA proporcional → contabilizar(). Devuelve (resultado, propuesta)."""
        empresa = empresa or self.sno
        with self.en(nombre, periodo=periodo, empresa=empresa):
            pares = [(DocumentoCartera.objects.get(folio=f), D(i)) for f, i in aplicaciones]
            confirmar_layout(mov, [(d.id, i) for d, i in pares], "Layout de identificación bancaria enviado por el cliente")
            p = cartera.propuesta_de_aplicacion(mov, fecha, banco, pares)
            r = contabilizar(p, clave_idem=clave_idempotente(empresa.rfc, p["evento"]["tipo"], mov, 1), huella_vista=huella_propuesta(p),
                             rfc_ruta=empresa.rfc, periodo=periodo)
            return r, p

    def lineas(self, resultado, periodo=ENE, empresa=None):
        with self.en("contador", "contador", periodo, empresa):
            return [(l.cuenta_id, f"{l.debe:.2f}", f"{l.haber:.2f}") for l in PolizaLinea.objects.filter(poliza_id=resultado.poliza_id).order_by("renglon")]

    def doc(self, folio, periodo=ENE, empresa=None):
        with self.en("contador", "contador", periodo, empresa):
            return DocumentoCartera.objects.get(folio=folio)

    def control(self, empresa=None):
        """RQ-19: subcuentas de tercero que no coinciden con la suma de sus documentos (debe estar vacío)."""
        with self.en("contador", "contador", empresa=empresa):
            return [c for c in cartera.verificar_control() if not c["coincide"]]

    def rechazo(self, fn):
        try:
            fn()
        except Rechazo as e:
            return e.codigo, e.mensaje
        return None, None

    def imprimir_estado(self, e):
        self.stdout.write(f"      {e['tercero'].nombre} · estado de cuenta · Saldo al {e['corte']:%d/%m/%Y} · {e['moneda']}")
        self.stdout.write(f"      {fm(e['saldo']):>12} saldo total = cuenta {e['cuenta']}   {fm(e['vencido']):>10} vencido   "
                          f"{len(e['abiertas'])} documentos abiertos   {'✓ coincide con el layout y con el mayor' if e['coincide'] else '✗ NO coincide'}")
        fila = "      {:<8}{:>7}{:>7}{:>12}{:>12}{:>12}{:>11}  {:<22}{}"
        self.stdout.write(fila.format("Factura", "Emisión", "Vence", "Total", "Cobrado", "Insoluto", "IVA pend.", "REP", "Estado"))
        for f in e["filas"]:
            d = f.doc
            self.stdout.write(fila.format(d.folio, f"{d.fecha:%d/%m}", f"{d.vence:%d/%m}" if d.vence else "—", fm(d.total), fm(f.aplicado), fm(f.saldo),
                                          fm(f.iva_pendiente), f.estado_fiscal, f.estado))
            for x in f.efectos:
                a = x.aplicacion
                self.stdout.write(f"        {d.folio} · {x.descripcion}{' · ' + a.mov_id if a.mov_id else ''} · {a.fecha_efecto:%d/%m} · póliza {a.poliza.folio}"
                                  f"   {fm(a.importe)}" + (f" ({x.leyenda_iva}: {fm(a.iva_trasladado)})" if x.leyenda_iva else ""))
        for f in e["anticipos"]:
            self.stdout.write(f"      Anticipo {f.doc.folio} · {f.doc.fecha:%d/%m} · {fm(f.doc.total)} · por aplicar {fm(f.saldo)} · {f.estado_financiero}")

    # ══════════════════════════════════════════════════════════════════════ Recorrido
    def recorrido(self):
        u = self.escenario()
        aux, con, fran = self.cliente(u["aux_norte"]), self.cliente(u["contador"]), self.cliente(u["francisco"])
        P = p1()
        pol = {}

        # ───────────────────────────────────────────────────────────── 1 · diciembre
        self.titulo("1 · Diciembre de 2026 (MX-01): la provisión crea el documento con saldo, vencimiento e IVA por trasladar")
        for clave in ("V-001", "V-002", "G-001"):
            self.cargar(aux, A_DIC, P[clave])
            _, r = self.validar_en_pantalla(aux, A_DIC, clave, DIC)
            pol[clave] = plano(r)
        v1, v2, g1 = (self.doc(f, DIC) for f in ("V-001", "V-002", "G-001"))
        self.ok(all(f"publicada: {k}. Sólo esa." in pol[k] for k in ("V-001", "V-002", "G-001")), "Tres facturas, tres validaciones, tres pólizas (una por una)")
        self.ok((v1.total, v1.insoluto, v1.iva, v1.iva_pendiente, v1.vence, v1.metodo) == (D("12000.00"), D("12000.00"), D("1655.17"), D("1655.17"), date(2027, 1, 1), "PPD"),
                "V-001 nace con saldo 12,000.00, IVA por trasladar 1,655.17 y vence el 01/01 (30 días: parámetro con fuente y vigencia)")
        self.ok((g1.tipo, g1.total, g1.iva_pendiente, g1.cuenta_id) == ("CXP", D("5800.00"), D("800.00"), REGIO), "G-001 nace como pasivo de 5,800.00 con IVA pendiente de pago 800.00")
        cobro, _ = self.aplicar("MB-01", date(2026, 12, 5), BANCO, [("V-002", "11600.00")], DIC)
        pago, _ = self.aplicar("MB-02", date(2026, 12, 10), BANCO, [("G-001", "2900.00")], DIC)
        self.ok(self.lineas(cobro, DIC) == [(BANCO, "11600.00", "0.00"), (IVA_NC, "1600.00", "0.00"), (SASB, "0.00", "11600.00"), (IVA_C, "0.00", "1600.00")],
                "Parcialidad de 11,600.00 a V-002: Bancos + 209 / Clientes + 208 con IVA proporcional", "IVA trasladado a cobrado: 1,600.00 · póliza I-01")
        self.ok(self.lineas(pago, DIC) == [(REGIO, "2900.00", "0.00"), (IVA_PAG, "400.00", "0.00"), (BANCO, "0.00", "2900.00"), (IVA_PEND, "0.00", "400.00")],
                "Pago de 2,900.00 a G-001: el IVA pasa de 119 a 118 en proporción", "400.00 · G-001 queda en 2,900.00")
        self.ok(self.control() == [], "RQ-19: cada subcuenta de tercero coincide con la suma de sus documentos")

        # ───────────────────────────────────────────────────────────── 2 · B-22 al 31/12
        self.titulo("2 · Francisco consulta el estado de cuenta de Operadora SASB al 31/12/2026 (prototipo B-22)")
        r = fran.get(f"{A_DIC}/cartera/clientes/{self.sasb_id}/", {"corte": "2026-12-31"})
        pagina_dic = " ".join(r.content.decode().split())
        with self.en("francisco", "socio", DIC):
            e_dic = cartera.estado_de_cuenta(Tercero.objects.get(pk=self.sasb_id), "CXC", date(2026, 12, 31))
            self.imprimir_estado(e_dic)
        self.ok(r.status_code == 200 and all(x in pagina_dic for x in ('<b id="saldo_total">12,400.00</b>', "= cuenta", SASB, '<b id="vencido">0.00</b>',
                                                                       '<b id="abiertos">2</b>', "Coincide con el layout y con el mayor")),
                "B-22: 12,400.00 = cuenta 105-01-001 · vencido 0.00 · 2 documentos abiertos · coincide con el layout y con el mayor")
        self.ok([(f.doc.folio, f.saldo, f.estado_financiero) for f in e_dic["filas"]] == [("V-001", D("12000.00"), "Pendiente"), ("V-002", D("400.00"), "Parcial")],
                "M21 · V-001 = 12,000.00 (Pendiente) y V-002 = 400.00 (Parcial)")
        self.ok("V-002 · parcialidad 1 · MB-01 · 05/12 · póliza" in pagina_dic and "(IVA trasladado a cobrado: 1,600.00)" in pagina_dic and "Falta · vence 05/01" in pagina_dic,
                "La parcialidad se ve con su movimiento, su póliza y su IVA; el REP de V-002 «Falta · vence 05/01»")
        self.ok('id="comparar"' not in pagina_dic and "Marcar en disputa" not in pagina_dic, "Francisco es socio: consulta y exporta; no marca ni carga relaciones")

        # ───────────────────────────────────────────────────────────── 3 · enero (P1)
        self.titulo("3 · Enero de 2027 (perfil P1): cobros, anticipo, factura por el total, egreso de aplicación y nota de crédito")
        self.cargar(aux, A_ENE, P["V-003"])
        ficha = aux.get(f"{A_ENE}/bandeja/", {"p": self.prop("V-003").id})
        aux.post(f"{A_ENE}/bandeja/confirmar-tercero/", {"propuesta_id": self.oculto(ficha, "propuesta_id")}, follow=True)
        _, r = self.validar_en_pantalla(aux, A_ENE, "V-003")
        with self.en():
            self.valle_id = Tercero.objects.get(rfc=MERCADOS_DEL_VALLE[0]).id
        self.ok("publicada: V-003" in plano(r) and self.doc("V-003").cuenta_id == VALLE, "Mercados del Valle se confirma con un clic (105-01-002) y V-003 por 23,200.00 se valida")
        c1, _ = self.aplicar("MB-11", date(2027, 1, 8), BANCO, [("V-001", "12000.00")])
        c2, _ = self.aplicar("MB-12", date(2027, 1, 8), BANCO, [("V-002", "400.00")])
        p2, _ = self.aplicar("MB-14", date(2027, 1, 12), BANCO, [("G-001", "2900.00")])
        self.ok(self.lineas(c1)[1] == (IVA_NC, "1655.17", "0.00") and self.lineas(c2)[1] == (IVA_NC, "55.17", "0.00"),
                "Cobro total de V-001: IVA 1,655.17. Remanente de V-002 (400.00): traslada el IVA que faltaba, 55.17 (DEC-41)")
        self.ok(self.lineas(p2)[1] == (IVA_PAG, "400.00", "0.00") and self.doc("G-001").insoluto == 0, "Pago del resto de G-001: 400.00 de IVA a 118; G-001 queda en 0.00")

        self.cargar(aux, A_ENE, P["AN-01"])
        ficha, r = self.validar_en_pantalla(aux, A_ENE, "AN-01")
        an = self.prop("AN-01")
        self.ok(an.evento_tipo == "ANTICIPO" and 'id="clase_evento">Anticipo de cliente<' in ficha.content.decode()
                and self.lineas(type("R", (), {"poliza_id": an.poliza_id})) == [(BANCO, "5800.00", "0.00"), (ANT, "0.00", "5000.00"), (IVA_C, "0.00", "800.00")],
                "AN-01 (CFDI de anticipo): Bancos 5,800.00 / Anticipos de clientes 5,000.00 + IVA cobrado 800.00", "subcuenta 206-01-001 · póliza I-03")
        self.cargar(aux, A_ENE, P["V-004"])
        self.cargar(aux, A_ENE, P["EG-01"])
        eg = self.prop("EG-01")
        self.ok(eg.pendiente == "V-004 todavía no tiene póliza: valida primero su provisión; la aplicación del anticipo reduce ese documento.",
                "El egreso de aplicación llega antes de validar V-004: se dice qué falta y no se puede validar")
        self.validar_en_pantalla(aux, A_ENE, "V-004")
        ficha, r = self.validar_en_pantalla(aux, A_ENE, "EG-01")
        t = " ".join(ficha.content.decode().split())
        self.ok(all(x in t for x in ("Efecto en cartera", "<b>V-004</b>", ">11,600.00<", "<b>5,800.00</b>", "<b>AN-01</b>")),
                "La ficha del egreso muestra el saldo de V-004 antes (11,600.00) y después (5,800.00) de aplicar el anticipo")
        eg = self.prop("EG-01")
        self.ok(self.lineas(type("R", (), {"poliza_id": eg.poliza_id})) == [(ANT, "5000.00", "0.00"), (IVA_NC, "800.00", "0.00"), (VALLE, "0.00", "5800.00")],
                "Egreso de aplicación (forma de pago 30): Anticipos 5,000.00 + IVA no cobrado 800.00 / Clientes 5,800.00", "nunca contra 402")
        v4 = self.doc("V-004")
        self.ok((v4.insoluto, v4.iva_pendiente, self.doc("AN-01").insoluto) == (D("5800.00"), D("800.00"), D("0.00")),
                "P1 · V-004 queda en 5,800.00 con IVA pendiente 800.00; el anticipo queda aplicado por completo")
        with self.en("contador", "contador"):
            iva = [sum(l.haber - l.debe for l in PolizaLinea.objects.filter(poliza_id=Propuesta.objects.get(referencia=k, estado="validada").poliza_id,
                                                                            cuenta_id__in=(IVA_C, IVA_NC))) for k in ("AN-01", "V-004", "EG-01")]
            ventas_enero = -consultas.saldo("401-00-000", desde=date(2027, 1, 1))
        self.ok(iva == [D("800.00"), D("1600.00"), D("-800.00")] and sum(iva) == D("1600.00") and ventas_enero == D("30000.00"),
                "RQ-28 · IVA del anticipo + IVA del total − IVA del egreso = 800 + 1,600 − 800 = 1,600 (una sola vez)", "ventas de enero 30,000.00: el ingreso no se duplica")

        self.cargar(aux, A_ENE, P["NC-01"])
        ficha, r = self.validar_en_pantalla(aux, A_ENE, "NC-01")
        nc = self.prop("NC-01")
        self.ok(self.lineas(type("R", (), {"poliza_id": nc.poliza_id})) == [(DEV, "1000.00", "0.00"), (IVA_NC, "160.00", "0.00"), (VALLE, "0.00", "1160.00")]
                and self.doc("V-003").insoluto == D("22040.00"),
                "NC-01 sobre V-003 (art. 7 LIVA): Devoluciones 1,000.00 + IVA no cobrado 160.00 / Clientes 1,160.00", "V-003: 23,200.00 → 22,040.00")
        antes = self.conteo_cartera()
        r = self.cargar(aux, A_ENE, P["NC-01"])
        self.ok(self.conteo_cartera() == antes and self.doc("V-003").insoluto == D("22040.00"), "Recargar NC-01.xml: duplicado, 0 efectos; el ajuste no se repite")
        c3, _ = self.aplicar("MB-21", date(2027, 1, 18), BANCO_2, [("V-003", "10000.00")])
        with self.en("contador", "contador"):
            cxc, iva_enero, saldo_209 = consultas.saldo("105-00-000"), -consultas.saldo(IVA_C, desde=date(2027, 1, 1), hasta=date(2027, 1, 31)), -consultas.saldo(IVA_NC)
            pendiente_docs = sum(d.iva_pendiente for d in DocumentoCartera.objects.filter(tipo="CXC"))
            folios = list(Poliza.objects.filter(fecha_economica__gte=date(2027, 1, 1)).order_by("id").values_list("folio", flat=True))
        self.ok(self.lineas(c3)[1] == (IVA_NC, "1379.31", "0.00") and self.doc("V-003").insoluto == D("12040.00"),
                "Cobro parcial de 10,000.00 a V-003 en el banco 2: IVA 1,379.31; V-003 queda en 12,040.00")
        self.ok((cxc, iva_enero) == (D("17840.00"), D("3889.65")), "Cifras del laboratorio P1: CxC total 17,840.00 e IVA trasladado cobrado en enero 3,889.65")
        self.ok(saldo_209 == pendiente_docs == D("2460.69"), "El saldo de 209 (2,460.69) es exactamente el IVA pendiente de los documentos abiertos", "V-003 1,660.69 + V-004 800.00")
        self.ok(folios == ["D-01", "I-01", "I-02", "E-01", "I-03", "D-02", "D-03", "D-04", "I-04"], "Las pólizas de enero llevan los folios del laboratorio", " · ".join(folios))
        self.ok(self.control() == [], "RQ-19 después de las 14 validaciones: submayor = mayor en todas las subcuentas")

        # ───────────────────────────────────────────────────────────── 4 · rechazos
        self.titulo("4 · Lo que el servicio contable rechaza sin escribir nada")
        antes = self.conteo_cartera()
        with self.en():
            v4, v3 = DocumentoCartera.objects.get(folio="V-004"), DocumentoCartera.objects.get(folio="V-003")
            contra_402 = propuesta("diario", "2027-01-20", "Aplicación de anticipo mal registrada", ("APLICACION_ANTICIPO", "demo-v29", 1, "EG-99"),
                                   [linea(DEV, debe="1000.00"), linea(IVA_NC, debe="160.00"), linea(VALLE, haber="1160.00", documento="V-004")],
                                   evidencia="CFDI de egreso",
                                   aplicaciones=[dict(documento_id=v4.id, importe="1160.00", tercero_id=v4.tercero_id, clase="anticipo", iva="160.00")])
            v29 = self.rechazo(lambda: contabilizar(contra_402, clave_idem=clave_idempotente(SNO, "DEMO", "v29"), huella_vista=huella_propuesta(contra_402),
                                                    rfc_ruta=SNO, periodo=ENE))
            suelto = propuesta("ingreso", "2027-01-20", "Depósito a la subcuenta del cliente sin documento", ("MANUAL", "demo-rq19", 1),
                               [linea(BANCO, debe="500.00"), linea(VALLE, haber="500.00")], evidencia="Estado de cuenta")
            rq19 = self.rechazo(lambda: contabilizar(suelto, clave_idem=clave_idempotente(SNO, "DEMO", "rq19"), huella_vista=huella_propuesta(suelto),
                                                     rfc_ruta=SNO, periodo=ENE))
            confirmar_layout("MB-30", [(v3.id, D("2000.00"))], "Layout del cliente")
            inventado = propuesta("ingreso", "2027-01-25", "Cobro con IVA inventado", ("COBRO", "MB-30", 1, "MB-30"),
                                  [linea(BANCO, debe="2000.00"), linea(IVA_NC, debe="300.00"), linea(VALLE, haber="2000.00", documento="V-003"),
                                   linea(IVA_C, haber="300.00")], evidencia="Movimiento MB-30",
                                  aplicaciones=[dict(documento_id=v3.id, importe="2000.00", tercero_id=v3.tercero_id, mov_id="MB-30", clase="cobro", iva="300.00")])
            dec41 = self.rechazo(lambda: contabilizar(inventado, clave_idem=clave_idempotente(SNO, "DEMO", "dec41"), huella_vista=huella_propuesta(inventado),
                                                      rfc_ruta=SNO, periodo=ENE))
        self.ok(v29 == ("C10", "La aplicación de un anticipo no se registra contra devoluciones y descuentos (402): reduciría el ingreso dos veces (V-29)."),
                "V-29 · Egreso de aplicación contra 402 → rechazo", f"{v29[0]} · {v29[1]}")
        self.ok(rq19 == ("C10", "La subcuenta 105-01-002 quedaría en 17,340.00 y sus documentos suman 17,840.00 (RQ-19)."),
                "RQ-19 · Mover la subcuenta de un cliente sin documento → rechazo", f"{rq19[0]} · {rq19[1]}")
        self.ok(dec41 == ("C10", "IVA de la aplicación a V-003: corresponde 275.86, no 300.00 (DEC-41)."),
                "DEC-41 · Un cobro con IVA que no es el proporcional → rechazo", f"{dec41[0]} · {dec41[1]}")
        grande = xml_cfdi(uuid=uuid_sintetico("demo-f03a/NC-09"), emisor=(SNO, NOMBRES[SNO]), receptor=MERCADOS_DEL_VALLE, fecha="2027-01-27T10:00:00",
                          serie="NC", folio="09", tipo="E", metodo="PUE", forma="15", relacionados=[("01", P["uuid"]["V-004"])],
                          conceptos=[concepto("Bonificación mayor al saldo", "6000.00")])
        self.cargar(aux, A_ENE, ("NC-09.xml", grande))
        nc9 = self.prop("NC-09")
        ficha = aux.get(f"{A_ENE}/bandeja/", {"p": nc9.id})
        self.ok(nc9.pendiente.startswith("NC-09 por 6,960.00 excede el saldo de V-004 (5,800.00): aclaración") and re.search(r'id="btn_validar"[^>]*disabled', ficha.content.decode()),
                "M24 · NC mayor que el saldo → aclaración (saldo a favor o devolución con soporte); el botón de validar queda deshabilitado")
        self.ok(self.conteo_cartera() == antes, "Ninguno de los cuatro escribió una póliza, una aplicación ni un saldo")

        # ───────────────────────────────────────────────────────────── 5 · dos fechas
        self.titulo("5 · Francisco consulta el mismo estado de cuenta a dos fechas (RQ-32: efectos fechados)")
        r_dic = fran.get(f"{A_ENE}/cartera/clientes/{self.sasb_id}/", {"corte": "2026-12-31"})
        r_ene = fran.get(f"{A_ENE}/cartera/clientes/{self.sasb_id}/", {"corte": "2027-01-31"})
        t_dic, t_ene = " ".join(r_dic.content.decode().split()), " ".join(r_ene.content.decode().split())
        with self.en("francisco", "socio"):
            sasb = Tercero.objects.get(pk=self.sasb_id)
            otra_vez = cartera.estado_de_cuenta(sasb, "CXC", date(2026, 12, 31))
            e_ene = cartera.estado_de_cuenta(sasb, "CXC", date(2027, 1, 31))
            self.imprimir_estado(otra_vez)
            self.stdout.write("")
            self.imprimir_estado(e_ene)
        igual = lambda e: [(f.doc.folio, f.saldo, f.iva_pendiente, f.estado, len(f.efectos)) for f in e["filas"]]
        self.ok('<b id="saldo_total">12,400.00</b>' in t_dic and "MB-11" not in t_dic and igual(otra_vez) == igual(e_dic) and otra_vez["coincide"],
                "Al 31/12/2026 sigue en 12,400.00: los cobros de enero no cambian el estado de cuenta de diciembre")
        self.ok('<b id="saldo_total">0.00</b>' in t_ene and "V-001 · parcialidad 1 · MB-11 · 08/01" in t_ene and "V-002 · parcialidad 2 · MB-12 · 08/01" in t_ene
                and e_ene["coincide"] and not e_ene["abiertas"], "Al 31/01/2027: 0.00, con las parcialidades de enero y ambos documentos «Pagada»")
        r = fran.get(f"{A_ENE}/cartera/clientes/{self.sasb_id}/exportar.csv", {"corte": "2027-01-31"})
        self.ok(r.status_code == 200 and SNO in r["Content-Disposition"] and SNO in r.content.decode("utf-8-sig"),
                "«Exportar estado de cuenta» lleva el RFC en el nombre y en el contenido, y queda en la bitácora", r["Content-Disposition"].split("=")[1][:64])

        # ───────────────────────────────────────────────────────────── 6 · IVA proporcional
        self.titulo("6 · El contador revisa el IVA proporcional de cada aplicación (DEC-41 · RQ-41)")
        r = con.get(f"{A_ENE}/cartera/clientes/{self.valle_id}/", {"corte": "2027-01-31"})
        t_valle = " ".join(r.content.decode().split())
        with self.en("contador", "contador"):
            apls = list(Aplicacion.objects.select_related("documento", "poliza").order_by("documento__fecha", "documento_id", "id"))
            fila = "      {:<7}{:<10}{:<8}{:<7}{:>12}{:>11}{:>14}"
            self.stdout.write(fila.format("Docto.", "Clase", "Mov.", "Póliza", "Importe", "IVA", "IVA pendiente"))
            pendiente = {}
            for a in apls:
                d = a.documento
                pendiente[d.id] = pendiente.get(d.id, d.iva) - a.iva_trasladado
                self.stdout.write(fila.format(d.folio, a.clase, a.mov_id or "—", a.poliza.folio, fm(a.importe), fm(a.iva_trasladado), fm(pendiente[d.id])))
            ivas = {(a.documento.folio, a.clase, a.mov_id): a.iva_trasladado for a in apls}
            cuadra = all(pendiente[d.id] == d.iva_pendiente for d in DocumentoCartera.objects.filter(pk__in=list(pendiente)))
        self.ok(ivas[("V-002", "cobro", "MB-01")] + ivas[("V-002", "cobro", "MB-12")] == D("1655.17") == ivas[("V-001", "cobro", "MB-11")],
                "V-002: 1,600.00 + 55.17 = 1,655.17, el IVA completo del documento; la que liquida traslada el remanente", "ningún centavo se queda en 209")
        self.ok(ivas[("V-003", "nota", None)] == D("160.00") and ivas[("V-003", "cobro", "MB-21")] == D("1379.31") and ivas[("V-004", "anticipo", None)] == D("800.00"),
                "V-003: nota 160.00 y parcialidad 1,379.31 (10,000 × 3,200 / 23,200). V-004: 800.00 con el anticipo")
        self.ok(cuadra, "En cada documento: IVA − Σ IVA de sus aplicaciones = IVA pendiente (RQ-41)")
        self.ok(all(x in t_valle for x in ('<b id="saldo_total">17,840.00</b>', "(IVA trasladado a cobrado: 1,379.31)", "(IVA disminuido (art. 7 LIVA): 160.00)",
                                           "(IVA ya cobrado con el anticipo: 800.00)", "Anticipos del cliente", ">Aplicado total<")),
                "La pantalla de Mercados del Valle lo muestra: 17,840.00, cada aplicación con su IVA y el anticipo «Aplicado total»")

        # ───────────────────────────────────────────────────────────── 7 · reportes, disputa, comparación
        self.titulo("7 · Antigüedad, PPD sin REP, disputa y comparación externa por UUID")
        with self.en("contador", "contador"):
            a31, a_mar = cartera.antiguedad("CXC", date(2027, 1, 31)), cartera.antiguedad("CXC", date(2027, 3, 10))
            sin_rep = sorted(f.doc.folio for f in cartera.antiguedad("CXC", date(2027, 2, 6))["sin_rep"])
        self.ok((a31["total"], a31["vencido"], a_mar["vencido"], a_mar["tramos"]) == (D("17840.00"), D("0.00"), D("17840.00"), [D("5800.00"), D("12040.00"), D("0.00"), D("0.00")]),
                "Antigüedad: al 31/01 nada vencido; al 10/03 V-004 está en 0–30 (5,800.00) y V-003 en 31–60 (12,040.00)")
        self.ok(sin_rep == ["V-001", "V-002", "V-003"], "«PPD cobradas sin REP» al 06/02: V-001, V-002 y V-003 (pasó el día 5 del mes siguiente al cobro)")
        self.cargar(aux, A_DIC, P["P-002"])
        with self.en("contador", "contador"):
            v2 = cartera.estado_de_cuenta(Tercero.objects.get(pk=self.sasb_id), "CXC", date(2027, 1, 6))["filas"][1]
        self.ok(v2.estado_fiscal == "Completo" and self.prop_o_none("P-002") is None, "Llega el REP P-002 por 11,600.00: el eje fiscal de V-002 al 06/01 pasa a «Completo»; un REP no genera póliza")
        v4 = self.doc("V-004")
        saldo_antes = (v4.insoluto, v4.iva_pendiente)
        r = aux.post(f"{A_ENE}/cartera/documento/{v4.id}/disputa/", {"accion": "poner", "motivo": "El cliente reclama el alcance del proyecto", "corte": "2027-01-31"}, follow=True)
        v4 = self.doc("V-004")
        self.ok("V-004 quedó en disputa. Su saldo no cambia." in plano(r) and (v4.insoluto, v4.iva_pendiente) == saldo_antes,
                "El auxiliar marca V-004 «en disputa»: el eje comercial cambia; el saldo y el IVA, no (A45: tres ejes independientes)")
        self.ok(fran.post(f"{A_ENE}/cartera/documento/{v4.id}/disputa/", {"accion": "retirar", "motivo": "Lo quito yo"}).status_code == 403,
                "Francisco (socio) no puede retirar la disputa: 403")
        relacion = ("uuid,folio,saldo\n" + f"{P['uuid']['V-003']},V-003,12040.00\n{P['uuid']['V-004']},V-004,11600.00\n"
                    f"{uuid_sintetico('demo-f03a/agente/V-999')},V-999,2500.00\n").encode()
        r = aux.post(f"{A_ENE}/cartera/clientes/comparar/", {"tercero_id": self.valle_id, "corte": "2027-01-31",
                                                             "archivo": SimpleUploadedFile("agente_cobranza_enero.csv", relacion, content_type="text/csv")}, follow=True)
        with self.en("contador", "contador"):
            comp = ComparacionExterna.objects.get()
            polizas = Poliza.objects.count()
        for d in comp.detalle:
            self.stdout.write(f"      {d['folio'] or d['folio_externo']:<7} despacho {d['saldo_despacho'] or '—':>10} · agente {d['saldo_externo'] or '—':>10} · {d['nombre']}"
                              + (f" · {d['tratamiento']}" if d["tratamiento"] else ""))
        self.ok([(d["folio"] or d["folio_externo"], d["clase"]) for d in comp.detalle] == [("V-003", "coincide"), ("V-004", "importe_distinto"), ("V-999", "no_registrada_por_nosotros")]
                and "1 coinciden" in plano(r), "Comparación por UUID: V-003 coincide; V-004 «importe distinto» (ellos 11,600.00; nosotros 5,800.00); V-999 «no registrada por nosotros»")
        r = aux.post(f"{A_ENE}/cartera/clientes/comparar/", {"tercero_id": self.valle_id, "corte": "2027-01-31",
                                                             "archivo": SimpleUploadedFile("agente_cobranza_enero.csv", relacion, content_type="text/csv")}, follow=True)
        with self.en("contador", "contador"):
            self.ok(ComparacionExterna.objects.count() == 1 and Poliza.objects.count() == polizas and "0 efectos" in plano(r),
                    "Repetir la misma relación: 0 efectos. Comparar nunca toca el libro")

        # ───────────────────────────────────────────────────────────── 8 · Cumbres
        self.titulo("8 · Mantenimiento Industrial Cumbres: NC-02 de diciembre V4 y F7 (dos operadores sobre el mismo saldo)")
        cum = self.cliente(u["aux_cumbres"])
        N = nc02()
        self.cargar(cum, B_DIC, N["A-103"])
        ficha = cum.get(f"{B_DIC}/bandeja/", {"p": self.prop("A-103", DIC, self.mic, "aux_cumbres").id})
        cum.post(f"{B_DIC}/bandeja/confirmar-tercero/", {"propuesta_id": self.oculto(ficha, "propuesta_id")}, follow=True)
        self.validar_en_pantalla(cum, B_DIC, "A-103", DIC, self.mic, "aux_cumbres")
        self.cargar(cum, B_DIC, N["NC-02"])
        self.validar_en_pantalla(cum, B_DIC, "NC-02", DIC, self.mic, "aux_cumbres")
        a103 = self.doc("A-103", DIC, self.mic)
        self.ok((a103.total, a103.insoluto, a103.iva_pendiente) == (D("3480.00"), D("2900.00"), D("400.00")), "M24 · NC-02 por 580.00 deja A-103 (3,480.00) en 2,900.00")
        antes = self.conteo_cartera(self.mic)
        self.cargar(cum, B_DIC, N["NC-02"])
        self.ok(self.conteo_cartera(self.mic) == antes and self.doc("A-103", DIC, self.mic).insoluto == D("2900.00"), "Segunda carga de NC-02.xml: 0 efectos")
        v80 = xml_cfdi(uuid=uuid_sintetico("demo-f03a/V-080"), emisor=(MIC, NOMBRES[MIC]), receptor=("EPA140203RT5", "EMPACADORA PALMAS"), fecha="2026-12-08T10:00:00",
                       serie="V", folio="080", conceptos=[concepto("Mantenimiento mayor a línea de empaque", "8620.69", iva="1379.31")])
        self.cargar(cum, B_DIC, ("V-080.xml", v80))
        self.validar_en_pantalla(cum, B_DIC, "V-080", DIC, self.mic, "aux_cumbres")
        with self.en("aux_cumbres", periodo=DIC, empresa=self.mic):
            d80 = DocumentoCartera.objects.get(folio="V-080")
            cobros = {}
            for mov in ("MB-0230", "MB-0231"):                              # los dos operadores preparan contra el saldo completo
                confirmar_layout(mov, [(d80.id, D("8000.00"))], "Layout del cliente")
                cobros[mov] = cartera.propuesta_de_aplicacion(mov, date(2026, 12, 15), BANCO, [(d80, "8000.00")])
            primero = contabilizar(cobros["MB-0230"], clave_idem=clave_idempotente(MIC, "COBRO", "MB-0230", 1), huella_vista=huella_propuesta(cobros["MB-0230"]),
                                   rfc_ruta=MIC, periodo=DIC)
        with self.en("contador", "contador", DIC, self.mic):
            f7 = self.rechazo(lambda: contabilizar(cobros["MB-0231"], clave_idem=clave_idempotente(MIC, "COBRO", "MB-0231", 1),
                                                   huella_vista=huella_propuesta(cobros["MB-0231"]), rfc_ruta=MIC, periodo=DIC))
        self.ok(primero.nuevo and f7 == ("C10", "Saldo 2,000.00 < 8,000.00; partida V-080.") and self.doc("V-080", DIC, self.mic).insoluto == D("2000.00"),
                "F7 · Dos operadores aplican 8,000.00 a V-080 (10,000.00): gana el primero; el segundo recibe C10", f"{f7[0]} · {f7[1]}")
        self.ok(self.control(self.mic) == [] and self.control() == [], "RQ-19 en las dos empresas: submayor = mayor")

        # ───────────────────────────────────────────────────────────── 9 · aislamiento, barreras e integridad
        self.titulo("9 · Aislamiento por empresa, barreras de la base e integridad")
        self.ok(cum.get(f"{A_ENE}/cartera/clientes/").status_code == 404 and cum.get(f"{B_DIC}/cartera/clientes/{self.valle_id}/").status_code == 404,
                "El auxiliar de Cumbres no ve la cartera de Servicios Norte, ni por la ruta ni por identificador (404)")
        with self.en("aux_cumbres", periodo=DIC, empresa=self.mic):
            folios_mic = sorted(DocumentoCartera.objects.values_list("folio", flat=True))
        self.ok(folios_mic == ["A-103", "V-080"], "La cartera de Cumbres sólo tiene sus documentos", ", ".join(folios_mic))
        negados = 0
        with self.en():
            for sql in ("UPDATE documento_cartera SET insoluto = 0", "UPDATE aplicacion SET importe = 1", "DELETE FROM comparacion_externa",
                        "INSERT INTO aplicacion (documento_id, poliza_id, importe, fecha_efecto) VALUES (1, 1, 1, now())"):
                try:
                    with transaction.atomic(), connection.cursor() as c:
                        c.execute(sql)
                except DatabaseError:
                    negados += 1
        self.ok(negados == 4, "El rol web no puede escribir documentos, aplicaciones ni comparaciones: sólo el servicio contable mueve la cartera")
        with self.en("contador", "contador"):
            cuadra = consultas.balanza(DIC, 1).cuadra and consultas.balanza(ENE, 1).cuadra and consultas.verificar_saldos() == []
            cadena = bit.verificar()
            eventos = set(Bitacora.objects.values_list("evento", flat=True))
        self.ok(cuadra, "La balanza de diciembre y la de enero cuadran, y los saldos coinciden con las líneas")
        self.ok(cadena["ok"] and {"COMPARACION_EXTERNA", "CARTERA_DISPUTA", "LAYOUT_CONFIRMADO", "EXPORTACION", "TERCERO_ROL"} <= eventos,
                "La bitácora encadenada está íntegra y registra layout, disputa, comparación y exportación", f"{cadena['total']} eventos")

        # ───────────────────────────────────────────────────────────── para recorrerlo a mano
        nc3 = xml_cfdi(uuid=uuid_sintetico("demo-f03a/NC-03"), emisor=(SNO, NOMBRES[SNO]), receptor=MERCADOS_DEL_VALLE, fecha="2027-01-29T10:00:00",
                       serie="NC", folio="03", tipo="E", metodo="PUE", forma="15", relacionados=[("01", P["uuid"]["V-004"])],
                       conceptos=[concepto("Descuento por pronto pago sobre V-004", "500.00")])
        self.cargar(aux, A_ENE, ("NC-03.xml", nc3))
        self.ok(self.prop("NC-03").pendiente == "", "Queda NC-03 (580.00 sobre V-004) lista en «Por validar» de enero para recorrerla a mano")

    def conteo_cartera(self, empresa=None):
        with self.en("contador", "contador", empresa=empresa):
            return (Poliza.objects.count(), PolizaLinea.objects.count(), Aplicacion.objects.count(), DocumentoCartera.objects.count(),
                    str(sum(d.insoluto for d in DocumentoCartera.objects.all())))

    def prop_o_none(self, referencia):
        with self.en():
            return Propuesta.objects.exclude(estado="obsoleta").filter(referencia=referencia).first()
