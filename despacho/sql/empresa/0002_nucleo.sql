-- F01 · Núcleo contable: catálogo 3-2-3 (M02), terceros (M03) y diario con contabilizar() (M05).
-- Se ejecuta con search_path = esquema de la empresa. Las funciones de disparador usan TG_TABLE_SCHEMA
-- para no depender del search_path de quien escribe.

-- ══════════════════════════════════════════════════════════════════ M02 · Catálogo y mapa de rubros
CREATE TABLE rubro (
    clave              text PRIMARY KEY CHECK (clave ~ '^[A-Z0-9_]{2,40}$'),
    presentacion       text NOT NULL CHECK (presentacion IN ('B3', 'B3_2028')),      -- DEC-36: doble mapa
    estado_financiero  text NOT NULL CHECK (estado_financiero IN ('situacion', 'resultados')),
    nombre             text NOT NULL CHECK (btrim(nombre) <> ''),
    orden              integer NOT NULL,
    UNIQUE (presentacion, nombre)
);

CREATE TABLE cuenta (
    codigo           text PRIMARY KEY CHECK (codigo ~ '^[0-9]{3}-[0-9]{2}-[0-9]{3}$' AND left(codigo, 3) <> '000'),
    nombre           text NOT NULL CHECK (btrim(nombre) <> ''),
    nivel            smallint NOT NULL CHECK (nivel IN (1, 2, 3)),
    padre            text REFERENCES cuenta(codigo),
    tipo             text NOT NULL CHECK (tipo IN ('activo', 'pasivo', 'capital', 'resultados', 'orden')),
    naturaleza       text NOT NULL CHECK (naturaleza IN ('deudora', 'acreedora')),
    afectable        boolean NOT NULL,
    agrupador_sat    text NOT NULL CHECK (agrupador_sat ~ '^[0-9]{3}(\.[0-9]{2})?$'),
    clase_flujo      text NOT NULL CHECK (clase_flujo IN ('efectivo', 'operacion', 'inversion', 'financiamiento')),
    moneda           char(3) NOT NULL DEFAULT 'MXN' REFERENCES moneda(codigo),
    estado           text NOT NULL DEFAULT 'activa' CHECK (estado IN ('activa', 'inactiva')),
    pendiente_mapeo  boolean NOT NULL DEFAULT false,
    creada_por       text NOT NULL,
    creada_en        timestamptz NOT NULL DEFAULT now(),
    -- Regla 2 · el nivel sale de la máscara 3-2-3 y fija a la cuenta superior.
    CONSTRAINT cuenta_nivel_por_mascara CHECK (
        (nivel = 1 AND right(codigo, 6) = '00-000' AND padre IS NULL)
        OR (nivel = 2 AND right(codigo, 3) = '000' AND substr(codigo, 5, 2) <> '00' AND padre = left(codigo, 3) || '-00-000')
        OR (nivel = 3 AND right(codigo, 3) <> '000' AND substr(codigo, 5, 2) <> '00' AND padre = left(codigo, 6) || '-000'))
);
-- Regla 4 · sin nombres repetidos bajo la misma cuenta superior.
CREATE UNIQUE INDEX cuenta_nombre_unico ON cuenta (coalesce(padre, ''), lower(btrim(nombre)));
CREATE INDEX cuenta_padre ON cuenta (padre);

CREATE TABLE equivalencia_externa (
    sistema         text NOT NULL,
    codigo_externo  text NOT NULL,
    cuenta          text NOT NULL REFERENCES cuenta(codigo),
    PRIMARY KEY (sistema, codigo_externo)
);

CREATE TABLE mapa_version (
    version        integer PRIMARY KEY CHECK (version >= 1),
    estado         text NOT NULL DEFAULT 'borrador' CHECK (estado IN ('borrador', 'aprobado', 'sustituido')),
    vigente_desde  date NOT NULL,
    motivo         text NOT NULL DEFAULT '',
    creado_por     text NOT NULL,
    creado_en      timestamptz NOT NULL DEFAULT now(),
    aprobado_por   text,
    aprobado_en    timestamptz,
    CHECK (estado = 'borrador' OR (aprobado_por IS NOT NULL AND aprobado_en IS NOT NULL))
);
CREATE UNIQUE INDEX mapa_un_borrador ON mapa_version ((true)) WHERE estado = 'borrador';
CREATE UNIQUE INDEX mapa_un_aprobado ON mapa_version ((true)) WHERE estado = 'aprobado';

