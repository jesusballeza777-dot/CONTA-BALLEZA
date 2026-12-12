"""F00.6 · Alta de empresa, asignaciones y perfil con vigencias (M01, M16). F11 · Acceso del dueño a su portal."""
import re
from datetime import date

from django.contrib.auth import get_user_model
from django.db import transaction
from django.utils import timezone

from .bitacora import registrar, registrar_despacho
from .contexto import contexto_empresa
from .esquemas import crear_estructura, nombre_esquema, validar_rfc
from .models import Asignacion, Empresa, PerfilUsuario

REGIMENES = [
    ("601", "601 · General de Ley Personas Morales"),
    ("626", "626 · Régimen Simplificado de Confianza (RESICO)"),
    ("612", "612 · Personas Físicas con Actividades Empresariales y Profesionales"),
    ("603", "603 · Personas Morales con Fines no Lucrativos"),
]


class ErrorAlta(ValueError):
    pass


class ErrorAcceso(ValueError):
    def __init__(self, codigo, mensaje):
        super().__init__(f"{codigo} · {mensaje}")
        self.codigo, self.mensaje = codigo, mensaje


def _meses(desde, hasta_anio):
    a, m = desde.year, desde.month
    while a <= hasta_anio:
        yield f"{a:04d}-{m:02d}"
        m += 1
        if m == 13:
            a, m = a + 1, 1


@transaction.atomic
def crear_empresa(*, rfc, razon_social, regimen, vigente_desde, creada_por, moneda="MXN",
                  sucursales=(("MTZ", "Matriz"),), contador=None, auxiliares=(), fiscalista=None):
    """El socio crea la empresa. Queda «por confirmar» hasta que el contador confirma el perfil."""
    try:
        rfc = validar_rfc(rfc)
    except ValueError as e:
        raise ErrorAlta(str(e))
    if Empresa.objects.filter(rfc=rfc).exists():
        raise ErrorAlta(f"El RFC {rfc} ya existe en el despacho: usa «actualizar constancia», no otra empresa.")
    if Empresa.objects.filter(esquema=nombre_esquema(rfc)).exists():
        raise ErrorAlta(f"El RFC {rfc} choca con el esquema de otra empresa del despacho: avisa al administrador antes de darla de alta.")
    if not razon_social.strip():
        raise ErrorAlta("La razón social es obligatoria.")
    if moneda != "MXN":
        raise ErrorAlta("Por ahora la moneda de registro es MXN: el libro en otra moneda no está construido.")

    empresa = Empresa.objects.create(rfc=rfc, razon_social=razon_social.strip(), esquema=nombre_esquema(rfc),
                                     estado="por_confirmar", moneda_registro=moneda, creada_por=creada_por.username)
    crear_estructura(empresa)

    from libro.models import PerfilVigencia, Periodo, Sucursal
    with contexto_empresa(empresa, creada_por, "socio"):
        for codigo, nombre in sucursales:
            Sucursal.objects.create(codigo=codigo.strip().upper(), nombre=nombre.strip(), vigente_desde=vigente_desde)
        if len(sucursales) > 1:
            # M35 · Con dos sucursales o más la empresa nace llevando la dimensión; con una sola no aparece la columna.
            from libro.sucursales import _activar
            _activar(vigente_desde, creada_por.username)
        PerfilVigencia.objects.create(regimen=regimen, moneda_registro=moneda, vigente_desde=vigente_desde,
                                      estado_fiscal="preliminar", motivo="Alta de la empresa", creado_por=creada_por.username)
        hasta = max(timezone.localdate().year + 1, vigente_desde.year)
        Periodo.objects.bulk_create([Periodo(anio_mes=p) for p in _meses(vigente_desde.replace(day=1), hasta)])
        registrar("EMPRESA_CREADA", {"rfc": rfc, "razon_social": empresa.razon_social, "regimen": regimen,
                                     "vigente_desde": vigente_desde.isoformat(), "moneda": moneda})

    asignar(creada_por, empresa, "socio", por=creada_por)
    if contador:
        asignar(contador, empresa, "contador", por=creada_por)
    for aux in auxiliares:
        asignar(aux, empresa, "auxiliar", por=creada_por)
    if fiscalista:
        asignar(fiscalista, empresa, "fiscalista", por=creada_por)
    registrar_despacho("EMPRESA_CREADA", {"rfc": rfc, "estado": empresa.estado}, usuario=creada_por.username, rol="socio")
    return empresa


