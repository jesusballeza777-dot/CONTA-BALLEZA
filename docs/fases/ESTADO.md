# Estado de las fases

| Fase | Estado | Evidencia |
|---|---|---|
| F00 · Base | ✅ Terminada (10/12/2026) | `make test`: 41 pruebas en verde · `make demo-f00`: 33 de 33 comprobaciones |
| F01 · Núcleo contable | ✅ Terminada (11/12/2026) | `make test`: 129 pruebas en verde (41 de F00 + 88 nuevas) · `make demo-f01`: 42 de 42 comprobaciones · `make demo-f00`: 33 de 33 |
| F01V · Primera factura | ⏳ Siguiente | — |
| F02 … F12 | Pendientes | — |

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

---

## F01 · Qué quedó construido
- **F01.1 Catálogo 3-2-3 (M02, DEC-36).** `libro/catalogo.py` y `libro/plantillas.py`. Plantilla «base» de 71 cuentas
  (25 de nivel 1, 43 de nivel 2 y 3 de nivel 3). Código siempre completo `NNN-NN-NNN`; sólo las hojas son afectables.
  Siete reglas de alta con código propio (CAT-1 máscara, CAT-2 superior existente, CAT-3 naturaleza heredada, CAT-4
  superior con movimientos no se subdivide, CAT-5 no se borra: se inactiva, CAT-6 código único, CAT-7 resultados sólo
  el contador); un disparador en la base repite las que protegen la integridad. Doble mapa de rubros NIF B-3
  (`B3` vigente y `B3_2028` preliminar) con versiones, aprobación del contador y lista «pendiente de mapeo».
  Importación del catálogo de CONTPAQi en CSV o XLSX: guarda el original con su huella y aísla los renglones malos.
- **F01.2 Terceros (M03).** `libro/terceros.py`. Expediente por RFC con roles, alias e historial; subcuenta por tercero
  creada en el alta (clientes `105-01-nnn`, proveedores `201-01-nnn`). El RFC genérico (`XAXX010101000`,
  `XEXX010101000`) nunca se fusiona: cada alta es un expediente distinto.
- **F01.3 `contabilizar()` (M05, DEC-29, RQ-33).** `libro/contabilidad.py` + `despacho/sql/empresa/0002_nucleo.sql`.
  Rol de base de datos `r_<base>_<rfc>_svc` por empresa, único con INSERT en `poliza`, `poliza_linea`, `aplicacion` y
  `evento_economico`; el rol web sólo lee. Una transacción, bloqueo del periodo con `FOR UPDATE`, las 12 comprobaciones
  **C01–C12** con código, mensaje y acción sugerida, clave idempotente con dueño RFC, folio consecutivo por tipo y
  ejercicio, disparador diferido de cuadre por póliza, disparadores de periodo abierto, cuenta afectable e
  inmutabilidad de lo publicado. Bitácora: `POLIZA_CONTABILIZADA`, `POLIZA_REPETIDA`, `CONTABILIZAR_DENEGADO`.
- **F01.4 Diario, mayor y balanza.** `libro/consultas.py`. Balanza a niveles 1, 2 y 3 con la misma semántica del
  laboratorio (inicial = líneas anteriores al periodo + apertura; los movimientos excluyen la apertura). Los saldos
  salen de las líneas; `saldo_cuenta` es caché y `verificar_saldos()` / `reconstruir_saldos()` la comparan y rehacen.
  Exportación de la balanza a CSV con el RFC en el nombre.
- **F01.5 Apertura y captura manual (B-23).** Pantalla `/e/<RFC>/<AAAA-MM>/polizas/nueva`: **Ins** nueva línea,
  **F3** buscador de cuentas (htmx), diferencia en vivo en centavos exactos, **Alt+V** revisar/validar. Sólo se puede
  revisar con diferencia 0.00. La ficha muestra asiento, efecto esperado en balanza y huella; «Validar esta póliza»
  llama a `contabilizar()`. No existe «validar todas». Un rechazo vuelve a la captura con código, mensaje y acción.
- **Contrapartida (A16).** Lo publicado no se edita: el contador propone la contrapartida espejo desde la póliza y la
  valida en su ficha; queda enlazada (`revierte_a`).
- **Respaldo.** `respaldar_empresa` / `restaurar_empresa` incluyen las tablas de F01 y los dos roles.
- **Pantallas nuevas:** Pólizas (diario), Clientes, Proveedores, Cuentas, Auxiliares (mayor) y Balanza. El buscador
  encuentra pólizas, cuentas y terceros, siempre dentro de la empresa de la ruta.

## F01 · Cifras de aceptación obtenidas
- **AP-00** (30/11/2026): Banco 30,000.00 / Capital 30,000.00. Balanza de diciembre 2026 cuadrada:
  saldos iniciales 30,000.00 = 30,000.00.
