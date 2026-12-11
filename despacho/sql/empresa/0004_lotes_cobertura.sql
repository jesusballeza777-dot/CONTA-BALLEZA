-- F02 · CFDI en lote y cobertura diaria (M04, A42, A15, B-20).
-- Lotes (ZIP) con reintento sin duplicar, metadatos del SAT, cobertura por día y sentido, relaciones entre
-- comprobantes (REP, notas, sustituciones), cancelación posterior y hallazgos. Nada de esto mueve saldos.

-- Los metadatos del SAT llegan como texto (.txt).
ALTER TABLE fuente_archivo DROP CONSTRAINT fuente_archivo_tipo_check;
ALTER TABLE fuente_archivo ADD CONSTRAINT fuente_archivo_tipo_check
    CHECK (tipo IN ('xml', 'zip', 'pdf', 'csv', 'xlsx', 'txt', 'otro'));

-- ══════════════════════════════════════════════════════════════════ F02.1 / F02.5 · Lote
-- Un renglón por intento de carga de un ZIP. Cada XML se procesa en su propia transacción junto con su renglón
-- de detalle y el contador del lote: si el proceso se corta, lo hecho queda hecho y el lote dice hasta dónde llegó.
-- Volver a cargar el mismo ZIP crea el intento siguiente y reconoce lo ya registrado (laboratorio F9).
CREATE TABLE ingesta_lote (
    id           bigserial PRIMARY KEY,
    nombre       text NOT NULL,
    huella       char(64) NOT NULL CHECK (huella ~ '^[0-9a-f]{64}$'),
    tamano       bigint NOT NULL CHECK (tamano >= 0),
    fuente_id    bigint REFERENCES fuente_archivo(id),     -- el ZIP como original; NULL si no terminó o traía XML ajenos
    intento      integer NOT NULL DEFAULT 1 CHECK (intento >= 1),
    total        integer NOT NULL CHECK (total >= 0),
    procesados   integer NOT NULL DEFAULT 0,
    nuevos       integer NOT NULL DEFAULT 0,
    duplicados   integer NOT NULL DEFAULT 0,
    rechazados   integer NOT NULL DEFAULT 0,
    estado       text NOT NULL DEFAULT 'en_proceso' CHECK (estado IN ('en_proceso', 'completo', 'interrumpido')),
    nota         text NOT NULL DEFAULT '',
    iniciado_por text NOT NULL,
    iniciado_en  timestamptz NOT NULL DEFAULT now(),
    terminado_en timestamptz,
    UNIQUE (huella, intento),
    CHECK (procesados = nuevos + duplicados + rechazados AND procesados <= total),
    CHECK (estado <> 'completo' OR procesados = total)
);

CREATE FUNCTION ingesta_lote_control() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'Un lote de carga no se borra' USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF OLD.estado <> 'en_proceso' THEN
        RAISE EXCEPTION 'El lote % ya terminó (%): no se modifica', OLD.id, OLD.estado USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF (NEW.nombre, NEW.huella, NEW.tamano, NEW.intento, NEW.total, NEW.iniciado_por, NEW.iniciado_en)
       IS DISTINCT FROM (OLD.nombre, OLD.huella, OLD.tamano, OLD.intento, OLD.total, OLD.iniciado_por, OLD.iniciado_en) THEN
        RAISE EXCEPTION 'La identidad del lote % no se edita', OLD.id USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF NEW.procesados < OLD.procesados OR NEW.nuevos < OLD.nuevos OR NEW.duplicados < OLD.duplicados OR NEW.rechazados < OLD.rechazados THEN
        RAISE EXCEPTION 'Los contadores del lote % sólo avanzan', OLD.id USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF OLD.fuente_id IS NOT NULL AND NEW.fuente_id IS DISTINCT FROM OLD.fuente_id THEN
        RAISE EXCEPTION 'El original del lote % no se cambia', OLD.id USING ERRCODE = 'insufficient_privilege';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER ingesta_lote_control BEFORE UPDATE OR DELETE ON ingesta_lote
    FOR EACH ROW EXECUTE FUNCTION ingesta_lote_control();

