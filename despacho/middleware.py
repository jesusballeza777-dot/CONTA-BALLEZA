"""F00.1 · La empresa sale de la ruta /e/<RFC>/<AAAA-MM>/ y nunca de un valor guardado en el navegador (RQ-25)."""
import re

from django.contrib.auth.views import redirect_to_login
from django.shortcuts import render

from .bitacora import registrar_despacho
from .contexto import contexto_empresa
from .esquemas import esquema_al_dia, normalizar_rfc
from .models import Empresa
from .permisos import entrada_permitida, rol_vigente

PATRON = re.compile(r"^/e/(?P<rfc>[^/]+)/(?:(?P<periodo>\d{4}-\d{2})/)?")


def no_existe(request):
    # Misma respuesta para «no existe» y «no tienes permiso»: no se revela que la empresa existe.
    return render(request, "despacho/no_existe.html", status=404)


class EmpresaMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        m = PATRON.match(request.path_info)
        if not m:
            return self.get_response(request)
        if not request.user.is_authenticated:
            return redirect_to_login(request.get_full_path())

        rfc = normalizar_rfc(m["rfc"])
        empresa = Empresa.objects.filter(rfc=rfc).first()
        rol = rol_vigente(request.user, empresa)
        if empresa is None or rol is None or not entrada_permitida(empresa, rol):
            registrar_despacho("ACCESO_DENEGADO", {"rfc_solicitado": rfc, "ruta": request.path},
                               usuario=request.user.username)
            return no_existe(request)
        if not esquema_al_dia(empresa):
            return render(request, "despacho/mantenimiento.html", {"empresa": empresa}, status=503)

        with contexto_empresa(empresa, request.user, rol, m["periodo"]) as ctx:
            request.contexto = ctx
            if m["periodo"]:
                from libro.models import Periodo
                if not Periodo.objects.filter(anio_mes=m["periodo"]).exists():
                    return no_existe(request)
            respuesta = self.get_response(request)
            if getattr(respuesta, "streaming", False):
                raise RuntimeError("Las respuestas de empresa deben generarse completas dentro del contexto.")
            if hasattr(respuesta, "render") and not getattr(respuesta, "is_rendered", True):
                respuesta.render()
        return respuesta
