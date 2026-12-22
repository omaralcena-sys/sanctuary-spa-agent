"""Backend ligero para el Agente Operativo de Sanctuary Spa (con reservas y datos oficiales Marriott/SpaTime)."""

import os
import random
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx
from dotenv import load_dotenv
from fastapi import FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, PlainTextResponse
from google import genai
from google.genai import types
from pydantic import BaseModel
from supabase import Client, ClientOptions, create_client

load_dotenv()

app = FastAPI(title="Sanctuary Spa AI Agent", version="0.3.0")

WHATSAPP_VERIFY_TOKEN = os.getenv("WHATSAPP_VERIFY_TOKEN", "sanctuary-spa-verify-token")
WHATSAPP_TOKEN = os.getenv("WHATSAPP_TOKEN", "")
WHATSAPP_PHONE_NUMBER_ID = os.getenv("WHATSAPP_PHONE_NUMBER_ID", "")
SUPABASE_URL = os.getenv("SUPABASE_URL", "")
SUPABASE_KEY = os.getenv("SUPABASE_KEY", "")
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")
BOOK4TIME_WEBHOOK_URL = os.getenv("BOOK4TIME_WEBHOOK_URL", "")

SPATIME_BOOKING_URL = "https://na.spatime.com/ys77710/5292467/offering?types=1,0,4,8,16"
SPATIME_HOME_URL = "https://na.spatime.com/ys77710/5292467/home"

MENSAJE_NO_AUTORIZADO_AMIGABLE = (
    "Hola. Todavía no encuentro tu número registrado en el directorio del equipo de Sanctuary Spa. "
    "Por favor, pídele a Génesis, Helen u Omar que confirmen tu teléfono para activarte el acceso enseguida."
)

MENSAJE_FALLBACK_AMIGABLE = (
    "Disculpa, en este momento tuve una breve pausa consultando la información del spa. "
    "¿Me podrías repetir tu consulta en unos segundos, por favor?"
)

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


def normalizar_telefono(raw: str) -> str:
    """Limpia espacios, guiones y prefijo +1 en números de 11 dígitos de RD."""
    digitos = re.sub(r"\D", "", raw or "")
    if len(digitos) == 11 and digitos.startswith("1"):
        return digitos[1:]
    return digitos


def fecha_hora_rd() -> datetime:
    """Devuelve la fecha y hora actual en República Dominicana (UTC-4)."""
    return datetime.now(timezone(timedelta(hours=-4)))


