"""F07.5 · Expediente: paquete del dueño y registro de entrega (M15 · B-28 · RQ-38 · biblia §10.5 y §11.12).

El paquete sale de un periodo cerrado con liberación y de la emisión congelada de sus estados. Lleva versión, audiencia,
aprobador y un manifiesto de huellas: quien lo recibe puede comprobar que lo que tiene es lo que se aprobó.

    Borrador → Aprobado → Publicado → Sustituido

«Publicado» es que el despacho lo entregó a alguien por un medio; «recibido» es que esa persona acusó recibo: son dos
renglones distintos del registro de entrega. Nada se envía solo: el sistema registra lo que una persona hizo. La
auditoría interna (hallazgos, bitácora, lista de cierre) no viaja en el paquete. Si el periodo se reabre, el paquete del
cierre nuevo sustituye al anterior con su tabla de diferencias, y queda pendiente avisar a quien recibió la versión
anterior.

F11 · El paquete lleva además los reportes del mes congelados (ventas y cobros, compras y pagos, cartera por antigüedad
y concentración de los cinco principales, §10.5), cada uno contrastado con el mayor antes de publicarse (A23); con ellos
se arman los archivos PDF y Excel de B-28, siempre desde la copia congelada. La nota ejecutiva la aprueba el contador:
parte de su propio texto, del borrador determinista del sistema o, si AG-08 está activo, del borrador del agente; de
dónde salió queda en `nota_origen`. El dueño (rol aparte) sólo ve los paquetes publicados por el portal y acusa recibo.
"""
import hashlib
import json
from decimal import Decimal

from django.utils import timezone

from despacho.bitacora import registrar, transaccion_empresa
from despacho.contexto import actual
from despacho.permisos import puede

from . import agentes, cartera, cierre as cierres, consultas, estados, exportar, reportes
from .contabilidad import nombre_periodo
from .models import AclaracionBancaria, CuentaFuncion, Entrega, Paquete, PropuestaIA

CERO = Decimal("0.00")
ESTADOS = {"borrador": "Borrador", "aprobado": "Aprobado", "publicado": "Publicado", "sustituido": "Sustituido"}
MEDIOS = {"correo": "Correo", "portal": "Portal", "impreso": "Impreso", "mensajeria": "Mensajería", "otro": "Otro"}
PRINCIPALES = 5                                             # §10.5 · los cinco clientes y proveedores principales
# B-28 · documentos del paquete que se descargan: clave → (título, formatos, reportes congelados que lleva)
CONCILIACION = "conciliacion|"                  # F14.1 · las cédulas, una por cuenta con movimiento: sus claves salen del paquete
ARCHIVOS = {"estados": ("Estados financieros y nota ejecutiva", ("pdf",), ()),
            "ventas_compras": ("Ventas y cobros · compras y pagos", ("pdf", "xlsx"), ("ventas_cobros", "compras_pagos")),
            "cartera": ("Cartera por antigüedad y concentración", ("pdf", "xlsx"),
                        ("antiguedad_clientes", "antiguedad_proveedores", "concentracion_clientes", "concentracion_proveedores")),
            "conciliacion": ("Cédulas de conciliación bancaria", ("pdf", "xlsx"), CONCILIACION)}


def _claves(contenido, claves):
    """Las claves de reportes de un documento del paquete. Las cédulas dependen de las cuentas con movimiento del mes."""
    if claves == CONCILIACION:
        return sorted(k for k in (contenido.get("reportes") or {}) if k.startswith(CONCILIACION))
    return list(claves)
KPIS = (("ventas", "Ventas del mes"), ("resultado", "Resultado"), ("efectivo", "Efectivo al cierre"), ("por_cobrar", "Por cobrar"))


class ErrorExpediente(ValueError):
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
        e = ErrorExpediente("EXP-PERMISO", mensaje)
        e.permiso_denegado = {"permiso": permiso}
        raise e


