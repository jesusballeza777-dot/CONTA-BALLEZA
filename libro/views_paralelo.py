"""F12 · Pantallas del paralelo con CONTPAQi (M17 · A27 · A52 · §17.2) y de la nómina externa (M33 · A30 · V-16).

«Paralelo» lleva la apertura (lo exportado de CONTPAQi, su conciliación y la firma del contador), la comparación de cada
mes contra el cierre liberado (cada diferencia la clasifica una persona; el mes lo firma el contador) y la transición
(la propone el contador con su firma; la decide el socio). «Nómina» sólo la ven contador y socio: recibe totales, nunca
nómina por persona. La empresa y el periodo salen de la ruta; ninguna vista escribe en el diario: lo hace `contabilizar()`
cuando el contador firma el acta de apertura o aprueba la provisión que vio.
"""
from datetime import date

from django.contrib import messages
from django.http import Http404, HttpResponse
from django.shortcuts import redirect, render
from django.views.decorators.http import require_POST

from despacho import reloj
from despacho.permisos import puede, requiere

from . import cierre, migracion, nomina, paralelo
from .contabilidad import nombre_periodo
from .migracion import ErrorMigracion
from .nomina import ErrorNomina
from .originales import leer_carga
from .views import _base

MENU, MENU_NOMINA = dict(m_par="on"), dict(m_nom="on")
ESTADOS_ACTA = {"borrador": "lista para firmar", "con_diferencias": "con diferencias", "firmada": "firmada", "sustituida": "sustituida"}


def _fecha(texto):
    try:
        return date.fromisoformat(str(texto or "").strip())
    except ValueError:
        return None


def _entero(texto):
    """Un identificador que llega del formulario: dígitos ASCII o 0 (que no existe), nunca un 500."""
    t = str(texto or "").strip()
    return int(t) if t.isascii() and t.isdigit() and len(t) <= 18 else 0


def _archivo(request, campo, error, codigo):
    """(nombre, contenido) de un archivo subido; vacío si no vino. Uno que excede el tope no se lee."""
    f = request.FILES.get(campo)
    if f is None:
        return "", b""
    contenido = leer_carga(f)
    if contenido is None:
        raise error(codigo, f"«{f.name}» excede 50 MB.")
    return f.name, contenido


def _permisos(request):
    rol = request.contexto.rol
    return {f"puede_{k}": puede(rol, p) for k, p in (
        ("cargar", "cargar_migracion"), ("firmar_apertura", "firmar_apertura"), ("clasificar", "clasificar_diferencia"),
        ("firmar_mes", "firmar_paralelo"), ("proponer", "proponer_transicion"), ("decidir", "decidir_transicion"))}


# ══════════════════════════════════════════════════════════════════════════════ Paralelo
@requiere("ver")
def inicio(request, rfc, periodo):
    etapa = paralelo.etapa()
    en_curso = migracion.acta_en_curso()
    acta = en_curso or etapa["acta"]
    meses = paralelo.meses(max(periodo, reloj.hoy().strftime("%Y-%m")))
    req = paralelo.requisitos() if etapa["acta"] is not None else None
    pendiente = paralelo.transicion_pendiente()
    return render(request, "libro/paralelo.html", _base(
        request, etapa=etapa, etapas=paralelo.ETAPAS, acta=acta, estados_acta=ESTADOS_ACTA, en_curso=en_curso, actas=migracion.actas(),
        apertura_ajena=migracion.apertura_en_libros() if etapa["acta"] is None else None,
        periodo_firma=acta.periodo_inicio if acta else None, periodo_firma_nombre=nombre_periodo(acta.periodo_inicio) if acta else "",
        meses=meses, requisitos=req, pendiente=pendiente, transiciones=paralelo.transiciones(), periodo_nombre=nombre_periodo(periodo),
        **_permisos(request), **MENU))


