"""F15.6 · Costo de ventas desde el reporte de almacén del cliente (inventario periódico).

    leer_reporte(contenido, mapeo)   → alias deterministas primero, luego los mapeos aprobados de tipo «almacen»; el reporte
                                       debe cuadrar por sí mismo: inicial + entradas − costo de lo vendido = final.
    cotejo(periodo, reporte)         → inventario inicial contra el saldo del libro al cierre anterior, entradas contra el
                                       movimiento del mes en la cuenta de inventario y el final contra el libro después del costo.
                                       Se muestra; no ajusta nada: las diferencias las decide el contador.
    proponer(periodo, nombre, ...)   → guarda el original y deja UNA propuesta COSTO_VENTAS por periodo (si el reporte o el
                                       cotejo cambian, versión nueva y la anterior queda detenida). La valida el contador
                                       (C12) y la publica `contabilizar()`, como cualquier póliza.

Las cuentas salen de las funciones «costo.ventas» e «inventario.mercancia», que define el contador; nunca del código.
Nada aquí escribe en el diario.
"""
from decimal import Decimal

from django.db.models import Q, Sum

from despacho.bitacora import registrar, transaccion_empresa, negacion
from despacho.contexto import actual, candado
from despacho.permisos import puede

from .consultas import limites
from .contabilidad import CERO, clave_idempotente, fm, huella_propuesta, linea, nombre_periodo, propuesta
from .models import CuentaFuncion, EventoEconomico, MapeoArchivo, Periodo, PolizaLinea, Propuesta

EVENTO = "COSTO_VENTAS"
FUNCIONES = {"costo": "costo.ventas", "inventario": "inventario.mercancia"}
VIVAS = ("preparada", "en_revision", "devuelta")
RENGLONES = (("inicial", "Inventario inicial"), ("entradas", "Entradas del periodo"), ("final", "Inventario final"))


class ErrorCosto(ValueError):
    def __init__(self, codigo, mensaje):
        super().__init__(f"{codigo} · {mensaje}")
        self.codigo, self.mensaje = codigo, mensaje


def _exigir(permiso, mensaje):
    if not puede(actual().rol, permiso):
        raise negacion(ErrorCosto("COS-PERMISO", mensaje), {"permiso": permiso})


# ══════════════════════════════════════════════════════════════════════════ El reporte del cliente
def leer_reporte(contenido, mapeo=None):
    """{inicial, entradas, costo, final} (Decimal) y cómo se leyó. El reporte cuadra por sí mismo o no se lee."""
    from . import mapeos
    from .agentes import Descartada
    try:
        filas = mapeos.tabla(contenido)
    except mapeos.ErrorMapeo as e:
        raise ErrorCosto("COS-REPORTE", e.mensaje)
    if mapeo:
        try:
            m, _, resumen = mapeos.leer(mapeo, contenido)
        except mapeos.ErrorMapeo as e:
            raise ErrorCosto("COS-REPORTE", e.mensaje)
        if m.tipo != "almacen":
            raise ErrorCosto("COS-REPORTE", f"El mapeo {m.clave} es de {m.tipo}, no de almacén.")
        return _cifras(resumen), f"mapeo {m.clave} v{m.version}"
    definiciones = [("alias", mapeos.por_alias(filas, "almacen"))]
    vistos = set()
    for m in MapeoArchivo.objects.filter(tipo="almacen").order_by("clave", "-version"):
        if m.clave not in vistos:
            vistos.add(m.clave)
            definiciones.append((f"mapeo {m.clave} v{m.version}", m.definicion))
    motivo = ""
    for como, d in definiciones:
        if d is None:
            continue
        try:
            _, _, resumen = mapeos.aplicar(d, filas, "almacen")
        except Descartada as x:
            motivo = motivo or str(x)
            continue
        return _cifras(resumen), como
    raise ErrorCosto("COS-REPORTE", "El reporte de almacén no se pudo leer" + (f": {motivo}" if motivo else "")
                     + ". Necesita los renglones de inventario inicial, entradas, costo de lo vendido e inventario final, con sus "
                       "importes escritos (no fórmulas sin calcular), o un mapeo aprobado por el contador.")


def _cifras(resumen):
    por = {k: Decimal(resumen[k]) for k in ("inicial", "entradas", "costo", "final")}
    if por["costo"] <= 0:
        raise ErrorCosto("COS-REPORTE", f"El costo de lo vendido del reporte es {fm(por['costo'])}: no hay costo que registrar.")
    if min(por.values()) < 0:
        raise ErrorCosto("COS-REPORTE", "El reporte trae importes negativos: el cliente lo corrige y lo manda de nuevo.")
    return por