# ══════════════════════════════════════════════════════════════════════════════ Contenido (§10.5)
def _contenido(periodo, c, emision):
    """Lo que viaja: cuatro cifras, ventas y cobros, compras y pagos, cartera vencida, concentración y pendientes del cliente."""
    ini, fin = consultas.limites(periodo)
    cont = emision.contenido
    ventas = next((r["mes"] for r in cont["resultados"]["renglones"] if estados._clave(r["clave"]) == "INGRESOS"), "0.00")
    fs_c, fs_p = cartera.filas("CXC", fin), cartera.filas("CXP", fin)

    def del_mes(filas, tipo, clases):
        # R3 · facturado sin lo cancelado; R4 · aplicado por fecha (la reversión resta en su mes): lo mismo que «Reportes».
        facturado = sum((f.doc.total - f.cancelado for f in filas if ini <= f.doc.fecha <= fin), CERO)
        return facturado, sum(reportes.aplicado_del_mes(tipo, clases, ini, fin).values(), CERO)

    facturado, cobrado = del_mes(fs_c, "CXC", ("cobro",))
    recibido, pagado = del_mes(fs_p, "CXP", ("pago", "cheque"))
    abiertos = [f for f in fs_c if f.abierto]
    total_c = sum((f.saldo for f in abiertos), CERO)
    por_tercero = {}
    for f in abiertos:
        por_tercero[f.doc.tercero.nombre] = por_tercero.get(f.doc.tercero.nombre, CERO) + f.saldo
    top = sorted(por_tercero.items(), key=lambda kv: (-kv[1], kv[0]))[:5]
    pendientes = []
    for a in AclaracionBancaria.objects.filter(estado="abierta", movimiento__fecha_op__lte=fin).select_related("movimiento").order_by("id"):
        m = a.movimiento
        pendientes.append(f"Aclarar el movimiento del {m.fecha_op:%d/%m/%Y} por {_s(m.abono or m.cargo)} ({m.descripcion}): {a.motivo}")
    f_pi = CuentaFuncion.objects.filter(funcion="deposito.por_identificar").first()
    if f_pi is not None:
        saldo_pi = -consultas.saldo(f_pi.cuenta_id, hasta=fin)
        if saldo_pi:
            pendientes.append(f"Identificar depósitos por {_s(saldo_pi)}: ¿de qué cliente son?")
    sin_rep = [f for f in fs_p if f.rep.get("falta")]
    if sin_rep:
        pendientes.append(f"Pedir a los proveedores el CFDI de pagos (REP) de {len(sin_rep)} pago(s) a plazo: "
                          + ", ".join(f.doc.folio for f in sin_rep[:5]))
    return dict(
        rfc=actual().rfc, periodo=periodo, al=fin.isoformat(), cierre_version=c.version, emision_version=emision.version, fiscal=c.fiscal,
        kpis=dict(ventas=ventas, resultado=c.cifras["resultado"], efectivo=cont["flujo"]["final"], por_cobrar=c.cifras["por_cobrar"]),
        ventas_y_cobros=dict(facturado=_s(facturado), cobrado=_s(cobrado), por_cobrar=c.cifras["por_cobrar"]),
        compras_y_pagos=dict(recibido=_s(recibido), pagado=_s(pagado), por_pagar=c.cifras["por_pagar"]),
        cartera_vencida=[dict(tercero=f.doc.tercero.nombre, folio=f.doc.folio, saldo=_s(f.saldo), dias=f.dias_vencido)
                         for f in abiertos if f.dias_vencido > 0],
        concentracion=[dict(tercero=n, saldo=_s(s), parte=str((s * 100 / total_c).quantize(Decimal("0.1")))) for n, s in top] if total_c else [],
        pendientes_del_cliente=pendientes, reportes=_reportes(periodo))


def _reportes(periodo):
    """F11 · Los reportes del mes tal como salen del libro, congelados con el paquete: {clave: copia}."""
    rs = [reportes.ventas_cobros(periodo), reportes.compras_pagos(periodo), reportes.antiguedad("CXC", periodo, nivel="detalle"),
          reportes.antiguedad("CXP", periodo, nivel="detalle"), reportes.concentracion(periodo, "clientes", limite=PRINCIPALES),
          reportes.concentracion(periodo, "proveedores", limite=PRINCIPALES)]
    for r in rs:
        if not r.cuadra:
            malo = next(c for c in r.contraste if not c["cuadra"])
            raise ErrorExpediente("EXP-CONTRASTE", f"El reporte «{r.titulo}» no cuadra con el mayor ({malo['texto']}: {malo['reporte']:,.2f} "
                                                   f"contra {malo['mayor']:,.2f}): un reporte se contrasta con el mayor antes de publicarse (A23).")
    out = {r.clave: r.congelar() for r in rs}
    # F14.1 · MA-08 · La cédula de cada cuenta con movimiento entra sola al paquete (resumen y detalle, con su huella).
    for cb in reportes.cuentas_con_movimiento(periodo):
        resumen, detalle, _extra = reportes.cedula_conciliacion(cb, periodo)
        if not resumen.cuadra:
            raise ErrorExpediente("EXP-CONTRASTE", f"La cédula de {cb.alias} no cuadra con el mayor de {cb.cuenta_id}: se revisa antes de publicarse (A23).")
        out[resumen.clave], out[detalle.clave] = resumen.congelar(), detalle.congelar()
    return out


