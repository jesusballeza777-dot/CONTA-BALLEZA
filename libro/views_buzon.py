"""F13 · Pantallas del buzón de insumos, de la lectura de documentos (AG-11) y de los borradores de mensajes.

La empresa y el periodo salen de la ruta. Ninguna vista escribe en el diario: el buzón llama a los importadores que ya
existen, la lectura sólo propone y la persona confirma con la huella de lo que vio, y un borrador sólo se envía con un clic
de una persona (con la capacidad `correo_saliente` encendida) o se copia y se marca como enviado.
"""
import hashlib
import json
from datetime import date

from django.contrib import messages
from django.http import Http404
from django.shortcuts import redirect, render
from django.views.decorators.http import require_POST

from despacho import capacidades, reloj
from despacho.permisos import puede, requiere

from . import borradores, buzon, lector, parametros
from .catalogo import ErrorCatalogo
from .models import BorradorMensaje, CuentaBancaria, Insumo, LecturaDocumento, RemitenteAutorizado
from .views import _base

MENU = dict(m_buz="on")


def _filas(periodo):
    filas = []
    for i in buzon.insumos(periodo):
        i.lectura = LecturaDocumento.objects.filter(insumo=i).order_by("-id").first() if i.tipo in lector.TIPOS_LECTURA else None
        filas.append(i)
    return filas


@requiere("ver")
def inicio(request, rfc, periodo):
    rol = request.contexto.rol
    ctx = dict(filas=_filas(periodo), rechazos=buzon.rechazos_recientes(), tipos=buzon.TIPOS, estados=buzon.ESTADOS,
               remitentes=list(RemitenteAutorizado.objects.filter(baja_en__isnull=True).order_by("correo")),
               responsable=parametros.texto("buzon.responsable", reloj.hoy()), cuentas=list(CuentaBancaria.objects.filter(estado="activa")),
               puede_buzon=puede(rol, "usar_buzon"), puede_mantener=puede(rol, "mantener_buzon"),
               correo=capacidades.encendida("buzon_correo"), carpeta=capacidades.encendida("buzon_carpeta"), **MENU)
    if request.headers.get("HX-Request"):
        return render(request, "libro/_buzon_filas.html", _base(request, **ctx))
    return render(request, "libro/buzon.html", _base(request, **ctx))


@requiere("usar_buzon")
@require_POST
def subir(request, rfc, periodo):
    archivos = request.FILES.getlist("archivos")
    if not archivos:
        messages.error(request, "Elige uno o varios archivos.")
    hechos, rechazos = 0, []
    for f in archivos[:buzon.MAX_ADJUNTOS]:
        try:
            if f.size > buzon.MAX_BYTES:                       # no se lee completo en memoria: su huella, por partes
                h = hashlib.sha256()
                for parte in f.chunks():
                    h.update(parte)
                buzon.rechazo_tamano(f.name, h.hexdigest(), f.size, "carga")
            buzon.recibir(f.name, f.read(), canal="carga", periodo=periodo)
            hechos += 1
        except buzon.ErrorBuzon as e:
            rechazos.append(f"{e.codigo} · {e.mensaje}")
    if hechos:
        messages.success(request, f"{hechos} archivo(s) recibido(s): cada uno quedó guardado tal cual y en proceso. Revisa su estado abajo.")
    for r in rechazos[:10]:
        messages.error(request, r)
    if request.headers.get("HX-Request"):
        return inicio(request, rfc, periodo)
    return redirect("libro:buzon", rfc=rfc, periodo=periodo)


@requiere("usar_buzon")
@require_POST
def completar(request, rfc, periodo, insumo_id):
    P = request.POST
    datos = {k: P.get(k) for k in ("cuenta", "clase", "tipo_cartera", "corte", "desde", "hasta", "tercero", "fondo") if P.get(k)}
    if P.getlist("sentidos"):
        datos["sentidos"] = P.getlist("sentidos")
    try:
        i = buzon.completar(insumo_id, P.get("tipo") or None, datos)
        messages.success(request, f"Insumo {i.id}: {buzon.ESTADOS[i.estado].lower()}" + (f" · {i.codigo} {i.motivo}" if i.codigo else "."))
    except Insumo.DoesNotExist:
        raise Http404
    except buzon.ErrorBuzon as e:
        messages.error(request, f"{e.codigo} · {e.mensaje}")
    return redirect("libro:buzon", rfc=rfc, periodo=periodo)


