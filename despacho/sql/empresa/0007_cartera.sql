-- F03A · Cartera: cuentas por cobrar y por pagar (M21, M22, M24, M25 · A18, A19, A45, A46 · B-22)
-- Saldo por documento a cualquier fecha, IVA proporcional por aplicación (DEC-41, RQ-41), notas de crédito,
-- anticipos de clientes (RQ-28) y comparación externa por UUID. El único que escribe `documento_cartera` y
-- `aplicacion` sigue siendo el servicio contable (regla 1): aquí sólo se amplía lo que ese servicio guarda.

-- ══════════════════════════════════════════════════════════════════ Parámetros con fuente y vigencia (regla 9)
-- Plazos y políticas que usa la cartera. Nunca viven en el código: se leen de aquí por fecha.
CREATE TABLE parametro (
    clave          text NOT NULL CHECK (clave ~ '^[a-z][a-z0-9_.]*$'),
    valor          text NOT NULL CHECK (btrim(valor) <> ''),
    fuente         text NOT NULL CHECK (btrim(fuente) <> ''),
    vigente_desde  date NOT NULL,
    vigente_hasta  date,
    definido_por   text NOT NULL,
    definido_en    timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (clave, vigente_desde),
    CHECK (vigente_hasta IS NULL OR vigente_hasta >= vigente_desde)
);
INSERT INTO parametro (clave, valor, fuente, vigente_desde, definido_por) VALUES
    ('cartera.dias_credito', '30', 'Política comercial por omisión del despacho: 30 días para documentos PPD. El contador la ajusta por empresa.',
     '2020-01-01', 'plantilla'),
    ('rep.dia_limite', '5', 'CFDI de pagos: a más tardar el día 5 del mes siguiente al cobro (RMF vigente; plazo por confirmar con el fiscalista).',
     '2020-01-01', 'plantilla');
CREATE TRIGGER parametro_sin_borrado BEFORE DELETE ON parametro FOR EACH ROW EXECUTE FUNCTION publicado_inmutable();
CREATE TRIGGER parametro_sin_vaciado BEFORE TRUNCATE ON parametro FOR EACH STATEMENT EXECUTE FUNCTION sin_vaciado();

-- ══════════════════════════════════════════════════════════════════ Anticipos de clientes: subcuenta por tercero (RQ-28)
ALTER TABLE tercero_rol DROP CONSTRAINT tercero_rol_rol_check;
ALTER TABLE tercero_rol ADD CONSTRAINT tercero_rol_rol_check CHECK (rol IN ('cliente', 'proveedor', 'socio', 'anticipo_cliente'));
ALTER TABLE control_tercero DROP CONSTRAINT control_tercero_rol_check;
ALTER TABLE control_tercero ADD CONSTRAINT control_tercero_rol_check CHECK (rol IN ('cliente', 'proveedor', 'socio', 'anticipo_cliente'));
-- Empresas que ya aplicaron la plantilla: su cuenta acumulativa de anticipos de clientes pasa a ser de control.
INSERT INTO control_tercero (rol, moneda, cuenta_padre, prefijo)
SELECT 'anticipo_cliente', 'MXN', c.codigo, 'Anticipo de clientes'
FROM cuenta c JOIN control_tercero k ON k.rol = 'cliente' AND k.moneda = 'MXN'
WHERE c.codigo = '206-01-000' AND NOT c.afectable
ON CONFLICT DO NOTHING;

