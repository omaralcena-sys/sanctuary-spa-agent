-- 03_schema_usuarios_autorizados.sql
-- Lista blanca dinámica de personal autorizado para usar el agente por WhatsApp

CREATE TABLE IF NOT EXISTS usuarios_autorizados (
    id SERIAL PRIMARY KEY,
    telefono TEXT NOT NULL UNIQUE, -- Formato internacional, ej: 18095551234
    nombre TEXT NOT NULL,
    puesto TEXT NOT NULL, -- ej: Spa Manager, Supervisor, Front Desk
    rol TEXT NOT NULL CHECK (rol IN ('admin', 'manager', 'staff')),
    activo BOOLEAN DEFAULT TRUE,
    creado_en TIMESTAMPTZ DEFAULT NOW()
);
