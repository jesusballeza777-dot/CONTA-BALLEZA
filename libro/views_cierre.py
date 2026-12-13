"""F07 · Pantallas del cierre (B-27), la vista madre del contador (B-17), el recorrido de los hallazgos (M19) y el
expediente con el paquete del dueño (B-28).

Ninguna pantalla escribe en el diario ni cambia el estado del periodo por su cuenta: llaman a los servicios de
`cierre`, `informe` y `expediente`, que verifican el permiso, piden lo que la persona vio y dejan rastro en la bitácora.
La empresa y el periodo salen de la ruta.
"""
import hashlib
import re
from datetime import date

from django.contrib import messages
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST

from despacho import reloj
from despacho.permisos import puede, requiere

from . import agentes, cancelaciones, cierre, consultas, expediente, informe, relaciones
from .cierre import ErrorCierre
from .contabilidad import nombre_periodo
from .expediente import ErrorExpediente
from .informe import ErrorInforme
from .models import Paquete, Periodo
from .periodos import ErrorPeriodo
from .views import _base

MENU = dict(m_cie="on")
ERRORES = (ErrorCierre, ErrorInforme, ErrorExpediente, ErrorPeriodo)
# A dónde lleva cada control de la lista (nombre de ruta y argumentos extra).
LIGAS = {"balanza": ("balanza", {}), "polizas": ("polizas", {}), "cartera": ("cartera", {"clave": "cxc"}), "bancos": ("bancos", {}),
         "cobertura": ("facturas", {}), "facturas": ("facturas", {}), "bandeja": ("bandeja", {}), "estados": ("estados", {}),
         "activos": ("activos", {}), "dolares": ("dolares", {}), "inicio": ("inicio", {}), "mayor": ("mayor", {}),
         "hallazgos": ("hallazgos", {}), "cierre": ("cierre", {}), "fiscal": ("fiscal", {})}


def _fecha(texto):
    try:
        return date.fromisoformat(str(texto or "").strip())
    except ValueError:
        return None


def _entero(texto):
    try:
        return int(str(texto or "").strip())
    except ValueError:
        return None


def _error(request, e):
    messages.error(request, f"{e.codigo} · {e.mensaje}")


def _url(request, liga):
    nombre, extra = LIGAS.get(liga, ("inicio", {}))
    return reverse(f"libro:{nombre}", kwargs=dict(rfc=request.contexto.rfc, periodo=request.contexto.periodo, **extra))


def _permisos(request):
    rol = request.contexto.rol
    return {f"puede_{k}": puede(rol, p) for k, p in (
        ("liberar", "controlar_periodo"), ("documentar", "documentar_cierre"), ("solicitar", "solicitar_reapertura"),
        ("autorizar", "autorizar_reapertura"), ("cofirmar", "cofirmar_reapertura"), ("efecto", "registrar_efecto_externo"),
        ("informe", "generar_informe"), ("gestionar", "gestionar_hallazgo"), ("resolver", "resolver_hallazgo"),
        ("paquete", "aprobar_paquete"), ("entregar", "entregar_paquete"), ("decidir", "decidir_observacion"))}


# ══════════════════════════════════════════════════════════════════════════════ Cierre (B-27)
def _ancla(clave):
    """M05 · Ancla estable de un control de la lista de cierre: sale de su clave, no de su posición, y no la expone."""
    return "ctl-" + hashlib.sha256(str(clave).encode()).hexdigest()[:12]


def _regreso(request, controles):
    """M05 · Después de documentar: el control recién guardado (por su ancla), el siguiente sin documentar si existe y, si el
    control ya no está en la lista, cuántos seguimientos quedan. Sólo se aceptan anclas de la lista que se pinta."""
    guardado, revisar = (request.GET.get(k, "") for k in ("documentado", "revisar"))
    if not re.fullmatch(r"ctl-[0-9a-f]{12}", guardado or revisar or ""):
        return {}
    pendientes = [c for c in controles if c.por_documentar]
    if revisar:
        return dict(revisar=revisar)
    i = next((n for n, c in enumerate(controles) if c.ancla == guardado), None)
    if i is None:
        return dict(guardado_fuera=True, quedan=len(pendientes))
    orden = controles[i + 1:] + controles[:i]
    return dict(guardado=guardado, siguiente=next((c for c in orden if c.por_documentar), None), quedan=len(pendientes))


