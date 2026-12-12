"""F05 · Consultas (M09, M11): búsqueda universal, diario con filtros guardables, auxiliar a una fecha y soporte.

Todo es lectura sobre lo publicado. La empresa y el periodo salen de la ruta; los filtros, el orden y la fecha de
corte viajan en la cadena de consulta, así que «atrás» (Alt+←) devuelve la misma vista. Exportar imprime los
filtros activos, el rango, la moneda y el RFC.
"""
import csv
import hashlib
import io
from datetime import date

from django.contrib import messages
from django.http import Http404, HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from despacho.bitacora import registrar
from despacho.permisos import puede, requiere

from . import busqueda, cartera, catalogo, consultas, filtros, recorrido, soporte, sucursales
from . import terceros as svc_terceros
from .contabilidad import NOMBRES_TIPO, PREFIJOS
from .models import Cuenta, FuenteArchivo, Moneda, Sucursal
from .originales import celda_csv, ruta_absoluta
from .views import _base

SIN_SUCURSAL = "-"


def _fecha(texto):
    try:
        return date.fromisoformat(str(texto or "").strip())
    except ValueError:
        return None


def _encabezado_csv(w, ctx, periodo, filtros_txt, extra=()):
    ahora = timezone.localtime()
    for linea in (f"RFC: {ctx.rfc}", f"Razón social: {ctx.empresa.razon_social}", f"Periodo: {periodo}", *extra,
                  f"Filtros: {filtros_txt or '(ninguno)'}", f"Generado: {ahora:%Y-%m-%d %H:%M} por {ctx.nombre_usuario}"):
        w.writerow([f"# {linea}"])
    return ahora


# ════════════════════════════════════════════════════════════════════════════════ F05.1 · Búsqueda universal «/»
@requiere("buscar")
def buscar(request, rfc, periodo):
    """Búsqueda universal (M09) limitada al RFC de la ruta: folio, UUID, importe con y sin IVA, RFC y texto."""
    r = busqueda.buscar(request.GET.get("q", ""), rol=request.contexto.rol)
    return render(request, "libro/buscar.html", _base(
        request, q=r.q, r=r, originales=r.originales, eventos=r.eventos, polizas=r.polizas, cuentas=r.cuentas, terceros=r.terceros,
        documentos=r.documentos, cartera=r.cartera, movimientos=r.movimientos, limite=busqueda.LIMITE))


# ════════════════════════════════════════════════════════════════════════════════ M05/M09 · Diario con filtros
ETIQUETAS = {"tipo": "Tipo", "q": "Texto", "tercero": "Tercero", "cuenta": "Cuenta", "sucursal": "Sucursal", "moneda": "Moneda",
             "desde": "Desde", "hasta": "Hasta", "importe": "Importe", "orden": "Orden"}


