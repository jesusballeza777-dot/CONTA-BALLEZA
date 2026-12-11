-- F04 · Bancos, layout, rectificación y conciliación (M07, M23, M27, M28, M29 · A05, A06, A17, A36, A39, A44, A48 · B-18, B-21, B-24)
-- Del estado original al saldo en libros y al saldo de cada factura. El original bancario dice qué pasó; el layout
-- confirmado dice a qué corresponde; la póliza la publica contabilizar(), como siempre (regla 1). Nada de lo que
-- se crea aquí es el diario: cortes, movimientos, layout, aclaraciones, partidas en tránsito y conciliaciones son
-- capa de propuesta y de evidencia. La rectificación de una aplicación (DEC-31) sí toca el submayor: la escribe el
-- servicio contable y la aprueba el contador.

-- ══════════════════════════════════════════════════════════════════ Parámetros (regla 9)
INSERT INTO parametro (clave, valor, fuente, vigente_desde, definido_por) VALUES
    ('iva.cheque_al_cobro', '1', 'DEC-25 [C]: el pasivo se cancela al emitir el cheque; el IVA sigue pendiente hasta que el banco lo refleja (1 = sí, 0 = al emitir). Lo confirma el contador.',
     '2020-01-01', 'plantilla'),
    ('banco.dias_aclaracion', '2', 'Plazo del despacho para que el cliente responda una aclaración de un movimiento bancario (prototipo B-21). Por confirmar.',
     '2020-01-01', 'plantilla'),
    ('caja.tope_efectivo', '2000', 'Art. 27 fr. III LISR: pagos en efectivo mayores a $2,000 no son deducibles. Tope por confirmar con el fiscalista.',
     '2020-01-01', 'plantilla'),
    ('prestamo.efectivo_aviso', '600000', 'Art. 76 fr. XVI LISR: préstamos recibidos en efectivo mayores a $600,000 se informan (aviso 86-A). Por confirmar con el fiscalista.',
     '2020-01-01', 'plantilla'),
    ('prestamo.dias_aviso', '15', 'Art. 76 fr. XVI LISR: el aviso se presenta dentro de los 15 días siguientes. Por confirmar con el fiscalista.',
     '2020-01-01', 'plantilla');

-- ══════════════════════════════════════════════════════════════════ Cuentas bancarias y mapeos
-- Una cuenta bancaria (o una tarjeta de crédito, M28) es una cuenta contable afectable de esta empresa: «la cuenta debe
-- pertenecer al RFC de la ruta» se cumple porque vive en su esquema. `signo`: +1 el saldo crece con los abonos (banco);
-- −1 el saldo es lo que se debe y crece con los cargos (tarjeta).
CREATE TABLE cuenta_bancaria (
    id           bigserial PRIMARY KEY,
    cuenta       text NOT NULL UNIQUE REFERENCES cuenta(codigo),
    tipo         text NOT NULL DEFAULT 'banco' CHECK (tipo IN ('banco', 'tarjeta')),
    signo        smallint NOT NULL DEFAULT 1 CHECK (signo IN (1, -1)),
    banco        text NOT NULL CHECK (btrim(banco) <> ''),
    alias        text NOT NULL UNIQUE CHECK (btrim(alias) <> ''),
    terminacion  text NOT NULL DEFAULT '',
    moneda       char(3) NOT NULL DEFAULT 'MXN' REFERENCES moneda(codigo),
    mapeo_clave  text NOT NULL DEFAULT 'contrato',
    estado       text NOT NULL DEFAULT 'activa' CHECK (estado IN ('activa', 'inactiva')),
    creada_por   text NOT NULL,
    creada_en    timestamptz NOT NULL DEFAULT clock_timestamp(),
    CHECK ((tipo = 'tarjeta') = (signo = -1))
);
CREATE TRIGGER cuenta_bancaria_sin_vaciado BEFORE TRUNCATE ON cuenta_bancaria FOR EACH STATEMENT EXECUTE FUNCTION sin_vaciado();

