-- F03 · Propuestas y clasificación (M06, M20, A43, B-16, DEC-33, DEC-14, RQ-20, RQ-21, V-24)
--
-- Nada de esto es el diario. Una regla, una clasificación o una corrección preparan propuestas; sólo
-- contabilizar() publica, una póliza por decisión humana (reglas 1 y 2).

-- ══════════════════════════════════════════════════════════════════ M20 · Reglas de clasificación
-- Una regla dice a qué cuenta va un concepto. Nace en borrador (la propone el auxiliar al corregir o el
-- contador al cargar los criterios del despacho) y sólo clasifica cuando el contador la aprueba.
--   N1 · alcance «rfc» (siempre este RFC) o «rfc_clave» (este RFC + ClaveProdServ)
--   N3 · alcance «clave» (ClaveProdServ exacta, 8 dígitos)
--   N4 · alcance «criterio» (criterio del despacho: prefijo de ClaveProdServ de 2, 4 o 6 dígitos y/o UsoCFDI)
-- Estados: borrador → aprobada vN → suspendida (tres correcciones seguidas, V-24) · reemplazada · descartada.
CREATE TABLE regla_clasificacion (
    id              bigserial PRIMARY KEY,
    nivel           text NOT NULL CHECK (nivel IN ('N1', 'N3', 'N4')),
    alcance         text NOT NULL CHECK (alcance IN ('rfc', 'rfc_clave', 'clave', 'criterio')),
    rfc             text NOT NULL DEFAULT '',
    clave_prod_serv text NOT NULL DEFAULT '',
    uso_cfdi        text NOT NULL DEFAULT '',
    cuenta          text NOT NULL REFERENCES cuenta(codigo),
    version         integer NOT NULL DEFAULT 1 CHECK (version >= 1),
    estado          text NOT NULL DEFAULT 'borrador'
                    CHECK (estado IN ('borrador', 'aprobada', 'suspendida', 'reemplazada', 'descartada')),
    vigente_desde   date,
    vigente_hasta   date,
    fuente          text NOT NULL CHECK (btrim(fuente) <> ''),
    origen_documento_id bigint REFERENCES documento_fiscal(id),
    propuesta_por   text NOT NULL,
    propuesta_en    timestamptz NOT NULL DEFAULT now(),
    aprobada_por    text,
    aprobada_en     timestamptz,
    decidida_por    text,                                                  -- quién la suspendió, reemplazó o descartó
    decidida_en     timestamptz,
    motivo          text NOT NULL DEFAULT '',
    CHECK ((nivel = 'N1') = (alcance IN ('rfc', 'rfc_clave'))),
    CHECK ((nivel = 'N3') = (alcance = 'clave')),
    CHECK ((nivel = 'N4') = (alcance = 'criterio')),
    CHECK ((alcance IN ('rfc', 'rfc_clave')) = (rfc <> '')),
    CHECK (alcance <> 'rfc' OR (clave_prod_serv = '' AND uso_cfdi = '')),
    CHECK (alcance NOT IN ('rfc_clave', 'clave') OR (clave_prod_serv ~ '^[0-9]{8}$' AND uso_cfdi = '')),
    CHECK (alcance <> 'criterio' OR ((clave_prod_serv ~ '^([0-9]{2}|[0-9]{4}|[0-9]{6})$' OR clave_prod_serv = '')
                                     AND (clave_prod_serv <> '' OR uso_cfdi <> ''))),
    CHECK (estado IN ('borrador', 'descartada') OR (aprobada_por IS NOT NULL AND aprobada_en IS NOT NULL AND vigente_desde IS NOT NULL)),
    CHECK (vigente_hasta IS NULL OR vigente_desde IS NULL OR vigente_hasta >= vigente_desde)
);
-- Una sola regla en uso y un solo borrador por llave.
CREATE UNIQUE INDEX regla_en_uso ON regla_clasificacion (alcance, rfc, clave_prod_serv, uso_cfdi)
    WHERE estado IN ('aprobada', 'suspendida');
CREATE UNIQUE INDEX regla_borrador ON regla_clasificacion (alcance, rfc, clave_prod_serv, uso_cfdi) WHERE estado = 'borrador';
CREATE UNIQUE INDEX regla_version_unica ON regla_clasificacion (alcance, rfc, clave_prod_serv, uso_cfdi, version)
    WHERE estado <> 'descartada';

