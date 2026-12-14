"""F01.1 · Plantilla del catálogo 3-2-3 (M02): el catálogo base del laboratorio (biblia §6.7).

Cada renglón: código, nombre, tipo, naturaleza, afectable, clase de flujo, agrupador del SAT y rubro.
El rubro se da una vez por cuenta de mayor (nivel 1) o por subcuenta cuando difiere; las demás lo heredan.

Dos avisos que el contador debe leer antes de usarla con un cliente real:
  · Los agrupadores son una PROPUESTA; se cotejan contra el Anexo 24 vigente antes de F10 (M02).
  · El mapa «B3_2028» (nueva NIF B-3) es preliminar: lo valida el contador (DEC-36).
"""

# ── Rubros: (clave, presentación, estado financiero, nombre, orden) ─────────────────────────────────────
_SITUACION = [
    ("EFECTIVO", "Efectivo y equivalentes de efectivo"),
    ("CLIENTES", "Cuentas por cobrar a clientes"),
    ("OTRAS_CUENTAS_POR_COBRAR", "Otras cuentas por cobrar"),      # F06A · p. ej. la venta de un activo fijo por cobrar
    ("IMPUESTOS_POR_RECUPERAR", "Impuestos por recuperar"),
    ("INVENTARIOS", "Inventarios"),
    ("PAGOS_ANTICIPADOS", "Pagos anticipados"),
    ("PROPIEDADES_Y_EQUIPO", "Propiedades, planta y equipo (neto)"),
    ("PROVEEDORES", "Proveedores"),
    ("OTRAS_CUENTAS_POR_PAGAR", "Otras cuentas por pagar"),
    ("PRESTAMOS", "Préstamos"),
    ("ANTICIPOS_DE_CLIENTES", "Anticipos de clientes"),
    ("IMPUESTOS_POR_PAGAR", "Impuestos por pagar"),
    ("CAPITAL_SOCIAL", "Capital social"),
    ("RESULTADOS_ACUMULADOS", "Utilidades acumuladas"),
]
_RESULTADOS_B3 = [
    ("INGRESOS", "Ventas netas"),
    ("COSTO_DE_VENTAS", "Costo de ventas"),
    ("GASTOS_GENERALES", "Gastos generales"),
    ("RESULTADO_FINANCIERO", "Resultado integral de financiamiento"),
]
_RESULTADOS_2028 = [
    ("INGRESOS", "Operación · Ingresos"),
    ("COSTO_DE_VENTAS", "Operación · Costo de ventas"),
    ("GASTOS_GENERALES", "Operación · Gastos generales"),
    ("RESULTADO_FINANCIERO", "Fluctuación cambiaria (categoría por validar)"),
]

RUBROS = (
    [(c, "B3", "situacion", n, i) for i, (c, n) in enumerate(_SITUACION, 1)]
    + [(c, "B3", "resultados", n, 100 + i) for i, (c, n) in enumerate(_RESULTADOS_B3, 1)]
    + [("N_" + c, "B3_2028", "situacion", n, i) for i, (c, n) in enumerate(_SITUACION, 1)]
    + [("N_" + c, "B3_2028", "resultados", n, 100 + i) for i, (c, n) in enumerate(_RESULTADOS_2028, 1)]
)

D, A = "deudora", "acreedora"
EF, OP, INV, FIN = "efectivo", "operacion", "inversion", "financiamiento"

