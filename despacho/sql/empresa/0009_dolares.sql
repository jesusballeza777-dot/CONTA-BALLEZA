-- F04FX · Dólares (biblia §9 · M34 · A07 · A54 · B-26 · DEC-37 · RQ-35)
-- Una partida en moneda extranjera pasa por tres momentos —reconocimiento, liquidación y valuación— y en cada uno se
-- conservan las unidades originales, el tipo de cambio con su fuente y el equivalente en pesos. El único que escribe
-- `valuacion` y los saldos de `documento_cartera` sigue siendo contabilizar() (rol del servicio contable).

-- ══════════════════════════════════════════════════════════════════ F04FX.1 · Tipos de cambio (RQ-35)
-- Un tipo se guarda con su fuente, sus tres fechas (N-11: el FIX se determina un día hábil, se publica el siguiente y
-- se usa al siguiente de su publicación) y su finalidad: el contable (NIF B-15) y el fiscal (art. 20 CFF, N-12) son
-- renglones distintos. `fecha` es el día cuyas operaciones se convierten con este tipo. Un tipo no se edita ni se
-- borra: se sustituye por otro renglón, con motivo.
CREATE TABLE tipo_cambio (
    id                   bigserial PRIMARY KEY,
    moneda               char(3) NOT NULL REFERENCES moneda(codigo) CHECK (moneda <> 'MXN'),
    finalidad            text NOT NULL CHECK (finalidad IN ('contable', 'fiscal')),
    fecha                date NOT NULL,                      -- fecha de uso
    fecha_determinacion  date NOT NULL,
    fecha_publicacion    date NOT NULL,
    valor                numeric(18,6) NOT NULL CHECK (valor > 0),
    fuente               text NOT NULL CHECK (fuente IN ('FIX', 'DOF', 'banco', 'pactado')),
    referencia           text NOT NULL CHECK (btrim(referencia) <> ''),      -- dónde consta: DOF del día, comunicado, contrato
    estado               text NOT NULL DEFAULT 'vigente' CHECK (estado IN ('vigente', 'sustituido')),
    sustituye_a          bigint REFERENCES tipo_cambio(id),
    motivo               text NOT NULL DEFAULT '',
    registrado_por       text NOT NULL,
    registrado_en        timestamptz NOT NULL DEFAULT clock_timestamp(),
    CHECK (fecha_determinacion <= fecha_publicacion AND fecha_determinacion <= fecha),
    CHECK (sustituye_a IS NULL OR btrim(motivo) <> '')
);
CREATE UNIQUE INDEX tipo_cambio_vigente ON tipo_cambio (moneda, finalidad, fecha) WHERE estado = 'vigente';

CREATE FUNCTION tipo_cambio_control() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'Un tipo de cambio no se borra: se sustituye por otro, con motivo' USING ERRCODE = 'insufficient_privilege';
    END IF;
    -- Lo único que cambia es el estado, una vez: vigente → sustituido.
    IF OLD.estado <> 'vigente' OR NEW.estado <> 'sustituido'
       OR (to_jsonb(NEW) - 'estado') <> (to_jsonb(OLD) - 'estado') THEN
        RAISE EXCEPTION 'Un tipo de cambio registrado no se edita: se sustituye por otro, con motivo' USING ERRCODE = 'insufficient_privilege';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER tipo_cambio_ctl BEFORE UPDATE OR DELETE ON tipo_cambio FOR EACH ROW EXECUTE FUNCTION tipo_cambio_control();
CREATE TRIGGER tipo_cambio_sin_vaciado BEFORE TRUNCATE ON tipo_cambio FOR EACH STATEMENT EXECUTE FUNCTION sin_vaciado();

-- ══════════════════════════════════════════════════════════════════ Líneas: «valor en libros» como fuente
-- La línea que liquida una partida la saca a su valor en libros (porción del saldo valuado), no a un tipo publicado:
-- su fuente es «libros» y su tipo es el implícito (pesos ÷ unidades). El resto sigue cuadrando original × tipo.
ALTER TABLE poliza_linea DROP CONSTRAINT poliza_linea_moneda_extranjera;
ALTER TABLE poliza_linea ADD CONSTRAINT poliza_linea_moneda_extranjera CHECK (
    (importe_original IS NULL AND tipo_cambio IS NULL AND tc_fuente IS NULL)
    OR (importe_original > 0 AND tipo_cambio > 0 AND tc_fuente IN ('FIX', 'banco', 'pactado')
        AND round(importe_original * tipo_cambio, 2) = debe + haber)
    OR (importe_original > 0 AND tipo_cambio > 0 AND tc_fuente = 'libros'
        AND round((debe + haber) / importe_original, 6) = tipo_cambio));

-- ══════════════════════════════════════════════════════════════════ Documento y aplicación: unidades y pesos
-- `total` e `insoluto` son pesos (valor en libros: cuadra con la subcuenta de control, RQ-19). Un documento en moneda
-- extranjera guarda además sus unidades originales; su valor en libros cambia con la valuación de cierre y por eso
-- puede quedar por encima del total con que se reconoció.
ALTER TABLE documento_cartera
    ADD COLUMN total_original     numeric(18,2) CHECK (total_original > 0),
    ADD COLUMN insoluto_original  numeric(18,2) CHECK (insoluto_original >= 0);
