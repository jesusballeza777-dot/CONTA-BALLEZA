-- F09 · Papeles fiscales (biblia §3, §10.1, §10.2 · M14 · A10 · A51 · DEC-11 · DEC-24 · DEC-25 · DEC-35 · RQ-36 · RQ-37 ·
-- RQ-41 · V-43). El papel se calcula del libro cada vez que se abre; aquí queda lo que una persona decidió sobre él:
-- el parámetro con su fuente y la firma del fiscalista, la versión que revisó (congelada con su huella), lo que resolvió
-- de cada faltante y el acuse de la presentación que hizo una persona. Nada se presenta desde la aplicación.
-- Se ejecuta con search_path = esquema de la empresa.

-- ══════════════════════════════════════════════════════════════════ F09.1 · Parámetros fiscales con fuente y vigencia
-- Tasas, topes, factores y umbrales: nunca en el código (regla 9). Un parámetro vale para un papel sólo si lo firmó el
-- fiscalista y su vigencia contiene el periodo; sin eso, el papel es «preliminar» (RQ-36).
CREATE TABLE parametro_fiscal (
    id             bigserial PRIMARY KEY,
    clave          text NOT NULL CHECK (clave ~ '^[a-z0-9_.]+$'),
    valor          numeric(18,6) NOT NULL,
    unidad         text NOT NULL CHECK (unidad IN ('porciento', 'pesos', 'factor', 'opcion')),
    fuente         text NOT NULL CHECK (btrim(fuente) <> ''),
    consultado_el  date NOT NULL,
    vigente_desde  date NOT NULL,
    vigente_hasta  date CHECK (vigente_hasta IS NULL OR vigente_hasta >= vigente_desde),
    propuesto_por  text NOT NULL CHECK (btrim(propuesto_por) <> ''),
    propuesto_en   timestamptz NOT NULL DEFAULT clock_timestamp(),
    firmado_por    text,
    firmado_en     timestamptz,
    CHECK ((firmado_por IS NULL) = (firmado_en IS NULL)),
    CHECK (firmado_por IS NULL OR btrim(firmado_por) <> ''),
    UNIQUE (clave, vigente_desde)
);

CREATE FUNCTION parametro_fiscal_control() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'Un parámetro fiscal no se borra: se cierra su vigencia' USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF (NEW.clave, NEW.valor, NEW.unidad, NEW.fuente, NEW.consultado_el, NEW.vigente_desde, NEW.propuesto_por, NEW.propuesto_en)
       IS DISTINCT FROM (OLD.clave, OLD.valor, OLD.unidad, OLD.fuente, OLD.consultado_el, OLD.vigente_desde, OLD.propuesto_por, OLD.propuesto_en) THEN
        RAISE EXCEPTION 'Un parámetro fiscal no se edita: se propone uno nuevo con su fuente y su vigencia' USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF OLD.firmado_por IS NOT NULL AND (NEW.firmado_por, NEW.firmado_en) IS DISTINCT FROM (OLD.firmado_por, OLD.firmado_en) THEN
        RAISE EXCEPTION 'La firma de un parámetro fiscal no se cambia ni se retira' USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF OLD.vigente_hasta IS NOT NULL AND NEW.vigente_hasta IS DISTINCT FROM OLD.vigente_hasta THEN
        RAISE EXCEPTION 'La vigencia cerrada de un parámetro fiscal no se mueve' USING ERRCODE = 'insufficient_privilege';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER parametro_fiscal_control BEFORE UPDATE OR DELETE ON parametro_fiscal FOR EACH ROW EXECUTE FUNCTION parametro_fiscal_control();
CREATE TRIGGER parametro_fiscal_sin_vaciado BEFORE TRUNCATE ON parametro_fiscal FOR EACH STATEMENT EXECUTE FUNCTION sin_vaciado();

-- ══════════════════════════════════════════════════════════════════ M14 · Papel revisado (Preliminar → Revisado → Presentado)
-- «Preliminar» es el papel vivo, sin renglón aquí. Cuando el fiscalista lo revisa se congela con su huella; si el libro
-- cambia después, se revisa una versión nueva y la anterior queda «sustituido». «Presentado» exige su acuse.
CREATE TABLE papel_fiscal (
    id            bigserial PRIMARY KEY,
    periodo       char(7) NOT NULL CHECK (periodo ~ '^\d{4}-(0[1-9]|1[0-2])$'),
    clase         text NOT NULL CHECK (clase IN ('iva', 'retenciones', 'isr')),
    version       integer NOT NULL CHECK (version >= 1),
    estado        text NOT NULL DEFAULT 'revisado' CHECK (estado IN ('revisado', 'presentado', 'sustituido')),
    contenido     jsonb NOT NULL,
    cifras        jsonb NOT NULL,
    hash          char(64) NOT NULL CHECK (hash ~ '^[0-9a-f]{64}$'),
    nota          text NOT NULL DEFAULT '',
    motivo        text NOT NULL DEFAULT '',
    revisado_por  text NOT NULL CHECK (btrim(revisado_por) <> ''),
    revisado_rol  text NOT NULL CHECK (revisado_rol = 'fiscalista'),
    revisado_en   timestamptz NOT NULL DEFAULT clock_timestamp(),
    UNIQUE (periodo, clase, version),
    CHECK (version = 1 OR btrim(motivo) <> '')
);
CREATE UNIQUE INDEX papel_fiscal_vigente ON papel_fiscal (periodo, clase) WHERE estado <> 'sustituido';

