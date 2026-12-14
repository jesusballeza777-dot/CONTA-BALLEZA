"""Pantallas comunes del despacho: entrada, portafolio, nueva empresa (B-19) y confirmación del perfil."""
import subprocess
from datetime import date
from pathlib import Path

from django import forms
from django.conf import settings
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.http import FileResponse
from django.shortcuts import redirect, render
from django.utils import timezone

from . import calendario, ia
from .bitacora import registrar_despacho
from .models import Asignacion, Empresa, InterruptorIA, PruebaRestauracion
from .permisos import rol_vigente
from .servicios import REGIMENES, ErrorAcceso, ErrorAlta, accesos_dueno, confirmar_perfil, crear_empresa, dar_acceso_dueno, quitar_acceso_dueno


def es_socio(usuario):
    return getattr(getattr(usuario, "perfil", None), "es_socio", False)


def es_externo(usuario):
    """F11 · Un dueño no es del despacho: todas sus asignaciones vigentes son de dueño. No ve nada interno."""
    hoy = timezone.localdate()
    suyas = list(Asignacion.objects.filter(usuario=usuario))
    roles = {a.rol for a in suyas if a.vigente(hoy)} or {a.rol for a in suyas}
    # R9 · Con el acceso retirado sigue siendo una persona externa: lo dice su historia, no sólo lo vigente.
    return bool(roles) and roles == {"dueno"} and not es_socio(usuario) and not usuario.is_staff


@login_required
def portafolio(request):
    hoy = timezone.localdate()
    filas = []
    for a in Asignacion.objects.filter(usuario=request.user).select_related("empresa"):
        if a.vigente(hoy):
            filas.append(dict(empresa=a.empresa, rol=a.get_rol_display() if a.rol == "dueno" else a.rol))
    externo = es_externo(request.user)
    return render(request, "despacho/portafolio.html", {"filas": filas, "es_socio": es_socio(request.user), "externo": externo,
                                                        "ia": None if externo else ia.estado()})


@login_required
def mi_dia(request):
    """F15.10 · MA-22 · Lo pendiente y lo vencido de la persona, sumado por RFC. Cada empresa se calcula dentro de su propio
    `contexto_empresa()` (su esquema y su rol), una tras otra: nunca dos empresas en una consulta. Cada tarea abre su ruta
    /e/<RFC>/<AAAA-MM>/…; aquí no se decide nada."""
    if es_externo(request.user):
        return render(request, "despacho/sin_permiso.html", {"permiso": "ver «Mi día»"}, status=403)
    from libro import mi_dia as svc                        # (lo del libro se carga al usarlo)
    from . import reloj
    from django.db import DatabaseError
    from .contexto import contexto_empresa
    from .esquemas import esquema_al_dia
    from .permisos import ENTRADA
    hoy, fecha = timezone.localdate(), reloj.hoy()
    vistas, filas = set(), []
    for a in Asignacion.objects.filter(usuario=request.user).select_related("empresa").order_by("empresa__rfc"):
        e = a.empresa
        if e.id in vistas or not a.vigente(hoy):
            continue
        vistas.add(e.id)
        rol = rol_vigente(request.user, e, hoy)
        if rol in (None, "dueno") or rol not in ENTRADA.get(e.estado, set()):
            continue
        if not esquema_al_dia(e):                          # como en su ruta: un esquema sin migrar no se consulta
            filas.append(dict(empresa=e, rol=rol, tareas=[], pendientes=0, vencidos=0,
                              aviso="Su espacio no está al día (migraciones pendientes): pídelo al socio."))
            continue
        try:
            with contexto_empresa(e, request.user, rol, None):
                tareas = svc.de_la_empresa(fecha)
        except DatabaseError:                              # una empresa que no se pudo leer no tumba la vista de las demás
            filas.append(dict(empresa=e, rol=rol, tareas=[], pendientes=0, vencidos=0,
                              aviso="No se pudo leer esta empresa ahora: ábrela desde su ruta o inténtalo más tarde."))
            continue
        filas.append(dict(empresa=e, rol=rol, tareas=tareas, pendientes=sum(t["pendientes"] for t in tareas),
                          vencidos=sum(t["vencidos"] for t in tareas)))
    filas.sort(key=lambda f: (-f["vencidos"], -f["pendientes"], f["empresa"].rfc))
    return render(request, "despacho/mi_dia.html", {"filas": filas, "hoy": fecha, "limite": calendario.habil_anterior(fecha),
                                                    "pendientes": sum(f["pendientes"] for f in filas),
                                                    "vencidos": sum(f["vencidos"] for f in filas)})


