# Decisiones de automatización

Una sección por decisión. Mientras una decisión diga «pendiente», el sistema la trata como parámetro «pendiente» que
bloquea con su código (prompt maestro): nada se inventa. Cuando se tome, se anota aquí **y** se captura en el parámetro o
la capacidad que la aplica, con su fuente y vigencia; el sistema lee el parámetro, no este archivo.

Formato de cada sección: **Quién decide** · **Opciones** · **Decisión** · **Fecha** · **Dónde se aplica** · **Qué destraba**.

---

## D-01 · Modelo por agente
- **Quién decide:** Socio
- **Opciones:** `IA_MODELO` para todos · un modelo por agente en `DESPACHO_IA_MODELO_POR_AGENTE`
- **Decisión:** pendiente
- **Fecha:** —
- **Dónde se aplica:** ajuste del despacho `DESPACHO_IA_MODELO_POR_AGENTE` (sin él, `IA_MODELO`)
- **Qué destraba:** F13 · costo por caso de AG-11 y AG-12

## D-02 · Presupuesto mensual de IA
- **Quién decide:** Socio
- **Opciones:** un tope en dólares (USD) por empresa y mes · sin IA de pago
- **Decisión:** pendiente
- **Fecha:** —
- **Dónde se aplica:** parámetro `ia.presupuesto_mensual` (sin él, el modelo de pago no se llama: IA-PRESUPUESTO)
- **Qué destraba:** F13 · proveedor real

## D-03 · Precios por modelo
- **Quién decide:** Socio
- **Opciones:** los de la lista vigente del proveedor, con su fuente
- **Decisión:** pendiente
- **Fecha:** —
- **Dónde se aplica:** parámetros `ia.precio.<modelo>.entrada|salida|cache` (sin ellos: IA-PRECIO)
- **Qué destraba:** F13 · costo estimado visible

## D-04 · Evidencia mínima de la confirmación del cliente (pregunta 9)
- **Quién decide:** Contador
- **Opciones:** columna «confirma» con nombre y fecha · correo del remitente autorizado · confirmación en el portal (F16.3)
- **Decisión:** pendiente
- **Fecha:** —
- **Dónde se aplica:** parámetro `layout.evidencia_confirmacion` (pendiente → LAY-EVIDENCIA)
- **Qué destraba:** F14 · MA-02 (layout con candidatos) y F16 · MA-12

## D-05 · Porcentaje y criterio del muestreo (V-18)
- **Quién decide:** Contador
- **Opciones:** 5 % al azar (la ficha) · por exposición · mixto
- **Decisión:** pendiente
- **Fecha:** —
- **Dónde se aplica:** parámetros `muestreo.porcentaje` y `muestreo.criterio`
- **Qué destraba:** F14 · MA-05

## D-06 · Diseño de la ficha ágil
- **Quién decide:** Contador
- **Opciones:** ficha corta con señales y «ver todo» · ficha completa
- **Decisión:** pendiente
- **Fecha:** —
- **Dónde se aplica:** parámetro `ficha.agil` (sin él, la ficha completa)
- **Qué destraba:** F14 · MA-04

## D-07 · Tolerancia de redondeo por documento (decisión 10)
- **Quién decide:** Contador
- **Opciones:** 0.00 · 0.01 · 0.05 · 1.00 por documento
- **Decisión:** pendiente
- **Fecha:** —
- **Dónde se aplica:** parámetro `redondeo.tolerancia` (pendiente → la diferencia se rotula «importe distinto (tolerancia pendiente)»)
- **Qué destraba:** F14 · MA-02 y F15

## D-08 · IVA de comisiones sin CFDI del banco
- **Quién decide:** Fiscalista
- **Opciones:** en espera hasta el CFDI · acreditable provisional · no acreditable
- **Decisión:** pendiente
- **Fecha:** —
- **Dónde se aplica:** parámetro `comisiones.iva_sin_cfdi` (pendiente → COM-IVA)
- **Qué destraba:** F15 · MA-07

## D-09 · Juego de parámetros fiscales con una firma por empresa (MA-14)
- **Quién decide:** Fiscalista
- **Opciones:** una firma por juego · una por parámetro
- **Decisión:** pendiente
- **Fecha:** —
- **Dónde se aplica:** capacidad o parámetro que F16.4 defina
- **Qué destraba:** F16 · MA-14

## D-10 · Descarga del SAT con la e.firma bajo control del cliente (MA-10 paso 2)
- **Quién decide:** Socio, con evaluación de seguridad
- **Opciones:** agente local del cliente · servicio que contrata el cliente · seguir a mano
- **Decisión:** pendiente
- **Fecha:** —
- **Dónde se aplica:** capacidad `descarga_sat_agente`
- **Qué destraba:** F16.1

## D-11 · Conexión bancaria por agregador (MA-11 paso 2)
- **Quién decide:** Socio, con el banco del piloto definido
- **Opciones:** agregador de sólo lectura · estado por correo (F13) · a mano
- **Decisión:** pendiente
- **Fecha:** —
- **Dónde se aplica:** capacidad `banco_agregador`
- **Qué destraba:** F16.2

## D-12 · Portal del cliente (MA-12)
- **Quién decide:** Socio y contador
- **Opciones:** portal con rol `cliente` · correo y buzón
- **Decisión:** pendiente
- **Fecha:** —
- **Dónde se aplica:** capacidad `portal_cliente`
- **Qué destraba:** F16.3

## D-13 · Alta de terceros por lote (MA-18)
- **Quién decide:** Contador
- **Opciones:** importar el catálogo del cliente · alta uno por uno
- **Decisión:** pendiente
- **Fecha:** —
- **Dónde se aplica:** decisión registrada aquí
- **Qué destraba:** F16.5

## D-14 · Envío de correo desde el sistema
- **Quién decide:** Socio
- **Opciones:** sólo copiar y «abrir en el correo» · «Enviar» con el SMTP del despacho
- **Decisión:** pendiente
- **Fecha:** —
- **Dónde se aplica:** capacidad `correo_saliente`
- **Qué destraba:** F13 · botón «Enviar» de los borradores

## D-15 · Lectura del buzón de correo y de carpeta
- **Quién decide:** Socio
- **Opciones:** encender · seguir con carga manual
- **Decisión:** pendiente
- **Fecha:** —
- **Dónde se aplica:** capacidades `buzon_correo` y `buzon_carpeta`
- **Qué destraba:** F13 · canales automáticos del buzón