-- ══════════════════════════════════════════════════════════════════ A51 · Acuse de la presentación humana
CREATE TABLE acuse_fiscal (
    id                  bigserial PRIMARY KEY,
    papel_id            bigint NOT NULL UNIQUE REFERENCES papel_fiscal(id),
    numero_operacion    text NOT NULL CHECK (btrim(numero_operacion) <> ''),
    fecha_presentacion  date NOT NULL,
    presento            text NOT NULL CHECK (btrim(presento) <> ''),
    importe             numeric(18,2) NOT NULL CHECK (importe >= 0),
    fuente_id           bigint REFERENCES fuente_archivo(id),
    registrado_por      text NOT NULL CHECK (btrim(registrado_por) <> ''),
    registrado_en       timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE TRIGGER acuse_fiscal_fijo BEFORE UPDATE OR DELETE ON acuse_fiscal FOR EACH ROW EXECUTE FUNCTION f08_solo_se_agrega();
CREATE TRIGGER acuse_fiscal_sin_vaciado BEFORE TRUNCATE ON acuse_fiscal FOR EACH STATEMENT EXECUTE FUNCTION sin_vaciado();

CREATE FUNCTION papel_fiscal_control() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE hay boolean;
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'Un papel fiscal revisado no se borra: se sustituye con una versión nueva' USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF TG_OP = 'INSERT' THEN
        IF NEW.estado <> 'revisado' THEN
            RAISE EXCEPTION 'Un papel fiscal nace «revisado»' USING ERRCODE = 'insufficient_privilege';
        END IF;
        RETURN NEW;
    END IF;
    IF (NEW.periodo, NEW.clase, NEW.version, NEW.contenido, NEW.cifras, NEW.hash, NEW.nota, NEW.motivo, NEW.revisado_por, NEW.revisado_rol, NEW.revisado_en)
       IS DISTINCT FROM (OLD.periodo, OLD.clase, OLD.version, OLD.contenido, OLD.cifras, OLD.hash, OLD.nota, OLD.motivo, OLD.revisado_por, OLD.revisado_rol, OLD.revisado_en) THEN
        RAISE EXCEPTION 'Un papel fiscal revisado no se edita: se revisa una versión nueva' USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF OLD.estado = 'sustituido' OR NEW.estado = 'revisado' THEN
        RAISE EXCEPTION 'El papel fiscal no pasa de % a %', OLD.estado, NEW.estado USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF NEW.estado = 'presentado' THEN
        EXECUTE format('SELECT EXISTS (SELECT 1 FROM %I.acuse_fiscal WHERE papel_id = $1)', TG_TABLE_SCHEMA) INTO hay USING NEW.id;
        IF NOT hay THEN
            RAISE EXCEPTION '«Presentado» exige el acuse de la presentación' USING ERRCODE = 'insufficient_privilege';
        END IF;
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER papel_fiscal_control BEFORE INSERT OR UPDATE OR DELETE ON papel_fiscal FOR EACH ROW EXECUTE FUNCTION papel_fiscal_control();
CREATE TRIGGER papel_fiscal_sin_vaciado BEFORE TRUNCATE ON papel_fiscal FOR EACH STATEMENT EXECUTE FUNCTION sin_vaciado();

-- ══════════════════════════════════════════════════════════════════ A10 · Lo que el fiscalista resolvió de cada faltante
-- REP en conflicto, pago a plazo sin REP (DEC-11), retención sin constancia, decisión del Capítulo X, devolución del papel.
-- Se agrega; la última resolución de una clave es la que vale.
CREATE TABLE resolucion_fiscal (
    id        bigserial PRIMARY KEY,
    periodo   char(7) NOT NULL CHECK (periodo ~ '^\d{4}-(0[1-9]|1[0-2])$'),
    clase     text NOT NULL CHECK (clase IN ('iva', 'retenciones', 'isr')),
    clave     text NOT NULL CHECK (btrim(clave) <> ''),
    decision  text NOT NULL CHECK (btrim(decision) <> ''),
    motivo    text NOT NULL CHECK (char_length(btrim(motivo)) >= 5),
    por       text NOT NULL CHECK (btrim(por) <> ''),
    rol       text NOT NULL,
    en        timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE INDEX resolucion_fiscal_clave ON resolucion_fiscal (periodo, clase, clave, id);
CREATE TRIGGER resolucion_fiscal_fijo BEFORE UPDATE OR DELETE ON resolucion_fiscal FOR EACH ROW EXECUTE FUNCTION f08_solo_se_agrega();
CREATE TRIGGER resolucion_fiscal_sin_vaciado BEFORE TRUNCATE ON resolucion_fiscal FOR EACH STATEMENT EXECUTE FUNCTION sin_vaciado();