@requiere("ver")
def mes(request, rfc, periodo):
    etapa = paralelo.etapa()
    if etapa["acta"] is None:
        raise Http404("El paralelo empieza con el acta de apertura firmada.")
    comp = paralelo.vigente(periodo)
    return render(request, "libro/paralelo_mes.html", _base(
        request, etapa=etapa, comp=comp, estado=paralelo.estado_de(comp) if comp else None,
        docs_distintos=[d for d in comp.documentos if d[6] != "0.00"] if comp else [],
        docs_iguales=[d for d in comp.documentos if d[6] == "0.00"] if comp else [],
        diferencias=paralelo.diferencias_de(comp) if comp else [], historial=paralelo.historial(periodo), cierre=cierre.vigente(periodo),
        clases=paralelo.CLASES, ayuda=paralelo.AYUDA, solo_contador=paralelo.SOLO_CONTADOR, periodo_nombre=nombre_periodo(periodo),
        fuera=bool(etapa["transicion"] and periodo >= etapa["transicion"].oficial_desde) or periodo < etapa["acta"].periodo_inicio,
        **_permisos(request), **MENU))


@requiere("ver")
def plantilla(request, rfc, periodo, clase):
    if clase not in ("balanza", "partidas", "documentos"):
        raise Http404("Plantilla desconocida.")
    r = HttpResponse(migracion.csv_ejemplo(clase), content_type="text/csv; charset=utf-8")
    r["Content-Disposition"] = f'attachment; filename="contpaqi_{clase}.csv"'
    return r


@requiere("ver")
def acta_transicion(request, rfc, periodo, acta_id):
    acta = next((a for a in paralelo.transiciones() if a.id == acta_id), None)
    if acta is None:
        raise Http404("El acta no existe en esta empresa.")
    r = HttpResponse(paralelo.texto_acta(acta), content_type="text/plain; charset=utf-8")
    r["Content-Disposition"] = f'attachment; filename="acta_transicion_{rfc}_v{acta.version}.txt"'
    r["X-Huella"] = acta.hash
    return r


@requiere("ver")
@require_POST
def accion(request, rfc, periodo):
    P, que = request.POST, request.POST.get("accion", "")
    destino = redirect("libro:paralelo_mes" if que in ("comparar", "clasificar", "firmar_mes") else "libro:paralelo", rfc=rfc, periodo=periodo)
    try:
        if que == "cargar_apertura":
            nb, cb = _archivo(request, "balanza", ErrorMigracion, "MIG-FORMATO")
            np_, cp = _archivo(request, "partidas", ErrorMigracion, "MIG-FORMATO")
            acta = migracion.cargar(nb, cb, np_, cp, _fecha(P.get("corte")))
            if acta.estado == "borrador":
                messages.success(request, f"Acta de apertura v{acta.version}: {len(acta.partidas)} partidas y Σ partidas = saldo de control, al "
                                          "centavo. No se movió ningún saldo: falta la firma del contador.")
            else:
                messages.warning(request, f"Acta de diferencias v{acta.version}: {len(acta.diferencias)} diferencia(s). No se firma: se corrige "
                                          "en CONTPAQi o en el catálogo y se carga de nuevo (A52).")
        elif que == "firmar_apertura":
            acta = migracion.firmar(_entero(P.get("acta")), P.get("huella", ""), P.get("nota_sin_uuid", ""))
            messages.success(request, f"Acta de apertura v{acta.version} firmada: póliza {acta.poliza.folio} con {len(acta.partidas)} partidas, "
                                      "cada una con su documento de cartera. Empieza el paralelo; el libro oficial sigue en CONTPAQi (DEC-01).")
        elif que == "comparar":
            nb, cb = _archivo(request, "balanza", paralelo.ErrorParalelo, "PAR-FORMATO")
            nd, cd = _archivo(request, "documentos", paralelo.ErrorParalelo, "PAR-FORMATO")
            comp = paralelo.comparar(periodo, nb, cb, nd, cd)
            n = len(comp.diferencias)
            messages.success(request, f"Comparación v{comp.version} de {nombre_periodo(periodo)} contra el cierre v{comp.cierre_version}: "
                                      + ("sin diferencias. Falta la firma del contador." if not n else
                                         f"{n} diferencia(s); cada una se clasifica con su nota"
                                         + (f" ({comp.resumen['heredadas']} conservan la que ya tenían)." if comp.resumen["heredadas"] else ".")))
        elif que == "clasificar":
            paralelo.clasificar(_entero(P.get("comparacion")), P.get("clave", ""), P.get("clase", ""), P.get("nota", ""))
            messages.success(request, f"Diferencia clasificada como «{paralelo.CLASES[P.get('clase')].lower()}».")
        elif que == "firmar_mes":
            comp = paralelo.firmar(_entero(P.get("comparacion")), P.get("huella", ""))
            messages.success(request, f"{nombre_periodo(comp.periodo).capitalize()} conciliado y firmado por {comp.firmada_por}: van "
                                      f"{len(paralelo.racha())} cierre(s) del paralelo.")
        elif que == "proponer":
            acta = paralelo.proponer_transicion()
            messages.success(request, f"Acta de transición v{acta.version} propuesta con tu firma: el libro oficial sería este sistema desde "
                                      f"{nombre_periodo(acta.oficial_desde)}. La decide el socio.")
        elif que == "decidir":
            acta = paralelo.decidir_transicion(_entero(P.get("acta")), P.get("decision") == "aprobar", P.get("motivo", ""), P.get("huella", ""))
            if acta.estado == "aprobada":
                messages.success(request, f"Acta de transición v{acta.version} aprobada: desde {nombre_periodo(acta.oficial_desde)} el libro "
                                          "oficial es este sistema.")
            else:
                messages.warning(request, f"Acta de transición v{acta.version} rechazada: el paralelo continúa y el libro oficial sigue en CONTPAQi.")
        else:
            messages.error(request, "Acción desconocida.")
    except ErrorMigracion as e:                           # (ErrorParalelo hereda de ErrorMigracion)
        messages.error(request, f"{e.codigo} · {e.mensaje}")
    return destino