-- Mapeo de columnas del adaptador, con versión: cada corte guarda con cuál se leyó (contrato §8.1, version_mapeo).
CREATE TABLE mapeo_bancario (
    id          bigserial PRIMARY KEY,
    clave       text NOT NULL CHECK (clave ~ '^[a-z][a-z0-9_]*$'),
    version     integer NOT NULL CHECK (version >= 1),
    definicion  jsonb NOT NULL,
    fuente      text NOT NULL CHECK (btrim(fuente) <> ''),
    creado_por  text NOT NULL,
    creado_en   timestamptz NOT NULL DEFAULT clock_timestamp(),
    UNIQUE (clave, version)
);
CREATE TRIGGER mapeo_bancario_inmutable BEFORE UPDATE OR DELETE ON mapeo_bancario FOR EACH ROW EXECUTE FUNCTION publicado_inmutable();
CREATE TRIGGER mapeo_bancario_sin_vaciado BEFORE TRUNCATE ON mapeo_bancario FOR EACH STATEMENT EXECUTE FUNCTION sin_vaciado();
INSERT INTO mapeo_bancario (clave, version, definicion, fuente, creado_por) VALUES ('contrato', 1, '{
  "columnas": {
    "mov_id": ["mov_id", "id", "id movimiento", "folio banco", "no. operacion", "numero de operacion"],
    "fecha_op": ["fecha_op", "fecha", "fecha operacion", "fecha de operacion"],
    "fecha_valor": ["fecha_valor", "fecha valor", "fecha de valor"],
    "referencia": ["referencia", "ref"],
    "descripcion": ["descripcion", "concepto", "detalle"],
    "cargo": ["cargo", "cargos", "retiro", "retiros"],
    "abono": ["abono", "abonos", "deposito", "depositos"],
    "saldo_corrido": ["saldo_corrido", "saldo"],
    "importe_original": ["importe_original"],
    "moneda": ["moneda"]
  },
  "fechas": ["%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y"],
  "pdf": "^(?P<mov_id>\\S+)\\s+(?P<fecha_op>\\d{2}/\\d{2}/\\d{4})\\s+(?P<descripcion>.+?)\\s+(?P<cargo>[\\d,]+\\.\\d{2}|-)\\s+(?P<abono>[\\d,]+\\.\\d{2}|-)\\s+(?P<saldo_corrido>-?[\\d,]+\\.\\d{2})$"
}'::jsonb, 'Contrato del layout bancario (biblia §8.1, anexo layout_bancario_contrato.csv)', 'plantilla');

-- ══════════════════════════════════════════════════════════════════ Cortes y movimientos (F04.1, F04.2)
-- Un corte sólo existe si cuadra: saldo inicial + abonos − cargos = saldo final (en una tarjeta, al revés). El CHECK lo
-- garantiza aunque el importador falle. El original se conserva con su huella y el corte no se edita.
CREATE TABLE corte_bancario (
    id                  bigserial PRIMARY KEY,
    corte_id            text NOT NULL UNIQUE CHECK (btrim(corte_id) <> ''),
    cuenta_bancaria_id  bigint NOT NULL REFERENCES cuenta_bancaria(id),
    clase               text NOT NULL DEFAULT 'corte' CHECK (clase IN ('corte', 'definitivo')),
    signo               smallint NOT NULL CHECK (signo IN (1, -1)),
    fecha_ini           date NOT NULL,
    fecha_fin           date NOT NULL,
    saldo_ini           numeric(18,2) NOT NULL,
    saldo_fin           numeric(18,2) NOT NULL,
    abonos              numeric(18,2) NOT NULL CHECK (abonos >= 0),
    cargos              numeric(18,2) NOT NULL CHECK (cargos >= 0),
    renglones           integer NOT NULL CHECK (renglones >= 0),
    nuevos              integer NOT NULL CHECK (nuevos >= 0),
    reconocidos         integer NOT NULL CHECK (reconocidos >= 0),
    origen              text NOT NULL CHECK (origen IN ('PDF', 'Excel', 'CSV', 'captura')),
    fuente_id           bigint NOT NULL REFERENCES fuente_archivo(id),
    hash_archivo        char(64) NOT NULL CHECK (hash_archivo ~ '^[0-9a-f]{64}$'),
    mapeo_clave         text NOT NULL,
    mapeo_version       integer NOT NULL,
    preparo             text NOT NULL,
    confirmo            text NOT NULL,
    importado_en        timestamptz NOT NULL DEFAULT clock_timestamp(),
    CHECK (fecha_fin >= fecha_ini),
    CHECK (renglones = nuevos + reconocidos OR clase = 'definitivo'),
    CONSTRAINT corte_cuadra CHECK (saldo_ini + signo * (abonos - cargos) = saldo_fin)                  -- A44 · V-38
);
CREATE INDEX corte_bancario_cuenta ON corte_bancario (cuenta_bancaria_id, fecha_fin);
CREATE TRIGGER corte_bancario_inmutable BEFORE UPDATE OR DELETE ON corte_bancario FOR EACH ROW EXECUTE FUNCTION publicado_inmutable();
CREATE TRIGGER corte_bancario_sin_vaciado BEFORE TRUNCATE ON corte_bancario FOR EACH STATEMENT EXECUTE FUNCTION sin_vaciado();

