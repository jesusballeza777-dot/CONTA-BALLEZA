-- F12 · Paralelo con CONTPAQi, migración y nómina externa (biblia §17.2 · M17 · M18 · M33 · A27 · A30 · A52 · V-40 · DEC-01).
-- Apertura: lo exportado de CONTPAQi (balanza y partidas abiertas por UUID) se concilia al centavo y queda en un acta que
-- firma el contador; la póliza de apertura la escribe contabilizar(). Paralelo: cada mes se compara por cuenta y por
-- documento contra el cierre liberado, cada diferencia se clasifica y el contador firma el mes. Transición: con seis
-- cierres conciliados y un respaldo restaurado con éxito, el contador la propone y el socio la decide.
-- Nómina externa: el resumen con totales (nunca por persona) respalda una póliza de provisión; la dispersión la liquida una vez.
-- Se ejecuta con search_path = esquema de la empresa.

-- ══════════════════════════════════════════════════════════════════ F12.1 · Acta de apertura (M17 · A52 · V-40)
-- borrador (Σ partidas = saldo de control: se puede firmar) | con_diferencias (acta de diferencias: vuelve a CONTPAQi)
-- → firmada (con su póliza de apertura) → sustituida. Lo cargado no se edita: se carga una versión nueva.
CREATE TABLE acta_apertura (
    id                  bigserial PRIMARY KEY,
    version             integer NOT NULL CHECK (version >= 1),
    estado              text NOT NULL CHECK (estado IN ('borrador', 'con_diferencias', 'firmada', 'sustituida')),
    fecha_corte         date NOT NULL,
    periodo_inicio      char(7) NOT NULL CHECK (periodo_inicio ~ '^[0-9]{4}-(0[1-9]|1[0-2])$'),
    balanza             jsonb NOT NULL,
    partidas            jsonb NOT NULL,
    conciliacion        jsonb NOT NULL,
    diferencias         jsonb NOT NULL DEFAULT '[]',
    resumen             jsonb NOT NULL DEFAULT '{}',
    sin_uuid            integer NOT NULL DEFAULT 0 CHECK (sin_uuid >= 0),
    fuente_balanza_id   bigint NOT NULL REFERENCES fuente_archivo(id),
    fuente_partidas_id  bigint NOT NULL REFERENCES fuente_archivo(id),
    hash                char(64) NOT NULL CHECK (hash ~ '^[0-9a-f]{64}$'),
    cargada_por         text NOT NULL CHECK (btrim(cargada_por) <> ''),
    cargada_en          timestamptz NOT NULL DEFAULT clock_timestamp(),
    firmada_por         text,
    firmada_en          timestamptz,
    nota_sin_uuid       text NOT NULL DEFAULT '',
    poliza_id           bigint REFERENCES poliza(id),
    UNIQUE (version),
    CHECK ((estado = 'con_diferencias') = (jsonb_array_length(diferencias) > 0) OR estado = 'sustituida'),
    CHECK ((firmada_por IS NULL) = (firmada_en IS NULL) AND (firmada_por IS NULL) = (poliza_id IS NULL)),
    CHECK (estado <> 'firmada' OR firmada_por IS NOT NULL)
);
CREATE UNIQUE INDEX acta_apertura_en_curso ON acta_apertura ((1)) WHERE estado IN ('borrador', 'con_diferencias');
CREATE UNIQUE INDEX acta_apertura_firmada ON acta_apertura ((1)) WHERE estado = 'firmada';

