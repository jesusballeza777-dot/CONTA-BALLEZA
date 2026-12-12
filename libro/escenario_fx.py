"""Dólares (F04FX · biblia §9 · laboratorio USD-01 y P3 «Tecnología Regia»), por el camino real y con datos sintéticos.

Dos recorridos que usan las pruebas de F04FX y `make demo-f04fx`. Cada póliza pasa por `contabilizar()` con la decisión
de una persona, una por una: el auxiliar valida provisiones, cobros y pagos; el contador registra los tipos de cambio y
valida cada valuación. Aquí no hay atajos al diario.

USD-01 · un pasivo de USD 1,000 a 17.00; pago de USD 600 por 10,440.00 (pérdida realizada 240.00); valuación al 31/12 a
         17.70 (pérdida 280.00, pasivo 7,080.00); en enero, pago de USD 400 por 7,020.00 (utilidad 60.00) → pasivo 0.00.
         Invariante: 240 + 280 − 60 = 460.00 = (10,440 + 7,020) − 17,000.
P3     · enero 2027 con banco en dólares: USD 9,408 valuados en 166,521.60; resultado 204,974.53; flujo de operación
         115,050.40, inversión (20,000.00) y efecto por cambios en el valor del efectivo 4,103.20. Febrero liquida todo.
"""
from datetime import date
from decimal import Decimal as D

from despacho.contexto import contexto_empresa

from . import bancos, clasificacion, dolares, preparacion, terceros
from .contabilidad import clave_idempotente, contabilizar, huella_propuesta, linea, propuesta
from .ingesta import registrar_cfdi
from .models import CuentaBancaria, DocumentoCartera, MovimientoBancario, Propuesta, Tercero, Valuacion
from .sintetico import NOMBRES, concepto, estado_csv, uuid_sintetico, xml_cfdi

DIC, ENE, FEB = "2026-12", "2027-01", "2027-02"
BM, BU, CAPITAL = "102-01-001", "102-02-001", "301-01-000"
CXC_USD, CXP_USD = "105-02-001", "201-02-001"            # primera subcuenta bajo las cuentas de control en dólares
CXC_USD_2 = "105-02-002"
V, I9, I8, A8, A9 = "401-01-000", "209-01-000", "208-01-000", "118-01-000", "119-01-000"
SOFTWARE, DEPRECIACION, ANTICIPADOS, EQUIPO, DEP_ACUM = "601-08-000", "601-13-000", "173-01-000", "156-01-000", "171-07-000"
PERDIDA, UTILIDAD = "701-01-000", "702-01-000"
HOSTING = ("XEXX010101000", "Hosting Global LLC")
NORTHWIND = ("NTM150610AB1", "NORTHWIND TRADING DE MEXICO")
BORDERLINE = ("BLO160712CD2", "BORDERLINE LOGISTICS")
CLOUD = ("CSM170813EF3", "CLOUD SERVICES MONTERREY")
DOF = "DOF del día hábil siguiente a su determinación"


