"""F01.1 · Catálogo 3-2-3 y mapa de rubros (M02).

Código completo siempre: NNN-NN-NNN. El nivel sale de la máscara:
    102-00-000  nivel 1 (mayor)        102-01-000  nivel 2        102-01-001  nivel 3
Sólo el último nivel es afectable: una cuenta con subcuentas es acumulativa.

Las siete reglas de alta, cada una con su código de rechazo:
    CAT-1 naturaleza (y tipo) heredada de la cuenta superior      CAT-5 inactivar en vez de borrar
    CAT-2 nivel por máscara; la cuenta superior debe existir       CAT-6 sin subcuentas sobre cuentas con movimientos
    CAT-3 agrupador del SAT obligatorio                            CAT-7 resultados sólo por el contador
    CAT-4 sin nombres repetidos bajo la misma cuenta superior
Todo ocurre dentro de `contexto_empresa()`; la base de datos repite las reglas 2, 4, 5 y 6 como segunda barrera.
"""
import csv
import io
import re
import unicodedata

from django.db import connection, transaction
from django.utils import timezone

from despacho.bitacora import registrar, reservar_cadena, transaccion_empresa
from despacho.contexto import actual
from despacho.permisos import puede

from .models import ControlTercero, Cuenta, CuentaFuncion, EquivalenciaExterna, MapaRubro, MapaVersion, PolizaLinea, Rubro
from .plantillas import CONTROL_TERCEROS, FUNCIONES, PLANTILLAS, RUBROS, cuentas_de_plantilla

MASCARA = re.compile(r"^(\d{3})-(\d{2})-(\d{3})$")
AGRUPADOR = re.compile(r"^\d{3}(\.\d{2})?$")
TIPOS = ("activo", "pasivo", "capital", "resultados", "orden")
NATURALEZAS = ("deudora", "acreedora")
CLASES_FLUJO = ("efectivo", "operacion", "inversion", "financiamiento")

# Tipos de cuenta de CONTPAQi (letra o texto) → (tipo, naturaleza).
TIPOS_CONTPAQI = {
    "A": ("activo", "deudora"), "B": ("activo", "acreedora"), "C": ("pasivo", "deudora"), "D": ("pasivo", "acreedora"),
    "E": ("capital", "deudora"), "F": ("capital", "acreedora"), "G": ("resultados", "deudora"), "H": ("resultados", "acreedora"),
    "I": ("orden", "deudora"), "J": ("orden", "acreedora"), "K": ("orden", "deudora"), "L": ("orden", "acreedora"),
}
_PALABRAS_TIPO = {"activo": "activo", "pasivo": "pasivo", "capital": "capital", "resultados": "resultados", "resultado": "resultados",
                  "orden": "orden", "estadistica": "orden", "estadisticas": "orden"}


class ErrorCatalogo(ValueError):
    """Rechazo del catálogo con código (CAT-n) y mensaje para la persona."""

    def __init__(self, codigo, mensaje):
        self.codigo, self.mensaje = codigo, mensaje
        super().__init__(f"{codigo} · {mensaje}")


# ── Máscara ─────────────────────────────────────────────────────────────────────────────────────────────
def normalizar_codigo(texto):
    """Acepta 105-01-001, 10501001, 105.01.001, 105 01 001 y las formas cortas 105 y 105-01. Devuelve NNN-NN-NNN."""
    digitos = re.sub(r"[\s.\-_/]", "", str(texto or ""))
    if not digitos.isdigit() or len(digitos) not in (3, 5, 8):
        raise ErrorCatalogo("CAT-2", f"El código «{texto}» no sigue la máscara 3-2-3 (por ejemplo 105-01-001).")
    digitos = digitos.ljust(8, "0")
    codigo = f"{digitos[:3]}-{digitos[3:5]}-{digitos[5:]}"
    if digitos[:3] == "000" or (digitos[3:5] == "00" and digitos[5:] != "000"):
        raise ErrorCatalogo("CAT-2", f"El código {codigo} no es válido: el segundo nivel no puede ir en ceros si hay tercero.")
    return codigo


