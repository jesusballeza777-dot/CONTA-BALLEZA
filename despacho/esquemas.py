"""F00.1 · Esquema y rol de base de datos por empresa (DEC-19) y migraciones por empresa (V-32)."""
import re
from pathlib import Path

from django.conf import settings
from django.db import connection, transaction
from django.utils import timezone

from .models import Empresa, MigracionEmpresa

RFC_RE = re.compile(r"^[A-ZÑ&]{3,4}[0-9]{6}[A-Z0-9]{3}\Z")
_IDENT = re.compile(r"^[a-z_][a-z0-9_]{0,62}\Z")
# RFC sintéticos de las demostraciones y pruebas (CLAUDE.md). Una base con cualquier otra empresa no se reinicia.
RFC_DE_PRUEBA = frozenset({"SNO2001019X1", "MIC180522AB3", "RCN1905153K7", "TEC2103087Q2"})
# Lo único del esquema común que se lee con el rol de una empresa: su propia asignación y estado, y el calendario.
TABLAS_COMUNES_LEGIBLES = ("despacho_empresa", "despacho_asignacion", "despacho_perfilusuario", "despacho_diainhabil",
                           "despacho_migracionempresa", "despacho_interruptoria", "despacho_pruebarestauracion",
                           "despacho_capacidad")