ALTER TABLE documento_cartera DROP CONSTRAINT documento_cartera_check;
ALTER TABLE documento_cartera
    ADD CONSTRAINT documento_cartera_check CHECK (total_original IS NOT NULL OR insoluto <= total),
    ADD CONSTRAINT documento_cartera_original CHECK (
        (moneda = 'MXN' AND total_original IS NULL AND insoluto_original IS NULL)
        OR (moneda <> 'MXN' AND total_original IS NOT NULL AND insoluto_original IS NOT NULL
            AND insoluto_original <= total_original AND (insoluto_original = 0) = (insoluto = 0)));

ALTER TABLE aplicacion ADD COLUMN importe_original numeric(18,2)
    CHECK (importe_original IS NULL OR (importe_original <> 0 AND (importe_original > 0) = (importe > 0)));

-- El layout de un movimiento con moneda extranjera guarda el tipo del movimiento y su fuente. Sus renglones van en la
-- moneda del documento (unidades): es lo que el cliente dice que pagó de cada factura.
ALTER TABLE layout_version
    ADD COLUMN tipo_cambio  numeric(18,6) CHECK (tipo_cambio > 0),
    ADD COLUMN tc_fuente    text CHECK (tc_fuente IN ('FIX', 'banco', 'pactado')),
    ADD CONSTRAINT layout_version_tc CHECK ((tipo_cambio IS NULL) = (tc_fuente IS NULL));

-- ══════════════════════════════════════════════════════════════════ F04FX.3 · Valuación de cierre (única por partida y mes)
-- Una fila por partida monetaria valuada: un documento de cartera o una cuenta de efectivo en moneda extranjera.
-- La escribe contabilizar() junto con su póliza. `diferencia` = valor valuado − valor en libros (con signo de la partida).
-- Con la política «con reversión» (DEC-37) la contrapartida del día 1 la marca como revertida.
CREATE TABLE valuacion (
    id              bigserial PRIMARY KEY,
    periodo         char(7) NOT NULL REFERENCES periodo(anio_mes),
    fecha           date NOT NULL,
    documento_id    bigint REFERENCES documento_cartera(id),
    cuenta          text NOT NULL REFERENCES cuenta(codigo),
    moneda          char(3) NOT NULL REFERENCES moneda(codigo) CHECK (moneda <> 'MXN'),
    unidades        numeric(18,2) NOT NULL CHECK (unidades > 0),
    valor_libros    numeric(18,2) NOT NULL,
    tipo_cambio     numeric(18,6) NOT NULL CHECK (tipo_cambio > 0),
    tipo_cambio_id  bigint NOT NULL REFERENCES tipo_cambio(id),
    valor_valuado   numeric(18,2) NOT NULL,
    diferencia      numeric(18,2) NOT NULL CHECK (diferencia <> 0),
    politica        text NOT NULL CHECK (politica IN ('sin_reversion', 'con_reversion')),
    poliza_id       bigint NOT NULL REFERENCES poliza(id),
    revertida_por   bigint REFERENCES poliza(id),
    CHECK (valor_valuado = round(unidades * tipo_cambio, 2) AND diferencia = valor_valuado - valor_libros)
);
CREATE UNIQUE INDEX valuacion_documento ON valuacion (periodo, documento_id) WHERE documento_id IS NOT NULL AND revertida_por IS NULL;
CREATE UNIQUE INDEX valuacion_cuenta ON valuacion (periodo, cuenta) WHERE documento_id IS NULL AND revertida_por IS NULL;
CREATE INDEX valuacion_doc ON valuacion (documento_id);

CREATE FUNCTION valuacion_control() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'Una valuación publicada no se borra: se revierte con su contrapartida' USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF OLD.revertida_por IS NOT NULL OR NEW.revertida_por IS NULL
       OR (to_jsonb(NEW) - 'revertida_por') <> (to_jsonb(OLD) - 'revertida_por') THEN
        RAISE EXCEPTION 'Una valuación publicada no se edita: sólo su contrapartida la marca como revertida' USING ERRCODE = 'insufficient_privilege';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER valuacion_ctl BEFORE UPDATE OR DELETE ON valuacion FOR EACH ROW EXECUTE FUNCTION valuacion_control();
CREATE TRIGGER valuacion_sin_vaciado BEFORE TRUNCATE ON valuacion FOR EACH STATEMENT EXECUTE FUNCTION sin_vaciado();

-- ══════════════════════════════════════════════════════════════════ DEC-37 · política de valuación, con fuente y vigencia
-- 0 = sin reversión automática (el mes siguiente parte del valor valuado) · 1 = con reversión el día 1.
-- Las dos dan el mismo resultado acumulado; el contador elige por empresa.
INSERT INTO parametro (clave, valor, fuente, vigente_desde, definido_por) VALUES
    ('valuacion.con_reversion', '0', 'DEC-37 · Plan Maestro V6: valuación sin reversión automática; el mes siguiente parte del valor valuado. '
     'Por validar con el contador de la empresa.', '2020-01-01', 'plantilla')
ON CONFLICT DO NOTHING;

-- Las cuentas de control en dólares (subcuenta por tercero y moneda) y las cuentas de función del resultado cambiario
-- no nacen aquí: las habilita el contador por empresa con `dolares.habilitar_moneda()`, antes de aceptar un cliente
-- con dólares (criterio de cierre de F04FX).
