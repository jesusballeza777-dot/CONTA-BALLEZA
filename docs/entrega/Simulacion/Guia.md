# Simulación contable de CONTA-BALLEZA

Abrir index.html después de descomprimir. Las 57 capturas individuales están en el complemento visual. El PDF incluye las principales evidencias. El PDF contiene la evaluación de diseño y la lista de mejoras. No emplear estos archivos en una operación real ni presentarlos ante el SAT.

## Preparación del caso

Usar una base de desarrollo vacía y aislada, con directorios exclusivos de originales y respaldos. Las demostraciones del proyecto reinician sus datos. El caso se deriva de DIC-V4 con fecha operativa 15 de enero de 2027, IA apagada, catálogo base, mapa aprobado y criterios del despacho. Mantener las cinco sesiones en contextos separados.

- La preparación utilizó el escenario de libro/management/commands/demo_f06.py heredado por F11. Se asignó a fiscal como fiscalista de Cumbres y se dio acceso a dueno_cumbres por el servicio del despacho. El RFC es MIC180522AB3. Las demás cuentas son aux_cumbres, contador y francisco.
- Se usó el tramo inicial de diciembre_v4 de libro/escenario_v4.py hasta la última provisión F-8851, antes de importar los estados. Se crearon las cuentas, los terceros, la apertura del 30 de noviembre y las nueve pólizas iniciales de diciembre. Los servicios del proyecto escribieron los asientos mediante su flujo contable. El diario de diciembre excluye el asiento de noviembre.
- El resto se operó en el navegador. Ejecutar directamente la demostración completa de F07 o F11 dejaría ya contabilizados movimientos que aquí se probaron en la pantalla. La entrada de diciembre es /e/MIC180522AB3/2026-12/.

## Recorrido para repetir las pruebas

1. Importar bbva.csv, banorte.csv y tarjeta.csv de entradas/ como cortes en las cuentas terminadas en 4471, 8830 y 9015. Verificar la diferencia de cero de la tarjeta antes de registrar sus cuatro partidas.
2. Fondear caja con M-0101. Vincular N-0101 al préstamo P-01. En M-0102 repartir 5,800.00 a A-102 y 2,899.99 a A-103 con una evidencia de prueba. Comprobar LAY-SUMA y los valores devueltos. Reintentar con 2,900.00 en A-103. Registrar N-0103 contra A-104.
3. Subir AN-01.xml dos veces, comprobar «0 efectos» en el segundo intento. En M-0104 usar el UUID del archivo para identificar el anticipo. Aplicar M-0105 a A-101, N-0202 a FL-77 y M-0203 a R-310 y R-322 por 3,480.00 y 4,520.00. Vincular las dos partes del traspaso TR-01 y desglosar M-0205 en las retenciones de noviembre por 1,500.00 y 1,600.00.
4. Procesar A-105.xml y EG-01.xml. Clasificar los tres cargos de la tarjeta y su pago TDC-DIC. Capturar V-01 con IVA de 48.00 sobre un total de 348.00 y V-02 por 350.00 sin comprobante. Validar el consumo de 698.00 como contador y reponer mediante M-0206. Tratar N-0106 mediante aclaración y autorización del contador. Registrar cheque 0012 para F-8840 por 4,640.00. Desglosar la comisión M-0209 en 250.00 y 40.00 de IVA. Consultar diario.csv y movimientos.csv para las cuentas, fechas e importes exactos. Cada publicación se revisa individualmente.
5. Revisar las tres conciliaciones y el arqueo al 31 de diciembre. Abrir cartera, balanza, reportes, IVA, retenciones, ISR, SAT y Vista madre. En Cierre documentar las ocho partidas y resolver HZ-19 de acuerdo con el supuesto de empresa sin activos. Probar 2027-01 como confirmación errónea y después liberar 2026-12. Emitir estados, preparar el paquete para «Dueño de Cumbres», aprobarlo y registrar la publicación en el portal local. Descargar y acusar desde la sesión del dueño.
6. Con diciembre cerrado, cargar F-9001.xml. Verificar la bandeja y C03. Solicitar reapertura, autorizar como contador y cofirmar como socio. Volver al portal entre etapas. Corregir la compra sólo para esta factura a 601-03-000. Validarla en diciembre. Documentar la discrepancia de la emisión previa y liberar v2. Sustituir los estados y el paquete con motivo. Publicar al mismo destinatario. Observar el historial antes de acusar recibo como dueño y compararlo después.
7. Como fiscalista revisar los faltantes de DIOT. Generar y descargar localmente catálogo y balanza. No completar con supuestos los requisitos faltantes. En la sesión del dueño probar el acceso al diario y el acceso a otro RFC.

## Lectura de los archivos

- Los JSON de auditoría provienen de consultas de lectura con el contexto autorizado del contador. Las fechas internas de la base usan UTC y la interfaz muestra la hora local. La fecha operativa está simulada. El reloj del entorno determina las marcas de emisión y de bitácora.
- Los archivos estados-v1.pdf y estados-v2.pdf son estados y nota. Los correspondientes XLSX son los reportes de ventas y compras descargados desde los mismos paquetes. ventas.pdf y ventas.xlsx se generaron antes del cierre. descargas.json contiene los nombres originales. Los XML CT y BN son las salidas de prueba. entradas/ sólo contiene archivos sintéticos de entrada.
- sesion.jsonl registra eventos de Playwright. El primer valor identifica el evento y las letras a, c, f, s y d representan auxiliar, contador, fiscalista, socio y dueño. Los eventos retorno contienen identificador de control y coordenadas verticales antes y después. Los eventos decision contienen encabezado y efecto de la propuesta. Los clics miden activaciones registradas por el navegador, no pasos mínimos ni tiempo humano.
- La simulación cubre el ciclo mensual del caso. No valida las operaciones de otros giros, la determinación anual, nómina, empresas en moneda extranjera ni una declaración fiscal definitiva. No hubo envío externo.
