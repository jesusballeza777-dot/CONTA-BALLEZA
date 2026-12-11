"""F01.2 · Terceros (M03): un expediente por RFC, con roles, alias y una subcuenta por rol.

    105-01-nnn  cliente        201-01-nnn  proveedor        205-02-nnn  socio
La subcuenta del tercero es la cuenta de control de sus documentos (RQ-19).
El RFC genérico (XAXX010101000 público en general, XEXX010101000 extranjero) nunca se fusiona:
cada alta es un expediente distinto, que se distingue por su identificador interno y su nombre.
"""
import re

from django.db.models import Q

from despacho.bitacora import registrar, transaccion_empresa
from despacho.contexto import actual
from despacho.esquemas import RFC_RE
from despacho.permisos import puede

from .catalogo import ErrorCatalogo, crear_cuenta
from .models import ControlTercero, Cuenta, Tercero, TerceroAlias, TerceroRol

RFC_GENERICOS = ("XAXX010101000", "XEXX010101000")
ROLES = ("cliente", "proveedor", "socio")
# Subcuentas que el sistema abre por tercero sin que sean un rol comercial: el anticipo de un cliente (206, RQ-28).
ROLES_INTERNOS = ("anticipo_cliente",)


class ErrorTercero(ValueError):
    def __init__(self, codigo, mensaje, tercero=None):
        self.codigo, self.mensaje, self.tercero = codigo, mensaje, tercero
        super().__init__(f"{codigo} · {mensaje}")


def es_generico(rfc):
    return rfc in RFC_GENERICOS


def _limpio(texto):
    return " ".join(str(texto or "").split())


def _exigir(permiso, mensaje):
    if not puede(actual().rol, permiso):
        raise ErrorTercero("TER-PERMISO", mensaje)


def _siguiente_subcuenta(padre):
    """Siguiente número libre bajo la cuenta de control: 105-01-000 → 105-01-004."""
    usados = [int(c[-3:]) for c in Cuenta.objects.filter(padre_id=padre.codigo).values_list("codigo", flat=True)]
    n = max(usados, default=0) + 1
    if n > 999:
        raise ErrorTercero("TER-SUBCUENTA", f"La cuenta {padre.codigo_corto} agotó sus 999 subcuentas.")
    return f"{padre.codigo[:6]}-{n:03d}"


@transaccion_empresa
def agregar_rol(tercero, rol, moneda="MXN"):
    """Da al tercero un rol y su subcuenta. El mismo RFC como cliente y proveedor tiene dos subcuentas."""
    _exigir("editar_terceros", "Tu función no permite dar de alta terceros.")
    if rol not in ROLES + ROLES_INTERNOS:
        raise ErrorTercero("TER-ROL", f"Rol «{rol}» no admitido: cliente, proveedor o socio.")
    existente = TerceroRol.objects.filter(tercero=tercero, rol=rol, moneda=moneda).first()
    if existente:
        return existente
    control = ControlTercero.objects.filter(rol=rol, moneda=moneda).first()
    if control is None:
        raise ErrorTercero("TER-SUBCUENTA", f"No hay cuenta de control para {rol} en {moneda}: el contador la define en el catálogo.")
    # Serializa dos altas simultáneas bajo la misma cuenta de control.
    padre = Cuenta.objects.select_for_update().get(codigo=control.cuenta_padre_id)
    codigo = _siguiente_subcuenta(padre)
    nombre = f"{control.prefijo} · {tercero.nombre}"
    if Cuenta.objects.filter(padre_id=padre.codigo, nombre__iexact=nombre).exists():
        nombre = f"{nombre} (#{tercero.id})"          # dos expedientes con el mismo nombre (p. ej. RFC genérico)
    try:
        crear_cuenta(codigo=codigo, nombre=nombre, moneda=moneda, afectable=True)
    except ErrorCatalogo as e:
        raise ErrorTercero("TER-SUBCUENTA", e.mensaje)
    tr = TerceroRol.objects.create(tercero=tercero, rol=rol, moneda=moneda, subcuenta_id=codigo)
    registrar("TERCERO_ROL", {"tercero": tercero.id, "rfc": tercero.rfc, "rol": rol, "moneda": moneda, "subcuenta": codigo})
    return tr


def subcuenta_propuesta(rol, moneda="MXN"):
    """La subcuenta que recibiría el siguiente tercero con ese rol (se muestra antes de confirmar). None si no hay control."""
    control = ControlTercero.objects.filter(rol=rol, moneda=moneda).first()
    if control is None:
        return None
    try:
        return _siguiente_subcuenta(Cuenta.objects.get(codigo=control.cuenta_padre_id))
    except ErrorTercero:
        return None


@transaccion_empresa
def confirmar_tercero(tercero, rol, moneda="MXN"):
    """Un clic del auxiliar: el tercero propuesto desde un CFDI queda activo con su rol y su subcuenta (M03)."""
    tr = agregar_rol(tercero, rol, moneda)
    if tercero.estado == "propuesto":
        cambiar_estado_tercero(tercero, "activo")
    return tr