class Recorrido:
    """Atajos de un recorrido: cada método abre el contexto de la empresa con quien decide."""

    def __init__(self, empresa, contador, auxiliar, fiscalista=None, tras_validar=None):
        self.empresa, self.contador, self.auxiliar, self.fiscalista, self.tras = empresa, contador, auxiliar, fiscalista, tras_validar
        self.rfc = empresa.rfc
        self.polizas = {}

    def en(self, rol="auxiliar", periodo=ENE):
        quien = {"contador": self.contador, "auxiliar": self.auxiliar, "fiscalista": self.fiscalista}[rol]
        return contexto_empresa(self.empresa, quien, rol, periodo)

    def hecho(self, nombre, r):
        self.polizas[nombre] = r
        if self.tras is not None:
            self.tras()
        return r

    def tipo(self, fecha, valor, periodo=ENE, finalidad="contable", rol="contador", **kw):
        with self.en(rol, periodo):
            return dolares.registrar_tipo("USD", fecha, valor, finalidad=finalidad, referencia=kw.pop("referencia", DOF), **kw)

    def directa(self, nombre, tipo, fecha, concepto_, evento, lineas, periodo=ENE, rol="auxiliar", evidencia="CFDI o papel de trabajo firmado", **extra):
        with self.en(rol, periodo):
            p = propuesta(tipo, fecha, concepto_, evento, lineas, evidencia=evidencia, **extra)
            r = contabilizar(p, clave_idem=clave_idempotente(self.rfc, evento[0], evento[1], 1), huella_vista=huella_propuesta(p),
                             rfc_ruta=self.rfc, periodo=periodo)
            return self.hecho(nombre, r)

    def entra(self, nombre, xml, periodo=ENE):
        with self.en("auxiliar", periodo):
            return registrar_cfdi(nombre, xml)

    def confirma(self, rfc, rol, periodo=ENE):
        """El tercero que propuso el CFDI queda activo con su subcuenta en dólares."""
        with self.en("auxiliar", periodo):
            t = Tercero.objects.get(rfc=rfc)
            tr = terceros.confirmar_tercero(t, rol, "USD")
            preparacion.actualizar_del_tercero(t)
            return tr

    def valida(self, nombre, referencia, periodo=ENE):
        with self.en("auxiliar", periodo):
            prop = Propuesta.objects.exclude(estado="obsoleta").select_related("documento", "documento__tercero").get(referencia=referencia)
            prop = preparacion.preparar(prop.documento) or prop
            assert not prop.pendiente, f"{referencia}: {prop.pendiente}"
            r = contabilizar(prop.contenido, clave_idem=prop.clave_idem, huella_vista=prop.hash, rfc_ruta=self.rfc, periodo=periodo)
            preparacion.actualizar_relacionados(prop.documento)
            return self.hecho(nombre, r)

    def importa(self, cuenta, nombre, movs, saldo_ini, periodo=ENE, **kw):
        with self.en("auxiliar", periodo):
            return bancos.importar_corte(CuentaBancaria.objects.get(cuenta_id=cuenta), nombre, estado_csv(movs, saldo_ini, **kw))

    def identifica(self, mov_id, naturaleza, aplicaciones=(), desglose=(), periodo=ENE, evidencia="Aviso de pago con la relación de facturas", **kw):
        with self.en("auxiliar", periodo):
            pares = [(DocumentoCartera.objects.get(folio=f), D(i)) for f, i in aplicaciones]
            return bancos.identificar(MovimientoBancario.objects.get(mov_id=mov_id), naturaleza, aplicaciones=pares, desglose=desglose,
                                      evidencia=evidencia, **kw)

    def publica(self, nombre, prop, periodo=ENE, rol="auxiliar"):
        """Una propuesta, su huella, una decisión: lo que hace «Validar esta póliza»."""
        with self.en(rol, periodo):
            prop = Propuesta.objects.get(pk=prop.pk)
            assert not prop.pendiente, prop.pendiente
            r = contabilizar(prop.contenido, clave_idem=prop.clave_idem, huella_vista=prop.hash, rfc_ruta=self.rfc, periodo=periodo)
            return self.hecho(nombre, r)

    def cuota(self, nombre, periodo, activo=None, rol="contador"):
        """F06A · el contador valida la cuota de depreciación de UN activo en el mes, con la huella que vio."""
        from . import activos
        with self.en(rol, periodo):
            a = activo or self.laptop
            q = next(x for x in activos.cuotas(periodo) if x.activo.id == a.id)
            return self.hecho(nombre, activos.validar_cuota(periodo, a.id, q.huella, self.rfc))

    def banco(self, nombre, mov_id, naturaleza, periodo=ENE, **kw):
        """Identifica el movimiento con su layout y valida su propuesta: una póliza."""
        return self.publica(nombre, self.identifica(mov_id, naturaleza, periodo=periodo, **kw).propuesta, periodo)

    def partida(self, periodo, referencia):
        with self.en("contador", periodo):
            return next(p for p in dolares.partidas(periodo) if p.referencia == referencia)

    def valua(self, nombre, periodo, referencia, rol="contador"):
        """El contador valida UNA valuación: la de la partida que ve, con su huella."""
        with self.en(rol, periodo):
            p = next(x for x in dolares.partidas(periodo) if x.referencia == referencia)
            r = dolares.validar_valuacion(periodo, p.clave, p.huella, self.rfc)
            return self.hecho(nombre, r)

    def revierte(self, nombre, periodo, referencia):
        with self.en("contador", periodo):
            x = next(r for r in dolares.reversiones(periodo) if r["referencia"] == referencia)
            r = dolares.revertir_valuacion(periodo, x["valuacion"].id, x["huella"], self.rfc)
            return self.hecho(nombre, r)


