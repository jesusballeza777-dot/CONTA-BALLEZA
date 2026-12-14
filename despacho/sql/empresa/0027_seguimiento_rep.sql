-- F14.5 · MA-20 · Seguimiento de REP pendientes por tercero. Lo calcula una tarea desde el papel de IVA (sin cambiarlo);
-- el cierre lo marca el REP recibido o la decisión del fiscalista, nunca una tarea. Nada de esto es el diario.

CREATE TABLE seguimiento_rep (
    id             bigserial PRIMARY KEY,
    tercero_id     bigint NOT NULL REFERENCES tercero(id),
    tipo           char(3) NOT NULL CHECK (tipo IN ('CXC', 'CXP')),
    periodo        char(7) NOT NULL CHECK (periodo ~ '^[0-9]{4}-(0[1-9]|1[0-2])$'),
    documentos     jsonb NOT NULL DEFAULT '[]'::jsonb,       -- [{doc_id, folio, clase, iva, aplicado, en_rep}] tal como los ve el papel
    iva_detenido   numeric(18,2) NOT NULL DEFAULT 0 CHECK (iva_detenido >= 0),
    estado         text NOT NULL DEFAULT 'abierto'
                   CHECK (estado IN ('abierto', 'solicitado', 'recibido', 'en_disputa', 'cerrado')),
    borrador_id    bigint REFERENCES borrador_mensaje(id),
    abierto_en     timestamptz NOT NULL DEFAULT clock_timestamp(),
    actualizado_en timestamptz NOT NULL DEFAULT clock_timestamp(),
    cerrado_por    text,
    cerrado_en     timestamptz,
    motivo_cierre  text NOT NULL DEFAULT '',
    UNIQUE (tercero_id, tipo, periodo),
    CHECK (estado <> 'cerrado' OR (cerrado_por IS NOT NULL AND cerrado_en IS NOT NULL AND btrim(motivo_cierre) <> ''))
);
CREATE INDEX seguimiento_rep_estado ON seguimiento_rep (estado, periodo);

CREATE FUNCTION seguimiento_rep_control() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'Un seguimiento de REP no se borra: se cierra con motivo' USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF OLD.estado = 'cerrado' THEN
        RAISE EXCEPTION 'El seguimiento % ya está cerrado: no cambia', OLD.id USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF (NEW.tercero_id, NEW.tipo, NEW.periodo, NEW.abierto_en) IS DISTINCT FROM (OLD.tercero_id, OLD.tipo, OLD.periodo, OLD.abierto_en) THEN
        RAISE EXCEPTION 'El seguimiento % no cambia de tercero ni de periodo', OLD.id USING ERRCODE = 'insufficient_privilege';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER seguimiento_rep_control BEFORE UPDATE OR DELETE ON seguimiento_rep FOR EACH ROW EXECUTE FUNCTION seguimiento_rep_control();
CREATE TRIGGER seguimiento_rep_sin_vaciado BEFORE TRUNCATE ON seguimiento_rep FOR EACH STATEMENT EXECUTE FUNCTION sin_vaciado();
