# CONT CAPITAL · sistema contable del despacho

**CONT CAPITAL** es el nombre del sistema desde el 14/12/2026. Antes se llamaba CONTA-BALLEZA, y el repositorio conserva ese
nombre. Lema: *Contabilidad en orden. Decisiones con certeza.*

Construcción por fases del sistema descrito en `docs/biblia/` (Plan Maestro V6).
Las reglas para Claude Code están en `CLAUDE.md`; la hoja de ruta y un prompt por fase, en `docs/fases/`.

**Estado:** F00 (base, aislamiento por empresa, permisos, bitácora, originales, respaldo), F01 (catálogo 3-2-3, terceros,
`contabilizar()` con sus 12 comprobaciones, diario, mayor, balanza y captura manual), F01V (primera factura: XML de venta →
propuesta → «Validar esta póliza» → mayor y balanza → recarga sin efecto) y F02 (ZIP de CFDI y metadatos del SAT → cobertura
por día, relaciones, cancelación posterior, lotes que se pueden repetir), F03 (clasificación de compras N1–N4 y N6, cola por
exposición, reglas con evidencia) y F03A (cartera: saldo por factura a cualquier fecha, parcialidades con IVA proporcional,
notas de crédito, anticipos, antigüedad y comparación por UUID) terminadas. Sigue F04. Ver `docs/fases/ESTADO.md`.

## Requisitos
- Python 3.12 o superior
- PostgreSQL 16 (incluye `pg_dump` y `pg_restore`)

## Instalación local
1. Crea el usuario y la base de datos (en la consola de PostgreSQL, como administrador):
   ```sql
   CREATE ROLE despacho LOGIN PASSWORD 'despacho' CREATEROLE CREATEDB;
   CREATE DATABASE despacho OWNER despacho;
   ```
   Para otra contraseña o servidor usa las variables `DB_NAME`, `DB_USER`, `DB_PASSWORD`, `DB_HOST`, `DB_PORT`.
2. Instala y migra: `make setup` (en Windows sin `make`: `pip install -r requirements.txt` y `python manage.py migrate`).
3. Prueba las fases: `make test`, `make demo-f00`, `make demo-f01`, `make demo-f01v`, `make demo-f02`, `make demo-f03`, `make demo-f03a`, `make demo-f04`, `make demo-f04fx`, `make demo-f05`, `make demo-f06`, `make demo-f06a`, `make demo-f07`, `make demo-f08`, `make demo-f09`, `make demo-f10`, `make demo-f11` y `make demo-f12` (o `python manage.py test despacho libro`,
   `python manage.py demo_f00`, `python manage.py demo_f01`, `python manage.py demo_f01v`, `python manage.py demo_f02`, `python manage.py demo_f03`, `python manage.py demo_f03a`, `python manage.py demo_f04`, `python manage.py demo_f04fx`, `python manage.py demo_f05`, `python manage.py demo_f06`, `python manage.py demo_f06a`, `python manage.py demo_f07` y `python manage.py demo_f08`). Cada demostración reinicia los datos de demo; la última que corras es la que queda.
4. Abre el sistema: `make run` (o `python manage.py runserver`) y entra a http://127.0.0.1:8000

Usuarios de la demostración (contraseña `demo1234`): `francisco` (socio), `contador` (ambas empresas),
`aux_norte` (sólo Servicios Norte), `fiscal` (Servicios Norte, sin permiso de subir), `aux_cumbres` (revocado en la demo).

**Prueba de dos pestañas:** abre una ventana normal como `aux_norte` y una ventana de incógnito como `contador`.
Exporta los originales desde cada una y compara: cada archivo lleva su RFC y sólo sus datos.

**Captura de una póliza (F01):** corre `make demo-f01` y `make run`, entra como `aux_norte` y abre
http://127.0.0.1:8000/e/SNO2001019X1/2026-12/polizas/ — **Ins** abre una póliza nueva y agrega líneas, **F3** busca la
cuenta, la diferencia se actualiza al teclear y **Alt+V** pasa a la ficha y valida. Sólo se valida con diferencia 0.00.
Como `contador` revisa Cuentas (naturaleza y niveles), Auxiliares y Balanza a niveles 1, 2 y 3.
`francisco` es socio: consulta todo, no valida pólizas.

