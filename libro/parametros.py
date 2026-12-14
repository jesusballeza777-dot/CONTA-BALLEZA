"""Regla 9 · Plazos y políticas con fuente y vigencia. Viven en la tabla `parametro` de cada empresa, nunca en el código.

Un parámetro se lee a una fecha: vale el renglón cuya vigencia la contiene. Cambiarlo no reescribe el pasado: se
cierra la vigencia anterior y nace una nueva, con quién, cuándo y con qué fuente. Si falta, se dice («lo que falta se ve»).
"""
import re
from datetime import timedelta
from decimal import Decimal, InvalidOperation

from django.db.models import Q

from despacho.bitacora import registrar, transaccion_empresa
from despacho.contexto import actual
from despacho.permisos import puede

from .catalogo import ErrorCatalogo
from .models import Parametro, Periodo

NOMBRES = {"cartera.dias_credito": "Días de crédito de un documento a plazo (PPD) cuando no hay contrato",
           "rep.dia_limite": "Día del mes siguiente en que debe existir el REP de un cobro a plazo",
           # F04 · bancos, caja y préstamos
           "iva.cheque_al_cobro": "El IVA de un cheque se acredita cuando el banco refleja su cobro (1 = sí, DEC-25)",
           "banco.dias_aclaracion": "Días hábiles para responder una aclaración de un movimiento bancario",
           "caja.tope_efectivo": "Importe en pesos desde el cual un gasto pagado en efectivo no es deducible",
           "prestamo.efectivo_aviso": "Importe en pesos desde el cual un préstamo recibido en efectivo se informa al SAT",
           "prestamo.dias_aviso": "Días hábiles para presentar el aviso de un préstamo en efectivo",
           # F04FX · dólares
           "valuacion.con_reversion": "La valuación cambiaria de cierre se revierte el día 1 del mes siguiente (1 = sí; 0 = no, DEC-37)",
           # F05 · meta del recorrido de la cifra al soporte (se mide con una persona real)
           "recorrido.meta_clics": "Clics como máximo para llegar de una cifra a su XML o renglón bancario",
           "recorrido.meta_segundos": "Segundos como máximo para llegar de una cifra a su XML o renglón bancario",
           # F06 · doble presentación NIF B-3 (DEC-36)
           "nif_b3_2028.anticipable_desde": "Ejercicio desde el que puede adoptarse anticipadamente la nueva NIF B-3",
           "nif_b3_2028.obligatoria_desde": "Ejercicio desde el que la nueva NIF B-3 es obligatoria",
           # F06A · activos fijos: política contable y papel fiscal (N-16)
           "activos.inicio_depreciacion": "La depreciación empieza el mes de inicio de uso (0) o el mes siguiente (1)",
           "lisr.art34.computo": "Por ciento máximo anual de deducción de equipo de cómputo (art. 34 LISR)",
           "lisr.art34.mobiliario": "Por ciento máximo anual de deducción de mobiliario y equipo de oficina (art. 34 LISR)",
           "lisr.art34.automovil": "Por ciento máximo anual de deducción de automóviles (art. 34 LISR)",
           "lisr.art34.transporte": "Por ciento máximo anual de deducción de camiones y equipo de transporte (art. 34 LISR)",
           "lisr.art34.maquinaria": "Por ciento máximo anual de deducción de maquinaria y equipo (art. 35 LISR)",
           "lisr.art34.edificio": "Por ciento máximo anual de deducción de construcciones (art. 34 LISR)",
           "lisr.art34.otro": "Por ciento máximo anual de deducción de otros activos fijos (art. 34 LISR)",
           "lisr.art36.tope_automovil": "Monto original de la inversión deducible como máximo por automóvil, en pesos (art. 36 LISR)",
           # F07 · cierre e informe D+1
           "cierre.concentracion_aviso": "Por ciento de la cartera en un solo tercero desde el cual el cierre lo informa como aviso",
           "cierre.variacion_aviso": "Por ciento de variación del resultado contra el mes anterior que el cierre informa como aviso",
           "informe.dias_sin_poliza": "Días que un renglón del banco puede estar sin póliza antes de entrar al informe D+1",
           "informe.dias_transito": "Días que una partida en tránsito puede seguir abierta antes de entrar al informe D+1",
           "informe.hora_corte": "Hora del corte de la vista madre y del informe D+1",
           # F08 · agentes de IA: umbrales de la estadística y de la evaluación (se ajustan con el piloto, §13.5)
           "ia.ag04.meses_minimos": "Meses de historia que AG-04 necesita para opinar de una variación",
           "ia.ag04.desviaciones": "Desviaciones estándar desde las que AG-04 informa una variación de balanza",
           "ia.ag04.importe_minimo": "Importe en pesos desde el cual AG-04 informa una variación",
           "ia.ag05.historial_minimo": "Conceptos validados del proveedor que AG-05 necesita para llamar atípica a una cuenta",
           "ia.evaluacion.casos_minimos": "Casos ya dictaminados que necesita la evaluación de un agente para activarlo",
           "ia.evaluacion.acierto_minimo": "Por ciento mínimo de acierto de un agente para activarlo o mantenerlo activo",
           # F11 · reportes
           "reportes.concentracion_aviso": "Por ciento de las ventas o compras del mes en un solo tercero desde el cual el reporte de "
                                           "concentración avisa",
           # F12 · paralelo con CONTPAQi
           "paralelo.cierres_conciliados": "Cierres mensuales conciliados y firmados que exige la transición desde CONTPAQi (DEC-01)",
           # F13 · buzón e IA (costo, presupuesto y umbral de suspensión)
           "buzon.responsable": "Usuario con que corren la carpeta y el correo del buzón (debe poder subir originales)",
           "ia.presupuesto_mensual": "Presupuesto mensual de IA de la empresa, en dólares (lo decide el socio; sin él no se llama "
                                     "a un modelo con costo)",
           "ia.evaluacion.descarte_maximo": "Por ciento máximo de salidas descartadas por la verificación antes de suspender a un agente",
           # F14 · decisiones del contador (docs/analisis/decisiones_automatizacion.md). Sin decisión rigen como «pendiente»
           # y lo que dependen de ellas se detiene con su código; nunca se inventa un valor por omisión.
           "layout.evidencia_confirmacion": "Evidencia mínima con que se aplica un renglón confirmado de la plantilla del layout "
                                            "(pregunta 9): columna | correo | pendiente",
           "layout.similitud_nombre": "Similitud mínima (0 a 1) entre el nombre del tercero y la descripción del banco para "
                                      "contarlo como nombrado en el puntaje de candidatos (AG-02)",
           "muestreo.porcentaje": "Por ciento de lo validado en la semana que el contador revisa en la muestra (V-18)",
           "muestreo.criterio": "Criterio de la muestra del contador (V-18): ponderado | uniforme | pendiente",
           "redondeo.tolerancia": "Diferencia en pesos por documento que la comparación de cartera rotula como redondeo "
                                  "(decisión 10; se rotula, nunca se absorbe)",
           "ficha.agil": "Diseño de la ficha en «Por validar» (MA-04): plegada | completa | pendiente",
           # F15 · DEC-38: la propuesta combinada PUE la valida el contador mientras él no decida otra cosa (sin valor: contador)
           "pue_combinada.valida": "Quién valida la propuesta combinada PUE —provisión y liquidación del mismo día— (DEC-38): "
                                   "contador | auxiliar"}

