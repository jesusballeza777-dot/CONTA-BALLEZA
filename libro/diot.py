"""F10.3 · DIOT de 54 campos (biblia §3.1 N-09 · M14 · V-09): sale del papel de IVA que revisó el fiscalista.

«Universo idéntico al papel»: cada renglón de IVA acreditable pagado del papel revisado cae en un renglón de la DIOT, por
tercero y tipo de operación, y la suma del IVA de la DIOT es la del papel al centavo. Si no cuadra, o el papel ya no es el
que se revisó, la DIOT no se genera (V-09). El tipo de tercero y el de operación se capturan una vez en el tercero y se
reutilizan (M03).

El layout —54 campos en cinco secciones, separados por «|», importes en pesos sin decimales— vive aquí con su versión y
su huella. Se tomó de una referencia pública porque el sitio del SAT no era alcanzable al construir: el fiscalista lo
coteja contra el instructivo oficial antes del primer uso. Ninguna tasa vive aquí: la base de un renglón sin comprobante
se deriva con la tasa general firmada que usó el papel.

Sólo lectura del libro; nada se presenta desde la aplicación.
"""
import hashlib
import json
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from django.utils import timezone

from despacho.bitacora import registrar, transaccion_empresa, negacion
from despacho.contexto import actual
from despacho.permisos import puede

from . import cartera, consultas, fiscal
from .contabilidad import fm
from .models import Aplicacion, DocumentoCartera, DocumentoFiscal, ResolucionFiscal, Tercero
from .terceros import es_generico

CERO = Decimal("0.00")
LAYOUT = "DIOT · 54 campos en cinco secciones (plataforma 2025)"
TIPOS_TERCERO = {"04": "Proveedor nacional", "05": "Proveedor extranjero", "15": "Proveedor global"}
TIPOS_OPERACION = {"02": "Enajenación de bienes", "03": "Prestación de servicios profesionales", "06": "Uso o goce temporal de bienes",
                   "07": "Importación de bienes o servicios", "08": "Importación por transferencia virtual", "85": "Otros",
                   "87": "Operaciones globales"}
SOLO_EXTRANJERO = ("07", "08")
GLOBAL = ("15", "87")
REGIONES = ("región fronteriza norte", "región fronteriza sur", "tasa general", "importación por aduana de bienes tangibles",
            "importación de bienes intangibles y servicios")


def _campos():
    c = [("Datos del tercero", n) for n in (
        "Tipo de tercero", "Tipo de operación", "RFC", "Número de identificación fiscal", "Nombre del extranjero",
        "País o jurisdicción de residencia fiscal", "Lugar de jurisdicción fiscal")]
    for r in REGIONES:
        c += [("Valor de los actos o actividades pagados", f"Valor total · {r}"),
              ("Valor de los actos o actividades pagados", f"Devoluciones, descuentos y bonificaciones · {r}")]
    for r in REGIONES:
        c += [("IVA acreditable", f"Exclusivamente de actividades gravadas · {r}"), ("IVA acreditable", f"Con proporción · {r}")]
    for r in REGIONES:
        c += [("IVA no acreditable", f"Con proporción · {r}"), ("IVA no acreditable", f"No cumple con requisitos · {r}"),
              ("IVA no acreditable", f"De actividades exentas · {r}"), ("IVA no acreditable", f"De actividades no objeto · {r}")]
    c += [("Datos adicionales", n) for n in (
        "IVA retenido por el contribuyente", "Importación de bienes y servicios por los que no se paga IVA (exentos)",
        "Actos o actividades pagados por los que no se paga IVA (exentos)", "Demás actos o actividades pagados a la tasa del 0 %",
        "Actos o actividades no objeto del IVA en territorio nacional", "Actos o actividades no objeto por no tener establecimiento en territorio nacional",
        "Manifiesto de efectos fiscales de los comprobantes")]
    return tuple((i + 1, s, n) for i, (s, n) in enumerate(c))


CAMPOS = _campos()                       # (número, sección, nombre) · 54
assert len(CAMPOS) == 54
# Posiciones (1…54) que este sistema llena: operaciones nacionales a la tasa general.
C_TIPO, C_OPERACION, C_RFC, C_ID_FISCAL, C_NOMBRE_EXT, C_PAIS = 1, 2, 3, 4, 5, 6
C_VALOR, C_DEVOLUCIONES, C_IVA_ACREDITABLE, C_IVA_SIN_REQUISITOS = 12, 13, 22, 37
C_IVA_RETENIDO, C_EXENTOS, C_TASA_CERO, C_NO_OBJETO, C_MANIFIESTO = 48, 50, 51, 52, 54
HUELLA_LAYOUT = hashlib.sha256(json.dumps([LAYOUT, CAMPOS, TIPOS_TERCERO, TIPOS_OPERACION], ensure_ascii=False, sort_keys=True).encode("utf8")).hexdigest()