def nivel_de(codigo):
    m = MASCARA.match(codigo)
    if not m:
        raise ErrorCatalogo("CAT-2", f"El código «{codigo}» no sigue la máscara 3-2-3.")
    if m[2] == "00":
        return 1
    return 2 if m[3] == "000" else 3


def padre_de(codigo):
    n = nivel_de(codigo)
    if n == 1:
        return None
    return f"{codigo[:3]}-00-000" if n == 2 else f"{codigo[:6]}-000"


def ancestros(codigo):
    """La cuenta y sus superiores, de la más cercana a la más lejana."""
    out, c = [], codigo
    while c:
        out.append(c)
        c = padre_de(c)
    return out


def _sin_acentos(s):
    return "".join(ch for ch in unicodedata.normalize("NFD", str(s or "")) if unicodedata.category(ch) != "Mn").lower().strip()


def _exigir(permiso, codigo, mensaje):
    if not puede(actual().rol, permiso):
        raise ErrorCatalogo(codigo, mensaje)


# ── Mapa de rubros (DEC-36) ─────────────────────────────────────────────────────────────────────────────
def mapa_vigente():
    """La versión que rige las cuentas: la más reciente (borrador en preparación o, si no hay, la aprobada)."""
    return MapaVersion.objects.exclude(estado="sustituido").order_by("-version").first()


def rubros_efectivos(version=None):
    """{código de cuenta: (rubro_b3, rubro_b3_2028)} con herencia de la cuenta superior."""
    v = version or mapa_vigente()
    if v is None:
        return {}
    propio = {m.cuenta_id: (m.rubro_b3_id, m.rubro_b3_2028_id) for m in MapaRubro.objects.filter(version=v)}
    out = {}
    for codigo in Cuenta.objects.values_list("codigo", flat=True):
        for c in ancestros(codigo):
            if c in propio:
                out[codigo] = propio[c]
                break
    return out


def rubro_efectivo(codigo, version=None):
    v = version or mapa_vigente()
    if v is None:
        return None
    m = {x.cuenta_id: x for x in MapaRubro.objects.filter(version=v, cuenta_id__in=ancestros(codigo))}
    for c in ancestros(codigo):
        if c in m:
            return m[c].rubro_b3_id, m[c].rubro_b3_2028_id
    return None


def cuentas_sin_mapa():
    """Cuentas afectables sin rubro: «pendiente de mapeo». Bloquean la emisión formal de estados (F06)."""
    con = rubros_efectivos()
    return [c for c in Cuenta.objects.filter(afectable=True, estado="activa") if c.codigo not in con]


def _borrador(motivo):
    """Devuelve la versión en borrador; si la vigente ya está aprobada, abre la siguiente copiando sus renglones."""
    ctx = actual()
    v = mapa_vigente()
    if v is not None and v.estado == "borrador":
        return v
    nueva = MapaVersion.objects.create(version=(v.version + 1) if v else 1, estado="borrador", vigente_desde=timezone.localdate(),
                                       motivo=motivo, creado_por=ctx.nombre_usuario)
    if v is not None:
        MapaRubro.objects.bulk_create([MapaRubro(version=nueva, cuenta_id=m.cuenta_id, rubro_b3_id=m.rubro_b3_id,
                                                 rubro_b3_2028_id=m.rubro_b3_2028_id) for m in MapaRubro.objects.filter(version=v)])
    return nueva


def _validar_rubros(rubro_b3, rubro_b3_2028):
    claves = dict(Rubro.objects.filter(clave__in=[rubro_b3, rubro_b3_2028]).values_list("clave", "presentacion"))
    if claves.get(rubro_b3) != "B3":
        raise ErrorCatalogo("CAT-MAPA", f"«{rubro_b3}» no es un rubro de la presentación NIF B-3 vigente.")
    if claves.get(rubro_b3_2028) != "B3_2028":
        raise ErrorCatalogo("CAT-MAPA", f"«{rubro_b3_2028}» no es un rubro de la nueva NIF B-3 (2028).")


