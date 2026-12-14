-- F13.4 · Costo y presupuesto de la IA (N-07). Cada consulta al modelo deja sus tokens, su latencia y su costo estimado con
-- los precios del parámetro ia.precio.<modelo>.* (con fuente y vigencia: ningún precio en el código).
-- F13.5 · F13.6 · Los agentes nuevos (AG-11 lector de documentos, AG-12 asistente de mapeo) caben en las tablas de F08.

ALTER TABLE propuesta_ia ADD COLUMN tokens_entrada integer NOT NULL DEFAULT 0 CHECK (tokens_entrada >= 0);
ALTER TABLE propuesta_ia ADD COLUMN tokens_salida integer NOT NULL DEFAULT 0 CHECK (tokens_salida >= 0);
ALTER TABLE propuesta_ia ADD COLUMN tokens_cache integer NOT NULL DEFAULT 0 CHECK (tokens_cache >= 0);
ALTER TABLE propuesta_ia ADD COLUMN latencia_ms integer NOT NULL DEFAULT 0 CHECK (latencia_ms >= 0);
ALTER TABLE propuesta_ia ADD COLUMN costo_estimado numeric(18,6) NOT NULL DEFAULT 0 CHECK (costo_estimado >= 0);
CREATE INDEX propuesta_ia_creado ON propuesta_ia (creado_en, agente);

ALTER TABLE propuesta_ia DROP CONSTRAINT propuesta_ia_agente_check;
ALTER TABLE propuesta_ia ADD CONSTRAINT propuesta_ia_agente_check CHECK (agente ~ '^AG-(0[1-9]|1[0-2])$');
ALTER TABLE evaluacion DROP CONSTRAINT evaluacion_agente_check;
ALTER TABLE evaluacion ADD CONSTRAINT evaluacion_agente_check CHECK (agente ~ '^AG-(0[1-9]|1[0-2])$');
ALTER TABLE agente_estado DROP CONSTRAINT agente_estado_agente_check;
ALTER TABLE agente_estado ADD CONSTRAINT agente_estado_agente_check CHECK (agente ~ '^AG-(0[1-9]|1[0-2])$');

-- F13.8 · La evaluación reporta también por modelo: aceptadas sin editar, falsas alarmas, abstenciones, descartadas y costo.
ALTER TABLE evaluacion ADD COLUMN costo numeric(18,6) NOT NULL DEFAULT 0 CHECK (costo >= 0);

-- Umbrales de suspensión (los de activación ya existen desde F08).
INSERT INTO parametro (clave, valor, fuente, vigente_desde, definido_por) VALUES
    ('ia.evaluacion.descarte_maximo', '20', 'Política del despacho: un agente activo con más de 20 % de salidas descartadas por la '
     'verificación en su evaluación se suspende. Se ajusta con el piloto (§13.5).', '2020-01-01', 'plantilla')
ON CONFLICT DO NOTHING;
