"""F01 · Pantallas del núcleo contable: cuentas (M02), terceros (M03), pólizas (M05), auxiliares y balanza.

Las pantallas preparan; sólo `contabilizar()` publica. La empresa y el periodo salen de la ruta.
Cada póliza se valida desde su propia ficha: no existe «validar todas».
"""
import csv
import io
import json
import re
import uuid
from datetime import date

from django.contrib import messages
from django.http import Http404, HttpResponse, HttpResponseBadRequest, JsonResponse
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from despacho.bitacora import registrar
from despacho.permisos import puede, requiere

from . import catalogo, consultas, preparacion
from . import terceros as svc_terceros
from .contabilidad import (NOMBRES_TIPO, PREFIJOS, RESERVADOS, TC_FUENTES, Rechazo, canonica, contabilizar, huella_propuesta,
                           proponer_contrapartida)
from .originales import celda_csv, leer_carga
from .models import Cuenta, Poliza, PolizaLinea, Rubro, Tercero, TerceroRol
from .views import _base

MONEDA_BASE = "MXN"


def _error(request, e):
    messages.error(request, f"{e.codigo} · {e.mensaje}")


# ════════════════════════════════════════════════════════════════════════════════ M02 · Cuentas
def _filtrar_cuentas(cuentas_, q):
    digitos = re.sub(r"[\s.\-]", "", q)
    if digitos.isdigit():
        return [c for c in cuentas_ if c.codigo.replace("-", "").startswith(digitos)]
    n = catalogo._sin_acentos(q)
    return [c for c in cuentas_ if n in catalogo._sin_acentos(c.nombre)]


@requiere("ver")
def cuentas(request, rfc, periodo):
    ctx = request.contexto
    if request.method == "POST":
        P, accion = request.POST, request.POST.get("accion")
        try:
            if accion == "plantilla":
                n = catalogo.aplicar_plantilla(P.get("plantilla", "base"))
                messages.success(request, f"Plantilla aplicada: {n} cuentas y mapa de rubros v1 en borrador.")
            elif accion == "alta":
                c = catalogo.crear_cuenta(codigo=P.get("codigo"), nombre=P.get("nombre"), tipo=P.get("tipo") or None,
                                          naturaleza=P.get("naturaleza") or None, agrupador_sat=P.get("agrupador_sat", "").strip() or None,
                                          clase_flujo=P.get("clase_flujo") or None, afectable=P.get("acumulativa") != "1",
                                          rubro_b3=P.get("rubro_b3") or None, rubro_b3_2028=P.get("rubro_b3_2028") or None)
                messages.success(request, f"Cuenta {c.codigo} {c.nombre} dada de alta"
                                          + (" · pendiente de mapeo." if c.pendiente_mapeo else "."))
            elif accion == "importar":
                archivo = request.FILES.get("archivo")
                if archivo is None:
                    raise catalogo.ErrorCatalogo("CAT-2", "Elige el archivo del catálogo (CSV o Excel).")
                r = catalogo.importar_contpaqi(archivo.name, leer_carga(archivo) or b"")
                messages.success(request, f"{archivo.name}: {len(r['creadas'])} cuentas importadas, {len(r['aisladas'])} filas aisladas.")
                for fila, codigo, motivo in r["aisladas"][:30]:
                    messages.error(request, f"Fila {fila} · {codigo or '(sin código)'}: {motivo}")
            elif accion == "aprobar_mapa":
                v = catalogo.aprobar_mapa()
                messages.success(request, f"Mapa de rubros v{v.version} aprobado.")
            elif accion == "funcion":
                f = preparacion.definir_funcion(P.get("funcion"), P.get("cuenta"), P.get("fuente"))
                messages.success(request, f"{preparacion.nombre_funcion(f.funcion)}: {f.cuenta_id} (v{f.version}). "
                                          f"Las propuestas sin validar se prepararon de nuevo.")
            elif accion == "funciones_plantilla":
                faltantes = preparacion.funciones_de_plantilla_faltantes()
                for funcion, cuenta_ in faltantes:
                    preparacion.definir_funcion(funcion, cuenta_, "Plantilla «base»")
                messages.success(request, f"{len(faltantes)} cuentas de función tomadas de la plantilla.")
            else:
                return HttpResponseBadRequest("Acción no reconocida.")
        except catalogo.ErrorCatalogo as e:
            _error(request, e)
        return redirect("libro:cuentas", rfc=rfc, periodo=periodo)

    q = request.GET.get("q", "").strip()
    todas = list(Cuenta.objects.all())
    lista = _filtrar_cuentas(todas, q) if q else todas
    efectivos = catalogo.rubros_efectivos()
    nombres = dict(Rubro.objects.values_list("clave", "nombre"))
    for c in lista:
        r = efectivos.get(c.codigo)
        c.rubro, c.rubro_2028 = (nombres.get(r[0]), nombres.get(r[1])) if r else (None, None)
    sin_mapa = [c for c in todas if c.afectable and c.estado == "activa" and c.codigo not in efectivos]
    return render(request, "libro/cuentas.html", _base(
        request, q=q, cuentas=lista, total=len(todas), sin_mapa=sin_mapa, mapa=catalogo.mapa_vigente(),
        rubros_b3=Rubro.objects.filter(presentacion="B3"), rubros_2028=Rubro.objects.filter(presentacion="B3_2028"),
        tipos=catalogo.TIPOS, naturalezas=catalogo.NATURALEZAS, clases_flujo=catalogo.CLASES_FLUJO,
        puede_crear=puede(ctx.rol, "crear_cuenta"), puede_mantener=puede(ctx.rol, "mantener_catalogo"),
        puede_aprobar=puede(ctx.rol, "aprobar_mapa"),
        funciones=[dict(f=f, nombre=preparacion.nombre_funcion(f.funcion)) for f in preparacion.funciones().values()],
        funciones_faltantes=preparacion.funciones_de_plantilla_faltantes()))


