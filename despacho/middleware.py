"""F00.1 · La empresa sale de la ruta /e/<RFC>/<AAAA-MM>/ y nunca de un valor guardado en el navegador (RQ-25)."""
import re

from django.contrib.auth.views import redirect_to_login
from django.http import HttpResponseBadRequest
from django.shortcuts import render

from .bitacora import registrar_despacho
from .contexto import contexto_empresa
from .esquemas import esquema_al_dia, normalizar_rfc
from .models import Empresa
from .permisos import entrada_permitida, rol_vigente

PATRON = re.compile(r"^/e/(?P<rfc>[^/]+)/(?:(?P<segundo>[^/]+)/)?")
PERIODO = re.compile(r"\d{4}-(0[1-9]|1[0-2])\Z")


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
        # Un carácter NUL en un parámetro no es un dato: PostgreSQL lo rechaza en texto y la pantalla daría un error 500.
        if "%00" in request.META.get("QUERY_STRING", "") or (request.method == "POST" and any(
                "\x00" in v for k in request.POST for v in request.POST.getlist(k))):
            return HttpResponseBadRequest("La solicitud trae caracteres de control que no son datos. Vuelve a intentarlo desde la pantalla.",
                                          content_type="text/plain; charset=utf-8")

        rfc = normalizar_rfc(m["rfc"])
        empresa = Empresa.objects.filter(rfc=rfc).first()
        rol = rol_vigente(request.user, empresa)
        if empresa is None or rol is None or not entrada_permitida(empresa, rol):
            registrar_despacho("ACCESO_DENEGADO", {"rfc_solicitado": rfc, "ruta": request.path},
                               usuario=request.user.username)
            return no_existe(request)
        if not esquema_al_dia(empresa):
            return render(request, "despacho/mantenimiento.html", {"empresa": empresa}, status=503)

        periodo = m["segundo"]
        if periodo is not None and not PERIODO.match(periodo):
            return no_existe(request)                      # /e/<RFC>/<algo>/…: sólo existe con un periodo AAAA-MM
        with contexto_empresa(empresa, request.user, rol, periodo) as ctx:
            request.contexto = ctx
            if periodo:
                from libro.models import Periodo
                if not Periodo.objects.filter(anio_mes=periodo).exists():
                    return no_existe(request)
            respuesta = self.get_response(request)
            if getattr(respuesta, "streaming", False):
                raise RuntimeError("Las respuestas de empresa deben generarse completas dentro del contexto.")
            if hasattr(respuesta, "render") and not getattr(respuesta, "is_rendered", True):
                respuesta.render()
            if periodo:
                from libro import recorrido
                recorrido.paso(request, respuesta)         # F05.3 · sólo cuenta si la persona pidió medir su recorrido
        return respuesta

    def process_exception(self, request, exception):
        """DEC-03 · Un archivo de e.firma o CSD que llega por cualquier pantalla de carga no se guarda (`OriginalProhibido`): la
        persona ve el rechazo con su código y vuelve a la pantalla de donde vino, en lugar de un error 500."""
        from libro.originales import OriginalProhibido
        if not isinstance(exception, OriginalProhibido) or getattr(request, "contexto", None) is None:
            return None
        from django.contrib import messages
        from django.shortcuts import redirect
        from django.utils.http import url_has_allowed_host_and_scheme
        tras = getattr(exception, "tras_rollback", None)
        if tras:                                   # la vista lo llamó dentro de una transacción sin `transaccion_empresa`
            exception.tras_rollback = None
            from despacho.bitacora import registrar
            registrar(*tras)
        messages.error(request, str(exception))
        vuelta = request.META.get("HTTP_REFERER", "")
        if not url_has_allowed_host_and_scheme(vuelta, allowed_hosts={request.get_host()}, require_https=request.is_secure()):
            ctx = request.contexto
            vuelta = f"/e/{ctx.rfc}/{ctx.periodo}/" if ctx.periodo else f"/e/{ctx.rfc}/"
        return redirect(vuelta)
