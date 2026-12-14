"""F03A · Cartera: cuentas por cobrar y por pagar (M21, M22, M24, M25 · A18, A19, A45, A46 · B-22).

Aquí sólo se consulta y se prepara. El saldo de cada documento lo mueve `contabilizar()` en la misma transacción que
la póliza (regla 1); este módulo lo lee a cualquier fecha con efectos fechados (RQ-32):

    saldo al corte = insoluto de hoy + aplicaciones con fecha de efecto posterior al corte

Por eso un cobro de enero no cambia el estado de cuenta al 31/12. Cada documento se describe en tres ejes
independientes (A45): financiero (insoluto), comercial (vencimiento, disputa) y fiscal (IVA trasladado, REP).

Lo único que este módulo escribe son marcas comerciales («en disputa») y el resultado de comparar la cartera contra la
relación del cliente o de su agente de cobranza, por UUID (F03A.5). Ninguna de las dos toca un saldo.
"""
import csv
import io
import uuid as uuidlib
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from decimal import Decimal, InvalidOperation

from django.utils import timezone

from despacho.bitacora import registrar, transaccion_empresa
from despacho.contexto import actual, candado
from despacho.permisos import puede

from . import consultas, parametros
from .contabilidad import TIPOS_DOCUMENTO, fm, iva_de_aplicacion, linea, propuesta
from .models import (Aplicacion, CarteraMarca, ComparacionExterna, CuentaFuncion, DocumentoCartera, DocumentoFiscal, DocumentoRelacion,
                     LayoutVersion, Tercero, TerceroRol, Valuacion)
from .originales import celda_csv, guardar_original

CERO = Decimal("0.00")
CENT = Decimal("0.01")
NOMBRES = {"CXC": "Cuentas por cobrar", "CXP": "Cuentas por pagar"}
ROL = {t: v[0] for t, v in TIPOS_DOCUMENTO.items()}                 # CXC → cliente, CXP → proveedor, ANT_C → anticipo_cliente
SIGNO = {t: v[3] for t, v in TIPOS_DOCUMENTO.items()}               # saldo deudor (+1) o acreedor (−1) de la subcuenta
CLASES = {"cobro": "Cobro", "pago": "Pago", "nota": "Nota de crédito", "anticipo": "Anticipo aplicado", "cancelacion": "Cancelación",
          "reversion": "Reversión", "cheque": "Cheque entregado", "iva_cheque": "IVA del cheque cobrado",
          "rectificacion": "Rectificación (layout nuevo)"}
PAGOS = ("cobro", "pago", "cheque")                                 # aplicaciones de dinero: llevan número de parcialidad y layout
DEVUELVEN = ("reversion", "rectificacion")                          # renglones que devuelven lo que otra aplicación tomó
TRAMOS = ("0–30", "31–60", "61–90", "Más de 90")                    # antigüedad por vencimiento (biblia §8.6)
MAX_RENGLONES = 5000
SIN_CORTE = date(9999, 12, 31)                                      # «a hoy»: todos los efectos, sin importar su fecha
# Clasificación de diferencias contra el agente de cobranza (biblia §8.6) y su tratamiento.
DIFERENCIAS = {
    "coincide": ("Coincide", ""),
    "en_transito": ("En tránsito", "Partida conciliatoria con ambas fechas; no se toca el libro."),
    "no_registrada_por_ellos": ("No registrada por ellos", "Se informa al cliente con el UUID."),
    "no_registrada_por_nosotros": ("No registrada por nosotros", "Se pide el estado de esa cuenta; fuente esencial faltante."),
    "importe_distinto": ("Importe distinto", "Aclaración; se conservan las tres evidencias."),
}


class ErrorCartera(ValueError):
    def __init__(self, codigo, mensaje):
        super().__init__(mensaje)
        self.codigo, self.mensaje = codigo, mensaje


# ══════════════════════════════════════════════════════════════════ Documento a una fecha: tres ejes (A45)
@dataclass
class Efecto:
    """Una aplicación al documento, vigente al corte."""
    aplicacion: Aplicacion
    numero: int = 0                    # parcialidad 1, 2, 3… (sólo cobros y pagos)
    revertida: bool = False

    @property
    def clase(self):
        return CLASES.get(self.aplicacion.clase, self.aplicacion.clase)

    @property
    def descripcion(self):
        a = self.aplicacion
        if a.clase in PAGOS:
            return f"parcialidad {self.numero}" + (" · cheque en tránsito" if a.clase == "cheque" else "")
        return CLASES.get(a.clase, a.clase).lower()

    @property
    def leyenda_iva(self):
        a = self.aplicacion
        if not a.iva_trasladado:
            return ""
        return {"cobro": "IVA trasladado a cobrado", "pago": "IVA acreditable a pagado", "nota": "IVA disminuido (art. 7 LIVA)",
                "anticipo": "IVA ya cobrado con el anticipo", "cancelacion": "IVA cancelado",
                "reversion": "IVA devuelto al pendiente", "rectificacion": "IVA devuelto al pendiente",
                "iva_cheque": "IVA acreditable a pagado (el banco reflejó el cheque, DEC-25)"}.get(a.clase, "IVA")


