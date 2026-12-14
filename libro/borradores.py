"""F13.7 · Borradores de comunicación (N-05): la máquina redacta, la persona edita y envía.

Cada tipo tiene una plantilla determinista (funciona con la IA apagada). Con AG-10 activo, su redacción ya verificada
(RQ-26) sustituye a la plantilla. Las cifras del cuerpo se verifican contra las del borrador antes de guardar: un importe
que el sistema no calculó no se guarda. Ninguna tarea ni agente envía: «Enviar» sólo responde al POST de una persona y sólo
con la capacidad `correo_saliente` encendida (despacho.capacidades); si no, «Copiar» o «Abrir en el correo» y «Marcar como
enviado».
"""
import hashlib
from decimal import Decimal

from django.utils import timezone

from despacho.bitacora import registrar, transaccion_empresa
from despacho.contexto import actual, candado
from despacho.permisos import puede

from . import agentes
from .contabilidad import fm
from .models import AclaracionBancaria, BorradorMensaje, ComparacionExterna, PropuestaIA

TIPOS = {"diferencias_cartera": "Diferencias de cartera", "rep_pendiente": "CFDI de pagos pendiente", "aclaracion": "Aclaración bancaria",
         "seguimiento": "Seguimiento", "nota": "Nota"}
ESTADOS = {"borrador": "Borrador", "editado": "Editado", "enviado": "Enviado", "aprobado": "Aprobado", "descartado": "Descartado"}
MEDIOS = ("copiado", "mailto", "smtp")


class ErrorBorrador(ValueError):
    def __init__(self, codigo, mensaje):
        super().__init__(f"{codigo} · {mensaje}")
        self.codigo, self.mensaje = codigo, mensaje


def _negado(permiso, mensaje):
    """La negación queda en la bitácora: dentro de una transacción, después de su ROLLBACK (`permiso_denegado`, como el resto
    de los servicios); fuera de ella, en el acto (auditoría F13–F16: se perdía dentro de editar/enviar/descartar)."""
    from despacho.bitacora import negacion
    return negacion(ErrorBorrador("BOR-PERMISO", mensaje), {"permiso": permiso})


def _exigir():
    ctx = actual()
    if not puede(ctx.rol, "redactar_borrador"):
        raise _negado("redactar_borrador", "Tu función consulta: los mensajes al cliente los redacta y envía el auxiliar o el contador.")


def huella(asunto, cuerpo):
    return hashlib.sha256(f"{asunto}\n{cuerpo}".encode("utf-8")).hexdigest()


def verificar_cifras(texto, cifras):
    """Cada importe del texto debe ser una de las cifras del borrador (al centavo). Devuelve el primero que no lo es o None."""
    permitidas = {Decimal(str(c["valor"])).quantize(Decimal("0.01")) for c in cifras}
    try:
        encontradas = agentes.cifras_del_texto(texto)
    except agentes.Descartada as d:
        return str(d)
    for d in encontradas:
        if abs(d) not in permitidas:
            return f"{abs(d):,.2f}"
    return None


# ═══════════════════════════════════════════════════════════════════════ Plantillas deterministas
def _aclaracion(a):
    m = a.movimiento
    que = "un depósito" if m.es_abono else "un cargo"
    cuerpo = (f"Buen día.\n\nEl {m.fecha_op:%d/%m/%Y} el banco registra {que} por {fm(m.importe)} en la cuenta {m.cuenta_bancaria.alias}, "
              f"con la descripción «{' '.join(str(m.descripcion or '').split())[:120]}».\n\n¿Nos puede indicar a qué factura o concepto "
              f"corresponde? Lo necesitamos para registrarlo correctamente.\n\nGracias.")
    cifras = [dict(nombre="importe", valor=str(m.importe))]
    citas = [dict(tipo="aclaracion", id=str(a.id)), dict(tipo="movimiento", id=str(m.id))]
    return dict(clave=f"aclaracion|{a.id}", asunto=f"Aclaración de un movimiento del {m.fecha_op:%d/%m/%Y} ({m.cuenta_bancaria.alias})",
                cuerpo=cuerpo, cifras=cifras, citas=citas, periodo=f"{m.fecha_op:%Y-%m}")