@transaccion_empresa
def asignar_rubro(codigo, rubro_b3, rubro_b3_2028, motivo="Cambio de rubro"):
    """El contador asigna el rubro en ambas presentaciones. Si el mapa vigente ya está aprobado se abre otra versión."""
    _exigir("mantener_catalogo", "CAT-MAPA", "El mapa de rubros lo mantiene el contador.")
    cuenta = Cuenta.objects.filter(codigo=codigo).first()
    if cuenta is None:
        raise ErrorCatalogo("CAT-2", f"La cuenta {codigo} no existe.")
    _validar_rubros(rubro_b3, rubro_b3_2028)
    v = _borrador(motivo)
    with connection.cursor() as c:
        c.execute("INSERT INTO mapa_rubro (version, cuenta, rubro_b3, rubro_b3_2028) VALUES (%s, %s, %s, %s) "
                  "ON CONFLICT (cuenta, version) DO UPDATE SET rubro_b3 = EXCLUDED.rubro_b3, rubro_b3_2028 = EXCLUDED.rubro_b3_2028",
                  [v.version, codigo, rubro_b3, rubro_b3_2028])
    # La cuenta y sus subcuentas dejan de estar pendientes de mapeo.
    prefijo = {1: codigo[:3], 2: codigo[:6], 3: codigo}[cuenta.nivel]
    Cuenta.objects.filter(codigo__startswith=prefijo, pendiente_mapeo=True).update(pendiente_mapeo=False)
    registrar("MAPA_RUBRO_ASIGNADO", {"cuenta": codigo, "version": v.version, "rubro_b3": rubro_b3, "rubro_b3_2028": rubro_b3_2028})
    return v


@transaccion_empresa
def aprobar_mapa():
    """M02 · El contador aprueba la versión en borrador: Borrador → Aprobado vN; la anterior queda Sustituida."""
    _exigir("aprobar_mapa", "CAT-MAPA", "El mapa de rubros lo aprueba el contador.")
    ctx = actual()
    v = MapaVersion.objects.filter(estado="borrador").first()
    if v is None:
        raise ErrorCatalogo("CAT-MAPA", "No hay una versión del mapa en borrador por aprobar.")
    anterior = MapaVersion.objects.filter(estado="aprobado").first()
    if anterior is not None:
        if v.vigente_desde <= anterior.vigente_desde:
            v.vigente_desde = timezone.localdate()
        MapaVersion.objects.filter(pk=anterior.pk).update(estado="sustituido")
    MapaVersion.objects.filter(pk=v.pk).update(estado="aprobado", aprobado_por=ctx.nombre_usuario, aprobado_en=timezone.now(),
                                               vigente_desde=v.vigente_desde)
    registrar("MAPA_APROBADO", {"version": v.version, "vigente_desde": v.vigente_desde.isoformat(),
                                "sustituye": anterior.version if anterior else None,
                                "cuentas_sin_mapa": [c.codigo for c in cuentas_sin_mapa()]})
    v.refresh_from_db()
    return v


# ── Altas y cambios ─────────────────────────────────────────────────────────────────────────────────────
def tiene_movimientos(codigo):
    return PolizaLinea.objects.filter(cuenta_id=codigo).exists()


