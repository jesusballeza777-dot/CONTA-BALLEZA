"""F14.6 · MA-05 · V-18 · La muestra semanal del contador: revisar lo validado póliza por póliza."""
from datetime import date

from django.contrib import messages
from django.http import Http404
from django.shortcuts import redirect, render
from django.views.decorators.http import require_POST

from despacho import reloj
from despacho.permisos import requiere

from . import muestreo, parametros
from .models import Muestra, MuestraPoliza
from .views import _base


@requiere("revisar_muestra")
def inicio(request, rfc, periodo):
    hoy = reloj.hoy()
    muestras = muestreo.lista()
    semana, lunes, domingo = muestreo.semana_de(muestreo.semana_anterior(hoy))
    pendientes = [n for n, c in (("porcentaje", "muestreo.porcentaje"), ("criterio", "muestreo.criterio"))
                  if parametros.decision(c, domingo) == parametros.PENDIENTE]
    return render(request, "libro/muestreo.html", _base(
        request, muestras=muestras, indicador=muestreo.indicador(), semana=semana, lunes=lunes, domingo=domingo,
        ya_elegida=Muestra.objects.filter(semana=semana).exists(), pendientes=pendientes, resultados=muestreo.RESULTADOS))


@requiere("revisar_muestra")
@require_POST
def accion(request, rfc, periodo):
    a = request.POST.get("accion")
    try:
        if a == "elegir":
            try:
                dia = date.fromisoformat(str(request.POST.get("dia") or ""))
            except ValueError:
                dia = muestreo.semana_anterior(reloj.hoy())
            m, nueva = muestreo.elegir(dia)
            messages.success(request, f"Muestra {m.semana}: {m.elegidas} de {m.universo} pólizas validadas"
                                      + ("." if nueva else " (ya estaba elegida: no cambia)."))
        elif a == "revisar":
            mid = str(request.POST.get("muestra_poliza") or "")
            if not mid.isdigit() or not MuestraPoliza.objects.filter(pk=int(mid)).exists():
                raise Http404("La póliza de la muestra no existe en esta empresa.")
            mp = muestreo.revisar(int(mid), request.POST.get("resultado"), request.POST.get("nota"))
            messages.success(request, f"{mp.poliza.folio}: {muestreo.RESULTADOS[mp.resultado].lower()}."
                                      + (" Corrígela con la contrapartida desde la póliza." if mp.resultado == "ajuste" else ""))
        else:
            messages.error(request, "Acción desconocida.")
    except muestreo.ErrorMuestreo as e:
        messages.error(request, f"{e.codigo} · {e.mensaje}")
    return redirect("libro:muestreo", rfc=rfc, periodo=periodo)