@requiere("ver")
def cuenta(request, rfc, periodo, codigo):
    ctx = request.contexto
    c = Cuenta.objects.filter(codigo=codigo).first()
    if c is None:
        raise Http404("La cuenta no existe en esta empresa.")
    if request.method == "POST":
        P, accion = request.POST, request.POST.get("accion")
        try:
            if accion == "renombrar":
                catalogo.renombrar_cuenta(codigo, P.get("nombre"))
                messages.success(request, "Nombre actualizado.")
            elif accion == "inactivar":
                catalogo.cambiar_estado_cuenta(codigo, False)
                messages.success(request, f"{codigo} inactivada: conserva su historia y ya no recibe pólizas.")
            elif accion == "reactivar":
                catalogo.cambiar_estado_cuenta(codigo, True)
                messages.success(request, f"{codigo} reactivada.")
            elif accion == "clase_flujo":
                x = catalogo.cambiar_clase_flujo(codigo, P.get("clase_flujo"), P.get("motivo"))
                messages.success(request, f"{codigo}: clase de flujo «{x.clase_flujo}». El flujo de efectivo se presenta con ella desde ahora; "
                                          "lo emitido sigue congelado.")
            elif accion == "rubro":
                v = catalogo.asignar_rubro(codigo, P.get("rubro_b3"), P.get("rubro_b3_2028"), P.get("motivo") or "Cambio de rubro")
                messages.success(request, f"Rubro asignado en el mapa v{v.version} (borrador): falta que el contador lo apruebe.")
            elif accion == "borrar":
                catalogo.borrar_cuenta(codigo)
            else:
                return HttpResponseBadRequest("Acción no reconocida.")
        except catalogo.ErrorCatalogo as e:
            _error(request, e)
        return redirect("libro:cuenta", rfc=rfc, periodo=periodo, codigo=codigo)
    efectivo = catalogo.rubro_efectivo(codigo)
    nombres = dict(Rubro.objects.values_list("clave", "nombre"))
    return render(request, "libro/cuenta.html", _base(
        request, c=c, hijas=Cuenta.objects.filter(padre_id=codigo), rubro=efectivo,
        rubro_nombres=(nombres.get(efectivo[0]), nombres.get(efectivo[1])) if efectivo else None,
        saldo=consultas.saldo(codigo), con_movimientos=PolizaLinea.objects.filter(cuenta__codigo__startswith=consultas.prefijo(codigo)).exists(),
        tercero=svc_terceros.tercero_de_subcuenta(codigo), mapa=catalogo.mapa_vigente(),
        rubros_b3=Rubro.objects.filter(presentacion="B3"), rubros_2028=Rubro.objects.filter(presentacion="B3_2028"),
        puede_mantener=puede(ctx.rol, "mantener_catalogo")))


