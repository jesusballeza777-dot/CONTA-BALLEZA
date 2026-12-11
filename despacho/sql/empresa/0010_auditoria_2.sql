-- Auditoría F03–F04FX · Barreras de base de datos que faltaban (reglas 5 y 9 de CLAUDE.md).
-- Lo que el servicio ya cuidaba ahora también lo impide la base, aunque el código que corra con el rol web se equivoque:
--   · un layout confirmado no se edita ni recibe renglones nuevos (V-46): una corrección es la versión siguiente;
--   · un parámetro no se reescribe en su sitio: sólo se cierra su vigencia, una vez (regla 9);
--   · una cuenta bancaria no cambia de cuenta contable, tipo, signo ni moneda;
--   · un documento de cartera no cambia de identidad: sólo se mueven sus saldos;
--   · un vale repuesto no cambia de reposición: sólo puede liberarse (la reposición que nadie validó se reidentificó).

-- ══════════════════════════════════════════════════════════════════ Layout (V-46)
CREATE FUNCTION layout_version_control() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'Una versión del layout no se borra (V-46)' USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF (NEW.mov_id, NEW.version) IS DISTINCT FROM (OLD.mov_id, OLD.version) THEN
        RAISE EXCEPTION 'Una versión del layout no cambia de movimiento ni de número (V-46)' USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF OLD.estado = 'borrador' THEN
        IF NEW.estado = 'sustituido' THEN
            RAISE EXCEPTION 'Un layout en borrador se confirma; sólo un confirmado se sustituye' USING ERRCODE = 'insufficient_privilege';
        END IF;
        RETURN NEW;
    END IF;
    IF NOT (OLD.estado = 'confirmado' AND NEW.estado = 'sustituido')
       OR (to_jsonb(NEW) - 'estado') IS DISTINCT FROM (to_jsonb(OLD) - 'estado') THEN
        RAISE EXCEPTION 'El layout v% de % ya está %: no se edita. Una corrección es la versión siguiente (V-46)',
            OLD.version, OLD.mov_id, OLD.estado USING ERRCODE = 'insufficient_privilege';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER layout_version_ctl BEFORE UPDATE OR DELETE ON layout_version FOR EACH ROW EXECUTE FUNCTION layout_version_control();
CREATE TRIGGER layout_version_sin_vaciado BEFORE TRUNCATE ON layout_version FOR EACH STATEMENT EXECUTE FUNCTION sin_vaciado();

CREATE FUNCTION layout_aplicacion_control() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP <> 'INSERT' THEN
        RAISE EXCEPTION 'Los renglones de un layout no se editan ni se borran (V-46)' USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF (SELECT estado FROM layout_version WHERE id = NEW.layout_version_id) IS DISTINCT FROM 'borrador' THEN
        RAISE EXCEPTION 'El layout ya está confirmado: no admite renglones nuevos (V-46)' USING ERRCODE = 'insufficient_privilege';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER layout_aplicacion_ctl BEFORE INSERT OR UPDATE OR DELETE ON layout_aplicacion FOR EACH ROW EXECUTE FUNCTION layout_aplicacion_control();
CREATE TRIGGER layout_aplicacion_sin_vaciado BEFORE TRUNCATE ON layout_aplicacion FOR EACH STATEMENT EXECUTE FUNCTION sin_vaciado();

-- ══════════════════════════════════════════════════════════════════ Parámetros (regla 9)
CREATE FUNCTION parametro_control() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF OLD.vigente_hasta IS NOT NULL OR NEW.vigente_hasta IS NULL
       OR (to_jsonb(NEW) - 'vigente_hasta') IS DISTINCT FROM (to_jsonb(OLD) - 'vigente_hasta') THEN
        RAISE EXCEPTION 'El parámetro % (desde %) no se reescribe: un valor nuevo entra con su propia vigencia y el anterior sólo se cierra, una vez',
            OLD.clave, OLD.vigente_desde USING ERRCODE = 'insufficient_privilege';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER parametro_ctl BEFORE UPDATE ON parametro FOR EACH ROW EXECUTE FUNCTION parametro_control();

-- ══════════════════════════════════════════════════════════════════ Cuenta bancaria
CREATE FUNCTION cuenta_bancaria_control() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'Una cuenta bancaria no se borra: se inactiva' USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF (NEW.id, NEW.cuenta, NEW.tipo, NEW.signo, NEW.moneda) IS DISTINCT FROM (OLD.id, OLD.cuenta, OLD.tipo, OLD.signo, OLD.moneda) THEN
        RAISE EXCEPTION 'La cuenta bancaria % no cambia de cuenta contable, tipo, signo ni moneda: sus cortes y movimientos ya se leyeron así',
            OLD.alias USING ERRCODE = 'insufficient_privilege';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER cuenta_bancaria_ctl BEFORE UPDATE OR DELETE ON cuenta_bancaria FOR EACH ROW EXECUTE FUNCTION cuenta_bancaria_control();

-- ══════════════════════════════════════════════════════════════════ Documento de cartera
-- Sólo se mueven sus saldos (insoluto, unidades, IVA pendiente y en tránsito); los escribe el servicio contable.
CREATE FUNCTION documento_cartera_control() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'Un documento de cartera no se borra: se corrige con contrapartida' USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF (to_jsonb(NEW) - 'insoluto' - 'insoluto_original' - 'iva_pendiente' - 'iva_en_transito')
       IS DISTINCT FROM (to_jsonb(OLD) - 'insoluto' - 'insoluto_original' - 'iva_pendiente' - 'iva_en_transito') THEN
        RAISE EXCEPTION 'El documento % no cambia de identidad (tercero, cuenta, total, fecha, póliza): sólo se mueven sus saldos',
            OLD.folio USING ERRCODE = 'insufficient_privilege';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER documento_cartera_ctl BEFORE UPDATE OR DELETE ON documento_cartera FOR EACH ROW EXECUTE FUNCTION documento_cartera_control();

-- ══════════════════════════════════════════════════════════════════ Vale de caja chica (DEC-34)
-- La reposición se marca al identificar el retiro. Si ese retiro se reidentifica antes de validarse, los vales vuelven a
-- estar por reponer (reposicion → NULL, con su evento en la bitácora); nunca pasan directo a otra reposición.
CREATE OR REPLACE FUNCTION vale_caja_control() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'Un vale no se borra' USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF (to_jsonb(NEW) - 'consumo' - 'reposicion') IS DISTINCT FROM (to_jsonb(OLD) - 'consumo' - 'reposicion') THEN
        RAISE EXCEPTION 'El vale % no se edita: sólo avanza de capturado a validado y a repuesto', OLD.folio USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF OLD.reposicion IS NOT NULL AND NEW.reposicion IS NOT NULL AND NEW.reposicion <> OLD.reposicion THEN
        RAISE EXCEPTION 'El vale % ya fue repuesto con %', OLD.folio, OLD.reposicion USING ERRCODE = 'insufficient_privilege';
    END IF;
    RETURN NEW;
END $$;
