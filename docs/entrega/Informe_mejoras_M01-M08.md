# CONTA-BALLEZA · Mejoras M01–M08 de la simulación de diciembre 2026

Entrega del 13 de diciembre de 2026, sobre el rediseño recibido (commit `baa0266`). Las ocho fichas de
`docs/entrega/CONTA-BALLEZA_Mejoras_y_soluciones.pdf` están implementadas y probadas con datos sintéticos. **No se declara lista
para producción**: falta la prueba con personas (experimento y metas de tiempo) y el piloto con datos reales.

**Alcance respetado.** Sólo cambian plantillas, vistas, una función de texto de `expediente.py` (M01) y pruebas. Quedan igual los
modelos, el SQL y las migraciones, los permisos (`despacho/permisos.py`), `contabilizar()`, los cálculos, las dependencias, los
ajustes, `app.css`, `marco.js`, la navegación y los datos históricos. No hay CDN, telemetría ni recursos externos, y no se
envía nada al SAT ni a terceros. Ningún importe ni folio de prueba quedó como constante en la aplicación.

## Las ocho mejoras

| # | Problema observado | Solución | Archivos | Prueba (`libro/tests/test_mejoras.py`) | Resultado |
|---|---|---|---|---|---|
| **M01** Expediente | El historial de la v1 decía «Recibió la versión v2 (portal)» cuando la v2 seguía sin acuse. | Las publicaciones por portal futuras escriben «Se publicó la versión vN en el portal». Cambia sólo el texto: el hecho, su fecha, su autor y el destinatario siguen igual. «Recibida» aparece únicamente con acuse, con su fecha y quién lo anotó. Un texto antiguo no se reescribe: la pantalla lo describe en neutral y deja el registro original aparte, rotulado «no es un acuse». Los otros medios conservan su texto. | `libro/expediente.py` (`referencia_aviso`), `libro/views_cierre.py` (`_anotar_avisos`), `libro/templates/libro/expediente.html` | `M01SeparaPublicacionDeAcuse` (3): dos versiones al mismo dueño, sin «Recibió la versión v2» antes del acuse; reenviar el formulario o acusar dos veces no duplica nada; el texto anterior se conserva | 3/3 ✔ |
| **M02** Bancos | En M-0102 ($8,700.00) se aplicaron 5,800.00 y 2,899.99. LAY-SUMA rechazó bien, pero se perdieron los importes y la evidencia. | El rechazo se explica en la misma ficha (código, mensaje, «Falta aplicar 0.01 · Revisa los importes de este cobro») con lo capturado: importes por id de documento, desglose, evidencia y nota. Nada viaja en la URL, cookies, almacenamiento del navegador ni bitácora. El foco va al error. Los importes de documentos que ya no se ofrecen se cuentan sin nombrarlos. La rejilla 2:3 de la página deja ver completa la columna «Aplicar» a 1280 px. | `libro/views_bancos.py` (`_captura`, `_diferencia_de_suma`, `identificar`), `libro/templates/libro/banco_movimiento.html` | `M02RecuperaLaCaptura` (5): corregir un centavo sin recapturar y validar individualmente da una póliza; exceso; eco escapado; saldo cambiado entre envíos; sin permiso, sin ficha ni eco | 5/5 ✔ |
| **M03** Por validar | La F-9001 de diciembre cerrado se ofrecía como lista para validar y C03 sólo aparecía al intentarlo. | El contador ya no llama «listas para validar» a lo que el periodo no admite: dice «N propuestas preparadas · Diciembre ya está cerrado (C03)». La ficha explica con su código (C03/C04) qué impide publicar y, si la función lo permite, lleva a la solicitud de reapertura. «Validar» queda deshabilitado y con `aria-describedby`. El servidor sigue rechazando como antes: la pantalla sólo explica. | `libro/views_documentos.py` (`_restriccion`), `libro/templates/libro/bandeja.html` | `M03PropuestasEnPeriodoCerrado` (2): C03 hasta la segunda firma de la reapertura y una sola póliza después; contador con 0, 1 o varias y con filtros | 2/2 ✔ |
| **M04** Portal del dueño | No quedaba claro qué versión era la vigente para el dueño ni desde cuándo estaba en su portal. | Rótulo «Vigente en el portal · Última versión publicada». La fecha es la de la publicación en el portal, no la de otra entrega. Cada versión sustituida dice cuál la sustituyó, o que la nueva aún no se publica en el portal. Lo interno sigue fuera. | `libro/views_reportes.py` (`dueno`), `libro/templates/libro/dueno.html` | `M04VersionQueVeElDueno` (3): con la v2 interna el dueño ve sólo la v1 autorizada y sus descargas congeladas; la v2 publicada encabeza; sustituida por una versión fuera del portal; sin paquetes y sólo por correo | 3/3 ✔ |
| **M05** Cierre | Después de documentar un seguimiento, la lista volvía al inicio y había que buscar el control otra vez. | La vista regresa al control guardado con un ancla estable, derivada de su clave por huella y sin exponerla, y muestra la confirmación «Guardado». «Ir al siguiente sin documentar» abre su nota, y cuando ya no queda ninguno lo dice. Si el servidor rechaza, se vuelve al mismo control con el motivo. Sin JavaScript, el ancla y el enlace siguen llevando al control; el script sólo pone el foco y abre la nota. | `libro/views_cierre.py` (`_ancla`, `_regreso`, `accion`), `libro/templates/libro/cierre.html` | `M05VuelveAlControlGuardado` (3): recorrido hasta el último; nota inválida; control que ya no está y ancla ajena ignorada | 3/3 ✔ |
| **M06** Conciliación | La tarjeta ···9015 mostraba «Diferencia 0.00» en verde con cuatro movimientos sin póliza, porque se compensaban. | El estado se lee junto: diferencia en dinero, movimientos sin póliza (enlace a `#sin_poliza`) y cobertura del estado bancario. El verde «0.00» sólo aparece si además cuadra. El motivo de «No se puede revisar» se dice con cada razón. Una revisión desactualizada se marca junto al estado actual. | `libro/templates/libro/_conciliacion_estado.html` y `_conciliacion_resumen.html` (nuevas), `bancos.html`, `banco_cuenta.html`, `banco_conciliacion.html` | `M06ConciliacionExplicaElCero` (5): ···9015 con 0.00 y 4 sin póliza; completar el corte no basta sin pólizas; revisión desactualizada; diferencia ≠ 0 y cuenta sin estado; otra empresa → 404 | 5/5 ✔ |
| **M07** Caja chica | El consumo DC-01 aparecía como «Origen (banco y layout)» aunque no es un movimiento del banco. | El rótulo sale del tipo de evento: «Caja chica · Consumo de vales V-01 y V-02 · asiento propuesto», con el fondo (clave, custodio, cuenta, monto fijo), la evidencia y la tabla de vales, donde el vale sin comprobante se marca «!». La reposición M-0206 y el fondeo conservan su renglón del banco. Lo que no se reconoce lleva «Origen». Ni el contenido ni la huella de la propuesta cambian. | `libro/views_documentos.py` (`_origen`, `_lista_folios`), `libro/templates/libro/bandeja.html` | `M07OrigenDelConsumoDeCaja` (4): DC-01 se valida igual; M-0206 y fondeo; anticipo y facturas con su XML; la evidencia no sale de la empresa | 4/4 ✔ |
| **M08** Inicio | El inicio anunciaba «Bancos, reportes y cierre llegan en las fases siguientes», aunque ya existen. | Se cambia por una nota operativa: los accesos son los de la función, el menú «Módulos» lleva a todo, y lo que la función no permite no se ofrece y el servidor lo niega. El inicio no se rediseñó. La nota histórica pasa a `docs/fases/ESTADO.md`. | `libro/templates/libro/inicio.html` | `M08InicioSinAvisosDeFases` (2): cada función ve la nota y sus accesos llevan a destinos reales; el dueño va a su portal; quien no está asignado no ve la empresa | 2/2 ✔ |

