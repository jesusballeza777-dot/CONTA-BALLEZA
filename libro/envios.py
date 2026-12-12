"""F10 · Archivos para el SAT (biblia §3.1 N-09, N-10 · M14 · A25 · V-08 · V-09): del libro cerrado al archivo listo para
que una persona lo presente, y el acuse de esa presentación.

Tres mensuales —catálogo de cuentas, balanza de comprobación y DIOT— y tres a requerimiento —pólizas del periodo, auxiliar
de cuentas y auxiliar de folios—. `preparar()` arma el archivo como saldría hoy, lo valida contra su esquema y lo cuadra
contra su origen (la balanza congelada del cierre o el papel de IVA revisado). `generar()` lo congela con su huella en
`envio_sat` sólo si nada lo detiene: sin XSD en verde o sin cuadre, no hay archivo (V-08 · V-09). Una balanza de un periodo
ya presentado sale complementaria con la fecha de su última modificación.

Nada se envía, se firma ni se sella desde aquí (regla 10 · DEC-03): la persona descarga, presenta en el portal del SAT y
`registrar_acuse()` deja constancia. Ninguna función llama a `contabilizar()`.
"""
import hashlib
import re
from datetime import date

from django.conf import settings
from django.utils import timezone

from despacho import reloj
from despacho.bitacora import registrar, transaccion_empresa
from despacho.contexto import actual
from despacho.permisos import puede

from . import cierre, consultas, diot, electronica
from .contabilidad import nombre_periodo
from .electronica import ErrorEsquema
from .models import AcuseEnvio, EfectoExterno, EnvioSat, Poliza

CLASES = {"catalogo": "Catálogo de cuentas", "balanza": "Balanza de comprobación", "diot": "DIOT", "polizas": "Pólizas del periodo",
          "auxiliar_cuentas": "Auxiliar de cuentas", "auxiliar_folios": "Auxiliar de folios"}
MENSUALES = ("catalogo", "balanza", "diot")
A_REQUERIMIENTO = electronica.A_REQUERIMIENTO
NUMERO = {"AF": (re.compile(r"[A-Z]{3}[0-9]{7}/[0-9]{2}\Z"), "número de orden (tres letras, siete dígitos, diagonal y dos dígitos: ABC1234567/26)"),
          "FC": (re.compile(r"[A-Z]{3}[0-9]{7}/[0-9]{2}\Z"), "número de orden (tres letras, siete dígitos, diagonal y dos dígitos: ABC1234567/26)"),
          "DE": (re.compile(r"[A-Z]{2}[0-9]{12}\Z"), "número de trámite (dos letras y doce dígitos: DE202612345678)"),
          "CO": (re.compile(r"[A-Z]{2}[0-9]{12}\Z"), "número de trámite (dos letras y doce dígitos: CO202612345678)")}


class ErrorEnvio(ValueError):
    def __init__(self, codigo, mensaje):
        self.codigo, self.mensaje = codigo, mensaje
        super().__init__(f"{codigo} · {mensaje}")


def _texto(v, n=400):
    return " ".join(str(v or "").split())[:n]


def _exigir(permiso, mensaje):
    if not puede(actual().rol, permiso):
        registrar("PERMISO_DENEGADO", {"permiso": permiso})
        raise ErrorEnvio("ENV-PERMISO", mensaje)


def _periodo(periodo):
    if not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", str(periodo or "")):
        raise ErrorEnvio("ENV-PERIODO", "El periodo se escribe AAAA-MM.")
    return consultas.limites(periodo)


def solicitud_valida(solicitud):
    """Normaliza la solicitud de un archivo a requerimiento: tipo (AF, FC, DE, CO) y su número de orden o de trámite."""
    tipo = _texto((solicitud or {}).get("tipo")).upper()
    numero = _texto((solicitud or {}).get("numero")).upper()
    if tipo not in NUMERO:
        raise ErrorEnvio("ENV-SOLICITUD", "Indica el tipo de solicitud: acto de fiscalización (AF), fiscalización compulsa (FC), devolución (DE) "
                                          "o compensación (CO).")
    patron, forma = NUMERO[tipo]
    if not patron.match(numero):
        raise ErrorEnvio("ENV-SOLICITUD", f"La solicitud {tipo} pide su {forma}.")
    return dict(tipo=tipo, numero=numero)


