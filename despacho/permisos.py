"""F00.2 · Roles y permisos por RFC con vigencia (M16). La matriz vive sólo aquí."""
from functools import wraps

from django.shortcuts import render
from django.utils import timezone

from .models import Asignacion

TODOS = {"auxiliar", "contador", "fiscalista", "socio"}

PERMISOS = {
    "ver": TODOS,
    "buscar": TODOS,
    "exportar": TODOS,
    "subir_original": {"auxiliar", "contador"},
    "ver_bitacora": {"contador"},
    "confirmar_perfil": {"contador"},
    # F01 · M02 catálogo: lo mantiene el contador; el auxiliar abre subcuentas que no sean de resultados.
    "crear_cuenta": {"auxiliar", "contador"},
    "crear_cuenta_resultados": {"contador"},
    "mantener_catalogo": {"contador"},        # plantilla, importación, renombrar, inactivar, rubros
    "aprobar_mapa": {"contador"},
    # F01 · M03 terceros: el auxiliar confirma; el contador corrige.
    "editar_terceros": {"auxiliar", "contador"},
    "corregir_terceros": {"contador"},
    # F01 · M05 diario: cada póliza la valida una persona; los tipos reservados y la contrapartida, el contador.
    "contabilizar": {"auxiliar", "contador"},
    "contabilizar_reservada": {"contador"},
    "controlar_periodo": {"contador"},
    # F02 · el rango de una carga de metadatos lo declara una persona; si se equivocó, la anula el contador.
    "anular_metadatos": {"contador"},
    # F03 · M20: el auxiliar corrige y propone la regla; el contador la aprueba (V-24). Aclaración: pregunta uno, responde otro.
    "corregir_clasificacion": {"auxiliar", "contador"},
    "aprobar_regla": {"contador"},
    "pedir_aclaracion": {"auxiliar", "contador"},
    "responder_aclaracion": {"contador"},
    # F03A · cartera: consultar el estado de cuenta lo permite «ver»; marcar una disputa y comparar con la relación externa, no.
    "marcar_cartera": {"auxiliar", "contador"},
    "comparar_cartera": {"auxiliar", "contador"},
    "definir_parametro": {"contador"},        # plazos con fuente y vigencia (regla 9)
    # F04 · bancos: el auxiliar importa el estado e identifica; el contador aprueba lo que cambia lo publicado o cierra un tema.
    "importar_banco": {"auxiliar", "contador"},
    "identificar_banco": {"auxiliar", "contador"},
    "aprobar_rectificacion": {"contador"},     # R01 · DEC-31
    "aprobar_por_identificar": {"contador"},   # depósito sin identificar a 205-99
    "revisar_conciliacion": {"contador"},
    "mantener_bancos": {"contador"},           # cuentas bancarias, mapeos, fondos de caja y préstamos
    "operar_caja": {"auxiliar", "contador"},   # vales y arqueo
    # F04FX · dólares: el tipo contable lo registra el contador; el fiscal (art. 20 CFF), el fiscalista o el contador.
    "definir_tipo_cambio": {"contador"},
    "definir_tipo_fiscal": {"contador", "fiscalista"},
    "habilitar_moneda": {"contador"},
    # F05 · consultas y sucursales (M09, M35)
    "guardar_filtro": {"auxiliar", "contador", "fiscalista"},
    "mantener_sucursales": {"contador"},       # activar la dimensión, altas, lugar de expedición
    "proponer_reparto": {"auxiliar", "contador"},
    "aprobar_reparto": {"contador"},
    "asignar_sucursal": {"auxiliar", "contador"},
    "nombrar_responsable": {"contador"},
    # F06 · M10: todos consultan los estados; aprobar y emitir es del contador.
    "emitir_estados": {"contador"},
    # F06A · M26: todos consultan; la ficha (vida útil, tasa fiscal), la cuota y la baja son del contador.
    "mantener_activos": {"contador"},
    "validar_depreciacion": {"contador"},
    # F07 · M13 cierre: el contador documenta y libera. M31 reapertura: la solicita quien trabaja el periodo, la autoriza el
    # contador y, con efecto externo, la cofirma el socio (DEC-40). M19 hallazgos y M15 expediente.
    "documentar_cierre": {"contador"},
    "solicitar_reapertura": {"auxiliar", "contador"},
    "autorizar_reapertura": {"contador"},
    "cofirmar_reapertura": {"socio"},
    "registrar_efecto_externo": {"contador", "fiscalista"},
    "generar_informe": {"contador"},
    "gestionar_hallazgo": {"contador"},        # confirmar, descartar, verificar
    "resolver_hallazgo": {"auxiliar", "contador"},
    "aprobar_paquete": {"contador"},           # preparar, aprobar y sustituir el paquete del dueño
    "entregar_paquete": {"auxiliar", "contador"},
    # F08 · M30 agentes de IA: correr el análisis, decidir una observación, evaluar, activar y suspender es del contador.
    # Preguntar en español (AG-07) lo hace quien consulta. El interruptor global es del socio (despacho/ia.py).
    "ver_agentes": TODOS,
    "correr_agentes": {"contador"},
    "decidir_observacion": {"contador"},
    "administrar_agentes": {"contador"},
    "preguntar_ia": TODOS,
    # F09 · M14 papeles fiscales: todos los consultan; el parámetro lo propone el contador o el fiscalista y lo firma el
    # fiscalista; revisar, devolver y resolver un faltante es del fiscalista; el acuse lo registra quien presentó o el contador.
    "proponer_parametro_fiscal": {"contador", "fiscalista"},
    "firmar_parametro_fiscal": {"fiscalista"},
    "revisar_papel": {"fiscalista"},
    "resolver_faltante": {"fiscalista"},
    "registrar_acuse": {"contador", "fiscalista"},
    # F10 · DIOT y contabilidad electrónica: se generan archivos; nadie presenta desde la aplicación.
    "generar_envio": {"contador", "fiscalista"},
    "clasificar_tercero_diot": {"contador", "fiscalista"},
    "descargar_envio": {"contador", "fiscalista", "socio"},
    # F11 · M12 reportes: todos los del despacho consultan y exportan; la plantilla la diseña el auxiliar o el contador y la
    # publica el contador (A23). El dueño (rol aparte, fuera de TODOS) sólo ve los paquetes publicados de su empresa.
    "disenar_reporte": {"auxiliar", "contador"},
    "publicar_reporte": {"contador"},
    "ver_paquete_publicado": {"dueno", "contador", "socio"},
    "acusar_recibo": {"dueno"},
    # F12 · M17 paralelo: el auxiliar carga lo exportado de CONTPAQi y clasifica; el contador firma la apertura y cada mes,
    # y propone la transición; la decide el socio (§17.2). M33 nómina externa: sólo totales y acceso restringido (V-16).
    "cargar_migracion": {"auxiliar", "contador"},
    "firmar_apertura": {"contador"},
    "clasificar_diferencia": {"auxiliar", "contador"},
    "firmar_paralelo": {"contador"},
    "proponer_transicion": {"contador"},
    "decidir_transicion": {"socio"},
    "ver_nomina": {"contador", "socio"},
    "registrar_nomina": {"contador"},
    # F13 · buzón de insumos: lo usan el auxiliar y el contador (subir, elegir el tipo, completar el dato que falta, aceptar
    # o corregir una lectura); remitentes y responsable los mantiene el contador. Los mapeos de archivos los aprueba el
    # contador. Un borrador lo redacta y lo envía una persona; ninguna tarea ni agente envía.
    "usar_buzon": {"auxiliar", "contador"},
    "mantener_buzon": {"contador"},
    "aprobar_mapeo": {"contador"},
    "redactar_borrador": {"auxiliar", "contador"},
    # F14 · seguimiento de REP: lo actualizan y piden el auxiliar o el contador; lo cierra el fiscalista (o el REP recibido).
    # La muestra semanal de lo validado (V-18) la revisa el contador.
    "seguir_rep": {"auxiliar", "contador"},
    "cerrar_seguimiento_rep": {"fiscalista"},
    "revisar_muestra": {"contador"},
}