- **D-01** renta 12,000.00 (601 a 102): Bancos 30,000.00 D → 18,000.00 D · Capital 30,000.00 A · Gastos 12,000.00 D.
  Totales: 30,000.00 = 30,000.00 | 12,000.00 = 12,000.00 | 30,000.00 = 30,000.00.
- **Rechazos de la demo:** C05 «V-001 ya tiene provisión: D-02.» y «La empresa ya tiene apertura: AP-00.» ·
  C07 «Cargos 12,000.00 ≠ abonos 11,999.99 (diferencia 0.01).» · C02 «La clave pertenece a otra empresa.» ·
  C03 «Diciembre 2026 está cerrado. Solicita reapertura.»
- **V-36:** reintento con la misma clave → mismo folio, 0 efectos. **RQ-40 / V-37:** cierre y validación en competencia
  quedan serializados en los dos órdenes (prueba con dos hilos).

## F01 · Pruebas nuevas (88, en `libro/tests/`)
| Archivo | Pruebas | Qué cubre |
|---|---|---|
| `test_contabilizar.py` | 23 | Una o más por cada C01–C12 con el mensaje de la tabla 6.2; V-36; huella |
| `test_diario.py` | 18 | AP-00; propiedad Σdebe = Σhaber con 80 pólizas aleatorias; nunca ambos lados; folios; aislamiento entre empresas; el rol web no inserta ni con SQL; inmutabilidad; disparador diferido; balanza a 3 niveles; mayor; caché de saldos; contrapartida |
| `test_concurrencia.py` | 5 | RQ-40/V-37 con dos hilos; 6 reintentos simultáneos → una póliza; 8 pólizas simultáneas → D-01…D-08; dos cobros al mismo documento → un C10 |
| `test_catalogo.py` | 13 | Las siete reglas, plantilla, versiones del mapa, pendiente de mapeo, importación CSV y XLSX |
| `test_terceros.py` | 7 | Alta, roles, alias, subcuentas, RFC genérico |
| `test_pantallas.py` | 20 | Captura → ficha → validar; doble envío sin duplicar; rechazos 422 con código, cifra y acción; C12 y C02 desde el navegador; permisos por rol; de la balanza al auxiliar y a la póliza; exportación; «lo que falta se ve» |
| `test_respaldo_nucleo.py` | 2 | Respaldo y restauración con datos de F01 |

## F01 · Lo que quedó fuera y por qué
- **Francisco no captura la póliza en la demo.** El usuario `francisco` es socio y la biblia le da sólo consulta sobre
  propuestas (§ ciclo común de permisos). La captura con teclado se hace como `aux_norte` o `contador`.
  Si Francisco debe capturar, se le asigna el rol auxiliar o contador en esa empresa.
- **Agrupadores del SAT de la plantilla:** son una propuesta; el contador debe cotejarlos con el Anexo 24 vigente
  antes de F10 (XML de catálogo y balanza).
- **Mapa `B3_2028`:** preliminar, pendiente de que lo valide el contador (regla 9: el perfil 2027+ es preliminar).
- **Fusión de terceros** (dos expedientes del mismo RFC): no construida; hoy el RFC no genérico es único.
- **Cierre y reapertura reales:** sólo existen `cerrar_periodo()` / `reabrir_periodo()` mínimos (contador, mismo
  bloqueo que `contabilizar()`), sin pantalla ni solicitud ni cofirma del socio (DEC-40). Llegan en F07.
- **Solicitud de contrapartida por el auxiliar:** hoy sólo el contador la propone y la valida. El flujo
  solicitud → aprobación llega con la bandeja (F03).
- **Layout bancario:** `libro/layout.py` sólo trae `confirmar_layout()`, lo mínimo para probar C11. El layout real es F04.
- **Cartera:** existen `documento_cartera` y `aplicacion` con C10 (no aplicar más que el insoluto) y C05, pero la
  captura manual no crea documentos de cartera; saldo por factura, notas, anticipos, IVA proporcional y la
  contrapartida de pólizas con cartera son F03A.
- **Moneda extranjera:** C09 valida moneda, tipo de cambio y fuente; la revaluación y USD-01 son F04FX.
- **Sucursales:** la columna existe; las consultas por sucursal son F05.

## Notas para F01V
- Las propuestas automáticas deben terminar en `contabilizar(p, clave_idem=..., huella_vista=..., rfc_ruta=...)`;
  nada más escribe el diario. La huella se calcula con `huella_propuesta()` y C12 rechaza si el origen cambió.
- Para la provisión de V-001 usa `altas` (documento de cartera) dentro de la propuesta: C05 ya impide la segunda
  provisión del mismo UUID. La ficha (`poliza_ficha.html`) y `efecto_esperado()` se reutilizan para B-16.
- El cliente «Operadora SASB» se crea con `alta_tercero()`; su subcuenta sale de `control_tercero`.
- En F01 la póliza de provisión de la demo es D-02 porque D-01 es la renta manual; en `make demo-f01v` la provisión
  de V-001 debe ser D-01 (apertura + D-01 = 2 pólizas), como pide la ficha.
