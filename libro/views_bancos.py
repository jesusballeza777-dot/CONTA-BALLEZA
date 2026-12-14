"""F04 · Pantallas de Bancos (M07, M23, M27, M28, M29 · prototipos B-18, B-21 y B-24).

La cuenta con su estado y sus movimientos, la ficha de cada movimiento (original, layout y sus versiones, candidatos),
la rectificación que aprueba el contador, la conciliación, la caja chica y los préstamos. Ninguna pantalla escribe en el
diario: identificar deja UNA propuesta en «Por validar» y sólo `contabilizar()` publica, póliza por póliza. La empresa y
el periodo salen de la ruta.
"""
import hashlib
from collections import Counter
from datetime import date
from decimal import Decimal, InvalidOperation

from django.contrib import messages
from django.http import Http404, HttpResponse
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from despacho import reloj
from despacho.bitacora import registrar
from despacho.permisos import puede, requiere

from . import agentes, bancos, caja, consultas, recorrido
from .bancos import ErrorBanco
from .contabilidad import Rechazo, fm
from .models import (AclaracionBancaria, CorteBancario, Cuenta, CuentaBancaria, DocumentoCartera, FondoCaja, LayoutVersion,
                     MovimientoBancario, PartidaTransito, Periodo, Prestamo, Rectificacion, Tercero, ValeCaja)
from .originales import MAX_BYTES, leer_carga
from .views import _base

MENU = dict(m_bancos="on")
DESGLOSES = 4


def _cuenta(cb_id):
    if not str(cb_id or "").isdigit():                 # un identificador que no es número es «no existe» (era un 500)
        raise Http404("La cuenta bancaria no existe en esta empresa.")
    cb = CuentaBancaria.objects.filter(pk=cb_id).select_related("cuenta").first()
    if cb is None:
        raise Http404("La cuenta bancaria no existe en esta empresa.")
    return cb


def _mov(mov_pk):
    m = MovimientoBancario.objects.filter(pk=mov_pk).select_related("cuenta_bancaria", "corte", "corte__fuente").first()
    if m is None:
        raise Http404("El movimiento no existe en esta empresa.")
    return m


def _fecha(texto):
    try:
        return date.fromisoformat((texto or "").strip())
    except ValueError:
        return None


def _error(request, e):
    if isinstance(e, Rechazo):
        messages.error(request, f"{e.codigo} · {e.mensaje} {e.accion}".strip())
    else:
        messages.error(request, f"{e.codigo} · {e.mensaje}")


def _permisos(rol):
    return dict(puede_importar=puede(rol, "importar_banco"), puede_identificar=puede(rol, "identificar_banco"),
                puede_caja=puede(rol, "operar_caja"), puede_rectificar=puede(rol, "aprobar_rectificacion"),
                puede_por_identificar=puede(rol, "aprobar_por_identificar"), puede_revisar=puede(rol, "revisar_conciliacion"),
                puede_mantener=puede(rol, "mantener_bancos"), puede_exportar=puede(rol, "exportar"))


def _conteo(filas):
    c = Counter(f["estado"] for f in filas)
    return [dict(clave=k, nombre=n, n=c.get(k, 0)) for k, n in bancos.ESTADOS_MOVIMIENTO.items()]


# ══════════════════════════════════════════════════════════════════ Tablero de bancos
@requiere("ver")
def inicio(request, rfc, periodo):
    """Todas las cuentas con su saldo del banco, su saldo en libros y lo que falta por identificar, validar o aclarar."""
    ctx = request.contexto
    hoy = reloj.hoy()
    _, fin = consultas.limites(periodo)
    cuentas = []
    for cb in CuentaBancaria.objects.select_related("cuenta").order_by("tipo", "id"):
        filas = bancos.movimientos(cb, periodo)
        cuentas.append(dict(cb=cb, c=bancos.conciliar(cb, periodo), movimientos=len(filas), conteo=_conteo(filas),
                            pendientes=sum(1 for f in filas if f["estado"] != "contabilizado")))
    acls = bancos.aclaraciones()
    for a in acls:
        a.vencida = a.vence < hoy
    fondos = [dict(fondo=f, saldo=consultas.saldo(f.cuenta_id, hasta=fin), vales=len(caja.vales_pendientes(f))) for f in FondoCaja.objects.all()]
    return render(request, "libro/bancos.html", _base(
        request, cuentas=cuentas, rectificaciones=bancos.rectificaciones(), aclaraciones=acls, fondos=fondos, hoy=hoy, fin=fin,
        prestamos=Prestamo.objects.select_related("tercero").order_by("fecha", "id"), alertas=caja.alertas_prestamos(hoy),
        diferencias_layout=bancos.verificar_layout(periodo), **_permisos(ctx.rol), **MENU))


@requiere("mantener_bancos")
@require_POST
def cuenta_alta(request, rfc, periodo):
    """El contador declara que una cuenta contable afectable es una cuenta de banco o una tarjeta, con su mapeo."""
    P = request.POST
    try:
        cb = bancos.alta_cuenta_bancaria(P.get("cuenta"), P.get("banco"), P.get("alias"), P.get("terminacion", ""),
                                         tipo=P.get("tipo") or "banco")
        messages.success(request, f"{cb.alias} quedó registrada sobre la cuenta {cb.cuenta_id}. Ya puede recibir su estado bancario.")
    except ErrorBanco as e:
        _error(request, e)
    return redirect("libro:bancos", rfc=rfc, periodo=periodo)


# ══════════════════════════════════════════════════════════════════ F14.2 · MA-01 · Mapeos: probar, proponer (AG-12), aprobar
def _original_de(fuente_id):
    """Los bytes de un original guardado, verificados contra su huella (el archivo con que se probó el mapeo)."""
    import hashlib
    from .models import FuenteArchivo
    from .originales import ruta_absoluta
    fa = FuenteArchivo.objects.filter(pk=fuente_id).first() if str(fuente_id or "").isdigit() else None
    if fa is None:
        raise ErrorBanco("BAN-MAPEO", "Vuelve a subir el archivo: el que se probó ya no está.")
    datos = ruta_absoluta(request_empresa(), fa.ruta).read_bytes()
    if hashlib.sha256(datos).hexdigest() != fa.huella:
        raise ErrorBanco("BAN-MAPEO", "El original no coincide con su huella: no se usa.")
    return fa, datos


def request_empresa():
    from despacho.contexto import actual
    return actual().empresa


