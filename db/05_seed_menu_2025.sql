-- 05_seed_menu_2025.sql
-- Carga inicial de tratamientos del menú 2025 de Sanctuary Spa

INSERT INTO categorias_spa (nombre, descripcion)
VALUES
    ('Signature Treatments', 'Tratamientos insignia de Sanctuary Spa'),
    ('Native Experiences', 'Experiencias locales y rituales autóctonos'),
    ('Massages', 'Masajes terapéuticos y de relajación'),
    ('Body Rituals & Babor Baths', 'Rituales corporales y baños Babor'),
    ('Facials', 'Tratamientos faciales Babor y Cleanformance'),
    ('Sanctuary Journeys', 'Paquetes y experiencias completas'),
    ('Hydrotherapy', 'Pases de circuito de hidroterapia')
ON CONFLICT (nombre) DO NOTHING;

-- Signature Treatments
INSERT INTO servicios_spa (categoria_id, nombre, nombre_en, duracion_minutos, activo)
SELECT id, 'Sanctuary Signature', 'Sanctuary Signature', 80, TRUE FROM categorias_spa WHERE nombre = 'Signature Treatments'
UNION ALL
SELECT id, 'HSR Lifting Facial', 'HSR Lifting Facial', 60, TRUE FROM categorias_spa WHERE nombre = 'Signature Treatments'
UNION ALL
SELECT id, 'Reversive Facial', 'Reversive Facial', 60, TRUE FROM categorias_spa WHERE nombre = 'Signature Treatments';

-- Native Experiences
INSERT INTO servicios_spa (categoria_id, nombre, nombre_en, duracion_minutos, activo)
SELECT id, 'Asian Couples Journey', 'Asian Couples Journey', 90, TRUE FROM categorias_spa WHERE nombre = 'Native Experiences'
UNION ALL
SELECT id, 'Matcha Renewal', 'Matcha Renewal', 60, TRUE FROM categorias_spa WHERE nombre = 'Native Experiences'
UNION ALL
SELECT id, 'Serenity Body Massage', 'Serenity Body Massage', 60, TRUE FROM categorias_spa WHERE nombre = 'Native Experiences'
UNION ALL
SELECT id, 'Green Soul Bamboo Journey', 'Green Soul Bamboo Journey', 80, TRUE FROM categorias_spa WHERE nombre = 'Native Experiences'
UNION ALL
SELECT id, 'Cocoa Lover', 'Cocoa Lover', 80, TRUE FROM categorias_spa WHERE nombre = 'Native Experiences'
UNION ALL
SELECT id, 'Taíno''s Sensation', 'Taíno''s Sensation', 80, TRUE FROM categorias_spa WHERE nombre = 'Native Experiences'
UNION ALL
SELECT id, 'Gold Royalty', 'Gold Royalty', 80, TRUE FROM categorias_spa WHERE nombre = 'Native Experiences';

-- Massages
INSERT INTO servicios_spa (categoria_id, nombre, nombre_en, duracion_minutos, activo)
SELECT id, 'Earth Connection', 'Earth Connection', 60, TRUE FROM categorias_spa WHERE nombre = 'Massages'
UNION ALL
SELECT id, 'Earth Balance', 'Earth Balance', 60, TRUE FROM categorias_spa WHERE nombre = 'Massages'
UNION ALL
SELECT id, 'Freedom in the Air', 'Freedom in the Air', 60, TRUE FROM categorias_spa WHERE nombre = 'Massages'
UNION ALL
SELECT id, 'Dreaming on Wave', 'Dreaming on Wave', 60, TRUE FROM categorias_spa WHERE nombre = 'Massages'
UNION ALL
SELECT id, 'In-Room Massage', 'In-Room Massage', 60, TRUE FROM categorias_spa WHERE nombre = 'Massages'
UNION ALL
SELECT id, 'Be Fire', 'Be Fire', 60, TRUE FROM categorias_spa WHERE nombre = 'Massages'
UNION ALL
SELECT id, 'Truly Peaceful', 'Truly Peaceful', 60, TRUE FROM categorias_spa WHERE nombre = 'Massages'
UNION ALL
SELECT id, 'True Love Prenatal', 'True Love Prenatal', 60, TRUE FROM categorias_spa WHERE nombre = 'Massages';

-- Sanctuary Journeys
INSERT INTO servicios_spa (categoria_id, nombre, nombre_en, duracion_minutos, activo)
SELECT id, 'Sanctuary Signature Package', 'Sanctuary Signature Package', 120, TRUE FROM categorias_spa WHERE nombre = 'Sanctuary Journeys'
UNION ALL
SELECT id, 'Enhanced Beauty', 'Enhanced Beauty', 120, TRUE FROM categorias_spa WHERE nombre = 'Sanctuary Journeys'
UNION ALL
SELECT id, 'Sanctuary Lovers', 'Sanctuary Lovers', 120, TRUE FROM categorias_spa WHERE nombre = 'Sanctuary Journeys'
UNION ALL
SELECT id, 'Four Elements', 'Four Elements', 120, TRUE FROM categorias_spa WHERE nombre = 'Sanctuary Journeys'
UNION ALL
SELECT id, 'Touch of Splendour', 'Touch of Splendour', 120, TRUE FROM categorias_spa WHERE nombre = 'Sanctuary Journeys'
UNION ALL
SELECT id, 'Water Journey', 'Water Journey', 90, TRUE FROM categorias_spa WHERE nombre = 'Sanctuary Journeys';