def _banco(cuenta, banco, alias, terminacion):
    return CuentaBancaria.objects.filter(cuenta_id=cuenta).first() or bancos.alta_cuenta_bancaria(cuenta, banco, alias, terminacion)


# ══════════════════════════════════════════════════════════════════════════════ USD-01
def usd01(empresa, contador, auxiliar, hasta="enero", con_reversion=False, tras_validar=None):
    """USD-01 en `empresa` (con catálogo y mapa aprobado). `hasta`: «pago» · «valuacion» · «enero».
    Devuelve el recorrido (sus pólizas por nombre) para que la prueba o la demo sigan desde ahí."""
    k = Recorrido(empresa, contador, auxiliar, tras_validar=tras_validar)
    with k.en("contador", DIC):
        dolares.habilitar_moneda("USD")
        t = terceros.alta_tercero(rfc=HOSTING[0], nombre=HOSTING[1], roles=(), residencia="USA", id_fiscal="98-7654321")
        terceros.confirmar_tercero(t, "proveedor", "USD")
        _banco(BM, "BBVA", "BBVA ···4471", "4471")
        if con_reversion:
            dolares.definir_politica(True, "Política contable de la empresa: valuación con reversión el día 1 (DEC-37)", date(2026, 12, 1))
    k.tercero_id = t.id
    k.directa("apertura", "apertura", date(2026, 12, 1), "Saldos iniciales", ("APERTURA", "usd01", 1),
              [linea(BM, debe="50000.00"), linea(CAPITAL, haber="50000.00")], DIC, rol="contador", evidencia="Balanza firmada")
    # El 05/12/2026 es sábado: el contador dice de qué día hábil es el tipo que se usa (N-11).
    k.tipo(date(2026, 12, 5), "17.0000", DIC, determinacion=date(2026, 12, 4))
    fx = dict(moneda="USD", importe_original="1000.00", tipo_cambio="17.000000", tc_fuente="FIX")
    k.directa("pasivo", "diario", date(2026, 12, 5), "USD-01 Hosting Global LLC · USD 1,000.00 a 17.00", ("PROVISION", "usd-01", 1, "USD-01"),
              [linea(SOFTWARE, debe="17000.00", **fx), linea(CXP_USD, haber="17000.00", documento="USD-01", **fx)], DIC,
              evidencia="Invoice USD-01 del proveedor extranjero",
              altas=[dict(tipo="CXP", folio="USD-01", tercero_id=t.id, cuenta=CXP_USD, total="17000.00", total_original="1000.00")])
    k.importa(BM, "bbva_2026-12.csv", [("FX-0101", "2026-12-15", "SPEI ENVIADO HOSTING GLOBAL USD 600.00", "10440.00", "0")], "50000.00", DIC,
              fecha_ini="2026-12-01", fecha_fin="2026-12-31")
    k.banco("pago", "FX-0101", "pago", DIC, aplicaciones=[("USD-01", "600.00")])
    if hasta == "pago":
        return k
    k.tipo(date(2026, 12, 31), "17.7000", DIC)
    k.valua("valuacion", DIC, "USD-01")
    if hasta == "valuacion":
        return k
    if con_reversion:
        k.revierte("reversion", ENE, "USD-01")
    k.importa(BM, "bbva_2027-01.csv", [("FX-0201", "2027-01-20", "SPEI ENVIADO HOSTING GLOBAL USD 400.00", "7020.00", "0")], "39560.00", ENE,
              fecha_ini="2027-01-01", fecha_fin="2027-01-31")
    k.banco("liquidacion", "FX-0201", "pago", ENE, aplicaciones=[("USD-01", "400.00")])
    return k


# ══════════════════════════════════════════════════════════════════════════════ P3 · enero y febrero con banco en dólares
def _u(ref):
    return uuid_sintetico(f"P3-FX/{ref}")