@requiere("ver")
def mapeos(request, rfc, periodo):
    """Versiones de cada mapeo con su fuente; «Probar con un archivo» (sin importar); «Proponer mapeo» con alias o AG-12; «Aprobar»."""
    from . import mapeos as mp
    from .models import MapeoBancario
    from .originales import guardar_original
    cuentas = list(CuentaBancaria.objects.select_related("cuenta").order_by("cuenta_id"))
    versiones = {}
    for m in MapeoBancario.objects.order_by("clave", "-version"):
        versiones.setdefault(m.clave, []).append(m)
    ctx = dict(cuentas=cuentas, versiones=sorted(versiones.items()), usos={c.mapeo_clave for c in cuentas}, prueba=None, propuesta=None,
               **_permisos(request.contexto.rol), **MENU)
    if request.method == "POST":
        P, accion = request.POST, request.POST.get("accion")
        try:
            cb = _cuenta(P.get("cuenta_bancaria"))
            if accion in ("probar", "proponer"):
                if not puede(request.contexto.rol, "importar_banco"):
                    registrar("PERMISO_DENEGADO", {"permiso": "importar_banco", "ruta": request.path})
                    return render(request, "despacho/sin_permiso.html", {"permiso": "probar mapeos"}, status=403)
                f = request.FILES.get("archivo")
                if f is None:
                    raise ErrorBanco("BAN-FORMATO", "Elige el archivo del banco.")
                contenido = leer_carga(f, MAX_BYTES)
                if contenido is None:
                    raise ErrorBanco("BAN-FORMATO", f"El archivo excede {MAX_BYTES // 1048576} MB.")
                fa, _ = guardar_original(f.name, contenido, origen="mapeo_bancario")
                ctx.update(cb=cb, archivo=f.name, fuente_id=fa.id)
                if accion == "probar":
                    try:
                        ctx["prueba"] = bancos.probar_mapeo(cb, f.name, contenido)
                    except ErrorBanco as e:
                        ctx["prueba_error"] = f"{e.codigo} · {e.mensaje}"
                else:
                    try:
                        r = mp.proponer(f.name, contenido, "banco")
                        definicion = mp.definicion_bancaria(r["definicion"], r["resumen"])
                        ctx["propuesta"] = dict(origen=r["origen"], definicion=definicion, resumen=r["resumen"],
                                                propuesta_ia=r["propuesta"].id if r["propuesta"] else None,
                                                prueba=bancos.probar_mapeo(cb, f.name, contenido, definicion))
                    except (mp.ErrorMapeo, ErrorBanco) as e:
                        ctx["prueba_error"] = f"{e.codigo} · {e.mensaje}"
            elif accion == "aprobar":
                if not puede(request.contexto.rol, "mantener_bancos"):
                    registrar("PERMISO_DENEGADO", {"permiso": "mantener_bancos", "ruta": request.path})
                    return render(request, "despacho/sin_permiso.html", {"permiso": "aprobar mapeos"}, status=403)
                fa, contenido = _original_de(P.get("fuente_id"))
                r = mp.proponer(fa.nombre, contenido, "banco")              # se recalcula en el servidor: nada viene del navegador
                definicion = mp.definicion_bancaria(r["definicion"], r["resumen"])
                m = bancos.aprobar_mapeo_propuesto(cb, P.get("clave"), P.get("fuente"), definicion, fa.nombre, contenido,
                                                   propuesta_ia=r["propuesta"].id if r["propuesta"] else None,
                                                   usar_en_cuenta=P.get("usar_en_cuenta") == "1")
                messages.success(request, f"Mapeo «{m.clave}» v{m.version} aprobado" + (f"; {cb.alias} se lee con él." if cb.mapeo_clave == m.clave else "."))
                return redirect("libro:banco_mapeos", rfc=rfc, periodo=periodo)
            else:
                raise ErrorBanco("BAN-DATOS", "Acción desconocida.")
        except mp.ErrorMapeo as e:
            messages.error(request, f"{e.codigo} · {e.mensaje}")
        except ErrorBanco as e:
            _error(request, e)
    return render(request, "libro/banco_mapeos.html", _base(request, **ctx))


# ══════════════════════════════════════════════════════════════════ Una cuenta: estados y movimientos (B-21)
@requiere("ver")
def cuenta(request, rfc, periodo, cb_id):
    cb = _cuenta(cb_id)
    ctx = request.contexto
    ini, fin = consultas.limites(periodo)
    estado = request.GET.get("estado") if request.GET.get("estado") in bancos.ESTADOS_MOVIMIENTO else None
    todas = bancos.movimientos(cb, periodo)
    filas = [f for f in todas if estado is None or f["estado"] == estado]
    cortes = CorteBancario.objects.filter(cuenta_bancaria=cb, fecha_fin__gte=ini, fecha_ini__lte=fin).select_related("fuente").order_by("fecha_ini", "id")
    partidas = PartidaTransito.objects.filter(cuenta_bancaria=cb, movimiento__isnull=True)
    por_pagar = (DocumentoCartera.objects.filter(tipo="CXP", insoluto__gt=0).select_related("tercero").order_by("fecha", "id")[:200]
                 if cb.tipo == "banco" else [])
    from . import ligas_cfdi
    sin_ligar = ligas_cfdi.bancos_sin_ligar(cb) if cb.tipo == "banco" and cb.rfc_cfdi else []
    return render(request, "libro/banco_cuenta.html", _base(
        request, cb=cb, filas=filas, conteo=_conteo(todas), total=len(todas), estado=estado, cortes=cortes, partidas=partidas,
        c=bancos.conciliar(cb, periodo), por_pagar=por_pagar, ini=ini, fin=fin, mapeo=bancos.mapeo_vigente(cb.mapeo_clave),
        cfdi_sin_ligar=sin_ligar, puede_aparte=puede(ctx.rol, "aprobar_regla"), **_permisos(ctx.rol), **MENU))