-- Un renglón del original, literal. `mov_id` es el identificador del banco o, a falta de él, huella + ordinal entre
-- renglones idénticos del mismo día (F4: dos pagos iguales se conservan). Único en la empresa: es la llave del layout,
-- de la aplicación (C11) y del evento económico. El renglón nunca se edita.
CREATE TABLE movimiento_bancario (
    id                  bigserial PRIMARY KEY,
    cuenta_bancaria_id  bigint NOT NULL REFERENCES cuenta_bancaria(id),
    mov_id              text NOT NULL UNIQUE CHECK (btrim(mov_id) <> ''),
    id_banco            text,
    corte_id            bigint NOT NULL REFERENCES corte_bancario(id),
    ordinal             integer NOT NULL CHECK (ordinal >= 1),
    fecha_op            date NOT NULL,
    fecha_valor         date,
    referencia          text NOT NULL DEFAULT '',
    descripcion         text NOT NULL DEFAULT '',
    cargo               numeric(18,2) NOT NULL DEFAULT 0 CHECK (cargo >= 0),
    abono               numeric(18,2) NOT NULL DEFAULT 0 CHECK (abono >= 0),
    saldo_corrido       numeric(18,2),
    importe_original    numeric(18,2),
    moneda              char(3) NOT NULL DEFAULT 'MXN' REFERENCES moneda(codigo),
    huella              char(64) NOT NULL CHECK (huella ~ '^[0-9a-f]{64}$'),
    CHECK ((cargo > 0 AND abono = 0) OR (abono > 0 AND cargo = 0))
);
CREATE INDEX movimiento_bancario_cuenta ON movimiento_bancario (cuenta_bancaria_id, fecha_op, id);
CREATE TRIGGER movimiento_bancario_inmutable BEFORE UPDATE OR DELETE ON movimiento_bancario FOR EACH ROW EXECUTE FUNCTION publicado_inmutable();
CREATE TRIGGER movimiento_bancario_sin_vaciado BEFORE TRUNCATE ON movimiento_bancario FOR EACH STATEMENT EXECUTE FUNCTION sin_vaciado();

-- Cada aparición de un renglón en un corte: el mismo renglón en dos cortes es un solo movimiento (un solo efecto).
CREATE TABLE corte_movimiento (
    corte_id       bigint NOT NULL REFERENCES corte_bancario(id),
    ordinal        integer NOT NULL CHECK (ordinal >= 1),
    movimiento_id  bigint NOT NULL REFERENCES movimiento_bancario(id),
    nuevo          boolean NOT NULL,
    PRIMARY KEY (corte_id, ordinal)
);
CREATE TRIGGER corte_movimiento_inmutable BEFORE UPDATE OR DELETE ON corte_movimiento FOR EACH ROW EXECUTE FUNCTION publicado_inmutable();
CREATE TRIGGER corte_movimiento_sin_vaciado BEFORE TRUNCATE ON corte_movimiento FOR EACH STATEMENT EXECUTE FUNCTION sin_vaciado();