# ══════════════════════════════════════════════════════════════════════════ El cotejo contra el libro
def cuentas():
    """{"costo": cuenta, "inventario": cuenta} de las funciones que haya definido el contador."""
    definidas = dict(CuentaFuncion.objects.filter(funcion__in=FUNCIONES.values()).values_list("funcion", "cuenta_id"))
    return {k: definidas.get(f) for k, f in FUNCIONES.items()}


def _de_costo():
    """Pólizas de costo de ventas y sus contrapartidas: no son entradas del almacén."""
    return Q(poliza__evento__tipo=EVENTO) | Q(poliza__revierte_a__evento__tipo=EVENTO)


def libro(periodo, inventario):
    """Lo que dice el libro de la cuenta de inventario: saldo al cierre anterior y movimiento neto del mes sin el costo."""
    ini, fin = limites(periodo)
    q = PolizaLinea.objects.filter(cuenta_id=inventario)
    antes = q.filter(poliza__fecha_economica__lt=ini).aggregate(d=Sum("debe"), h=Sum("haber"))
    mes = q.filter(poliza__fecha_economica__range=(ini, fin)).exclude(_de_costo()).aggregate(d=Sum("debe"), h=Sum("haber"))
    return dict(inicial=(antes["d"] or CERO) - (antes["h"] or CERO), entradas=(mes["d"] or CERO) - (mes["h"] or CERO))


def cotejo(periodo, reporte, inventario=None):
    """Renglones (clave, concepto, reporte, libro, diferencia) y si todo coincide. Sin cuenta de inventario no hay cotejo."""
    inventario = inventario or cuentas()["inventario"]
    if not inventario:
        return dict(ok=False, renglones=[], sin_cuenta=True)
    lb = libro(periodo, inventario)
    lb["final"] = lb["inicial"] + lb["entradas"] - reporte["costo"]
    renglones = [dict(clave=k, concepto=n, reporte=reporte[k], libro=lb[k], diferencia=reporte[k] - lb[k]) for k, n in RENGLONES]
    return dict(ok=all(r["diferencia"] == 0 for r in renglones), renglones=renglones, sin_cuenta=False, cuenta=inventario)


def _texto_cotejo(c):
    if c["sin_cuenta"]:
        return "sin cotejo: falta la cuenta de inventario"
    partes = []
    for r in c["renglones"]:
        dif = "" if r["diferencia"] == 0 else f", DIFERENCIA {fm(r['diferencia'])}"
        partes.append(f"{r['concepto'].lower()} {fm(r['reporte'])} (libro {fm(r['libro'])}{dif})")
    return ("cuadra con el libro: " if c["ok"] else "con diferencias contra el libro: ") + "; ".join(partes)


# ══════════════════════════════════════════════════════════════════════════ La propuesta (la valida el contador)
def poliza_vigente(periodo):
    """La póliza de costo del periodo que sigue en el libro (sin contrapartida), o None."""
    for ev in EventoEconomico.objects.filter(tipo=EVENTO, origen__startswith=periodo).select_related("poliza"):
        if ev.origen.split("-R")[0] == periodo and not hasattr(ev.poliza, "contrapartida"):
            return ev.poliza
    return None


def _origen(periodo):
    """El evento del periodo; después de revertir una póliza de costo, el siguiente lleva -R2, -R3…"""
    n = 1 + sum(1 for ev in EventoEconomico.objects.filter(tipo=EVENTO, origen__startswith=periodo).select_related("poliza")
                if ev.origen.split("-R")[0] == periodo and hasattr(ev.poliza, "contrapartida"))
    return periodo if n == 1 else f"{periodo}-R{n}"


