-- F15.3 · MA-07 · CFDI de comisiones del banco y vales con RFC o UUID.
-- Un CFDI recibido que ampara gastos ya registrados por otra vía (las comisiones que vienen del estado de cuenta; el gasto
-- de un vale de caja chica) se LIGA a ellos: no se provisiona otra vez y el papel de IVA lo reconoce como comprobante.
-- La liga no es el diario: no cambia ninguna póliza. Se deshace con motivo (y entonces el CFDI vuelve a su propuesta).

ALTER TABLE cuenta_bancaria ADD COLUMN rfc_cfdi text CHECK (rfc_cfdi IS NULL OR rfc_cfdi ~ '^[A-ZÑ&]{3,4}[0-9]{6}[A-Z0-9]{3}$');
ALTER TABLE vale_caja ADD COLUMN uuid_cfdi uuid;
ALTER TABLE vale_caja ADD COLUMN rfc_emisor text NOT NULL DEFAULT '';

CREATE TABLE comprobante_ligado (
    id                   bigserial PRIMARY KEY,
    documento_fiscal_id  bigint NOT NULL REFERENCES documento_fiscal(id),
    origen               text NOT NULL CHECK (origen IN ('comision', 'vale')),
    mov_id               text,                                 -- comisión: el movimiento del banco que el CFDI ampara
    vale_id              bigint REFERENCES vale_caja(id),      -- vale: el vale que el CFDI ampara
    periodo              char(7) NOT NULL CHECK (periodo ~ '^[0-9]{4}-(0[1-9]|1[0-2])$'),
    importe              numeric(18,2) NOT NULL CHECK (importe > 0),
    iva                  numeric(18,2) NOT NULL CHECK (iva >= 0),
    criterio             text NOT NULL,                        -- con qué se ligó: «UUID», «RFC + importe + fecha», «RFC del banco + mes + IVA»
    estado               text NOT NULL DEFAULT 'vigente' CHECK (estado IN ('vigente', 'deshecha')),
    ligado_por           text NOT NULL,
    ligado_en            timestamptz NOT NULL DEFAULT clock_timestamp(),
    deshecha_por         text,
    deshecha_en          timestamptz,
    motivo               text NOT NULL DEFAULT '',
    CHECK ((origen = 'comision') = (mov_id IS NOT NULL)),
    CHECK ((origen = 'vale') = (vale_id IS NOT NULL)),
    CHECK (estado = 'vigente' OR (deshecha_por IS NOT NULL AND deshecha_en IS NOT NULL AND length(btrim(motivo)) >= 10))
);
CREATE UNIQUE INDEX comprobante_ligado_mov ON comprobante_ligado (mov_id) WHERE estado = 'vigente' AND mov_id IS NOT NULL;
CREATE UNIQUE INDEX comprobante_ligado_vale ON comprobante_ligado (vale_id) WHERE estado = 'vigente' AND vale_id IS NOT NULL;
CREATE INDEX comprobante_ligado_documento ON comprobante_ligado (documento_fiscal_id) WHERE estado = 'vigente';

CREATE FUNCTION comprobante_ligado_control() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'Una liga de comprobante no se borra: se deshace con motivo' USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF OLD.estado <> 'vigente' OR NEW.estado <> 'deshecha'
       OR (to_jsonb(NEW) - 'estado' - 'deshecha_por' - 'deshecha_en' - 'motivo') IS DISTINCT FROM
          (to_jsonb(OLD) - 'estado' - 'deshecha_por' - 'deshecha_en' - 'motivo') THEN
        RAISE EXCEPTION 'La liga % sólo se deshace, una vez', OLD.id USING ERRCODE = 'insufficient_privilege';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER comprobante_ligado_control BEFORE UPDATE OR DELETE ON comprobante_ligado FOR EACH ROW EXECUTE FUNCTION comprobante_ligado_control();
CREATE TRIGGER comprobante_ligado_sin_vaciado BEFORE TRUNCATE ON comprobante_ligado FOR EACH STATEMENT EXECUTE FUNCTION sin_vaciado();