-- ══════════════════════════════════════════════════════════════════ Partidas en tránsito (F04.5)
-- Un cheque entregado o un depósito hecho que el banco todavía no refleja: vive en libros con su fecha y se concilia
-- cuando llega el renglón del banco. Su clave es la llave del layout y de la póliza (igual que un mov_id).
CREATE TABLE partida_transito (
    id                  bigserial PRIMARY KEY,
    clave               text NOT NULL UNIQUE CHECK (btrim(clave) <> ''),
    cuenta_bancaria_id  bigint NOT NULL REFERENCES cuenta_bancaria(id),
    tipo                text NOT NULL CHECK (tipo IN ('cheque', 'deposito')),
    fecha_libro         date NOT NULL,
    importe             numeric(18,2) NOT NULL CHECK (importe > 0),
    concepto            text NOT NULL CHECK (btrim(concepto) <> ''),
    evidencia           text NOT NULL CHECK (btrim(evidencia) <> ''),
    creada_por          text NOT NULL,
    creada_en           timestamptz NOT NULL DEFAULT clock_timestamp(),
    movimiento_id       bigint UNIQUE REFERENCES movimiento_bancario(id),      -- el renglón del banco que la refleja
    ligada_por          text,
    ligada_en           timestamptz,
    CHECK ((movimiento_id IS NULL) = (ligada_por IS NULL) AND (movimiento_id IS NULL) = (ligada_en IS NULL))
);
CREATE FUNCTION partida_transito_control() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'Una partida en tránsito no se borra' USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF OLD.movimiento_id IS NOT NULL
       OR (NEW.clave, NEW.cuenta_bancaria_id, NEW.tipo, NEW.fecha_libro, NEW.importe, NEW.concepto, NEW.evidencia, NEW.creada_por, NEW.creada_en)
          IS DISTINCT FROM
          (OLD.clave, OLD.cuenta_bancaria_id, OLD.tipo, OLD.fecha_libro, OLD.importe, OLD.concepto, OLD.evidencia, OLD.creada_por, OLD.creada_en) THEN
        RAISE EXCEPTION 'La partida en tránsito % sólo admite ligarse una vez a su renglón del banco', OLD.clave USING ERRCODE = 'insufficient_privilege';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER partida_transito_ctl BEFORE UPDATE OR DELETE ON partida_transito FOR EACH ROW EXECUTE FUNCTION partida_transito_control();
CREATE TRIGGER partida_transito_sin_vaciado BEFORE TRUNCATE ON partida_transito FOR EACH STATEMENT EXECUTE FUNCTION sin_vaciado();

-- ══════════════════════════════════════════════════════════════════ Layout de identificación (F04.3 · M23)
-- Una versión por movimiento: naturaleza, tercero y a qué se aplica. Lo que no es una factura (comisión, caja, préstamo,
-- traspaso…) se desglosa por cuenta. Sólo la versión mayor confirmada es vigente (V-46); el original nunca se edita.
ALTER TABLE layout_version
    ADD COLUMN naturaleza  text CHECK (naturaleza IN ('cobro', 'pago', 'anticipo', 'traspaso', 'comision', 'prestamo', 'caja', 'tarjeta',
                                                      'nomina', 'pendiente', 'impuestos', 'otro')),
    ADD COLUMN tercero_id  bigint REFERENCES tercero(id),
    ADD COLUMN clave       text,                                   -- clave del traspaso, contrato del préstamo, fondo de caja
    ADD COLUMN partida_id  bigint REFERENCES partida_transito(id), -- el renglón del banco refleja esta partida en tránsito
    ADD COLUMN fuente_id   bigint REFERENCES fuente_archivo(id),   -- el archivo del layout, si llegó en archivo
    ADD COLUMN nota        text NOT NULL DEFAULT '';
ALTER TABLE layout_aplicacion ALTER COLUMN documento_id DROP NOT NULL;
ALTER TABLE layout_aplicacion
    ADD COLUMN cuenta          text REFERENCES cuenta(codigo),
    ADD COLUMN concepto        text NOT NULL DEFAULT '',
    ADD COLUMN saldo_anterior  numeric(18,2),
    ADD COLUMN saldo_posterior numeric(18,2) CHECK (saldo_posterior IS NULL OR saldo_posterior >= 0),
    ADD CONSTRAINT layout_aplicacion_destino CHECK ((documento_id IS NOT NULL) <> (cuenta IS NOT NULL));
CREATE INDEX layout_version_mov ON layout_version (mov_id, estado);

