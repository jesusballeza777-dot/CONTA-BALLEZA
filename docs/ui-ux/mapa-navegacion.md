# Mapa de navegación

Las rutas de la tabla llevan el prefijo /e/&lt;RFC&gt;/&lt;AAAA-MM&gt;/. Los enlaces conservan el bloque de selección original y el permiso de consulta. La autorización de cada operación permanece en el servidor.

Grupo | Destino | Bloque | Ruta relativa | Visibilidad
---|---|---|---|---
Inicio | Inicio | m_inicio | `./` | Internos
Operación diaria | Por validar | m_ban | `bandeja/` | Internos
Operación diaria | Facturas | m_fac | `facturas/` | Internos
Operación diaria | Originales | m_orig | `originales/` | Internos
Operación diaria | Pólizas | m_pol | `polizas/` | Internos
Operación diaria | Bancos | m_bancos | `bancos/` | Internos
Cartera y terceros | Clientes | m_cli | `terceros/?rol=cliente` | Internos
Cartera y terceros | Proveedores | m_prov | `terceros/?rol=proveedor` | Internos
Contabilidad | Cuentas | m_ctas | `cuentas/` | Internos
Contabilidad | Auxiliares | m_aux | `auxiliares/` | Internos
Contabilidad | Balanza | m_bal | `balanza/` | Internos
Contabilidad | Activos | m_act | `activos/` | Internos
Supervisión y cierre | Vista madre | m_mad | `madre/` | Internos
Supervisión y cierre | Estados | m_est | `estados/` | Internos
Supervisión y cierre | Reportes | m_rep | `reportes/` | Internos
Supervisión y cierre | Cierre | m_cie | `cierre/` | Internos
Fiscal | Fiscal | m_fis | `fiscal/` | Internos
Fiscal | SAT | m_env | `envios/` | Internos
Herramientas | Agentes | m_age | `agentes/` | Internos
Herramientas | Paralelo | m_par | `paralelo/` | Internos
Herramientas | Nómina | m_nom | `nomina/` | puede_nomina · contador y socio
Herramientas | Sucursales | m_suc | `sucursales/` | lleva_sucursales
Herramientas | Bitácora | m_bit | `bitacora/` | puede_bitacora · contador
Búsqueda | Buscar | m_buscar | `buscar/` | Internos

Empresas vuelve a / y Salir envía el mismo formulario POST. El buscador GET q pertenece al RFC de la ruta y conserva la tecla /. En Inicio, las rutas de trabajo por rol sólo enlazan consultas ya disponibles. Caja y Dólares siguen en Bancos, Cartera en Clientes y Proveedores, Hallazgos en Vista madre, Expediente en Cierre. El alta, accesos del dueño, respaldos y el control de IA conservan sus condiciones de portafolio.

Con sesión sin contexto se muestra el portafolio. El dueño entra al portal, con Mis empresas y Salir, sin módulos ni buscador interno. Sin sesión se presenta el acceso. El inventario JSON detalla también los destinos de segundo nivel y acciones.