@dataclass
class Fila:
    """Un documento de cartera tal como estaba al corte."""
    doc: DocumentoCartera
    corte: date
    saldo: Decimal
    iva_pendiente: Decimal
    efectos: list = field(default_factory=list)
    previo: Decimal = CERO              # aplicado antes de llegar al sistema (documento que nació con saldo menor a su total)
    cancelado: Decimal = CERO
    disputa: CarteraMarca | None = None
    rep: dict = field(default_factory=dict)
    valuacion: Decimal = CERO           # F04FX · efecto neto de las valuaciones de cierre vigentes al corte (pesos)

    @property
    def valor(self):
        """Valor en libros con que el documento se compara al corte: su total más lo que la valuación le ha movido."""
        return self.doc.total + self.valuacion

    @property
    def aplicado(self):
        """Cobrado, pagado, acreditado con nota o aplicado de anticipo al corte."""
        return self.valor - self.saldo - self.cancelado

    @property
    def abierto(self):
        return self.saldo > 0

    @property
    def dias_vencido(self):
        if not self.abierto or self.doc.vence is None or self.corte <= self.doc.vence:
            return 0
        return (self.corte - self.doc.vence).days

    @property
    def vencido(self):
        return self.saldo if self.dias_vencido > 0 else CERO

    @property
    def tramo(self):
        """Índice en TRAMOS, o None si el documento no está vencido."""
        d = self.dias_vencido
        return None if d <= 0 else (0 if d <= 30 else 1 if d <= 60 else 2 if d <= 90 else 3)

    @property
    def iva_trasladado(self):
        return self.doc.iva - self.iva_pendiente

    # ── Eje financiero: lo que dice el insoluto
    @property
    def estado_financiero(self):
        vivos = [e.aplicacion.clase for e in self.efectos if not e.revertida and e.aplicacion.clase not in DEVUELVEN]
        if self.doc.tipo == "ANT_C":
            return "Recibido" if self.saldo == self.doc.total else ("Aplicado parcial" if self.saldo > 0 else
                                                                    ("Cancelado" if "cancelacion" in vivos else "Aplicado total"))
        if self.saldo > 0:
            return "Pendiente" if self.saldo == self.valor else "Parcial"
        if "cancelacion" in vivos:
            return "Cancelada"
        if vivos and all(c == "nota" for c in vivos) and not self.previo:
            return "Saldada con NC"
        if vivos and all(c == "anticipo" for c in vivos) and not self.previo:
            return "Anticipo aplicado"
        return "Pagada"

    # ── Eje comercial: vencimiento y disputa. No depende del eje financiero más que para saber si queda saldo.
    @property
    def estado_comercial(self):
        if not self.abierto:
            return "—"
        if self.disputa is not None:
            return "En disputa"
        if self.dias_vencido > 0:
            return f"Vencida · {self.dias_vencido} días"
        if self.doc.vence is None:
            return "Sin vencimiento"
        return "Por vencer"

    # ── Eje fiscal: IVA y REP
    @property
    def estado_fiscal(self):
        return self.rep.get("texto", "—")

    @property
    def estado(self):
        """Resumen para la columna «Estado» de B-22: el financiero y, si aplica, el comercial."""
        com = self.estado_comercial
        return self.estado_financiero + (f" · {com}" if com.startswith(("Vencida", "En disputa")) else "")


def _limite_rep(fecha_cobro):
    """Fecha en que debe existir el REP de un cobro: el día que indique el parámetro, del mes siguiente."""
    dia = parametros.entero("rep.dia_limite", fecha_cobro)
    if dia is None:
        return None
    siguiente = (fecha_cobro.replace(day=1) + timedelta(days=32)).replace(day=1)
    return siguiente + timedelta(days=dia - 1)


def _estado_rep(fila, reps):
    """REP frente a los cobros o pagos del documento (M21: «PPD cobrada sin REP al día 5» aparece en «PPD sin REP»)."""
    doc = fila.doc
    cobros = [e.aplicacion for e in fila.efectos if e.aplicacion.clase in PAGOS and not e.revertida]
    # El REP habla en la moneda del documento: un cobro en dólares se compara por sus unidades, no por su valor en libros.
    extranjera = doc.total_original is not None
    u = (lambda a: a.importe_original if a.importe_original is not None else a.importe) if extranjera else (lambda a: a.importe)
    en = (lambda x: f"{doc.moneda} {fm(x)}") if extranjera else fm
    cobrado = sum((u(a) for a in cobros), CERO)
    en_rep = sum((r["pagado"] for r in reps), CERO)
    base = dict(cobrado=cobrado, en_rep=en_rep, reps=reps, falta=False, vencido=False, limite=None)
    if doc.tipo not in ("CXC", "CXP"):
        return dict(base, texto="—")
    if doc.metodo != "PPD":
        return dict(base, texto="No requiere (PUE)" if doc.metodo == "PUE" else "—")
    if not cobros:
        return dict(base, texto="REP sin cobro aplicado" if en_rep else "—", difiere=bool(en_rep))
    if en_rep == cobrado:
        return dict(base, texto="Completo")
    if en_rep > cobrado:
        return dict(base, texto=f"REP por {en(en_rep)} ≠ aplicado {en(cobrado)}", difiere=True)
    cubierto = en_rep
    for a in cobros:                                                  # el REP cubre los cobros en su orden
        if cubierto >= u(a):
            cubierto -= u(a)
            continue
        limite = _limite_rep(a.fecha_efecto)
        if limite is None:
            return dict(base, texto="Falta · sin plazo definido", falta=True)
        vencido = fila.corte > limite
        return dict(base, texto=f"Falta · {'venció' if vencido else 'vence'} {limite:%d/%m}", falta=True, vencido=vencido, limite=limite)
    return dict(base, texto="Completo")


