# Instrucciones para el tema visual

Sistema contable del despacho. Es Django con plantillas del servidor y htmx. No usa React ni un framework de CSS.

## Dónde vive lo visual
- `despacho/static/despacho/app.css` es la única hoja de estilos. Los colores son variables en `:root`.
- `despacho/templates/despacho/base.html` es el marco común: barra superior (`.bar`), menú (`.menu`), mensajes (`.msgs`) y `<main>`.
- `despacho/templates/despacho/*.html` y `libro/templates/libro/*.html` son las pantallas (unas 70). Todas heredan de `base.html`.
- `libro/static/libro/*.js` tiene tres scripts pequeños (captura de pólizas, bandeja, búsqueda con «/»).

## Lo más seguro
1. Cambiar sólo `app.css`: colores, tipografía, espacios, tablas, botones, estados.
2. Si hace falta, cambiar la estructura visual de `base.html` (barra y menú) sin quitar ningún enlace ni bloque.

## Lo que NO debe cambiar (hay 694 pruebas automáticas que lo revisan)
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
Archivos completos modificados (no fragmentos), con la misma ruta. Al integrarlos se corren `make test` y las 17 demostraciones.
