"""F11 · Reportes (M12 · biblia §10.4 · A12 · A23).

Todo reporte se calcula del libro al abrirlo: aquí nada se guarda salvo la *definición* de una plantilla. Hay dos clases:

* Reportes fijos del catálogo §10.4 que faltaban: cartera por antigüedad (con IVA), ventas y cobros y compras y pagos
  (ambos, rotulado), concentración por cliente y por proveedor (sin IVA, con aviso por parámetro) y margen (sin IVA).
  Cada renglón enlaza a su detalle: el resumen por tercero abre sus documentos y cada documento abre su póliza.
* El generador: una plantilla es una definición declarativa —fuente, columnas, filtros, agrupación, fórmulas y orden—
  sobre campos de una lista cerrada. No hay SQL libre: una llave desconocida se rechaza y los valores de un filtro
  se comparan como datos. Máximo 24 columnas. El sistema valida la agregación: al agrupar sólo se muestran las llaves
  de la agrupación y cifras que se suman; una cifra del documento dentro de una fuente más fina (sus aplicaciones) se
  suma una sola vez por documento, de modo que una factura con varios cobros cuenta como una venta; un denominador
  en cero se muestra «n/a». La plantilla lleva versión y sólo se publica si su fuente cuadra con el mayor (A23).

Nada de aquí llama al escritor del diario: los reportes leen.
"""
import hashlib
import json
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from django.db.models import Q, Sum
from django.utils import timezone

from despacho.bitacora import registrar, transaccion_empresa
from despacho.contexto import actual
from despacho.permisos import puede

from . import bancos, cartera, catalogo, cierre as cierres, consultas, estados, parametros
from .contabilidad import nombre_periodo
from .models import Aplicacion, CuentaBancaria, CuentaFuncion, MapaVersion, PlantillaReporte, PolizaLinea, TerceroRol

CERO = Decimal("0.00")
DECIMA = Decimal("0.1")
MAX_COLUMNAS = 24
MAX_RENGLONES = 2000
SIN_TERCERO = "Sin tercero identificado"
CON_IVA, SIN_IVA, AMBOS = "Con IVA", "Sin IVA", "Ambos, rotulado"
FUERA_DEL_RESULTADO = ("apertura", "cierre")       # pólizas que no son operación del mes (saldos iniciales y traspaso del ejercicio)
PARAMETRO_AVISO = "reportes.concentracion_aviso"
ESTADOS = {"borrador": "Borrador", "publicada": "Publicada", "sustituida": "Sustituida", "retirada": "Retirada"}


class ErrorReporte(ValueError):
    def __init__(self, codigo, mensaje):
        self.codigo, self.mensaje = codigo, mensaje
        super().__init__(f"{codigo} · {mensaje}")