@login_required
def interruptor_ia(request):
    """F08 · M30 · Interruptor global de IA. Lo ve cualquier usuario del despacho; sólo el socio lo mueve, con motivo."""
    if es_externo(request.user):
        return render(request, "despacho/sin_permiso.html", {"permiso": "ver el interruptor de IA"}, status=403)
    if request.method == "POST":
        try:
            encender = request.POST.get("accion") == "encender"
            (ia.encender if encender else ia.apagar)(request.user, request.POST.get("motivo", ""))
            messages.success(request, "IA encendida: los agentes corren en observación." if encender
                             else "IA apagada: ningún agente corre. El sistema hace todo lo demás igual.")
        except ia.ErrorIA as e:
            messages.error(request, f"{e.codigo} · {e.mensaje}")
        return redirect("interruptor_ia")
    return render(request, "despacho/ia.html", {"ia": ia.estado(), "historial": InterruptorIA.objects.order_by("-id")[:20],
                                                "es_socio": es_socio(request.user)}, status=200)


class NuevaEmpresaForm(forms.Form):
    rfc = forms.CharField(label="RFC", max_length=13)
    razon_social = forms.CharField(label="Razón social", max_length=200)
    regimen = forms.ChoiceField(label="Régimen", choices=REGIMENES)
    vigente_desde = forms.DateField(label="Inicio de la contabilidad en el sistema", initial=date(date.today().year, 1, 1),
                                    widget=forms.DateInput(attrs={"type": "date"}))
    moneda = forms.ChoiceField(label="Moneda de registro", choices=[("MXN", "MXN · Peso mexicano")])
    sucursales = forms.CharField(label="Sucursales (CÓDIGO:Nombre, separadas por coma)", initial="MTZ:Matriz", max_length=300)
    contador = forms.ModelChoiceField(label="Contador responsable", queryset=get_user_model().objects.none())
    auxiliares = forms.ModelMultipleChoiceField(label="Auxiliares", queryset=get_user_model().objects.none(), required=False,
                                                widget=forms.CheckboxSelectMultiple)

    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        qs = get_user_model().objects.filter(is_active=True).order_by("username")
        self.fields["contador"].queryset = qs
        self.fields["auxiliares"].queryset = qs

    def clean_sucursales(self):
        out = []
        for parte in self.cleaned_data["sucursales"].split(","):
            if not parte.strip():
                continue
            codigo, _, nombre = parte.partition(":")
            out.append((codigo.strip().upper(), (nombre or codigo).strip()))
        if not out:
            raise forms.ValidationError("Indica al menos una sucursal.")
        return out


@login_required
def nueva_empresa(request):
    """B-19 · Asistente mínimo: el socio crea; queda «por confirmar» hasta que el contador confirma el perfil."""
    if not es_socio(request.user):
        return render(request, "despacho/sin_permiso.html", {"permiso": "crear empresa"}, status=403)
    form = NuevaEmpresaForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        d = form.cleaned_data
        try:
            e = crear_empresa(rfc=d["rfc"], razon_social=d["razon_social"], regimen=d["regimen"], vigente_desde=d["vigente_desde"],
                              moneda=d["moneda"], sucursales=d["sucursales"], contador=d["contador"],
                              auxiliares=list(d["auxiliares"]), creada_por=request.user)
            messages.success(request, f"{e.razon_social} creada. Queda «por confirmar» hasta que el contador confirme el perfil.")
            return redirect("portafolio")
        except ErrorAlta as err:
            form.add_error(None, str(err))
    return render(request, "despacho/nueva_empresa.html", {"form": form})


