"""F10 · Pantallas de los archivos para el SAT (M14 · A25): catálogo y balanza XML, DIOT de 54 campos, pólizas y auxiliares
a requerimiento, con su validación de esquema, su cuadre y el acuse de la presentación humana.

Ninguna vista presenta, envía, firma ni sella ante el SAT (regla 10): se genera un archivo, una persona lo descarga y lo
presenta fuera, y aquí se registra su acuse. Ninguna escribe en el diario. La empresa y el periodo salen de la ruta.
"""
from datetime import date

from django.contrib import messages
from django.http import Http404, HttpResponse
from django.shortcuts import redirect, render
from django.views.decorators.http import require_POST

from despacho.permisos import puede, requiere

from . import cierre, diot, electronica, envios
from .contabilidad import nombre_periodo
from .diot import ErrorDiot
from .envios import ErrorEnvio
from .originales import guardar_original, leer_carga
from .views import _base

MENU = dict(m_env="on")


def _fecha(texto):
    try:
        return date.fromisoformat(str(texto or "").strip())
    except ValueError:
        return None


def _entero(texto):
    """Un identificador que llega del formulario: dígitos ASCII o 0 (que no existe), nunca un 500."""
    t = str(texto or "").strip()
    return int(t) if t.isascii() and t.isdigit() and len(t) <= 18 else 0


def _permisos(request):
    rol = request.contexto.rol
    return {f"puede_{k}": puede(rol, p) for k, p in (
        ("generar", "generar_envio"), ("acuse", "registrar_acuse"), ("descargar", "descargar_envio"), ("clasificar", "clasificar_tercero_diot"),
        ("resolver", "resolver_faltante"))}


@requiere("ver")
def inicio(request, rfc, periodo):
    try:
        mensuales = envios.resumen(periodo)
    except ErrorEnvio as e:
        raise Http404(e.mensaje)
    todas = envios.versiones(periodo)
    for x in mensuales:
        x["versiones"] = [v for v in todas if v.clase == x["clase"]]
        x["hoy"].pop("contenido", None)                  # el archivo no viaja a la plantilla: se descarga por su ruta
        x["hoy"].pop("diot", None)
    return render(request, "libro/envios.html", _base(
        request, mensuales=mensuales, a_requerimiento=[v for v in todas if v.clase in envios.A_REQUERIMIENTO], clases=envios.CLASES,
        solicitudes=electronica.SOLICITUDES, clases_requerimiento=[(c, envios.CLASES[c]) for c in envios.A_REQUERIMIENTO],
        esquemas=electronica.esquemas(), manifiesto=electronica.manifiesto(), layout_diot=diot.LAYOUT, huella_diot=diot.HUELLA_LAYOUT,
        periodo_nombre=nombre_periodo(periodo), cierre=cierre.vigente(periodo), retenida=cierre.retenida(periodo), **_permisos(request), **MENU))


@requiere("ver")
def hoja_diot(request, rfc, periodo):
    try:
        d = diot.preparar(periodo)
        e = envios.estado("diot", periodo)
    except (ErrorDiot, ErrorEnvio) as err:
        raise Http404(err.mensaje)
    e["hoy"].pop("contenido", None)
    e["hoy"].pop("diot", None)
    d.pop("texto", None)
    # F15.9 · MA-13 · la sugerencia de tipo de tercero y de operación de cada proveedor sin capturar (un clic la guarda).
    from .models import Tercero
    terceros_ = {t.id: t for t in Tercero.objects.filter(pk__in={f.get("tercero_id") for f in d["faltantes"] if f.get("tercero_id")})}
    for f in d["faltantes"]:
        t = terceros_.get(f.get("tercero_id"))
        f["sugerencia"] = diot.sugerencia(t) if t is not None and not f.get("pide_pais") and not f.get("opciones") else None
    return render(request, "libro/envios_diot.html", _base(
        request, d=d, e=e, tipos_tercero=[(k, v) for k, v in diot.TIPOS_TERCERO.items() if k != "15"],
        tipos_operacion=[(k, v) for k, v in diot.TIPOS_OPERACION.items() if k != "87"], nombres_tercero=diot.TIPOS_TERCERO,
        nombres_operacion=diot.TIPOS_OPERACION, campos=diot.CAMPOS, layout=diot.LAYOUT, huella_layout=diot.HUELLA_LAYOUT,
        periodo_nombre=nombre_periodo(periodo), **_permisos(request), **MENU))


