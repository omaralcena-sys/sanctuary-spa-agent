-- 01_schema_catalogo.sql
-- Esquema de catálogo de servicios y precios para Sanctuary Spa

CREATE TABLE IF NOT EXISTS categorias_spa (
    id SERIAL PRIMARY KEY,
    nombre TEXT NOT NULL UNIQUE,
    descripcion TEXT,
    creado_en TIMESTAMPTZ DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS servicios_spa (
    id SERIAL PRIMARY KEY,
    categoria_id INTEGER REFERENCES categorias_spa(id) ON DELETE SET NULL,
    nombre TEXT NOT NULL,
    nombre_en TEXT,
    descripcion TEXT,
    duracion_minutos INTEGER,
    activo BOOLEAN DEFAULT TRUE,
    creado_en TIMESTAMPTZ DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS variaciones_precio_spa (
    id SERIAL PRIMARY KEY,
    servicio_id INTEGER REFERENCES servicios_spa(id) ON DELETE CASCADE,
    nombre_variacion TEXT NOT NULL, -- ej. "60 min", "90 min", "Pareja"
    precio_usd NUMERIC(10, 2) NOT NULL,
    costo_estimado_usd NUMERIC(10, 2),
    creado_en TIMESTAMPTZ DEFAULT NOW()
);

CREATE OR REPLACE VIEW vista_catalogo_spa AS
SELECT
    s.id AS servicio_id,
    c.nombre AS categoria,
    s.nombre AS servicio,
    s.nombre_en AS servicio_en,
    s.duracion_minutos,
    v.nombre_variacion,
    v.precio_usd,
    v.costo_estimado_usd,
    s.activo
FROM servicios_spa s
LEFT JOIN categorias_spa c ON s.categoria_id = c.id
LEFT JOIN variaciones_precio_spa v ON v.servicio_id = s.id;