@transaccion_empresa
def crear_cuenta(*, codigo, nombre, tipo=None, naturaleza=None, agrupador_sat=None, clase_flujo=None, afectable=True,
                 moneda=None, rubro_b3=None, rubro_b3_2028=None, _plantilla=False):
    """Alta de una cuenta con las siete reglas. Devuelve la cuenta creada."""
    ctx = actual()
    codigo = normalizar_codigo(codigo)
    nombre = " ".join(str(nombre or "").split())
    if not nombre:
        raise ErrorCatalogo("CAT-4", "El nombre de la cuenta es obligatorio.")
    if Cuenta.objects.filter(codigo=codigo).exists():
        raise ErrorCatalogo("CAT-2", f"La cuenta {codigo} ya existe.")
    nivel, cod_padre = nivel_de(codigo), padre_de(codigo)

    padre = None
    if cod_padre:
        # Bloquea la cuenta superior: dos altas simultáneas bajo la misma cuenta se atienden una tras otra.
        padre = Cuenta.objects.select_for_update().filter(codigo=cod_padre).first()
        if padre is None:
            raise ErrorCatalogo("CAT-2", f"Antes de {codigo} debe existir su cuenta superior {cod_padre}.")
        # CAT-1 · naturaleza y tipo se heredan.
        if tipo and tipo != padre.tipo:
            raise ErrorCatalogo("CAT-1", f"{codigo} hereda el tipo «{padre.tipo}» de {padre.codigo_corto}; no puede ser «{tipo}».")
        if naturaleza and naturaleza != padre.naturaleza:
            raise ErrorCatalogo("CAT-1", f"{codigo} hereda la naturaleza {padre.naturaleza} de {padre.codigo_corto}; "
                                         f"no puede ser {naturaleza}.")
        tipo, naturaleza = padre.tipo, padre.naturaleza
        agrupador_sat = agrupador_sat or padre.agrupador_sat
        clase_flujo = clase_flujo or padre.clase_flujo
        moneda = moneda or padre.moneda
        # CAT-6 · sin subcuentas sobre cuentas con movimientos.
        if tiene_movimientos(padre.codigo):
            raise ErrorCatalogo("CAT-6", f"La cuenta {padre.codigo} ya tiene movimientos: no admite subcuentas. "
                                         f"Pide al contador reclasificar su saldo a la subcuenta {codigo[:7]}001 y repite el alta.")
    else:
        if tipo not in TIPOS or naturaleza not in NATURALEZAS:
            raise ErrorCatalogo("CAT-1", f"Una cuenta de mayor ({codigo[:3]}) define su tipo y su naturaleza: indícalos.")
    moneda = moneda or "MXN"

    # CAT-7 · las cuentas de resultados sólo las crea el contador.
    if tipo == "resultados" and not puede(ctx.rol, "crear_cuenta_resultados"):
        raise ErrorCatalogo("CAT-7", f"{codigo} es una cuenta de resultados: sólo el contador las crea.")
    if not puede(ctx.rol, "crear_cuenta"):
        raise ErrorCatalogo("CAT-7", "Tu función no permite dar de alta cuentas.")
    # CAT-3 · agrupador obligatorio.
    if not agrupador_sat or not AGRUPADOR.match(str(agrupador_sat)):
        raise ErrorCatalogo("CAT-3", f"El agrupador del SAT de {codigo} es obligatorio y tiene la forma 105 o 105.01 "
                                     f"(recibido: «{agrupador_sat or ''}»).")
    if clase_flujo not in CLASES_FLUJO:
        raise ErrorCatalogo("CAT-3", f"La clase de flujo de {codigo} debe ser efectivo, operación, inversión o financiamiento.")
    if tipo == "resultados" and clase_flujo != "operacion":
        # El flujo indirecto parte del resultado, que es de operación; las otras actividades salen de cuentas de balance.
        raise ErrorCatalogo("CAT-3", f"{codigo} es una cuenta de resultados: su clase de flujo es operación (la inversión y el "
                                     "financiamiento se leen de las cuentas de balance).")
    # CAT-4 · sin nombres repetidos bajo la misma cuenta superior.
    hermanas = Cuenta.objects.filter(padre_id=cod_padre) if cod_padre else Cuenta.objects.filter(padre__isnull=True)
    if any(_sin_acentos(h.nombre) == _sin_acentos(nombre) for h in hermanas):
        raise ErrorCatalogo("CAT-4", f"Ya existe una cuenta llamada «{nombre}» bajo {cod_padre[:6] if cod_padre else 'el mayor'}.")

    con_rubro = bool(rubro_b3 and rubro_b3_2028)
    if con_rubro and not _plantilla:
        _exigir("mantener_catalogo", "CAT-MAPA", "El rubro lo asigna el contador.")
        _validar_rubros(rubro_b3, rubro_b3_2028)
    hereda = rubro_efectivo(cod_padre) if cod_padre else None
    cuenta = Cuenta.objects.create(codigo=codigo, nombre=nombre, nivel=nivel, padre_id=cod_padre, tipo=tipo, naturaleza=naturaleza,
                                   afectable=bool(afectable), agrupador_sat=agrupador_sat, clase_flujo=clase_flujo, moneda=moneda,
                                   pendiente_mapeo=not (con_rubro or hereda), creada_por=ctx.nombre_usuario)
    if con_rubro:
        v = _borrador("Alta de cuenta")
        MapaRubro.objects.create(version=v, cuenta_id=codigo, rubro_b3_id=rubro_b3, rubro_b3_2028_id=rubro_b3_2028)
    if not _plantilla:
        registrar("CUENTA_ALTA", {"codigo": codigo, "nombre": nombre, "tipo": tipo, "naturaleza": naturaleza,
                                  "afectable": bool(afectable), "agrupador_sat": agrupador_sat,
                                  "pendiente_mapeo": cuenta.pendiente_mapeo})
    return cuenta


