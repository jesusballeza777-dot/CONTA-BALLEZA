# Automatización e IA: qué mejorar, en qué orden y por qué

**Simulación de un mes completo del despacho (enero 2027) · RCN1905153K7 · datos sintéticos**

Este documento responde a tres preguntas:

1. ¿Dónde se va el tiempo del auxiliar, del contador y del fiscalista cuando se lleva un mes real con el sistema?
2. ¿Qué se puede automatizar, con el sistema o con IA, sin romper las reglas de la biblia?
3. ¿En qué orden conviene hacerlo?

Para contestarlas no se razonó sobre el papel. Se operó un mes completo por las pantallas del sistema, rol por rol, y se anotó cada acción. Se generaron los archivos que una persona recibe o arma:

- estados bancarios
- layouts de la tesorería
- carteras del cliente
- vales de caja
- reporte de almacén
- cédulas de conciliación

También se bajaron auxiliares y reportes, se cerró el mes, se hicieron los papeles fiscales, la DIOT y la contabilidad electrónica, y se publicó el paquete del dueño.

No se cambió el código de la aplicación. Todo lo nuevo vive en `docs/analisis/`.

---

## 1. En una página

**El mes cuadró al centavo.** Hubo 389 pólizas en enero, y Debe = Haber = 9,718,517.65. Cuadraron también, contra el laboratorio GEN-VOL:

- CxC: 2,044,754.49
- CxP de los documentos del laboratorio: 1,185,357.86
- Inventario comprado: 1,182,794.74

BBVA y Banorte cuadran contra sus estados (diferencia 0.00). La caja chica quedó repuesta a 5,000.00. El cierre se liberó y el dueño acusó de recibido su paquete. Las comprobaciones salieron 16 de 16.

**Dónde se va el tiempo, en un mes estable por RFC** (modelo de pulsaciones y lectura, ±30 %):

| Rol | Min/mes por RFC | Fuera del sistema | RFC por persona (supuesto) | Horas/mes por persona | % de 140 h |
|---|---:|---:|---:|---:|---:|
| Auxiliar | 362 | 47 % | 5 | 30.2 | 22 % |
| Contador | 46 | 32 % | 15 | 11.6 | 8 % |
| Fiscalista | 80 | 73 % | 25 | 33.1 | 24 % |

### Tres conclusiones

1. **Preparar ya está automatizado; el costo está en decidir y en lo que pasa fuera del sistema.**
   - El 96 % de las fichas llegó lista: ventas, compras clasificadas por N1–N3 y cobros y pagos identificados por el layout. Sólo 14 de 389 pidieron elegir la cuenta o identificar el movimiento a mano.
   - Lo que pesa son dos cosas. Una, las 389 decisiones individuales del mes (unos 25 s cada una; 45 % del tiempo del auxiliar). Otra, el trabajo fuera del sistema: portal del SAT, banca en línea, Excel y correos con el cliente (47 % del auxiliar y 73 % del fiscalista).
2. **Las mejoras más rentables son deterministas, y varias ya las pide la biblia sin estar construidas:**
   - el layout «prellenado con candidatos» (M23)
   - la propuesta combinada PUE (DEC-38)
   - la conciliación en el catálogo de reportes (§10.4)
   - el muestreo del contador (V-18)
3. **La IA rinde más como segunda mirada y como redactora que como clasificador.**
   - Las reglas ya clasifican casi todo.
   - Con la IA en observación, AG-05 marcó 5 compras con una cuenta atípica para su proveedor (por ejemplo, un proveedor que siempre va a Inventario con un concepto en Combustibles). Pueden estar bien, pero nadie las miró al validar: aparecieron con el mes ya cerrado.
   - Lo valioso es mostrar esa señal **antes** de validar, y que la IA redacte lo que hoy se escribe a mano: correos de diferencias, solicitudes de REP, aclaraciones y seguimientos. Una persona los envía.

**Ahorro estimado.** Las mejoras P1 y P2 dentro del alcance actual liberan unos 189 min/mes por RFC del auxiliar. Son cerca de 40 % de su mes de referencia, o unas 15.7 h/mes para un auxiliar con 5 RFC (±30 %). Ninguna valida por lote, aplica pagos sola ni deja escribir a la IA.

### Las siete mejoras P1 (hacer ya)

| # | Mejora | Qué resuelve | Ahorro (min/mes/RFC) | Biblia |
|---|---|---|---:|---|
| 1 | **MA-01** Lector bancario tolerante y mapeo con pantalla | El estado tal como sale del banco se rechaza (BAN-FORMATO) y se «limpia» en Excel cada semana | 18.6 | Compatible |
| 2 | **MA-02** Layout prellenado con candidatos y confirmación del cliente | 93 % de los movimientos tiene un candidato único y correcto; hoy la tesorería busca cada factura | 27.8 | Lo prevé (M23) |
| 3 | **MA-04** Ficha ágil en «Por validar» | 389 decisiones al mes; se lee la ficha completa aunque sea igual a la anterior | 40.3 | Compatible |
| 4 | **MA-05** Anomalías de IA dentro de la ficha y muestreo del contador | 5 cuentas atípicas se vieron hasta después del cierre | riesgo | Lo prevé (V-18) |
| 5 | **MA-09** Cartera del cliente desde Excel y correo de diferencias redactado | La comparación sólo acepta CSV; las diferencias se explican a mano | 16.8 | Compatible |
| 6 | **MA-20** Seguimiento de REP pendientes | 1,600.00 de IVA diferido y 110.34 en disputa descubiertos hasta el papel fiscal | 9.0 | Compatible |
| 7 | **MA-08** Exportar la cédula de conciliación | Se calcula en pantalla pero se arma a mano en Excel | 27.0 | Lo prevé (§10.4) |