# Privilegios del rol web de cada empresa por tabla. Sin DELETE en ninguna; lo que no aparece es sólo lectura.
# Originales y bitácora: sólo se agregan. El diario y sus efectos (póliza, líneas, eventos, aplicaciones,
# cartera, folios, saldos) son de sólo lectura: los escribe únicamente el rol del servicio contable (F01).
# El estado del periodo tampoco lo cambia el rol web: lo bloquea y lo cierra el servicio (RQ-40).
PRIVILEGIOS = {
    "moneda": "SELECT",
    "sucursal": "SELECT, INSERT, UPDATE",
    "periodo": "SELECT, INSERT",
    "perfil_vigencia": "SELECT, INSERT, UPDATE",
    "fuente_archivo": "SELECT, INSERT",
    "bitacora": "SELECT, INSERT",
    # M02 · catálogo y mapa de rubros
    "rubro": "SELECT, INSERT",
    "cuenta": "SELECT, INSERT, UPDATE",
    "equivalencia_externa": "SELECT, INSERT",
    "mapa_version": "SELECT, INSERT, UPDATE",
    "mapa_rubro": "SELECT, INSERT, UPDATE",
    # M03 · terceros
    "tercero": "SELECT, INSERT, UPDATE",
    "tercero_rol": "SELECT, INSERT",
    "tercero_alias": "SELECT, INSERT",
    "control_tercero": "SELECT, INSERT, UPDATE",
    # Capa de propuesta: el layout lo preparan importadores y personas (F04).
    "layout_version": "SELECT, INSERT, UPDATE",
    "layout_aplicacion": "SELECT, INSERT",
    # F01V · M04 documentos y M06 propuestas: los prepara la ingesta; ninguno mueve saldos.
    "cuenta_funcion": "SELECT, INSERT, UPDATE",
    "documento_fiscal": "SELECT, INSERT, UPDATE",
    "ingesta_rechazo": "SELECT, INSERT",
    "propuesta": "SELECT, INSERT, UPDATE",
    # F02 · lotes, metadatos, relaciones, hallazgos y cobertura: los prepara la ingesta; ninguno mueve saldos.
    "ingesta_lote": "SELECT, INSERT, UPDATE",
    "ingesta_lote_item": "SELECT, INSERT",
    "documento_recarga": "SELECT, INSERT",
    "metadato_carga": "SELECT, INSERT, UPDATE",        # UPDATE sólo anula (lo vigila su disparador)
    "cfdi_metadato": "SELECT, INSERT, UPDATE",
    "documento_relacion": "SELECT, INSERT, UPDATE",
    "hallazgo": "SELECT, INSERT, UPDATE",
    "cobertura_dia": "SELECT, INSERT, UPDATE",
    # F03 · reglas, clasificación, correcciones, aclaraciones y medición: nada de esto es el diario.
    "regla_clasificacion": "SELECT, INSERT, UPDATE",   # UPDATE sólo cambia de estado (lo vigila su disparador)
    "clasificacion_linea": "SELECT, INSERT",
    "correccion_clasificacion": "SELECT, INSERT",
    "politica_agrupacion": "SELECT, INSERT, UPDATE",
    "aclaracion": "SELECT, INSERT, UPDATE",            # UPDATE sólo responde una vez
    "lote_preparacion": "SELECT, INSERT",
    "revision_tiempo": "SELECT, INSERT",
    # F03A · cartera: parámetros con vigencia, marcas del eje comercial y comparaciones externas. El saldo no se toca aquí.
    "parametro": "SELECT, INSERT, UPDATE",
    "cartera_marca": "SELECT, INSERT, UPDATE",         # UPDATE sólo retira la marca (lo vigila su disparador)
    "comparacion_externa": "SELECT, INSERT",
    # F04 · bancos: cortes y movimientos (originales, no se editan), layout, aclaraciones, tránsito, conciliación, caja y préstamos.
    # Nada de esto es el diario. La rectificación de una aplicación la pide el layout nuevo y la resuelve el servicio contable.
    "cuenta_bancaria": "SELECT, INSERT, UPDATE",
    "mapeo_bancario": "SELECT, INSERT",
    "corte_bancario": "SELECT, INSERT",
    "movimiento_bancario": "SELECT, INSERT",
    "corte_movimiento": "SELECT, INSERT",
    "partida_transito": "SELECT, INSERT, UPDATE",      # UPDATE sólo la liga a su renglón del banco (lo vigila su disparador)
    "aclaracion_bancaria": "SELECT, INSERT, UPDATE",   # UPDATE sólo responde una vez
    "rectificacion": "SELECT, INSERT",
    "conciliacion": "SELECT, INSERT",
    "fondo_caja": "SELECT, INSERT",
    "vale_caja": "SELECT, INSERT, UPDATE",             # UPDATE sólo avanza el estado (lo vigila su disparador)
    "arqueo_caja": "SELECT, INSERT",
    "prestamo": "SELECT, INSERT",
    "prestamo_pago": "SELECT, INSERT",
    # F04FX · tipos de cambio con fuente, fechas y finalidad. La valuación la escribe sólo el servicio contable.
    "tipo_cambio": "SELECT, INSERT, UPDATE",           # UPDATE sólo sustituye (lo vigila su disparador)
    # F05 · filtros guardados, dimensión sucursal, reglas de reparto, «Por asignar» y medición del recorrido. Nada es el diario.
    "filtro_guardado": "SELECT, INSERT, UPDATE",       # UPDATE sólo retira
    "dimension": "SELECT, UPDATE",                     # UPDATE sólo activa, una vez
    "documento_sucursal": "SELECT, INSERT",
    "regla_reparto": "SELECT, INSERT, UPDATE",         # UPDATE sólo decide y cierra vigencia
    "regla_reparto_parte": "SELECT, INSERT",
    "asignacion_dimension": "SELECT, INSERT, UPDATE",  # UPDATE sólo anula
    "asignacion_dimension_parte": "SELECT, INSERT",
    "responsable_dimension": "SELECT, INSERT",
    "medicion_recorrido": "SELECT, INSERT, UPDATE",    # UPDATE sólo mientras está en curso
    # F06 · emisión congelada de estados financieros
    "emision_estado": "SELECT, INSERT, UPDATE",        # UPDATE sólo marca «sustituido»
    # F06A · activos fijos. La cuota y la baja las escribe sólo el servicio contable, con su póliza.
    "activo": "SELECT, INSERT, UPDATE",                # UPDATE sólo anula (lo vigila su disparador)
    "activo_mejora": "SELECT, INSERT",
    "depreciacion": "SELECT",
    "activo_baja": "SELECT",
    "declaracion_activos": "SELECT, INSERT, UPDATE",   # UPDATE sólo retira
    # F07 · cierre liberado, reapertura con firmas, informe D+1, recorrido del hallazgo y expediente. Nada es el diario.
    "cierre": "SELECT, INSERT, UPDATE",                # UPDATE sólo lo marca reabierto o sustituido (lo vigila su disparador)
    "pendiente_cierre": "SELECT, INSERT",
    "efecto_externo": "SELECT, INSERT",
    "reapertura": "SELECT, INSERT, UPDATE",            # UPDATE sólo avanza el estado y agrega firmas
    "poliza_periodo_anterior": "SELECT",               # la escribe contabilizar() con la póliza
    "documento_tardio": "SELECT, INSERT, UPDATE",      # UPDATE sólo adelanta la fecha si el periodo decidido ya cerró (0021)
    "informe_diario": "SELECT, INSERT",
    "hallazgo_resolucion": "SELECT, INSERT",
    "paquete": "SELECT, INSERT, UPDATE",               # UPDATE sólo en borrador o para avanzar el estado
    "entrega": "SELECT, INSERT, UPDATE",               # UPDATE sólo agrega el acuse y el aviso de sustitución
    # F08 · registro de los agentes de IA. Lo escribe el orquestador con el rol web; el rol de los agentes sólo lee.
    "evaluacion": "SELECT, INSERT",
    "agente_estado": "SELECT, INSERT",
    "propuesta_ia": "SELECT, INSERT, UPDATE",          # UPDATE sólo agrega, una vez, la decisión de una persona
    "ia_consulta": "SELECT, INSERT",
    # F09 · papeles fiscales: parámetros con firma, papel revisado, resoluciones del fiscalista y acuses.
    "parametro_fiscal": "SELECT, INSERT, UPDATE",      # UPDATE sólo firma o cierra la vigencia
    "papel_fiscal": "SELECT, INSERT, UPDATE",          # UPDATE sólo avanza el estado
    "resolucion_fiscal": "SELECT, INSERT",
    "acuse_fiscal": "SELECT, INSERT",
    # F10 · archivos generados para el SAT (XML del Anexo 24 y DIOT) y el acuse de su presentación humana.
    "envio_sat": "SELECT, INSERT, UPDATE",             # UPDATE sólo avanza el estado
    "acuse_envio": "SELECT, INSERT",
    "plantilla_reporte": "SELECT, INSERT, UPDATE",     # UPDATE sólo en borrador o para avanzar el estado
    # F12 · paralelo con CONTPAQi y nómina externa. Nada es el diario: la apertura y la provisión las escribe contabilizar().
    "acta_apertura": "SELECT, INSERT, UPDATE",         # UPDATE sólo firma o sustituye (lo vigila su disparador)
    "comparacion": "SELECT, INSERT, UPDATE",           # UPDATE sólo clasifica en revisión, firma o sustituye
    "acta_transicion": "SELECT, INSERT, UPDATE",       # UPDATE sólo registra la decisión del socio
    "nomina_externa": "SELECT, INSERT, UPDATE",        # UPDATE sólo la retira antes de su provisión
    # F13 · buzón, lecturas, mapeos de archivos y borradores. Nada es el diario: preparan, la persona decide.
    "insumo": "SELECT, INSERT, UPDATE",                # UPDATE sólo avanza el estado (lo vigila su disparador)
    "remitente_autorizado": "SELECT, INSERT, UPDATE",  # UPDATE sólo da de baja, una vez
    "lectura_documento": "SELECT, INSERT, UPDATE",     # UPDATE sólo agrega, una vez, la decisión de una persona
    "mapeo_archivo": "SELECT, INSERT",
    "borrador_mensaje": "SELECT, INSERT, UPDATE",      # UPDATE sólo edita el texto o avanza el estado
    # F14 · seguimiento de REP y muestra del contador. Nada es el diario.
    "seguimiento_rep": "SELECT, INSERT, UPDATE",       # UPDATE sólo refresca lo pendiente o avanza el estado (lo vigila su disparador)
    "senal_propuesta": "SELECT, INSERT",                 # F14.6 · una señal no se edita ni se borra
    "muestra": "SELECT, INSERT",
    "muestra_poliza": "SELECT, INSERT, UPDATE",        # UPDATE sólo registra la revisión una vez (lo vigila su disparador)
    # F15 · reglas de identificación bancaria. Nada es el diario: confirman el layout y preparan; la persona valida.
    "regla_banco": "SELECT, INSERT, UPDATE",           # UPDATE sólo cambia de estado (lo vigila su disparador)
    "comprobante_ligado": "SELECT, INSERT, UPDATE",    # UPDATE sólo deshace la liga con motivo (lo vigila su disparador)
    "cfdi_banco_aparte": "SELECT, INSERT",             # C2 · la decisión del contador; no se edita (su disparador)
    "expediente_papeles": "SELECT, INSERT, UPDATE",    # F15.7 · UPDATE sólo deja el resultado de la cola (lo vigila su disparador)
}