@transaccion_empresa
def alta_tercero(*, rfc, nombre, roles=("cliente",), alias=(), residencia="MEX", id_fiscal=None, estado="activo"):
    """Alta de un tercero con sus roles y subcuentas. Un RFC no genérico que ya existe no se duplica."""
    ctx = actual()
    _exigir("editar_terceros", "Tu función no permite dar de alta terceros.")
    rfc = re.sub(r"[\s\-]", "", str(rfc or "")).upper()
    nombre = _limpio(nombre)
    if not RFC_RE.match(rfc):
        raise ErrorTercero("TER-RFC", f"RFC con formato inválido: «{rfc}». Un extranjero sin RFC usa XEXX010101000 y su identificación fiscal.")
    if not nombre:
        raise ErrorTercero("TER-NOMBRE", "El nombre o razón social es obligatorio.")
    if estado not in ("propuesto", "activo"):
        raise ErrorTercero("TER-ESTADO", "Un tercero nace «propuesto» o «activo».")
    if not es_generico(rfc):
        existente = Tercero.objects.filter(rfc=rfc).first()
        if existente:
            raise ErrorTercero("TER-DUPLICADO", f"El RFC {rfc} ya tiene expediente: {existente.nombre}. Agrégale el rol o el alias; "
                                                f"no se crea otro.", tercero=existente)
    t = Tercero.objects.create(rfc=rfc, nombre=nombre, residencia=(residencia or "MEX").upper()[:3], id_fiscal=_limpio(id_fiscal) or None,
                               estado=estado, creado_por=ctx.nombre_usuario)
    registrar("TERCERO_ALTA", {"tercero": t.id, "rfc": rfc, "nombre": nombre, "roles": list(roles), "generico": es_generico(rfc)})
    for rol in roles:
        agregar_rol(t, rol)
    for a in alias:
        agregar_alias(t, a)
    return t


@transaccion_empresa
def agregar_alias(tercero, alias, tipo="alias"):
    """Alias o referencia externa (número de cliente del agente de cobranza). Un alias pertenece a un solo expediente."""
    ctx = actual()
    _exigir("editar_terceros", "Tu función no permite editar terceros.")
    alias = _limpio(alias)
    if not alias:
        raise ErrorTercero("TER-ALIAS", "El alias no puede ir vacío.")
    otro = TerceroAlias.objects.filter(alias__iexact=alias).select_related("tercero").first()
    if otro:
        if otro.tercero_id == tercero.id:
            return otro
        raise ErrorTercero("TER-ALIAS", f"El alias «{alias}» ya pertenece a {otro.tercero.nombre} ({otro.tercero.rfc}).", tercero=otro.tercero)
    a = TerceroAlias.objects.create(tercero=tercero, alias=alias, tipo=tipo, creado_por=ctx.nombre_usuario)
    registrar("TERCERO_ALIAS", {"tercero": tercero.id, "alias": alias, "tipo": tipo})
    return a


@transaccion_empresa
def renombrar_tercero(tercero, nombre):
    """Cambio de razón social con el mismo RFC: el nombre anterior queda en el historial como alias."""
    ctx = actual()
    _exigir("corregir_terceros", "La corrección de un expediente la hace el contador.")
    nombre = _limpio(nombre)
    if not nombre:
        raise ErrorTercero("TER-NOMBRE", "El nombre o razón social es obligatorio.")
    anterior = tercero.nombre
    if nombre == anterior:
        return tercero
    if not TerceroAlias.objects.filter(alias__iexact=anterior).exists():
        TerceroAlias.objects.create(tercero=tercero, alias=anterior, tipo="razon_social_anterior", creado_por=ctx.nombre_usuario)
    Tercero.objects.filter(pk=tercero.pk).update(nombre=nombre)
    registrar("TERCERO_RENOMBRADO", {"tercero": tercero.id, "antes": anterior, "despues": nombre})
    tercero.refresh_from_db()
    return tercero


@transaccion_empresa
def cambiar_estado_tercero(tercero, estado):
    """Propuesto → Activo (lo confirma el auxiliar) → Inactivo (lo decide el contador)."""
    if estado == "activo" and tercero.estado == "propuesto":
        _exigir("editar_terceros", "Tu función no permite confirmar terceros.")
    else:
        _exigir("corregir_terceros", "Inactivar o reactivar un tercero lo decide el contador.")
    if estado not in ("activo", "inactivo"):
        raise ErrorTercero("TER-ESTADO", "Estado no admitido.")
    Tercero.objects.filter(pk=tercero.pk).update(estado=estado)
    registrar("TERCERO_ESTADO", {"tercero": tercero.id, "antes": tercero.estado, "despues": estado})
    tercero.refresh_from_db()
    return tercero


def buscar_terceros(q="", rol=None, limite=100):
    """Por RFC, nombre o alias: el mismo expediente responde a cualquiera de sus nombres."""
    q = _limpio(q)
    qs = Tercero.objects.all()
    if rol in ROLES:
        qs = qs.filter(roles__rol=rol)
    if q:
        qs = qs.filter(Q(rfc__istartswith=q.replace(" ", "")) | Q(nombre__icontains=q) | Q(alias__alias__icontains=q))
    return list(qs.distinct()[:limite])


def tercero_de_subcuenta(codigo):
    tr = TerceroRol.objects.filter(subcuenta_id=codigo).select_related("tercero").first()
    return tr.tercero if tr else None