---

## 2. Cómo se simuló

**Empresa y volumen.** RCN1905153K7 (Refacciones del Centro Norte), con el mes de volumen de diseño del laboratorio GEN-VOL:

- 100 ventas (63 PPD, 37 PUE) y 150 compras (98 PPD, 52 PUE).
- 120 cobros y pagos en BBVA.
- 8 compras más con clave genérica 01010101 (jardinería, aire acondicionado, limpieza), para probar la clasificación manual.
- Los REP de cada parcialidad. Dos proveedores no lo emiten.
- Banorte, con un traspaso de BBVA, una comisión y un depósito sin referencia.
- Caja chica con 8 vales.
- Apertura al 31/12/2026: bancos 1,500,000 e inventario 1,600,000.

Al cerrar, el cliente manda su reporte de almacén y su relación de CxC y CxP.

**Las fallas del laboratorio se reprodujeron a propósito:**

| Falla | Qué pasó |
|---|---|
| F1 | V-037 llega dos veces; la segunda se reconoce sin efecto |
| F2 | Un XML de otra empresa en el lote se aísla con ING-RFC |
| F5 | La tesorería aplica MB-0201 a V-061 en lugar de V-062; layout v2 → rectificación aprobada por el contador |
| F6 | V-073 queda con 0.01 y no se cancela solo |
| F10 | El REP de V-090 ampara 5,000 y el banco aplicó 5,800 |

**Cómo se trabajó.** Hubo cuatro semanas de rutina más el cierre. Cada semana:

1. Se descargan del SAT XML y metadatos (fuera del sistema).
2. Se cargan los ZIP.
3. Se valida la bandeja ficha por ficha.
4. El contador aprueba las reglas nuevas.
5. Se baja e importa el estado de BBVA.
6. Se manda la plantilla a la tesorería y se carga su layout.
7. Se validan cobros y pagos.

Al cierre:

- se identifica a mano lo que el layout no cubre;
- se hacen la caja chica, la rectificación y las conciliaciones;
- se compara la cartera del cliente y se registra el costo de ventas;
- se bajan reportes;
- se emiten los estados y se libera el cierre;
- después vienen parámetros fiscales, papeles, DIOT, XML del SAT, acuses y el paquete del dueño.

Cada acción quedó en `simulacion_enero_2027/salida/bitacora_acciones.csv`, con rol, módulo, tarea, segundos y el mensaje que dio el sistema. Son 731 acciones.

**Tiempos.** No hay cronómetro: es un modelo de pulsaciones y lectura (por ejemplo: pantalla 2.5 s, clic 1.3 s, dato corto 4 s, texto 12 s, archivo 10 s; leer una ficha de venta 15 s, de compra N3 25 s, de cobro con layout 20 s, de clasificación manual 45 s). El trabajo fuera del sistema se anotó con minutos estimados:

- descarga del SAT: 6 min por sentido y semana;
- presentar la declaración: 30 min;
- armar una cédula: 15 min;
- correo de diferencias: 10 min.

Sirve para ver **dónde** se concentra el tiempo. Los absolutos llevan ±30 %. La biblia no fija metas de tiempo: las acuerda con tres meses de piloto (§17.4).

**IA.** Todo el mes se hizo con la IA apagada (regla 8: todo funciona sin IA). Al terminar, el socio la encendió en observación con el proveedor simulado y el contador corrió los agentes sobre el mes cerrado.

---

## 3. Lo que pasó en el mes y lo que estorbó

### Comprobantes

**Lo que salió bien.** Cargar ZIP y metadatos es rápido: 6 min/mes. El sistema:

- registró cada UUID una vez;
- reconoció el duplicado sin efecto;
- aisló el XML ajeno;
- dejó la cobertura «completa» por día y sentido.

**Lo que estorbó.**

- **La descarga del SAT es el bloque más grande fuera del sistema:** 8 descargas al mes, 48 min/RFC. Es manual por diseño (DEC-03, DEC-39).
- **Terceros nuevos:** 67 confirmados uno por uno en el primer mes.
- **Claves genéricas:** las 3 primeras compras con clave 01010101 llegaron «por clasificar» (N6). El auxiliar eligió la cuenta y propuso regla RFC + clave; el contador aprobó 3 reglas. Las 5 siguientes ya llegaron como N1.

### Por validar

- **Volumen:** 389 decisiones individuales (100 ventas, 158 compras, 120 cobros y pagos por layout, 11 movimientos identificados a mano). Unos 25 s por ficha y 162 min/mes por RFC: la mayor carga dentro del sistema.
- **Cómo llegó clasificada cada compra:**
  - N3 por ClaveProdServ: 146
  - N1 por regla: 5
  - N2 por historial: 4
  - corrección manual: 3
- **PUE:** los 89 documentos PUE se pagaron el mismo día. Cada uno costó dos decisiones (provisión y liquidación) porque no existe la propuesta combinada de DEC-38.

### Bancos

