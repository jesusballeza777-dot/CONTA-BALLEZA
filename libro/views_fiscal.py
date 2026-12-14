"""F09 · Pantallas de los papeles fiscales (M14 · A51): resumen del periodo, papel con su base, puente y faltantes,
parámetros con fuente y vigencia, y registro del acuse de lo que una persona presentó fuera de la aplicación.

Ninguna vista presenta, envía ni firma ante el SAT (regla 10) y ninguna escribe en el diario: todas llaman a
`libro.fiscal`. La empresa y el periodo salen de la ruta.
"""
from datetime import date
from decimal import Decimal

from django.contrib import messages
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import NoReverseMatch, reverse
from django.views.decorators.http import require_POST

from despacho.permisos import puede, requiere

from . import fiscal
from .contabilidad import nombre_periodo
from .fiscal import ErrorFiscal
from .models import AcuseFiscal, Cierre, ResolucionFiscal
from .originales import guardar_original, leer_carga
from .views import _base

MENU = dict(m_fis="on")
# A dónde lleva cada faltante (nombre de ruta y argumentos extra).
LIGAS = {"fiscal": ("fiscal", {}), "cartera": ("cartera", {"clave": "cxc"}), "polizas": ("polizas", {}), "bandeja": ("bandeja", {}),
         "facturas": ("facturas", {}), "balanza": ("balanza", {}), "estados": ("estados", {}), "inicio": ("inicio", {}),
         "cuentas": ("cuentas", {}), "auxiliares": ("mayor", {})}
TITULAR = {"iva": ("a_cargo", "IVA a cargo por flujo"), "retenciones": ("por_enterar", "Retenciones por enterar"), "isr": ("a_pagar", "ISR provisional a pagar")}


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
        ("proponer", "proponer_parametro_fiscal"), ("firmar", "firmar_parametro_fiscal"), ("revisar", "revisar_papel"),
        ("resolver", "resolver_faltante"), ("acuse", "registrar_acuse"))}


def _url(request, liga, clase=None):
    nombre, extra = LIGAS.get(liga, ("fiscal", {}))
    ctx = request.contexto
    try:
        url = reverse(f"libro:{nombre}", kwargs=dict(rfc=ctx.rfc, periodo=ctx.periodo, **extra))
    except NoReverseMatch:
        return ""
    return url + "#parametros" if nombre == "fiscal" and clase else url


def _titular(clase, cifras):
    campo, etiqueta = TITULAR[clase]
    return dict(etiqueta=etiqueta, importe=cifras.get(campo))


def bancos_fm(x):
    from .contabilidad import fm
    return fm(x)


@requiere("ver")
def hoja(request, rfc, periodo, clase):
    """F15.5 · La hoja de captura del papel revisado en Excel o PDF (con RFC, razón social, periodo, versión y fecha)."""
    from django.http import HttpResponse
    from . import declaracion, exportar
    try:
        r = declaracion.reporte(clase, periodo)
    except ErrorFiscal as e:
        raise Http404(e.mensaje)
    empresa = request.contexto.empresa
    if request.GET.get("formato") == "pdf":
        resp = HttpResponse(exportar.pdf([r], empresa), content_type=exportar.PDF)
        ext = "pdf"
    else:
        resp = HttpResponse(exportar.excel([r], empresa), content_type=exportar.XLSX)
        ext = "xlsx"
    resp["Content-Disposition"] = f'attachment; filename="{exportar.nombre_archivo(r, empresa, ext)}"'
    return resp


@requiere("ver")
def inicio(request, rfc, periodo):
    try:
        papeles = fiscal.resumen(periodo)
        u = fiscal.umbral(periodo)
        _, fin = fiscal._periodo(periodo)
    except ErrorFiscal as e:
        raise Http404(e.mensaje)
    for p in papeles:
        p["titular"] = _titular(p["clase"], p["papel"]["cifras"])
        p["detienen"] = [f for f in p["papel"]["faltantes"] if f["bloquea"]]
        p["avisos"] = [f for f in p["papel"]["faltantes"] if not f["bloquea"] and not f["resolucion"]]
    acuses = list(AcuseFiscal.objects.filter(papel__periodo=periodo).select_related("papel", "fuente").order_by("id"))
    from . import declaracion
    return render(request, "libro/fiscal.html", _base(
        request, papeles=papeles, umbral=u, parametros=fiscal.parametros(fin), historial=fiscal.historial_parametros(), claves=fiscal.CLAVES,
        acuses=acuses, leidos=declaracion.acuses_leidos(periodo), periodo_nombre=nombre_periodo(periodo), fin=fin, preliminar=fiscal.perfil_preliminar(fin),
        cierre=Cierre.objects.filter(periodo=periodo, estado="cerrado").first(), **_permisos(request), **MENU))


