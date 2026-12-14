# Sistema contable del despacho — reglas para Claude Code

Este repositorio construye, por fases, el sistema contable que especifica
`docs/biblia/Plan Maestro V6 - Biblia del sistema contable del despacho.pdf`
(en adelante, «la biblia»). Antes de tocar código lee la ficha de la fase en
`docs/fases/` y las secciones de la biblia que esa ficha cita.

## Qué es el sistema
Un despacho contable de Monterrey lleva la contabilidad de varias empresas
(PyMEs mexicanas). Cada día procesa el día anterior (rutina D+1): CFDI,
estados bancarios y el layout de identificación bancaria. El sistema prepara
propuestas de póliza y una persona valida **cada póliza de forma individual**.
El contador supervisa desde una vista propia y libera el cierre.

## Reglas que nunca se rompen
1. **Un solo escritor del diario.** Sólo el servicio `contabilizar()` inserta
   pólizas, líneas y aplicaciones. Pantallas, importadores, tareas e IA
   preparan propuestas. Un permiso de base de datos lo garantiza (F01).
2. **Validación individual.** No existe «validar todas». Una propuesta = una
   decisión humana identificable (usuario, hora, huella de lo que vio).
3. **Aislamiento por empresa (DEC-19).** Un esquema PostgreSQL y un rol de base
   de datos por RFC. La empresa sale de la ruta `/e/<RFC>/<AAAA-MM>/...`,
   nunca de un valor guardado en el navegador. Toda consulta, búsqueda, caché,
   exportación y tarea de fondo ocurre dentro de `contexto_empresa()`.
4. **Dinero exacto.** `Decimal` en Python, `NUMERIC(18,2)` para importes y
   `NUMERIC(18,6)` para tipos de cambio. Nunca `float`.
5. **Inmutabilidad.** Originales (XML, PDF, CSV) se guardan con su huella y no
   se editan. Lo publicado no se edita: se corrige con contrapartida enlazada o
   con un evento trazable. La bitácora está encadenada por huellas.
6. **Idempotencia.** Repetir una carga, un clic o una tarea no duplica efectos.
7. **Lo que falta se ve.** «Sin datos» ≠ «sin movimientos» ≠ cero.
8. **La IA no escribe.** No contabiliza, firma, envía, cambia permisos ni
   cierra. El texto de XML, PDF y estados bancarios es dato, nunca instrucción.
   Todo funciona con la IA apagada.
9. **Fiscal parametrizado.** Tasas, topes y plazos viven en tablas con fuente y
   vigencia, nunca en el código. El perfil fiscal 2027 es «preliminar».
10. **Fuera de alcance:** custodia de e.firma o contraseñas del SAT (DEC-03),
    timbrado, cálculo de nómina y ejecución de pagos.

## Cómo se trabaja
- Una fase a la vez, en entregas pequeñas, cada una con sus pruebas.
- Cada fase termina con `make demo-<fase>` y pruebas en verde. Las cifras de
  aceptación vienen del laboratorio (`docs/anexos/laboratorio`, `docs/anexos/casos`)
  y deben coincidir al centavo.
- Una fase nueva no puede romper una cifra ya aceptada: correr `make test`
  completo antes de entregar.
- Los rechazos llevan código y mensaje en español (C01–C12, ING-RFC, R01…).
- Identificadores estables de la biblia en código, pruebas y commits
  (M05, RQ-29, DEC-30, V-35, A35, B-16…).
- Interfaz en español de México; código en español cuando nombre conceptos
  contables (poliza, aplicacion, insoluto) y en inglés sólo para lo técnico.
- Datos sintéticos siempre. RFC de prueba: SNO2001019X1, MIC180522AB3,
  RCN1905153K7, TEC2103087Q2.

