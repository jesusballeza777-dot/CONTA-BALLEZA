-- F06 · Estados financieros (biblia §10.3 · M10 · A50 · B-25 · DEC-36 · RQ-17 · RQ-34)
-- Los estados no se guardan: se reconstruyen desde el libro publicado y el mapa de rubros cada vez que se miran.
-- Lo único que se guarda es la EMISIÓN: la copia congelada que el contador aprobó, con su huella, la versión del mapa
-- y el aprobador. Una emisión no se edita ni se borra; si el libro o el mapa cambian se emite la vN+1, que sustituye a
-- la anterior y guarda la tabla de diferencias. Se ejecuta con search_path = esquema de la empresa.

CREATE TABLE emision_estado (
    id             bigserial PRIMARY KEY,
    periodo        text NOT NULL CHECK (periodo ~ '^\d{4}-(0[1-9]|1[0-2])$'),
    version        integer NOT NULL CHECK (version >= 1),
    presentacion   text NOT NULL CHECK (presentacion IN ('B3', 'B3_2028')),          -- DEC-36
    mapa_version   integer NOT NULL REFERENCES mapa_version(version),
    hash           char(64) NOT NULL CHECK (hash ~ '^[0-9a-f]{64}$'),                -- huella del contenido congelado
    huella_libro   char(64) NOT NULL CHECK (huella_libro ~ '^[0-9a-f]{64}$'),        -- huella de la balanza con que se emitió
    contenido      jsonb NOT NULL,                                                   -- los estados tal como se aprobaron
    diferencias    jsonb NOT NULL DEFAULT '[]'::jsonb,                               -- vN contra vN−1, renglón por renglón
    motivo         text NOT NULL DEFAULT '',
    nota           text NOT NULL DEFAULT '',                                         -- nota del contador al aprobar
    estado         text NOT NULL DEFAULT 'emitido' CHECK (estado IN ('emitido', 'sustituido')),
    sustituye_id   bigint REFERENCES emision_estado(id),
    aprobado_por   text NOT NULL CHECK (btrim(aprobado_por) <> ''),
    emitido_en     timestamptz NOT NULL DEFAULT clock_timestamp(),
    sustituido_en  timestamptz,
    UNIQUE (periodo, version),
    CHECK ((version = 1) = (sustituye_id IS NULL)),
    CHECK (version = 1 OR btrim(motivo) <> ''),
    CHECK ((estado = 'sustituido') = (sustituido_en IS NOT NULL))
);
-- Un periodo tiene, a lo más, una emisión vigente.
CREATE UNIQUE INDEX emision_estado_vigente ON emision_estado (periodo) WHERE estado = 'emitido';

CREATE FUNCTION emision_estado_control() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE ultima integer; previa record;
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'Una emisión de estados financieros no se borra: se sustituye con la versión siguiente' USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF TG_OP = 'INSERT' THEN
        IF NEW.estado <> 'emitido' THEN
            RAISE EXCEPTION 'Una emisión nace emitida' USING ERRCODE = 'check_violation';
        END IF;
        EXECUTE format('SELECT coalesce(max(version), 0) FROM %I.emision_estado WHERE periodo = $1', TG_TABLE_SCHEMA) INTO ultima USING NEW.periodo;
        IF NEW.version <> ultima + 1 THEN
            RAISE EXCEPTION 'La emisión de % debe ser la v% (se recibió v%)', NEW.periodo, ultima + 1, NEW.version USING ERRCODE = 'check_violation';
        END IF;
        IF NEW.version > 1 THEN
            EXECUTE format('SELECT id, estado FROM %I.emision_estado WHERE periodo = $1 AND version = $2', TG_TABLE_SCHEMA)
                INTO previa USING NEW.periodo, ultima;
            IF previa.id IS DISTINCT FROM NEW.sustituye_id OR previa.estado <> 'sustituido' THEN
                RAISE EXCEPTION 'La v% de % sustituye a la v%, que debe quedar sustituida antes', NEW.version, NEW.periodo, ultima
                    USING ERRCODE = 'check_violation';
            END IF;
        END IF;
        RETURN NEW;
    END IF;
    -- Lo emitido está congelado: lo único que cambia es que otra versión lo sustituye, una vez.
    IF (to_jsonb(NEW) - 'estado' - 'sustituido_en') <> (to_jsonb(OLD) - 'estado' - 'sustituido_en')
       OR OLD.estado <> 'emitido' OR NEW.estado <> 'sustituido' THEN
        RAISE EXCEPTION 'La emisión v% de % está congelada: no se edita', OLD.version, OLD.periodo USING ERRCODE = 'insufficient_privilege';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER emision_estado_ctl BEFORE INSERT OR UPDATE OR DELETE ON emision_estado FOR EACH ROW EXECUTE FUNCTION emision_estado_control();
CREATE TRIGGER emision_estado_sin_vaciado BEFORE TRUNCATE ON emision_estado FOR EACH STATEMENT EXECUTE FUNCTION sin_vaciado();

-- DEC-36 · La nueva NIF B-3: desde qué ejercicio puede adoptarse y desde cuál es obligatoria. Parámetros con fuente y
-- vigencia (regla 9); el perfil 2027–2028 es preliminar y lo valida el contador.
INSERT INTO parametro (clave, valor, fuente, vigente_desde, definido_por) VALUES
    ('nif_b3_2028.anticipable_desde', '2027', 'Plan Maestro V6 · N-19 y DEC-36: nueva NIF B-3 con adopción anticipada en 2027. Preliminar: lo valida el contador contra el CINIF.',
     '2020-01-01', 'plantilla'),
    ('nif_b3_2028.obligatoria_desde', '2028', 'Plan Maestro V6 · N-19 y DEC-36: nuevas NIF B-1 y B-3 en vigor el 01/01/2028. Preliminar: lo valida el contador contra el CINIF.',
     '2020-01-01', 'plantilla')
ON CONFLICT DO NOTHING;
