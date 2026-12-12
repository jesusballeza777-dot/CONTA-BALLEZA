-- F07 · Cierre, vista madre, reapertura y expediente (biblia §10.5–10.7 · §11.8 · §11.9 · §11.12 · §13.3 ·
-- M13 · M15 · M19 · M31 · A53 · A57 · B-17 · B-27 · B-28 · DEC-40 · RQ-38 · RQ-40 · V-37)
-- El cierre es una liberación del contador con la balanza congelada y su huella; lo cerrado no se edita: se reabre con
-- solicitud y firmas, y el cierre anterior se conserva. El informe D+1 es determinista. El paquete del dueño lleva
-- versión, aprobador y registro de entrega: «publicado» no es «recibido». Se ejecuta con search_path = esquema de la empresa.

-- Tablas a las que sólo se agrega: ni UPDATE ni DELETE.
CREATE FUNCTION f07_solo_se_agrega() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'Este registro no se edita ni se borra (% en %): queda como se escribió', TG_OP, TG_TABLE_NAME
        USING ERRCODE = 'insufficient_privilege';
END $$;

-- ══════════════════════════════════════════════════════════════════ F07.1 · Cierre liberado (M13)
-- Una fila por liberación: versión, balanza congelada con su huella, la lista tal como estaba y las cifras clave.
-- La reapertura no la borra: la deja «reabierto» y el cierre siguiente (vN+1) la sustituye con su tabla de diferencias.
CREATE TABLE cierre (
    id            bigserial PRIMARY KEY,
    periodo       char(7) NOT NULL REFERENCES periodo(anio_mes),
    version       integer NOT NULL CHECK (version >= 1),
    estado        text NOT NULL DEFAULT 'cerrado' CHECK (estado IN ('cerrado', 'reabierto', 'sustituido')),
    hash_balanza  char(64) NOT NULL,
    balanza       jsonb NOT NULL,
    lista         jsonb NOT NULL,
    cifras        jsonb NOT NULL,
    fiscal        text NOT NULL CHECK (fiscal IN ('preliminar', 'sin_pendientes')),
    diferencias   jsonb NOT NULL DEFAULT '[]'::jsonb,
    motivo        text NOT NULL DEFAULT '',
    sustituye_id  bigint REFERENCES cierre(id),
    cerrado_por   text NOT NULL CHECK (btrim(cerrado_por) <> ''),
    cerrado_en    timestamptz NOT NULL DEFAULT clock_timestamp(),
    reabierto_en  timestamptz,
    UNIQUE (periodo, version),
    CHECK ((version = 1) = (sustituye_id IS NULL))
);
CREATE UNIQUE INDEX cierre_vigente ON cierre (periodo) WHERE estado = 'cerrado';

CREATE FUNCTION cierre_control() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE previa record;
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'Un cierre liberado no se borra: se reabre con solicitud y se sustituye' USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF TG_OP = 'INSERT' THEN
        EXECUTE format('SELECT id, version, estado FROM %I.cierre WHERE periodo = $1 ORDER BY version DESC LIMIT 1', TG_TABLE_SCHEMA)
            INTO previa USING NEW.periodo;
        IF NEW.estado <> 'cerrado' OR NEW.version <> coalesce(previa.version, 0) + 1
           OR NEW.sustituye_id IS DISTINCT FROM previa.id OR (previa.id IS NOT NULL AND previa.estado <> 'reabierto') THEN
            RAISE EXCEPTION 'El cierre de % nace como la versión siguiente de uno reabierto', NEW.periodo USING ERRCODE = 'insufficient_privilege';
        END IF;
        RETURN NEW;
    END IF;
    IF (to_jsonb(NEW) - 'estado' - 'reabierto_en') <> (to_jsonb(OLD) - 'estado' - 'reabierto_en')
       OR NOT ((OLD.estado = 'cerrado' AND NEW.estado = 'reabierto' AND NEW.reabierto_en IS NOT NULL)
               OR (OLD.estado = 'reabierto' AND NEW.estado = 'sustituido' AND NEW.reabierto_en IS NOT DISTINCT FROM OLD.reabierto_en)) THEN
        RAISE EXCEPTION 'El cierre v% de % está congelado: sólo pasa a reabierto y después a sustituido', OLD.version, OLD.periodo
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER cierre_ctl BEFORE INSERT OR UPDATE OR DELETE ON cierre FOR EACH ROW EXECUTE FUNCTION cierre_control();
CREATE TRIGGER cierre_sin_vaciado BEFORE TRUNCATE ON cierre FOR EACH STATEMENT EXECUTE FUNCTION sin_vaciado();