def _datos_cuenta(c):
    tr = TerceroRol.objects.filter(subcuenta_id=c.codigo).select_related("tercero").first()
    return dict(codigo=c.codigo, nombre=c.nombre, moneda=c.moneda, afectable=c.afectable, estado=c.estado,
                tercero=tr.tercero.nombre if tr else "")


@requiere("ver")
@require_GET
def cuentas_f3(request, rfc, periodo):
    """F3 · Buscador de cuentas afectables por código o nombre. Devuelve el fragmento de resultados."""
    q = request.GET.get("q", "").strip()
    return render(request, "libro/_f3.html", {"cuentas": catalogo.buscar_cuentas(q, solo_afectables=True, limite=25), "q": q})


@requiere("ver")
@require_GET
def cuenta_consulta(request, rfc, periodo):
    """Nombre y moneda de una cuenta al salir del campo en la captura."""
    try:
        codigo = catalogo.normalizar_codigo(request.GET.get("codigo", ""))
    except catalogo.ErrorCatalogo as e:
        return JsonResponse({"ok": False, "mensaje": e.mensaje})
    c = Cuenta.objects.filter(codigo=codigo).first()
    if c is None or not c.afectable or c.estado != "activa":
        return JsonResponse({"ok": False, "codigo": codigo, "mensaje": "No existe, es acumulativa o está inactiva."})
    return JsonResponse(dict(ok=True, **_datos_cuenta(c)))


# ════════════════════════════════════════════════════════════════════════════════ M03 · Terceros
@requiere("ver")
def terceros(request, rfc, periodo):
    ctx = request.contexto
    rol = request.GET.get("rol") if request.GET.get("rol") in svc_terceros.ROLES else None
    if request.method == "POST":
        P = request.POST
        try:
            t = svc_terceros.alta_tercero(rfc=P.get("rfc"), nombre=P.get("nombre"), roles=P.getlist("roles") or ["cliente"],
                                          alias=[a for a in [P.get("alias", "").strip()] if a],
                                          residencia=P.get("residencia") or "MEX", id_fiscal=P.get("id_fiscal"))
            messages.success(request, f"{t.nombre} dado de alta con " + ", ".join(f"{r.rol} {r.subcuenta_id}" for r in t.roles.all()) + ".")
            return redirect("libro:tercero", rfc=rfc, periodo=periodo, tercero_id=t.id)
        except svc_terceros.ErrorTercero as e:
            _error(request, e)
            if e.tercero is not None:
                return redirect("libro:tercero", rfc=rfc, periodo=periodo, tercero_id=e.tercero.id)
        return redirect(request.get_full_path())
    q = request.GET.get("q", "").strip()
    lista = svc_terceros.buscar_terceros(q, rol)
    ids = [t.id for t in lista]
    roles = {}
    for r in TerceroRol.objects.filter(tercero_id__in=ids):
        roles.setdefault(r.tercero_id, []).append(r)
    from . import diot
    for t in lista:
        t.sus_roles = roles.get(t.id, [])
        t.generico = svc_terceros.es_generico(t.rfc)
        # F15.9 · MA-13 · DIOT: lo capturado o, para un proveedor sin capturar, la sugerencia que se guarda con un clic.
        t.es_proveedor = any(r.rol == "proveedor" for r in t.sus_roles)
        t.diot = (dict(tipo_tercero=t.diot_tipo_tercero, tipo_operacion=t.diot_tipo_operacion) if t.diot_tipo_operacion
                  else diot.sugerencia(t) if t.es_proveedor else None)
    return render(request, "libro/terceros.html", _base(request, q=q, rol=rol, terceros=lista, roles=svc_terceros.ROLES,
                                                         puede_editar=puede(ctx.rol, "editar_terceros"),
                                                         puede_clasificar=puede(ctx.rol, "clasificar_tercero_diot"),
                                                         nombres_tercero=diot.TIPOS_TERCERO, nombres_operacion=diot.TIPOS_OPERACION))


