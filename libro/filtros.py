"""F05.1 · Filtros visibles y guardables por rol (M09 · A49).

Un filtro guardado es una consulta con nombre para una pantalla y un rol. La empresa y el periodo NO se guardan:
salen de la ruta (regla 3). Lo que se guarda es sólo la cadena de filtros («tipo=egreso&tercero=SASB»), y al usarla
vuelve a pasar por la misma validación que una consulta tecleada.
"""
from urllib.parse import parse_qsl, urlencode

from django.utils import timezone

from despacho.bitacora import registrar, transaccion_empresa
from despacho.contexto import actual
from despacho.permisos import puede

from .catalogo import ErrorCatalogo
from .models import FiltroGuardado

PANTALLAS = {"polizas": ("tipo", "q", "tercero", "cuenta", "sucursal", "moneda", "desde", "hasta", "importe", "orden"),
             "auxiliar": ("cuenta", "desde", "al", "sucursal", "moneda")}
MAX_POR_ROL = 30


def canonica(pantalla, pares):
    """Cadena de consulta con sólo las claves de la pantalla, en orden fijo y sin vacíos."""
    validas = PANTALLAS[pantalla]
    d = {}
    for k, v in pares:
        v = " ".join(str(v or "").split())
        if k in validas and v and k not in d:
            d[k] = v[:80]
    return urlencode([(k, d[k]) for k in validas if k in d])


def de_texto(pantalla, consulta):
    return canonica(pantalla, parse_qsl(str(consulta or "").lstrip("?"), keep_blank_values=False))


def del_rol(pantalla):
    """Los filtros vigentes del rol con que la persona entra a esta empresa."""
    return list(FiltroGuardado.objects.filter(pantalla=pantalla, rol=actual().rol, retirado_en__isnull=True).order_by("nombre"))


@transaccion_empresa
def guardar(pantalla, nombre, consulta):
    """Guarda la consulta para el rol de quien la guarda. Repetir el mismo nombre con la misma consulta no duplica."""
    ctx = actual()
    if not puede(ctx.rol, "guardar_filtro"):
        registrar("PERMISO_DENEGADO", {"permiso": "guardar_filtro"})
        raise ErrorCatalogo("FIL-1", "Tu función consulta: los filtros los guarda el auxiliar, el contador o el fiscalista.")
    if pantalla not in PANTALLAS:
        raise ErrorCatalogo("FIL-2", "Esa pantalla no guarda filtros.")
    nombre = " ".join(str(nombre or "").split())[:60]
    consulta = de_texto(pantalla, consulta)
    if not nombre:
        raise ErrorCatalogo("FIL-2", "Ponle nombre al filtro.")
    if not consulta:
        raise ErrorCatalogo("FIL-2", "No hay filtros activos que guardar.")
    vigentes = FiltroGuardado.objects.select_for_update().filter(pantalla=pantalla, rol=ctx.rol, retirado_en__isnull=True)
    mismo = next((f for f in vigentes if f.nombre.lower() == nombre.lower()), None)
    if mismo is not None:
        if mismo.consulta == consulta:
            return mismo                                   # idempotente
        raise ErrorCatalogo("FIL-3", f"Ya hay un filtro «{mismo.nombre}» para tu función: retíralo o usa otro nombre.")
    if len(vigentes) >= MAX_POR_ROL:
        raise ErrorCatalogo("FIL-3", f"Hay {MAX_POR_ROL} filtros guardados para tu función: retira alguno.")
    f = FiltroGuardado.objects.create(pantalla=pantalla, rol=ctx.rol, nombre=nombre, consulta=consulta, creado_por=ctx.nombre_usuario)
    registrar("FILTRO_GUARDADO", {"filtro": f.id, "pantalla": pantalla, "nombre": nombre, "consulta": consulta})
    return f


@transaccion_empresa
def retirar(filtro_id):
    ctx = actual()
    if not puede(ctx.rol, "guardar_filtro"):
        registrar("PERMISO_DENEGADO", {"permiso": "guardar_filtro"})
        raise ErrorCatalogo("FIL-1", "Tu función consulta: los filtros los retira el auxiliar, el contador o el fiscalista.")
    f = FiltroGuardado.objects.select_for_update().filter(pk=filtro_id, rol=ctx.rol, retirado_en__isnull=True).first()
    if f is None:
        raise ErrorCatalogo("FIL-2", "El filtro no existe para tu función o ya estaba retirado.")
    FiltroGuardado.objects.filter(pk=f.pk).update(retirado_por=ctx.nombre_usuario, retirado_en=timezone.now())
    registrar("FILTRO_RETIRADO", {"filtro": f.id, "pantalla": f.pantalla, "nombre": f.nombre})
    return f