- **El estado tal como sale del banco se rechazó.** Traía título, «Titular» y la cuenta completa antes del encabezado (BAN-FORMATO). Cada semana hubo que borrar esos renglones en Excel. El «original» que se guarda ya no es el archivo del banco, lo que choca con el espíritu de la regla 5 (inmutabilidad). El mapeo versionado existe, pero `definir_mapeo` no tiene pantalla.
- **La plantilla del layout no trae candidatos**, aunque M23 la describe «prellenada con candidatos». Se midió, antes de recibir el layout, qué habría acertado un prellenado determinista:

  | Resultado del candidato | Movimientos | % |
  |---|---:|---:|
  | Único por importe exacto y correcto | 112 | 93.3 % |
  | Única factura abierta del tercero (importe distinto) y correcta | 2 | 1.7 % |
  | Empate: mismo tercero e importe | 3 | 2.5 % |
  | Sin candidato claro | 3 | 2.5 % |

  En MB-0201 el candidato del sistema habría sido V-062, el correcto. La tesorería puso V-061 y eso costó una rectificación.
- **Movimientos que no son cobros ni pagos:** 11 identificados a mano, uno por uno: comisiones e IVA de comisiones, el traspaso (las dos piernas), el fondeo y la reposición de caja, y el depósito sin referencia (aclaración ACL-0001, que el contador mandó a «por identificar»).
- **Conciliación:** las dos cuentas cuadran (0.00) y el contador las revisó. Pero el catálogo de reportes sólo enlaza a la pantalla (`reportes.py`, entrada «conciliacion»), así que la cédula se armó a mano en Excel: `papeles/Conciliacion_bancaria_*.xlsx`.

### Caja chica

Los 8 vales se capturan uno por uno. Después se propone el consumo, se valida, y la reposición entra con el retiro del banco. Tres vales no traían comprobante (comida, estacionamiento y taxis) y los otros cinco citan el folio del ticket. Como el vale no pide RFC ni UUID, el IVA de caja (216.00) quedó sin CFDI enlazado.

### Cartera

- **La comparación por UUID sólo acepta CSV:** hubo que convertir el Excel del cliente.
- **Resultados:**
  - Clientes: 54 coinciden y 2 con diferencia. V-005 es un cobro en tránsito del cliente. V-073 tiene 0.01. Queda además 1 renglón del cliente sin CFDI (V-101).
  - Proveedores: 85 coinciden y 2 que el cliente aún no captura (X-007 y X-008).
- **Diferencias:** se explicaron al cliente por correo, a mano.
- **Papeles:** las conciliaciones por UUID están en `papeles/Conciliacion_clientes_*.xlsx` y `papeles/Conciliacion_proveedores_*.xlsx`.

### Cierre

- **Estados detenidos por el costo de ventas.** Los estados no se emitieron hasta registrar el costo (EST-COSTO), y el paquete del dueño se detuvo por eso (EXP-2). El contador pidió el reporte de almacén y capturó la póliza manual de costo (2,176,000.00; margen bruto 32 % sobre ventas netas de 3,200,000.00). Esto está en la ruta crítica del cierre.
- **Lista de cierre:** 0 bloqueos y 2 seguimientos.
  - CxP vencidas: 8 documentos por 21,286.00, las compras PUE de clave genérica que no se pagaron.
  - Depósito por identificar: 3,000.00.
- **Pendientes fiscales:** REP de V-090, REP en conflicto con 110.34 de IVA en disputa, y perfil preliminar.

### Fiscal y DIOT

- **Parámetros:** el contador propuso los 12 del ejercicio y el fiscalista los firmó uno por uno.
- **Papel de IVA:** se detuvo por tres faltantes.
  - REP en conflicto de V-090.
  - C-141 y C-142 sin REP: 1,600.00 de IVA diferido por DEC-11.
  - 4 pólizas con IVA sin comprobante: caja chica 216.00 y comisiones 183.84.
- **ISR:** pidió los ingresos de los 12 meses previos, que no están en el sistema.
- **DIOT:**
  - hubo que clasificar 29 proveedores (tipo de tercero y de operación);
  - se detuvo por 4 renglones con IVA sin tercero (caja y comisiones);
  - se generó después de la decisión del fiscalista.
- **Presentación:** el catálogo y la balanza XML se generaron y validaron. Todo se presentó **fuera** del sistema (declaración: 30 min; DIOT, catálogo y balanza: 28 min) y los acuses se capturaron a mano.

### IA en observación (después del cierre)

| Agente | Qué dejó en enero |
|---|---|
| AG-05 | 5 cuentas atípicas. Ejemplo: PROVEEDOR 01 siempre va a 115-01-000 Inventario y un concepto suyo fue a 601-06-000 Combustibles. Ninguna se vio al validar |
| AG-09 | 5 asientos sin CFDI (caja chica y comisiones): lo mismo que detuvo el papel de IVA |
| AG-08 | Borrador de la nota ejecutiva |
| AG-04 | Se abstuvo: sin 6 meses de historia |
| AG-01, AG-02, AG-03, AG-10 | Sin casos: nada quedó por clasificar ni por identificar, y no hubo REP vencido |

El informe determinista fue el mismo con y sin IA (RQ-39).

---

## 4. Dónde se va el tiempo

**Bloques más grandes del mes estable** (min/mes por RFC):

