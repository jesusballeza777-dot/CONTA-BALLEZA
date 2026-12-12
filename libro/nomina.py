"""F12.4 · Nómina externa (biblia M33 · A30 · V-16): registrar la póliza de una nómina calculada fuera y conciliar su dispersión.

El cálculo, el timbrado y la dispersión ocurren fuera (regla 10). Aquí entra un resumen con TOTALES —percepciones, ISR
retenido, cuotas, otras deducciones y neto a pagar—, nunca datos por persona: un archivo con cualquier otro renglón se
rechaza y no se guarda. El resumen no mueve saldos: respalda la póliza de provisión, que el contador aprueba y
`contabilizar()` publica (gasto contra retenciones y sueldos por pagar).

La dispersión se identifica en el banco contra esa nómina: el egreso liquida el pasivo, no vuelve a registrar el gasto.
Sin provisión aprobada el egreso no se identifica como nómina y se queda en conciliación. El pasivo de una nómina no puede
quedar pagado de más: lo comprueba `contabilizar()` al escribir (una dispersión de 25,000 lo liquida una sola vez).
"""
import csv
import hashlib
import io
import json
import re
from datetime import date
from decimal import Decimal

from django.utils import timezone

from despacho.bitacora import registrar, transaccion_empresa
from despacho.contexto import actual
from despacho.permisos import puede

from . import catalogo
from .contabilidad import CERO, Rechazo, _decimal_estricto, clave_idempotente, contabilizar, fm, huella_propuesta, linea, nombre_periodo, propuesta
from .models import CuentaFuncion, EventoEconomico, LayoutVersion, NominaExterna, PolizaLinea
from .originales import guardar_original

CENT = Decimal("0.01")
EVENTO = "NOMINA_PROVISION"
CLAVE_RE = re.compile(r"NOM-[A-Z0-9][A-Z0-9-]{2,30}\Z")
# Renglones que admite el resumen (sin acentos, en minúsculas) → campo. Cualquier otro renglón no es un total.
CONCEPTOS = {"percepciones": "percepciones", "total de percepciones": "percepciones", "sueldos y salarios": "percepciones",
             "cuotas patronales": "cuotas_patronales", "isr retenido": "isr_retenido", "isr": "isr_retenido",
             "cuotas obreras": "cuotas_obreras", "imss obrero": "cuotas_obreras", "otras deducciones": "otras_deducciones",
             "neto": "neto", "neto a pagar": "neto"}
CAMPOS = ("percepciones", "cuotas_patronales", "isr_retenido", "cuotas_obreras", "otras_deducciones", "neto")
NOMBRES = {"percepciones": "Percepciones", "cuotas_patronales": "Cuotas patronales", "isr_retenido": "ISR retenido",
           "cuotas_obreras": "Cuotas obreras", "otras_deducciones": "Otras deducciones", "neto": "Neto a pagar"}
FUNCIONES = {"sueldos": "nomina.sueldos", "patronales": "nomina.cuotas_patronales", "isr": "nomina.isr_retenido",
             "cuotas": "nomina.cuotas_por_pagar", "otras": "nomina.otras_deducciones", "por_pagar": "nomina.por_pagar"}
ESTADOS = {"retirada": "Retirada", "registrada": "Sin provisión", "provisionada": "Provisionada, por dispersar", "parcial": "Dispersión parcial",
           "liquidada": "Liquidada"}


class ErrorNomina(ValueError):
    def __init__(self, codigo, mensaje):
        self.codigo, self.mensaje = codigo, mensaje
        super().__init__(f"{codigo} · {mensaje}")


def _texto(v, n=300):
    return " ".join(str(v or "").split())[:n]


def _exigir(permiso, mensaje):
    if not puede(actual().rol, permiso):
        e = ErrorNomina("NOM-PERMISO", mensaje)
        e.permiso_denegado = {"permiso": permiso}
        raise e


