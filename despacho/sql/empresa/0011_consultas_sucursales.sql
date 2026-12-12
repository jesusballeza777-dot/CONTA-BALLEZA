-- F05 · Consultas, auxiliares y sucursales (biblia §11.6 · M09 · M11 · M35 · A22 · A29 · A40 · A49 · B-23)
-- Nada de esto es el diario: son filtros, dimensiones, reglas y eventos que rodean a la línea publicada.
-- La línea no se edita; su sucursal nace con la póliza (la escribe contabilizar()) y lo que llegó sin sucursal
-- se asigna después con un evento trazable cuya suma es el importe original (M35).

-- ══════════════════════════════════════════════════════════════════ F05.1 · Filtros guardables por rol (M09)
-- La empresa y el periodo NO se guardan: viajan en la ruta (A49, regla 3). Se guarda sólo la consulta.
CREATE TABLE filtro_guardado (
    id            bigserial PRIMARY KEY,
    pantalla      text NOT NULL CHECK (pantalla IN ('polizas', 'auxiliar')),
    rol           text NOT NULL CHECK (rol IN ('socio', 'contador', 'auxiliar', 'fiscalista', 'dueno')),
    nombre        text NOT NULL CHECK (btrim(nombre) <> '' AND length(nombre) <= 60),
    consulta      text NOT NULL CHECK (btrim(consulta) <> '' AND length(consulta) <= 600),
    creado_por    text NOT NULL,
    creado_en     timestamptz NOT NULL DEFAULT clock_timestamp(),
    retirado_por  text,
    retirado_en   timestamptz,
    CHECK ((retirado_por IS NULL) = (retirado_en IS NULL))
);
CREATE UNIQUE INDEX filtro_guardado_vigente ON filtro_guardado (pantalla, rol, lower(nombre)) WHERE retirado_en IS NULL;

CREATE FUNCTION filtro_guardado_control() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'Un filtro guardado no se borra: se retira' USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF OLD.retirado_en IS NOT NULL OR NEW.retirado_en IS NULL
       OR (to_jsonb(NEW) - 'retirado_por' - 'retirado_en') <> (to_jsonb(OLD) - 'retirado_por' - 'retirado_en') THEN
        RAISE EXCEPTION 'Un filtro guardado no se edita: se retira y se guarda otro' USING ERRCODE = 'insufficient_privilege';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER filtro_guardado_ctl BEFORE UPDATE OR DELETE ON filtro_guardado FOR EACH ROW EXECUTE FUNCTION filtro_guardado_control();

-- ══════════════════════════════════════════════════════════════════ F05.4 · Dimensiones (M35)
-- La sucursal es una dimensión de la línea, no otra empresa (A29). La columna «Sucursal» sólo aparece en la empresa
-- que activa la dimensión; lo anterior a `vigente_desde` no se pide asignar.
CREATE TABLE dimension (
    clave          text PRIMARY KEY CHECK (clave IN ('sucursal')),
    nombre         text NOT NULL,
    activa         boolean NOT NULL DEFAULT false,
    vigente_desde  date,
    activada_por   text,
    activada_en    timestamptz,
    CHECK (activa = (vigente_desde IS NOT NULL) AND activa = (activada_por IS NOT NULL) AND activa = (activada_en IS NOT NULL))
);
INSERT INTO dimension (clave, nombre) VALUES ('sucursal', 'Sucursal');
-- Una empresa que ya tenía más de una sucursal la usa desde su primera sucursal.
UPDATE dimension SET activa = true, vigente_desde = (SELECT min(vigente_desde) FROM sucursal), activada_por = 'migración 0011',
       activada_en = clock_timestamp()
WHERE clave = 'sucursal' AND (SELECT count(*) FROM sucursal) > 1;

CREATE FUNCTION dimension_control() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'Una dimensión no se borra' USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF OLD.activa OR NOT NEW.activa OR NEW.clave <> OLD.clave OR NEW.nombre <> OLD.nombre THEN
        RAISE EXCEPTION 'Una dimensión sólo se activa, una vez' USING ERRCODE = 'insufficient_privilege';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER dimension_ctl BEFORE UPDATE OR DELETE ON dimension FOR EACH ROW EXECUTE FUNCTION dimension_control();
CREATE TRIGGER dimension_sin_vaciado BEFORE TRUNCATE ON dimension FOR EACH STATEMENT EXECUTE FUNCTION sin_vaciado();

-- Lugar de expedición (código postal) de cada sucursal: con él, una factura EMITIDA hereda su sucursal del propio CFDI.
ALTER TABLE sucursal ADD COLUMN lugar_expedicion text CHECK (lugar_expedicion ~ '^[0-9]{5}$');
-- Dato del XML (LugarExpedicion). NULL en lo registrado antes de F05: ahí la sucursal la dice una persona.
ALTER TABLE documento_fiscal ADD COLUMN lugar_expedicion text;