@requiere("ver")
def tercero(request, rfc, periodo, tercero_id):
    ctx = request.contexto
    t = Tercero.objects.filter(pk=tercero_id).first()
    if t is None:
        raise Http404("El tercero no existe en esta empresa.")
    if request.method == "POST":
        P, accion = request.POST, request.POST.get("accion")
        try:
            if accion == "alias":
                svc_terceros.agregar_alias(t, P.get("alias"), P.get("tipo") or "alias")
                messages.success(request, "Alias agregado.")
            elif accion == "rol":
                r = svc_terceros.agregar_rol(t, P.get("rol"))
                messages.success(request, f"Rol {r.rol} con subcuenta {r.subcuenta_id}.")
                preparacion.actualizar_del_tercero(t)
            elif accion == "renombrar":
                svc_terceros.renombrar_tercero(t, P.get("nombre"))
                messages.success(request, "Razón social actualizada; la anterior queda en el historial.")
            elif accion == "estado":
                svc_terceros.cambiar_estado_tercero(t, P.get("estado"))
                messages.success(request, "Estado actualizado.")
                preparacion.actualizar_del_tercero(t)
            else:
                return HttpResponseBadRequest("Acción no reconocida.")
        except svc_terceros.ErrorTercero as e:
            _error(request, e)
        return redirect("libro:tercero", rfc=rfc, periodo=periodo, tercero_id=t.id)
    sus_roles = list(t.roles.select_related("subcuenta"))
    for r in sus_roles:
        r.saldo = consultas.saldo(r.subcuenta_id)
    return render(request, "libro/tercero.html", _base(
        request, t=t, sus_roles=sus_roles, alias=t.alias.all(), generico=svc_terceros.es_generico(t.rfc),
        roles_libres=[r for r in svc_terceros.ROLES if r not in {x.rol for x in sus_roles}],
        puede_editar=puede(ctx.rol, "editar_terceros"), puede_corregir=puede(ctx.rol, "corregir_terceros")))


# ════════════════════════════════════════════════════════════════════════════════ M05 · Pólizas
CLAVES_LINEA = ("cuenta", "debe", "haber", "concepto", "sucursal", "moneda", "importe_original", "tipo_cambio", "tc_fuente", "documento")


def _importe_texto(v):
    return re.sub(r"[\s$]", "", str(v or ""))          # la coma no se quita: contabilizar() decide si es un separador de miles válido


def _tipos_para(rol):
    # La valuación no se captura a mano: nace de «Dólares · Valuación» con su partida y su tipo de cierre (DEC-37).
    return [(t, NOMBRES_TIPO[t]) for t in PREFIJOS if t != "valuacion" and (t not in RESERVADOS or puede(rol, "contabilizar_reservada"))]


def _propuesta_del_formulario(request, periodo):
    """Arma la propuesta con lo capturado. No valida: eso es trabajo de contabilizar()."""
    P = request.POST
    clave = P.get("clave", "")
    campos = {k: P.getlist(k) for k in ("cuenta", "concepto_linea", "debe", "haber", "sucursal", "importe_original", "tipo_cambio", "tc_fuente")}

    def campo(nombre, i):
        return campos[nombre][i].strip() if i < len(campos[nombre]) else ""

    lineas = []
    monedas = dict(Cuenta.objects.values_list("codigo", "moneda"))
    for i in range(len(campos["cuenta"])):
        cta, debe, haber = campo("cuenta", i), _importe_texto(campo("debe", i)), _importe_texto(campo("haber", i))
        if not cta and not debe and not haber:
            continue
        try:
            cta = catalogo.normalizar_codigo(cta)
        except catalogo.ErrorCatalogo:
            pass                                    # se conserva como se escribió: C06 lo explica
        l = dict(cuenta=cta, debe=debe or "0", haber=haber or "0", concepto=campo("concepto_linea", i))
        if campo("sucursal", i):
            l["sucursal"] = campo("sucursal", i)
        moneda = monedas.get(cta, MONEDA_BASE)
        if moneda != MONEDA_BASE:
            l.update(moneda=moneda, importe_original=_importe_texto(campo("importe_original", i)) or None,
                     tipo_cambio=_importe_texto(campo("tipo_cambio", i)) or None, tc_fuente=campo("tc_fuente", i) or None)
        lineas.append(l)
    tipo = P.get("tipo", "diario")
    origen = clave.rsplit("|", 1)[-1] or "sin-clave"
    evento = dict(tipo="APERTURA", origen=periodo, version=1, referencia="Apertura") if tipo == "apertura" \
        else dict(tipo="MANUAL", origen=origen, version=1, referencia="")
    return dict(tipo=tipo, fecha=P.get("fecha", ""), concepto=" ".join(P.get("concepto", "").split()),
                evidencia=" ".join(P.get("evidencia", "").split()), evento=evento, lineas=lineas), clave


