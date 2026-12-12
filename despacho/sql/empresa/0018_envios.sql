-- F10 · DIOT y contabilidad electrónica (biblia §3.1 N-09, N-10 · M14 · A25 · V-08 · V-09 · DEC-05).
-- El sistema arma los archivos (catálogo y balanza XML del Anexo 24, pólizas y auxiliares a requerimiento, DIOT de 54
-- campos) y los deja listos para que UNA PERSONA los presente fuera de la aplicación. Aquí queda cada archivo generado,
-- congelado con su huella, de qué cierre o papel salió, con qué esquema se validó y el acuse de la presentación humana.
-- Nada se envía, se firma ni se sella desde la aplicación (regla 10 · DEC-03).
-- Se ejecuta con search_path = esquema de la empresa.

-- ══════════════════════════════════════════════════════════════════ M03 · Tipo de tercero y de operación para la DIOT
-- «Se capturan una vez y se reutilizan.» Las claves válidas dependen de la versión del layout y viven con él (libro/diot.py).
ALTER TABLE tercero ADD COLUMN diot_tipo_tercero text CHECK (diot_tipo_tercero ~ '^[0-9]{2}$');
ALTER TABLE tercero ADD COLUMN diot_tipo_operacion text CHECK (diot_tipo_operacion ~ '^[0-9]{2}$');

-- Las decisiones del fiscalista sobre la DIOT (renglones sin tercero, comprobantes sin impuestos desglosados) se guardan
-- junto a las de los papeles.
ALTER TABLE resolucion_fiscal DROP CONSTRAINT resolucion_fiscal_clase_check;
ALTER TABLE resolucion_fiscal ADD CONSTRAINT resolucion_fiscal_clase_check CHECK (clase IN ('iva', 'retenciones', 'isr', 'diot'));

-- ══════════════════════════════════════════════════════════════════ F10 · Archivo generado para el SAT
-- generado → presentado (con su acuse) · generado|presentado → sustituido (una versión nueva: la anterior se conserva).
-- `variante` distingue los archivos a requerimiento (número de orden o de trámite); en los mensuales va vacía.
CREATE TABLE envio_sat (
    id                  bigserial PRIMARY KEY,
    periodo             char(7) NOT NULL REFERENCES periodo(anio_mes),
    clase               text NOT NULL CHECK (clase IN ('catalogo', 'balanza', 'polizas', 'auxiliar_cuentas', 'auxiliar_folios', 'diot')),
    variante            text NOT NULL DEFAULT '',
    version             integer NOT NULL CHECK (version >= 1),
    estado              text NOT NULL DEFAULT 'generado' CHECK (estado IN ('generado', 'presentado', 'sustituido')),
    tipo_envio          char(1) CHECK (tipo_envio IN ('N', 'C')),
    fecha_modificacion  date,
    solicitud           jsonb NOT NULL DEFAULT '{}'::jsonb,
    nombre_archivo      text NOT NULL CHECK (nombre_archivo ~ '^[A-Z0-9Ñ&_]+\.(xml|txt)$'),
    contenido           bytea NOT NULL,
    bytes               integer NOT NULL CHECK (bytes > 0),
    hash                char(64) NOT NULL CHECK (hash ~ '^[0-9a-f]{64}$'),
    esquema             text NOT NULL CHECK (btrim(esquema) <> ''),
    esquema_hash        char(64) NOT NULL CHECK (esquema_hash ~ '^[0-9a-f]{64}$'),
    origen              jsonb NOT NULL,
    cuadre              jsonb NOT NULL,
    resumen             jsonb NOT NULL DEFAULT '{}'::jsonb,
    motivo              text NOT NULL DEFAULT '',
    generado_por        text NOT NULL CHECK (btrim(generado_por) <> ''),
    generado_rol        text NOT NULL CHECK (generado_rol IN ('contador', 'fiscalista')),
    generado_en         timestamptz NOT NULL DEFAULT clock_timestamp(),
    UNIQUE (periodo, clase, variante, version),
    CHECK (bytes = octet_length(contenido)),
    CHECK ((clase = 'balanza') = (tipo_envio IS NOT NULL)),
    CHECK (tipo_envio IS DISTINCT FROM 'C' OR fecha_modificacion IS NOT NULL),
    CHECK ((clase IN ('polizas', 'auxiliar_cuentas', 'auxiliar_folios')) = (variante <> ''))
);
CREATE UNIQUE INDEX envio_sat_vigente ON envio_sat (periodo, clase, variante) WHERE estado <> 'sustituido';