CREATE TABLE mapa_rubro (
    version        integer NOT NULL REFERENCES mapa_version(version),
    cuenta         text NOT NULL REFERENCES cuenta(codigo),
    rubro_b3       text NOT NULL REFERENCES rubro(clave),
    rubro_b3_2028  text NOT NULL REFERENCES rubro(clave),
    PRIMARY KEY (cuenta, version)
);

-- ══════════════════════════════════════════════════════════════════ M03 · Terceros
CREATE TABLE tercero (
    id           bigserial PRIMARY KEY,
    rfc          text NOT NULL CHECK (rfc ~ '^[A-ZÑ&]{3,4}[0-9]{6}[A-Z0-9]{3}$'),
    nombre       text NOT NULL CHECK (btrim(nombre) <> ''),
    residencia   char(3) NOT NULL DEFAULT 'MEX',
    id_fiscal    text,                                   -- identificación fiscal del país (extranjero sin RFC)
    estado       text NOT NULL DEFAULT 'activo' CHECK (estado IN ('propuesto', 'activo', 'inactivo')),
    creado_por   text NOT NULL,
    creado_en    timestamptz NOT NULL DEFAULT now()
);
-- Un expediente por RFC; el RFC genérico (público en general, extranjero) no se fusiona.
CREATE UNIQUE INDEX tercero_rfc_unico ON tercero (rfc) WHERE rfc NOT IN ('XAXX010101000', 'XEXX010101000');
CREATE INDEX tercero_rfc ON tercero (rfc);

CREATE TABLE tercero_rol (
    id          bigserial PRIMARY KEY,
    tercero_id  bigint NOT NULL REFERENCES tercero(id),
    rol         text NOT NULL CHECK (rol IN ('cliente', 'proveedor', 'socio')),
    moneda      char(3) NOT NULL DEFAULT 'MXN' REFERENCES moneda(codigo),
    subcuenta   text NOT NULL UNIQUE REFERENCES cuenta(codigo),   -- cuenta de control de sus documentos (RQ-19)
    UNIQUE (tercero_id, rol, moneda)
);