# ══════════════════════════════════════════════════════════════════════════════ Consulta
def vigente(clase, periodo, variante=""):
    return EnvioSat.objects.filter(clase=clase, periodo=periodo, variante=variante).exclude(estado="sustituido").defer("contenido").first()


def versiones(periodo, clase=None):
    qs = EnvioSat.objects.filter(periodo=periodo).defer("contenido").select_related("acuse", "acuse__fuente")
    return list((qs.filter(clase=clase) if clase else qs).order_by("clase", "variante", "-version"))


def integro(e):
    """El archivo guardado sigue siendo el que se generó."""
    return hashlib.sha256(bytes(e.contenido)).hexdigest() == e.hash


def _presentada_antes(periodo):
    """¿Ya salió del despacho una balanza de este periodo? Con eso, la que se genere ahora es complementaria."""
    if AcuseEnvio.objects.filter(envio__periodo=periodo, envio__clase="balanza").exists():
        return True
    propias = {_referencia(a.envio, a.folio) for a in AcuseEnvio.objects.filter(envio__periodo=periodo).select_related("envio")}
    return EfectoExterno.objects.filter(periodo=periodo, clase="balanza_enviada").exclude(referencia__in=propias).exists()


def _ultima_modificacion(periodo, c):
    """Fecha de la última modificación contable de la balanza: la última póliza validada del periodo (o la del cierre)."""
    ini, fin = consultas.limites(periodo)
    ultima = Poliza.objects.filter(fecha_economica__range=(ini, fin)).order_by("-validado_en").values_list("validado_en", flat=True).first()
    if getattr(settings, "FECHA_OPERATIVA", None):
        return reloj.hoy()                # demostraciones y pruebas: los sellos de tiempo son del día en que se corren, no de la fecha operativa
    momento = max(x for x in (ultima, c.cerrado_en) if x is not None)
    return timezone.localtime(momento).date()


def _referencia(e, folio):
    return f"{CLASES[e.clase]} v{e.version}{' ' + e.variante if e.variante else ''} · folio {folio}"