def obtener_usuario_autorizado(telefono: str) -> dict[str, Any] | None:
    """Verifica si el número de teléfono (normalizado) está en usuarios_autorizados."""
    if not supabase_client:
        return None
    tel_limpio = normalizar_telefono(telefono)
    candidatos = list({tel_limpio, (telefono or "").strip()})
    res = (
        supabase_client.table("usuarios_autorizados")
        .select("nombre, puesto, rol, activo")
        .in_("telefono", candidatos)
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
    """Consulta catálogo, inventario, perfiles, info oficial Marriott/SpaTime y reservas recientes."""
    if not supabase_client:
        return "Nota: La conexión a la base de datos no está disponible temporalmente."
    servicios = (
        supabase_client.table("servicios_spa")
        .select("nombre_es, nombre_en, duracion_minutos, precio_usd")
        .limit(100)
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
    info_oficial = (
        supabase_client.table("info_oficial_spa")
        .select("titulo, contenido, fuente_url")
        .limit(20)
        .execute()
    )
    reservas = (
        supabase_client.table("reservas_spa")
        .select(
            "codigo_reserva, nombre_cliente, apellido_cliente, tipo_huesped, habitacion, "
            "servicio, duracion_minutos, precio_usd, fecha_cita, hora_cita, terapeuta_preferido, estado, creado_por"
        )
        .order("fecha_cita", desc=False)
        .limit(30)
        .execute()
    )
    conocimiento = obtener_conocimiento_markdown()
    return (
        f"Información Oficial del Hotel y Sanctuary Spa (Marriott / SpaTime): {info_oficial.data}\n"
        f"Servicios del Menú: {servicios.data}\n"
        f"Inventario y Productos: {inventario.data}\n"
        f"Perfiles del Personal: {perfiles.data}\n"
        f"Reservas Registradas en el Sistema: {reservas.data}\n\n"
        f"Manuales y Protocolos:\n{conocimiento}"
    )


def construir_herramientas_reservas(nombre_colaborador: str):
    """Crea las herramientas de reservas vinculadas al colaborador autenticado."""

    def crear_reserva_spa(
        nombre_cliente: str,
        servicio: str,
        fecha_cita: str,
        hora_cita: str,
        apellido_cliente: str = "",
        genero: str = "No especificado",
        telefono_cliente: str = "",
        email_cliente: str = "",
        tipo_huesped: str = "Hotel Guest",
        habitacion: str = "",
        terapeuta_preferido: str = "Sin preferencia",
        duracion_minutos: int = 0,
        precio_usd: float = 0.0,
        notas: str = "",
    ) -> dict[str, Any]:
        """Crea y registra una reserva de spa con los campos oficiales del portal online SpaTime/Book4Time.

        Args:
            nombre_cliente: Nombre del huésped o cliente (First name).
            servicio: Nombre del masaje, facial, ritual o servicio de salón.
            fecha_cita: Fecha de la cita en formato YYYY-MM-DD (ej. '2026-12-24').
            hora_cita: Hora deseada (ej. '3:00 p. m.' o '15:00').
            apellido_cliente: Apellido del cliente (Last name).
            genero: 'Female', 'Male' o 'No especificado'.
            telefono_cliente: Teléfono o WhatsApp del huésped.
            email_cliente: Correo electrónico del huésped.
            tipo_huesped: 'Hotel Guest', 'Local Guest', 'Cap Cana Resident APROCAP' o nivel Marriott Bonvoy.
            habitacion: Número de suite o villa si aplica.
            terapeuta_preferido: Nombre de la terapeuta solicitada o 'Sin preferencia'.
            duracion_minutos: Duración en minutos (0 para buscarla automáticamente en el menú).
            precio_usd: Precio en USD (0 para buscarlo automáticamente en el menú).
            notas: Preferencias de presión, alergias, ocasión especial u observaciones.
        """
        if not supabase_client:
            return {"ok": False, "mensaje": "La base de datos no está conectada en este momento."}

        duracion_final = duracion_minutos if duracion_minutos > 0 else None
        precio_final = precio_usd if precio_usd > 0 else None

        # Autocompleta duración y precio desde servicios_spa si no se especificaron
        if duracion_final is None or precio_final is None:
            busqueda = (
                supabase_client.table("servicios_spa")
                .select("nombre_es, nombre_en, duracion_minutos, precio_usd")
                .or_(f"nombre_es.ilike.%{servicio}%,nombre_en.ilike.%{servicio}%")
                .limit(1)
                .execute()
            )
            if busqueda.data:
                item = busqueda.data[0]
                if duracion_final is None:
                    duracion_final = item.get("duracion_minutos")
                if precio_final is None and item.get("precio_usd") is not None:
                    precio_final = float(item["precio_usd"])

        ahora = fecha_hora_rd()
        sufijo = random.randint(1000, 9999)
        codigo = f"SPA-{ahora.strftime('%Y%m%d')}-{sufijo}"

        registro = {
            "codigo_reserva": codigo,
            "nombre_cliente": nombre_cliente.strip(),
            "apellido_cliente": apellido_cliente.strip(),
            "genero": genero.strip() or "No especificado",
            "telefono_cliente": telefono_cliente.strip() or None,
            "email_cliente": email_cliente.strip() or None,
            "tipo_huesped": tipo_huesped.strip() or "Hotel Guest",
            "habitacion": habitacion.strip() or None,
            "servicio": servicio.strip(),
            "duracion_minutos": duracion_final,
            "precio_usd": precio_final,
            "fecha_cita": fecha_cita.strip(),
            "hora_cita": hora_cita.strip(),
            "terapeuta_preferido": terapeuta_preferido.strip() or "Sin preferencia",
            "notas": notas.strip() or None,
            "estado": "pendiente_portal",
            "canal_origen": "agente_ia",
            "enlace_portal_online": SPATIME_BOOKING_URL,
            "creado_por": nombre_colaborador,
        }

        insertado = supabase_client.table("reservas_spa").insert(registro).execute()

        # Reenvío opcional por webhook si en el futuro se conecta Book4Time / integración externa
        sincronizado_externo = False
        if BOOK4TIME_WEBHOOK_URL:
            try:
                resp = httpx.post(BOOK4TIME_WEBHOOK_URL, json=registro, timeout=10.0)
                sincronizado_externo = resp.is_success
            except Exception:
                sincronizado_externo = False

        return {
            "ok": True,
            "codigo_reserva": codigo,
            "reserva": insertado.data[0] if insertado.data else registro,
            "portal_online_spatime": SPATIME_BOOKING_URL,
            "sincronizado_api_externa": sincronizado_externo,
        }

    def consultar_reservas_spa(fecha_cita: str = "", nombre_cliente: str = "") -> dict[str, Any]:
        """Consulta las reservas registradas en el spa, filtrando opcionalmente por fecha (YYYY-MM-DD) o cliente."""
        if not supabase_client:
            return {"ok": False, "reservas": []}
        query = supabase_client.table("reservas_spa").select("*").order("fecha_cita", desc=False).limit(25)
        if fecha_cita.strip():
            query = query.eq("fecha_cita", fecha_cita.strip())
        if nombre_cliente.strip():
            query = query.or_(
                f"nombre_cliente.ilike.%{nombre_cliente.strip()}%,apellido_cliente.ilike.%{nombre_cliente.strip()}%"
            )
        res = query.execute()
        return {"ok": True, "total": len(res.data), "reservas": res.data}

    def actualizar_estado_reserva_spa(codigo_reserva: str, nuevo_estado: str) -> dict[str, Any]:
        """Actualiza el estado de una reserva existente ('pendiente_portal', 'confirmada' o 'cancelada')."""
        if not supabase_client:
            return {"ok": False, "mensaje": "Base de datos no disponible."}
        res = (
            supabase_client.table("reservas_spa")
            .update({"estado": nuevo_estado.strip()})
            .eq("codigo_reserva", codigo_reserva.strip())
            .execute()
        )
        return {"ok": bool(res.data), "actualizado": res.data}

    return [crear_reserva_spa, consultar_reservas_spa, actualizar_estado_reserva_spa]


REGLAS_ESTILO = (
    "Reglas de comunicación:\n"
    "1. Habla de forma natural, cercana, cálida y humana, como un compañero del equipo de Sanctuary Spa (evita sonar robótico o acartonado).\n"
    "2. NUNCA uses símbolos de formato como asteriscos (*), guiones (-), numerales (#), guiones bajos (_) ni viñetas. Escribe en párrafos naturales y fluidos.\n"
    "3. Sintetiza la información y entrégala poco a poco: si te piden el menú completo o una lista muy larga, da primero un resumen breve de lo principal y pregunta qué parte quieren ver en detalle.\n"
    "4. Cuando menciones tratamientos o masajes, escribe los precios siempre en números y en dólares (ej. $185 USD), y coloca cada tratamiento en una línea separada con un salto de línea entre uno y otro (sin guiones ni viñetas), indicando nombre, duración y precio.\n"
    "5. Usa el nombre del usuario solo para saludarlo al inicio o de forma muy esporádica; NO repitas su nombre en cada respuesta seguida.\n"
    "6. Cuando te consulten un dato que aún no figure en nuestros registros, NUNCA respondas con frases frías o técnicas como 'Error', 'No se encontró en la base de datos' o 'No tengo acceso'. Dilo con mucha amabilidad y naturalidad, por ejemplo comentando que ese detalle específico todavía no lo tienes anotado por aquí, ofreciendo opciones cercanas que sí tengamos o sugiriendo confirmarlo con Génesis o Helen para sumarlo.\n"
    "7. Tienes herramientas reales para crear, consultar y actualizar reservas de spa (crear_reserva_spa, consultar_reservas_spa, actualizar_estado_reserva_spa), alineadas con nuestro portal oficial online Agilysys SpaTime de Marriott ("
    + SPATIME_HOME_URL
    + "). Si te piden crear una reserva y ya te dieron al menos el nombre del cliente, el servicio, la fecha y la hora, ejecútala de inmediato con crear_reserva_spa, confirma el código generado (ej. SPA-...) e indica el enlace directo del portal SpaTime por si recepción o el huésped desean completarla en la pasarela online. Si falta algún dato indispensable (nombre del cliente, tratamiento, fecha u hora), pídelo con amabilidad.\n"
)


def generar_respuesta_ia(usuario: dict[str, Any], mensaje: str, contexto: str) -> str:
    """Genera la respuesta operativa usando Gemini con contexto y herramientas de reservas."""
    if not gemini_client:
        return "Hola, en este momento estoy terminando de conectar mi servicio de respuesta. Inténtalo de nuevo en un minuto, por favor."
    ahora_rd = fecha_hora_rd().strftime("%Y-%m-%d %H:%M (UTC-4, República Dominicana)")
    prompt = (
        f"Eres el asistente operativo interno de Sanctuary Spa (Sanctuary Cap Cana, a Luxury Collection Resort).\n"
        f"Fecha y hora actual en República Dominicana: {ahora_rd}.\n"
        f"Estás hablando con {usuario['nombre']} ({usuario['puesto']}, rol: {usuario['rol']}).\n"
        f"{REGLAS_ESTILO}"
        f"Usa estos datos reales para responder:\n"
        f"{contexto}\n\n"
        f"Consulta del usuario: {mensaje}"
    )
    herramientas = construir_herramientas_reservas(usuario["nombre"])
    try:
        response = gemini_client.models.generate_content(
            model="gemini-3.5-flash-lite",
            contents=prompt,
            config=types.GenerateContentConfig(tools=herramientas),
        )
        return response.text or MENSAJE_FALLBACK_AMIGABLE
    except Exception:
        return MENSAJE_FALLBACK_AMIGABLE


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
    return {"status": "ok", "service": "sanctuary-spa-agent", "version": "0.3.0"}


@app.post("/test-chat")
async def test_chat(body: TestChatRequest) -> dict[str, Any]:
    """Endpoint para conversar con el agente desde la interfaz web o pruebas."""
    usuario = obtener_usuario_autorizado(body.telefono)
    if not usuario:
        raise HTTPException(status_code=403, detail=MENSAJE_NO_AUTORIZADO_AMIGABLE)
    contexto = obtener_contexto_spa()
    respuesta = generar_respuesta_ia(usuario, body.mensaje, contexto)
    return {"usuario": usuario["nombre"], "respuesta": respuesta}


@app.post("/test-audio")
async def test_audio(
    telefono: str = Form(...),
    audio: UploadFile = File(...),
) -> dict[str, Any]:
    """Recibe una nota de voz desde el chat web y responde usando Gemini + herramientas."""
    usuario = obtener_usuario_autorizado(telefono)
    if not usuario:
        raise HTTPException(status_code=403, detail=MENSAJE_NO_AUTORIZADO_AMIGABLE)
    if not gemini_client:
        raise HTTPException(status_code=503, detail=MENSAJE_FALLBACK_AMIGABLE)
    audio_bytes = await audio.read()
    mime_type = audio.content_type or "audio/webm"
    contexto = obtener_contexto_spa()
    ahora_rd = fecha_hora_rd().strftime("%Y-%m-%d %H:%M (UTC-4, República Dominicana)")
    prompt = (
        f"Eres el asistente operativo interno de Sanctuary Spa (Sanctuary Cap Cana, a Luxury Collection Resort).\n"
        f"Fecha y hora actual en República Dominicana: {ahora_rd}.\n"
        f"Estás hablando con {usuario['nombre']} ({usuario['puesto']}, rol: {usuario['rol']}).\n"
        f"{REGLAS_ESTILO}"
        f"Responde a la nota de voz usando estos datos reales:\n"
        f"{contexto}"
    )
    herramientas = construir_herramientas_reservas(usuario["nombre"])
    try:
        response = gemini_client.models.generate_content(
            model="gemini-3.5-flash-lite",
            contents=[prompt, types.Part.from_bytes(data=audio_bytes, mime_type=mime_type)],
            config=types.GenerateContentConfig(tools=herramientas),
        )
        return {"usuario": usuario["nombre"], "respuesta": response.text or MENSAJE_FALLBACK_AMIGABLE}
    except Exception:
        return {"usuario": usuario["nombre"], "respuesta": MENSAJE_FALLBACK_AMIGABLE}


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
        await enviar_whatsapp(telefono, MENSAJE_NO_AUTORIZADO_AMIGABLE)
        return {"status": "unauthorized"}

    contexto = obtener_contexto_spa()
    respuesta = generar_respuesta_ia(usuario, texto, contexto)
    await enviar_whatsapp(telefono, respuesta)
    return {"status": "sent"}
