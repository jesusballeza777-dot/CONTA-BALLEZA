"""F12.2 · Paralelo con CONTPAQi: comparador mensual y transición (biblia §17.2 · M17 · A27 · A52 · DEC-01).

Mientras dura el paralelo el libro oficial sigue en CONTPAQi. Cada mes, con el cierre ya liberado en el sistema, se cargan
la balanza y la relación de documentos abiertos de CONTPAQi y se comparan por cuenta y por documento (UUID; sin UUID, tipo,
RFC y folio). Cada diferencia la clasifica una persona —error propio, criterio aprobado, fecha o dato faltante— con su nota.
Un error propio o un dato faltante no se firma: se corrige (en CONTPAQi o reabriendo el mes) y se compara de nuevo. Con todo
clasificado y nada por corregir, el contador firma el mes: es un cierre conciliado.

Con los cierres conciliados que exige el parámetro `paralelo.cierres_conciliados` (seis), consecutivos desde el inicio, y un
respaldo de la empresa restaurado con éxito, el contador propone el acta de transición y el socio la decide. Nada de esto
escribe en el diario.
"""
import hashlib
import json
from decimal import Decimal

from django.utils import timezone

from despacho import reloj
from despacho.bitacora import registrar, transaccion_empresa
from despacho.contexto import actual
from despacho.models import PruebaRestauracion
from despacho.permisos import puede

from . import cartera, cierre, consultas, migracion, parametros
from .contabilidad import CERO, nombre_periodo
from .migracion import ErrorMigracion
from .models import ActaTransicion, Aplicacion, Comparacion, Cuenta
from .originales import guardar_original

CLASES = {"error_propio": "Error propio", "criterio_aprobado": "Criterio aprobado", "fecha": "Fecha", "dato_faltante": "Dato faltante"}
AYUDA = {"error_propio": "Un registro equivocado en uno de los dos libros: se corrige y se compara de nuevo.",
         "criterio_aprobado": "Los dos libros aplican criterios distintos y el contador aprueba el del sistema.",
         "fecha": "El mismo hecho quedó en meses distintos: se empareja solo en el mes siguiente.",
         "dato_faltante": "Falta un documento o un dato en uno de los dos libros: se consigue y se compara de nuevo."}
POR_CORREGIR = ("error_propio", "dato_faltante")           # no se firma un mes con una de éstas viva
SOLO_CONTADOR = ("criterio_aprobado",)
ETAPAS = {"sin_migracion": "Sin migración", "apertura": "Apertura", "paralelo": "Paralelo", "transicion": "Transición"}
NOTA_MINIMA = 10


class ErrorParalelo(ErrorMigracion):
    pass


def _s(x):
    return f"{Decimal(x):.2f}"