@requiere("ver")
def inicio(request, rfc, periodo):
    L = cierre.lista(periodo)
    for c in L.controles:
        c.url = _url(request, c.liga) if c.liga else ""
        c.ancla = _ancla(c.clave)
    abierto = Periodo.objects.filter(estado="abierto", solo_apertura=False, anio_mes__gt=periodo).order_by("anio_mes").first()
    historial = cierre.historial(periodo)
    return render(request, "libro/cierre.html", _base(
        request, L=L, periodo_nombre=nombre_periodo(periodo), conteo=L.conteo, historial=historial, reaperturas=cierre.reaperturas(periodo),
        efectos=cierre.efectos_para_reabrir(periodo) if L.cierre else cierre.efectos_externos(periodo), posteriores=cierre.salidas_posteriores(periodo) if L.cierre else [],
        tardios=cierre.tardios(periodo) if L.periodo_estado == "cerrado" else [], periodo_abierto=abierto,
        fecha_tardio=reloj.hoy().isoformat(), retenida=cierre.retenida(periodo) if L.cierre else "", cifras_nombres=cierre.CIFRAS,
        clases_efecto={k: v for k, v in cierre.CLASES_EFECTO.items() if k != "paquete_publicado"}, estados_reapertura=cierre.ESTADOS_REAPERTURA,
        paquete=expediente.vigente(periodo), regreso=_regreso(request, L.controles), **_permisos(request), **MENU))


@requiere("ver")
@require_POST
def accion(request, rfc, periodo):
    P, que = request.POST, request.POST.get("accion", "")
    try:
        if que == "documentar":
            cierre.documentar(periodo, P.get("clave", ""), P.get("nota", ""), P.get("evidencia", ""))
            messages.success(request, "Seguimiento documentado: queda en el cierre con tu nombre.")
        elif que == "liberar":
            c = cierre.liberar(periodo, P.get("confirmacion", ""), P.get("huella_vista", ""))
            messages.success(request, f"{nombre_periodo(periodo).capitalize()} cerrado · cierre v{c.version} · balanza congelada "
                                      f"{c.hash_balanza[:12]}…" + (" · lo fiscal queda «preliminar»." if c.fiscal == "preliminar" else "."))
        elif que == "solicitar":
            r = cierre.solicitar_reapertura(periodo, P.get("motivo", ""), P.get("evidencia", ""), P.get("diferencia_esperada", ""))
            messages.success(request, "Reapertura solicitada: " + ("lleva la firma del contador y la del socio (hay efecto externo)."
                                                                   if r.requiere_socio else "la autoriza el contador."))
        elif que == "autorizar":
            r = cierre.autorizar_reapertura(_entero(P.get("reapertura")))
            messages.success(request, "Autorizada. Falta la firma del socio: el periodo sigue cerrado." if r.estado == "por_cofirmar"
                             else f"{nombre_periodo(periodo).capitalize()} reabierto. El cierre anterior se conserva.")
        elif que == "cofirmar":
            cierre.cofirmar_reapertura(_entero(P.get("reapertura")))
            messages.success(request, f"Cofirmada: {nombre_periodo(periodo)} queda reabierto. El cierre anterior se conserva.")
        elif que == "rechazar":
            cierre.rechazar_reapertura(_entero(P.get("reapertura")), P.get("motivo", ""))
            messages.success(request, "Solicitud rechazada: el periodo sigue cerrado.")
        elif que == "en_periodo_actual":
            cierre.resolver_en_periodo_actual(_entero(P.get("reapertura")), P.get("motivo", ""))
            messages.success(request, "Decisión registrada: el documento se registra en el periodo abierto; este periodo queda intacto.")
        elif que == "efecto":
            cierre.registrar_efecto(periodo, P.get("clase", ""), P.get("referencia", ""), _fecha(P.get("fecha")))
            messages.success(request, "Efecto externo anotado: reabrir este periodo pedirá la firma del socio.")
        elif que == "tardio":
            t = cierre.registrar_en_periodo_actual(_entero(P.get("documento")), _fecha(P.get("fecha")), P.get("motivo", ""),
                                                   reapertura_id=_entero(P.get("reapertura")))
            messages.success(request, f"{t.documento.referencia} se registrará el {t.fecha:%d/%m/%Y} con el rótulo «afectó periodo anterior»: "
                                      "su propuesta está en «Por validar» y la valida el contador.")
        else:
            messages.error(request, "Acción desconocida.")
    except ERRORES as e:
        _error(request, e)
        if que == "documentar":
            # M05 · Se vuelve al mismo control (por su clave), con el motivo arriba y la marca junto a él.
            ancla = _ancla(P.get("clave", ""))
            return redirect(f"{reverse('libro:cierre', kwargs=dict(rfc=rfc, periodo=periodo))}?revisar={ancla}#{ancla}")
    else:
        if que == "documentar":
            ancla = _ancla(P.get("clave", ""))
            return redirect(f"{reverse('libro:cierre', kwargs=dict(rfc=rfc, periodo=periodo))}?documentado={ancla}#{ancla}")
    return redirect("libro:cierre", rfc=rfc, periodo=periodo)