def _diferencias(comp):
    filas = [f for f in comp.detalle if f.get("clase") not in ("coincide", "en_transito")][:30]
    if not filas:
        return None
    renglones, cifras = [], []
    for f in filas:
        ext = f.get("saldo_externo")
        nuestro = f.get("saldo_despacho")
        clase = f.get("nombre", "").lower()
        if str(f.get("rotulo", "")).startswith("Importe distinto · dentro de tolerancia"):
            clase += " · dentro de la tolerancia de redondeo"
        elif f.get("sin_cfdi"):
            clase += " · sin CFDI"
        uuid = f"UUID {f['uuid']}" if f.get("uuid") else "sin UUID"
        renglones.append(f"- {f.get('folio') or f.get('folio_externo') or '—'} ({uuid}): "
                         f"su saldo {fm(ext) if ext not in (None, '') else '—'} · nuestro saldo "
                         f"{fm(nuestro) if nuestro not in (None, '') else '—'} ({clase})")
        for v in (ext, nuestro):
            if v not in (None, ""):
                cifras.append(dict(nombre="saldo", valor=str(Decimal(str(v)).quantize(Decimal("0.01")))))
    cuerpo = (f"Buen día.\n\nAl comparar su relación al {comp.corte:%d/%m/%Y} con nuestros registros encontramos estas diferencias:\n\n"
              + "\n".join(renglones) + "\n\n¿Nos puede confirmar los saldos o enviarnos el soporte (CFDI de pagos o notas de crédito)?\n\nGracias.")
    return dict(clave=f"diferencias_cartera|{comp.id}", asunto=f"Diferencias en la relación de cartera al {comp.corte:%d/%m/%Y}",
                cuerpo=cuerpo, cifras=cifras, citas=[dict(tipo="comparacion", id=str(comp.id))], periodo=f"{comp.corte:%Y-%m}")


def _rep(fila):
    doc = fila.doc
    cobrado = doc.total - fila.saldo
    cuerpo = (f"Buen día.\n\nTenemos registrado su pago de {fm(cobrado)} de la factura {doc.folio} (total {fm(doc.total)}) y aún no "
              f"recibimos el CFDI de pagos (REP) que lo ampara. ¿Nos lo puede enviar?\n\nGracias.")
    return dict(clave=f"rep_pendiente|{doc.id}|{cobrado}", asunto=f"CFDI de pagos pendiente de la factura {doc.folio}", cuerpo=cuerpo,
                cifras=[dict(nombre="cobrado", valor=str(cobrado)), dict(nombre="total", valor=str(doc.total))],
                citas=[dict(tipo="cartera", id=str(doc.id))], periodo=None, destinatario="")


# ═══════════════════════════════════════════════════════════════════════ Preparar (idempotente por clave)
def _redaccion_ag10(aclaracion_id):
    """La redacción de AG-10 ya verificada y mostrada para esta aclaración, si el agente está activo."""
    if agentes.modo_de("AG-10") != "activa":
        return None
    return (PropuestaIA.objects.filter(agente="AG-10", clave=f"AG-10|{aclaracion_id}", resultado="mostrada").order_by("-id").first())


@transaccion_empresa
def _guardar(datos, tipo, origen="sistema", propuesta=None):
    ctx = actual()
    candado(f"borrador|{datos['clave']}")
    vivo = BorradorMensaje.objects.filter(clave=datos["clave"], estado__in=("borrador", "editado")).first()
    if vivo is not None:
        return vivo, False
    # Uno ya enviado, aprobado o descartado no renace con la misma clave (auditoría F13–F16): la tarea diaria lo volvía a
    # ofrecer y el mismo mensaje se podía mandar dos veces. Si el hecho cambia (otro cobro, otro resultado), cambia la clave.
    # Un «seguimiento» es una nota interna que nunca se envía (S8) y que sólo se prepara cuando el contador lo pide: si la
    # descartó, pedirla otra vez (p. ej. con AG-08 ya activo) da una nueva; la aprobada no renace.
    cerrados = ("enviado", "aprobado") if tipo == "seguimiento" else ("enviado", "aprobado", "descartado")
    cerrado = BorradorMensaje.objects.filter(clave=datos["clave"], estado__in=cerrados).order_by("-id").first()
    if cerrado is not None:
        return cerrado, False
    falla = verificar_cifras(datos["cuerpo"], datos["cifras"])
    if falla:
        raise ErrorBorrador("BOR-CIFRA", f"El borrador trae una cifra que el sistema no calculó ({falla}).")
    b = BorradorMensaje.objects.create(clave=datos["clave"], tipo=tipo, periodo=datos.get("periodo"), destinatario=datos.get("destinatario", ""),
                                       asunto=datos["asunto"][:200], cuerpo=datos["cuerpo"], cifras=datos["cifras"], citas=datos["citas"],
                                       origen=origen, propuesta_ia=propuesta, creado_por=ctx.nombre_usuario, creado_en=timezone.now())
    registrar("BORRADOR_PREPARADO", {"borrador": b.id, "tipo": tipo, "clave": b.clave, "origen": origen})
    return b, True


