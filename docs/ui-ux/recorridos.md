# Recorridos de operación

## Método y alcance

Chromium local mediante Playwright, con ventana de 1440 × 900 píxeles CSS y servidor Django en la misma máquina. Cada muestra comienza en la vista indicada con sesión activa, sin incluir la autenticación, la carga de datos ni la lectura humana. Los clics cuentan activaciones del usuario. El reloj monotónico mide la automatización hasta la navegación, aparición del destino o evento de descarga. Las demostraciones, PostgreSQL y los tests compartían CPU. Se usó una ejecución por recorrido y versión, con algunas repeticiones de verificación. Los tiempos varían con la carga y el caché.

Los casos usan datos sintéticos de la misma demostración, usuario, RFC y periodo. Los sellos de ejecución, folios técnicos y horas de un registro de auditoría pueden variar entre instalaciones. «Antes» corresponde al código entregado y «Después» al rediseño durante la fase de regresión. Se conservaron las acciones observadas en ambos. Las mediciones de una sola corrida, incluidas las más lentas, no permiten inferir ahorro de tiempo humano.

Recorrido y punto de partida | Caso y usuario | Acciones en ambas versiones | Antes (s) | Después (s)
---|---|---|---:|---:
Portafolio → Abrir Servicios Norte | F00 · francisco | 1 clic | 0.217 | 0.329
Inicio → Por validar | F00 · francisco | 1 clic | 0.280 | 0.250
Diario → Nueva póliza | F01 · aux_norte | 1 clic | 0.285 | 0.207
Ficha abierta → D-01 | F01V · aux_norte | Alt+V | 0.783 | 0.530
Detalle de factura → XML original | F02 · aux_norte | 1 clic | 0.269 | 0.370
Clientes → Cartera | F03A · francisco | 1 clic | 0.503 | 0.983
Proveedores → Cartera | F03A · francisco | 1 clic | 0.384 | 0.547
Bancos → Conciliación BBVA | F04 · francisco | 1 clic | 1.658 | 1.747
Balanza nivel 3 → XML | F05 · contador | 3 clics | 1.133 | 1.705
Balanza → búsqueda de V-101 | F05 · contador | /, V-101, Enter | 0.279 | 0.414
Vista madre → bloqueos de Cierre | F07 · contador | 1 clic | 2.370 | 2.692
Portal → descarga de Estados v2 | F11 · dueno_cumbres | 1 clic | 1.405 | 0.691

## Reproducción y resultados

- **F00, F01, F01V y F02** usan SNO2001019X1, diciembre de 2026. Abrir lleva a la empresa. El acceso de la barra a Por validar funciona también en modo consulta. Ins abre la captura desde el diario. F3 permite elegir cuenta y Tab avanza al Debe. Para validar se revisa la evidencia y el efecto de cada propuesta. Alt+V publica sólo la abierta. En F01V se verificó el POST y la llegada a D-01. El tiempo de revisar la propuesta y de atender una cola completa quedó sin medir.
- **F03A** usa SNO2001019X1, enero de 2027. Se partió de Terceros con el filtro cliente o proveedor y se activó el enlace original `ir_cartera`.
- **F04** usa MIC180522AB3, diciembre de 2026. Desde Bancos se abrió la conciliación de BBVA y se esperó a que la diferencia estuviera visible. El tiempo de conciliar partidas nuevas y aprobar una conciliación quedó sin medir.
- **F05 · A22** usa RCN1905153K7, enero de 2027. Abrir Balanza con `?nivel=3`, activar el medidor existente, abrir 102-01-001, primera póliza y vínculo de soporte. La preparación del medidor se excluye en ambas versiones. El medidor de la aplicación registró 3 clics y 1.1 s en origen, 3 clics y 1.8 s en la versión nueva. Ambos cumplen la meta de hasta 4 clics y menos de 60 s en este ejemplo. El reloj del servidor y el del navegador miden eventos diferentes.
- **F05 · A49** usa la lista `polizas/?cliente=TALLERES`. Al volver del detalle se recuperaron la URL, D-01 y la posición vertical de 250 px. La combinación Alt+← enviada por Playwright no provocó navegación en Chromium sin interfaz. Se comprobó el regreso con la operación Atrás del navegador. La combinación física queda sin confirmar. La búsqueda cronometrada empleó un folio. UUID, RFC e importe no se cronometraron.
- **F07** usa MIC180522AB3, enero de 2027. Desde Vista madre se abrió Cierre y se localizó el contador de cuatro bloqueos. No se midió la interpretación de la lista por un contador.
- **F11** usa MIC180522AB3, diciembre de 2026. La medición termina en el evento de descarga del PDF de estados del paquete v2. El acuse requiere otra acción explícita. No se cronometró la lectura del PDF.

Las muestras de escritorio no se extrapolan a móvil. En pantallas compactas el botón Menú abre la navegación y Escape la cierra. La ruta de cada operación conserva el contexto autorizado. La [galería](capturas/index.html) muestra las pantallas usadas y el [informe de regresión](qa-regresion.md) identifica las pruebas complementarias.