@requiere("importar_banco")
@require_POST
def importar(request, rfc, periodo, cb_id):
    """F04.1/F04.2 · Sube un estado (CSV, Excel o PDF). Si no cuadra no entra nada. Si el Excel trae la hoja «Aplicaciones»,
    cada movimiento se confirma, se pregunta o se rechaza por separado."""
    cb = _cuenta(cb_id)
    destino = redirect("libro:banco_cuenta", rfc=rfc, periodo=periodo, cb_id=cb.id)
    archivo = request.FILES.get("archivo")
    if archivo is None:
        messages.error(request, "BAN-FORMATO · Elige el estado bancario (CSV, Excel o PDF).")
        return destino
    contenido = leer_carga(archivo, MAX_BYTES)
    if contenido is None:
        messages.error(request, "BAN-FORMATO · El archivo excede el tamaño permitido.")
        return destino
    P = request.POST
    try:
        r = bancos.importar_corte(cb, archivo.name, contenido, clase="definitivo" if P.get("clase") == "definitivo" else "corte",
                                  saldo_ini=P.get("saldo_ini") or None, saldo_fin=P.get("saldo_fin") or None,
                                  fecha_ini=P.get("fecha_ini") or None, fecha_fin=P.get("fecha_fin") or None)
    except ErrorBanco as e:
        _error(request, e)
        return destino
    c = r.corte
    if not r.nuevo:
        messages.info(request, f"Ese corte ya estaba importado ({c.fecha_ini:%d/%m}–{c.fecha_fin:%d/%m}, saldo final {bancos.fm(c.saldo_fin)}): 0 efectos.")
        # La hoja «Aplicaciones» sí se procesa: cada layout es idempotente y así una carga interrumpida se completa al repetirla.
        if r.lectura is not None and r.lectura.aplicaciones:
            _avisar_layout(request, bancos.importar_layout(r.lectura, fuente=c.fuente))
        return destino
    messages.success(request, f"Corte {c.fecha_ini:%d/%m}–{c.fecha_fin:%d/%m} de {cb.alias}: {r.nuevos} movimiento(s) nuevo(s), "
                              f"{r.reconocidos} ya conocido(s). Saldo inicial {bancos.fm(c.saldo_ini)} + abonos {bancos.fm(c.abonos)} − cargos "
                              f"{bancos.fm(c.cargos)} = {bancos.fm(c.saldo_fin)} ✓")
    for h in r.hallazgos:
        messages.warning(request, f"{h['codigo']} · {h['mensaje']}")
    if r.lectura is not None and r.lectura.aplicaciones:
        _avisar_layout(request, bancos.importar_layout(r.lectura, fuente=c.fuente))
    return destino


def _avisar_layout(request, resultados):
    n = Counter(x["estado"] for x in resultados)
    messages.info(request, f"Layout: {n.get('confirmado', 0)} confirmado(s), {n.get('aclaracion', 0)} a aclaración, "
                           f"{n.get('rectificacion', 0)} a rectificación, {n.get('rechazado', 0)} rechazado(s), {n.get('sin_cambio', 0)} sin cambio.")
    if n.get("sin_confirmar") or n.get("no_confirmado"):
        messages.info(request, f"Plantilla: {n.get('sin_confirmar', 0)} renglón(es) sin «confirma» y {n.get('no_confirmado', 0)} que el cliente "
                               "dijo que no: siguen por identificar.")
    for x in resultados:
        if x["estado"] in ("rechazado", "aclaracion", "rectificacion"):
            (messages.error if x["estado"] == "rechazado" else messages.warning)(request, f"{x['mov_id']}: {x['mensaje']}")


@requiere("identificar_banco")
@require_POST
def importar_layout(request, rfc, periodo, cb_id):
    """El layout del cliente (hoja «Aplicaciones» o la plantilla prellenada que se le envió)."""
    cb = _cuenta(cb_id)
    destino = redirect("libro:banco_cuenta", rfc=rfc, periodo=periodo, cb_id=cb.id)
    archivo = request.FILES.get("archivo")
    contenido = leer_carga(archivo, MAX_BYTES) if archivo is not None else None
    if contenido is None:
        messages.error(request, "BAN-FORMATO · Elige el layout (Excel o CSV) dentro del tamaño permitido.")
        return destino
    try:
        resultados = bancos.importar_archivo_layout(archivo.name, contenido)
    except ErrorBanco as e:
        _error(request, e)
        return destino
    if not resultados:
        messages.info(request, "El layout no trae renglones llenos: ningún movimiento cambió.")
    else:
        _avisar_layout(request, resultados)
    return destino


@requiere("exportar")
def plantilla(request, rfc, periodo, cb_id):
    """M23 · Plantilla prellenada con los movimientos sin identificar, para que el cliente indique folio o UUID."""
    cb = _cuenta(cb_id)
    texto, n = bancos.plantilla_layout(cb, periodo)
    registrar("EXPORTACION", {"reporte": "plantilla_layout", "filtros": {"cuenta": cb.cuenta_id, "periodo": periodo}, "renglones": n})
    resp = HttpResponse(texto.encode("utf-8-sig"), content_type="text/csv; charset=utf-8")
    resp["Content-Disposition"] = (f'attachment; filename="layout_{request.contexto.rfc}_{cb.cuenta_id}_{periodo}_'
                                   f'{timezone.localtime():%Y%m%d_%H%M}.csv"')
    return resp