# Parámetros cuyo valor no es un entero. Lo que no aparece aquí es entero (PAR-3).
TIPOS = {"buzon.responsable": "usuario", "ia.presupuesto_mensual": "decimal",
         "layout.evidencia_confirmacion": "opcion", "layout.similitud_nombre": "decimal", "muestreo.porcentaje": "decimal",
         "muestreo.criterio": "opcion", "redondeo.tolerancia": "decimal", "ficha.agil": "opcion", "pue_combinada.valida": "opcion"}
# Valores permitidos de un parámetro «opción». «pendiente» dice que la decisión no está tomada.
OPCIONES = {"layout.evidencia_confirmacion": ("pendiente", "columna", "correo"),
            "muestreo.criterio": ("pendiente", "ponderado", "uniforme"),
            "ficha.agil": ("pendiente", "plegada", "completa"),
            "pue_combinada.valida": ("contador", "auxiliar")}
# Tope de un decimal acotado (además de no negativo).
TOPES = {"layout.similitud_nombre": Decimal("1"), "muestreo.porcentaje": Decimal("100"), "redondeo.tolerancia": Decimal("100")}
PENDIENTE = "pendiente"
# Decisiones del contador que F14 deja como mecanismo (docs/analisis/decisiones_automatizacion.md): sin valor, quien depende de
# ellas se detiene con su código o se queda en lo conservador. La pantalla «Parámetros» las muestra primero, con su referencia.
DECISIONES = (("ficha.agil", "MA-04 · diseño de la ficha ágil"),
              ("muestreo.porcentaje", "V-18 · por ciento de la muestra"),
              ("muestreo.criterio", "V-18 · criterio de la muestra"),
              ("layout.evidencia_confirmacion", "pregunta 9 · evidencia de la confirmación del cliente"),
              ("redondeo.tolerancia", "decisión 10 · tolerancia de redondeo por documento"))
