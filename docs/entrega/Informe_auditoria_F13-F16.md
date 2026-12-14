# Informe de auditoría · F13–F16 (14/12/2026)

**Alcance.** El código que construyeron las fases F13 (cimientos de automatización e IA), F14 (las siete P1), F15 (Ola 2) y F16
(lo que espera decisión), y su efecto sobre lo ya aceptado de F00–F12.

**Datos.** Sólo sintéticos. Las bases y carpetas fueron desechables. No se usaron credenciales reales y nada se envió al SAT ni
a terceros.

**Dictamen.** *Aprobada con correcciones.* El sistema funciona de punta a punta sobre un mes completo y conserva sus reglas
centrales. **No está lista para producción**: quedan decisiones de negocio pendientes (D-01 a D-15) y hallazgos documentados que
necesitan una persona con autoridad para cerrarlos (sección 5).

---

## 1. Método

1. **Cuatro revisiones independientes de sólo lectura**, cada una con su especialidad:
   - **fiscal:** LIVA, LISR, DIOT, acuses, D-08;
   - **contable:** partida doble, cartera, combinada PUE, ligas, costo;
   - **seguridad:** buzón, correo, carpeta, ZIP y Excel, e.firma, permisos, aislamiento por RFC;
   - **robustez:** concurrencia, idempotencia, cola, fallas parciales.
2. **Verificación de cada hallazgo contra el código** antes de tocarlo. Lo que no se pudo reproducir no se corrigió a ciegas.
3. **Corrección con prueba de regresión.** Las 37 pruebas están en `libro/tests/test_auditoria_5.py` y cada una fija el
   comportamiento corregido. La de R3 se comprobó además al revés: sin la corrección falla («ErrorLiga not raised») y con ella
   pasa.
4. **Suite completa** (`make test`) y **las 21 demostraciones** en bases desechables.
5. **Simulación del mes de enero 2027**, repetida en tres variantes:
   - rutina D+1 con IA en observación;
   - D+1 con la IA apagada;
   - orden semanal (cada CFDI se valida antes de que llegue su banco).

   Además se comparó la foto contable con las corridas previas a las correcciones.

## 2. Evidencia

| Prueba | Resultado |
|---|---|
| `make test` | **912 pruebas en verde**: 875 de F00–F16 y 37 de regresión de esta auditoría |
| Demostraciones | F00 33/33 · F01 42/42 · F01V 45/45 · F02 51/51 · F03 39/39 · F03A 55/55 · F04 45/45 · F04FX 35/35 · F05 57/57 · F06 54/54 · F06A 42/42 · F07 65/65 · F08 46/46 · F09 51/51 · F10 48/48 · F11 58/58 · F12 51/51 · F13 31/31 · F14 27/27 · F15 20/20 · F16 12/12 |
| Simulación D+1, IA simulada | 39 de 39 comprobaciones · 301 decisiones = 301 pólizas · Debe = Haber 9,419,932.85 |
| Simulación D+1, IA apagada | 38 de 38 · foto contable **idéntica** a la de IA simulada (el informe es el mismo con y sin IA, RQ-39) |
| Simulación semanal | 38 de 38 · saldos, cartera, aplicaciones y papel de IVA **idénticos** a la D+1; 390 decisiones (las 89 combinadas se deciden por separado) |
| Antes y después de las correcciones | `foto_f15.json` (saldos por cuenta, cartera, aplicaciones y papel de IVA) **idéntica byte a byte**: ninguna corrección movió una cifra aceptada |

Los tres hallazgos que deja la simulación ya se conocían y no son fallas:
- un CFDI de otro RFC dentro del ZIP de recibidos de la semana 3: se aísla con ING-RFC, como debe ser, y una persona lee el rechazo;
- tres proveedores con empate 1–1 en el tipo de operación DIOT, que decide el fiscalista;
- AG-05 no puede marcar antes de validar 4 de 5 cuentas atípicas del primer mes porque su proveedor aún no tiene historial (meta de F14.6).

## 3. Dictamen por área

### 3.1 Sistemas y seguridad
- **Aislamiento por RFC (DEC-19).**
  - Se cerró una regresión real (S2): el buzón guardaba como original de una empresa un XML o un ZIP de CFDI de otra. Ahora se
    rechaza antes de guardar, como ya hacía la carga de CFDI.
  - Queda abierto el ZIP mixto (propios y ajenos): se guarda completo y sólo sus CFDI propios entran. Lo decide el socio.
- **Entradas no confiables.**
  - Correo: un carácter nulo en el asunto o en el nombre de un adjunto detenía la lectura del correo de **todas** las empresas
    (S1). Se corrigió; además, un mensaje que falla queda marcado y no detiene a los demás.
  - Excel y ZIP: tienen tope de descompresión (S5).
  - Carpeta compartida: mide antes de leer y no sigue enlaces simbólicos (S5, S6).
  - Remitentes: se respetan los tipos autorizados de cada uno (S3).
