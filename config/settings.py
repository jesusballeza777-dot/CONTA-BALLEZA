"""Ajustes del sistema contable del despacho (F00)."""
import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
SECRET_KEY = os.environ.get("DJANGO_SECRET_KEY", "solo-para-desarrollo-cambiar-en-produccion")
DEBUG = os.environ.get("DJANGO_DEBUG", "1") == "1"
ALLOWED_HOSTS = ["127.0.0.1", "localhost", "testserver"]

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
MESSAGE_STORAGE = "django.contrib.messages.storage.cookie.CookieStorage"

# Originales inmutables (XML, PDF, CSV) por empresa, direccionados por su huella.
ORIGINALES_DIR = Path(os.environ.get("ORIGINALES_DIR", BASE_DIR / "almacen" / "originales"))
RESPALDOS_DIR = Path(os.environ.get("RESPALDOS_DIR", BASE_DIR / "almacen" / "respaldos"))
# Migraciones SQL del esquema de cada empresa.
EMPRESA_SQL_DIR = BASE_DIR / "despacho" / "sql" / "empresa"

# F02 · Fecha operativa fija para demostraciones (AAAA-MM-DD). Vacía = hoy.
FECHA_OPERATIVA = os.environ.get("DESPACHO_HOY") or None