def filas(tipo, corte, tercero=None, documentos=None):
    """Documentos de la cartera tal como estaban al corte (sólo los que ya existían). Una consulta por tabla."""
    q = DocumentoCartera.objects.filter(tipo=tipo, fecha__lte=corte).select_related("tercero", "poliza")
    if tercero is not None:
        q = q.filter(tercero=tercero)
    if documentos is not None:
        q = q.filter(pk__in=documentos)
    docs = list(q.order_by("fecha", "id"))
    if not docs:
        return []
    ids = [d.id for d in docs]
    por_doc = {}
    for a in Aplicacion.objects.filter(documento_id__in=ids).select_related("poliza").order_by("fecha_efecto", "id"):
        por_doc.setdefault(a.documento_id, []).append(a)
    # Fin del día de corte en la zona del despacho: una marca puesta ese día ya cuenta.
    fin_del_corte = None if corte >= SIN_CORTE else timezone.make_aware(datetime.combine(corte + timedelta(days=1), time.min))
    marcas = {}
    for m in CarteraMarca.objects.filter(documento_id__in=ids).order_by("id"):
        if fin_del_corte is not None and m.puesta_en >= fin_del_corte:
            continue
        if m.retirada_en is None or (fin_del_corte is not None and m.retirada_en >= fin_del_corte):
            marcas[m.documento_id] = m
    reps = {}
    uuids = [d.uuid_cfdi for d in docs if d.uuid_cfdi]
    if uuids and tipo in ("CXC", "CXP"):
        rol = "emitido" if tipo == "CXC" else "recibido"
        for r in (DocumentoRelacion.objects.filter(tipo="pago", uuid_destino__in=uuids, origen__rol=rol, origen__estado_sat="vigente",
                                                   origen__fecha_economica__lte=corte).select_related("origen").order_by("origen__fecha_economica", "id")):
            try:
                pagado = Decimal(str((r.datos or {}).get("pagado") or "0"))
            except InvalidOperation:
                pagado = CERO
            reps.setdefault(r.uuid_destino, []).append(dict(referencia=r.origen.referencia, uuid=str(r.origen.uuid), pagado=pagado,
                                                            fecha_pago=(r.datos or {}).get("fecha_pago"), documento_id=r.origen_id))
    # F04FX · la valuación de cierre y su reversión mueven el valor en libros del documento sin aplicación: son efectos
    # fechados (RQ-32). Al corte cuenta la valuación ya hecha y aún no revertida a esa fecha.
    valuado, valuado_despues = {}, {}
    en_dolares = [d.id for d in docs if d.total_original is not None]
    if en_dolares:
        for v in Valuacion.objects.filter(documento_id__in=en_dolares).select_related("revertida_por"):
            for fecha_efecto, importe in ((v.fecha, v.diferencia),
                                          (v.revertida_por.fecha_economica if v.revertida_por_id else None, -v.diferencia)):
                if fecha_efecto is None:
                    continue
                destino = valuado if fecha_efecto <= corte else valuado_despues
                destino[v.documento_id] = destino.get(v.documento_id, CERO) + importe
    salida = []
    for d in docs:
        todas = por_doc.get(d.id, [])
        posteriores = [a for a in todas if a.fecha_efecto > corte]
        vigentes = [a for a in todas if a.fecha_efecto <= corte]
        saldo = d.insoluto + sum((a.importe for a in posteriores), CERO) - valuado_despues.get(d.id, CERO)
        iva_pend = d.iva_pendiente + sum((a.iva_trasladado for a in posteriores), CERO)
        revertidas = {a.revierte_a_id for a in vigentes if a.clase in DEVUELVEN}
        efectos, n = [], 0
        for a in vigentes:
            e = Efecto(a, revertida=a.id in revertidas)
            if a.clase in PAGOS and a.id not in revertidas:
                n += 1
                e.numero = n
            efectos.append(e)
        cancelado = sum((a.importe for a in vigentes if a.clase == "cancelacion" and a.id not in revertidas), CERO)
        previo = d.total + valuado.get(d.id, CERO) - saldo - sum((a.importe for a in vigentes), CERO)
        f = Fila(doc=d, corte=corte, saldo=saldo, iva_pendiente=iva_pend, efectos=efectos, previo=previo, cancelado=cancelado,
                 disputa=marcas.get(d.id), valuacion=valuado.get(d.id, CERO))
        f.rep = _estado_rep(f, reps.get(d.uuid_cfdi, []))
        salida.append(f)
    return salida


def saldo_a(documento, corte):
    """Saldo de un documento a una fecha (RQ-32). None si a esa fecha todavía no existía."""
    fs = filas(documento.tipo, corte, documentos=[documento.id])
    return fs[0].saldo if fs else None


# ══════════════════════════════════════════════════════════════════ Control: submayor = mayor (RQ-19)
def _saldo_mayor(cuenta, tipo, corte=None):
    return consultas.saldo(cuenta, hasta=corte) * SIGNO[tipo]


def verificar_control(corte=None):
    """RQ-19 · Σ saldos por documento = subcuenta de control, por tercero y moneda. Devuelve un renglón por subcuenta.

    Sin corte compara los saldos de hoy; con corte, los efectos fechados hasta ese día contra el mayor a ese día.
    """
    corte_docs = corte or SIN_CORTE
    renglones = []
    roles = {r: t for t, r in ROL.items()}
    por_cuenta = {}
    for tipo in ROL:
        for f in filas(tipo, corte_docs):
            por_cuenta[f.doc.cuenta_id] = por_cuenta.get(f.doc.cuenta_id, CERO) + f.saldo
    for tr in TerceroRol.objects.filter(rol__in=list(roles)).select_related("tercero").order_by("subcuenta_id"):
        tipo = roles[tr.rol]
        mayor = _saldo_mayor(tr.subcuenta_id, tipo, corte)
        documentos = por_cuenta.get(tr.subcuenta_id, CERO)
        renglones.append(dict(cuenta=tr.subcuenta_id, tercero=tr.tercero, rol=tr.rol, tipo=tipo, moneda=tr.moneda, mayor=mayor,
                              documentos=documentos, diferencia=mayor - documentos, coincide=mayor == documentos))
    return renglones


def _coincide_con_layout(filas_):
    """«Aplicación = layout»: cada aplicación publicada coincide con su renglón confirmado vigente (V-46). Devuelve las que no."""
    por_mov = {}
    for f in filas_:
        for e in f.efectos:
            a = e.aplicacion
            if a.mov_id and not e.revertida and a.clase in PAGOS:
                por_mov.setdefault(a.mov_id, []).append(a)
    if not por_mov:
        return []
    diferencias = []
    for mov_id, apls in sorted(por_mov.items()):
        lay = LayoutVersion.objects.filter(mov_id=mov_id, estado="confirmado").order_by("-version").first()
        if lay is None:
            diferencias.append(f"{mov_id}: sin layout confirmado")
            continue
        suyos = {(x.documento_id, x.importe) for x in lay.aplicaciones.all() if x.documento_id is not None}
        for a in apls:
            if a.layout_version != lay.version or (a.documento_id, a.importe) not in suyos:
                diferencias.append(f"{mov_id}: la póliza {a.poliza.folio} usó el layout v{a.layout_version} y el vigente es v{lay.version}")
    return diferencias


