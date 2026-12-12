-- F11 · Reportes y paquete del dueño (biblia §10.4, §10.5 · M12 · M15 · A12 · A23).
-- Una plantilla de reporte es una definición declarativa (fuente, columnas, filtros, agrupación y fórmulas): nunca SQL.
-- Se guarda con versión; lo publicado no se edita: se publica una versión nueva y la anterior queda «sustituida».
-- Antes de publicarse se contrasta con el mayor (A23) y el resultado del contraste viaja con la versión.

CREATE TABLE plantilla_reporte (
    id             bigserial PRIMARY KEY,
    clave          text NOT NULL CHECK (clave ~ '^[a-z][a-z0-9_]{2,39}$'),
    nombre         text NOT NULL CHECK (btrim(nombre) <> ''),
    version        integer NOT NULL CHECK (version >= 1),
    estado         text NOT NULL DEFAULT 'borrador' CHECK (estado IN ('borrador', 'publicada', 'sustituida', 'retirada')),
    definicion     jsonb NOT NULL,
    hash           char(64) NOT NULL CHECK (hash ~ '^[0-9a-f]{64}$'),
    contraste      jsonb NOT NULL DEFAULT '[]',
    motivo         text NOT NULL DEFAULT '',
    creada_por     text NOT NULL,
    creada_rol     text NOT NULL CHECK (creada_rol IN ('auxiliar', 'contador')),
    creada_en      timestamptz NOT NULL DEFAULT now(),
    publicada_por  text,
    publicada_en   timestamptz,
    UNIQUE (clave, version),
    CHECK (jsonb_typeof(definicion) = 'object' AND definicion ? 'fuente' AND definicion ? 'columnas'),
    CHECK (jsonb_array_length(definicion -> 'columnas') + coalesce(jsonb_array_length(definicion -> 'formulas'), 0) BETWEEN 1 AND 24),
    CHECK ((estado = 'borrador') = (publicada_por IS NULL))
);
CREATE UNIQUE INDEX plantilla_reporte_vigente ON plantilla_reporte (clave) WHERE estado = 'publicada';
CREATE UNIQUE INDEX plantilla_reporte_borrador ON plantilla_reporte (clave) WHERE estado = 'borrador';

CREATE FUNCTION plantilla_reporte_control() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE ultima integer;
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'Una plantilla de reporte no se borra: se retira y queda en el historial' USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF TG_OP = 'INSERT' THEN
        EXECUTE format('SELECT coalesce(max(version), 0) FROM %I.plantilla_reporte WHERE clave = $1', TG_TABLE_SCHEMA) INTO ultima USING NEW.clave;
        IF NEW.estado <> 'borrador' OR NEW.version <> ultima + 1 THEN
            RAISE EXCEPTION 'La plantilla «%» nace en borrador, con la versión siguiente', NEW.clave USING ERRCODE = 'insufficient_privilege';
        END IF;
        RETURN NEW;
    END IF;
    IF (NEW.clave, NEW.version, NEW.creada_por, NEW.creada_rol, NEW.creada_en) IS DISTINCT FROM (OLD.clave, OLD.version, OLD.creada_por, OLD.creada_rol, OLD.creada_en) THEN
        RAISE EXCEPTION 'La plantilla «%» v% no cambia de clave ni de versión', OLD.clave, OLD.version USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF OLD.estado <> 'borrador' AND (NEW.nombre, NEW.definicion, NEW.hash, NEW.contraste, NEW.motivo, NEW.publicada_por, NEW.publicada_en)
                                    IS DISTINCT FROM (OLD.nombre, OLD.definicion, OLD.hash, OLD.contraste, OLD.motivo, OLD.publicada_por, OLD.publicada_en) THEN
        RAISE EXCEPTION 'La plantilla «%» v% ya se publicó: no se edita, se publica una versión nueva', OLD.clave, OLD.version
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF NEW.estado <> OLD.estado AND NOT ((OLD.estado = 'borrador' AND NEW.estado IN ('publicada', 'retirada'))
                                         OR (OLD.estado = 'publicada' AND NEW.estado IN ('sustituida', 'retirada'))) THEN
        RAISE EXCEPTION 'La plantilla «%» v% no pasa de % a %', OLD.clave, OLD.version, OLD.estado, NEW.estado USING ERRCODE = 'insufficient_privilege';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER plantilla_reporte_ctl BEFORE INSERT OR UPDATE OR DELETE ON plantilla_reporte FOR EACH ROW EXECUTE FUNCTION plantilla_reporte_control();
CREATE TRIGGER plantilla_reporte_sin_vaciado BEFORE TRUNCATE ON plantilla_reporte FOR EACH STATEMENT EXECUTE FUNCTION sin_vaciado();

-- F11.5 · Nota ejecutiva: de dónde salió el texto que el contador aprobó (lo escribió él, o partió del borrador de AG-08).
-- Se congela con el paquete: el disparador de `paquete` compara el renglón completo una vez aprobado.
ALTER TABLE paquete ADD COLUMN nota_origen jsonb NOT NULL DEFAULT '{}';

-- ══════════════════════════════════════════════════════════════════ Parámetros (regla 9)
INSERT INTO parametro (clave, valor, fuente, vigente_desde, definido_por) VALUES
    ('reportes.concentracion_aviso', '30', 'Biblia §10.4: el reporte de concentración avisa si un cliente o un proveedor supera 30 % del total. '
     'El contador lo ajusta por empresa.', '2020-01-01', 'plantilla');