| Rol | Módulo | Dentro | Fuera |
|---|---|---:|---:|
| Auxiliar | Por validar | 162.5 | — |
| Auxiliar | Bancos (banca en línea, limpiar el archivo, seguir a la tesorería) | 9.8 | 63.0 |
| Auxiliar | Comprobantes (descarga del SAT) | 6.1 | 48.0 |
| Auxiliar | Conciliación (cédula en Excel) | 2.1 | 30.0 |
| Auxiliar | Cartera (convertir a CSV, correos) | 4.7 | 28.0 |
| Fiscalista | Fiscal (declaración en el portal) | 15.0 | 30.0 |
| Fiscalista | SAT (DIOT, catálogo y balanza en el portal) | 1.7 | 28.0 |
| Contador | Costo de ventas (reporte de almacén) | 2.0 | 15.0 |

**Lectura de la tabla:**

- **El auxiliar** pasa casi la mitad de su tiempo modelado fuera del sistema, y la otra mitad decidiendo fichas que el sistema ya preparó bien. Las dos cosas se atacan de forma distinta. Lo de fuera se mete al sistema: lector bancario, prellenado, exportaciones, Excel directo. Lo de dentro se acelera sin quitar la decisión: ficha ágil y menos decisiones legítimas con DEC-38.
- **El fiscalista** casi no trabaja dentro: su tiempo es el portal del SAT. Lo que el sistema puede hacer es dejarle la captura lista y leer el acuse; presentar sigue siendo humano (DEC-03).
- **El contador** gasta poco en lo mecánico. Su valor está en revisar; por eso la mejora que más le sirve es de calidad (MA-05: señales antes de validar y muestreo), no de tiempo.
- **El primer mes de un cliente cuesta más:** hay que confirmar 67 terceros, clasificar 29 para la DIOT, aprobar las reglas iniciales y firmar 12 parámetros. En la simulación, el primer mes costó 39 min más por RFC que un mes estable: 12 del auxiliar, 21 del contador y 6 del fiscalista. MA-13, MA-14 y MA-18 lo reducen y conviene hacerlas antes de sumar clientes.

**Lo que el modelo no mide:** llamadas, esperas, casos difíciles y la persecución de insumos más allá de lo anotado. Con 5 RFC, el trabajo mecánico del auxiliar ocupa unas 30 h de 140. La capacidad real (SUP-05: 4 a 6 RFC) la deciden las excepciones y la comunicación con el cliente. Por eso varias mejoras apuntan a esa comunicación: MA-02, MA-09, MA-12 y MA-20.

---

## 5. Criterio de importancia

Cada mejora se calificó con cuatro cosas. Los pesos y los cortes son editables en la hoja «Supuestos» de la matriz.

1. **Ahorro de tiempo**, en minutos por mes y por RFC del rol que más lo siente. Viene de la bitácora más, cuando aplica, un volumen real que el laboratorio no reproduce; ese volumen está explicado en cada caso. Puntaje: <5 min → 1; 5–14 → 2; 15–29 → 3; 30–59 → 4; ≥60 → 5. Con 5 RFC por auxiliar, 15 min/RFC ya es más de una hora al mes por persona.
2. **Riesgo que reduce** (1–5): errores que llegan al libro, IVA no acreditable, trazabilidad del original, rectificaciones y reaperturas.
3. **Frecuencia y alcance** (1–5): cada semana o cada mes, cuántos roles y cuántos clientes.
4. **Esfuerzo** (1–5): de días (1) a más de tres meses o integración externa (5).

Con eso:

- **Importancia** = (2 × ahorro + 2 × riesgo + 1 × frecuencia) / 5.
- **Prioridad** = importancia × factor de esfuerzo (1.00, 0.90, 0.80, 0.65, 0.50).
- **Clases:** P1 ≥ 2.8 (hacer ya), P2 ≥ 2.2 (siguiente) y P3 el resto.

Además, cada mejora tiene su **compatibilidad con la biblia**:

| Compatibilidad | Qué significa |
|---|---|
| Lo prevé la biblia | Descrita en la biblia y aún no construida |
| Compatible | Cabe en las reglas tal como están |
| Requiere decisión | Antes decide el contador, el fiscalista o el socio |
| Fuera de alcance hoy | DEC-03, DEC-39 o SUP-04: decisión del socio y evaluación de seguridad |

Una mejora puede ser muy importante y quedar en P3 por esfuerzo o por alcance. Le pasa a la descarga del SAT: importancia 3.8, prioridad 1.9.

---

## 6. Las mejoras, en orden de prioridad

La matriz completa, con fórmulas, está en `simulacion_enero_2027/Matriz_mejoras_automatizacion.xlsx`, hoja «Mejoras».