def _filtros_diario(request, periodo):
    """Lee y valida los filtros de la ruta. Devuelve (argumentos para consultas.diario, activos, consulta canónica, avisos).

    `cliente=` y `proveedor=` son sinónimos de `tercero=` (la ruta de ejemplo de A49: …/polizas?cliente=SASB).
    Un filtro ilegible no se aplica y se avisa: nunca se muestra «todo» en silencio como si se hubiera filtrado.
    """
    G = request.GET
    ini, fin = consultas.limites(periodo)
    # El valor que se aplica es el mismo que se muestra, se exporta y se guarda: sin caracteres de control y de 80 a lo más.
    crudo = {k: filtros.recortar(G.get(k, "")) for k in filtros.PANTALLAS["polizas"]}
    crudo["tercero"] = crudo["tercero"] or filtros.recortar(G.get("cliente") or G.get("proveedor") or "")
    kw, avisos, textos = {}, [], {}
    if crudo["tipo"]:
        if crudo["tipo"] in PREFIJOS:
            kw["tipo"], textos["tipo"] = crudo["tipo"], NOMBRES_TIPO[crudo["tipo"]]
        else:
            avisos.append(f"Tipo de póliza «{crudo['tipo']}» desconocido: no se aplicó.")
    if crudo["q"]:
        kw["q"] = textos["q"] = crudo["q"]
    if crudo["tercero"]:
        kw["tercero"] = textos["tercero"] = crudo["tercero"]
    if crudo["cuenta"]:
        try:
            kw["cuenta"] = textos["cuenta"] = catalogo.normalizar_codigo(crudo["cuenta"])
        except catalogo.ErrorCatalogo:
            avisos.append(f"Cuenta «{crudo['cuenta']}» ilegible: no se aplicó.")
    if crudo["sucursal"]:
        codigo = crudo["sucursal"].upper()
        if codigo == SIN_SUCURSAL:
            kw["sucursal"], textos["sucursal"] = SIN_SUCURSAL, sucursales.POR_ASIGNAR
        elif Sucursal.objects.filter(codigo=codigo).exists():
            kw["sucursal"] = textos["sucursal"] = codigo
        else:
            avisos.append(f"La sucursal «{crudo['sucursal']}» no existe en esta empresa: no se aplicó.")
    if crudo["moneda"]:
        codigo = crudo["moneda"].upper()
        if Moneda.objects.filter(codigo=codigo).exists():
            kw["moneda"] = textos["moneda"] = codigo
        else:
            avisos.append(f"La moneda «{crudo['moneda']}» no está habilitada en esta empresa: no se aplicó.")
    for k in ("desde", "hasta"):
        if crudo[k]:
            f = _fecha(crudo[k])
            if f is None or not (ini <= f <= fin):
                avisos.append(f"«{ETIQUETAS[k]} {crudo[k]}» no es una fecha de {periodo}: no se aplicó. Para otro mes cambia el periodo de la ruta.")
            else:
                kw[k], textos[k] = f, f"{f:%d/%m/%Y}"
    if crudo["importe"]:
        v = busqueda.como_importe(crudo["importe"])
        if v is None:
            avisos.append(f"«{crudo['importe']}» no es un importe: no se aplicó.")
        else:
            kw["importe"], textos["importe"] = v, f"{v:,.2f}"
    if crudo["orden"] and crudo["orden"] != "fecha":           # «fecha» es el orden por omisión: no es un filtro activo
        if crudo["orden"] in consultas.ORDENES:
            kw["orden"], textos["orden"] = crudo["orden"], consultas.ORDENES[crudo["orden"]]
        else:
            avisos.append(f"Orden «{crudo['orden']}» desconocido: se usó la fecha.")
    valores = {k: (v.isoformat() if isinstance(v, date) else str(v)) for k, v in kw.items()}
    consulta = filtros.canonica("polizas", valores.items())
    activos = []
    for k in filtros.PANTALLAS["polizas"]:
        if k in kw:
            sin = filtros.canonica("polizas", [(a, b) for a, b in valores.items() if a != k])
            activos.append(dict(clave=k, etiqueta=ETIQUETAS[k], texto=textos[k], sin="?" + sin if sin else "?"))
    return kw, activos, consulta, avisos, valores


def _texto_filtros(activos):
    return "; ".join(f"{a['etiqueta']}={a['texto']}" for a in activos)


@requiere("ver")
def polizas(request, rfc, periodo):
    """Diario del periodo con filtros visibles (M09). Todo lo que acota la lista está en la ruta y se ve en pantalla."""
    ctx = request.contexto
    kw, activos, consulta, avisos, valores = _filtros_diario(request, periodo)
    for a in avisos:
        messages.warning(request, a)
    lista = consultas.diario(periodo, **kw)
    cargos, abonos = consultas.totales_diario(lista)
    return render(request, "libro/polizas.html", _base(
        request, polizas=lista, tipo=kw.get("tipo"), q=kw.get("q", ""), f=valores, activos=activos, consulta=consulta,
        tipos=[(t, NOMBRES_TIPO[t]) for t in PREFIJOS], ordenes=list(consultas.ORDENES.items()), cargos=cargos, abonos=abonos,
        monedas=list(Moneda.objects.order_by("codigo").values_list("codigo", flat=True)),
        guardados=filtros.del_rol("polizas"), puede_guardar=puede(ctx.rol, "guardar_filtro"),
        hay_catalogo=Cuenta.objects.exists(), puede_contabilizar=puede(ctx.rol, "contabilizar")))


