-- F15.11 · MA-23 · Borradores de seguimiento del cierre.
-- La lista de cierre propone el texto con que el contador documenta cada seguimiento (borrador «seguimiento», con sus
-- cifras). AG-08 también los redacta, con el mismo verificador de cifras. No se envían a nadie: el contador los APRUEBA al
-- documentar el seguimiento; queda quién, cuándo y la huella del texto final. Aprobado, como enviado, ya no cambia.
ALTER TABLE borrador_mensaje DROP CONSTRAINT borrador_mensaje_origen_check;
ALTER TABLE borrador_mensaje ADD CONSTRAINT borrador_mensaje_origen_check CHECK (origen IN ('AG-10', 'AG-08', 'sistema'));
ALTER TABLE borrador_mensaje DROP CONSTRAINT borrador_mensaje_check2;
ALTER TABLE borrador_mensaje ADD CONSTRAINT borrador_mensaje_origen_ia CHECK (origen = 'sistema' OR propuesta_ia_id IS NOT NULL);
ALTER TABLE borrador_mensaje DROP CONSTRAINT borrador_mensaje_estado_check;
ALTER TABLE borrador_mensaje ADD CONSTRAINT borrador_mensaje_estado_check
    CHECK (estado IN ('borrador', 'editado', 'enviado', 'aprobado', 'descartado'));
ALTER TABLE borrador_mensaje ADD COLUMN aprobado_por text, ADD COLUMN aprobado_en timestamptz;
ALTER TABLE borrador_mensaje ADD CONSTRAINT borrador_mensaje_aprobado
    CHECK (estado <> 'aprobado' OR (tipo IN ('seguimiento', 'nota') AND btrim(aprobado_por) <> '' AND aprobado_en IS NOT NULL
                                    AND huella_final IS NOT NULL));

CREATE OR REPLACE FUNCTION borrador_control() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'Un borrador no se borra: se descarta con motivo' USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF OLD.estado IN ('enviado', 'aprobado', 'descartado') THEN
        RAISE EXCEPTION 'El mensaje % ya está %: no cambia', OLD.id, OLD.estado USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF (NEW.clave, NEW.tipo, NEW.periodo, NEW.origen, NEW.propuesta_ia_id, NEW.creado_por, NEW.creado_en, NEW.cifras, NEW.citas)
       IS DISTINCT FROM (OLD.clave, OLD.tipo, OLD.periodo, OLD.origen, OLD.propuesta_ia_id, OLD.creado_por, OLD.creado_en, OLD.cifras, OLD.citas) THEN
        RAISE EXCEPTION 'El borrador % sólo cambia de texto o de estado', OLD.id USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF NEW.estado IN ('enviado', 'aprobado')
       AND NEW.huella_final IS DISTINCT FROM encode(sha256(convert_to(NEW.asunto || E'\n' || NEW.cuerpo, 'UTF8')), 'hex') THEN
        RAISE EXCEPTION 'La huella del mensaje % no es la de su cuerpo final', NEW.estado USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END $$;
