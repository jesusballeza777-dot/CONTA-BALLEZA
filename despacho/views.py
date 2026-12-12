"""Pantallas comunes del despacho: entrada, portafolio, nueva empresa (B-19) y confirmación del perfil."""
from datetime import date

from django import forms
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect, render
from django.utils import timezone

from . import ia
from .bitacora import registrar_despacho
from .models import Asignacion, Empresa, InterruptorIA
from .permisos import rol_vigente
from .servicios import REGIMENES, ErrorAlta, confirmar_perfil, crear_empresa


def es_socio(usuario):
    return getattr(getattr(usuario, "perfil", None), "es_socio", False)


@login_required
def portafolio(request):
    hoy = timezone.localdate()
    filas = []
    for a in Asignacion.objects.filter(usuario=request.user).select_related("empresa"):
        if a.vigente(hoy):
            filas.append(dict(empresa=a.empresa, rol=a.rol))
    return render(request, "despacho/portafolio.html", {"filas": filas, "es_socio": es_socio(request.user), "ia": ia.estado()})


@login_required
def interruptor_ia(request):
    """F08 · M30 · Interruptor global de IA. Lo ve cualquier usuario del despacho; sólo el socio lo mueve, con motivo."""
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