# ── Cuentas de mayor: (número, nombre, tipo, naturaleza, clase de flujo, rubro) ─────────────────────────
MAYORES = [
    ("101", "Caja", "activo", D, EF, "EFECTIVO"),
    ("102", "Bancos", "activo", D, EF, "EFECTIVO"),
    ("105", "Clientes", "activo", D, OP, "CLIENTES"),
    ("113", "IVA a favor", "activo", D, OP, "IMPUESTOS_POR_RECUPERAR"),
    ("115", "Inventarios", "activo", D, OP, "INVENTARIOS"),
    ("118", "IVA acreditable pagado", "activo", D, OP, "IMPUESTOS_POR_RECUPERAR"),
    ("119", "IVA pendiente de pago", "activo", D, OP, "IMPUESTOS_POR_RECUPERAR"),
    ("120", "Anticipo a proveedores", "activo", D, OP, "PAGOS_ANTICIPADOS"),
    ("156", "Equipo de cómputo", "activo", D, INV, "PROPIEDADES_Y_EQUIPO"),
    ("171", "Depreciación acumulada", "activo", A, OP, "PROPIEDADES_Y_EQUIPO"),
    ("173", "Pagos anticipados", "activo", D, OP, "PAGOS_ANTICIPADOS"),
    ("201", "Proveedores", "pasivo", A, OP, "PROVEEDORES"),
    ("205", "Acreedores diversos", "pasivo", A, OP, "OTRAS_CUENTAS_POR_PAGAR"),
    ("206", "Anticipos de clientes", "pasivo", A, OP, "ANTICIPOS_DE_CLIENTES"),
    ("208", "IVA trasladado cobrado", "pasivo", A, OP, "IMPUESTOS_POR_PAGAR"),
    ("209", "IVA trasladado no cobrado", "pasivo", A, OP, "IMPUESTOS_POR_PAGAR"),
    ("216", "Impuestos retenidos", "pasivo", A, OP, "IMPUESTOS_POR_PAGAR"),
    ("301", "Capital social", "capital", A, FIN, "CAPITAL_SOCIAL"),
    ("304", "Resultados de ejercicios anteriores", "capital", A, FIN, "RESULTADOS_ACUMULADOS"),
    ("401", "Ingresos", "resultados", A, OP, "INGRESOS"),
    ("402", "Devoluciones y descuentos sobre ventas", "resultados", D, OP, "INGRESOS"),
    ("501", "Costo de ventas", "resultados", D, OP, "COSTO_DE_VENTAS"),
    ("601", "Gastos generales", "resultados", D, OP, "GASTOS_GENERALES"),
    ("701", "Pérdida cambiaria", "resultados", D, OP, "RESULTADO_FINANCIERO"),
    ("702", "Utilidad cambiaria", "resultados", A, OP, "RESULTADO_FINANCIERO"),
]

# ── Subcuentas: (código, nombre, afectable, extras) · extras: agrupador, clase de flujo, moneda, rubro ──
SUBCUENTAS = [
    ("101-01-000", "Caja chica", True, {}),
    ("102-01-000", "Bancos MXN", False, {}),
    ("102-01-001", "Banco MXN 1", True, {}),
    ("102-01-002", "Banco MXN 2", True, {}),
    ("102-02-000", "Bancos USD", False, {"moneda": "USD"}),
    ("102-02-001", "Banco USD", True, {"moneda": "USD"}),
    ("105-01-000", "Clientes nacionales", False, {}),                       # control: subcuenta por tercero
    ("113-01-000", "IVA a favor", True, {}),
    ("115-01-000", "Inventario", True, {}),
    ("118-01-000", "IVA acreditable pagado", True, {}),
    ("119-01-000", "IVA pendiente de pago", True, {}),
    ("120-01-000", "Anticipo a proveedores", True, {}),
    ("156-01-000", "Equipo de cómputo", True, {}),
    ("171-07-000", "Dep. acumulada de equipo de cómputo", True, {"agrupador": "171.05"}),
    ("173-01-000", "Pagos anticipados", True, {}),
    ("201-01-000", "Proveedores nacionales", False, {}),                    # control: subcuenta por tercero
    ("205-02-000", "Préstamos de socios", False, {"agrupador": "205", "flujo": FIN, "rubro": "PRESTAMOS"}),
    ("205-06-000", "Tarjetas de crédito", False, {"agrupador": "205"}),
    ("205-99-000", "Depósitos por identificar", True, {"agrupador": "205"}),
    ("206-01-000", "Anticipos de clientes", False, {}),                     # control: subcuenta por tercero (F03A)
    ("208-01-000", "IVA trasladado cobrado", True, {}),
    ("209-01-000", "IVA trasladado no cobrado", True, {}),
    ("216-04-000", "ISR retenido por pagar", True, {}),
    ("216-10-000", "IVA retenido por pagar", True, {}),
    ("301-01-000", "Capital social", True, {}),
    ("304-01-000", "Resultados de ejercicios anteriores", True, {}),
    ("401-01-000", "Ventas 16 %", True, {}),
    ("401-04-000", "Ventas 0 %", True, {}),
    ("401-07-000", "Ventas exentas", True, {}),
    ("402-01-000", "Devoluciones y descuentos", True, {}),
    ("501-01-000", "Costo de ventas", True, {}),
    ("601-02-000", "Renta", True, {"agrupador": "601"}),
    ("601-03-000", "Mantenimiento", True, {"agrupador": "601"}),
    ("601-04-000", "Refacciones", True, {"agrupador": "601"}),
    ("601-05-000", "Materiales", True, {"agrupador": "601"}),
    ("601-06-000", "Combustibles", True, {"agrupador": "601"}),
    ("601-07-000", "Papelería", True, {"agrupador": "601"}),
    ("601-08-000", "Software y licencias", True, {"agrupador": "601"}),
    ("601-09-000", "Servicios", True, {"agrupador": "601"}),
    ("601-10-000", "Honorarios", True, {"agrupador": "601"}),
    ("601-11-000", "Fletes", True, {"agrupador": "601"}),
    ("601-13-000", "Depreciación", True, {"agrupador": "601"}),
    ("601-20-000", "Comisiones bancarias", True, {"agrupador": "601"}),
    ("601-99-000", "No deducibles", True, {"agrupador": "601"}),
    ("701-01-000", "Pérdida cambiaria", True, {}),
    ("702-01-000", "Utilidad cambiaria", True, {}),
]

