# Estado de las fases

| Fase | Estado | Evidencia |
|---|---|---|
| F00 · Base | ✅ Terminada (10/12/2026) | `make test`: 41 pruebas en verde · `make demo-f00`: 33 de 33 comprobaciones |
| F01 · Núcleo contable | ⏳ Siguiente | — |
| F01V … F12 | Pendientes | — |

## F00 · Qué quedó construido
- **F00.1** Esquema `e_<rfc>` y rol de base de datos `r_<base>_<rfc>` por empresa. `EmpresaMiddleware` toma la empresa de `/e/<RFC>/<AAAA-MM>/`, verifica la asignación vigente y fija `search_path` + `SET ROLE` con `contexto_empresa()`. Empresa ajena e inexistente responden igual; `ACCESO_DENEGADO` en la bitácora del despacho.
- **F00.2** Roles auxiliar, contador, fiscalista y socio con vigencia y revocación (`Asignacion`). Matriz única en `despacho/permisos.py`.
- **F00.3** Bitácora encadenada SHA-256 en cada esquema y en el despacho; disparador que bloquea UPDATE/DELETE; `verificar_cadena` dice el registro exacto donde se rompió.
- **F00.4** Almacén de originales direccionado por huella, de sólo lectura; misma huella = «duplicado, 0 efectos».
- **F00.5** `respaldar_empresa`, `verificar_respaldo` (base temporal aislada) y `restaurar_empresa` (conserva el esquema anterior renombrado y revierte si algo no cuadra).
- **F00.6** Asistente mínimo «Nueva empresa» (socio) y confirmación del perfil (contador). Perfil con vigencias sin traslape (`EXCLUDE USING gist`) y periodos mensuales.
- **V-32** SQL versionado por empresa (`despacho/sql/empresa`), registro en `MigracionEmpresa`, reanudable; empresa con migración pendiente responde 503 y no se abre.
- Esqueleto `poliza`/`poliza_linea` con moneda, sucursal, tipo de cambio, fuente y versión: el rol web sólo lo lee.

## F00 · Lo que quedó fuera y por qué
- **Cifrado de los respaldos** (M18 pide copia cifrada): el archivo `.tar.gz` no va cifrado; se decide con la infraestructura del piloto (cifrado del almacenamiento o llave del despacho).
- **Lectura automática de la constancia fiscal** en el alta y **venta de prueba** antes de activar: llegan con F01V (requieren ingesta de XML/PDF).
- **Metas de recuperación** (pérdida máxima 1 h, recuperación 8 h): no medidas; requieren volumen real.
- **htmx** y atajos de teclado: llegan con las pantallas de captura (F01 y F03).
- El rol común de las empresas puede **leer** las tablas comunes del despacho (lista de empresas y asignaciones); no puede leer ningún esquema de otra empresa.

## Notas para F01
- Las tablas `poliza` y `poliza_linea` ya existen (0001). F01 las completa con `0002_*.sql` y crea el rol del servicio contable, único con INSERT; `PRIVILEGIOS` en `despacho/esquemas.py` mantiene al rol web sin escritura.
- Usa `contexto_empresa()` y `despacho.bitacora.registrar()`; no abras conexiones paralelas al esquema.