def preparar_aclaracion(aclaracion_id):
    _exigir()
    a = AclaracionBancaria.objects.select_related("movimiento__cuenta_bancaria").get(pk=aclaracion_id)
    datos = _aclaracion(a)
    p = _redaccion_ag10(a.id)
    if p is not None and p.contenido.get("texto"):
        datos["cuerpo"] = p.contenido["texto"]
        return _guardar(datos, "aclaracion", origen="AG-10", propuesta=p)
    return _guardar(datos, "aclaracion")


def preparar_diferencias(comparacion_id):
    _exigir()
    datos = _diferencias(ComparacionExterna.objects.get(pk=comparacion_id))
    if datos is None:
        raise ErrorBorrador("BOR-SIN-DATOS", "La comparación no tiene diferencias que preguntar.")
    return _guardar(datos, "diferencias_cartera")


def preparar_rep(documento_id, hoy=None):
    from despacho import reloj
    from . import cartera
    _exigir()
    fila = next((f for f in cartera.filas("CXC", hoy or reloj.hoy()) if f.doc.id == int(documento_id)), None)
    if fila is None or not fila.rep.get("falta"):
        raise ErrorBorrador("BOR-SIN-DATOS", "Ese documento no tiene un CFDI de pagos pendiente.")
    return _guardar(_rep(fila), "rep_pendiente")


def preparar_pendientes(hoy=None):
    """Los borradores que hacen falta hoy: una aclaración abierta, un REP pendiente. Repetirlo no duplica."""
    from despacho import reloj
    from . import cartera
    _exigir()
    nuevos = 0
    for a in AclaracionBancaria.objects.filter(estado="abierta").order_by("id"):
        if len(" ".join(str(a.motivo or "").split())) >= 5:
            nuevos += preparar_aclaracion(a.id)[1]
    for f in cartera.filas("CXC", hoy or reloj.hoy()):
        if f.rep.get("falta"):
            nuevos += _guardar(_rep(f), "rep_pendiente")[1]
    return nuevos


# ═══════════════════════════════════════════════════════════════════════ F15.11 · MA-23 · Seguimientos de la lista de cierre
def clave_seguimiento(periodo, control):
    """Un borrador por control y por resultado: si el resultado cambia, la huella cambia y el borrador anterior ya no aplica."""
    return f"seguimiento|{periodo}|{control.clave}|{control.huella[:16]}"


def _seguimiento(periodo, control):
    """El texto con que el contador puede documentar el seguimiento: el resultado del control con sus cifras, de dónde sale y
    qué se hace con él. Las cifras son las del resultado (calculadas por el sistema). None si trae una que no se puede cotejar."""
    from .contabilidad import nombre_periodo
    evidencia = f" Se revisó contra: {control.evidencia}." if control.evidencia else ""
    cuerpo = (f"{control.control}: {control.resultado.rstrip('.')}.{evidencia} Queda como seguimiento del cierre de "
              f"{nombre_periodo(periodo)}: se atiende en el periodo siguiente y vuelve a revisarse en su lista de cierre.")
    try:
        importes = agentes.cifras_del_texto(cuerpo)
    except agentes.Descartada:
        return None
    cifras = [dict(nombre=f"cifra_{i + 1}", valor=str(abs(d))) for i, d in enumerate(importes)]
    return dict(clave=clave_seguimiento(periodo, control), asunto=f"Seguimiento del cierre · {control.control}"[:200], cuerpo=cuerpo,
                cifras=cifras, citas=[dict(tipo="control", id=control.clave), dict(tipo="periodo", id=periodo)], periodo=periodo,
                hechos={f"cifra_{i + 1}": str(d) for i, d in enumerate(importes)})