def _h(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf8")).hexdigest()


def _texto(v, n=500):
    return " ".join(str(v or "").split())[:n]


def _exigir(permiso, mensaje):
    if not puede(actual().rol, permiso):
        e = ErrorParalelo("PAR-PERMISO", mensaje)
        e.permiso_denegado = {"permiso": permiso}
        raise e


def _siguiente(periodo):
    a, m = int(periodo[:4]), int(periodo[5:])
    return f"{a + (m == 12)}-{m % 12 + 1:02d}"


# ══════════════════════════════════════════════════════════════════════════════ Etapa (Apertura → Paralelo → Transición)
def transicion_aprobada():
    return ActaTransicion.objects.filter(estado="aprobada").first()


def etapa():
    """En qué etapa del §17.2 está la empresa y cuál es su libro oficial (DEC-01)."""
    acta, trans = migracion.acta_firmada(), transicion_aprobada()
    if trans is not None:
        clave = "transicion"
        oficial = f"Este sistema, desde {nombre_periodo(trans.oficial_desde)} (acta de transición v{trans.version})."
    elif acta is not None:
        clave = "paralelo"
        oficial = ("CONTPAQi. El libro oficial sigue en CONTPAQi hasta tener los cierres conciliados y la aprobación del socio "
                   "(DEC-01); lo que aquí se emite es de trabajo.")
    elif migracion.acta_en_curso() is not None:
        clave, oficial = "apertura", "CONTPAQi. La apertura todavía no se firma."
    else:
        clave, oficial = "sin_migracion", "Este sistema: la empresa no viene de una migración."
    return dict(clave=clave, nombre=ETAPAS[clave], oficial=oficial, acta=acta, transicion=trans)


def cierres_requeridos(fecha=None):
    n = parametros.entero("paralelo.cierres_conciliados", fecha or reloj.hoy())
    return n if n and n > 0 else None


# ══════════════════════════════════════════════════════════════════════════════ Comparar (prepara; no mueve saldos)
def _saldos_sistema(c):
    """Saldos finales de la balanza congelada del cierre, llevados al mismo nivel que la balanza de CONTPAQi: las subcuentas
    de terceros se acumulan en su cuenta de control."""
    prefijos = {consultas.prefijo(k): k for k in migracion.controles_todos()}
    out = {}
    for codigo, _ini, _debe, _haber, final in c.balanza["renglones"]:
        control = next((k for p, k in prefijos.items() if codigo.startswith(p)), None)
        out[control or codigo] = out.get(control or codigo, CERO) + Decimal(final)
    return out


def _documentos_sistema(corte):
    """Documentos con saldo al corte: {llave: fila}. La llave es el UUID; sin UUID, tipo|RFC|folio."""
    out, extranjeros = {}, {}
    for tipo in migracion.ROL:
        for f in cartera.filas(tipo, corte):
            if f.saldo:
                d = f.doc
                llave = str(d.uuid_cfdi) if d.uuid_cfdi else f"{tipo}|{d.tercero.rfc}|{d.folio}"
                out[llave] = dict(tipo=tipo, rfc=d.tercero.rfc, nombre=d.tercero.nombre, folio=d.folio, uuid=str(d.uuid_cfdi or "") or None,
                                  saldo=f.saldo, moneda=d.moneda, unidades=None)
                if d.total_original is not None:
                    out[llave]["unidades"] = d.insoluto_original
                    extranjeros[d.id] = out[llave]
    # F04FX · el saldo en unidades al corte: el de hoy más lo que se aplicó después.
    if extranjeros:
        for a in Aplicacion.objects.filter(documento_id__in=list(extranjeros), fecha_efecto__gt=corte, importe_original__isnull=False):
            extranjeros[a.documento_id]["unidades"] += a.importe_original
    return out


def _comparar(c, balanza, documentos):
    """Arma los renglones por cuenta y por documento y la lista de diferencias. Sólo lee."""
    saldos, control_saldos, problemas, _ = migracion.mapear(balanza, comparar=True)
    contpaqi = dict(saldos)
    contpaqi.update(control_saldos)
    sistema = _saldos_sistema(c)
    nombres = dict(Cuenta.objects.filter(codigo__in=set(contpaqi) | set(sistema)).values_list("codigo", "nombre"))
    cuentas, diferencias = [], []
    for codigo in sorted(set(contpaqi) | set(sistema)):
        a, b = contpaqi.get(codigo, CERO), sistema.get(codigo, CERO)
        if not a and not b:
            continue
        cuentas.append([codigo, nombres.get(codigo, ""), _s(a), _s(b), _s(a - b)])
        if a != b:
            diferencias.append(dict(clave=f"C|{codigo}", clase="cuenta", referencia=codigo, descripcion=nombres.get(codigo, ""),
                                    contpaqi=_s(a), sistema=_s(b), diferencia=_s(a - b)))
    for p in problemas:
        if p["codigo"] == "MIG-SUMA":
            continue
        diferencias.append(dict(clave=f"X|{p.get('fila', 0)}|{p['codigo']}", clase="cuenta", referencia=p["codigo"], descripcion=p["texto"],
                                contpaqi="", sistema="", diferencia=""))
    # Por documento: primero por UUID; lo que no empareja, por tipo, RFC y folio.
    fin = consultas.limites(c.periodo)[1]
    nuestros = _documentos_sistema(fin)
    por_folio = {(d["tipo"], d["rfc"], d["folio"]): k for k, d in nuestros.items()}
    usados, renglones = set(), []
    for p in documentos:
        saldo = Decimal(p["saldo"])
        llave = p["uuid"] if p["uuid"] in nuestros else por_folio.get((p["tipo"], p["rfc"], p["folio"]))
        if llave in usados:
            llave = None
        mio = nuestros.get(llave)
        if mio is not None:
            usados.add(llave)
        if not saldo and mio is None:
            continue
        ref = p["uuid"] or f"{p['tipo']}|{p['rfc']}|{p['folio']}"
        moneda = p.get("moneda") or "MXN"
        nota, texto = ("" if mio else "sólo en CONTPAQi"), ("Saldo distinto" if mio else "Abierto en CONTPAQi y no en el sistema")
        if mio is None:
            b = CERO
        elif moneda == mio["moneda"]:
            # La partida en moneda extranjera se compara en sus unidades: en pesos dependería del tipo de cambio de cada sistema.
            b = mio["saldo"] if mio["unidades"] is None else mio["unidades"]
        else:
            b = mio["saldo"]
            nota = texto = f"En CONTPAQi está en {moneda} y en el sistema en {mio['moneda']}"
        if moneda != "MXN" and not nota:
            nota = f"en {moneda}"
        renglones.append([p["tipo"], p["rfc"], p["folio"], p["uuid"] or "", _s(saldo), _s(b), _s(saldo - b), nota])
        if saldo != b or (mio is not None and moneda != mio["moneda"]):
            diferencias.append(dict(clave=f"D|{ref}", clase="documento", referencia=f"{p['folio']} · {p['rfc']}",
                                    descripcion=texto + f" ({p['tipo']})",
                                    contpaqi=_s(saldo), sistema=_s(b), diferencia=_s(saldo - b)))
    for llave, d in sorted(nuestros.items()):
        if llave in usados:
            continue
        renglones.append([d["tipo"], d["rfc"], d["folio"], d["uuid"] or "", _s(CERO), _s(d["saldo"]), _s(-d["saldo"]), "sólo en el sistema"])
        diferencias.append(dict(clave=f"D|{llave}", clase="documento", referencia=f"{d['folio']} · {d['rfc']}",
                                descripcion=f"Abierto en el sistema y no en CONTPAQi ({d['tipo']})", contpaqi=_s(CERO), sistema=_s(d["saldo"]),
                                diferencia=_s(-d["saldo"])))
    return cuentas, renglones, diferencias


@transaccion_empresa
def comparar(periodo, nombre_balanza, contenido_balanza, nombre_documentos, contenido_documentos):
    """Carga el cierre del mes en CONTPAQi y lo compara con el cierre liberado del sistema, por cuenta y por documento."""
    ctx = actual()
    _exigir("cargar_migracion", "Tu función consulta: lo exportado de CONTPAQi lo carga el auxiliar o el contador.")
    e = etapa()
    if e["clave"] == "transicion":
        # Los meses del acta aprobada son su evidencia: ni los siguientes ni ésos se comparan de nuevo.
        raise ErrorParalelo("PAR-ETAPA", f"Desde {nombre_periodo(e['transicion'].oficial_desde)} el libro oficial es este sistema: el paralelo "
                                         "terminó con el acta de transición aprobada y sus comparaciones firmadas ya no se sustituyen.")
    if e["acta"] is None:
        raise ErrorParalelo("PAR-ETAPA", "El paralelo empieza con el acta de apertura firmada (A52).")
    if periodo < e["acta"].periodo_inicio:
        raise ErrorParalelo("PAR-PERIODO", f"El paralelo empieza en {nombre_periodo(e['acta'].periodo_inicio)}.")
    c = cierre.vigente(periodo)
    if c is None:
        raise ErrorParalelo("PAR-CIERRE", f"{nombre_periodo(periodo).capitalize()} todavía no tiene cierre liberado en el sistema: el paralelo "
                                          "compara dos cierres (A27).")
    if not contenido_balanza or not contenido_documentos:
        raise ErrorParalelo("PAR-FORMATO", "La comparación necesita los dos archivos de CONTPAQi: la balanza del mes y la relación de "
                                           "documentos abiertos al cierre.")
    firmada = Comparacion.objects.filter(periodo=periodo, estado="firmada").first()
    if firmada is not None and firmada.cierre_hash == c.hash_balanza:
        raise ErrorParalelo("PAR-FIRMADA", f"{nombre_periodo(periodo).capitalize()} ya está conciliado y firmado contra su cierre vigente "
                                           f"(comparación v{firmada.version}): se compara de nuevo sólo si el cierre se reabre y cambia.")
    balanza = migracion.leer_balanza(nombre_balanza, contenido_balanza)
    documentos, rechazos = migracion.leer_partidas(nombre_documentos, contenido_documentos, con_importes=False)
    if rechazos:
        raise ErrorParalelo("PAR-FORMATO", f"La relación de documentos trae {len(rechazos)} fila(s) ilegible(s): {rechazos[0]['texto']}")
    f_balanza, _ = guardar_original(nombre_balanza, contenido_balanza, origen="contpaqi_balanza")
    f_docs, _ = guardar_original(nombre_documentos, contenido_documentos, origen="contpaqi_documentos")
    cuentas, renglones, diferencias = _comparar(c, balanza, documentos)
    anterior = Comparacion.objects.select_for_update().filter(periodo=periodo).exclude(estado="sustituida").first()
    heredadas = {}
    if anterior is not None:
        previas = {d["clave"]: d for d in anterior.diferencias}
        for d in diferencias:
            # La misma diferencia, con las mismas cifras, conserva la clasificación que ya le dio una persona.
            if d["clave"] in anterior.clasificaciones and previas.get(d["clave"]) == d:
                heredadas[d["clave"]] = anterior.clasificaciones[d["clave"]]
        Comparacion.objects.filter(pk=anterior.pk).update(estado="sustituida")
    version = (Comparacion.objects.filter(periodo=periodo).order_by("-version").values_list("version", flat=True).first() or 0) + 1
    resumen = dict(cuentas=len(cuentas), documentos=len(renglones), diferencias=len(diferencias),
                   por_cuenta=sum(1 for d in diferencias if d["clase"] == "cuenta"),
                   por_documento=sum(1 for d in diferencias if d["clase"] == "documento"), heredadas=len(heredadas))
    comp = Comparacion.objects.create(
        periodo=periodo, version=version, estado="en_revision", cierre=c, cierre_version=c.version, cierre_hash=c.hash_balanza,
        cuentas=cuentas, documentos=renglones, diferencias=diferencias, clasificaciones={}, resumen=resumen, fuente_balanza=f_balanza,
        fuente_documentos=f_docs, hash=_h(dict(periodo=periodo, cierre=c.hash_balanza, cuentas=cuentas, documentos=renglones,
                                               diferencias=diferencias)),
        cargada_por=ctx.nombre_usuario, cargada_en=timezone.now())
    if heredadas:
        Comparacion.objects.filter(pk=comp.pk).update(clasificaciones=heredadas)
        comp.clasificaciones = heredadas
    registrar("PARALELO_COMPARADO", {"periodo": periodo, "version": version, "cierre": c.version, "cierre_hash": c.hash_balanza,
                                     "balanza": f_balanza.huella, "documentos": f_docs.huella, **resumen, "huella": comp.hash})
    return comp


# ══════════════════════════════════════════════════════════════════════════════ Consulta
def vigente(periodo):
    return Comparacion.objects.filter(periodo=periodo).exclude(estado="sustituida").first()


def historial(periodo):
    return list(Comparacion.objects.filter(periodo=periodo).order_by("-version").defer("cuentas", "documentos"))


def huella_firma(comp):
    """Lo que el contador firma: lo comparado y cómo quedó clasificada cada diferencia."""
    return _h(dict(comparacion=comp.hash, clasificaciones=comp.clasificaciones))


def estado_de(comp):
    """Qué le falta a la comparación para firmarse, y si sigue comparando contra el cierre vigente."""
    c = cierre.vigente(comp.periodo)
    al_dia = c is not None and c.hash_balanza == comp.cierre_hash
    por_clase = {k: 0 for k in CLASES}
    sin = 0
    for d in comp.diferencias:
        k = comp.clasificaciones.get(d["clave"], {}).get("clase")
        if k in por_clase:
            por_clase[k] += 1
        else:
            sin += 1
    por_corregir = sum(por_clase[k] for k in POR_CORREGIR)
    conciliado = comp.estado == "firmada" and al_dia
    if comp.estado == "sustituida":
        marca = "sustituida"
    elif not al_dia:
        marca = "el cierre cambió: se compara de nuevo"
    elif comp.estado == "firmada":
        marca = "conciliado y firmado"
    elif sin:
        marca = f"{sin} diferencia{'s' if sin != 1 else ''} por clasificar"
    elif por_corregir:
        marca = f"{por_corregir} por corregir"
    else:
        marca = "listo para firmar"
    return dict(total=len(comp.diferencias), sin_clasificar=sin, por_clase=por_clase, por_corregir=por_corregir, al_dia=al_dia,
                conciliado=conciliado, firmable=comp.estado == "en_revision" and al_dia and not sin and not por_corregir, marca=marca,
                huella=huella_firma(comp))


def diferencias_de(comp):
    """Las diferencias con su clasificación, para la pantalla."""
    out = []
    for d in comp.diferencias:
        k = comp.clasificaciones.get(d["clave"])
        out.append(dict(d, clasificacion=k, clase_nombre=CLASES.get(k["clase"]) if k else None))
    return out


def meses(hasta=None):
    """Un renglón por mes desde el inicio del paralelo: su cierre, su comparación y lo que le falta."""
    acta = migracion.acta_firmada()
    if acta is None:
        return []
    trans = transicion_aprobada()
    hasta = hasta or reloj.hoy().strftime("%Y-%m")
    out, p = [], acta.periodo_inicio
    while p <= hasta and len(out) < 60:
        if trans is not None and p >= trans.oficial_desde:
            break
        c, comp = cierre.vigente(p), vigente(p)
        est = estado_de(comp) if comp is not None else None
        out.append(dict(periodo=p, nombre=nombre_periodo(p), cierre=c, comparacion=comp, estado=est,
                        conciliado=bool(est and est["conciliado"]),
                        marca=est["marca"] if est else ("sin comparar" if c is not None else "sin cierre liberado")))
        p = _siguiente(p)
    return out


def racha():
    """Los meses conciliados y firmados, consecutivos desde el inicio del paralelo (se corta en el primero que no lo esté)."""
    out = []
    for m in meses():
        if not m["conciliado"]:
            break
        out.append(m)
    return out


def restauracion_exitosa(desde=None):
    """La última restauración de prueba exitosa del respaldo de esta empresa (M18), hecha después de `desde`."""
    q = PruebaRestauracion.objects.filter(empresa_id=actual().empresa.pk, ok=True, firma="valida")
    if desde is not None:
        q = q.filter(en__gte=desde)
    return q.order_by("-id").first()


def requisitos():
    """Lo que la transición exige (§17.2) y cómo va: cierres conciliados y respaldo restaurado con éxito."""
    n = cierres_requeridos()
    r = racha()
    # El respaldo se restaura después de la ÚLTIMA firma de la racha, que no siempre es la del último mes (un mes reabierto
    # se firma de nuevo después).
    ultimo = max(m["comparacion"].firmada_en for m in r) if r else None
    prueba = restauracion_exitosa(ultimo) if r else None
    faltan = []
    if n is None:
        faltan.append("Falta el parámetro «paralelo.cierres_conciliados»: lo define el contador.")
    elif len(r) < n:
        faltan.append(f"Van {len(r)} de {n} cierres conciliados y firmados, consecutivos desde el inicio del paralelo.")
    if r and prueba is None:
        faltan.append("Falta un respaldo de la empresa restaurado con éxito después del último cierre conciliado: lo corre el socio en "
                      "«Respaldos» (§17.2).")
    return dict(requeridos=n, conciliados=r, van=len(r), prueba=prueba, faltan=faltan, cumple=not faltan and bool(r))


# ══════════════════════════════════════════════════════════════════════════════ Clasificar y firmar el mes
@transaccion_empresa
def clasificar(comparacion_id, clave, clase, nota):
    """Una persona clasifica UNA diferencia: error propio, criterio aprobado, fecha o dato faltante, con su nota."""
    ctx = actual()
    _exigir("clasificar_diferencia", "Tu función consulta: las diferencias las clasifica el auxiliar o el contador.")
    comp = Comparacion.objects.select_for_update().filter(pk=comparacion_id).first()
    if comp is None:
        raise ErrorParalelo("PAR-COMPARACION", "La comparación no existe en esta empresa.")
    if comp.estado != "en_revision":
        raise ErrorParalelo("PAR-ESTADO", f"La comparación de {nombre_periodo(comp.periodo)} v{comp.version} está «{comp.estado}»: ya no se clasifica.")
    d = next((x for x in comp.diferencias if x["clave"] == clave), None)
    if d is None:
        raise ErrorParalelo("PAR-DIFERENCIA", "Esa diferencia no está en esta comparación.")
    if clase not in CLASES:
        raise ErrorParalelo("PAR-CLASE", "Una diferencia es error propio, criterio aprobado, fecha o dato faltante.")
    if clase in SOLO_CONTADOR and ctx.rol != "contador":
        raise ErrorParalelo("PAR-CRITERIO", "«Criterio aprobado» lo decide el contador: es quien aprueba el criterio.")
    nota = _texto(nota)
    if len(nota) < NOTA_MINIMA:
        raise ErrorParalelo("PAR-NOTA", "Explica la diferencia (al menos diez caracteres): la nota queda con la firma del mes.")
    clasificaciones = dict(comp.clasificaciones)
    clasificaciones[clave] = dict(clase=clase, nota=nota, por=ctx.nombre_usuario, rol=ctx.rol, en=timezone.now().isoformat(timespec="seconds"))
    Comparacion.objects.filter(pk=comp.pk).update(clasificaciones=clasificaciones)
    comp.clasificaciones = clasificaciones
    registrar("DIFERENCIA_CLASIFICADA", {"periodo": comp.periodo, "version": comp.version, "diferencia": clave, "referencia": d["referencia"],
                                         "importe": d["diferencia"], "clase": clase, "nota": nota})
    return comp


@transaccion_empresa
def firmar(comparacion_id, huella_vista):
    """El contador firma el mes del paralelo: todo clasificado, nada por corregir y contra el cierre vigente."""
    ctx = actual()
    _exigir("firmar_paralelo", "El cierre del paralelo lo firma el contador.")
    comp = Comparacion.objects.select_for_update().filter(pk=comparacion_id).first()
    if comp is None:
        raise ErrorParalelo("PAR-COMPARACION", "La comparación no existe en esta empresa.")
    if comp.estado == "firmada":
        return comp                                     # repetir el clic no firma dos veces
    if comp.estado != "en_revision":
        raise ErrorParalelo("PAR-ESTADO", f"La comparación de {nombre_periodo(comp.periodo)} v{comp.version} está «{comp.estado}».")
    est = estado_de(comp)
    if not est["al_dia"]:
        raise ErrorParalelo("PAR-CIERRE", f"El cierre de {nombre_periodo(comp.periodo)} cambió desde que se comparó: carga de nuevo CONTPAQi "
                                          "contra el cierre vigente.")
    if est["sin_clasificar"]:
        raise ErrorParalelo("PAR-SIN-CLASIFICAR", f"Faltan {est['sin_clasificar']} diferencia(s) por clasificar: cada una lleva su clase y su nota.")
    if est["por_corregir"]:
        raise ErrorParalelo("PAR-PENDIENTE", f"Hay {est['por_corregir']} diferencia(s) por corregir (error propio o dato faltante): se corrigen "
                                             "y se compara de nuevo; no se firma un mes con un error conocido.")
    if str(huella_vista or "") != est["huella"]:
        raise ErrorParalelo("PAR-HUELLA", "La comparación o sus clasificaciones cambiaron desde que la abriste: recarga y revisa lo que firmas.")
    Comparacion.objects.filter(pk=comp.pk).update(estado="firmada", firmada_por=ctx.nombre_usuario, firmada_en=timezone.now(),
                                                  hash_firma=est["huella"])
    registrar("PARALELO_FIRMADO", {"periodo": comp.periodo, "version": comp.version, "cierre": comp.cierre_version, "diferencias": est["total"],
                                   "por_clase": est["por_clase"], "huella": est["huella"]})
    comp.refresh_from_db()
    return comp


# ══════════════════════════════════════════════════════════════════════════════ Transición (§17.2 · A52)
def transiciones():
    return list(ActaTransicion.objects.all())


def transicion_pendiente():
    return ActaTransicion.objects.filter(estado="propuesta").first()


def _evidencia(req):
    cierres = [dict(periodo=m["periodo"], cierre_version=m["comparacion"].cierre_version, cierre_hash=m["comparacion"].cierre_hash,
                    comparacion_version=m["comparacion"].version, firma=m["comparacion"].hash_firma, firmada_por=m["comparacion"].firmada_por,
                    diferencias=m["estado"]["total"], por_clase=m["estado"]["por_clase"]) for m in req["conciliados"]]
    p = req["prueba"]
    restauracion = dict(prueba=p.id, archivo=p.archivo, huella=p.huella, en=p.en.isoformat(timespec="seconds"), por=p.por,
                        polizas=p.conteos.get("poliza"), originales=p.originales, bitacora=p.bitacora_cabeza)
    return cierres, restauracion


@transaccion_empresa
def proponer_transicion():
    """Firma del contador: con los cierres conciliados y el respaldo restaurado, propone que el libro oficial sea este sistema."""
    ctx = actual()
    _exigir("proponer_transicion", "La transición la propone el contador con su firma.")
    e = etapa()
    if e["clave"] != "paralelo":
        raise ErrorParalelo("PAR-ETAPA", "La transición se propone durante el paralelo: después del acta de apertura y antes de un acta "
                                         "de transición aprobada.")
    if transicion_pendiente() is not None:
        raise ErrorParalelo("PAR-PROPUESTA", "Ya hay un acta de transición esperando la decisión del socio.")
    req = requisitos()
    if not req["cumple"]:
        raise ErrorParalelo("PAR-REQUISITOS", " ".join(req["faltan"]) or "Todavía no hay cierres conciliados.")
    cierres, restauracion = _evidencia(req)
    oficial_desde = _siguiente(cierres[-1]["periodo"])
    version = (ActaTransicion.objects.order_by("-version").values_list("version", flat=True).first() or 0) + 1
    acta = ActaTransicion.objects.create(
        version=version, estado="propuesta", oficial_desde=oficial_desde, cierres=cierres, restauracion=restauracion,
        acta_apertura=e["acta"], hash=_h(dict(oficial_desde=oficial_desde, cierres=cierres, restauracion=restauracion, apertura=e["acta"].hash)),
        propuesta_por=ctx.nombre_usuario, propuesta_en=timezone.now())
    registrar("TRANSICION_PROPUESTA", {"acta": version, "oficial_desde": oficial_desde, "cierres": [c["periodo"] for c in cierres],
                                       "restauracion": restauracion["archivo"], "huella": acta.hash})
    return acta


@transaccion_empresa
def decidir_transicion(acta_id, aprobar, motivo, huella_vista):
    """Decisión del socio sobre el acta que firmó el contador. Si la evidencia cambió desde la propuesta, no se aprueba."""
    ctx = actual()
    _exigir("decidir_transicion", "La transición la decide el socio (§17.2).")
    acta = ActaTransicion.objects.select_for_update().filter(pk=acta_id).first()
    if acta is None or acta.estado != "propuesta":
        raise ErrorParalelo("PAR-ACTA", "No hay un acta de transición pendiente con ese número.")
    if str(huella_vista or "") != acta.hash:
        raise ErrorParalelo("PAR-HUELLA", "El acta cambió desde que la abriste: recarga y revisa lo que decides.")
    if acta.propuesta_por == ctx.nombre_usuario:
        raise ErrorParalelo("PAR-FIRMAS", "La transición lleva dos personas: la propone el contador y la decide el socio.")
    motivo = _texto(motivo)
    if not aprobar and len(motivo) < NOTA_MINIMA:
        raise ErrorParalelo("PAR-NOTA", "Para rechazar la transición, explica el motivo (al menos diez caracteres).")
    if aprobar:
        req = requisitos()
        vigentes = {m["periodo"]: m["comparacion"].hash_firma for m in req["conciliados"]}
        if any(vigentes.get(c["periodo"]) != c["firma"] for c in acta.cierres):
            raise ErrorParalelo("PAR-CAMBIO", "Un cierre del acta ya no está conciliado como cuando el contador la firmó (se reabrió o se "
                                              "comparó de nuevo): se rechaza esta acta y el contador propone otra.")
        n = cierres_requeridos()
        firmas = [m["comparacion"].firmada_en for m in req["conciliados"] if m["periodo"] in {c["periodo"] for c in acta.cierres}]
        prueba = PruebaRestauracion.objects.filter(pk=acta.restauracion.get("prueba"), empresa_id=actual().empresa.pk, ok=True,
                                                   firma="valida").first()
        if n is None or len(acta.cierres) < n:
            raise ErrorParalelo("PAR-REQUISITOS", f"El acta trae {len(acta.cierres)} cierre(s) y hoy se exigen "
                                                  f"{n if n is not None else 'los del parámetro «paralelo.cierres_conciliados»'}: "
                                                  "se rechaza y el contador propone otra.")
        if prueba is None or (firmas and prueba.en < max(firmas)):
            raise ErrorParalelo("PAR-REQUISITOS", "La restauración de prueba del acta no es posterior a la última firma de sus cierres: el socio "
                                                  "corre una restauración nueva y el contador propone otra acta.")
    ActaTransicion.objects.filter(pk=acta.pk).update(estado="aprobada" if aprobar else "rechazada", decidida_por=ctx.nombre_usuario,
                                                     decidida_en=timezone.now(), motivo=motivo)
    registrar("TRANSICION_APROBADA" if aprobar else "TRANSICION_RECHAZADA",
              {"acta": acta.version, "oficial_desde": acta.oficial_desde, "propuso": acta.propuesta_por, "motivo": motivo, "huella": acta.hash})
    acta.refresh_from_db()
    return acta


def texto_acta(acta):
    """El acta de transición en texto llano, para imprimirla y archivarla con las firmas."""
    e = actual().empresa
    lineas = [f"ACTA DE TRANSICIÓN v{acta.version} · {e.razon_social} · {e.rfc}", "",
              f"Libro oficial a partir de {nombre_periodo(acta.oficial_desde)}: el sistema contable del despacho.",
              "Hasta el periodo anterior, el libro oficial fue CONTPAQi (DEC-01).", "",
              f"Cierres conciliados y firmados ({len(acta.cierres)}):"]
    for c in acta.cierres:
        clases = ", ".join(f"{CLASES[k].lower()} {n}" for k, n in c["por_clase"].items() if n) or "sin diferencias"
        lineas.append(f"  {c['periodo']} · cierre v{c['cierre_version']} {c['cierre_hash'][:12]}… · comparación v{c['comparacion_version']} · "
                      f"{c['diferencias']} diferencia(s): {clases} · firmó {c['firmada_por']}")
    r = acta.restauracion
    lineas += ["", f"Respaldo restaurado con éxito: {r['archivo']} ({r['huella'][:12]}…), {r.get('polizas')} pólizas y "
                   f"{r.get('originales')} originales, verificado por {r['por']} el {r['en'][:10]}.", "",
               f"Propone (contador): {acta.propuesta_por} · {timezone.localtime(acta.propuesta_en):%d/%m/%Y %H:%M}"]
    if acta.decidida_por:
        lineas.append(f"{'Aprueba' if acta.estado == 'aprobada' else 'Rechaza'} (socio): {acta.decidida_por} · "
                      f"{timezone.localtime(acta.decidida_en):%d/%m/%Y %H:%M}" + (f" · {acta.motivo}" if acta.motivo else ""))
    else:
        lineas.append("Decisión del socio: pendiente.")
    lineas += ["", f"Huella del acta: {acta.hash}"]
    return "\r\n".join(lineas) + "\r\n"
