-- F15.7 · MA-17 · Expediente de papeles de trabajo del periodo en un clic.
-- Un ZIP con balanza, diario, auxiliares de toda cuenta con movimiento, cédulas de conciliación, cartera, reportes y
-- originales, con su manifiesto de huellas. Se pide en la pantalla, se genera en la cola y queda listo con su huella:
-- lo generado no se modifica (una versión nueva si el libro cambió). El archivo vive fuera de la base, junto a los
-- respaldos; su huella aquí permite comprobar que lo que se descarga es lo que se generó.

CREATE TABLE expediente_papeles (
    id              bigserial PRIMARY KEY,
    periodo         char(7) NOT NULL CHECK (periodo ~ '^[0-9]{4}-(0[1-9]|1[0-2])$'),
    version         integer NOT NULL CHECK (version > 0),
    huella_libro    char(64) NOT NULL,                    -- el estado del libro y de los originales que retrata
    estado          text NOT NULL DEFAULT 'en_cola' CHECK (estado IN ('en_cola', 'listo', 'error')),
    solicitado_por  text NOT NULL,
    solicitado_en   timestamptz NOT NULL DEFAULT clock_timestamp(),
    generado_en     timestamptz,
    nombre          text NOT NULL DEFAULT '',
    ruta            text NOT NULL DEFAULT '',
    huella          text NOT NULL DEFAULT '',             -- SHA-256 del ZIP
    tamano          bigint,
    manifiesto      jsonb NOT NULL DEFAULT '{}'::jsonb,
    error           text NOT NULL DEFAULT '',
    UNIQUE (periodo, version),
    CHECK (estado <> 'listo' OR (huella ~ '^[0-9a-f]{64}$' AND ruta <> '' AND generado_en IS NOT NULL AND tamano > 0)),
    CHECK (estado <> 'error' OR length(btrim(error)) > 0)
);
CREATE INDEX expediente_papeles_periodo ON expediente_papeles (periodo, version DESC);

CREATE FUNCTION expediente_papeles_control() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'Un expediente de papeles no se borra' USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF OLD.estado <> 'en_cola' THEN
        RAISE EXCEPTION 'Un expediente generado no se modifica: se pide una versión nueva' USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF (to_jsonb(NEW) - 'estado' - 'generado_en' - 'nombre' - 'ruta' - 'huella' - 'tamano' - 'manifiesto' - 'error') IS DISTINCT FROM
       (to_jsonb(OLD) - 'estado' - 'generado_en' - 'nombre' - 'ruta' - 'huella' - 'tamano' - 'manifiesto' - 'error') THEN
        RAISE EXCEPTION 'De un expediente en cola sólo cambia su resultado' USING ERRCODE = 'insufficient_privilege';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER expediente_papeles_control BEFORE UPDATE OR DELETE ON expediente_papeles
    FOR EACH ROW EXECUTE FUNCTION expediente_papeles_control();
