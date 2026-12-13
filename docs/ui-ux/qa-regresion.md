# Regresión de interfaz · CONTA-BALLEZA

[Galería local](capturas/index.html) · [Recorridos con mediciones](recorridos.md) · [Registro de fases](registro-fases.md) · [Inventario original](inventario.json) · [Menú y permisos](mapa-navegacion.md)

## Resultado reproducible

Control | Referencia | Rediseño
---|---:|---:
`python manage.py check` | 0 incidencias | 0 incidencias
`make test` | 694 aprobadas en 2243.334 s | 701 aprobadas en 1978.599 s
Demostraciones completas | 17 de 17 | 17 de 17
Comprobaciones de demostración | 817 de 817 | 817 de 817

Se usaron Python 3.12, Django 5.2.20, PostgreSQL 16.2 con utilidades de respaldo y Chromium 156 en Linux. El clúster local de prueba usó un socket privado y el puerto 55435. Se separaron bases de datos, carpetas de originales y respaldos. El ZIP de entrada se preservó. La suite original comenzó antes del rediseño y se ejecutó en un árbol separado de las ediciones de plantillas. Las capturas de origen usan la hoja de estilos original. Los datos son de demostración, sin credenciales reales ni publicación externa. Playwright y la lectura de PDF se usaron sólo durante el desarrollo.

Se conservaron los 694 casos de origen. Las siete pruebas nuevas en [test_presentacion.py](../../libro/tests/test_presentacion.py) ejercitan las variantes por rol y la selección activa, el portal y el acceso directo rechazado, la equivalencia de 404, captura y F3, filtros y exportación, salida con CSRF y credenciales incorrectas. También verifican unicidad de ID y presencia de tokens en los formularios de las páginas muestreadas.

## Demostraciones ejecutadas

Cada fila indica el objetivo de Make, la fecha de DESPACHO_HOY en la revisión y el número de comprobaciones aceptadas por los comandos del proyecto. Se abrió la aplicación con los casos de cada demostración. F08 utilizó el proveedor simulado y las demás, ninguno. La fecha del reloj del sistema en la bitácora puede diferir de la fecha simulada.

Objetivo | Fecha | Antes | Después | Valores cotejados | Cobertura de pantalla
---|---|---:|---:|---:|---
`make demo-f00` | 2026-12-10 | 33/33 | 33/33 | 0 | Acceso, portafolio, Inicio, Originales, administración y errores
`make demo-f01` | 2026-12-10 | 42/42 | 42/42 | 62 | Diario, captura, Cuentas y F3
`make demo-f01v` | 2026-12-10 | 45/45 | 45/45 | 68 | Propuesta de venta y validación de D-01
`make demo-f02` | 2026-12-10 | 51/51 | 51/51 | 15 | Facturas, ficha, XML y recarga
`make demo-f03` | 2026-12-10 | 39/39 | 39/39 | 37 | Por validar, cola, edición y reglas
`make demo-f03a` | 2027-02-05 | 55/55 | 55/55 | 142 | Clientes, proveedores, cartera y estado de cuenta
`make demo-f04` | 2027-01-08 | 45/45 | 45/45 | 77 | Bancos, caja, conciliación, cuenta, movimiento y rectificación
`make demo-f04fx` | 2027-02-17 | 35/35 | 35/35 | 191 | Dólares y valuación
`make demo-f05` | 2027-02-05 | 57/57 | 57/57 | 85 | Balanza, Auxiliares, sucursales, diario filtrado, búsqueda y Bitácora
`make demo-f06` | 2027-02-05 | 54/54 | 54/54 | 206 | Estados financieros
`make demo-f06a` | 2027-03-01 | 42/42 | 42/42 | 87 | Activos y detalle de AF-001
`make demo-f07` | 2027-01-15 | 65/65 | 65/65 | 80 | Vista madre, cierre, expediente, paquete y hallazgos
`make demo-f08` | 2027-01-15 | 46/46 | 46/46 | 25 | Agentes
`make demo-f09` | 2027-01-15 | 51/51 | 51/51 | 83 | Fiscal, IVA, ISR y retenciones
`make demo-f10` | 2027-01-15 | 48/48 | 48/48 | 45 | SAT y DIOT
`make demo-f11` | 2027-01-15 | 58/58 | 58/58 | 83 | Reportes, diseñador, reporte y portal del dueño
`make demo-f12` | 2027-06-15 | 51/51 | 51/51 | 34 | Paralelo, mes y nómina externa