def _manifiesto(c, emision, contenido, nota):
    """Documento / Versión / Aprobó / Formato (B-28), cada uno con su huella."""
    return [
        dict(documento="Estados financieros", version=f"v{emision.version}", aprobo=emision.aprobado_por, formato="Emisión congelada", hash=emision.hash),
        dict(documento="Balanza de comprobación", version=f"v{c.version}", aprobo=c.cerrado_por, formato="Balanza congelada", hash=c.hash_balanza),
        dict(documento="Nota ejecutiva", version="", aprobo="", formato="Texto", hash=_h(nota)),
        dict(documento="Ventas y cobros · compras y pagos", version="", aprobo="", formato="Tabla", hash=_h([contenido["ventas_y_cobros"],
                                                                                                             contenido["compras_y_pagos"]])),
        dict(documento="Cartera vencida y concentración", version="", aprobo="", formato="Tabla", hash=_h([contenido["cartera_vencida"],
                                                                                                           contenido["concentracion"]])),
        dict(documento="Pendientes del cliente", version="", aprobo="", formato="Lista", hash=_h(contenido["pendientes_del_cliente"])),
    ] + [dict(documento=f"Reporte · {titulo}", version=f"v{c.version}", aprobo="", formato="PDF y Excel",
              hash=_h([contenido["reportes"][k] for k in _claves(contenido, claves)]))
         for clave, (titulo, _formatos, claves) in ARCHIVOS.items() if claves and _claves(contenido, claves)]


def _huella(contenido, manifiesto, audiencia, nota):
    return _h(dict(contenido=contenido, manifiesto=manifiesto, audiencia=audiencia, nota=nota))


def _diferencias(antes, ahora):
    filas = []
    for clave, etiqueta in KPIS:
        x, y = Decimal(antes["kpis"][clave]), Decimal(ahora["kpis"][clave])
        if x != y:
            filas.append(dict(concepto=etiqueta, antes=_s(x), ahora=_s(y), diferencia=_s(y - x)))
    for grupo, etiqueta in (("ventas_y_cobros", "Ventas y cobros"), ("compras_y_pagos", "Compras y pagos")):
        for k in ahora[grupo]:
            x, y = Decimal(antes[grupo].get(k, "0.00")), Decimal(ahora[grupo][k])
            if x != y and not (grupo == "ventas_y_cobros" and k == "por_cobrar"):
                filas.append(dict(concepto=f"{etiqueta} · {k.replace('_', ' ')}", antes=_s(x), ahora=_s(y), diferencia=_s(y - x)))
    return filas


# ══════════════════════════════════════════════════════════════════════════════ Consultas
def paquetes(periodo):
    return list(Paquete.objects.filter(periodo=periodo).select_related("cierre", "emision", "sustituye").order_by("-version"))


def vigente(periodo):
    """El paquete que hoy vale para el periodo: el que está en curso o, si no, el publicado."""
    return (Paquete.objects.filter(periodo=periodo, estado__in=("borrador", "aprobado")).first()
            or Paquete.objects.filter(periodo=periodo, estado="publicado").first())


def verificar(p):
    """RQ-38 · Comprobación con huellas: el paquete es el que se aprobó, sus estados son la emisión congelada y su balanza
    es la del cierre. Devuelve [(qué, ok)]."""
    c, e = p.cierre, p.emision
    por_doc = {m["documento"]: m["hash"] for m in p.manifiesto}
    return [("El contenido del paquete da la huella con que se aprobó", _huella(p.contenido, p.manifiesto, p.audiencia, p.nota_ejecutiva) == p.hash),
            ("Los estados financieros son la emisión congelada", estados.integra(e) and por_doc.get("Estados financieros") == e.hash),
            ("La balanza es la del cierre liberado", por_doc.get("Balanza de comprobación") == c.hash_balanza),
            ("La nota ejecutiva es la que se aprobó", por_doc.get("Nota ejecutiva") == _h(p.nota_ejecutiva))] + (
        [("Los reportes del paquete son los que se aprobaron y cuadraban con el mayor",
          all(por_doc.get(f"Reporte · {titulo}") == _h([p.contenido["reportes"][k] for k in _claves(p.contenido, claves)])
              for titulo, _f, claves in ARCHIVOS.values() if claves and _claves(p.contenido, claves))
          and all(c["cuadra"] for r in p.contenido["reportes"].values() for c in r["contraste"]))] if "reportes" in p.contenido else [])