| Orden | ID | Mejora | Clase | Ahorro min/mes/RFC | h/mes por persona | Rol | Biblia |
|---:|---|---|:-:|---:|---:|---|---|
| 1 | MA-01 | Lector bancario tolerante y mapeo con pantalla | P1 | 18.6 | 1.6 | Auxiliar | Compatible |
| 2 | MA-02 | Layout prellenado con candidatos y confirmación del cliente | P1 | 27.8 | 2.3 | Auxiliar | Lo prevé |
| 3 | MA-04 | Ficha ágil: sólo lo que cambia, teclado, «validar y abrir la siguiente» | P1 | 40.3 | 3.4 | Auxiliar | Compatible |
| 4 | MA-05 | Anomalías de IA dentro de la ficha y muestreo del contador | P1 | riesgo | — | Contador | Lo prevé |
| 5 | MA-09 | Cartera del cliente desde Excel y correo de diferencias | P1 | 16.8 | 1.4 | Auxiliar | Compatible |
| 6 | MA-20 | Seguimiento de REP pendientes | P1 | 9.0 | 0.8 | Auxiliar | Compatible |
| 7 | MA-08 | Exportar la cédula de conciliación | P1 | 27.0 | 2.3 | Auxiliar | Lo prevé |
| 8 | MA-07 | Ligar el CFDI de comisiones; RFC o UUID en cada vale | P2 | 7.0 | 2.9 | Fiscalista | Compatible |
| 9 | MA-15 | Hoja de captura de la declaración y lectura del acuse | P2 | 11.5 | 4.8 | Fiscalista | Compatible |
| 10 | MA-16 | Costo de ventas propuesto desde el reporte de almacén | P2 | 8.5 | 2.1 | Contador | Compatible |
| 11 | MA-03 | Propuesta combinada PUE (DEC-38) | P2 | 26.5 | 2.2 | Auxiliar | Lo prevé |
| 12 | MA-06 | Reglas de identificación bancaria | P2 | 15.7 | 1.3 | Auxiliar | Compatible |
| 13 | MA-17 | Expediente de papeles de trabajo en un clic | P2 | 6.9 | 0.6 | Auxiliar | Compatible |
| 14 | MA-19 | Cuenta sugerida por IA para claves genéricas (AG-01) | P3 | 5.7 | 0.5 | Auxiliar | Requiere decisión |
| 15 | MA-21 | Vales de caja chica desde Excel o foto | P3 | 14.0 | 1.2 | Auxiliar | Compatible |
| 16 | MA-10 | Descarga del SAT sin intervención del auxiliar | P3 | 44.7 | 3.7 | Auxiliar | Fuera de alcance hoy |
| 17 | MA-12 | Portal del cliente para insumos y aclaraciones | P3 | 13.2 | 1.1 | Auxiliar | Requiere decisión |
| 18 | MA-22 | «Mi día»: la cola del auxiliar a través de sus RFC | P3 | 6.1 | 0.5 | Auxiliar | Compatible |
| 19 | MA-11 | Recepción automática del estado bancario | P3 | 10.8 | 0.9 | Auxiliar | Fuera de alcance hoy |
| 20 | MA-13 | Tipo de tercero y operación DIOT sugeridos | P3 | alta: 5.9 | — | Contador | Compatible |
| 21 | MA-23 | Borradores de seguimiento y nota ejecutiva | P3 | 1.5 | 0.4 | Contador | Compatible |
| 22 | MA-14 | Parámetros fiscales del ejercicio por perfil | P3 | 1.1 | 0.5 | Fiscalista | Requiere decisión |
| 23 | MA-18 | Alta de terceros por lote | P3 | alta: 8.3 | — | Auxiliar | Requiere decisión |

«alta: …» son minutos que se ahorran una sola vez, al dar de alta un cliente. «h/mes por persona» multiplica por los RFC de la persona: auxiliar 5, contador 15 y fiscalista 25. Por eso las mejoras del fiscalista pesan más por persona que por RFC.

### P1 · Hacer ya

**MA-01 · Lector bancario tolerante y mapeo por banco con pantalla**

- *Hoy:* el estado de la banca en línea se rechaza por sus renglones de encabezado y se limpia en Excel cada semana. El archivo que queda como «original» ya no es el del banco.
- *Sistema:*
  - Encontrar el renglón de encabezado aunque haya renglones antes.
  - Leer titular, cuenta y periodo de esos renglones como metadatos, y cotejar la terminación con la cuenta dada de alta.
  - Dar pantalla al mapeo versionado. Lo aprueba el contador.
  - Guardar el archivo tal como lo dio el banco.
- *IA:* si un banco cambia de formato, un agente propone el mapeo y el servidor lo prueba (saldo inicial + abonos − cargos = saldo final) antes de mostrarlo. Lo aprueba el contador.
- *Biblia:* M07, regla 5, pregunta 4.

**MA-02 · Layout prellenado con candidatos y confirmación del cliente**

- *Hoy:* la plantilla sólo trae lo que dijo el banco. Medido antes del layout: 112 de 120 movimientos tenían un candidato único y correcto por importe exacto, y 2 más por ser la única factura abierta del tercero.
- *Sistema:*
  - Plantilla en Excel con una columna de candidato (folio, UUID y por qué: importe exacto, nombre o RFC del SPEI, referencia) y su estado: «único», «empate» o «sin candidato».
  - Nada se aplica hasta que el cliente confirma el renglón. La evidencia de esa confirmación es la pregunta 9 de la biblia.
  - Empates y «sin candidato» van arriba.
- *IA:* AG-02 ya existe en observación. Puntúa cuando el importe no es único (parcialidades que suman, nombre parecido, folio en la referencia) y se abstiene en empate.
- *Por qué P1:*
  - Quita la búsqueda a la tesorería.
  - Habría evitado la rectificación de MB-0201.
  - Cuando el cliente no manda layout, el despacho confirma con evidencia en lugar de buscar factura por factura.
- *Biblia:* M23 («prellenada con candidatos»), AG-02, DEC-32.

**MA-04 · Ficha ágil en «Por validar»**

- *Hoy:* 389 decisiones al mes por RFC, leídas completas aunque sean iguales a las anteriores.
- *Sistema:* para N1–N3 y aplicaciones de layout:
  - ficha compacta que resalta sólo lo que difiere de la última validada del mismo RFC y regla (cuenta, IVA, importe contra layout);
  - atajos de teclado y «validar y abrir la siguiente» (ya descrito en M05).
- *Regla que se cuida:* cada póliza sigue siendo una decisión con usuario, hora y huella de lo que se vio (FUNDADOR).
- *Condición:* va junto con MA-05 para que ir más rápido no aumente el riesgo de «aprobar sin revisar» (V-18).