# ══════════════════════════════════════════════════════════════════ Estado de cuenta por tercero (B-22)
def estado_de_cuenta(tercero, tipo, corte):
    """B-22 · Estado de cuenta de un cliente o proveedor a una fecha, con sus parcialidades, anticipos y controles."""
    if tipo not in NOMBRES:
        raise ErrorCartera("CAR-1", "El estado de cuenta es de clientes (CXC) o de proveedores (CXP).")
    # Un tercero puede tener una subcuenta por moneda (F04FX): el control RQ-19 se prueba subcuenta por subcuenta y el saldo
    # total, en pesos (valor en libros), se compara con la suma de todas.
    roles = list(TerceroRol.objects.filter(tercero=tercero, rol=ROL[tipo]).order_by("moneda", "subcuenta_id"))
    rol = roles[0] if roles else None
    fs = filas(tipo, corte, tercero=tercero)
    saldo = sum((f.saldo for f in fs), CERO)
    vencido = sum((f.vencido for f in fs), CERO)
    subcuentas = []
    for r in roles:
        suyo = sum((f.saldo for f in fs if f.doc.cuenta_id == r.subcuenta_id), CERO)
        en_mayor = _saldo_mayor(r.subcuenta_id, tipo, corte)
        subcuentas.append(dict(cuenta=r.subcuenta_id, moneda=r.moneda, mayor=en_mayor, documentos=suyo, coincide=en_mayor == suyo))
    mayor = sum((x["mayor"] for x in subcuentas), CERO) if roles else None
    de_otra = [f for f in fs if f.doc.cuenta_id not in {r.subcuenta_id for r in roles}]
    monedas = sorted({r.moneda for r in roles})
    layout = _coincide_con_layout(fs)
    e = dict(tercero=tercero, tipo=tipo, nombre_tipo=NOMBRES[tipo], corte=corte, cuenta=rol.subcuenta_id if rol else None,
             moneda=monedas[0] if len(monedas) == 1 else "MXN", subcuentas=subcuentas,
             filas=fs, abiertas=[f for f in fs if f.abierto], cerradas=[f for f in fs if not f.abierto],
             saldo=saldo, vencido=vencido, por_vencer=saldo - vencido, mayor=mayor,
             coincide_mayor=bool(roles) and not de_otra and all(x["coincide"] for x in subcuentas), layout=layout, coincide_layout=not layout,
             iva_pendiente=sum((f.iva_pendiente for f in fs), CERO), en_disputa=sum((f.saldo for f in fs if f.disputa), CERO),
             anticipos=[], anticipos_saldo=CERO, anticipos_cuenta=None, anticipos_mayor=None, anticipos_coinciden=True)
    e["coincide"] = e["coincide_mayor"] and e["coincide_layout"]
    if tipo == "CXC":
        ant = TerceroRol.objects.filter(tercero=tercero, rol="anticipo_cliente").first()
        if ant is not None:
            e["anticipos"] = filas("ANT_C", corte, tercero=tercero)
            e["anticipos_saldo"] = sum((f.saldo for f in e["anticipos"]), CERO)
            e["anticipos_cuenta"] = ant.subcuenta_id
            e["anticipos_mayor"] = _saldo_mayor(ant.subcuenta_id, "ANT_C", corte)
            e["anticipos_coinciden"] = e["anticipos_mayor"] == e["anticipos_saldo"]
            e["coincide"] = e["coincide"] and e["anticipos_coinciden"]
    return e


def csv_estado_de_cuenta(e):
    """Exportación del estado de cuenta: RFC de la empresa, tercero, corte y un renglón por documento y por aplicación."""
    ctx = actual()
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["Empresa", ctx.rfc, celda_csv(ctx.empresa.razon_social)])
    w.writerow([e["nombre_tipo"], celda_csv(e["tercero"].nombre), e["tercero"].rfc, "Saldo al", e["corte"].isoformat(), e["moneda"]])
    w.writerow(["Saldo total", e["saldo"], "Vencido", e["vencido"], "Subcuenta", " + ".join(x["cuenta"] for x in e["subcuentas"]),
                "Mayor", "" if e["mayor"] is None else e["mayor"], "Coincide con el mayor", "sí" if e["coincide_mayor"] else "no"])
    if len(e["subcuentas"]) > 1:
        for x in e["subcuentas"]:
            w.writerow(["Subcuenta", x["cuenta"], x["moneda"], "Documentos (pesos en libros)", x["documentos"], "Mayor", x["mayor"],
                        "Coincide", "sí" if x["coincide"] else "no"])
    w.writerow([])
    w.writerow(["Documento", "UUID", "Emisión", "Vence", "Método", "Total", "Aplicado", "Insoluto", "IVA", "IVA pendiente",
                "Estado financiero", "Estado comercial", "REP"])
    n = 0
    for f in e["filas"]:
        d = f.doc
        w.writerow([celda_csv(d.folio), d.uuid_cfdi or "", d.fecha.isoformat(), d.vence.isoformat() if d.vence else "", d.metodo or "", d.total,
                    f.aplicado, f.saldo, d.iva, f.iva_pendiente, f.estado_financiero, f.estado_comercial, f.estado_fiscal])
        n += 1
        for x in f.efectos:
            a = x.aplicacion
            w.writerow(["", celda_csv(f"{d.folio} · {x.descripcion}"), a.fecha_efecto.isoformat(), "", celda_csv(a.mov_id or ""), "", a.importe, "",
                        a.iva_trasladado, "", "revertida" if x.revertida else "", f"póliza {a.poliza.folio}", ""])
            n += 1
    for f in e["anticipos"]:
        d = f.doc
        w.writerow([celda_csv(f"Anticipo {d.folio}"), d.uuid_cfdi or "", d.fecha.isoformat(), "", "", d.total, f.aplicado, f.saldo, "", "",
                    f.estado_financiero, "", ""])
        n += 1
    return buf.getvalue(), n


# ══════════════════════════════════════════════════════════════════ Antigüedad y reportes de cartera (§8.6)
def antiguedad(tipo, corte):
    """Antigüedad por vencimiento, por tercero: por vencer y vencido en 0–30, 31–60, 61–90 y más de 90 días.

    Devuelve dict(renglones, totales, control…). La concentración es la parte del saldo total que debe cada tercero.
    """
    fs = filas(tipo, corte)
    por_tercero = {}
    for f in fs:
        r = por_tercero.setdefault(f.doc.tercero_id, dict(tercero=f.doc.tercero, saldo=CERO, por_vencer=CERO, vencido=CERO,
                                                          tramos=[CERO] * len(TRAMOS), documentos=0, abiertos=0, en_disputa=CERO, anticipos=CERO))
        r["documentos"] += 1
        if not f.abierto:
            continue
        r["abiertos"] += 1
        r["saldo"] += f.saldo
        if f.disputa is not None:
            r["en_disputa"] += f.saldo
        if f.tramo is None:
            r["por_vencer"] += f.saldo
        else:
            r["vencido"] += f.saldo
            r["tramos"][f.tramo] += f.saldo
    anticipos = CERO
    if tipo == "CXC":
        for f in filas("ANT_C", corte):
            if f.saldo:
                anticipos += f.saldo
                r = por_tercero.setdefault(f.doc.tercero_id, dict(tercero=f.doc.tercero, saldo=CERO, por_vencer=CERO, vencido=CERO,
                                                                  tramos=[CERO] * len(TRAMOS), documentos=0, abiertos=0, en_disputa=CERO,
                                                                  anticipos=CERO))
                r["anticipos"] += f.saldo
    total = sum((r["saldo"] for r in por_tercero.values()), CERO)
    renglones = sorted(por_tercero.values(), key=lambda r: (-r["saldo"], r["tercero"].nombre))
    for r in renglones:
        r["concentracion"] = (r["saldo"] * 100 / total).quantize(Decimal("0.1")) if total else None
    control = [c for c in verificar_control(corte) if c["tipo"] == tipo or (tipo == "CXC" and c["tipo"] == "ANT_C")]
    return dict(tipo=tipo, nombre_tipo=NOMBRES[tipo], corte=corte, renglones=renglones, total=total,
                por_vencer=sum((r["por_vencer"] for r in renglones), CERO), vencido=sum((r["vencido"] for r in renglones), CERO),
                tramos=[sum((r["tramos"][i] for r in renglones), CERO) for i in range(len(TRAMOS))],
                abiertos=sum(r["abiertos"] for r in renglones), anticipos=anticipos, control=control,
                diferencias=[c for c in control if not c["coincide"]],
                sin_rep=[f for f in fs if f.rep.get("falta") and f.rep.get("vencido")],
                rep_por_llegar=[f for f in fs if f.rep.get("falta") and not f.rep.get("vencido")],
                pue_abiertas=[f for f in fs if f.abierto and f.doc.metodo == "PUE" and _mes_terminado(f.doc.fecha, corte)],
                en_disputa=[f for f in fs if f.abierto and f.disputa is not None])