CREATE FUNCTION acta_apertura_control() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE ultima integer; es_apertura boolean;
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'Un acta de apertura no se borra: se sustituye con una carga nueva' USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF TG_OP = 'INSERT' THEN
        EXECUTE format('SELECT coalesce(max(version), 0) FROM %I.acta_apertura', TG_TABLE_SCHEMA) INTO ultima;
        IF NEW.estado NOT IN ('borrador', 'con_diferencias') OR NEW.version <> ultima + 1 OR NEW.firmada_por IS NOT NULL THEN
            RAISE EXCEPTION 'El acta de apertura nace sin firma, con la versión siguiente' USING ERRCODE = 'insufficient_privilege';
        END IF;
        RETURN NEW;
    END IF;
    IF (NEW.version, NEW.fecha_corte, NEW.periodo_inicio, NEW.balanza, NEW.partidas, NEW.conciliacion, NEW.diferencias, NEW.resumen, NEW.sin_uuid,
        NEW.fuente_balanza_id, NEW.fuente_partidas_id, NEW.hash, NEW.cargada_por, NEW.cargada_en)
       IS DISTINCT FROM
       (OLD.version, OLD.fecha_corte, OLD.periodo_inicio, OLD.balanza, OLD.partidas, OLD.conciliacion, OLD.diferencias, OLD.resumen, OLD.sin_uuid,
        OLD.fuente_balanza_id, OLD.fuente_partidas_id, OLD.hash, OLD.cargada_por, OLD.cargada_en) THEN
        RAISE EXCEPTION 'Lo cargado en el acta de apertura v% no se edita: se carga una versión nueva', OLD.version USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF NEW.estado = OLD.estado THEN
        IF (NEW.firmada_por, NEW.firmada_en, NEW.nota_sin_uuid, NEW.poliza_id) IS DISTINCT FROM (OLD.firmada_por, OLD.firmada_en, OLD.nota_sin_uuid, OLD.poliza_id) THEN
            RAISE EXCEPTION 'La firma del acta de apertura v% no se edita', OLD.version USING ERRCODE = 'insufficient_privilege';
        END IF;
        RETURN NEW;
    END IF;
    IF NOT ((OLD.estado = 'borrador' AND NEW.estado IN ('firmada', 'sustituida')) OR (OLD.estado = 'con_diferencias' AND NEW.estado = 'sustituida')
            OR (OLD.estado = 'firmada' AND NEW.estado = 'sustituida')) THEN
        RAISE EXCEPTION 'El acta de apertura v% no pasa de % a %', OLD.version, OLD.estado, NEW.estado USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF NEW.estado = 'firmada' THEN
        EXECUTE format('SELECT EXISTS (SELECT 1 FROM %I.poliza WHERE id = $1 AND tipo = ''apertura'')', TG_TABLE_SCHEMA) INTO es_apertura USING NEW.poliza_id;
        IF NEW.firmada_por IS NULL OR NOT es_apertura THEN
            RAISE EXCEPTION 'El acta se firma junto con su póliza de apertura' USING ERRCODE = 'insufficient_privilege';
        END IF;
        IF NEW.sin_uuid > 0 AND btrim(NEW.nota_sin_uuid) = '' THEN
            RAISE EXCEPTION 'Las partidas sin UUID se identifican por folio y tercero con una nota en el acta (M17)' USING ERRCODE = 'insufficient_privilege';
        END IF;
    ELSIF (NEW.firmada_por, NEW.firmada_en, NEW.nota_sin_uuid, NEW.poliza_id) IS DISTINCT FROM (OLD.firmada_por, OLD.firmada_en, OLD.nota_sin_uuid, OLD.poliza_id) THEN
        RAISE EXCEPTION 'Un acta sustituida conserva su firma como estaba' USING ERRCODE = 'insufficient_privilege';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER acta_apertura_ctl BEFORE INSERT OR UPDATE OR DELETE ON acta_apertura FOR EACH ROW EXECUTE FUNCTION acta_apertura_control();
CREATE TRIGGER acta_apertura_sin_vaciado BEFORE TRUNCATE ON acta_apertura FOR EACH STATEMENT EXECUTE FUNCTION sin_vaciado();

-- ══════════════════════════════════════════════════════════════════ F12.2 · Comparación mensual (M17 · A27)
-- en_revision (las diferencias se clasifican) → firmada (el contador firma el mes conciliado) → sustituida (otra carga o
-- el cierre cambió). Lo comparado no se edita; sólo cambian las clasificaciones mientras está en revisión.
CREATE TABLE comparacion (
    id                    bigserial PRIMARY KEY,
    periodo               char(7) NOT NULL REFERENCES periodo(anio_mes),
    version               integer NOT NULL CHECK (version >= 1),
    estado                text NOT NULL DEFAULT 'en_revision' CHECK (estado IN ('en_revision', 'firmada', 'sustituida')),
    cierre_id             bigint NOT NULL REFERENCES cierre(id),
    cierre_version        integer NOT NULL,
    cierre_hash           char(64) NOT NULL CHECK (cierre_hash ~ '^[0-9a-f]{64}$'),
    cuentas               jsonb NOT NULL,
    documentos            jsonb NOT NULL,
    diferencias           jsonb NOT NULL,
    clasificaciones       jsonb NOT NULL DEFAULT '{}',
    resumen               jsonb NOT NULL DEFAULT '{}',
    fuente_balanza_id     bigint NOT NULL REFERENCES fuente_archivo(id),
    fuente_documentos_id  bigint REFERENCES fuente_archivo(id),
    hash                  char(64) NOT NULL CHECK (hash ~ '^[0-9a-f]{64}$'),
    cargada_por           text NOT NULL CHECK (btrim(cargada_por) <> ''),
    cargada_en            timestamptz NOT NULL DEFAULT clock_timestamp(),
    firmada_por           text,
    firmada_en            timestamptz,
    hash_firma            char(64) CHECK (hash_firma ~ '^[0-9a-f]{64}$'),
    UNIQUE (periodo, version),
    CHECK (jsonb_typeof(clasificaciones) = 'object' AND jsonb_typeof(diferencias) = 'array'),
    CHECK ((firmada_por IS NULL) = (firmada_en IS NULL) AND (firmada_por IS NULL) = (hash_firma IS NULL)),
    CHECK (estado <> 'firmada' OR firmada_por IS NOT NULL)
);
CREATE UNIQUE INDEX comparacion_vigente ON comparacion (periodo) WHERE estado <> 'sustituida';