Las 27 pruebas nuevas están en `libro/tests/test_mejoras.py`. No se borró, debilitó, omitió ni sustituyó ninguna prueba existente.
Las cifras de las demostraciones no cambiaron.

## Experimento adicional · «Volver a pendientes de [cuenta]» (por separado)

**No se incorporó; queda pendiente.** La ficha 09 pide adoptarlo sólo si reduce acciones *sin aumentar errores ni impacto de
seguridad*, y los errores sólo los mide una prueba con personas.

- **Simulación automatizada (hecha):** después de validar una propuesta de banco, el camino actual a los movimientos pendientes de
  la misma cuenta es Bancos → «N sin identificar» → movimiento, es decir, 3 clics. Con el enlace serían 2, un clic menos.
  Esto cuenta clics; no mide errores ni tiempo de decisión.
- **Prueba con personas (no hecha):** protocolo propuesto. Participan 4 o 5 auxiliares con Diciembre V4 en una base desechable.
  Cada uno hace dos cuentas en orden cruzado, una con el enlace y otra sin él. Se miden clics y segundos con el instrumento de
  F05 (`libro/recorrido.py`) y se cuentan los errores: movimiento de otra cuenta o validación sin revisar. El enlace se adopta
  sólo si baja el tiempo y no suben los errores.