@login_required
def confirmar(request, rfc):
    empresa = Empresa.objects.filter(rfc=rfc.upper()).first()
    if empresa is None or request.method != "POST" or rol_vigente(request.user, empresa) != "contador":
        # Misma respuesta para «no existe» y «no es tuya»: no se enumeran los RFC del despacho.
        registrar_despacho("ACCESO_DENEGADO", {"rfc_solicitado": rfc.upper()[:20], "ruta": request.path}, usuario=request.user.username)
        return render(request, "despacho/no_existe.html", status=404)
    try:
        confirmar_perfil(empresa, request.user)
        messages.success(request, f"Perfil confirmado. {empresa.razon_social} está activa.")
    except ErrorAlta as err:
        messages.error(request, str(err))
    return redirect("libro:inicio_empresa", rfc=empresa.rfc)


@login_required
def acceso_dueno(request, rfc):
    """F11 · §10.5 · El socio da o retira el acceso del dueño al portal de una empresa. El dueño sólo ve lo publicado ahí."""
    empresa = Empresa.objects.filter(rfc=rfc.upper()).first()
    if empresa is None or rol_vigente(request.user, empresa) in (None, "dueno"):
        registrar_despacho("ACCESO_DENEGADO", {"rfc_solicitado": rfc.upper()[:20], "ruta": request.path}, usuario=request.user.username)
        return render(request, "despacho/no_existe.html", status=404)
    if not es_socio(request.user):
        registrar_despacho("PERMISO_DENEGADO", {"permiso": "acceso_dueno", "rfc": empresa.rfc}, usuario=request.user.username)
        return render(request, "despacho/sin_permiso.html", {"permiso": "dar acceso al dueño"}, status=403)
    if request.method == "POST":
        P = request.POST
        try:
            if P.get("accion") == "quitar":
                a = quitar_acceso_dueno(empresa, P.get("usuario", ""), request.user)
                messages.success(request, f"Acceso retirado: «{a.usuario.username}» ya no entra al portal de {empresa.razon_social}.")
            else:
                a, creado = dar_acceso_dueno(empresa, P.get("usuario", ""), P.get("clave", ""), request.user)
                messages.success(request, f"«{a.usuario.username}» entra al portal del dueño de {empresa.razon_social}: sólo ve los paquetes publicados."
                                 + (" Se creó su usuario: entrégale la contraseña inicial en persona." if creado else ""))
        except ErrorAcceso as e:
            messages.error(request, f"{e.codigo} · {e.mensaje}")
        return redirect("acceso_dueno", rfc=empresa.rfc)
    return render(request, "despacho/acceso_dueno.html", {"empresa": empresa, "accesos": accesos_dueno(empresa)})


def _solo_socio(request, permiso):
    """None si quien pide es el socio; si no, la respuesta 403 (con su rastro en la bitácora del despacho)."""
    if es_socio(request.user):
        return None
    registrar_despacho("PERMISO_DENEGADO", {"permiso": permiso, "ruta": request.path}, usuario=request.user.username)
    return render(request, "despacho/sin_permiso.html", {"permiso": permiso}, status=403)


