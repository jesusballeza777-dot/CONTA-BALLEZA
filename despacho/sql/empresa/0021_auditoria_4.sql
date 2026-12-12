-- Auditoría F06A–F12 · barreras que faltaban en la base de datos.
-- Se ejecuta con search_path = esquema de la empresa.

-- ══════════════════════════════════════════════════════════════════ K2 · DEC-40 también mira los meses posteriores cerrados
-- Reabrir un mes cambia los saldos con los que abrieron los meses cerrados que le siguen. Si de uno de ellos ya salió una
-- declaración, una balanza o un paquete, la reapertura lleva la firma del socio: el disparador sólo miraba el propio periodo.
CREATE OR REPLACE FUNCTION reapertura_control() RETURNS trigger LANGUAGE plpgsql AS $$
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
        -- DEC-40 · con efecto externo (declaración presentada, balanza enviada o paquete publicado) reabrir lleva dos firmas:
        -- el del propio periodo y el de cualquier mes posterior que siga cerrado.
        EXECUTE format(
            'SELECT EXISTS (SELECT 1 FROM %1$I.efecto_externo x WHERE x.periodo = $1 OR (x.periodo > $1 AND EXISTS '
            '   (SELECT 1 FROM %1$I.cierre c WHERE c.periodo = x.periodo AND c.estado = ''cerrado''))) '
            'OR EXISTS (SELECT 1 FROM %1$I.entrega e JOIN %1$I.paquete p ON p.id = e.paquete_id WHERE p.periodo = $1 OR (p.periodo > $1 '
            '   AND EXISTS (SELECT 1 FROM %1$I.cierre c WHERE c.periodo = p.periodo AND c.estado = ''cerrado'')))', TG_TABLE_SCHEMA)
            INTO externo USING NEW.periodo;
        IF (externo OR NEW.requiere_socio) AND NEW.cofirmada_por IS NULL THEN
            RAISE EXCEPTION 'La reapertura de % tiene efecto externo: falta la firma del socio (DEC-40)', NEW.periodo
                USING ERRCODE = 'insufficient_privilege';
        END IF;
    END IF;
    RETURN NEW;
END $$;

-- ══════════════════════════════════════════════════════════════════ K3 · §10.7 opción B sin callejón
-- La decisión de registrar un comprobante tardío en el periodo abierto era inmutable: si ese periodo se cerraba antes de
-- validar la póliza, el comprobante quedaba sin salida. Ahora la fecha puede avanzar —y sólo avanzar— cuando el periodo de
-- la fecha decidida ya no está abierto; el servicio deja el cambio en la bitácora. Nada más se reescribe y no se borra.
CREATE OR REPLACE FUNCTION documento_tardio_control() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE abierto boolean;
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'La decisión sobre un documento tardío no se borra' USING ERRCODE = 'insufficient_privilege';
    END IF;
    EXECUTE format('SELECT EXISTS (SELECT 1 FROM %I.periodo WHERE anio_mes = $1 AND estado = ''abierto'')', TG_TABLE_SCHEMA)
        INTO abierto USING to_char(OLD.fecha, 'YYYY-MM');
    IF abierto OR NEW.fecha <= OLD.fecha
       OR (NEW.documento_id, NEW.periodo, NEW.reapertura_id) IS DISTINCT FROM (OLD.documento_id, OLD.periodo, OLD.reapertura_id) THEN
        RAISE EXCEPTION 'La decisión sobre un documento tardío sólo mueve su fecha hacia adelante, y sólo si el periodo decidido ya cerró'
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS documento_tardio_fijo ON documento_tardio;
CREATE TRIGGER documento_tardio_fijo BEFORE UPDATE OR DELETE ON documento_tardio FOR EACH ROW EXECUTE FUNCTION documento_tardio_control();

-- ══════════════════════════════════════════════════════════════════ F8 · La resolución ampara lo que el fiscalista vio
-- Huella de la clave, el importe y lo que el faltante declare. Si el faltante cambia después, la resolución deja de valer y
-- se decide de nuevo. Las resoluciones anteriores no la traen (NULL) y siguen valiendo.
ALTER TABLE resolucion_fiscal ADD COLUMN IF NOT EXISTS huella text CHECK (huella IS NULL OR huella ~ '^[0-9a-f]{16}$');

-- ══════════════════════════════════════════════════════════════════ F9 · Un parámetro firmado se sustituye dentro del ejercicio
-- Una reforma a medio año o un valor firmado por error no tenían salida: la vigencia cerrada no se movía. Ahora sólo se
-- acorta —nunca se alarga ni se abre— y sólo hasta la víspera de otro valor firmado de la misma clave que lo releva.
CREATE OR REPLACE FUNCTION parametro_fiscal_control() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE relevo boolean;
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'Un parámetro fiscal no se borra: se cierra su vigencia' USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF (NEW.clave, NEW.valor, NEW.unidad, NEW.fuente, NEW.consultado_el, NEW.vigente_desde, NEW.propuesto_por, NEW.propuesto_en)
       IS DISTINCT FROM (OLD.clave, OLD.valor, OLD.unidad, OLD.fuente, OLD.consultado_el, OLD.vigente_desde, OLD.propuesto_por, OLD.propuesto_en) THEN
        RAISE EXCEPTION 'Un parámetro fiscal no se edita: se propone uno nuevo con su fuente y su vigencia' USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF OLD.firmado_por IS NOT NULL AND (NEW.firmado_por, NEW.firmado_en) IS DISTINCT FROM (OLD.firmado_por, OLD.firmado_en) THEN
        RAISE EXCEPTION 'La firma de un parámetro fiscal no se cambia ni se retira' USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF OLD.vigente_hasta IS NOT NULL AND NEW.vigente_hasta IS DISTINCT FROM OLD.vigente_hasta THEN
        IF NEW.vigente_hasta IS NULL OR NEW.vigente_hasta > OLD.vigente_hasta THEN
            RAISE EXCEPTION 'La vigencia cerrada de un parámetro fiscal no se alarga ni se abre' USING ERRCODE = 'insufficient_privilege';
        END IF;
        EXECUTE format('SELECT EXISTS (SELECT 1 FROM %I.parametro_fiscal WHERE clave = $1 AND id <> $2 AND firmado_por IS NOT NULL '
                       'AND vigente_desde = $3 + 1)', TG_TABLE_SCHEMA) INTO relevo USING NEW.clave, NEW.id, NEW.vigente_hasta;
        IF OLD.firmado_por IS NULL OR NOT relevo THEN
            RAISE EXCEPTION 'La vigencia de un parámetro fiscal sólo se acorta hasta la víspera del valor firmado que lo releva'
                USING ERRCODE = 'insufficient_privilege';
        END IF;
    END IF;
    RETURN NEW;
END $$;

-- P4 · El número de cierres conciliados que exige la transición es un parámetro (`paralelo.cierres_conciliados`), no el código:
-- la base sólo exige que el acta traiga al menos un cierre. El servicio verifica el parámetro al proponer y al decidir.
ALTER TABLE acta_transicion DROP CONSTRAINT IF EXISTS acta_transicion_cierres_check;
ALTER TABLE acta_transicion ADD CONSTRAINT acta_transicion_cierres_check
    CHECK (jsonb_typeof(cierres) = 'array' AND jsonb_array_length(cierres) >= 1);