def _propuesta_del_json(texto):
    """Propuesta que viaja en la ficha. Sólo se aceptan las claves de una póliza manual o de una contrapartida."""
    try:
        d = json.loads(texto)
        assert isinstance(d, dict) and isinstance(d.get("lineas"), list) and isinstance(d.get("evento"), dict)
    except Exception:
        return None
    p = {k: d.get(k) for k in ("tipo", "fecha", "concepto", "evidencia")}
    p["evento"] = {k: d["evento"].get(k) for k in ("tipo", "origen", "version", "referencia")}
    p["lineas"] = [{k: l[k] for k in CLAVES_LINEA if k in l} for l in d["lineas"] if isinstance(l, dict)]
    if d.get("revierte_a") is not None:
        p["revierte_a"] = d["revierte_a"]
    return p


def _lineas_para_pantalla(p, minimo=0):
    """Líneas de la propuesta con nombre de cuenta y tercero, para mostrarlas o volver a editarlas."""
    codigos = [l.get("cuenta") for l in p.get("lineas", [])]
    cuentas_ = {c.codigo: c for c in Cuenta.objects.filter(codigo__in=[c for c in codigos if c])}
    de_tercero = {r.subcuenta_id: r.tercero.nombre for r in TerceroRol.objects.filter(subcuenta_id__in=cuentas_).select_related("tercero")}
    out = []
    for l in canonica(p)["lineas"]:
        c = cuentas_.get(l["cuenta"])
        out.append(dict(l, nombre=c.nombre if c else "", existe=bool(c and c.afectable), tercero=de_tercero.get(l["cuenta"], ""),
                        extranjera=l["moneda"] != MONEDA_BASE,
                        debe_txt="" if l["debe"] in ("0.00", "0") else l["debe"], haber_txt="" if l["haber"] in ("0.00", "0") else l["haber"]))
    while len(out) < minimo:
        out.append(dict(cuenta="", nombre="", concepto="", debe_txt="", haber_txt="", sucursal=None, extranjera=False,
                        importe_original=None, tipo_cambio=None, tc_fuente=None, tercero=""))
    return out


def _totales(p):
    from decimal import Decimal, InvalidOperation
    cargos = abonos = Decimal("0.00")
    try:
        for l in canonica(p)["lineas"]:
            cargos += Decimal(l["debe"])
            abonos += Decimal(l["haber"])
    except (InvalidOperation, TypeError, ValueError):
        return None, None, None
    return cargos, abonos, cargos - abonos


def _fecha_sugerida(periodo):
    ini, fin = consultas.limites(periodo)
    hoy = timezone.localdate()
    return hoy if ini <= hoy <= fin else fin


def _pantalla_captura(request, p, clave, rechazo=None, status=200):
    ctx = request.contexto
    return render(request, "libro/poliza_captura.html", _base(
        request, p=p, clave=clave, lineas=_lineas_para_pantalla(p, minimo=4), tipos=_tipos_para(ctx.rol), rechazo=rechazo,
        varias_sucursales=len(_base(request)["sucursales"]) > 1, tc_fuentes=[f for f in TC_FUENTES if f != "libros"]), status=status)


def _pantalla_ficha(request, p, clave, rechazo=None, status=200):
    cargos, abonos, diferencia = _totales(p)
    try:
        fecha_txt = date.fromisoformat(str(p.get("fecha"))).strftime("%d/%m/%Y")
    except ValueError:
        fecha_txt = str(p.get("fecha") or "—")
    return render(request, "libro/poliza_ficha.html", _base(
        request, p=p, clave=clave, fecha_txt=fecha_txt, huella=huella_propuesta(p), propuesta_json=json.dumps(p, ensure_ascii=False),
        lineas=_lineas_para_pantalla(p), cargos=cargos, abonos=abonos, diferencia=diferencia,
        lista=diferencia is not None and diferencia == 0 and cargos > 0, efecto=consultas.efecto_esperado(p.get("lineas", [])),
        tipo_nombre=NOMBRES_TIPO.get(p.get("tipo"), p.get("tipo")), rechazo=rechazo), status=status)