# Privilegios del rol del servicio contable: el único que escribe la capa publicada (regla 1 de CLAUDE.md).
# Lo que no aparece es sólo lectura. Sólo contabilizar() y el control del periodo cambian a este rol.
PRIVILEGIOS_SERVICIO = {
    "poliza": "SELECT, INSERT",
    "poliza_linea": "SELECT, INSERT",
    "evento_economico": "SELECT, INSERT",
    "aplicacion": "SELECT, INSERT",
    "documento_cartera": "SELECT, INSERT, UPDATE",
    "folio_consecutivo": "SELECT, INSERT, UPDATE",
    "saldo_cuenta": "SELECT, INSERT, UPDATE, DELETE",
    "periodo": "SELECT, INSERT, UPDATE",
    "bitacora": "SELECT, INSERT",
    "propuesta": "SELECT, UPDATE",          # sólo para marcarla validada junto con su póliza
    "rectificacion": "SELECT, UPDATE",      # F04 · DEC-31: el servicio aprueba la rectificación junto con su efecto en el submayor
    "valuacion": "SELECT, INSERT, UPDATE",  # F04FX · la valuación nace con su póliza; UPDATE sólo la marca revertida
    # F06A · la cuota mensual y la baja de un activo nacen con su póliza; UPDATE sólo las marca revertidas
    "depreciacion": "SELECT, INSERT, UPDATE",
    "activo_baja": "SELECT, INSERT, UPDATE",
    # F07 · §10.7 opción B: el rótulo «afectó periodo anterior» nace con su póliza
    "poliza_periodo_anterior": "SELECT, INSERT",
}