**La primera factura (F01V):** corre `make demo-f01v` y `make run`, entra como `aux_norte` y abre
http://127.0.0.1:8000/e/SNO2001019X1/2026-12/bandeja/ — la propuesta de V-001 espera con su origen (XML), su asiento y su
efecto esperado. **Alt+V** valida esa póliza y sólo esa (D-01). Comprueba en Auxiliares (105-01-001) y en Balanza:
Clientes 12,000.00 · Ventas 10,344.83 · IVA trasladado no cobrado 1,655.17. Después sube otra vez
`docs/anexos/casos/MX-01/V-001.xml` en Facturas: «duplicado, 0 efectos». Como `contador`, Cuentas → «Cuentas de función»
muestra de dónde salen las cuentas de la propuesta.

**Facturas y cobertura (F02):** corre `make demo-f02` y `DESPACHO_HOY=2026-12-10 make run` (la demostración ocurre el
10/12/2026; sin esa variable el sistema usa la fecha de hoy), entra como `aux_norte` y abre
http://127.0.0.1:8000/e/SNO2001019X1/2026-12/facturas/ — la tabla dice, por día, cuántos comprobantes se esperan según los
metadatos del SAT y cuántos XML hay: 07/12 Completo, 08/12 Completo (1 cancelado, 2 duplicados), 09/12 Parcial porque falta
un recibido de 2,320.00. Los archivos de la jornada quedan en `almacen/demo_f02/`: sube otra vez `cfdi_2026-12-07.zip`
(«15 reconocidos, 0 efectos») y luego `G-033.xml` (el 09/12 pasa a Completo). Para ver una cancelación posterior, valida
V-004 en «Por validar», sube `metadatos_emitidos_2026-12-01_09_corte2.txt` como emitidos del 01 al 09/12 y entra como
`contador` a Hallazgos. En Windows sin `make`: `set DESPACHO_HOY=2026-12-10` antes de `python manage.py runserver`.

**Propuestas y clasificación (F03):** corre `make demo-f03` y `DESPACHO_HOY=2026-12-10 make run`, entra como `aux_norte` y abre
http://127.0.0.1:8000/e/SNO2001019X1/2026-12/bandeja/ — la cola viene ordenada por exposición (lo que más puede costar, primero).
**Alt+V** valida la póliza abierta y abre la siguiente; **Alt+E** cambia la cuenta de un concepto y deja elegir «sólo esta
factura», «siempre este RFC» o «este RFC + ClaveProdServ» (los dos últimos proponen una regla); **Alt+A** deja una aclaración
para el contador. Como `contador`, «Reglas de clasificación» (liga al pie de la bandeja) aprueba o descarta borradores, reactiva
reglas suspendidas, carga los criterios del despacho y aprueba la política de conceptos pequeños; ahí está también la tabla que
explica el orden de la cola. No existe «validar todas»: cada póliza es una decisión. Mes a volumen:
`DESPACHO_HOY=2027-02-02 make run` y http://127.0.0.1:8000/e/RCN1905153K7/2027-01/bandeja/ (247 borradores).

**Cartera (F03A):** corre `make demo-f03a` y `DESPACHO_HOY=2027-02-05 make run`. Como `francisco` abre
http://127.0.0.1:8000/e/SNO2001019X1/2027-01/cartera/clientes/ (o Clientes → «Cuentas por cobrar») y entra a Operadora SASB:
«Cambiar fecha de corte» al 31/12/2026 muestra 12,400.00 (V-001 12,000.00 y V-002 400.00) aunque en enero ya se cobró todo; al
31/01/2027 muestra 0.00. Como `contador`, Mercados del Valle enseña cada aplicación con su IVA (parcialidad 1,379.31, nota de
crédito 160.00, anticipo 800.00) y «Exportar estado de cuenta». Como `aux_norte`, en «Por validar» de enero la nota NC-03 muestra
el saldo de V-004 antes y después, y NC-09 no se puede validar porque excede el saldo; en el estado de cuenta puede marcar un
documento «en disputa» y subir una relación CSV `uuid,folio,saldo` en «Comparar por UUID». Los cobros y pagos de la demostración
entran con su layout.

