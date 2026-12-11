# Sistema contable del despacho

Construcción por fases del sistema descrito en `docs/biblia/` (Plan Maestro V6).
Las reglas para Claude Code están en `CLAUDE.md`; la hoja de ruta y un prompt por fase, en `docs/fases/`.

**Estado:** F00 (base, aislamiento por empresa, permisos, bitácora, originales, respaldo), F01 (catálogo 3-2-3, terceros,
`contabilizar()` con sus 12 comprobaciones, diario, mayor, balanza y captura manual) y F01V (primera factura: XML de venta →
propuesta → «Validar esta póliza» → mayor y balanza → recarga sin efecto) terminadas. Sigue F02. Ver `docs/fases/ESTADO.md`.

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
3. Prueba las fases: `make test`, `make demo-f00`, `make demo-f01` y `make demo-f01v` (o `python manage.py test despacho libro`,
   `python manage.py demo_f00`, `python manage.py demo_f01` y `python manage.py demo_f01v`). Cada demostración reinicia los datos de demo; la última que corras es la que queda.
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

Terceros incluidos: `despacho/static/despacho/htmx.min.js` (htmx 2.0.4, licencia 0BSD, ver `htmx.LICENSE.txt`). Dependencias de Python en `requirements.txt` (Django, psycopg, openpyxl, defusedxml).