-- Sucursal de un documento dicha por una persona (el gasto de una sola sucursal, la venta sin lugar reconocible).
-- La propuesta se prepara de nuevo con ella; una póliza ya publicada no cambia: ahí aplica «Por asignar».
CREATE TABLE documento_sucursal (
    id            bigserial PRIMARY KEY,
    documento_id  bigint NOT NULL REFERENCES documento_fiscal(id),
    sucursal      text REFERENCES sucursal(codigo),               -- NULL = se retira la que se había dicho
    motivo        text NOT NULL CHECK (btrim(motivo) <> ''),
    asignado_por  text NOT NULL,
    asignado_en   timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE INDEX documento_sucursal_doc ON documento_sucursal (documento_id, id);
CREATE TRIGGER documento_sucursal_inmutable BEFORE UPDATE OR DELETE ON documento_sucursal FOR EACH ROW EXECUTE FUNCTION publicado_inmutable();

-- ══════════════════════════════════════════════════════════════════ Reglas de reparto con vigencia (A29)
-- Un gasto compartido se reparte entre sucursales por porcentajes aprobados por el contador. La regla vale para una
-- cuenta de resultados y, si se indica, sólo para los documentos de un tercero. Cambiarla es otra regla con su fecha:
-- la anterior cierra su vigencia el día previo y lo ya publicado no se mueve.
CREATE TABLE regla_reparto (
    id             bigserial PRIMARY KEY,
    cuenta         text NOT NULL REFERENCES cuenta(codigo),
    tercero_id     bigint REFERENCES tercero(id),
    vigente_desde  date NOT NULL,
    vigente_hasta  date,
    estado         text NOT NULL DEFAULT 'propuesta' CHECK (estado IN ('propuesta', 'aprobada', 'descartada')),
    motivo         text NOT NULL CHECK (btrim(motivo) <> ''),         -- contrato, metros cuadrados, política del cliente
    propuesta_por  text NOT NULL,
    propuesta_en   timestamptz NOT NULL DEFAULT clock_timestamp(),
    decidida_por   text,
    decidida_en    timestamptz,
    CHECK (vigente_hasta IS NULL OR vigente_hasta >= vigente_desde),
    CHECK ((estado = 'propuesta') = (decidida_por IS NULL) AND (decidida_por IS NULL) = (decidida_en IS NULL))
);
CREATE INDEX regla_reparto_cuenta ON regla_reparto (cuenta, vigente_desde);

CREATE TABLE regla_reparto_parte (
    regla_id    bigint NOT NULL REFERENCES regla_reparto(id),
    sucursal    text NOT NULL REFERENCES sucursal(codigo),
    porcentaje  numeric(7,4) NOT NULL CHECK (porcentaje > 0 AND porcentaje <= 100),
    PRIMARY KEY (regla_id, sucursal)
);

CREATE FUNCTION regla_reparto_control() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE suma numeric;
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'Una regla de reparto no se borra: se descarta o se cierra su vigencia' USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF TG_OP = 'INSERT' THEN
        IF NEW.estado <> 'propuesta' THEN
            RAISE EXCEPTION 'Una regla de reparto nace propuesta: la aprueba el contador' USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END IF;
    -- Lo que la regla dice no cambia en su sitio. Sólo se decide (una vez) y, ya aprobada, se cierra su vigencia.
    IF (to_jsonb(NEW) - 'estado' - 'decidida_por' - 'decidida_en' - 'vigente_hasta')
       <> (to_jsonb(OLD) - 'estado' - 'decidida_por' - 'decidida_en' - 'vigente_hasta') THEN
        RAISE EXCEPTION 'La regla de reparto % no se edita: se propone otra con su vigencia', OLD.id USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF NEW.estado <> OLD.estado THEN
        IF OLD.estado <> 'propuesta' THEN
            RAISE EXCEPTION 'Una regla de reparto % no pasa a %', OLD.estado, NEW.estado USING ERRCODE = 'check_violation';
        END IF;
        EXECUTE format('SELECT coalesce(sum(porcentaje), 0) FROM %I.regla_reparto_parte WHERE regla_id = $1', TG_TABLE_SCHEMA)
            INTO suma USING NEW.id;
        IF NEW.estado = 'aprobada' AND suma <> 100 THEN
            RAISE EXCEPTION 'Los porcentajes de la regla de reparto % no suman 100', NEW.id USING ERRCODE = 'check_violation';
        END IF;
    ELSIF OLD.estado <> 'aprobada' OR OLD.vigente_hasta IS NOT NULL OR NEW.vigente_hasta IS NULL THEN
        RAISE EXCEPTION 'La vigencia de una regla de reparto sólo se cierra, una vez y ya aprobada' USING ERRCODE = 'insufficient_privilege';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER regla_reparto_ctl BEFORE INSERT OR UPDATE OR DELETE ON regla_reparto FOR EACH ROW EXECUTE FUNCTION regla_reparto_control();
CREATE TRIGGER regla_reparto_sin_vaciado BEFORE TRUNCATE ON regla_reparto FOR EACH STATEMENT EXECUTE FUNCTION sin_vaciado();

-- Las partes se escriben con la propuesta y no cambian después de decidida la regla.
CREATE FUNCTION regla_reparto_parte_control() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE est text;
BEGIN
    IF TG_OP = 'INSERT' THEN
        EXECUTE format('SELECT estado FROM %I.regla_reparto WHERE id = $1', TG_TABLE_SCHEMA) INTO est USING NEW.regla_id;
    END IF;
    IF TG_OP <> 'INSERT' OR est <> 'propuesta' THEN
        RAISE EXCEPTION 'Las partes de una regla de reparto no se editan: se propone otra regla' USING ERRCODE = 'insufficient_privilege';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER regla_reparto_parte_ctl BEFORE INSERT OR UPDATE OR DELETE ON regla_reparto_parte
    FOR EACH ROW EXECUTE FUNCTION regla_reparto_parte_control();

-- ══════════════════════════════════════════════════════════════════ «Por asignar» (M35)
-- Una línea de resultados publicada sin sucursal queda «Por asignar» con responsable. Se asigna con un evento que
-- reparte TODO su importe: Σ asignaciones = importe original. Cambiar de opinión anula el evento y registra otro.
CREATE TABLE asignacion_dimension (
    id             bigserial PRIMARY KEY,
    linea_id       bigint NOT NULL REFERENCES poliza_linea(id),
    motivo         text NOT NULL CHECK (btrim(motivo) <> ''),
    regla_id       bigint REFERENCES regla_reparto(id),             -- si se repartió con una regla aprobada
    asignado_por   text NOT NULL,
    asignado_en    timestamptz NOT NULL DEFAULT clock_timestamp(),
    anulada_por    text,
    anulada_en     timestamptz,
    motivo_anulacion text,
    CHECK ((anulada_por IS NULL) = (anulada_en IS NULL) AND (anulada_por IS NULL) = (motivo_anulacion IS NULL))
);
CREATE UNIQUE INDEX asignacion_dimension_vigente ON asignacion_dimension (linea_id) WHERE anulada_en IS NULL;

CREATE TABLE asignacion_dimension_parte (
    asignacion_id  bigint NOT NULL REFERENCES asignacion_dimension(id),
    sucursal       text NOT NULL REFERENCES sucursal(codigo),
    importe        numeric(18,2) NOT NULL CHECK (importe > 0),      -- en el sentido de la línea (cargo o abono)
    PRIMARY KEY (asignacion_id, sucursal)
);

CREATE FUNCTION asignacion_dimension_control() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'Una asignación de sucursal no se borra: se anula con motivo' USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF OLD.anulada_en IS NOT NULL OR NEW.anulada_en IS NULL
       OR (to_jsonb(NEW) - 'anulada_por' - 'anulada_en' - 'motivo_anulacion') <> (to_jsonb(OLD) - 'anulada_por' - 'anulada_en' - 'motivo_anulacion') THEN
        RAISE EXCEPTION 'Una asignación de sucursal no se edita: se anula y se registra otra' USING ERRCODE = 'insufficient_privilege';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER asignacion_dimension_ctl BEFORE UPDATE OR DELETE ON asignacion_dimension FOR EACH ROW EXECUTE FUNCTION asignacion_dimension_control();
CREATE TRIGGER asignacion_dimension_sin_vaciado BEFORE TRUNCATE ON asignacion_dimension FOR EACH STATEMENT EXECUTE FUNCTION sin_vaciado();
CREATE TRIGGER asignacion_dimension_parte_inmutable BEFORE UPDATE OR DELETE ON asignacion_dimension_parte
    FOR EACH ROW EXECUTE FUNCTION publicado_inmutable();

-- Σ asignaciones = importe original: se comprueba al terminar la transacción que registra el evento.
CREATE FUNCTION asignacion_dimension_suma() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE a bigint; original numeric(18,2); suma numeric(18,2); sin_suc boolean;
BEGIN
    IF TG_TABLE_NAME = 'asignacion_dimension' THEN a := NEW.id; ELSE a := NEW.asignacion_id; END IF;
    EXECUTE format('SELECT l.debe + l.haber, l.sucursal IS NULL FROM %1$I.asignacion_dimension x '
                   'JOIN %1$I.poliza_linea l ON l.id = x.linea_id WHERE x.id = $1', TG_TABLE_SCHEMA) INTO original, sin_suc USING a;
    EXECUTE format('SELECT coalesce(sum(importe), 0) FROM %I.asignacion_dimension_parte WHERE asignacion_id = $1', TG_TABLE_SCHEMA)
        INTO suma USING a;
    IF NOT sin_suc THEN
        RAISE EXCEPTION 'La línea ya nació con sucursal: no se asigna otra vez' USING ERRCODE = 'check_violation';
    END IF;
    IF suma <> original THEN
        RAISE EXCEPTION 'Σ asignaciones (%) ≠ importe original de la línea (%)', suma, original USING ERRCODE = 'check_violation';
    END IF;
    RETURN NULL;
END $$;
CREATE CONSTRAINT TRIGGER asignacion_dimension_cuadra AFTER INSERT ON asignacion_dimension
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION asignacion_dimension_suma();
CREATE CONSTRAINT TRIGGER asignacion_dimension_parte_cuadra AFTER INSERT ON asignacion_dimension_parte
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION asignacion_dimension_suma();

-- Responsable de una línea «Por asignar». Por omisión es quien validó la póliza; el contador puede nombrar a otro.
CREATE TABLE responsable_dimension (
    id            bigserial PRIMARY KEY,
    linea_id      bigint NOT NULL REFERENCES poliza_linea(id),
    responsable   text NOT NULL CHECK (btrim(responsable) <> ''),
    nombrado_por  text NOT NULL,
    nombrado_en   timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE INDEX responsable_dimension_linea ON responsable_dimension (linea_id, id);
CREATE TRIGGER responsable_dimension_inmutable BEFORE UPDATE OR DELETE ON responsable_dimension FOR EACH ROW EXECUTE FUNCTION publicado_inmutable();

-- ══════════════════════════════════════════════════════════════════ F05.3 · Medición del recorrido (A22, A40)
-- «De la cifra al soporte en ≤ 4 clics y 60 s» es una meta por MEDIR con una persona real, no por suponer. El sistema
-- sólo cuenta: quién midió, de dónde partió, cuántas pantallas abrió y cuánto tardó en llegar al XML o al renglón bancario.
CREATE TABLE medicion_recorrido (
    id          bigserial PRIMARY KEY,
    usuario     text NOT NULL,
    rol         text NOT NULL,
    origen      text NOT NULL,                                   -- pantalla y cifra de donde parte
    inicio_en   timestamptz NOT NULL DEFAULT clock_timestamp(),
    clics       integer NOT NULL DEFAULT 0 CHECK (clics >= 0),
    pasos       jsonb NOT NULL DEFAULT '[]'::jsonb,
    estado      text NOT NULL DEFAULT 'en_curso' CHECK (estado IN ('en_curso', 'terminada', 'abandonada')),
    destino     text CHECK (destino IN ('xml', 'banco')),
    fin_en      timestamptz,
    segundos    numeric(9,1) CHECK (segundos >= 0),
    CHECK ((estado = 'en_curso') = (fin_en IS NULL)),
    CHECK ((estado = 'terminada') = (destino IS NOT NULL) AND (estado = 'terminada') = (segundos IS NOT NULL))
);
CREATE UNIQUE INDEX medicion_recorrido_en_curso ON medicion_recorrido (usuario) WHERE estado = 'en_curso';

CREATE FUNCTION medicion_recorrido_control() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' OR OLD.estado <> 'en_curso'
       OR (NEW.usuario, NEW.rol, NEW.origen, NEW.inicio_en) IS DISTINCT FROM (OLD.usuario, OLD.rol, OLD.origen, OLD.inicio_en)
       OR NEW.clics < OLD.clics THEN
        RAISE EXCEPTION 'Una medición registrada no se edita ni se borra' USING ERRCODE = 'insufficient_privilege';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER medicion_recorrido_ctl BEFORE UPDATE OR DELETE ON medicion_recorrido FOR EACH ROW EXECUTE FUNCTION medicion_recorrido_control();

-- Metas del recorrido: parámetros con fuente y vigencia, no constantes del código.
INSERT INTO parametro (clave, valor, fuente, vigente_desde, definido_por) VALUES
    ('recorrido.meta_clics', '4', 'Plan Maestro V6 · F05 criterio de cierre: de la cifra al soporte en 4 clics o menos (meta por medir).',
     '2020-01-01', 'plantilla'),
    ('recorrido.meta_segundos', '60', 'Plan Maestro V6 · F05 criterio de cierre: de la cifra al soporte en 60 segundos (meta por medir).',
     '2020-01-01', 'plantilla')
ON CONFLICT DO NOTHING;
