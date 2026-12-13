# UX-00 · Auditoría de CONTA-BALLEZA

Se extrajo el ZIP sin .git y se conservó una copia para comparación. No hay AGENTS.md. Referencias de trabajo incluyeron INSTRUCCIONES_TEMA, CLAUDE, README, ESTADO y las 17 fichas F00–F12, módulos y casos sintéticos, Plan Maestro V6 (127 páginas, láminas 62–68), A22, A40 y A49. Se contrastaron los prototipos con los permisos del servidor. Por ejemplo, se mantiene la consulta existente aunque la tabla conceptual por rol simplifique los accesos.

El [inventario legible por máquina](inventario.json) conserva las 129 rutas con parámetros, vistas y decoradores explícitos, enlaces, controles, clases, ramas de plantilla, CSRF, scripts y atributos HTMX. Un decorador vacío no implica acceso abierto. EmpresaMiddleware comprueba asignación, vigencia, empresa, esquema y periodo. contexto_empresa fija search_path y rol. _base aporta las banderas de nómina, bitácora y dimensión de sucursal. La sesión del dueño tiene su propio portal. No se agrega contexto de negocio en el cliente.

## Observaciones previas

- Menú plano de hasta 23 enlaces y búsqueda al final. La barra carece de jerarquía y Salir necesita JS. El lienzo de 1080 px deja poco espacio para comparar, incluso con monitor grande.
- Tablas sin contención local, rejillas con anchos mínimos e inline styles. Varias entradas sólo ofrecen placeholder. Los detalles y los estados se mezclan con la acción. La acción de cargar queda tras un mes de cobertura.
- La bandeja ya enfoca Validar al abrir y puede desplazar el encabezado fuera de vista. Captura usa enteros en centavos. El diálogo F3 es el único intercambio HTMX. consulta.js conserva posición por ruta, sin introducir almacenamiento adicional.
- El repositorio ya documenta límites fiscales y de acuse en ESTADO.md. No se cambian bajo este rediseño. La fecha del portafolio usa el reloj del servidor, independiente de DESPACHO_HOY. Se conserva la distinción.
- PostgreSQL 16.2, Python 3.12, Django 5.2, bases exclusivas por demo y almacenamiento temporal. Evidencia en [QA](qa-regresion.md), [recorridos](recorridos.md) y capturas/antes. Las pruebas de referencia y capturas se ejecutan sobre la copia original.

## Inventario de origen

Las cantidades corresponden al código fuente, incluidas ramas alternativas, antes de renderizar.

Plantilla | Formularios | Controles | IDs | HTMX | Bloque activo
---|---:|---:|---:|---:|---
acceso_dueno | 2 | 5 | 3 | 0 | —
base | 3 | 2 | 3 | 0 | m_inicio, m_orig, m_fac, m_ban, m_pol, m_bancos, m_cli, m_prov, m_ctas, m_aux, m_bal, m_act, m_est, m_rep, m_cie, m_mad, m_fis, m_env, m_age, m_par, m_nom, m_suc, m_buscar, m_bit
entrar | 1 | 1 | 0 | 0 | —
ia | 1 | 3 | 7 | 0 | —
mantenimiento | 0 | 0 | 0 | 0 | —
no_existe | 0 | 0 | 0 | 0 | —
nueva_empresa | 1 | 1 | 0 | 0 | —
portafolio | 0 | 0 | 2 | 0 | —
respaldos | 1 | 4 | 3 | 0 | —
sin_permiso | 0 | 0 | 0 | 0 | —
_envios_versiones | 1 | 6 | 3 | 0 | —
_f3 | 0 | 1 | 0 | 0 | —
_fila_cartera | 2 | 8 | 1 | 0 | —
_fiscal_cabeza | 0 | 0 | 7 | 0 | —
_fiscal_filas_iva | 0 | 0 | 2 | 0 | —
_fiscal_pie | 4 | 20 | 18 | 0 | —
_linea_captura | 0 | 9 | 0 | 0 | —
_observaciones | 2 | 8 | 8 | 0 | —
_reporte_tabla | 0 | 0 | 4 | 0 | —
activo | 4 | 32 | 15 | 0 | m_act
activos | 5 | 42 | 19 | 0 | m_act
agentes | 5 | 15 | 25 | 0 | m_age
balanza | 2 | 3 | 3 | 0 | m_bal
banco_conciliacion | 1 | 1 | 15 | 0 | m_bancos
banco_cuenta | 3 | 15 | 16 | 0 | m_bancos
banco_movimiento | 4 | 22 | 23 | 0 | m_bancos
banco_rectificacion | 1 | 4 | 9 | 0 | m_bancos
bancos | 2 | 13 | 12 | 0 | m_bancos
bandeja | 7 | 28 | 36 | 0 | m_ban
bitacora | 0 | 0 | 0 | 0 | m_bit
buscar | 1 | 2 | 3 | 0 | m_buscar
caja | 4 | 19 | 8 | 0 | m_bancos
cartera | 3 | 10 | 15 | 0 | m_cli, m_prov
cierre | 8 | 33 | 38 | 0 | m_cie
cuenta | 4 | 16 | 1 | 0 | m_ctas
cuentas | 7 | 28 | 2 | 0 | m_ctas
dolares | 5 | 21 | 21 | 0 | m_bancos
dueno | 1 | 2 | 2 | 0 | —
envios | 2 | 8 | 21 | 0 | m_env
envios_diot | 4 | 18 | 19 | 0 | m_env
estado_cuenta | 2 | 6 | 19 | 0 | m_cli, m_prov
estados | 2 | 6 | 29 | 0 | m_est
expediente | 5 | 24 | 24 | 0 | m_cie
factura | 1 | 3 | 10 | 0 | m_fac
facturas | 3 | 12 | 15 | 0 | m_fac
fiscal | 2 | 9 | 22 | 0 | m_fis
fiscal_isr | 0 | 0 | 15 | 0 | m_fis
fiscal_iva | 0 | 0 | 13 | 0 | m_fis
fiscal_retenciones | 0 | 0 | 12 | 0 | m_fis
hallazgos | 6 | 11 | 9 | 0 | m_mad
inicio | 1 | 1 | 0 | 0 | m_inicio
madre | 1 | 1 | 18 | 0 | m_mad
mayor | 4 | 12 | 9 | 0 | m_aux
nomina | 3 | 11 | 15 | 0 | m_nom
originales | 2 | 4 | 0 | 0 | m_orig
paquete | 0 | 0 | 18 | 0 | m_cie
paralelo | 5 | 19 | 36 | 0 | m_par
paralelo_mes | 3 | 11 | 22 | 0 | m_par
poliza | 1 | 3 | 2 | 0 | m_pol
poliza_captura | 1 | 8 | 13 | 3 | m_pol
poliza_ficha | 2 | 8 | 5 | 0 | m_pol
polizas | 3 | 16 | 5 | 0 | m_pol
reglas | 6 | 14 | 9 | 0 | m_ban
reporte | 0 | 0 | 11 | 0 | m_rep
reporte_disenar | 2 | 21 | 8 | 0 | m_rep
reportes | 0 | 0 | 6 | 0 | m_rep
sucursales | 9 | 41 | 10 | 0 | m_suc
tercero | 5 | 18 | 0 | 0 | —
terceros | 2 | 10 | 2 | 0 | m_cli, m_prov
