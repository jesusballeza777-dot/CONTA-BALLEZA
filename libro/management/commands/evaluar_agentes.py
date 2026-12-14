"""F13.8 · Evaluación continua de los agentes (N-06).

    python manage.py evaluar_agentes                       # los agentes con modelo, en cada empresa activa
    python manage.py evaluar_agentes AG-11 --rfc RCN1905153K7
    python manage.py evaluar_agentes AG-12 --modelo claude-sonnet-5-5

Corre como el contador vigente de cada empresa (`administrar_agentes`) con `ejecutar_tarea()`; el modelo se llama fuera de
toda transacción. Cada evaluación queda en `evaluacion` con su costo; la activación sigue siendo del contador (un agente
nace en «observación»). Crea `docs/analisis/decisiones_automatizacion.md` con la plantilla de decisiones si no existe.
"""
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from despacho import ia
from despacho.models import Empresa
from despacho.tareas import CANCELADA, ejecutar_tarea
from libro import agentes
from libro.tareas_cola import contador_vigente

DECISIONES = Path(settings.BASE_DIR) / "docs" / "analisis" / "decisiones_automatizacion.md"

PLANTILLA = """# Decisiones de automatización

Una sección por decisión. Mientras una decisión diga «pendiente», el sistema la trata como parámetro «pendiente» que
bloquea con su código (prompt maestro): nada se inventa. Cuando se tome, se anota aquí **y** se captura en el parámetro o
la capacidad que la aplica, con su fuente y vigencia; el sistema lee el parámetro, no este archivo.

Formato de cada sección: **Quién decide** · **Opciones** · **Decisión** · **Fecha** · **Dónde se aplica** · **Qué destraba**.

---
{secciones}"""

SECCIONES = [
    ("D-01 · Modelo por agente", "Socio", "`IA_MODELO` para todos · un modelo por agente en `DESPACHO_IA_MODELO_POR_AGENTE`",
     "ajuste del despacho `DESPACHO_IA_MODELO_POR_AGENTE` (sin él, `IA_MODELO`)", "F13 · costo por caso de AG-11 y AG-12"),
    ("D-02 · Presupuesto mensual de IA", "Socio", "un tope en dólares (USD) por empresa y mes · sin IA de pago",
     "parámetro `ia.presupuesto_mensual` (sin él, el modelo de pago no se llama: IA-PRESUPUESTO)", "F13 · proveedor real"),
    ("D-03 · Precios por modelo", "Socio", "los de la lista vigente del proveedor, con su fuente",
     "parámetros `ia.precio.<modelo>.entrada|salida|cache` (sin ellos: IA-PRECIO)", "F13 · costo estimado visible"),
    ("D-04 · Evidencia mínima de la confirmación del cliente (pregunta 9)", "Contador",
     "columna «confirma» con nombre y fecha · correo del remitente autorizado · confirmación en el portal (F16.3)",
     "parámetro `layout.evidencia_confirmacion` (pendiente → LAY-EVIDENCIA)", "F14 · MA-02 (layout con candidatos) y F16 · MA-12"),
    ("D-05 · Porcentaje y criterio del muestreo (V-18)", "Contador", "5 % al azar (la ficha) · por exposición · mixto",
     "parámetros `muestreo.porcentaje` y `muestreo.criterio`", "F14 · MA-05"),
    ("D-06 · Diseño de la ficha ágil", "Contador", "ficha corta con señales y «ver todo» · ficha completa",
     "parámetro `ficha.agil` (sin él, la ficha completa)", "F14 · MA-04"),
    ("D-07 · Tolerancia de redondeo por documento (decisión 10)", "Contador", "0.00 · 0.01 · 0.05 · 1.00 por documento",
     "parámetro `redondeo.tolerancia` (pendiente → la diferencia se rotula «importe distinto (tolerancia pendiente)»)",
     "F14 · MA-02 y F15"),
    ("D-08 · IVA de comisiones sin CFDI del banco", "Fiscalista",
     "en espera hasta el CFDI · acreditable provisional · no acreditable", "parámetro `comisiones.iva_sin_cfdi` (pendiente → COM-IVA)",
     "F15 · MA-07"),
    ("D-09 · Juego de parámetros fiscales con una firma por empresa (MA-14)", "Fiscalista", "una firma por juego · una por parámetro",
     "capacidad o parámetro que F16.4 defina", "F16 · MA-14"),
    ("D-10 · Descarga del SAT con la e.firma bajo control del cliente (MA-10 paso 2)", "Socio, con evaluación de seguridad",
     "agente local del cliente · servicio que contrata el cliente · seguir a mano", "capacidad `descarga_sat_agente`", "F16.1"),
    ("D-11 · Conexión bancaria por agregador (MA-11 paso 2)", "Socio, con el banco del piloto definido",
     "agregador de sólo lectura · estado por correo (F13) · a mano", "capacidad `banco_agregador`", "F16.2"),
    ("D-12 · Portal del cliente (MA-12)", "Socio y contador", "portal con rol `cliente` · correo y buzón", "capacidad `portal_cliente`",
     "F16.3"),
    ("D-13 · Alta de terceros por lote (MA-18)", "Contador", "importar el catálogo del cliente · alta uno por uno",
     "decisión registrada aquí", "F16.5"),
    ("D-14 · Envío de correo desde el sistema", "Socio", "sólo copiar y «abrir en el correo» · «Enviar» con el SMTP del despacho",
     "capacidad `correo_saliente`", "F13 · botón «Enviar» de los borradores"),
    ("D-15 · Lectura del buzón de correo y de carpeta", "Socio", "encender · seguir con carga manual",
     "capacidades `buzon_correo` y `buzon_carpeta`", "F13 · canales automáticos del buzón"),
]