CREATE FUNCTION regla_control() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'Una regla de clasificación no se borra: se reemplaza, se suspende o se descarta'
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF TG_OP = 'INSERT' THEN
        IF NEW.estado <> 'borrador' THEN
            RAISE EXCEPTION 'Una regla nace en borrador: la aprueba el contador' USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END IF;
    -- Lo que la regla dice no cambia en su sitio: otra cuenta es otra versión.
    IF (NEW.nivel, NEW.alcance, NEW.rfc, NEW.clave_prod_serv, NEW.uso_cfdi, NEW.cuenta, NEW.version, NEW.fuente,
        NEW.origen_documento_id, NEW.propuesta_por, NEW.propuesta_en)
       IS DISTINCT FROM
       (OLD.nivel, OLD.alcance, OLD.rfc, OLD.clave_prod_serv, OLD.uso_cfdi, OLD.cuenta, OLD.version, OLD.fuente,
        OLD.origen_documento_id, OLD.propuesta_por, OLD.propuesta_en) THEN
        RAISE EXCEPTION 'La regla % v% no se edita: se propone una versión nueva', OLD.id, OLD.version
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF NEW.estado <> OLD.estado AND NOT (
           (OLD.estado = 'borrador' AND NEW.estado IN ('aprobada', 'descartada'))
        OR (OLD.estado = 'aprobada' AND NEW.estado IN ('suspendida', 'reemplazada'))
        OR (OLD.estado = 'suspendida' AND NEW.estado IN ('aprobada', 'reemplazada'))) THEN
        RAISE EXCEPTION 'Una regla % no pasa a %', OLD.estado, NEW.estado USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER regla_ctl BEFORE INSERT OR UPDATE OR DELETE ON regla_clasificacion
    FOR EACH ROW EXECUTE FUNCTION regla_control();
CREATE TRIGGER regla_sin_vaciado BEFORE TRUNCATE ON regla_clasificacion FOR EACH STATEMENT EXECUTE FUNCTION sin_vaciado();

-- ══════════════════════════════════════════════════════════════════ RQ-21 · Clasificación de cada concepto
-- Por qué cada concepto de una propuesta va a su cuenta: nivel, razón, evidencia y versión de la regla.
-- Se escribe junto con la propuesta y no se edita: otra clasificación es otra versión de la propuesta.
CREATE TABLE clasificacion_linea (
    id              bigserial PRIMARY KEY,
    propuesta_id    bigint NOT NULL REFERENCES propuesta(id),
    renglon         integer NOT NULL CHECK (renglon >= 0),                 -- posición del concepto en el XML
    clave_prod_serv text NOT NULL DEFAULT '',
    descripcion     text NOT NULL DEFAULT '',                              -- dato del XML, nunca instrucción (V-41)
    importe         numeric(18,2) NOT NULL,
    cuenta          text REFERENCES cuenta(codigo),                        -- NULL = por clasificar
    cuenta_propia   text REFERENCES cuenta(codigo),                        -- la suya antes de agruparse (DEC-14)
    nivel           text NOT NULL CHECK (nivel IN ('N1', 'N2', 'N3', 'N4', 'N6', 'MANUAL')),
    razon           text NOT NULL CHECK (btrim(razon) <> ''),
    evidencia       jsonb NOT NULL DEFAULT '{}'::jsonb,
    regla_id        bigint REFERENCES regla_clasificacion(id),
    regla_version   integer,
    variante        boolean NOT NULL DEFAULT false,
    agrupada        boolean NOT NULL DEFAULT false,
    UNIQUE (propuesta_id, renglon),
    CHECK ((nivel = 'N6') = (cuenta IS NULL)),
    CHECK ((regla_id IS NULL) = (regla_version IS NULL))
);
CREATE INDEX clasificacion_regla ON clasificacion_linea (regla_id);
CREATE TRIGGER clasificacion_linea_inmutable BEFORE UPDATE OR DELETE ON clasificacion_linea
    FOR EACH ROW EXECUTE FUNCTION publicado_inmutable();
CREATE TRIGGER clasificacion_linea_sin_vaciado BEFORE TRUNCATE ON clasificacion_linea FOR EACH STATEMENT EXECUTE FUNCTION sin_vaciado();

