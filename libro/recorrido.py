"""F05.3 · Medición del recorrido «de la cifra al soporte» (A22 · A40 · criterio de cierre de F05).

La meta —llegar de una cifra de la balanza a su XML o a su renglón bancario en 4 clics y 60 segundos— es una meta
POR MEDIR con una persona real, no un supuesto. Este módulo sólo cuenta: quién midió, de dónde partió, cuántas
pantallas abrió y cuánto tardó. No decide nada y no toca el diario.

    iniciar(origen)   la persona pulsa «Medir recorrido» en la pantalla de la que parte
    paso(...)         cada pantalla que abre después cuenta un clic (lo llama el middleware, una vez por página)
    llegar(...)       la pantalla del XML o del renglón bancario termina la medición

Las metas son parámetros con fuente y vigencia (`recorrido.meta_clics`, `recorrido.meta_segundos`), no constantes.
"""
from decimal import Decimal

from django.utils import timezone

from despacho.bitacora import registrar, transaccion_empresa
from despacho.contexto import actual
from despacho.reloj import hoy

from . import parametros
from .models import MedicionRecorrido

DESTINOS = {"xml": "XML del comprobante", "banco": "renglón bancario"}
MAX_PASOS = 200
CADUCA_MIN = 15          # una medición abierta más de esto ya no mide el recorrido: se abandona sola y no cuenta para la meta


def metas(fecha=None):
    """(clics, segundos) vigentes; None donde el parámetro no está definido («lo que falta se ve»)."""
    fecha = fecha or hoy()
    return parametros.entero("recorrido.meta_clics", fecha), parametros.entero("recorrido.meta_segundos", fecha)


def en_curso(usuario=None):
    return MedicionRecorrido.objects.filter(usuario=usuario or actual().nombre_usuario, estado="en_curso").first()


@transaccion_empresa
def iniciar(origen):
    """Empieza a medir desde `origen` (la ruta de la pantalla). La medición que la persona tuviera abierta se abandona."""
    ctx = actual()
    origen = str(origen or "")[:300]
    abandonar()
    m = MedicionRecorrido.objects.create(usuario=ctx.nombre_usuario, rol=ctx.rol, origen=origen, inicio_en=timezone.now())
    registrar("RECORRIDO_INICIADO", {"medicion": m.id, "origen": origen})
    return m


@transaccion_empresa
def abandonar():
    ahora = timezone.now()
    n = MedicionRecorrido.objects.filter(usuario=actual().nombre_usuario, estado="en_curso").update(estado="abandonada", fin_en=ahora)
    return bool(n)


def llegar(request, destino):
    """La vista del soporte avisa que esta página ES el destino; la medición se cierra al contarla (ver `paso`)."""
    request.recorrido_destino = destino


def paso(request, respuesta):
    """Cuenta la página que se acaba de servir, si la persona está midiendo. Devuelve la medición o None.

    Sólo cuentan las páginas completas pedidas por la persona: GET con respuesta 200, sin las consultas parciales de
    htmx. La pantalla de la que se parte no cuenta al recargarse recién iniciada la medición.
    """
    if request.method != "GET" or respuesta.status_code != 200 or request.headers.get("HX-Request"):
        return None
    if en_curso() is None:
        return None
    return _contar(request.get_full_path(), getattr(request, "recorrido_destino", None))


@transaccion_empresa
def _contar(ruta, destino):
    m = MedicionRecorrido.objects.select_for_update().filter(usuario=actual().nombre_usuario, estado="en_curso").first()
    if m is None:
        return None
    if m.clics == 0 and ruta == m.origen and destino is None:
        return m                                           # el punto de partida, no un clic
    ahora = timezone.now()
    if (ahora - m.inicio_en).total_seconds() > CADUCA_MIN * 60:
        # Quien pulsó «Medir» y siguió trabajando no está midiendo: el siguiente XML que abra días después no es el fin
        # de aquel recorrido. La medición se abandona (queda registrada como abandonada) y no entra a la meta.
        MedicionRecorrido.objects.filter(pk=m.pk).update(estado="abandonada", fin_en=ahora)
        registrar("RECORRIDO_CADUCADO", {"medicion": m.id, "minutos": CADUCA_MIN, "clics": m.clics})
        return None
    pasos = list(m.pasos or [])
    if len(pasos) < MAX_PASOS:
        pasos.append({"ruta": ruta[:300], "s": f"{(ahora - m.inicio_en).total_seconds():.1f}"})
    cambios = dict(clics=m.clics + 1, pasos=pasos)
    if destino in DESTINOS:
        segundos = Decimal(f"{(ahora - m.inicio_en).total_seconds():.1f}")
        cambios.update(estado="terminada", destino=destino, fin_en=ahora, segundos=segundos)
    MedicionRecorrido.objects.filter(pk=m.pk).update(**cambios)
    m = MedicionRecorrido.objects.get(pk=m.pk)
    if m.estado == "terminada":
        registrar("RECORRIDO_MEDIDO", {"medicion": m.id, "origen": m.origen, "destino": m.destino, "clics": m.clics,
                                      "segundos": str(m.segundos)})
    return m


def recientes(limite=10):
    """Mediciones terminadas, con su veredicto contra las metas vigentes el día en que se midieron."""
    out = []
    for m in MedicionRecorrido.objects.filter(estado="terminada")[:limite]:
        meta_c, meta_s = metas(timezone.localtime(m.inicio_en).date())
        m.meta_clics, m.meta_segundos = meta_c, meta_s
        m.en_clics = meta_c is not None and m.clics <= meta_c
        m.en_tiempo = meta_s is not None and m.segundos <= meta_s
        m.cumple = m.en_clics and m.en_tiempo
        m.destino_nombre = DESTINOS.get(m.destino, m.destino)
        out.append(m)
    return out


def resumen():
    """Lo que se puede afirmar hoy de la meta: cuántas mediciones reales hay y cuántas la cumplen. Sin mediciones, se dice."""
    ms = recientes(200)
    meta_c, meta_s = metas()
    return dict(mediciones=len(ms), cumplen=sum(1 for m in ms if m.cumple), meta_clics=meta_c, meta_segundos=meta_s,
                personas=sorted({m.usuario for m in ms}))