# ══════════════════════════════════════════════════════════════════════════════ F11.5 · Nota ejecutiva
def borrador_nota(periodo):
    """El texto del que puede partir el contador: el borrador de AG-08 si el agente está activo y lo redactó sobre el cierre
    vigente; si no, el borrador determinista del sistema (todo funciona con la IA apagada). dict(texto, origen[, propuesta]).
    None si el periodo no tiene cierre."""
    c = cierres.vigente(periodo)
    if c is None:
        return None
    s = agentes.sugerencia("AG-08", f"AG-08|{periodo}|v{c.version}")
    if s is not None and s.contenido.get("texto"):
        return dict(texto=s.contenido["texto"], origen="AG-08", propuesta=s.id,
                    etiqueta=f"Borrador de AG-08 ({'modelo' if s.resultado == 'mostrada' else 'versión determinista'}, verificado contra el cierre "
                             f"v{c.version}). Lo aprueba el contador.")
    v, k = reportes.ventas_cobros(periodo), reportes.compras_pagos(periodo)
    partes = [f"En {nombre_periodo(periodo)} las ventas fueron de {v.totales['ventas']:,.2f} sin IVA y el resultado del mes fue de "
              f"{Decimal(c.cifras['resultado']):,.2f}",
              f"Se cobraron {v.totales['cobrado_mes'] + v.totales['cobrado_previos']:,.2f} y quedan {v.totales['por_cobrar']:,.2f} por cobrar",
              f"Se pagaron {k.totales['pagado_mes'] + k.totales['pagado_previos']:,.2f} a proveedores y quedan {k.totales['por_pagar']:,.2f} "
              "por pagar"]
    previo = cierres.vigente(consultas.periodo_anterior(periodo))
    if previo is not None:
        partes[0] += f" (el mes anterior, {Decimal(previo.cifras['resultado']):,.2f})"
    return dict(texto=". ".join(partes) + ".", origen="plantilla",
                etiqueta="Borrador del sistema con las cifras del cierre (sin IA). Lo aprueba el contador.")


def _origen_de_la_nota(periodo, nota, base):
    """De dónde salió el texto: del contador, del borrador del sistema o de una propuesta de AG-08 de este cierre."""
    base = str(base or "").strip()
    if not base or not nota:
        return {"origen": "contador"}
    if base == "plantilla":
        b = borrador_nota(periodo)
        return {"origen": "plantilla", "editada": b is None or b.get("origen") != "plantilla" or _texto(b["texto"]) != _texto(nota)}
    c = cierres.vigente(periodo)
    s = PropuestaIA.objects.filter(pk=base, agente="AG-08", clave=f"AG-08|{periodo}|v{c.version}").first() \
        if base.isascii() and base.isdigit() and len(base) <= 18 else None
    if s is None or s.resultado not in ("mostrada", "determinista"):
        raise ErrorExpediente("EXP-NOTA", "El borrador de AG-08 que se indicó no es de este cierre: escribe la nota o pide el borrador de nuevo.")
    return {"origen": "AG-08", "propuesta": s.id, "modelo": s.modelo, "resultado": s.resultado,
            "editada": _texto(s.contenido.get("texto")) != _texto(nota)}


# ══════════════════════════════════════════════════════════════════════════════ F11 · Archivos del paquete (B-28) y portal del dueño
def documentos(p):
    """Los documentos descargables del paquete: [dict(clave, titulo, formatos)]. Un paquete anterior a F11 sólo trae los estados."""
    return [dict(clave=k, titulo=t, formatos=f) for k, (t, f, claves) in ARCHIVOS.items()
            if not claves or ("reportes" in p.contenido and _claves(p.contenido, claves))]


