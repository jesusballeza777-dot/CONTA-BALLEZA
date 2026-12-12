-- F06A · Activos fijos (biblia §9.6 · M26 · A20 · A47 · B-26 · RQ-27 · N-16 · HZ-19 · V-30)
-- La ficha del activo la confirma el contador (costo, vida, fecha de inicio de uso, tasa fiscal). La cuota mensual es
-- una propuesta por activo que el contador valida una por una; su renglón en `depreciacion` lo escribe contabilizar()
-- en la misma transacción que la póliza, y es único por activo y mes (RQ-27): repetir el mes no produce otra póliza.
-- La baja o la venta también nacen con su póliza. El papel fiscal (art. 34 y 36 LISR) no se guarda: se calcula aparte
-- con parámetros con fuente y vigencia. Se ejecuta con search_path = esquema de la empresa.

-- ══════════════════════════════════════════════════════════════════ F06A.1 · Ficha del activo
CREATE TABLE activo (
    id                    bigserial PRIMARY KEY,
    clave                 text NOT NULL UNIQUE CHECK (clave ~ '^AF-[0-9]{3,}$'),
    descripcion           text NOT NULL CHECK (btrim(descripcion) <> ''),
    categoria             text NOT NULL CHECK (categoria IN ('computo', 'mobiliario', 'automovil', 'transporte', 'maquinaria', 'edificio', 'otro')),
    cuenta                text NOT NULL REFERENCES cuenta(codigo),          -- costo
    cuenta_depreciacion   text NOT NULL REFERENCES cuenta(codigo),          -- depreciación acumulada
    cuenta_gasto          text NOT NULL REFERENCES cuenta(codigo),          -- gasto por depreciación
    sucursal              text REFERENCES sucursal(codigo),
    -- De dónde sale el costo: la línea de la póliza de compra, o evidencia cuando el activo no tiene CFDI (caso especial M26).
    poliza_id             bigint REFERENCES poliza(id),
    renglon               smallint,
    evidencia             text NOT NULL DEFAULT '',
    fecha_adquisicion     date NOT NULL,
    fecha_uso             date NOT NULL,
    costo                 numeric(18,2) NOT NULL CHECK (costo > 0),
    valor_residual        numeric(18,2) NOT NULL DEFAULT 0 CHECK (valor_residual >= 0),
    vida_meses            integer NOT NULL CHECK (vida_meses BETWEEN 1 AND 1200),
    primer_mes            char(7) NOT NULL CHECK (primer_mes ~ '^[0-9]{4}-(0[1-9]|1[0-2])$'),   -- primer mes cuya cuota propone el sistema
    -- Activo que ya venía depreciándose fuera del sistema: meses y depreciación acumulada al adoptarlo.
    meses_previos         integer NOT NULL DEFAULT 0 CHECK (meses_previos >= 0),
    depreciacion_previa   numeric(18,2) NOT NULL DEFAULT 0 CHECK (depreciacion_previa >= 0),
    -- Papel fiscal: lo que el contador validó al confirmar la ficha (N-16). El cálculo es aparte y no toca el diario.
    tasa_fiscal           numeric(6,2) NOT NULL CHECK (tasa_fiscal > 0 AND tasa_fiscal <= 100),
    moi_deducible         numeric(18,2) NOT NULL CHECK (moi_deducible >= 0),
    fuente_fiscal         text NOT NULL CHECK (btrim(fuente_fiscal) <> ''),
    estado                text NOT NULL DEFAULT 'confirmado' CHECK (estado IN ('confirmado', 'anulado')),
    motivo_anulacion      text NOT NULL DEFAULT '',
    confirmado_por        text NOT NULL CHECK (btrim(confirmado_por) <> ''),
    confirmado_en         timestamptz NOT NULL DEFAULT clock_timestamp(),
    CHECK (fecha_uso >= fecha_adquisicion),
    CHECK (valor_residual < costo AND moi_deducible <= costo),
    CHECK (meses_previos < vida_meses AND depreciacion_previa < costo - valor_residual),
    CHECK ((meses_previos = 0) = (depreciacion_previa = 0)),
    CHECK ((poliza_id IS NULL) = (renglon IS NULL)),
    CHECK (poliza_id IS NOT NULL OR btrim(evidencia) <> ''),
    CHECK ((estado = 'anulado') = (btrim(motivo_anulacion) <> ''))
);
CREATE INDEX activo_poliza ON activo (poliza_id, renglon);