**MA-05 · Anomalías de IA dentro de la ficha y muestreo del contador**

- *Hoy:* AG-05 vio 5 cuentas atípicas cuando el mes ya estaba cerrado. Pueden ser correctas; el punto es que la señal llegó tarde. El muestreo del contador que la biblia nombra como control de V-18 no está diseñado.
- *Sistema:*
  - Las marcas de AG-05 y AG-09 aparecen en la ficha **antes** de validar.
  - La ficha marcada sube en la cola: la confianza sólo ordena (DEC-33).
  - Muestreo semanal del contador: 5 % de lo validado, con más peso a terceros nuevos, cuentas atípicas y Wilson bajo.
  - El resultado alimenta la métrica «ajustes por cada 100 pólizas».
- *IA:* la misma de hoy (estadística + modelo, verificada en el servidor). Sólo observa.

**MA-09 · Cartera del cliente desde Excel y correo de diferencias**

- *Hoy:* el Excel del cliente se convierte a CSV a mano y las diferencias se explican por correo.
- *Sistema:*
  - Aceptar Excel con el mapeo recordado por cliente.
  - Clasificar cada diferencia con la tabla de la biblia: en tránsito, no registrada por ellos o por nosotros, importe distinto.
  - Programar la comparación semanal que pide §8.6.
- *IA:* AG-10 redacta el correo con la lista por UUID y la evidencia. Lo envía una persona.

**MA-20 · Seguimiento de REP pendientes**

- *Hoy:* 1,600.00 de IVA quedó diferido (C-141 y C-142 sin REP) y 110.34 en disputa (V-090). Se descubre en el papel fiscal, con el mes cerrado.
- *Sistema:* la lista «PPD cobradas sin REP» de los días 1 a 5 (ya está en el catálogo) se vuelve una tarea por tercero, con el IVA que está deteniendo y un recordatorio.
- *IA:* AG-10 redacta la solicitud al proveedor o la aclaración al cliente.

**MA-08 · Exportar la cédula de conciliación**

- *Hoy:* el sistema concilia, pero la cédula del expediente se arma en Excel: 15 min por cuenta.
- *Sistema:* exportarla como los demás reportes (RFC, razón social, periodo, versión, fecha, quién revisó y huella), con su detalle de tránsito, e incluirla en el expediente del cierre.
- *Por qué P1:* es lo más barato de la lista (esfuerzo 1) y la biblia ya la pone en el catálogo (§10.4: «Conciliación · contador, mensual»).

### P2 · Siguiente

| ID | Mejora | Hoy | Sistema | IA | Biblia |
|---|---|---|---|---|---|
| MA-07 | Ligar el CFDI de comisiones y pedir RFC o UUID en cada vale | 399.84 de IVA del mes sin comprobante y la DIOT detenida por «sin tercero» | Ligar el CFDI mensual de comisiones del banco con sus movimientos; cruzar cada vale con los CFDI recibidos (RFC + importe + fecha) | Lectura del ticket o PDF; el sistema coteja con el CFDI | — |
| MA-15 | Hoja de captura de la declaración y lectura del acuse | La declaración se captura copiando del papel y los acuses se teclean | Cifras en el orden del formulario, con cuadres; al subir el PDF del acuse se leen folio, fecha e importe y se cotejan contra el papel revisado | — | Nada se presenta desde la aplicación (DEC-03) |
| MA-16 | Costo de ventas desde el reporte de almacén | Sin costo no hay estados ni paquete | Cargar el reporte (Excel con mapeo) y preparar la propuesta periódica: inicial + entradas − final, con el cotejo contra el 115; la valida el contador | — | — |
| MA-03 | Propuesta combinada PUE | Cada PUE son dos decisiones (89 al mes en el laboratorio) | Si el CFDI PUE y su renglón de layout llegan en la misma corrida D+1: una sola propuesta (provisión + liquidación, IVA directo a 208/118) con una sola validación. Si no, como hoy | — | DEC-38: «si es el mismo día, propuesta combinada»; valida contador |
| MA-06 | Reglas de identificación bancaria | Comisiones, IVA, traspasos y caja se identifican uno por uno | Reglas por concepto del banco con versión y aprobación del contador; traspasos emparejados por importe y fecha ±1 día hábil, con las dos piernas propuestas. Cada movimiento se sigue validando | Sugiere la regla para un concepto nuevo | — |
| MA-17 | Expediente de papeles de trabajo en un clic | — | Un ZIP del periodo con balanza, auxiliares de toda cuenta con movimiento, conciliaciones, cartera y reportes, con manifiesto de huellas | — | — |

### P3 · Después o con decisión previa

**Las que necesitan una decisión antes de construirse:**

- **MA-10 · Descarga del SAT.** Es el bloque más grande fuera del sistema (importancia 3.8).
  - Paso 1, sin riesgo: un solo ZIP con el sentido deducido del RFC; buzón por RFC.
  - Paso 2: descarga masiva con la e.firma **bajo control del cliente** (en su equipo o en un servicio que él contrata), nunca guardada por el despacho.
  - Requiere decisión del socio y evaluación de seguridad (DEC-03, DEC-39, V-14).