def asignar(usuario, empresa, rol, por, desde=None, hasta=None):
    a = Asignacion.objects.create(usuario=usuario, empresa=empresa, rol=rol, vigente_desde=desde or timezone.localdate(),
                                  vigente_hasta=hasta, asignada_por=getattr(por, "username", str(por)))
    registrar_despacho("ASIGNACION", {"rfc": empresa.rfc, "usuario": usuario.username, "rol": rol,
                                      "desde": a.vigente_desde.isoformat(), "hasta": hasta.isoformat() if hasta else None},
                       usuario=a.asignada_por)
    return a


def revocar(usuario, empresa, por):
    n = Asignacion.objects.filter(usuario=usuario, empresa=empresa, revocada_en__isnull=True).update(revocada_en=timezone.now())
    registrar_despacho("ASIGNACION_REVOCADA", {"rfc": empresa.rfc, "usuario": usuario.username, "asignaciones": n},
                       usuario=getattr(por, "username", str(por)))
    return n


@transaction.atomic
def confirmar_perfil(empresa, contador):
    """M01 · El contador confirma el perfil y la empresa queda activa. El perfil fiscal 2027 sigue preliminar (RQ-36)."""
    from .permisos import rol_vigente
    if rol_vigente(contador, empresa) != "contador":
        raise PermissionError("Sólo el contador asignado confirma el perfil.")
    if empresa.estado != "por_confirmar":
        raise ErrorAlta(f"La empresa está «{empresa.get_estado_display()}»; no hay perfil por confirmar.")
    from libro.models import PerfilVigencia
    with contexto_empresa(empresa, contador, "contador"):
        PerfilVigencia.objects.filter(confirmado_por__isnull=True).update(confirmado_por=contador.username,
                                                                         confirmado_en=timezone.now())
        registrar("PERFIL_CONFIRMADO", {"rfc": empresa.rfc})
    Empresa.objects.filter(pk=empresa.pk).update(estado="activa")
    empresa.refresh_from_db()
    registrar_despacho("EMPRESA_ACTIVADA", {"rfc": empresa.rfc}, usuario=contador.username, rol="contador")
    return empresa


def nueva_vigencia_perfil(regimen, desde: date, motivo, usuario, moneda="MXN"):
    """Cambio de régimen o perfil: cierra la vigencia abierta y abre otra. Debe llamarse dentro del contexto."""
    from libro.models import PerfilVigencia
    with transaction.atomic():
        PerfilVigencia.objects.filter(vigente_hasta__isnull=True, vigente_desde__lt=desde).update(vigente_hasta=desde)
        p = PerfilVigencia.objects.create(regimen=regimen, moneda_registro=moneda, vigente_desde=desde,
                                          estado_fiscal="preliminar", motivo=motivo, creado_por=usuario.username)
        registrar("PERFIL_NUEVA_VIGENCIA", {"regimen": regimen, "desde": desde.isoformat(), "motivo": motivo})
    return p


def perfil_en(fecha):
    from libro.models import PerfilVigencia
    from django.db.models import Q
    return (PerfilVigencia.objects.filter(vigente_desde__lte=fecha)
            .filter(Q(vigente_hasta__isnull=True) | Q(vigente_hasta__gt=fecha)).first())


# ══════════════════════════════════════════════════════════════════════════════ F11 · Acceso del dueño (§10.5 · B-28)
CLAVE_MINIMA = 10


def _es_socio(usuario):
    return getattr(getattr(usuario, "perfil", None), "es_socio", False)