def archivo(p, clave, formato):
    """(nombre, tipo, bytes) de un documento del paquete, armado de su copia congelada. Registra la descarga."""
    if clave not in ARCHIVOS or formato not in ARCHIVOS[clave][1] or (ARCHIVOS[clave][2] and ("reportes" not in p.contenido
                                                                                            or not _claves(p.contenido, ARCHIVOS[clave][2]))):
        raise ErrorExpediente("EXP-ARCHIVO", "Ese documento no forma parte del paquete.")
    if p.estado == "borrador" and not puede(actual().rol, "aprobar_paquete"):
        raise ErrorExpediente("EXP-ARCHIVO", "El borrador del paquete sólo lo ve el contador.")
    empresa = actual().empresa
    titulo, _formatos, claves = ARCHIVOS[clave]
    if not claves:
        datos = exportar.pdf_estados(p, empresa)
    else:
        rs = [reportes.Reporte.descongelar(p.contenido["reportes"][k]) for k in _claves(p.contenido, claves)]
        emitido = timezone.localtime(p.aprobado_en or p.preparado_en).date()
        extra = (("Paquete", f"v{p.version} · {ESTADOS[p.estado].lower()} · huella {p.hash}"),)
        datos = (exportar.pdf if formato == "pdf" else exportar.excel)(rs, empresa, emitido, extra)
    nombre = f"{empresa.rfc}_{p.periodo}_paquete_v{p.version}_{clave}.{formato}"
    registrar("PAQUETE_DESCARGADO", {"periodo": p.periodo, "version": p.version, "archivo": nombre, "hash": p.hash,
                                     "sha256": hashlib.sha256(datos).hexdigest()})
    return nombre, exportar.PDF if formato == "pdf" else exportar.XLSX, datos


def publicados_en_portal():
    """Lo que ve el dueño: los paquetes que el despacho publicó por el portal (el vigente y los que éste sustituyó)."""
    return list(Paquete.objects.filter(estado__in=("publicado", "sustituido"), entregas__medio="portal").distinct()
                .select_related("cierre", "emision").order_by("-periodo", "-version"))


@transaccion_empresa
def acusar_recibo(entrega_id):
    """El dueño acusa recibo en el portal de lo que le publicaron: «publicado» pasa a «recibido», con su usuario y la hora."""
    _exigir("acusar_recibo", "El acuse en el portal lo da el dueño; el de otros medios lo registra el despacho.")
    en = Entrega.objects.select_for_update().select_related("paquete").filter(pk=entrega_id, medio="portal").first()
    if en is None or en.paquete.estado not in ("publicado", "sustituido"):
        raise ErrorExpediente("EXP-9", "Esa entrega no es del portal de esta empresa.")
    if en.recibida_en is not None:
        return en
    ctx = actual()
    Entrega.objects.filter(pk=en.pk).update(recibida_en=timezone.now(), acuse=f"Acuse en el portal por {ctx.nombre_usuario}",
                                            acuse_por=ctx.nombre_usuario)
    registrar("PAQUETE_RECIBIDO", {"entrega": en.id, "paquete": en.paquete_id, "version": en.paquete.version, "destinatario": en.destinatario,
                                   "acuse": "portal", "hash": en.paquete.hash})
    en.refresh_from_db()
    return en


def avisos_pendientes(periodo=None):
    """Entregas de un paquete sustituido a quienes nadie ha avisado todavía que hay una versión nueva."""
    qs = Entrega.objects.filter(paquete__estado="sustituido", paquete__publicado_en__isnull=False, aviso_en__isnull=True).select_related("paquete")
    return list(qs.filter(paquete__periodo=periodo) if periodo else qs)


def requisitos(periodo):
    """Qué falta para preparar el paquete del periodo: [(código, mensaje)]. Vacío = se puede preparar."""
    nombre = nombre_periodo(periodo)
    c = cierres.vigente(periodo)
    if c is None:
        return [("EXP-1", f"{nombre.capitalize()} no tiene un cierre liberado vigente: el paquete sale de un periodo cerrado.")]
    retenida = cierres.retenida(periodo)
    if retenida:
        return [("EXP-RET", retenida)]
    e = estados.vigente(periodo)
    if e is None:
        return [("EXP-2", f"Los estados financieros de {nombre} no se han emitido: el contador los aprueba en «Estados».")]
    if (e.contenido["resultados"]["mes"], e.contenido["situacion"]["activo"]) != (c.cifras["resultado"], c.cifras["activo"]):
        return [("EXP-2", f"La emisión v{e.version} de los estados no corresponde al cierre v{c.version} (resultado "
                          f"{e.contenido['resultados']['mes']} contra {c.cifras['resultado']}): emítelos de nuevo, con motivo.")]
    return []