-- ══════════════════════════════════════════════════════════════════ Mejora capitalizable (caso especial M26)
-- Aumenta el costo desde un mes; lo pendiente se reparte en los meses que restan (más los que la mejora agregue).
CREATE TABLE activo_mejora (
    id                 bigserial PRIMARY KEY,
    activo_id          bigint NOT NULL REFERENCES activo(id),
    fecha              date NOT NULL,
    importe            numeric(18,2) NOT NULL CHECK (importe > 0),
    desde_mes          char(7) NOT NULL CHECK (desde_mes ~ '^[0-9]{4}-(0[1-9]|1[0-2])$'),
    meses_adicionales  integer NOT NULL DEFAULT 0 CHECK (meses_adicionales >= 0),
    poliza_id          bigint REFERENCES poliza(id),
    renglon            smallint,
    evidencia          text NOT NULL DEFAULT '',
    registrada_por     text NOT NULL CHECK (btrim(registrada_por) <> ''),
    registrada_en      timestamptz NOT NULL DEFAULT clock_timestamp(),
    CHECK ((poliza_id IS NULL) = (renglon IS NULL)),
    CHECK (poliza_id IS NOT NULL OR btrim(evidencia) <> ''),
    CHECK (to_char(fecha, 'YYYY-MM') <= desde_mes)
);
CREATE INDEX activo_mejora_activo ON activo_mejora (activo_id);

-- ══════════════════════════════════════════════════════════════════ F06A.2 · Cuota mensual: única por activo y mes (RQ-27)
-- La escribe contabilizar() junto con su póliza. La contrapartida de esa póliza la marca como revertida y el mes
-- vuelve a quedar pendiente; mientras esté vigente, el índice único impide una segunda cuota del mismo mes.
CREATE TABLE depreciacion (
    id             bigserial PRIMARY KEY,
    activo_id      bigint NOT NULL REFERENCES activo(id),
    mes            char(7) NOT NULL REFERENCES periodo(anio_mes),
    numero         integer NOT NULL CHECK (numero >= 1),                 -- «mes 1 de 48»
    importe        numeric(18,2) NOT NULL CHECK (importe > 0),
    poliza_id      bigint NOT NULL REFERENCES poliza(id),
    revertida_por  bigint REFERENCES poliza(id)
);
CREATE UNIQUE INDEX depreciacion_unica ON depreciacion (activo_id, mes) WHERE revertida_por IS NULL;
CREATE INDEX depreciacion_poliza ON depreciacion (poliza_id);

CREATE FUNCTION depreciacion_control() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'Una cuota de depreciación publicada no se borra: se revierte con su contrapartida' USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF OLD.revertida_por IS NOT NULL OR NEW.revertida_por IS NULL
       OR (to_jsonb(NEW) - 'revertida_por') <> (to_jsonb(OLD) - 'revertida_por') THEN
        RAISE EXCEPTION 'Una cuota de depreciación publicada no se edita: sólo su contrapartida la marca como revertida' USING ERRCODE = 'insufficient_privilege';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER depreciacion_ctl BEFORE UPDATE OR DELETE ON depreciacion FOR EACH ROW EXECUTE FUNCTION depreciacion_control();
CREATE TRIGGER depreciacion_sin_vaciado BEFORE TRUNCATE ON depreciacion FOR EACH STATEMENT EXECUTE FUNCTION sin_vaciado();

-- ══════════════════════════════════════════════════════════════════ F06A.4 · Baja y venta
-- Una fila por baja: costo y depreciación acumulada que salen, valor en libros, precio (0 en una baja sin venta) y el
-- resultado por diferencia. Nace con su póliza; la contrapartida la marca revertida y el activo vuelve a estar en uso.
CREATE TABLE activo_baja (
    id                      bigserial PRIMARY KEY,
    activo_id               bigint NOT NULL REFERENCES activo(id),
    clase                   text NOT NULL CHECK (clase IN ('baja', 'venta')),
    fecha                   date NOT NULL,
    costo                   numeric(18,2) NOT NULL CHECK (costo > 0),
    depreciacion_acumulada  numeric(18,2) NOT NULL CHECK (depreciacion_acumulada >= 0),
    valor_libros            numeric(18,2) NOT NULL CHECK (valor_libros >= 0),
    precio                  numeric(18,2) NOT NULL CHECK (precio >= 0),
    resultado               numeric(18,2) NOT NULL,                      -- utilidad (+) o pérdida (−)
    motivo                  text NOT NULL CHECK (btrim(motivo) <> ''),
    poliza_id               bigint NOT NULL REFERENCES poliza(id),
    revertida_por           bigint REFERENCES poliza(id),
    CHECK (valor_libros = costo - depreciacion_acumulada AND resultado = precio - valor_libros),
    CHECK (clase = 'venta' OR precio = 0)
);
CREATE UNIQUE INDEX activo_baja_unica ON activo_baja (activo_id) WHERE revertida_por IS NULL;

