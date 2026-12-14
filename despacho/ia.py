"""F08 · Interruptor global de IA y proveedor del modelo de lenguaje (M30 · DEC-21 · RQ-39).

Dos llaves, y hacen falta las dos: el ajuste `IA_PROVEEDOR` del despliegue (por omisión «ninguno») y el interruptor del
despacho, que mueve el socio y queda en la bitácora. Con cualquiera apagada no corre ningún agente y el sistema hace todo
lo demás igual (regla 8).

El proveedor sólo convierte un prompt y unos datos en un texto JSON: no tiene herramientas, no lee la base y no escribe.
Lo que devuelve lo verifica `libro.agentes` antes de mostrarse (RQ-26).
"""
import json
from contextlib import contextmanager
from contextvars import ContextVar

from django.conf import settings

from .bitacora import registrar_despacho
from .models import InterruptorIA

_forzado = ContextVar("proveedor_ia_forzado", default=None)
SIN_PROVEEDOR = "ninguno"
PROVEEDORES = ("simulado", "anthropic")


class ErrorIA(ValueError):
    def __init__(self, codigo, mensaje):
        self.codigo, self.mensaje = codigo, mensaje
        super().__init__(f"{codigo} · {mensaje}")


class ErrorProveedor(RuntimeError):
    """El modelo no respondió o respondió algo inservible. El orquestador reintenta una vez y luego publica la versión
    determinista (§13.2 · Continuidad)."""


# ══════════════════════════════════════════════════════════════════════════════ Interruptor global
def interruptor():
    """El último renglón del interruptor, o None si nunca se ha movido (= apagada)."""
    return InterruptorIA.objects.order_by("-id").first()


def nombre_proveedor():
    p = _forzado.get()
    return getattr(p, "nombre", None) or str(getattr(settings, "IA_PROVEEDOR", SIN_PROVEEDOR) or SIN_PROVEEDOR)


def encendida():
    """¿Puede correr algún agente? Sólo con el interruptor del despacho encendido y un proveedor configurado."""
    i = interruptor()
    return bool(i is not None and i.encendida) and (_forzado.get() is not None or nombre_proveedor() in PROVEEDORES)


def estado():
    """Lo que las pantallas dicen de la IA. Un proveedor mal configurado no tira ninguna pantalla: se dice cuál es el problema
    y la IA cuenta como apagada (el socio debe poder entrar a apagar el interruptor)."""
    i = interruptor()
    modelo, error = "", ""
    if nombre_proveedor() != SIN_PROVEEDOR:
        try:
            modelo = getattr(proveedor(), "modelo", "") or ""
        except Exception as e:
            error = " ".join(str(getattr(e, "mensaje", "") or e).split())[:200] or type(e).__name__
    return dict(encendida=encendida() and not error, interruptor=bool(i and i.encendida), proveedor=nombre_proveedor(), modelo=modelo,
                error=error, motivo=i.motivo if i else "Nunca se ha encendido", por=i.por if i else "", en=i.en if i else None)


def _mover(usuario, encender, motivo):
    motivo = " ".join(str(motivo or "").split())
    if not getattr(getattr(usuario, "perfil", None), "es_socio", False):
        registrar_despacho("PERMISO_DENEGADO", {"permiso": "interruptor_ia"}, usuario=getattr(usuario, "username", "sistema"))
        raise ErrorIA("IA-PERMISO", "El interruptor global de IA lo mueve el socio.")
    if len(motivo) < 5:
        raise ErrorIA("IA-MOTIVO", "Indica el motivo: queda en la bitácora del despacho.")
    actual = interruptor()
    if actual is not None and actual.encendida == encender:
        return actual                                        # ya estaba así: 0 efectos
    if actual is None and not encender:
        return None
    i = InterruptorIA.objects.create(encendida=encender, motivo=motivo, por=usuario.username)
    registrar_despacho("IA_ENCENDIDA" if encender else "IA_APAGADA", {"motivo": motivo, "proveedor": nombre_proveedor()},
                       usuario=usuario.username, rol="socio")
    return i


def encender(usuario, motivo):
    return _mover(usuario, True, motivo)


def apagar(usuario, motivo):
    return _mover(usuario, False, motivo)