CREATE FUNCTION comparacion_control() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE ultima integer;
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'Una comparación del paralelo no se borra: se sustituye con una carga nueva' USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF TG_OP = 'INSERT' THEN
        EXECUTE format('SELECT coalesce(max(version), 0) FROM %I.comparacion WHERE periodo = $1', TG_TABLE_SCHEMA) INTO ultima USING NEW.periodo;
        IF NEW.estado <> 'en_revision' OR NEW.version <> ultima + 1 OR NEW.firmada_por IS NOT NULL THEN
            RAISE EXCEPTION 'La comparación nace en revisión, sin firma y con la versión siguiente' USING ERRCODE = 'insufficient_privilege';
        END IF;
        RETURN NEW;
    END IF;
    IF (NEW.periodo, NEW.version, NEW.cierre_id, NEW.cierre_version, NEW.cierre_hash, NEW.cuentas, NEW.documentos, NEW.diferencias, NEW.resumen,
        NEW.fuente_balanza_id, NEW.fuente_documentos_id, NEW.hash, NEW.cargada_por, NEW.cargada_en)
       IS DISTINCT FROM
       (OLD.periodo, OLD.version, OLD.cierre_id, OLD.cierre_version, OLD.cierre_hash, OLD.cuentas, OLD.documentos, OLD.diferencias, OLD.resumen,
        OLD.fuente_balanza_id, OLD.fuente_documentos_id, OLD.hash, OLD.cargada_por, OLD.cargada_en) THEN
        RAISE EXCEPTION 'Lo comparado en % v% no se edita: se carga una versión nueva', OLD.periodo, OLD.version USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF OLD.estado <> 'en_revision' AND (NEW.clasificaciones, NEW.firmada_por, NEW.firmada_en, NEW.hash_firma)
                                       IS DISTINCT FROM (OLD.clasificaciones, OLD.firmada_por, OLD.firmada_en, OLD.hash_firma) THEN
        RAISE EXCEPTION 'La comparación de % v% ya no está en revisión: sus clasificaciones y su firma no cambian', OLD.periodo, OLD.version
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF NEW.estado <> OLD.estado AND NOT ((OLD.estado = 'en_revision' AND NEW.estado IN ('firmada', 'sustituida'))
                                         OR (OLD.estado = 'firmada' AND NEW.estado = 'sustituida')) THEN
        RAISE EXCEPTION 'La comparación de % v% no pasa de % a %', OLD.periodo, OLD.version, OLD.estado, NEW.estado USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF NEW.estado = 'en_revision' AND NEW.firmada_por IS NOT NULL THEN
        RAISE EXCEPTION 'Una comparación en revisión no lleva firma' USING ERRCODE = 'insufficient_privilege';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER comparacion_ctl BEFORE INSERT OR UPDATE OR DELETE ON comparacion FOR EACH ROW EXECUTE FUNCTION comparacion_control();
CREATE TRIGGER comparacion_sin_vaciado BEFORE TRUNCATE ON comparacion FOR EACH STATEMENT EXECUTE FUNCTION sin_vaciado();