def cfdi_p3(rfc_empresa):
    yo = (rfc_empresa, NOMBRES.get(rfc_empresa, "EMPRESA DE PRUEBA"))
    return {
        "V-301": ("V-301.xml", xml_cfdi(uuid=_u("V-301"), emisor=yo, receptor=NORTHWIND, fecha="2027-01-06T10:00:00", serie="V", folio="301", moneda="USD",
                                        conceptos=[concepto("Desarrollo de plataforma, etapa 1", "10000.00")])),
        "C-301": ("C-301.xml", xml_cfdi(uuid=_u("C-301"), emisor=CLOUD, receptor=yo, fecha="2027-01-15T09:00:00", serie="C", folio="301", moneda="USD",
                                        conceptos=[concepto("Suscripción de servicios en la nube", "500.00", clave="43231500")])),
        "V-302": ("V-302.xml", xml_cfdi(uuid=_u("V-302"), emisor=yo, receptor=BORDERLINE, fecha="2027-01-18T10:00:00", serie="V", folio="302", moneda="USD",
                                        conceptos=[concepto("Integración de sistemas", "2000.00")])),
    }


BANCO_USD_ENE = [("U-0101", "2027-01-12", "PAGO LICENCIA ANUAL DE SOFTWARE", "1392.00", "0"),
                 ("U-0102", "2027-01-20", "WIRE IN NORTHWIND TRADING", "0", "5800.00")]
BANCO_MXN_ENE = [("M-0101", "2027-01-14", "COMPRA EQUIPO DE COMPUTO", "23200.00", "0"),
                 ("M-0102", "2027-01-25", "SPEI RECIBIDO BORDERLINE LOGISTICS USD 2320.00", "0", "40832.00")]
BANCO_USD_FEB = [("U-0201", "2027-02-10", "WIRE IN NORTHWIND TRADING", "0", "5800.00")]
BANCO_MXN_FEB = [("M-0201", "2027-02-15", "SPEI ENVIADO CLOUD SERVICES USD 580.00", "10208.00", "0")]
TIPOS_ENE = (("2027-01-06", "17.2000"), ("2027-01-12", "17.3000"), ("2027-01-15", "17.2500"), ("2027-01-18", "17.4000"), ("2027-01-20", "17.5000"))


def p3(empresa, contador, auxiliar, fiscalista=None, hasta="febrero", tras_validar=None, con_activos=False):
    """P3 en `empresa` (con catálogo y mapa aprobado). `hasta`: «documentos» · «enero» (antes de valuar) · «valuacion» · «febrero».

    `con_activos` (F06A): la depreciación de la laptop no se captura a mano; el contador confirma su ficha (48 meses) y
    valida la cuota de cada mes desde «Activos». Las cifras de P3 son las mismas. Con «en_pantalla» el recorrido deja la
    ficha y la cuota de enero a quien lo llama (la demostración las hace en la pantalla) y sigue con `p3_valuacion`."""
    k = Recorrido(empresa, contador, auxiliar, fiscalista, tras_validar)
    k.con_activos = con_activos
    docs = cfdi_p3(empresa.rfc)
    with k.en("contador"):
        dolares.habilitar_moneda("USD")
        clasificacion.cargar_criterios_del_despacho()
        _banco(BM, "BBVA", "BBVA ···1120", "1120")
        _banco(BU, "BBVA", "BBVA Dólares ···7781", "7781")
    # Apertura al 31/12/2026: el banco en dólares entra con sus unidades y el tipo de ese día.
    k.tipo(date(2026, 12, 31), "17.0000")
    k.directa("apertura", "apertura", date(2026, 12, 31), "Saldos iniciales al 31/12/2026", ("APERTURA", "p3", 1),
              [linea(BM, debe="200000.00"), linea(BU, debe="85000.00", moneda="USD", importe_original="5000.00", tipo_cambio="17.000000", tc_fuente="FIX"),
               linea(CAPITAL, haber="285000.00")], rol="contador", evidencia="Balanza firmada al 31/12/2026")
    for dia, valor in TIPOS_ENE:
        k.tipo(date.fromisoformat(dia), valor)
    # ── Reconocimiento: cada CFDI al tipo de su fecha
    k.entra(*docs["V-301"])
    k.confirma(NORTHWIND[0], "cliente")
    k.valida("D-01", "V-301")
    k.entra(*docs["C-301"])
    k.confirma(CLOUD[0], "proveedor")
    k.valida("D-02", "C-301")
    k.entra(*docs["V-302"])
    k.confirma(BORDERLINE[0], "cliente")
    k.valida("D-03", "V-302")
    if hasta == "documentos":
        return k
    # ── Bancos de enero: el de dólares se lee y se concilia en dólares
    k.importa(BU, "bbva_usd_2027-01.csv", BANCO_USD_ENE, "5000.00", fecha_ini="2027-01-01", fecha_fin="2027-01-31")
    k.importa(BM, "bbva_mxn_2027-01.csv", BANCO_MXN_ENE, "200000.00", fecha_ini="2027-01-01", fecha_fin="2027-01-31")
    k.banco("E-01", "U-0101", "otro", desglose=[(ANTICIPADOS, "1200.00", "Licencia anual de software (12 meses)"), (A8, "192.00", "IVA acreditable pagado")],
            evidencia="Factura de la licencia y comprobante del banco")
    k.banco("E-02", "M-0101", "otro", desglose=[(EQUIPO, "20000.00", "Laptop de desarrollo"), (A8, "3200.00", "IVA acreditable pagado")],
            evidencia="Factura del equipo y comprobante del banco")
    k.banco("I-01", "U-0102", "cobro", aplicaciones=[("V-301", "5800.00")])
    k.banco("I-02", "M-0102", "cobro", aplicaciones=[("V-302", "2320.00")])
    # ── Cargos del mes sin moneda extranjera
    fin = date(2027, 1, 31)
    k.directa("D-04", "diario", fin, "Amortización de la licencia anual (1 de 12)", ("AMORTIZACION", "p3-licencia-2027-01", 1),
              [linea(SOFTWARE, debe="1730.00"), linea(ANTICIPADOS, haber="1730.00")], evidencia="Cédula de amortización")
    if con_activos == "en_pantalla":
        pass
    elif con_activos:
        ficha_laptop(k)
        k.cuota("D-05", ENE)
    else:
        k.directa("D-05", "diario", fin, "Depreciación del equipo de cómputo (enero)", ("DEPRECIACION", "p3-laptop-2027-01", 1),
                  [linea(DEPRECIACION, debe="416.67"), linea(DEP_ACUM, haber="416.67")], evidencia="Cédula de depreciación")
    if fiscalista is not None:
        # El tipo fiscal del día del cobro es el publicado en el DOF el día hábil anterior (art. 20 CFF): otro papel.
        k.tipo(date(2027, 1, 20), "17.5000", finalidad="fiscal", rol="fiscalista", referencia="DOF del 19/01/2027")
    if hasta == "enero":
        return k
    p3_valuacion(k)
    if hasta == "valuacion":
        return k
    return p3_febrero(k)


