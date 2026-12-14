"""F13.2 · Canal de correo del buzón (MA-11 paso 1): el banco o el cliente programan el envío y el buzón lo recibe.

- Dirección con subdirección: `insumos+<RFC>@…`. La empresa sale de esa subdirección; sin ella (o con un RFC que no es
  cliente activo) el mensaje no entra a ninguna empresa y queda en la bitácora del despacho (`CORREO_SIN_EMPRESA`).
- Corre como el responsable del buzón de la empresa (parámetro `buzon.responsable`) con `ejecutar_tarea()`: el permiso se
  comprueba al empezar y antes de guardar. Sin responsable vigente, la tarea no corre (`TAREA_CANCELADA`) y el mensaje se
  queda sin leer para el siguiente turno.
- Sólo los adjuntos de remitentes autorizados entran (cada uno, tal cual, con `buzon.recibir(canal="correo")`). Un remitente
  no autorizado, o un mensaje que el servidor de correo marcó como suplantado, queda `BUZ-REMITENTE` en la bitácora de la
  empresa con el nombre y la huella de cada adjunto, sin guardar su contenido.
- El asunto y el cuerpo se guardan como dato (`insumo.asunto`, `insumo.datos["cuerpo"]`) y nunca se interpretan.
- Sólo con la capacidad `buzon_correo` encendida (la enciende el socio). Sin dependencias nuevas: `imaplib` y `email`.
- Auditoría F13–F16: un mensaje que falla al procesarse no detiene la lectura de los demás (queda `CORREO_ERROR` en la
  bitácora del despacho y la marca `$DespachoError` en el servidor, sin borrarse ni marcarse como visto); lo cancelado por
  falta de responsable no ocupa el turno de los demás (se buscan hasta diez veces el límite); con
  `DESPACHO_BUZON_EXIGE_DMARC` encendido (apagado por omisión, decisión D-15) un mensaje sin `dmarc=pass` en
  `Authentication-Results` cuenta como suplantado.
"""
import email
import hashlib
import imaplib
import re
import ssl
from email import policy
from email.utils import getaddresses, parseaddr

from django.conf import settings

from despacho import capacidades
from despacho.bitacora import registrar_despacho
from despacho.models import Empresa
from despacho.tareas import CANCELADA, ejecutar_tarea

from . import buzon

SUBDIRECCION = re.compile(r"^[^+@\s]+\+([A-Za-zÑñ&0-9]{12,13})@([^@\s]+)$")
MAX_MENSAJES = 200
MAX_CUERPO = 2000
MARCA_ERROR = "$DespachoError"


def _direcciones(msg):
    campos = []
    for h in ("Delivered-To", "X-Original-To", "To", "Cc"):
        campos.extend(msg.get_all(h, []))
    return [d.strip().lower() for _, d in getaddresses([str(c) for c in campos]) if d]


def rfc_destino(msg):
    """El RFC de la subdirección `insumos+<RFC>@dominio`. Si el despacho declaró su dirección, el dominio debe coincidir."""
    dominio = str(getattr(settings, "DESPACHO_BUZON_DIRECCION", "") or "").rpartition("@")[2].lower()
    for d in _direcciones(msg):
        m = SUBDIRECCION.match(d)
        if m and (not dominio or m.group(2) == dominio):
            return m.group(1).upper()
    return None


def suplantado(msg):
    """El servidor de correo del despacho dejó constancia de que el remitente no es quien dice (SPF, DKIM o DMARC en «fail»).
    Con `DESPACHO_BUZON_EXIGE_DMARC` encendido, la falta de un `dmarc=pass` también cuenta como suplantación."""
    resultados = [str(h) for h in msg.get_all("Authentication-Results", [])]
    for h in resultados:
        if re.search(r"\b(dmarc|spf|dkim)=(fail|softfail|permerror)\b", h, re.I):
            return True
    if getattr(settings, "DESPACHO_BUZON_EXIGE_DMARC", False):
        return not any(re.search(r"\bdmarc=pass\b", h, re.I) for h in resultados)
    return False


def _cuerpo(msg):
    parte = msg.get_body(preferencelist=("plain",)) if hasattr(msg, "get_body") else None
    try:
        texto = parte.get_content() if parte is not None else ""
    except (LookupError, UnicodeDecodeError):
        texto = ""
    return buzon._texto(texto, MAX_CUERPO)


def adjuntos(msg):
    """(nombre, bytes) de cada adjunto. Sin nombre se nombra por su posición."""
    out = []
    for n, parte in enumerate(msg.iter_attachments(), 1):
        if parte.is_multipart():
            continue
        contenido = parte.get_payload(decode=True) or b""
        nombre = parte.get_filename() or f"adjunto_{n}"
        out.append((buzon._nombre(str(nombre)), contenido))
        if len(out) >= buzon.MAX_ADJUNTOS:
            break
    return out


