-- Auditoría F00–F02 · segundas barreras en la base de datos. No cambia ninguna cifra: cierra caminos que antes
-- sólo detenía el código de la aplicación.

-- ══════════════════════════════════════════════════════════════════ Lo publicado tampoco se vacía (regla 5)
-- Los disparadores de fila no ven un TRUNCATE. Éste lo impide incluso al dueño de la base.
CREATE FUNCTION sin_vaciado() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'La tabla % no se vacía: lo publicado y sus originales se conservan', TG_TABLE_NAME
        USING ERRCODE = 'insufficient_privilege';
END $$;
CREATE TRIGGER bitacora_sin_vaciado BEFORE TRUNCATE ON bitacora FOR EACH STATEMENT EXECUTE FUNCTION sin_vaciado();
CREATE TRIGGER poliza_sin_vaciado BEFORE TRUNCATE ON poliza FOR EACH STATEMENT EXECUTE FUNCTION sin_vaciado();
CREATE TRIGGER poliza_linea_sin_vaciado BEFORE TRUNCATE ON poliza_linea FOR EACH STATEMENT EXECUTE FUNCTION sin_vaciado();
CREATE TRIGGER evento_sin_vaciado BEFORE TRUNCATE ON evento_economico FOR EACH STATEMENT EXECUTE FUNCTION sin_vaciado();
CREATE TRIGGER aplicacion_sin_vaciado BEFORE TRUNCATE ON aplicacion FOR EACH STATEMENT EXECUTE FUNCTION sin_vaciado();
CREATE TRIGGER documento_cartera_sin_vaciado BEFORE TRUNCATE ON documento_cartera FOR EACH STATEMENT EXECUTE FUNCTION sin_vaciado();
CREATE TRIGGER fuente_archivo_sin_vaciado BEFORE TRUNCATE ON fuente_archivo FOR EACH STATEMENT EXECUTE FUNCTION sin_vaciado();
CREATE TRIGGER documento_fiscal_sin_vaciado BEFORE TRUNCATE ON documento_fiscal FOR EACH STATEMENT EXECUTE FUNCTION sin_vaciado();
CREATE TRIGGER propuesta_sin_vaciado BEFORE TRUNCATE ON propuesta FOR EACH STATEMENT EXECUTE FUNCTION sin_vaciado();
CREATE TRIGGER ingesta_rechazo_sin_vaciado BEFORE TRUNCATE ON ingesta_rechazo FOR EACH STATEMENT EXECUTE FUNCTION sin_vaciado();
CREATE TRIGGER metadato_carga_sin_vaciado BEFORE TRUNCATE ON metadato_carga FOR EACH STATEMENT EXECUTE FUNCTION sin_vaciado();
CREATE TRIGGER cfdi_metadato_sin_vaciado BEFORE TRUNCATE ON cfdi_metadato FOR EACH STATEMENT EXECUTE FUNCTION sin_vaciado();
CREATE TRIGGER hallazgo_sin_vaciado BEFORE TRUNCATE ON hallazgo FOR EACH STATEMENT EXECUTE FUNCTION sin_vaciado();

-- ══════════════════════════════════════════════════════════════════ Una póliza publicada no recibe más líneas
-- Las líneas nacen en la misma transacción que su póliza (contabilizar() inserta ambas) y en periodo abierto.
-- Sin esto, quien tuviera el rol del servicio podría agregar un par de líneas cuadradas a una póliza ya publicada,
-- incluso de un periodo cerrado: el cuadre seguiría en cero y ningún otro disparador lo vería.
CREATE FUNCTION linea_en_poliza_nueva() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE creada timestamptz; per text; est text;
BEGIN
    EXECUTE format('SELECT validado_en, periodo FROM %I.poliza WHERE id = $1', TG_TABLE_SCHEMA) INTO creada, per USING NEW.poliza_id;
    IF creada IS DISTINCT FROM transaction_timestamp() THEN
        RAISE EXCEPTION 'La póliza % ya está publicada: no recibe más líneas; se corrige con contrapartida', NEW.poliza_id
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    EXECUTE format('SELECT estado FROM %I.periodo WHERE anio_mes = $1', TG_TABLE_SCHEMA) INTO est USING per;
    IF est IS DISTINCT FROM 'abierto' THEN
        RAISE EXCEPTION 'El periodo % no está abierto (%)', per, coalesce(est, 'no existe') USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER poliza_linea_en_poliza_nueva BEFORE INSERT ON poliza_linea FOR EACH ROW EXECUTE FUNCTION linea_en_poliza_nueva();