# ══════════════════════════════════════════════════════════════════════════════ Proveedor del modelo
class ProveedorAnthropic:
    """Claude por la API de Anthropic. Dependencia opcional (`pip install anthropic`); las credenciales salen del entorno.

    Una sola petición por caso, sin herramientas: el modelo recibe el prompt del agente y un JSON con los datos mínimos de
    la tarea, y responde un JSON con el esquema pedido (salida estructurada). Si declina o se corta, es un fallo del
    proveedor y el orquestador publica la versión determinista.

    F13.4 · Adjuntos (PDF o imagen, en base64) van como bloques de documento o de imagen ANTES del JSON de datos, en el
    mensaje del usuario: son dato, nunca parte del prompt del sistema. El prompt del sistema es estable por agente y se pide
    en caché. Devuelve también el uso (tokens de entrada, salida y caché) para estimar el costo con los precios del parámetro.
    """
    nombre = "anthropic"
    costo_cero = False

    def __init__(self, modelo=None):
        import anthropic                                     # se importa aquí: el sistema corre sin el paquete instalado
        self._sdk = anthropic
        # Un caso no espera más que esto: sin tope, el SDK espera diez minutos y reintenta dos veces por llamada.
        self.cliente = anthropic.Anthropic(timeout=float(settings.IA_TIEMPO_MAXIMO), max_retries=int(settings.IA_REINTENTOS))
        self.modelo = modelo or settings.IA_MODELO

    @staticmethod
    def bloque(adjunto):
        """{'clase': 'pdf'|'imagen', 'media_type': ..., 'datos': base64} → bloque de contenido del mensaje del usuario."""
        clase, media, datos = adjunto.get("clase"), adjunto.get("media_type"), adjunto.get("datos")
        if clase == "pdf" and media == "application/pdf":
            return {"type": "document", "source": {"type": "base64", "media_type": media, "data": datos}}
        if clase == "imagen" and media in ("image/jpeg", "image/png", "image/gif", "image/webp"):
            return {"type": "image", "source": {"type": "base64", "media_type": media, "data": datos}}
        raise ErrorProveedor(f"adjunto no admitido: {str(clase)[:20]} {str(media)[:40]}")

    def completar(self, sistema, datos, esquema, adjuntos=()):
        sdk = self._sdk
        contenido = [self.bloque(a) for a in adjuntos]
        contenido.append({"type": "text", "text": json.dumps(datos, ensure_ascii=False, sort_keys=True)})
        parametros = dict(model=self.modelo, max_tokens=16000,
                          system=[{"type": "text", "text": sistema, "cache_control": {"type": "ephemeral"}}],
                          messages=[{"role": "user", "content": contenido}],
                          output_config={"effort": settings.IA_ESFUERZO, "format": {"type": "json_schema", "schema": esquema}})
        try:
            if settings.IA_FALLBACKS:
                r = self.cliente.beta.messages.create(betas=["server-side-fallback-2026-07-01"], fallbacks="default", **parametros)
            else:
                r = self.cliente.messages.create(**parametros)
        except sdk.RateLimitError as e:
            raise ErrorProveedor(f"límite de peticiones del proveedor: {e}") from e
        except sdk.APIStatusError as e:
            raise ErrorProveedor(f"el proveedor respondió {e.status_code}") from e
        except sdk.APIConnectionError as e:
            raise ErrorProveedor("sin conexión con el proveedor") from e
        if r.stop_reason == "refusal":
            raise ErrorProveedor("el modelo declinó la petición")
        if r.stop_reason == "max_tokens":
            raise ErrorProveedor("la respuesta quedó incompleta")
        texto = next((b.text for b in r.content if b.type == "text"), "")
        u = r.usage
        uso = dict(entrada=int(getattr(u, "input_tokens", 0) or 0), salida=int(getattr(u, "output_tokens", 0) or 0),
                   cache=int(getattr(u, "cache_read_input_tokens", 0) or 0) + int(getattr(u, "cache_creation_input_tokens", 0) or 0))
        return texto, r.model, uso


def modelo_para(agente):
    """F13.4 · El modelo de un agente: `IA_MODELO_POR_AGENTE` (JSON del entorno) o, sin entrada, `IA_MODELO`."""
    por_agente = getattr(settings, "IA_MODELO_POR_AGENTE", None) or {}
    return str(por_agente.get(agente) or settings.IA_MODELO)


def proveedor(agente=None):
    """El proveedor configurado, o None. Las pruebas y la demostración fuerzan uno con `usar()`.

    Con `agente`, el proveedor real usa el modelo que le toca a ese agente (`modelo_para`)."""
    p = _forzado.get()
    if p is not None:
        return p
    nombre = nombre_proveedor()
    if nombre == SIN_PROVEEDOR:
        return None
    if nombre == "simulado":
        from libro.agentes_simulado import ProveedorSimulado
        return ProveedorSimulado()
    if nombre == "anthropic":
        try:
            return ProveedorAnthropic(modelo_para(agente) if agente else None)
        except ImportError as e:
            raise ErrorProveedor("falta el paquete «anthropic» (pip install anthropic)") from e
    raise ErrorIA("IA-PROVEEDOR", f"Proveedor de IA desconocido: «{nombre}» (ninguno, simulado o anthropic).")


@contextmanager
def usar(p):
    """Fuerza un proveedor dentro del bloque (pruebas, demostración, evaluación con otro modelo)."""
    token = _forzado.set(p)
    try:
        yield p
    finally:
        _forzado.reset(token)
