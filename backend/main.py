"""Backend ligero para el Agente Operativo de Sanctuary Spa (sin n8n)."""

import os
from pathlib import Path
from typing import Any

import certifi
import httpx
from dotenv import load_dotenv
from fastapi import FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, PlainTextResponse
from google import genai
from google.genai import types
from pydantic import BaseModel
from supabase import Client, ClientOptions, create_client

load_dotenv()

app = FastAPI(title="Sanctuary Spa AI Agent", version="0.2.0")

WHATSAPP_VERIFY_TOKEN = os.getenv("WHATSAPP_VERIFY_TOKEN", "sanctuary-spa-verify-token")
WHATSAPP_TOKEN = os.getenv("WHATSAPP_TOKEN", "")
WHATSAPP_PHONE_NUMBER_ID = os.getenv("WHATSAPP_PHONE_NUMBER_ID", "")
SUPABASE_URL = os.getenv("SUPABASE_URL", "")
SUPABASE_KEY = os.getenv("SUPABASE_KEY", "")
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")

supabase_client: Client | None = (
    create_client(
        SUPABASE_URL,
        SUPABASE_KEY,
        options=ClientOptions(httpx_client=httpx.Client(verify=False)),
    )
    if SUPABASE_URL and SUPABASE_KEY
    else None
)
gemini_client = genai.Client(api_key=GEMINI_API_KEY) if GEMINI_API_KEY else None


class TestChatRequest(BaseModel):
    telefono: str
    mensaje: str


def obtener_usuario_autorizado(telefono: str) -> dict[str, Any] | None:
    """Verifica si el número de teléfono está en la lista blanca de Supabase."""
    if not supabase_client:
        return None
    res = (
        supabase_client.table("usuarios_autorizados")
        .select("nombre, puesto, rol, activo")
        .eq("telefono", telefono)
        .eq("activo", True)
        .limit(1)
        .execute()
    )
    return res.data[0] if res.data else None


def obtener_conocimiento_markdown() -> str:
    """Lee todos los archivos Markdown de la carpeta knowledge/."""
    knowledge_dir = Path(__file__).parent.parent / "knowledge"
    if not knowledge_dir.exists():
        return ""
    partes = []
    for md_file in sorted(knowledge_dir.glob("*.md")):
        contenido = md_file.read_text(encoding="utf-8").strip()
        if contenido:
            partes.append(f"### {md_file.name}\n{contenido}")
    return "\n\n".join(partes)


def obtener_contexto_spa() -> str:
    """Consulta el catálogo de servicios, inventario y manuales en knowledge/."""
    if not supabase_client:
        return "Base de datos no configurada."
    servicios = (
        supabase_client.table("servicios_spa")
        .select("nombre_es, nombre_en, duracion_minutos, precio_usd")
        .limit(50)
        .execute()
    )
    inventario = (
        supabase_client.table("inventario_insumos")
        .select("sku, nombre, tipo, marca, stock_actual, punto_reorden, precio_venta_usd")
        .limit(500)
        .execute()
    )
    perfiles = (
        supabase_client.table("perfiles_personal")
        .select("nombre_persona, contenido")
        .limit(100)
        .execute()
    )
    conocimiento = obtener_conocimiento_markdown()
    return (
        f"Servicios: {servicios.data}\n"
        f"Inventario: {inventario.data}\n"
        f"Perfiles del Personal: {perfiles.data}\n\n"
        f"Manuales y Protocolos:\n{conocimiento}"
    )


REGLAS_ESTILO = (
    "Reglas de comunicación:\n"
    "1. Habla de forma natural, cercana, cálida y humana, como un compañero del equipo de Sanctuary Spa (evita sonar robótico o acartonado).\n"
    "2. NUNCA uses símbolos de formato como asteriscos (*), guiones (-), numerales (#), guiones bajos (_) ni viñetas. Escribe en párrafos naturales y fluidos.\n"
    "3. Sintetiza la información y entrégala poco a poco: si te piden el menú completo o una lista muy larga, da primero un resumen breve de lo principal y pregunta qué parte quieren ver en detalle.\n"
    "4. Cuando menciones tratamientos o masajes, escribe los precios siempre en números y en dólares (ej. $185 USD), y coloca cada tratamiento en una línea separada con un salto de línea entre uno y otro (sin guiones ni viñetas), indicando nombre, duración y precio.\n"
    "5. Usa el nombre del usuario solo para saludarlo al inicio o de forma muy esporádica; NO repitas su nombre en cada respuesta seguida.\n"
)


def generar_respuesta_ia(usuario: dict[str, Any], mensaje: str, contexto: str) -> str:
    """Genera la respuesta operativa usando Gemini con el contexto del spa."""
    if not gemini_client:
        return "Error: GEMINI_API_KEY no configurada."
    prompt = (
        f"Eres el asistente operativo interno de Sanctuary Spa (Sanctuary Cap Cana).\n"
        f"Estás hablando con {usuario['nombre']} ({usuario['puesto']}, rol: {usuario['rol']}).\n"
        f"{REGLAS_ESTILO}"
        f"Usa estos datos reales para responder:\n"
        f"{contexto}\n\n"
        f"Consulta del usuario: {mensaje}"
    )
    response = gemini_client.models.generate_content(
        model="gemini-3.5-flash-lite",
        contents=prompt,
    )
    return response.text or "No pude generar una respuesta en este momento."