@requiere("mantener_buzon")
@require_POST
def remitente(request, rfc, periodo):
    P = request.POST
    try:
        if P.get("accion") == "baja":
            buzon.baja_remitente(int(P.get("remitente") or 0))
            messages.success(request, "Remitente dado de baja: sus correos ya no entran al buzón.")
        else:
            buzon.alta_remitente(P.get("correo"), P.get("nombre"), P.getlist("tipos"))
            messages.success(request, "Remitente autorizado: los adjuntos que envíe a insumos+RFC entran al buzón.")
    except (buzon.ErrorBuzon, ValueError) as e:
        messages.error(request, f"{getattr(e, 'codigo', 'BUZ-REMITENTE')} · {getattr(e, 'mensaje', str(e))}")
    return redirect("libro:buzon", rfc=rfc, periodo=periodo)


@requiere("mantener_buzon")
@require_POST
def responsable(request, rfc, periodo):
    P = request.POST
    try:
        desde = date.fromisoformat(P.get("desde") or reloj.hoy().isoformat())
        p = parametros.definir("buzon.responsable", P.get("usuario"), P.get("fuente"), desde)
        messages.success(request, f"Responsable del buzón: {p.valor} desde el {p.vigente_desde:%d/%m/%Y}. El correo y la carpeta corren con su usuario.")
    except ValueError:
        messages.error(request, "PAR-3 · Indica desde qué fecha (AAAA-MM-DD).")
    except ErrorCatalogo as e:
        messages.error(request, f"{e.codigo} · {e.mensaje}")
    return redirect("libro:buzon", rfc=rfc, periodo=periodo)


# ═══════════════════════════════════════════════════════════════════════ Lectura (AG-11)
def _campos(datos):
    escalares = [(k, v) for k, v in datos.items() if not isinstance(v, (list, dict))]
    listas = [(k, json.dumps(v, ensure_ascii=False, indent=1)) for k, v in datos.items() if isinstance(v, list)]
    return escalares, listas


@requiere("ver")
def lectura(request, rfc, periodo, insumo_id):
    insumo = Insumo.objects.select_related("fuente").filter(pk=insumo_id).first()
    if insumo is None:
        raise Http404
    filas = []
    for l in lector.lecturas(insumo):
        escalares, listas = _campos(l.datos_confirmados or l.datos or {})
        filas.append(dict(l=l, huella=lector.huella_de(l), escalares=escalares, listas=listas))
    return render(request, "libro/buzon_lectura.html", _base(request, insumo=insumo, filas=filas,
                                                             puede_buzon=puede(request.contexto.rol, "usar_buzon"), **MENU))


@requiere("usar_buzon")
@require_POST
def lectura_decidir(request, rfc, periodo, insumo_id, lectura_id):
    P = request.POST
    l = LecturaDocumento.objects.filter(pk=lectura_id, insumo_id=insumo_id).first()
    if l is None:
        raise Http404
    datos = None
    if P.get("accion") == "corregir":
        datos = {k[6:]: v for k, v in P.items() if k.startswith("campo_")}
        try:
            for k, v in P.items():
                if k.startswith("lista_"):
                    datos[k[6:]] = json.loads(v or "[]")
                    if not isinstance(datos[k[6:]], list) or not all(isinstance(x, dict) for x in datos[k[6:]]):
                        raise ValueError(k)                # una lista de renglones, no otra cosa (era un 500)
        except ValueError:
            messages.error(request, "LEC-CUADRE · Una lista corregida no es JSON válido.")
            return redirect("libro:buzon_lectura", rfc=rfc, periodo=periodo, insumo_id=insumo_id)
    try:
        r = lector.decidir(l.id, P.get("accion"), P.get("huella", ""), datos, P.get("motivo", ""))
        messages.success(request, f"Lectura {r.id} {r.estado}. " + ("El documento sigue a su destino con los datos confirmados."
                                                                    if r.estado != "descartada" else "El documento se captura a mano."))
    except lector.ErrorLectura as e:
        messages.error(request, f"{e.codigo} · {e.mensaje}")
    return redirect("libro:buzon_lectura", rfc=rfc, periodo=periodo, insumo_id=insumo_id)


