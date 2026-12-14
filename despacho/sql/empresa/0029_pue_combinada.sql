-- F15.1 · MA-03 · Propuesta combinada PUE (DEC-38: «si es el mismo día, propuesta combinada» · VALIDA CONTADOR).
-- El renglón del layout puede ligar un movimiento al CFDI PUE del mismo día que aún no tiene provisión: lo nombra por su
-- UUID, porque su documento de cartera todavía no existe. La póliza combinada lo da de alta y lo liquida en la misma
-- transacción (contabilizar(), C10 · C11). El renglón sigue inmutable una vez confirmado (V-46).

ALTER TABLE layout_aplicacion ADD COLUMN uuid_cfdi uuid;
ALTER TABLE layout_aplicacion DROP CONSTRAINT layout_aplicacion_destino;
ALTER TABLE layout_aplicacion ADD CONSTRAINT layout_aplicacion_destino CHECK (num_nonnulls(documento_id, cuenta, uuid_cfdi) = 1);
CREATE INDEX layout_aplicacion_uuid ON layout_aplicacion (uuid_cfdi) WHERE uuid_cfdi IS NOT NULL;
