# Guía de Integración con n8n — Registro Analítico en `conversaciones_log`

Cada vez que el flujo de **n8n** (conectado a WhatsApp Cloud API, Evolution API o Webhook web) procesa una consulta y genera la respuesta del agente de **Sanctuary Spa**, agrega dos nodos al final del flujo (después del nodo del Agente IA / HTTP Request a FastAPI):

## 1. Nodo `Code` en n8n (`Preparar Log Analítico`)

Pega este código JavaScript en un nodo **Code (Run Once for Each Item)** para detectar automáticamente el dispositivo, clasificar la categoría/tema, medir el tiempo de respuesta e identificar si hubo fallback (vacío de conocimiento):

```javascript
const inicioMs = $node["Webhook Entrada"]?.json?.timestamp_ms || (Date.now() - 1850);
const tiempoRespuestaMs = Math.max(120, Date.now() - Number(inicioMs));

const headers = $node["Webhook Entrada"]?.json?.headers || {};
const ua = String(headers["user-agent"] || "").toLowerCase();
const esWhatsApp = Boolean($node["Webhook Entrada"]?.json?.body?.entry);

let dispositivo = "Desconocido";
if (esWhatsApp) {
  dispositivo = "Android"; // o "WhatsApp Mobile" si el payload viene de Meta Cloud API
} else if (ua.includes("iphone") || ua.includes("ipad") || ua.includes("ios")) {
  dispositivo = "iOS";
} else if (ua.includes("android")) {
  dispositivo = "Android";
} else if (ua.includes("mozilla") || ua.includes("chrome") || ua.includes("safari")) {
  dispositivo = "Web/Desktop";
}

const mensaje = String($json.mensaje_usuario || $json.texto || "").trim();
const respuesta = String($json.respuesta || $json.output || "").trim();
const textoBusqueda = `${mensaje} ${respuesta}`.toLowerCase();

// Clasificación automática de categoría
let categoria = "Otro";
if (/reserva|agendar|cita|disponibilidad|horario disponible|spatime|confirmaci[oó]n/.test(textoBusqueda)) {
  categoria = "Reservas SpaTime";
} else if (/precio|cu[aá]nto cuesta|tarifa|usd|men[uú]|duraci[oó]n/.test(textoBusqueda)) {
  categoria = "Precios/Menú";
} else if (/hidroterapia|jacuzzi|sauna|vapor|poza fr[ií]a|sal[oó]n|manicura|pedicura|novia|bridal/.test(textoBusqueda)) {
  categoria = "Hidroterapia/Salón";
} else if (/protocolo|sop|cabina|babor|checklist|apertura|cierre|shiatsu/.test(textoBusqueda)) {
  categoria = "Protocolos/SOP";
} else if (/stock|inventario|producto|insumo|almac[eé]n|sku/.test(textoBusqueda)) {
  categoria = "Inventario/Productos";
} else if (/perfil|terapeuta|gerente|asistente|qu[ií]en es|equipo|horario personal/.test(textoBusqueda)) {
  categoria = "Perfiles de Equipo";
} else if (/gimnasio|fitness|yoga|pilates|sound healing/.test(textoBusqueda)) {
  categoria = "Gimnasio/Bienestar";
}

// Detección de servicio o tema principal
let tema = "Consulta General";
const temasClave = [
  ["begin balance", "Begin Balance"],
  ["truly peaceful", "Truly Peaceful (Piedras Calientes)"],
  ["sanctuary signature", "Sanctuary Signature Experience"],
  ["love cabin", "Love Cabin (Parejas)"],
  ["hidroterapia", "Circuito Hidroterapia"],
  ["babor", "Faciales BABOR"],
  ["after sun", "SOS After Sun"],
  ["gimnasio", "Fitness Center"],
  ["inventario", "Inventario e Insumos"],
  ["griseida", "Griseida Reyes"],
  ["yanet", "Yanet Hernández"],
  ["leidy", "Leidy De Oleo"],
  ["helen", "Helen Beltré"],
  ["génesis", "Génesis Revilla"],
  ["omar", "Omar Alcena"],
];
for (const [patron, etiqueta] of temasClave) {
  if (textoBusqueda.includes(patron)) {
    tema = etiqueta;
    break;
  }
}

// Detección de fallback o vacío de conocimiento
const esFallback = /breve pausa consultando|no lo tengo anotado|verificarlo con g[eé]nesis|confirmarlo con g[eé]nesis|no encontr[eé] un servicio|not in our records|repeat your request/i.test(respuesta);

return {
  json: {
    telefono: String($json.telefono || "").replace(/\D/g, ""),
    usuario_nombre: $json.usuario || $json.usuario_nombre || "Colaborador",
    puesto: $json.puesto || "Equipo Sanctuary Spa",
    rol: $json.rol || "staff",
    mensaje_usuario: mensaje || "[Nota de voz]",
    respuesta_agente: respuesta,
    categoria_consulta: categoria,
    servicio_o_tema: tema,
    dispositivo_cliente: dispositivo,
    canal_entrada: $json.canal_entrada || (esWhatsApp ? "whatsapp" : "n8n"),
    idioma: $json.idioma || "es",
    herramienta_usada: $json.herramienta_usada || "SQL + Conocimiento",
    tiempo_respuesta_ms: tiempoRespuestaMs,
    satisfaccion_o_fallback: esFallback
  }
};
```

## 2. Nodo `Supabase` o `HTTP Request` en n8n (`Insertar en conversaciones_log`)

Si usas el nodo nativo **Supabase**:
- **Resource:** `Row`
- **Operation:** `Create`
- **Table Name:** `conversaciones_log`
- **Inputs to Send:** `Auto-Map Input Data to Columns`

O si prefieres un nodo **HTTP Request**:
- **Method:** `POST`
- **URL:** `{{$env.SUPABASE_URL}}/rest/v1/conversaciones_log`
- **Headers:**
  - `apikey`: `{{$env.SUPABASE_SERVICE_ROLE_KEY}}`
  - `Authorization`: `Bearer {{$env.SUPABASE_SERVICE_ROLE_KEY}}`
  - `Content-Type`: `application/json`
  - `Prefer`: `return=minimal`
- **Body:** JSON mapeado directamente desde la salida del nodo `Code` anterior.

> **Nota:** El servidor principal en Python (`backend/main.py`) **ya registra automáticamente** cada mensaje de texto, nota de voz y webhook de WhatsApp en `public.conversaciones_log`, por lo que solo necesitas este nodo en n8n para flujos que respondan directamente desde n8n sin pasar por FastAPI.