# ══════════════════════════════════════════════════════════════════════════════ Preparar, aprobar, entregar
@transaccion_empresa
def preparar(periodo, audiencia, nota_ejecutiva, motivo="", nota_base=""):
    """El contador arma (o actualiza) el borrador del paquete. Si ya se publicó uno con un cierre anterior, éste es su
    versión siguiente: pide motivo y guarda la tabla de diferencias. `nota_base` dice de qué borrador partió la nota
    («plantilla» o el número de la propuesta de AG-08); vacío, la escribió el contador."""
    _exigir("aprobar_paquete", "El paquete del dueño lo prepara y aprueba el contador.")
    audiencia, nota, motivo = _texto(audiencia), str(nota_ejecutiva or "").strip()[:6000], _texto(motivo)
    falta = requisitos(periodo)
    if falta:
        raise ErrorExpediente(*falta[0])
    if not audiencia:
        raise ErrorExpediente("EXP-3", "Indica la audiencia: a quién va dirigido el paquete (dueño, consejo, banco).")
    c, e = cierres.vigente(periodo), estados.vigente(periodo)
    origen = _origen_de_la_nota(periodo, nota, nota_base)
    contenido = _contenido(periodo, c, e)
    manifiesto = _manifiesto(c, e, contenido, nota)
    huella = _huella(contenido, manifiesto, audiencia, nota)
    ctx = actual()
    en_curso = Paquete.objects.select_for_update().filter(periodo=periodo, estado__in=("borrador", "aprobado")).first()
    publicado = Paquete.objects.filter(periodo=periodo, estado="publicado").first()
    if en_curso is not None and en_curso.estado == "aprobado":
        raise ErrorExpediente("EXP-4", f"El paquete v{en_curso.version} ya está aprobado: se entrega tal cual.")
    if publicado is not None and publicado.cierre_id == c.id:
        raise ErrorExpediente("EXP-4", f"El paquete v{publicado.version} ya se publicó con el cierre v{c.version}: sólo cambia si el periodo se reabre.")
    difs = _diferencias(publicado.contenido, contenido) if publicado is not None else []
    if publicado is not None and not motivo:
        raise ErrorExpediente("EXP-MOTIVO", f"Ya se publicó el paquete v{publicado.version}: di por qué se sustituye (reapertura, documento tardío).")
    if en_curso is not None:
        if en_curso.hash == huella and en_curso.nota_origen == origen:
            return en_curso                                 # mismo borrador: 0 efectos
        Paquete.objects.filter(pk=en_curso.pk).update(cierre=c, emision=e, audiencia=audiencia, nota_ejecutiva=nota, nota_origen=origen,
                                                      contenido=contenido, manifiesto=manifiesto, hash=huella, diferencias=difs, motivo=motivo)
        en_curso.refresh_from_db()
        registrar("PAQUETE_BORRADOR", {"periodo": periodo, "version": en_curso.version, "hash": huella, "actualizado": True,
                                       "nota": origen})
        return en_curso
    ultimo = Paquete.objects.filter(periodo=periodo).order_by("-version").first()
    p = Paquete.objects.create(periodo=periodo, version=(ultimo.version + 1) if ultimo else 1, cierre=c, emision=e, audiencia=audiencia,
                               nota_ejecutiva=nota, nota_origen=origen, contenido=contenido, manifiesto=manifiesto, hash=huella,
                               diferencias=difs, motivo=motivo,
                               sustituye=publicado, preparado_por=ctx.nombre_usuario, preparado_en=timezone.now())
    registrar("PAQUETE_BORRADOR", {"periodo": periodo, "version": p.version, "hash": huella, "cierre": c.version, "emision": e.version,
                                   "sustituye": publicado.version if publicado else None, "nota": origen})
    return p