-- ══════════════════════════════════════════════════════════════════ F03.4 · Correcciones
-- La persona cambia la cuenta de un concepto: «sólo esta factura», «siempre este RFC» o «este RFC + ClaveProdServ».
-- La corrección manda en ese documento; las dos últimas además proponen una regla en borrador.
CREATE TABLE correccion_clasificacion (
    id              bigserial PRIMARY KEY,
    documento_id    bigint NOT NULL REFERENCES documento_fiscal(id),
    renglon         integer NOT NULL CHECK (renglon >= 0),
    propuesta_id    bigint NOT NULL REFERENCES propuesta(id),              -- la versión que la persona corrigió
    cuenta_antes    text,
    nivel_antes     text NOT NULL DEFAULT '',
    regla_antes_id  bigint REFERENCES regla_clasificacion(id),
    cuenta          text NOT NULL REFERENCES cuenta(codigo),
    alcance         text NOT NULL CHECK (alcance IN ('factura', 'rfc', 'rfc_clave')),
    regla_propuesta_id bigint REFERENCES regla_clasificacion(id),
    corregida_por   text NOT NULL,
    corregida_en    timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE INDEX correccion_documento ON correccion_clasificacion (documento_id, renglon, id);
CREATE INDEX correccion_regla ON correccion_clasificacion (regla_antes_id);
CREATE TRIGGER correccion_inmutable BEFORE UPDATE OR DELETE ON correccion_clasificacion
    FOR EACH ROW EXECUTE FUNCTION publicado_inmutable();
CREATE TRIGGER correccion_sin_vaciado BEFORE TRUNCATE ON correccion_clasificacion FOR EACH STATEMENT EXECUTE FUNCTION sin_vaciado();

-- ══════════════════════════════════════════════════════════════════ DEC-14 · Política de conceptos pequeños
-- Sólo se agrupa un concepto pequeño si el contador aprobó la política y el agrupado no cambia IVA, costo,
-- activo, sucursal ni naturaleza. El tope lo fija el contador con su fuente: no vive en el código.
CREATE TABLE politica_agrupacion (
    id            bigserial PRIMARY KEY,
    version       integer NOT NULL UNIQUE CHECK (version >= 1),
    tope          numeric(18,2) NOT NULL CHECK (tope > 0),
    estado        text NOT NULL DEFAULT 'aprobada' CHECK (estado IN ('aprobada', 'retirada')),
    fuente        text NOT NULL CHECK (btrim(fuente) <> ''),
    aprobada_por  text NOT NULL,
    aprobada_en   timestamptz NOT NULL DEFAULT now(),
    retirada_por  text,
    retirada_en   timestamptz
);
CREATE UNIQUE INDEX politica_vigente ON politica_agrupacion ((true)) WHERE estado = 'aprobada';
CREATE FUNCTION politica_control() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'Una política aprobada no se borra: se retira' USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF (NEW.version, NEW.tope, NEW.fuente, NEW.aprobada_por, NEW.aprobada_en)
       IS DISTINCT FROM (OLD.version, OLD.tope, OLD.fuente, OLD.aprobada_por, OLD.aprobada_en)
       OR OLD.estado = 'retirada' THEN
        RAISE EXCEPTION 'La política v% no se edita: se aprueba una versión nueva', OLD.version USING ERRCODE = 'insufficient_privilege';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER politica_ctl BEFORE UPDATE OR DELETE ON politica_agrupacion FOR EACH ROW EXECUTE FUNCTION politica_control();

-- ══════════════════════════════════════════════════════════════════ B-16 · Aclaración (Alt+A)
-- El auxiliar pide una aclaración sobre una propuesta: queda «en revisión» hasta que el contador responde
-- («devuelta»). Va ligada al evento económico, no a la versión, para sobrevivir a una nueva preparación.
CREATE TABLE aclaracion (
    id             bigserial PRIMARY KEY,
    evento_tipo    text NOT NULL,
    evento_origen  text NOT NULL,
    documento_id   bigint REFERENCES documento_fiscal(id),
    propuesta_id   bigint NOT NULL REFERENCES propuesta(id),
    referencia     text NOT NULL,
    pregunta       text NOT NULL CHECK (length(btrim(pregunta)) >= 5),
    pedida_por     text NOT NULL,
    pedida_en      timestamptz NOT NULL DEFAULT now(),
    respuesta      text,
    respondida_por text,
    respondida_en  timestamptz,
    CHECK ((respuesta IS NULL) = (respondida_por IS NULL) AND (respuesta IS NULL) = (respondida_en IS NULL)),
    CHECK (respuesta IS NULL OR length(btrim(respuesta)) >= 2)
);
CREATE UNIQUE INDEX aclaracion_abierta ON aclaracion (evento_tipo, evento_origen) WHERE respondida_en IS NULL;
CREATE FUNCTION aclaracion_control() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'Una aclaración no se borra' USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF OLD.respondida_en IS NOT NULL
       OR (NEW.evento_tipo, NEW.evento_origen, NEW.documento_id, NEW.propuesta_id, NEW.referencia, NEW.pregunta, NEW.pedida_por, NEW.pedida_en)
          IS DISTINCT FROM
          (OLD.evento_tipo, OLD.evento_origen, OLD.documento_id, OLD.propuesta_id, OLD.referencia, OLD.pregunta, OLD.pedida_por, OLD.pedida_en) THEN
        RAISE EXCEPTION 'La aclaración de % no se edita: sólo se responde una vez', OLD.referencia USING ERRCODE = 'insufficient_privilege';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER aclaracion_ctl BEFORE UPDATE OR DELETE ON aclaracion FOR EACH ROW EXECUTE FUNCTION aclaracion_control();
CREATE TRIGGER aclaracion_sin_vaciado BEFORE TRUNCATE ON aclaracion FOR EACH STATEMENT EXECUTE FUNCTION sin_vaciado();

-- ══════════════════════════════════════════════════════════════════ M06 · Lote de preparación y tiempo por ficha
-- Preparar no autoriza: el lote sólo cuenta cuántos borradores dejó listos.
CREATE TABLE lote_preparacion (
    id              bigserial PRIMARY KEY,
    iniciado_por    text NOT NULL,
    iniciado_en     timestamptz NOT NULL DEFAULT now(),
    documentos      integer NOT NULL DEFAULT 0,
    nuevas          integer NOT NULL DEFAULT 0,
    sin_cambio      integer NOT NULL DEFAULT 0,
    listas          integer NOT NULL DEFAULT 0,
    por_clasificar  integer NOT NULL DEFAULT 0,
    requieren_dato  integer NOT NULL DEFAULT 0
);
CREATE TRIGGER lote_preparacion_inmutable BEFORE UPDATE OR DELETE ON lote_preparacion
    FOR EACH ROW EXECUTE FUNCTION publicado_inmutable();

-- Cuánto tarda una persona en decidir una ficha: desde que se le muestra hasta que valida, corrige o pregunta.
CREATE TABLE revision_tiempo (
    id            bigserial PRIMARY KEY,
    propuesta_id  bigint NOT NULL REFERENCES propuesta(id),
    usuario       text NOT NULL,
    abierta_en    timestamptz NOT NULL,
    cerrada_en    timestamptz NOT NULL DEFAULT now(),
    segundos      integer NOT NULL CHECK (segundos >= 0),
    resultado     text NOT NULL CHECK (resultado IN ('validada', 'rechazo', 'correccion', 'aclaracion')),
    CHECK (cerrada_en >= abierta_en)
);
CREATE INDEX revision_tiempo_dia ON revision_tiempo (cerrada_en, usuario);
CREATE TRIGGER revision_tiempo_inmutable BEFORE UPDATE OR DELETE ON revision_tiempo
    FOR EACH ROW EXECUTE FUNCTION publicado_inmutable();

-- ══════════════════════════════════════════════════════════════════ DEC-33 · Orden de la cola
-- La confianza ordena, nunca autoriza: exposición = (1 − límite inferior de Wilson al 95 %) × importe.
-- Son datos de presentación de una propuesta viva: se recalculan sin cambiar lo que la persona valida.
ALTER TABLE propuesta ADD COLUMN nivel text NOT NULL DEFAULT 'N1'
    CHECK (nivel IN ('N1', 'N2', 'N3', 'N4', 'N6', 'MANUAL'));
ALTER TABLE propuesta ADD COLUMN evidencia_k integer NOT NULL DEFAULT 0 CHECK (evidencia_k >= 0);
ALTER TABLE propuesta ADD COLUMN evidencia_n integer NOT NULL DEFAULT 0 CHECK (evidencia_n >= evidencia_k);
ALTER TABLE propuesta ADD COLUMN confianza numeric(7,4) NOT NULL DEFAULT 0 CHECK (confianza >= 0 AND confianza <= 1);
ALTER TABLE propuesta ADD COLUMN exposicion numeric(18,2) NOT NULL DEFAULT 0 CHECK (exposicion >= 0);
ALTER TABLE propuesta DISABLE TRIGGER propuesta_ctl;
UPDATE propuesta SET exposicion = total;
ALTER TABLE propuesta ENABLE TRIGGER propuesta_ctl;
CREATE INDEX propuesta_cola ON propuesta (estado, exposicion DESC);