@transaccion_empresa
def renombrar_cuenta(codigo, nombre):
    _exigir("mantener_catalogo", "CAT-7", "El catálogo lo mantiene el contador.")
    cuenta = Cuenta.objects.select_for_update().get(codigo=codigo)
    nombre = " ".join(str(nombre or "").split())
    if not nombre:
        raise ErrorCatalogo("CAT-4", "El nombre de la cuenta es obligatorio.")
    hermanas = Cuenta.objects.filter(padre_id=cuenta.padre_id).exclude(codigo=codigo)
    if any(_sin_acentos(h.nombre) == _sin_acentos(nombre) for h in hermanas):
        raise ErrorCatalogo("CAT-4", f"Ya existe una cuenta llamada «{nombre}» bajo la misma cuenta superior.")
    anterior = cuenta.nombre
    Cuenta.objects.filter(codigo=codigo).update(nombre=nombre)
    registrar("CUENTA_RENOMBRADA", {"codigo": codigo, "antes": anterior, "despues": nombre})


@transaccion_empresa
def cambiar_clase_flujo(codigo, clase_flujo, motivo):
    """El contador corrige la clase de flujo de una cuenta (RQ-34). No toca el diario: cambia cómo se presenta el flujo de
    efectivo, también el de lo ya publicado; lo emitido sigue congelado y el visor dirá que difiere."""
    _exigir("mantener_catalogo", "CAT-7", "La clase de flujo la corrige el contador.")
    cuenta = Cuenta.objects.select_for_update().filter(codigo=codigo).first()
    if cuenta is None:
        raise ErrorCatalogo("CAT-2", f"La cuenta {codigo} no existe.")
    motivo = " ".join(str(motivo or "").split())
    if clase_flujo not in CLASES_FLUJO:
        raise ErrorCatalogo("CAT-3", "La clase de flujo debe ser efectivo, operación, inversión o financiamiento.")
    if cuenta.tipo == "resultados" and clase_flujo != "operacion":
        raise ErrorCatalogo("CAT-3", f"{codigo} es una cuenta de resultados: su clase de flujo es operación.")
    if not motivo:
        raise ErrorCatalogo("CAT-3", "Indica el motivo del cambio: queda en la bitácora.")
    if cuenta.clase_flujo == clase_flujo:
        return cuenta
    anterior = cuenta.clase_flujo
    Cuenta.objects.filter(codigo=codigo).update(clase_flujo=clase_flujo)
    registrar("CUENTA_CLASE_FLUJO", {"codigo": codigo, "antes": anterior, "despues": clase_flujo, "motivo": motivo})
    cuenta.refresh_from_db()
    return cuenta