**Bancos (F04):** corre `make demo-f04` y `DESPACHO_HOY=2027-01-08 make run`. Como `aux_norte` abre
http://127.0.0.1:8000/e/SNO2001019X1/2026-12/bancos/: la cuenta BBVA muestra el saldo del banco, lo que está en tránsito, el saldo
en libros y la diferencia. MB-05 está «Por validar» (se valida en la bandeja, una por una) y MB-06 espera la aclaración ACL-0001.
MB-01 enseña el renglón literal del banco, su póliza y las dos versiones del layout: la v2 cambió el folio con una rectificación
de 0 pólizas que aprobó `contador` (V-002 volvió a 12,000.00 y V-001 quedó en 400.00). «Plantilla del layout» baja el CSV
prellenado de lo que falta identificar. Como `francisco`, en http://127.0.0.1:8000/e/MIC180522AB3/2026-12/bancos/ la conciliación
de BBVA es 16,334.00 − 4,640.00 (cheque CH-0012 en tránsito) = 11,694.00, revisada por el contador, y «Caja chica» está en
3,000.00. En enero (`/e/MIC180522AB3/2027-01/bandeja/`) `aux_cumbres` tiene por validar el IVA del cheque que el banco ya cobró.

**Dólares (F04FX):** corre `make demo-f04fx` y `DESPACHO_HOY=2027-02-17 make run`. La demo crea además Tecnología Regia
(`TEC2103087Q2`, auxiliar `aux_regia`). Como `contador` abre http://127.0.0.1:8000/e/TEC2103087Q2/2027-01/dolares/ (también desde
Bancos → «Dólares»): cada partida muestra su saldo en USD, el valor en libros, el tipo de cierre con su fuente, el valor valuado y
la diferencia; las tres están valuadas (VA-01, VA-02, VA-03), una decisión por partida. Abajo están los tipos de cambio con sus
tres fechas (determinado, publicado, uso) y su finalidad contable o fiscal, el flujo de enero con el renglón «efecto por cambios
en el valor del efectivo» (4,103.20) y el papel del IVA al tipo fiscal (240.00). En febrero (`/2027-02/dolares/`) el banco tiene
USD 15,208.00 y la valuación dice «sin datos» porque el tipo del 28/02 todavía no existe. Como `aux_norte`, en
http://127.0.0.1:8000/e/SNO2001019X1/2027-01/bandeja/ la compra C-900 en dólares del 01/01 muestra `USD 580.00 × 17.10 (FIX
publicado)` por línea y espera su validación; en `/e/SNO2001019X1/2026-12/dolares/` USD-01 aparece valuada (pérdida 280.00) y el
auxiliar sólo consulta.

**Consultas y sucursales (F05):** corre `make demo-f05` y `DESPACHO_HOY=2027-02-05 make run`. La demo crea Refacciones del Centro
Norte (`RCN1905153K7`, auxiliar `aux_centro`) con las sucursales A y B y enero de 2027 completo. Pulsa «/» en cualquier pantalla y busca
`23,200.00`, `20000`, `V-101`, `TUN160415AB7` o `D-01` (en Servicios Norte hay otra D-01: cada pestaña ve la suya). En
http://127.0.0.1:8000/e/RCN1905153K7/2027-01/polizas/?cliente=TALLERES los filtros se ven como fichas, se guardan por función y la
exportación los imprime; ↑ ↓ y Enter abren una póliza y Alt+← regresa igual. En `/auxiliares/?cuenta=102-01-001&al=2027-01-15` el
banco muestra su saldo al 15/01 (120,800.00) y en `/auxiliares/?cuenta=105-00-000` los cuadres Σ auxiliares = mayor y Σ documentos =
cuenta de control. En `/sucursales/` están los resultados por sucursal, «Por asignar» (los honorarios de D-06, 10,000.00) y las reglas
de reparto con su vigencia. **Falta una medición tuya:** en `/balanza/` abre «De la cifra al soporte», pulsa «Medir recorrido desde
esta balanza», abre una cifra y sigue hasta su XML o su renglón bancario; la balanza te dice cuántos clics y segundos te tomó contra la
meta de 4 clics y 60 s.

**Estados financieros (F06):** corre `make demo-f06` y `DESPACHO_HOY=2027-02-05 make run`. La demo deja cuatro empresas. En
http://127.0.0.1:8000/e/SNO2001019X1/2026-12/estados/ (contador) Servicios Norte muestra MX-01 como «Emitido v2»: resultado
15,589.66, activo 51,800.00 = pasivo 6,210.34 + capital 45,589.66 y flujo de operación 8,584.00 por los dos métodos; abre un renglón
para ver sus cuentas y, en «Emisiones», la v1 congelada con su tabla de diferencias. En `/e/MIC180522AB3/2026-12/estados/` está
Diciembre V4 (60,042.00 = Δ efectivo). En `/e/TEC2103087Q2/2027-01/estados/` P3 queda en **borrador** para que lo apruebes tú con
«Aprobar y emitir v1»; ahí puedes cambiar a la «Nueva NIF B-3 (2028)», que en 2027 ya se puede adoptar. En
`/e/RCN1905153K7/2027-01/estados/` P2 está emitido con (15,000.00) después de registrar el costo. Sólo el contador emite; lo emitido
no se edita: si el libro o el mapa de rubros cambian, el visor lo avisa y pide la versión siguiente con su motivo. **Te toca a ti**
revisar la presentación y las notas, y validar el mapa de la nueva NIF B-3, que es preliminar.

**Activos fijos (F06A):** corre `make demo-f06a` y `DESPACHO_HOY=2027-03-01 make run`. En
http://127.0.0.1:8000/e/TEC2103087Q2/2027-03/activos/ (contador) la laptop de P3 tiene su ficha AF-001 (20,000.00, 48 meses, 30 %
fiscal) con enero y febrero ya publicados; la cuota 3 de 48 está «Por validar»: pulsa «Validar cuota» y repítelo para ver «0
efectos». Abre AF-001 para ver la tabla contable y fiscal lado a lado (47 cuotas de 416.67 y la última de 416.51; 500.00 fiscales
al mes desde febrero). En `/e/SNO2001019X1/2027-01/activos/` hay una camioneta con mejora y tope fiscal de 175,000.00, un servidor
vendido, una impresora dada de baja y un proyector que sigue como «compra de activo sin ficha»: **confirma tú su ficha** — la vida
útil y la tasa fiscal las validas tú; el sistema sólo propone el máximo vigente. En `/e/MIC180522AB3/2026-12/activos/` Cumbres no
tiene activos y cierra con la declaración del contador. El papel fiscal es preliminar (sin INPC): lo valida el fiscalista.

**Cierre, vista madre, reapertura y expediente (F07):** corre `make demo-f07` y `DESPACHO_HOY=2027-01-15 make run`. En
http://127.0.0.1:8000/e/MIC180522AB3/2026-12/cierre/ (contador) diciembre de Cumbres está «Cerrada v2»: la lista de cierre con sus
cuatro categorías (bloqueo de integridad, pendiente fiscal, seguimiento, aviso), la balanza congelada con su huella y, abajo, el
historial con el **v1 conservado** (11,650.00 y 4,760.00) y la tabla de diferencias contra el v2 (9,650.00 y 7,080.00) que nació
al reabrir por la factura tardía F-9001. Pulsa «Solicitar reapertura»: como el paquete ya se entregó, pide **dos firmas** — autoriza
como `contador` y cofirma como `francisco` (socio). En `/e/MIC180522AB3/2026-12/expediente/` está el paquete del dueño v2
«Publicado» y el v1 «Sustituido» con su aviso; «Ver el paquete tal como viaja» muestra lo que recibe el dueño (sin auditoría
interna). En `/e/MIC180522AB3/2027-01/madre/` está la vista madre (día, semana, mes) con la cobertura por fuente y el informe D+1, y
en `/hallazgos/` el recorrido de cada hallazgo. La póliza de F-9002 en enero trae el rótulo «Afectó periodo anterior · 2026-12».
**Te toca a ti**: liberar cada cierre (escribiendo el periodo), documentar los seguimientos, escribir la nota ejecutiva y aprobar el
paquete. El sistema no envía nada: registra la entrega y el acuse que una persona hizo. Para el informe diario programa
`python manage.py informe_d1` a las 06:00 (cron o el programador de tareas de tu servidor).

**DIOT y contabilidad electrónica (F10):** corre `make demo-f10` y `DESPACHO_HOY=2027-01-15 make run`. Entra como `fiscal` y
abre `/e/MIC180522AB3/2026-12/envios/` (menú «SAT»): el catálogo de cuentas, la balanza de comprobación y la DIOT del mes, cada
uno con su estado —Sin generar, Generado, Presentado—, lo que lo detiene, el esquema contra el que se validó y su cuadre. La
balanza XML sale de la **balanza congelada del cierre** y sólo se genera si el XML ya escrito dice lo mismo, cuenta por cuenta;
si la balanza ya se presentó y el periodo se reabrió, la siguiente sale **complementaria** con su fecha de modificación y la
anterior se conserva con su acuse. La DIOT (`/envios/diot/`) sale del **papel de IVA revisado**: un renglón de 54 campos por
tercero y tipo de operación, con el tipo de tercero capturado una sola vez en el proveedor; si no es idéntica al papel, no se
genera. Las pólizas y los auxiliares se generan a requerimiento, con el número de orden. **Nada se presenta desde la
aplicación**: el archivo sale sin sello, una persona lo firma y lo presenta en el portal con su propia e.firma y después el
contador registra el acuse. Importante: los esquemas del Anexo 24 (v1.3) y el formato de la DIOT que trae el repositorio son
copias de una referencia pública guardadas con su huella (el portal del SAT no era alcanzable al construirlo); **tu fiscalista
debe cotejarlas contra la versión oficial** con la tabla que está al pie de la pantalla, y de nuevo cuando salga la RMF 2027.

**Reportes y paquete del dueño (F11):** corre `make demo-f11` y `DESPACHO_HOY=2027-01-15 make run`. Entra como `dueno_cumbres`
(tú, Francisco, en el papel del dueño): llegas directo a tu portal, con el paquete de diciembre v2 «Vigente» —cuatro cifras, la
nota ejecutiva, los pendientes de tu parte y tres documentos en PDF y Excel— y el v1 «Sustituido». Pulsa «Acuso de recibido».
No verás pólizas, bitácoras ni otra empresa. Como `contador`, abre `/e/MIC180522AB3/2026-12/reportes/` (menú «Reportes»): el
catálogo completo, cada reporte con su rótulo de IVA; «Ventas y cobros» va del resumen por tercero a sus documentos y a la
póliza, y al pie trae su contraste contra el mayor; se exporta a Excel y a PDF con RFC, periodo, filtros, versión y fecha.
Como `aux_cumbres`, «Diseñar un reporte»: eliges fuente, columnas, filtros, agrupación y fórmulas de una lista cerrada (no se
escribe SQL, máximo 24 columnas), ves la vista previa y guardas el borrador; **lo publica el contador**, y sólo si cuadra con
el mayor. En `/expediente/` la nota ejecutiva parte de un borrador: el de AG-08 si ese agente está activo, o el del sistema si
la IA está apagada; **siempre la aprueba el contador**. Para darle acceso a un dueño real, entra como socio a «Empresas» →
«Acceso del dueño»: creas su usuario con una contraseña inicial que le entregas en persona (todavía no hay cambio de
contraseña ni avisos por correo).

**Paralelo con CONTPAQi, migración y nómina externa (F12):** corre `make demo-f12` y `DESPACHO_HOY=2027-06-15 make run`. Como
`contador`, abre `/e/SNO2001019X1/2027-06/paralelo/` (menú «Paralelo»): Servicios Norte llegó de CONTPAQi con 300 partidas
abiertas; verás el acta de apertura firmada con su conciliación al centavo (Σ partidas = saldo de control), los seis meses del
paralelo —cada uno comparado por cuenta y por documento, con sus diferencias clasificadas y **la firma del contador**— y el
acta de transición que **decidiste tú como socio**. En `/e/SNO2001019X1/2027-02/paralelo/mes/` está febrero: la v1 con un
error propio y la v2 ya corregida. Mientras no haya acta de transición, la pantalla dice que **el libro oficial sigue en
CONTPAQi**. En «Nómina» (sólo contador y socio) está NOM-2027-06-Q1: entró un resumen **con totales, sin datos por persona**,
el contador aprobó su provisión y la dispersión de 25,000.00 liquidó el pasivo **una sola vez**; el segundo egreso igual sigue
sin identificar en «Bancos». Como `francisco`, en el portafolio abre «Respaldos»: ahí se respalda una empresa, se **prueba la
restauración** en una base aislada (la transición lo exige) y se arma el **expediente de salida** de un RFC —libro, cartera,
comprobantes, bitácora y originales en formatos abiertos, con manifiesto de huellas— para cuando un cliente se va. Para
empezar con una empresa real: exporta de CONTPAQi la balanza al corte y la relación de partidas abiertas (las plantillas se
descargan en «Paralelo») y cárgalas; si no cuadran al centavo sale un acta de diferencias que se corrige en CONTPAQi.

**Papeles fiscales (F09):** corre `make demo-f09` y `DESPACHO_HOY=2027-01-15 make run`. Entra como `fiscal` y abre
`/e/MIC180522AB3/2026-12/fiscal/`: los tres papeles del mes (IVA por flujo, retenciones, ISR provisional) con su estado
—Preliminar, Revisado, Presentado—, la vigilancia del umbral de $50 millones y los parámetros fiscales. **Ninguna tasa vive en
el código**: cada valor lo propone el contador o el fiscalista con su fuente, la fecha en que se consultó y su vigencia dentro de
un ejercicio, y sólo cuenta cuando el fiscalista lo firma; sin eso el papel sale «preliminar» y lo dice en su lista de
faltantes. Cada papel trae sus renglones por documento (con liga a la póliza), los totales de control sumados por comprobante,
el puente a libros y los faltantes. El fiscalista resuelve lo que lo detiene (por ejemplo un REP que no coincide con lo
aplicado: `/e/SNO2001019X1/2026-12/fiscal/iva/`), lo marca «revisado» —se congela con su huella— y **una persona presenta fuera
de la aplicación**; después el contador registra el acuse (número de operación, fecha, quién presentó, importe y el PDF). El
sistema no presenta, no paga y no guarda e.firma ni contraseñas del SAT. Los valores de la demostración son sintéticos: en
producción los captura tu fiscalista con su fuente real.

**Agentes de IA en observación (F08):** corre `make demo-f08` y `DESPACHO_HOY=2027-01-15 DESPACHO_IA_PROVEEDOR=simulado make run`.
La IA necesita **dos llaves**: que el despliegue configure un proveedor (`DESPACHO_IA_PROVEEDOR`: `ninguno` por omisión, `simulado`
para probar sin salir a la red, `anthropic` para el modelo real) y que el socio la encienda en http://127.0.0.1:8000/despacho/ia/
(entra como `francisco`). Después, como `contador`, abre `/e/MIC180522AB3/2026-12/agentes/`: arriba está el informe D+1 **sin IA y
con IA, con la misma huella**; abajo, los diez agentes con su estado y evaluación, la consulta en español («pólizas de diciembre de
2026 mayores a 10 mil») y el registro de cada propuesta con lo que el agente leyó, lo que respondió y cómo se verificó. En
`/hallazgos/` el comentario de los agentes va aparte del informe: **tú decides** cada observación («Procede» abre un hallazgo; «No
procede» pide motivo). Ningún agente contabiliza, valida, envía ni cierra, y todo funciona igual con la IA apagada. Para el modelo
real instala el paquete (`pip install anthropic`), define `DESPACHO_IA_PROVEEDOR=anthropic` y tus credenciales de la API
(`ANTHROPIC_API_KEY`); `DESPACHO_IA_MODELO` y `DESPACHO_IA_ESFUERZO` eligen modelo y esfuerzo. Por omisión, si el modelo declina
una petición el servicio puede responder con otro modelo; apágalo con `DESPACHO_IA_FALLBACKS=0`. Cada llamada espera a lo más
`DESPACHO_IA_TIEMPO_MAXIMO` segundos (120 por omisión) con `DESPACHO_IA_REINTENTOS` reintentos (0), y en cada corrida un agente revisa a lo más
`DESPACHO_IA_MAX_CASOS` casos (200; lo demás se dice, no se corta en silencio). `informe_d1` hace primero los informes de todas
las empresas y después el comentario de los agentes. **El proveedor real no se probó en este entorno** (sin acceso a la API):
vigila su primera corrida.

**Con datos reales (fuera de la demostración):** define `DJANGO_DEBUG=0`, `DJANGO_SECRET_KEY` (50 caracteres o más),
`DB_PASSWORD` y `DJANGO_ALLOWED_HOSTS`; las cookies exigen HTTPS (`DJANGO_HTTP_SIN_TLS=1` sólo para probar en local). Los
respaldos van firmados con `RESPALDO_LLAVE` (o la llave del sistema): guarda esa llave aparte, porque `restaurar_empresa`
rechaza un respaldo sin firma o alterado (`--aceptar-sin-firma` acepta uno anterior a la firma, bajo tu responsabilidad).
Las demostraciones se niegan a reiniciar una base que tenga empresas con RFC que no son de prueba.

**Metadatos del SAT:** se declaran sólo días terminados (hasta el día anterior a la fecha operativa) y rangos de hasta 366
días. Si se cargó un rango equivocado, el contador lo anula en Facturas → «Metadatos recibidos» con un motivo; la carga
queda a la vista como anulada y la cobertura se recalcula.

Terceros incluidos: `despacho/static/despacho/htmx.min.js` (htmx 2.0.4, licencia 0BSD, ver `htmx.LICENSE.txt`). Dependencias de Python en `requirements.txt` (Django, psycopg, openpyxl, defusedxml, pypdf); `anthropic` es opcional y sólo hace falta con `DESPACHO_IA_PROVEEDOR=anthropic`.