@login_required
def respaldos(request):
    """F12 · M18 · Panel de respaldos y restauraciones de prueba: el socio respalda un RFC, prueba que ese respaldo se
    restaura y cuadra (sin tocar la base de trabajo) y arma el expediente de salida de un cliente que se va (RQ-38)."""
    negado = _solo_socio(request, "respaldos")
    if negado is not None:
        return negado
    from libro import salida                              # (lo del libro se carga al usarlo: el despacho no depende de él al arrancar)
    from .respaldo import RespaldoInvalido, respaldar
    if request.method == "POST":
        empresa = Empresa.objects.filter(rfc=str(request.POST.get("rfc", "")).upper()).first()
        que = request.POST.get("accion", "")
        if empresa is None:
            messages.error(request, "La empresa no existe.")
            return redirect("respaldos")
        try:
            if que == "respaldar":
                archivo = respaldar(empresa)
                messages.success(request, f"Respaldo de {empresa.rfc} creado: «{archivo.name}». Todavía no está probado: «respaldado» no es "
                                          "«restaurable» hasta que su restauración de prueba cuadra.")
            elif que == "probar":
                p = salida.probar_restauracion(empresa, request.user)
                if p.ok:
                    messages.success(request, f"Restauración de prueba de {empresa.rfc} exitosa: «{p.archivo}» se restauró en una base aislada "
                                              f"y cuadran {p.conteos.get('poliza')} pólizas, {p.originales} originales y la bitácora.")
                else:
                    messages.error(request, f"La restauración de prueba de {empresa.rfc} tiene diferencias y no se da por exitosa: "
                                            + "; ".join(p.errores[:3]))
            elif que == "expediente":
                archivo = salida.expediente_de_salida(empresa, request.user)
                messages.success(request, f"Expediente de salida de {empresa.rfc} armado y verificado: «{archivo.name}», con manifiesto y "
                                          "huellas. Entrégalo por un medio seguro: trae toda la contabilidad de la empresa.")
            else:
                messages.error(request, "Acción desconocida.")
        except (salida.SalidaInvalida, RespaldoInvalido) as e:
            messages.error(request, f"No se pudo: {e}")
        except (subprocess.CalledProcessError, OSError) as e:
            # pg_dump o pg_restore fallaron, o el disco no tiene espacio: se informa al socio, no un error 500.
            registrar_despacho("RESPALDO_FALLIDO", {"rfc": empresa.rfc, "accion": que, "error": type(e).__name__}, usuario=request.user.username)
            messages.error(request, f"No se pudo completar «{que}» de {empresa.rfc}: falló la herramienta de respaldo de la base de datos "
                                    f"({type(e).__name__}). No quedó ningún archivo a medias; revisa el servidor y vuelve a intentar.")
        return redirect("respaldos")
    filas = []
    for e in Empresa.objects.order_by("razon_social"):
        pruebas = list(PruebaRestauracion.objects.filter(empresa=e)[:5])
        filas.append(dict(empresa=e, pruebas=pruebas, ultima=pruebas[0] if pruebas else None, archivos=salida.archivos_de(e)[:8]))
    return render(request, "despacho/respaldos.html", {"filas": filas})


@login_required
def descargar_respaldo(request, nombre):
    """El socio descarga un respaldo o un expediente de salida de la carpeta de respaldos. Queda quién y qué."""
    negado = _solo_socio(request, "descargar_respaldo")
    if negado is not None:
        return negado
    from libro import salida
    for e in Empresa.objects.all():
        if any(a["nombre"] == nombre for a in salida.archivos_de(e)):       # sólo nombres que el propio sistema generó: sin rutas
            registrar_despacho("RESPALDO_DESCARGADO", {"rfc": e.rfc, "archivo": nombre}, usuario=request.user.username)
            return FileResponse(open(Path(settings.RESPALDOS_DIR) / nombre, "rb"), as_attachment=True, filename=nombre)
    return render(request, "despacho/no_existe.html", status=404)


@login_required
def capacidades_vista(request):
    """F13.3 · Interruptores por capacidad: lo que toca a terceros nace apagado. Lo ve el despacho; sólo el socio lo mueve,
    con motivo, y cada movimiento queda en la bitácora del despacho."""
    from . import capacidades
    if es_externo(request.user):
        return render(request, "despacho/sin_permiso.html", {"permiso": "ver las capacidades"}, status=403)
    if request.method == "POST":
        try:
            capacidades.mover(request.user, request.POST.get("clave", ""), request.POST.get("accion") == "encender",
                              request.POST.get("motivo", ""))
            messages.success(request, "Capacidad movida; queda en la bitácora del despacho.")
        except capacidades.ErrorCapacidad as e:
            messages.error(request, f"{e.codigo} · {e.mensaje}")
        return redirect("capacidades")
    return render(request, "despacho/capacidades.html", {"filas": capacidades.estado(), "es_socio": es_socio(request.user)})


@login_required
def tareas_vista(request):
    """F13.1 · Las últimas 200 tareas de la cola: el socio, todas; un contador, las de sus empresas. Sólo se consultan:
    ninguna tarea se aprueba ni se valida desde aquí."""
    from . import cola
    hoy = timezone.localdate()
    contador = any(a.vigente(hoy) for a in Asignacion.objects.filter(usuario=request.user, rol="contador"))
    if not (es_socio(request.user) or contador):
        registrar_despacho("PERMISO_DENEGADO", {"permiso": "ver_tareas", "ruta": request.path}, usuario=request.user.username)
        return render(request, "despacho/sin_permiso.html", {"permiso": "ver las tareas"}, status=403)
    return render(request, "despacho/tareas.html", {"tareas": cola.recientes(request.user), "modo": cola.modo(),
                                                    "es_socio": es_socio(request.user)})