# ══════════════════════════════════════════════════════════════════════════════ Vista madre (B-17)
@requiere("ver")
def madre(request, rfc, periodo):
    m = informe.madre(request.GET.get("rango", "dia"))
    for c in m["cobertura"]:
        c["url"] = _url(request, "bancos" if c["clave"].startswith("banco") else "facturas")
    from . import fiscal                                   # F09 · DEC-35: el aviso del umbral también vive en el tablero del contador
    return render(request, "libro/madre.html", _base(request, m=m, observaciones=agentes.observaciones(), umbral=fiscal.umbral(periodo),
                                                     **_permisos(request), m_mad="on"))


@requiere("ver")
@require_POST
def madre_accion(request, rfc, periodo):
    try:
        inf, nuevo = informe.generar()
        r = inf.contenido["resumen"]
        messages.success(request, (f"Informe D+1 del {inf.fecha:%d/%m/%Y} generado (v{inf.version})" if nuevo
                                   else f"El informe del {inf.fecha:%d/%m/%Y} ya estaba generado con estas mismas entradas (v{inf.version})")
                         + f": {r['abiertos']} hallazgo(s) sin cerrar, {r['altos']} alto(s).")
    except ERRORES as e:
        _error(request, e)
    return redirect(request.POST.get("volver") == "hallazgos" and "libro:hallazgos" or "libro:madre", rfc=rfc, periodo=periodo)


# ══════════════════════════════════════════════════════════════════════════════ Informe de inconsistencias y hallazgos (M19)
@requiere("ver")
def hallazgos(request, rfc, periodo):
    """Todos los hallazgos de la empresa con su recorrido, y el último informe D+1."""
    lista = informe.hallazgos()
    for h in lista:
        # Lo que sustituye al comprobante se lee al momento: el sustituto puede llegar después de abierto el hallazgo.
        h.sustitutos = relaciones.sustitutos(h.documento) if h.documento is not None and h.tipo == cancelaciones.TIPO_HALLAZGO else []
        h.lista_pasos = list(h.pasos.all())
        h.regla = informe.REGLAS.get(h.clave.split("|", 1)[0], "") if h.de_regla else ""
    inf = informe.ultimo()
    return render(request, "libro/hallazgos.html", _base(
        request, hallazgos=lista, abiertos=sum(h.estado == "abierto" for h in lista), vivos=sum(h.estado in informe.VIVOS for h in lista),
        informe=inf, informe_integro=informe.integro(inf) if inf else None, hoy=reloj.hoy(), observaciones=agentes.observaciones(),
        **_permisos(request)))


@requiere("ver")
@require_POST
def hallazgo_accion(request, rfc, periodo, hallazgo_id):
    P, que = request.POST, request.POST.get("accion", "")
    try:
        if que == "confirmar":
            informe.confirmar(hallazgo_id, P.get("asignado_a", ""))
            messages.success(request, "Hallazgo confirmado.")
        elif que == "descartar":
            informe.descartar(hallazgo_id, P.get("motivo", ""))
            messages.success(request, "Hallazgo descartado con motivo: no se borra.")
        elif que == "resolver":
            informe.resolver(hallazgo_id, P.get("motivo", ""))
            messages.success(request, "Marcado resuelto: falta que el contador lo verifique.")
        elif que == "verificar":
            informe.verificar(hallazgo_id)
            messages.success(request, "Hallazgo verificado y cerrado.")
        elif que == "devolver":
            informe.devolver(hallazgo_id, P.get("motivo", ""))
            messages.success(request, "Devuelto: vuelve a «confirmado».")
        else:
            messages.error(request, "Acción desconocida.")
    except ERRORES as e:
        _error(request, e)
    return redirect("libro:hallazgos", rfc=rfc, periodo=periodo)


# ══════════════════════════════════════════════════════════════════════════════ Expediente y paquete del dueño (B-28)
@requiere("ver")
def expediente_inicio(request, rfc, periodo):
    vigente = expediente.vigente(periodo)
    paquetes = expediente.paquetes(periodo)
    for p in paquetes:
        p.nombre_estado = expediente.ESTADOS[p.estado]
        p.lista_entregas = list(p.entregas.all())
    _anotar_avisos(paquetes)
    actual_ = next((p for p in paquetes if vigente is not None and p.id == vigente.id), None)
    _, fin = consultas.limites(periodo)
    requisitos = expediente.requisitos(periodo)
    # F11.5 · borrador de la nota: de AG-08 si está activo y ya redactó sobre este cierre; si no, el del sistema (sin IA).
    borrador = expediente.borrador_nota(periodo) if not requisitos and puede(request.contexto.rol, "aprobar_paquete") else None
    return render(request, "libro/expediente.html", _base(
        request, periodo_nombre=nombre_periodo(periodo), fin=fin, requisitos=requisitos, p=actual_, paquetes=paquetes, borrador_nota=borrador,
        documentos=expediente.documentos(actual_) if actual_ else [],
        verificacion=expediente.verificar(actual_) if actual_ else [], kpis=expediente.KPIS, medios=expediente.MEDIOS,
        avisos=expediente.avisos_pendientes(periodo), cierre_vigente=cierre.vigente(periodo),
        publicado=next((x for x in paquetes if x.estado == "publicado"), None), **_permisos(request), **MENU))