def _redaccion_ag08(periodo, control, datos):
    """AG-08 redacta el mismo seguimiento sobre las mismas cifras (RQ-26: citas y cifras verificadas en el servidor). Con la IA
    apagada o el agente suspendido no hay redacción; en observación se registra pero no se muestra."""
    from .contabilidad import nombre_periodo
    from .models import Periodo
    per = Periodo.objects.get(anio_mes=periodo)
    cita = dict(tipo="periodo", id=str(per.id), etiqueta=nombre_periodo(periodo))
    caso = agentes.Caso(clave=f"AG-08|{datos['clave']}", hechos=datos["hechos"], citas=[cita],
                        datos=dict(periodo=nombre_periodo(periodo), control=control.control, resultado=control.resultado,
                                   evidencia=control.evidencia),
                        determinista=dict(texto=datos["cuerpo"], citas=[cita]))
    p = agentes.procesar_caso("AG-08", caso)
    # Sólo la redacción del modelo ya verificada: si el verificador la descartó, la versión determinista del agente es el
    # mismo texto del sistema y se ofrece como tal (origen «sistema»).
    if p is None or not agentes.activo("AG-08") or p.resultado != "mostrada" or not p.contenido.get("texto"):
        return None
    return p


def preparar_seguimientos(periodo):
    """Un borrador por cada seguimiento sin documentar de la lista de cierre del periodo (abierto). Con AG-08 activo, su
    redacción verificada; si no, la del sistema. Repetirlo no duplica. Devuelve {clave del control: borrador}."""
    from . import cierre
    _exigir()
    L = cierre.lista(periodo)
    if L.periodo_estado != "abierto":
        raise ErrorBorrador("BOR-ESTADO", "El periodo ya no está abierto: sus seguimientos quedaron documentados en su cierre.")
    out = {}
    for c in L.por_documentar:
        datos = _seguimiento(periodo, c)
        if datos is None:
            continue
        vivo = BorradorMensaje.objects.filter(clave=datos["clave"], estado__in=("borrador", "editado")).first()
        if vivo is not None:
            out[c.clave] = vivo
            continue
        p = _redaccion_ag08(periodo, c, datos)
        if p is not None and verificar_cifras(p.contenido["texto"], datos["cifras"]) is None:
            out[c.clave] = _guardar(dict(datos, cuerpo=p.contenido["texto"]), "seguimiento", origen="AG-08", propuesta=p)[0]
        else:
            out[c.clave] = _guardar(datos, "seguimiento")[0]
    return out


def seguimientos(periodo):
    """{clave del borrador: borrador vivo} de los seguimientos del periodo; la de cada control sale de `clave_seguimiento`
    (con la huella de su resultado: si el resultado cambió, su borrador anterior ya no aplica). No escribe."""
    return {b.clave: b for b in BorradorMensaje.objects.filter(tipo="seguimiento", periodo=periodo, estado__in=("borrador", "editado"))}


@transaccion_empresa
def aprobar_seguimiento(borrador_id, periodo, control, nota):
    """El contador documentó el seguimiento partiendo del borrador: queda aprobado con el texto final (huella), quién y cuándo.
    Una cifra que no es del borrador no se aprueba (el mismo verificador de cifras). Si vino de AG-08, es su decisión humana."""
    ctx = actual()
    if not puede(ctx.rol, "documentar_cierre"):
        raise _negado("documentar_cierre", "Los seguimientos del cierre los aprueba el contador.")
    candado(f"borrador|aprobar|{borrador_id}")
    b = BorradorMensaje.objects.filter(pk=borrador_id, tipo="seguimiento").first()
    if b is None or b.clave != clave_seguimiento(periodo, control):
        raise ErrorBorrador("BOR-ESTADO", "Ese borrador no es de este seguimiento con su resultado actual: pide el borrador de nuevo.")
    if b.estado not in ("borrador", "editado"):
        raise ErrorBorrador("BOR-ESTADO", f"El borrador ya está {ESTADOS[b.estado].lower()}.")
    nota = str(nota or "").strip()[:20000]
    falla = verificar_cifras(nota, b.cifras)
    if falla:
        raise ErrorBorrador("BOR-CIFRA", f"La nota trae una cifra ({falla}) que no es del seguimiento: quítala o documenta sin el borrador.")
    editada = " ".join(nota.split()) != " ".join(b.cuerpo.split())
    if editada:
        b.cuerpo, b.editado_por, b.editado_en = nota, ctx.nombre_usuario, timezone.now()
    b.estado, b.aprobado_por, b.aprobado_en, b.huella_final = "aprobado", ctx.nombre_usuario, timezone.now(), huella(b.asunto, b.cuerpo)
    b.save()
    registrar("BORRADOR_APROBADO", {"borrador": b.id, "tipo": b.tipo, "clave": b.clave, "editado": editada, "huella": b.huella_final,
                                    "origen": b.origen})
    if b.origen == "AG-08" and b.propuesta_ia_id:
        agentes.anotar_seguimiento(b.propuesta_ia_id, editada, control.control)
    return b


