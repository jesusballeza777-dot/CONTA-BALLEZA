"""Ajustes de CONT CAPITAL, el sistema contable del despacho (F00)."""
import json
import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
_CLAVE_DE_DESARROLLO = "solo-para-desarrollo-cambiar-en-produccion"
SECRET_KEY = os.environ.get("DJANGO_SECRET_KEY", _CLAVE_DE_DESARROLLO)
DEBUG = os.environ.get("DJANGO_DEBUG", "1") == "1"
ALLOWED_HOSTS = ["127.0.0.1", "localhost", "testserver"] + [h.strip() for h in os.environ.get("DJANGO_ALLOWED_HOSTS", "").split(",") if h.strip()]
if not DEBUG:
    # Fuera del modo de desarrollo no se arranca con valores de ejemplo: la llave firma sesiones y mensajes.
    from django.core.exceptions import ImproperlyConfigured
    if SECRET_KEY == _CLAVE_DE_DESARROLLO or len(SECRET_KEY) < 50:
        raise ImproperlyConfigured("Con DJANGO_DEBUG=0 define DJANGO_SECRET_KEY con una llave propia de 50 caracteres o más.")
    if os.environ.get("DB_PASSWORD", "despacho") == "despacho":
        raise ImproperlyConfigured("Con DJANGO_DEBUG=0 define DB_PASSWORD: la contraseña de ejemplo no se usa con datos reales.")
    SESSION_COOKIE_SECURE = CSRF_COOKIE_SECURE = os.environ.get("DJANGO_HTTP_SIN_TLS", "0") != "1"
    SECURE_CONTENT_TYPE_NOSNIFF = True
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"
# Cargas: cada archivo se revisa contra MAX_BYTES antes de leerlo; por petición, a lo más 20 archivos.
DATA_UPLOAD_MAX_NUMBER_FILES = 20
FILE_UPLOAD_MAX_MEMORY_SIZE = 5 * 1024 * 1024

INSTALLED_APPS = [
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "procrastinate.contrib.django",          # F13.1 · cola de tareas; sus tablas viven en el esquema común
    "despacho",
    "libro",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    # Debe ir después de sesión y autenticación: fija esquema y rol de la empresa de la ruta.
    "despacho.middleware.EmpresaMiddleware",
]

ROOT_URLCONF = "config.urls"
TEMPLATES = [{
    "BACKEND": "django.template.backends.django.DjangoTemplates",
    "DIRS": [],
    "APP_DIRS": True,
    "OPTIONS": {"context_processors": [
        "django.template.context_processors.request",
        "django.contrib.auth.context_processors.auth",
        "django.contrib.messages.context_processors.messages",
    ]},
}]
WSGI_APPLICATION = "config.wsgi.application"

DATABASES = {"default": {
    "ENGINE": "django.db.backends.postgresql",
    "NAME": os.environ.get("DB_NAME", "despacho"),
    "USER": os.environ.get("DB_USER", "despacho"),
    "PASSWORD": os.environ.get("DB_PASSWORD", "despacho"),
    "HOST": os.environ.get("DB_HOST", "localhost"),
    "PORT": os.environ.get("DB_PORT", "5432"),
    "ATOMIC_REQUESTS": False,
    "CONN_MAX_AGE": 0,
}}

CACHES = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}
LANGUAGE_CODE = "es-mx"
TIME_ZONE = "America/Monterrey"
USE_I18N = True
USE_TZ = True
STATIC_URL = "static/"
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
LOGIN_URL = "/entrar/"
LOGIN_REDIRECT_URL = "/"
# En sesión, no en cookie: un resumen de lote largo no se pierde por el tope de 4 KB de la cookie.
MESSAGE_STORAGE = "django.contrib.messages.storage.session.SessionStorage"

# Originales inmutables (XML, PDF, CSV) por empresa, direccionados por su huella.
ORIGINALES_DIR = Path(os.environ.get("ORIGINALES_DIR", BASE_DIR / "almacen" / "originales"))
RESPALDOS_DIR = Path(os.environ.get("RESPALDOS_DIR", BASE_DIR / "almacen" / "respaldos"))
# Migraciones SQL del esquema de cada empresa.
EMPRESA_SQL_DIR = BASE_DIR / "despacho" / "sql" / "empresa"

# F02 · Fecha operativa fija para demostraciones (AAAA-MM-DD). Vacía = hoy.
FECHA_OPERATIVA = os.environ.get("DESPACHO_HOY") or None

