"""F13.1 · Pegamento con procrastinate: sólo existe para el modo `DESPACHO_COLA=procrastinate` (`make worker`).

Quien encola usa `despacho.cola.encolar()`; este módulo nunca se importa desde una pantalla. Las tablas de procrastinate
viven en el esquema común (migraciones de `procrastinate.contrib.django`), nunca en el de una empresa.

Tareas periódicas (zona America/Monterrey):
- 06:00 en día hábil: `informe_d1` de cada empresa activa, con el usuario de su contador.
- Cada 10 minutos: `procesar_buzon` de cada empresa activa (lo que quedó `recibido` o `clasificado`) y, sólo con la
  capacidad `buzon_correo` encendida, la lectura del correo.
- Lunes 08:00: `cartera_semanal` (F14.4). Días hábiles 1 a 5 del mes, 09:00: `seguimiento_rep` (F14.5). Lunes 07:00:
  `muestreo_semanal` (F14.6). Todas con el usuario del contador vigente; ninguna valida, envía ni cierra.
"""
import datetime as dt
from zoneinfo import ZoneInfo

from django.conf import settings
from procrastinate import RetryStrategy
from procrastinate.contrib.django import app

ZONA = getattr(settings, "DESPACHO_ZONA", "America/Monterrey")


@app.task(name="despacho.ejecutar_trabajo", queue="general", pass_context=False,
          retry=RetryStrategy(max_attempts=3, wait=60, exponential_wait=2))
def ejecutar_trabajo(trabajo_id):
    from . import cola
    cola.ejecutar(int(trabajo_id), reintentar=True)


def diferir(trabajo):
    """Pone en la cola el trabajo ya registrado. El candado de encolado es la clave de idempotencia: un solo trabajo."""
    ejecutar_trabajo.configure(queue=trabajo.cola or "general", queueing_lock=trabajo.clave).defer(trabajo_id=trabajo.id)


def _fecha_local(timestamp):
    return dt.datetime.fromtimestamp(int(timestamp), ZoneInfo(ZONA)).date()


@app.periodic(cron="0 6 * * *", periodic_id="informe_d1", tzinfo=ZONA)
@app.task(name="despacho.informe_d1_programado", queue="general", queueing_lock="informe_d1_programado")
def informe_d1_programado(timestamp):
    from libro import tareas_cola
    from .calendario import es_habil
    fecha = _fecha_local(timestamp)
    if not es_habil(fecha):
        return {"omitido": f"{fecha:%d/%m/%Y} no es día hábil"}
    return tareas_cola.programar_informe_d1(fecha)


@app.periodic(cron="*/10 * * * *", periodic_id="buzon", tzinfo=ZONA)
@app.task(name="despacho.buzon_programado", queue="buzon", queueing_lock="buzon_programado")
def buzon_programado(timestamp):
    from libro import tareas_cola
    from . import capacidades
    fecha = _fecha_local(timestamp)
    resumen = {"buzon": tareas_cola.programar_buzon(fecha, timestamp)}
    if capacidades.encendida("buzon_correo"):
        from libro import buzon, buzon_correo
        try:
            resumen["correo"] = [dict(r, insumos=len(r["insumos"])) for r in buzon_correo.leer()]
        except (buzon.ErrorBuzon, OSError) as e:          # sin configuración o sin conexión: se intenta en el siguiente turno
            from .bitacora import registrar_despacho
            registrar_despacho("TAREA_FALLIDA", {"tarea": "leer_buzon_correo", "error": str(e)[:300]})
            resumen["correo"] = {"error": str(e)[:300]}
    return resumen


@app.periodic(cron="0 8 * * 1", periodic_id="cartera_semanal", tzinfo=ZONA)
@app.task(name="despacho.cartera_semanal_programada", queue="general", queueing_lock="cartera_semanal_programada")
def cartera_semanal_programada(timestamp):
    from libro import tareas_cola
    fecha = _fecha_local(timestamp)
    return tareas_cola.programar_por_contador("cartera_semanal", f"{fecha:%G-W%V}")


@app.periodic(cron="0 9 1-10 * *", periodic_id="seguimiento_rep", tzinfo=ZONA)
@app.task(name="despacho.seguimiento_rep_programado", queue="general", queueing_lock="seguimiento_rep_programado")
def seguimiento_rep_programado(timestamp):
    from libro import tareas_cola
    return tareas_cola.programar_seguimiento_rep(_fecha_local(timestamp))



@app.periodic(cron="0 7 * * 1", periodic_id="muestreo_semanal", tzinfo=ZONA)
@app.task(name="despacho.muestreo_semanal_programado", queue="general", queueing_lock="muestreo_semanal_programado")
def muestreo_semanal_programado(timestamp):
    from libro import tareas_cola
    return tareas_cola.programar_muestreo(_fecha_local(timestamp))