def accesos_dueno(empresa):
    """Las personas que hoy entran al portal del dueño de esta empresa."""
    hoy = timezone.localdate()
    return [a for a in Asignacion.objects.filter(empresa=empresa, rol="dueno").select_related("usuario").order_by("id") if a.vigente(hoy)]


@transaction.atomic
def dar_acceso_dueno(empresa, nombre_usuario, clave, por):
    """El socio le da a una persona externa acceso al portal del dueño de UNA empresa: sólo verá los paquetes que el despacho
    publique ahí. Si la persona no tiene usuario se crea con la contraseña inicial que el socio le entrega en persona.
    Devuelve (asignación, creado). Repetirlo no duplica. Nunca convierte en dueño a alguien que trabaja en el despacho."""
    if not _es_socio(por):
        registrar_despacho("PERMISO_DENEGADO", {"permiso": "acceso_dueno", "rfc": empresa.rfc}, usuario=getattr(por, "username", str(por)))
        raise ErrorAcceso("ACC-PERMISO", "El acceso del dueño lo da el socio.")
    nombre = str(nombre_usuario or "").strip().lower()
    if not re.fullmatch(r"[a-z][a-z0-9_.\-]{2,29}", nombre):
        raise ErrorAcceso("ACC-1", "El usuario lleva de 3 a 30 letras minúsculas, números, punto, guion o guion bajo, y empieza con letra.")
    U = get_user_model()
    u = U.objects.filter(username=nombre).first()
    creado = False
    if u is None:
        clave = str(clave or "")
        if len(clave) < CLAVE_MINIMA or clave.isdigit() or nombre in clave.lower():
            raise ErrorAcceso("ACC-2", f"La contraseña inicial lleva al menos {CLAVE_MINIMA} caracteres, no sólo números y sin el nombre del usuario.")
        u = U.objects.create_user(nombre, password=clave)
        PerfilUsuario.objects.create(usuario=u, es_socio=False)
        creado = True
        registrar_despacho("USUARIO_CREADO", {"usuario": nombre, "clase": "dueño", "rfc": empresa.rfc}, usuario=por.username, rol="socio")
    else:
        hoy = timezone.localdate()
        suyas = [a for a in Asignacion.objects.filter(usuario=u) if a.vigente(hoy)]
        if _es_socio(u) or u.is_staff or u.is_superuser or any(a.rol != "dueno" for a in suyas):
            raise ErrorAcceso("ACC-3", f"«{nombre}» trabaja en el despacho: el acceso del dueño es para una persona externa, con su propio usuario.")
        if not u.is_active:
            raise ErrorAcceso("ACC-4", f"El usuario «{nombre}» está desactivado.")
        ya = next((a for a in suyas if a.empresa_id == empresa.id), None)
        if ya is not None:
            return ya, False
    return asignar(u, empresa, "dueno", por), creado


@transaction.atomic
def quitar_acceso_dueno(empresa, nombre_usuario, por):
    """El socio retira el acceso: la asignación queda revocada (no se borra) y la persona deja de ver el portal de esa empresa."""
    if not _es_socio(por):
        registrar_despacho("PERMISO_DENEGADO", {"permiso": "acceso_dueno", "rfc": empresa.rfc}, usuario=getattr(por, "username", str(por)))
        raise ErrorAcceso("ACC-PERMISO", "El acceso del dueño lo retira el socio.")
    a = next((x for x in accesos_dueno(empresa) if x.usuario.username == str(nombre_usuario or "").strip().lower()), None)
    if a is None:
        raise ErrorAcceso("ACC-5", "Esa persona no tiene acceso de dueño vigente en esta empresa.")
    Asignacion.objects.filter(pk=a.pk).update(revocada_en=timezone.now())
    registrar_despacho("ASIGNACION_REVOCADA", {"rfc": empresa.rfc, "usuario": a.usuario.username, "rol": "dueno", "asignaciones": 1},
                       usuario=por.username, rol="socio")
    return a