# Claves con forma fija y nombre variable: el precio de cada modelo (F13.4), en dólares por millón de tokens.
PATRONES = ((re.compile(r"^ia\.precio\.[a-z0-9_]+\.(entrada|salida|cache)$"), "decimal",
             "Precio del modelo en dólares por millón de tokens ({parte})"),)


def vigente(clave, fecha):
    """El renglón vigente a la fecha, o None."""
    return (Parametro.objects.filter(clave=clave, vigente_desde__lte=fecha).filter(Q(vigente_hasta__isnull=True) | Q(vigente_hasta__gte=fecha))
            .order_by("-vigente_desde").first())


def entero(clave, fecha):
    """Valor entero del parámetro a la fecha; None si no está definido (quien lo usa lo dice en pantalla)."""
    p = vigente(clave, fecha)
    try:
        return int(p.valor) if p is not None else None
    except ValueError:
        return None


def decimal(clave, fecha):
    p = vigente(clave, fecha)
    try:
        return Decimal(p.valor) if p is not None else None
    except InvalidOperation:
        return None


def nombre_de(clave):
    """Descripción de un parámetro permitido, o None si la clave no existe."""
    if clave in NOMBRES:
        return NOMBRES[clave]
    for patron, _, texto in PATRONES:
        m = patron.match(clave or "")
        if m:
            return texto.format(parte=m.group(1))
    return None


def tipo_de(clave):
    for patron, tipo, _ in PATRONES:
        if patron.match(clave or ""):
            return tipo
    return TIPOS.get(clave, "entero")


def clave_modelo(modelo):
    """`claude-haiku-5-5` → `claude_haiku_5_5`: la parte variable de `ia.precio.<modelo>.*`."""
    return re.sub(r"[^a-z0-9_]", "_", str(modelo or "").lower())[:80] or "sin_modelo"


def texto(clave, fecha):
    p = vigente(clave, fecha)
    return p.valor if p is not None else None


def decision(clave, fecha):
    """Una decisión del contador: el valor vigente, o «pendiente» si no está definida (quien la usa se detiene con su código)."""
    valor = texto(clave, fecha)
    if valor is None or valor == PENDIENTE:
        return PENDIENTE
    return valor


def todos(fecha):
    extras = sorted({p.clave for p in Parametro.objects.filter(clave__startswith="ia.precio.")} - set(NOMBRES))
    return [(clave, nombre_de(clave), vigente(clave, fecha)) for clave in sorted(NOMBRES) + extras]