def _mes_terminado(fecha, corte):
    """DEC-26 · Una PUE sin cobro al cierre de su mes es una alerta."""
    fin = (fecha.replace(day=1) + timedelta(days=32)).replace(day=1) - timedelta(days=1)
    return corte >= fin


# ══════════════════════════════════════════════════════════════════ Preparación de cobros y pagos (los valida una persona)
def propuesta_de_aplicacion(mov_id, fecha, cuenta_banco, aplicaciones, concepto=None, clase=None):
    """Arma la propuesta de un cobro o pago identificado: Bancos + IVA no cobrado / Clientes + IVA cobrado (M21), o su
    espejo de proveedores (M22). El IVA de cada aplicación es proporcional y la que liquida traslada el remanente (DEC-41).

    `aplicaciones`: [(DocumentoCartera, importe)], todas de clientes o todas de proveedores. No escribe: la propuesta la
    valida una persona y la publica `contabilizar()`, que vuelve a verificar el IVA, el saldo y el layout confirmado.
    `clase="cheque"` (F04 · DEC-25): el cheque liquida el documento al entregarse y su IVA queda en tránsito, sin moverse.
    """
    if not aplicaciones:
        raise ErrorCartera("CAR-2", "El movimiento no trae documentos a los que aplicarse.")
    tipos = {d.tipo for d, _ in aplicaciones}
    if len(tipos) != 1 or next(iter(tipos)) not in ("CXC", "CXP"):
        raise ErrorCartera("CAR-2", "Un movimiento se aplica a facturas de clientes o a facturas de proveedores, no a ambas.")
    tipo = next(iter(tipos))
    cobro = tipo == "CXC"
    saldo, pendiente, apl, lineas_doc = {}, {}, [], []
    total = iva_total = CERO
    for d, importe in aplicaciones:
        importe = Decimal(str(importe)).quantize(CENT)
        s, p = saldo.get(d.id, d.insoluto), pendiente.get(d.id, d.iva_pendiente - d.iva_en_transito)
        iva = iva_de_aplicacion(d.total, d.iva, s, p, importe)
        saldo[d.id], pendiente[d.id] = s - importe, p - iva
        total += importe
        if clase == "cheque" and not cobro:
            iva = CERO                               # queda en tránsito: lo calcula y lo guarda contabilizar()
        iva_total += iva
        apl.append(dict(documento_id=d.id, importe=f"{importe:.2f}", tercero_id=d.tercero_id, mov_id=mov_id,
                        clase=("cobro" if cobro else (clase or "pago")), iva=f"{iva:.2f}"))
        lineas_doc.append(linea(d.cuenta_id, documento=d.folio, **{"haber" if cobro else "debe": f"{importe:.2f}"}))
    f_pend = CuentaFuncion.objects.filter(funcion="iva.trasladado.no_cobrado" if cobro else "iva.acreditable.pendiente").first()
    f_real = CuentaFuncion.objects.filter(funcion="iva.trasladado.cobrado" if cobro else "iva.acreditable.pagado").first()
    if iva_total and (f_pend is None or f_real is None):
        raise ErrorCartera("CAR-3", "Faltan las cuentas de función del IVA (pendiente y cobrado o pagado): las define el contador.")
    folios = ", ".join(dict.fromkeys(d.folio for d, _ in aplicaciones))
    if cobro:
        lineas = [linea(cuenta_banco, debe=f"{total:.2f}")]
        if iva_total:
            lineas.append(linea(f_pend.cuenta_id, debe=f"{iva_total:.2f}"))
        lineas += lineas_doc
        if iva_total:
            lineas.append(linea(f_real.cuenta_id, haber=f"{iva_total:.2f}"))
    else:
        lineas = list(lineas_doc)
        if iva_total:
            lineas.append(linea(f_real.cuenta_id, debe=f"{iva_total:.2f}"))
        lineas.append(linea(cuenta_banco, haber=f"{total:.2f}"))
        if iva_total:
            lineas.append(linea(f_pend.cuenta_id, haber=f"{iva_total:.2f}"))
    evento = dict(tipo="COBRO" if cobro else "PAGO", origen=str(mov_id), version=1, referencia=str(mov_id))
    return propuesta("ingreso" if cobro else "egreso", fecha.isoformat() if isinstance(fecha, date) else str(fecha),
                     concepto or f"{'Cobro' if cobro else 'Pago'} de {folios} ({mov_id})", evento, lineas, aplicaciones=apl,
                     evidencia=f"Movimiento {mov_id}")


def efecto_en_cartera(contenido):
    """Lo que la propuesta hará en la cartera: saldo de cada documento antes y después (M24 · M25: «la propuesta muestra
    saldo antes y después»). Lee el saldo vivo; quien decide es `contabilizar()` con la partida bloqueada."""
    renglones = []
    crudas = (contenido or {}).get("aplicaciones") or []
    ids = [a.get("documento_id") for a in crudas if str(a.get("documento_id") or "").isdigit() or isinstance(a.get("documento_id"), int)]
    docs = {d.id: d for d in DocumentoCartera.objects.filter(pk__in=ids).select_related("tercero")}
    saldo = {i: d.insoluto for i, d in docs.items()}
    for a in crudas:
        d = docs.get(a.get("documento_id"))
        if d is None:
            continue
        try:
            importe, iva = Decimal(str(a.get("importe") or "0")), Decimal(str(a.get("iva") or "0"))
        except InvalidOperation:
            continue
        antes = saldo[d.id]
        saldo[d.id] = antes - importe
        renglones.append(dict(doc=d, clase=CLASES.get(a.get("clase") or "", "Aplicación"), antes=antes, importe=importe, despues=antes - importe,
                              iva=iva, alcanza=antes - importe >= 0, tipo=d.tipo))
    for a in (contenido or {}).get("altas") or []:
        try:
            total = Decimal(str(a.get("total") or "0"))
        except InvalidOperation:
            continue
        renglones.append(dict(doc=None, folio=a.get("folio"), clase="Documento nuevo", antes=None, importe=total, despues=total,
                              iva=Decimal(str(a.get("iva") or "0")), alcanza=True, tipo=a.get("tipo"), vence=a.get("vence")))
    return renglones


