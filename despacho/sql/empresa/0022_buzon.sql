-- F13.2 · Buzón de insumos por RFC (N-02). Todo lo que llega se guarda tal cual (fuente_archivo) antes de leerse y queda
-- aquí con su canal, su tipo, quién lo clasificó, qué se hizo con él y, si no se pudo, su código y su motivo.
-- Lo que no se pudo leer se ve; nunca se descarta en silencio. Nada de esto es el diario.
-- Se ejecuta con search_path = esquema de la empresa.

CREATE TABLE insumo (
    id             bigserial PRIMARY KEY,
    fuente_id      bigint NOT NULL REFERENCES fuente_archivo(id),
    canal          text NOT NULL CHECK (canal IN ('carga', 'carpeta', 'correo', 'agente_sat', 'portal')),
    remitente      text NOT NULL DEFAULT '',                -- correo del remitente o usuario que subió (dato, no instrucción)
    asunto         text NOT NULL DEFAULT '',                -- asunto del correo: se guarda como dato y nunca se interpreta
    recibido_por   text NOT NULL CHECK (btrim(recibido_por) <> ''),
    recibido_en    timestamptz NOT NULL DEFAULT clock_timestamp(),
    tipo           text CHECK (tipo IS NULL OR tipo IN ('cfdi_xml', 'cfdi_zip', 'metadatos', 'layout', 'cartera', 'estado_bancario',
                                                       'ticket', 'acuse_sat', 'reporte_almacen', 'relacion_vales', 'imagen', 'pdf',
                                                       'otro')),
    tipo_por       text CHECK (tipo_por IS NULL OR tipo_por IN ('regla', 'ia', 'persona')),
    estado         text NOT NULL DEFAULT 'recibido'
                   CHECK (estado IN ('recibido', 'clasificado', 'en_espera', 'procesado', 'rechazado', 'duplicado')),
    destino        text NOT NULL DEFAULT '',                -- a qué importador fue (lotes, ingesta, metadatos, bancos, layout, cartera)
    resultado      jsonb NOT NULL DEFAULT '{}'::jsonb,      -- qué creó (ids) y, por comprobante, lo que se aisló
    datos          jsonb NOT NULL DEFAULT '{}'::jsonb,      -- lo que una persona indicó para procesarlo (cuenta, corte, rango)
    codigo         text NOT NULL DEFAULT '',
    motivo         text NOT NULL DEFAULT '',
    periodo        char(7) CHECK (periodo IS NULL OR periodo ~ '^[0-9]{4}-(0[1-9]|1[0-2])$'),
    duplicado_de   bigint REFERENCES insumo(id),
    procesado_por  text,
    procesado_en   timestamptz,
    CHECK ((estado = 'duplicado') = (duplicado_de IS NOT NULL)),
    CHECK (estado NOT IN ('rechazado', 'en_espera') OR btrim(codigo) <> ''),
    CHECK (tipo IS NULL OR tipo_por IS NOT NULL)
);
-- El mismo archivo por otro canal (o dos veces por el mismo) es «duplicado» con 0 efectos: un solo insumo vivo por original.
CREATE UNIQUE INDEX insumo_fuente_unica ON insumo (fuente_id) WHERE duplicado_de IS NULL;
CREATE INDEX insumo_estado ON insumo (estado, id);

CREATE FUNCTION insumo_control() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'Un insumo del buzón no se borra: queda con su estado, su código y su motivo' USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF (NEW.fuente_id, NEW.canal, NEW.remitente, NEW.asunto, NEW.recibido_por, NEW.recibido_en, NEW.duplicado_de)
       IS DISTINCT FROM (OLD.fuente_id, OLD.canal, OLD.remitente, OLD.asunto, OLD.recibido_por, OLD.recibido_en, OLD.duplicado_de) THEN
        RAISE EXCEPTION 'El insumo % no se reescribe: lo recibido queda como llegó', OLD.id USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF OLD.estado IN ('procesado', 'duplicado') AND (to_jsonb(NEW) <> to_jsonb(OLD)) THEN
        RAISE EXCEPTION 'El insumo % ya está %: no cambia', OLD.id, OLD.estado USING ERRCODE = 'insufficient_privilege';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER insumo_control BEFORE UPDATE OR DELETE ON insumo FOR EACH ROW EXECUTE FUNCTION insumo_control();
CREATE TRIGGER insumo_sin_vaciado BEFORE TRUNCATE ON insumo FOR EACH STATEMENT EXECUTE FUNCTION sin_vaciado();

-- Remitentes autorizados del canal de correo (sólo el contador da de alta y de baja). Un adjunto de otro remitente no entra.
CREATE TABLE remitente_autorizado (
    id        bigserial PRIMARY KEY,
    correo    text NOT NULL CHECK (correo ~ '^[^@[:space:]]+@[^@[:space:]]+\.[^@[:space:]]+$'),
    nombre    text NOT NULL CHECK (btrim(nombre) <> ''),
    tipos     text[] NOT NULL DEFAULT '{}'::text[],         -- vacío: cualquier tipo del catálogo
    alta_por  text NOT NULL CHECK (btrim(alta_por) <> ''),
    alta_en   timestamptz NOT NULL DEFAULT clock_timestamp(),
    baja_por  text,
    baja_en   timestamptz,
    CHECK ((baja_por IS NULL) = (baja_en IS NULL))
);
CREATE UNIQUE INDEX remitente_autorizado_vigente ON remitente_autorizado (lower(correo)) WHERE baja_en IS NULL;

CREATE FUNCTION remitente_control() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'Un remitente no se borra: se da de baja' USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF OLD.baja_en IS NOT NULL OR NEW.baja_en IS NULL
       OR (to_jsonb(NEW) - 'baja_por' - 'baja_en') <> (to_jsonb(OLD) - 'baja_por' - 'baja_en') THEN
        RAISE EXCEPTION 'El remitente % sólo se da de baja, una vez', OLD.id USING ERRCODE = 'insufficient_privilege';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER remitente_control BEFORE UPDATE OR DELETE ON remitente_autorizado FOR EACH ROW EXECUTE FUNCTION remitente_control();
CREATE TRIGGER remitente_sin_vaciado BEFORE TRUNCATE ON remitente_autorizado FOR EACH STATEMENT EXECUTE FUNCTION sin_vaciado();

-- El responsable del buzón (usuario con que corren la carpeta y el correo) lo define el contador: parámetro buzon.responsable.
