# Registro de implementación

## UX-00 · Origen
Inventario de las 69 plantillas, 162 formularios de código y 129 rutas. Copia original separada para ejecutar pruebas y capturas sin interferencia de las ediciones. PostgreSQL y almacenamiento temporales. Sin cambios de aplicación. Evidencia consolidada en qa-regresion.md.

## UX-01 · Sistema visual
app.css y contenedores de tablas con encabezados de columna. Compilación de 69 plantillas y check correctos. Comparación de atributos contra el inventario sin pérdidas. Barrido inicial F00 y F02 detectó entradas sin nombre persistente en Originales y Facturas para tratar en UX-03. El socio recibe 403 en Bitácora como corresponde.

## UX-02 · Marco
base.html, marco.js, app.css, acceso, administración, errores, portafolio e Inicio. Se conservan los 23 enlaces de módulos y m_*. Las tres anclas # de Salir se sustituyeron por un control nativo asociado al mismo POST con CSRF. Barrido F00, F03, F07 sin desbordamiento global detectado. Vista revisada de Inicio en escritorio y móvil. La navegación se despliega en el flujo para no tapar la página.

## UX-03 · Operación
Facturas, ficha, bandeja, reglas, originales, pólizas y captura. Acceso directo a la carga sólo con puede_subir, etiquetas persistentes, ficha diferenciada y sumas de captura separadas. Se conservaron los tres scripts originales. Check y compilación correctos, revisión de F01, F02 y F03 en Chromium, incluida la captura a 1280. En la bandeja de 1280 la última insignia quedaba muy justa, se ajustaron anchos.

## UX-04 · Consultas y tesorería
Dos tablas conciliadas con el mismo origen de datos y las seis celdas identificables. Etiquetas de captura y filtros, acceso al medidor en Balanza, Cartera y controles de sucursal. El diff conserva acciones, destinos y ramas originales. El recorrido de referencia F05 se repitió para leer el texto de la medición dentro del detalle cerrado. Se conserva el bloque exacto de Cargos, Abonos y Diferencia tras contrastarlo con test_pantallas.py.

## UX-05 · Supervisión y entrega
Índices internos en supervisión, estados, agentes, activos, fiscal y paralelo. Los accesos condicionales de cierre y transición siguen la presencia de las secciones. Indicadores de bloqueos y severidad basados en el contexto, tratamiento diferenciado de revisiones, acuse y versión sustituida. Se corrigió el marcado inválido anterior de un formulario dentro de un párrafo del portal. Los exportadores permanecen intactos. Se contrastaron ramas y formularios con el inventario. La evidencia de navegación por demo está en qa-regresion.md.

## UX-06 · Revisión final

Se recorrieron los 69 archivos de plantilla y sus contratos, incluidos los nueve parciales. Se editaron 65 plantillas. Nueva empresa, _f3, _fiscal_cabeza y _linea_captura reciben el diseño del marco y las reglas comunes, sin cambiar su código. Los cambios adicionales de ejecución se limitan a la hoja CSS y marco.js. Se añadieron siete pruebas en libro/tests/test_presentacion.py. El parche de código incluido con la entrega se verifica contra la extracción original.

Se corrigió el portafolio en móvil, se repitió la revisión a 1280 y se verificó el zoom a 200 %. El salto de foco de la bandeja se conserva por compatibilidad con Alt+V. En móvil se añadió junto a la acción la referencia de la propuesta con RFC, periodo y enlaces al origen y filtros. Tras corregir el orden de los atributos del encabezado en F03 se repitieron F03 y F01V. El fragmento de totales conserva el texto contractual.

### Evidencia por fase

- UX-00 y UX-01 se contrastan con los pares de capturas de origen y resultado, inventario, contraste y compilación.
- UX-02 se verificó en F00, sesiones de cuatro roles internos, portal de F11, denegaciones, salida y dos pestañas.
- UX-03 cubre F01, F01V, F02 y F03. Incluye validación individual real sobre casos sintéticos, F3 con intercambio HTMX, duplicados y diferencias.
- UX-04 comprende F03A, F04, F04FX y F05, incluido el soporte XML, la posición y el CSV filtrado.
- UX-05 abarca F06 a F12 con F06A. Incluye acuse separado, portal, impresión web, mes abierto y cerrado.
- UX-06 consolida las dos suites, todos los objetivos de demostración y las mediciones en [QA](qa-regresion.md) y [recorridos](recorridos.md). El alcance pendiente de comprobación con usuarios, otros navegadores y tecnología de asistencia se detalla en QA.
