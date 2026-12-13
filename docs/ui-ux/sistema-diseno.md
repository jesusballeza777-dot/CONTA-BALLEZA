# CONTA-BALLEZA · Sistema de diseño

## Color
Se usa una sola hoja local, despacho/static/despacho/app.css. Los nombres anteriores conservan correspondencia en la sección inicial de la hoja.

Token | Valor
---|---
`--nav-bg` | `#142D3A`
`--nav-text` | `#FFF`
`--brand` | `#116B61`
`--brand-hover` | `#0B554D`
`--brand-soft` | `#E7F5F0`
`--bg` | `#F3F6F8`
`--surface` | `#FFF`
`--ink` | `#1D3442`
`--dim` | `#536776`
`--rule` | `#DFE6E9`
`--control-border` | `#567785`
`--focus` | `#1D5C9B`
`--ok` | `#16645B`
`--ok-bg` | `#E7F5F0`
`--warn` | `#8A5800`
`--warn-bg` | `#FFF4DA`
`--error` | `#A12B2B`
`--error-bg` | `#FDECEB`
`--box` | `#EDF4F7`
`--zebra` | `#F8FAFB`

## Contraste de referencia

Pares calculados con luminancia relativa sRGB, sin redondear para evaluar el umbral. El mínimo objetivo para texto normal es 4.5 y para límites funcionales y foco es 3. Los bordes rule separan superficies, no identifican controles. En fondos oscuros el foco tiene además un anillo blanco. Esta muestra no acredita conformidad WCAG.

Frente | Fondo | Relación
---|---|---:
nav-text | nav-bg | 14.32 a 1
#aac3cf | nav-bg | 7.79 a 1
nav-text | #20544f | 8.60 a 1
nav-text | brand | 6.36 a 1
nav-text | brand-hover | 8.67 a 1
brand | bg | 5.86 a 1
brand | brand-soft | 5.67 a 1
brand | warn-bg | 5.82 a 1
brand | error-bg | 5.57 a 1
ink | surface | 12.95 a 1
dim | bg | 5.42 a 1
dim | box | 5.29 a 1
dim | warn-bg | 5.38 a 1
dim | error-bg | 5.15 a 1
#304c5c | #e8eff3 | 7.81 a 1
ok | ok-bg | 6.22 a 1
warn | warn-bg | 5.52 a 1
error | error-bg | 6.35 a 1
control-border | surface | 4.80 a 1
control-border | zebra | 4.59 a 1
focus | surface | 6.87 a 1
focus | bg | 6.33 a 1

## Distribución

- Desde 1280 px se reservan 236 px para los módulos. La barra permanece visible mientras su altura permita leer la pantalla. Una razón social o lista de sucursales muy larga puede llevarla al flujo normal. El documento es el responsable del desplazamiento vertical, con navegación lateral y tablas de datos independientes.
- Hasta 1279 px se abre Menú sin superponer contenido. Escape devuelve el foco. Sin JavaScript quedan los enlaces a la vista. En 767 px e inferiores las entradas se apilan y las acciones usan blancos de unos 40 px de alto. Portafolio y descargas redistribuyen cada fila con todos sus valores. Las tablas contables conservan columnas y desplazamiento horizontal local.
- Los títulos usan system-ui de 26–28, 19 y 16 px. El cuerpo mide 14 px y el texto secundario 12–13 px. Cifras tabulares, columnas de importes a la derecha y tipografía monoespaciada para importes, cuentas y huellas. Espacios de 4 a 32 px y radios de 7 a 14 px. Transiciones de color de 150 ms, anuladas con movimiento reducido.
- Marca B con columna y dos asientos, trazos SVG integrados en plantillas. Las formas ilustran texto y no reemplazan nombres. No hay descarga de fuentes, imágenes ni bibliotecas remotas.
- Al imprimir se conserva la identificación de la empresa y su contexto, se ocultan navegación y botones, se reduce la densidad tipográfica y se habilita salida horizontal. Para documentos oficiales se mantienen los exportadores originales.

## Patrones

Un estado combina texto y forma. Se usa `st ok` para resultados explícitos, `st rev` para revisión y `st blq` para bloqueos. Una sección informativa neutra usa `box`. Advertencias y rechazos conservan mensaje, código y acción. Nunca derivar el estado de un saldo vacío.

```html
<div class="box warn">Perfil por confirmar</div>
<span class="st rev">Preliminar</span>
<div class="tabla-scroll">
  <table>
    <thead><tr><th scope="col">Cuenta</th><th scope="col" class="r">Saldo</th></tr></thead>
    <tbody><tr><td class="mono">{{ cuenta }}</td><td class="r mono">{{ saldo }}</td></tr></tbody>
  </table>
</div>
```

Usar `campo` para agrupar texto persistente con su entrada y `inline` para conjuntos de filtros. La clase `p` distingue la acción principal. Conservar las parejas name/value de todos los remitentes, HTTP, CSRF y comprobaciones del servidor. En B-16, preparar y validar son operaciones separadas. En B-23 el pie refleja únicamente los resultados de captura.js. Los permisos técnicos de Inicio son detalle secundario. El perfil por confirmar y los bloqueos siguen a la vista.

El menú y los índices son navegación. marco.js sólo gestiona el panel, aria-current y el alto de la barra. La ruta contiene el RFC y periodo. El rol y las condiciones de acceso los determina Django.