- **Suplantación del remitente (S4).** Se puede exigir `dmarc=pass` con un ajuste que nace apagado mientras D-15 esté pendiente.
- **e.firma (DEC-03).** El detector reconoce:
  - un ZIP dentro de otro;
  - un miembro renombrado;
  - bytes antes del ZIP;
  - comprimidos que no se pueden revisar (7z, rar), que no entran.

  No existe ningún campo, ajuste, modelo ni archivo para la e.firma o la contraseña del SAT.
- **Permisos y bitácora (R9).** Las negaciones de permiso dentro de un servicio se perdían con el rollback de su transacción.
  Ahora se registran después, como en las fases anteriores (`despacho.bitacora.negacion`).
- **Errores 500.** Los provocados por un id no numérico o por un archivo que falta ahora dan un mensaje o un 404 indistinguible.
- **Revisado y correcto:**
  - las ~150 rutas tienen su permiso;
  - CSRF y POST en todo cambio;
  - sin `|safe` ni `mark_safe`;
  - SQL con parámetros;
  - XML con `defusedxml`;
  - redirecciones validadas.

### 3.2 Contabilidad
- **Gasto o IVA duplicados.** Se corrigieron los tres caminos que los registraban dos veces:
  - **C1:** vale con sólo RFC capturado antes que su CFDI;
  - **C2:** CFDI del banco que no cuadra con sus comisiones. Ahora nace detenido y sólo el contador lo provisiona aparte, con
    motivo (SQL `0035`);
  - **C3:** un UUID amparaba dos vales o un IVA distinto.
- **Combinada PUE (DEC-38).**
  - Cuadra al centavo contra el camino provisión más liquidación, también con retenciones, descuentos e IEPS.
  - `contabilizar()` vuelve a comprobar su forma (C10) y exige el rol que fija el parámetro (C12).
  - **Abierto (C5):** una combinada publicada no se puede revertir con contrapartida. Un CFDI cancelado después no tiene salida
    dentro del sistema; hay que diseñar su rectificación.
- **Partida doble, Decimal y único escritor.**
  - Ningún módulo nuevo llama a `contabilizar()` desde la IA.
  - No hay `float` en importes.
  - Cada póliza sale de una decisión individual: en la simulación, 301 peticiones = 301 pólizas.

### 3.3 Fiscal
- **Acuses.**
  - Ya no se registra el acuse de otro RFC, uno sin RFC ni una complementaria tomada por la cantidad de la hoja (F3, F6).
  - «iva» dentro de «definitiva» ya no clasifica el acuse como IVA (F4).
  - Un 0.00 = 0.00 con saldo a favor ya no se da por bueno.
- **Hoja de captura (F5).** Lo que el papel no lleva se muestra «sin cifra» y se captura con su soporte:
  - el IVA retenido a la empresa (art. 5-D LIVA);
  - el saldo a favor anterior (art. 6 LIVA);
  - el valor de los actos cuando un renglón no trae base.
- **Caja chica (F2).** Un ticket, una nota o una remisión ya no dan IVA acreditable. **Abierto:** «CFDI» o «Factura» sin UUID
  todavía cuentan como comprobante. Exigir el UUID lo deciden el contador y el fiscalista.
- **DIOT.**
  - Con D-08 en «no acreditable» ya cuadra y se genera (F7b).
  - **Abierto (F7a):** confirmar en el instructivo 2025 si un RFC puede ir en varios renglones (uno por tipo de operación).
- **D-08 sin firmar (F1).** El IVA de comisiones sin CFDI se presenta como se publicó, con el aviso COM-IVA en el papel.
  Bloquearlo cambiaría cifras ya aceptadas de F09 y F10. Se cierra con la firma del fiscalista.
- **Parámetros (regla 9).** Ninguna tasa, tope ni umbral nuevo vive en el código.

### 3.4 Administración y operación
- **Carga por rol** (minutos estables por RFC al mes, simulación):

  | Rol | Base | F14 | F15 | Cambio contra la base |
  |---|---|---|---|---|
  | Auxiliar | 362.35 | 275.66 | **216.87** | −40 % |
  | Contador | 46.27 | 65.55 | **92.98** | sube |
  | Fiscalista | 79.53 | 79.53 | **74.22** | baja |
  | Total | 492.21 | — | **388.13** | −21 % |

  La meta de F15 (−189 min, ±30 %) no se alcanza en total. El contador sube porque valida por omisión las 89 combinadas (DEC-38)
  y la muestra semanal (V-18). El parámetro `pue_combinada.valida` permite pasárselas al auxiliar, y esa decisión es del contador.