# Cuenta acumulativa de la que cuelga la subcuenta de cada tercero: (rol, moneda, cuenta, prefijo del nombre).
CONTROL_TERCEROS = [
    ("cliente", "MXN", "105-01-000", "Clientes"),
    ("proveedor", "MXN", "201-01-000", "Proveedores"),
    ("socio", "MXN", "205-02-000", "Préstamo de socio"),
    ("anticipo_cliente", "MXN", "206-01-000", "Anticipo de clientes"),      # F03A · RQ-28: el anticipo es un documento con saldo
]

# ── Cuentas de función (F01V · M06): qué cuenta usa la preparación automática. Van a la tabla `cuenta_funcion`
#    con fuente y versión; el contador las redefine ahí, nunca en el código. La tasa es la del XML (TasaOCuota).
FUNCIONES = [
    ("venta.tasa.0.160000", "401-01-000"),
    ("venta.tasa.0.000000", "401-04-000"),
    ("venta.exento", "401-07-000"),
    ("iva.trasladado.no_cobrado", "209-01-000"),
    # F03 · compras y gastos (biblia §5.5): IVA pendiente de pago hasta ligar el banco (DEC-38) y retenciones del CFDI.
    ("iva.acreditable.pendiente", "119-01-000"),
    ("isr.retenido", "216-04-000"),
    ("iva.retenido", "216-10-000"),
    # F03A · cartera: nota de crédito (art. 7 LIVA), IVA al cobro y anticipos (biblia §8.6 y §9.4).
    ("venta.devolucion", "402-01-000"),
    ("iva.trasladado.cobrado", "208-01-000"),
    ("iva.acreditable.pagado", "118-01-000"),
    ("anticipo.banco", "102-01-001"),
    # F04 · bancos y caja (biblia §8): comisión, lo no deducible (DEC-34), combustible y el depósito por identificar.
    ("gasto.comision_bancaria", "601-20-000"),
    ("gasto.no_deducible", "601-99-000"),
    ("gasto.combustible", "601-06-000"),
    ("deposito.por_identificar", "205-99-000"),
]

# ── F15.9 · MA-13 · Criterios del despacho para SUGERIR el tipo de operación de la DIOT de un proveedor, por la naturaleza de
#    la cuenta a la que va la mayor parte de lo que se le compra (cuentas de esta plantilla). Sólo sugieren: el tipo lo guarda
#    el contador o el fiscalista, una vez por tercero. Una cuenta que no está aquí se sugiere por ClaveProdServ y uso del CFDI.
FUENTE_CRITERIOS_DIOT = "Criterios del despacho v1 para la DIOT (plantilla sintética; los confirma el fiscalista por tercero)"
CRITERIOS_DIOT = {
    "115-01-000": "02",    # inventario: enajenación de bienes
    "601-04-000": "02",    # refacciones
    "601-05-000": "02",    # materiales
    "601-06-000": "02",    # combustibles
    "601-07-000": "02",    # papelería
    "601-10-000": "03",    # honorarios: servicios profesionales
    "601-02-000": "06",    # renta: uso o goce temporal de bienes
}
# Prefijos de ClaveProdServ para cuentas fuera de la plantilla (8013: arrendamiento de inmuebles). Los segmentos 10 a 69 del
# catálogo c_ClaveProdServ son bienes; del 70 en adelante, servicios.
CLAVES_DIOT = (("8013", "06"),)
SEGMENTO_SERVICIOS = 70