def ident(nombre):
    """Identificador SQL validado y entrecomillado. Sólo minúsculas, dígitos y guion bajo."""
    if not _IDENT.match(nombre):
        raise ValueError(f"Identificador inválido: {nombre!r}")
    return f'"{nombre}"'


def _base_bd():
    return re.sub(r"[^a-z0-9_]", "_", connection.settings_dict["NAME"].lower())


def normalizar_rfc(rfc):
    return (rfc or "").strip().upper()


def validar_rfc(rfc):
    rfc = normalizar_rfc(rfc)
    if not RFC_RE.match(rfc):
        raise ValueError(f"RFC con formato inválido: {rfc}")
    return rfc


def nombre_esquema(rfc):
    return "e_" + validar_rfc(rfc).lower().replace("ñ", "n").replace("&", "y")


def rol_empresa(empresa):
    """Rol de base de datos de la empresa. Incluye el nombre de la base para no chocar entre bases."""
    return f"r_{_base_bd()}_{empresa.esquema[2:]}"


def rol_servicio(empresa):
    """Rol de base de datos del servicio contable de la empresa: el único con INSERT en el diario (F01.3)."""
    return f"{rol_empresa(empresa)}_svc"


def rol_agente(empresa):
    """Rol de base de datos con que leen los agentes de IA de la empresa (F08 · RQ-18): sólo SELECT, en su esquema."""
    return f"{rol_empresa(empresa)}_ia"