-- ══════════════════════════════════════════════════════════════════ F12.2 · Acta de transición (§17.2 · A52 · DEC-01)
-- propuesta (firma del contador, con los seis cierres conciliados y el respaldo restaurado) → aprobada | rechazada (decisión del socio).
CREATE TABLE acta_transicion (
    id              bigserial PRIMARY KEY,
    version         integer NOT NULL UNIQUE CHECK (version >= 1),
    estado          text NOT NULL DEFAULT 'propuesta' CHECK (estado IN ('propuesta', 'aprobada', 'rechazada')),
    oficial_desde   char(7) NOT NULL CHECK (oficial_desde ~ '^[0-9]{4}-(0[1-9]|1[0-2])$'),
    cierres         jsonb NOT NULL CHECK (jsonb_typeof(cierres) = 'array' AND jsonb_array_length(cierres) >= 6),
    restauracion    jsonb NOT NULL CHECK (jsonb_typeof(restauracion) = 'object' AND restauracion ? 'archivo'),
    acta_apertura_id bigint NOT NULL REFERENCES acta_apertura(id),
    hash            char(64) NOT NULL CHECK (hash ~ '^[0-9a-f]{64}$'),
    propuesta_por   text NOT NULL CHECK (btrim(propuesta_por) <> ''),
    propuesta_en    timestamptz NOT NULL DEFAULT clock_timestamp(),
    decidida_por    text,
    decidida_en     timestamptz,
    motivo          text NOT NULL DEFAULT '',
    CHECK ((estado = 'propuesta') = (decidida_por IS NULL)),
    CHECK ((decidida_por IS NULL) = (decidida_en IS NULL)),
    CHECK (decidida_por IS NULL OR decidida_por <> propuesta_por)
);
CREATE UNIQUE INDEX acta_transicion_pendiente ON acta_transicion ((1)) WHERE estado = 'propuesta';
CREATE UNIQUE INDEX acta_transicion_aprobada ON acta_transicion ((1)) WHERE estado = 'aprobada';

CREATE FUNCTION acta_transicion_control() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE ultima integer;
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'Un acta de transición no se borra' USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF TG_OP = 'INSERT' THEN
        EXECUTE format('SELECT coalesce(max(version), 0) FROM %I.acta_transicion', TG_TABLE_SCHEMA) INTO ultima;
        IF NEW.estado <> 'propuesta' OR NEW.version <> ultima + 1 THEN
            RAISE EXCEPTION 'El acta de transición nace como propuesta del contador, con la versión siguiente' USING ERRCODE = 'insufficient_privilege';
        END IF;
        RETURN NEW;
    END IF;
    IF OLD.estado <> 'propuesta' THEN
        RAISE EXCEPTION 'El acta de transición v% ya se decidió: no se edita', OLD.version USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF (NEW.version, NEW.oficial_desde, NEW.cierres, NEW.restauracion, NEW.acta_apertura_id, NEW.hash, NEW.propuesta_por, NEW.propuesta_en)
       IS DISTINCT FROM (OLD.version, OLD.oficial_desde, OLD.cierres, OLD.restauracion, OLD.acta_apertura_id, OLD.hash, OLD.propuesta_por, OLD.propuesta_en) THEN
        RAISE EXCEPTION 'Lo que el contador firmó en el acta de transición v% no se edita', OLD.version USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF NEW.estado NOT IN ('aprobada', 'rechazada') OR NEW.decidida_por IS NULL THEN
        RAISE EXCEPTION 'El acta de transición sólo cambia con la decisión del socio' USING ERRCODE = 'insufficient_privilege';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER acta_transicion_ctl BEFORE INSERT OR UPDATE OR DELETE ON acta_transicion FOR EACH ROW EXECUTE FUNCTION acta_transicion_control();
CREATE TRIGGER acta_transicion_sin_vaciado BEFORE TRUNCATE ON acta_transicion FOR EACH STATEMENT EXECUTE FUNCTION sin_vaciado();