# ══════════════════════════════════════════════════════════════════════════════ El resumen: sólo totales (V-16)
def _solo_dos_columnas(nombre, contenido):
    """N1 (auditoría 4) · El archivo entero se guarda como original, así que entero se revisa: un libro de Excel trae una sola
    hoja y ninguna celda fuera de las dos primeras columnas. Antes sólo se leía la primera hoja y las columnas con
    encabezado: una segunda hoja o una columna sin título con datos por persona pasaba y se conservaba."""
    por_persona = ("El sistema recibe únicamente totales (V-16): el archivo no se guardó.")
    if str(nombre or "").lower().endswith((".xlsx", ".xlsm")):
        from openpyxl import load_workbook
        libro = load_workbook(io.BytesIO(contenido), read_only=True, data_only=True)
        if len(libro.sheetnames) != 1:
            raise ErrorNomina("NOM-PERSONA", f"El resumen es un libro de una sola hoja y éste trae {len(libro.sheetnames)} "
                                             f"({', '.join(_texto(h, 30) for h in libro.sheetnames[:4])}). {por_persona}")
        filas = [["" if v is None else str(v).strip() for v in fila] for fila in libro.worksheets[0].iter_rows(values_only=True)]
    else:
        texto = catalogo.decodificar(contenido)
        delim = ";" if texto.count(";") > texto.count(",") else ","
        filas = [[v.strip() for v in fila] for fila in csv.reader(io.StringIO(texto), delimiter=delim)]
    for i, fila in enumerate(filas, start=1):
        if any(v for v in fila[2:]):
            raise ErrorNomina("NOM-PERSONA", f"La fila {i} trae datos fuera de las dos columnas del resumen (concepto e importe). Un archivo con "
                                             f"más columnas puede traer datos por persona. {por_persona}")


def leer_resumen(nombre, contenido):
    """Totales del resumen externo: dos columnas, concepto e importe, y sólo los renglones de la lista cerrada."""
    try:
        _solo_dos_columnas(nombre, contenido)
        filas = catalogo._leer_tabla(nombre, contenido)
    except ErrorNomina:
        raise
    except Exception as e:
        raise ErrorNomina("NOM-FORMATO", f"«{_texto(nombre, 80)}» no se pudo leer como CSV ni como Excel ({type(e).__name__}).")
    if not filas or not {"concepto", "importe"} <= set(filas[0]):
        raise ErrorNomina("NOM-FORMATO", "El resumen trae dos columnas: concepto e importe.")
    if set(filas[0]) - {"concepto", "importe", "_fila"}:
        raise ErrorNomina("NOM-PERSONA", "El resumen sólo trae concepto e importe. Un archivo con más columnas (nombre, RFC, CURP, NSS…) puede "
                                         "traer datos por persona: el sistema recibe únicamente totales (V-16) y no lo guarda.")
    totales = {}
    for f in filas:
        concepto = catalogo._sin_acentos(f.get("concepto"))
        campo = CONCEPTOS.get(concepto)
        if campo is None:
            raise ErrorNomina("NOM-PERSONA", f"La fila {f['_fila']} del resumen («{_texto(f.get('concepto'), 40)}») no es uno de los totales "
                                             f"admitidos ({', '.join(NOMBRES.values()).lower()}). El sistema no recibe nómina por persona "
                                             "(V-16): el archivo no se guardó.")
        if campo in totales:
            raise ErrorNomina("NOM-FORMATO", f"El total «{NOMBRES[campo].lower()}» viene dos veces (fila {f['_fila']}).")
        d = _decimal_estricto(str(f.get("importe") or "").replace("$", "").strip())
        if d is None or d < 0 or d != d.quantize(CENT):
            raise ErrorNomina("NOM-IMPORTE", f"Importe inválido en «{_texto(f.get('concepto'), 40)}»: «{_texto(f.get('importe'), 30)}».")
        totales[campo] = d.quantize(CENT)
    for campo in ("percepciones", "neto"):
        if not totales.get(campo):
            raise ErrorNomina("NOM-FORMATO", f"Al resumen le falta el total «{NOMBRES[campo].lower()}».")
    for campo in CAMPOS:
        totales.setdefault(campo, CERO)
    esperado = totales["percepciones"] - totales["isr_retenido"] - totales["cuotas_obreras"] - totales["otras_deducciones"]
    if esperado != totales["neto"]:
        raise ErrorNomina("NOM-CUADRE", f"El resumen no cuadra: percepciones menos deducciones dan {fm(esperado)} y el neto a pagar dice "
                                        f"{fm(totales['neto'])} (diferencia {fm(esperado - totales['neto'])}).")
    return totales