def rol_comun():
    return f"r_{_base_bd()}_comun"


def _rol_existe(c, rol):
    c.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", [rol])
    return c.fetchone() is not None


def asegurar_rol_comun():
    """Rol que agrupa lo que todo rol de empresa puede hacer en el esquema común (public)."""
    rol = rol_comun()
    with connection.cursor() as c:
        if not _rol_existe(c, rol):
            c.execute(f"CREATE ROLE {ident(rol)} NOLOGIN")
        c.execute(f"GRANT {ident(rol)} TO CURRENT_USER")
        c.execute(f"GRANT USAGE ON SCHEMA public TO {ident(rol)}")
        # Mínimo privilegio: ni usuarios, ni sesiones, ni la bitácora del despacho se leen con el rol de una empresa.
        c.execute(f"REVOKE ALL ON ALL TABLES IN SCHEMA public FROM {ident(rol)}")
        c.execute(f"REVOKE ALL ON ALL SEQUENCES IN SCHEMA public FROM {ident(rol)}")
        for tabla in TABLAS_COMUNES_LEGIBLES:
            c.execute("SELECT to_regclass(%s) IS NOT NULL", [f"public.{tabla}"])
            if c.fetchone()[0]:
                c.execute(f"GRANT SELECT ON public.{ident(tabla)} TO {ident(rol)}")
        # F13.2 · Sin leer auth_user: sólo «¿qué id tiene este usuario activo?» (función de propietario, ver despacho 0008).
        c.execute("SELECT to_regprocedure('public.despacho_usuario_activo(text)') IS NOT NULL")
        if c.fetchone()[0]:
            c.execute(f"GRANT EXECUTE ON FUNCTION public.despacho_usuario_activo(text) TO {ident(rol)}")
    return rol


def asegurar_roles(empresa):
    """Crea, si faltan, el rol web, el del servicio contable y el de lectura de los agentes de la empresa. Idempotente."""
    comun = asegurar_rol_comun()
    web, svc, ia = rol_empresa(empresa), rol_servicio(empresa), rol_agente(empresa)
    with connection.cursor() as c:
        for rol in (web, svc, ia):
            if not _rol_existe(c, rol):
                c.execute(f"CREATE ROLE {ident(rol)} NOLOGIN")
            c.execute(f"GRANT {ident(rol)} TO CURRENT_USER")
        for rol in (web, ia):
            c.execute(f"GRANT {ident(comun)} TO {ident(rol)}")
    return web, svc