@transaccion_empresa
def cambiar_estado_cuenta(codigo, activa):
    """CAT-5 · Una cuenta nunca se borra: Activa ⇄ Inactiva. Una inactiva no recibe pólizas (C06)."""
    _exigir("mantener_catalogo", "CAT-5", "Sólo el contador inactiva o reactiva cuentas.")
    Cuenta.objects.select_for_update().get(codigo=codigo)       # candado de renglón
    if not activa and Cuenta.objects.filter(padre_id=codigo, estado="activa").exists():
        raise ErrorCatalogo("CAT-5", f"{codigo} tiene subcuentas activas: inactívalas primero.")
    Cuenta.objects.filter(codigo=codigo).update(estado="activa" if activa else "inactiva")
    registrar("CUENTA_REACTIVADA" if activa else "CUENTA_INACTIVADA", {"codigo": codigo})


def borrar_cuenta(codigo):
    """CAT-5 · No existe el borrado: siempre responde con el rechazo y la alternativa."""
    raise ErrorCatalogo("CAT-5", f"La cuenta {codigo} no se borra: se inactiva, y su historia se conserva.")


# ── Plantilla e importación ─────────────────────────────────────────────────────────────────────────────
@transaccion_empresa
def aplicar_plantilla(nombre="base"):
    """El contador elige la plantilla. Crea rubros, cuentas, mapa v1 (en borrador) y cuentas de control de terceros."""
    _exigir("mantener_catalogo", "CAT-7", "La plantilla del catálogo la elige el contador.")
    ctx = actual()
    if nombre not in PLANTILLAS:
        raise ErrorCatalogo("CAT-2", f"No existe la plantilla «{nombre}».")
    if Cuenta.objects.exists():
        raise ErrorCatalogo("CAT-2", "El catálogo ya tiene cuentas: la plantilla sólo se aplica a un catálogo vacío.")
    _asegurar_rubros()
    filas = cuentas_de_plantilla(nombre)
    Cuenta.objects.bulk_create([Cuenta(codigo=f["codigo"], nombre=f["nombre"], nivel=f["nivel"], padre_id=f["padre"], tipo=f["tipo"],
                                       naturaleza=f["naturaleza"], afectable=f["afectable"], agrupador_sat=f["agrupador_sat"],
                                       clase_flujo=f["clase_flujo"], moneda=f["moneda"], creada_por=ctx.nombre_usuario)
                                for f in filas])
    v = MapaVersion.objects.create(version=1, estado="borrador", vigente_desde=timezone.localdate(),
                                   motivo=f"Plantilla «{nombre}»", creado_por=ctx.nombre_usuario)
    MapaRubro.objects.bulk_create([MapaRubro(version=v, cuenta_id=f["codigo"], rubro_b3_id=f["rubro"], rubro_b3_2028_id="N_" + f["rubro"])
                                   for f in filas if f["rubro"]])
    for rol, moneda, cuenta, prefijo in CONTROL_TERCEROS:
        ControlTercero.objects.create(rol=rol, moneda=moneda, cuenta_padre_id=cuenta, prefijo=prefijo)
    ahora = timezone.now()
    CuentaFuncion.objects.bulk_create([CuentaFuncion(funcion=f, cuenta_id=cta, version=1, fuente=f"Plantilla «{nombre}»",
                                                     definida_por=ctx.nombre_usuario, definida_en=ahora) for f, cta in FUNCIONES])
    registrar("CATALOGO_PLANTILLA", {"plantilla": nombre, "cuentas": len(filas), "mapa_version": 1, "funciones": len(FUNCIONES)})
    return len(filas)


