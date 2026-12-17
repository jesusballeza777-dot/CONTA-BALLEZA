# CONT CAPITAL · Capacitación operativa del auxiliar — capítulos y notas

**Archivo:** `CONTA-BALLEZA_Capacitacion_Operativa.mp4`. Dura 14:05 (845.4 s). Es H.264 High a 1920×1080 y 30 fps, con audio AAC estéreo a 48 kHz.
Los capítulos van como metadatos del MP4. Los subtítulos están quemados en la imagen y se entregan también aparte en `CONTA-BALLEZA_Capacitacion_Operativa.srt`.
**Grabado el** 16–17/12/2026 sobre la interfaz real de la rama `ccr-13f95fd9-iy21lo`. Se usaron dos instancias locales de capacitación, cada una con su base y sus carpetas desechables: `grab_main` y `grab_cierre`. Todos los datos son sintéticos.
**Voz:** narración sintética en español de México, generada en local con Piper (voz `es_MX-claude-high`) sin enviar nada a ningún servicio externo. Para que la voz pronunciara bien, los importes, los folios y las siglas se escribieron en forma fonética (por ejemplo, «ve cero cero dos» y «doce mil pesos»). Los fonemas se revisaron con espeak-ng. Nadie escuchó el audio antes de la entrega: conviene escucharlo una vez antes de publicarlo.

## Capítulos (marcas reales)

| Marca | Capítulo | Qué se ve |
|---|---|---|
| 00:00 | 1 · Qué te ahorra | Portada: lee y prepara, avisa lo que falta, tú decides. El caso: V-002 por $12,000.00, cobro MB-01 por $11,600.00, saldo de $400.00 |
| 00:41 | 2 · Inicio del día y D+1 | Entrada de `aux_norte`, el portafolio, «Mi día», la empresa en la ruta `/e/SNO2001019X1/2026-12/`. 01:27 Facturas: metadatos del SAT de los emitidos del 01 al 07/12; el día 03/12 sale «Parcial, falta 1»; diferencia entre «Sin movimientos» y «Sin datos» |
| 02:12 | 3 · Del XML a la póliza | Se sube V-002.xml y queda la propuesta en «Por validar» (ficha y asiento). **03:01 Pausa:** la propuesta no afecta saldos y Clientes sigue en 12,000.00. 03:18 Qué revisar; Editar está apagado en una venta. 03:34 Aclaración. **03:41 El auxiliar valida** → D-03 «Sólo esa». **04:04 Efecto publicado:** Clientes pasa a 24,000.00. 04:13 Del auxiliar a la póliza, a «Validó» y al XML original. 04:38 Volver a subir el mismo XML da «duplicado, 0 efectos» |
| 04:49 | 4 · Banco, conciliación y cartera | Estado de BBVA ···4471: 30,000.00 + 16,600.00 − 4,016.00 = 42,584.00 ✓. 05:20 Layout: 2 movimientos confirmados y 1 a aclaración. 05:49 MB-01 con su original, layout y evidencia, y las candidatas. **06:10 Excepción:** MB-05 sin evidencia → ACL-0001, sin propuesta. **06:48 El auxiliar valida** el cobro → I-01. 07:00 Conciliación: diferencia de 984.00 = 4 movimientos sin póliza. 07:13 Cartera: Operadora SASB 12,400.00. 07:25 PPD cobrada sin REP. 07:35 Estado de cuenta: V-002 con saldo de 400.00 |
| 07:46 | 5 · Cómo corre el sistema y la IA | Tabla con las cuatro preguntas de cada automatización. **08:44 Cambio** a Cumbres, hoy 15/01/2027. 08:56 El socio enciende la IA (**IA simulada**). **09:23 Informe D+1 con disparo manual de la demo.** 09:43 Análisis de los agentes. 09:53 Misma huella con IA y sin IA. 10:14 El contador decide «Procede» (D-05). 10:21 «No procede» con motivo (D-13) |
| 10:33 | 6 · Revisión, fiscal, cierre y entrega | El fiscalista revisa el IVA por flujo (2,356.14) → v1 congelada. 11:04 La lista de cierre. 11:14 Declaración «sin activos». 11:24 Borradores de los seguimientos; 11:32 se documenta uno. **11:41 Corte** (ver limitaciones). 11:56 El contador libera → cierre v1, lo fiscal queda «preliminar». 12:21 Emisión de los estados. 12:28 Paquete: borrador, aprobación y entrega por el portal. 12:56 El dueño ve su portal y acusa recibo |
| 13:10 | 7 · La primera jornada | Repaso en cuatro pasos. 13:28 La pregunta: «Si la póliza está preparada y el banco aún no tiene referencia, ¿qué puedes validar y qué debes aclarar?». 13:37 La respuesta. 13:51 Pantalla final con tres líneas y el papel del fiscalista |

