-- 02_schema_inventario.sql
-- Inventario de insumos de cabina y productos retail

CREATE TABLE IF NOT EXISTS inventario_insumos (
    id SERIAL PRIMARY KEY,
    sku TEXT UNIQUE,
    nombre TEXT NOT NULL,
    tipo TEXT NOT NULL CHECK (tipo IN ('Cabina', 'Retail', 'Ambos')),
    marca TEXT,
    stock_actual INTEGER NOT NULL DEFAULT 0,
    punto_reorden INTEGER NOT NULL DEFAULT 5,
    costo_usd NUMERIC(10, 2),
    precio_venta_usd NUMERIC(10, 2),
    imagen_url TEXT,
    actualizado_en TIMESTAMPTZ DEFAULT NOW()
);
