-- F14.6 · MA-04 · MA-05 · Señales de IA sobre una propuesta antes de validarla y muestreo semanal del contador (V-18).
-- Una señal sólo ordena la cola y pide atención: nunca valida, nunca cambia la propuesta ni su huella, ni el cálculo de Wilson.
-- La muestra elige pólizas ya publicadas para que el contador las revise una por una; revisar no escribe en el diario.

CREATE TABLE senal_propuesta (
    id             bigserial PRIMARY KEY,
    propuesta_id   bigint NOT NULL REFERENCES propuesta(id),
    agente         text NOT NULL CHECK (agente IN ('AG-05', 'AG-09')),
    propuesta_ia_id bigint NOT NULL REFERENCES propuesta_ia(id),
    creada_en      timestamptz NOT NULL DEFAULT clock_timestamp(),
    UNIQUE (propuesta_id, propuesta_ia_id)
);
CREATE INDEX senal_propuesta_propuesta ON senal_propuesta (propuesta_id);

CREATE FUNCTION senal_propuesta_control() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'Una señal de IA no se edita ni se borra: queda como se mostró' USING ERRCODE = 'insufficient_privilege';
END $$;
CREATE TRIGGER senal_propuesta_control BEFORE UPDATE OR DELETE ON senal_propuesta FOR EACH ROW EXECUTE FUNCTION senal_propuesta_control();
CREATE TRIGGER senal_propuesta_sin_vaciado BEFORE TRUNCATE ON senal_propuesta FOR EACH STATEMENT EXECUTE FUNCTION sin_vaciado();

CREATE TABLE muestra (
    id             bigserial PRIMARY KEY,
    semana         char(8) NOT NULL UNIQUE CHECK (semana ~ '^[0-9]{4}-W[0-5][0-9]$'),
    desde          date NOT NULL,
    hasta          date NOT NULL CHECK (hasta >= desde),
    porcentaje     numeric(5,2) NOT NULL CHECK (porcentaje > 0 AND porcentaje <= 100),
    criterio       text NOT NULL CHECK (criterio IN ('ponderado', 'uniforme')),
    semilla        char(64) NOT NULL,
    universo       integer NOT NULL CHECK (universo >= 0),
    elegidas       integer NOT NULL CHECK (elegidas >= 0 AND elegidas <= universo),
    creada_por     text NOT NULL,
    creada_en      timestamptz NOT NULL DEFAULT clock_timestamp()
);

CREATE FUNCTION muestra_control() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'La muestra de la semana no se cambia ni se borra: es la que se eligió con su semilla' USING ERRCODE = 'insufficient_privilege';
END $$;
CREATE TRIGGER muestra_control BEFORE UPDATE OR DELETE ON muestra FOR EACH ROW EXECUTE FUNCTION muestra_control();
CREATE TRIGGER muestra_sin_vaciado BEFORE TRUNCATE ON muestra FOR EACH STATEMENT EXECUTE FUNCTION sin_vaciado();

CREATE TABLE muestra_poliza (
    id             bigserial PRIMARY KEY,
    muestra_id     bigint NOT NULL REFERENCES muestra(id),
    poliza_id      bigint NOT NULL REFERENCES poliza(id),
    peso           numeric(9,4) NOT NULL CHECK (peso > 0),
    motivos        jsonb NOT NULL DEFAULT '[]'::jsonb,       -- por qué pesó más: tercero nuevo, AG-05, Wilson bajo
    resultado      text CHECK (resultado IN ('sin_observacion', 'ajuste')),
    nota           text NOT NULL DEFAULT '',
    revisada_por   text,
    revisada_en    timestamptz,
    UNIQUE (muestra_id, poliza_id),
    CHECK ((resultado IS NULL) = (revisada_por IS NULL) AND (resultado IS NULL) = (revisada_en IS NULL)),
    CHECK (resultado IS DISTINCT FROM 'ajuste' OR length(btrim(nota)) >= 10)
);
CREATE INDEX muestra_poliza_muestra ON muestra_poliza (muestra_id);

CREATE FUNCTION muestra_poliza_control() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'Una póliza de la muestra no se quita' USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF OLD.resultado IS NOT NULL THEN
        RAISE EXCEPTION 'La revisión de la póliza % ya se registró: no cambia', OLD.poliza_id USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF (NEW.muestra_id, NEW.poliza_id, NEW.peso, NEW.motivos) IS DISTINCT FROM (OLD.muestra_id, OLD.poliza_id, OLD.peso, OLD.motivos) THEN
        RAISE EXCEPTION 'La muestra no cambia: sólo se registra la revisión' USING ERRCODE = 'insufficient_privilege';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER muestra_poliza_control BEFORE UPDATE OR DELETE ON muestra_poliza FOR EACH ROW EXECUTE FUNCTION muestra_poliza_control();
CREATE TRIGGER muestra_poliza_sin_vaciado BEFORE TRUNCATE ON muestra_poliza FOR EACH STATEMENT EXECUTE FUNCTION sin_vaciado();