@requiere("exportar")
def exportar_polizas(request, rfc, periodo):
    """Exportación del diario: respeta rango, moneda y RFC, e imprime los filtros activos (M09 · V-42)."""
    ctx = request.contexto
    kw, activos, consulta, _, _ = _filtros_diario(request, periodo)
    lista = consultas.diario(periodo, **kw)
    ini, fin = consultas.limites(periodo)
    buf = io.StringIO()
    w = csv.writer(buf)
    fuera = [p for p in lista if p.fecha_economica < kw.get("desde", ini)]      # la apertura del último día del mes anterior
    ahora = _encabezado_csv(w, ctx, periodo, _texto_filtros(activos), extra=(
        f"Rango: {kw.get('desde', ini):%Y-%m-%d} a {kw.get('hasta', fin):%Y-%m-%d}",
        f"Moneda: importes en {ctx.empresa.moneda_registro}" + (f"; sólo pólizas con líneas en {kw['moneda']}" if kw.get("moneda") else "")))
    for p in fuera:
        w.writerow([f"# Fuera del rango: incluye además la apertura {p.folio} del {p.fecha_economica:%Y-%m-%d} (saldos iniciales). "
                    "En la balanza va en el saldo inicial, no en los movimientos del periodo: los totales de este archivo la suman."])
    sin_suc = [l for p in lista for l in p.lineas.all() if not l.sucursal]
    asignadas = sucursales.asignaciones_de(sin_suc) if sin_suc and sucursales.activa() else {}
    w.writerow(["poliza", "fecha", "tipo", "concepto", "cuenta", "nombre", "sucursal", "documento", "moneda", "importe_original",
                "tipo_cambio", "debe", "haber"])
    n = 0
    for p in lista:
        for l in p.lineas.all():
            w.writerow([p.folio, p.fecha_economica.isoformat(), p.tipo, celda_csv(p.concepto), l.cuenta_id, celda_csv(l.cuenta.nombre),
                        l.sucursal or (f"asignada: {asignadas[l.id].texto}" if l.id in asignadas else ""), celda_csv(l.documento or ""),
                        l.moneda, l.importe_original if l.importe_original is not None else "",
                        l.tipo_cambio if l.tipo_cambio is not None else "", l.debe, l.haber])
            n += 1
    cargos, abonos = consultas.totales_diario(lista)
    w.writerow(["TOTALES", "", "", f"{len(lista)} pólizas", "", "", "", "", "", "", "", cargos, abonos])
    registrar("EXPORTACION", {"reporte": "polizas", "filtros": {"periodo": periodo, "consulta": consulta}, "renglones": n})
    resp = HttpResponse(buf.getvalue().encode("utf-8-sig"), content_type="text/csv; charset=utf-8")
    resp["Content-Disposition"] = f'attachment; filename="polizas_{ctx.rfc}_{periodo}_{ahora:%Y%m%d_%H%M}.csv"'
    return resp


@requiere("guardar_filtro")
@require_POST
def filtro_guardar(request, rfc, periodo):
    pantalla = request.POST.get("pantalla", "polizas")
    try:
        f = filtros.guardar(pantalla, request.POST.get("nombre"), request.POST.get("consulta"))
        messages.success(request, f"Filtro «{f.nombre}» guardado para {request.contexto.rol}. No guarda empresa ni periodo: se aplica al que tengas abierto.")
        consulta = f.consulta
    except catalogo.ErrorCatalogo as e:
        messages.error(request, f"{e.codigo} · {e.mensaje}")
        consulta = filtros.de_texto(pantalla, request.POST.get("consulta")) if pantalla in filtros.PANTALLAS else ""
    destino = redirect("libro:mayor" if pantalla == "auxiliar" else "libro:polizas", rfc=rfc, periodo=periodo)
    destino["Location"] += "?" + consulta if consulta else ""
    return destino