def _h(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def _texto(v):
    return " ".join(str(v or "").split())


def _exigir(permiso, mensaje):
    if not puede(actual().rol, permiso):
        e = ErrorReporte("REP-PERMISO", mensaje)
        e.permiso_denegado = {"permiso": permiso}
        raise e


def porcentaje(parte, total):
    """Parte de un total con un decimal (medio hacia arriba); None si el total es cero: se muestra «n/a»."""
    if not total:
        return None
    return (Decimal(parte) * 100 / Decimal(total)).quantize(DECIMA, rounding=ROUND_HALF_UP)


# ══════════════════════════════════════════════════════════════════════════════ El reporte y su forma congelada
@dataclass
class Col:
    clave: str
    titulo: str
    tipo: str = "texto"            # texto | importe | entero | pct | fecha
    total: bool = False            # la columna lleva total al pie


@dataclass
class Reporte:
    clave: str
    titulo: str
    iva: str                       # rótulo de IVA del catálogo (§10.4)
    periodo: str
    corte: date
    columnas: list
    filas: list = field(default_factory=list)          # dict por renglón; `_enlace` dice a dónde abre su detalle
    totales: dict = field(default_factory=dict)
    avisos: list = field(default_factory=list)
    contraste: list = field(default_factory=list)      # [dict(texto, reporte, mayor, cuadra)] · A23
    filtros: list = field(default_factory=list)        # textos legibles de lo que se filtró
    notas: list = field(default_factory=list)
    version: str = ""

    @property
    def cuadra(self):
        return all(c["cuadra"] for c in self.contraste)

    def congelar(self):
        """La copia que viaja en el paquete: sólo texto y números como texto, con la misma forma que la pantalla."""
        def v(col, x):
            if x is None:
                return None
            if col.tipo == "importe":
                return f"{Decimal(x).quantize(CERO):.2f}"
            if col.tipo == "pct":
                return str(x)
            if col.tipo == "fecha":
                return x.isoformat()
            if isinstance(x, Decimal):                         # un conteo o una fórmula: entero si lo es, texto si no
                return int(x) if x == x.to_integral_value() else str(x)
            return x
        return dict(
            clave=self.clave, titulo=self.titulo, iva=self.iva, periodo=self.periodo, corte=self.corte.isoformat(), version=self.version,
            columnas=[dict(clave=c.clave, titulo=c.titulo, tipo=c.tipo, total=c.total) for c in self.columnas],
            filas=[{c.clave: v(c, f[c.clave]) for c in self.columnas if c.clave in f} for f in self.filas],
            totales={c.clave: v(c, self.totales.get(c.clave)) for c in self.columnas if c.clave in self.totales},
            avisos=list(self.avisos), filtros=list(self.filtros), notas=list(self.notas),
            contraste=[dict(texto=c["texto"], reporte=f"{c['reporte']:.2f}", mayor=f"{c['mayor']:.2f}", cuadra=c["cuadra"]) for c in self.contraste])

    @classmethod
    def descongelar(cls, d):
        cols = [Col(**c) for c in d["columnas"]]

        def v(col, x):
            if x is None:
                return None
            if col.tipo == "importe":
                return Decimal(x)
            if col.tipo == "pct":
                return Decimal(x)
            if col.tipo == "fecha":
                return date.fromisoformat(x)
            return x
        return cls(clave=d["clave"], titulo=d["titulo"], iva=d["iva"], periodo=d["periodo"], corte=date.fromisoformat(d["corte"]),
                   columnas=cols, filas=[{c.clave: v(c, f[c.clave]) for c in cols if c.clave in f} for f in d["filas"]],
                   totales={c.clave: v(c, d["totales"][c.clave]) for c in cols if c.clave in d["totales"]},
                   avisos=list(d["avisos"]), filtros=list(d["filtros"]), notas=list(d["notas"]), version=d.get("version", ""),
                   contraste=[dict(texto=c["texto"], reporte=Decimal(c["reporte"]), mayor=Decimal(c["mayor"]), cuadra=c["cuadra"])
                              for c in d["contraste"]])


def celda(col, valor):
    """El texto de una cifra tal como se ve: la pantalla, el PDF y la nota usan la misma función. Una cifra que no se
    puede calcular (denominador en cero) se muestra «n/a»; una celda que no aplica al renglón queda vacía (ver `tabla`)."""
    if valor is None:
        return "n/a" if col.tipo in ("pct", "importe") else ""
    if col.tipo == "importe":
        return f"{Decimal(valor):,.2f}"
    if col.tipo == "pct":
        return f"{valor} %"
    if col.tipo == "fecha":
        return valor.strftime("%d/%m/%Y")
    return str(valor)


def tabla(r):
    """Renglones listos para pintar: [(celdas [(texto, tipo)], enlace)] y el pie de totales."""
    cuerpo = [([(celda(c, f[c.clave]) if c.clave in f else "", c.tipo) for c in r.columnas], f.get("_enlace")) for f in r.filas]
    pie = [(celda(c, r.totales[c.clave]) if c.clave in r.totales else ("Total" if i == 0 else ""), c.tipo)
           for i, c in enumerate(r.columnas)] if r.totales else []
    return cuerpo, pie


def version_de(periodo):
    """Versión de las cifras: la del cierre liberado o «preliminar» mientras el periodo no cierre (lo que falta se ve)."""
    c = cierres.vigente(periodo)
    return f"Cierre v{c.version}" if c is not None else "Preliminar (periodo sin cierre liberado)"


def _total(filas, columnas):
    # El neutro va con el tipo de la columna: un conteo en cero sumado como Decimal no se puede congelar en el paquete (R1).
    def cero(c):
        return CERO if c.tipo == "importe" else 0
    return {c.clave: sum((f.get(c.clave) or cero(c) for f in filas), cero(c)) for c in columnas if c.total}


def _renglon_contraste(texto, reporte, mayor):
    reporte, mayor = Decimal(reporte).quantize(CERO), Decimal(mayor).quantize(CERO)
    return dict(texto=texto, reporte=reporte, mayor=mayor, cuadra=reporte == mayor)


def _control(tipo, corte, tercero=None):
    """Saldo en el mayor de las cuentas de control de la cartera (RQ-19), de todos o de un tercero."""
    return sum((c["mayor"] for c in cartera.verificar_control(corte)
                if c["tipo"] == tipo and (tercero is None or c["tercero"].id == tercero)), CERO)


def _cuentas_de_rubro(rubro):
    """Cuentas cuyo rubro del estado de resultados es el pedido, con el mismo mapa que usan los estados financieros."""
    mapa = MapaVersion.objects.filter(estado="aprobado").order_by("-version").first() or catalogo.mapa_vigente()
    efectivos = catalogo.rubros_efectivos(mapa) if mapa else {}
    return {k for k, par in efectivos.items() if par and par[0] == rubro}


def _cuentas_de_ingresos():
    """(cuentas, aviso). Sin mapa de rubros se toman las cuentas de las funciones de venta, y se dice."""
    cuentas = _cuentas_de_rubro("INGRESOS")
    if cuentas:
        return cuentas, ""
    cuentas = set(CuentaFuncion.objects.filter(funcion__startswith="venta.").values_list("cuenta_id", flat=True))
    return cuentas, "No hay mapa de rubros: las ventas se toman de las cuentas de las funciones de venta."


def _ingresos_en_el_mayor(cuentas, ini, fin):
    """Movimiento neto (abonos − cargos) de las cuentas de ingresos, como lo lee el estado de resultados."""
    return -sum((neto for _per, cuenta, neto in estados._por_mes(ini, fin) if cuenta in cuentas), CERO)


def _agrupar_por_tercero(filas, columnas, clave):
    """Resumen por tercero de un detalle por documento: suma las cifras y cuenta los documentos."""
    grupos = {}
    for f in filas:
        g = grupos.setdefault(f["_tercero"], dict(tercero=f["tercero"], rfc=f["rfc"], documentos=0, _tercero=f["_tercero"],
                                                  **{c.clave: CERO for c in columnas if c.tipo == "importe"}))
        g["documentos"] += 1 if f.get("_doc") else 0
        for c in columnas:
            if c.tipo == "importe":
                g[c.clave] += f.get(c.clave) or CERO
    out = sorted(grupos.values(), key=lambda g: (g["_tercero"] is None, g["tercero"]))
    for g in out:
        g["_enlace"] = ("reporte", clave, g["_tercero"]) if g["_tercero"] is not None else None
    return out


COLS_TERCERO = [Col("tercero", "Tercero"), Col("rfc", "RFC"), Col("documentos", "Documentos", "entero", True)]


# ══════════════════════════════════════════════════════════════════════════════ F11.1 · Cartera por antigüedad (con IVA)
def antiguedad(tipo, periodo, tercero=None, nivel="resumen"):
    """Saldo por documento (UUID y moneda) en por vencer, 0–30, 31–60, 61–90 y más de 90 días, al cierre del periodo."""
    _ini, fin = consultas.limites(periodo)
    lado = "clientes" if tipo == "CXC" else "proveedores"
    cifras = [Col("por_vencer", "Por vencer", "importe", True)] + [Col(f"t{i}", t, "importe", True) for i, t in enumerate(cartera.TRAMOS)] \
        + [Col("saldo", "Saldo", "importe", True)]
    detalle = []
    for f in cartera.filas(tipo, fin, tercero=tercero):
        if not f.abierto:
            continue
        d = f.doc
        fila = dict(tercero=d.tercero.nombre, rfc=d.tercero.rfc, folio=d.folio, uuid=str(d.uuid_cfdi or ""), moneda=d.moneda, fecha=d.fecha,
                    vence=d.vence, dias=f.dias_vencido, por_vencer=f.saldo if f.tramo is None else CERO, saldo=f.saldo,
                    _tercero=d.tercero_id, _doc=d.id, _enlace=("poliza", d.poliza_id))
        for i in range(len(cartera.TRAMOS)):
            fila[f"t{i}"] = f.saldo if f.tramo == i else CERO
        detalle.append(fila)
    detalle.sort(key=lambda x: (x["tercero"], x["fecha"], x["folio"]))
    if nivel == "detalle":
        columnas = [Col("tercero", "Tercero"), Col("folio", "Folio"), Col("uuid", "UUID"), Col("moneda", "Moneda"), Col("fecha", "Fecha", "fecha"),
                    Col("vence", "Vence", "fecha"), Col("dias", "Días vencido", "entero")] + cifras
        filas = detalle
    else:
        columnas = COLS_TERCERO + cifras
        filas = _agrupar_por_tercero(detalle, cifras, f"antiguedad_{lado}")
    r = Reporte(clave=f"antiguedad_{lado}", titulo=f"Cartera por antigüedad · {lado}", iva=CON_IVA, periodo=periodo, corte=fin,
                columnas=columnas, filas=filas, totales=_total(filas, columnas), version=version_de(periodo))
    r.contraste = [_renglon_contraste(f"Σ saldos por documento = cuentas de control de {lado} en el mayor", r.totales["saldo"],
                                      _control(tipo, fin, tercero))]
    if not filas:
        r.notas.append(f"Sin documentos abiertos de {lado} al {fin:%d/%m/%Y}.")
    return r


# ══════════════════════════════════════════════════════════════════════════════ F11.2 · Ventas y cobros · Compras y pagos
def aplicado_del_mes(tipo, clases, ini, fin):
    """{documento: importe aplicado en el periodo}, **por fecha** (como la cartera a una fecha): lo aplicado en el mes menos
    lo que una reversión fechada en el mes devolvió. La reversión de enero no borra lo cobrado en diciembre —las cifras de
    un mes cerrado no cambian por lo que pasó después—: resta en enero. La misma regla usa el paquete (F07)."""
    q = (Aplicacion.objects.filter(documento__tipo=tipo, fecha_efecto__range=(ini, fin))
         .filter(Q(clase__in=clases) | Q(clase__in=cartera.DEVUELVEN, revierte_a__clase__in=clases))
         .values("documento_id").annotate(t=Sum("importe")))
    return {x["documento_id"]: x["t"] for x in q if x["t"]}


_aplicado_del_mes = aplicado_del_mes


def _netos_por_poliza(ini, fin, cuentas=None, excluir=None):
    """{póliza: cargos − abonos} de sus líneas en las cuentas pedidas (o en todas menos las excluidas), dentro del periodo."""
    q = PolizaLinea.objects.filter(poliza__fecha_economica__range=(ini, fin)).exclude(poliza__tipo__in=FUERA_DEL_RESULTADO)
    q = q.filter(cuenta_id__in=cuentas) if cuentas is not None else q.exclude(cuenta_id__in=excluir)
    return {x["poliza_id"]: (x["d"] or CERO) - (x["h"] or CERO) for x in q.values("poliza_id").annotate(d=Sum("debe"), h=Sum("haber"))}


def ventas_cobros(periodo, tercero=None, nivel="resumen"):
    """Facturado del mes (sin IVA y con IVA), cobrado del mes, cobrado de facturas de meses previos y lo que sigue por cobrar."""
    ini, fin = consultas.limites(periodo)
    ingresos, aviso = _cuentas_de_ingresos()
    por_poliza = {p: -n for p, n in _netos_por_poliza(ini, fin, cuentas=ingresos).items()}       # abonos − cargos
    cobrado = _aplicado_del_mes("CXC", ("cobro",), ini, fin)
    cifras = [Col("ventas", "Ventas del mes (sin IVA)", "importe", True), Col("facturado", "Facturado del mes (con IVA)", "importe", True),
              Col("cobrado_mes", "Cobrado de facturas del mes (con IVA)", "importe", True),
              Col("cobrado_previos", "Cobrado de meses previos (con IVA)", "importe", True),
              Col("por_cobrar", "Por cobrar al cierre (con IVA)", "importe", True)]
    detalle, vistas = [], set()
    for f in cartera.filas("CXC", fin):
        d = f.doc
        del_mes = ini <= d.fecha <= fin
        venta = CERO
        if d.poliza_id in por_poliza and d.poliza_id not in vistas:
            venta = por_poliza[d.poliza_id]
            vistas.add(d.poliza_id)                       # una póliza con varios documentos: su venta se cuenta una vez
        c = cobrado.get(d.id, CERO)
        if not (del_mes or venta or c or f.abierto):
            continue
        detalle.append(dict(tercero=d.tercero.nombre, rfc=d.tercero.rfc, folio=d.folio, fecha=d.fecha, ventas=venta,
                            facturado=d.total - f.cancelado if del_mes else CERO, cobrado_mes=c if del_mes else CERO,
                            cobrado_previos=CERO if del_mes else c, por_cobrar=f.saldo,
                            _tercero=d.tercero_id, _doc=d.id, _enlace=("poliza", d.poliza_id)))
    # Ingresos del mes que no nacieron con una factura de la cartera: notas de crédito, cancelaciones, ajustes. Se ven.
    otras = [p for p in por_poliza if p not in vistas and por_poliza[p]]
    if otras:
        terceros = {}
        for l in PolizaLinea.objects.filter(poliza_id__in=otras, tercero__isnull=False).select_related("tercero"):
            terceros.setdefault(l.poliza_id, {})[l.tercero_id] = l.tercero
        folios = {l.poliza_id: l.poliza for l in PolizaLinea.objects.filter(poliza_id__in=otras).select_related("poliza")}
        for p in sorted(otras):
            unico = list(terceros.get(p, {}).values())
            t = unico[0] if len(unico) == 1 else None
            pol = folios[p]
            detalle.append(dict(tercero=t.nombre if t else SIN_TERCERO, rfc=t.rfc if t else "", folio=f"Póliza {pol.folio}",
                                fecha=pol.fecha_economica, ventas=por_poliza[p], facturado=CERO, cobrado_mes=CERO, cobrado_previos=CERO,
                                por_cobrar=CERO, _tercero=t.id if t else None, _doc=None, _enlace=("poliza", p)))
    todo = detalle
    if tercero is not None:
        detalle = [f for f in detalle if f["_tercero"] == tercero]
    detalle.sort(key=lambda x: (x["_tercero"] is None, x["tercero"], x["fecha"], x["folio"]))
    if nivel == "detalle":
        columnas = [Col("tercero", "Cliente"), Col("folio", "Folio"), Col("fecha", "Fecha", "fecha")] + cifras
        filas = detalle
    else:
        columnas = [Col("tercero", "Cliente")] + COLS_TERCERO[1:] + cifras
        filas = _agrupar_por_tercero(detalle, cifras, "ventas_cobros")
    r = Reporte(clave="ventas_cobros", titulo="Ventas y cobros", iva=AMBOS, periodo=periodo, corte=fin, columnas=columnas, filas=filas,
                totales=_total(filas, columnas), version=version_de(periodo))
    if aviso:
        r.avisos.append(aviso)
    if tercero is None:
        r.contraste = [
            _renglon_contraste("Ventas del mes sin IVA = movimiento de las cuentas de ingresos en el mayor",
                               sum((f["ventas"] for f in todo), CERO), _ingresos_en_el_mayor(ingresos, ini, fin)),
            _renglon_contraste("Por cobrar = cuentas de control de clientes en el mayor", r.totales["por_cobrar"], _control("CXC", fin))]
    else:
        r.contraste = [_renglon_contraste("Por cobrar = cuenta de control del cliente en el mayor", r.totales["por_cobrar"],
                                          _control("CXC", fin, tercero))]
    r.notas.append("Una factura cuenta una vez, tenga uno o varios cobros. «Sin IVA» es lo que llegó a ingresos; «con IVA», el total del documento "
                   "menos lo cancelado. Cobrado es por fecha: una reversión resta en el mes en que se registró.")
    return r


def _cuentas_fuera_de_la_compra():
    """Cuentas que en una póliza de provisión no son la compra: la del proveedor y los impuestos (IVA, retenciones)."""
    control = set(TerceroRol.objects.values_list("subcuenta_id", flat=True))
    impuestos = set(CuentaFuncion.objects.filter(funcion__regex=r"^(iva|isr|ieps)\.").values_list("cuenta_id", flat=True))
    return control | impuestos


def compras_pagos(periodo, tercero=None, nivel="resumen"):
    """Facturado por los proveedores en el mes (sin IVA y con IVA), pagado, por pagar y calendario de vencimientos."""
    ini, fin = consultas.limites(periodo)
    por_poliza = _netos_por_poliza(ini, fin, excluir=_cuentas_fuera_de_la_compra())               # cargos − abonos
    pagado = _aplicado_del_mes("CXP", ("pago", "cheque"), ini, fin)
    en_30 = fin + timedelta(days=30)
    cifras = [Col("compras", "Compras del mes (sin IVA)", "importe", True), Col("facturado", "Facturado del mes (con IVA)", "importe", True),
              Col("pagado_mes", "Pagado de facturas del mes (con IVA)", "importe", True),
              Col("pagado_previos", "Pagado de meses previos (con IVA)", "importe", True),
              Col("por_pagar", "Por pagar al cierre (con IVA)", "importe", True), Col("vencido", "Ya vencido", "importe", True),
              Col("vence_30", "Vence en 30 días", "importe", True), Col("vence_despues", "Vence después", "importe", True)]
    detalle, vistas = [], set()
    for f in cartera.filas("CXP", fin, tercero=tercero):
        d = f.doc
        del_mes = ini <= d.fecha <= fin
        compra = CERO
        if d.poliza_id in por_poliza and d.poliza_id not in vistas:
            compra = por_poliza[d.poliza_id]
            vistas.add(d.poliza_id)
        p = pagado.get(d.id, CERO)
        if not (del_mes or compra or p or f.abierto):
            continue
        vencido = f.saldo if f.dias_vencido > 0 else CERO
        en_plazo = f.saldo if not vencido and d.vence is not None and d.vence <= en_30 else CERO
        detalle.append(dict(tercero=d.tercero.nombre, rfc=d.tercero.rfc, folio=d.folio, fecha=d.fecha, vence=d.vence, compras=compra,
                            facturado=d.total - f.cancelado if del_mes else CERO, pagado_mes=p if del_mes else CERO,
                            pagado_previos=CERO if del_mes else p,
                            por_pagar=f.saldo, vencido=vencido, vence_30=en_plazo, vence_despues=f.saldo - vencido - en_plazo,
                            _tercero=d.tercero_id, _doc=d.id, _enlace=("poliza", d.poliza_id)))
    # R2 · Lo que en el mes redujo la compra sin ser una factura: notas de crédito y cancelaciones de proveedores. Se ven,
    # con su póliza, igual que en ventas; sin ellas la compra del mes y la concentración salían infladas.
    for a in (Aplicacion.objects.filter(documento__tipo="CXP", clase__in=("nota", "cancelacion"), fecha_efecto__range=(ini, fin))
              .select_related("documento", "documento__tercero", "poliza").order_by("fecha_efecto", "id")):
        d = a.documento
        if a.poliza_id in vistas or not por_poliza.get(a.poliza_id) or (tercero is not None and d.tercero_id != tercero):
            continue
        vistas.add(a.poliza_id)
        detalle.append(dict(tercero=d.tercero.nombre, rfc=d.tercero.rfc, folio=f"Póliza {a.poliza.folio} ({cartera.CLASES[a.clase].lower()} de {d.folio})",
                            fecha=a.fecha_efecto, vence=None, compras=por_poliza[a.poliza_id], facturado=CERO, pagado_mes=CERO, pagado_previos=CERO,
                            por_pagar=CERO, vencido=CERO, vence_30=CERO, vence_despues=CERO, _tercero=d.tercero_id, _doc=None,
                            _enlace=("poliza", a.poliza_id)))
    detalle.sort(key=lambda x: (x["tercero"], x["fecha"], x["folio"]))
    if nivel == "detalle":
        columnas = [Col("tercero", "Proveedor"), Col("folio", "Folio"), Col("fecha", "Fecha", "fecha"), Col("vence", "Vence", "fecha")] + cifras
        filas = detalle
    else:
        columnas = [Col("tercero", "Proveedor")] + COLS_TERCERO[1:] + cifras
        filas = _agrupar_por_tercero(detalle, cifras, "compras_pagos")
    r = Reporte(clave="compras_pagos", titulo="Compras y pagos", iva=AMBOS, periodo=periodo, corte=fin, columnas=columnas, filas=filas,
                totales=_total(filas, columnas), version=version_de(periodo))
    r.contraste = [_renglon_contraste("Por pagar = cuentas de control de proveedores en el mayor", r.totales["por_pagar"],
                                      _control("CXP", fin, tercero))]
    r.notas.append("«Sin IVA» es lo que la póliza de provisión cargó fuera de impuestos y de la cuenta del proveedor (gasto, inventario o "
                   "activo). El calendario parte el saldo por pagar según su vencimiento; sin fecha de vencimiento va en «vence después».")
    r.notas.append("Las compras sin IVA no tienen un rubro único en el mayor contra el cual cuadrar (van a gasto, inventario o activo): "
                   "su contraste es el saldo por pagar. Las notas de crédito y cancelaciones del mes restan, con su póliza; «facturado» "
                   "no incluye lo cancelado.")
    return r


# ══════════════════════════════════════════════════════════════════════════════ F11.3 · Concentración y margen (sin IVA)
def concentracion(periodo, lado="clientes", limite=None):
    """Porcentaje de cada cliente (ventas) o proveedor (compras) sobre el total del mes, sin IVA; avisa si uno supera el
    parámetro (30 % de fábrica). Con `limite`, los principales y un renglón con el resto (paquete del dueño: cinco)."""
    if lado not in ("clientes", "proveedores"):
        raise ErrorReporte("REP-LADO", "La concentración es de clientes o de proveedores.")
    base = ventas_cobros(periodo) if lado == "clientes" else compras_pagos(periodo)
    cifra = "ventas" if lado == "clientes" else "compras"
    que = "las ventas" if lado == "clientes" else "las compras"
    renglones = sorted((f for f in base.filas if f[cifra]), key=lambda f: (-f[cifra], f["tercero"]))
    total = sum((f[cifra] for f in renglones), CERO)
    filas, acumulado = [], CERO
    for n, f in enumerate(renglones, 1):
        acumulado += f[cifra]
        filas.append(dict(lugar=n, tercero=f["tercero"], rfc=f["rfc"], importe=f[cifra], parte=porcentaje(f[cifra], total),
                          acumulado=porcentaje(acumulado, total), _tercero=f["_tercero"],
                          _enlace=("reporte", base.clave, f["_tercero"]) if f["_tercero"] is not None else None))
    columnas = [Col("lugar", "#", "entero"), Col("tercero", "Cliente" if lado == "clientes" else "Proveedor"), Col("rfc", "RFC"),
                Col("importe", f"{'Ventas' if lado == 'clientes' else 'Compras'} del mes (sin IVA)", "importe", True),
                Col("parte", "% del total", "pct"), Col("acumulado", "% acumulado", "pct")]
    r = Reporte(clave=f"concentracion_{lado}", titulo=f"Concentración · {lado}", iva=SIN_IVA, periodo=periodo, corte=base.corte,
                columnas=columnas, filas=filas, totales=dict(importe=total), version=base.version, avisos=list(base.avisos))
    umbral = parametros.entero(PARAMETRO_AVISO, base.corte)
    if umbral is None:
        r.avisos.append(f"Falta el parámetro «{PARAMETRO_AVISO}»: no se evalúa el aviso de concentración.")
    else:
        for f in filas:
            if f["parte"] is not None and f["parte"] > umbral and f["_tercero"] is not None:
                r.avisos.append(f"{f['tercero']} concentra {f['parte']} % de {que} del mes: supera el {umbral} % del parámetro.")
    if not total:
        r.notas.append(f"Sin {que[4:]} en {nombre_periodo(periodo)}: el porcentaje se muestra n/a.")
    if lado == "clientes":
        r.contraste = [c for c in base.contraste if c["texto"].startswith("Ventas")]
    if limite and len(filas) > limite:
        resto = filas[limite:]
        suma = sum((f["importe"] for f in resto), CERO)
        r.filas = filas[:limite] + [dict(lugar=None, tercero=f"Resto ({len(resto)} {lado})", rfc="", importe=suma, parte=porcentaje(suma, total),
                                         acumulado=porcentaje(total, total), _tercero=None, _enlace=None)]
        r.filtros.append(f"Los {limite} principales y el resto")
    return r


def margen(periodo):
    """Ventas netas, costo de ventas, utilidad bruta y margen del mes y del acumulado, sin IVA, tal como salen en el estado
    de resultados. Con costo pendiente el margen es provisional y se dice; con ventas en cero, el margen es n/a."""
    ini, fin = consultas.limites(periodo)
    e = estados.calcular(periodo)
    res = e.contenido["resultados"]
    por = {estados._clave(x["clave"]): x for x in res["renglones"] if x["tipo"] == "rubro"}

    def de(rubro, campo):
        return Decimal(por[rubro][campo]) if rubro in por else CERO
    filas = []
    for rubro, nombre, signo in (("INGRESOS", "Ventas netas", 1), ("COSTO_DE_VENTAS", "Costo de ventas", -1)):
        filas.append(dict(concepto=nombre, mes=signo * de(rubro, "mes"), acumulado=signo * de(rubro, "acumulado"), _enlace=("estados",)))
    bruta = dict(concepto="Utilidad bruta", mes=filas[0]["mes"] - filas[1]["mes"], acumulado=filas[0]["acumulado"] - filas[1]["acumulado"],
                 _enlace=("estados",))
    filas.append(bruta)
    columnas = [Col("concepto", "Concepto"), Col("mes", "Mes (sin IVA)", "importe"), Col("acumulado", "Acumulado (sin IVA)", "importe"),
                Col("margen_mes", "Margen del mes", "pct"), Col("margen_acumulado", "Margen acumulado", "pct")]
    bruta["margen_mes"], bruta["margen_acumulado"] = porcentaje(bruta["mes"], filas[0]["mes"]), porcentaje(bruta["acumulado"], filas[0]["acumulado"])
    r = Reporte(clave="margen", titulo="Margen bruto", iva=SIN_IVA, periodo=periodo, corte=fin, columnas=columnas, filas=filas,
                version=version_de(periodo))
    ingresos, aviso = _cuentas_de_ingresos()
    if aviso:
        r.avisos.append(aviso)
    if res["provisional"]:
        r.avisos.append("Costo pendiente · margen provisional: hay inventario y ventas sin costo de ventas registrado. El sistema no inventa el costo.")
    if not filas[0]["mes"]:
        r.notas.append(f"Sin ventas en {nombre_periodo(periodo)}: el margen del mes se muestra n/a.")
    r.contraste = [_renglon_contraste("Ventas netas del mes = movimiento de las cuentas de ingresos en el mayor", filas[0]["mes"],
                                      _ingresos_en_el_mayor(ingresos, ini, fin))]
    return r


# ══════════════════════════════════════════════════════════════════════════════ Catálogo §10.4
# ═══════════════════════════════════════════════════════════════════════ F14.1 · MA-08 · Cédula de conciliación bancaria
def cuentas_con_movimiento(periodo):
    """Las cuentas bancarias con movimiento del banco o pólizas en el periodo (las que llevan cédula en el paquete)."""
    from .models import MovimientoBancario
    ini, fin = consultas.limites(periodo)
    con_mov = set(MovimientoBancario.objects.filter(fecha_op__range=(ini, fin)).values_list("cuenta_bancaria_id", flat=True))
    con_pol = set(PolizaLinea.objects.filter(poliza__fecha_economica__range=(ini, fin))
                  .values_list("cuenta_id", flat=True).distinct())
    return [cb for cb in CuentaBancaria.objects.order_by("cuenta_id") if cb.id in con_mov or cb.cuenta_id in con_pol]


def cedula_conciliacion(cb, periodo):
    """(resumen, detalle, extra): la cédula de una cuenta, calculada de `bancos.conciliar` (las mismas cifras de la pantalla).

    Resumen: saldo del banco − cheques en tránsito + depósitos en tránsito = libros, y la diferencia. Detalle: partidas en
    tránsito, movimientos sin póliza y movimientos conciliados con su póliza. `extra` lleva cuenta, revisión y huella para el
    encabezado del Excel y el PDF."""
    c = bancos.conciliar(cb, periodo)
    corte = c["al"]
    unidad = cb.moneda
    resumen = Reporte(clave=f"conciliacion|{cb.cuenta_id}|resumen", titulo=f"Conciliación {cb.alias} · Resumen", iva="—", periodo=periodo,
                      corte=corte, columnas=[Col("concepto", "Concepto"), Col("importe", f"Importe ({unidad})", "importe")])
    faltante = c["saldo_banco"] is None

    def fila(concepto, importe):
        resumen.filas.append(dict(concepto=concepto, importe=importe))
    fila(f"Saldo según el banco al {c['fecha_banco']:%d/%m/%Y}" if c["fecha_banco"] else "Saldo según el banco: sin estado (sin datos)",
         c["saldo_banco"])
    fila("(−) Cheques y cargos en tránsito", c["cheques"])
    fila("(+) Depósitos en tránsito", c["depositos"])
    fila("(=) Saldo conciliado", c["conciliado"])
    fila(f"Saldo en libros ({cb.cuenta_id}) al {corte:%d/%m/%Y}", c["libros"])
    fila("Diferencia", c["diferencia"])
    if faltante:
        resumen.avisos.append("Sin estado del banco hasta el corte: «sin datos» no es cero; la cédula no está completa.")
    for h in c["huecos"]:
        resumen.avisos.append(f"Falta estado entre el {h['desde']:%d/%m/%Y} y el {h['hasta']:%d/%m/%Y}.")
    if c["sin_poliza"]:
        resumen.avisos.append(f"{len(c['sin_poliza'])} movimiento(s) del banco sin póliza que lo explique: la diferencia no es 0.00 mientras existan.")
    if not c["completo"] and not faltante:
        resumen.avisos.append(f"El estado del banco llega al {c['fecha_banco']:%d/%m/%Y}, antes del cierre del periodo.")
    # El contraste se calcula aparte, desde las líneas del mayor (no se copia la cifra de la conciliación).
    if cb.moneda == actual().empresa.moneda_registro:
        mayor = consultas.saldo(cb.cuenta_id, hasta=corte) * cb.signo
    else:
        from .contabilidad import unidades_y_libros
        mayor = unidades_y_libros(cb.cuenta_id, corte)[0] * cb.signo
    resumen.contraste.append(dict(texto=f"Saldo en libros contra el mayor de {cb.cuenta_id}", reporte=c["libros"],
                                  mayor=mayor, cuadra=c["libros"] == mayor))
    detalle = Reporte(clave=f"conciliacion|{cb.cuenta_id}|detalle", titulo=f"Conciliación {cb.alias} · Detalle", iva="—", periodo=periodo,
                      corte=corte, columnas=[Col("clase", "Clase"), Col("fecha", "Fecha", "fecha"), Col("referencia", "Referencia"),
                                             Col("concepto", "Concepto"), Col("poliza", "Póliza"), Col("importe", f"Importe ({unidad})", "importe")])
    for t in c["transito"]:
        detalle.filas.append(dict(clase="Cheque o cargo en tránsito" if t["efecto"] < 0 else "Depósito en tránsito", fecha=t["fecha"],
                                  referencia=str(t["ref"]), concepto=str(t["concepto"])[:120], poliza=t["poliza"].folio, importe=t["importe"]))
    for x in c["sin_poliza"]:
        m = x["mov"]
        detalle.filas.append(dict(clase="Movimiento del banco sin póliza", fecha=m.fecha_op, referencia=m.mov_id, concepto=m.descripcion[:120],
                                  poliza="", importe=x["falta"]))
    for x in c["conciliados"]:
        m = x["mov"]
        detalle.filas.append(dict(clase="Conciliado", fecha=m.fecha_op, referencia=m.mov_id, concepto=m.descripcion[:120],
                                  poliza=x["poliza"].folio, importe=m.abono - m.cargo))
    r = c["revisada"]
    revision = (f"{r.revisada_por} · {timezone.localtime(r.revisada_en):%d/%m/%Y %H:%M}" + ("" if c["vigente"] else " · las cifras cambiaron después")
                if r is not None else "Sin revisar")
    huella = hashlib.sha256(json.dumps([resumen.congelar(), detalle.congelar()], sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    extra = (("Cuenta", f"{cb.cuenta_id} · {cb.alias} · {cb.banco}"), ("Revisó", revision), ("Huella", huella))
    return resumen, detalle, extra


@dataclass(frozen=True)
class Entrada:
    clave: str
    titulo: str
    formula: str
    iva: str
    usuario: str
    destino: tuple                 # ("reporte", clave) | ("ruta", nombre[, argumento])


CATALOGO = (
    Entrada("balanza", "Balanza a nivel 1, 2 y 3", "Saldo inicial, debe, haber, saldo final; Σ deudores = Σ acreedores.", "Según cuenta",
            "Contador, diaria; congelada al cierre.", ("ruta", "balanza")),
    Entrada("diario", "Diario y mayor", "Pólizas por tipo y folio; movimientos por cuenta con saldo corrido.", "—", "Contador y auxiliar.",
            ("ruta", "polizas")),
    Entrada("auxiliar", "Auxiliar de cuenta o tercero", "Fecha, póliza, concepto, debe, haber, saldo; enlace al soporte.", "—",
            "Auxiliar, a demanda.", ("ruta", "mayor")),
    Entrada("resultados", "Estado de resultados", "Ingresos − costo − gastos ± resultado financiero; mes, acumulado, comparativo.", SIN_IVA,
            "Dueño, mensual.", ("ruta", "estados")),
    Entrada("situacion", "Situación financiera", "Activo = pasivo + capital, por rubro.", "—", "Dueño, mensual.", ("ruta", "estados")),
    Entrada("flujo", "Flujo de efectivo", "Directo e indirecto; ambos = Δ efectivo ± efecto cambiario.", CON_IVA, "Contador y dueño, mensual.",
            ("ruta", "estados")),
    Entrada("antiguedad_clientes", "Cartera por antigüedad · clientes", "Saldo por UUID y moneda en 0–30, 31–60, 61–90 y más de 90 días.",
            CON_IVA, "Auxiliar semanal; dueño mensual.", ("reporte", "antiguedad_clientes")),
    Entrada("antiguedad_proveedores", "Cartera por antigüedad · proveedores", "Saldo por UUID y moneda en 0–30, 31–60, 61–90 y más de 90 días.",
            CON_IVA, "Auxiliar semanal; dueño mensual.", ("reporte", "antiguedad_proveedores")),
    Entrada("estado_de_cuenta", "Estado de cuenta por tercero", "Documentos, aplicaciones, notas y saldo a una fecha.", CON_IVA, "A demanda.",
            ("ruta", "cartera", "clientes")),
    Entrada("ventas_cobros", "Ventas y cobros", "Facturado del mes, cobrado del mes, cobrado de meses previos.", AMBOS, "Dueño, mensual.",
            ("reporte", "ventas_cobros")),
    Entrada("compras_pagos", "Compras y pagos", "Facturado, pagado, por pagar y calendario de vencimientos.", AMBOS, "Dueño, mensual.",
            ("reporte", "compras_pagos")),
    Entrada("concentracion_clientes", "Concentración · clientes", "Porcentaje por cliente sobre el total; aviso si uno supera 30 %.", SIN_IVA,
            "Dueño, mensual.", ("reporte", "concentracion_clientes")),
    Entrada("concentracion_proveedores", "Concentración · proveedores", "Porcentaje por proveedor sobre el total; aviso si uno supera 30 %.",
            SIN_IVA, "Dueño, mensual.", ("reporte", "concentracion_proveedores")),
    Entrada("margen", "Margen bruto", "Ventas netas − costo de ventas; margen sobre ventas. Con costo pendiente, provisional.", SIN_IVA,
            "Dueño, mensual.", ("reporte", "margen")),
    Entrada("cobertura", "CFDI sin póliza · póliza sin CFDI", "Cruce por UUID contra metadatos.", "—", "Auxiliar, diario.", ("ruta", "facturas")),
    Entrada("rep", "PPD cobradas sin REP · PUE sin banco", "Aplicaciones sin complemento; contado sin movimiento.", "—",
            "Auxiliar, días 1 a 5 y cierre.", ("ruta", "cierre")),
    Entrada("conciliacion", "Conciliación bancaria", "Banco − cheques en tránsito + depósitos en tránsito = libros.", "—", "Contador, mensual.",
            ("ruta", "reportes_conciliacion")),
    Entrada("sucursales", "Resultados por sucursal", "Ingresos y gastos por dimensión, con «Por asignar».", SIN_IVA, "Dueño, mensual.",
            ("ruta", "sucursales")),
    Entrada("valuacion", "Valuación cambiaria", "Partida, unidades, valor en libros, tipo de cierre, diferencia.", "—", "Contador, mensual.",
            ("ruta", "dolares")),
)
FIJOS = {
    "antiguedad_clientes": lambda periodo, tercero=None, nivel="resumen": antiguedad("CXC", periodo, tercero, nivel),
    "antiguedad_proveedores": lambda periodo, tercero=None, nivel="resumen": antiguedad("CXP", periodo, tercero, nivel),
    "ventas_cobros": ventas_cobros,
    "compras_pagos": compras_pagos,
    "concentracion_clientes": lambda periodo, tercero=None, nivel="resumen": concentracion(periodo, "clientes"),
    "concentracion_proveedores": lambda periodo, tercero=None, nivel="resumen": concentracion(periodo, "proveedores"),
    "margen": lambda periodo, tercero=None, nivel="resumen": margen(periodo),
}
CON_DETALLE = ("antiguedad_clientes", "antiguedad_proveedores", "ventas_cobros", "compras_pagos")


def fijo(clave, periodo, tercero=None, nivel="resumen"):
    if clave not in FIJOS:
        raise ErrorReporte("REP-CLAVE", "Ese reporte no está en el catálogo.")
    if clave not in CON_DETALLE:
        tercero, nivel = None, "resumen"
    r = FIJOS[clave](periodo, tercero=tercero, nivel="detalle" if tercero is not None else nivel)
    if tercero is not None:
        nombres = {f["tercero"] for f in r.filas}
        r.filtros.append("Tercero: " + (", ".join(sorted(nombres)) if nombres else f"#{tercero}"))
    elif clave in CON_DETALLE:
        r.filtros.append("Por documento" if nivel == "detalle" else "Resumen por tercero")
    return r


# ══════════════════════════════════════════════════════════════════════════════ F11.4 · Generador declarativo (M12)
@dataclass(frozen=True)
class Campo:
    titulo: str
    tipo: str = "texto"            # texto | fecha | importe | entero
    medida: bool = False           # cifra que se suma
    grano: str = ""                # la cifra pertenece a una llave más gruesa que el renglón: se suma una vez por llave
    cuenta: bool = False           # la medida es un conteo de llaves distintas (documentos)


def _f_diario(periodo):
    ini, fin = consultas.limites(periodo)
    q = (PolizaLinea.objects.filter(poliza__fecha_economica__range=(ini, fin)).exclude(poliza__tipo="apertura")
         .select_related("poliza", "cuenta", "tercero").order_by("poliza__fecha_economica", "poliza_id", "renglon"))
    for l in q:
        p = l.poliza
        yield dict(fecha=p.fecha_economica, poliza=p.folio, tipo=p.tipo, cuenta=l.cuenta_id, cuenta_nombre=l.cuenta.nombre,
                   mayor=l.cuenta_id[:3], tercero=l.tercero.nombre if l.tercero else "", documento=l.documento or "",
                   sucursal=l.sucursal or "", concepto=l.concepto or p.concepto, debe=l.debe, haber=l.haber, neto=l.debe - l.haber,
                   _enlace=("poliza", p.id), _llaves={})


def _c_diario(periodo, _filas):
    b = consultas.balanza(periodo, 3)
    ini, fin = consultas.limites(periodo)
    t = (PolizaLinea.objects.filter(poliza__fecha_economica__range=(ini, fin)).exclude(poliza__tipo="apertura")
         .aggregate(d=Sum("debe"), h=Sum("haber")))
    return [_renglon_contraste("Σ cargos de las líneas del diario = cargos de la balanza", t["d"] or CERO, b.debe),
            _renglon_contraste("Σ abonos de las líneas del diario = abonos de la balanza", t["h"] or CERO, b.haber)]


def _f_balanza(periodo):
    for r in consultas.balanza(periodo, 3).renglones:
        yield dict(cuenta=r.codigo, nombre=r.nombre, mayor=r.codigo[:3], naturaleza=r.naturaleza, inicial=r.inicial, debe=r.debe, haber=r.haber,
                   final=r.final, _enlace=("cuenta", r.codigo), _llaves={})


def _c_balanza(periodo, _filas):
    b = consultas.balanza(periodo, 3)
    _ini, fin = consultas.limites(periodo)
    t = PolizaLinea.objects.filter(poliza__fecha_economica__lte=fin).aggregate(d=Sum("debe"), h=Sum("haber"))
    return [_renglon_contraste("Σ saldos finales deudores = Σ saldos finales acreedores", b.final_d, b.final_a),
            _renglon_contraste("Σ saldos finales de la balanza = cargos − abonos de todas las líneas del libro",
                               sum((r.final for r in b.renglones), CERO), (t["d"] or CERO) - (t["h"] or CERO))]


def _f_cartera(periodo):
    _ini, fin = consultas.limites(periodo)
    for tipo in ("CXC", "CXP"):
        for f in cartera.filas(tipo, fin):
            d = f.doc
            vencido = f.saldo if f.dias_vencido > 0 else CERO
            yield dict(tipo="Por cobrar" if tipo == "CXC" else "Por pagar", tercero=d.tercero.nombre, rfc=d.tercero.rfc, folio=d.folio,
                       uuid=str(d.uuid_cfdi or ""), moneda=d.moneda, fecha=d.fecha, vence=d.vence, metodo=d.metodo or "",
                       estado="Abierto" if f.abierto else "Liquidado", dias_vencido=f.dias_vencido, total=d.total, aplicado=f.aplicado,
                       saldo=f.saldo, vencido=vencido, por_vencer=f.saldo - vencido, documentos=1,
                       _enlace=("poliza", d.poliza_id), _llaves={"documento": d.id})


def _c_cartera(periodo, _filas):
    _ini, fin = consultas.limites(periodo)
    saldo = {t: sum((f.saldo for f in cartera.filas(t, fin)), CERO) for t in ("CXC", "CXP")}
    return [_renglon_contraste("Σ saldos por documento de clientes = sus cuentas de control en el mayor", saldo["CXC"], _control("CXC", fin)),
            _renglon_contraste("Σ saldos por documento de proveedores = sus cuentas de control en el mayor", saldo["CXP"], _control("CXP", fin))]


def _f_aplicaciones(periodo):
    ini, fin = consultas.limites(periodo)
    # R4 · Por fecha: el par aplicación–reversión dentro del periodo no se lista (se anulan); la aplicación cuya reversión
    # es de un mes posterior sí cuenta en éste, y la reversión de una aplicación de un mes anterior resta en éste.
    q = (Aplicacion.objects.filter(fecha_efecto__range=(ini, fin), documento__tipo__in=("CXC", "CXP"))
         .select_related("documento", "documento__tercero", "poliza", "revierte_a").prefetch_related("reversiones").order_by("fecha_efecto", "id"))
    for a in q:
        if a.clase in cartera.DEVUELVEN:
            if a.revierte_a.fecha_efecto >= ini:
                continue
        elif any(x.fecha_efecto <= fin for x in a.reversiones.all()):
            continue
        d = a.documento
        yield dict(tipo="Por cobrar" if d.tipo == "CXC" else "Por pagar", tercero=d.tercero.nombre, rfc=d.tercero.rfc, folio=d.folio,
                   uuid=str(d.uuid_cfdi or ""), fecha_documento=d.fecha, fecha=a.fecha_efecto, clase=cartera.CLASES.get(a.clase, a.clase),
                   poliza=a.poliza.folio, importe=a.importe, iva=a.iva_trasladado, total_documento=d.total, documentos=1, aplicaciones=1,
                   _enlace=("poliza", a.poliza_id), _llaves={"documento": d.id})


def _f_banco(periodo):
    for cb in CuentaBancaria.objects.select_related("cuenta").order_by("id"):
        for f in bancos.movimientos(cb, periodo):
            m = f["mov"]
            yield dict(cuenta=cb.alias, fecha=m.fecha_op, referencia=m.referencia, descripcion=m.descripcion,
                       estado=bancos.ESTADOS_MOVIMIENTO[f["estado"]], poliza=f["poliza"].folio if f["poliza"] else "", cargo=m.cargo,
                       abono=m.abono, neto=m.abono - m.cargo, movimientos=1, _enlace=("movimiento", m.id), _llaves={},
                       _libros=sum((l.debe - l.haber for l in bancos.lineas_en_libros(bancos.hecho_de(m))), CERO)
                       if f["estado"] == "contabilizado" else None)


def _c_banco(_periodo, filas):
    con = [f for f in filas if f["_libros"] is not None]
    return [_renglon_contraste(f"Neto de los {len(con)} movimientos con póliza = neto de sus líneas en la cuenta contable del banco",
                               sum((f["neto"] for f in con), CERO), sum((f["_libros"] for f in con), CERO))]


T, F, I, E = "texto", "fecha", "importe", "entero"
FUENTES = {
    "diario": dict(titulo="Diario (líneas de póliza del periodo)", leer=_f_diario, contraste=_c_diario, campos={
        "fecha": Campo("Fecha", F), "poliza": Campo("Póliza"), "tipo": Campo("Tipo de póliza"), "cuenta": Campo("Cuenta"),
        "cuenta_nombre": Campo("Nombre de la cuenta"), "mayor": Campo("Cuenta de mayor"), "tercero": Campo("Tercero"),
        "documento": Campo("Documento"), "sucursal": Campo("Sucursal"), "concepto": Campo("Concepto"),
        "debe": Campo("Debe", I, True), "haber": Campo("Haber", I, True), "neto": Campo("Cargos − abonos", I, True)}),
    "balanza": dict(titulo="Balanza del periodo (cuentas afectables)", leer=_f_balanza, contraste=_c_balanza, campos={
        "cuenta": Campo("Cuenta"), "nombre": Campo("Nombre"), "mayor": Campo("Cuenta de mayor"), "naturaleza": Campo("Naturaleza"),
        "inicial": Campo("Saldo inicial", I, True), "debe": Campo("Debe", I, True), "haber": Campo("Haber", I, True),
        "final": Campo("Saldo final", I, True)}),
    "cartera": dict(titulo="Cartera por documento al cierre del periodo (con IVA)", leer=_f_cartera, contraste=_c_cartera, campos={
        "tipo": Campo("Cartera"), "tercero": Campo("Tercero"), "rfc": Campo("RFC"), "folio": Campo("Folio"), "uuid": Campo("UUID"),
        "moneda": Campo("Moneda"), "fecha": Campo("Fecha", F), "vence": Campo("Vence", F), "metodo": Campo("Método de pago"),
        "estado": Campo("Estado"), "dias_vencido": Campo("Días vencido", E), "total": Campo("Total del documento", I, True),
        "aplicado": Campo("Aplicado", I, True), "saldo": Campo("Saldo", I, True), "vencido": Campo("Vencido", I, True),
        "por_vencer": Campo("Por vencer", I, True), "documentos": Campo("Documentos", E, True, "documento", True)}),
    "aplicaciones": dict(titulo="Cobros, pagos y notas aplicados en el periodo (con IVA)", leer=_f_aplicaciones, contraste=_c_cartera, campos={
        "tipo": Campo("Cartera"), "tercero": Campo("Tercero"), "rfc": Campo("RFC"), "folio": Campo("Folio"), "uuid": Campo("UUID"),
        "fecha_documento": Campo("Fecha del documento", F), "fecha": Campo("Fecha de la aplicación", F), "clase": Campo("Clase"),
        "poliza": Campo("Póliza"), "importe": Campo("Importe aplicado", I, True), "iva": Campo("IVA de la aplicación", I, True),
        "total_documento": Campo("Total del documento", I, True, "documento"),
        "documentos": Campo("Documentos", E, True, "documento", True), "aplicaciones": Campo("Aplicaciones", E, True)}),
    "banco": dict(titulo="Movimientos del estado bancario del periodo", leer=_f_banco, contraste=_c_banco, campos={
        "cuenta": Campo("Cuenta bancaria"), "fecha": Campo("Fecha", F), "referencia": Campo("Referencia"), "descripcion": Campo("Descripción"),
        "estado": Campo("Estado"), "poliza": Campo("Póliza"), "cargo": Campo("Cargos", I, True), "abono": Campo("Abonos", I, True),
        "neto": Campo("Abonos − cargos", I, True), "movimientos": Campo("Movimientos", E, True)}),
}
LLAVES = ("fuente", "columnas", "filtros", "agrupar", "formulas", "orden")
TOPE_CIFRA = Decimal("1e12")                                # constantes de fórmula y valores de filtro: menores que un billón
OPERADORES = {"=": "es", "!=": "no es", ">": "mayor que", ">=": "mayor o igual que", "<": "menor que", "<=": "menor o igual que",
              "contiene": "contiene", "empieza": "empieza con"}
OPERACIONES = {"+": "más", "-": "menos", "*": "por", "/": "entre", "%": "% de"}


def _valor_filtro(campo, op, crudo):
    """El valor de un filtro es un dato: se convierte al tipo del campo o se rechaza. Nunca se interpreta."""
    if isinstance(crudo, (dict, list)) or crudo is None:
        raise ErrorReporte("REP-FILTRO", f"El filtro de «{campo.titulo}» necesita un valor sencillo.")
    crudo = str(crudo).strip()
    if len(crudo) > 120:
        raise ErrorReporte("REP-FILTRO", f"El valor del filtro de «{campo.titulo}» es demasiado largo.")
    if op in ("contiene", "empieza"):
        if campo.tipo != T:
            raise ErrorReporte("REP-FILTRO", f"«{OPERADORES[op]}» sólo aplica a textos; «{campo.titulo}» no lo es.")
        return crudo
    try:
        if campo.tipo == I:
            v = Decimal(crudo.replace(",", ""))
            if not v.is_finite() or abs(v) >= TOPE_CIFRA or v.as_tuple().exponent < -6:
                raise InvalidOperation
            return f"{v:f}"
        if campo.tipo == E:
            if not (crudo.lstrip("+-").isascii() and len(crudo) <= 12):
                raise ValueError
            return str(int(crudo))
        if campo.tipo == F:
            return date.fromisoformat(crudo).isoformat()
    except (InvalidOperation, ValueError):
        raise ErrorReporte("REP-FILTRO", f"«{crudo}» no es un valor válido para «{campo.titulo}».") from None
    if op not in ("=", "!="):
        raise ErrorReporte("REP-FILTRO", f"Un texto se compara con «es», «no es», «contiene» o «empieza con»; no con «{OPERADORES[op]}».")
    return crudo


def validar(definicion):
    """Revisa la definición contra la lista cerrada de fuentes, campos y operadores y la devuelve normalizada.
    Rechaza con código: REP-DEF, REP-FUENTE, REP-CAMPO, REP-COLS, REP-FILTRO, REP-AGREGA, REP-FORMULA, REP-ORDEN."""
    if not isinstance(definicion, dict):
        raise ErrorReporte("REP-DEF", "La plantilla es una definición con fuente, columnas, filtros, agrupación, fórmulas y orden.")
    extra = sorted(set(definicion) - set(LLAVES))
    if extra:
        raise ErrorReporte("REP-DEF", f"La plantilla no admite «{extra[0]}»: sólo fuente, columnas, filtros, agrupación, fórmulas y orden. "
                                      "No hay SQL libre.")
    fuente = definicion.get("fuente")
    if not isinstance(fuente, str) or fuente not in FUENTES:
        raise ErrorReporte("REP-FUENTE", "Elige la fuente del reporte: diario, balanza, cartera, aplicaciones o banco.")
    campos = FUENTES[fuente]["campos"]

    def lista(llave):
        v = definicion.get(llave) or []
        if not isinstance(v, list):
            raise ErrorReporte("REP-DEF", f"«{llave}» es una lista.")
        return v

    def campo(c, donde):
        if not isinstance(c, str) or c not in campos:
            raise ErrorReporte("REP-CAMPO", f"«{_texto(c)[:40]}» no es un campo de la fuente «{fuente}» ({donde}).")
        return c
    columnas = [campo(c, "columnas") for c in lista("columnas")]
    if len(set(columnas)) != len(columnas):
        raise ErrorReporte("REP-COLS", "Una columna aparece dos veces.")
    formulas, claves = [], set()
    for n, f in enumerate(lista("formulas"), 1):
        if not isinstance(f, dict) or set(f) - {"titulo", "a", "op", "b", "clave"}:        # «clave» la pone el sistema (f1, f2…)
            raise ErrorReporte("REP-FORMULA", "Una fórmula lleva título, primer término, operación y segundo término.")
        titulo = _texto(f.get("titulo"))[:60]
        if not titulo or not isinstance(f.get("op"), str) or f.get("op") not in OPERACIONES:
            raise ErrorReporte("REP-FORMULA", "Una fórmula lleva título y una operación: +, −, ×, ÷ o %.")
        terminos = []
        for t in (f.get("a"), f.get("b")):
            t = str(t if t is not None else "").strip()
            if t in claves:
                terminos.append(t)
            elif t in campos:
                if not campos[t].medida or t not in columnas:
                    raise ErrorReporte("REP-FORMULA", f"«{campos[t].titulo}» no se puede operar: una fórmula usa cifras que están entre las "
                                                      "columnas del reporte.")
                terminos.append(t)
            else:
                try:
                    k = Decimal(t.removeprefix("#").replace(",", ""))                  # «#n» es un número ya normalizado
                    # R6 · Una constante es una cifra de trabajo, no «1e999999»: acotada y con a lo más seis decimales.
                    if not k.is_finite() or abs(k) >= TOPE_CIFRA or k.as_tuple().exponent < -6:
                        raise InvalidOperation
                except InvalidOperation:
                    raise ErrorReporte("REP-FORMULA", f"«{t[:40]}» no es una cifra del reporte ni un número.") from None
                terminos.append(f"#{k:f}")
        clave = f"f{n}"
        claves.add(clave)
        formulas.append(dict(clave=clave, titulo=titulo, a=terminos[0], op=f["op"], b=terminos[1]))
    if not columnas:
        raise ErrorReporte("REP-COLS", "Elige al menos una columna.")
    if len(columnas) + len(formulas) > MAX_COLUMNAS:
        raise ErrorReporte("REP-COLS", f"Un reporte lleva como máximo {MAX_COLUMNAS} columnas; éste pide {len(columnas) + len(formulas)}.")
    filtros = []
    for f in lista("filtros"):
        if not isinstance(f, (list, tuple)) or len(f) != 3:
            raise ErrorReporte("REP-FILTRO", "Un filtro lleva campo, operador y valor.")
        c, op, v = f
        c = campo(c, "filtros")
        if not isinstance(op, str) or op not in OPERADORES:
            raise ErrorReporte("REP-FILTRO", f"«{_texto(op)[:20]}» no es un operador: usa es, no es, mayor que, menor que, contiene o empieza con.")
        filtros.append([c, op, _valor_filtro(campos[c], op, v)])
    agrupar = [campo(c, "agrupación") for c in lista("agrupar")]
    if agrupar:
        for c in agrupar:
            if campos[c].medida:
                raise ErrorReporte("REP-AGREGA", f"«{campos[c].titulo}» es una cifra: se suma, no se agrupa por ella.")
            if c not in columnas:
                raise ErrorReporte("REP-AGREGA", f"Para agrupar por «{campos[c].titulo}» hay que mostrarla entre las columnas.")
        if not any(campos[c].medida for c in columnas):
            raise ErrorReporte("REP-AGREGA", "Al agrupar hace falta al menos una cifra que sumar.")
        for c in columnas:
            if not campos[c].medida and c not in agrupar:
                nombres = ", ".join(campos[a].titulo for a in agrupar)
                raise ErrorReporte("REP-AGREGA", f"«{campos[c].titulo}» no se puede mostrar al agrupar por {nombres}: no es una cifra que se "
                                                 "sume ni parte de la agrupación.")
    orden = definicion.get("orden") or []
    if orden:
        if not isinstance(orden, (list, tuple)) or len(orden) != 2 or not isinstance(orden[0], str) or orden[1] not in ("asc", "desc") \
                or (orden[0] not in columnas and orden[0] not in claves):
            raise ErrorReporte("REP-ORDEN", "El orden es por una columna del reporte, ascendente o descendente.")
        orden = [orden[0], orden[1]]
    return dict(fuente=fuente, columnas=columnas, filtros=filtros, agrupar=agrupar, formulas=formulas, orden=orden)


def _cumple(fila, campos, filtros):
    for c, op, v in filtros:
        x, tipo = fila[c], campos[c].tipo
        if tipo == T:
            a, b = str(x or "").casefold(), v.casefold()
            ok = {"=": a == b, "!=": a != b, "contiene": b in a, "empieza": a.startswith(b)}[op]
        else:
            if x is None or v == "":
                ok = (x is None and v == "") == (op == "=")   # «(vacío)» sólo es igual a lo que no tiene valor (R7)
            else:
                b = Decimal(v) if tipo == I else int(v) if tipo == E else date.fromisoformat(v)
                ok = {"=": x == b, "!=": x != b, ">": x > b, ">=": x >= b, "<": x < b, "<=": x <= b}[op]
        if not ok:
            return False
    return True


def _sumar(filas, clave, campo):
    """Suma de una cifra en un conjunto de renglones. Si la cifra es de una llave más gruesa (el documento), cada llave
    cuenta una vez: una factura con dos cobros es una venta."""
    if not campo.grano:
        return sum((f[clave] for f in filas), CERO if campo.tipo == I else 0)
    vistos, total = set(), CERO if campo.tipo == I else 0
    for f in filas:
        k = f["_llaves"][campo.grano]
        if k not in vistos:
            vistos.add(k)
            total += f[clave]
    return total


def _operar(f, valores):
    def termino(t):
        return Decimal(t[1:]) if t.startswith("#") else valores.get(t)
    a, b = termino(f["a"]), termino(f["b"])
    if a is None or b is None:
        return None
    a, b = Decimal(a), Decimal(b)
    try:
        if f["op"] == "%":
            r = porcentaje(a, b)                          # denominador cero → None → «n/a»
        elif f["op"] == "/":
            r = (a / b).quantize(CERO, rounding=ROUND_HALF_UP) if b else None
        else:
            r = {"+": a + b, "-": a - b, "*": (a * b).quantize(CERO, rounding=ROUND_HALF_UP)}[f["op"]]
    except ArithmeticError:                               # fórmulas encadenadas que desbordan la precisión: no hay cifra que mostrar
        return None
    return r if r is None or abs(r) < Decimal("1e18") else None


def ejecutar(definicion, periodo, titulo="Reporte del generador", clave="generador", abrir=None, version=""):
    """Corre una definición sobre el periodo y devuelve el `Reporte` con sus totales y su contraste contra el mayor.
    `abrir` son valores de la agrupación: muestra el detalle de ese grupo (cada cifra abre su detalle)."""
    d = validar(definicion)
    fuente = FUENTES[d["fuente"]]
    campos = fuente["campos"]
    _ini, fin = consultas.limites(periodo)
    universo = list(fuente["leer"](periodo))
    filtros, agrupar, columnas = list(d["filtros"]), d["agrupar"], list(d["columnas"])
    textos = [f"{campos[c].titulo} {OPERADORES[op]} {v}" for c, op, v in filtros]
    if abrir:
        for c in agrupar:
            if c not in abrir:
                raise ErrorReporte("REP-CAMPO", "El detalle se abre con los valores de la agrupación.")
            v = str(abrir[c])
            filtros.append([c, "=", _valor_filtro(campos[c], "=", v) if v else ""])
            textos.append(f"{campos[c].titulo} es {v or '(vacío)'}")
        agrupar = []
    filas = [f for f in universo if _cumple(f, campos, filtros)]
    medidas = [c for c in columnas if campos[c].medida]
    if agrupar:
        grupos = {}
        for f in filas:
            grupos.setdefault(tuple(f[c] for c in agrupar), []).append(f)
        salida = []
        for llave, miembros in grupos.items():
            g = dict(zip(agrupar, llave))
            for c in medidas:
                g[c] = _sumar(miembros, c, campos[c])
            g["_enlace"] = ("grupo", {c: (v.isoformat() if isinstance(v, date) else str(v)) for c, v in zip(agrupar, llave)})
            salida.append(g)
        salida.sort(key=lambda g: tuple((g[c] is None, g[c]) for c in agrupar))
    else:
        salida = [dict(f) for f in filas]
    for g in salida:
        for f in d["formulas"]:
            g[f["clave"]] = _operar(f, g)
    totales = {c: _sumar(filas, c, campos[c]) for c in medidas}
    for f in d["formulas"]:
        totales[f["clave"]] = _operar(f, totales)
    if d["orden"]:
        k, sentido = d["orden"]
        salida.sort(key=lambda g: (g[k] is None, g[k]), reverse=sentido == "desc")
        if sentido == "desc":
            salida.sort(key=lambda g: g[k] is None)       # lo que no tiene valor queda al final en ambos sentidos
    if len(salida) > MAX_RENGLONES:
        raise ErrorReporte("REP-TOPE", f"El reporte daría {len(salida):,} renglones (máximo {MAX_RENGLONES:,}): agrupa o filtra.")
    cols = [Col(c, campos[c].titulo, campos[c].tipo, campos[c].medida) for c in columnas]
    cols += [Col(f["clave"], f["titulo"], "pct" if f["op"] == "%" else "importe", True) for f in d["formulas"]]
    r = Reporte(clave=clave, titulo=titulo, iva=fuente["titulo"], periodo=periodo, corte=fin, columnas=cols, filas=salida, totales=totales,
                filtros=textos, version=version or version_de(periodo), contraste=fuente["contraste"](periodo, universo))
    if agrupar:
        r.filtros.append("Agrupado por " + ", ".join(campos[c].titulo for c in agrupar))
    de_grano = [campos[c].titulo for c in medidas if campos[c].grano]
    if de_grano and d["fuente"] == "aplicaciones":
        r.notas.append("«" + "», «".join(de_grano) + "» cuenta cada documento una vez, tenga una o varias aplicaciones.")
    if len(filas) != len(universo):
        r.notas.append(f"El reporte muestra {len(filas):,} de los {len(universo):,} renglones de la fuente; el contraste es de la fuente completa.")
    return r


# ══════════════════════════════════════════════════════════════════════════════ Plantillas con versión (A23)
def huella_plantilla(clave, nombre, definicion):
    return _h(dict(clave=clave, nombre=nombre, definicion=definicion))


def plantillas():
    """Lo que hoy existe por clave: la publicada vigente y, si lo hay, su borrador en preparación."""
    return list(PlantillaReporte.objects.filter(estado__in=("publicada", "borrador")).order_by("clave", "-version"))


def historial(clave):
    return list(PlantillaReporte.objects.filter(clave=clave).order_by("-version"))


def publicada(clave):
    return PlantillaReporte.objects.filter(clave=clave, estado="publicada").first()


def correr(plantilla, periodo, abrir=None):
    r = ejecutar(plantilla.definicion, periodo, titulo=plantilla.nombre, clave=plantilla.clave, abrir=abrir)
    r.version = f"Plantilla v{plantilla.version} ({ESTADOS[plantilla.estado].lower()}) · {r.version}"
    return r


@transaccion_empresa
def guardar_borrador(clave, nombre, definicion):
    """El auxiliar o el contador guarda la definición como borrador de la versión siguiente. No publica nada."""
    _exigir("disenar_reporte", "Una plantilla de reporte la diseña el auxiliar o el contador.")
    clave, nombre = _texto(clave).lower(), _texto(nombre)[:80]
    if not (3 <= len(clave) <= 40 and clave[0].isalpha() and all(c.isascii() and (c.isalnum() or c == "_") for c in clave)):
        raise ErrorReporte("REP-CLAVE", "La clave de la plantilla lleva de 3 a 40 letras minúsculas, números o guion bajo, y empieza con letra.")
    if clave in FIJOS or clave == "generador":
        raise ErrorReporte("REP-CLAVE", f"«{clave}» es un reporte del catálogo: elige otra clave.")
    if not nombre:
        raise ErrorReporte("REP-NOMBRE", "Ponle nombre a la plantilla.")
    norm = validar(definicion)
    huella = huella_plantilla(clave, nombre, norm)
    ctx = actual()
    b = PlantillaReporte.objects.select_for_update().filter(clave=clave, estado="borrador").first()
    if b is not None:
        if b.hash == huella:
            return b                                        # mismo borrador: 0 efectos
        PlantillaReporte.objects.filter(pk=b.pk).update(nombre=nombre, definicion=norm, hash=huella)
        b.refresh_from_db()
        registrar("REPORTE_BORRADOR", {"clave": clave, "version": b.version, "hash": huella, "actualizado": True})
        return b
    ultima = PlantillaReporte.objects.filter(clave=clave).order_by("-version").first()
    b = PlantillaReporte.objects.create(clave=clave, nombre=nombre, version=(ultima.version + 1) if ultima else 1, definicion=norm, hash=huella,
                                        creada_por=ctx.nombre_usuario, creada_rol=ctx.rol, creada_en=timezone.now())
    registrar("REPORTE_BORRADOR", {"clave": clave, "version": b.version, "hash": huella, "fuente": norm["fuente"],
                                   "columnas": len(norm["columnas"]) + len(norm["formulas"])})
    return b


@transaccion_empresa
def publicar(plantilla_id, huella_vista, periodo, motivo=""):
    """A23 · El contador publica lo que vio, y sólo si la fuente del reporte cuadra con el mayor en el periodo de la vista
    previa. La versión publicada anterior queda «sustituida»; sustituir pide motivo."""
    _exigir("publicar_reporte", "Publicar una plantilla de reporte es del contador.")
    p = PlantillaReporte.objects.select_for_update().filter(pk=plantilla_id).first()
    if p is None:
        raise ErrorReporte("REP-NO", "Esa plantilla no existe en esta empresa.")
    if p.estado == "publicada" and p.hash == huella_vista:
        return p
    if p.estado != "borrador":
        raise ErrorReporte("REP-ESTADO", f"La plantilla «{p.clave}» v{p.version} está «{ESTADOS[p.estado].lower()}»: sólo se publica un borrador.")
    if str(huella_vista or "") != p.hash:
        raise ErrorReporte("REP-HUELLA", "El borrador cambió desde que lo viste: revisa la vista previa de nuevo antes de publicar.")
    r = ejecutar(p.definicion, periodo, titulo=p.nombre, clave=p.clave)
    if not r.cuadra:
        malo = next(c for c in r.contraste if not c["cuadra"])
        raise ErrorReporte("REP-CONTRASTE", f"No se publica: {malo['texto']} no cuadra en {nombre_periodo(periodo)} "
                                            f"({malo['reporte']:,.2f} contra {malo['mayor']:,.2f}). Un reporte se contrasta con el mayor antes "
                                            "de publicarse (A23).")
    motivo = _texto(motivo)[:300]
    anterior = PlantillaReporte.objects.select_for_update().filter(clave=p.clave, estado="publicada").first()
    if anterior is not None and len(motivo) < 5:
        raise ErrorReporte("REP-MOTIVO", f"Ya está publicada la v{anterior.version}: di por qué se sustituye.")
    ctx = actual()
    if anterior is not None:
        PlantillaReporte.objects.filter(pk=anterior.pk).update(estado="sustituida")
    contraste = dict(periodo=periodo, renglones=[dict(texto=c["texto"], reporte=f"{c['reporte']:.2f}", mayor=f"{c['mayor']:.2f}", cuadra=c["cuadra"])
                                                 for c in r.contraste])
    PlantillaReporte.objects.filter(pk=p.pk).update(estado="publicada", contraste=contraste, motivo=motivo, publicada_por=ctx.nombre_usuario,
                                                    publicada_en=timezone.now())
    registrar("REPORTE_PUBLICADO", {"clave": p.clave, "version": p.version, "hash": p.hash, "periodo_contraste": periodo,
                                    "contraste": contraste["renglones"], "sustituye": anterior.version if anterior else None, "motivo": motivo})
    p.refresh_from_db()
    return p


@transaccion_empresa
def retirar(plantilla_id, motivo):
    """El contador retira un borrador o una plantilla publicada: deja de ofrecerse y queda en el historial."""
    _exigir("publicar_reporte", "Retirar una plantilla de reporte es del contador.")
    p = PlantillaReporte.objects.select_for_update().filter(pk=plantilla_id).first()
    if p is None:
        raise ErrorReporte("REP-NO", "Esa plantilla no existe en esta empresa.")
    if p.estado == "retirada":
        return p
    if p.estado == "sustituida":
        raise ErrorReporte("REP-ESTADO", f"La plantilla «{p.clave}» v{p.version} ya fue sustituida.")
    motivo = _texto(motivo)[:300]
    if len(motivo) < 5:
        raise ErrorReporte("REP-MOTIVO", "Indica por qué se retira la plantilla.")
    antes = p.estado
    ctx = actual()
    cambios = dict(estado="retirada")
    if antes == "borrador":
        cambios.update(motivo=motivo, publicada_por=ctx.nombre_usuario, publicada_en=timezone.now())
    PlantillaReporte.objects.filter(pk=p.pk).update(**cambios)
    registrar("REPORTE_RETIRADO", {"clave": p.clave, "version": p.version, "antes": antes, "motivo": motivo})
    p.refresh_from_db()
    return p


__all__ = ["ErrorReporte", "Col", "Reporte", "celda", "tabla", "porcentaje", "CATALOGO", "FIJOS", "fijo", "antiguedad", "ventas_cobros",
           "compras_pagos", "concentracion", "margen", "FUENTES", "validar", "ejecutar", "plantillas", "historial", "publicada", "correr",
           "guardar_borrador", "publicar", "retirar", "huella_plantilla", "version_de"]