Los resultados contables se contrastaron con las aserciones y cifras de los escenarios originales, incluidos importes al centavo. Para cada par de salidas de consola se extrajo en orden la secuencia de valores con dos decimales. Coincidieron las 1,320 apariciones, incluidas repeticiones. La columna de valores cotejados cuenta estas apariciones, separadas de los controles de las demos. Se usó la expresión regular de Python `(?<![\w.,])[-+−(]?\d+(?:,\d{3})*\.\d\d(?![\w.%])`. La comparación sólo abarca los valores impresos que cumplen el patrón.

Por ejemplo, la conciliación muestra 16,334.00 del banco, 4,640.00 en tránsito, 11,694.00 en libros y 0.00 de diferencia. La publicación F01V dio D-01 en ambas ejecuciones. Los archivos con sellos, identificadores de auditoría o fecha de ejecución no se compararon byte por byte.

## Operación y permisos

- **Acceso.** Se recorrieron las vistas de francisco, contador, fiscal, aux_norte y dueno_cumbres, además de la sesión sin autenticar. Se verificó el 403 del socio en Bitácora y el 403 del dueño al pedir Balanza. Como auxiliar, el RFC sin asignación y el inexistente dieron un 404 con el mismo contenido. Se verificó la respuesta 503 simulando un esquema desactualizado sólo en el proceso de prueba. No se desactualizó un esquema real.
- **Contexto.** Con la misma sesión y dos pestañas se buscó D-01 en RCN1905153K7 y SNO2001019X1. Se verificaron 25 y 24 enlaces de empresa respectivamente, cada uno con el RFC de su pestaña. El servidor mantiene la autorización. No se agregó almacenamiento de estado.
- **Captura.** Ins abre la captura. F3 consultó 601-02-000 por HTMX, flecha y Enter seleccionaron la cuenta y Tab llegó al Debe. Con 100.01 y 100.00, la diferencia de 0.01 impidió revisar. Al cuadrar en 100.01, Alt+V abrió la ficha. Alt+E conservó la captura y se volvió a revisar antes de publicar D-03. La validación envió csrfmiddlewaretoken, propuesta, clave y huella_vista a la acción original.
- **Propuestas.** En F01V Alt+V envió el mismo POST antes y después con csrfmiddlewaretoken, propuesta_id, huella_vista y abierta. Ambas respuestas redirigieron con 302. En F03 Alt+E enfocó cuenta_0 y Alt+A enfocó pregunta. Dos activaciones consecutivas de Validar en el mismo turno del navegador generaron una solicitud POST y una sola publicación, D-12. Volver a cargar V-001.xml en F02 dio duplicado con cero efectos. Las comprobaciones de rechazo, huella desactualizada, idempotencia, cambios de versión y cierre se complementan con la suite original, incluidos test_contabilizar, test_cierre y test_expediente.
- **Consulta.** Se verificaron búsqueda con /, selección de fila y regreso, CSV con filtro TALLERES, navegación a XML, cuenta, tercero, ficha, rectificación MB-01 y expediente. El mes cerrado mostró C03 sin acción Nueva y el abierto mostró cuatro bloqueos. El portal del dueño carece de menú interno. Se descargó el PDF de estados v2 y se registró el acuse mediante su botón separado.
- **Teclado.** Tab y Enter en el enlace de salto enfocaron el contenido. Se comprobó el retroceso con Shift+Tab, el menú compacto con foco en el módulo activo y Escape con retorno al botón. Sin JavaScript se recorrió Facturas y se cerró la sesión por POST. Los atajos, centavos interactivos y F3 requieren los scripts correspondientes.

## Calidad visual y rendimiento