- **Cola de tareas (R13).** Con `DESPACHO_COLA=procrastinate`, un trabajador que muere deja su trabajo «corriendo». Hay que
  vigilar la cola. Por omisión todo corre en el acto.
- **Mi día (R10).** Contaba los vencidos con el día UTC y una empresa sin migrar tumbaba la página. Ya se corrigió.
- **Lo que falta se ve (regla 7).** Con el papel «sin datos», los seguimientos de REP ya no pasan a «recibido» (R8). Un lote
  interrumpido se retoma solo y al tercer intento lo revisa una persona (R4).

## 4. Correcciones (resumen)

**30 hallazgos corregidos**, cada uno con su prueba de regresión. Algunos renglones agrupan varios hallazgos menores. La tabla completa, con el hallazgo y la corrección, está en
`docs/fases/ESTADO.md`, sección «Auditoría F13–F16».

| Área | Ids |
|---|---|
| Fiscal | F2, F3, F4, F5, F6, F7b, F9 |
| Contable | C1, C2, C3, C6 |
| Seguridad | S1, S2 (XML y ZIP ajenos), S3, S4 (con ajuste), S5, S6, S7, S8 |
| Robustez | R1, R2, R3, R4, R5, R7, R8, R9, R10, R12, R15 y los errores 500 menores |

**Pruebas existentes que cambiaron, y por qué:**
- `test_f13` 218: el XML ajeno ya no se guarda (S2).
- En `test_f15`, nueva en esta entrega:
  - la hoja (F5);
  - «Mi día»: la hora de recepción quedó fija en la fecha operativa; antes dependía del reloj de la máquina;
  - la plantilla: `set_rollback` dentro del contexto de empresa cerraba la conexión de la prueba.

Ninguna prueba se borró ni se debilitó para aparentar éxito.

## 5. Lo que queda abierto y quién lo decide

| Id | Qué | Decide |
|---|---|---|
| F1, F8 | IVA de comisiones sin CFDI: en espera, provisional o no acreditable (D-08) y su mes | Fiscalista |
| F2 | Exigir UUID en «Comprobante» de caja chica | Contador y fiscalista |
| F7a | Varios renglones por RFC en la DIOT | Fiscalista (instructivo 2025) |
| C4 | IVA de vales a la fecha del pago, no del consumo (art. 5 fr. III LIVA) | Fiscalista |
| C5 | Rectificación de una combinada con CFDI cancelado después | Contador (A16 · DEC-31) |
| C8 | Aviso de inventario negativo en el costo propuesto | Contador |
| S2 | ZIP mixto (propios y ajenos) | Socio (DEC-19) |
| R11 | Muestreo del lunes que deja fuera lo validado de viernes a domingo | D-05 y D-06 |
| R13 | Vigilancia de la cola con trabajador | Operación |
| F6 | El acuse manual no se coteja. Quien corrige una lectura de AG-11 puede teclear la cifra de la hoja | Revisión del contador |
| F5, C7, R6, R14, CSV de AG-11 | Riesgos menores aceptados con su porqué en ESTADO.md: los cuadres de la hoja repiten la fórmula del papel; un pago y un cobro del mismo importe en días seguidos pueden parecer traspaso (cada póliza la valida una persona); un insumo puede quedar en espera sin reintento; `reglas_banco` registra fuera de su transacción; el CSV que deriva AG-11 no escapa fórmulas | — |
| D-01–D-03 | Modelo, presupuesto y precios de la IA; el proveedor real no se probó contra la API | Socio |
| D-04 | Evidencia mínima de la confirmación del cliente (pregunta 9) | Socio y contador |
| D-05–D-07 | Muestreo, ficha ágil y tolerancia de redondeo | Contador |
| D-09–D-13 | Entregas de F16: parámetros por perfil, agente SAT, agregador bancario, portal del cliente, alta por lote | Socio, contador y fiscalista |
| D-14, D-15 | Envío de correo desde el sistema; lectura del buzón de correo y de carpeta (y DMARC) | Socio |

**Además:**
- Los esquemas del Anexo 24 y el formato de 54 campos de la DIOT siguen por cotejar contra la versión oficial (F10).
- La meta de clics y segundos de F05 la mide una persona.

## 6. Condiciones para pasar a producción

1. Tomar y registrar las decisiones D-01–D-15 que afecten al piloto (como mínimo D-08, D-04 y D-15) y cerrar C5.
2. Cotejar los XSD del Anexo 24 y el formato de la DIOT contra la versión oficial vigente.
3. Probar el proveedor real de IA contra la API con datos sintéticos y presupuesto (D-01–D-03), o dejar la IA apagada.
4. Correr un mes en paralelo con CONTPAQi (F12) con datos del piloto y firmar el acta de transición.
5. Restaurar un respaldo con éxito y vigilar la cola si se usa trabajador.