# ══════════════════════════════════════════════════════════════════════════════ Preparar (sólo lectura)
def preparar(clase, periodo, solicitud=None):
    """El archivo como saldría hoy, con lo que lo detiene, la validación de esquema y el cuadre. No guarda nada."""
    if clase not in CLASES:
        raise ErrorEnvio("ENV-CLASE", "El archivo es el catálogo, la balanza, la DIOT, las pólizas o un auxiliar.")
    _periodo(periodo)
    rfc = actual().rfc
    out = dict(clase=clase, nombre=CLASES[clase], periodo=periodo, detienen=[], contenido=None, nombre_archivo="", tipo_envio=None,
               fecha_modificacion=None, cuadre=[], errores=[], resumen={}, origen={}, variante="", solicitud={}, esquema="", esquema_hash="")
    if clase == "diot":
        d = diot.preparar(periodo)
        out.update(detienen=[f["texto"] for f in d["detienen"]], cuadre=d["cuadre"], resumen=d["cifras"], diot=d, esquema=diot.LAYOUT,
                   esquema_hash=diot.HUELLA_LAYOUT, nombre_archivo=diot.nombre_archivo(rfc, periodo),
                   origen=dict(papel="iva", papel_version=d["papel"]["version"] if d["papel"] else None, papel_hash=d["papel"]["hash"] if d["papel"] else None))
        if not d["renglones"] and not out["detienen"]:
            out["detienen"].append("El papel de IVA no trae IVA acreditable pagado en el periodo: la DIOT «sin operaciones» se presenta en el "
                                   "portal; aquí no se genera un archivo vacío.")
        if not out["detienen"]:
            out["contenido"] = d["texto"]
            escrito = diot.leer(d["texto"])
            if any(len(r) != 54 for r in escrito) or len(escrito) != len(d["renglones"]):
                out["errores"].append("El archivo no trae 54 campos en cada renglón.")
        return _cerrar(out)

    out["esquema"] = electronica.ESQUEMA
    try:
        out["esquema_hash"] = electronica.huella_esquema(clase)
    except ErrorEsquema as e:
        out["detienen"] += e.errores
        return _cerrar(out)
    if clase == "catalogo":
        xml, resumen = electronica.xml_catalogo(rfc, periodo)
        codigos = resumen.pop("codigos")
        _, fin = consultas.limites(periodo)
        from .models import PolizaLinea
        con_mov = set(PolizaLinea.objects.filter(poliza__fecha_economica__lte=fin).values_list("cuenta_id", flat=True).distinct())
        fuera = sorted(con_mov - set(codigos))
        out.update(contenido=xml, resumen=resumen, nombre_archivo=electronica.nombre_archivo(clase, rfc, periodo), origen=dict(cuentas=resumen["cuentas"]),
                   cuadre=[dict(texto="Toda cuenta con movimientos hasta el periodo está en el catálogo", xml=str(len(con_mov) - len(fuera)),
                                libro=str(len(con_mov)), cuadra=not fuera, detalle=", ".join(fuera[:8]))])
        if not codigos:
            out["detienen"].append("La empresa no tiene catálogo de cuentas.")
        return _cerrar(out)

    c = cierre.vigente(periodo)
    retenida = cierre.retenida(periodo)
    if retenida:
        out["detienen"].append(retenida + " La contabilidad electrónica sale del libro cerrado.")
        return _cerrar(out)
    out["origen"] = dict(cierre_version=c.version, hash_balanza=c.hash_balanza)
    if clase == "balanza":
        e = vigente("balanza", periodo)
        tipo = "C" if _presentada_antes(periodo) else "N"
        if e is not None and e.origen.get("hash_balanza") == c.hash_balanza and (e.estado == "presentado" or e.tipo_envio == tipo):
            # El archivo vigente salió de este mismo cierre: el de hoy es ése (ni complementaria de sí mismo ni otra fecha de modificación).
            tipo, modificada = e.tipo_envio, e.fecha_modificacion
        else:
            modificada = _ultima_modificacion(periodo, c) if tipo == "C" else None
        xml, resumen = electronica.xml_balanza(rfc, periodo, c.balanza, tipo, modificada)
        codigos = [x.codigo for x in electronica.cuentas_del_catalogo(consultas.limites(periodo)[1])]
        out.update(contenido=xml, resumen=resumen, tipo_envio=tipo, fecha_modificacion=modificada,
                   nombre_archivo=electronica.nombre_archivo(clase, rfc, periodo, tipo), cuadre=electronica.cuadre_balanza(xml, c.balanza, codigos))
        return _cerrar(out)
    try:
        sol = solicitud_valida(solicitud)
    except ErrorEnvio as e:
        out["detienen"].append(e.mensaje)
        return _cerrar(out)
    xml, resumen = dict(polizas=electronica.xml_polizas, auxiliar_cuentas=electronica.xml_auxiliar_cuentas,
                        auxiliar_folios=electronica.xml_auxiliar_folios)[clase](rfc, periodo, sol)
    out.update(contenido=xml, resumen=resumen, solicitud=sol, variante=sol["numero"], nombre_archivo=electronica.nombre_archivo(clase, rfc, periodo))
    if clase in ("polizas", "auxiliar_cuentas"):
        out["cuadre"] = electronica.cuadre_movimientos(resumen, periodo)
    else:
        _, pl = electronica.xml_polizas(rfc, periodo, sol)
        out["cuadre"] = [dict(texto="Comprobantes del auxiliar de folios = comprobantes de las pólizas del periodo", xml=str(resumen["comprobantes"]),
                              libro=str(pl["comprobantes"]), cuadra=resumen["comprobantes"] == pl["comprobantes"])]
    return _cerrar(out)


def _cerrar(out):
    if out["contenido"] is not None and out["clase"] != "diot":
        try:
            out["errores"] = electronica.validar(out["clase"], out["contenido"])
        except ErrorEsquema as e:
            out["errores"] = e.errores
    out["cuadra"] = all(x["cuadra"] for x in out["cuadre"])
    out["hash"] = hashlib.sha256(out["contenido"]).hexdigest() if out["contenido"] is not None else ""
    out["lista"] = out["contenido"] is not None and not out["detienen"] and not out["errores"] and out["cuadra"]
    return out