@requiere("ver")
def papel(request, rfc, periodo, clase):
    if clase not in fiscal.CLASES:
        raise Http404("El papel es de IVA, de retenciones o de ISR.")
    try:
        e = fiscal.estado(clase, periodo)
    except ErrorFiscal as err:
        raise Http404(err.mensaje)
    versiones = fiscal.versiones(clase, periodo)
    congelado = None
    if request.GET.get("v"):
        congelado = next((v for v in versiones if str(v.version) == request.GET["v"]), None)
        if congelado is None:
            raise Http404("Esa versión del papel no existe.")
    integro = fiscal.integro(congelado) if congelado is not None else None       # antes de adornar el contenido para la pantalla
    p = congelado.contenido if congelado is not None else e["papel"]
    for f in p["faltantes"]:
        f["url"] = _url(request, f["liga"], clase) if f.get("liga") else ""
    grupos = {}
    for f in p["filas"]:
        grupos.setdefault(f.get("lado") or f.get("grupo") or "", []).append(f)
    totales = {k: sum((Decimal(f.get("iva") or f.get("importe") or "0") for f in fs), Decimal("0.00")) for k, fs in grupos.items()}
    resoluciones = list(ResolucionFiscal.objects.filter(periodo=periodo, clase=clase).order_by("id"))
    acuse = AcuseFiscal.objects.filter(papel=e["version"]).select_related("fuente").first() if e["version"] is not None else None
    from . import declaracion
    hoja = declaracion.hoja_de(e["version"]) if e["version"] is not None and congelado is None and fiscal.integro(e["version"]) else None
    return render(request, f"libro/fiscal_{clase}.html", _base(
        request, e=e, p=p, c=p["cifras"], clase=clase, nombre=fiscal.CLASES[clase], grupos=grupos, totales=totales, versiones=versiones,
        congelado=congelado, integro=integro, resoluciones=resoluciones, acuse=acuse, hoja=hoja,
        detienen=[f for f in p["faltantes"] if f["bloquea"]], titular=_titular(clase, p["cifras"]), periodo_nombre=nombre_periodo(periodo),
        cierre=Cierre.objects.filter(periodo=periodo, estado="cerrado").first(), **_permisos(request), **MENU))


@requiere("ver")
@require_POST
def accion(request, rfc, periodo):
    P, que = request.POST, request.POST.get("accion", "")
    clase = P.get("clase", "")
    destino = redirect("libro:fiscal_papel", rfc=rfc, periodo=periodo, clase=clase) if clase in fiscal.CLASES else redirect("libro:fiscal", rfc=rfc, periodo=periodo)
    try:
        if que == "proponer":
            p = fiscal.proponer_parametro(P.get("clave", ""), P.get("valor", ""), P.get("fuente", ""), _fecha(P.get("consultado_el")),
                                          _fecha(P.get("desde")), _fecha(P.get("hasta")))
            messages.success(request, f"Parámetro «{p.clave}» propuesto con su fuente, del {p.vigente_desde:%d/%m/%Y} al {p.vigente_hasta:%d/%m/%Y}. "
                                      "No cuenta para ningún papel hasta que lo firme el fiscalista.")
        elif que == "firmar":
            p = fiscal.firmar_parametro(_entero(P.get("parametro")))
            messages.success(request, f"Parámetro «{p.clave}» firmado por {p.firmado_por}: rige del {p.vigente_desde:%d/%m/%Y} al {p.vigente_hasta:%d/%m/%Y}.")
        elif que == "resolver":
            r = fiscal.resolver(clase, periodo, P.get("clave", ""), P.get("decision", ""), P.get("motivo", ""))
            messages.success(request, f"Faltante resuelto por {r.por}: queda su decisión y su motivo en el papel.")
        elif que == "revisar":
            v = fiscal.revisar(clase, periodo, P.get("huella_vista", ""), P.get("nota", ""), P.get("motivo", ""))
            messages.success(request, f"Papel de {fiscal.CLASES[clase]} revisado: versión {v.version} congelada con su huella. "
                                      "La presentación la hace una persona fuera de la aplicación; aquí sólo se registra su acuse.")
        elif que == "devolver":
            h = fiscal.devolver(clase, periodo, P.get("motivo", ""))
            messages.success(request, f"Papel devuelto al contador: nace el hallazgo {h.id} con el motivo.")
        elif que == "acuse":
            fiscal.exigir_acuse()                    # X4 · antes de guardar el archivo: quien no puede registrar no deja originales
            fuente = None
            f = request.FILES.get("archivo")
            if f is not None:
                contenido = leer_carga(f)
                if contenido is None:
                    raise ErrorFiscal("FIS-ACUSE", "El archivo del acuse excede 50 MB.")
                fuente, _ = guardar_original(f.name, contenido, origen="acuse")
            a = fiscal.registrar_acuse(clase, periodo, P.get("numero_operacion", ""), _fecha(P.get("fecha")), P.get("presento", ""),
                                       P.get("importe", ""), fuente)
            messages.success(request, f"Acuse {a.numero_operacion} registrado: el papel queda «Presentado». La aplicación no presentó nada: "
                                      f"dejó constancia de lo que presentó {a.presento}.")
        elif que == "acuse_leido":
            from . import declaracion                # F15.5 · sólo si coincide con la hoja del papel revisado; si no, aviso y nada
            a = declaracion.registrar_desde_insumo(_entero(P.get("insumo")), P.get("presento", ""))
            messages.success(request, f"Acuse {a.numero_operacion} registrado desde su lectura: coincide con la hoja del papel revisado "
                                      f"({bancos_fm(a.importe)}). La aplicación no presentó nada.")
        else:
            messages.error(request, "Acción desconocida.")
    except ErrorFiscal as e:
        messages.error(request, f"{e.codigo} · {e.mensaje}")
    return destino