@transaccion_empresa
def aprobar(paquete_id, huella_vista):
    """El contador aprueba lo que vio: el contenido queda congelado con su manifiesto."""
    _exigir("aprobar_paquete", "El paquete del dueño lo prepara y aprueba el contador.")
    p = Paquete.objects.select_for_update().filter(pk=paquete_id).first()
    if p is None:
        raise ErrorExpediente("EXP-5", "Ese paquete no existe en esta empresa.")
    if p.estado == "aprobado" and p.hash == huella_vista:
        return p
    if p.estado != "borrador":
        raise ErrorExpediente("EXP-5", f"El paquete v{p.version} está «{ESTADOS[p.estado].lower()}»: ya no se aprueba.")
    falta = requisitos(p.periodo)
    if falta:
        raise ErrorExpediente(*falta[0])
    if p.cierre_id != cierres.vigente(p.periodo).id or p.emision_id != estados.vigente(p.periodo).id:
        raise ErrorExpediente("EXP-6", "El cierre o la emisión cambiaron desde que se armó el borrador: prepáralo de nuevo.")
    if str(huella_vista or "") != p.hash:
        raise ErrorExpediente("EXP-HUELLA", "El borrador cambió desde que lo viste: revísalo de nuevo antes de aprobar.")
    if not p.nota_ejecutiva.strip():
        raise ErrorExpediente("EXP-NOTA", "Falta la nota ejecutiva: la escribe el contador antes de aprobar.")
    ctx = actual()
    Paquete.objects.filter(pk=p.pk).update(estado="aprobado", aprobado_por=ctx.nombre_usuario, aprobado_en=timezone.now())
    registrar("PAQUETE_APROBADO", {"periodo": p.periodo, "version": p.version, "hash": p.hash, "audiencia": p.audiencia,
                                   "nota": p.nota_origen or {"origen": "contador"}})
    if p.nota_origen.get("origen") == "AG-08":            # la aprobación del contador es la decisión humana sobre el borrador del agente
        agentes.anotar_nota(p.nota_origen["propuesta"], p.nota_origen.get("editada", False), p.version)
    p.refresh_from_db()
    return p


@transaccion_empresa
def entregar(paquete_id, destinatario, medio, referencia=""):
    """Registra que una persona entregó el paquete a alguien por un medio. La primera entrega lo deja «Publicado» y
    sustituye al paquete anterior del periodo. Devuelve la `Entrega`. No envía nada."""
    _exigir("entregar_paquete", "La entrega del paquete la registra el auxiliar o el contador.")
    destinatario, referencia = _texto(destinatario), _texto(referencia)
    p = Paquete.objects.select_for_update().filter(pk=paquete_id).first()
    if p is None:
        raise ErrorExpediente("EXP-5", "Ese paquete no existe en esta empresa.")
    if p.estado not in ("aprobado", "publicado"):
        raise ErrorExpediente("EXP-7", f"El paquete v{p.version} está «{ESTADOS[p.estado].lower()}»: sólo se entrega uno aprobado y vigente.")
    if not destinatario or medio not in MEDIOS:
        raise ErrorExpediente("EXP-8", "Indica a quién se entregó y por qué medio.")
    retenida = cierres.retenida(p.periodo)
    if retenida or p.cierre_id != getattr(cierres.vigente(p.periodo), "id", None):
        raise ErrorExpediente("EXP-RET", retenida or f"El paquete v{p.version} es de un cierre que ya no es el vigente: no se entrega.")
    vigente_ = estados.vigente(p.periodo)
    if vigente_ is None or p.emision_id != vigente_.id:
        # I4 · Aprobado con los estados vN y, antes de entregarlo, se emitió la vN+1: lo que saldría ya no es lo vigente.
        raise ErrorExpediente("EXP-RET", f"El paquete v{p.version} lleva los estados financieros v{p.emision.version}, que ya no son la "
                                         "emisión vigente: prepara y aprueba un paquete nuevo.")
    previa = Entrega.objects.filter(paquete=p, destinatario=destinatario, medio=medio).first()
    if previa is not None:
        return previa                                       # misma entrega: 0 efectos
    ctx = actual()
    ahora = timezone.now()
    if p.estado == "aprobado":
        anterior = Paquete.objects.filter(periodo=p.periodo, estado="publicado").first()
        if anterior is not None:
            Paquete.objects.filter(pk=anterior.pk).update(estado="sustituido", sustituido_en=ahora)
            registrar("PAQUETE_SUSTITUIDO", {"periodo": p.periodo, "version": anterior.version, "por": p.version, "motivo": p.motivo,
                                             "recibieron": list(anterior.entregas.values_list("destinatario", flat=True))})
        Paquete.objects.filter(pk=p.pk).update(estado="publicado", publicado_por=ctx.nombre_usuario, publicado_en=ahora)
    en = Entrega.objects.create(paquete=p, destinatario=destinatario, medio=medio, referencia=referencia, publicada_por=ctx.nombre_usuario,
                                publicada_en=ahora)
    registrar("PAQUETE_ENTREGADO", {"periodo": p.periodo, "version": p.version, "destinatario": destinatario, "medio": medio,
                                    "referencia": referencia, "hash": p.hash})
    # Quien recibió la versión anterior y ahora recibe ésta ya quedó avisado: la entrega nueva es su aviso.
    for vieja in Entrega.objects.filter(paquete__periodo=p.periodo, paquete__estado="sustituido", destinatario=destinatario, aviso_en__isnull=True):
        Entrega.objects.filter(pk=vieja.pk).update(aviso_en=ahora, aviso_por=ctx.nombre_usuario,
                                                   aviso_referencia=referencia_aviso(p.version, medio))
    return en