-- Aclaración de un movimiento (BAN-003: cobro ambiguo; renglón sin referencia suficiente). Tiene plazo; el contador la
-- resuelve o aprueba llevar el depósito a «por identificar» (205-99).
CREATE TABLE aclaracion_bancaria (
    id              bigserial PRIMARY KEY,
    clave           text NOT NULL UNIQUE,
    movimiento_id   bigint NOT NULL REFERENCES movimiento_bancario(id),
    motivo          text NOT NULL CHECK (btrim(motivo) <> ''),
    detalle         jsonb NOT NULL DEFAULT '{}'::jsonb,
    vence           date NOT NULL,
    pedida_por      text NOT NULL,
    pedida_en       timestamptz NOT NULL DEFAULT clock_timestamp(),
    estado          text NOT NULL DEFAULT 'abierta' CHECK (estado IN ('abierta', 'respondida', 'por_identificar')),
    respuesta       text,
    respondida_por  text,
    respondida_en   timestamptz,
    CHECK ((estado = 'abierta') = (respondida_por IS NULL) AND (respondida_por IS NULL) = (respondida_en IS NULL)),
    CHECK (estado = 'abierta' OR btrim(coalesce(respuesta, '')) <> '')
);
CREATE UNIQUE INDEX aclaracion_bancaria_abierta ON aclaracion_bancaria (movimiento_id) WHERE estado = 'abierta';
CREATE FUNCTION aclaracion_bancaria_control() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'Una aclaración no se borra' USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF OLD.estado <> 'abierta'
       OR (NEW.clave, NEW.movimiento_id, NEW.motivo, NEW.detalle, NEW.vence, NEW.pedida_por, NEW.pedida_en)
          IS DISTINCT FROM (OLD.clave, OLD.movimiento_id, OLD.motivo, OLD.detalle, OLD.vence, OLD.pedida_por, OLD.pedida_en) THEN
        RAISE EXCEPTION 'La aclaración % no se edita: sólo se responde una vez', OLD.clave USING ERRCODE = 'insufficient_privilege';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER aclaracion_bancaria_ctl BEFORE UPDATE OR DELETE ON aclaracion_bancaria FOR EACH ROW EXECUTE FUNCTION aclaracion_bancaria_control();
CREATE TRIGGER aclaracion_bancaria_sin_vaciado BEFORE TRUNCATE ON aclaracion_bancaria FOR EACH STATEMENT EXECUTE FUNCTION sin_vaciado();

-- ══════════════════════════════════════════════════════════════════ Cartera: cheque en tránsito y rectificación
-- DEC-25: el cheque cancela el pasivo al emitirse, pero su IVA sigue pendiente (119) hasta que el banco lo refleja.
-- `iva_en_transito` es la parte del IVA pendiente que ya no tiene saldo detrás: un documento liquidado sólo puede
-- conservar IVA pendiente por ese concepto.
ALTER TABLE documento_cartera ADD COLUMN iva_en_transito numeric(18,2) NOT NULL DEFAULT 0 CHECK (iva_en_transito >= 0);
ALTER TABLE documento_cartera DROP CONSTRAINT documento_cartera_liquidado;
ALTER TABLE documento_cartera
    ADD CONSTRAINT documento_cartera_transito CHECK (iva_en_transito <= iva_pendiente),
    ADD CONSTRAINT documento_cartera_liquidado CHECK (insoluto > 0 OR iva_pendiente = iva_en_transito);