def _asegurar_rubros():
    existentes = set(Rubro.objects.values_list("clave", flat=True))
    Rubro.objects.bulk_create([Rubro(clave=c, presentacion=p, estado_financiero=e, nombre=n, orden=o)
                               for c, p, e, n, o in RUBROS if c not in existentes])


def decodificar(contenido):
    """Texto de un CSV: UTF-8 (con o sin BOM) y, si no lo es, Windows-1252, que es como exportan CONTPAQi y Excel en México.
    Nunca se sustituyen caracteres a ciegas: «Peña» no se vuelve «Pe�a»."""
    for codificacion in ("utf-8-sig", "cp1252"):
        try:
            return contenido.decode(codificacion)
        except UnicodeDecodeError:
            continue
    return contenido.decode("latin-1")


def _leer_tabla(nombre, contenido):
    """Lee CSV o Excel y devuelve una lista de dicts con encabezados normalizados (sin acentos, en minúsculas)."""
    if nombre.lower().endswith((".xlsx", ".xlsm")):
        from openpyxl import load_workbook
        hoja = load_workbook(io.BytesIO(contenido), read_only=True, data_only=True).worksheets[0]
        filas = [[("" if v is None else str(v)).strip() for v in fila] for fila in hoja.iter_rows(values_only=True)]
    else:
        texto = decodificar(contenido)
        delim = ";" if texto.count(";") > texto.count(",") else ","
        filas = [[v.strip() for v in fila] for fila in csv.reader(io.StringIO(texto), delimiter=delim)]
    filas = [f for f in filas if any(f)]
    if not filas:
        return []
    alias = {"codigo": "codigo", "cuenta": "codigo", "nombre": "nombre", "descripcion": "nombre", "tipo": "tipo",
             "superior": "superior", "cuenta superior": "superior", "agrupador": "agrupador", "agrupador sat": "agrupador",
             "codigo agrupador": "agrupador", "moneda": "moneda"}
    encabezado = [alias.get(_sin_acentos(h), _sin_acentos(h)) for h in filas[0]]
    return [dict(zip(encabezado, f), _fila=i) for i, f in enumerate(filas[1:], start=2)]


def _tipo_contpaqi(texto):
    t = _sin_acentos(texto)
    if t.upper() in TIPOS_CONTPAQI:
        return TIPOS_CONTPAQI[t.upper()]
    palabras = t.replace("-", " ").split()
    tipo = next((_PALABRAS_TIPO[p] for p in palabras if p in _PALABRAS_TIPO), None)
    nat = "deudora" if any(p.startswith("deudor") for p in palabras) else "acreedora" if any(p.startswith("acreedor") for p in palabras) else None
    if tipo and nat:
        return tipo, nat
    raise ErrorCatalogo("CAT-1", f"Tipo de cuenta «{texto}» no reconocido (por ejemplo «Activo Deudora» o la letra A–L de CONTPAQi).")


def _flujo_por_agrupador(agrupador, tipo):
    """Propuesta de clase de flujo para una cuenta importada; el contador la revisa."""
    n = int(str(agrupador)[:3])
    if n in (101, 102, 103):
        return "efectivo"
    if 151 <= n <= 170 or 174 <= n <= 199:
        return "inversion"
    if tipo == "capital" or 251 <= n <= 259:
        return "financiamiento"
    return "operacion"


