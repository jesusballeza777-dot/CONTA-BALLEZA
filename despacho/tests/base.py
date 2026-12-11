"""Escenario común de pruebas F00: dos empresas sintéticas y usuarios por función."""
import tempfile
from datetime import date

from django.contrib.auth import get_user_model
from django.test import Client, override_settings

from despacho.contexto import contexto_empresa
from despacho.models import PerfilUsuario
from despacho.servicios import confirmar_perfil, crear_empresa

SNO, MIC, PER = "SNO2001019X1", "MIC180522AB3", "2026-12"
TMP = tempfile.mkdtemp(prefix="despacho_pruebas_")
ajustes = override_settings(ORIGINALES_DIR=f"{TMP}/originales", RESPALDOS_DIR=f"{TMP}/respaldos")


def usuario(nombre, socio=False):
    u = get_user_model().objects.create_user(nombre, password="x")
    PerfilUsuario.objects.create(usuario=u, es_socio=socio)
    return u


def escenario(obj, confirmar=True):
    obj.socio = usuario("socio", True)
    obj.contador = usuario("contador")
    obj.aux_a = usuario("aux_a")
    obj.aux_b = usuario("aux_b")
    obj.fiscal = usuario("fiscal")
    obj.a = crear_empresa(rfc=SNO, razon_social="Servicios Norte", regimen="601", vigente_desde=date(2026, 1, 1),
                          creada_por=obj.socio, contador=obj.contador, auxiliares=[obj.aux_a], fiscalista=obj.fiscal)
    obj.b = crear_empresa(rfc=MIC, razon_social="Mantenimiento Industrial Cumbres", regimen="601", vigente_desde=date(2025, 1, 1),
                          creada_por=obj.socio, contador=obj.contador, auxiliares=[obj.aux_b])
    if confirmar:
        confirmar_perfil(obj.a, obj.contador)
        confirmar_perfil(obj.b, obj.contador)


def subir(empresa, usuario_, nombre, contenido):
    from libro.originales import guardar_original
    with contexto_empresa(empresa, usuario_, "auxiliar"):
        return guardar_original(nombre, contenido)


def cliente(u):
    c = Client()
    c.force_login(u)
    return c