def otorgar_privilegios(empresa):
    """Privilegios mínimos de los dos roles de la empresa sobre SU esquema. Ningún otro esquema de empresa."""
    web, svc = asegurar_roles(empresa)
    esq = empresa.esquema
    with connection.cursor() as c:
        c.execute("SELECT tablename FROM pg_tables WHERE schemaname = %s", [esq])
        tablas = [r[0] for r in c.fetchall()]
        # F08 · RQ-18: el rol de los agentes sólo lee; ninguna tabla, ninguna secuencia, ningún otro esquema.
        for rol, privilegios in ((web, PRIVILEGIOS), (svc, PRIVILEGIOS_SERVICIO), (rol_agente(empresa), {})):
            c.execute(f"GRANT USAGE ON SCHEMA {ident(esq)} TO {ident(rol)}")
            c.execute(f"REVOKE ALL ON ALL TABLES IN SCHEMA {ident(esq)} FROM {ident(rol)}")
            c.execute(f"REVOKE ALL ON ALL SEQUENCES IN SCHEMA {ident(esq)} FROM {ident(rol)}")
            for t in tablas:
                c.execute(f"GRANT {privilegios.get(t, 'SELECT')} ON {ident(esq)}.{ident(t)} TO {ident(rol)}")
                if "INSERT" in privilegios.get(t, ""):
                    # La secuencia sólo se usa donde el rol inserta: nadie más consume consecutivos de otra tabla.
                    c.execute("SELECT pg_get_serial_sequence(%s, a.attname) FROM pg_attribute a WHERE a.attrelid = %s::regclass "
                              "AND a.attnum > 0 AND NOT a.attisdropped", [f"{esq}.{t}", f"{esq}.{t}"])
                    for (seq,) in c.fetchall():
                        if seq:
                            c.execute(f"GRANT USAGE, SELECT ON SEQUENCE {seq} TO {ident(rol)}")


def revocar_privilegios(empresa, esquema):
    """Retira a los dos roles de la empresa todo acceso a un esquema (p. ej. el conservado tras restaurar)."""
    with connection.cursor() as c:
        for rol in (rol_empresa(empresa), rol_servicio(empresa), rol_agente(empresa)):
            if _rol_existe(c, rol):
                c.execute(f"REVOKE ALL ON SCHEMA {ident(esquema)} FROM {ident(rol)}")
                c.execute(f"REVOKE ALL ON ALL TABLES IN SCHEMA {ident(esquema)} FROM {ident(rol)}")
                c.execute(f"REVOKE ALL ON ALL SEQUENCES IN SCHEMA {ident(esquema)} FROM {ident(rol)}")


def archivos_migracion():
    return sorted(Path(settings.EMPRESA_SQL_DIR).glob("[0-9][0-9][0-9][0-9]_*.sql"))


def migrar_empresa(empresa, estricto=False):
    """Aplica las migraciones SQL pendientes al esquema de la empresa. Reanudable; registra cada versión.

    Devuelve (ok, detalle). Con estricto=True propaga el error (se usa al crear la empresa).
    """
    for archivo in archivos_migracion():
        version = archivo.stem
        if MigracionEmpresa.objects.filter(empresa=empresa, version=version, estado="ok").exists():
            continue
        try:
            with transaction.atomic():
                with connection.cursor() as c:
                    # Dos procesos migrando la misma empresa se atienden uno tras otro; el segundo ya la encuentra aplicada.
                    c.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", [f"migracion|{empresa.esquema}"])
                    if MigracionEmpresa.objects.filter(empresa=empresa, version=version, estado="ok").exists():
                        continue
                    c.execute(f"SET LOCAL search_path TO {ident(empresa.esquema)}")     # termina con la transacción, falle o no
                    c.execute(archivo.read_text(encoding="utf8"))
                    c.execute("SET LOCAL search_path TO public")
                MigracionEmpresa.objects.update_or_create(
                    empresa=empresa, version=version,
                    defaults=dict(estado="ok", detalle="", aplicada_en=timezone.now()))
        except Exception as exc:  # se registra y se sigue con la siguiente empresa
            if estricto:
                raise
            if not MigracionEmpresa.objects.filter(empresa=empresa, version=version, estado="ok").exists():   # un «ok» no se degrada
                MigracionEmpresa.objects.update_or_create(
                    empresa=empresa, version=version,
                    defaults=dict(estado="error", detalle=str(exc)[:1000], aplicada_en=timezone.now()))
            return False, f"{version}: {exc}"
    otorgar_privilegios(empresa)
    return True, "al día"


def esquema_al_dia(empresa):
    versiones = {a.stem for a in archivos_migracion()}
    aplicadas = set(MigracionEmpresa.objects.filter(empresa=empresa, estado="ok").values_list("version", flat=True))
    return versiones <= aplicadas