@transaccion_empresa
def registrar_resumen(clave, fecha, descripcion, nombre, contenido):
    """El contador registra el resumen externo de una nómina. No mueve saldos: queda listo para proponer su provisión."""
    ctx = actual()
    _exigir("registrar_nomina", "La nómina externa la registra el contador: su acceso es restringido (V-16).")
    clave = _texto(clave, 40).upper()
    if not CLAVE_RE.match(clave):
        raise ErrorNomina("NOM-CLAVE", "La clave de la nómina empieza con NOM- (por ejemplo NOM-2026-12-Q2): con ella se liga su dispersión.")
    if not isinstance(fecha, date) or fecha.strftime("%Y-%m") != ctx.periodo:
        raise ErrorNomina("NOM-FECHA", f"La fecha de la nómina debe caer en {nombre_periodo(ctx.periodo)}, el periodo en que se trabaja.")
    descripcion = _texto(descripcion)
    if len(descripcion) < 5:
        raise ErrorNomina("NOM-DATOS", "Describe la nómina (por ejemplo «Segunda quincena de diciembre 2026»).")
    if NominaExterna.objects.filter(clave=clave).exists():
        raise ErrorNomina("NOM-DUPLICADA", f"La nómina {clave} ya está registrada: un resumen no se carga dos veces.")
    totales = leer_resumen(nombre, contenido or b"")                 # se valida ANTES de guardar: lo que trae personas no se conserva
    fuente, _ = guardar_original(nombre, contenido, origen="nomina_resumen")
    n = NominaExterna.objects.create(clave=clave, periodo=ctx.periodo, fecha=fecha, descripcion=descripcion, fuente=fuente,
                                     hash=_huella(clave, fecha, totales), registrada_por=ctx.nombre_usuario, registrada_en=timezone.now(),
                                     **totales)
    registrar("NOMINA_REGISTRADA", {"clave": clave, "fecha": str(fecha), "original": fuente.huella, "huella": n.hash,
                                    **{k: str(v) for k, v in totales.items()}})
    return n


def _huella(clave, fecha, totales):
    cuerpo = dict(clave=clave, fecha=str(fecha), **{k: f"{Decimal(totales[k]):.2f}" for k in CAMPOS})
    return hashlib.sha256(json.dumps(cuerpo, sort_keys=True, separators=(",", ":")).encode("utf8")).hexdigest()


def integra(n):
    return _huella(n.clave, n.fecha, {k: getattr(n, k) for k in CAMPOS}) == n.hash


# ══════════════════════════════════════════════════════════════════════════════ La provisión (la aprueba el contador)
def _cuentas():
    return dict(CuentaFuncion.objects.filter(funcion__in=list(FUNCIONES.values())).values_list("funcion", "cuenta_id"))


def propuesta_de(n):
    """La póliza de provisión que respalda el resumen: (contenido, lo que falta). Con algo faltante no hay contenido."""
    cuentas = _cuentas()
    partes = [("sueldos", "debe", n.percepciones, "Sueldos y salarios"), ("patronales", "debe", n.cuotas_patronales, "Cuotas patronales"),
              ("isr", "haber", n.isr_retenido, "ISR retenido por salarios"),
              ("cuotas", "haber", n.cuotas_obreras + n.cuotas_patronales, "Cuotas de seguridad social por pagar"),
              ("otras", "haber", n.otras_deducciones, "Otras deducciones por pagar"), ("por_pagar", "haber", n.neto, "Neto a pagar")]
    faltan = [FUNCIONES[k] for k, _, importe, _ in partes if importe and FUNCIONES[k] not in cuentas]
    if faltan:
        return None, "Falta definir la cuenta de: " + ", ".join(f"«{f}»" for f in faltan) + ". Las define el contador en Cuentas."
    lineas = []
    for k, lado, importe, concepto in partes:
        if not importe:
            continue
        extra = {"documento": n.clave} if k == "por_pagar" else {}
        lineas.append(linea(cuentas[FUNCIONES[k]], concepto=f"{concepto} · {n.clave}", **extra, **{lado: f"{importe:.2f}"}))
    contenido = propuesta("diario", n.fecha.isoformat(), f"Provisión de nómina {n.clave}: {n.descripcion}", (EVENTO, n.clave, 1, n.clave), lineas,
                          evidencia=f"Resumen externo de nómina {n.clave} (sólo totales) · original {n.fuente.huella[:12]}… · huella {n.hash[:12]}…",
                          fuente_id=n.fuente_id)
    return contenido, ""