# ══════════════════════════════════════════════════════════════════ Eje comercial: disputa
def _exigir(permiso, mensaje):
    if not puede(actual().rol, permiso):
        raise ErrorCartera("CAR-4", mensaje)


@transaccion_empresa
def marcar_disputa(documento, motivo):
    """El cliente reclama el documento: queda «en disputa» con motivo y autor. No cambia el saldo ni el vencimiento."""
    _exigir("marcar_cartera", "Tu función consulta la cartera: las marcas las pone el auxiliar o el contador.")
    motivo = " ".join(str(motivo or "").split())
    if len(motivo) < 5:
        raise ErrorCartera("CAR-5", "Escribe el motivo de la disputa (qué reclama el tercero).")
    candado(f"cartera_marca|{documento.id}")
    if documento.insoluto <= 0:
        raise ErrorCartera("CAR-5", f"{documento.folio} ya no tiene saldo: no hay nada en disputa.")
    if CarteraMarca.objects.filter(documento=documento, retirada_en__isnull=True).exists():
        raise ErrorCartera("CAR-5", f"{documento.folio} ya está en disputa.")
    m = CarteraMarca.objects.create(documento=documento, motivo=motivo[:500], puesta_por=actual().nombre_usuario, puesta_en=timezone.now())
    registrar("CARTERA_DISPUTA", {"documento": documento.id, "folio": documento.folio, "tercero": documento.tercero_id, "motivo": m.motivo})
    return m


@transaccion_empresa
def retirar_disputa(documento, motivo):
    _exigir("marcar_cartera", "Tu función consulta la cartera: las marcas las retira el auxiliar o el contador.")
    motivo = " ".join(str(motivo or "").split())
    if len(motivo) < 5:
        raise ErrorCartera("CAR-5", "Escribe cómo se resolvió la disputa.")
    candado(f"cartera_marca|{documento.id}")
    m = CarteraMarca.objects.filter(documento=documento, retirada_en__isnull=True).first()
    if m is None:
        raise ErrorCartera("CAR-5", f"{documento.folio} no está en disputa.")
    CarteraMarca.objects.filter(pk=m.pk, retirada_en__isnull=True).update(retirada_por=actual().nombre_usuario, retirada_en=timezone.now(),
                                                                         retiro_motivo=motivo[:500])
    registrar("CARTERA_DISPUTA_RETIRADA", {"documento": documento.id, "folio": documento.folio, "motivo": motivo[:500]})
    return CarteraMarca.objects.get(pk=m.pk)


# ══════════════════════════════════════════════════════════════════ F03A.5 · Comparación externa por UUID
ENCABEZADOS = {"uuid": "uuid", "folio fiscal": "uuid", "folio": "folio", "documento": "folio", "factura": "folio", "saldo": "saldo",
               "insoluto": "saldo", "saldo insoluto": "saldo"}


def _leer_relacion(contenido, tercero=None):
    """Lee la relación del agente: CSV con columnas uuid, folio (opcional) y saldo, o Excel (F14.4) con el mapeo recordado del
    cliente o, si no hay, por alias. Es dato de un tercero: se valida todo. Devuelve (renglones, cómo se leyó)."""
    if contenido[:2] == b"PK":
        return _leer_relacion_excel(contenido, tercero)
    return _leer_relacion_csv(contenido), "CSV"


def _leer_relacion_excel(contenido, tercero=None):
    """F14.4 · MA-09 · El Excel tal como lo saca el sistema del cliente (título, encabezado más abajo, renglón de total). El mapeo
    que ya aprobó el contador para ese cliente (`mapeo_archivo`, tipo cartera) manda; sin él, los alias deterministas. Un renglón
    sin UUID (venta de mostrador sin CFDI) se conserva: es una diferencia «sin CFDI», no un error."""
    from . import mapeos
    from .agentes import Descartada
    from .models import MapeoArchivo
    try:
        filas = mapeos.tabla(contenido)
    except mapeos.ErrorMapeo as e:
        raise ErrorCartera("CMP-1", e.mensaje)
    q = MapeoArchivo.objects.filter(tipo="cartera")
    recordado = (q.filter(tercero=tercero) if tercero is not None else q.filter(tercero__isnull=True)).order_by("-aprobado_en", "-version").first()
    if recordado is not None:
        definicion, como = recordado.definicion, f"Excel · mapeo {recordado.clave} v{recordado.version}"
    else:
        definicion, como = mapeos.por_alias(filas, "cartera"), "Excel · alias"
    if definicion is None:
        raise ErrorCartera("CMP-MAPEO", "No hay un mapeo aprobado para la relación de este cliente y los alias no la reconocen: "
                                        "propón el mapeo (AG-12) y que el contador lo apruebe.")
    try:
        renglones, _, resumen = mapeos.aplicar(definicion, filas, "cartera")
        if resumen.get("total_vacio"):
            como += " · sin total de control: " + resumen["total_vacio"]
    except Descartada as d:
        raise ErrorCartera("CMP-MAPEO", f"La relación no se lee con el mapeo ({como}): {d}.")
    if len(renglones) > MAX_RENGLONES:
        raise ErrorCartera("CMP-3", f"La relación excede {MAX_RENGLONES:,} renglones: divídela por cliente.")
    salida, vistos = [], set()
    for n, r in enumerate(renglones, start=1):
        u = str(r.get("uuid") or "").strip()
        if u and u in vistos:
            raise ErrorCartera("CMP-4", f"Renglón {n}: el UUID {u} viene repetido.")
        vistos.add(u)
        saldo = Decimal(r["saldo"])
        if saldo != saldo.quantize(CENT):
            raise ErrorCartera("CMP-4", f"Renglón {n}: el saldo trae más de dos decimales.")
        salida.append(dict(uuid=u, folio=str(r.get("folio") or "").strip()[:60], saldo=saldo.quantize(CENT)))
    if not salida:
        raise ErrorCartera("CMP-1", "La relación no trae renglones.")
    return salida, como


