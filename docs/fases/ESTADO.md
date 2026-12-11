# Estado de las fases

| Fase | Estado | Evidencia |
|---|---|---|
| F00 · Base | ✅ Terminada (10/12/2026) | `make test`: 41 pruebas en verde · `make demo-f00`: 33 de 33 comprobaciones |
| F01 · Núcleo contable | ✅ Terminada (11/12/2026) | `make test`: 129 pruebas en verde (41 de F00 + 88 nuevas) · `make demo-f01`: 42 de 42 comprobaciones · `make demo-f00`: 33 de 33 |
| F01V · Primera factura | ✅ Terminada (11/12/2026) | `make test`: 156 pruebas en verde (129 anteriores + 27 nuevas) · `make demo-f01v`: 45 de 45 comprobaciones · `make demo-f01`: 42 de 42 · `make demo-f00`: 33 de 33 |
| F02 · CFDI en lote y cobertura | ⏳ Siguiente | — |
| F03 … F12 | Pendientes | — |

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

---

## F01V · Qué quedó construido
- **F01V.1 Importar un CFDI 4.0 (M04).** `libro/cfdi.py` lee el XML con `defusedxml` (sin DTD ni entidades, tope de
  5 MB, importes sólo en notación decimal) y `libro/ingesta.py` lo registra: ¿se puede leer? → ¿es de esta empresa?
  → ¿UUID ya registrado? → registrar → proponer. El RFC sale de la ruta: si la empresa no es emisor ni receptor, el
  archivo se aísla con **ING-RFC** (no entra al almacén de originales de la empresa; queda nombre, huella y motivo
  en `ingesta_rechazo` y `CFDI_AISLADO` en bitácora). Otros rechazos: ING-XML, ING-VERSION (sólo CFDI 4.0),
  ING-UUID, ING-DATO. `documento_fiscal` con `UNIQUE(uuid, rol)`, su original inmutable (F00) y un disparador que
  sólo deja cambiar el tercero. Un RFC nuevo crea el tercero en estado «propuesto».
- **F01V.2 Propuesta de provisión (M06, B-16).** `libro/preparacion.py` y la tabla `propuesta`: una propuesta viva
  por evento económico, con versión, huella, regla aplicada y lo que le falta (`pendiente`). Venta PPD o PUE
  (DEC-38): Clientes (subcuenta del tercero) = total · Ventas por tasa = subtotal − descuento · IVA trasladado no
  cobrado (209) = IVA del XML; alta de la cuenta por cobrar con su UUID. Las cuentas salen de `cuenta_funcion`
  (función → cuenta, con versión y fuente; las siembra la plantilla y las redefine el contador en
  Cuentas → «Cuentas de función»), nunca del código. Pantalla `/e/<RFC>/<AAAA-MM>/bandeja/`: origen (XML) a la
  izquierda del asiento, efecto esperado en balanza, regla y huella.
- **F01V.3 «Validar esta póliza» (Alt+V).** Un solo botón que envía la propuesta de la ficha y la huella vista a
  `contabilizar()`; en la misma transacción la propuesta queda «validada» con su póliza. **No existe «validar
  todas»**: no hay ruta ni parámetro que valide más de una. Un rechazo responde 422 con código, mensaje y acción, y
  queda anotado en la propuesta.
- **F01V.4 Recarga y C12.** El mismo XML otra vez → «duplicado, 0 efectos» (`CFDI_DUPLICADO`; si el archivo no es
  idéntico al registrado, se avisa y se conserva el primero). Si el origen cambia después de verla (tercero
  confirmado, cuenta de función redefinida), la propuesta se prepara de nuevo (v2) y la anterior queda «obsoleta»:
  validar la vieja responde **C12** «La propuesta v2 difiere de la que viste (v1). Recarga.»
- **Barreras en la base** (`despacho/sql/empresa/0003_documentos.sql`): contenido de la propuesta inmutable, sin
  borrado, «validada» sólo si existe la póliza con la misma clave y huella; el rol web no puede marcarla validada.
- **Cargas simultáneas.** Candado por empresa (`despacho.contexto.candado`) al registrar un original, un UUID o un
  RFC nuevo: cinco cargas a la vez del mismo XML dejan un documento, una propuesta y un original.
- **Fixture** `docs/anexos/casos/MX-01/V-001.xml`, generado por `libro/sintetico.py` (CFDI 4.0 sintéticos para
  pruebas y demos). Pantallas nuevas: **Facturas** y **Por validar**; el buscador encuentra facturas por folio,
  nombre, RFC o UUID.