-- Clases nuevas de aplicación:
--   cheque         pago con cheque en tránsito: reduce el saldo; su IVA queda en tránsito (iva_transito > 0).
--   iva_cheque     el banco reflejó el cheque: importe 0; el IVA pasa de pendiente a pagado (iva_transito < 0).
--   rectificacion  el layout vN+1 cambió el folio (DEC-31): devuelve el saldo al documento anterior, sin póliza.
ALTER TABLE aplicacion DROP CONSTRAINT aplicacion_clase_check;
ALTER TABLE aplicacion DROP CONSTRAINT aplicacion_importe_check;
ALTER TABLE aplicacion DROP CONSTRAINT aplicacion_iva_check;
ALTER TABLE aplicacion DROP CONSTRAINT aplicacion_reversion_check;
ALTER TABLE aplicacion
    ADD COLUMN iva_transito      numeric(18,2) NOT NULL DEFAULT 0,
    ADD COLUMN rectificacion_id  bigint,
    ADD CONSTRAINT aplicacion_clase_check CHECK (clase IN ('cobro', 'pago', 'nota', 'anticipo', 'cancelacion', 'reversion',
                                                           'cheque', 'iva_cheque', 'rectificacion')),
    ADD CONSTRAINT aplicacion_importe_check CHECK (CASE WHEN clase IN ('reversion', 'rectificacion') THEN importe <= 0
                                                        WHEN clase = 'iva_cheque' THEN importe = 0 ELSE importe > 0 END),
    ADD CONSTRAINT aplicacion_efecto_check CHECK (importe <> 0 OR iva_trasladado <> 0),
    ADD CONSTRAINT aplicacion_iva_check CHECK (iva_trasladado = 0 OR (iva_trasladado < 0) = (clase IN ('reversion', 'rectificacion'))),
    ADD CONSTRAINT aplicacion_reversion_check CHECK ((clase IN ('reversion', 'rectificacion')) = (revierte_a IS NOT NULL)),
    ADD CONSTRAINT aplicacion_transito_check CHECK (iva_transito = 0 OR clase IN ('cheque', 'iva_cheque', 'reversion'));

-- A36 · El evento RECTIFICA_APLICACION: quién lo pidió (el layout nuevo), quién lo aprobó, las dos versiones y la huella.
-- Sin póliza cuando no cambia cuenta, tercero ni IVA; con póliza de reclasificación o de ajuste de IVA en otro caso.
CREATE TABLE rectificacion (
    id               bigserial PRIMARY KEY,
    mov_id           text NOT NULL,
    layout_anterior  integer NOT NULL,
    layout_nuevo     integer NOT NULL,
    clase            text NOT NULL CHECK (clase IN ('evento', 'reclasificacion')),
    estado           text NOT NULL DEFAULT 'pendiente' CHECK (estado IN ('pendiente', 'aprobada', 'sustituida')),
    poliza_id        bigint NOT NULL REFERENCES poliza(id),             -- la póliza publicada cuya aplicación se rectifica
    detalle          jsonb NOT NULL,
    solicitada_por   text NOT NULL,
    solicitada_en    timestamptz NOT NULL DEFAULT clock_timestamp(),
    motivo           text,
    aprobada_por     text,
    aprobada_en      timestamptz,
    huella           char(64),
    poliza_ajuste_id bigint REFERENCES poliza(id),                      -- la póliza de reclasificación, cuando la hay
    UNIQUE (mov_id, layout_nuevo),
    CHECK (layout_nuevo > layout_anterior),
    CHECK ((estado = 'aprobada') = (aprobada_por IS NOT NULL) AND (aprobada_por IS NULL) = (aprobada_en IS NULL)),
    CHECK (estado <> 'aprobada' OR (btrim(coalesce(motivo, '')) <> '' AND huella ~ '^[0-9a-f]{64}$'))
);
CREATE UNIQUE INDEX rectificacion_pendiente ON rectificacion (mov_id) WHERE estado = 'pendiente';
CREATE FUNCTION rectificacion_control() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'Una rectificación no se borra' USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF OLD.estado <> 'pendiente'
       OR (NEW.mov_id, NEW.layout_anterior, NEW.layout_nuevo, NEW.clase, NEW.poliza_id, NEW.detalle, NEW.solicitada_por, NEW.solicitada_en)
          IS DISTINCT FROM (OLD.mov_id, OLD.layout_anterior, OLD.layout_nuevo, OLD.clase, OLD.poliza_id, OLD.detalle, OLD.solicitada_por, OLD.solicitada_en) THEN
        RAISE EXCEPTION 'La rectificación de % sólo admite su resolución, una vez', OLD.mov_id USING ERRCODE = 'insufficient_privilege';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER rectificacion_ctl BEFORE UPDATE OR DELETE ON rectificacion FOR EACH ROW EXECUTE FUNCTION rectificacion_control();
CREATE TRIGGER rectificacion_sin_vaciado BEFORE TRUNCATE ON rectificacion FOR EACH STATEMENT EXECUTE FUNCTION sin_vaciado();
ALTER TABLE aplicacion ADD CONSTRAINT aplicacion_rectificacion_fk FOREIGN KEY (rectificacion_id) REFERENCES rectificacion(id);