-- El contador documenta un seguimiento (o el sustento de una fuente ausente). Vale mientras el resultado del control
-- sea el que documentó (huella): si el control cambia, vuelve a pedirse.
CREATE TABLE pendiente_cierre (
    id               bigserial PRIMARY KEY,
    periodo          char(7) NOT NULL REFERENCES periodo(anio_mes),
    clave            text NOT NULL CHECK (btrim(clave) <> ''),
    categoria        text NOT NULL CHECK (categoria IN ('integridad', 'fiscal', 'seguimiento', 'aviso')),
    control          text NOT NULL,
    resultado        text NOT NULL,
    huella           char(64) NOT NULL,
    nota             text NOT NULL CHECK (btrim(nota) <> ''),
    evidencia        text NOT NULL DEFAULT '',
    documentado_por  text NOT NULL CHECK (btrim(documentado_por) <> ''),
    documentado_en   timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE INDEX pendiente_cierre_clave ON pendiente_cierre (periodo, clave);
CREATE TRIGGER pendiente_cierre_fijo BEFORE UPDATE OR DELETE ON pendiente_cierre FOR EACH ROW EXECUTE FUNCTION f07_solo_se_agrega();
CREATE TRIGGER pendiente_cierre_sin_vaciado BEFORE TRUNCATE ON pendiente_cierre FOR EACH STATEMENT EXECUTE FUNCTION sin_vaciado();

-- ══════════════════════════════════════════════════════════════════ F07.4 · Efectos externos y reapertura (M31 · DEC-40)
-- Lo que ya salió del despacho con las cifras del periodo. El paquete publicado se lee de `entrega`; aquí se anotan la
-- declaración presentada y la balanza enviada. Con cualquiera de los tres, reabrir pide la segunda firma.
CREATE TABLE efecto_externo (
    id              bigserial PRIMARY KEY,
    periodo         char(7) NOT NULL REFERENCES periodo(anio_mes),
    clase           text NOT NULL CHECK (clase IN ('declaracion_presentada', 'balanza_enviada')),
    referencia      text NOT NULL CHECK (btrim(referencia) <> ''),
    fecha           date NOT NULL,
    registrado_por  text NOT NULL CHECK (btrim(registrado_por) <> ''),
    registrado_en   timestamptz NOT NULL DEFAULT clock_timestamp(),
    UNIQUE (periodo, clase, referencia)
);
CREATE TRIGGER efecto_externo_fijo BEFORE UPDATE OR DELETE ON efecto_externo FOR EACH ROW EXECUTE FUNCTION f07_solo_se_agrega();
CREATE TRIGGER efecto_externo_sin_vaciado BEFORE TRUNCATE ON efecto_externo FOR EACH STATEMENT EXECUTE FUNCTION sin_vaciado();

CREATE TABLE reapertura (
    id                   bigserial PRIMARY KEY,
    periodo              char(7) NOT NULL REFERENCES periodo(anio_mes),
    cierre_id            bigint NOT NULL REFERENCES cierre(id),
    motivo               text NOT NULL CHECK (btrim(motivo) <> ''),
    evidencia            text NOT NULL CHECK (btrim(evidencia) <> ''),
    diferencia_esperada  text NOT NULL CHECK (btrim(diferencia_esperada) <> ''),
    efectos              jsonb NOT NULL DEFAULT '[]'::jsonb,
    requiere_socio       boolean NOT NULL DEFAULT false,
    estado               text NOT NULL DEFAULT 'solicitada'
                         CHECK (estado IN ('solicitada', 'por_cofirmar', 'reabierta', 'rechazada', 'en_periodo_actual', 'cerrada')),
    solicitada_por       text NOT NULL CHECK (btrim(solicitada_por) <> ''),
    solicitada_rol       text NOT NULL,
    solicitada_en        timestamptz NOT NULL DEFAULT clock_timestamp(),
    autorizada_por       text,
    autorizada_en        timestamptz,
    cofirmada_por        text,
    cofirmada_en         timestamptz,
    resuelta_por         text,
    resuelta_en          timestamptz,
    motivo_resolucion    text NOT NULL DEFAULT '',
    cierre_nuevo_id      bigint REFERENCES cierre(id),
    CHECK (cofirmada_por IS NULL OR (autorizada_por IS NOT NULL AND cofirmada_por <> autorizada_por)),
    CHECK (estado NOT IN ('por_cofirmar', 'reabierta', 'cerrada') OR autorizada_por IS NOT NULL),
    CHECK (estado NOT IN ('reabierta', 'cerrada') OR NOT requiere_socio OR cofirmada_por IS NOT NULL),
    CHECK (estado NOT IN ('rechazada', 'en_periodo_actual') OR (resuelta_por IS NOT NULL AND btrim(motivo_resolucion) <> '')),
    CHECK ((estado = 'cerrada') = (cierre_nuevo_id IS NOT NULL))
);
CREATE UNIQUE INDEX reapertura_viva ON reapertura (periodo) WHERE estado IN ('solicitada', 'por_cofirmar', 'reabierta');

CREATE FUNCTION reapertura_control() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE externo boolean; vigente boolean;
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'Una solicitud de reapertura no se borra: se rechaza con motivo' USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF TG_OP = 'INSERT' THEN
        EXECUTE format('SELECT EXISTS (SELECT 1 FROM %I.cierre WHERE id = $1 AND periodo = $2 AND estado = ''cerrado'')', TG_TABLE_SCHEMA)
            INTO vigente USING NEW.cierre_id, NEW.periodo;
        IF NEW.estado <> 'solicitada' OR NEW.autorizada_por IS NOT NULL OR NEW.cofirmada_por IS NOT NULL OR NOT vigente THEN
            RAISE EXCEPTION 'La reapertura nace solicitada, sobre el cierre vigente del periodo' USING ERRCODE = 'insufficient_privilege';
        END IF;
        RETURN NEW;
    END IF;
    IF (NEW.periodo, NEW.cierre_id, NEW.motivo, NEW.evidencia, NEW.diferencia_esperada, NEW.solicitada_por, NEW.solicitada_rol, NEW.solicitada_en)
       IS DISTINCT FROM (OLD.periodo, OLD.cierre_id, OLD.motivo, OLD.evidencia, OLD.diferencia_esperada, OLD.solicitada_por, OLD.solicitada_rol,
                         OLD.solicitada_en)
       OR (OLD.requiere_socio AND NOT NEW.requiere_socio)
       OR (OLD.autorizada_por IS NOT NULL AND (NEW.autorizada_por, NEW.autorizada_en) IS DISTINCT FROM (OLD.autorizada_por, OLD.autorizada_en))
       OR (OLD.cofirmada_por IS NOT NULL AND (NEW.cofirmada_por, NEW.cofirmada_en) IS DISTINCT FROM (OLD.cofirmada_por, OLD.cofirmada_en)) THEN
        RAISE EXCEPTION 'La solicitud de reapertura % no se reescribe: sólo avanza de estado', OLD.id USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF NOT ((OLD.estado = 'solicitada' AND NEW.estado IN ('por_cofirmar', 'reabierta', 'rechazada', 'en_periodo_actual'))
            OR (OLD.estado = 'por_cofirmar' AND NEW.estado IN ('reabierta', 'rechazada', 'en_periodo_actual'))
            OR (OLD.estado = 'reabierta' AND NEW.estado = 'cerrada')) THEN
        RAISE EXCEPTION 'La reapertura % no pasa de % a %', OLD.id, OLD.estado, NEW.estado USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF NEW.estado = 'reabierta' THEN
        -- DEC-40 · con efecto externo (declaración presentada, balanza enviada o paquete publicado) reabrir lleva dos firmas.
        EXECUTE format('SELECT EXISTS (SELECT 1 FROM %1$I.efecto_externo WHERE periodo = $1) '
                       'OR EXISTS (SELECT 1 FROM %1$I.entrega e JOIN %1$I.paquete p ON p.id = e.paquete_id WHERE p.periodo = $1)', TG_TABLE_SCHEMA)
            INTO externo USING NEW.periodo;
        IF (externo OR NEW.requiere_socio) AND NEW.cofirmada_por IS NULL THEN
            RAISE EXCEPTION 'La reapertura de % tiene efecto externo: falta la firma del socio (DEC-40)', NEW.periodo
                USING ERRCODE = 'insufficient_privilege';
        END IF;
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER reapertura_ctl BEFORE INSERT OR UPDATE OR DELETE ON reapertura FOR EACH ROW EXECUTE FUNCTION reapertura_control();
CREATE TRIGGER reapertura_sin_vaciado BEFORE TRUNCATE ON reapertura FOR EACH STATEMENT EXECUTE FUNCTION sin_vaciado();

-- §10.7 opción B · El documento tardío se registra en el periodo abierto y la póliza queda rotulada «afectó periodo
-- anterior». La escribe contabilizar() junto con la póliza (valida el contador); el periodo anterior queda intacto.
CREATE TABLE poliza_periodo_anterior (
    poliza_id      bigint PRIMARY KEY REFERENCES poliza(id),
    periodo        char(7) NOT NULL REFERENCES periodo(anio_mes),
    motivo         text NOT NULL CHECK (btrim(motivo) <> ''),
    reapertura_id  bigint REFERENCES reapertura(id)
);
CREATE INDEX poliza_periodo_anterior_periodo ON poliza_periodo_anterior (periodo);
CREATE TRIGGER poliza_periodo_anterior_fijo BEFORE UPDATE OR DELETE ON poliza_periodo_anterior FOR EACH ROW EXECUTE FUNCTION f07_solo_se_agrega();
CREATE TRIGGER poliza_periodo_anterior_sin_vaciado BEFORE TRUNCATE ON poliza_periodo_anterior FOR EACH STATEMENT EXECUTE FUNCTION sin_vaciado();

-- La decisión del contador sobre un comprobante que llegó con su periodo ya cerrado: registrarlo en el periodo abierto.
-- Desde ese momento su propuesta se prepara con la fecha decidida y con el rótulo; el comprobante no cambia.
CREATE TABLE documento_tardio (
    documento_id   bigint PRIMARY KEY REFERENCES documento_fiscal(id),
    periodo        char(7) NOT NULL REFERENCES periodo(anio_mes),
    fecha          date NOT NULL,
    motivo         text NOT NULL CHECK (btrim(motivo) <> ''),
    reapertura_id  bigint REFERENCES reapertura(id),
    decidido_por   text NOT NULL CHECK (btrim(decidido_por) <> ''),
    decidido_en    timestamptz NOT NULL DEFAULT clock_timestamp(),
    CHECK (to_char(fecha, 'YYYY-MM') > periodo)
);
CREATE TRIGGER documento_tardio_fijo BEFORE UPDATE OR DELETE ON documento_tardio FOR EACH ROW EXECUTE FUNCTION f07_solo_se_agrega();
CREATE TRIGGER documento_tardio_sin_vaciado BEFORE TRUNCATE ON documento_tardio FOR EACH STATEMENT EXECUTE FUNCTION sin_vaciado();

-- ══════════════════════════════════════════════════════════════════ F07.2 · Informe D+1 determinista (A53) y hallazgos (M19)
-- El informe de un día se guarda con su huella; con las mismas entradas da la misma huella y no se duplica. Si las
-- entradas cambiaron, nace la versión siguiente: la anterior se conserva.
CREATE TABLE informe_diario (
    id            bigserial PRIMARY KEY,
    fecha         date NOT NULL,
    version       integer NOT NULL CHECK (version >= 1),
    hash          char(64) NOT NULL,
    contenido     jsonb NOT NULL,
    generado_por  text NOT NULL CHECK (btrim(generado_por) <> ''),
    generado_en   timestamptz NOT NULL DEFAULT clock_timestamp(),
    UNIQUE (fecha, version)
);
CREATE TRIGGER informe_diario_fijo BEFORE UPDATE OR DELETE ON informe_diario FOR EACH ROW EXECUTE FUNCTION f07_solo_se_agrega();
CREATE TRIGGER informe_diario_sin_vaciado BEFORE TRUNCATE ON informe_diario FOR EACH STATEMENT EXECUTE FUNCTION sin_vaciado();

-- Recorrido del hallazgo: Abierto → Confirmado / Descartado con motivo → Resuelto → Verificado. Cada paso deja quién,
-- cuándo y por qué; el contenido del hallazgo no cambia.
CREATE TABLE hallazgo_resolucion (
    id           bigserial PRIMARY KEY,
    hallazgo_id  bigint NOT NULL REFERENCES hallazgo(id),
    accion       text NOT NULL CHECK (accion IN ('confirmar', 'descartar', 'resolver', 'verificar', 'devolver')),
    de           text NOT NULL,
    a            text NOT NULL,
    motivo       text NOT NULL DEFAULT '',
    asignado_a   text NOT NULL DEFAULT '',
    por          text NOT NULL CHECK (btrim(por) <> ''),
    rol          text NOT NULL,
    en           timestamptz NOT NULL DEFAULT clock_timestamp(),
    CHECK (accion NOT IN ('descartar', 'resolver', 'devolver') OR btrim(motivo) <> '')
);
CREATE INDEX hallazgo_resolucion_hallazgo ON hallazgo_resolucion (hallazgo_id, id);
CREATE TRIGGER hallazgo_resolucion_fijo BEFORE UPDATE OR DELETE ON hallazgo_resolucion FOR EACH ROW EXECUTE FUNCTION f07_solo_se_agrega();
CREATE TRIGGER hallazgo_resolucion_sin_vaciado BEFORE TRUNCATE ON hallazgo_resolucion FOR EACH STATEMENT EXECUTE FUNCTION sin_vaciado();

ALTER TABLE hallazgo DROP CONSTRAINT hallazgo_estado_check;
ALTER TABLE hallazgo ADD CONSTRAINT hallazgo_estado_check CHECK (estado IN ('abierto', 'confirmado', 'descartado', 'resuelto', 'verificado'));

CREATE OR REPLACE FUNCTION hallazgo_control() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE anotado boolean;
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'Un hallazgo no se borra: se descarta con motivo o se resuelve' USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF (to_jsonb(NEW) - 'estado') IS DISTINCT FROM (to_jsonb(OLD) - 'estado') THEN
        RAISE EXCEPTION 'El contenido del hallazgo % no se edita', OLD.id USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF NEW.estado = OLD.estado THEN
        RETURN NEW;
    END IF;
    IF NOT ((OLD.estado = 'abierto' AND NEW.estado IN ('confirmado', 'descartado'))
            OR (OLD.estado = 'confirmado' AND NEW.estado IN ('descartado', 'resuelto'))
            OR (OLD.estado = 'resuelto' AND NEW.estado IN ('verificado', 'confirmado'))) THEN
        RAISE EXCEPTION 'El hallazgo % no pasa de % a %', OLD.id, OLD.estado, NEW.estado USING ERRCODE = 'insufficient_privilege';
    END IF;
    -- El paso se anota antes de darse: sin su renglón (quién y por qué) el estado no cambia.
    EXECUTE format('SELECT (de = $2 AND a = $3) FROM %I.hallazgo_resolucion WHERE hallazgo_id = $1 ORDER BY id DESC LIMIT 1', TG_TABLE_SCHEMA)
        INTO anotado USING OLD.id, OLD.estado, NEW.estado;
    IF anotado IS NOT TRUE THEN
        RAISE EXCEPTION 'El hallazgo % cambia de estado con su anotación (quién y por qué)', OLD.id USING ERRCODE = 'insufficient_privilege';
    END IF;
    RETURN NEW;
END $$;

-- ══════════════════════════════════════════════════════════════════ F07.5 · Expediente: paquete del dueño y entregas (M15 · RQ-38)
-- Borrador → Aprobado → Publicado → Sustituido. El contenido se congela al aprobar, con su manifiesto de huellas.
CREATE TABLE paquete (
    id              bigserial PRIMARY KEY,
    periodo         char(7) NOT NULL REFERENCES periodo(anio_mes),
    version         integer NOT NULL CHECK (version >= 1),
    cierre_id       bigint NOT NULL REFERENCES cierre(id),
    emision_id      bigint NOT NULL REFERENCES emision_estado(id),
    estado          text NOT NULL DEFAULT 'borrador' CHECK (estado IN ('borrador', 'aprobado', 'publicado', 'sustituido')),
    audiencia       text NOT NULL CHECK (btrim(audiencia) <> ''),
    nota_ejecutiva  text NOT NULL DEFAULT '',
    contenido       jsonb NOT NULL,
    manifiesto      jsonb NOT NULL,
    hash            char(64) NOT NULL,
    diferencias     jsonb NOT NULL DEFAULT '[]'::jsonb,
    motivo          text NOT NULL DEFAULT '',
    sustituye_id    bigint REFERENCES paquete(id),
    preparado_por   text NOT NULL CHECK (btrim(preparado_por) <> ''),
    preparado_en    timestamptz NOT NULL DEFAULT clock_timestamp(),
    aprobado_por    text,
    aprobado_en     timestamptz,
    publicado_por   text,
    publicado_en    timestamptz,
    sustituido_en   timestamptz,
    UNIQUE (periodo, version),
    CHECK (estado NOT IN ('aprobado', 'publicado') OR aprobado_por IS NOT NULL),
    CHECK (estado <> 'publicado' OR publicado_por IS NOT NULL)
);
CREATE UNIQUE INDEX paquete_en_curso ON paquete (periodo) WHERE estado IN ('borrador', 'aprobado');
CREATE UNIQUE INDEX paquete_publicado ON paquete (periodo) WHERE estado = 'publicado';

CREATE FUNCTION paquete_control() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE ultimo integer;
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'Un paquete no se borra: se sustituye y queda en el historial' USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF TG_OP = 'INSERT' THEN
        EXECUTE format('SELECT coalesce(max(version), 0) FROM %I.paquete WHERE periodo = $1', TG_TABLE_SCHEMA) INTO ultimo USING NEW.periodo;
        IF NEW.estado <> 'borrador' OR NEW.version <> ultimo + 1 OR NEW.aprobado_por IS NOT NULL OR NEW.publicado_por IS NOT NULL THEN
            RAISE EXCEPTION 'El paquete de % nace en borrador, con la versión siguiente', NEW.periodo USING ERRCODE = 'insufficient_privilege';
        END IF;
        RETURN NEW;
    END IF;
    IF (NEW.periodo, NEW.version, NEW.sustituye_id, NEW.preparado_por) IS DISTINCT FROM (OLD.periodo, OLD.version, OLD.sustituye_id, OLD.preparado_por) THEN
        RAISE EXCEPTION 'El paquete v% de % no cambia de periodo ni de versión', OLD.version, OLD.periodo USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF OLD.estado <> 'borrador'
       AND (to_jsonb(NEW) - 'estado' - 'publicado_por' - 'publicado_en' - 'sustituido_en')
           <> (to_jsonb(OLD) - 'estado' - 'publicado_por' - 'publicado_en' - 'sustituido_en') THEN
        RAISE EXCEPTION 'El paquete v% de % ya se aprobó: su contenido está congelado', OLD.version, OLD.periodo USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF NEW.estado <> OLD.estado AND NOT ((OLD.estado = 'borrador' AND NEW.estado IN ('aprobado', 'sustituido'))
                                         OR (OLD.estado = 'aprobado' AND NEW.estado IN ('publicado', 'sustituido'))
                                         OR (OLD.estado = 'publicado' AND NEW.estado = 'sustituido')) THEN
        RAISE EXCEPTION 'El paquete v% de % no pasa de % a %', OLD.version, OLD.periodo, OLD.estado, NEW.estado USING ERRCODE = 'insufficient_privilege';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER paquete_ctl BEFORE INSERT OR UPDATE OR DELETE ON paquete FOR EACH ROW EXECUTE FUNCTION paquete_control();
CREATE TRIGGER paquete_sin_vaciado BEFORE TRUNCATE ON paquete FOR EACH STATEMENT EXECUTE FUNCTION sin_vaciado();

-- Registro de entrega: a quién se publicó, por qué medio y, aparte, cuándo acusó recibo. Si el paquete se sustituye,
-- aquí queda el aviso que una persona le dio a quien recibió la versión anterior (nada se envía solo).
CREATE TABLE entrega (
    id                bigserial PRIMARY KEY,
    paquete_id        bigint NOT NULL REFERENCES paquete(id),
    destinatario      text NOT NULL CHECK (btrim(destinatario) <> ''),
    medio             text NOT NULL CHECK (medio IN ('correo', 'portal', 'impreso', 'mensajeria', 'otro')),
    referencia        text NOT NULL DEFAULT '',
    publicada_por     text NOT NULL CHECK (btrim(publicada_por) <> ''),
    publicada_en      timestamptz NOT NULL DEFAULT clock_timestamp(),
    recibida_en       timestamptz,
    acuse             text NOT NULL DEFAULT '',
    acuse_por         text,
    aviso_en          timestamptz,
    aviso_por         text,
    aviso_referencia  text NOT NULL DEFAULT '',
    UNIQUE (paquete_id, destinatario, medio),
    CHECK ((recibida_en IS NULL) = (acuse_por IS NULL) AND (recibida_en IS NULL OR btrim(acuse) <> '')),
    CHECK ((aviso_en IS NULL) = (aviso_por IS NULL) AND (aviso_en IS NULL OR btrim(aviso_referencia) <> ''))
);
CREATE INDEX entrega_paquete ON entrega (paquete_id);

CREATE FUNCTION entrega_control() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE estado_paquete text;
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'Una entrega registrada no se borra' USING ERRCODE = 'insufficient_privilege';
    END IF;
    EXECUTE format('SELECT estado FROM %I.paquete WHERE id = $1', TG_TABLE_SCHEMA) INTO estado_paquete USING NEW.paquete_id;
    IF TG_OP = 'INSERT' THEN
        IF estado_paquete NOT IN ('aprobado', 'publicado') OR NEW.recibida_en IS NOT NULL OR NEW.aviso_en IS NOT NULL THEN
            RAISE EXCEPTION 'Sólo se entrega un paquete aprobado y vigente; el acuse y el aviso se registran después'
                USING ERRCODE = 'insufficient_privilege';
        END IF;
        RETURN NEW;
    END IF;
    IF (NEW.paquete_id, NEW.destinatario, NEW.medio, NEW.referencia, NEW.publicada_por, NEW.publicada_en)
       IS DISTINCT FROM (OLD.paquete_id, OLD.destinatario, OLD.medio, OLD.referencia, OLD.publicada_por, OLD.publicada_en)
       OR (OLD.recibida_en IS NOT NULL AND (NEW.recibida_en, NEW.acuse, NEW.acuse_por) IS DISTINCT FROM (OLD.recibida_en, OLD.acuse, OLD.acuse_por))
       OR (OLD.aviso_en IS NOT NULL AND (NEW.aviso_en, NEW.aviso_por, NEW.aviso_referencia) IS DISTINCT FROM (OLD.aviso_en, OLD.aviso_por, OLD.aviso_referencia))
       OR (NEW.aviso_en IS NOT NULL AND OLD.aviso_en IS NULL AND estado_paquete <> 'sustituido') THEN
        RAISE EXCEPTION 'La entrega % no se reescribe: sólo recibe su acuse y, si el paquete se sustituyó, su aviso', OLD.id
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER entrega_ctl BEFORE INSERT OR UPDATE OR DELETE ON entrega FOR EACH ROW EXECUTE FUNCTION entrega_control();
CREATE TRIGGER entrega_sin_vaciado BEFORE TRUNCATE ON entrega FOR EACH STATEMENT EXECUTE FUNCTION sin_vaciado();

-- ══════════════════════════════════════════════════════════════════ Parámetros (regla 9)
INSERT INTO parametro (clave, valor, fuente, vigente_desde, definido_por) VALUES
    ('cierre.concentracion_aviso', '30', 'Biblia §10.6: un tercero con más de 30 % de la cartera se informa como aviso. El contador lo ajusta por empresa.',
     '2020-01-01', 'plantilla'),
    ('cierre.variacion_aviso', '50', 'Política del despacho: el resultado del mes que varía más de 50 % contra el mes anterior se informa como aviso '
     '(variación atípica, biblia §10.6).', '2020-01-01', 'plantilla'),
    ('informe.dias_sin_poliza', '3', 'Política del despacho: un renglón del banco con más de 3 días sin póliza entra al informe D+1 (A53).',
     '2020-01-01', 'plantilla'),
    ('informe.dias_transito', '30', 'Política del despacho: una partida en tránsito con más de 30 días entra al informe D+1 (A53).',
     '2020-01-01', 'plantilla'),
    ('informe.hora_corte', '6', 'Biblia §11.8 (B-17): el corte de la vista madre y del informe D+1 es a las 06:00.', '2020-01-01', 'plantilla');