CREATE FUNCTION activo_baja_control() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'La baja de un activo no se borra: se revierte con su contrapartida' USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF OLD.revertida_por IS NOT NULL OR NEW.revertida_por IS NULL
       OR (to_jsonb(NEW) - 'revertida_por') <> (to_jsonb(OLD) - 'revertida_por') THEN
        RAISE EXCEPTION 'La baja de un activo no se edita: sólo su contrapartida la marca como revertida' USING ERRCODE = 'insufficient_privilege';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER activo_baja_ctl BEFORE UPDATE OR DELETE ON activo_baja FOR EACH ROW EXECUTE FUNCTION activo_baja_control();
CREATE TRIGGER activo_baja_sin_vaciado BEFORE TRUNCATE ON activo_baja FOR EACH STATEMENT EXECUTE FUNCTION sin_vaciado();

-- ══════════════════════════════════════════════════════════════════ La ficha y la mejora no se borran ni se reescriben
-- Una ficha confirmada sólo cambia para anularse (con motivo) y sólo si no tiene cuotas ni baja vigentes. Corregir un
-- dato es anular la ficha y confirmar otra: la decisión del contador queda entera en las dos.
CREATE FUNCTION activo_control() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE usado boolean;
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'La ficha de un activo no se borra: se anula con motivo' USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF OLD.estado <> 'confirmado' OR NEW.estado <> 'anulado'
       OR (to_jsonb(NEW) - 'estado' - 'motivo_anulacion') <> (to_jsonb(OLD) - 'estado' - 'motivo_anulacion') THEN
        RAISE EXCEPTION 'La ficha % está confirmada: no se edita; se anula con motivo y se confirma otra', OLD.clave USING ERRCODE = 'insufficient_privilege';
    END IF;
    EXECUTE format('SELECT EXISTS (SELECT 1 FROM %1$I.depreciacion WHERE activo_id = $1 AND revertida_por IS NULL) '
                   'OR EXISTS (SELECT 1 FROM %1$I.activo_baja WHERE activo_id = $1 AND revertida_por IS NULL)', TG_TABLE_SCHEMA)
        INTO usado USING OLD.id;
    IF usado THEN
        RAISE EXCEPTION 'La ficha % ya tiene cuotas o baja publicadas: primero se revierten con su contrapartida', OLD.clave
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER activo_ctl BEFORE UPDATE OR DELETE ON activo FOR EACH ROW EXECUTE FUNCTION activo_control();
CREATE TRIGGER activo_sin_vaciado BEFORE TRUNCATE ON activo FOR EACH STATEMENT EXECUTE FUNCTION sin_vaciado();

CREATE FUNCTION activo_mejora_control() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'Una mejora capitalizada no se edita ni se borra' USING ERRCODE = 'insufficient_privilege';
END $$;
CREATE TRIGGER activo_mejora_ctl BEFORE UPDATE OR DELETE ON activo_mejora FOR EACH ROW EXECUTE FUNCTION activo_mejora_control();
CREATE TRIGGER activo_mejora_sin_vaciado BEFORE TRUNCATE ON activo_mejora FOR EACH STATEMENT EXECUTE FUNCTION sin_vaciado();

-- ══════════════════════════════════════════════════════════════════ HZ-19 · Declaración del contador
-- Una empresa sin activos fijos (o que los concilia fuera del sistema) cierra con la declaración del contador para ese
-- periodo. Se retira con motivo; no se borra. F07 la pide en la lista de cierre.
CREATE TABLE declaracion_activos (
    id             bigserial PRIMARY KEY,
    periodo        char(7) NOT NULL REFERENCES periodo(anio_mes),
    clase          text NOT NULL CHECK (clase IN ('sin_activos', 'conciliacion_externa')),
    texto          text NOT NULL CHECK (btrim(texto) <> ''),
    declarada_por  text NOT NULL CHECK (btrim(declarada_por) <> ''),
    declarada_en   timestamptz NOT NULL DEFAULT clock_timestamp(),
    retirada_por   text,
    retirada_en    timestamptz,
    motivo_retiro  text NOT NULL DEFAULT '',
    CHECK ((retirada_en IS NULL) = (retirada_por IS NULL)),
    CHECK ((retirada_en IS NULL) = (btrim(motivo_retiro) = ''))
);
CREATE UNIQUE INDEX declaracion_activos_vigente ON declaracion_activos (periodo) WHERE retirada_en IS NULL;

