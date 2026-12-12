"""F07.2 y F07.3 · Informe D+1 determinista (A53 · biblia §13.3), recorrido del hallazgo (M19) y vista madre (B-17 · §11.8).

El informe no usa IA: son reglas fijas sobre el libro, la cobertura, los bancos y la cartera. Con las mismas entradas da
el mismo contenido y la misma huella; generarlo dos veces no crea otro. Cada hecho detectado es un hallazgo con clave
estable: si ya existe no se duplica, y sigue su recorrido —Abierto → Confirmado / Descartado con motivo → Resuelto →
Verificado— con quién y por qué en cada paso. «Verificado» significa que la regla que lo detectó ya no lo observa.

La cobertura se informa por fuente con su fecha esperada (D−1 hábil) y su fecha continua completa: un hueco intermedio
sigue siendo el pendiente aunque se carguen días posteriores (el hueco del martes sigue visible el jueves).
"""
import hashlib
import json
import re
from datetime import timedelta
from decimal import Decimal

from django.utils import timezone

from despacho import calendario, reloj
from despacho.bitacora import registrar, transaccion_empresa
from despacho.contexto import actual
from despacho.permisos import puede

from . import bancos, cartera, cobertura, consultas, parametros
from .contabilidad import PROPUESTAS_VIVAS, fm
from .models import (CoberturaDia, CorreccionClasificacion, CuentaBancaria, DocumentoFiscal, Hallazgo, HallazgoResolucion, InformeDiario,
                     MovimientoBancario, Periodo, Poliza, Propuesta)

CERO = Decimal("0.00")
SEVERIDAD = {"alta": 0, "media": 1, "baja": 2}
ESTADOS = {"abierto": "Abierto", "confirmado": "Confirmado", "descartado": "Descartado", "resuelto": "Resuelto", "verificado": "Verificado"}
VIVOS = ("abierto", "confirmado", "resuelto")
SENTIDOS = {"emitido": "CFDI emitidos", "recibido": "CFDI recibidos"}
RANGOS = {"dia": "Día", "semana": "Semana", "mes": "Mes"}
PREFIJO_OBSERVACION = "OBS|"          # hallazgos que nacen de una observación de IA aceptada por el contador (F08)
PREFIJOS_AJENOS = (PREFIJO_OBSERVACION, "FIS|")   # …o de un papel fiscal devuelto por el fiscalista (F09): no son reglas del informe
# Hallazgos que nacen de una regla del informe: su clave empieza con el prefijo de la regla.
REGLAS = {"COB": "Cobertura de CFDI", "FAL": "CFDI que el SAT reporta y no está", "BAN": "Renglón del banco sin póliza",
          "CAR": "Cartera ≠ mayor", "LAY": "Aplicación ≠ layout", "PRO": "Propuestas sin validar", "REP": "REP faltante",
          "TRA": "Partida en tránsito antigua", "NAT": "Saldo contrario a su naturaleza"}


class ErrorInforme(ValueError):
    def __init__(self, codigo, mensaje):
        self.codigo, self.mensaje = codigo, mensaje
        super().__init__(f"{codigo} · {mensaje}")


def _s(x):
    return f"{Decimal(x).quantize(CERO):.2f}"