def ficha(n):
    """Lo que el contador ve antes de aprobar: la póliza propuesta, lo que falta y la huella que firma."""
    contenido, falta = propuesta_de(n)
    return dict(contenido=contenido, falta=falta, huella=huella_propuesta(contenido) if contenido else "")


def provision_de(clave):
    """La póliza de provisión vigente de la nómina (None si no existe o si se revirtió)."""
    ev = EventoEconomico.objects.filter(tipo=EVENTO, origen=clave).select_related("poliza").first()
    if ev is None or hasattr(ev.poliza, "contrapartida"):
        return None
    return ev.poliza


def por_pagar(clave):
    """Lo que el libro dice que falta por dispersar de la nómina: abonos menos cargos en su pasivo, por documento."""
    cuenta = cuenta_del_pasivo(clave)
    if cuenta is None:
        return CERO
    return sum((l.haber - l.debe for l in PolizaLinea.objects.filter(cuenta_id=cuenta, documento=clave)), CERO)


def cuenta_del_pasivo(clave):
    """La cuenta en que vive el pasivo de la nómina: la de su provisión (aunque la función se haya redefinido después de
    liquidarla); sin provisión, la que hoy tiene la función."""
    p = provision_de(clave)
    if p is not None:
        l = PolizaLinea.objects.filter(poliza_id=p.id, documento=clave, haber__gt=0).first()
        if l is not None:
            return l.cuenta_id
    return _cuentas().get(FUNCIONES["por_pagar"])


@transaccion_empresa
def aprobar(nomina_id, huella_vista):
    """El contador aprueba la póliza de provisión que vio: la publica `contabilizar()`. Repetirlo no provisiona dos veces."""
    ctx = actual()
    _exigir("registrar_nomina", "La póliza de provisión de la nómina la aprueba el contador.")
    n = NominaExterna.objects.select_for_update(of=("self",)).select_related("fuente").filter(pk=nomina_id).first()
    if n is None:
        raise ErrorNomina("NOM-NOMINA", "La nómina no existe en esta empresa.")
    if n.estado == "retirada":
        raise ErrorNomina("NOM-RETIRADA", f"El resumen de {n.clave} se retiró: {n.motivo_retiro}")
    if not integra(n):
        raise ErrorNomina("NOM-HUELLA", f"Los totales de {n.clave} no corresponden a su huella: no se provisiona.")
    contenido, falta = propuesta_de(n)
    if contenido is None:
        raise ErrorNomina("NOM-FUNCION", falta)
    try:
        return n, contabilizar(contenido, clave_idem=clave_idempotente(ctx.rfc, EVENTO, n.clave, 1), huella_vista=huella_vista,
                               rfc_ruta=ctx.rfc, periodo=ctx.periodo)
    except Rechazo as e:
        raise ErrorNomina("NOM-POLIZA", f"{e.codigo} · {e.mensaje} {e.accion}".strip())


@transaccion_empresa
def retirar(nomina_id, motivo):
    """Un resumen equivocado se retira antes de su provisión; con provisión, se corrige con la contrapartida de su póliza."""
    _exigir("registrar_nomina", "El resumen de la nómina lo retira el contador.")
    n = NominaExterna.objects.select_for_update().filter(pk=nomina_id).first()
    motivo = _texto(motivo)
    if n is None or n.estado == "retirada":
        raise ErrorNomina("NOM-NOMINA", "No hay un resumen vigente con ese número.")
    if len(motivo) < 10:
        raise ErrorNomina("NOM-DATOS", "Explica por qué se retira el resumen (al menos diez caracteres).")
    if provision_de(n.clave) is not None:
        raise ErrorNomina("NOM-PROVISIONADA", f"{n.clave} ya tiene su provisión en el diario: se corrige con la contrapartida de esa póliza.")
    NominaExterna.objects.filter(pk=n.pk).update(estado="retirada", motivo_retiro=motivo)
    registrar("NOMINA_RETIRADA", {"clave": n.clave, "motivo": motivo})
    n.refresh_from_db()
    return n