CREATE TABLE tercero_alias (
    id          bigserial PRIMARY KEY,
    tercero_id  bigint NOT NULL REFERENCES tercero(id),
    alias       text NOT NULL CHECK (btrim(alias) <> ''),
    tipo        text NOT NULL DEFAULT 'alias' CHECK (tipo IN ('alias', 'referencia_externa', 'razon_social_anterior')),
    creado_por  text NOT NULL,
    creado_en   timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX tercero_alias_unico ON tercero_alias (lower(btrim(alias)));

-- Cuenta acumulativa de la que cuelga la subcuenta de cada tercero, por rol y moneda.
CREATE TABLE control_tercero (
    rol           text NOT NULL CHECK (rol IN ('cliente', 'proveedor', 'socio')),
    moneda        char(3) NOT NULL DEFAULT 'MXN' REFERENCES moneda(codigo),
    cuenta_padre  text NOT NULL REFERENCES cuenta(codigo),
    prefijo       text NOT NULL,
    PRIMARY KEY (rol, moneda)
);

-- ══════════════════════════════════════════════════════════════════ M05 · Diario: se completa el esqueleto de F00
ALTER TABLE poliza
    ADD COLUMN ejercicio     integer NOT NULL,
    ADD COLUMN numero        integer NOT NULL CHECK (numero >= 0),
    ADD COLUMN periodo       char(7) NOT NULL REFERENCES periodo(anio_mes),
    ADD COLUMN evidencia     text NOT NULL CHECK (btrim(evidencia) <> ''),
    ADD COLUMN validado_rol  text NOT NULL CHECK (validado_rol IN ('auxiliar', 'contador')),
    ADD COLUMN revierte_a    bigint UNIQUE REFERENCES poliza(id),
    ALTER COLUMN huella_propuesta SET NOT NULL,
    DROP CONSTRAINT poliza_tipo_folio_key,
    ADD CONSTRAINT poliza_tipo_valido CHECK (tipo IN ('diario', 'ingreso', 'egreso', 'apertura', 'ajuste', 'valuacion', 'cierre', 'orden')),
    ADD CONSTRAINT poliza_folio_unico UNIQUE (ejercicio, tipo, numero),
    ADD CONSTRAINT poliza_folio_texto_unico UNIQUE (ejercicio, folio),
    ADD CONSTRAINT poliza_huella_valida CHECK (huella_propuesta ~ '^[0-9a-f]{64}$'),
    ADD CONSTRAINT poliza_fecha_en_periodo CHECK (periodo = to_char(fecha_economica, 'YYYY-MM')
                                                  AND ejercicio = extract(year FROM fecha_economica)::integer),
    ADD CONSTRAINT poliza_no_se_revierte_sola CHECK (revierte_a IS NULL OR revierte_a <> id);
CREATE INDEX poliza_periodo ON poliza (periodo, fecha_economica, id);

ALTER TABLE poliza_linea
    ADD COLUMN tercero_id  bigint REFERENCES tercero(id),
    ADD COLUMN documento   text,
    ADD CONSTRAINT poliza_linea_cuenta_fk FOREIGN KEY (cuenta) REFERENCES cuenta(codigo),
    -- C08 · equivalente = original × tipo, a dos decimales, con fuente (RQ-35).
    ADD CONSTRAINT poliza_linea_moneda_extranjera CHECK (
        (importe_original IS NULL AND tipo_cambio IS NULL AND tc_fuente IS NULL)
        OR (importe_original > 0 AND tipo_cambio > 0 AND tc_fuente IN ('FIX', 'banco', 'pactado')
            AND round(importe_original * tipo_cambio, 2) = debe + haber));
CREATE INDEX poliza_linea_cuenta ON poliza_linea (cuenta);

-- C05 · un evento económico se contabiliza una sola vez.
CREATE TABLE evento_economico (
    id          bigserial PRIMARY KEY,
    tipo        text NOT NULL CHECK (btrim(tipo) <> ''),
    origen      text NOT NULL CHECK (btrim(origen) <> ''),
    version     text NOT NULL DEFAULT '1',
    referencia  text NOT NULL DEFAULT '',
    poliza_id   bigint NOT NULL UNIQUE REFERENCES poliza(id),
    UNIQUE (tipo, origen, version)
);

-- Folio consecutivo por tipo y ejercicio; se incrementa en la misma transacción que la póliza.
CREATE TABLE folio_consecutivo (
    ejercicio  integer NOT NULL,
    tipo       text NOT NULL,
    ultimo     integer NOT NULL CHECK (ultimo >= 0),
    PRIMARY KEY (ejercicio, tipo)
);

-- Caché de saldos. La fuente de los saldos son las líneas publicadas; esta tabla se verifica contra ellas.
CREATE TABLE saldo_cuenta (
    periodo   char(7) NOT NULL REFERENCES periodo(anio_mes),
    cuenta    text NOT NULL REFERENCES cuenta(codigo),
    apertura  boolean NOT NULL DEFAULT false,
    debe      numeric(18,2) NOT NULL DEFAULT 0,
    haber     numeric(18,2) NOT NULL DEFAULT 0,
    PRIMARY KEY (periodo, cuenta, apertura)
);

-- ══════════════════════════════════════════════════════════════════ Submayor mínimo para C10 y C11
-- F03A amplía la cartera (tres ejes de estado, IVA proporcional, vencimientos) y F04 el layout (cortes,
-- movimientos, cotejo). Aquí sólo existe lo que el contrato de contabilizar() necesita.
CREATE TABLE documento_cartera (
    id          bigserial PRIMARY KEY,
    tipo        text NOT NULL CHECK (tipo IN ('CXC', 'CXP')),
    folio       text NOT NULL CHECK (btrim(folio) <> ''),
    uuid_cfdi   uuid UNIQUE,
    tercero_id  bigint NOT NULL REFERENCES tercero(id),
    cuenta      text NOT NULL REFERENCES cuenta(codigo),
    moneda      char(3) NOT NULL DEFAULT 'MXN' REFERENCES moneda(codigo),
    total       numeric(18,2) NOT NULL CHECK (total > 0),
    insoluto    numeric(18,2) NOT NULL CHECK (insoluto >= 0),          -- RQ-23
    fecha       date NOT NULL,
    poliza_id   bigint NOT NULL REFERENCES poliza(id),
    UNIQUE (tipo, tercero_id, folio),
    CHECK (insoluto <= total)
);

CREATE TABLE layout_version (
    id             bigserial PRIMARY KEY,
    mov_id         text NOT NULL CHECK (btrim(mov_id) <> ''),
    version        integer NOT NULL CHECK (version >= 1),
    estado         text NOT NULL DEFAULT 'borrador' CHECK (estado IN ('borrador', 'confirmado', 'sustituido')),
    origen         text NOT NULL DEFAULT 'despacho' CHECK (origen IN ('cliente', 'despacho', 'mixto')),
    preparo        text NOT NULL,
    confirmo       text,
    confirmado_en  timestamptz,
    evidencia      text,
    UNIQUE (mov_id, version),
    CHECK (estado = 'borrador' OR (confirmo IS NOT NULL AND confirmado_en IS NOT NULL AND btrim(coalesce(evidencia, '')) <> ''))
);

CREATE TABLE layout_aplicacion (
    id                 bigserial PRIMARY KEY,
    layout_version_id  bigint NOT NULL REFERENCES layout_version(id),
    linea              integer NOT NULL CHECK (linea >= 1),
    documento_id       bigint NOT NULL REFERENCES documento_cartera(id),
    importe            numeric(18,2) NOT NULL CHECK (importe > 0),
    UNIQUE (layout_version_id, linea)
);

CREATE TABLE aplicacion (
    id              bigserial PRIMARY KEY,
    documento_id    bigint NOT NULL REFERENCES documento_cartera(id),
    poliza_id       bigint NOT NULL REFERENCES poliza(id),
    importe         numeric(18,2) NOT NULL CHECK (importe > 0),
    iva_trasladado  numeric(18,2) NOT NULL DEFAULT 0 CHECK (iva_trasladado >= 0),    -- F03A (RQ-41)
    mov_id          text,
    layout_version  integer,                                                         -- C11 · RQ-29
    fecha_efecto    date NOT NULL,                                                   -- RQ-32
    CHECK ((mov_id IS NULL) = (layout_version IS NULL))
);
CREATE INDEX aplicacion_documento ON aplicacion (documento_id);

-- ══════════════════════════════════════════════════════════════════ Disparadores de integridad
-- Lo publicado no se edita: ni UPDATE ni DELETE, ni siquiera para el dueño de la base.
CREATE FUNCTION publicado_inmutable() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'Lo publicado no se edita (% en %): se corrige con contrapartida enlazada o con un evento trazable',
        TG_OP, TG_TABLE_NAME USING ERRCODE = 'insufficient_privilege';
END $$;
CREATE TRIGGER poliza_inmutable BEFORE UPDATE OR DELETE ON poliza FOR EACH ROW EXECUTE FUNCTION publicado_inmutable();
CREATE TRIGGER poliza_linea_inmutable BEFORE UPDATE OR DELETE ON poliza_linea FOR EACH ROW EXECUTE FUNCTION publicado_inmutable();
CREATE TRIGGER evento_inmutable BEFORE UPDATE OR DELETE ON evento_economico FOR EACH ROW EXECUTE FUNCTION publicado_inmutable();
CREATE TRIGGER aplicacion_inmutable BEFORE UPDATE OR DELETE ON aplicacion FOR EACH ROW EXECUTE FUNCTION publicado_inmutable();

-- Cuadre por póliza, diferido al COMMIT: ninguna póliza descuadrada se confirma aunque el servicio falle.
CREATE FUNCTION poliza_cuadrada() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    pid bigint; d numeric(18,2); h numeric(18,2); n integer;
BEGIN
    IF TG_TABLE_NAME = 'poliza' THEN
        pid := NEW.id;
    ELSE
        pid := NEW.poliza_id;
    END IF;
    EXECUTE format('SELECT coalesce(sum(debe), 0), coalesce(sum(haber), 0), count(*) FROM %I.poliza_linea WHERE poliza_id = $1',
                   TG_TABLE_SCHEMA) INTO d, h, n USING pid;
    IF n < 2 OR d <> h THEN
        RAISE EXCEPTION 'Póliza % descuadrada o incompleta: cargos % ≠ abonos % (% líneas)', pid, d, h, n
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NULL;
END $$;
CREATE CONSTRAINT TRIGGER poliza_cuadra AFTER INSERT ON poliza
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION poliza_cuadrada();
CREATE CONSTRAINT TRIGGER poliza_linea_cuadra AFTER INSERT ON poliza_linea
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION poliza_cuadrada();

-- Segunda barrera de C03: nadie publica en un periodo que no está abierto.
CREATE FUNCTION poliza_en_periodo_abierto() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE est text;
BEGIN
    EXECUTE format('SELECT estado FROM %I.periodo WHERE anio_mes = $1', TG_TABLE_SCHEMA) INTO est USING NEW.periodo;
    IF est IS DISTINCT FROM 'abierto' THEN
        RAISE EXCEPTION 'El periodo % no está abierto (%)', NEW.periodo, coalesce(est, 'no existe') USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER poliza_periodo_abierto BEFORE INSERT ON poliza FOR EACH ROW EXECUTE FUNCTION poliza_en_periodo_abierto();

-- Segunda barrera de C06: sólo cuentas afectables y activas reciben líneas.
CREATE FUNCTION linea_en_cuenta_afectable() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE af boolean; est text;
BEGIN
    EXECUTE format('SELECT afectable, estado FROM %I.cuenta WHERE codigo = $1', TG_TABLE_SCHEMA) INTO af, est USING NEW.cuenta;
    IF af IS NOT TRUE OR est <> 'activa' THEN
        RAISE EXCEPTION 'La cuenta % no existe, es acumulativa o está inactiva', NEW.cuenta USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER poliza_linea_cuenta_afectable BEFORE INSERT ON poliza_linea FOR EACH ROW EXECUTE FUNCTION linea_en_cuenta_afectable();

-- Regla 6 del catálogo: sin subcuentas sobre cuentas con movimientos; la cuenta superior nunca queda afectable.
CREATE FUNCTION cuenta_reglas_alta() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE con_movimientos boolean;
BEGIN
    IF NEW.padre IS NOT NULL THEN
        EXECUTE format('SELECT EXISTS (SELECT 1 FROM %I.poliza_linea WHERE cuenta = $1)', TG_TABLE_SCHEMA)
            INTO con_movimientos USING NEW.padre;
        IF con_movimientos THEN
            RAISE EXCEPTION 'La cuenta % ya tiene movimientos: no admite subcuentas', NEW.padre USING ERRCODE = 'check_violation';
        END IF;
        EXECUTE format('UPDATE %I.cuenta SET afectable = false WHERE codigo = $1 AND afectable', TG_TABLE_SCHEMA) USING NEW.padre;
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER cuenta_alta BEFORE INSERT ON cuenta FOR EACH ROW EXECUTE FUNCTION cuenta_reglas_alta();

-- Una cuenta con subcuentas no puede volverse afectable; el código, el nivel y la cuenta superior no cambian.
CREATE FUNCTION cuenta_reglas_cambio() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE con_hijas boolean; con_movimientos boolean;
BEGIN
    IF NEW.codigo <> OLD.codigo OR NEW.nivel <> OLD.nivel OR NEW.padre IS DISTINCT FROM OLD.padre THEN
        RAISE EXCEPTION 'El código, el nivel y la cuenta superior de % no se modifican', OLD.codigo USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.afectable AND NOT OLD.afectable THEN
        EXECUTE format('SELECT EXISTS (SELECT 1 FROM %I.cuenta WHERE padre = $1)', TG_TABLE_SCHEMA) INTO con_hijas USING NEW.codigo;
        IF con_hijas THEN
            RAISE EXCEPTION 'La cuenta % tiene subcuentas: sólo el último nivel es afectable', NEW.codigo USING ERRCODE = 'check_violation';
        END IF;
    END IF;
    IF NEW.naturaleza <> OLD.naturaleza OR NEW.tipo <> OLD.tipo OR (OLD.afectable AND NOT NEW.afectable) THEN
        EXECUTE format('SELECT EXISTS (SELECT 1 FROM %I.poliza_linea WHERE cuenta = $1)', TG_TABLE_SCHEMA)
            INTO con_movimientos USING NEW.codigo;
        IF con_movimientos THEN
            RAISE EXCEPTION 'La cuenta % ya tiene movimientos: su tipo, naturaleza y carácter afectable no cambian', NEW.codigo
                USING ERRCODE = 'check_violation';
        END IF;
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER cuenta_cambio BEFORE UPDATE ON cuenta FOR EACH ROW EXECUTE FUNCTION cuenta_reglas_cambio();

-- Regla 5 · una cuenta nunca se borra: se inactiva.
CREATE FUNCTION cuenta_no_se_borra() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'La cuenta % no se borra: se inactiva', OLD.codigo USING ERRCODE = 'insufficient_privilege';
END $$;
CREATE TRIGGER cuenta_sin_borrado BEFORE DELETE ON cuenta FOR EACH ROW EXECUTE FUNCTION cuenta_no_se_borra();