def _validar_valor(clave, valor, ctx):
    tipo = tipo_de(clave)
    if tipo == "opcion":
        permitidos = OPCIONES.get(clave, ())
        if valor not in permitidos:
            raise ErrorCatalogo("PAR-3", f"Valores permitidos de «{clave}»: {', '.join(permitidos)}.")
        return valor
    if tipo == "entero":
        if not valor.isdigit():
            raise ErrorCatalogo("PAR-3", "Indica un valor entero y la fuente (contrato, política del despacho, disposición).")
        return valor
    if tipo == "decimal":
        try:
            d = Decimal(valor)
        except InvalidOperation:
            d = None
        if d is None or not d.is_finite() or d < 0 or d.as_tuple().exponent < -6 or d > Decimal("999999999"):
            raise ErrorCatalogo("PAR-3", "Indica un importe no negativo, con punto decimal y a lo más seis decimales, y la fuente.")
        if clave in TOPES and d > TOPES[clave]:
            raise ErrorCatalogo("PAR-3", f"«{clave}» va de 0 a {TOPES[clave]}.")
        return str(d)
    # usuario: debe estar asignado a la empresa con una función que suba originales (F13.2 · responsable del buzón)
    # El rol de la empresa no lee auth_user: pregunta sólo el id de un usuario activo (función estrecha, despacho 0008).
    from django.db import connection
    from despacho.permisos import rol_vigente_id
    with connection.cursor() as c:
        c.execute("SELECT public.despacho_usuario_activo(%s)", [valor])
        uid = c.fetchone()[0]
    rol = rol_vigente_id(uid, ctx.empresa) if uid is not None else None
    if rol is None or not puede(rol, "subir_original"):
        raise ErrorCatalogo("PAR-6", f"«{valor[:40]}» no es un usuario vigente de {ctx.rfc} que pueda subir originales.")
    return valor


@transaccion_empresa
def definir(clave, valor, fuente, desde):
    """El contador cambia un parámetro desde una fecha. La vigencia anterior se cierra el día previo; nada se borra."""
    ctx = actual()
    if not puede(ctx.rol, "definir_parametro"):
        raise ErrorCatalogo("PAR-1", "Los parámetros de la empresa los define el contador.")
    valor, fuente = str(valor or "").strip(), str(fuente or "").strip()
    if nombre_de(clave) is None:
        raise ErrorCatalogo("PAR-2", f"Parámetro «{clave}» desconocido.")
    if not fuente:
        raise ErrorCatalogo("PAR-3", "Indica el valor y la fuente (contrato, política del despacho, disposición).")
    valor = _validar_valor(clave, valor, ctx)
    # Regla 9 · Un parámetro no cambia hacia atrás lo que ya se cerró con el valor anterior.
    cerrado = Periodo.objects.filter(anio_mes__gte=f"{desde:%Y-%m}").exclude(estado="abierto").order_by("anio_mes").first()
    if cerrado is not None:
        raise ErrorCatalogo("PAR-5", f"El periodo {cerrado.anio_mes} ya no está abierto: el valor nuevo rige desde un periodo abierto "
                                     "(lo cerrado se calculó con el valor anterior).")
    anterior = vigente(clave, desde)
    if anterior is not None and anterior.vigente_desde == desde:
        raise ErrorCatalogo("PAR-4", f"Ya hay un valor vigente desde el {desde:%d/%m/%Y}: elige una fecha posterior.")
    if Parametro.objects.filter(clave=clave, vigente_desde__gt=desde).exists():
        raise ErrorCatalogo("PAR-4", "Ya hay un valor con vigencia posterior a esa fecha.")
    if anterior is not None:
        Parametro.objects.filter(clave=clave, vigente_desde=anterior.vigente_desde).update(vigente_hasta=desde - timedelta(days=1))
    Parametro.objects.create(clave=clave, valor=valor, fuente=fuente, vigente_desde=desde, definido_por=ctx.nombre_usuario)
    registrar("PARAMETRO_DEFINIDO", {"clave": clave, "valor": valor, "fuente": fuente, "desde": desde.isoformat(),
                                    "anterior": anterior.valor if anterior else None})
    # Regla 9 · El plazo entra en lo que la persona valida (vencimiento): las propuestas vivas se preparan de nuevo con él.
    if not clave.startswith(("ia.", "buzon.")):            # el buzón y la IA no entran en lo que se valida
        from . import preparacion
        preparacion.actualizar_propuestas()
    return vigente(clave, desde)
