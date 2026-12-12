-- Auditoría F05–F06 · barreras que faltaban en la base de datos.
-- Se ejecuta con search_path = esquema de la empresa.

-- ══════════════════════════════════════════════════════════════════ Sin vaciado (TRUNCATE) en tablas de evidencia de F05
-- El resto de las tablas de evidencia ya lo tenía. Vaciar `medicion_recorrido` borraría la evidencia del criterio de cierre
-- de F05; vaciar `asignacion_dimension_parte` dejaría asignaciones sin partes (su control de suma sólo dispara al insertar).
CREATE TRIGGER filtro_guardado_sin_vaciado BEFORE TRUNCATE ON filtro_guardado FOR EACH STATEMENT EXECUTE FUNCTION sin_vaciado();
CREATE TRIGGER medicion_recorrido_sin_vaciado BEFORE TRUNCATE ON medicion_recorrido FOR EACH STATEMENT EXECUTE FUNCTION sin_vaciado();
CREATE TRIGGER asignacion_dimension_parte_sin_vaciado BEFORE TRUNCATE ON asignacion_dimension_parte FOR EACH STATEMENT EXECUTE FUNCTION sin_vaciado();
CREATE TRIGGER documento_sucursal_sin_vaciado BEFORE TRUNCATE ON documento_sucursal FOR EACH STATEMENT EXECUTE FUNCTION sin_vaciado();
CREATE TRIGGER responsable_dimension_sin_vaciado BEFORE TRUNCATE ON responsable_dimension FOR EACH STATEMENT EXECUTE FUNCTION sin_vaciado();
CREATE TRIGGER regla_reparto_parte_sin_vaciado BEFORE TRUNCATE ON regla_reparto_parte FOR EACH STATEMENT EXECUTE FUNCTION sin_vaciado();

-- ══════════════════════════════════════════════════════════════════ F06 · una emisión sólo queda «sustituida» por su sucesora
-- El disparador de F06 dejaba marcar «sustituido» sin que existiera la versión siguiente: el periodo se quedaba sin emisión
-- vigente y sin sucesora. Ahora se comprueba al final de la transacción (la sustitución y el alta de la vN+1 van juntas).
CREATE FUNCTION emision_estado_sucesora() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE hay boolean;
BEGIN
    EXECUTE format('SELECT EXISTS (SELECT 1 FROM %I.emision_estado WHERE sustituye_id = $1)', TG_TABLE_SCHEMA) INTO hay USING NEW.id;
    IF NOT hay THEN
        RAISE EXCEPTION 'La emisión v% de % no puede quedar sustituida sin la versión que la sustituye', NEW.version, NEW.periodo
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NULL;
END $$;
CREATE CONSTRAINT TRIGGER emision_estado_sucesora_ctl AFTER UPDATE ON emision_estado DEFERRABLE INITIALLY DEFERRED
    FOR EACH ROW WHEN (NEW.estado = 'sustituido') EXECUTE FUNCTION emision_estado_sucesora();
