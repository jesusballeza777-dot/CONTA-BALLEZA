# Sistema contable del despacho

Construcción por fases del sistema descrito en `docs/biblia/` (Plan Maestro V6).
Las reglas para Claude Code están en `CLAUDE.md`; la hoja de ruta y un prompt por fase, en `docs/fases/`.

**Estado:** F00 terminada (base, aislamiento por empresa, permisos, bitácora, originales, respaldo). Ver `docs/fases/ESTADO.md`.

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
3. Prueba la fase: `make test` y `make demo-f00` (o `python manage.py test despacho` y `python manage.py demo_f00`).
4. Abre el sistema: `make run` (o `python manage.py runserver`) y entra a http://127.0.0.1:8000

Usuarios de la demostración (contraseña `demo1234`): `francisco` (socio), `contador` (ambas empresas),
`aux_norte` (sólo Servicios Norte), `fiscal` (Servicios Norte, sin permiso de subir), `aux_cumbres` (revocado en la demo).

**Prueba de dos pestañas:** abre una ventana normal como `aux_norte` y una ventana de incógnito como `contador`.
Exporta los originales desde cada una y compara: cada archivo lleva su RFC y sólo sus datos.