# ══════════════════════════════════════════════════════════════════════════════ Consulta
def estado_de(n):
    """Dónde va la nómina, leído del libro: su provisión, lo dispersado y lo que falta."""
    provision = provision_de(n.clave)
    falta = por_pagar(n.clave) if provision is not None else CERO
    cuenta = cuenta_del_pasivo(n.clave)
    dispersiones = []
    if provision is not None and cuenta:
        for l in (PolizaLinea.objects.filter(cuenta_id=cuenta, documento=n.clave, debe__gt=0).exclude(poliza_id=provision.id)
                  .select_related("poliza").order_by("poliza__fecha_economica", "id")):
            if l.poliza.revierte_a_id is None and not hasattr(l.poliza, "contrapartida"):
                dispersiones.append(dict(poliza=l.poliza, importe=l.debe))
    if n.estado == "retirada":
        clave = "retirada"
    elif provision is None:
        clave = "registrada"
    elif falta == 0:
        clave = "liquidada"
    elif falta < n.neto:
        clave = "parcial"
    else:
        clave = "provisionada"
    return dict(clave=clave, nombre=ESTADOS[clave], provision=provision, por_pagar=falta, dispersado=n.neto - falta if provision else CERO,
                dispersiones=dispersiones)


def nominas(periodo=None):
    q = NominaExterna.objects.select_related("fuente")
    return list(q.filter(periodo=periodo) if periodo else q)


def abiertas():
    """Nóminas con pasivo por dispersar: lo que el banco puede identificar como nómina (clave y saldo; sin más detalle)."""
    out = []
    for n in NominaExterna.objects.filter(estado="registrada").order_by("fecha", "id"):
        if provision_de(n.clave) is not None:
            falta = por_pagar(n.clave)
            if falta > 0:
                out.append(dict(clave=n.clave, fecha=n.fecha, por_pagar=falta))
    return out


# ══════════════════════════════════════════════════════════════════════════════ La dispersión (la identifica el banco)
def desglose_de_dispersion(h, clave, desglose, publicado):
    """Lo que dice el layout de un egreso identificado como nómina: liquida el pasivo de SU nómina y nada más.

    «Sin provisión → queda en conciliación; no se duplica gasto» (M33). Devuelve el desglose [(cuenta, importe, concepto)].
    """
    clave = _texto(clave, 40).upper()
    if not CLAVE_RE.match(clave):
        raise ErrorNomina("NOM-CLAVE", "Una dispersión de nómina se liga a su resumen: indica su clave (NOM-…).")
    n = NominaExterna.objects.filter(clave=clave, estado="registrada").first()
    if n is None or provision_de(clave) is None:
        raise ErrorNomina("NOM-SIN-PROVISION", f"La nómina {clave} no tiene provisión aprobada: el egreso de {fm(h.importe)} se queda en "
                                               "conciliación, sin identificar. El gasto entra por la provisión que aprueba el contador, no "
                                               "por el banco (M33).")
    cuenta = _cuentas().get(FUNCIONES["por_pagar"])
    if cuenta is None:
        raise ErrorNomina("NOM-FUNCION", f"Falta definir la cuenta de «{FUNCIONES['por_pagar']}».")
    if any(c != cuenta for c, _, _ in desglose):
        raise ErrorNomina("NOM-DESGLOSE", "La dispersión sólo liquida el pasivo de la nómina: el gasto ya está en su provisión y no se "
                                          "registra otra vez desde el banco.")
    if not publicado:
        # Lo ya identificado contra esta nómina y todavía sin póliza también cuenta: dos egresos no liquidan el mismo pasivo.
        from .bancos import en_libros, hecho_por_clave
        comprometido = CERO
        for lay in LayoutVersion.objects.filter(estado="confirmado", naturaleza="nomina", clave=clave).exclude(mov_id=h.clave):
            otro = hecho_por_clave(lay.mov_id)
            if otro is not None and not en_libros(otro):
                comprometido += otro.importe
        disponible = por_pagar(clave) - comprometido
        if h.importe > disponible:
            if disponible <= 0:
                raise ErrorNomina("NOM-LIQUIDADA", f"La nómina {clave} ya no tiene saldo por pagar: su dispersión la liquidó una vez. Este "
                                                   f"egreso de {fm(h.importe)} corresponde a otra cosa.")
            raise ErrorNomina("NOM-EXCEDE", f"La nómina {clave} tiene {fm(disponible)} por pagar y el egreso es de {fm(h.importe)}: no se "
                                            "liquida de más.")
    return clave, [(cuenta, h.importe, f"Dispersión de la nómina {clave}")]
