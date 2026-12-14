-- F15.2 · MA-06 · Reglas de identificación bancaria. Un patrón sobre el concepto del banco dice qué es el movimiento
-- (comisión, IVA de comisión, fondeo o reposición de caja) y a qué cuenta va. Mismo ciclo que las reglas de clasificación
-- de F03: borrador → aprobada vN → suspendida | reemplazada | descartada. La propone el auxiliar (o AG-12, modo regla_banco);
-- la aprueba el contador. Una regla sólo confirma el layout y prepara la propuesta: cada movimiento se valida uno por uno.

CREATE TABLE regla_banco (
    id               bigserial PRIMARY KEY,
    clave            text NOT NULL CHECK (clave ~ '^RB-[0-9]{4,}$'),
    version          integer NOT NULL CHECK (version >= 1),
    patron           text NOT NULL CHECK (length(patron) >= 4 AND patron = upper(patron)),
    sentido          text NOT NULL CHECK (sentido IN ('cargo', 'abono')),
    naturaleza       text NOT NULL CHECK (naturaleza IN ('comision', 'otro', 'fondeo', 'reposicion')),
    cuenta           text REFERENCES cuenta(codigo),
    fondo_id         bigint REFERENCES fondo_caja(id),
    cuenta_bancaria_id bigint REFERENCES cuenta_bancaria(id),        -- vacía: vale para todas las cuentas del RFC
    estado           text NOT NULL DEFAULT 'borrador'
                     CHECK (estado IN ('borrador', 'aprobada', 'suspendida', 'reemplazada', 'descartada')),
    evidencia        text NOT NULL CHECK (length(btrim(evidencia)) >= 5),
    origen           text NOT NULL DEFAULT 'despacho' CHECK (origen IN ('despacho', 'AG-12')),
    propuesta_ia_id  bigint REFERENCES propuesta_ia(id),
    propuesta_por    text NOT NULL,
    propuesta_en     timestamptz NOT NULL DEFAULT clock_timestamp(),
    aprobada_por     text,
    aprobada_en      timestamptz,
    cerrada_por      text,
    cerrada_en       timestamptz,
    motivo           text NOT NULL DEFAULT '',
    UNIQUE (clave, version),
    CHECK ((naturaleza IN ('fondeo', 'reposicion')) = (fondo_id IS NOT NULL)),
    CHECK ((naturaleza IN ('comision', 'otro')) = (cuenta IS NOT NULL)),
    CHECK (naturaleza <> 'comision' OR sentido = 'cargo'),
    CHECK (naturaleza NOT IN ('fondeo', 'reposicion') OR sentido = 'cargo'),
    CHECK ((origen = 'AG-12') = (propuesta_ia_id IS NOT NULL)),
    CHECK ((estado = 'borrador' OR estado = 'descartada') OR (aprobada_por IS NOT NULL AND aprobada_en IS NOT NULL)),
    CHECK (estado NOT IN ('suspendida', 'reemplazada', 'descartada') OR (cerrada_por IS NOT NULL AND cerrada_en IS NOT NULL))
);
CREATE UNIQUE INDEX regla_banco_una_aprobada ON regla_banco (clave) WHERE estado = 'aprobada';
CREATE INDEX regla_banco_estado ON regla_banco (estado);

CREATE FUNCTION regla_banco_control() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'Una regla bancaria no se borra: se descarta o se suspende con motivo' USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF (NEW.clave, NEW.version, NEW.patron, NEW.sentido, NEW.naturaleza, NEW.cuenta, NEW.fondo_id, NEW.cuenta_bancaria_id, NEW.evidencia,
        NEW.origen, NEW.propuesta_ia_id, NEW.propuesta_por, NEW.propuesta_en)
       IS DISTINCT FROM
       (OLD.clave, OLD.version, OLD.patron, OLD.sentido, OLD.naturaleza, OLD.cuenta, OLD.fondo_id, OLD.cuenta_bancaria_id, OLD.evidencia,
        OLD.origen, OLD.propuesta_ia_id, OLD.propuesta_por, OLD.propuesta_en) THEN
        RAISE EXCEPTION 'La regla bancaria % v% no se edita: se propone otra versión', OLD.clave, OLD.version USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF NOT ((OLD.estado = 'borrador' AND NEW.estado IN ('aprobada', 'descartada'))
            OR (OLD.estado = 'aprobada' AND NEW.estado IN ('suspendida', 'reemplazada'))
            OR (OLD.estado = NEW.estado AND (NEW.aprobada_por, NEW.aprobada_en, NEW.cerrada_por, NEW.cerrada_en, NEW.motivo)
                                            IS NOT DISTINCT FROM (OLD.aprobada_por, OLD.aprobada_en, OLD.cerrada_por, OLD.cerrada_en, OLD.motivo))) THEN
        RAISE EXCEPTION 'La regla bancaria % v% no pasa de % a %', OLD.clave, OLD.version, OLD.estado, NEW.estado USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF OLD.aprobada_por IS NOT NULL AND (NEW.aprobada_por, NEW.aprobada_en) IS DISTINCT FROM (OLD.aprobada_por, OLD.aprobada_en) THEN
        RAISE EXCEPTION 'La aprobación de la regla bancaria % v% no cambia', OLD.clave, OLD.version USING ERRCODE = 'insufficient_privilege';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER regla_banco_control BEFORE UPDATE OR DELETE ON regla_banco FOR EACH ROW EXECUTE FUNCTION regla_banco_control();
CREATE TRIGGER regla_banco_sin_vaciado BEFORE TRUNCATE ON regla_banco FOR EACH STATEMENT EXECUTE FUNCTION sin_vaciado();