def _anotar_avisos(paquetes):
    """M01 · Cada entrega muestra su propia recepción (sólo con acuse: fecha y quién lo anotó). Si su versión se sustituyó
    y el aviso lo dejó la entrega de la versión nueva al mismo destinatario, se dice cuál fue (versión y medio) y si ésa ya
    se recibió. El texto guardado no se reescribe: si dice otra cosa que la descripción neutral, queda a la vista aparte."""
    todas = []
    for x in paquetes:
        for en in x.lista_entregas:
            en.version = x.version
            todas.append(en)
    for en in todas:
        en.aviso_entrega, en.aviso_texto, en.aviso_original = None, "", ""
        if en.aviso_en is None:
            continue
        por = next((o for o in todas if o.destinatario == en.destinatario and o.version > en.version and o.publicada_en == en.aviso_en
                    and o.publicada_por == en.aviso_por), None)
        if por is None:
            continue                                        # aviso que registró una persona: su constancia, tal cual
        en.aviso_entrega = por
        en.aviso_texto = (f"Se publicó la versión v{por.version} en el portal" if por.medio == "portal"
                          else f"Se entregó la versión v{por.version} · {expediente.MEDIOS[por.medio]}")
        if en.aviso_referencia != en.aviso_texto:
            en.aviso_original = en.aviso_referencia


@requiere("ver")
@require_POST
def expediente_accion(request, rfc, periodo):
    P, que = request.POST, request.POST.get("accion", "")
    try:
        if que == "preparar":
            p = expediente.preparar(periodo, P.get("audiencia", ""), P.get("nota_ejecutiva", ""), P.get("motivo", ""), P.get("nota_base", ""))
            messages.success(request, f"Borrador del paquete v{p.version} listo: revísalo y apruébalo.")
        elif que == "aprobar":
            p = expediente.aprobar(_entero(P.get("paquete")), P.get("huella_vista", ""))
            messages.success(request, f"Paquete v{p.version} aprobado: su contenido quedó congelado. Aún no se ha entregado a nadie.")
        elif que == "entregar":
            en = expediente.entregar(_entero(P.get("paquete")), P.get("destinatario", ""), P.get("medio", ""), P.get("referencia", ""))
            messages.success(request, f"Entrega registrada a {en.destinatario}: publicado, todavía sin acuse de recibo.")
        elif que == "acusar":
            en = expediente.acusar(_entero(P.get("entrega")), P.get("acuse", ""))
            messages.success(request, f"Acuse de {en.destinatario} registrado: recibido.")
        elif que == "avisar":
            en = expediente.avisar(_entero(P.get("entrega")), P.get("referencia", ""))
            messages.success(request, f"Aviso de sustitución a {en.destinatario} registrado.")
        else:
            messages.error(request, "Acción desconocida.")
    except ERRORES as e:
        _error(request, e)
    return redirect("libro:expediente", rfc=rfc, periodo=periodo)


@requiere("ver")
def paquete(request, rfc, periodo, paquete_id):
    """El paquete tal como viaja: cifras, estados, nota y pendientes. Sin auditoría interna."""
    p = Paquete.objects.select_related("cierre", "emision", "sustituye").filter(pk=paquete_id, periodo=periodo).first()
    if p is None:
        raise Http404("Ese paquete no existe en este periodo.")
    return render(request, "libro/paquete.html", _base(
        request, p=p, periodo_nombre=nombre_periodo(periodo), nombre_estado=expediente.ESTADOS[p.estado], kpis=expediente.KPIS,
        e=p.emision.contenido, verificacion=expediente.verificar(p), entregas=list(p.entregas.all()), documentos=expediente.documentos(p),
        reportes=_reportes_del_paquete(p), **MENU))


def _reportes_del_paquete(p):
    """F11 · Los reportes congelados del paquete, listos para pintar (sin enlaces: es la copia que viaja)."""
    from . import reportes
    out = []
    for clave in ("ventas_cobros", "compras_pagos", "antiguedad_clientes", "antiguedad_proveedores", "concentracion_clientes",
                  "concentracion_proveedores"):
        if clave in p.contenido.get("reportes", {}):
            r = reportes.Reporte.descongelar(p.contenido["reportes"][clave])
            cuerpo, pie = reportes.tabla(r)
            out.append(dict(r=r, cuerpo=cuerpo, pie=pie))
    return out