def procesar_mensaje(crudo: bytes):
    """Un mensaje completo (RFC 5322). Devuelve dict(estado, rfc, insumos, codigo, motivo). No lanza por el contenido."""
    msg = email.message_from_bytes(crudo, policy=policy.default)
    remitente = buzon._texto(parseaddr(str(msg.get("From", "")))[1].strip().lower(), 200)
    asunto = buzon._texto(msg.get("Subject", ""), 300)
    huella = hashlib.sha256(crudo).hexdigest()
    rfc = rfc_destino(msg)
    empresa = Empresa.objects.filter(rfc=rfc, estado="activa").first() if rfc else None
    if empresa is None:
        registrar_despacho("CORREO_SIN_EMPRESA", {"remitente": remitente[:120], "asunto": asunto[:120], "huella": huella,
                                                  "rfc": (rfc or "")[:13]})
        return dict(estado="sin_empresa", rfc=rfc, insumos=[], codigo="BUZ-REMITENTE",
                    motivo="El mensaje no trae la subdirección de una empresa activa (insumos+<RFC>@…).")
    responsable = buzon.responsable_de(empresa)
    if not responsable:
        registrar_despacho("TAREA_CANCELADA", {"tarea": "leer_buzon_correo", "rfc": empresa.rfc,
                                               "motivo": "sin responsable del buzón (parámetro buzon.responsable)"})
        return dict(estado="cancelada", rfc=empresa.rfc, insumos=[], codigo="TAREA_CANCELADA",
                    motivo="La empresa no tiene responsable del buzón: el mensaje queda sin leer.")
    archivos = adjuntos(msg)
    falso = suplantado(msg)

    def recibir(ctx):
        ctx.verificar()
        if falso or buzon.remitente_autorizado(remitente) is None:
            buzon.rechazo_remitente(remitente, asunto, archivos, "suplantado" if falso else "no autorizado")
            return dict(estado="rechazado", rfc=empresa.rfc, insumos=[], codigo="BUZ-REMITENTE",
                        motivo=f"{remitente or 'sin remitente'} no es un remitente autorizado de {empresa.rfc}.")
        hechos = []
        for nombre, contenido in archivos:
            ctx.verificar()
            try:
                i = buzon.recibir(nombre, contenido, canal="correo", remitente=remitente, asunto=asunto,
                                  datos={"cuerpo": _cuerpo(msg)})
                hechos.append(i.id)
            except buzon.ErrorBuzon as e:                     # BUZ-TAMANO: queda en la bitácora de la empresa con su código
                hechos.append(e.codigo)
        return dict(estado="recibido", rfc=empresa.rfc, insumos=hechos, codigo="", motivo="")

    r = ejecutar_tarea(empresa.rfc, responsable, "leer_buzon_correo", recibir, atomica=False, senal_cancelada=True)
    if r is CANCELADA or r is None:
        return dict(estado="cancelada", rfc=empresa.rfc, insumos=[], codigo="TAREA_CANCELADA",
                    motivo="El responsable del buzón ya no tiene permiso en la empresa.")
    return r


def conectar():
    host = getattr(settings, "DESPACHO_BUZON_IMAP_HOST", "")
    if not host or not getattr(settings, "DESPACHO_BUZON_IMAP_USUARIO", ""):
        raise buzon.ErrorBuzon("BUZ-CORREO", "El buzón de correo no está configurado (DESPACHO_BUZON_IMAP_*).")
    imap = imaplib.IMAP4_SSL(host, int(getattr(settings, "DESPACHO_BUZON_IMAP_PUERTO", 993) or 993),
                             ssl_context=ssl.create_default_context(), timeout=60)
    imap.login(settings.DESPACHO_BUZON_IMAP_USUARIO, settings.DESPACHO_BUZON_IMAP_CLAVE)
    typ, _ = imap.select(getattr(settings, "DESPACHO_BUZON_IMAP_CARPETA", "INBOX") or "INBOX")
    if typ != "OK":
        imap.logout()
        raise buzon.ErrorBuzon("BUZ-CORREO", "No se pudo abrir la carpeta del buzón de correo.")
    return imap


def leer(limite=MAX_MENSAJES, conexion=None):
    """Lee los mensajes no vistos. Un mensaje se marca como visto sólo después de quedar registrado (o rechazado con código);
    si la tarea se canceló por falta de responsable, se queda sin leer y no cuenta contra el límite (se revisan hasta diez veces
    el límite para que lo cancelado no tape a los demás). Un mensaje que falla al procesarse queda `CORREO_ERROR` y con la marca
    `$DespachoError`, sin leer: no detiene a los demás. Devuelve la lista de resultados."""
    capacidades.exigir("buzon_correo")
    imap = conexion or conectar()
    resultados = []
    try:
        typ, data = imap.uid("search", None, "UNSEEN", "UNKEYWORD", MARCA_ERROR)
        uids = (data[0] or b"").split()[:limite * 10] if typ == "OK" else []
        leidos = 0
        for uid in uids:
            if leidos >= limite:
                break
            typ, partes = imap.uid("fetch", uid, "(BODY.PEEK[])")
            crudo = next((p[1] for p in partes or [] if isinstance(p, tuple) and len(p) > 1), None) if typ == "OK" else None
            if crudo is None:
                continue
            try:
                r = procesar_mensaje(crudo)
            except Exception as e:                       # un mensaje malformado no detiene la lectura de los demás
                registrar_despacho("CORREO_ERROR", {"uid": buzon._texto(uid.decode("ascii", "replace") if isinstance(uid, bytes)
                                                                        else uid, 40),
                                                    "huella": hashlib.sha256(crudo).hexdigest(),
                                                    "error": buzon._texto(type(e).__name__, 80)})
                r = dict(estado="error", rfc=None, insumos=[], codigo="BUZ-ERROR",
                         motivo="El mensaje no se pudo procesar; queda sin leer con la marca $DespachoError.")
                try:
                    imap.uid("store", uid, "+FLAGS", f"({MARCA_ERROR})")
                except Exception:
                    pass
                resultados.append(r)
                continue
            resultados.append(r)
            if r["estado"] != "cancelada":
                leidos += 1
                imap.uid("store", uid, "+FLAGS", r"(\Seen)")
    finally:
        if conexion is None:
            try:
                imap.logout()
            except Exception:
                pass
    return resultados