def p3_valuacion(k):
    """Valuación al 31/01/2027 (domingo: se usa el tipo determinado el viernes 29)."""
    k.tipo(date(2027, 1, 31), "17.7000", determinacion=date(2027, 1, 29))
    k.valua("VA-01", ENE, "V-301")
    k.valua("VA-02", ENE, "C-301")
    k.valua("VA-03", ENE, BU)
    return k


def p3_febrero(k):
    """Febrero: se liquidan las dos partidas que quedaron valuadas en enero (parten del valor valuado, DEC-37)."""
    k.tipo(date(2027, 2, 10), "17.4500", FEB)
    k.importa(BU, "bbva_usd_2027-02.csv", BANCO_USD_FEB, "9408.00", FEB, fecha_ini="2027-02-01", fecha_fin="2027-02-28")
    k.importa(BM, "bbva_mxn_2027-02.csv", BANCO_MXN_FEB, "217632.00", FEB, fecha_ini="2027-02-01", fecha_fin="2027-02-28")
    k.banco("I-03", "U-0201", "cobro", FEB, aplicaciones=[("V-301", "5800.00")])
    k.banco("E-03", "M-0201", "pago", FEB, aplicaciones=[("C-301", "580.00")])
    if getattr(k, "con_activos", False):
        k.cuota("D-06", FEB)
    return k


def ficha_laptop(k, periodo=ENE, **kw):
    """F06A · el contador confirma la ficha de la laptop de E-02: 48 meses en línea recta y 30 % fiscal (art. 34 LISR)."""
    from . import activos
    with k.en("contador", periodo):
        compra = next(l for l in activos.candidatos() if l.poliza_id == k.polizas["E-02"].poliza_id)
        datos = dict(descripcion="Laptop de desarrollo", categoria="computo", fecha_uso=date(2027, 1, 14), vida_meses=48, tasa_fiscal="30")
        datos.update(kw)
        k.laptop = activos.confirmar_ficha(linea_id=compra.id, **datos)
    return k.laptop


def valuaciones(periodo):
    return list(Valuacion.objects.filter(periodo=periodo).select_related("poliza").order_by("id"))