def crear_estructura(empresa):
    """Crea roles y esquema de la empresa, aplica migraciones y privilegios. Debe llamarse dentro de una transacción."""
    asegurar_roles(empresa)
    with connection.cursor() as c:
        c.execute(f"CREATE SCHEMA {ident(empresa.esquema)}")
    migrar_empresa(empresa, estricto=True)


def eliminar_estructura(empresa_o_esquema):
    """Sólo para demostración y pruebas: borra esquema y rol físicamente."""
    esq = empresa_o_esquema if isinstance(empresa_o_esquema, str) else empresa_o_esquema.esquema
    web = f"r_{_base_bd()}_{esq[2:]}"
    with connection.cursor() as c:
        c.execute(f"DROP SCHEMA IF EXISTS {ident(esq)} CASCADE")
        for rol in (f"{web}_ia", f"{web}_svc", web):
            if _rol_existe(c, rol):
                c.execute(f"DROP OWNED BY {ident(rol)}")
                c.execute(f"DROP ROLE {ident(rol)}")


class BaseConDatosReales(RuntimeError):
    pass


def exigir_base_de_demostracion():
    """Las demostraciones borran todo. Sólo corren en la base de pruebas o si no hay más que empresas sintéticas."""
    import os
    if connection.settings_dict["NAME"].startswith("test_") or os.environ.get("DESPACHO_DEMO_FORZAR") == "1":
        return
    ajenas = sorted(set(Empresa.objects.values_list("rfc", flat=True)) - RFC_DE_PRUEBA)
    if ajenas:
        raise BaseConDatosReales(
            f"Esta base tiene empresas que no son de demostración ({', '.join(ajenas[:5])}): la demostración borraría sus datos y no "
            "se ejecuta aquí. Usa otra base (variable DB_NAME).")


def eliminar_todas_las_estructuras():
    """Sólo para demostración y pruebas: borra todos los esquemas e_* y sus roles de empresa en esta base."""
    exigir_base_de_demostracion()
    with connection.cursor() as c:
        c.execute("SELECT nspname FROM pg_namespace WHERE nspname LIKE 'e\\_%'")
        esquemas = [r[0] for r in c.fetchall()]
        # Sólo los roles de esos esquemas (web y servicio): un patrón por nombre de base alcanzaría los de otra base parecida.
        posibles = [f"r_{_base_bd()}_{e.split('_previo_')[0][2:]}{sufijo}" for e in esquemas for sufijo in ("", "_svc")]
        c.execute("SELECT rolname FROM pg_roles WHERE rolname = ANY(%s)", [posibles])
        roles = [r[0] for r in c.fetchall()]
        for e in esquemas:
            c.execute(f"DROP SCHEMA IF EXISTS {ident(e)} CASCADE")
        for r in roles:
            c.execute(f"DROP OWNED BY {ident(r)}")
            c.execute(f"DROP ROLE {ident(r)}")
    return esquemas, roles


def reiniciar_datos_de_demostracion():
    """Lo que hace cada `make demo-*` antes de empezar: deja la base vacía. Nunca toca una base con empresas reales."""
    import shutil
    from django.core.management import call_command
    exigir_base_de_demostracion()
    eliminar_todas_las_estructuras()
    call_command("flush", interactive=False, verbosity=0)
    shutil.rmtree(settings.ORIGINALES_DIR, ignore_errors=True)
    # De los respaldos sólo se quitan los de las empresas sintéticas: un respaldo ajeno no se borra jamás.
    carpeta = Path(settings.RESPALDOS_DIR)
    if carpeta.is_dir():
        for rfc in RFC_DE_PRUEBA:
            for archivo in carpeta.glob(f"respaldo_{rfc}_*.tar.gz"):
                archivo.unlink()
            for archivo in carpeta.glob(f"expediente_salida_{rfc}_*.zip"):
                archivo.unlink()