- **Seguridad a revisar si se adopta:** la cuenta debe salir del movimiento validado, en el servidor y bajo la ruta `/e/<RFC>/…`,
  nunca de un parámetro, y una cuenta ajena debe responder con el mismo 404.

## Evidencia anterior y nueva por versión

| Versión | Pruebas | Demostraciones | Origen de la cifra |
|---|---|---|---|
| `d664c73` · Auditoría F06A–F12 | 694 en verde | 17 demostraciones, 817 comprobaciones | `docs/fases/ESTADO.md` (histórico) |
| `baa0266` · Rediseño recibido | **701 en verde** (694 + 7 de `test_presentacion`); ejecutadas hoy en una base desechable: `Ran 701 tests in 875.866s · OK` | 817 de referencia (entrega recibida); no se repitieron sobre esta versión | Línea base de este trabajo |
| Esta entrega · M01–M08 | **728 en verde** (701 + 27 de `test_mejoras`): `Ran 728 tests in 863.339s · OK` | **17 demostraciones, 817 de 817 comprobaciones**: 33/33 · 42/42 · 45/45 · 51/51 · 39/39 · 55/55 · 45/45 · 35/35 · 57/57 · 54/54 · 42/42 · 65/65 · 46/46 · 51/51 · 48/48 · 58/58 · 51/51 | Ejecutado hoy, bases desechables, IA apagada (F08 con proveedor simulado) |

`python manage.py check`: sin observaciones.

### Ciclo de diciembre repetido con el código final

Se armó en la base desechable `cap_final` con los servicios del sistema: Diciembre V4, cierre v1 publicado, reapertura con dos
firmas, F-9001 y cierre v2 publicado en el portal sin acuse. Después se leyó y se comparó con
`docs/entrega/Simulacion/auditoria-final.json`.

| Cifra | Obtenida | Referencia |
|---|---|---|
| Movimientos bancarios | 19 | 19 |
| Pólizas de diciembre | 31 | 31 |
| Renglones | 93 | 93 |
| Debe = Haber | 181,397.04 = 181,397.04 | 181,397.04 |
| Resultado v1 (sustituido) | 11,650.00 | 11,650.00 |
| Resultado v2 (vigente) | 9,650.00 | 9,650.00 |
| Proveedores (por pagar) v2 | 7,080.00 | 7,080.00 |
| Bitácora encadenada | íntegra | — |
| IVA, retenciones, ISR | «Preliminar: tiene faltantes que lo detienen» | preliminar |
| DIOT | detenida (`papel`, `base`, `sin_tercero`, `clasificar`) | bloqueada |