-- ══════════════════════════════════════════════════════════════════ Documento de cartera: tres ejes (A45)
-- Financiero: insoluto (ya existe, ≥ 0). Comercial: vencimiento y disputa. Fiscal: IVA del documento y lo que
-- falta por trasladar o acreditar. Un anticipo de cliente (ANT_C) es un documento más: su saldo es lo que falta aplicar.
ALTER TABLE documento_cartera DROP CONSTRAINT documento_cartera_tipo_check;
ALTER TABLE documento_cartera ADD CONSTRAINT documento_cartera_tipo_check CHECK (tipo IN ('CXC', 'CXP', 'ANT_C'));
ALTER TABLE documento_cartera
    ADD COLUMN iva            numeric(18,2) NOT NULL DEFAULT 0 CHECK (iva >= 0),
    ADD COLUMN iva_pendiente  numeric(18,2) NOT NULL DEFAULT 0 CHECK (iva_pendiente >= 0),
    ADD COLUMN vence          date,
    ADD COLUMN metodo         text CHECK (metodo IN ('PUE', 'PPD'));
UPDATE documento_cartera d
SET iva = f.iva_trasladado,
    iva_pendiente = CASE WHEN d.insoluto = d.total THEN f.iva_trasladado ELSE round(f.iva_trasladado * d.insoluto / d.total, 2) END,
    metodo = CASE WHEN f.metodo_pago IN ('PUE', 'PPD') THEN f.metodo_pago END
FROM documento_fiscal f
WHERE f.uuid = d.uuid_cfdi AND f.rol = CASE d.tipo WHEN 'CXC' THEN 'emitido' ELSE 'recibido' END AND f.iva_trasladado <= d.total;
UPDATE documento_cartera d
SET vence = CASE WHEN d.metodo = 'PUE' THEN d.fecha
                 ELSE d.fecha + (SELECT valor::integer FROM parametro WHERE clave = 'cartera.dias_credito' ORDER BY vigente_desde DESC LIMIT 1) END;
ALTER TABLE documento_cartera
    ADD CONSTRAINT documento_cartera_iva CHECK (iva <= total AND iva_pendiente <= iva),                -- RQ-41
    ADD CONSTRAINT documento_cartera_liquidado CHECK (insoluto > 0 OR iva_pendiente = 0);              -- DEC-41: saldo cero ⇒ sin IVA pendiente
CREATE INDEX documento_cartera_tercero ON documento_cartera (tercero_id, tipo, fecha);

-- ══════════════════════════════════════════════════════════════════ Aplicaciones: clase, IVA y reversión
-- cobro | pago (con banco y layout) · nota (nota de crédito, art. 7 LIVA) · anticipo (egreso de aplicación, RQ-28)
-- cancelacion (la contrapartida de la provisión deja el documento en cero) · reversion (la contrapartida de una
-- aplicación devuelve el saldo: importe negativo, con la fecha de la contrapartida, para el saldo a fecha RQ-32).
ALTER TABLE aplicacion DROP CONSTRAINT aplicacion_importe_check;
ALTER TABLE aplicacion DROP CONSTRAINT aplicacion_iva_trasladado_check;
ALTER TABLE aplicacion
    ADD COLUMN clase        text NOT NULL DEFAULT 'cobro'
                            CHECK (clase IN ('cobro', 'pago', 'nota', 'anticipo', 'cancelacion', 'reversion')),
    ADD COLUMN revierte_a   bigint REFERENCES aplicacion(id),
    ADD COLUMN uuid_cfdi    uuid,                                   -- el CFDI de egreso que sustenta una nota o un anticipo aplicado
    ADD CONSTRAINT aplicacion_importe_check CHECK (importe <> 0 AND (importe > 0) = (clase <> 'reversion')),
    ADD CONSTRAINT aplicacion_iva_check CHECK (iva_trasladado = 0 OR sign(iva_trasladado) = sign(importe)),
    ADD CONSTRAINT aplicacion_reversion_check CHECK ((clase = 'reversion') = (revierte_a IS NOT NULL));
CREATE UNIQUE INDEX aplicacion_revertida_una_vez ON aplicacion (revierte_a) WHERE revierte_a IS NOT NULL;
ALTER TABLE aplicacion DISABLE TRIGGER aplicacion_inmutable;
UPDATE aplicacion a SET clase = 'pago' FROM documento_cartera d WHERE d.id = a.documento_id AND d.tipo = 'CXP';
ALTER TABLE aplicacion ENABLE TRIGGER aplicacion_inmutable;
CREATE INDEX aplicacion_efecto ON aplicacion (documento_id, fecha_efecto);