def importar_contpaqi(nombre, contenido):
    """Importa el catálogo exportado de CONTPAQi: código, nombre, tipo, cuenta superior, agrupador (y moneda).

    El archivo se conserva como original. Cada fila con problema se aísla y se explica; las demás entran.
    Devuelve dict(creadas=[códigos], aisladas=[(fila, código, motivo)], original=FuenteArchivo).
    """
    _exigir("mantener_catalogo", "CAT-7", "La importación del catálogo la hace el contador.")
    from .originales import guardar_original
    original, _ = guardar_original(nombre, contenido, origen="catalogo_contpaqi")
    filas = _leer_tabla(nombre, contenido)
    if filas and not {"codigo", "nombre", "tipo", "agrupador"} <= set(filas[0]):
        raise ErrorCatalogo("CAT-2", "El archivo debe traer las columnas código, nombre, tipo, superior y agrupador.")
    _asegurar_rubros()

    preparadas, aisladas, vistos = [], [], set()
    for f in filas:
        externo = f.get("codigo", "")
        try:
            codigo = normalizar_codigo(externo)
            if codigo in vistos:
                raise ErrorCatalogo("CAT-2", f"El código {codigo} viene repetido en el archivo.")
            vistos.add(codigo)
            preparadas.append((nivel_de(codigo), codigo, f))
        except ErrorCatalogo as e:
            aisladas.append((f["_fila"], externo, e.mensaje))

    creadas = []
    for _, codigo, f in sorted(preparadas, key=lambda x: (x[0], x[1])):
        try:
            with transaction.atomic():
                reservar_cadena()
                tipo, naturaleza = _tipo_contpaqi(f.get("tipo", ""))
                agrupador = f.get("agrupador", "")
                if not AGRUPADOR.match(agrupador):
                    raise ErrorCatalogo("CAT-3", f"Agrupador del SAT inválido: «{agrupador}».")
                superior = f.get("superior", "")
                if superior and normalizar_codigo(superior) != padre_de(codigo):
                    raise ErrorCatalogo("CAT-2", f"La cuenta superior «{superior}» no corresponde a {codigo} según la máscara "
                                                 f"(debe ser {padre_de(codigo) or 'ninguna'}).")
                es_mayor = nivel_de(codigo) == 1
                crear_cuenta(codigo=codigo, nombre=f.get("nombre", ""), tipo=tipo, naturaleza=naturaleza, agrupador_sat=agrupador,
                             clase_flujo=_flujo_por_agrupador(agrupador, tipo) if es_mayor else None,
                             moneda=(f.get("moneda") or "").upper()[:3] or None, _plantilla=True)
                if f.get("codigo") != codigo:
                    EquivalenciaExterna.objects.get_or_create(sistema="CONTPAQi", codigo_externo=f["codigo"], defaults={"cuenta_id": codigo})
                creadas.append(codigo)
        except ErrorCatalogo as e:
            aisladas.append((f["_fila"], f.get("codigo", ""), e.mensaje))
        except Exception as e:  # una fila rota no detiene a las demás
            aisladas.append((f["_fila"], f.get("codigo", ""), f"No se pudo dar de alta: {str(e).splitlines()[0][:160]}"))
    # Sólo el último nivel es afectable: las cuentas importadas que recibieron subcuentas quedaron acumulativas.
    registrar("CATALOGO_IMPORTADO", {"archivo": original.nombre, "huella": original.huella, "creadas": len(creadas),
                                     "aisladas": [{"fila": a, "codigo": b, "motivo": c} for a, b, c in sorted(aisladas)]})
    return dict(creadas=creadas, aisladas=sorted(aisladas), original=original)


# ── Consulta ────────────────────────────────────────────────────────────────────────────────────────────
def buscar_cuentas(q="", solo_afectables=False, limite=30):
    """F3 · Busca por código (con o sin guiones) o por nombre."""
    q = (q or "").strip()
    qs = Cuenta.objects.filter(estado="activa")
    if solo_afectables:
        qs = qs.filter(afectable=True)
    if not q:
        return list(qs[:limite])
    digitos = re.sub(r"[\s.\-]", "", q)
    if digitos.isdigit():
        patron = digitos[:3] + ("-" + digitos[3:5] if len(digitos) > 3 else "") + ("-" + digitos[5:8] if len(digitos) > 5 else "")
        return list(qs.filter(codigo__startswith=patron)[:limite])
    n = _sin_acentos(q)
    return [c for c in qs if n in _sin_acentos(c.nombre)][:limite]