- **MA-12 · Portal del cliente para insumos y aclaraciones.** Habilita MA-02, MA-09, MA-16, MA-20 y MA-21. Antes hay que contestar la pregunta 9 (qué evidencia vale como confirmación).
- **MA-11 · Recepción automática del estado bancario.** Buzón por correo o SFTP primero, y conexión con el banco cuando esté definido el banco del piloto (SUP-04).
- **MA-19 · AG-01 para claves genéricas.** Activarlo exige la evaluación con casos dictaminados del piloto.

**Las que pesan sobre todo al dar de alta un cliente:**

- MA-13 · tipo de tercero y de operación DIOT sugeridos.
- MA-18 · terceros por lote.
- MA-14 · parámetros del ejercicio por perfil para todas las empresas. Con 25 RFC son 300 propuestas y 300 firmas cada enero.

**El resto:**

- MA-21 · vales desde Excel o foto.
- MA-22 · «Mi día» a través de los RFC, calculado dentro de cada esquema (DEC-19).
- MA-23 · borradores de seguimiento con AG-08.

---

## 7. IA: dónde sí y con qué límites

**Qué hace la IA en estas propuestas:**

- Sólo **propone y redacta**.
- Lee con el rol de sólo lectura de la empresa.
- Cada cifra y cada cita se verifican en el servidor antes de mostrarse (RQ-26).
- Se abstiene cuando no tiene base.
- Nada se activa sin evaluación.
- Todo funciona igual con la IA apagada.

| Agente | Modo hoy | En la simulación | Propuesta |
|---|---|---|---|
| AG-01 · cuenta por concepto (N5) | Observación | Sin casos | MA-19: sugerencia dentro de la ficha N6; activar tras evaluación |
| AG-02 · candidatos de aplicación | Observación | Sin casos (layout completo) | MA-02: puntuar candidatos para prellenar el layout; abstenerse en empate |
| AG-03 · revisión fiscal | Observación | Sin casos | Redactar el memo de revisión del papel con cifras deterministas; nunca calcular |
| AG-04 · variaciones de balanza | Observación | Abstención (<6 meses) | Con la apertura desde CONTPAQi (F12) puede tener historia desde el primer mes |
| AG-05 · anomalías | Observación | **5 cuentas atípicas**, después del cierre | MA-05: señal dentro de la ficha antes de validar y base del muestreo |
| AG-06 · lista de cierre | Determinista | 2 seguimientos, 0 bloqueos | MA-23: proponer el texto de cada seguimiento |
| AG-07 · búsqueda | Observación | No se usó | Preguntas del dueño en su portal, con citas a lo publicado |
| AG-08 · nota ejecutiva | Observación | 1 borrador | MA-23; aprueba el contador |
| AG-09 · asientos sin CFDI | Determinista | **5 asientos** (caja y comisiones) | MA-07: ligar el CFDI de comisiones y el de cada vale |
| AG-10 · aclaraciones | Observación | Sin casos | MA-09, MA-12 y MA-20: correos de diferencias, aclaraciones y REP; los envía una persona |
| Nuevo · lector de documentos | — | — | Estado en PDF escaneado, ticket, acuse del SAT, reporte de almacén. Extrae y el servidor verifica el cuadre antes de mostrar |
| Nuevo · asistente de mapeo | — | — | MA-01 y MA-09: propone el mapeo de un Excel nuevo; sólo se muestra si cuadra |

**Cómo se evalúa antes de activar.** La biblia pide casos dictaminados del piloto. Las métricas que ya propone sirven para medir a la IA:

- «propuestas aceptadas sin editar»
- «hallazgos confirmados y falsas alarmas»
- «ajustes por cada 100 pólizas»

Un agente pasa de observación a activo sólo con su evaluación aprobada, y se suspende si las falsas alarmas suben.

---

## 8. Lo que no recomiendo, aunque ahorraría tiempo

| Idea | Por qué tienta | Con qué choca | En su lugar |
|---|---|---|---|
| «Validar todas» o por lote | Quitaría casi todas las 389 decisiones | FUNDADOR «1 póliza = 1 decisión»; V-03 | MA-03 (menos decisiones legítimas) y MA-04 (decisiones más rápidas) |
| Aplicar cobros solos cuando el importe es único | 93 % de los candidatos eran únicos y correctos | M23: el sistema nunca elige la factura | MA-02: prellenar y que el cliente confirme |
| Autonomía de una regla tras N aciertos | Sacaría fichas N1 de la cola | V-03 (retirada); DEC-33: la confianza sólo ordena | MA-04 + MA-05 |
| Absorber diferencias de centavos | V-073 queda con 0.01 | F6; decisión 10 (tolerancia y quién la aprueba) | Regla de tolerancia aprobada, con su póliza propuesta |
| Que la IA calcule impuestos o decida faltantes | Cerraría papeles más rápido | AG-03: el modelo sólo redacta; regla 8 | MA-15 y MA-20 |
| Guardar la e.firma o la contraseña del SAT | Automatizaría descarga y presentación | DEC-03; DEC-39 | MA-10 con la e.firma bajo control del cliente |
| Presentar al SAT desde la aplicación | Ahorraría la captura | DEC-03; regla 10 | MA-15 |
| Ejecutar pagos o timbrar | Cerraría CxP y REP | Regla 10 | MA-20 |
| Dar escritura al rol de IA | La IA dejaría la póliza lista | Reglas 1 y 8 | Los agentes proponen; la persona decide en la ficha |

---

## 9. Hoja de ruta sugerida

**Ola 1 · 3 a 5 semanas · P1, todo determinista salvo MA-05:**