def _leer_relacion_csv(contenido):
    try:
        texto = contenido.decode("utf-8-sig")
    except UnicodeDecodeError:
        try:
            texto = contenido.decode("latin-1")
        except UnicodeDecodeError:
            raise ErrorCartera("CMP-1", "El archivo no es un CSV de texto legible.")
    muestra = texto[:2000]
    sep = ";" if muestra.count(";") > muestra.count(",") else ("\t" if muestra.count("\t") > muestra.count(",") else ",")
    lector = csv.reader(io.StringIO(texto), delimiter=sep)
    try:
        cabecera = next(lector)
    except StopIteration:
        raise ErrorCartera("CMP-1", "El archivo está vacío.")
    columnas = {}
    for i, c in enumerate(cabecera):
        clave = ENCABEZADOS.get(" ".join(c.strip().lower().split()))
        if clave and clave not in columnas:
            columnas[clave] = i
    if "uuid" not in columnas or "saldo" not in columnas:
        raise ErrorCartera("CMP-2", "La relación debe traer las columnas «uuid» y «saldo» (y «folio» si se tiene).")
    renglones, vistos = [], set()
    for n, r in enumerate(lector, start=2):
        if not any(c.strip() for c in r):
            continue
        if len(renglones) >= MAX_RENGLONES:
            raise ErrorCartera("CMP-3", f"La relación excede {MAX_RENGLONES:,} renglones: divídela por cliente.")
        try:
            u = str(uuidlib.UUID(r[columnas["uuid"]].strip()))
        except (ValueError, IndexError):
            raise ErrorCartera("CMP-4", f"Renglón {n}: el UUID no es válido.")
        try:
            crudo = r[columnas["saldo"]].strip().replace("$", "").replace(",", "").replace(" ", "")
            saldo = Decimal(crudo)
            if not saldo.is_finite() or saldo < 0 or saldo != saldo.quantize(CENT) or abs(saldo) >= Decimal("1e16"):
                raise InvalidOperation
        except (InvalidOperation, IndexError):
            raise ErrorCartera("CMP-4", f"Renglón {n}: el saldo no es un importe válido (pesos y centavos, sin signo).")
        if u in vistos:
            raise ErrorCartera("CMP-4", f"Renglón {n}: el UUID {u} viene repetido.")
        vistos.add(u)
        folio = r[columnas["folio"]].strip()[:60] if "folio" in columnas and columnas["folio"] < len(r) else ""
        renglones.append(dict(uuid=u, folio=folio, saldo=saldo.quantize(CENT)))
    if not renglones:
        raise ErrorCartera("CMP-1", "La relación no trae renglones.")
    return renglones


@transaccion_empresa
def comparar_externa(nombre, contenido: bytes, tipo, corte, tercero=None):
    """Compara la cartera al corte contra la relación del cliente o de su agente, por UUID. Devuelve (comparación, nueva).

    El archivo se guarda como original con su huella. Repetir la misma relación con el mismo corte no crea otra
    comparación (0 efectos). Nada de esto toca el libro: las diferencias se clasifican y se aclaran (§8.6).
    """
    _exigir("comparar_cartera", "Tu función consulta la cartera: la comparación la carga el auxiliar o el contador.")
    if tipo not in NOMBRES:
        raise ErrorCartera("CMP-2", "La comparación es de clientes (CXC) o de proveedores (CXP).")
    externos, como = _leer_relacion(contenido, tercero)
    fuente, _ = guardar_original(nombre, contenido, origen="comparacion_cartera")
    candado(f"comparacion|{fuente.id}|{tipo}|{corte}|{tercero.id if tercero else 0}")
    previa = ComparacionExterna.objects.filter(fuente=fuente, tipo=tipo, corte=corte, tercero=tercero).first()
    if previa is not None:
        registrar("COMPARACION_EXTERNA_REPETIDA", {"comparacion": previa.id, "huella": fuente.huella})
        return previa, False
    propias = {str(f.doc.uuid_cfdi): f for f in filas(tipo, corte, tercero=tercero) if f.doc.uuid_cfdi}
    todas = {str(u): (folio, t) for u, folio, t in DocumentoCartera.objects.filter(tipo=tipo, uuid_cfdi__isnull=False)
             .values_list("uuid_cfdi", "folio", "tercero_id")}
    posteriores = {}
    for a in Aplicacion.objects.filter(documento_id__in=[f.doc.id for f in propias.values()], fecha_efecto__gt=corte).select_related("poliza"):
        posteriores.setdefault(a.documento_id, []).append(a)
    rol_fiscal = "emitido" if tipo == "CXC" else "recibido"
    detalle, cuenta = [], dict(coincide=0, en_transito=0, importe_distinto=0, no_registrada_por_ellos=0, no_registrada_por_nosotros=0)
    vistos = set()
    for x in externos:
        f = propias.get(x["uuid"])
        vistos.add(x["uuid"])
        fila = dict(uuid=x["uuid"], folio_externo=x["folio"], saldo_externo=str(x["saldo"]), folio=None, saldo_despacho=None, nota="")
        if f is None:
            if x["saldo"] == 0:
                continue                                              # ellos lo tienen en cero y para nosotros no hay saldo: nada que aclarar
            if not x["uuid"]:
                clase = "no_registrada_por_nosotros"                   # F14.4 · venta sin CFDI en su sistema (V-101)
                fila["nota"] = f"Su relación trae {x['folio'] or 'un documento'} sin UUID: sin CFDI no hay documento en el despacho."
                fila["sin_cfdi"] = True
            elif x["uuid"] in todas:
                clase = "importe_distinto"
                fila.update(folio=todas[x["uuid"]][0], saldo_despacho="0.00",
                            nota="Para el despacho ese documento es de otro tercero o es posterior al corte.")
            else:
                fiscal = DocumentoFiscal.objects.filter(uuid=x["uuid"], rol=rol_fiscal).first()
                clase = "no_registrada_por_nosotros"
                fila["nota"] = (f"El CFDI {fiscal.referencia} está registrado pero todavía no tiene póliza." if fiscal is not None
                                else "El despacho no tiene ese CFDI.")
        else:
            fila.update(folio=f.doc.folio, saldo_despacho=str(f.saldo))
            diferencia = f.saldo - x["saldo"]
            if diferencia == 0:
                clase = "coincide"
            else:
                despues = posteriores.get(f.doc.id, [])
                if diferencia > 0 and despues and sum((a.importe for a in despues), CERO) == diferencia:
                    clase = "en_transito"
                    fila["nota"] = "; ".join(f"{CLASES.get(a.clase, a.clase)} de {fm(a.importe)} el {a.fecha_efecto:%d/%m/%Y} (póliza {a.poliza.folio})"
                                             for a in despues) + f"; ellos lo tienen al {corte:%d/%m/%Y}."
                else:
                    clase = "importe_distinto"
                    fila["nota"] = f"Ellos {fm(x['saldo'])}; nosotros {fm(f.saldo)}."
        fila.update(clase=clase, nombre=DIFERENCIAS[clase][0], tratamiento=DIFERENCIAS[clase][1])
        cuenta[clase] += 1
        detalle.append(fila)
    for u, f in sorted(propias.items(), key=lambda kv: (kv[1].doc.fecha, kv[1].doc.id)):
        if u in vistos or not f.abierto:
            continue
        clase = "no_registrada_por_ellos"
        cuenta[clase] += 1
        detalle.append(dict(uuid=u, folio_externo="", saldo_externo=None, folio=f.doc.folio, saldo_despacho=str(f.saldo), clase=clase,
                            nombre=DIFERENCIAS[clase][0], tratamiento=DIFERENCIAS[clase][1], nota="Documento abierto que su relación no trae."))
    # Decisión 10 · La tolerancia de redondeo por documento rotula; nunca absorbe (la diferencia sigue en la lista).
    tolerancia = parametros.decision("redondeo.tolerancia", corte)
    for fila in detalle:
        if fila["clase"] != "importe_distinto" or fila.get("saldo_despacho") in (None, ""):
            continue
        dif = abs(Decimal(fila["saldo_despacho"]) - Decimal(fila["saldo_externo"]))
        if tolerancia == parametros.PENDIENTE:
            fila["rotulo"] = f"Importe distinto por {fm(dif)} (tolerancia pendiente: decisión 10)"
        elif dif <= Decimal(tolerancia):
            fila["rotulo"] = f"Importe distinto · dentro de tolerancia ({fm(dif)} ≤ {fm(Decimal(tolerancia))})"
        else:
            fila["rotulo"] = f"Importe distinto por {fm(dif)}"
    ctx = actual()
    comp = ComparacionExterna.objects.create(
        tipo=tipo, tercero=tercero, corte=corte, fuente=fuente, renglones=len(externos), coinciden=cuenta["coincide"],
        diferentes=cuenta["en_transito"] + cuenta["importe_distinto"], solo_despacho=cuenta["no_registrada_por_ellos"],
        solo_externo=cuenta["no_registrada_por_nosotros"], saldo_despacho=sum((f.saldo for f in propias.values()), CERO),
        saldo_externo=sum((x["saldo"] for x in externos), CERO), detalle=detalle, hecha_por=ctx.nombre_usuario, hecha_en=timezone.now())
    registrar("COMPARACION_EXTERNA", {"comparacion": comp.id, "tipo": tipo, "tercero": tercero.id if tercero else None, "corte": corte.isoformat(),
                                      "huella": fuente.huella, "renglones": len(externos), "lectura": como, **cuenta})
    comp.lectura = como                       # cómo se leyó (CSV, alias o mapeo, y si faltó el total de control): para la pantalla
    return comp, True


