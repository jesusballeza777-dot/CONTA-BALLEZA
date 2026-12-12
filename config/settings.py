"""Ajustes del sistema contable del despacho (F00)."""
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