# Quién puede entrar según el estado de la empresa.
ENTRADA = {
    "activa": TODOS | {"dueno"},
    "por_confirmar": {"contador", "socio"},
    "borrador": {"socio"},
    "suspendida": {"socio"},
}


def rol_vigente(usuario, empresa, fecha=None):
    """Rol vigente del usuario en la empresa, o None. Si hubiera varios, gana el de mayor alcance."""
    if not getattr(usuario, "is_authenticated", False) or empresa is None:
        return None
    fecha = fecha or timezone.localdate()
    roles = [a.rol for a in Asignacion.objects.filter(usuario=usuario, empresa=empresa) if a.vigente(fecha)]
    for r in ("contador", "socio", "fiscalista", "auxiliar", "dueno"):
        if r in roles:
            return r
    return None


def rol_vigente_id(usuario_id, empresa, fecha=None):
    """Como `rol_vigente`, pero con el id del usuario: sirve dentro de una empresa, cuyo rol no lee auth_user."""
    if usuario_id is None or empresa is None:
        return None
    fecha = fecha or timezone.localdate()
    roles = [a.rol for a in Asignacion.objects.filter(usuario_id=usuario_id, empresa=empresa) if a.vigente(fecha)]
    for r in ("contador", "socio", "fiscalista", "auxiliar", "dueno"):
        if r in roles:
            return r
    return None


def puede(rol, permiso):
    return rol in PERMISOS.get(permiso, set())


def entrada_permitida(empresa, rol):
    return rol in ENTRADA.get(empresa.estado, set())


def requiere(permiso):
    """Decorador para vistas de empresa: exige el permiso al rol del contexto; si no, 403 y bitácora."""
    def deco(vista):
        @wraps(vista)
        def envoltura(request, *args, **kwargs):
            ctx = getattr(request, "contexto", None)
            if ctx is None or not puede(ctx.rol, permiso):
                from .bitacora import registrar
                if ctx is not None:
                    registrar("PERMISO_DENEGADO", {"permiso": permiso, "ruta": request.path})
                return render(request, "despacho/sin_permiso.html", {"permiso": permiso}, status=403)
            return vista(request, *args, **kwargs)
        return envoltura
    return deco