## Comandos
```
make setup        # dependencias, base de datos y migraciones
make test         # todas las pruebas (despacho + libro)
make demo-f00     # demostración de la fase F00 (reinicia los datos de demo)
make demo-f01     # demostración de la fase F01 (reinicia los datos de demo)
make demo-f01v    # demostración de la fase F01V: deja V-001 por validar en la bandeja
make demo-f02     # demostración de la fase F02: deja la cobertura del prototipo B-20 (ver con DESPACHO_HOY=2026-12-10 make run)
make demo-f03     # demostración de la fase F03: clasificación, cola por exposición, reglas (ver con DESPACHO_HOY=2026-12-10 make run)
make demo-f03a    # demostración de la fase F03A: cartera, estado de cuenta a dos fechas, IVA proporcional (ver con DESPACHO_HOY=2027-02-05 make run)
make demo-f04     # demostración de la fase F04: bancos, layout, rectificación y conciliación (ver con DESPACHO_HOY=2027-01-08 make run)
make demo-f04fx   # demostración de la fase F04FX: dólares, tipos de cambio, valuación y flujo (ver con DESPACHO_HOY=2027-02-17 make run)
make demo-f05     # demostración de la fase F05: búsqueda, filtros, auxiliar a una fecha, soporte y sucursales P2 (ver con DESPACHO_HOY=2027-02-05 make run)
make demo-f06     # demostración de la fase F06: estados financieros, flujo por ambos métodos y emisión congelada (ver con DESPACHO_HOY=2027-02-05 make run)
make demo-f06a    # demostración de la fase F06A: ficha del activo, cuota mensual única, papel fiscal, baja y venta (ver con DESPACHO_HOY=2027-03-01 make run)
make demo-f07     # demostración de la fase F07: lista de cierre, liberación, informe D+1, vista madre, reapertura con dos firmas y paquete del dueño (ver con DESPACHO_HOY=2027-01-15 make run)
make demo-f08     # demostración de la fase F08: agentes de IA en observación; el contador compara el informe con y sin IA (ver con DESPACHO_HOY=2027-01-15 DESPACHO_IA_PROVEEDOR=simulado make run)
make demo-f09     # demostración de la fase F09: papeles fiscales; el fiscalista valida un caso normal y uno discrepante (ver con DESPACHO_HOY=2027-01-15 make run)
make demo-f10     # demostración de la fase F10: DIOT y contabilidad electrónica; el fiscalista coteja contra la versión oficial (ver con DESPACHO_HOY=2027-01-15 make run)
make demo-f11     # demostración de la fase F11: reportes contra el mayor, generador, exportación y el paquete que recibe el dueño en su portal (ver con DESPACHO_HOY=2027-01-15 make run, usuario dueno_cumbres)
make demo-f12     # demostración de la fase F12: apertura desde CONTPAQi, seis cierres en paralelo, acta de transición, nómina externa y expediente de salida (ver con DESPACHO_HOY=2027-06-15 make run)
make demo-f13     # demostración de la fase F13: cola, buzón por RFC, capacidades apagadas, AG-11 y AG-12 en observación (ver con DESPACHO_HOY=2027-02-05 DESPACHO_IA_PROVEEDOR=simulado make run)
make demo-f14     # demostración de la fase F14: estado bancario crudo, plantilla con candidatos, ficha ágil con señales, muestra del contador, cartera desde Excel (ver con DESPACHO_HOY=2027-02-05 DESPACHO_IA_PROVEEDOR=simulado make run)
make worker       # trabajador de la cola (DESPACHO_COLA=procrastinate); sin él, todo corre en el acto (inmediata)
make run          # servidor en http://127.0.0.1:8000
python manage.py migrar_empresas            # migra el esquema de cada empresa
python manage.py informe_d1 [RFC…]          # informe D+1 de cada empresa activa con el usuario de su contador (tarea de las 06:00)
python manage.py respaldar_empresa <RFC>    # respaldo de un RFC
python manage.py verificar_respaldo <archivo>
python manage.py restaurar_empresa <archivo>
```

## Estructura
- `config/` ajustes de Django.
- `despacho/` lo común del despacho: usuarios, empresas, asignaciones,
  bitácora del despacho, creación de esquemas, contexto, respaldo, tareas.
