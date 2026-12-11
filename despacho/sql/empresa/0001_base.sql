-- F00 · Esquema base de una empresa (se ejecuta con search_path = esquema de la empresa).
-- Tablas sin calificar: viven en el esquema de la empresa. Ver CLAUDE.md, regla 3.

CREATE TABLE moneda (
    codigo  char(3) PRIMARY KEY,
    nombre  text NOT NULL
);
INSERT INTO moneda (codigo, nombre) VALUES ('MXN', 'Peso mexicano'), ('USD', 'Dólar estadounidense');

CREATE TABLE sucursal (
    codigo         text PRIMARY KEY CHECK (codigo ~ '^[A-Z0-9]{1,10}$'),
    nombre         text NOT NULL,
    vigente_desde  date NOT NULL,
    vigente_hasta  date,
    CHECK (vigente_hasta IS NULL OR vigente_hasta > vigente_desde)
);

CREATE TABLE periodo (
    id         bigserial PRIMARY KEY,
    anio_mes   char(7) NOT NULL UNIQUE CHECK (anio_mes ~ '^[0-9]{4}-(0[1-9]|1[0-2])$'),
    estado     text NOT NULL DEFAULT 'abierto' CHECK (estado IN ('abierto', 'en_cierre', 'cerrado')),
    creado_en  timestamptz NOT NULL DEFAULT now()
);

-- M01 · Perfil contable y fiscal con vigencias que no se traslapan.
CREATE TABLE perfil_vigencia (
    id               bigserial PRIMARY KEY,
    regimen          text NOT NULL,
    actividad        text NOT NULL DEFAULT '',
    moneda_registro  char(3) NOT NULL DEFAULT 'MXN' REFERENCES moneda(codigo),
    vigente_desde    date NOT NULL,
    vigente_hasta    date,                                -- exclusiva: [desde, hasta)
    estado_fiscal    text NOT NULL DEFAULT 'preliminar' CHECK (estado_fiscal IN ('preliminar', 'confirmado')),
    motivo           text NOT NULL DEFAULT '',
    creado_por       text NOT NULL,
    creado_en        timestamptz NOT NULL DEFAULT now(),
    confirmado_por   text,
    confirmado_en    timestamptz,
    CHECK (vigente_hasta IS NULL OR vigente_hasta > vigente_desde),
    CONSTRAINT perfil_sin_traslape EXCLUDE USING gist (daterange(vigente_desde, vigente_hasta, '[)') WITH &&)
);

-- M18 · Almacén de originales: inmutable, una fila por huella.
CREATE TABLE fuente_archivo (
    id            bigserial PRIMARY KEY,
    huella        char(64) NOT NULL UNIQUE CHECK (huella ~ '^[0-9a-f]{64}$'),
    nombre        text NOT NULL,
    tipo          text NOT NULL CHECK (tipo IN ('xml', 'zip', 'pdf', 'csv', 'xlsx', 'otro')),
    tamano        bigint NOT NULL CHECK (tamano >= 0),
    ruta          text NOT NULL,
    origen        text NOT NULL DEFAULT 'carga',
    version       integer NOT NULL DEFAULT 1,
    moneda        char(3) REFERENCES moneda(codigo),
    sucursal      text REFERENCES sucursal(codigo),
    recibido_por  text NOT NULL,
    recibido_en   timestamptz NOT NULL DEFAULT now()
);

-- M16 · Bitácora encadenada por huellas. No admite UPDATE ni DELETE.
CREATE TABLE bitacora (
    id         bigserial PRIMARY KEY,
    momento    timestamptz NOT NULL,
    usuario    text NOT NULL,
    rol        text NOT NULL DEFAULT '',
    evento     text NOT NULL,
    detalle    jsonb NOT NULL DEFAULT '{}'::jsonb,
    hash_prev  char(64) NOT NULL,
    hash       char(64) NOT NULL UNIQUE
);

CREATE FUNCTION bitacora_inmutable() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'La bitácora es inmutable: % no permitido', TG_OP USING ERRCODE = 'insufficient_privilege';
END $$;

CREATE TRIGGER bitacora_sin_cambios BEFORE UPDATE OR DELETE ON bitacora
    FOR EACH ROW EXECUTE FUNCTION bitacora_inmutable();

-- Esqueleto contable: existe desde F00 para fijar moneda, sucursal, fuente y versión.
-- F01 lo completa (migración 0002) y define el único rol que puede escribirlo.
-- En F00 el rol de la empresa sólo puede leerlo.
CREATE TABLE poliza (
    id                bigserial PRIMARY KEY,
    clave_idem        text NOT NULL UNIQUE,
    tipo              text NOT NULL,
    folio             text NOT NULL,
    fecha_economica   date NOT NULL,
    concepto          text NOT NULL,
    fuente_id         bigint REFERENCES fuente_archivo(id),
    version           integer NOT NULL DEFAULT 1,
    huella_propuesta  char(64),
    validado_por      text NOT NULL,
    validado_en       timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tipo, folio)
);

CREATE TABLE poliza_linea (
    id                bigserial PRIMARY KEY,
    poliza_id         bigint NOT NULL REFERENCES poliza(id),
    renglon           integer NOT NULL,
    cuenta            text NOT NULL,
    debe              numeric(18,2) NOT NULL DEFAULT 0,
    haber             numeric(18,2) NOT NULL DEFAULT 0,
    moneda            char(3) NOT NULL DEFAULT 'MXN' REFERENCES moneda(codigo),
    importe_original  numeric(18,2),
    tipo_cambio       numeric(18,6),
    tc_fuente         text,
    sucursal          text REFERENCES sucursal(codigo),
    concepto          text NOT NULL DEFAULT '',
    UNIQUE (poliza_id, renglon),
    CHECK ((debe > 0 AND haber = 0) OR (haber > 0 AND debe = 0))
);