class ErrorDiot(ValueError):
    def __init__(self, codigo, mensaje):
        self.codigo, self.mensaje = codigo, mensaje
        super().__init__(f"{codigo} · {mensaje}")


def _s(x):
    return f"{Decimal(x).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP) + 0:.2f}"


def _dos(x):
    return Decimal(x).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _pesos(x):
    """Importe de la DIOT: pesos sin decimales; cero se deja vacío."""
    n = int(Decimal(x).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    return str(n) if n else ""


# ══════════════════════════════════════════════════════════════════════════════ M03 · Tipo de tercero y de operación
def propuesta_tipo(tercero):
    """El tipo de tercero se propone del RFC y la residencia; el de operación lo captura una persona."""
    return "05" if tercero.rfc == "XEXX010101000" or (tercero.residencia or "MEX").strip() != "MEX" else "04"


def sugerencia(tercero):
    """F15.9 · MA-13 · Tipo de tercero por el RFC y de operación por lo que la empresa le compra: la cuenta dominante de lo
    validado (criterios del despacho), si no, la ClaveProdServ y el uso del CFDI. Sólo sugiere, con su porqué: lo guarda una
    persona con `clasificar_tercero` (un clic). Sin compras registradas no sugiere operación."""
    from collections import Counter
    from .clasificacion import validadas_en_pie
    from .models import ClasificacionLinea
    from .plantillas import CLAVES_DIOT, CRITERIOS_DIOT, SEGMENTO_SERVICIOS
    if es_generico(tercero.rfc) and tercero.rfc != "XEXX010101000":
        return dict(tipo_tercero=GLOBAL[0], tipo_operacion=GLOBAL[1], por_periodo=True,
                    razones=["RFC genérico: se informa como proveedor global; lo decide el fiscalista en la DIOT de cada periodo."])
    tipo = propuesta_tipo(tercero)
    razones = ["Proveedor extranjero por su RFC o su residencia." if tipo == "05" else "Proveedor nacional por su RFC."]
    base = ClasificacionLinea.objects.filter(propuesta__documento__rol="recibido", propuesta__documento__emisor_rfc=tercero.rfc)
    validadas = base.filter(propuesta__in=validadas_en_pie())
    filas = list((validadas if validadas.exists() else base.exclude(propuesta__estado="obsoleta"))
                 .values_list("cuenta_id", "importe", "clave_prod_serv", "propuesta__documento__uso_cfdi", "propuesta__documento_id"))
    de = "lo validado" if validadas.exists() else "lo preparado (aún sin validar)"
    if not filas:
        # Sin provisión propia (p. ej. el CFDI del banco ligado a sus comisiones, F15.3): lo que dicen sus CFDI recibidos vigentes.
        filas = _filas_de_cfdi(tercero)
        de = "sus CFDI recibidos sin provisión propia"
        if filas:
            razones.append("Sin compras provisionadas: se lee lo que ampara su CFDI (p. ej. el del banco, ligado a las comisiones ya registradas).")
    if not filas:
        return dict(tipo_tercero=tipo, tipo_operacion=None, por_periodo=False,
                    razones=razones + ["Sin compras registradas de este proveedor: el tipo de operación lo elige una persona."])
    por_cuenta, por_clave, por_uso = Counter(), Counter(), Counter()
    for cuenta, importe, clave, uso, _ in filas:
        if cuenta:
            por_cuenta[cuenta] += importe
        por_clave[clave or ""] += importe
        por_uso[uso or ""] += importe
    docs = len({f[4] for f in filas})
    if por_cuenta:
        cuenta = min(por_cuenta, key=lambda k: (-por_cuenta[k], k))
        op = _criterio(cuenta, CRITERIOS_DIOT)
        if op:
            en = len({f[4] for f in filas if f[0] == cuenta})
            razon = (f"La mayor parte del importe de {de} va a {cuenta} ({en} de {docs} factura{'s' if docs != 1 else ''}): "
                     f"{TIPOS_OPERACION[op].lower()}.")
            # Un proveedor mixto se dice: la DIOT lleva un tipo de operación por tercero y lo confirma el fiscalista.
            otras = sorted({c for c in por_cuenta if c != cuenta and (_criterio(c, CRITERIOS_DIOT) or "85") != op})
            if otras:
                parte = sum((por_cuenta[c] for c in otras), Decimal("0.00"))
                razon += (f" Otra parte ({parte:,.2f} de {sum(por_cuenta.values(), Decimal('0.00')):,.2f}) va a {', '.join(otras)}, de otro "
                          f"tipo de operación: proveedor mixto, lo confirma el fiscalista.")
            return dict(tipo_tercero=tipo, tipo_operacion=op, por_periodo=False, mixto=bool(otras), razones=razones + [razon])
    clave = min(por_clave, key=lambda k: (-por_clave[k], k))
    for prefijo, op in CLAVES_DIOT:
        if clave.startswith(prefijo):
            return dict(tipo_tercero=tipo, tipo_operacion=op, por_periodo=False,
                        razones=razones + [f"ClaveProdServ dominante {clave}: {TIPOS_OPERACION[op].lower()}."])
    uso = min(por_uso, key=lambda k: (-por_uso[k], k))
    bienes = uso == "G01" or (clave[:2].isdigit() and int(clave[:2]) < SEGMENTO_SERVICIOS)
    op = "02" if bienes else "85"
    motivo = (f"uso del CFDI {uso} (adquisición de mercancías)" if uso == "G01" else f"ClaveProdServ dominante {clave or '—'} "
              f"({'bienes' if bienes else 'servicios'})")
    return dict(tipo_tercero=tipo, tipo_operacion=op, por_periodo=False, razones=razones + [f"{motivo[0].upper()}{motivo[1:]}: {TIPOS_OPERACION[op].lower()}."])


def _filas_de_cfdi(tercero):
    """Conceptos de los CFDI de ingreso recibidos vigentes de este emisor: (cuenta, importe, ClaveProdServ, uso, documento)."""
    from .models import DocumentoFiscal
    filas = []
    for d in DocumentoFiscal.objects.filter(rol="recibido", tipo="I", emisor_rfc=tercero.rfc, estado_sat="vigente"):
        for c in d.conceptos or []:
            try:
                importe = Decimal(str(c.get("importe") or "0")) - Decimal(str(c.get("descuento") or "0"))
            except (InvalidOperation, TypeError):
                continue
            filas.append((None, importe, str(c.get("clave") or ""), d.uso_cfdi, d.id))
    return filas


def _criterio(cuenta, criterios):
    """El criterio de la cuenta o, si es una subcuenta, el de la primera cuenta padre que tenga uno."""
    from .models import Cuenta
    vistas = set()
    while cuenta and cuenta not in vistas:
        if cuenta in criterios:
            return criterios[cuenta]
        vistas.add(cuenta)
        cuenta = Cuenta.objects.filter(pk=cuenta).values_list("padre_id", flat=True).first()
    return None


def _coherente(tercero, tipo_tercero, tipo_operacion):
    if tipo_tercero not in TIPOS_TERCERO or tipo_operacion not in TIPOS_OPERACION:
        return "Elige el tipo de tercero y el tipo de operación del catálogo de la DIOT."
    if tipo_tercero == "15" or tipo_operacion == "87":
        return "El proveedor global no es un tercero del catálogo: lo decide el fiscalista en la DIOT del periodo."
    if tipo_tercero == "04" and es_generico(tercero.rfc):
        return f"{tercero.nombre} trae un RFC genérico: no puede informarse como proveedor nacional."
    if tipo_tercero == "04" and tipo_operacion in SOLO_EXTRANJERO:
        return "La importación sólo se informa con un proveedor extranjero."
    return ""


@transaccion_empresa
def clasificar_tercero(tercero_id, tipo_tercero, tipo_operacion):
    """Captura, una vez, el tipo de tercero y de operación con que el proveedor se informa en la DIOT (M03)."""
    if not puede(actual().rol, "clasificar_tercero_diot"):
        raise negacion(ErrorDiot("DIOT-PERMISO", "El tipo de tercero y de operación para la DIOT los captura el contador o el "
                                                 "fiscalista."), {"permiso": "clasificar_tercero_diot"})
    t = Tercero.objects.select_for_update().filter(pk=tercero_id).first()
    if t is None:
        raise ErrorDiot("DIOT-TERCERO", "Ese tercero no existe en esta empresa.")
    tipo_tercero, tipo_operacion = str(tipo_tercero or "").strip(), str(tipo_operacion or "").strip()
    motivo = _coherente(t, tipo_tercero, tipo_operacion)
    if motivo:
        raise ErrorDiot("DIOT-TERCERO", motivo)
    if (t.diot_tipo_tercero, t.diot_tipo_operacion) == (tipo_tercero, tipo_operacion):
        return t
    antes = dict(tipo_tercero=t.diot_tipo_tercero, tipo_operacion=t.diot_tipo_operacion)
    Tercero.objects.filter(pk=t.pk).update(diot_tipo_tercero=tipo_tercero, diot_tipo_operacion=tipo_operacion)
    t.diot_tipo_tercero, t.diot_tipo_operacion = tipo_tercero, tipo_operacion
    registrar("TERCERO_DIOT", {"tercero": t.id, "rfc": t.rfc, "antes": antes, "tipo_tercero": tipo_tercero, "tipo_operacion": tipo_operacion})
    return t


@transaccion_empresa
def capturar_residencia(tercero_id, pais, id_fiscal=""):
    """X2 · El país de residencia (y, si se tiene, el número de identificación fiscal) de un proveedor extranjero, que la DIOT
    exige. Queda en el tercero con su rastro: quién lo capturó y qué decía antes."""
    if not puede(actual().rol, "clasificar_tercero_diot"):
        raise negacion(ErrorDiot("DIOT-PERMISO", "Los datos del tercero para la DIOT los captura el contador o el fiscalista."),
                       {"permiso": "clasificar_tercero_diot"})
    t = Tercero.objects.select_for_update().filter(pk=tercero_id).first()
    if t is None:
        raise ErrorDiot("DIOT-TERCERO", "Ese tercero no existe en esta empresa.")
    pais = "".join(str(pais or "").split()).upper()
    id_fiscal = " ".join(str(id_fiscal or "").split())[:40]
    if len(pais) != 3 or not pais.isascii() or not pais.isalpha() or pais == "MEX":
        raise ErrorDiot("DIOT-TERCERO", "Indica el país de residencia con su clave de tres letras (USA, CAN, DEU…); no puede ser MEX.")
    nuevo_id = id_fiscal or t.id_fiscal
    if ((t.residencia or "").strip(), t.id_fiscal) == (pais, nuevo_id):
        return t
    antes = dict(residencia=(t.residencia or "").strip(), id_fiscal=t.id_fiscal)
    Tercero.objects.filter(pk=t.pk).update(residencia=pais, id_fiscal=nuevo_id)
    t.residencia, t.id_fiscal = pais, nuevo_id
    registrar("TERCERO_RESIDENCIA", {"tercero": t.id, "rfc": t.rfc, "antes": antes, "residencia": pais, "id_fiscal": nuevo_id})
    return t


# ══════════════════════════════════════════════════════════════════════════════ Del papel de IVA a los renglones
def _faltante(clave, texto, bloquea=True, opciones=(), importe=None, tercero_id=None):
    importe = _s(importe) if importe is not None else None
    return dict(clave=clave, texto=texto, bloquea=bool(bloquea), opciones=[list(o) for o in opciones], importe=importe, tercero_id=tercero_id,
                resolucion=None, huella=fiscal.huella_faltante(clave, importe))


def _grupo(clave, nombre, rfc="", tercero=None, tipo_tercero=None, tipo_operacion=None):
    return dict(clave=clave, nombre=nombre, rfc=rfc, tercero_id=tercero.id if tercero is not None else None, tercero=tercero,
                tipo_tercero=tipo_tercero, tipo_operacion=tipo_operacion, valor=CERO, devoluciones=CERO, iva=CERO, iva_acreditable=CERO,
                iva_diferido=CERO, iva_retenido=CERO, exento=CERO, tasa_cero=CERO, sin_desglose=CERO, partidas=[])


def _partidas(contenido, periodo, faltantes):
    """Cada renglón de IVA acreditable pagado del papel, con su tercero, su base y lo que de él se difiere."""
    ini, fin = consultas.limites(periodo)
    filas = [f for f in contenido["filas"] if f["lado"] == "acreditable"]
    docs = {d.id: d for d in DocumentoCartera.objects.filter(pk__in=[f["doc_id"] for f in filas if f["doc_id"]]).select_related("tercero")}
    uuids = {f["uuid"] for f in filas if f["uuid"]} | {str(d.uuid_cfdi) for d in docs.values() if d.uuid_cfdi}
    cfdis = {str(x.uuid): x for x in DocumentoFiscal.objects.filter(uuid__in=uuids, rol="recibido").select_related("tercero")}
    por_rfc = {t.rfc: t for t in Tercero.objects.filter(rfc__in=[f["rfc"] for f in filas if f["rfc"] and not es_generico(f["rfc"])])}
    por_diferir = {x["doc_id"]: Decimal(x["iva"]) for x in contenido.get("diferidos", [])}
    # Auditoría F15 · D-08 firmada «en espera» o «no acreditable»: el IVA de comisiones sin CFDI salió del acreditable del papel;
    # en la DIOT va como IVA pagado que no se acredita (campo 37), igual que lo diferido. Sin esto la DIOT no cuadraba.
    com_fuera = Decimal(contenido["cifras"].get("comisiones_no_acreditadas") or "0")
    tasa = next((Decimal(u["valor"]) for u in contenido["parametros"] if u["clave"] == "iva.tasa_general"), None)
    otra_tasa, sin_base, out = [], [], []
    for f in filas:
        iva = Decimal(f["iva"])
        doc = docs.get(f["doc_id"])
        cfdi = cfdis.get(str(doc.uuid_cfdi)) if doc is not None and doc.uuid_cfdi else cfdis.get(f["uuid"])
        tercero = doc.tercero if doc is not None else ((cfdi.tercero if cfdi is not None and cfdi.tercero_id else None) or por_rfc.get(f["rfc"]))
        retenido, origen_base = CERO, ""
        if cfdi is not None and cfdi.iva_trasladado:
            b = fiscal._bases(cfdi)
            if tasa is not None and any(x != tasa for x in b["tasas"]):
                otra_tasa.append(cfdi.referencia)
            base = _dos(b["base16"] * iva / cfdi.iva_trasladado)
            retenido = _dos(cfdi.iva_retenido * iva / cfdi.iva_trasladado)
            origen_base = "del comprobante, en proporción al IVA pagado"
        elif f["base"] is not None:
            base, origen_base = Decimal(f["base"]), "de la aplicación (importe − IVA)"
        elif tasa:
            base, origen_base = _dos(iva * 100 / tasa), "calculada del IVA con la tasa general firmada"
        else:
            base = None
            sin_base.append(f["folio"])
        diferido = CERO
        if doc is not None and por_diferir.get(doc.id, CERO) > 0 and iva > 0:
            diferido = min(iva, por_diferir[doc.id])
            por_diferir[doc.id] -= diferido
        if com_fuera > 0 and iva > 0 and f.get("evento") == "COMISION" and not f["uuid"] and not f["documento"]:
            d08 = min(iva, com_fuera)
            diferido += d08
            com_fuera -= d08
        out.append(dict(tercero=tercero, nombre=(tercero.nombre if tercero is not None else f["tercero"]) or "", rfc=(tercero.rfc if tercero is not None else f["rfc"]) or "",
                        iva=iva, base=base or CERO, diferido=diferido, retenido=retenido, folio=f["folio"], poliza=f["poliza"], fecha=f["fecha"],
                        documento=f["documento"], origen=f["origen"], origen_base=origen_base, uuid=f["uuid"]))
    if otra_tasa:
        faltantes.append(_faltante("tasa", f"{len(set(otra_tasa))} comprobante(s) pagados traen una tasa de IVA distinta de la general "
                                   f"({', '.join(sorted(set(otra_tasa))[:6])}): las columnas de región fronteriza no están modeladas; el fiscalista "
                                   "prepara esos renglones fuera."))
    if sin_base:
        faltantes.append(_faltante("base", f"{len(sin_base)} renglón(es) del papel sin comprobante ni tasa firmada con que derivar el valor de los actos: "
                                   + ", ".join(sin_base[:6]) + "."))
    restante = sum(por_diferir.values(), CERO) + com_fuera
    if restante:
        faltantes.append(_faltante("diferido", f"{fm(restante)} de IVA diferido del papel no se pudo asignar a un renglón pagado del periodo."))
    return out


def _sin_iva(periodo):
    """Pagos del periodo a comprobantes con actos exentos, a tasa 0 % o sin impuestos desglosados, en proporción a lo pagado."""
    ini, fin = consultas.limites(periodo)
    apps = list(Aplicacion.objects.filter(documento__tipo="CXP", clase__in=cartera.PAGOS, fecha_efecto__range=(ini, fin), reversiones__isnull=True,
                                          documento__uuid_cfdi__isnull=False).select_related("documento__tercero").order_by("id"))
    cfdis = {str(x.uuid): x for x in DocumentoFiscal.objects.filter(uuid__in={a.documento.uuid_cfdi for a in apps}, rol="recibido")}
    out = []
    for a in apps:
        d = a.documento
        cfdi = cfdis.get(str(d.uuid_cfdi))
        if cfdi is None or not d.total:
            continue
        b = fiscal._bases(cfdi)
        if not (b["exento"] or b["base0"] or b["otras"]):
            continue
        # F2 · Las bases del CFDI vienen en su moneda: lo pagado (valor en libros, en pesos) entre el total en esa moneda da
        # la proporción ya convertida. En pesos, es la proporción de siempre.
        p = a.importe / (d.total_original if d.total_original else d.total)
        out.append(dict(tercero=d.tercero, nombre=d.tercero.nombre, rfc=d.tercero.rfc, exento=_dos(b["exento"] * p), tasa_cero=_dos(b["base0"] * p),
                        sin_desglose=_dos(b["otras"] * p), documento=d.folio, poliza=a.poliza_id, fecha=a.fecha_efecto.isoformat()))
    return out


def _linea(g):
    """Los 54 campos de un renglón, en texto. Los importes van en pesos sin decimales; cero se deja vacío."""
    c = [""] * 54
    c[C_TIPO - 1], c[C_OPERACION - 1] = g["tipo_tercero"] or "", g["tipo_operacion"] or ""
    t = g["tercero"]
    if g["tipo_tercero"] == "04":
        c[C_RFC - 1] = g["rfc"]
    elif g["tipo_tercero"] == "05" and t is not None:
        c[C_RFC - 1] = "" if es_generico(t.rfc) else t.rfc
        c[C_ID_FISCAL - 1] = (t.id_fiscal or "").strip()
        c[C_NOMBRE_EXT - 1] = t.nombre.replace("|", " ")
        c[C_PAIS - 1] = (t.residencia or "").strip()
    c[C_VALOR - 1] = _pesos(g["valor"])
    c[C_DEVOLUCIONES - 1] = _pesos(g["devoluciones"])
    c[C_IVA_ACREDITABLE - 1] = _pesos(g["iva_acreditable"])
    c[C_IVA_SIN_REQUISITOS - 1] = _pesos(g["iva_diferido"])
    c[C_IVA_RETENIDO - 1] = _pesos(g["iva_retenido"])
    c[C_EXENTOS - 1] = _pesos(g["exento"])
    c[C_TASA_CERO - 1] = _pesos(g["tasa_cero"])
    c[C_NO_OBJETO - 1] = _pesos(g["no_objeto"])
    c[C_MANIFIESTO - 1] = "01"
    return c


def preparar(periodo):
    """La DIOT del periodo como saldría hoy: renglones por tercero, lo que la detiene, el cuadre contra el papel y el texto."""
    fiscal._periodo(periodo)
    faltantes, grupos = [], {}
    v = fiscal.vigente("iva", periodo)
    vivo = fiscal.papel("iva", periodo)
    papel = None
    if v is None:
        faltantes.append(_faltante("papel", "El papel de IVA del periodo no está revisado por el fiscalista: la DIOT sale del papel revisado."))
        contenido = vivo
    else:
        papel = dict(version=v.version, hash=v.hash, estado=v.estado, por=v.revisado_por)
        contenido = v.contenido
        if v.hash != vivo["hash"]:
            faltantes.append(_faltante("papel", f"El papel de IVA de hoy ya no es el que revisó el fiscalista (v{v.version}): primero se revisa la "
                                       "versión nueva; la DIOT no se genera de un papel que cambió."))
    partidas = _partidas(contenido, periodo, faltantes)
    ultimas = {r.clave: r for r in ResolucionFiscal.objects.filter(periodo=periodo, clase="diot").order_by("id")}

    def resuelto(f):
        r = ultimas.get(f["clave"])
        if r is not None and r.huella and r.huella != f["huella"]:
            return None                         # F8 · la decisión amparaba otro importe: se decide de nuevo
        if r is not None and r.decision in [o[0] for o in f["opciones"]]:
            f["resolucion"] = dict(decision=r.decision, etiqueta=dict(map(tuple, f["opciones"]))[r.decision], motivo=r.motivo, por=r.por,
                                   en=timezone.localtime(r.en).strftime("%d/%m/%Y %H:%M"))
            f["bloquea"] = False
            return r.decision
        return None

    sin_tercero = [p for p in partidas if p["tercero"] is None]
    al_global = False
    if sin_tercero:
        f = _faltante("sin_tercero", f"{len(sin_tercero)} renglón(es) del papel llevan IVA pagado sin un tercero identificado "
                      f"({', '.join(p['folio'] + ' ' + p['origen'].lower() for p in sin_tercero[:6])}): {fm(sum((p['iva'] for p in sin_tercero), CERO))}. "
                      "Se enlaza su comprobante en el libro o el fiscalista decide cómo se informan.",
                      opciones=(("global", "Se informan en el renglón de proveedor global (tipo 15 · operación 87)"),),
                      importe=sum((p["iva"] for p in sin_tercero), CERO))
        al_global = resuelto(f) == "global"
        faltantes.append(f)
    # X2 · Un tercero nacional con RFC genérico no cabe como proveedor nacional (04): el fiscalista decide si va al renglón global.
    genericos, van_al_global = {}, set()
    for p in partidas:
        t = p["tercero"]
        if t is not None and es_generico(t.rfc) and propuesta_tipo(t) == "04":
            genericos.setdefault(t.id, [t, CERO])[1] += p["iva"]
    for tid, (t, iva_t) in sorted(genericos.items()):
        f = _faltante(f"generico|{tid}", f"{t.nombre} trae el RFC genérico nacional ({t.rfc}) y {fm(iva_t)} de IVA pagado en el periodo: no puede "
                      "informarse como proveedor nacional. Se corrige su RFC en el catálogo de terceros o el fiscalista decide cómo se informa.",
                      opciones=(("global", "Se informa en el renglón de proveedor global (tipo 15 · operación 87)"),), importe=iva_t, tercero_id=tid)
        if resuelto(f) == "global":
            van_al_global.add(tid)
        faltantes.append(f)
    for p in partidas:
        t = p["tercero"]
        if t is not None and t.id in van_al_global:
            g = grupos.setdefault("global", _grupo("global", "Proveedor global", tipo_tercero=GLOBAL[0], tipo_operacion=GLOBAL[1]))
        elif t is None:
            g = grupos.setdefault("global" if al_global else "sin", _grupo(
                "global" if al_global else "sin", "Proveedor global" if al_global else "Sin tercero identificado",
                tipo_tercero=GLOBAL[0] if al_global else None, tipo_operacion=GLOBAL[1] if al_global else None))
        else:
            g = grupos.setdefault(f"t{t.id}", _grupo(f"t{t.id}", t.nombre, t.rfc, t, t.diot_tipo_tercero, t.diot_tipo_operacion))
        g["partidas"].append(p)
        g["iva"] += p["iva"]
        g["iva_diferido"] += p["diferido"]
        g["iva_acreditable"] += p["iva"] - p["diferido"]
        g["iva_retenido"] += p["retenido"]
        if p["iva"] < 0:
            g["devoluciones"] += -p["base"]
        else:
            g["valor"] += p["base"]
    sin_iva = _sin_iva(periodo)
    for x in sin_iva:
        t = x["tercero"]
        g = grupos.setdefault(f"t{t.id}", _grupo(f"t{t.id}", t.nombre, t.rfc, t, t.diot_tipo_tercero, t.diot_tipo_operacion))
        for k in ("exento", "tasa_cero", "sin_desglose"):
            g[k] += x[k]
    sin_desglose = sum((g["sin_desglose"] for g in grupos.values()), CERO)
    no_objeto = False
    if sin_desglose:
        f = _faltante("sin_desglose", f"{fm(sin_desglose)} pagados en el periodo a comprobantes sin impuestos desglosados: el fiscalista decide si son "
                      "actos no objeto del IVA.", opciones=(("no_objeto", "Se informan como actos no objeto del IVA en territorio nacional"),
                                                            ("omitir", "No se informan en la DIOT")), importe=sin_desglose)
        no_objeto = resuelto(f) == "no_objeto"
        faltantes.append(f)
    renglones = []
    for clave in sorted(grupos, key=lambda k: (grupos[k]["nombre"].lower(), k)):
        g = grupos[clave]
        g["no_objeto"] = g["sin_desglose"] if no_objeto else CERO
        t = g["tercero"]
        if t is not None and t.id in genericos:
            pass                                 # ya tiene su faltante «generico|…»: no se le pide además clasificarlo
        elif t is not None:
            if g["tipo_tercero"] == "05" and (not (t.residencia or "").strip() or (t.residencia or "").strip().upper() == "MEX"):
                faltantes.append(dict(_faltante(f"extranjero|{t.id}", f"{t.nombre} se informa como proveedor extranjero y su ficha no trae el "
                                                "país de residencia: se captura aquí, una vez (el renglón saldría sin país o como nacional).",
                                                tercero_id=t.id), pide_pais=True))
            if not g["tipo_tercero"] or not g["tipo_operacion"]:
                faltantes.append(_faltante(f"clasificar|{t.id}", f"{t.nombre} ({t.rfc}) no tiene tipo de tercero ni de operación para la DIOT: se "
                                           "capturan una vez y se reutilizan.", tercero_id=t.id))
            else:
                motivo = _coherente(t, g["tipo_tercero"], g["tipo_operacion"])
                if motivo:
                    faltantes.append(_faltante(f"clasificar|{t.id}", motivo, tercero_id=t.id))
        if g["iva_acreditable"] < 0 or g["valor"] < 0:
            faltantes.append(_faltante(f"negativo|{clave}", f"{g['nombre']}: el IVA acreditable del periodo queda negativo ({fm(g['iva_acreditable'])}); "
                                       "una devolución mayor que lo pagado no cabe en el layout y la prepara el fiscalista."))
        g["propuesta"] = propuesta_tipo(t) if t is not None else ""
        g["campos"] = _linea(g)
        g["llenos"] = [dict(numero=n, seccion=s, nombre=nombre, valor=g["campos"][n - 1]) for n, s, nombre in CAMPOS if g["campos"][n - 1]]
        renglones.append(g)
    cifras = contenido["cifras"]
    iva = sum((g["iva"] for g in renglones), CERO)
    acreditable = sum((g["iva_acreditable"] for g in renglones), CERO)
    informados = sum(len(g["partidas"]) for g in renglones)
    del_papel = sum(1 for f in contenido["filas"] if f["lado"] == "acreditable")
    cuadre = [
        dict(texto="IVA pagado de la DIOT (acreditable + no acreditable) = IVA acreditable pagado del papel", xml=_s(iva), libro=cifras["pagado"],
             cuadra=iva == Decimal(cifras["pagado"])),
        dict(texto="IVA acreditable de la DIOT = IVA acreditable del papel", xml=_s(acreditable), libro=cifras["acreditable"],
             cuadra=acreditable == Decimal(cifras["acreditable"])),
        dict(texto="Renglones del papel informados = renglones de IVA pagado del papel", xml=str(informados), libro=str(del_papel),
             cuadra=informados == del_papel),
    ]
    entero = sum((int(g["campos"][C_IVA_ACREDITABLE - 1] or 0) + int(g["campos"][C_IVA_SIN_REQUISITOS - 1] or 0) for g in renglones), 0)
    texto = "".join("|".join(g["campos"]) + "\r\n" for g in renglones).encode("utf-8")
    detienen = [f for f in faltantes if f["bloquea"]]
    return dict(periodo=periodo, papel=papel, renglones=renglones, faltantes=faltantes, detienen=detienen, cuadre=cuadre,
                cuadra=all(c["cuadra"] for c in cuadre), texto=texto,
                cifras=dict(iva=_s(iva), iva_acreditable=_s(acreditable), iva_diferido=_s(iva - acreditable),
                            valor=_s(sum((g["valor"] for g in renglones), CERO)), iva_retenido=_s(sum((g["iva_retenido"] for g in renglones), CERO)),
                            renglones=len(renglones), en_pesos=entero, redondeo=_s(Decimal(entero) - iva)),
                lista=not detienen and all(c["cuadra"] for c in cuadre) and bool(renglones))


@transaccion_empresa
def resolver(periodo, clave, decision, motivo):
    """El fiscalista decide un faltante de la DIOT (renglones sin tercero, comprobantes sin desglose) con su motivo."""
    ctx = actual()
    if not puede(ctx.rol, "resolver_faltante"):
        raise negacion(ErrorDiot("DIOT-PERMISO", "Los faltantes de la DIOT los resuelve el fiscalista."),
                       {"permiso": "resolver_faltante", "periodo": periodo})
    motivo = " ".join(str(motivo or "").split())[:400]
    f = next((x for x in preparar(periodo)["faltantes"] if x["clave"] == clave), None)
    if f is None or not f["opciones"]:
        raise ErrorDiot("DIOT-FALTANTE", "Ese faltante no está en la DIOT de hoy o no se resuelve con una decisión: se corrige en su origen.")
    if decision not in [o[0] for o in f["opciones"]]:
        raise ErrorDiot("DIOT-FALTANTE", "Elige una de las decisiones que ofrece el faltante.")
    if len(motivo) < 5:
        raise ErrorDiot("DIOT-MOTIVO", "Escribe el motivo o la evidencia de la decisión.")
    r = ResolucionFiscal.objects.create(periodo=periodo, clase="diot", clave=clave, decision=decision, motivo=motivo, por=ctx.nombre_usuario,
                                        rol=ctx.rol, en=timezone.now(), huella=f["huella"])
    registrar("FALTANTE_DIOT_RESUELTO", {"periodo": periodo, "clave": clave, "decision": decision, "motivo": motivo, "importe": f["importe"],
                                        "huella": f["huella"]})
    return r


def nombre_archivo(rfc, periodo):
    return f"DIOT_{rfc}_{periodo[:4]}{periodo[5:7]}.txt"


def leer(texto):
    """Del archivo ya escrito a sus renglones (lista de 54 campos): con esto se comprueba lo generado, no lo que se quiso generar."""
    out = []
    for linea in texto.decode("utf-8").split("\r\n"):
        if linea:
            out.append(linea.split("|"))
    return out