@requiere("guardar_filtro")
@require_POST
def filtro_retirar(request, rfc, periodo, filtro_id):
    try:
        f = filtros.retirar(filtro_id)
        messages.success(request, f"Filtro «{f.nombre}» retirado.")
        pantalla = f.pantalla
    except catalogo.ErrorCatalogo as e:
        messages.error(request, f"{e.codigo} · {e.mensaje}")
        pantalla = "polizas"
    return redirect("libro:mayor" if pantalla == "auxiliar" else "libro:polizas", rfc=rfc, periodo=periodo)


# ════════════════════════════════════════════════════════════════════════════════ F05.2 · Auxiliar a una fecha
def _filtros_auxiliar(request, periodo):
    """(código, desde, hasta, sucursal, moneda, al, avisos). `al` = saldo a una fecha: corta ahí y arranca el mes de esa fecha."""
    G = request.GET
    ini, fin = consultas.limites(periodo)
    avisos = []
    al = _fecha(G.get("al"))
    if G.get("al") and al is None:
        avisos.append(f"«{G.get('al')}» no es una fecha: se muestra el periodo completo.")
    desde = _fecha(G.get("desde"))
    if G.get("desde") and desde is None:
        avisos.append(f"«{G.get('desde')}» no es una fecha: el auxiliar arranca el día 1.")
    hasta = al or fin
    if desde is None:
        desde = ini if ini <= hasta else hasta.replace(day=1)
    if desde > hasta:
        avisos.append("La fecha inicial es posterior a la de corte: el auxiliar arranca el día 1 del mes del corte.")
        desde = hasta.replace(day=1)
    suc = filtros.recortar(G.get("sucursal", "")).upper() or None
    if suc and suc != SIN_SUCURSAL and not Sucursal.objects.filter(codigo=suc).exists():
        avisos.append(f"La sucursal «{suc}» no existe en esta empresa: no se aplicó.")
        suc = None
    moneda = filtros.recortar(G.get("moneda", "")).upper() or None
    if moneda and not Moneda.objects.filter(codigo=moneda).exists():
        avisos.append(f"La moneda «{moneda}» no está habilitada en esta empresa: no se aplicó.")
        moneda = None
    return filtros.recortar(G.get("cuenta", "")), desde, hasta, suc, moneda, al, avisos


def _control(cuenta, hasta):
    """Σ documentos = cuenta de control (RQ-19), para una subcuenta de tercero o la cuenta de la que cuelgan."""
    pref = consultas.prefijo(cuenta.codigo)
    filas_ = [r for r in cartera.verificar_control(hasta) if r["cuenta"].startswith(pref)]
    if not filas_:
        return None
    return dict(filas=filas_, mayor=sum((r["mayor"] for r in filas_), consultas.CERO),
                documentos=sum((r["documentos"] for r in filas_), consultas.CERO), coincide=all(r["coincide"] for r in filas_))