Accesos comprobados en la misma base:

- El dueño ve su portal (200).
- Pólizas y bandeja le responden 403.
- Una ruta inexistente y el otro RFC le responden 404.
- Un auxiliar no asignado recibe 404, el mismo que en un recurso inexistente.

### Revisión visual y de accesibilidad

- **Capturas:** antes y después de cada escena, a 1920, 1440, 1280, 768, 390 y 320 px, más 200 % de zoom.
- **Errores:** 0 en consola en todas las escenas, y ningún desborde horizontal de la página a 390 y 320 px.
- **Teclado:**
  - M02 lleva el foco a `#error_identificar` y el Tab sigue a «Naturaleza».
  - M03 con Alt+V y el botón deshabilitado no envía nada.
  - M05 deja el ancla y la confirmación a la vista, e «Ir al siguiente» enfoca la nota.
- **Impresión:** oculta el menú de módulos y conserva el estado de la conciliación.
- **Convenciones:** estados con símbolo y texto (✓, !, ✕), no sólo color; importes a la derecha con cifras tabulares.

## Cómo ejecutar y cómo revertir

```sh
python3 -m venv .venv && . .venv/bin/activate     # Python 3.12 o superior
pip install -r requirements.txt
export DB_NAME=despacho_prueba ORIGINALES_DIR=/ruta/desechable/originales RESPALDOS_DIR=/ruta/desechable/respaldos
make setup && python manage.py check && make test
make demo-f07 && DESPACHO_HOY=2027-01-15 make run   # las demostraciones reinician sus datos
python docs/entrega/herramientas/verificar.py        # manifiesto y caso de diciembre archivado
```

**Revertir sin tocar datos.** Esta entrega no trae migraciones, SQL ni cambios de modelos. Para volver al rediseño recibido basta
con desplegar el código anterior: `git revert <commit de M01–M08>`, o `git checkout baa0266` en una copia. No hace falta tocar la
base.

Una consecuencia: las entregas por portal hechas con esta versión guardan el texto nuevo «Se publicó la versión vN en el portal».
Ese texto es correcto y permanece al revertir.

## Limitaciones reales

- **Experimento** pendiente de la prueba con personas (ver arriba). Tampoco se midió con personas el tiempo de M02 ni el de M05.
- **Capturas:** salen de estados armados con los servicios del sistema, los mismos que usa la simulación, no de repetir a mano
  la sesión de 22 decisiones.
- **Importes sin «$»:** los textos nuevos los escriben como el resto del sistema («Falta aplicar 0.01», «Diferencia 0.00»).
- **Tablas anchas en el teléfono:** a 390 y 320 px se desplazan dentro de su contenedor; la página no se desborda.
- **Acuse del portal:** sigue siendo el límite conocido de la auditoría (I3). Lo da cualquier usuario «dueño» con acceso
  vigente, no necesariamente la persona nombrada.
- **Pendientes que no cambian:** el proveedor de IA real sigue sin probar contra la API (F08), y los XSD del SAT siguen
  pendientes de cotejar contra la versión oficial (F10).

## Archivos de la entrega

- **`Balleza-Compacto-M01-M08.zip`**: el proyecto completo y ejecutable con este informe. Excluye `.git`, bases de datos, el
  almacén de originales y respaldos, entornos virtuales, cachés, ZIP anidados y galerías.
  - `MANIFIESTO.sha256` se regeneró al final con la huella de cada archivo de la entrega, excepto él mismo.
  - El manifiesto recibido se verificó antes de editar: 428 archivos coincidían.
  - Las huellas contables y los archivos de auditoría de `docs/entrega/Simulacion/` no se tocaron.
- **`Balleza-Visual-M01-M08.zip`** (opcional): `Comparativo_M01-M08/index.html` muestra el antes y el después de cada escena en
  cada ancho, sin recursos externos.
