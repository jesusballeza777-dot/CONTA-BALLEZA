-- F13.5 · Lector de documentos AG-11 (N-03). La lectura de un documento no estructurado (ticket, estado en PDF, acuse,
-- reporte de almacén, relación de vales) es una propuesta: nada llega al libro hasta que una persona la acepta o la corrige,
-- con la huella de lo que vio. El original queda intacto como fuente.

CREATE TABLE lectura_documento (
    id                bigserial PRIMARY KEY,
    insumo_id         bigint NOT NULL REFERENCES insumo(id),
    tipo              text NOT NULL CHECK (tipo IN ('clasificar_insumo', 'estado_bancario', 'ticket', 'acuse_sat', 'reporte_almacen',
                                                    'relacion_vales')),
    propuesta_ia_id   bigint REFERENCES propuesta_ia(id),
    datos             jsonb NOT NULL DEFAULT '{}'::jsonb,   -- lo que se leyó (y verificó) o, si se descartó, nada
    cuadra            boolean NOT NULL,
    estado            text NOT NULL DEFAULT 'propuesta' CHECK (estado IN ('propuesta', 'aceptada', 'corregida', 'descartada')),
    motivo            text NOT NULL DEFAULT '',
    datos_confirmados jsonb,                                -- lo que la persona aceptó o corrigió
    huella_vista      char(64),                             -- huella de lo que la persona tenía enfrente al decidir
    decidida_por      text,
    decidida_en       timestamptz,
    creado_por        text NOT NULL CHECK (btrim(creado_por) <> ''),
    creado_en         timestamptz NOT NULL DEFAULT clock_timestamp(),
    CHECK ((decidida_por IS NULL) = (decidida_en IS NULL)),
    CHECK (estado NOT IN ('aceptada', 'corregida') OR (decidida_por IS NOT NULL AND huella_vista IS NOT NULL AND datos_confirmados IS NOT NULL)),
    CHECK (estado <> 'descartada' OR btrim(motivo) <> ''),
    CHECK (estado <> 'aceptada' OR cuadra)                  -- sólo se acepta tal cual lo que cuadra; lo demás se corrige
);
CREATE INDEX lectura_documento_insumo ON lectura_documento (insumo_id, id);

CREATE FUNCTION lectura_control() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'Una lectura no se borra' USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF OLD.estado <> 'propuesta'
       OR (to_jsonb(NEW) - 'estado' - 'motivo' - 'datos_confirmados' - 'huella_vista' - 'decidida_por' - 'decidida_en')
          <> (to_jsonb(OLD) - 'estado' - 'motivo' - 'datos_confirmados' - 'huella_vista' - 'decidida_por' - 'decidida_en') THEN
        RAISE EXCEPTION 'La lectura % sólo recibe, una vez, la decisión de una persona', OLD.id USING ERRCODE = 'insufficient_privilege';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER lectura_control BEFORE UPDATE OR DELETE ON lectura_documento FOR EACH ROW EXECUTE FUNCTION lectura_control();
CREATE TRIGGER lectura_sin_vaciado BEFORE TRUNCATE ON lectura_documento FOR EACH STATEMENT EXECUTE FUNCTION sin_vaciado();