@requiere("contabilizar")
def poliza_nueva(request, rfc, periodo):
    """B-23 · Captura manual. GET: hoja en blanco con su clave. POST: arma la propuesta y muestra su ficha."""
    ctx = request.contexto
    if request.method == "POST":
        if request.POST.get("accion") == "editar":              # regresa de la ficha a la captura, con lo capturado
            p = _propuesta_del_json(request.POST.get("propuesta", ""))
            if p is None:
                return HttpResponseBadRequest("Propuesta ilegible.")
            return _pantalla_captura(request, p, request.POST.get("clave", ""))
        p, clave = _propuesta_del_formulario(request, periodo)
        return _pantalla_ficha(request, p, clave)
    p = dict(tipo="diario", fecha=_fecha_sugerida(periodo).isoformat(), concepto="", evidencia="",
             evento=dict(tipo="MANUAL", origen="", version=1, referencia=""), lineas=[])
    return _pantalla_captura(request, p, f"{ctx.rfc}|MANUAL|{uuid.uuid4()}")


def _es_captura_propia(p, clave, rfc):
    """El evento que viaja en la ficha es el que esta pantalla arma: MANUAL, APERTURA o REVERSION, con su clave."""
    ev, partes = p["evento"], str(clave).split("|")
    # El RFC dueño de la clave lo comprueba contabilizar() (C02): aquí sólo se mira que el evento sea de esta pantalla.
    if p.get("revierte_a") is not None:
        return (ev.get("tipo") == "REVERSION" and str(ev.get("origen")) == str(p["revierte_a"])
                and partes[1:] == ["REVERSION", str(p["revierte_a"])])
    if len(partes) != 3 or partes[1] != "MANUAL" or not partes[2]:
        return False
    if p.get("tipo") == "apertura":
        return ev.get("tipo") == "APERTURA"
    return ev.get("tipo") == "MANUAL" and str(ev.get("origen")) == partes[2]


@requiere("contabilizar")
@require_POST
def poliza_validar(request, rfc, periodo):
    """Una decisión humana sobre UNA ficha visible → contabilizar(). El rechazo regresa con código, cifra y acción."""
    p = _propuesta_del_json(request.POST.get("propuesta", ""))
    if p is None:
        return HttpResponseBadRequest("Propuesta ilegible.")
    clave = request.POST.get("clave", "")
    if not _es_captura_propia(p, clave, rfc):
        # Esta ruta sólo publica capturas manuales, la apertura y contrapartidas. Lo preparado (provisiones, cobros…)
        # se valida desde su propia ficha: aquí nadie le pone a mano el evento de otro origen.
        registrar("CONTABILIZAR_DENEGADO", {"motivo": "evento ajeno a la captura manual", "evento": str(p["evento"].get("tipo"))[:40]})
        return HttpResponseBadRequest("La ficha no corresponde a una captura manual.")
    try:
        r = contabilizar(p, clave_idem=clave, huella_vista=request.POST.get("huella_vista", ""), rfc_ruta=rfc, periodo=periodo)
    except Rechazo as e:
        if p.get("revierte_a") is not None:
            return _pantalla_ficha(request, p, clave, rechazo=e, status=422)
        return _pantalla_captura(request, p, clave, rechazo=e, status=422)
    if r.nuevo:
        messages.success(request, f"Póliza {r.folio} publicada.")
    elif r.identica:
        messages.info(request, f"{r.folio}: esta póliza ya estaba publicada; 0 efectos.")
    else:
        messages.warning(request, f"{r.folio} ya estaba publicada con esta misma captura; lo que enviaste ahora es distinto y NO se "
                                  f"registró. Si falta una póliza, captúrala como nueva.")
    return redirect("libro:poliza", rfc=rfc, periodo=periodo, poliza_id=r.poliza_id)