@requiere("ver")
def mayor(request, rfc, periodo):
    """Mayor o auxiliar de una cuenta con saldo corrido; con `al=AAAA-MM-DD`, su saldo a esa fecha (M11)."""
    codigo, desde, hasta, suc, moneda, al, avisos = _filtros_auxiliar(request, periodo)
    for a in avisos:
        messages.warning(request, a)
    a = cuadre = control = None
    if codigo:
        try:
            a = consultas.auxiliar(codigo, desde, hasta, sucursal=suc, moneda=moneda)
        except (catalogo.ErrorCatalogo, Cuenta.DoesNotExist):
            messages.error(request, f"La cuenta «{codigo}» no existe en esta empresa.")
    if a is not None:
        if not a.cuenta.afectable:
            cuadre = consultas.cuadre_auxiliares(a.cuenta.codigo, hasta)
        control = _control(a.cuenta, hasta)
    con_movimientos = consultas.balanza(periodo, 3).renglones if a is None else []
    ini, fin = consultas.limites(periodo)
    consulta = ""
    if a is not None:
        consulta = filtros.canonica("auxiliar", [("cuenta", a.cuenta.codigo), ("desde", desde.isoformat() if desde != ini else ""),
                                                 ("al", al.isoformat() if al else ""), ("sucursal", suc or ""), ("moneda", moneda or "")])
    return render(request, "libro/mayor.html", _base(
        request, m=a, codigo=codigo, con_movimientos=con_movimientos, hay_catalogo=Cuenta.objects.exists(), al=al, desde=desde, hasta=hasta,
        suc=suc, moneda=moneda, cuadre=cuadre, control=control, consulta=consulta, periodo_completo=(desde, hasta) == (ini, fin),
        col_sucursal=bool(a and sucursales.activa() and a.cuenta.tipo == "resultados"),
        guardados=filtros.del_rol("auxiliar"), puede_guardar=puede(request.contexto.rol, "guardar_filtro"),
        tercero=svc_terceros.tercero_de_subcuenta(a.cuenta.codigo) if a else None))


@requiere("exportar")
def exportar_auxiliar(request, rfc, periodo):
    ctx = request.contexto
    codigo, desde, hasta, suc, moneda, al, _ = _filtros_auxiliar(request, periodo)
    try:
        a = consultas.auxiliar(codigo, desde, hasta, sucursal=suc, moneda=moneda)
    except (catalogo.ErrorCatalogo, Cuenta.DoesNotExist):
        raise Http404("La cuenta no existe en esta empresa.")
    partes = [f"cuenta={a.cuenta.codigo}"] + ([f"al={al:%Y-%m-%d}"] if al else []) + ([f"sucursal={suc}"] if suc else []) \
        + ([f"moneda={moneda}"] if moneda else [])
    buf = io.StringIO()
    w = csv.writer(buf)
    ahora = _encabezado_csv(w, ctx, periodo, "; ".join(partes), extra=(
        f"Cuenta: {a.cuenta.codigo} {a.cuenta.nombre}", f"Rango: {desde:%Y-%m-%d} a {hasta:%Y-%m-%d}",
        f"Moneda: importes en {ctx.empresa.moneda_registro}" + (f"; sólo líneas en {moneda}" if moneda else "")))
    w.writerow(["fecha", "poliza", "concepto", "cuenta", "sucursal", "documento", "moneda", "importe_original", "debe", "haber", "saldo"])
    w.writerow(["", "", "Saldo inicial", "", "", "", "", "", "", "", a.inicial])
    for l in a.movimientos:
        w.writerow([l.poliza.fecha_economica.isoformat(), l.poliza.folio, celda_csv(l.concepto or l.poliza.concepto), l.cuenta_id,
                    l.sucursal_texto, celda_csv(l.documento or ""), l.moneda, l.importe_original if l.importe_original is not None else "",
                    l.debe, l.haber, l.saldo])
    w.writerow(["", "", "Movimientos y saldo final", "", "", "", "", "", a.debe, a.haber, a.final])
    registrar("EXPORTACION", {"reporte": "auxiliar", "filtros": {"periodo": periodo, "consulta": "; ".join(partes)}, "renglones": len(a.movimientos)})
    resp = HttpResponse(buf.getvalue().encode("utf-8-sig"), content_type="text/csv; charset=utf-8")
    resp["Content-Disposition"] = f'attachment; filename="auxiliar_{ctx.rfc}_{a.cuenta.codigo}_{hasta:%Y%m%d}_{ahora:%Y%m%d_%H%M}.csv"'
    return resp