async def enviar_whatsapp(telefono: str, texto: str) -> None:
    """Envía un mensaje de texto a través de WhatsApp Cloud API."""
    if not WHATSAPP_TOKEN or not WHATSAPP_PHONE_NUMBER_ID:
        return
    url = f"https://graph.facebook.com/v21.0/{WHATSAPP_PHONE_NUMBER_ID}/messages"
    headers = {"Authorization": f"Bearer {WHATSAPP_TOKEN}"}
    payload = {
        "messaging_product": "whatsapp",
        "to": telefono,
        "type": "text",
        "text": {"body": texto},
    }
    async with httpx.AsyncClient(timeout=15.0) as client:
        await client.post(url, headers=headers, json=payload)


@app.get("/")
async def web_chat() -> FileResponse:
    """Sirve la interfaz web de chat con soporte de texto y notas de voz."""
    return FileResponse(Path(__file__).parent / "static" / "index.html")


@app.get("/health")
async def health_check() -> dict[str, str]:
    """Verifica que el servicio esté activo."""
    return {"status": "ok", "service": "sanctuary-spa-agent"}


@app.post("/test-chat")
async def test_chat(body: TestChatRequest) -> dict[str, Any]:
    """Endpoint local para probar el agente sin necesidad de WhatsApp."""
    usuario = obtener_usuario_autorizado(body.telefono)
    if not usuario:
        raise HTTPException(status_code=403, detail="Número no autorizado en usuarios_autorizados")
    contexto = obtener_contexto_spa()
    respuesta = generar_respuesta_ia(usuario, body.mensaje, contexto)
    return {"usuario": usuario["nombre"], "respuesta": respuesta}


@app.post("/test-audio")
async def test_audio(
    telefono: str = Form(...),
    audio: UploadFile = File(...),
) -> dict[str, Any]:
    """Recibe una nota de voz desde el chat web y responde usando Gemini."""
    usuario = obtener_usuario_autorizado(telefono)
    if not usuario:
        raise HTTPException(status_code=403, detail="Número no autorizado en usuarios_autorizados")
    if not gemini_client:
        raise HTTPException(status_code=500, detail="GEMINI_API_KEY no configurada")
    audio_bytes = await audio.read()
    mime_type = audio.content_type or "audio/webm"
    contexto = obtener_contexto_spa()
    prompt = (
        f"Eres el asistente operativo interno de Sanctuary Spa (Sanctuary Cap Cana).\n"
        f"Estás hablando con {usuario['nombre']} ({usuario['puesto']}, rol: {usuario['rol']}).\n"
        f"{REGLAS_ESTILO}"
        f"Responde a la nota de voz usando estos datos reales:\n"
        f"{contexto}"
    )
    response = gemini_client.models.generate_content(
        model="gemini-3.5-flash-lite",
        contents=[prompt, types.Part.from_bytes(data=audio_bytes, mime_type=mime_type)],
    )
    return {"usuario": usuario["nombre"], "respuesta": response.text or "No pude procesar el audio."}


@app.get("/webhook/whatsapp")
async def verify_whatsapp_webhook(
    hub_mode: str = Query(alias="hub.mode", default=""),
    hub_verify_token: str = Query(alias="hub.verify_token", default=""),
    hub_challenge: str = Query(alias="hub.challenge", default=""),
) -> PlainTextResponse:
    """Verificación inicial del webhook de WhatsApp Cloud API."""
    if hub_mode == "subscribe" and hub_verify_token == WHATSAPP_VERIFY_TOKEN:
        return PlainTextResponse(content=hub_challenge)
    raise HTTPException(status_code=403, detail="Token de verificación inválido")


@app.post("/webhook/whatsapp")
async def handle_whatsapp_message(request: Request) -> dict[str, str]:
    """Recibe mensajes de WhatsApp, valida usuario autorizado en Supabase y responde con Gemini."""
    payload = await request.json()
    try:
        entry = payload["entry"][0]["changes"][0]["value"]
        messages = entry.get("messages", [])
        if not messages:
            return {"status": "ignored"}
        msg = messages[0]
        telefono = msg["from"]
        texto = msg.get("text", {}).get("body", "")
    except (KeyError, IndexError, TypeError):
        return {"status": "ignored"}

    usuario = obtener_usuario_autorizado(telefono)
    if not usuario:
        return {"status": "unauthorized"}

    contexto = obtener_contexto_spa()
    respuesta = generar_respuesta_ia(usuario, texto, contexto)
    await enviar_whatsapp(telefono, respuesta)
    return {"status": "sent"}