def plantilla():
    partes = []
    for titulo, quien, opciones, donde, destraba in SECCIONES:
        partes.append(f"\n## {titulo}\n- **Quién decide:** {quien}\n- **Opciones:** {opciones}\n- **Decisión:** pendiente\n"
                      f"- **Fecha:** —\n- **Dónde se aplica:** {donde}\n- **Qué destraba:** {destraba}\n")
    return PLANTILLA.format(secciones="".join(partes))


def asegurar_decisiones(ruta=DECISIONES):
    """Crea el archivo de decisiones con la plantilla si no existe. Nunca lo sobrescribe."""
    if ruta.exists():
        return False
    ruta.parent.mkdir(parents=True, exist_ok=True)
    ruta.write_text(plantilla(), encoding="utf-8")
    return True


class Command(BaseCommand):
    help = "Evalúa los agentes contra sus conjuntos dictaminados y lo ya decidido; guarda el resultado con su costo."

    def add_arguments(self, parser):
        parser.add_argument("agente", nargs="*", help="AG-xx; sin argumentos, todos los agentes con modelo.")
        parser.add_argument("--modelo", default="", help="Modelo con que se evalúa (sólo para esta corrida).")
        parser.add_argument("--rfc", action="append", default=[], help="RFC de la empresa; sin él, todas las activas.")

    def handle(self, *args, **o):
        if asegurar_decisiones():
            self.stdout.write(f"Creado {DECISIONES.relative_to(settings.BASE_DIR)} con la plantilla de decisiones.")
        claves = [a.upper() for a in o["agente"]] or [a.clave for a in agentes.AGENTES.values() if a.orquestado and a.usa_modelo]
        desconocidos = [c for c in claves if c not in agentes.AGENTES]
        if desconocidos:
            raise CommandError(f"Agente desconocido: {', '.join(desconocidos)}.")
        if not ia.encendida():
            raise CommandError("AGE-10 · La IA está apagada: enciende el proveedor y el interruptor del socio para evaluar.")
        anterior = dict(getattr(settings, "IA_MODELO_POR_AGENTE", {}) or {})
        if o["modelo"]:
            settings.IA_MODELO_POR_AGENTE = {**anterior, **{c: o["modelo"] for c in claves}}
        try:
            empresas = Empresa.objects.filter(estado="activa").order_by("rfc")
            if o["rfc"]:
                empresas = empresas.filter(rfc__in=[r.upper() for r in o["rfc"]])
            for empresa in empresas:
                contador = contador_vigente(empresa)
                if contador is None:
                    self.stdout.write(f"{empresa.rfc}: sin contador asignado; no se evalúa.")
                    continue
                for clave in claves:
                    ev = ejecutar_tarea(empresa.rfc, contador, f"evaluar_{clave}", lambda ctx, c=clave: (ctx.verificar(), agentes.evaluar(c))[1],
                                        atomica=False, senal_cancelada=True)
                    if ev is CANCELADA or ev is None:
                        self.stdout.write(f"{empresa.rfc} {clave}: tarea cancelada (permiso revocado).")
                        continue
                    r = ev.resultado
                    c = r.get("conteo") or {}
                    self.stdout.write(f"{empresa.rfc} {clave} · {ev.modelo}: {ev.casos} casos · {r.get('acierto')} % acierto · "
                                      f"{c.get('aceptadas_sin_editar', ev.aciertos)} aceptadas sin editar · "
                                      f"{c.get('falsas_alarmas', 0)} falsas alarmas · {c.get('abstenciones', 0)} abstenciones · "
                                      f"{c.get('descartadas', 0)} descartadas · costo {ev.costo} USD "
                                      f"({r.get('costo_por_caso', '0')} por caso) · {'aprobada' if ev.aprobada else 'no aprobada'}")
        finally:
            settings.IA_MODELO_POR_AGENTE = anterior
