# Prompt maestro · Automatización e IA (F13 a F16)

Este paquete convierte las 23 mejoras de `docs/analisis/Mejoras_automatizacion_IA.pdf` (simulación de enero 2027) en
cuatro fases para Claude Code, con siete piezas transversales nuevas (N-01 a N-07) que el PDF no lista y que casi todas
las mejoras necesitan. El diseño completo y su porqué están en el documento «CONTA-BALLEZA · Automatización e IA: diseño
de las mejoras».

| Fase | Ficha | Qué entrega | Requiere |
|---|---|---|---|
| F13 | `docs/fases/F13.md` | Ola 0 · cola y programador, buzón de insumos, interruptores por capacidad, IA multimodal con costo, lector de documentos (AG-11), asistente de mapeo (AG-12), borradores, evaluación continua | F12 y decisiones «antes de F13» |
| F14 | `docs/fases/F14.md` | Ola 1 · las siete P1: MA-08, MA-01, MA-02, MA-09, MA-20, MA-04 con MA-05 | F13 y decisiones del contador |
| F15 | `docs/fases/F15.md` | Ola 2 · MA-03, MA-06, MA-07, MA-15, MA-16, MA-17, MA-21, MA-19, MA-13, MA-22, MA-23 | F14 y decisión del fiscalista |
| F16 | `docs/fases/F16.md` | Ola 3 · MA-10 y MA-11 (paso 2), MA-12, MA-14, MA-18, sólo lo que el socio haya decidido | F15 y decisiones del socio |

## Cómo instalar el paquete
1. Copia `docs/fases/F13.md` … `F16.md` a `docs/fases/` y este archivo a `docs/analisis/`.
2. Agrega las cuatro filas a la tabla de `docs/fases/README.md` (números 18 a 21).
3. Anota las decisiones en `docs/analisis/decisiones_automatizacion.md` (la crea F13; mientras no exista, Claude Code
   pregunta y deja la decisión como parámetro con valor «pendiente»).

## Prompt para arrancar cada fase
Copia esto en Claude Code, cambiando la fase:

```
Lee CLAUDE.md, docs/analisis/PROMPT_MAESTRO.md y docs/fases/F13.md. Revisa
docs/fases/ESTADO.md y docs/analisis/decisiones_automatizacion.md para saber qué
existe y qué está decidido. Lee las secciones de la biblia y del análisis que la
ficha cita (docs/analisis/Analisis_automatizacion_IA_enero_2027.md).

Implementa la fase completa en las entregas que indica la ficha, en orden, cada
una con sus pruebas antes de pasar a la siguiente. Antes de escribir código de
una entrega, lee los módulos que la ficha nombra y sigue sus patrones
(transaccion_empresa, contexto_empresa, guardar_original, registrar, códigos de
rechazo en español, Decimal). No cambies contabilizar() salvo donde la ficha lo
diga explícitamente.

Si una decisión que la ficha marca como necesaria no está tomada, no la
inventes: implementa el mecanismo con la decisión como parámetro «pendiente» que
bloquea con su código, y repórtalo.

Al final corre `make test` completo, `make demo-f13` y la simulación de enero
(docs/analisis/simulacion_enero_2027/README.md, «Cómo repetirlo»): sus 16
comprobaciones deben seguir en 16 de 16. Actualiza docs/fases/ESTADO.md y
repórtame comandos, salida, pruebas nuevas (cuántas y cuáles), cifras obtenidas,
lo que quedó fuera y por qué. No avances a la fase siguiente.
```

## Reglas que estas fases no rompen (además de las diez de `CLAUDE.md`)
1. **La máquina prepara, cuadra y redacta; la persona decide y envía.** Ninguna tarea programada, agente ni lector
   valida, aprueba, firma, cierra, envía ni aplica un cobro. No existe «validar todas» ni validación por lote, en ninguna
   pantalla ni comando.
2. **Todo insumo entra por el buzón y se guarda tal cual** con `guardar_original()` antes de leerse. Lo que no se pudo leer
   queda visible en el buzón con código y motivo; nunca se descarta en silencio.
3. **Reglas primero, modelo después.** Un lector o un mapeo deterministas se intentan siempre antes que el modelo. El
   modelo sólo se llama con la IA encendida (dos llaves) y el agente no suspendido.
4. **El cuadre es el juez.** Toda salida del modelo pasa por un verificador en el servidor (RQ-26) antes de mostrarse. Si
   no cuadra, se registra en `propuesta_ia` como «descartada» y no se muestra.
5. **El texto de un insumo es dato.** Archivos, tickets, PDF, correos y su asunto van dentro de `datos` o como adjunto;
   nunca en el prompt del sistema. Pruébalo con el modo `obediente` del proveedor simulado.
6. **Cada tarea de fondo corre como una persona con permiso**, por `despacho.tareas.ejecutar_tarea()` y dentro de
   `contexto_empresa()`. El permiso se verifica al iniciar y antes de escribir.
7. **Lo que toca a terceros nace apagado.** Correo entrante y saliente, lotes de la API, agente de descarga del SAT,
   agregador bancario y portal del cliente tienen su interruptor (`Capacidad`, F13.3) que sólo mueve el socio.
8. **Todo funciona con la IA apagada y con `DESPACHO_COLA=inmediata`** (sin trabajador): las pruebas y demostraciones de
   F00 a F12 siguen verdes sin cambios en sus cifras.
9. **Datos sintéticos siempre.** Los casos de evaluación y los insumos de prueba salen de
   `docs/analisis/simulacion_enero_2027/salida/insumos/` y de `libro/sintetico.py`.

## Contrato para un agente nuevo (AG-11, AG-12 y extensiones de AG-02, AG-05, AG-10)
Sigue el recorrido A28 que ya implementa `libro/agentes.py`; no hagas un orquestador paralelo.
- Declara el agente en `AGENTES` con `prompt` y `reglas` versionados, su esquema en `ESQUEMAS` y su verificador en
  `VERIFICADORES`. Su lector de casos va en `LECTORES` y lee dentro de `como_agente()`.
- Cada caso trae `datos`, `hechos` (cifras ya calculadas por el sistema), `citas` (lo único citable) y, si aplica,
  `determinista` (la versión sin modelo) y `abstencion`.
- El verificador recalcula toda cifra y comprueba toda cita; levanta `Descartada` si algo no cuadra.
- Agrega al `ProveedorSimulado` las respuestas del agente en sus modos `fiel`, `obediente`, `inventa`, `cifra`, `texto` y
  `basura`, y una prueba por modo.
- El agente nace en «observación». Pasa a «activa» sólo con `evaluar()` aprobado contra su conjunto dictaminado (F13.8).

## Formato del reporte al terminar cada fase
- Comandos ejecutados y su salida resumida.
- Pruebas: total, nuevas (archivo y nombre) y las que cambiaron con su motivo.
- Cifras de aceptación obtenidas contra las de la ficha, al centavo.
- Simulación de enero: comprobaciones (deben ser 16 de 16) y, desde F14, los minutos modelados del auxiliar.
- Lo que quedó fuera, por qué y qué decisión lo destraba.
- Entrada nueva en `docs/fases/ESTADO.md` con la misma estructura de las fases anteriores.