-- ══════════════════════════════════════════════════════════════════ F10.4 · Acuse de la presentación humana
CREATE TABLE acuse_envio (
    id                  bigserial PRIMARY KEY,
    envio_id            bigint NOT NULL UNIQUE REFERENCES envio_sat(id),
    folio               text NOT NULL CHECK (btrim(folio) <> ''),
    fecha_presentacion  date NOT NULL,
    presento            text NOT NULL CHECK (btrim(presento) <> ''),
    fuente_id           bigint REFERENCES fuente_archivo(id),
    registrado_por      text NOT NULL CHECK (btrim(registrado_por) <> ''),
    registrado_en       timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE TRIGGER acuse_envio_fijo BEFORE UPDATE OR DELETE ON acuse_envio FOR EACH ROW EXECUTE FUNCTION f08_solo_se_agrega();
CREATE TRIGGER acuse_envio_sin_vaciado BEFORE TRUNCATE ON acuse_envio FOR EACH STATEMENT EXECUTE FUNCTION sin_vaciado();

CREATE FUNCTION envio_sat_control() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE hay boolean;
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'Un archivo generado para el SAT no se borra: se sustituye con una versión nueva' USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF TG_OP = 'INSERT' THEN
        IF NEW.estado <> 'generado' THEN
            RAISE EXCEPTION 'Un archivo para el SAT nace «generado»' USING ERRCODE = 'insufficient_privilege';
        END IF;
        IF NEW.hash <> encode(sha256(NEW.contenido), 'hex') THEN
            RAISE EXCEPTION 'La huella no corresponde al contenido del archivo' USING ERRCODE = 'insufficient_privilege';
        END IF;
        RETURN NEW;
    END IF;
    IF (NEW.periodo, NEW.clase, NEW.variante, NEW.version, NEW.tipo_envio, NEW.fecha_modificacion, NEW.solicitud, NEW.nombre_archivo, NEW.contenido,
        NEW.bytes, NEW.hash, NEW.esquema, NEW.esquema_hash, NEW.origen, NEW.cuadre, NEW.resumen, NEW.motivo, NEW.generado_por, NEW.generado_rol,
        NEW.generado_en)
       IS DISTINCT FROM
       (OLD.periodo, OLD.clase, OLD.variante, OLD.version, OLD.tipo_envio, OLD.fecha_modificacion, OLD.solicitud, OLD.nombre_archivo, OLD.contenido,
        OLD.bytes, OLD.hash, OLD.esquema, OLD.esquema_hash, OLD.origen, OLD.cuadre, OLD.resumen, OLD.motivo, OLD.generado_por, OLD.generado_rol,
        OLD.generado_en) THEN
        RAISE EXCEPTION 'Un archivo generado para el SAT no se edita: se genera una versión nueva' USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF OLD.estado = 'sustituido' OR NEW.estado = 'generado' THEN
        RAISE EXCEPTION 'El archivo no pasa de % a %', OLD.estado, NEW.estado USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF NEW.estado = 'presentado' THEN
        EXECUTE format('SELECT EXISTS (SELECT 1 FROM %I.acuse_envio WHERE envio_id = $1)', TG_TABLE_SCHEMA) INTO hay USING NEW.id;
        IF NOT hay THEN
            RAISE EXCEPTION '«Presentado» exige el acuse de la presentación' USING ERRCODE = 'insufficient_privilege';
        END IF;
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER envio_sat_control BEFORE INSERT OR UPDATE OR DELETE ON envio_sat FOR EACH ROW EXECUTE FUNCTION envio_sat_control();
CREATE TRIGGER envio_sat_sin_vaciado BEFORE TRUNCATE ON envio_sat FOR EACH STATEMENT EXECUTE FUNCTION sin_vaciado();
