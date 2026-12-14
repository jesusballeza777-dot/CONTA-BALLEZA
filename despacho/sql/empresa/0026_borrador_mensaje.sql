-- F13.7 · Borradores de comunicación (N-05). La máquina redacta; la persona edita y envía. Ninguna tarea ni agente envía.
-- Las cifras del cuerpo se verifican contra «cifras» antes de guardar; al enviarse queda la huella del cuerpo final.

CREATE TABLE borrador_mensaje (
    id               bigserial PRIMARY KEY,
    clave            text NOT NULL CHECK (btrim(clave) <> ''),     -- de qué es (tipo + referencia): repetir no duplica
    tipo             text NOT NULL CHECK (tipo IN ('diferencias_cartera', 'rep_pendiente', 'aclaracion', 'seguimiento', 'nota')),
    periodo          char(7) CHECK (periodo IS NULL OR periodo ~ '^[0-9]{4}-(0[1-9]|1[0-2])$'),
    destinatario     text NOT NULL DEFAULT '',
    asunto           text NOT NULL CHECK (btrim(asunto) <> ''),
    cuerpo           text NOT NULL CHECK (btrim(cuerpo) <> ''),
    cifras           jsonb NOT NULL DEFAULT '[]'::jsonb,
    citas            jsonb NOT NULL DEFAULT '[]'::jsonb,
    origen           text NOT NULL CHECK (origen IN ('AG-10', 'sistema')),
    propuesta_ia_id  bigint REFERENCES propuesta_ia(id),
    estado           text NOT NULL DEFAULT 'borrador' CHECK (estado IN ('borrador', 'editado', 'enviado', 'descartado')),
    editado_por      text,
    editado_en       timestamptz,
    enviado_por      text,
    enviado_en       timestamptz,
    medio            text CHECK (medio IS NULL OR medio IN ('copiado', 'mailto', 'smtp')),
    huella_final     char(64),
    motivo           text NOT NULL DEFAULT '',
    creado_por       text NOT NULL CHECK (btrim(creado_por) <> ''),
    creado_en        timestamptz NOT NULL DEFAULT clock_timestamp(),
    CHECK (estado <> 'enviado' OR (enviado_por IS NOT NULL AND enviado_en IS NOT NULL AND medio IS NOT NULL AND huella_final IS NOT NULL)),
    CHECK (estado <> 'descartado' OR btrim(motivo) <> ''),
    CHECK (origen <> 'AG-10' OR propuesta_ia_id IS NOT NULL)
);
CREATE UNIQUE INDEX borrador_clave_vivo ON borrador_mensaje (clave) WHERE estado IN ('borrador', 'editado');
CREATE INDEX borrador_periodo ON borrador_mensaje (periodo, id);

CREATE FUNCTION borrador_control() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'Un borrador no se borra: se descarta con motivo' USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF OLD.estado IN ('enviado', 'descartado') THEN
        RAISE EXCEPTION 'El mensaje % ya está %: no cambia', OLD.id, OLD.estado USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF (NEW.clave, NEW.tipo, NEW.periodo, NEW.origen, NEW.propuesta_ia_id, NEW.creado_por, NEW.creado_en, NEW.cifras, NEW.citas)
       IS DISTINCT FROM (OLD.clave, OLD.tipo, OLD.periodo, OLD.origen, OLD.propuesta_ia_id, OLD.creado_por, OLD.creado_en, OLD.cifras, OLD.citas) THEN
        RAISE EXCEPTION 'El borrador % sólo cambia de texto o de estado', OLD.id USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF NEW.estado = 'enviado' AND NEW.huella_final IS DISTINCT FROM encode(sha256(convert_to(NEW.asunto || E'\n' || NEW.cuerpo, 'UTF8')), 'hex') THEN
        RAISE EXCEPTION 'La huella del mensaje enviado no es la de su cuerpo final' USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER borrador_control BEFORE UPDATE OR DELETE ON borrador_mensaje FOR EACH ROW EXECUTE FUNCTION borrador_control();
CREATE TRIGGER borrador_sin_vaciado BEFORE TRUNCATE ON borrador_mensaje FOR EACH STATEMENT EXECUTE FUNCTION sin_vaciado();