Los tiempos que sugería el guion para cada capítulo se usaron sólo como referencia. Al final el video dura 14:05; el objetivo eran 12 a 14 minutos. Lo que alarga el video es el tiempo real que tarda la interfaz en cada acción.

## Modo de la IA

- **IA simulada.** El proveedor es `DESPACHO_IA_PROVEEDOR=simulado` (modelo `simulado-1`) y no hay ningún modelo real conectado. El costo del mes es 0.000000 USD. El presupuesto mensual sigue «pendiente» (IA-PRESUPUESTO): sin presupuesto, el sistema no llama a un modelo que cobre.
- **Dos llaves.** El interruptor global (`/despacho/ia/`) lo enciende en cuadro el socio (`francisco`) y deja un motivo en el historial. Mientras alguna de las dos llaves esté apagada, ningún agente corre y el sistema funciona igual.
- En pantalla, AG-09 aparece como «versión determinista» y AG-03 como «redactada por simulado-1». Antes de mostrar una observación, el servidor verifica sus citas y sus cifras. El informe determinista conserva la misma huella con IA y sin IA (09:53).
- Cada vez que hay IA en pantalla aparece el rótulo «IA SIMULADA · proveedor de prueba, sin modelo real».

## Qué dispara el informe D+1

- **Producción:** lo dispara un programador en `despacho/cola_tareas.py` (`@app.periodic(cron="0 6 * * *")`, informe_d1). Sólo existe si el despacho corre `DESPACHO_COLA=procrastinate` con su trabajador (`make worker`). La tarea programada también pide el comentario de los agentes (`comentar_agentes`) cuando la IA está encendida.
- **Esta instancia** usa la cola `inmediata`, que es la que viene por omisión, y no tiene programador. En el video el contador dispara el informe **a mano** con el botón «Generar informe D+1» de la vista madre. Ese botón llama a `informe.generar()`, la misma función que corren la tarea y `manage.py informe_d1`. En pantalla lleva el rótulo «DISPARO MANUAL DE LA DEMO».

## Las cuatro preguntas de cada automatización (07:46)

| Automatización | La dispara | Insumo | Produce | Decide |
|---|---|---|---|---|
| Preparación de pólizas | Subir un XML, un estado bancario o un layout | CFDI, estado del banco, layout del cliente | Una propuesta por documento o movimiento | El auxiliar, póliza por póliza |
| Motor contable `contabilizar()` | La validación de una persona | La propuesta validada | La póliza publicada; es el único escritor del diario | Quien validó; para corregir se usa una contrapartida |
| Informe D+1 | El programador de las 06:00 (con la cola y el trabajador); en la demo, el botón | El libro del día hábil anterior | Hallazgos con evidencia y huella, con reglas fijas y sin IA | El contador |
| Agentes de IA | El contador, con el interruptor del socio encendido y un proveedor | Lectura con un rol de sólo lectura | Observaciones aparte, con citas verificadas | El contador: procede o no procede |

## Lo disponible, lo que requiere configuración y lo simulado

- **Disponible tal como se ve:**
  - captura D+1;
  - cobertura contra los metadatos;
  - ficha y validación individual;
  - balanza, auxiliar, póliza y original;
  - importación bancaria y layout;
  - aclaraciones;
  - conciliación y cartera;
  - papeles fiscales;
  - cierre, estados, paquete y portal del dueño.
- **Requiere configuración:**
  - el programador de tareas (`DESPACHO_COLA=procrastinate` y `make worker`);
  - el proveedor de IA real (`anthropic`), con presupuesto mensual y la decisión del socio;
  - las capacidades que tocan a terceros, que nacen apagadas.
- **Simulado en este video:**
  - el proveedor de IA;
  - la fecha operativa (`DESPACHO_HOY`);
  - todos los datos: RFC de prueba, XML con sello «SINTETICO», estado bancario y layout generados por `preparar_mx01.py`.