def referencia_aviso(version, medio):
    """Texto automático del aviso que deja la entrega de la versión nueva en la entrega sustituida. M01 · Por el portal sólo
    consta que se publicó: la recepción la acredita el acuse del dueño en su entrega, no este texto."""
    if medio == "portal":
        return f"Se publicó la versión v{version} en el portal"
    return f"Recibió la versión v{version} ({MEDIOS[medio].lower()})"


@transaccion_empresa
def acusar(entrega_id, acuse):
    """El destinatario acusó recibo: se anota cuándo y con qué constancia. «Publicado» no era «recibido» hasta ahora."""
    _exigir("entregar_paquete", "El acuse de recibo lo registra el auxiliar o el contador.")
    acuse = _texto(acuse)
    en = Entrega.objects.select_for_update().filter(pk=entrega_id).first()
    if en is None:
        raise ErrorExpediente("EXP-9", "Esa entrega no existe en esta empresa.")
    if en.recibida_en is not None:
        return en
    if en.medio == "portal":
        # I3 · «Publicado» ≠ «recibido»: lo publicado en el portal lo acusa el dueño al entrar, con su usuario; el despacho
        # no lo da por recibido en su nombre.
        raise ErrorExpediente("EXP-9", "El acuse de una entrega por el portal lo da el dueño al entrar a su portal: el despacho no lo "
                                       "registra por él.")
    if not acuse:
        raise ErrorExpediente("EXP-9", "Indica la constancia del acuse (correo de respuesta, firma de recibido).")
    ctx = actual()
    Entrega.objects.filter(pk=en.pk).update(recibida_en=timezone.now(), acuse=acuse, acuse_por=ctx.nombre_usuario)
    registrar("PAQUETE_RECIBIDO", {"entrega": en.id, "paquete": en.paquete_id, "destinatario": en.destinatario, "acuse": acuse})
    en.refresh_from_db()
    return en


@transaccion_empresa
def avisar(entrega_id, referencia):
    """Una persona avisó a quien recibió la versión sustituida que hay una nueva. Se anota con su constancia."""
    _exigir("entregar_paquete", "El aviso de sustitución lo registra el auxiliar o el contador.")
    referencia = _texto(referencia)
    en = Entrega.objects.select_for_update().select_related("paquete").filter(pk=entrega_id).first()
    if en is None:
        raise ErrorExpediente("EXP-9", "Esa entrega no existe en esta empresa.")
    if en.aviso_en is not None:
        return en
    if en.paquete.estado != "sustituido":
        raise ErrorExpediente("EXP-10", f"El paquete v{en.paquete.version} sigue vigente: no hay sustitución que avisar.")
    if not referencia:
        raise ErrorExpediente("EXP-10", "Indica cómo se avisó (correo, llamada con fecha y hora).")
    ctx = actual()
    Entrega.objects.filter(pk=en.pk).update(aviso_en=timezone.now(), aviso_por=ctx.nombre_usuario, aviso_referencia=referencia)
    registrar("PAQUETE_AVISO_SUSTITUCION", {"entrega": en.id, "paquete": en.paquete_id, "destinatario": en.destinatario, "referencia": referencia})
    en.refresh_from_db()
    return en


__all__ = ["ErrorExpediente", "preparar", "aprobar", "entregar", "acusar", "avisar", "paquetes", "vigente", "verificar", "avisos_pendientes",
           "requisitos", "borrador_nota", "documentos", "archivo", "publicados_en_portal", "acusar_recibo", "referencia_aviso"]