# ════════════════════════════════════════════════════════════════════════════════ F05.3 · Soporte y medición del recorrido
TEXTO = {"xml": "application/xml", "csv": "text/csv", "txt": "text/plain"}


@requiere("ver")
def original_ver(request, rfc, periodo, fuente_id):
    """El original tal como se recibió (regla 5). Se sirve como texto plano o descarga: su contenido es dato, nunca página."""
    fa = FuenteArchivo.objects.filter(pk=fuente_id).first()
    if fa is None:
        raise Http404("El original no existe en esta empresa.")
    # N3 (auditoría 4) · V-16: el resumen de una nómina externa es de acceso restringido; su original también.
    if fa.origen == "nomina_resumen" and not puede(request.contexto.rol, "ver_nomina"):
        registrar("PERMISO_DENEGADO", {"permiso": "ver_nomina", "fuente": fa.id})
        return render(request, "despacho/sin_permiso.html", {"permiso": "ver_nomina"}, status=403)
    try:
        contenido = ruta_absoluta(request.contexto.empresa, fa.ruta).read_bytes()
    except OSError:
        raise Http404("El archivo del original no está en el almacén: avisa al contador.")
    # Regla 5 · se entrega «tal como se recibió» sólo si lo es: el archivo se coteja con su huella antes de servirlo.
    if hashlib.sha256(contenido).hexdigest() != fa.huella:
        registrar("ORIGINAL_ALTERADO", {"fuente": fa.id, "nombre": fa.nombre, "huella": fa.huella})
        return HttpResponse(f"El archivo del original #{fa.id} ya no coincide con la huella con que se recibió ({fa.huella[:12]}…): "
                            "no se entrega. Avisa al contador; el respaldo conserva el original.",
                            status=409, content_type="text/plain; charset=utf-8")
    if fa.tipo in TEXTO:
        resp = HttpResponse(contenido, content_type="text/plain; charset=utf-8")
        resp["Content-Disposition"] = f'inline; filename="{fa.huella[:12]}.{fa.tipo}.txt"'
    else:
        resp = HttpResponse(contenido, content_type="application/octet-stream")
        resp["Content-Disposition"] = f'attachment; filename="{fa.huella[:12]}.{fa.tipo}"'
    resp["X-Content-Type-Options"] = "nosniff"
    resp["Content-Security-Policy"] = "default-src 'none'; sandbox"
    resp["X-Original-Huella"] = fa.huella
    if fa.tipo == "xml":
        recorrido.llegar(request, "xml")
    return resp


@requiere("ver")
@require_POST
def recorrido_iniciar(request, rfc, periodo):
    """«Medir recorrido»: desde esta pantalla se cuentan los clics y los segundos hasta el XML o el renglón bancario."""
    # El recorrido que se mide parte de una cifra de la balanza: cualquier otro origen (la propia pantalla del soporte,
    # por ejemplo) daría una medición de un clic que no mide nada.
    base = f"/e/{request.contexto.rfc}/{periodo}/balanza/"
    origen = request.POST.get("origen", "")
    if not origen.startswith(base) or not origen.isprintable() or "//" in origen[1:]:
        origen = base
    recorrido.iniciar(origen)
    messages.info(request, "Midiendo: abre la cifra y sigue hasta su XML o su renglón bancario. Cada pantalla cuenta un clic.")
    return redirect(origen)


@requiere("ver")
@require_POST
def recorrido_abandonar(request, rfc, periodo):
    if recorrido.abandonar():
        messages.info(request, "Medición abandonada: no cuenta para la meta.")
    return redirect("libro:balanza", rfc=rfc, periodo=periodo)


def soportes(request, p, lineas):
    """Soportes de una póliza con su enlace al original, para la ficha de la póliza."""
    rfc, periodo = request.contexto.rfc, request.contexto.periodo
    out = soporte.de_poliza(p, lineas)
    for s in out:
        s.url_original = reverse("libro:original", args=[rfc, periodo, s.fuente.id]) if s.fuente is not None else None
    return out
