-- F01V · Primera factura de punta a punta: documento fiscal (M04 mínimo), propuesta (M06 mínimo)
-- y las cuentas de función con que se arma la provisión. Se ejecuta con search_path = esquema de la empresa.
--
-- Nada de esto es el diario: un documento registrado o una propuesta preparada no mueven saldos.
-- La propuesta sólo llega al diario cuando una persona la valida y contabilizar() la publica (regla 1).

-- ══════════════════════════════════════════════════════════════════ Cuentas de función
-- Qué cuenta usa la preparación automática para cada función contable («ventas con IVA 0.160000»,
-- «IVA trasladado no cobrado»). Vive aquí y no en el código: la define el contador y lleva versión.
CREATE TABLE cuenta_funcion (
    funcion       text PRIMARY KEY CHECK (funcion ~ '^[a-z0-9_.]+$'),
    cuenta        text NOT NULL REFERENCES cuenta(codigo),
    version       integer NOT NULL DEFAULT 1 CHECK (version >= 1),
    fuente        text NOT NULL CHECK (btrim(fuente) <> ''),     -- plantilla, decisión del contador…
    definida_por  text NOT NULL,
    definida_en   timestamptz NOT NULL DEFAULT now()
);

CREATE FUNCTION cuenta_funcion_control() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'Una cuenta de función no se borra: se redefine con una versión nueva' USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM cuenta c WHERE c.codigo = NEW.cuenta AND c.afectable AND c.estado = 'activa') THEN
        RAISE EXCEPTION 'La cuenta % no es afectable o está inactiva', NEW.cuenta USING ERRCODE = 'check_violation';
    END IF;
    IF TG_OP = 'UPDATE' AND (NEW.funcion <> OLD.funcion OR NEW.version <> OLD.version + 1) THEN
        RAISE EXCEPTION 'Cada cambio de una cuenta de función sube su versión en uno' USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER cuenta_funcion_ctl BEFORE INSERT OR UPDATE OR DELETE ON cuenta_funcion
    FOR EACH ROW EXECUTE FUNCTION cuenta_funcion_control();

-- ══════════════════════════════════════════════════════════════════ M04 · Documento fiscal
-- Un CFDI se registra una sola vez por (uuid, rol). El rol es el papel del RFC de la empresa en el
-- comprobante: «emitido» si es el emisor, «recibido» si es el receptor.
CREATE TABLE documento_fiscal (
    id               bigserial PRIMARY KEY,
    uuid             uuid NOT NULL,
    rol              text NOT NULL CHECK (rol IN ('emitido', 'recibido')),
    tipo             text NOT NULL CHECK (tipo IN ('I', 'E', 'P', 'T', 'N')),
    version          text NOT NULL,
    serie            text NOT NULL DEFAULT '',
    folio            text NOT NULL DEFAULT '',
    referencia       text NOT NULL CHECK (btrim(referencia) <> ''),      -- V-001: como lo nombra la persona
    fecha_emision    timestamp NOT NULL,                                 -- hora local del lugar de expedición, como viene
    fecha_timbrado   timestamp,
    fecha_economica  date NOT NULL,                                      -- = fecha de emisión salvo regla aprobada (M04)
    emisor_rfc       text NOT NULL,
    emisor_nombre    text NOT NULL DEFAULT '',
    receptor_rfc     text NOT NULL,
    receptor_nombre  text NOT NULL DEFAULT '',
    uso_cfdi         text NOT NULL DEFAULT '',
    metodo_pago      text CHECK (metodo_pago IN ('PUE', 'PPD')),
    forma_pago       text NOT NULL DEFAULT '',
    moneda           char(3) NOT NULL,
    tipo_cambio      numeric(18,6),
    subtotal         numeric(18,2) NOT NULL,
    descuento        numeric(18,2) NOT NULL DEFAULT 0,
    total            numeric(18,2) NOT NULL,
    iva_trasladado   numeric(18,2) NOT NULL DEFAULT 0,
    iva_retenido     numeric(18,2) NOT NULL DEFAULT 0,
    isr_retenido     numeric(18,2) NOT NULL DEFAULT 0,
    impuestos        jsonb NOT NULL DEFAULT '{}'::jsonb,                 -- traslados y retenciones como vienen
    conceptos        jsonb NOT NULL DEFAULT '[]'::jsonb,
    relacionados     jsonb NOT NULL DEFAULT '[]'::jsonb,                 -- CfdiRelacionados y pagos, como vienen
    estado_sat       text NOT NULL DEFAULT 'vigente' CHECK (estado_sat IN ('vigente', 'cancelado')),
    tercero_id       bigint REFERENCES tercero(id),
    fuente_id        bigint NOT NULL REFERENCES fuente_archivo(id),      -- el original inmutable (F00)
    registrado_por   text NOT NULL,
    registrado_en    timestamptz NOT NULL DEFAULT now(),
    UNIQUE (uuid, rol)
);
CREATE INDEX documento_fiscal_fecha ON documento_fiscal (fecha_economica, rol);
CREATE INDEX documento_fiscal_tercero ON documento_fiscal (tercero_id);

-- Los hechos del comprobante no se editan ni se borran. Sólo puede completarse el tercero.
CREATE FUNCTION documento_fiscal_hechos() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'Un documento fiscal registrado no se borra' USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF (to_jsonb(NEW) - 'tercero_id') IS DISTINCT FROM (to_jsonb(OLD) - 'tercero_id') THEN
        RAISE EXCEPTION 'Los datos del comprobante % no se editan', OLD.uuid USING ERRCODE = 'insufficient_privilege';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER documento_fiscal_inmutable BEFORE UPDATE OR DELETE ON documento_fiscal
    FOR EACH ROW EXECUTE FUNCTION documento_fiscal_hechos();

