# Instrucciones para el tema visual

CONT CAPITAL, el sistema contable del despacho. Es Django con plantillas del servidor y htmx. No usa React ni un framework de CSS.

## La identidad de CONT CAPITAL (14/12/2026)
- **Nombre y lema.** «CONT CAPITAL» · «Contabilidad en orden. Decisiones con certeza.» Viven en `despacho/marca.py`, junto con
  los colores de los reportes.
- **Logotipo.** Una «C» con tres barras que suben, sobre oro: `despacho/static/despacho/cont-capital.svg`. Es también el ícono
  de la pestaña y va dibujado en la banda de los PDF (`libro/exportar.py`, `_logo`).
- **Colores.**
  - Azul medianoche `#0B1F33`: el marco, el menú y los títulos de las tablas.
  - Verde capital `#0E6E5C`: acciones, totales y «Cuadra».
  - Oro `#C9A24D`: sólo la firma (logotipo, línea capital, raya del título, menú activo). **El oro nunca es un estado**:
    «revisar» sigue siendo ámbar con su texto o ícono.
- **Línea capital.** Un degradado de verde a oro de 3 px arriba de cada pantalla con sesión, en las tarjetas de indicadores y
  bajo la banda de los PDF. Es el rasgo para reconocer el sistema.
- **Tipografía.** Manrope (SIL OFL, en `despacho/static/despacho/fuentes/` con su licencia) para títulos, marca y cifras de
  las tarjetas. El cuerpo y las tablas siguen en la letra del sistema; los importes, en monoespaciada.
- **Reportes.** Los PDF llevan la banda con la marca, el título con su raya de oro, el encabezado de la tabla en azul
  medianoche, renglones en cebra y el total con su línea verde. Los estados financieros abren con tarjetas de cifras leídas de
  la emisión congelada. En Excel sólo cambia el formato; cada celda sigue en su lugar, porque las pruebas la leen por posición.
- **Movimiento.** El contenido entra con un desvanecido corto; con «reducir movimiento» no se mueve nada.
- **Prueba.** `libro/tests/test_marca.py` vigila la marca, que no haya recursos externos y que lo exportado conserve celdas y
  textos.

## Dónde vive lo visual
- `despacho/static/despacho/app.css` es la única hoja de estilos. Los colores son variables en `:root`.
- `despacho/templates/despacho/base.html` es el marco común: barra superior (`.bar`), menú (`.menu`), mensajes (`.msgs`) y `<main>`.
- `despacho/templates/despacho/*.html` y `libro/templates/libro/*.html` son las pantallas (unas 70). Todas heredan de `base.html`.
- `libro/static/libro/*.js` tiene tres scripts pequeños (captura de pólizas, bandeja, búsqueda con «/»).

## Lo más seguro
1. Cambiar sólo `app.css`: colores, tipografía, espacios, tablas, botones, estados.
2. Si hace falta, cambiar la estructura visual de `base.html` (barra y menú) sin quitar ningún enlace ni bloque.

## Lo que NO debe cambiar (hay más de 900 pruebas automáticas que lo revisan)
- Los atributos `id="…"` y `name="…"`, los `value` de los botones `accion` y los `action` de los formularios.
- Los textos visibles en español: las pruebas buscan frases exactas.
- Las etiquetas de Django (`{% … %}`, `{{ … }}`), `{% csrf_token %}`, los atributos `hx-*` y las URL.
- Las clases que usan las pruebas o los scripts. Se pueden restilizar, pero no renombrar ni quitar:
  `st ok` / `st rev` / `st blq` (estados), `box`, `box warn`, `box err`, `r`, `mono`, `tot`, `pf`, `on`, `off`,
  `imp`, `cta`, `mal`, `bien`, `p`, `nom`, `num`, `fx`, `ext`, `quitar`, `tiles`, `cols`, `cab`, `cap`, `pie`, `small`, `dim`, `kick`.
- No agregar recursos externos (CDN, Google Fonts, frameworks). Si se quiere otra fuente, el archivo va dentro de
  `despacho/static/despacho/`.

## Criterios de diseño
- Es una herramienta de trabajo diario para contadores: muchas tablas y cifras. Debe ser densa, legible y con buen contraste.
- Las cifras van alineadas a la derecha y en monoespaciada (`td.r`, `.mono`).
- Los tres estados (bien, revisar, bloqueado) deben distinguirse también sin color (texto o ícono).
- La interfaz está en español de México. Debe verse bien en pantallas de 1280 px y aguantar en móvil.
- Debe imprimirse limpia (`@media print`: sin barra ni menú).

## Cómo entregar
Archivos completos modificados (no fragmentos), con la misma ruta. Al integrarlos se corren `make test` y las 21 demostraciones.