@requiere("ver")
def poliza(request, rfc, periodo, poliza_id):
    ctx = request.contexto
    p = Poliza.objects.filter(pk=poliza_id).select_related("revierte_a", "fuente").first()
    if p is None:
        raise Http404("La póliza no existe en esta empresa.")
    lineas = list(p.lineas.select_related("cuenta", "tercero").order_by("renglon"))
    cargos = sum((l.debe for l in lineas), consultas.CERO)
    contrapartida = Poliza.objects.filter(revierte_a=p.id).first()
    from . import sucursales, views_consultas
    asignaciones = sucursales.asignaciones_de(lineas)
    for l in lineas:
        l.asignacion = asignaciones.get(l.id)
    return render(request, "libro/poliza.html", _base(
        request, p=p, lineas=lineas, cargos=cargos, abonos=sum((l.haber for l in lineas), consultas.CERO),
        soportes=views_consultas.soportes(request, p, lineas), lleva_sucursales=sucursales.activa(p.fecha_economica),
        evento=getattr(p, "evento", None), contrapartida=contrapartida, afecta=getattr(p, "periodo_anterior", None), tipo_nombre=NOMBRES_TIPO.get(p.tipo, p.tipo),
        documentos=p.documentos.all(), aplicaciones=p.aplicaciones.select_related("documento"),
        fecha_sugerida=_fecha_sugerida(periodo).isoformat(),
        puede_revertir=puede(ctx.rol, "contabilizar_reservada") and contrapartida is None))


@requiere("contabilizar_reservada")
@require_POST
def poliza_contrapartida(request, rfc, periodo, poliza_id):
    """A16 · Lo publicado no se edita: el contador propone la contrapartida y la valida desde su ficha."""
    ctx = request.contexto
    original = Poliza.objects.filter(pk=poliza_id).first()
    if original is None:
        raise Http404("La póliza no existe en esta empresa.")
    motivo = " ".join(request.POST.get("motivo", "").split())
    if not motivo:
        messages.error(request, "Indica el motivo de la contrapartida: queda en la póliza y en la bitácora.")
        return redirect("libro:poliza", rfc=rfc, periodo=periodo, poliza_id=poliza_id)
    try:
        fecha = date.fromisoformat(request.POST.get("fecha", ""))
    except ValueError:
        fecha = _fecha_sugerida(periodo)
    p = proponer_contrapartida(original, fecha, motivo)
    p = _propuesta_del_json(json.dumps(canonica(p)))           # misma forma que viajará en la ficha
    return _pantalla_ficha(request, p, f"{ctx.rfc}|REVERSION|{original.id}")


# ════════════════════════════════════════════════════════════════════════════════ M11 · Auxiliares y balanza
def _nivel(request):
    try:
        n = int(request.GET.get("nivel", 1))
    except ValueError:
        n = 1
    return n if n in consultas.NIVELES else 1


@requiere("ver")
def balanza(request, rfc, periodo):
    nivel = _nivel(request)
    from . import recorrido
    return render(request, "libro/balanza.html", _base(request, b=consultas.balanza(periodo, nivel), nivel=nivel, niveles=consultas.NIVELES,
                                                        hay_catalogo=Cuenta.objects.exists(), diferencias=consultas.verificar_saldos(),
                                                        midiendo=recorrido.en_curso(), mediciones=recorrido.recientes(5),
                                                        meta=recorrido.resumen()))


@requiere("exportar")
def exportar_balanza(request, rfc, periodo):
    """Exportación con RFC en el nombre y en el contenido, y con los filtros aplicados (V-42)."""
    ctx = request.contexto
    nivel = _nivel(request)
    b = consultas.balanza(periodo, nivel)
    buf = io.StringIO()
    w = csv.writer(buf)
    ahora = timezone.localtime()
    for linea in (f"RFC: {ctx.rfc}", f"Razón social: {ctx.empresa.razon_social}", f"Periodo: {periodo}", f"Filtros: nivel={nivel}",
                  f"Generado: {ahora:%Y-%m-%d %H:%M} por {ctx.nombre_usuario}"):
        w.writerow([f"# {linea}"])
    w.writerow(["cuenta", "nombre", "saldo_inicial", "debe", "haber", "saldo_final"])
    for r in b.renglones:
        w.writerow([r.corto, celda_csv(r.nombre), r.inicial, r.debe, r.haber, r.final])
    w.writerow(["TOTALES", "deudor = acreedor", f"{b.inicial_d} = {b.inicial_a}", b.debe, b.haber, f"{b.final_d} = {b.final_a}"])
    registrar("EXPORTACION", {"reporte": "balanza", "filtros": {"periodo": periodo, "nivel": nivel}, "renglones": len(b.renglones)})
    resp = HttpResponse(buf.getvalue().encode("utf-8-sig"), content_type="text/csv; charset=utf-8")
    resp["Content-Disposition"] = f'attachment; filename="balanza_{ctx.rfc}_{periodo}_n{nivel}_{ahora:%Y%m%d_%H%M}.csv"'
    return resp