@requiere("exportar")
def plantilla_excel(request, rfc, periodo, cb_id):
    """F14.3 · MA-02 · La plantilla en Excel con candidato, marca, puntaje, motivo y la columna «confirma» vacía."""
    cb = _cuenta(cb_id)
    contenido, n, conteo = bancos.plantilla_layout_excel(cb, periodo)
    registrar("EXPORTACION", {"reporte": "plantilla_layout", "formato": "xlsx", "filtros": {"cuenta": cb.cuenta_id, "periodo": periodo},
                              "renglones": n, "marcas": conteo, "huella": hashlib.sha256(contenido).hexdigest()})
    resp = HttpResponse(contenido, content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    resp["Content-Disposition"] = (f'attachment; filename="layout_{request.contexto.rfc}_{cb.cuenta_id}_{periodo}_'
                                   f'{timezone.localtime():%Y%m%d_%H%M}.xlsx"')
    return resp


@requiere("identificar_banco")
@require_POST
def cheque(request, rfc, periodo, cb_id):
    """Un cheque entregado: nace la partida en tránsito y la propuesta del pago. Su IVA espera al cobro en el banco (DEC-25)."""
    cb = _cuenta(cb_id)
    P = request.POST
    fecha = _fecha(P.get("fecha"))
    doc = DocumentoCartera.objects.filter(pk=P.get("documento") or 0, tipo="CXP").first() if str(P.get("documento", "")).isdigit() else None
    if fecha is None or doc is None:
        messages.error(request, "TRA-DATOS · El cheque necesita fecha y la factura del proveedor que paga.")
    else:
        try:
            partida, r = bancos.emitir_cheque(cb, P.get("numero"), fecha, P.get("importe"), [(doc, P.get("importe"))], P.get("evidencia"))
            messages.success(request, f"{partida.clave} por {bancos.fm(partida.importe)} quedó en tránsito. Su propuesta de pago a {doc.folio} "
                                      "está en «Por validar».")
        except ErrorBanco as e:
            _error(request, e)
    return redirect("libro:banco_cuenta", rfc=rfc, periodo=periodo, cb_id=cb.id)


# ══════════════════════════════════════════════════════════════════ Un movimiento (B-18)
def _ficha_movimiento(m, periodo):
    h = bancos.hecho_de(m)
    fila = bancos.movimientos(m.cuenta_bancaria, solo=m.id)[0]
    versiones = list(LayoutVersion.objects.filter(mov_id=m.mov_id).select_related("tercero").order_by("-version"))
    for v in versiones:
        v.renglones = list(v.aplicaciones.select_related("documento", "cuenta").order_by("linea"))
    cand = bancos.candidatos(m)
    vigente = fila["layout"]
    aplicado = {x.documento_id: x.importe for x in vigente.aplicaciones.all() if x.documento_id} if vigente is not None else {}
    lista = list(cand["lista"])
    vistos = {x["doc"].id for x in lista}
    for d in DocumentoCartera.objects.filter(pk__in=[i for i in aplicado if i not in vistos]).select_related("tercero"):
        lista.insert(0, dict(doc=d, exacto=False, nombrado=False))
    en_libros = fila["estado"] in ("contabilizado", "rectificacion")
    if en_libros:
        # Para corregir un folio publicado se ofrecen también las facturas del mismo tercero, aunque hoy no tengan ese saldo.
        terceros = {x["doc"].tercero_id for x in lista if x["doc"].id in aplicado}
        for d in (DocumentoCartera.objects.filter(tipo=cand["tipo"], tercero_id__in=terceros).exclude(pk__in={x["doc"].id for x in lista})
                  .select_related("tercero").order_by("fecha", "id")):
            lista.append(dict(doc=d, exacto=False, nombrado=False))
    for x in lista:
        x["aplicado"] = aplicado.get(x["doc"].id)
    partidas = [] if en_libros or vigente is not None else [
        t for t in PartidaTransito.objects.filter(cuenta_bancaria=m.cuenta_bancaria, movimiento__isnull=True, importe=m.importe)
        if (t.tipo == "deposito") == m.es_abono]
    aclaraciones = list(m.aclaraciones.order_by("-id"))
    for a in aclaraciones:                                    # F08 · borrador de AG-10: el envío al cliente es humano
        a.borrador_ia = agentes.sugerencia("AG-10", f"AG-10|{a.id}") if a.estado == "abierta" else None
    return dict(m=m, h=h, fila=fila, versiones=versiones, cand=cand, candidatos=lista, en_libros=en_libros, partidas=partidas,
                polizas=bancos.polizas_del_movimiento(m.mov_id), rects=Rectificacion.objects.filter(mov_id=m.mov_id).order_by("-id"),
                pista_ia=agentes.sugerencia("AG-02", f"AG-02|{m.mov_id}") if not en_libros and vigente is None else None,
                aclaraciones=aclaraciones, otras=CuentaBancaria.objects.exclude(pk=m.cuenta_bancaria_id).order_by("id"),
                fondos=FondoCaja.objects.all(), prestamos=Prestamo.objects.select_related("tercero").order_by("clave"),
                naturalezas=[(k, v) for k, v in bancos.NATURALEZAS.items() if k != "pendiente"], desgloses=range(1, DESGLOSES + 1),
                ligada=PartidaTransito.objects.filter(movimiento=m).first())


@requiere("ver")
def movimiento(request, rfc, periodo, mov_pk):
    """El renglón literal del banco, lo que el layout dice de él y lo que ya está en libros."""
    m = _mov(mov_pk)
    recorrido.llegar(request, "banco")                 # F05.3 · el renglón del estado es un soporte: aquí termina el recorrido
    return render(request, "libro/banco_movimiento.html", _base(
        request, **_ficha_movimiento(m, periodo), hoy=reloj.hoy(), **_permisos(request.contexto.rol), **MENU))


# M02 · Campos del formulario de identificación que se devuelven tal como llegaron si el servidor rechaza el envío.
CAPTURA = ("naturaleza", "origen", "clave", "otra", "prestamo", "fondo", "caja_accion", "tc", "tc_fuente", "evidencia", "nota")
LARGO_CAPTURA = 500


def _captura(P, ficha):
    """M02 · Lo que la persona envió, para devolverlo en la misma respuesta (nunca en la URL, una cookie ni la bitácora). Los
    importes sólo se devuelven para los documentos que la ficha vuelve a ofrecer hoy a este movimiento; los demás se cuentan,
    sin nombrarlos."""
    ofrecidos = {x["doc"].id for x in ficha["candidatos"]}
    ap, fuera = {}, 0
    for clave, valor in P.items():
        if clave.startswith("ap_") and clave[3:].isdigit() and valor.strip():
            if int(clave[3:]) in ofrecidos:
                ap[int(clave[3:])] = valor.strip()[:40]
            else:
                fuera += 1
    desglose = {i: dict(cuenta=P.get(f"d_cuenta_{i}", "")[:40], importe=P.get(f"d_importe_{i}", "")[:40],
                        concepto=P.get(f"d_concepto_{i}", "")[:LARGO_CAPTURA]) for i in range(1, DESGLOSES + 1)}
    return dict({k: P.get(k, "")[:LARGO_CAPTURA] for k in CAPTURA}, ap=ap, desglose=desglose, fuera=fuera)


def _diferencia_de_suma(P, m, e):
    """M02 · En LAY-SUMA, cuánto falta (negativo) o sobra (positivo) respecto al movimiento, sólo si coincide con la diferencia que
    dio el servidor: la vista no decide nada, explica el rechazo."""
    if e.codigo != "LAY-SUMA":
        return None
    total = Decimal("0")
    for clave, valor in P.items():
        if (clave.startswith("ap_") and clave[3:].isdigit()) or (clave.startswith("d_importe_") and clave[10:].isdigit()):
            valor = valor.strip().replace(",", "")
            if valor:
                try:
                    total += Decimal(valor)
                except InvalidOperation:
                    return None
    dif = total - m.importe
    return dict(falta=dif < 0, importe=abs(dif)) if dif and f"(diferencia {fm(abs(dif))})" in e.mensaje else None


@requiere("identificar_banco")
@require_POST
def identificar(request, rfc, periodo, mov_pk):
    """Confirma una versión del layout. Si el movimiento ya está en libros, abre la rectificación que aprueba el contador."""
    m = _mov(mov_pk)
    P = request.POST
    destino = redirect("libro:banco_movimiento", rfc=rfc, periodo=periodo, mov_pk=m.id)
    nat = P.get("naturaleza", "")
    evidencia, origen = P.get("evidencia"), P.get("origen") or "despacho"
    try:
        if nat == "caja":
            fondo = FondoCaja.objects.filter(pk=P.get("fondo") or 0).first() if str(P.get("fondo", "")).isdigit() else None
            if fondo is None:
                raise ErrorBanco("LAY-DATOS", "Indica de qué fondo de caja chica es el retiro.")
            r = (caja.reponer if P.get("caja_accion") == "reposicion" else caja.fondear)(fondo, m, evidencia)
        else:
            aplicaciones = []
            for clave, valor in P.items():
                if clave.startswith("ap_") and clave[3:].isdigit() and valor.strip():
                    aplicaciones.append((int(clave[3:]), valor.strip().replace(",", "")))
            desglose = [(P.get(f"d_cuenta_{i}", "").strip(), P.get(f"d_importe_{i}", "").strip().replace(",", ""), P.get(f"d_concepto_{i}", ""))
                        for i in range(1, DESGLOSES + 1) if P.get(f"d_cuenta_{i}", "").strip() or P.get(f"d_importe_{i}", "").strip()]
            clave = P.get("clave")
            if nat == "traspaso":
                otra = CuentaBancaria.objects.filter(pk=P.get("otra") or 0).first() if str(P.get("otra", "")).isdigit() else None
                desglose = [(otra.cuenta_id, f"{m.importe:.2f}", f"Traspaso {clave or ''}".strip())] if otra is not None else []
            elif nat == "prestamo":
                clave = P.get("prestamo") or clave
            r = bancos.identificar(m, nat, aplicaciones=aplicaciones, desglose=desglose, clave=clave, evidencia=evidencia, origen=origen,
                                   nota=P.get("nota", ""), tc=(P.get("tc") or "").strip().replace(",", "") or None,
                                   tc_fuente=P.get("tc_fuente") or None)
    except ErrorBanco as e:
        # M02 · El rechazo se explica en la misma ficha (código y mensaje junto al formulario), con lo capturado: nada se
        # guardó y nada se pierde.
        ficha = _ficha_movimiento(m, periodo)
        return render(request, "libro/banco_movimiento.html", _base(
            request, **ficha, hoy=reloj.hoy(), rechazo=e, captura=_captura(P, ficha), diferencia=_diferencia_de_suma(P, m, e),
            **_permisos(request.contexto.rol), **MENU))
    if r.rectificacion is not None:
        messages.warning(request, r.aviso)
        return redirect("libro:banco_rectificacion", rfc=rfc, periodo=periodo, rect_id=r.rectificacion.id)
    if not r.nuevo:
        messages.info(request, r.aviso)
    elif r.propuesta is not None and r.propuesta.estado in bancos.VIVAS:
        messages.success(request, f"Layout v{r.layout.version} confirmado. La propuesta de {m.mov_id} está en «Por validar»: "
                                  "se valida ahí, una por una.")
    else:
        messages.success(request, f"Layout v{r.layout.version} confirmado." + (f" {r.aviso}" if r.aviso else ""))
    return destino


@requiere("identificar_banco")
@require_POST
def aclarar(request, rfc, periodo, mov_pk):
    """A39 · No se adivina: se pregunta. Mientras la aclaración esté abierta el movimiento no genera propuesta."""
    m = _mov(mov_pk)
    try:
        acl = bancos.pedir_aclaracion(m, request.POST.get("motivo"))
        messages.success(request, f"{acl.clave} abierta para {m.mov_id}; vence el {acl.vence:%d/%m/%Y}.")
    except ErrorBanco as e:
        _error(request, e)
    return redirect("libro:banco_movimiento", rfc=rfc, periodo=periodo, mov_pk=m.id)


@requiere("aprobar_por_identificar")
@require_POST
def por_identificar(request, rfc, periodo, acl_id):
    """El contador decide registrar el movimiento como «por identificar» (205-99) mientras llega la respuesta."""
    acl = AclaracionBancaria.objects.filter(pk=acl_id).select_related("movimiento").first()
    if acl is None:
        raise Http404("La aclaración no existe en esta empresa.")
    try:
        bancos.aprobar_por_identificar(acl, request.POST.get("motivo"))
        messages.success(request, f"{acl.movimiento.mov_id} va a «por identificar»: su propuesta está en «Por validar». "
                                  "Cuando llegue la respuesta se identifica con una nueva versión del layout.")
    except ErrorBanco as e:
        _error(request, e)
    return redirect("libro:banco_movimiento", rfc=rfc, periodo=periodo, mov_pk=acl.movimiento_id)


@requiere("identificar_banco")
@require_POST
def ligar(request, rfc, periodo, mov_pk):
    """El banco ya refleja un cheque o un depósito que estaba en tránsito: se liga el renglón con su partida."""
    m = _mov(mov_pk)
    t = PartidaTransito.objects.filter(pk=request.POST.get("partida") or 0).first() if str(request.POST.get("partida", "")).isdigit() else None
    if t is None:
        raise Http404("La partida en tránsito no existe en esta empresa.")
    try:
        p = bancos.ligar_partida(t, m)
        messages.success(request, f"{m.mov_id} es {t.clave}: ya no está en tránsito."
                                  + (" El IVA del cheque quedó propuesto en «Por validar» (DEC-25)." if p is not None else ""))
    except ErrorBanco as e:
        _error(request, e)
    return redirect("libro:banco_movimiento", rfc=rfc, periodo=periodo, mov_pk=m.id)


# ══════════════════════════════════════════════════════════════════ Rectificación (A36 · DEC-31)
def _rect(rect_id):
    r = Rectificacion.objects.filter(pk=rect_id).select_related("poliza", "poliza_ajuste").first()
    if r is None:
        raise Http404("La rectificación no existe en esta empresa.")
    return r


@requiere("ver")
def rectificacion(request, rfc, periodo, rect_id):
    """Lo que el contador ve antes de aprobar: de dónde sale, a dónde va y el saldo de cada documento antes y después."""
    rect = _rect(rect_id)
    f = bancos.ficha_rectificacion(rect)
    for v in (f["anterior"], f["nuevo"]):
        if v is not None:
            v.renglones = list(v.aplicaciones.select_related("documento", "cuenta").order_by("linea"))
    lineas = []
    if f["contenido"]:
        nombres = {c.codigo: c.nombre for c in Cuenta.objects.filter(codigo__in=[l["cuenta"] for l in f["contenido"]["lineas"]])}
        lineas = [dict(l, nombre=nombres.get(l["cuenta"], "")) for l in f["contenido"]["lineas"]]
    per = Periodo.objects.filter(anio_mes=rect.poliza.periodo).first()
    h = bancos.hecho_por_clave(rect.mov_id)
    return render(request, "libro/banco_rectificacion.html", _base(
        request, f=f, rect=rect, lineas=lineas, h=h, cerrado=per is not None and per.estado != "abierto", hoy=reloj.hoy(),
        **_permisos(request.contexto.rol), **MENU))


@requiere("aprobar_rectificacion")
@require_POST
def rectificacion_aprobar(request, rfc, periodo, rect_id):
    """R01 · Aprueba el contador, con motivo y con la huella de lo que vio. Evento sin póliza o póliza de reclasificación."""
    rect = _rect(rect_id)
    P = request.POST
    destino = redirect("libro:banco_rectificacion", rfc=rfc, periodo=periodo, rect_id=rect.id)
    actual_ = _fecha(P.get("en_periodo_actual")) if P.get("en_periodo_actual") else None
    try:
        r, res = bancos.aprobar_rectificacion(rect, P.get("motivo"), P.get("huella", ""), rfc, en_periodo_actual=actual_)
    except (Rechazo, ErrorBanco) as e:
        _error(request, e)
        return destino
    if res is None:
        messages.success(request, f"Rectificación de {r.mov_id} aprobada: 0 pólizas nuevas. El banco, las ventas y la cuenta de clientes "
                                  f"no cambian; cambió el saldo de cada factura sobre {r.poliza.folio} (RECTIFICA_APLICACION).")
    else:
        messages.success(request, f"Rectificación de {r.mov_id} aprobada con la póliza de reclasificación {res.folio}. El banco no se tocó (RQ-30).")
    return destino


# ══════════════════════════════════════════════════════════════════ Conciliación (B-24)
@requiere("ver")
def conciliacion(request, rfc, periodo, cb_id):
    cb = _cuenta(cb_id)
    c = bancos.conciliar(cb, periodo)
    return render(request, "libro/banco_conciliacion.html", _base(request, cb=cb, c=c, **_permisos(request.contexto.rol), **MENU))


@requiere("revisar_conciliacion")
@require_POST
def conciliacion_revisar(request, rfc, periodo, cb_id):
    cb = _cuenta(cb_id)
    try:
        r = bancos.marcar_revisada(cb, periodo)
        messages.success(request, f"Conciliación de {cb.alias} revisada: banco {bancos.fm(r.saldo_banco)} − cheques en tránsito "
                                  f"{bancos.fm(r.cheques_transito)} + depósitos en tránsito {bancos.fm(r.depositos_transito)} = libros "
                                  f"{bancos.fm(r.saldo_libros)}.")
    except ErrorBanco as e:
        _error(request, e)
    return redirect("libro:banco_conciliacion", rfc=rfc, periodo=periodo, cb_id=cb.id)


# ══════════════════════════════════════════════════════════════════ Caja chica y préstamos (M29 · M28)
@requiere("ver")
def caja_chica(request, rfc, periodo):
    _, fin = consultas.limites(periodo)
    fondos = []
    for f in FondoCaja.objects.select_related("cuenta"):
        pendientes = caja.vales_pendientes(f)
        fondos.append(dict(fondo=f, saldo=consultas.saldo(f.cuenta_id, hasta=fin), vales=list(ValeCaja.objects.filter(fondo=f).order_by("-fecha", "-id")[:50]),
                           por_consumir=[v for v in pendientes if v.consumo is None], sin_reponer=sum((v.total for v in pendientes), bancos.CERO),
                           consumidos=sum((v.total for v in pendientes if v.consumo is not None), bancos.CERO), arqueos=list(f.arqueos.all()[:5])))
    from .models import Insumo, LecturaDocumento
    relaciones = list(Insumo.objects.filter(tipo="relacion_vales").select_related("fuente").order_by("-id")[:8])
    tickets = [l for l in LecturaDocumento.objects.filter(tipo="ticket", estado__in=("aceptada", "corregida")).order_by("-id")[:30]
               if not ValeCaja.objects.filter(lectura_id=l.id).exists()]
    return render(request, "libro/caja.html", _base(request, fondos=fondos, hoy=reloj.hoy(), fin=fin, relaciones=relaciones, tickets=tickets,
                                                    **_permisos(request.contexto.rol), **MENU))


def _fondo(fondo_id):
    f = FondoCaja.objects.filter(pk=fondo_id).first()
    if f is None:
        raise Http404("El fondo de caja no existe en esta empresa.")
    return f


@requiere("mantener_bancos")
@require_POST
def caja_abrir(request, rfc, periodo):
    P = request.POST
    try:
        f = caja.abrir_fondo(P.get("clave"), P.get("cuenta"), P.get("custodio"), P.get("monto"))
        messages.success(request, f"Fondo {f.clave} de {bancos.fm(f.monto)} a cargo de {f.custodio}. Su fondeo es un retiro del banco: se identifica en Bancos.")
    except ErrorBanco as e:
        _error(request, e)
    return redirect("libro:caja", rfc=rfc, periodo=periodo)


@requiere("operar_caja")
@require_POST
def caja_vale(request, rfc, periodo, fondo_id):
    f = _fondo(fondo_id)
    P = request.POST
    fecha = _fecha(P.get("fecha"))
    if fecha is None:
        messages.error(request, "CAJ-DATOS · Indica la fecha del vale (AAAA-MM-DD).")
    else:
        try:
            v = caja.capturar_vale(f, P.get("folio"), fecha, P.get("concepto"), P.get("cuenta_gasto"), P.get("total"), P.get("iva") or "0",
                                   P.get("comprobante", ""), uuid=P.get("uuid") or None, rfc_emisor=P.get("rfc_emisor") or None)
            liga = getattr(v, "liga", None)
            messages.success(request, f"Vale {v.folio} por {bancos.fm(v.total)} capturado."
                                      + (f" No deducible: {v.motivo} (DEC-34)." if v.no_deducible else "")
                                      + (f" Ligado a {liga.documento_fiscal.referencia} ({v.liga_motivo})." if liga is not None else
                                         (f" Sin CFDI ligado: {v.liga_motivo}." if getattr(v, "liga_motivo", "") else "")))
        except ErrorBanco as e:
            _error(request, e)
    return redirect("libro:caja", rfc=rfc, periodo=periodo)


@requiere("ver")
def caja_plantilla_vales(request, rfc, periodo):
    """F15.4 · La plantilla Excel de la relación de vales (la llena el cliente o el custodio)."""
    r = HttpResponse(caja.plantilla_vales(), content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    r["Content-Disposition"] = 'attachment; filename="Plantilla_relacion_de_vales.xlsx"'
    return r


@requiere("operar_caja")
@require_POST
def caja_relacion(request, rfc, periodo, fondo_id):
    """F15.4 · MA-21 · La relación de vales entra por el buzón (se guarda el original) y se importa al fondo: un vale por renglón."""
    from . import buzon
    f = _fondo(fondo_id)
    archivo = request.FILES.get("archivo")
    if archivo is None:
        messages.error(request, "CAJ-RELACION · Elige el archivo de la relación de vales (Excel o CSV).")
    elif archivo.size > buzon.MAX_BYTES:
        messages.error(request, "BUZ-TAMANO · " + buzon.CODIGOS["BUZ-TAMANO"])
    else:
        try:
            i = buzon.recibir(archivo.name, archivo.read(), canal="carga", datos={"fondo": f.clave}, periodo=periodo)
            messages.success(request, f"Relación {i.fuente.nombre} recibida en el buzón (insumo {i.id}): cada vale pasa por las reglas de "
                                      "DEC-34; si la suma no cuadra con el total, no se importa ninguno. Su resultado queda abajo.")
        except buzon.ErrorBuzon as e:
            messages.error(request, f"{e.codigo} · {e.mensaje}")
    return redirect("libro:caja", rfc=rfc, periodo=periodo)


@requiere("operar_caja")
@require_POST
def caja_vale_ticket(request, rfc, periodo, fondo_id):
    """F15.4 · Vale desde la foto o el PDF de un ticket: la lectura de AG-11 que una persona confirmó en el buzón."""
    f = _fondo(fondo_id)
    P = request.POST
    try:
        v = caja.vale_de_lectura(int(P.get("lectura") or 0), f, P.get("folio"), P.get("cuenta_gasto"))
        messages.success(request, f"Vale {v.folio} por {bancos.fm(v.total)} desde la lectura {v.lectura_id}."
                                  + (f" No deducible: {v.motivo} (DEC-34)." if v.no_deducible else ""))
    except ErrorBanco as e:
        _error(request, e)
    except ValueError:
        messages.error(request, "CAJ-LECTURA · Indica el número de la lectura confirmada.")
    return redirect("libro:caja", rfc=rfc, periodo=periodo)


@requiere("operar_caja")
@require_POST
def caja_consumo(request, rfc, periodo, fondo_id):
    f = _fondo(fondo_id)
    fecha = _fecha(request.POST.get("fecha"))
    if fecha is None:
        messages.error(request, "CAJ-DATOS · Indica la fecha del consumo (AAAA-MM-DD).")
    else:
        try:
            p = caja.proponer_consumo(f, fecha)
            messages.success(request, f"Consumo {p.referencia} por {bancos.fm(p.total)} preparado: valídalo en «Por validar». "
                                      "La reposición es otro hecho: llega con el retiro del banco.")
        except ErrorBanco as e:
            _error(request, e)
    return redirect("libro:caja", rfc=rfc, periodo=periodo)


@requiere("operar_caja")
@require_POST
def caja_arqueo(request, rfc, periodo, fondo_id):
    f = _fondo(fondo_id)
    fecha = _fecha(request.POST.get("fecha"))
    if fecha is None:
        messages.error(request, "CAJ-DATOS · Indica la fecha del arqueo (AAAA-MM-DD).")
    else:
        try:
            a = caja.arqueo(f, fecha, request.POST.get("efectivo"), request.POST.get("nota", ""))
            texto = f"Arqueo de {f.clave}: efectivo {bancos.fm(a.efectivo)} + vales {bancos.fm(a.vales)} = fondo {bancos.fm(a.fondo_monto)}"
            (messages.success if a.diferencia == 0 else messages.warning)(
                request, texto + (" ✓" if a.diferencia == 0 else f" · diferencia {bancos.fm(a.diferencia)} con nota: no se ajusta sola."))
        except ErrorBanco as e:
            _error(request, e)
    return redirect("libro:caja", rfc=rfc, periodo=periodo)


@requiere("mantener_bancos")
@require_POST
def prestamo_alta(request, rfc, periodo):
    """Un préstamo se registra con su contrato. Sin contrato el depósito va a aclaración (y, si el contador lo aprueba, a 205-99)."""
    P = request.POST
    fecha = _fecha(P.get("fecha"))
    t = Tercero.objects.filter(rfc=(P.get("rfc_tercero") or "").strip().upper()).first()
    if fecha is None or t is None:
        messages.error(request, "PRE-DATOS · Indica la fecha y el RFC de un tercero que ya exista en esta empresa.")
    else:
        try:
            p = caja.registrar_prestamo(P.get("clave"), t, P.get("importe"), fecha, P.get("contrato"), en_efectivo=P.get("en_efectivo") == "1",
                                        condiciones=P.get("condiciones", ""))
            messages.success(request, f"Préstamo {p.clave} de {t.nombre} por {bancos.fm(p.importe)} registrado en {p.cuenta_id}. "
                                      "Su depósito se identifica en Bancos con naturaleza «préstamo».")
        except ErrorBanco as e:
            _error(request, e)
    return redirect("libro:bancos", rfc=rfc, periodo=periodo)


# ══════════════════════════════════════════════════════════════════ F15.2 · MA-06 · Reglas de identificación bancaria
@requiere("ver")
def reglas(request, rfc, periodo):
    """Reglas por concepto del banco: proponer (auxiliar o contador; AG-12 sugiere con la IA encendida), aprobar, suspender o
    descartar (contador). Aprobar aplica la regla a lo que está sin layout; cada propuesta se valida una por una."""
    from . import reglas_banco as rb
    from .models import ReglaBanco
    rol = request.contexto.rol
    if request.method == "POST":
        P, accion = request.POST, request.POST.get("accion")
        try:
            if accion == "proponer":
                fondo = FondoCaja.objects.filter(pk=P.get("fondo") or 0).first() if str(P.get("fondo", "")).isdigit() else None
                cb = P.get("cuenta_bancaria") if str(P.get("cuenta_bancaria", "")).isdigit() else None
                r = rb.proponer(P.get("patron"), P.get("sentido"), P.get("naturaleza"), cuenta=P.get("cuenta") or None, fondo=fondo,
                                cuenta_bancaria=int(cb) if cb else None, evidencia=P.get("evidencia"), clave=P.get("clave") or None)
                messages.success(request, f"{r.clave} v{r.version} queda en borrador: la aprueba el contador.")
            elif accion == "sugerir":
                nuevas = rb.sugerir(periodo)
                messages.success(request, f"AG-12 dejó {len(nuevas)} borrador(es)." if nuevas else
                                 "AG-12 no dejó borradores (IA apagada, sin conceptos repetidos o propuestas descartadas por el verificador).")
            elif accion in ("aprobar", "suspender", "descartar"):
                regla = ReglaBanco.objects.filter(pk=P.get("regla") or 0).first() if str(P.get("regla", "")).isdigit() else None
                if regla is None:
                    raise Http404("La regla no existe en esta empresa.")
                if accion == "aprobar":
                    regla, hechos = rb.aprobar(regla)
                    n = sum(1 for h in hechos if h.resultado in ("propuesta", "traspaso"))
                    messages.success(request, f"{regla.clave} v{regla.version} aprobada · {n} movimiento(s) con propuesta nueva.")
                elif accion == "suspender":
                    vivos = rb.suspender(regla, P.get("motivo"))
                    messages.success(request, f"{regla.clave} suspendida." + (f" Revisa sus propuestas por validar: {', '.join(vivos[:10])}." if vivos else ""))
                else:
                    rb.descartar(regla, P.get("motivo"))
                    messages.success(request, f"{regla.clave} v{regla.version} descartada.")
            elif accion == "aplicar":
                hechos = rb.aplicar()
                n = sum(1 for h in hechos if h.resultado in ("propuesta", "traspaso"))
                messages.success(request, f"{n} movimiento(s) con propuesta nueva." if hechos else "Nada nuevo que identificar.")
            else:
                raise rb.ErrorRegla("RB-DATOS", "Acción desconocida.")
            return redirect("libro:banco_reglas", rfc=rfc, periodo=periodo)
        except rb.ErrorRegla as e:
            if e.codigo == "RB-PERMISO":
                registrar("PERMISO_DENEGADO", {"permiso": "reglas_banco", "ruta": request.path, "accion": str(accion)[:20]})
                return render(request, "despacho/sin_permiso.html", {"permiso": "esa acción sobre reglas bancarias"}, status=403)
            messages.error(request, f"{e.codigo} · {e.mensaje}")
    todas = list(ReglaBanco.objects.select_related("cuenta", "fondo", "cuenta_bancaria").order_by("clave", "-version"))
    usos = {r.id: len(rb.identificados_por(r)) for r in todas if r.estado in ("aprobada", "suspendida", "reemplazada")}
    for r in todas:
        r.usos = usos.get(r.id, 0)
        r.nombre_naturaleza = rb.NATURALEZAS.get(r.naturaleza, r.naturaleza)
    repetidos = [dict(familia=k[0], sentido=k[1], veces=len(v), ejemplo=v[0].descripcion) for k, v in rb.repetidos(periodo).items()]
    return render(request, "libro/banco_reglas.html", _base(
        request, reglas=todas, repetidos=repetidos, naturalezas=rb.NATURALEZAS, sentidos=rb.SENTIDOS,
        cuentas_bancarias=CuentaBancaria.objects.filter(tipo="banco").order_by("cuenta_id"), fondos=FondoCaja.objects.order_by("clave"),
        puede_aprobar=puede(rol, "aprobar_regla"), ia_encendida=agentes.ia.encendida(), **_permisos(rol), **MENU))


@requiere("ver")
@require_POST
def ligas(request, rfc, periodo):
    """F15.3 · Anotar el RFC con que el banco emite su CFDI (contador) y ligar los comprobantes del mes (auxiliar o contador)."""
    from . import ligas_cfdi
    P = request.POST
    try:
        if P.get("accion") == "rfc_banco":
            cb = _cuenta(P.get("cuenta_bancaria"))
            rfc_b = ligas_cfdi.definir_rfc_banco(cb, P.get("rfc"))
            messages.success(request, f"{cb.alias}: CFDI de comisiones con RFC {rfc_b or '— (sin RFC)'}.")
        elif P.get("accion") == "aparte":
            ident = str(P.get("documento") or "")
            if not ident.isdigit():
                raise Http404
            ligas_cfdi.provisionar_aparte(int(ident), P.get("motivo", ""))
            messages.success(request, "Decidido: ese CFDI se provisiona aparte. Su propuesta ya no espera la liga; la valida una persona.")
        else:
            r = ligas_cfdi.ligar(periodo)
            ligados = [x for x in r if x["estado"] == "ligado"]
            messages.success(request, f"{len(ligados)} comprobante(s) ligado(s)." if ligados else "Nada nuevo que ligar.")
            for x in r:
                if x["estado"] != "ligado":
                    messages.warning(request, x["texto"])
    except ligas_cfdi.ErrorLiga as e:
        if e.codigo == "LIG-PERMISO":
            registrar("PERMISO_DENEGADO", {"permiso": "ligas_cfdi", "ruta": request.path})
            return render(request, "despacho/sin_permiso.html", {"permiso": "ligar comprobantes"}, status=403)
        messages.error(request, f"{e.codigo} · {e.mensaje}")
    destino = P.get("volver")
    if destino and str(destino).isdigit():
        return redirect("libro:banco_cuenta", rfc=rfc, periodo=periodo, cb_id=int(destino))
    return redirect("libro:bancos", rfc=rfc, periodo=periodo)