@requiere("ver")
def descargar(request, rfc, periodo, envio_id):
    try:
        e = envios.descargar(envio_id)
    except ErrorEnvio as err:
        if err.codigo == "ENV-PERMISO":
            return render(request, "despacho/sin_permiso.html", {"permiso": "descargar_envio"}, status=403)
        raise Http404(err.mensaje)
    r = HttpResponse(bytes(e.contenido), content_type="application/xml; charset=utf-8" if e.nombre_archivo.endswith(".xml") else "text/plain; charset=utf-8")
    r["Content-Disposition"] = f'attachment; filename="{e.nombre_archivo}"'
    r["X-Huella"] = e.hash
    return r


@requiere("ver")
@require_POST
def accion(request, rfc, periodo):
    P, que = request.POST, request.POST.get("accion", "")
    destino = redirect({"diot": "libro:envios_diot", "terceros": "libro:terceros"}.get(P.get("destino"), "libro:envios"), rfc=rfc, periodo=periodo)
    if P.get("destino") == "terceros":
        destino["Location"] += "?rol=proveedor"
    try:
        if que == "generar":
            clase = P.get("clase", "")
            solicitud = dict(tipo=P.get("tipo", ""), numero=P.get("numero", "")) if clase in envios.A_REQUERIMIENTO else None
            e = envios.generar(clase, periodo, solicitud, P.get("motivo", ""))
            messages.success(request, f"{envios.CLASES[e.clase]} v{e.version} generado: «{e.nombre_archivo}», huella {e.hash[:12]}…"
                                      f"{' · complementaria' if e.tipo_envio == 'C' else ''}. La aplicación no lo envía: una persona lo descarga y lo "
                                      "presenta en el portal del SAT; después se registra su acuse.")
        elif que == "acuse":
            envios.exigir_acuse()                    # X4 · antes de guardar el archivo: quien no puede registrar no deja originales
            fuente = None
            f = request.FILES.get("archivo")
            if f is not None:
                contenido = leer_carga(f)
                if contenido is None:
                    raise ErrorEnvio("ENV-ACUSE", "El archivo del acuse excede 50 MB.")
                fuente, _ = guardar_original(f.name, contenido, origen="acuse")
            a = envios.registrar_acuse(_entero(P.get("envio")), P.get("folio", ""), _fecha(P.get("fecha")), P.get("presento", ""), fuente)
            messages.success(request, f"Acuse {a.folio} registrado: el archivo queda «Presentado». La aplicación no presentó nada: dejó constancia de "
                                      f"lo que presentó {a.presento}.")
        elif que == "clasificar":
            t = diot.clasificar_tercero(_entero(P.get("tercero")), P.get("tipo_tercero", ""), P.get("tipo_operacion", ""))
            messages.success(request, f"{t.nombre}: {diot.TIPOS_TERCERO[t.diot_tipo_tercero].lower()}, {diot.TIPOS_OPERACION[t.diot_tipo_operacion].lower()}. "
                                      "Se reutiliza en las DIOT siguientes.")
        elif que == "residencia":
            t = diot.capturar_residencia(_entero(P.get("tercero")), P.get("pais", ""), P.get("id_fiscal", ""))
            messages.success(request, f"{t.nombre}: residencia {t.residencia}{' · id. fiscal ' + t.id_fiscal if t.id_fiscal else ''}. Queda en el tercero.")
        elif que == "resolver":
            r = diot.resolver(periodo, P.get("clave", ""), P.get("decision", ""), P.get("motivo", ""))
            messages.success(request, f"Faltante de la DIOT resuelto por {r.por}: queda su decisión y su motivo.")
        else:
            messages.error(request, "Acción desconocida.")
    except (ErrorEnvio, ErrorDiot) as e:
        messages.error(request, f"{e.codigo} · {e.mensaje}")
    return destino
