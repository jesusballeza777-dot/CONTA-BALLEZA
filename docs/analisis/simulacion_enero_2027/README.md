# Simulación de enero 2027 y matriz de mejoras

Aquí se simula un mes completo de RCN1905153K7 operado por las pantallas del sistema, rol por rol. De esa corrida sale la matriz de mejoras de automatización e IA.

El análisis completo está en `../Analisis_automatizacion_IA_enero_2027.md`.

Los datos son sintéticos. La simulación no toca el código de la aplicación y sólo corre en una base cuyo nombre empieza con `sim_`.

## Archivos

| Archivo | Qué es |
|---|---|
| `simular.py` | Simulador del mes. Recorre comprobantes, «Por validar», bancos y layout, caja chica, rectificación, conciliaciones, cartera del cliente, costo de ventas, reportes y auxiliares, cierre, parámetros y papeles fiscales, DIOT, XML del SAT, acuses, paquete del dueño e IA en observación. Anota cada acción con su tiempo modelado |
| `analizar.py` | Lee la bitácora y arma la matriz. Las cifras de la matriz son fórmulas; los supuestos se pueden editar |
| `Matriz_mejoras_automatizacion.xlsx` | 23 mejoras con prioridad, ahorro por rol, tiempos, prellenado del layout, IA, ideas no recomendadas y hallazgos |
| `resumen_analisis.json` | Las mismas cifras calculadas en Python |
| `pdf_mejoras.py` | Arma `../Mejoras_automatizacion_IA.pdf`, el PDF sencillo con el contexto y las 23 mejoras (`python3 docs/analisis/simulacion_enero_2027/pdf_mejoras.py`) |
| `salida/bitacora_acciones.csv` | 731 acciones: rol, semana, módulo, tarea, dentro o fuera del sistema, segundos y mensaje del sistema |
| `salida/medidas.json` | Cifras, comprobaciones (16 de 16), hallazgos, conciliaciones, lista de cierre, faltantes fiscales, DIOT e IA |
| `salida/insumos/` | Lo que llega de fuera: ZIP de CFDI y metadatos, estados bancarios, layouts de la tesorería, CxC y CxP del cliente, vales y reporte de almacén |
| `salida/papeles/` | Papeles que arma el despacho: cédulas de conciliación bancaria y conciliación de cartera por UUID |
| `salida/reportes/` | Lo que se baja del sistema: balanza, diario, auxiliares, estados de cuenta, reportes, DIOT y XML del SAT |

## Cómo repetirlo

```bash
cd /home/user/CONTA-BALLEZA
export PGPASSWORD=despacho
dropdb -h localhost -U despacho --if-exists sim_enero
createdb -h localhost -U despacho sim_enero
mkdir -p /tmp/sim/o /tmp/sim/r
DB_NAME=sim_enero ORIGINALES_DIR=/tmp/sim/o RESPALDOS_DIR=/tmp/sim/r DESPACHO_HOY=2027-02-05 DESPACHO_IA_PROVEEDOR=ninguno \
  python3 docs/analisis/simulacion_enero_2027/simular.py docs/analisis/simulacion_enero_2027/salida
python3 docs/analisis/simulacion_enero_2027/analizar.py
```

Tarda unos 100 segundos.

Variables de la corrida (desde F14):
- `SIM_IA=simulado` (por omisión) pone la IA en observación desde el día 1; `SIM_IA=ninguno` la apaga y todo debe salir igual.
- `SIM_ORDEN=d1` (por omisión) sigue la rutina D+1 con la propuesta combinada PUE (DEC-38).
- `SIM_ORDEN=semanal` valida cada CFDI antes de que llegue su banco. Los saldos, la cartera y el papel de IVA deben coincidir con
  los de la rutina D+1.

## Corridas posteriores

| Carpeta | Qué es |
|---|---|
| `salida_f14/` | El mismo mes con F13 y F14: lector bancario, layout con candidatos, cartera desde Excel, REP pendientes, ficha ágil, señales y muestreo. Trae su matriz y su resumen |
| `salida_f15/` | El mismo mes con F15, F16 y las correcciones de la auditoría F13–F16. Es la rutina D+1 con IA simulada: 39 de 39 comprobaciones. Incluye `foto_f15.json`, los saldos por cuenta, la cartera, las aplicaciones y el papel de IVA, para comparar corridas byte a byte. Los registros `log_simulacion_ia_apagada.txt` y `log_simulacion_semanal.txt` son las otras dos variantes, con la misma foto contable |

`salida/` es la línea base y no se toca.

La matriz se puede recalcular con LibreOffice. Para cambiar los RFC por persona, los pesos, los cortes o la sensibilidad, edita las celdas azules de la hoja «Supuestos»: la prioridad y el ahorro se recalculan solos.

## Lo que no es

- **Tiempos.** Son modelados (pulsaciones y lectura, ±30 %), no cronometrados.
- **IA.** Corrió con el proveedor simulado, así que mide qué casos genera cada agente pero no la calidad de un modelo real.
- **Supuestos fuera del laboratorio:** el inventario inicial, el costo de lo vendido (68 %) y las diferencias de la cartera del cliente.