CREATE TABLE ingesta_lote_item (
    id           bigserial PRIMARY KEY,
    lote_id      bigint NOT NULL REFERENCES ingesta_lote(id),
    orden        integer NOT NULL CHECK (orden >= 1),
    nombre       text NOT NULL,
    huella       char(64) NOT NULL CHECK (huella ~ '^[0-9a-f]{64}$'),
    resultado    text NOT NULL CHECK (resultado IN ('nuevo', 'duplicado', 'rechazado')),
    codigo       text NOT NULL DEFAULT '',
    mensaje      text NOT NULL DEFAULT '',
    documento_id bigint REFERENCES documento_fiscal(id),
    UNIQUE (lote_id, orden)
);
CREATE TRIGGER ingesta_lote_item_inmutable BEFORE UPDATE OR DELETE ON ingesta_lote_item
    FOR EACH ROW EXECUTE FUNCTION publicado_inmutable();

ALTER TABLE ingesta_rechazo ADD COLUMN lote_id bigint REFERENCES ingesta_lote(id);

-- Cada vez que un comprobante ya registrado vuelve a llegar («duplicado, 0 efectos»). Alimenta la columna
-- «Duplicados» de la cobertura.
CREATE TABLE documento_recarga (
    id             bigserial PRIMARY KEY,
    documento_id   bigint NOT NULL REFERENCES documento_fiscal(id),
    nombre         text NOT NULL,
    huella         char(64) NOT NULL CHECK (huella ~ '^[0-9a-f]{64}$'),
    difiere        boolean NOT NULL DEFAULT false,          -- el archivo no es idéntico al original registrado
    lote_id        bigint REFERENCES ingesta_lote(id),
    registrado_por text NOT NULL,
    registrado_en  timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX documento_recarga_documento ON documento_recarga (documento_id);
CREATE TRIGGER documento_recarga_inmutable BEFORE UPDATE OR DELETE ON documento_recarga
    FOR EACH ROW EXECUTE FUNCTION publicado_inmutable();

-- ══════════════════════════════════════════════════════════════════ F02.1 · Metadatos del SAT
-- Una carga = un archivo de metadatos, un sentido y el rango de fechas de emisión que la persona declara que
-- cubre la descarga. Ese rango es lo que permite decir «Sin movimientos» (metadatos en cero) y no «Sin datos».
CREATE TABLE metadato_carga (
    id             bigserial PRIMARY KEY,
    fuente_id      bigint NOT NULL REFERENCES fuente_archivo(id),
    sentido        text NOT NULL CHECK (sentido IN ('emitido', 'recibido')),
    desde          date NOT NULL,
    hasta          date NOT NULL,
    filas          integer NOT NULL CHECK (filas >= 0),
    nuevos         integer NOT NULL DEFAULT 0,
    cancelaciones  integer NOT NULL DEFAULT 0,               -- cambios de vigente a cancelado que trajo esta carga
    discrepancias  integer NOT NULL DEFAULT 0,               -- filas que contradicen lo ya registrado (se conserva lo anterior)
    registrado_por text NOT NULL,
    registrado_en  timestamptz NOT NULL DEFAULT now(),
    CHECK (hasta >= desde),
    UNIQUE (fuente_id, sentido, desde, hasta)
);
CREATE INDEX metadato_carga_rango ON metadato_carga (sentido, desde, hasta);
CREATE TRIGGER metadato_carga_inmutable BEFORE UPDATE OR DELETE ON metadato_carga
    FOR EACH ROW EXECUTE FUNCTION publicado_inmutable();

CREATE TABLE cfdi_metadato (
    id                   bigserial PRIMARY KEY,
    uuid                 uuid NOT NULL,
    sentido              text NOT NULL CHECK (sentido IN ('emitido', 'recibido')),
    emisor_rfc           text NOT NULL,
    emisor_nombre        text NOT NULL DEFAULT '',
    receptor_rfc         text NOT NULL,
    receptor_nombre      text NOT NULL DEFAULT '',
    rfc_pac              text NOT NULL DEFAULT '',
    fecha_emision        timestamp NOT NULL,                 -- hora local del emisor, como viene
    dia                  date NOT NULL,                      -- fecha de emisión: el día de cobertura
    fecha_certificacion  timestamp,
    monto                numeric(18,2) NOT NULL,
    efecto               text NOT NULL DEFAULT '' CHECK (efecto IN ('', 'I', 'E', 'P', 'N', 'T')),
    estatus              text NOT NULL CHECK (estatus IN ('vigente', 'cancelado')),
    fecha_cancelacion    timestamp,
    carga_id             bigint NOT NULL REFERENCES metadato_carga(id),    -- la primera carga que lo trajo
    cancelacion_carga_id bigint REFERENCES metadato_carga(id),             -- la carga que lo trajo cancelado
    UNIQUE (uuid, sentido)
);
CREATE INDEX cfdi_metadato_dia ON cfdi_metadato (sentido, dia);
ALTER TABLE cfdi_metadato ADD CONSTRAINT cfdi_metadato_dia_emision CHECK (dia = fecha_emision::date);

-- Un metadato registrado sólo cambia de vigente a cancelado, una vez.
CREATE FUNCTION cfdi_metadato_control() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'Un metadato registrado no se borra' USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF (to_jsonb(NEW) - ARRAY['estatus', 'fecha_cancelacion', 'cancelacion_carga_id'])
       IS DISTINCT FROM (to_jsonb(OLD) - ARRAY['estatus', 'fecha_cancelacion', 'cancelacion_carga_id']) THEN
        RAISE EXCEPTION 'Los metadatos del comprobante % no se editan', OLD.uuid USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF NOT (OLD.estatus = 'vigente' AND NEW.estatus = 'cancelado') THEN
        RAISE EXCEPTION 'El comprobante % sólo puede pasar de vigente a cancelado', OLD.uuid USING ERRCODE = 'insufficient_privilege';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER cfdi_metadato_control BEFORE UPDATE OR DELETE ON cfdi_metadato
    FOR EACH ROW EXECUTE FUNCTION cfdi_metadato_control();

-- ══════════════════════════════════════════════════════════════════ F02.4 · Cancelación posterior
ALTER TABLE documento_fiscal ADD COLUMN cancelado_en timestamp;
ALTER TABLE documento_fiscal ADD COLUMN cancelacion_carga_id bigint REFERENCES metadato_carga(id);

-- Los hechos del comprobante no se editan ni se borran. Puede completarse el tercero y, una sola vez,
-- registrarse su cancelación en el SAT (vigente → cancelado, sin regreso).
CREATE OR REPLACE FUNCTION documento_fiscal_hechos() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'Un documento fiscal registrado no se borra' USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF (to_jsonb(NEW) - ARRAY['tercero_id', 'estado_sat', 'cancelado_en', 'cancelacion_carga_id'])
       IS DISTINCT FROM (to_jsonb(OLD) - ARRAY['tercero_id', 'estado_sat', 'cancelado_en', 'cancelacion_carga_id']) THEN
        RAISE EXCEPTION 'Los datos del comprobante % no se editan', OLD.uuid USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF (NEW.estado_sat, NEW.cancelado_en, NEW.cancelacion_carga_id) IS DISTINCT FROM (OLD.estado_sat, OLD.cancelado_en, OLD.cancelacion_carga_id)
       AND NOT (OLD.estado_sat = 'vigente' AND NEW.estado_sat = 'cancelado') THEN
        RAISE EXCEPTION 'La cancelación del comprobante % no se revierte ni se edita', OLD.uuid USING ERRCODE = 'insufficient_privilege';
    END IF;
    RETURN NEW;
END $$;

-- ══════════════════════════════════════════════════════════════════ F02.3 · Relaciones (A15)
-- Lo que un comprobante dice de otro: un REP (Pagos 2.0) paga una factura, una nota la disminuye, un CFDI
-- sustituye a otro. Si el destino todavía no llega, la relación queda «pendiente de vinculación» (destino_id
-- NULL) y se vincula cuando llega, aunque sea en otra carga.
CREATE TABLE documento_relacion (
    id            bigserial PRIMARY KEY,
    origen_id     bigint NOT NULL REFERENCES documento_fiscal(id),       -- el comprobante que declara la relación
    tipo          text NOT NULL CHECK (tipo IN ('pago', 'nota', 'sustitucion', 'otra')),
    clave_sat     text NOT NULL DEFAULT '',                               -- TipoRelacion del CFDI (01…09); vacío en pagos
    ordinal       integer NOT NULL DEFAULT 1 CHECK (ordinal >= 1),
    uuid_destino  uuid NOT NULL,
    destino_id    bigint REFERENCES documento_fiscal(id),
    datos         jsonb NOT NULL DEFAULT '{}'::jsonb,                     -- pago: parcialidad, saldo anterior, pagado, insoluto
    registrada_en timestamptz NOT NULL DEFAULT now(),
    vinculada_en  timestamptz,
    UNIQUE (origen_id, tipo, uuid_destino, ordinal),
    CHECK ((destino_id IS NULL) = (vinculada_en IS NULL))
);
CREATE INDEX documento_relacion_pendiente ON documento_relacion (uuid_destino) WHERE destino_id IS NULL;
CREATE INDEX documento_relacion_destino ON documento_relacion (destino_id);

CREATE FUNCTION documento_relacion_control() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'Una relación entre comprobantes no se borra' USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF (to_jsonb(NEW) - ARRAY['destino_id', 'vinculada_en']) IS DISTINCT FROM (to_jsonb(OLD) - ARRAY['destino_id', 'vinculada_en'])
       OR OLD.destino_id IS NOT NULL THEN
        RAISE EXCEPTION 'La relación % sólo puede vincularse una vez con su destino', OLD.id USING ERRCODE = 'insufficient_privilege';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER documento_relacion_control BEFORE UPDATE OR DELETE ON documento_relacion
    FOR EACH ROW EXECUTE FUNCTION documento_relacion_control();

-- ══════════════════════════════════════════════════════════════════ Hallazgo (mínimo; el recorrido A08 es F07)
-- Un hecho que una persona debe decidir. La clave lo hace idempotente: el mismo hecho no abre dos hallazgos.
CREATE TABLE hallazgo (
    id           bigserial PRIMARY KEY,
    clave        text NOT NULL UNIQUE,
    tipo         text NOT NULL,
    severidad    text NOT NULL DEFAULT 'alta' CHECK (severidad IN ('alta', 'media', 'baja')),
    titulo       text NOT NULL,
    detalle      jsonb NOT NULL DEFAULT '{}'::jsonb,
    documento_id bigint REFERENCES documento_fiscal(id),
    poliza_id    bigint REFERENCES poliza(id),
    estado       text NOT NULL DEFAULT 'abierto' CHECK (estado IN ('abierto', 'confirmado', 'descartado', 'resuelto')),
    creado_por   text NOT NULL,
    creado_en    timestamptz NOT NULL DEFAULT now()
);
CREATE FUNCTION hallazgo_control() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'Un hallazgo no se borra: se descarta con motivo o se resuelve' USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF (to_jsonb(NEW) - 'estado') IS DISTINCT FROM (to_jsonb(OLD) - 'estado') THEN
        RAISE EXCEPTION 'El contenido del hallazgo % no se edita', OLD.id USING ERRCODE = 'insufficient_privilege';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER hallazgo_control BEFORE UPDATE OR DELETE ON hallazgo
    FOR EACH ROW EXECUTE FUNCTION hallazgo_control();

-- ══════════════════════════════════════════════════════════════════ F02.2 · Cobertura por día y sentido
-- Resultado guardado del cruce entre metadatos y XML registrados. Se recalcula desde las tablas de arriba
-- (libro/cobertura.py); un día sin renglón es «Sin datos» o «Día inhábil» según el calendario.
CREATE TABLE cobertura_dia (
    fecha          date NOT NULL,
    sentido        text NOT NULL CHECK (sentido IN ('emitido', 'recibido')),
    estado         text NOT NULL CHECK (estado IN ('sin_datos', 'sin_movimientos', 'inhabil', 'parcial', 'completo')),
    con_metadatos  boolean NOT NULL,
    esperados      integer NOT NULL DEFAULT 0,
    encontrados    integer NOT NULL DEFAULT 0,
    faltantes      integer NOT NULL DEFAULT 0,
    cancelados     integer NOT NULL DEFAULT 0,
    duplicados     integer NOT NULL DEFAULT 0,
    sin_metadato   integer NOT NULL DEFAULT 0,               -- XML registrados que los metadatos del día no traen
    actualizado_en timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (fecha, sentido)
);
