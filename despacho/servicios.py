"""F00.6 · Alta de empresa, asignaciones y perfil con vigencias (M01, M16)."""
from datetime import date

from django.db import transaction
from django.utils import timezone

from .bitacora import registrar, registrar_despacho
from .contexto import contexto_empresa
from .esquemas import crear_estructura, nombre_esquema, validar_rfc
from .models import Asignacion, Empresa

REGIMENES = [
    ("601", "601 · General de Ley Personas Morales"),
    ("626", "626 · Régimen Simplificado de Confianza (RESICO)"),
    ("612", "612 · Personas Físicas con Actividades Empresariales y Profesionales"),
    ("603", "603 · Personas Morales con Fines no Lucrativos"),
]


class ErrorAlta(ValueError):
    pass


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