## F01V · Cifras de aceptación obtenidas (laboratorio MX-01)
- Antes de validar: **Clientes 0.00 · Ventas 0.00 · IVA no cobrado 0.00**, 1 póliza (AP-00). Preparar no cambia la balanza.
- Después de validar sólo V-001: **105 = 12,000.00 · 401 = 10,344.83 · 209 = 1,655.17**; 2 pólizas (AP-00 + D-01);
  D-01 «V-001 Operadora SASB (PPD)», fecha económica 02/12/2026; diario 42,000.00 = 42,000.00; balanza
  42,000.00 = 42,000.00; 208 (IVA cobrado) = 0.00.
- Segunda carga: «V-001: duplicado, 0 efectos.»; siguen 2 pólizas y las mismas tres cifras.
- **H-66:** 10 propuestas preparadas no cambian la balanza; validar una la cambia por una sola póliza.
- Rechazos: **C12** «La propuesta v2 difiere de la que viste (v1). Recarga.» · **C05** «V-001 ya tiene provisión:
  D-01.» · **C03** desde la bandeja · **ING-RFC** con el XML de otra empresa.

## F01V · Pruebas nuevas (27, en `libro/tests/`)
| Archivo | Pruebas | Qué cubre |
|---|---|---|
| `test_primera_factura.py` | 23 | Fixture y lector (XML ilegible, DTD, versión, sin timbre); cifras antes y después; duplicado; regresión MX-01; H-66; no existe «validar todas»; doble clic; C12, C05 y C03; ING-RFC; aislamiento entre empresas; recibidos sin propuesta; RFC nuevo → confirmar → v2; ventas por tasa y PUE; función sin cuenta → «por clasificar»; USD y retenciones pendientes; permisos; barreras de la base; cuentas de función en pantalla; documento de otro periodo |
| `test_primera_factura_tx.py` | 4 | Cinco cargas simultáneas del mismo XML → un documento; cuatro facturas del mismo RFC nuevo → un expediente; seis validaciones simultáneas → una póliza; respaldo y restauración con documentos, propuestas y sus disparadores |

## F01V · Lo que quedó fuera y por qué
- **Francisco no valida en la demo.** `francisco` es socio y la biblia le da sólo consulta; los seis pasos de §16.3
  se recorren como `aux_norte` (o `contador`). `make demo-f01v` deja la propuesta lista para ese recorrido.
- **Sello y estado en el SAT:** no se verifica el sello digital ni se consulta al SAT (no se custodian credenciales,
  DEC-03). El estado nace «vigente»; la cancelación posterior llega con los metadatos de F02.
- **Facturas recibidas, egresos (notas), pagos (REP), nómina y traslados:** se registran con su original pero sin
  propuesta; cada una dice por qué (compras y gastos: F03; notas y REP: F02/F03A).
- **Ventas en moneda extranjera** (F04FX) **y con retenciones o IEPS** (F03): la propuesta se prepara pero queda
  «requiere dato» y no se puede validar.
- **Estados «en revisión» y «devuelta», Editar y Aclaración:** los botones están apagados; llegan con F03.
- **Carga por lote (ZIP), metadatos y cobertura por día:** F02.
- **RFC sintéticos de terceros** que no están en la lista de RFC de prueba de empresas: Operadora SASB
  `OSA190312AB1` y Servicios Regio `SRE170605KL9` (inventados para el laboratorio).
- **Cuentas de función:** la plantilla propone 401-01 (16 %), 401-04 (0 %), 401-07 (exento) y 209-01; el contador
  debe confirmarlas por empresa.

## Notas para F02
- El lote debe llamar a `ingesta.registrar_cfdi(nombre, contenido, contenedor=<original del ZIP>)` por cada XML, cada
  uno en su propia transacción: ya es idempotente por `(uuid, rol)` y aísla con código lo que no entra.
- `documento_fiscal.relacionados` ya guarda `{cfdi: [...], pagos: [...]}` (CfdiRelacionados y Pagos 2.0) para
  construir `documento_relacion` sin volver a leer el XML.
- `documento_fiscal_hechos` sólo deja cambiar `tercero_id`: la cancelación posterior necesita permitir `estado_sat`
  (vigente → cancelado, sin regreso) en la migración `0004`. `preparacion.preparar()` ya detiene la propuesta de un
  documento cancelado.