def estado(clase, periodo, variante="", solicitud=None):
    """El archivo vigente frente al de hoy: generado, presentado, y si el libro cambió después."""
    e = vigente(clase, periodo, variante)
    p = preparar(clase, periodo, solicitud if solicitud is not None else (e.solicitud if e is not None else None))
    al_dia = e is not None and p["hash"] == e.hash
    if e is None:
        marca = "Sin generar"
    else:
        marca = ("Presentado" if e.estado == "presentado" else "Generado") + (f" v{e.version}" if al_dia else f" v{e.version} · el libro cambió")
    return dict(clase=clase, nombre=CLASES[clase], envio=e, hoy=p, al_dia=al_dia, marca=marca)


def resumen(periodo):
    return [estado(c, periodo) for c in MENSUALES]


# ══════════════════════════════════════════════════════════════════════════════ Generar (congela el archivo)
def generar(clase, periodo, solicitud=None, motivo=""):
    """Congela el archivo de hoy con su huella. Sin esquema en verde o sin cuadre no se genera; el intento queda en la bitácora."""
    _exigir("generar_envio", "Los archivos para el SAT los genera el contador o el fiscalista.")
    r = _generar(clase, periodo, solicitud, _texto(motivo))
    if isinstance(r, ErrorEnvio):
        registrar("ENVIO_DETENIDO", {"periodo": periodo, "clase": clase, "codigo": r.codigo, "mensaje": r.mensaje[:400]})
        raise r
    return r


@transaccion_empresa
def _generar(clase, periodo, solicitud, motivo):
    try:
        p = preparar(clase, periodo, solicitud)
    except ErrorEnvio as e:
        return e
    nombre = f"{CLASES[clase]} de {nombre_periodo(periodo)}"
    if p["detienen"]:
        return ErrorEnvio("ENV-DETENIDO", f"{nombre} no se genera: {p['detienen'][0]}")
    if p["errores"]:
        return ErrorEnvio("ENV-XSD", f"{nombre} no pasa la validación de su esquema: {p['errores'][0]}")
    if not p["cuadra"]:
        malo = next(x for x in p["cuadre"] if not x["cuadra"])
        return ErrorEnvio("ENV-CUADRE", f"{nombre} no se genera: no cuadra con su origen — {malo['texto']}: archivo {malo['xml']}, "
                                        f"{'papel' if clase == 'diot' else 'libro'} {malo['libro']}.")
    previo = EnvioSat.objects.select_for_update().filter(clase=clase, periodo=periodo, variante=p["variante"]).exclude(estado="sustituido").first()
    if previo is not None:
        if previo.hash == p["hash"]:
            return previo                                        # idempotente: el mismo archivo no se genera dos veces
        if len(motivo) < 5:
            return ErrorEnvio("ENV-MOTIVO", f"Ya hay una versión {previo.version} {previo.estado}: indica por qué se genera una nueva"
                                            f"{' (lo presentado se corrige con un envío complementario que presenta una persona)' if previo.estado == 'presentado' else ''}.")
        EnvioSat.objects.filter(pk=previo.pk).update(estado="sustituido")
    ctx = actual()
    e = EnvioSat.objects.create(
        periodo=periodo, clase=clase, variante=p["variante"], version=(previo.version + 1) if previo else 1, estado="generado",
        tipo_envio=p["tipo_envio"], fecha_modificacion=p["fecha_modificacion"], solicitud=p["solicitud"], nombre_archivo=p["nombre_archivo"],
        contenido=p["contenido"], bytes=len(p["contenido"]), hash=p["hash"], esquema=p["esquema"], esquema_hash=p["esquema_hash"],
        origen=p["origen"], cuadre=p["cuadre"], resumen=p["resumen"], motivo=motivo if previo else "", generado_por=ctx.nombre_usuario,
        generado_rol=ctx.rol, generado_en=timezone.now())
    registrar("ENVIO_GENERADO", {"periodo": periodo, "clase": clase, "variante": e.variante, "version": e.version, "archivo": e.nombre_archivo,
                                 "hash": e.hash, "bytes": e.bytes, "tipo_envio": e.tipo_envio, "esquema": e.esquema, "esquema_hash": e.esquema_hash,
                                 "origen": e.origen, "sustituye": previo.version if previo else None, "motivo": e.motivo})
    return e


