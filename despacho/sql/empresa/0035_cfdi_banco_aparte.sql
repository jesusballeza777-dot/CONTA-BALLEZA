-- Auditoría F13–F16 · C2. Un CFDI recibido emitido con el RFC de un banco (cuenta_bancaria.rfc_cfdi) que no se ligó a sus
-- comisiones del mes se provisionaba como cualquier compra: si las comisiones ya estaban en libros por el estado de cuenta
-- (reglas bancarias), el gasto y su IVA acreditable quedaban dos veces. Ahora su provisión nace con `pendiente` (C12) hasta
-- que se liga o el contador decide, con su motivo, que se provisiona aparte (p. ej. un servicio del banco distinto de las
-- comisiones del estado de cuenta). Una decisión por CFDI; no se edita ni se borra.
CREATE TABLE cfdi_banco_aparte (
    id                   bigserial PRIMARY KEY,
    documento_fiscal_id  bigint NOT NULL UNIQUE REFERENCES documento_fiscal(id),
    motivo               text NOT NULL CHECK (length(btrim(motivo)) >= 10),
    decidido_por         text NOT NULL CHECK (btrim(decidido_por) <> ''),
    decidido_en          timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE TRIGGER cfdi_banco_aparte_inmutable BEFORE UPDATE OR DELETE ON cfdi_banco_aparte FOR EACH ROW EXECUTE FUNCTION publicado_inmutable();
CREATE TRIGGER cfdi_banco_aparte_sin_vaciado BEFORE TRUNCATE ON cfdi_banco_aparte FOR EACH STATEMENT EXECUTE FUNCTION sin_vaciado();