-- ══════════════════════════════════════════════════════════════════ Conciliación (F04.5 · B-24)
-- Cada «marcar revisada» guarda la fotografía que el contador aceptó; no se edita. La vigente es la última.
CREATE TABLE conciliacion (
    id                  bigserial PRIMARY KEY,
    cuenta_bancaria_id  bigint NOT NULL REFERENCES cuenta_bancaria(id),
    periodo             char(7) NOT NULL REFERENCES periodo(anio_mes),
    saldo_banco         numeric(18,2) NOT NULL,
    cheques_transito    numeric(18,2) NOT NULL,
    depositos_transito  numeric(18,2) NOT NULL,
    saldo_conciliado    numeric(18,2) NOT NULL,
    saldo_libros        numeric(18,2) NOT NULL,
    diferencia          numeric(18,2) NOT NULL CHECK (diferencia = 0),      -- sólo se revisa una conciliación sin diferencia
    detalle             jsonb NOT NULL,
    revisada_por        text NOT NULL,
    revisada_en         timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE INDEX conciliacion_cuenta ON conciliacion (cuenta_bancaria_id, periodo, id);
CREATE TRIGGER conciliacion_inmutable BEFORE UPDATE OR DELETE ON conciliacion FOR EACH ROW EXECUTE FUNCTION publicado_inmutable();
CREATE TRIGGER conciliacion_sin_vaciado BEFORE TRUNCATE ON conciliacion FOR EACH STATEMENT EXECUTE FUNCTION sin_vaciado();

-- ══════════════════════════════════════════════════════════════════ Caja chica (F04.6 · M29 · DEC-34)
CREATE TABLE fondo_caja (
    id          bigserial PRIMARY KEY,
    clave       text NOT NULL UNIQUE CHECK (btrim(clave) <> ''),
    cuenta      text NOT NULL UNIQUE REFERENCES cuenta(codigo),
    custodio    text NOT NULL CHECK (btrim(custodio) <> ''),
    monto       numeric(18,2) NOT NULL CHECK (monto > 0),
    creado_por  text NOT NULL,
    creado_en   timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE TRIGGER fondo_caja_inmutable BEFORE UPDATE OR DELETE ON fondo_caja FOR EACH ROW EXECUTE FUNCTION publicado_inmutable();
CREATE TRIGGER fondo_caja_sin_vaciado BEFORE TRUNCATE ON fondo_caja FOR EACH STATEMENT EXECUTE FUNCTION sin_vaciado();

-- Un vale es un consumo de la caja. Estados: capturado → validado (su póliza de consumo existe) → repuesto (el banco
-- repuso el fondo). `consumo` agrupa los vales que van en una misma póliza; `reposicion` es el movimiento que los repuso.
CREATE TABLE vale_caja (
    id             bigserial PRIMARY KEY,
    fondo_id       bigint NOT NULL REFERENCES fondo_caja(id),
    folio          text NOT NULL CHECK (btrim(folio) <> ''),
    fecha          date NOT NULL,
    concepto       text NOT NULL CHECK (btrim(concepto) <> ''),
    cuenta_gasto   text NOT NULL REFERENCES cuenta(codigo),
    subtotal       numeric(18,2) NOT NULL CHECK (subtotal >= 0),
    iva            numeric(18,2) NOT NULL DEFAULT 0 CHECK (iva >= 0),
    no_deducible   numeric(18,2) NOT NULL DEFAULT 0 CHECK (no_deducible >= 0),
    total          numeric(18,2) NOT NULL CHECK (total > 0),
    comprobante    text NOT NULL DEFAULT '',
    motivo         text NOT NULL DEFAULT '',                       -- por qué es no deducible, si lo es
    capturado_por  text NOT NULL,
    capturado_en   timestamptz NOT NULL DEFAULT clock_timestamp(),
    consumo        text,
    reposicion     text,
    UNIQUE (fondo_id, folio),
    CHECK (total = subtotal + iva + no_deducible),
    CHECK (reposicion IS NULL OR consumo IS NOT NULL)
);
CREATE FUNCTION vale_caja_control() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'Un vale no se borra' USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF (to_jsonb(NEW) - 'consumo' - 'reposicion') IS DISTINCT FROM (to_jsonb(OLD) - 'consumo' - 'reposicion') THEN
        RAISE EXCEPTION 'El vale % no se edita: sólo avanza de capturado a validado y a repuesto', OLD.folio USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF OLD.reposicion IS NOT NULL AND NEW.reposicion IS DISTINCT FROM OLD.reposicion THEN
        RAISE EXCEPTION 'El vale % ya fue repuesto', OLD.folio USING ERRCODE = 'insufficient_privilege';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER vale_caja_ctl BEFORE UPDATE OR DELETE ON vale_caja FOR EACH ROW EXECUTE FUNCTION vale_caja_control();
CREATE TRIGGER vale_caja_sin_vaciado BEFORE TRUNCATE ON vale_caja FOR EACH STATEMENT EXECUTE FUNCTION sin_vaciado();

CREATE TABLE arqueo_caja (
    id          bigserial PRIMARY KEY,
    fondo_id    bigint NOT NULL REFERENCES fondo_caja(id),
    fecha       date NOT NULL,
    efectivo    numeric(18,2) NOT NULL CHECK (efectivo >= 0),
    vales       numeric(18,2) NOT NULL CHECK (vales >= 0),
    fondo       numeric(18,2) NOT NULL,
    diferencia  numeric(18,2) NOT NULL,
    nota        text NOT NULL DEFAULT '',
    hecho_por   text NOT NULL,
    hecho_en    timestamptz NOT NULL DEFAULT clock_timestamp(),
    CHECK (diferencia = efectivo + vales - fondo),
    CHECK (diferencia = 0 OR btrim(nota) <> '')
);
CREATE TRIGGER arqueo_caja_inmutable BEFORE UPDATE OR DELETE ON arqueo_caja FOR EACH ROW EXECUTE FUNCTION publicado_inmutable();
CREATE TRIGGER arqueo_caja_sin_vaciado BEFORE TRUNCATE ON arqueo_caja FOR EACH STATEMENT EXECUTE FUNCTION sin_vaciado();

-- ══════════════════════════════════════════════════════════════════ Préstamos de socios (F04.6 · M27)
CREATE TABLE prestamo (
    id            bigserial PRIMARY KEY,
    clave         text NOT NULL UNIQUE CHECK (btrim(clave) <> ''),
    tercero_id    bigint NOT NULL REFERENCES tercero(id),
    cuenta        text NOT NULL REFERENCES cuenta(codigo),
    moneda        char(3) NOT NULL DEFAULT 'MXN' REFERENCES moneda(codigo),
    importe       numeric(18,2) NOT NULL CHECK (importe > 0),
    fecha         date NOT NULL,
    en_efectivo   boolean NOT NULL DEFAULT false,
    condiciones   text NOT NULL DEFAULT '',
    contrato      text NOT NULL CHECK (btrim(contrato) <> ''),        -- evidencia: sin contrato no hay préstamo (queda en 205-99)
    cuenta_interes text REFERENCES cuenta(codigo),
    creado_por    text NOT NULL,
    creado_en     timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE TRIGGER prestamo_inmutable BEFORE UPDATE OR DELETE ON prestamo FOR EACH ROW EXECUTE FUNCTION publicado_inmutable();
CREATE TRIGGER prestamo_sin_vaciado BEFORE TRUNCATE ON prestamo FOR EACH STATEMENT EXECUTE FUNCTION sin_vaciado();

CREATE TABLE prestamo_pago (
    id           bigserial PRIMARY KEY,
    prestamo_id  bigint NOT NULL REFERENCES prestamo(id),
    numero       integer NOT NULL CHECK (numero >= 1),
    fecha        date NOT NULL,
    capital      numeric(18,2) NOT NULL CHECK (capital >= 0),
    interes      numeric(18,2) NOT NULL DEFAULT 0 CHECK (interes >= 0),
    UNIQUE (prestamo_id, numero),
    CHECK (capital + interes > 0)
);
CREATE TRIGGER prestamo_pago_inmutable BEFORE UPDATE OR DELETE ON prestamo_pago FOR EACH ROW EXECUTE FUNCTION publicado_inmutable();
CREATE TRIGGER prestamo_pago_sin_vaciado BEFORE TRUNCATE ON prestamo_pago FOR EACH STATEMENT EXECUTE FUNCTION sin_vaciado();
