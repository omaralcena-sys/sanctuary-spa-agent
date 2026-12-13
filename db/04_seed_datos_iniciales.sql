-- 04_seed_datos_iniciales.sql
-- Datos iniciales de ejemplo basados en el directorio y menú de Sanctuary Spa

INSERT INTO usuarios_autorizados (telefono, nombre, puesto, rol, activo)
VALUES
    ('18090000001', 'Omar Alcena', 'Supervisor / Administrador Spa', 'admin', TRUE),
    ('18090000002', 'Génesis', 'Spa Manager', 'manager', TRUE),
    ('18090000003', 'Helen', 'Front Desk', 'staff', TRUE),
    ('18090000004', 'Paula', 'Front Desk', 'staff', TRUE)
ON CONFLICT (telefono) DO NOTHING;

INSERT INTO categorias_spa (nombre, descripcion)
VALUES
    ('Signature Treatments', 'Tratamientos insignia de Sanctuary Spa'),
    ('Native Experiences', 'Experiencias locales y rituales autóctonos'),
    ('Massages', 'Masajes terapéuticos y de relajación'),
    ('Facials', 'Tratamientos faciales Babor y Cleanformance'),
    ('Hydrotherapy', 'Pases de circuito de hidroterapia')
ON CONFLICT (nombre) DO NOTHING;