# ── Criterios del despacho (F03 · M20): a qué cuenta suele ir un concepto según su ClaveProdServ o el uso del CFDI.
#    Son la PROPUESTA del despacho: el contador los carga, los aprueba para cada empresa y los cambia en la tabla
#    `regla_clasificacion`, nunca aquí. Las claves son ejemplos sintéticos: se cotejan contra el catálogo
#    c_ClaveProdServ vigente del SAT antes de usarlas con un cliente real.
#    (alcance, ClaveProdServ o prefijo, uso del CFDI, cuenta) · «clave» = N3 (8 dígitos) · «criterio» = N4 (prefijo y/o uso)
FUENTE_CRITERIOS = "Criterios del despacho v1 (plantilla sintética; por cotejar contra c_ClaveProdServ)"
CRITERIOS = [
    ("clave", "25174800", "", "115-01-000"),        # refacciones para venta → inventario
    ("clave", "25172100", "", "601-04-000"),        # refacciones de uso propio
    ("clave", "80131500", "", "601-02-000"),        # arrendamiento de inmuebles
    ("clave", "72102900", "", "601-03-000"),        # mantenimiento de instalaciones
    ("clave", "31162800", "", "601-05-000"),        # ferretería y materiales
    ("clave", "15101514", "", "601-06-000"),        # gasolina
    ("clave", "44121600", "", "601-07-000"),        # artículos de oficina
    ("clave", "43231500", "", "601-08-000"),        # software
    ("clave", "84111500", "", "601-10-000"),        # servicios contables y profesionales
    ("clave", "78101800", "", "601-11-000"),        # transporte de carga
    ("clave", "84121500", "", "601-20-000"),        # servicios bancarios
    ("criterio", "4412", "", "601-07-000"),         # familia de suministros de oficina
    ("criterio", "1510", "", "601-06-000"),         # familia de combustibles
    ("criterio", "7810", "", "601-11-000"),         # familia de transporte de carga
    ("criterio", "4323", "", "601-08-000"),         # familia de software
    ("criterio", "4321", "I04", "156-01-000"),      # equipo de cómputo adquirido como inversión
    ("criterio", "80", "", "601-09-000"),           # servicios de gestión y profesionales en general
]

PLANTILLAS = {"base": "Base de servicios y comercio (catálogo del laboratorio, biblia §6.7)"}


def cuentas_de_plantilla(nombre="base"):
    """Devuelve la plantilla como lista de dicts lista para insertar, ya con herencia aplicada y en orden de alta."""
    if nombre not in PLANTILLAS:
        raise KeyError(nombre)
    filas, mayores = [], {}
    for num, nom, tipo, nat, flujo, rubro in MAYORES:
        mayores[num] = dict(tipo=tipo, naturaleza=nat, flujo=flujo, rubro=rubro)
        filas.append(dict(codigo=f"{num}-00-000", nombre=nom, nivel=1, padre=None, tipo=tipo, naturaleza=nat, afectable=False,
                          agrupador_sat=num, clase_flujo=flujo, moneda="MXN", rubro=rubro))
    for codigo, nom, afectable, x in sorted(SUBCUENTAS):
        m = mayores[codigo[:3]]
        nivel = 2 if codigo.endswith("-000") else 3
        padre = f"{codigo[:3]}-00-000" if nivel == 2 else f"{codigo[:6]}-000"
        filas.append(dict(codigo=codigo, nombre=nom, nivel=nivel, padre=padre, tipo=m["tipo"], naturaleza=m["naturaleza"],
                          afectable=afectable, agrupador_sat=x.get("agrupador", f"{codigo[:3]}.{codigo[4:6]}"),
                          clase_flujo=x.get("flujo", m["flujo"]), moneda=x.get("moneda", "MXN"), rubro=x.get("rubro")))
    return filas