## Diferencias entre la biblia, el README y la aplicación (se enseñó lo comprobado)

1. **Nombre.** El sistema se llama CONT CAPITAL desde el 14/12/2026; el repositorio y el nombre del archivo conservan CONTA-BALLEZA, como pidió el encargo.
2. **README.** Su línea de estado dice «Sigue F04», pero `docs/fases/ESTADO.md` y el código ya llegan a F16, y el video muestra funciones de F05–F16 (estados, cierre, IA, fiscal, paquete). El video sigue a la aplicación.
3. **Editar en una venta.** El botón Editar de la ficha aparece apagado. La razón que da la aplicación: «las cuentas de una venta salen de las cuentas de función: las define el contador». En una compra sí se edita (Alt+E). La narración lo explica.
4. **Hora de «Validó».** La póliza muestra el reloj real del servidor (16/12/2026), no la fecha operativa simulada (08/12/2026). La narración lo aclara.
5. **Ficha ágil.** La bandeja indica que su diseño es una decisión del contador que sigue pendiente (Parámetros). Por eso el video muestra la ficha completa.
6. **Empresa y periodo.** Servicios Norte trabaja diciembre de 2026 con hoy = 08/12/2026. Para supervisar, el video pasa a Mantenimiento Industrial Cumbres con hoy = 15/01/2027:
   - la vista madre y los hallazgos se abren en enero de 2027, que es el día de trabajo;
   - los agentes, lo fiscal y el cierre trabajan diciembre de 2026.

   Cada cambio se rotula en pantalla («CAMBIO · …»), y la banda inferior muestra siempre la sesión, la empresa, el periodo y la fecha de hoy.
7. **Doce seguimientos, no once.** Al generar el informe D+1 aparece un seguimiento más, «Hallazgos». La narración dice doce, como muestra la pantalla.

## Limitaciones y decisiones de edición

- **Corte en el cierre (11:41).** Sólo un seguimiento se documenta en cuadro. Los otros 11 los documentó el mismo usuario `contador`, en otra pestaña y uno por uno, con el texto propuesto por el sistema. En pantalla se rotula «CORTE · los otros 11 seguimientos se documentan igual, uno por uno, fuera de cuadro» y la voz lo dice. Las demás decisiones aparecen en cuadro, cada una con el usuario de su rol:
  - validar;
  - encender la IA;
  - procede y no procede;
  - revisar el papel fiscal;
  - declarar «sin activos»;
  - liberar el cierre;
  - emitir los estados;
  - aprobar y entregar el paquete;
  - acusar recibo.
- **Preparación fuera de cuadro.** El estado inicial de cada empresa se preparó con `montaje/preparar_mx01.py` y `montaje/preparar_cumbres.py`, que reutilizan las demos del proyecto. Ese estado incluye:
  - en Servicios Norte, V-001 y G-001 ya validadas, los metadatos de los recibidos y el alta de la cuenta BBVA y de la caja;
  - en Cumbres, diciembre V4 ya capturado y los parámetros fiscales firmados.
  Los dos scripts se niegan a correr si la base no empieza con `grab_`.
- **Mi día** aparece vacío, «sin pendientes», porque la empresa está al día en ese estado.
- **Zoom y resaltado.** Se hacen con una capa visual que se inyecta en la página durante la grabación: cursor, marco de foco y escala CSS. No cambia datos ni pantallas de la aplicación.
- **Sin publicación externa.** El material no se subió a ningún servicio externo; sólo queda en esta carpeta y en la rama del repositorio.

## Verificación

- `ffprobe`: h264 High, 1920×1080, yuv420p, 30/1 fps; aac LC a 48000 Hz en 2 canales; 7 capítulos; 845.37 s; 73.1 MB.
- El volumen medio de la narración es −19.0 dB y el pico −4.1 dB (normalizada a −16 LUFS integrados).
- Se revisaron cuadros del inicio (`verificacion/cuadro_003s.jpg`), de la mitad (`cuadro_422s.jpg`) y del final (`cuadro_840s.jpg`). También se revisaron los momentos clave:
  - la pausa;
  - el clic de validación;
  - la excepción;
  - el cambio de empresa;
  - el disparo manual;
  - la decisión sobre la IA;
  - el corte;
  - el acuse.

  En ninguno queda oculta una decisión humana sin rótulo, y la IA simulada nunca aparece sin su rótulo.

## Reproducir

Ver `montaje/README.md`.
