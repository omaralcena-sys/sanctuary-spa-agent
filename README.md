# Sanctuary Spa AI Agent

Asistente operativo interno para **Sanctuary Spa (Sanctuary Cap Cana)**, diseñado con arquitectura simplificada sin n8n:
- **Backend ligero (`backend/`):** FastAPI + Gemini API + WhatsApp Cloud API.
- **Base de datos (`db/`):** Supabase PostgreSQL (catálogo, inventario, whitelist de usuarios autorizados).
- **Base de conocimiento (`knowledge/`):** Protocolos SOP en Markdown (respaldados en Google Drive).

## Estructura
- `db/01_schema_catalogo.sql` — Categorías, servicios, variaciones de precio y `vista_catalogo_spa`.
- `db/02_schema_inventario.sql` — Inventario de cabina y retail.
- `db/03_schema_usuarios_autorizados.sql` — Lista blanca por rol para WhatsApp.
- `db/04_seed_datos_iniciales.sql` — Datos iniciales de ejemplo.
- `backend/main.py` — Webhook de WhatsApp y punto de entrada del agente.
- `knowledge/sop_tratamiento_template.md` — Plantilla base para protocolos.