def comparaciones(tipo, tercero=None, limite=10):
    q = ComparacionExterna.objects.filter(tipo=tipo).select_related("fuente", "tercero")
    if tercero is not None:
        q = q.filter(tercero=tercero)
    return list(q[:limite])


def terceros_con_cartera(tipo):
    """Terceros con ese rol, para elegir un estado de cuenta."""
    return list(Tercero.objects.filter(roles__rol=ROL[tipo]).distinct().order_by("nombre"))


def del_comprobante(doc):
    """M24 · «Desde la factura: Notas relacionadas». El documento de cartera que nació del CFDI, con todo lo que se le
    ha aplicado (cobros, notas, anticipos) y el comprobante de cada aplicación. None si el CFDI no tiene documento."""
    c = DocumentoCartera.objects.filter(uuid_cfdi=doc.uuid).order_by("id").first()
    if c is None:
        return None
    f = filas(c.tipo, SIN_CORTE, documentos=[c.id])[0]
    uuids = [e.aplicacion.uuid_cfdi for e in f.efectos if e.aplicacion.uuid_cfdi]
    refs = {x.uuid: x for x in DocumentoFiscal.objects.filter(uuid__in=uuids, rol=doc.rol)} if uuids else {}
    for e in f.efectos:
        e.cfdi = refs.get(e.aplicacion.uuid_cfdi)
    f.clave = {"CXC": "clientes", "CXP": "proveedores"}.get(c.tipo, "clientes")
    return f


# ══════════════════════════════════════════════════════════════════ F14.4 · La comparación de cada semana
def comparar_ultimas():
    """Lunes 08:00 · La última relación de clientes y de proveedores que llegó por el buzón: su comparación (la hizo el buzón al
    procesarla; si no, se hace ahora, idempotente) y el borrador `diferencias_cartera` para que una persona lo revise y lo envíe.
    No toca el libro ni envía nada. Devuelve un renglón por tipo con lo que encontró."""
    from . import borradores
    from .models import Insumo
    out = {}
    for tipo in ("CXC", "CXP"):
        i = (Insumo.objects.filter(tipo="cartera", estado="procesado", datos__tipo_cartera=tipo).select_related("fuente")
             .order_by("-recibido_en", "-id").first())
        if i is None:
            out[tipo] = dict(estado="sin_relacion", mensaje="No ha llegado por el buzón una relación de este tipo.")
            continue
        comp = ComparacionExterna.objects.filter(pk=(i.resultado or {}).get("comparacion")).first()
        if comp is None:
            from .buzon import contenido_de
            comp, _ = comparar_externa(i.fuente.nombre, contenido_de(i), tipo, date.fromisoformat(i.datos["corte"]))
        diferencias = sum(1 for f in comp.detalle if f.get("clase") not in ("coincide", "en_transito"))
        if not diferencias:
            out[tipo] = dict(estado="sin_diferencias", comparacion=comp.id, insumo=i.id)
            continue
        b, nuevo = borradores.preparar_diferencias(comp.id)
        out[tipo] = dict(estado="borrador", comparacion=comp.id, insumo=i.id, borrador=b.id, nuevo=nuevo, diferencias=diferencias)
    return out