# ═══════════════════════════════════════════════════════════════════════ Lo que hace la persona
def _de_seguimiento(b, envio=False):
    """Un seguimiento del cierre lo edita, descarta o aprueba el contador (`documentar_cierre`), no quien redacta mensajes; y no
    se envía: se aprueba en la lista de cierre (auditoría F13–F16)."""
    if b.tipo != "seguimiento":
        return
    if envio:
        raise ErrorBorrador("BOR-ESTADO", "Un seguimiento del cierre no se envía: el contador lo aprueba en la lista de cierre.")
    if not puede(actual().rol, "documentar_cierre"):
        raise _negado("documentar_cierre", "Los seguimientos del cierre los edita y aprueba el contador.")


@transaccion_empresa
def editar(borrador_id, asunto, cuerpo, destinatario=""):
    _exigir()
    ctx = actual()
    b = BorradorMensaje.objects.get(pk=borrador_id)
    _de_seguimiento(b)
    if b.estado not in ("borrador", "editado"):
        raise ErrorBorrador("BOR-ESTADO", f"El mensaje ya está {ESTADOS[b.estado].lower()}.")
    asunto, cuerpo = " ".join(str(asunto or "").split())[:200], str(cuerpo or "").strip()[:20000]
    if not asunto or not cuerpo:
        raise ErrorBorrador("BOR-DATOS", "El mensaje necesita asunto y cuerpo.")
    falla = verificar_cifras(cuerpo, b.cifras)
    if falla:
        raise ErrorBorrador("BOR-CIFRA", f"El cuerpo trae una cifra ({falla}) que no es de este borrador: corrígela o quítala.")
    b.asunto, b.cuerpo, b.destinatario = asunto, cuerpo, " ".join(str(destinatario or "").split())[:200]
    b.estado, b.editado_por, b.editado_en = "editado", ctx.nombre_usuario, timezone.now()
    b.save()
    registrar("BORRADOR_EDITADO", {"borrador": b.id, "huella": huella(b.asunto, b.cuerpo)})
    return b


@transaccion_empresa
def marcar_enviado(borrador_id, medio, huella_vista):
    """La persona deja constancia de que lo envió (copiado, mailto o por el SMTP del despacho). Queda la huella del cuerpo final."""
    _exigir()
    ctx = actual()
    candado(f"borrador|envio|{borrador_id}")
    b = BorradorMensaje.objects.get(pk=borrador_id)
    _de_seguimiento(b, envio=True)
    if b.estado not in ("borrador", "editado"):
        raise ErrorBorrador("BOR-ESTADO", f"El mensaje ya está {ESTADOS[b.estado].lower()}.")
    if medio not in MEDIOS:
        raise ErrorBorrador("BOR-MEDIO", "El medio es copiado, mailto o smtp.")
    h = huella(b.asunto, b.cuerpo)
    if huella_vista != h:
        raise ErrorBorrador("BOR-HUELLA", "El mensaje cambió desde que lo abriste: revísalo de nuevo.")
    b.estado, b.enviado_por, b.enviado_en, b.medio, b.huella_final = "enviado", ctx.nombre_usuario, timezone.now(), medio, h
    b.save()
    registrar("BORRADOR_ENVIADO", {"borrador": b.id, "medio": medio, "huella": h, "destinatario": b.destinatario[:120]})
    return b


@transaccion_empresa
def descartar(borrador_id, motivo):
    _exigir()
    b = BorradorMensaje.objects.get(pk=borrador_id)
    _de_seguimiento(b)
    motivo = " ".join(str(motivo or "").split())[:300]
    if b.estado not in ("borrador", "editado"):
        raise ErrorBorrador("BOR-ESTADO", f"El mensaje ya está {ESTADOS[b.estado].lower()}.")
    if len(motivo) < 5:
        raise ErrorBorrador("BOR-MOTIVO", "Indica por qué se descarta.")
    b.estado, b.motivo = "descartado", motivo
    b.save()
    registrar("BORRADOR_DESCARTADO", {"borrador": b.id, "motivo": motivo})
    return b


def lista(periodo=None, limite=200):
    qs = BorradorMensaje.objects.all()
    if periodo:
        from django.db.models import Q
        qs = qs.filter(Q(periodo=periodo) | Q(periodo__isnull=True))
    return list(qs.order_by("-id")[:limite])