# ═══════════════════════════════════════════════════════════════════════ Borradores
@requiere("ver")
def borradores_vista(request, rfc, periodo):
    lista = borradores.lista(periodo)
    for b in lista:
        b.huella_actual = borradores.huella(b.asunto, b.cuerpo)
    return render(request, "libro/borradores.html", _base(request, borradores=lista, estados=borradores.ESTADOS, tipos=borradores.TIPOS,
                                                          puede_redactar=puede(request.contexto.rol, "redactar_borrador"),
                                                          correo_saliente=capacidades.encendida("correo_saliente"), m_bor="on"))


@requiere("redactar_borrador")
@require_POST
def borrador_accion(request, rfc, periodo):
    P, que = request.POST, request.POST.get("accion", "")
    try:
        if que == "preparar":
            n = borradores.preparar_pendientes()
            messages.success(request, f"{n} borrador(es) nuevo(s). Nada se envió: cada mensaje lo revisa y lo envía una persona.")
        else:
            ident = str(P.get("borrador") or "")
            b = BorradorMensaje.objects.filter(pk=int(ident)).first() if ident.isdigit() else None
            if b is None:
                raise Http404
            if que == "editar":
                borradores.editar(b.id, P.get("asunto"), P.get("cuerpo"), P.get("destinatario", ""))
                messages.success(request, "Borrador guardado.")
            elif que == "enviado":
                borradores.marcar_enviado(b.id, P.get("medio", "copiado"), P.get("huella", ""))
                messages.success(request, "Marcado como enviado, con la huella del texto final.")
            elif que == "descartar":
                borradores.descartar(b.id, P.get("motivo", ""))
                messages.success(request, "Borrador descartado.")
            elif que == "enviar":
                _enviar(request, b)
            else:
                messages.error(request, "Acción desconocida.")
    except borradores.ErrorBorrador as e:
        messages.error(request, f"{e.codigo} · {e.mensaje}")
    except capacidades.ErrorCapacidad as e:
        messages.error(request, f"{e.codigo} · {e.mensaje}")
    return redirect("libro:borradores", rfc=rfc, periodo=periodo)


def _enviar(request, b):
    """«Enviar»: sólo con `correo_saliente` encendida y sólo por el POST de una persona. El texto que sale es el que la persona
    vio (huella); se marca como enviado sólo si el servidor de correo lo aceptó."""
    capacidades.exigir("correo_saliente")
    from django.conf import settings
    from django.core.mail import EmailMessage
    if borradores.huella(b.asunto, b.cuerpo) != request.POST.get("huella", ""):
        raise borradores.ErrorBorrador("BOR-HUELLA", "El mensaje cambió desde que lo abriste: revísalo de nuevo.")
    destino = [d.strip() for d in str(b.destinatario or "").replace(";", ",").split(",") if "@" in d]
    if not destino:
        raise borradores.ErrorBorrador("BOR-DATOS", "Indica el correo del destinatario antes de enviar.")
    try:
        EmailMessage(b.asunto, b.cuerpo, settings.DEFAULT_FROM_EMAIL, destino[:5]).send(fail_silently=False)
    except OSError as e:
        raise borradores.ErrorBorrador("BOR-SMTP", f"El servidor de correo no aceptó el mensaje ({type(e).__name__}); no se marcó como enviado.")
    borradores.marcar_enviado(b.id, "smtp", request.POST.get("huella", ""))
    messages.success(request, f"Enviado a {', '.join(destino[:5])} y marcado como enviado.")