def descargar(envio_id):
    """El archivo tal como se generó, si su huella sigue siendo la suya. La descarga queda en la bitácora."""
    if not puede(actual().rol, "descargar_envio"):
        registrar("PERMISO_DENEGADO", {"permiso": "descargar_envio", "envio": envio_id})
        raise ErrorEnvio("ENV-PERMISO", "Los archivos para el SAT los descarga el contador, el fiscalista o el socio.")
    e = EnvioSat.objects.filter(pk=envio_id).first()
    if e is None:
        raise ErrorEnvio("ENV-ARCHIVO", "Ese archivo no existe en esta empresa.")
    if not integro(e):
        raise ErrorEnvio("ENV-HUELLA", "El archivo guardado ya no coincide con su huella: no se entrega.")
    registrar("ENVIO_DESCARGADO", {"envio": e.id, "periodo": e.periodo, "clase": e.clase, "version": e.version, "hash": e.hash})
    return e


# ══════════════════════════════════════════════════════════════════════════════ F10.4 · Acuse de la presentación humana
def exigir_acuse():
    """X4 · Quién registra un acuse. La pantalla lo pregunta antes de guardar el archivo que se adjunta (y la negación queda
    en la bitácora: aquí no hay transacción que se la lleve)."""
    _exigir("registrar_acuse", "El acuse de la presentación lo registra el contador o el fiscalista.")


@transaccion_empresa
def registrar_acuse(envio_id, folio, fecha, presento, fuente=None):
    """Una persona presentó el archivo fuera de la aplicación; aquí queda su acuse y el archivo pasa a «Presentado»."""
    if not puede(actual().rol, "registrar_acuse"):
        raise ErrorEnvio("ENV-PERMISO", "El acuse de la presentación lo registra el contador o el fiscalista.")
    folio, presento = _texto(folio, 80), _texto(presento, 120)
    if not folio or not presento or not isinstance(fecha, date):
        raise ErrorEnvio("ENV-ACUSE", "Indica el folio del acuse, la fecha y quién presentó.")
    e = EnvioSat.objects.select_for_update().filter(pk=envio_id).first()
    if e is None:
        raise ErrorEnvio("ENV-ACUSE", "Ese archivo no existe en esta empresa.")
    if e.estado == "presentado":
        if e.acuse.folio == folio:
            return e.acuse
        raise ErrorEnvio("ENV-ACUSE", f"La versión {e.version} ya tiene su acuse ({e.acuse.folio}). Un envío complementario nace de generar una versión nueva.")
    if e.estado == "sustituido":
        raise ErrorEnvio("ENV-ACUSE", f"La versión {e.version} fue sustituida sin presentarse: el acuse se registra en la versión vigente.")
    if not integro(e):
        raise ErrorEnvio("ENV-HUELLA", "El archivo guardado ya no coincide con su huella: no se registra un acuse sobre él.")
    # X1 · Lo que sale del despacho con cifras del periodo sale de un periodo cerrado: con el mes abierto, el libro podría
    # cambiar después de presentada la DIOT sin pasar por la reapertura y sus firmas (DEC-40).
    if e.clase == "diot" and not cierre.vigente(e.periodo):
        raise ErrorEnvio("ENV-ACUSE", f"{nombre_periodo(e.periodo).capitalize()} no tiene un cierre liberado: el acuse de la DIOT se registra "
                                      "cuando el periodo está cerrado, como el de la declaración.")
    ctx = actual()
    a = AcuseEnvio.objects.create(envio=e, folio=folio, fecha_presentacion=fecha, presento=presento, fuente=fuente,
                                  registrado_por=ctx.nombre_usuario, registrado_en=timezone.now())
    EnvioSat.objects.filter(pk=e.pk).update(estado="presentado")
    efecto = None
    if e.clase != "catalogo":                 # DEC-40 · lo que sale con cifras del periodo: reabrirlo pedirá la firma del socio
        efecto = "declaracion_presentada" if e.clase == "diot" else "balanza_enviada"
        EfectoExterno.objects.get_or_create(periodo=e.periodo, clase=efecto, referencia=_referencia(e, folio),
                                            defaults=dict(fecha=fecha, registrado_por=ctx.nombre_usuario, registrado_en=timezone.now()))
    registrar("ACUSE_ENVIO", {"periodo": e.periodo, "clase": e.clase, "variante": e.variante, "version": e.version, "folio": folio,
                              "fecha": fecha.isoformat(), "presento": presento, "hash": e.hash, "efecto_externo": efecto,
                              "huella_archivo": fuente.huella if fuente is not None else None})
    return a
