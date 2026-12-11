# F04FX · Dólares

**Requiere:** F04. **Lee:** biblia §9, A07, A54; ficha M34; prototipo B-26; laboratorio USD-01 y P3.

## Objetivo
Factura, cobro parcial y valuación en dólares con unidades y pesos a la vista. Obligatoria antes de aceptar un cliente con dólares.

## Entregas
1. **F04FX.1** Tabla de tipos de cambio con fuente, fechas (determinación, publicación, uso) y finalidad contable/fiscal (RQ-35).
2. **F04FX.2** Liquidación: diferencia realizada = pesos − valor en libros de la porción.
3. **F04FX.3** Valuación de cierre idempotente, reservada al contador; política sin reversión (DEC-37) configurable.
4. **F04FX.4** Banco en dólares y renglón «efecto por cambios en el valor del efectivo».

## Pruebas obligatorias
- USD-01: pérdida realizada 240.00; valuación 280.00; pasivo 7,080.00; enero: ganancia 60.00 y pasivo 0.00; invariante 460.00; valuación repetida = 0 pólizas; con reversión el neto también es 60.00.
- P3: flujo de operación 115,050.40, inversión (20,000.00), efecto cambiario 4,103.20.
- Sin tipo de cambio → C08 (F3 de GEN-VOL).

## Demostración
`make demo-f04fx`. El contador y el fiscalista revisan el tipo contable y el fiscal.