-- ══════════════════════════════════════════════════════════════════ F12.4 · Nómina externa (M33 · A30 · V-16)
-- Resumen con TOTALES de una nómina calculada, timbrada y dispersada fuera. Nunca datos por persona. El resumen no mueve
-- saldos: respalda la póliza de provisión que aprueba el contador (la escribe contabilizar()). Que esté provisionada o
-- liquidada se lee del libro, no de aquí. registrada → retirada (sólo antes de su provisión; lo vigila el servicio).
CREATE TABLE nomina_externa (
    id                  bigserial PRIMARY KEY,
    clave               text NOT NULL UNIQUE CHECK (clave ~ '^NOM-[A-Z0-9][A-Z0-9-]{2,30}$'),
    periodo             char(7) NOT NULL REFERENCES periodo(anio_mes),
    fecha               date NOT NULL,
    descripcion         text NOT NULL CHECK (btrim(descripcion) <> ''),
    percepciones        numeric(18,2) NOT NULL CHECK (percepciones > 0),
    cuotas_patronales   numeric(18,2) NOT NULL DEFAULT 0 CHECK (cuotas_patronales >= 0),
    isr_retenido        numeric(18,2) NOT NULL DEFAULT 0 CHECK (isr_retenido >= 0),
    cuotas_obreras      numeric(18,2) NOT NULL DEFAULT 0 CHECK (cuotas_obreras >= 0),
    otras_deducciones   numeric(18,2) NOT NULL DEFAULT 0 CHECK (otras_deducciones >= 0),
    neto                numeric(18,2) NOT NULL CHECK (neto > 0),
    fuente_id           bigint NOT NULL REFERENCES fuente_archivo(id),
    hash                char(64) NOT NULL CHECK (hash ~ '^[0-9a-f]{64}$'),
    estado              text NOT NULL DEFAULT 'registrada' CHECK (estado IN ('registrada', 'retirada')),
    motivo_retiro       text NOT NULL DEFAULT '',
    registrada_por      text NOT NULL CHECK (btrim(registrada_por) <> ''),
    registrada_en       timestamptz NOT NULL DEFAULT clock_timestamp(),
    CHECK (percepciones - isr_retenido - cuotas_obreras - otras_deducciones = neto),
    CHECK ((estado = 'retirada') = (btrim(motivo_retiro) <> ''))
);

CREATE FUNCTION nomina_externa_control() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE provisionada boolean;
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'Un resumen de nómina no se borra: se retira con su motivo' USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF (NEW.clave, NEW.periodo, NEW.fecha, NEW.descripcion, NEW.percepciones, NEW.cuotas_patronales, NEW.isr_retenido, NEW.cuotas_obreras,
        NEW.otras_deducciones, NEW.neto, NEW.fuente_id, NEW.hash, NEW.registrada_por, NEW.registrada_en)
       IS DISTINCT FROM
       (OLD.clave, OLD.periodo, OLD.fecha, OLD.descripcion, OLD.percepciones, OLD.cuotas_patronales, OLD.isr_retenido, OLD.cuotas_obreras,
        OLD.otras_deducciones, OLD.neto, OLD.fuente_id, OLD.hash, OLD.registrada_por, OLD.registrada_en) THEN
        RAISE EXCEPTION 'El resumen de la nómina % no se edita: se retira y se registra otro', OLD.clave USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF OLD.estado = 'retirada' AND NEW.estado <> 'retirada' THEN
        RAISE EXCEPTION 'La nómina % ya se retiró', OLD.clave USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF NEW.estado = 'retirada' AND OLD.estado <> 'retirada' THEN
        EXECUTE format('SELECT EXISTS (SELECT 1 FROM %I.evento_economico e JOIN %I.poliza p ON p.id = e.poliza_id '
                       'WHERE e.tipo = ''NOMINA_PROVISION'' AND e.origen = $1 '
                       'AND NOT EXISTS (SELECT 1 FROM %I.poliza r WHERE r.revierte_a = p.id))', TG_TABLE_SCHEMA, TG_TABLE_SCHEMA, TG_TABLE_SCHEMA)
            INTO provisionada USING OLD.clave;
        IF provisionada THEN
            RAISE EXCEPTION 'La nómina % ya tiene su provisión en el diario: se corrige con contrapartida, no retirando el resumen', OLD.clave
                USING ERRCODE = 'insufficient_privilege';
        END IF;
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER nomina_externa_ctl BEFORE UPDATE OR DELETE ON nomina_externa FOR EACH ROW EXECUTE FUNCTION nomina_externa_control();
CREATE TRIGGER nomina_externa_sin_vaciado BEFORE TRUNCATE ON nomina_externa FOR EACH STATEMENT EXECUTE FUNCTION sin_vaciado();

-- ══════════════════════════════════════════════════════════════════ Parámetros (regla 9)
INSERT INTO parametro (clave, valor, fuente, vigente_desde, definido_por) VALUES
    ('paralelo.cierres_conciliados', '6', 'Biblia DEC-01 y §17.2: el libro oficial sigue en CONTPAQi hasta seis cierres conciliados y la '
     'aprobación profesional. El contador puede exigir más por empresa.', '2020-01-01', 'plantilla');