-- Lo que la ingesta aisló y por qué (ING-RFC, ING-XML…). El archivo ajeno no entra al almacén de la empresa:
-- queda su nombre, su huella y el motivo. «Lo que falta se ve» (regla 7).
CREATE TABLE ingesta_rechazo (
    id             bigserial PRIMARY KEY,
    nombre         text NOT NULL,
    huella         char(64) NOT NULL CHECK (huella ~ '^[0-9a-f]{64}$'),
    codigo         text NOT NULL CHECK (codigo ~ '^ING-[A-Z]+$'),
    mensaje        text NOT NULL,
    contenedor_id  bigint REFERENCES fuente_archivo(id),                 -- el ZIP en que venía (F02)
    registrado_por text NOT NULL,
    registrado_en  timestamptz NOT NULL DEFAULT now()
);
CREATE TRIGGER ingesta_rechazo_inmutable BEFORE UPDATE OR DELETE ON ingesta_rechazo
    FOR EACH ROW EXECUTE FUNCTION publicado_inmutable();

-- ══════════════════════════════════════════════════════════════════ M06 · Propuesta
-- Un borrador por evento económico, con la huella exacta de lo que se le muestra a la persona (C12).
-- Si el origen o la regla cambian, la propuesta vigente queda obsoleta y nace la versión siguiente.
-- La versión es de la propuesta; el evento económico (tipo, origen) es el mismo y se publica una sola vez (C05).
CREATE TABLE propuesta (
    id             bigserial PRIMARY KEY,
    documento_id   bigint REFERENCES documento_fiscal(id),
    evento_tipo    text NOT NULL,
    evento_origen  text NOT NULL,
    version        integer NOT NULL DEFAULT 1 CHECK (version >= 1),
    clave_idem     text NOT NULL,
    hash           char(64) NOT NULL CHECK (hash ~ '^[0-9a-f]{64}$'),
    contenido      jsonb NOT NULL,                                        -- la propuesta tal como la recibe contabilizar()
    regla_version  text NOT NULL,
    referencia     text NOT NULL,
    fecha          date NOT NULL,
    total          numeric(18,2) NOT NULL,
    estado         text NOT NULL DEFAULT 'preparada'
                   CHECK (estado IN ('preparada', 'en_revision', 'devuelta', 'obsoleta', 'validada')),
    pendiente      text NOT NULL DEFAULT '',                              -- qué dato falta para poder validarla
    error          text NOT NULL DEFAULT '',                              -- último rechazo de contabilizar(), con su código
    motivo         text NOT NULL DEFAULT '',                              -- por qué quedó obsoleta
    poliza_id      bigint REFERENCES poliza(id),
    preparada_por  text NOT NULL,
    preparada_en   timestamptz NOT NULL DEFAULT now(),
    decidida_por   text,
    decidida_en    timestamptz,
    UNIQUE (evento_tipo, evento_origen, version),
    CHECK ((estado = 'validada') = (poliza_id IS NOT NULL))
);
CREATE INDEX propuesta_clave ON propuesta (clave_idem);
CREATE INDEX propuesta_fecha ON propuesta (fecha, estado);
CREATE INDEX propuesta_documento ON propuesta (documento_id);

CREATE FUNCTION propuesta_control() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'Una propuesta no se borra: queda validada u obsoleta' USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF TG_OP = 'INSERT' THEN
        IF NEW.estado NOT IN ('preparada') THEN
            RAISE EXCEPTION 'Una propuesta nace preparada' USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END IF;
    IF OLD.estado IN ('validada', 'obsoleta') THEN
        RAISE EXCEPTION 'La propuesta % v% ya está %: no se modifica', OLD.referencia, OLD.version, OLD.estado
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    -- Lo que la persona ve no cambia en su sitio: un cambio de origen o de regla es otra versión.
    IF (NEW.documento_id, NEW.evento_tipo, NEW.evento_origen, NEW.version, NEW.clave_idem, NEW.hash, NEW.contenido,
        NEW.regla_version, NEW.referencia, NEW.fecha, NEW.total, NEW.pendiente, NEW.preparada_por, NEW.preparada_en)
       IS DISTINCT FROM
       (OLD.documento_id, OLD.evento_tipo, OLD.evento_origen, OLD.version, OLD.clave_idem, OLD.hash, OLD.contenido,
        OLD.regla_version, OLD.referencia, OLD.fecha, OLD.total, OLD.pendiente, OLD.preparada_por, OLD.preparada_en) THEN
        RAISE EXCEPTION 'El contenido de la propuesta % v% no se edita: se prepara una versión nueva', OLD.referencia, OLD.version
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    -- «Validada» sólo es verdad si existe la póliza publicada con esa misma clave y esa misma huella.
    IF NEW.estado = 'validada' AND NOT EXISTS (
            SELECT 1 FROM poliza p WHERE p.id = NEW.poliza_id AND p.clave_idem = NEW.clave_idem AND p.huella_propuesta = NEW.hash) THEN
        RAISE EXCEPTION 'La propuesta % sólo queda validada con su póliza publicada', OLD.referencia USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER propuesta_ctl BEFORE INSERT OR UPDATE OR DELETE ON propuesta
    FOR EACH ROW EXECUTE FUNCTION propuesta_control();

-- Una sola propuesta viva por evento económico: las anteriores quedan obsoletas.
CREATE UNIQUE INDEX propuesta_vigente ON propuesta (evento_tipo, evento_origen) WHERE estado <> 'obsoleta';
