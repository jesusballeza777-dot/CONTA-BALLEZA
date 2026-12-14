-- F13.6 · Mapeos de archivos que no son bancarios (cartera, almacén, vales), con versión. Los bancarios siguen en
-- mapeo_bancario. Una versión nueva no reescribe la anterior: lo ya leído conserva la versión con que se leyó.

CREATE TABLE mapeo_archivo (
    id               bigserial PRIMARY KEY,
    clave            text NOT NULL CHECK (clave ~ '^[a-z][a-z0-9_]*$'),
    tipo             text NOT NULL CHECK (tipo IN ('cartera', 'almacen', 'vales')),
    tercero_id       bigint REFERENCES tercero(id),
    version          integer NOT NULL CHECK (version >= 1),
    definicion       jsonb NOT NULL,
    fuente           text NOT NULL CHECK (btrim(fuente) <> ''),
    propuesta_ia_id  bigint REFERENCES propuesta_ia(id),     -- si la propuso AG-12
    aprobado_por     text NOT NULL CHECK (btrim(aprobado_por) <> ''),
    aprobado_en      timestamptz NOT NULL DEFAULT clock_timestamp(),
    UNIQUE (clave, version)
);
CREATE TRIGGER mapeo_archivo_fijo BEFORE UPDATE OR DELETE ON mapeo_archivo FOR EACH ROW EXECUTE FUNCTION f08_solo_se_agrega();
CREATE TRIGGER mapeo_archivo_sin_vaciado BEFORE TRUNCATE ON mapeo_archivo FOR EACH STATEMENT EXECUTE FUNCTION sin_vaciado();