1. MA-08, la cédula de conciliación. Días; mismo patrón de exportación que los demás reportes.
2. MA-01, el lector bancario tolerante y la pantalla del mapeo.
3. MA-02, la plantilla en Excel con candidatos y la columna «confirma».
4. MA-09, la cartera desde Excel, y MA-20, la lista de REP convertida en tareas.
5. MA-04 junto con MA-05: ficha ágil con las señales de AG-05 y AG-09 y el muestreo del contador.

**Ola 2 · P2:**

- MA-03 (DEC-38)
- MA-06
- MA-07
- MA-15
- MA-16
- MA-17

**Ola 3 · con decisión previa:**

- MA-12, el portal del cliente.
- MA-10, la descarga del SAT con evaluación de seguridad.
- MA-11, los bancos.
- La activación de AG-01 y AG-10 tras su evaluación.

**Decisiones que hay que tomar** (quién decide):

- **Contador:**
  - Evidencia mínima de la confirmación del cliente en el layout (pregunta 9). Necesaria para MA-02 y MA-12.
  - Porcentaje y criterio del muestreo (V-18). Necesario para MA-05.
  - Tolerancia de redondeo por documento (decisión 10).
- **Fiscalista:**
  - Si un juego de parámetros del ejercicio se firma una vez por empresa (MA-14).
  - Qué hacer con el IVA de comisiones sin CFDI mientras llega el del banco (MA-07).
- **Socio:** descarga del SAT y conexión bancaria (MA-10 y MA-11), con su evaluación de seguridad.

---

## 10. Limitaciones

- **Datos sintéticos.**
  - Los conceptos SPEI traen el nombre completo del tercero; un banco real lo trunca o abrevia, así que el 93 % del prellenado es un techo optimista. Aun así, un importe con centavos suele ser único.
  - Las comisiones, los vales y las claves genéricas del laboratorio son pocas. El volumen real se agregó como «minutos adicionales», explicados en cada mejora.
- **Tiempos modelados, no cronometrados (±30 %).** No incluyen llamadas, esperas ni casos difíciles. La biblia pide medirlos en el piloto: minutos por póliza válida, clics y segundos al soporte.
- **Una sola empresa y un solo mes.** El primer mes incluye el alta (terceros, reglas, parámetros); el «mes estable» lo descuenta, pero no se simuló un segundo mes.
- **Supuestos agregados al laboratorio:**
  - el inventario inicial (1,600,000);
  - el costo de lo vendido (68 % de las ventas netas, según el reporte de almacén sintético);
  - las diferencias de la cartera del cliente;
  - los RFC por persona (5, 15 y 25).
- **La IA corrió con el proveedor simulado.** Se midió qué casos genera cada agente, pero no la calidad de un modelo real.

---

## 11. Archivos

Todo está bajo `docs/analisis/simulacion_enero_2027/`.

| Archivo | Qué es |
|---|---|
| `Matriz_mejoras_automatizacion.xlsx` | Matriz con fórmulas. Hojas: Mejoras, Ahorro por rol, Tiempo por rol, Tiempo por módulo, Prellenado layout, IA, No recomendadas, Hallazgos, Supuestos (editables), Periodicidad y Bitácora |
| `resumen_analisis.json` | Las mismas cifras calculadas en Python (se comprobó que coinciden con el Excel recalculado) |
| `../Mejoras_automatizacion_IA.pdf` | Versión corta en PDF: contexto y las 23 mejoras con su detalle (la arma `pdf_mejoras.py`) |
| `salida/bitacora_acciones.csv` | Las 731 acciones del mes |
| `salida/medidas.json` | Cifras, comprobaciones, hallazgos, faltantes fiscales, lista de cierre e IA |
| `salida/insumos/` | Lo que llega del cliente y del SAT: ZIP de CFDI y metadatos por semana; estados BBVA tal como salen del banco y «limpios»; layouts de la tesorería v1 y v2; CxC y CxP del cliente; vales; reporte de almacén |
| `salida/papeles/` | Lo que arma el despacho: cédulas de conciliación de BBVA y Banorte, y conciliación de clientes y proveedores por UUID (con fórmulas) |
| `salida/reportes/` | Lo que se baja del sistema: balanza, diario, originales, 11 auxiliares, estados de cuenta, 7 reportes en Excel y PDF, plantillas del layout, DIOT, y catálogo y balanza XML |
| `simular.py` | El simulador (sólo corre contra una base cuyo nombre empieza con `sim_`) |
| `analizar.py` | Arma la matriz y el resumen a partir de la bitácora |

## 12. Cómo repetirlo

```bash
export PGPASSWORD=despacho
dropdb -h localhost -U despacho --if-exists sim_enero
createdb -h localhost -U despacho sim_enero      # base desechable: el simulador se niega si el nombre no empieza con «sim_»
mkdir -p /tmp/sim/o /tmp/sim/r                   # originales y respaldos desechables
DB_NAME=sim_enero ORIGINALES_DIR=/tmp/sim/o RESPALDOS_DIR=/tmp/sim/r DESPACHO_HOY=2027-02-05 DESPACHO_IA_PROVEEDOR=ninguno \
  python3 docs/analisis/simulacion_enero_2027/simular.py docs/analisis/simulacion_enero_2027/salida
python3 docs/analisis/simulacion_enero_2027/analizar.py   # matriz y resumen a partir de salida/
```

Tarda unos 100 segundos. Una corrida nueva da las mismas cifras y los mismos tiempos modelados. Si no se da carpeta, escribe en `simulacion_enero_2027/salida/`.