def _h(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def _texto(v):
    return " ".join(str(v or "").split())


def _exigir(permiso, mensaje):
    if not puede(actual().rol, permiso):
        e = ErrorInforme("HAL-PERMISO", mensaje)
        e.permiso_denegado = {"permiso": permiso}
        raise e


# ══════════════════════════════════════════════════════════════════════════════ Cobertura por fuente (B-17)
def cobertura_por_fuente(hoy=None):
    """Una fila por fuente: CFDI emitidos, CFDI recibidos y cada cuenta bancaria. Esperada (D−1 hábil), continua completa,
    lo pendiente y la acción. «Sin datos» se dice; nunca se muestra como cero."""
    hoy = hoy or reloj.hoy()
    esperada = calendario.habil_anterior(hoy)
    filas = []
    for a in cobertura.avance(hoy):
        if a.esperada is None:
            filas.append(dict(clave=f"cfdi|{a.sentido}", fuente=SENTIDOS[a.sentido], esperada=None, continua=None, al_dia=True,
                              pendiente="La empresa aún no inicia operación en el sistema.", accion="", hueco=None))
            continue
        if a.al_dia:
            pendiente, accion = "", ""
        else:
            h = a.hueco
            if h.faltantes:
                pendiente = f"{h.faltantes} comprobante(s) del {h.fecha:%d/%m/%Y} que el SAT reporta y no están registrados"
                accion = "Descargar del SAT los XML que faltan y subirlos"
            else:
                pendiente = f"Sin metadatos del SAT desde el {h.fecha:%d/%m/%Y}"
                accion = "Cargar los metadatos del SAT del rango pendiente"
        filas.append(dict(clave=f"cfdi|{a.sentido}", fuente=SENTIDOS[a.sentido], esperada=a.esperada, continua=a.continua, al_dia=a.al_dia,
                          pendiente=pendiente, accion=accion, hueco=a.hueco.fecha if a.hueco else None))
    inicio = cobertura.inicio_operacion()
    for cb in CuentaBancaria.objects.filter(estado="activa").order_by("cuenta_id"):
        saldo, fecha_banco, corte = bancos.saldo_del_banco(cb, esperada)
        if corte is None:
            filas.append(dict(clave=f"banco|{cb.cuenta_id}", fuente=f"Banco · {cb.alias}", esperada=esperada, continua=None, al_dia=False,
                              pendiente="Sin datos: no se ha cargado ningún estado de esta cuenta", accion="Subir el estado bancario",
                              hueco=inicio))
            continue
        huecos = (bancos.huecos_de_cortes if corte.clase != "definitivo" else bancos.huecos_de_estados)(cb, inicio or corte.fecha_ini, fecha_banco)
        continua = (huecos[0]["desde"] if huecos else fecha_banco)
        al_dia = not huecos and fecha_banco >= esperada
        if huecos:
            x = huecos[0]
            pendiente = f"Falta estado entre el {x['desde']:%d/%m/%Y} y el {x['hasta']:%d/%m/%Y}"
            accion = "Subir el estado del tramo que falta"
        elif not al_dia:
            pendiente, accion = f"El último estado llega al {fecha_banco:%d/%m/%Y}", "Subir el estado bancario hasta la fecha esperada"
        else:
            pendiente, accion = "", ""
        filas.append(dict(clave=f"banco|{cb.cuenta_id}", fuente=f"Banco · {cb.alias}", esperada=esperada, continua=continua, al_dia=al_dia,
                          pendiente=pendiente, accion=accion, hueco=huecos[0]["desde"] if huecos else None))
    return filas


# ══════════════════════════════════════════════════════════════════════════════ Reglas del informe (deterministas)
def detectar(hoy=None):
    """Lo que las reglas observan hoy. Cada hecho: clave estable, tipo, severidad, título, evidencia, expuesto y acción.
    No escribe. El orden es fijo (severidad, clave)."""
    hoy = hoy or reloj.hoy()
    esperada = calendario.habil_anterior(hoy)
    periodo = f"{esperada:%Y-%m}"
    hechos = []

    def pon(clave, severidad, titulo, evidencia, expuesto, accion, liga=""):
        hechos.append(dict(clave=clave, tipo=clave.split("|", 1)[0], severidad=severidad, titulo=titulo, evidencia=evidencia,
                           expuesto=None if expuesto is None else _s(expuesto), accion=accion, liga=liga))

    # COB · el primer día que rompe la continuidad de cada sentido (sigue siendo el pendiente aunque haya días posteriores)
    for a in cobertura.avance(hoy):
        if a.esperada is not None and not a.al_dia and not a.hueco.faltantes:
            pon(f"COB|{a.sentido}|{a.hueco.fecha.isoformat()}", "alta", f"{SENTIDOS[a.sentido]}: sin metadatos del SAT desde el {a.hueco.fecha:%d/%m/%Y}",
                f"Fecha continua completa: {a.continua:%d/%m/%Y}" if a.continua else "Ningún día cubierto todavía", None,
                "Cargar los metadatos del SAT del rango pendiente", "facturas")
    # FAL · días en que el SAT reporta comprobantes vigentes que no están registrados
    inicio = cobertura.inicio_operacion()
    if inicio is not None:
        for cd in CoberturaDia.objects.filter(fecha__range=(inicio, esperada), faltantes__gt=0).order_by("fecha", "sentido"):
            celda = cobertura.calcular(cd.fecha, cd.fecha, hoy)[(cd.fecha, cd.sentido)]
            if not celda.faltantes:
                continue
            monto = sum((getattr(m, "monto", None) or CERO for m in celda.faltan), CERO)
            pon(f"FAL|{cd.sentido}|{cd.fecha.isoformat()}", "alta", f"{SENTIDOS[cd.sentido]}: {celda.faltantes} comprobante(s) del "
                f"{cd.fecha:%d/%m/%Y} que el SAT reporta y no están registrados", "Metadatos del SAT contra XML registrados", monto,
                "Descargar del SAT los XML que faltan y subirlos", "facturas")
    # CAR · cartera ≠ mayor
    for x in cartera.verificar_control():
        if not x["coincide"]:
            pon(f"CAR|{x['cuenta']}", "alta", f"{x['tercero'].nombre}: los documentos no suman lo que dice su subcuenta {x['cuenta']}",
                f"Mayor {fm(x['mayor'])} · documentos {fm(x['documentos'])}", abs(x["diferencia"]), "Revisar el estado de cuenta del tercero", "cartera")
    # LAY · aplicación publicada ≠ layout vigente
    for d in bancos.verificar_layout():
        pon(f"LAY|{d.split(':', 1)[0]}", "alta", f"La aplicación del movimiento {d.split(':', 1)[0]} no coincide con su layout vigente", d, None,
            "Aprobar o descartar la rectificación", "bancos")
    # BAN y TRA · renglones del banco sin póliza y partidas en tránsito que envejecen
    dias_ban, dias_tra = parametros.entero("informe.dias_sin_poliza", hoy), parametros.entero("informe.dias_transito", hoy)
    if Periodo.objects.filter(anio_mes=periodo).exists():
        for cb in CuentaBancaria.objects.filter(estado="activa").order_by("cuenta_id"):
            co = bancos.conciliar(cb, periodo)
            for x in co["sin_poliza"]:
                dias = (hoy - x["mov"].fecha_op).days
                if dias_ban is not None and dias > dias_ban:
                    pon(f"BAN|{x['mov'].mov_id}", "media", f"{cb.alias}: {x['mov'].mov_id} del {x['mov'].fecha_op:%d/%m/%Y} lleva {dias} días sin póliza",
                        f"{x['mov'].descripcion} · " + ("en aclaración" if x["aclaracion"] else "sin identificar"), abs(x["falta"]),
                        "Identificar el movimiento o pedir aclaración al cliente", "bancos")
            for x in co["transito"]:
                dias = (hoy - x["fecha"]).days
                if dias_tra is not None and dias > dias_tra:
                    pon(f"TRA|{cb.cuenta_id}|{x['ref']}", "media", f"{cb.alias}: {x['ref']} lleva {dias} días en tránsito",
                        f"{x['poliza'].folio} del {x['fecha']:%d/%m/%Y}: {x['concepto']}", x["importe"],
                        "Confirmar con el cliente si el cheque se cobró o se cancela", "bancos")
    # PRO · propuestas de días anteriores a D−1 que nadie ha decidido (una por día)
    por_dia = {}
    for p in Propuesta.objects.filter(estado__in=PROPUESTAS_VIVAS, fecha__lt=esperada).order_by("fecha", "id"):
        por_dia.setdefault(p.fecha, []).append(p)
    for dia, ps in sorted(por_dia.items()):
        pon(f"PRO|{dia.isoformat()}", "media", f"Propuestas del {dia:%d/%m/%Y} sin validar",
            f"{len(ps)} propuesta(s): {', '.join(p.referencia for p in ps[:4])}" + ("…" if len(ps) > 4 else ""),
            sum((p.total for p in ps), CERO), "Validar o devolver cada propuesta desde «Por validar»", "bandeja")
    # REP · cobros a plazo cuyo REP ya debería existir
    for f in cartera.filas("CXC", hoy):
        if f.rep.get("falta") and f.rep.get("vencido"):
            pon(f"REP|{f.doc.folio}", "media", f"{f.doc.folio} de {f.doc.tercero.nombre}: cobro a plazo sin su REP y el plazo ya venció",
                f.rep.get("texto", "REP faltante"), f.doc.total - f.saldo, "Pedir al emisor el CFDI de pagos", "cartera")
    # NAT · saldos finales contrarios a la naturaleza de la cuenta
    if Periodo.objects.filter(anio_mes=periodo).exists():
        for r in consultas.balanza(periodo, 3).renglones:
            if r.afectable and r.contra_naturaleza:
                pon(f"NAT|{r.codigo}|{periodo}", "baja", f"{r.codigo} {r.nombre}: saldo contrario a su naturaleza ({r.naturaleza})",
                    f"Saldo final {fm(r.final)} en {periodo}", abs(r.final), "Revisar el auxiliar de la cuenta", "mayor")
    hechos.sort(key=lambda h: (SEVERIDAD[h["severidad"]], h["clave"]))
    return hechos


def _universo(hoy, esperada):
    """Sobre qué se corrieron las reglas: lo que el informe revisó, en números."""
    periodo = f"{esperada:%Y-%m}"
    return dict(periodo=periodo, polizas=Poliza.objects.count(), polizas_del_periodo=Poliza.objects.filter(periodo=periodo).count(),
                comprobantes=DocumentoFiscal.objects.count(), por_validar=Propuesta.objects.filter(estado__in=PROPUESTAS_VIVAS).count(),
                renglones_bancarios=MovimientoBancario.objects.count(), cuentas_bancarias=CuentaBancaria.objects.filter(estado="activa").count(),
                documentos_cartera=sum(len(cartera.filas(t, hoy)) for t in ("CXC", "CXP")))


_REINCIDE = re.compile(r"\|R\d+$")


def _base(clave):
    """La clave de la regla, sin la marca de reincidencia («REP|…|R2» → «REP|…»)."""
    return _REINCIDE.sub("", clave) if clave.split("|", 1)[0] in REGLAS else clave


def _vigentes():
    """{clave de la regla: su hallazgo más reciente}. Un hallazgo ya verificado que la regla vuelve a observar no revive
    (su historia queda como fue): nace otro, «…|R2», enlazado al anterior (I1)."""
    out = {}
    for h in Hallazgo.objects.order_by("id"):
        out[_base(h.clave)] = h
    return out


def calcular(hoy=None):
    """El contenido del informe del día y su huella, sin escribir nada. Los hallazgos que aún no existen llevan estado «abierto»."""
    hoy = hoy or reloj.hoy()
    esperada = calendario.habil_anterior(hoy)
    hechos = detectar(hoy)
    observados = {h["clave"] for h in hechos}
    existentes = _vigentes()
    filas = []
    for h in hechos:
        e = existentes.get(h["clave"])
        # Verificado y otra vez observado: el problema volvió. Cuenta como abierto (el informe lo da de alta de nuevo).
        filas.append(dict(h, estado=e.estado if e and e.estado != "verificado" else "abierto", observado=True))
    # Lo que ya no se observa pero sigue sin cerrar (y lo que no nace de una regla, como la cancelación posterior de F02).
    for clave, e in sorted(existentes.items()):
        if clave in observados or e.estado not in VIVOS:
            continue
        if clave.startswith(PREFIJOS_AJENOS):
            continue        # RQ-39 · la observación de un agente que el contador aceptó se sigue en «Hallazgos», no aquí:
                            # el informe determinista es idéntico con la IA encendida o apagada
        de_regla = clave.split("|", 1)[0] in REGLAS
        det = e.detalle or {}
        filas.append(dict(clave=clave, tipo=clave.split("|", 1)[0] if de_regla else e.tipo, severidad=e.severidad, titulo=e.titulo,
                          evidencia=("Ya no se observa: falta marcarlo resuelto y verificarlo" if de_regla
                                     else str(det.get("evidencia") or det.get("motivo") or "Registrado por el sistema")),
                          expuesto=det.get("expuesto"), accion=str(det.get("accion") or ("Resolver y verificar" if de_regla else "Decidir el hallazgo")),
                          liga=str(det.get("liga") or "hallazgos"), estado=e.estado, observado=not de_regla))
    filas.sort(key=lambda h: (SEVERIDAD[h["severidad"]], h["clave"]))
    cob = [dict(clave=c["clave"], fuente=c["fuente"], esperada=c["esperada"].isoformat() if c["esperada"] else None,
                continua=c["continua"].isoformat() if c["continua"] else None, al_dia=c["al_dia"], pendiente=c["pendiente"], accion=c["accion"])
           for c in cobertura_por_fuente(hoy)]
    vivos = [f for f in filas if f["estado"] in VIVOS]
    contenido = dict(rfc=actual().rfc, fecha=hoy.isoformat(), esperada=esperada.isoformat(),
                     corte=f"{parametros.entero('informe.hora_corte', hoy) or 6:02d}:00", universo=_universo(hoy, esperada), cobertura=cob,
                     actividad=dict(dia=esperada.isoformat(), **actividad(esperada, esperada)), cuadres=cuadres(hoy), hallazgos=filas,
                     resumen=dict(abiertos=len(vivos), altos=sum(1 for f in vivos if f["severidad"] == "alta"),
                                  expuesto=_s(sum((Decimal(f["expuesto"]) for f in vivos if f["expuesto"] is not None), CERO)),
                                  sin_cifra=sum(1 for f in vivos if f["expuesto"] is None)))
    return contenido, _h(contenido)


def generar(hoy=None):
    """Genera el informe D+1 del día: da de alta los hallazgos nuevos (sin duplicar) y guarda el informe con su huella.

    Devuelve (informe, nuevo). Con las mismas entradas devuelve el mismo informe: 0 efectos.
    """
    if not puede(actual().rol, "generar_informe"):
        registrar("PERMISO_DENEGADO", {"permiso": "generar_informe"})
        raise ErrorInforme("HAL-PERMISO", "El informe D+1 lo genera el contador (o la tarea de las 06:00 con su usuario).")
    return _generar(hoy or reloj.hoy())


@transaccion_empresa
def _generar(hoy):
    ctx = actual()
    nuevos = []
    vigentes = _vigentes()
    for h in detectar(hoy):
        previo = vigentes.get(h["clave"])
        detalle = dict(evidencia=h["evidencia"], expuesto=h["expuesto"], accion=h["accion"], liga=h["liga"], detectado=hoy.isoformat())
        clave = h["clave"]
        if previo is not None and previo.estado == "verificado":
            clave = f"{h['clave']}|R{Hallazgo.objects.filter(clave__startswith=h['clave'] + '|R').count() + 2}"
            detalle["reincide_de"] = previo.id
        elif previo is not None:
            continue
        _, creado = Hallazgo.objects.get_or_create(clave=clave, defaults=dict(
            tipo=h["tipo"], severidad=h["severidad"], titulo=h["titulo"], creado_por=ctx.nombre_usuario, detalle=detalle))
        if creado:
            nuevos.append(clave)
    contenido, huella = calcular(hoy)
    ultimo = InformeDiario.objects.filter(fecha=hoy).order_by("-version").first()
    if ultimo is not None and ultimo.hash == huella:
        return ultimo, False
    inf = InformeDiario.objects.create(fecha=hoy, version=(ultimo.version + 1) if ultimo else 1, hash=huella, contenido=contenido,
                                       generado_por=ctx.nombre_usuario, generado_en=timezone.now())
    registrar("INFORME_D1", {"fecha": hoy.isoformat(), "version": inf.version, "hash": huella, "hallazgos": len(contenido["hallazgos"]),
                             "nuevos": nuevos, "altos": contenido["resumen"]["altos"], "expuesto": contenido["resumen"]["expuesto"]})
    return inf, True


def ultimo(hoy=None):
    hoy = hoy or reloj.hoy()
    return InformeDiario.objects.filter(fecha=hoy).order_by("-version").first()


def integro(inf):
    return _h(inf.contenido) == inf.hash


# ══════════════════════════════════════════════════════════════════════════════ Recorrido del hallazgo (M19)
def _paso(hallazgo_id, accion, de, a, permiso, mensaje, motivo="", asignado_a=""):
    _exigir(permiso, mensaje)
    h = Hallazgo.objects.select_for_update().filter(pk=hallazgo_id).first()
    if h is None:
        raise ErrorInforme("HAL-1", "Ese hallazgo no existe en esta empresa.")
    if h.estado not in de:
        raise ErrorInforme("HAL-2", f"El hallazgo está «{ESTADOS[h.estado].lower()}»: no admite ese paso.")
    motivo = _texto(motivo)
    if accion in ("descartar", "resolver", "devolver") and not motivo:
        raise ErrorInforme("HAL-3", "Indica el motivo: queda en el hallazgo.")
    ctx = actual()
    HallazgoResolucion.objects.create(hallazgo=h, accion=accion, de=h.estado, a=a, motivo=motivo, asignado_a=_texto(asignado_a),
                                      por=ctx.nombre_usuario, rol=ctx.rol, en=timezone.now())
    anterior = h.estado
    Hallazgo.objects.filter(pk=h.pk).update(estado=a)
    registrar("HALLAZGO_" + a.upper(), {"hallazgo": h.id, "clave": h.clave, "de": anterior, "motivo": motivo, "asignado_a": _texto(asignado_a)})
    h.estado = a
    return h


@transaccion_empresa
def confirmar(hallazgo_id, asignado_a=""):
    """El contador confirma que el hallazgo es cierto y, si quiere, a quién le toca."""
    return _paso(hallazgo_id, "confirmar", ("abierto",), "confirmado", "gestionar_hallazgo", "Los hallazgos los confirma el contador.",
                 asignado_a=asignado_a)


@transaccion_empresa
def descartar(hallazgo_id, motivo):
    """El contador descarta el hallazgo con motivo: no se borra."""
    return _paso(hallazgo_id, "descartar", ("abierto", "confirmado"), "descartado", "gestionar_hallazgo",
                 "Los hallazgos los descarta el contador, con motivo.", motivo=motivo)


@transaccion_empresa
def resolver(hallazgo_id, motivo):
    """Quien lo atendió dice qué hizo. Falta que el contador lo verifique."""
    return _paso(hallazgo_id, "resolver", ("confirmado",), "resuelto", "resolver_hallazgo",
                 "Un hallazgo lo marca resuelto el auxiliar o el contador de la empresa.", motivo=motivo)


@transaccion_empresa
def verificar(hallazgo_id, hoy=None):
    """El contador verifica. Si el hallazgo nació de una regla del informe, la regla ya no debe observarlo."""
    h = Hallazgo.objects.filter(pk=hallazgo_id).first()
    if h is not None and h.estado == "resuelto" and h.clave.split("|", 1)[0] in REGLAS and puede(actual().rol, "gestionar_hallazgo"):
        if any(x["clave"] == _base(h.clave) for x in detectar(hoy)):
            raise ErrorInforme("HAL-4", f"«{h.titulo}» sigue observándose: no se verifica hasta que la regla deje de detectarlo.")
    return _paso(hallazgo_id, "verificar", ("resuelto",), "verificado", "gestionar_hallazgo", "Los hallazgos los verifica el contador.")


@transaccion_empresa
def devolver(hallazgo_id, motivo):
    """La verificación no pasó: el hallazgo vuelve a «confirmado» con el motivo."""
    return _paso(hallazgo_id, "devolver", ("resuelto",), "confirmado", "gestionar_hallazgo", "Los hallazgos los devuelve el contador.",
                 motivo=motivo)


def hallazgos(estado=None):
    """Todos los hallazgos con sus pasos, de mayor a menor severidad. `estado`: «vivos» o uno en particular."""
    qs = Hallazgo.objects.select_related("documento", "poliza").prefetch_related("pasos")
    if estado == "vivos":
        qs = qs.filter(estado__in=VIVOS)
    elif estado:
        qs = qs.filter(estado=estado)
    lista = sorted(qs, key=lambda h: (SEVERIDAD.get(h.severidad, 9), h.estado not in VIVOS, h.id))
    for h in lista:
        h.nombre_estado = ESTADOS.get(h.estado, h.estado)
        h.de_regla = h.clave.split("|", 1)[0] in REGLAS
        h.expuesto = (h.detalle or {}).get("expuesto")
        h.reincide_de = (h.detalle or {}).get("reincide_de")
    return lista


# ══════════════════════════════════════════════════════════════════════════════ Vista madre del contador (B-17)
def _ventana(rango, hoy):
    """Fechas que cubre la vista: el día que se procesa (D−1 hábil), la semana que termina ahí o el mes en curso de D−1."""
    fin = calendario.habil_anterior(hoy)
    if rango == "semana":
        return fin - timedelta(days=6), fin
    if rango == "mes":
        return fin.replace(day=1), fin
    return fin, fin


def actividad(desde, hasta):
    """Trabajo del auxiliar y de bancos entre dos fechas (por fecha del documento): pólizas validadas, devueltas,
    corregidas, contrapartidas y renglones bancarios identificados sobre el total."""
    pol = Poliza.objects.filter(fecha_economica__range=(desde, hasta))
    movs = MovimientoBancario.objects.filter(fecha_op__range=(desde, hasta), cuenta_bancaria__estado="activa")
    total_movs, identificados = movs.count(), 0
    if total_movs:
        for cb in CuentaBancaria.objects.filter(estado="activa"):
            for periodo in sorted({f"{d:%Y-%m}" for d in (desde, hasta)}):
                if not Periodo.objects.filter(anio_mes=periodo).exists():
                    continue
                identificados += sum(1 for f in bancos.movimientos(cb, periodo) if desde <= f["mov"].fecha_op <= hasta
                                     and f["estado"] in ("contabilizado", "identificado", "por_validar"))
    return dict(validadas=pol.filter(validado_rol="auxiliar", revierte_a__isnull=True).count(),
                devueltas=Propuesta.objects.filter(estado="devuelta", fecha__range=(desde, hasta)).count(),
                corregidas=CorreccionClasificacion.objects.filter(documento__fecha_economica__range=(desde, hasta)).values("documento_id").distinct().count(),
                contrapartidas=pol.filter(revierte_a__isnull=False).count(), bancos_identificados=identificados, bancos_total=total_movs)


def cuadres(hoy=None):
    """Los tres cuadres que el informe revisa cada día: saldos guardados = líneas, cartera = mayor (RQ-19) y aplicación = layout (RQ-29)."""
    desfasados = consultas.verificar_saldos()
    control = cartera.verificar_control()
    malos = [x for x in control if not x["coincide"]]
    layout = bancos.verificar_layout()
    return [dict(clave="saldos", nombre="Saldos guardados = líneas del diario", ok=not desfasados,
                 detalle=f"{len(desfasados)} saldo(s) que no coinciden" if desfasados else "Todos coinciden"),
            dict(clave="cartera", nombre="Cartera = mayor (RQ-19)", ok=not malos,
                 detalle=f"{len(malos)} subcuenta(s) con diferencia" if malos else f"{len(control)} subcuenta(s) coinciden"),
            dict(clave="layout", nombre="Aplicación = layout (RQ-29)", ok=not layout,
                 detalle=f"{len(layout)} aplicación(es) que no coinciden con su layout vigente" if layout else "Toda aplicación coincide con su layout")]


def madre(rango="dia", hoy=None):
    """Lo que el contador ve al empezar el día: trabajo del auxiliar, bancos, hallazgos, cobertura por fuente e informe.
    Las cifras se cuentan por fecha del documento dentro de la ventana elegida (día D−1, semana o mes)."""
    hoy = hoy or reloj.hoy()
    rango = rango if rango in RANGOS else "dia"
    desde, hasta = _ventana(rango, hoy)
    a = actividad(desde, hasta)
    hs = hallazgos("vivos")
    return dict(rango=rango, rangos=RANGOS, desde=desde, hasta=hasta, hoy=hoy, corte=f"{parametros.entero('informe.hora_corte', hoy) or 6:02d}:00",
                validadas=a["validadas"], devueltas=a["devueltas"] + a["corregidas"] + a["contrapartidas"],
                detalle_devueltas=dict(devueltas=a["devueltas"], corregidas=a["corregidas"], contrapartidas=a["contrapartidas"]),
                bancos_identificados=a["bancos_identificados"], bancos_total=a["bancos_total"],
                por_validar=Propuesta.objects.filter(estado__in=PROPUESTAS_VIVAS).count(),
                hallazgos=hs, abiertos=len(hs), altos=sum(1 for h in hs if h.severidad == "alta"),
                cobertura=cobertura_por_fuente(hoy), cuadres=cuadres(hoy), informe=ultimo(hoy))


__all__ = ["ErrorInforme", "calcular", "generar", "detectar", "cobertura_por_fuente", "actividad", "cuadres", "confirmar", "descartar", "resolver", "verificar",
           "devolver", "hallazgos", "madre", "ultimo", "integro"]