-- ══════════════════════════════════════════════════════════════════ Eje comercial: disputa
-- Una marca con motivo y autor; no toca el saldo ni el diario. Se retira una sola vez, con motivo.
CREATE TABLE cartera_marca (
    id             bigserial PRIMARY KEY,
    documento_id   bigint NOT NULL REFERENCES documento_cartera(id),
    marca          text NOT NULL DEFAULT 'disputa' CHECK (marca IN ('disputa')),
    motivo         text NOT NULL CHECK (btrim(motivo) <> ''),
    puesta_por     text NOT NULL,
    puesta_en      timestamptz NOT NULL DEFAULT clock_timestamp(),
    retirada_por   text,
    retirada_en    timestamptz,
    retiro_motivo  text,
    CHECK ((retirada_por IS NULL) = (retirada_en IS NULL)),
    CHECK (retirada_por IS NULL OR btrim(coalesce(retiro_motivo, '')) <> '')
);
CREATE UNIQUE INDEX cartera_marca_abierta ON cartera_marca (documento_id, marca) WHERE retirada_en IS NULL;
CREATE FUNCTION cartera_marca_control() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'Una marca de cartera no se borra: se retira con motivo' USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF OLD.retirada_en IS NOT NULL THEN
        RAISE EXCEPTION 'La marca ya fue retirada: no se edita' USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF (NEW.documento_id, NEW.marca, NEW.motivo, NEW.puesta_por, NEW.puesta_en)
       IS DISTINCT FROM (OLD.documento_id, OLD.marca, OLD.motivo, OLD.puesta_por, OLD.puesta_en) OR NEW.retirada_en IS NULL THEN
        RAISE EXCEPTION 'Una marca de cartera sólo admite su retiro' USING ERRCODE = 'insufficient_privilege';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER cartera_marca_ctl BEFORE UPDATE OR DELETE ON cartera_marca FOR EACH ROW EXECUTE FUNCTION cartera_marca_control();
CREATE TRIGGER cartera_marca_sin_vaciado BEFORE TRUNCATE ON cartera_marca FOR EACH STATEMENT EXECUTE FUNCTION sin_vaciado();

-- ══════════════════════════════════════════════════════════════════ F03A.5 · Comparación externa por UUID
-- La relación del cliente o de su agente de cobranza se guarda como original (con huella) y su resultado no se edita.
CREATE TABLE comparacion_externa (
    id             bigserial PRIMARY KEY,
    tipo           text NOT NULL CHECK (tipo IN ('CXC', 'CXP')),
    tercero_id     bigint REFERENCES tercero(id),                  -- NULL = toda la cartera del tipo
    corte          date NOT NULL,
    fuente_id      bigint NOT NULL REFERENCES fuente_archivo(id),
    renglones      integer NOT NULL CHECK (renglones >= 0),
    coinciden      integer NOT NULL CHECK (coinciden >= 0),
    diferentes     integer NOT NULL CHECK (diferentes >= 0),
    solo_despacho  integer NOT NULL CHECK (solo_despacho >= 0),
    solo_externo   integer NOT NULL CHECK (solo_externo >= 0),
    saldo_despacho numeric(18,2) NOT NULL,
    saldo_externo  numeric(18,2) NOT NULL,
    detalle        jsonb NOT NULL,
    hecha_por      text NOT NULL,
    hecha_en       timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE TRIGGER comparacion_externa_inmutable BEFORE UPDATE OR DELETE ON comparacion_externa
    FOR EACH ROW EXECUTE FUNCTION publicado_inmutable();
CREATE TRIGGER comparacion_externa_sin_vaciado BEFORE TRUNCATE ON comparacion_externa FOR EACH STATEMENT EXECUTE FUNCTION sin_vaciado();