-- ══════════════════════════════════════════════════════════════════ Subcuenta nueva ↔ línea en la cuenta superior
-- Dos transacciones simultáneas (una abre la subcuenta, otra publica una línea en la cuenta superior) no se veían entre
-- sí. Ahora se piden el mismo candado: compartido quien publica, exclusivo quien abre la subcuenta.
CREATE OR REPLACE FUNCTION linea_en_cuenta_afectable() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE af boolean; est text;
BEGIN
    PERFORM pg_advisory_xact_lock_shared(hashtextextended(TG_TABLE_SCHEMA || '|cuenta|' || NEW.cuenta, 0));
    EXECUTE format('SELECT afectable, estado FROM %I.cuenta WHERE codigo = $1', TG_TABLE_SCHEMA) INTO af, est USING NEW.cuenta;
    IF af IS NOT TRUE OR est <> 'activa' THEN
        RAISE EXCEPTION 'La cuenta % no existe, es acumulativa o está inactiva', NEW.cuenta USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END $$;

CREATE OR REPLACE FUNCTION cuenta_reglas_alta() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE con_movimientos boolean;
BEGIN
    IF NEW.padre IS NOT NULL THEN
        PERFORM pg_advisory_xact_lock(hashtextextended(TG_TABLE_SCHEMA || '|cuenta|' || NEW.padre, 0));
        EXECUTE format('SELECT EXISTS (SELECT 1 FROM %I.poliza_linea WHERE cuenta = $1)', TG_TABLE_SCHEMA)
            INTO con_movimientos USING NEW.padre;
        IF con_movimientos THEN
            RAISE EXCEPTION 'La cuenta % ya tiene movimientos: no admite subcuentas', NEW.padre USING ERRCODE = 'check_violation';
        END IF;
        EXECUTE format('UPDATE %I.cuenta SET afectable = false WHERE codigo = $1 AND afectable', TG_TABLE_SCHEMA) USING NEW.padre;
    END IF;
    RETURN NEW;
END $$;

-- Inactivar una cuenta mientras otra transacción publica en ella: mismo candado.
CREATE OR REPLACE FUNCTION cuenta_reglas_cambio() RETURNS trigger LANGUAGE plpgsql AS $$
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
    IF NEW.naturaleza <> OLD.naturaleza OR NEW.tipo <> OLD.tipo OR NEW.moneda <> OLD.moneda OR (OLD.afectable AND NOT NEW.afectable) THEN
        IF pg_trigger_depth() = 1 THEN
            -- Cambio directo (no el que hace cuenta_reglas_alta, que ya tiene el candado exclusivo).
            PERFORM pg_advisory_xact_lock(hashtextextended(TG_TABLE_SCHEMA || '|cuenta|' || NEW.codigo, 0));
        END IF;
        EXECUTE format('SELECT EXISTS (SELECT 1 FROM %I.poliza_linea WHERE cuenta = $1)', TG_TABLE_SCHEMA)
            INTO con_movimientos USING NEW.codigo;
        IF con_movimientos THEN
            RAISE EXCEPTION 'La cuenta % ya tiene movimientos: su tipo, naturaleza, moneda y carácter afectable no cambian', NEW.codigo
                USING ERRCODE = 'check_violation';
        END IF;
    END IF;
    RETURN NEW;
END $$;

-- ══════════════════════════════════════════════════════════════════ M01 · El perfil con vigencia no se reescribe
-- Una vigencia se cierra (vigente_hasta) y se confirma (confirmado_por, estado_fiscal) una vez; lo demás no cambia.
-- Un cambio de régimen o de moneda es una vigencia nueva, con motivo.
CREATE FUNCTION perfil_vigencia_control() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'Una vigencia del perfil no se borra' USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF (to_jsonb(NEW) - ARRAY['vigente_hasta', 'estado_fiscal', 'confirmado_por', 'confirmado_en'])
       IS DISTINCT FROM (to_jsonb(OLD) - ARRAY['vigente_hasta', 'estado_fiscal', 'confirmado_por', 'confirmado_en']) THEN
        RAISE EXCEPTION 'El perfil vigente desde % no se edita: se abre una vigencia nueva con su motivo', OLD.vigente_desde
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF (OLD.vigente_hasta IS NOT NULL AND NEW.vigente_hasta IS DISTINCT FROM OLD.vigente_hasta)
       OR (OLD.confirmado_por IS NOT NULL AND (NEW.confirmado_por IS DISTINCT FROM OLD.confirmado_por
                                               OR NEW.confirmado_en IS DISTINCT FROM OLD.confirmado_en))
       OR (OLD.estado_fiscal = 'confirmado' AND NEW.estado_fiscal <> 'confirmado') THEN
        RAISE EXCEPTION 'El cierre y la confirmación del perfil vigente desde % ya quedaron registrados', OLD.vigente_desde
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER perfil_vigencia_control BEFORE UPDATE OR DELETE ON perfil_vigencia
    FOR EACH ROW EXECUTE FUNCTION perfil_vigencia_control();