# F08 · IA (M30). Todo funciona con IA_PROVEEDOR = "ninguno" (regla 8 · RQ-39). Además existe el interruptor global del
# despacho (lo mueve el socio). Las credenciales del proveedor salen del entorno: nunca del código ni de la base.
IA_PROVEEDOR = os.environ.get("DESPACHO_IA_PROVEEDOR", "ninguno")        # ninguno | simulado | anthropic
IA_MODELO = os.environ.get("DESPACHO_IA_MODELO", "claude-opus-5-5")
IA_ESFUERZO = os.environ.get("DESPACHO_IA_ESFUERZO", "medium")           # low | medium | high | xhigh | max
IA_FALLBACKS = os.environ.get("DESPACHO_IA_FALLBACKS", "1") == "1"       # respaldo del servidor si el modelo declina
IA_TIEMPO_MAXIMO = int(os.environ.get("DESPACHO_IA_TIEMPO_MAXIMO", "120"))  # segundos que se espera una respuesta del modelo
IA_REINTENTOS = int(os.environ.get("DESPACHO_IA_REINTENTOS", "0"))        # reintentos del SDK (el orquestador ya hace dos intentos)
IA_MAX_CASOS = int(os.environ.get("DESPACHO_IA_MAX_CASOS", "200"))        # consultas al modelo por agente y corrida


# F13.1 · Cola de tareas (N-01). «inmediata» corre la tarea en el acto (pruebas, demostraciones, Windows sin trabajador);
# «procrastinate» la deja en la cola y la corre el trabajador (`make worker`). Quien encola no cambia con el modo.
DESPACHO_COLA = os.environ.get("DESPACHO_COLA", "inmediata")
PROCRASTINATE_AUTODISCOVER_MODULE_NAME = ""
PROCRASTINATE_IMPORT_PATHS = ["despacho.cola_tareas"]
DESPACHO_ZONA = "America/Monterrey"

# F13.4 · Modelo por agente (JSON: {"AG-11": "claude-haiku-5-5"}); sin entrada, IA_MODELO. Los precios viven en `parametro`.
try:
    IA_MODELO_POR_AGENTE = json.loads(os.environ.get("DESPACHO_IA_MODELO_POR_AGENTE", "") or "{}")
except ValueError:
    IA_MODELO_POR_AGENTE = {}

# F13.2 · Buzón por correo (IMAP). Sólo corre con la capacidad «buzon_correo» encendida por el socio.
DESPACHO_BUZON_IMAP_HOST = os.environ.get("DESPACHO_BUZON_IMAP_HOST", "")
DESPACHO_BUZON_IMAP_PUERTO = int(os.environ.get("DESPACHO_BUZON_IMAP_PUERTO", "993") or 993)
DESPACHO_BUZON_IMAP_USUARIO = os.environ.get("DESPACHO_BUZON_IMAP_USUARIO", "")
DESPACHO_BUZON_IMAP_CLAVE = os.environ.get("DESPACHO_BUZON_IMAP_CLAVE", "")
DESPACHO_BUZON_IMAP_CARPETA = os.environ.get("DESPACHO_BUZON_IMAP_CARPETA", "INBOX")
DESPACHO_BUZON_DIRECCION = os.environ.get("DESPACHO_BUZON_DIRECCION", "insumos@despacho.invalid")
# Exigir `dmarc=pass` del servidor de correo del despacho para aceptar un remitente (D-15: apagado mientras no se decida).
DESPACHO_BUZON_EXIGE_DMARC = os.environ.get("DESPACHO_BUZON_EXIGE_DMARC", "") in ("1", "si", "true")

# F13.7 · Correo saliente del despacho (sólo el botón «Enviar» de una persona, con la capacidad «correo_saliente»).
EMAIL_BACKEND = os.environ.get("DESPACHO_EMAIL_BACKEND", "django.core.mail.backends.smtp.EmailBackend")
EMAIL_HOST = os.environ.get("DESPACHO_EMAIL_HOST", "localhost")
EMAIL_PORT = int(os.environ.get("DESPACHO_EMAIL_PUERTO", "25") or 25)
EMAIL_HOST_USER = os.environ.get("DESPACHO_EMAIL_USUARIO", "")
EMAIL_HOST_PASSWORD = os.environ.get("DESPACHO_EMAIL_CLAVE", "")
EMAIL_USE_TLS = os.environ.get("DESPACHO_EMAIL_TLS", "0") == "1"
DEFAULT_FROM_EMAIL = os.environ.get("DESPACHO_EMAIL_REMITENTE", "despacho@despacho.invalid")
