-- F15.4 · MA-21 · El vale que nace de la foto o el PDF de un ticket leído por AG-11 cita la lectura que una persona confirmó.
-- Una lectura da a lo más un vale.
ALTER TABLE vale_caja ADD COLUMN lectura_id bigint REFERENCES lectura_documento(id);
CREATE UNIQUE INDEX vale_caja_una_lectura ON vale_caja (lectura_id) WHERE lectura_id IS NOT NULL;