-- ══════════════════════════════════════════════════════════════════ F02 · Una carga de metadatos se puede anular
-- El rango de fechas lo declara una persona. Si se equivocó, el contador anula la carga con motivo: el archivo y sus
-- filas se conservan (son hechos del SAT), pero el rango deja de contar como cobertura. No se borra ni se edita.
ALTER TABLE metadato_carga
    ADD COLUMN anulada_en     timestamptz,
    ADD COLUMN anulada_por    text,
    ADD COLUMN anulada_motivo text,
    ADD CONSTRAINT metadato_carga_anulacion_completa CHECK (
        (anulada_en IS NULL AND anulada_por IS NULL AND anulada_motivo IS NULL)
        OR (anulada_en IS NOT NULL AND btrim(anulada_por) <> '' AND btrim(anulada_motivo) <> ''));
-- La misma huella puede volver a declararse con el mismo rango después de anular la carga anterior.
ALTER TABLE metadato_carga DROP CONSTRAINT metadato_carga_fuente_id_sentido_desde_hasta_key;
CREATE UNIQUE INDEX metadato_carga_vigente_unica ON metadato_carga (fuente_id, sentido, desde, hasta) WHERE anulada_en IS NULL;

DROP TRIGGER metadato_carga_inmutable ON metadato_carga;
CREATE FUNCTION metadato_carga_control() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'Una carga de metadatos no se borra: se anula con motivo' USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF (to_jsonb(NEW) - ARRAY['anulada_en', 'anulada_por', 'anulada_motivo'])
       IS DISTINCT FROM (to_jsonb(OLD) - ARRAY['anulada_en', 'anulada_por', 'anulada_motivo']) THEN
        RAISE EXCEPTION 'La carga de metadatos % no se edita', OLD.id USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF OLD.anulada_en IS NOT NULL OR NEW.anulada_en IS NULL THEN
        RAISE EXCEPTION 'La carga de metadatos % sólo puede anularse, una vez', OLD.id USING ERRCODE = 'insufficient_privilege';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER metadato_carga_control BEFORE UPDATE OR DELETE ON metadato_carga
    FOR EACH ROW EXECUTE FUNCTION metadato_carga_control();

-- ══════════════════════════════════════════════════════════════════ El mes anterior al inicio sólo recibe la apertura
-- La apertura con los saldos iniciales se fecha el último día del mes anterior al primer periodo de trabajo. Ese mes
-- nace para recibirla y nada más: antes quedaba abierto para cualquier póliza.
ALTER TABLE periodo ADD COLUMN solo_apertura boolean NOT NULL DEFAULT false;
UPDATE periodo p SET solo_apertura = true
 WHERE p.anio_mes = (SELECT min(anio_mes) FROM periodo)
   AND EXISTS (SELECT 1 FROM poliza x WHERE x.periodo = p.anio_mes AND x.tipo = 'apertura')
   AND NOT EXISTS (SELECT 1 FROM poliza x WHERE x.periodo = p.anio_mes AND x.tipo <> 'apertura')
   AND EXISTS (SELECT 1 FROM periodo q WHERE q.anio_mes > p.anio_mes);

CREATE OR REPLACE FUNCTION poliza_en_periodo_abierto() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE est text; solo boolean;
BEGIN
    EXECUTE format('SELECT estado, solo_apertura FROM %I.periodo WHERE anio_mes = $1', TG_TABLE_SCHEMA) INTO est, solo USING NEW.periodo;
    IF est IS DISTINCT FROM 'abierto' THEN
        RAISE EXCEPTION 'El periodo % no está abierto (%)', NEW.periodo, coalesce(est, 'no existe') USING ERRCODE = 'check_violation';
    END IF;
    IF solo AND NEW.tipo <> 'apertura' THEN
        RAISE EXCEPTION 'El periodo % es anterior al inicio de la contabilidad: sólo recibe la apertura', NEW.periodo
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END $$;

-- La marca no se quita ni se pone después: un periodo no cambia de naturaleza.
CREATE FUNCTION periodo_control() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.anio_mes <> OLD.anio_mes OR NEW.solo_apertura <> OLD.solo_apertura THEN
        RAISE EXCEPTION 'El periodo % no cambia de mes ni de naturaleza', OLD.anio_mes USING ERRCODE = 'insufficient_privilege';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER periodo_control BEFORE UPDATE ON periodo FOR EACH ROW EXECUTE FUNCTION periodo_control();