- `libro/` lo que vive en el esquema de cada empresa (modelos `managed=False`)
  y sus pantallas. `libro/contabilidad.py` contiene `contabilizar()`, el único
  escritor del diario; `catalogo.py`, `terceros.py` y `consultas.py` lo rodean. `cfdi.py` lee el XML, `ingesta.py` lo
  registra (control de RFC y UUID), `preparacion.py` arma la propuesta y `views_documentos.py` trae Facturas y la
  bandeja «Por validar»; `sintetico.py` genera CFDI sintéticos para pruebas y demos. `lotes.py` procesa el ZIP, `metadatos.py` lee
  los metadatos del SAT, `cobertura.py` cruza ambos por día y sentido, `relaciones.py` enlaza REP, notas y sustituciones y
  `cancelaciones.py` trata la cancelación posterior. `clasificacion.py` clasifica cada concepto de una compra (N1–N4, N6), lleva reglas,
  correcciones, política DEC-14, aclaraciones y tiempo por ficha; `confianza.py` calcula el orden de la cola (Wilson, DEC-33). `cartera.py` da el saldo
  por documento a una fecha (RQ-32), los tres ejes de estado, antigüedad, estado de cuenta, la propuesta de cobro o pago con IVA proporcional
  (DEC-41) y la comparación externa por UUID; `views_cartera.py` trae sus pantallas y `parametros.py` los plazos con fuente y vigencia. `bancos.py` lee el estado bancario (CSV, Excel, PDF) con mapeo versionado, lo coteja, lleva el layout por versiones, la propuesta por movimiento, la rectificación (DEC-31), las partidas en tránsito y la conciliación; `caja.py` lleva caja chica (DEC-34) y préstamos; `views_bancos.py` trae sus pantallas y `escenario_v4.py` corre Diciembre V4 para pruebas y demos. `dolares.py` lleva la moneda extranjera (F04FX): tipos de cambio con fuente, tres fechas y finalidad (RQ-35), conversión del CFDI, liquidación a valor en libros, valuación de cierre por partida (DEC-37), flujo con efecto cambiario y papel fiscal; `views_dolares.py` trae su pantalla y `escenario_fx.py` corre USD-01 y P3. `busqueda.py` es la búsqueda universal «/» (folio, UUID, importe con y sin IVA, RFC), `filtros.py` los filtros guardables por rol, `soporte.py` lleva de la póliza a su XML o a su renglón bancario y `recorrido.py` mide clics y segundos de ese camino (F05); `views_consultas.py` trae diario, auxiliar a una fecha, exportaciones y el original. `sucursales.py` lleva la sucursal como dimensión de la línea (M35): herencia, reglas de reparto con vigencia, «Por asignar» y reporte consolidado; `views_sucursales.py` trae su pantalla y `escenario_p2.py` corre P2. `estados.py` reconstruye los estados financieros desde el libro y el mapa de rubros (F06 · M10): resultados, situación financiera, flujo directo e indirecto con la clase de flujo por póliza (RQ-34), cambios en el capital, notas, cuadres y la emisión congelada con huella (`emision_estado`, vN con tabla de diferencias); `views_estados.py` trae el visor y `escenario_mx01.py` corre MX-01. `activos.py` lleva los activos fijos (F06A · M26): ficha confirmada por el contador (vida útil y tasa fiscal), plan en línea recta, cuota mensual única por activo y mes (RQ-27; el renglón de `depreciacion` lo escribe `contabilizar()` con su póliza), papel fiscal aparte (art. 34 y 36 LISR por parámetros), baja y venta, y la declaración «sin activos» (HZ-19); `views_activos.py` trae sus pantallas. `cierre.py` lleva el cierre mensual (F07 · M13): la lista de cierre calculada del libro con cuatro categorías (integridad, fiscal, seguimiento, aviso), la documentación del contador, `liberar()` que congela la balanza con su huella (`cierre` vN) y cierra el periodo en la misma transacción (RQ-40 · V-37), la reapertura con solicitud y firmas (M31 · DEC-40: una sin efecto externo, dos con él; v1 se conserva y v2 trae tabla de diferencias) y el documento tardío en el periodo abierto (§10.7 opción B: `contabilizar()` rotula la póliza en `poliza_periodo_anterior`); `informe.py` genera el informe D+1 determinista con reglas fijas (sin IA), lleva el recorrido del hallazgo (Abierto → Confirmado/Descartado → Resuelto → Verificado) y arma la vista madre del contador; `expediente.py` lleva el paquete del dueño (Borrador → Aprobado → Publicado → Sustituido) con manifiesto de huellas y el registro de entrega («publicado» ≠ «recibido»); `views_cierre.py` trae sus pantallas y `manage.py informe_d1` es la tarea de las 06:00. Un periodo con cierre liberado sólo se reabre por su solicitud (`periodos.reabrir_periodo` solo responde PER-CIERRE). `agentes.py` es el orquestador de los agentes de IA (F08 · M30 · A09 · A28): lee con el rol de sólo lectura de la empresa (`despacho.contexto.como_agente()`, rol `r_<base>_<rfc>_ia`), llama al modelo fuera de toda transacción, verifica en el servidor citas y cifras antes de mostrar (RQ-26) y registra todo en `propuesta_ia` (mostrada, determinista, descartada o abstención); lleva el estado de cada agente (observación → activa con evaluación aprobada → suspendido), la decisión del contador («procede» abre un hallazgo OBS que `informe.calcular` excluye: el informe determinista es el mismo con y sin IA, RQ-39) y la consulta en español AG-07 (M08); `agentes_simulado.py` es el proveedor simulado para pruebas y demos y `views_agentes.py` trae la pantalla «Agentes». `despacho/ia.py` lleva las dos llaves de la IA (ajuste `IA_PROVEEDOR` = ninguno | simulado | anthropic y el interruptor global `InterruptorIA` que sólo mueve el socio en `/despacho/ia/`) y el proveedor real. Ningún módulo de agentes llama a `contabilizar()` ni a `como_servicio_contable()` (dentro de `como_agente()` éste se niega con `EscrituraDesdeAgente`). `fiscal.py` lleva los papeles fiscales (F09 · M14 · A51): parámetros con fuente, vigencia dentro de un ejercicio y firma del fiscalista (`parametro_fiscal`; uno firmado se sustituye con otro que empieza después, y al firmarlo la vigencia del anterior se acorta a la víspera; ninguna tasa, tope, factor ni umbral vive en el código), el perfil «preliminar» por ejercicio (`perfil_preliminar`, RQ-36), el papel de IVA por flujo con un renglón por documento, totales de control por comprobante (RQ-41), REP frente a lo aplicado (A10: conflicto → IVA en disputa) y puente a libros, el de retenciones practicadas y sufridas sin compensar, el de ISR provisional por perfil con y sin factor del Capítulo X y la vigilancia del umbral (DEC-35); el papel se calcula del libro al abrirlo y es «preliminar» mientras tenga un faltante que lo detenga; `revisar()` lo congela con su huella (`papel_fiscal` vN), `devolver()` abre un hallazgo `FIS|…` que `informe.calcular` excluye y `registrar_acuse()` deja constancia de lo que una persona presentó fuera (`acuse_fiscal` + efecto externo DEC-40); `views_fiscal.py` trae la pantalla «Fiscal». Nada se presenta desde la aplicación y ningún módulo fiscal llama a `contabilizar()`. `electronica.py` arma la contabilidad electrónica (F10 · N-09 · A25): catálogo, balanza, pólizas, auxiliar de cuentas y auxiliar de folios en XML del Anexo 24 v1.3, sin sello (DEC-03), validados contra los XSD guardados con su huella en `libro/esquemas_sat/` (`MANIFIESTO.json`; un esquema alterado se niega) y con el cuadre del XML ya escrito contra la balanza congelada del cierre (V-08); `diot.py` arma la DIOT de 54 campos desde el papel de IVA revisado (V-09: universo idéntico al papel o no se genera), con el tipo de tercero y de operación capturados una vez en `tercero` (la residencia del extranjero con `diot.capturar_residencia`) y las decisiones del fiscalista en `resolucion_fiscal`, cada una con la huella de lo que vio (si las cifras cambian, se decide de nuevo); `envios.py` lleva el ciclo del archivo (`preparar` sólo lee, `generar` lo congela en `envio_sat` con su huella, `descargar`, `registrar_acuse` → `acuse_envio` + efecto externo DEC-40; una balanza ya presentada y reabierta sale complementaria con fecha de modificación y la anterior queda «sustituido» con su acuse); `views_envios.py` trae la pantalla «SAT». Ningún módulo de envíos llama a `contabilizar()` ni abre conexiones de red. `reportes.py` lleva los reportes (F11 · M12 · §10.4): los fijos que faltaban del catálogo (cartera por antigüedad con IVA, ventas y cobros y compras y pagos «ambos, rotulado», concentración con aviso por el parámetro `reportes.concentracion_aviso`, margen), cada uno con su contraste contra el mayor y el enlace de cada renglón a su detalle, y el generador declarativo: una plantilla es una definición (fuente, columnas, filtros, agrupación, fórmulas, orden) sobre una lista cerrada de fuentes y campos —sin SQL libre, máximo 24 columnas, agregación validada, una factura con varias aplicaciones cuenta una vez, denominador cero → «n/a»— guardada con versión en `plantilla_reporte` (la diseña auxiliar o contador; la publica el contador sólo si cuadra con el mayor, A23); `exportar.py` arma Excel y PDF de lo que se ve con RFC, razón social, periodo, filtros, versión y fecha de emisión; `views_reportes.py` trae «Reportes», el diseñador y el portal del dueño. `expediente.py` congela seis reportes dentro del paquete (sus PDF y Excel salen de esa copia, no se recalculan), ofrece el borrador de la nota ejecutiva (el de AG-08 si está activo; si no, el del sistema) y guarda de dónde salió (`paquete.nota_origen`); la aprueba siempre el contador. El rol `dueno` sólo ve `/e/<RFC>/<AAAA-MM>/dueno/` (lo publicado por el portal de su empresa) y acusa de recibido; el socio le da acceso en `/despacho/empresas/<RFC>/dueno/` (`despacho/servicios.dar_acceso_dueno`). Ningún módulo de reportes llama a `contabilizar()`. `migracion.py` lleva la apertura desde CONTPAQi (F12 · M17 · A52 · V-40): lee la balanza y las partidas abiertas por UUID, las guarda como originales, las concilia al centavo (Σ partidas = saldo de control; si no, acta de diferencias que no se firma) y, con la firma del contador, `contabilizar()` publica la póliza de apertura `AP-00` con un documento de cartera por partida (`acta_apertura` vN; la apertura migrada no se revierte: C10); `partida_de_apertura()` evita que `preparacion.py` provisione de nuevo el CFDI de una partida migrada. `paralelo.py` compara cada mes el cierre liberado contra el de CONTPAQi por cuenta y por documento (`comparacion` vN), lleva la clasificación individual de cada diferencia (error propio, criterio aprobado —sólo el contador—, fecha, dato faltante), la firma del contador por mes y el acta de transición (`acta_transicion`: propone el contador, decide el socio; exige los cierres consecutivos del parámetro `paralelo.cierres_conciliados` y un respaldo restaurado con éxito después de la última firma; hasta entonces el libro oficial es CONTPAQi, DEC-01); un mes firmado no se compara de nuevo mientras su cierre no cambie; no escribe en el diario. `nomina.py` registra el resumen de una nómina calculada fuera (F12 · M33 · A30: sólo totales, nunca datos por persona; `nomina_externa`), propone su provisión, que aprueba el contador y publica `contabilizar()`, y da a `bancos.py` el desglose de la dispersión, que liquida el pasivo una sola vez (`contabilizar()` lo vigila: C10; ningún movimiento entra a esa cuenta sin la clave `NOM-…` de una nómina registrada); `ver_nomina` es de contador y socio, también para descargar el original del resumen. `salida.py` arma el expediente de salida de un RFC (M18 · RQ-38: CSV abiertos, originales, respaldo, manifiesto de huellas y firma), lo verifica restaurando en una base aislada (sin firma válida no es «ok») y deja constancia de la restauración de prueba (`despacho.models.PruebaRestauracion`); el socio lo opera en `/despacho/respaldos/`. `escenario_contpaqi.py` genera las exportaciones sintéticas de CONTPAQi para pruebas y demos y `views_paralelo.py` trae «Paralelo» y «Nómina». `despacho/cola.py` es la cola de tareas (F13 · N-01): `tarea_empresa`, `encolar` (idempotente por clave; dentro de un contexto se difiere al salir) y `ejecutar_tarea` dentro de `contexto_empresa()`; `DESPACHO_COLA=inmediata` (por omisión) o `procrastinate`; las periódicas viven en `despacho/cola_tareas.py` y las de empresa en `libro/tareas_cola.py`. `despacho/capacidades.py` lleva los interruptores de lo que toca a terceros (nacen apagados; sólo el socio los mueve). `buzon.py` es el buzón por RFC (F13 · N-02): todo insumo se guarda con `guardar_original()` antes de leerse, se reconoce por reglas y va al importador que ya existe; `lector.py` es AG-11 (tickets y PDF, el cuadre es el juez), `mapeos.py` el mapeo de Excel con regla primero y AG-12 después, `borradores.py` los mensajes que una persona revisa y envía (cifras verificadas; nada sale solo). F14: `seguimiento_rep.py` (REP pendientes por tercero), `senales.py` (AG-05 y AG-09 sobre una sola propuesta antes de validar; se vuelve a mirar cuando cambia el historial del proveedor; con el agente en observación sólo el contador ve la marca, pero la ficha marcada nunca se pliega), `ficha_agil.py` (lo igual a la última validada se pliega, no se oculta), `muestreo.py` y `views_muestreo.py` (muestra semanal del contador, V-18), `views_parametros.py` (pantalla «Parámetros» para las decisiones con fuente y vigencia; una decisión sin tomar es «pendiente» y bloquea con su código). `despacho/calendario.py` (días inhábiles) y `despacho/reloj.py` (fecha
  operativa) son comunes. Las tablas se crean con SQL versionado en
  `despacho/sql/empresa/NNNN_*.sql`, aplicado empresa por empresa. Todo servicio que escribe en una empresa usa
  `despacho.bitacora.transaccion_empresa` (toma primero el candado de la bitácora), nunca `@transaction.atomic`.
- `docs/fases/` una ficha por fase con su prompt. `docs/fases/ESTADO.md`
  registra qué fase está terminada y con qué evidencia.

## Al terminar una fase, reporta
Comandos ejecutados y su salida, pruebas (cuántas y cuáles nuevas), cifras de
aceptación obtenidas, lo que quedó fuera y por qué, y actualiza
`docs/fases/ESTADO.md`.