CREATE FUNCTION declaracion_activos_control() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'Una declaración del contador no se borra: se retira con motivo' USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF OLD.retirada_en IS NOT NULL OR NEW.retirada_en IS NULL
       OR (to_jsonb(NEW) - 'retirada_en' - 'retirada_por' - 'motivo_retiro') <> (to_jsonb(OLD) - 'retirada_en' - 'retirada_por' - 'motivo_retiro') THEN
        RAISE EXCEPTION 'Una declaración del contador no se edita: se retira con motivo, una vez' USING ERRCODE = 'insufficient_privilege';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER declaracion_activos_ctl BEFORE UPDATE OR DELETE ON declaracion_activos FOR EACH ROW EXECUTE FUNCTION declaracion_activos_control();
CREATE TRIGGER declaracion_activos_sin_vaciado BEFORE TRUNCATE ON declaracion_activos FOR EACH STATEMENT EXECUTE FUNCTION sin_vaciado();

-- ══════════════════════════════════════════════════════════════════ Parámetros con fuente y vigencia (regla 9)
-- Política contable del inicio de la depreciación y papel fiscal (N-16: porcentajes máximos del art. 34 LISR y tope de
-- automóviles del art. 36). El perfil fiscal es preliminar: el contador valida la tasa al confirmar cada ficha.
INSERT INTO parametro (clave, valor, fuente, vigente_desde, definido_por) VALUES
    ('activos.inicio_depreciacion', '0', 'Política contable del despacho (laboratorio P3: laptop comprada el 14/01, mes 1 de 48 el 31/01): '
     '0 = la primera cuota es la del mes de inicio de uso; 1 = la del mes siguiente. La confirma el contador por empresa.', '2020-01-01', 'plantilla'),
    ('lisr.art34.computo', '30', 'Art. 34 fracc. VII LISR: 30 % para equipo de cómputo (N-16). Preliminar: lo valida el contador.', '2020-01-01', 'plantilla'),
    ('lisr.art34.mobiliario', '10', 'Art. 34 fracc. III LISR: 10 % para mobiliario y equipo de oficina. Preliminar: lo valida el contador.', '2020-01-01', 'plantilla'),
    ('lisr.art34.automovil', '25', 'Art. 34 fracc. VI LISR: 25 % para automóviles. Preliminar: lo valida el contador.', '2020-01-01', 'plantilla'),
    ('lisr.art34.transporte', '25', 'Art. 34 fracc. VI LISR: 25 % para autobuses, camiones de carga, tractocamiones, montacargas y remolques. '
     'Preliminar: lo valida el contador.', '2020-01-01', 'plantilla'),
    ('lisr.art34.maquinaria', '10', 'Art. 35 fracc. XIV LISR: 10 % para maquinaria y equipo en actividades no especificadas. '
     'Preliminar: lo valida el contador según la actividad.', '2020-01-01', 'plantilla'),
    ('lisr.art34.edificio', '5', 'Art. 34 fracc. I inciso b) LISR: 5 % para construcciones. Preliminar: lo valida el contador.', '2020-01-01', 'plantilla'),
    ('lisr.art34.otro', '10', 'Art. 34 y 35 LISR: 10 % por omisión para otros activos fijos. Preliminar: lo valida el contador.', '2020-01-01', 'plantilla'),
    ('lisr.art36.tope_automovil', '175000', 'Art. 36 fracc. II LISR: las inversiones en automóviles son deducibles hasta por 175,000 pesos. '
     'Preliminar: lo valida el contador.', '2020-01-01', 'plantilla')
ON CONFLICT DO NOTHING;

-- ══════════════════════════════════════════════════════════════════ Rubro para lo que queda por cobrar de la venta de un activo
-- La venta de un activo no es una cuenta por cobrar a clientes. El rubro existe en la plantilla nueva; aquí se agrega a
-- las empresas que ya tenían catálogo. Sin cuentas asignadas no aparece en ningún estado.
INSERT INTO rubro (clave, presentacion, estado_financiero, nombre, orden)
SELECT v.clave, v.presentacion, 'situacion', 'Otras cuentas por cobrar', 3
FROM (VALUES ('OTRAS_CUENTAS_POR_COBRAR', 'B3'), ('N_OTRAS_CUENTAS_POR_COBRAR', 'B3_2028')) AS v(clave, presentacion)
WHERE EXISTS (SELECT 1 FROM rubro)
ON CONFLICT DO NOTHING;
