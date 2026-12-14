# Hoja de ruta para Claude Code

Veintiuna fases, en este orden (F13 a F16: automatización e IA, ver `docs/analisis/PROMPT_MAESTRO.md`). Cada ficha (`Fxx.md`) es el prompt completo de
su fase: objetivo, entregas, pruebas con cifras exactas, demostración y
definición de terminado. Las reglas generales están en `/CLAUDE.md`.

| # | Fase | Resultado que puedes probar | Requiere |
|---|---|---|---|
| 1 | **F00** Base | Dos empresas aisladas, permisos, bitácora, originales, respaldo | — |
| 2 | **F01** Núcleo contable | Póliza manual en diario, mayor y balanza; 12 rechazos | F00 |
| 3 | **F01V** Primera factura | Un XML → validar sólo esa póliza → balanza → recarga sin efecto | F01 |
| 4 | **F02** CFDI en lote | ZIP del día y cobertura sin huecos | F01V |
| 5 | **F03** Propuestas | Bandeja por riesgo, validar una a una con Alt+V | F02 |
| 6 | **F03A** Cartera | Saldo por factura, notas y anticipos a cualquier fecha | F03 |
| 7 | **F04** Bancos y layout | MX-01 completo, rectificación de folio, conciliación | F03A |
| 8 | **F04FX** Dólares | USD-01 y su mes siguiente | F04 |
| 9 | **F05** Consultas | De la cifra al XML en ≤ 4 clics; sucursales | F04 |
| 10 | **F06** Estados | Resultados, situación y flujo por dos métodos | F05 |
| 11 | **F06A** Activos | Depreciación idempotente | F06 |
| 12 | **F07** Cierre | Vista madre, informe D+1, cierre y reapertura | F06 |
| 13 | **F08** IA | Agentes en observación, verificados | F07 |
| 14 | **F09** Fiscal | Papeles de IVA, retenciones e ISR; umbral de $50 M | F07 |
| 15 | **F10** DIOT y XML | Archivos validados para presentación humana | F09 |
| 16 | **F11** Reportes | Paquete mensual del dueño | F06 |
| 17 | **F12** Paralelo | Seis cierres contra CONTPAQi | F10, F11 |
| 18 | **F13** Cimientos de automatización | Buzón por RFC, cola, capacidades apagadas, AG-11 y AG-12 con el cuadre como juez | F12 |
| 19 | **F14** Las siete P1 | Bancos sin limpieza, layout con candidatos, cartera en Excel, REP, ficha ágil y muestreo | F13 |
| 20 | **F15** Ola 2 | PUE combinada, reglas bancarias, comisiones y vales, acuse, N5, DIOT, «Mi día» | F14 |
| 21 | **F16** Con decisión previa | SAT, bancos, portal del cliente y altas por lote: sólo lo decidido; lo demás apagado | F15 |

## Prompt para arrancar cada fase
Copia esto en Claude Code, cambiando la fase:

```
Lee CLAUDE.md y docs/fases/F01.md. Revisa docs/fases/ESTADO.md para ver qué
existe. Implementa la fase completa en las entregas que indica la ficha, en
orden, con sus pruebas. Usa las cifras del laboratorio como aceptación.
Al final corre `make test` y `make demo-f01`, actualiza docs/fases/ESTADO.md
y repórtame comandos, salida, pruebas nuevas y lo que haya quedado fuera.
No avances a la fase siguiente.
```

## Cómo revisarla tú
1. Corre `make demo-<fase>` y lee el reporte: no debe haber ✗.
2. Haz el recorrido de la sección «Demostración» de la ficha en el navegador.
3. Compara las cifras con la biblia. Si una no coincide, la fase no está terminada.
4. Lleva al contador lo que la ficha le asigna antes de pasar a la siguiente.
