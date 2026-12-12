-- F08 · Agentes de IA en modo observación (biblia §13 · M08 · M30 · A09 · A28 · A53 · DEC-21 · RQ-18 · RQ-26 · RQ-39 ·
-- V-25 · V-26 · V-41). Los agentes proponen, explican y vigilan; ninguno escribe el diario. Aquí sólo queda el registro de
-- lo que cada uno leyó, lo que respondió el modelo, si pasó la verificación y lo que decidió la persona. Con la IA apagada
-- estas tablas no se tocan y todo lo demás funciona igual. Se ejecuta con search_path = esquema de la empresa.

CREATE FUNCTION f08_solo_se_agrega() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'Este registro no se edita ni se borra (% en %): queda como se escribió', TG_OP, TG_TABLE_NAME
        USING ERRCODE = 'insufficient_privilege';
END $$;

-- ══════════════════════════════════════════════════════════════════ F08.5 · Evaluación contra casos ya dictaminados
-- Antes de activar un agente se mide; si su calidad cae, se suspende. Los umbrales con que se juzgó quedan en el renglón.
CREATE TABLE evaluacion (
    id              bigserial PRIMARY KEY,
    agente          text NOT NULL CHECK (agente ~ '^AG-(0[1-9]|10)$'),
    conjunto        text NOT NULL CHECK (btrim(conjunto) <> ''),
    modelo          text NOT NULL,
    prompt_version  text NOT NULL,
    casos           integer NOT NULL CHECK (casos >= 0),
    respondidos     integer NOT NULL CHECK (respondidos BETWEEN 0 AND casos),
    aciertos        integer NOT NULL CHECK (aciertos BETWEEN 0 AND respondidos),
    resultado       jsonb NOT NULL,
    umbrales        jsonb NOT NULL,
    aprobada        boolean NOT NULL,
    creado_por      text NOT NULL CHECK (btrim(creado_por) <> ''),
    creado_en       timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE INDEX evaluacion_agente ON evaluacion (agente, id);
CREATE TRIGGER evaluacion_fijo BEFORE UPDATE OR DELETE ON evaluacion FOR EACH ROW EXECUTE FUNCTION f08_solo_se_agrega();
CREATE TRIGGER evaluacion_sin_vaciado BEFORE TRUNCATE ON evaluacion FOR EACH STATEMENT EXECUTE FUNCTION sin_vaciado();

-- ══════════════════════════════════════════════════════════════════ M30 · Estado de cada agente en la empresa
-- Observación → Sugerencia activa → Suspendido. Sin renglones, el agente está en observación. Pasa a «activa» sólo con
-- una evaluación aprobada del mismo agente (§13.5); el último renglón manda y ninguno se borra.
CREATE TABLE agente_estado (
    id             bigserial PRIMARY KEY,
    agente         text NOT NULL CHECK (agente ~ '^AG-(0[1-9]|10)$'),
    estado         text NOT NULL CHECK (estado IN ('observacion', 'activa', 'suspendido')),
    motivo         text NOT NULL CHECK (btrim(motivo) <> ''),
    evaluacion_id  bigint REFERENCES evaluacion(id),
    por            text NOT NULL CHECK (btrim(por) <> ''),
    rol            text NOT NULL,
    en             timestamptz NOT NULL DEFAULT clock_timestamp(),
    CHECK (estado <> 'activa' OR evaluacion_id IS NOT NULL)
);
CREATE INDEX agente_estado_agente ON agente_estado (agente, id);

CREATE FUNCTION agente_estado_control() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE previo text; ev record;
BEGIN
    IF TG_OP <> 'INSERT' THEN
        RAISE EXCEPTION 'El estado de un agente no se edita ni se borra: se agrega el cambio' USING ERRCODE = 'insufficient_privilege';
    END IF;
    EXECUTE format('SELECT estado FROM %I.agente_estado WHERE agente = $1 ORDER BY id DESC LIMIT 1', TG_TABLE_SCHEMA)
        INTO previo USING NEW.agente;
    previo := coalesce(previo, 'observacion');
    IF previo = NEW.estado OR (previo = 'suspendido' AND NEW.estado = 'activa') THEN
        RAISE EXCEPTION 'El agente % no pasa de % a %', NEW.agente, previo, NEW.estado USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF NEW.estado = 'activa' THEN
        EXECUTE format('SELECT agente, aprobada FROM %I.evaluacion WHERE id = $1', TG_TABLE_SCHEMA) INTO ev USING NEW.evaluacion_id;
        IF ev.agente IS DISTINCT FROM NEW.agente OR ev.aprobada IS NOT TRUE THEN
            RAISE EXCEPTION 'El agente % se activa con una evaluación aprobada propia (§13.5)', NEW.agente USING ERRCODE = 'insufficient_privilege';
        END IF;
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER agente_estado_control BEFORE INSERT OR UPDATE OR DELETE ON agente_estado
    FOR EACH ROW EXECUTE FUNCTION agente_estado_control();
CREATE TRIGGER agente_estado_sin_vaciado BEFORE TRUNCATE ON agente_estado FOR EACH STATEMENT EXECUTE FUNCTION sin_vaciado();

-- ══════════════════════════════════════════════════════════════════ M30 · Propuesta de un agente (RQ-18 · RQ-26)
-- Una fila por (agente, caso, entrada): repetir con las mismas entradas no duplica. Guarda modelo, versión del prompt y de
-- las reglas, los datos consultados, la salida cruda, si pasó la verificación, qué se mostró y la decisión humana.
--   mostrada      la salida del modelo pasó la verificación de IDs, pertenencia e importes y se muestra
--   determinista  se muestra la versión calculada por reglas (sin modelo, modelo caído dos veces o salida descartada)
--   descartada    la salida no pasó la verificación y no hay versión determinista que mostrar
--   abstencion    el agente no opina («no sé» es una respuesta válida y visible)
CREATE TABLE propuesta_ia (
    id               bigserial PRIMARY KEY,
    agente           text NOT NULL CHECK (agente ~ '^AG-(0[1-9]|10)$'),
    clave            text NOT NULL CHECK (btrim(clave) <> ''),
    entrada_hash     char(64) NOT NULL,
    disparador       text NOT NULL,
    modo             text NOT NULL CHECK (modo IN ('observacion', 'activa')),
    modelo           text NOT NULL,
    prompt_version   text NOT NULL,
    reglas_version   text NOT NULL,
    entrada          jsonb NOT NULL,
    salida           jsonb,
    intentos         integer NOT NULL DEFAULT 0 CHECK (intentos >= 0),
    verificada       boolean NOT NULL,
    resultado        text NOT NULL CHECK (resultado IN ('mostrada', 'determinista', 'descartada', 'abstencion')),
    motivo           text NOT NULL DEFAULT '',
    contenido        jsonb NOT NULL DEFAULT '{}'::jsonb,
    alerta           text NOT NULL DEFAULT '',
    creado_por       text NOT NULL CHECK (btrim(creado_por) <> ''),
    creado_en        timestamptz NOT NULL DEFAULT clock_timestamp(),
    decision         text CHECK (decision IN ('aceptada', 'rechazada')),
    decision_motivo  text NOT NULL DEFAULT '',
    decidida_por     text,
    decidida_en      timestamptz,
    hallazgo_id      bigint REFERENCES hallazgo(id),
    UNIQUE (agente, clave, entrada_hash),
    CHECK (resultado NOT IN ('mostrada', 'determinista') OR verificada),          -- RQ-26: nada se muestra sin verificar
    CHECK (resultado NOT IN ('descartada', 'abstencion') OR btrim(motivo) <> ''),
    CHECK ((decision IS NULL) = (decidida_por IS NULL) AND (decision IS NULL) = (decidida_en IS NULL)),
    CHECK (decision IS DISTINCT FROM 'rechazada' OR btrim(decision_motivo) <> ''),
    CHECK (decision IS NULL OR resultado IN ('mostrada', 'determinista'))          -- sólo se decide lo que se mostró
);
CREATE INDEX propuesta_ia_agente ON propuesta_ia (agente, id);

CREATE FUNCTION propuesta_ia_control() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'La propuesta de un agente no se borra: queda con su verificación y su decisión' USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF OLD.decision IS NOT NULL OR NEW.decision IS NULL
       OR (to_jsonb(NEW) - 'decision' - 'decision_motivo' - 'decidida_por' - 'decidida_en' - 'hallazgo_id')
          <> (to_jsonb(OLD) - 'decision' - 'decision_motivo' - 'decidida_por' - 'decidida_en' - 'hallazgo_id') THEN
        RAISE EXCEPTION 'La propuesta % de % no se edita: sólo recibe, una vez, la decisión de una persona', OLD.id, OLD.agente
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER propuesta_ia_control BEFORE UPDATE OR DELETE ON propuesta_ia FOR EACH ROW EXECUTE FUNCTION propuesta_ia_control();
CREATE TRIGGER propuesta_ia_sin_vaciado BEFORE TRUNCATE ON propuesta_ia FOR EACH STATEMENT EXECUTE FUNCTION sin_vaciado();

-- ══════════════════════════════════════════════════════════════════ M08 · Consulta en español (AG-07)
-- La pregunta se convierte en filtros visibles; el servidor los valida, los ejecuta y responde con citas. Sin cita no responde.
CREATE TABLE ia_consulta (
    id            bigserial PRIMARY KEY,
    pregunta      text NOT NULL CHECK (btrim(pregunta) <> ''),
    propuesta_id  bigint REFERENCES propuesta_ia(id),
    filtros       jsonb NOT NULL DEFAULT '{}'::jsonb,
    citas         jsonb NOT NULL DEFAULT '[]'::jsonb,
    respuesta     text NOT NULL,
    resultado     text NOT NULL CHECK (resultado IN ('respondida', 'sin_cita', 'acotar', 'descartada', 'abstencion')),
    usuario       text NOT NULL CHECK (btrim(usuario) <> ''),
    rol           text NOT NULL,
    en            timestamptz NOT NULL DEFAULT clock_timestamp(),
    CHECK (resultado <> 'respondida' OR jsonb_array_length(citas) > 0)
);
CREATE TRIGGER ia_consulta_fijo BEFORE UPDATE OR DELETE ON ia_consulta FOR EACH ROW EXECUTE FUNCTION f08_solo_se_agrega();
CREATE TRIGGER ia_consulta_sin_vaciado BEFORE TRUNCATE ON ia_consulta FOR EACH STATEMENT EXECUTE FUNCTION sin_vaciado();

-- ══════════════════════════════════════════════════════════════════ Parámetros (regla 9)
INSERT INTO parametro (clave, valor, fuente, vigente_desde, definido_por) VALUES
    ('ia.ag04.meses_minimos', '6', 'Biblia §13.1: AG-04 se abstiene con menos de seis meses de historia.', '2020-01-01', 'plantilla'),
    ('ia.ag04.desviaciones', '2', 'Política del despacho: una cuenta de resultados que se aparta más de 2 desviaciones estándar de su '
     'historia se informa como variación. Se ajusta con el piloto (§13.5).', '2020-01-01', 'plantilla'),
    ('ia.ag04.importe_minimo', '1000', 'Política del despacho: variaciones menores a 1,000 pesos no se informan. Se ajusta con el piloto.',
     '2020-01-01', 'plantilla'),
    ('ia.ag05.historial_minimo', '5', 'Política del despacho: AG-05 compara contra el historial del proveedor sólo si tiene al menos 5 '
     'conceptos validados; con menos, la evidencia es insuficiente y se abstiene (§13.1).', '2020-01-01', 'plantilla'),
    ('ia.evaluacion.casos_minimos', '20', 'Política del despacho: un agente no se activa con menos de 20 casos ya dictaminados. La biblia '
     '(§13.5) no fija metas: se ajusta con el piloto.', '2020-01-01', 'plantilla'),
    ('ia.evaluacion.acierto_minimo', '80', 'Política del despacho: por ciento mínimo de acierto sobre los casos respondidos para activar un '
     'agente o mantenerlo activo. La biblia (§13.5) no fija metas: se ajusta con el piloto.', '2020-01-01', 'plantilla');