- Se compilaron 69 plantillas, incluidos nueve parciales. El inventario de origen conserva 129 rutas y 162 formularios de código. La comparación con el resultado incluyó atributos de envío, condiciones, variables, includes, IDs, destinos, HTMX, CSRF y scripts. El cambio deliberado de Salir convierte tres variantes de ancla `#` en un botón nativo asociado al mismo formulario. Se conservaron las rutas reales. Se comprobaron los archivos del motor, scripts previos, pruebas originales, permisos, migraciones, dependencias y configuración contra el ZIP.
- El barrido con Chromium incluyó 1920 × 1080, 1440 × 900, 1280 × 800, 768 × 1024, 390 × 844, 320 × 680 y 720 × 450. En 57 cargas de página, incluidas variantes por rol y vistas de error, se comprobó el ancho del documento y se revisaron controles visibles, ID repetidos y navegación. Se repitió el barrido de detalles desplegados a 1440, 1280, 390 y 320. En Portafolio y Portal, los encabezados de tabla se reservan para tecnología de asistencia en la disposición móvil. Los importes y controles siguen visibles. Las tablas anchas tienen desplazamiento local. En Balanza, zoom real del 200 % dio 1440 px exteriores, 720 px CSS interiores y ancho del documento de 720 px.
- La inspección visual de escritorio, móvil e impresión complementó las mediciones de tamaño y las pruebas. Se incluyen 22 pares a 1440 × 900 y ejemplos adicionales de móvil, 1280, ampliación, errores, F3 y primera hoja impresa. Se compararon roles, RFC, periodo y casos. Las capturas de referencia muestran el comienzo de la página, incluso si el foco inicial desplaza la ventana. En la copia integrada se midió el foco a 1440, 1280, 768, 390 y 320 px. La referencia y el botón Validar estuvieron en la ventana y los saltos a origen y filtros quedaron por debajo de la barra fija. [Ver el foco real a 390 px](capturas/index.html).
- Impresión web a PDF en A4 horizontal. Balanza y Vista madre dieron dos páginas cada una, Cierre cuatro, Fiscal tres y Portal tres en el estado probado. La primera página contenía el RFC, sin menú interno. Los exportadores de datos y paquetes congelados permanecen intactos.
- Se calcularon 22 pares representativos de contraste en el [sistema de diseño](sistema-diseno.md). Se revisaron objetivos de botones y campos, foco, etiquetas y mensajes. No hubo excepciones JavaScript ni solicitudes a servicios externos en el recorrido observado. Se registró la petición automática de Chromium a /favicon.ico con 404, también presente en origen.
- Mediciones de Inicio en F00, socio, sin compresión y sin contar favicon. El HTML incluye los SVG. El incremento total de 26,080 bytes incluye la diferencia completa de HTML para no subestimar el peso de los iconos. La pantalla no carga HTMX.

Recurso | Antes en bytes | Después en bytes
---|---:|---:
HTML de Inicio | 4,141 | 9,134
app.css | 7,396 | 27,036
consulta.js | 3,134 | 3,134
marco.js | 0 | 1,447
**Total** | **14,671** | **40,751**
Peticiones con documento | 3 | 4

Se compararon solicitudes GET repetidas con sesión autenticada mediante CaptureQueriesContext, con la misma base para cada par. Las ocho mediciones dieron el mismo número de consultas en ambas versiones. Portafolio 7, Inicio 18, Por validar 46, Balanza nivel 3 32, Pólizas filtradas 21, Cierre 262, Vista madre 100 y Reportes 16. El recuento de Cierre ya era alto en origen. El alcance visual excluyó la optimización de ese cálculo.

## Incidencias y límites

La primera pasada de F03 falló porque un atributo añadido después de id en el encabezado de la ficha rompía un fragmento de HTML literal. Se reordenó el atributo y se repitió la demo en una base limpia. La primera versión de la prueba nueva de filtros esperaba 102 donde la vista devuelve la cuenta normalizada 102-00-000. Se corrigió la expectativa de esa prueba nueva y se reinició la suite. Se respetaron todas las aserciones previas.

Se corrigieron el desbordamiento del portafolio en móvil, las etiquetas de campos, el espacio de las insignias a 1280, la estructura de un formulario del portal y la orientación al recibir foco la acción de validar. La medición de retorno usa Atrás, porque el atajo Alt+← no produjo navegación en Chromium automatizado. La suite cubre más ramas que la revisión visual. No se accionó manualmente cada combinación de los 162 formularios ni se probó cada exportación en cada rol. No hubo pruebas con usuarios finales, lector de pantalla, navegador distinto de Chromium, hardware móvil ni impresora física. La evidencia no constituye certificación WCAG ni validación para desplegar en producción.

## Arranque local

Usar Python 3.12 o posterior y PostgreSQL 16 con pg_dump y pg_restore. En una instalación local nueva de desarrollo se puede usar la configuración de [README](../../README.md). Como administrador de PostgreSQL, crear el rol y base sólo si no existen.

```sql
CREATE ROLE despacho LOGIN PASSWORD 'despacho' CREATEROLE CREATEDB;
CREATE DATABASE despacho OWNER despacho;
```

Desde el directorio que contiene manage.py, una vez comprobadas las variables DB_NAME, DB_HOST, DB_USER, DB_PORT y DB_PASSWORD y las rutas de originales y respaldos, ejecutar en Bash con un entorno virtual de desarrollo.

```bash
python3 -m venv .venv
source .venv/bin/activate
make setup
python manage.py check
make test
make demo-f03
DESPACHO_HOY=2026-12-10 make run
```

Entrar en http://127.0.0.1:8000 con `aux_norte` y `demo1234`, sólo en la demostración local. Abrir Servicios Norte y Por validar. Las demos reinician datos. Usar una base y almacenamiento desechables. Para cada otro caso, ejecutar por separado el objetivo de la tabla y arrancar con la fecha indicada. En F08 usar también `DESPACHO_IA_PROVEEDOR=simulado`. El archivo [capturas/index.html](capturas/index.html) se abre en local sin iniciar Django.