# ══════════════════════════════════════════════════════════════════════════════ Nómina externa (acceso restringido · V-16)
@requiere("ver_nomina")
def nominas(request, rfc, periodo):
    registrar = puede(request.contexto.rol, "registrar_nomina")
    filas = []
    for n in nomina.nominas(periodo):
        e = nomina.estado_de(n)
        ficha = nomina.ficha(n) if registrar and e["clave"] == "registrada" else None
        filas.append(dict(n=n, estado=e, ficha=ficha, totales=[(nomina.NOMBRES[c], getattr(n, c)) for c in nomina.CAMPOS]))
    return render(request, "libro/nomina.html", _base(
        request, filas=filas, abiertas=nomina.abiertas(), puede_registrar=registrar, funciones=nomina.FUNCIONES.values(),
        periodo_nombre=nombre_periodo(periodo), conceptos=list(nomina.NOMBRES.values()), **MENU_NOMINA))


@requiere("ver_nomina")
@require_POST
def nomina_accion(request, rfc, periodo):
    P, que = request.POST, request.POST.get("accion", "")
    try:
        if que == "registrar":
            nombre, contenido = _archivo(request, "resumen", ErrorNomina, "NOM-FORMATO")
            n = nomina.registrar_resumen(P.get("clave", ""), _fecha(P.get("fecha")), P.get("descripcion", ""), nombre, contenido)
            messages.success(request, f"Resumen de {n.clave} registrado: sólo totales. No se movió ningún saldo: revisa la póliza de provisión "
                                      "y apruébala.")
        elif que == "aprobar":
            n, r = nomina.aprobar(_entero(P.get("nomina")), P.get("huella", ""))
            messages.success(request, f"Provisión de {n.clave} publicada con la póliza {r.folio}." if r.nuevo else
                             f"La provisión de {n.clave} ya estaba publicada ({r.folio}): no se registró otra vez.")
        elif que == "retirar":
            n = nomina.retirar(_entero(P.get("nomina")), P.get("motivo", ""))
            messages.success(request, f"Resumen de {n.clave} retirado.")
        else:
            messages.error(request, "Acción desconocida.")
    except ErrorNomina as e:
        messages.error(request, f"{e.codigo} · {e.mensaje}")
    return redirect("libro:nomina", rfc=rfc, periodo=periodo)