@transaccion_empresa
def proponer(periodo, nombre, contenido, mapeo=None):
    """El reporte de almacén → una propuesta de póliza de costo de ventas del periodo (fecha: último día del mes).

    Repetirlo con el mismo reporte y el mismo libro devuelve la misma propuesta (0 efectos)."""
    from .originales import guardar_original
    from .preparacion import detener
    ctx = actual()
    _exigir("usar_buzon", "Tu función consulta: el reporte de almacén lo sube el auxiliar o el contador.")
    per = Periodo.objects.filter(anio_mes=str(periodo)).first()
    if per is None or per.estado != "abierto" or per.solo_apertura:
        raise ErrorCosto("COS-PERIODO", f"El periodo {periodo} no está abierto: el costo se registra en un periodo abierto.")
    fuente, _ = guardar_original(nombre, contenido, origen="almacen")
    reporte, como = leer_reporte(contenido, mapeo)
    previa = poliza_vigente(periodo)
    if previa is not None:
        raise ErrorCosto("COS-YA", f"El costo de {nombre_periodo(periodo)} ya está en la póliza {previa.folio}: un reporte corregido se "
                                   "registra después de su contrapartida.")
    cts = cuentas()
    faltan = [FUNCIONES[k] for k, v in cts.items() if not v]
    pendiente = ("Falta definir la cuenta de " + ", ".join(f"«{f}»" for f in faltan) + ". La define el contador en Cuentas.") if faltan else ""
    c = cotejo(periodo, reporte, cts["inventario"])
    ini, fin = limites(periodo)
    origen = _origen(periodo)
    referencia = f"Costo de ventas {nombre_periodo(periodo)}"
    costo = reporte["costo"]
    lineas = [linea(cts["costo"] or "", debe=f"{costo:.2f}", concepto="Costo de lo vendido (salidas valuadas del reporte de almacén)"),
              linea(cts["inventario"] or "", haber=f"{costo:.2f}", concepto="Salida de inventario")]
    evidencia = (f"Reporte de almacén «{fuente.nombre}» · original {fuente.huella[:12]}… · inicial {fm(reporte['inicial'])} + entradas "
                 f"{fm(reporte['entradas'])} − final {fm(reporte['final'])} = costo {fm(costo)} · Cotejo {_texto_cotejo(c)}")
    contenido_p = propuesta("diario", fin.isoformat(), f"Costo de ventas de {nombre_periodo(periodo)} según reporte de almacén",
                            (EVENTO, origen, 1, referencia), lineas, evidencia=evidencia, fuente_id=fuente.id)
    clave_i = clave_idempotente(ctx.rfc, EVENTO, origen, 1)
    candado(f"idem|{clave_i}")
    huella = huella_propuesta(contenido_p)
    for v in Propuesta.objects.select_for_update().filter(evento_tipo=EVENTO, evento_origen=origen, estado__in=VIVAS):
        if v.hash == huella and v.pendiente == pendiente:
            return dict(propuesta=v, cotejo=c, como=como, fuente=fuente.id, reporte=reporte, nueva=False)
        detener(v, f"Llegó otro reporte de almacén o cambió el libro ({fuente.nombre}).")
    ultima = Propuesta.objects.filter(evento_tipo=EVENTO, evento_origen=origen).order_by("-version").first()
    p = Propuesta.objects.create(documento=None, evento_tipo=EVENTO, evento_origen=origen, version=(ultima.version if ultima else 0) + 1,
                                 clave_idem=clave_i, hash=huella, contenido=contenido_p, regla_version=f"Reporte de almacén ({como}) · "
                                 f"inicial + entradas − final = costo · cotejo {'sin diferencias' if c['ok'] else 'con diferencias: lo decide el contador'}",
                                 referencia=referencia, fecha=fin, total=costo, pendiente=pendiente, preparada_por=ctx.nombre_usuario,
                                 nivel="N1", exposicion=costo)
    registrar("COSTO_PROPUESTO", {"propuesta": p.id, "periodo": periodo, "version": p.version, "fuente": fuente.id, "huella": huella,
                                  "lectura": como, "costo": str(costo), "cotejo_ok": c["ok"], "pendiente": pendiente,
                                  "diferencias": {r["clave"]: str(r["diferencia"]) for r in c["renglones"] if r["diferencia"]}})
    return dict(propuesta=p, cotejo=c, como=como, fuente=fuente.id, reporte=reporte, nueva=True)


def propuestas(periodo):
    return list(Propuesta.objects.filter(evento_tipo=EVENTO, evento_origen__startswith=periodo).order_by("-id"))


def resumen(periodo):
    """Lo que muestra la pantalla: la póliza del periodo (si ya está), las propuestas y el cotejo vivo de la última."""
    props = [p for p in propuestas(periodo) if p.evento_origen.split("-R")[0] == periodo]
    viva = next((p for p in props if p.estado in VIVAS), None)
    vivo = None
    if viva is not None:
        rep = {k: Decimal(v) for k, v in _reporte_de(viva).items()}
        if rep:
            vivo = cotejo(periodo, rep)
    return dict(poliza=poliza_vigente(periodo), propuestas=props, viva=viva, cotejo=vivo, cuentas=cuentas(), funciones=FUNCIONES)


def _reporte_de(p):
    """Las cifras del reporte que respaldan la propuesta, leídas otra vez de su original (verificado contra su huella)."""
    from .models import FuenteArchivo
    from .originales import ruta_absoluta
    import hashlib
    fa = FuenteArchivo.objects.filter(pk=(p.contenido or {}).get("fuente_id")).first()
    if fa is None:
        return {}
    try:
        datos = ruta_absoluta(actual().empresa, fa.ruta).read_bytes()
    except OSError:                                        # el original no está: lo que falta se ve (sin cifras), no un 500
        return {}
    if hashlib.sha256(datos).hexdigest() != fa.huella:
        return {}
    try:
        return leer_reporte(datos)[0]
    except ErrorCosto:
        return {}
