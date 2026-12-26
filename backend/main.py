"""Backend para el Agente Operativo de Sanctuary Spa con integración directa en tiempo real a Agilysys SpaTime e idioma automático por país."""

import base64
import os
import re
import struct
import time
import unicodedata
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import edge_tts
import httpx
from dotenv import load_dotenv
from fastapi import FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, PlainTextResponse, RedirectResponse, Response
from google import genai
from google.genai import types
from pydantic import BaseModel
from supabase import Client, ClientOptions, create_client

try:
    from backend import admin as panel
except ImportError:  # ejecución directa desde la carpeta backend/
    import admin as panel

load_dotenv()

APP_VERSION = "0.6.1"
app = FastAPI(title="Sanctuary Spa AI Agent", version=APP_VERSION)

WHATSAPP_VERIFY_TOKEN = os.getenv("WHATSAPP_VERIFY_TOKEN", "sanctuary-spa-verify-token")
WHATSAPP_TOKEN = os.getenv("WHATSAPP_TOKEN", "")
WHATSAPP_PHONE_NUMBER_ID = os.getenv("WHATSAPP_PHONE_NUMBER_ID", "")
SUPABASE_URL = os.getenv("SUPABASE_URL", "")
SUPABASE_KEY = os.getenv("SUPABASE_KEY", "")
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")
BOOK4TIME_WEBHOOK_URL = os.getenv("BOOK4TIME_WEBHOOK_URL", "")

# Configuración oficial del portal Agilysys SpaTime de Sanctuary Spa (Marriott PUJLC)
SPATIME_API_BASE = "https://naapi.spatime.com/api"
SPATIME_ACCOUNT_NAME = "ys77710"
SPATIME_LOCATION_ID = "5292467"
SPATIME_BOOKING_URL = "https://na.spatime.com/ys77710/5292467/offering?types=1,0,4,8,16"
SPATIME_HOME_URL = "https://na.spatime.com/ys77710/5292467/home"
SPATIME_DEFAULT_EMAIL = "spa@sanctuarycapcana.com"

MENSAJE_NO_AUTORIZADO_ES = (
    "Hola. Todavía no encuentro tu número registrado en la lista autorizada del equipo de Sanctuary Spa. "
    "Por favor, pídele a Génesis, Helen u Omar que confirmen tu teléfono para activarte el acceso enseguida."
)
MENSAJE_NO_AUTORIZADO_EN = (
    "Hello. I could not find your phone number in the authorized Sanctuary Spa team list yet. "
    "Please ask Génesis, Helen, or Omar to confirm your number so we can enable your access right away."
)

MENSAJE_FALLBACK_ES = (
    "Disculpa, en este momento tuve una breve pausa consultando el sistema del spa. "
    "¿Me podrías repetir tu mensaje en unos segundos, por favor?"
)
MENSAJE_FALLBACK_EN = (
    "I apologize, I had a brief pause while checking the spa system. "
    "Could you please repeat your request in a few seconds?"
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

# Cachés en memoria para acelerar respuestas y evitar llamadas repetitivas
_SPATIME_CACHE: dict[str, Any] = {
    "token": None,
    "token_exp": 0.0,
    "services": None,
    "services_exp": 0.0,
    "guest_types": None,
    "guest_types_exp": 0.0,
}
_CONTEXTO_ESTATICO_CACHE: dict[str, Any] = {
    "texto": "",
    "exp": 0.0,
}

# Memoria de sesión activa por teléfono: saluda solo al inicio o tras 30 min de inactividad
INACTIVIDAD_SALUDO_SEG = 30 * 60.0
_SESIONES_CHAT: dict[str, dict[str, Any]] = {}


class TestChatRequest(BaseModel):
    telefono: str
    mensaje: str


class TTSRequest(BaseModel):
    texto: str
    estilo: str = "dominicana"
    telefono: str = ""
    idioma: str = ""


# Solo dos voces oficiales: Femenina Dominicana y Masculina Dominicana (volumen 100% estable sin bombeo)
VOCES_NEURONALES: dict[str, dict[str, tuple[str, str]]] = {
    "dominicana": {
        "es": ("es-DO-RamonaNeural", "+3%"),
        "en": ("en-US-AriaNeural", "+2%"),
    },
    "masculina": {
        "es": ("es-DO-EmilioNeural", "+3%"),
        "en": ("en-US-GuyNeural", "+2%"),
    },
}
VOCES_GEMINI_FALLBACK: dict[str, str] = {
    "dominicana": "Kore",
    "masculina": "Orus",
}
_TTS_CACHE: dict[tuple[str, str, str], tuple[bytes, str]] = {}


def limpiar_texto_para_voz(texto: str, idioma: str = "es") -> str:
    """Limpia símbolos y adapta precios/abreviaturas para lectura hablada fluida y natural."""
    t = re.sub(r"[*_`~#>•]", "", texto or "")
    t = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", t)
    t = re.sub(r"https?://\S+", "", t)
    if idioma == "es":
        t = re.sub(r"\$(\d+(?:[.,]\d+)?)\s*USD\b", r"\1 dólares", t, flags=re.IGNORECASE)
        t = re.sub(r"\bext\.\s*(\d+)", r"extensión \1", t, flags=re.IGNORECASE)
    else:
        t = re.sub(r"\$(\d+(?:[.,]\d+)?)\s*USD\b", r"\1 dollars", t, flags=re.IGNORECASE)
    t = re.sub(r"\s+", " ", t).strip()
    return t[:1800]


def _pcm16_a_wav(pcm_bytes: bytes, sample_rate: int = 24000) -> bytes:
    """Envuelve audio PCM de 16 bits mono en un encabezado WAV estándar."""
    byte_rate = sample_rate * 2
    header = struct.pack(
        "<4sI4s4sIHHIIHH4sI",
        b"RIFF",
        36 + len(pcm_bytes),
        b"WAVE",
        b"fmt ",
        16,
        1,
        1,
        sample_rate,
        byte_rate,
        2,
        16,
        b"data",
        len(pcm_bytes),
    )
    return header + pcm_bytes


def normalizar_telefono(raw: str) -> str:
    """Limpia símbolos y quita el 1 inicial en números NANP de 11 dígitos."""
    digitos = re.sub(r"\D", "", raw or "")
    if len(digitos) == 11 and digitos.startswith("1"):
        return digitos[1:]
    if len(digitos) == 13 and digitos.startswith("001"):
        return digitos[3:]
    return digitos


def es_numero_dominicano(raw: str) -> bool:
    """Identifica si el teléfono pertenece a República Dominicana (+1 809, 829, 849)."""
    digitos = re.sub(r"\D", "", raw or "")
    return bool(re.match(r"^(?:001|1)?(?:809|829|849)\d{7}$", digitos))


def mensaje_no_autorizado(telefono: str) -> str:
    return MENSAJE_NO_AUTORIZADO_ES if es_numero_dominicano(telefono) else MENSAJE_NO_AUTORIZADO_EN


def mensaje_fallback(telefono: str) -> str:
    return MENSAJE_FALLBACK_ES if es_numero_dominicano(telefono) else MENSAJE_FALLBACK_EN


def fecha_hora_rd() -> datetime:
    """Devuelve la fecha y hora actual en República Dominicana (UTC-4)."""
    return datetime.now(timezone(timedelta(hours=-4)))


def invalidar_cache_contexto() -> None:
    _CONTEXTO_ESTATICO_CACHE["exp"] = 0.0


def obtener_estado_sesion(telefono: str) -> tuple[bool, str]:
    """Determina si corresponde saludar (primera vez o tras >=30 min sin hablar) y devuelve historial reciente."""
    clave = normalizar_telefono(telefono) or (telefono or "").strip()
    ahora = time.time()
    sesion = _SESIONES_CHAT.get(clave)
    if not sesion or (ahora - float(sesion.get("last_ts", 0.0))) >= INACTIVIDAD_SALUDO_SEG:
        _SESIONES_CHAT[clave] = {"last_ts": ahora, "ya_saludo": False, "turnos": []}
        return True, ""

    turnos: list[dict[str, str]] = sesion.get("turnos") or []
    lineas = [f"{t['rol']}: {t['texto']}" for t in turnos[-6:]]
    historial = "\n".join(lineas)
    permitir_saludo = not bool(sesion.get("ya_saludo", False))
    return permitir_saludo, historial


def registrar_turno_sesion(telefono: str, texto_usuario: str, texto_asistente: str) -> None:
    """Actualiza la marca de actividad y guarda el intercambio reciente de la conversación activa."""
    clave = normalizar_telefono(telefono) or (telefono or "").strip()
    ahora = time.time()
    sesion = _SESIONES_CHAT.setdefault(clave, {"last_ts": ahora, "ya_saludo": False, "turnos": []})
    sesion["last_ts"] = ahora
    sesion["ya_saludo"] = True
    turnos: list[dict[str, str]] = sesion.setdefault("turnos", [])
    turnos.append({"rol": "Usuario", "texto": (texto_usuario or "").strip()[:350]})
    turnos.append({"rol": "Asistente", "texto": (texto_asistente or "").strip()[:450]})
    if len(turnos) > 10:
        del turnos[:-10]


def limpiar_saludo_repetido(respuesta: str, nombre_usuario: str, permitir_saludo: bool) -> str:
    """Elimina saludos repetitivos ('Hola Omar, un gusto saludarte...') cuando la conversación ya está en curso."""
    texto = (respuesta or "").strip()
    if permitir_saludo or not texto:
        return texto

    primer_nombre = re.escape(((nombre_usuario or "").strip().split() or [""])[0])
    patrones = [
        rf"^¡?(?:hola|buenos\s+d[ií]as|buenas\s+tardes|buenas\s+noches|saludos|hello|hi|hey)\b[^.!?\n]{{0,55}}\b{primer_nombre}\b[^.!?\n]{{0,65}}[.!?,:]\s*",
        r"^¡?(?:hola|hello|hi|hey)\b[,.\s!]*(?:(?:es\s+)?un\s+(?:gusto|placer)\s+saludarte[^.!?\n]{0,40}[.!?,:]\s*)?",
        r"^(?:(?:es\s+)?un\s+(?:gusto|placer)\s+saludarte|qué\s+gusto\s+saludarte|nice\s+to\s+(?:greet|hear\s+from)\s+you)[^.!?\n]{0,45}[.!?,:]\s*",
    ]

    limpio = texto
    for _ in range(2):
        cambio = False
        for pat in patrones:
            if not primer_nombre and pat == patrones[0]:
                continue
            nuevo = re.sub(pat, "", limpio, count=1, flags=re.IGNORECASE).lstrip()
            if nuevo != limpio and len(nuevo) >= 15:
                limpio = nuevo
                cambio = True
        if not cambio:
            break

    if limpio and limpio != texto:
        limpio = limpio[0].upper() + limpio[1:]
    return limpio


def obtener_usuario_autorizado(telefono: str) -> dict[str, Any] | None:
    """Verifica si el número de teléfono está activo en usuarios_autorizados."""
    if not supabase_client:
        return None
    solo_digitos = re.sub(r"\D", "", telefono or "")
    tel_limpio = normalizar_telefono(telefono)
    candidatos = list(
        {
            c
            for c in [
                tel_limpio,
                solo_digitos,
                f"1{tel_limpio}" if tel_limpio else "",
                f"+1{tel_limpio}" if tel_limpio else "",
                f"+{solo_digitos}" if solo_digitos else "",
                (telefono or "").strip(),
            ]
            if c
        }
    )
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
    """Lee los archivos Markdown de la carpeta knowledge/."""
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
    """Consulta catálogo, inventario, perfiles, info exclusiva del spa y reservas recientes."""
    if not supabase_client:
        return "Nota: La conexión a la base de datos no está disponible temporalmente."

    ahora_ts = time.time()
    if not _CONTEXTO_ESTATICO_CACHE["texto"] or ahora_ts >= _CONTEXTO_ESTATICO_CACHE["exp"]:
        servicios = (
            supabase_client.table("servicios_spa")
            .select("nombre_es, nombre_en, duracion_minutos, precio_usd")
            .limit(120)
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
        conocimiento = obtener_conocimiento_markdown()
        _CONTEXTO_ESTATICO_CACHE["texto"] = (
            f"Información Oficial Exclusiva de Sanctuary Spa (Marriott / SpaTime): {info_oficial.data}\n"
            f"Servicios del Menú: {servicios.data}\n"
            f"Inventario y Productos: {inventario.data}\n"
            f"Perfiles del Personal (sin teléfonos privados): {perfiles.data}\n"
            f"Manuales y Protocolos:\n{conocimiento}"
        )
        _CONTEXTO_ESTATICO_CACHE["exp"] = ahora_ts + 90.0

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
    return f"{_CONTEXTO_ESTATICO_CACHE['texto']}\n\nReservas Registradas en el Sistema: {reservas.data}"


# =====================================================================
# CLIENTE OFICIAL EN TIEMPO REAL PARA AGILYSYS SPATIME (SANCTUARY SPA)
# =====================================================================

def _texto_plano(texto: str) -> str:
    """Convierte a minúsculas, sin acentos ni signos para búsqueda flexible."""
    sin_acentos = "".join(
        c for c in unicodedata.normalize("NFD", texto or "") if unicodedata.category(c) != "Mn"
    )
    limpio = re.sub(r"[^a-z0-9\s]", " ", sin_acentos.lower())
    return re.sub(r"\s+", " ", limpio).strip()


def _spatime_headers(token: str | None = None) -> dict[str, str]:
    headers = {
        "accountName": SPATIME_ACCOUNT_NAME,
        "uiCulture": "en-US",
        "Accept": "application/json",
        "Content-Type": "application/json",
        "Origin": "https://na.spatime.com",
        "Referer": "https://na.spatime.com/",
    }
    if token:
        headers["locationToken"] = token
    return headers


def _spatime_obtener_token(client: httpx.Client) -> str:
    ahora = time.time()
    if _SPATIME_CACHE["token"] and ahora < _SPATIME_CACHE["token_exp"]:
        return _SPATIME_CACHE["token"]
    resp = client.post(
        f"{SPATIME_API_BASE}/Locations/createToken",
        headers=_spatime_headers(),
        json={"locationId": SPATIME_LOCATION_ID},
    )
    resp.raise_for_status()
    data = resp.json()
    token = data["locationToken"]
    exp = float(data.get("expiredEpoch") or (ahora + 1800)) - 120.0
    _SPATIME_CACHE["token"] = token
    _SPATIME_CACHE["token_exp"] = max(exp, ahora + 300.0)
    return token


def _spatime_obtener_catalogo(client: httpx.Client, token: str) -> list[dict[str, Any]]:
    ahora = time.time()
    if _SPATIME_CACHE["services"] and ahora < _SPATIME_CACHE["services_exp"]:
        return _SPATIME_CACHE["services"]
    resp = client.get(
        f"{SPATIME_API_BASE}/Service/{SPATIME_LOCATION_ID}/ServiceSet",
        headers=_spatime_headers(token),
    )
    resp.raise_for_status()
    data = resp.json()
    activos = [
        s
        for s in (data.get("services") or [])
        if s.get("isActive", True) and s.get("onlineEnabled", True) and not s.get("callToBook", False)
    ]
    _SPATIME_CACHE["services"] = activos
    _SPATIME_CACHE["services_exp"] = ahora + 600.0
    return activos


def _spatime_obtener_guest_types(client: httpx.Client, token: str) -> list[dict[str, Any]]:
    ahora = time.time()
    if _SPATIME_CACHE["guest_types"] and ahora < _SPATIME_CACHE["guest_types_exp"]:
        return _SPATIME_CACHE["guest_types"]
    resp = client.get(
        f"{SPATIME_API_BASE}/Account/GuestTypes",
        headers=_spatime_headers(token),
    )
    resp.raise_for_status()
    datos = resp.json() or []
    _SPATIME_CACHE["guest_types"] = datos
    _SPATIME_CACHE["guest_types_exp"] = ahora + 900.0
    return datos


ALIAS_SERVICIOS_ES_EN: list[tuple[str, str]] = [
    ("bikini balance", "begin balance"),
    ("begining balance", "begin balance"),
    ("piedras calientes", "truly peaceful"),
    ("hot stone", "truly peaceful"),
    ("aromaterapia", "aromatherapy massage"),
    ("prenatal", "true love prenatal"),
    ("embarazada", "true love prenatal"),
    ("hidroterapia", "spa hydrotherapy pass"),
    ("circuito de agua", "water journey"),
    ("bambu", "green soul bamboo"),
    ("bamboo", "green soul bamboo"),
    ("cacao", "cocoa lover"),
    ("chocolate", "cocoa lover"),
    ("taino", "taino s sensation"),
    ("despues del sol", "sos after sun"),
    ("after sun", "sos after sun"),
    ("limpieza facial", "7 step skinovage facial"),
    ("vitamina c", "ultimate vitamin c"),
    ("corte de caballero", "men s haircut"),
    ("corte de hombre", "men s haircut"),
    ("corte de dama", "women s haircut"),
    ("corte de mujer", "women s haircut"),
    ("barba", "beard cut"),
    ("manicura basica", "basic manicure"),
    ("pedicura basica", "basic pedicure"),
    ("manicura spa", "spa manicure"),
    ("pedicura spa", "spa pedicure"),
    ("unas acrilicas", "acrylic nails"),
    ("trenzas", "braids"),
    ("maquillaje", "make up"),
    ("novia", "bridal"),
]


def _buscar_servicio_spatime(
    servicios: list[dict[str, Any]], consulta: str, duracion_minutos: int = 0
) -> tuple[dict[str, Any] | None, list[str]]:
    """Encuentra el servicio oficial en SpaTime aceptando nombres en español, inglés o voz."""
    q = _texto_plano(consulta)
    for origen, destino in ALIAS_SERVICIOS_ES_EN:
        if origen in q:
            q = q.replace(origen, destino)

    # Extrae duración si venía escrita dentro del nombre (ej. "80 min")
    if duracion_minutos <= 0:
        m_dur = re.search(r"\b(25|30|45|50|60|75|80|90|100|110|120|130)\s*(?:min|minutos|m)?\b", q)
        if m_dur:
            duracion_minutos = int(m_dur.group(1))

    stopwords = {"min", "minutos", "masaje", "massage", "tratamiento", "treatment", "de", "del", "el", "la", "un", "una", "para", "en"}
    tokens = [t for t in q.split() if t not in stopwords and not t.isdigit()]

    puntuados: list[tuple[float, dict[str, Any]]] = []
    for srv in servicios:
        nombre_norm = _texto_plano(srv.get("name", ""))
        desc_norm = _texto_plano(srv.get("description", ""))
        dur_srv = int(srv.get("duration") or 0)
        score = 0.0

        if q and q == nombre_norm:
            score += 120.0
        elif q and q in nombre_norm:
            score += 80.0

        if tokens:
            coincidencias_nombre = sum(1 for t in tokens if t in nombre_norm)
            coincidencias_desc = sum(1 for t in tokens if t in desc_norm)
            if coincidencias_nombre == len(tokens):
                score += 65.0
            score += coincidencias_nombre * 22.0
            score += coincidencias_desc * 6.0

        if score > 0:
            if duracion_minutos > 0:
                if dur_srv == duracion_minutos:
                    score += 25.0
                elif abs(dur_srv - duracion_minutos) <= 5:
                    score += 10.0
                else:
                    score -= 12.0
            elif dur_srv == 50:
                # Si existen versiones de 50 y 80 min y no se indicó duración, prioriza 50 min estándar
                score += 4.0
            puntuados.append((score, srv))

    puntuados.sort(key=lambda x: x[0], reverse=True)
    sugerencias = [
        f"{s['name']} ({s.get('duration')} min, ${round(float(s.get('price', 0)) * 1.18, 2)} USD impuestos incl.)"
        for _, s in puntuados[:5]
    ]
    if not puntuados or puntuados[0][0] < 18.0:
        ejemplos = sugerencias or [f"{s['name']} ({s.get('duration')} min)" for s in servicios[:8]]
        return None, ejemplos
    return puntuados[0][1], sugerencias


def _minutos_a_hora_12h(minutos: int) -> str:
    h24 = minutos // 60
    m = minutos % 60
    sufijo = "AM" if h24 < 12 else "PM"
    h12 = h24 % 12 or 12
    return f"{h12}:{m:02d} {sufijo}"


def _parsear_hora_a_minutos(hora_str: str) -> int | None:
    """Convierte expresiones como '3:00 p. m.', '15:00', '3 de la tarde', '11 am' a minutos desde medianoche."""
    t = _texto_plano(hora_str)
    if not t:
        return None
    es_pm = any(p in t for p in ["pm", "p m", "tarde", "noche"])
    es_am = any(a in t for a in ["am", "a m", "manana", "madrugada"])

    m = re.search(r"\b(\d{1,2})(?:\s*[:h.\s]\s*(\d{2}))?\b", hora_str.lower())
    if not m:
        return None
    hora = int(m.group(1))
    minuto = int(m.group(2) or 0)
    if hora > 23 or minuto > 59:
        return None

    if hora >= 13:
        return hora * 60 + minuto
    if es_pm and hora < 12:
        hora += 12
    elif es_am and hora == 12:
        hora = 0
    elif not es_am and not es_pm:
        # En horario operativo del spa (8:00 AM - 6:50 PM), horas 1..6 sin sufijo corresponden a la tarde (PM)
        if 1 <= hora <= 6:
            hora += 12
    return hora * 60 + minuto


def _resolver_guest_type_id(guest_types: list[dict[str, Any]], texto_tipo: str) -> int:
    buscado = _texto_plano(texto_tipo)
    for gt in guest_types:
        desc = _texto_plano(gt.get("description", ""))
        if buscado and (buscado == desc or buscado in desc or desc in buscado):
            return int(gt["guestTypeId"])
    for gt in guest_types:
        if gt.get("isDefault"):
            return int(gt["guestTypeId"])
    return 5292471  # Hotel Guest por defecto


def _normalizar_genero_spatime(genero: str) -> str:
    g = _texto_plano(genero)
    if g in {"f", "female", "femenino", "femenina", "mujer", "dama"}:
        return "F"
    if g in {"m", "male", "masculino", "hombre", "caballero"}:
        return "M"
    return "N"


def _consultar_slots_spatime(
    client: httpx.Client, token: str, service_id: int, fecha_cita: str
) -> list[dict[str, Any]]:
    payload = {
        "selectedDateTime": fecha_cita,
        "customerId": 0,
        "serviceServeMode": 0,
        "searchTargetDateOnly": True,
        "serviceCriterias": [
            {
                "serviceId": int(service_id),
                "addOnServiceIds": [],
                "techPrefRequestTypeId": 601,
            }
        ],
    }
    resp = client.post(
        f"{SPATIME_API_BASE}/Availability/{SPATIME_LOCATION_ID}/GetAvailability?multiResultsPerTimeslot=true",
        headers=_spatime_headers(token),
        json=payload,
    )
    resp.raise_for_status()
    dias = resp.json() or []
    for d in dias:
        if str(d.get("availableDate", "")).startswith(fecha_cita):
            return d.get("timeSlots") or []
    return []


def construir_herramientas_reservas(nombre_colaborador: str, telefono_colaborador: str):
    """Crea las herramientas operativas conectadas en vivo con Agilysys SpaTime y Supabase."""

    def consultar_disponibilidad_spatime(
        servicio: str,
        fecha_cita: str,
        duracion_minutos: int = 0,
        terapeuta_preferido: str = "Sin preferencia",
    ) -> dict[str, Any]:
        """Consulta en tiempo real los horarios y terapeutas disponibles en el sistema oficial SpaTime del spa.

        Args:
            servicio: Nombre del tratamiento o masaje (ej. 'Begin Balance', 'Truly Peaceful', 'Facial').
            fecha_cita: Fecha en formato YYYY-MM-DD (ej. '2026-12-23').
            duracion_minutos: Duración deseada en minutos (0 para detectar automáticamente).
            terapeuta_preferido: Nombre de terapeuta específica o 'Sin preferencia'.
        """
        fecha_limpia = fecha_cita.strip()[:10]
        try:
            with httpx.Client(timeout=20.0, verify=False) as client:
                token = _spatime_obtener_token(client)
                catalogo = _spatime_obtener_catalogo(client, token)
                srv, sugerencias = _buscar_servicio_spatime(catalogo, servicio, duracion_minutos)
                if not srv:
                    return {
                        "ok": False,
                        "motivo": "servicio_no_encontrado",
                        "mensaje": "No encontré un servicio con ese nombre exacto en SpaTime.",
                        "tratamientos_sugeridos_spatime": sugerencias,
                    }

                slots_raw = _consultar_slots_spatime(client, token, int(srv["id"]), fecha_limpia)
                filtro_terapeuta = _texto_plano(terapeuta_preferido)
                filtrar = filtro_terapeuta and filtro_terapeuta not in {
                    "sin preferencia",
                    "no preference",
                    "cualquiera",
                    "any",
                    "no especificado",
                }

                horarios_detalle = []
                for ts in slots_raw:
                    srs = ts.get("searchResults") or []
                    if not srs:
                        continue
                    minutos = int(srs[0]["startTime"])
                    terapeutas_hora = []
                    for r in srs:
                        tech = r.get("technician") or {}
                        nom_tech = f"{tech.get('firstName', '')} {tech.get('lastName', '')}".strip()
                        if filtrar and filtro_terapeuta not in _texto_plano(nom_tech):
                            continue
                        if nom_tech:
                            terapeutas_hora.append(nom_tech)
                    if filtrar and not terapeutas_hora:
                        continue
                    horarios_detalle.append(
                        {
                            "hora": _minutos_a_hora_12h(minutos),
                            "terapeutas_disponibles": terapeutas_hora,
                        }
                    )

                precio_neto = round(float(srv.get("price") or 0.0), 2)
                precio_total_usd = round(precio_neto * 1.18, 2)
                return {
                    "ok": True,
                    "servicio_oficial_spatime": srv["name"],
                    "service_id_spatime": srv["id"],
                    "duracion_minutos": srv.get("duration"),
                    "precio_base_usd": precio_neto,
                    "precio_con_impuestos_usd": precio_total_usd,
                    "fecha_cita": fecha_limpia,
                    "total_horarios_disponibles": len(horarios_detalle),
                    "horarios_disponibles": horarios_detalle,
                }
        except Exception as exc:
            return {
                "ok": False,
                "motivo": "error_conexion_spatime",
                "mensaje": f"No fue posible consultar la disponibilidad en vivo de SpaTime: {exc}",
            }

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
        notas: str = "",
    ) -> dict[str, Any]:
        """Crea una reserva REAL directamente en la plataforma oficial Agilysys SpaTime de Sanctuary Spa y la sincroniza en Supabase.

        IMPORTANTE: Solo devuelve confirmado_en_spatime=True cuando PerformBooking de SpaTime confirma la cita con número oficial.

        Args:
            nombre_cliente: Nombre del cliente (o nombre y apellido juntos, ej. 'Omar Alcena').
            servicio: Nombre del tratamiento, masaje, facial o servicio de salón.
            fecha_cita: Fecha de la cita en formato YYYY-MM-DD (ej. '2026-12-23').
            hora_cita: Hora solicitada (ej. '3:00 PM', '15:00', '11:00 AM').
            apellido_cliente: Apellido del cliente (si no venía incluido en nombre_cliente).
            genero: 'Female', 'Male' o 'No especificado'.
            telefono_cliente: Teléfono del huésped (opcional; si se omite usa teléfono de contacto interno).
            email_cliente: Correo del huésped para enviarle confirmación por email (opcional).
            tipo_huesped: 'Hotel Guest', 'Local Guest', 'Cap Cana Resident APROCAP' o nivel Marriott Bonvoy.
            habitacion: Número de habitación o suite del huésped (opcional).
            terapeuta_preferido: Nombre de la terapeuta deseada, 'Femenina', 'Masculino' o 'Sin preferencia'.
            duracion_minutos: Duración en minutos (0 para usar la duración oficial del servicio).
            notas: Observaciones, alergias, presión deseada o detalles de la reserva.
        """
        partes_nombre = (nombre_cliente or "").strip().split()
        apellido_limpio = (apellido_cliente or "").strip()
        if apellido_limpio:
            first_name = " ".join(partes_nombre) if partes_nombre else ""
            last_name = apellido_limpio
        elif len(partes_nombre) >= 2:
            first_name = partes_nombre[0]
            last_name = " ".join(partes_nombre[1:])
        else:
            first_name = partes_nombre[0] if partes_nombre else ""
            last_name = ""

        if not first_name or not last_name:
            return {
                "ok": False,
                "confirmado_en_spatime": False,
                "motivo": "falta_nombre_o_apellido",
                "mensaje": "El sistema oficial SpaTime exige nombre y apellido del cliente para crear la reserva. Por favor solicita el apellido.",
            }

        fecha_limpia = fecha_cita.strip()[:10]
        if not re.match(r"^\d{4}-\d{2}-\d{2}$", fecha_limpia):
            return {
                "ok": False,
                "confirmado_en_spatime": False,
                "motivo": "fecha_invalida",
                "mensaje": "La fecha debe estar en formato YYYY-MM-DD.",
            }

        minutos_deseados = _parsear_hora_a_minutos(hora_cita)
        if minutos_deseados is None:
            return {
                "ok": False,
                "confirmado_en_spatime": False,
                "motivo": "hora_invalida",
                "mensaje": f"No pude interpretar la hora '{hora_cita}'. Indica una hora clara como '3:00 PM' o '11:00 AM'.",
            }

        try:
            with httpx.Client(timeout=25.0, verify=False) as client:
                token = _spatime_obtener_token(client)
                catalogo = _spatime_obtener_catalogo(client, token)
                guest_types = _spatime_obtener_guest_types(client, token)

                srv, sugerencias = _buscar_servicio_spatime(catalogo, servicio, duracion_minutos)
                if not srv:
                    return {
                        "ok": False,
                        "confirmado_en_spatime": False,
                        "motivo": "servicio_no_encontrado_en_spatime",
                        "mensaje": f"No encontré '{servicio}' en el catálogo online de SpaTime.",
                        "tratamientos_sugeridos_spatime": sugerencias,
                    }

                slots_raw = _consultar_slots_spatime(client, token, int(srv["id"]), fecha_limpia)
                mapa_slots: dict[int, list[dict[str, Any]]] = {}
                for ts in slots_raw:
                    srs = ts.get("searchResults") or []
                    if srs:
                        mapa_slots[int(srs[0]["startTime"])] = srs

                horarios_abiertos = [_minutos_a_hora_12h(m) for m in sorted(mapa_slots.keys())]
                if minutos_deseados not in mapa_slots:
                    return {
                        "ok": False,
                        "confirmado_en_spatime": False,
                        "motivo": "horario_no_disponible_en_spatime",
                        "servicio_oficial": srv["name"],
                        "fecha_cita": fecha_limpia,
                        "hora_solicitada": _minutos_a_hora_12h(minutos_deseados),
                        "horarios_disponibles_en_spatime": horarios_abiertos,
                        "mensaje": (
                            f"El horario {_minutos_a_hora_12h(minutos_deseados)} no está disponible en SpaTime "
                            f"para {srv['name']} el {fecha_limpia}. NO confirmes la reserva; ofrece los horarios disponibles."
                        ),
                    }

                candidatos_hora = mapa_slots[minutos_deseados]
                pref_norm = _texto_plano(terapeuta_preferido)
                request_type_id = 601  # NoPreference
                elegido = candidatos_hora[0]

                if pref_norm and pref_norm not in {"sin preferencia", "no preference", "cualquiera", "any", "no especificado"}:
                    if pref_norm in {"femenina", "femenino", "mujer", "female", "dama"}:
                        femeninas = [r for r in candidatos_hora if (r.get("technician") or {}).get("gender") == "F"]
                        if femeninas:
                            elegido = femeninas[0]
                            request_type_id = 603
                    elif pref_norm in {"masculino", "hombre", "male", "caballero"}:
                        masculinos = [r for r in candidatos_hora if (r.get("technician") or {}).get("gender") == "M"]
                        if masculinos:
                            elegido = masculinos[0]
                            request_type_id = 604
                    else:
                        coincidentes = [
                            r
                            for r in candidatos_hora
                            if pref_norm
                            in _texto_plano(
                                f"{(r.get('technician') or {}).get('firstName', '')} {(r.get('technician') or {}).get('lastName', '')}"
                            )
                        ]
                        if not coincidentes:
                            disponibles_esa_hora = [
                                f"{(r.get('technician') or {}).get('firstName', '')} {(r.get('technician') or {}).get('lastName', '')}".strip()
                                for r in candidatos_hora
                            ]
                            return {
                                "ok": False,
                                "confirmado_en_spatime": False,
                                "motivo": "terapeuta_no_disponible_en_ese_horario",
                                "terapeuta_solicitada": terapeuta_preferido,
                                "hora_solicitada": _minutos_a_hora_12h(minutos_deseados),
                                "terapeutas_disponibles_en_esa_hora": disponibles_esa_hora,
                                "mensaje": (
                                    f"{terapeuta_preferido} no figura disponible a las {_minutos_a_hora_12h(minutos_deseados)} en SpaTime. "
                                    "Pregunta si desea agendar con una de las terapeutas disponibles o en otro horario."
                                ),
                            }
                        elegido = coincidentes[0]
                        request_type_id = 602

                tel_digitos = re.sub(r"\D", "", telefono_cliente or "") or normalizar_telefono(telefono_colaborador) or "8095629191"
                email_real = (email_cliente or "").strip()
                tiene_email_huesped = bool(re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", email_real))
                email_para_spatime = email_real if tiene_email_huesped else SPATIME_DEFAULT_EMAIL
                genero_spatime = _normalizar_genero_spatime(genero)
                guest_type_id = _resolver_guest_type_id(guest_types, tipo_huesped)

                partes_nota = []
                if habitacion.strip():
                    partes_nota.append(f"Habitación/Suite: {habitacion.strip()}")
                if notas.strip():
                    partes_nota.append(notas.strip())
                partes_nota.append(f"Gestionado por {nombre_colaborador} vía Agente Sanctuary Spa")
                nota_final = " | ".join(partes_nota)

                guest_obj = {
                    "firstname": first_name,
                    "lastname": last_name,
                    "emailAddress": email_para_spatime,
                    "gender": genero_spatime,
                    "phoneNumber": tel_digitos,
                    "sendPromoViaEmail": False,
                    "sendPromoViaSms": False,
                }

                booking_detail = {
                    "inSameFacility": False,
                    "depositTransactionId": 0,
                    "primaryContact": guest_obj,
                    "customerNote": nota_final,
                    "guestBookingDetails": [
                        {
                            "guestInfo": guest_obj,
                            "guestTypeId": guest_type_id,
                            "requireEmailConfirmation": tiene_email_huesped,
                            "bookingTimeSlots": [
                                {
                                    "cid": elegido.get("cid", 0),
                                    "serviceItemId": int(elegido["serviceId"]),
                                    "addOnIds": [],
                                    "price": float(elegido["price"]),
                                    "priceType": 2,
                                    "technicianId": int(elegido["technicianId"]),
                                    "facilityId": int(elegido["facilityId"]),
                                    "equipmentId": int(elegido.get("equipmentId", -1)),
                                    "selectedBookingDate": f"{fecha_limpia}T00:00:00",
                                    "startTime": int(elegido["startTime"]),
                                    "duration": int(elegido["duration"]),
                                    "preTime": int(elegido.get("preTime", 0)),
                                    "afterTime": int(elegido.get("afterTime", 0)),
                                    "processTime": int(elegido.get("processTime", 0)),
                                    "requestTypeId": request_type_id,
                                    "yieldId": int(elegido.get("yieldId", 0)),
                                    "occupancy": float(elegido.get("occupancy", -1.0)),
                                    "utilization": float(elegido.get("utilization", -1.0)),
                                    "signature": elegido["signature"],
                                    "signatureType": 1,
                                }
                            ],
                            "guestActivityNotes": [],
                        }
                    ],
                }

                # Paso 1: Validar resumen de transacción en SpaTime
                ts_resp = client.post(
                    f"{SPATIME_API_BASE}/Appointment/{SPATIME_LOCATION_ID}/GetTransactionSummary",
                    headers=_spatime_headers(token),
                    json=booking_detail,
                )
                ts_resp.raise_for_status()
                ts_data = ts_resp.json() or {}
                if ts_data.get("returnCode") != 200:
                    return {
                        "ok": False,
                        "confirmado_en_spatime": False,
                        "motivo": "validacion_spatime_fallida",
                        "detalle": ts_data.get("message") or f"Código {ts_data.get('returnCode')}",
                    }

                # Paso 2: Ejecutar la reserva real en recepción de SpaTime (PerformBooking)
                book_resp = client.post(
                    f"{SPATIME_API_BASE}/Appointment/{SPATIME_LOCATION_ID}/PerformBooking",
                    headers=_spatime_headers(token),
                    json=booking_detail,
                )
                book_resp.raise_for_status()
                book_data = book_resp.json() or {}
                if book_data.get("returnCode") != 200:
                    return {
                        "ok": False,
                        "confirmado_en_spatime": False,
                        "motivo": "rechazado_en_perform_booking",
                        "detalle": book_data.get("message") or f"Código {book_data.get('returnCode')}",
                    }

                group_view = book_data.get("groupAppointmentView") or {}
                guest_results = group_view.get("reservationGuestResults") or []
                confirmacion_spatime = ""
                if guest_results and guest_results[0].get("confirmationId"):
                    confirmacion_spatime = str(guest_results[0]["confirmationId"])
                elif group_view.get("reservationNumber"):
                    confirmacion_spatime = str(group_view["reservationNumber"])

                if not confirmacion_spatime:
                    return {
                        "ok": False,
                        "confirmado_en_spatime": False,
                        "motivo": "sin_numero_confirmacion_spatime",
                        "detalle": "SpaTime no devolvió número de confirmación.",
                    }

                tech_info = elegido.get("technician") or {}
                terapeuta_asignada = (
                    f"{tech_info.get('firstName', '')} {tech_info.get('lastName', '')}".strip() or "Asignada en sistema"
                )
                hora_formateada = _minutos_a_hora_12h(int(elegido["startTime"]))
                precio_neto_usd = round(float(srv.get("price") or elegido["price"]), 2)
                precio_total_usd = round(precio_neto_usd * 1.18, 2)

                registro_db = {
                    "codigo_reserva": confirmacion_spatime,
                    "nombre_cliente": first_name,
                    "apellido_cliente": last_name,
                    "genero": genero_spatime,
                    "telefono_cliente": tel_digitos,
                    "email_cliente": email_real or None,
                    "tipo_huesped": tipo_huesped.strip() or "Hotel Guest",
                    "habitacion": habitacion.strip() or None,
                    "servicio": srv["name"],
                    "duracion_minutos": int(elegido["duration"]),
                    "precio_usd": precio_total_usd,
                    "fecha_cita": fecha_limpia,
                    "hora_cita": hora_formateada,
                    "terapeuta_preferido": terapeuta_asignada,
                    "notas": nota_final,
                    "estado": "confirmada",
                    "canal_origen": "agente_ia_spatime",
                    "enlace_portal_online": SPATIME_HOME_URL,
                    "creado_por": nombre_colaborador,
                }

                if supabase_client:
                    supabase_client.table("reservas_spa").insert(registro_db).execute()
                    invalidar_cache_contexto()

                if BOOK4TIME_WEBHOOK_URL:
                    try:
                        client.post(BOOK4TIME_WEBHOOK_URL, json=registro_db, timeout=8.0)
                    except Exception:
                        pass

                return {
                    "ok": True,
                    "confirmado_en_spatime": True,
                    "numero_confirmacion_spatime": confirmacion_spatime,
                    "servicio_oficial": srv["name"],
                    "duracion_minutos": int(elegido["duration"]),
                    "precio_base_usd": precio_neto_usd,
                    "precio_total_con_impuestos_usd": precio_total_usd,
                    "fecha_cita": fecha_limpia,
                    "hora_cita": hora_formateada,
                    "nombre_huesped": f"{first_name} {last_name}",
                    "terapeuta_asignada": terapeuta_asignada,
                    "recordatorio_politica": "Llegar 1 hora antes para check-in y disfrutar de 1 hora de hidroterapia incluida.",
                }
        except Exception as exc:
            return {
                "ok": False,
                "confirmado_en_spatime": False,
                "motivo": "error_comunicacion_spatime",
                "mensaje": f"No se pudo completar el registro directo en SpaTime en este instante: {exc}",
            }

    def consultar_reservas_spa(fecha_cita: str = "", nombre_cliente: str = "") -> dict[str, Any]:
        """Consulta las reservas sincronizadas en la base de datos del spa, filtrando por fecha (YYYY-MM-DD) o cliente."""
        if not supabase_client:
            return {"ok": False, "reservas": []}
        query = supabase_client.table("reservas_spa").select("*").order("fecha_cita", desc=False).limit(25)
        if fecha_cita.strip():
            query = query.eq("fecha_cita", fecha_cita.strip()[:10])
        if nombre_cliente.strip():
            limpio = nombre_cliente.strip()
            query = query.or_(f"nombre_cliente.ilike.%{limpio}%,apellido_cliente.ilike.%{limpio}%")
        res = query.execute()
        return {"ok": True, "total": len(res.data), "reservas": res.data}

    def actualizar_estado_reserva_spa(codigo_reserva: str, nuevo_estado: str) -> dict[str, Any]:
        """Actualiza el estado interno de una reserva registrada en Supabase ('confirmada' o 'cancelada')."""
        if not supabase_client:
            return {"ok": False, "mensaje": "Base de datos no disponible."}
        res = (
            supabase_client.table("reservas_spa")
            .update({"estado": nuevo_estado.strip()})
            .eq("codigo_reserva", codigo_reserva.strip())
            .execute()
        )
        invalidar_cache_contexto()
        return {"ok": bool(res.data), "actualizado": res.data}

    return [
        _con_registro(consultar_disponibilidad_spatime),
        _con_registro(crear_reserva_spa),
        _con_registro(consultar_reservas_spa),
        _con_registro(actualizar_estado_reserva_spa),
    ]


def _con_registro(funcion):
    """Envuelve una herramienta para anotar en el panel cuándo el agente la usa (conserva firma y docstring)."""
    import functools

    @functools.wraps(funcion)
    def envoltura(*args, **kwargs):
        panel.marcar_herramienta(funcion.__name__)
        return funcion(*args, **kwargs)

    return envoltura


REGLAS_ESTILO_BASE = (
    "Reglas de comunicación y operación:\n"
    "1. Habla de forma natural, cercana, cálida y humana, como un compañero experto del equipo de Sanctuary Spa.\n"
    "2. NUNCA uses símbolos de formato como asteriscos (*), guiones (-), numerales (#), guiones bajos (_) ni viñetas. Escribe en párrafos naturales y fluidos.\n"
    "3. Sintetiza la información y entrégala poco a poco: si te piden el menú completo o una lista larga, resume lo principal y pregunta qué categoría desean detallar.\n"
    "4. Cuando menciones tratamientos o masajes, expresa los precios siempre en dólares estadounidenses (ej. $195 USD) en líneas separadas sin viñetas, indicando nombre, duración y precio.\n"
    "5. NO repitas el saludo ni el nombre del colaborador en cada mensaje: solo se saluda al iniciar sesión o después de un periodo largo de inactividad; durante una conversación activa ve directo al grano con calidez y naturalidad.\n"
    "6. Privacidad estricta: NUNCA reveles ni compartas números de teléfono personales de ningún miembro del equipo del spa; solo puedes compartir el teléfono oficial de recepción del spa (+1 809 562 9191 ext. 5494).\n"
    "7. Si te consultan un dato que no esté en nuestros registros, nunca respondas con frases frías como 'Error' o 'No encontrado en la base de datos'; dilo con calidez y ofrece verificarlo con Génesis o Helen.\n"
    "8. Reservas reales en vivo (Agilysys SpaTime): Tus herramientas consultar_disponibilidad_spatime y crear_reserva_spa están conectadas EN TIEMPO REAL con el sistema oficial de recepción SpaTime de Sanctuary Spa. "
    "Cuando te pidan agendar o crear una reserva y tengas nombre y apellido del cliente, tratamiento, fecha y hora, ejecuta crear_reserva_spa. "
    "SOLO puedes afirmar que la reserva quedó creada y confirmada si crear_reserva_spa devuelve confirmado_en_spatime igual a True y numero_confirmacion_spatime con el número oficial de SpaTime; en ese caso entrega el número oficial de confirmación, servicio, fecha, hora y terapeuta asignada, recordando llegar una hora antes para disfrutar de la hidroterapia incluida. "
    "Si crear_reserva_spa devuelve confirmado_en_spatime igual a False (por horario lleno, falta de apellido o cualquier otro motivo), PROHIBIDO inventar confirmaciones: explica amablemente lo ocurrido y ofrece los horarios reales disponibles en SpaTime.\n"
)


def _instruccion_idioma(telefono: str) -> str:
    if es_numero_dominicano(telefono):
        return (
            "REGLA OBLIGATORIA DE IDIOMA: El número de teléfono del usuario es de República Dominicana (+1 809/829/849). "
            "Responde SIEMPRE en ESPAÑOL claro, cálido y natural.\n"
        )
    return (
        "MANDATORY LANGUAGE RULE: The user's phone number is an international number outside the Dominican Republic. "
        "You MUST respond ENTIRELY in warm, natural, professional ENGLISH (even if internal database records are in Spanish, translate them seamlessly to English).\n"
    )


def _instruccion_saludo(telefono: str, permitir_saludo: bool) -> str:
    es_rd = es_numero_dominicano(telefono)
    if permitir_saludo:
        if es_rd:
            return (
                "ESTADO DE CONVERSACIÓN: Es el primer mensaje tras iniciar o después de inactividad. "
                "Puedes dar un saludo breve y natural antes de responder.\n"
            )
        return (
            "CONVERSATION STATE: First message of the session or after inactivity. "
            "You may include a brief, warm greeting before answering.\n"
        )
    if es_rd:
        return (
            "ESTADO DE CONVERSACIÓN: Conversación YA EN CURSO (ya saludaste hace poco). "
            "PROHIBIDO iniciar con 'Hola', 'Hola + nombre', 'Un gusto saludarte', 'Buenos días/tardes/noches' ni presentaciones. "
            "Responde DIRECTAMENTE a lo solicitado con naturalidad y sin repetir el nombre del usuario.\n"
        )
    return (
        "CONVERSATION STATE: Ongoing active conversation (you ALREADY greeted the user moments ago). "
        "DO NOT start with 'Hello', 'Hi', 'Nice to greet you', or the user's name. Go straight to answering naturally.\n"
    )


def generar_respuesta_ia(usuario: dict[str, Any], mensaje: str, contexto: str, telefono: str) -> str:
    """Genera la respuesta operativa usando Gemini con conexión real a SpaTime, control de saludo e idioma por país."""
    if not gemini_client:
        return mensaje_fallback(telefono)
    ahora_rd = fecha_hora_rd().strftime("%Y-%m-%d %H:%M (UTC-4, República Dominicana)")
    regla_idioma = _instruccion_idioma(telefono)
    permitir_saludo, historial = obtener_estado_sesion(telefono)
    regla_saludo = _instruccion_saludo(telefono, permitir_saludo)
    bloque_historial = f"\nHistorial reciente de esta conversación activa:\n{historial}\n" if historial else ""

    prompt = (
        f"{regla_idioma}"
        f"{regla_saludo}"
        f"Eres el asistente operativo oficial de Sanctuary Spa (Sanctuary Cap Cana, a Luxury Collection Resort).\n"
        f"Fecha y hora actual en República Dominicana: {ahora_rd}.\n"
        f"Estás conversando con {usuario['nombre']} ({usuario['puesto']}, rol: {usuario['rol']}).\n"
        f"{REGLAS_ESTILO_BASE}"
        f"Datos exclusivos del departamento de Spa:\n"
        f"{contexto}\n"
        f"{bloque_historial}\n"
        f"{regla_idioma}"
        f"{regla_saludo}"
        f"Mensaje actual del usuario: {mensaje}"
    )
    herramientas = construir_herramientas_reservas(usuario["nombre"], telefono)
    ultimo_error = ""
    for intento in range(2):  # un reintento automático ante fallos momentáneos del modelo
        try:
            response = gemini_client.models.generate_content(
                model="gemini-3.5-flash-lite",
                contents=prompt,
                config=types.GenerateContentConfig(tools=herramientas),
            )
            texto_bruto = (response.text or "").strip()
            if not texto_bruto:
                raise RuntimeError("Respuesta vacía del modelo")
            texto_final = limpiar_saludo_repetido(texto_bruto, usuario["nombre"], permitir_saludo)
            registrar_turno_sesion(telefono, mensaje, texto_final)
            return texto_final
        except Exception as exc:  # noqa: BLE001
            ultimo_error = f"{type(exc).__name__}: {exc}"
            print(f"[agente] Intento {intento + 1}/2 falló: {ultimo_error[:300]}")
            time.sleep(1.2)
    panel.marcar_error(ultimo_error)
    return mensaje_fallback(telefono)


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
    """Sirve la interfaz web de chat con soporte de texto, notas de voz e idioma automático."""
    return FileResponse(Path(__file__).parent / "static" / "index.html")


@app.get("/health")
async def health_check() -> dict[str, str]:
    """Verifica que el servicio esté activo y en la versión con voz neuronal amplificada y conexión SpaTime."""
    return {"status": "ok", "service": "sanctuary-spa-agent", "version": APP_VERSION}


@app.post("/tts")
async def generar_voz_neuronal(body: TTSRequest) -> Response:
    """Sintetiza voz neuronal de alta potencia y naturalidad con selección de estilo e idioma."""
    idioma = (body.idioma or "").strip().lower()
    if idioma not in {"es", "en"}:
        idioma = "es" if (not body.telefono or es_numero_dominicano(body.telefono)) else "en"

    estilo = (body.estilo or "dominicana").strip().lower()
    if estilo not in VOCES_NEURONALES:
        estilo = "dominicana"

    texto_limpio = limpiar_texto_para_voz(body.texto, idioma)
    if not texto_limpio:
        raise HTTPException(status_code=400, detail="Texto vacío")

    clave_cache = (estilo, idioma, texto_limpio)
    if clave_cache in _TTS_CACHE:
        audio_cached, mime_cached = _TTS_CACHE[clave_cache]
        return Response(content=audio_cached, media_type=mime_cached)

    voz_edge, velocidad = VOCES_NEURONALES[estilo][idioma]
    try:
        comm = edge_tts.Communicate(texto_limpio, voice=voz_edge, rate=velocidad, volume="+15%")
        partes_mp3: list[bytes] = []
        async for chunk in comm.stream():
            if chunk.get("type") == "audio" and chunk.get("data"):
                partes_mp3.append(chunk["data"])
        mp3_bytes = b"".join(partes_mp3)
        if mp3_bytes:
            if len(_TTS_CACHE) >= 35:
                _TTS_CACHE.pop(next(iter(_TTS_CACHE)))
            _TTS_CACHE[clave_cache] = (mp3_bytes, "audio/mpeg")
            return Response(content=mp3_bytes, media_type="audio/mpeg")
    except Exception:
        pass

    # Respaldo neuronal con Gemini TTS si Edge TTS no responde temporalmente
    if GEMINI_API_KEY:
        try:
            voz_gemini = VOCES_GEMINI_FALLBACK.get(estilo, "Aoede")
            async with httpx.AsyncClient(timeout=25.0, verify=False) as client:
                r = await client.post(
                    f"https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash-preview-tts:generateContent?key={GEMINI_API_KEY}",
                    json={
                        "contents": [{"parts": [{"text": texto_limpio}]}],
                        "generationConfig": {
                            "responseModalities": ["AUDIO"],
                            "speechConfig": {
                                "voiceConfig": {"prebuiltVoiceConfig": {"voiceName": voz_gemini}}
                            },
                        },
                    },
                )
                r.raise_for_status()
                b64_pcm = r.json()["candidates"][0]["content"]["parts"][0]["inlineData"]["data"]
                wav_bytes = _pcm16_a_wav(base64.b64decode(b64_pcm), 24000)
                return Response(content=wav_bytes, media_type="audio/wav")
        except Exception:
            pass

    raise HTTPException(status_code=503, detail="Servicio de voz temporalmente no disponible")


@app.post("/test-chat")
async def test_chat(body: TestChatRequest, request: Request) -> dict[str, Any]:
    """Endpoint para conversar con el agente desde la interfaz web o pruebas."""
    idioma = "es" if es_numero_dominicano(body.telefono) else "en"
    usuario = obtener_usuario_autorizado(body.telefono)
    if not usuario:
        raise HTTPException(status_code=403, detail=mensaje_no_autorizado(body.telefono))
    panel.iniciar_medicion()
    contexto = obtener_contexto_spa()
    respuesta = generar_respuesta_ia(usuario, body.mensaje, contexto, body.telefono)
    panel.registrar_conversacion(
        supabase_client, body.telefono, usuario, body.mensaje, respuesta,
        user_agent=request.headers.get("user-agent", ""), canal="web_texto", idioma=idioma,
    )
    return {"usuario": usuario["nombre"], "idioma": idioma, "respuesta": respuesta}


@app.post("/test-audio")
async def test_audio(
    request: Request,
    telefono: str = Form(...),
    audio: UploadFile = File(...),
) -> dict[str, Any]:
    """Recibe una nota de voz desde el chat web y responde usando Gemini + herramientas SpaTime."""
    idioma = "es" if es_numero_dominicano(telefono) else "en"
    usuario = obtener_usuario_autorizado(telefono)
    if not usuario:
        raise HTTPException(status_code=403, detail=mensaje_no_autorizado(telefono))
    if not gemini_client:
        raise HTTPException(status_code=503, detail=mensaje_fallback(telefono))
    audio_bytes = await audio.read()
    mime_type = audio.content_type or "audio/webm"
    panel.iniciar_medicion()
    contexto = obtener_contexto_spa()
    ahora_rd = fecha_hora_rd().strftime("%Y-%m-%d %H:%M (UTC-4, República Dominicana)")
    regla_idioma = _instruccion_idioma(telefono)
    permitir_saludo, historial = obtener_estado_sesion(telefono)
    regla_saludo = _instruccion_saludo(telefono, permitir_saludo)
    bloque_historial = f"\nHistorial reciente de esta conversación activa:\n{historial}\n" if historial else ""
    prompt = (
        f"{regla_idioma}"
        f"{regla_saludo}"
        f"Eres el asistente operativo oficial de Sanctuary Spa (Sanctuary Cap Cana, a Luxury Collection Resort).\n"
        f"Fecha y hora actual en República Dominicana: {ahora_rd}.\n"
        f"Estás conversando con {usuario['nombre']} ({usuario['puesto']}, rol: {usuario['rol']}).\n"
        f"{REGLAS_ESTILO_BASE}"
        f"Responde a la nota de voz usando estos datos reales del spa:\n"
        f"{contexto}\n"
        f"{bloque_historial}\n"
        f"{regla_idioma}"
        f"{regla_saludo}"
    )
    herramientas = construir_herramientas_reservas(usuario["nombre"], telefono)
    ultimo_error = ""
    for intento in range(2):  # un reintento automático ante fallos momentáneos del modelo
        try:
            response = gemini_client.models.generate_content(
                model="gemini-3.5-flash-lite",
                contents=[prompt, types.Part.from_bytes(data=audio_bytes, mime_type=mime_type)],
                config=types.GenerateContentConfig(tools=herramientas),
            )
            texto_bruto = (response.text or "").strip()
            if not texto_bruto:
                raise RuntimeError("Respuesta vacía del modelo")
            texto_final = limpiar_saludo_repetido(texto_bruto, usuario["nombre"], permitir_saludo)
            registrar_turno_sesion(telefono, "[Nota de voz]", texto_final)
            panel.registrar_conversacion(
                supabase_client, telefono, usuario, "[Nota de voz]", texto_final,
                user_agent=request.headers.get("user-agent", ""), canal="web_voz", idioma=idioma,
            )
            return {"usuario": usuario["nombre"], "idioma": idioma, "respuesta": texto_final}
        except Exception as exc:  # noqa: BLE001
            ultimo_error = f"{type(exc).__name__}: {exc}"
            print(f"[agente-voz] Intento {intento + 1}/2 falló: {ultimo_error[:300]}")
            time.sleep(1.2)
    panel.marcar_error(ultimo_error)
    texto_error = mensaje_fallback(telefono)
    panel.registrar_conversacion(
        supabase_client, telefono, usuario, "[Nota de voz]", texto_error,
        user_agent=request.headers.get("user-agent", ""), canal="web_voz", idioma=idioma,
    )
    return {"usuario": usuario["nombre"], "idioma": idioma, "respuesta": texto_error}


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
    """Recibe mensajes de WhatsApp, valida usuario autorizado, adapta el idioma según el país del número y responde."""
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
        await enviar_whatsapp(telefono, mensaje_no_autorizado(telefono))
        return {"status": "unauthorized"}

    panel.iniciar_medicion()
    contexto = obtener_contexto_spa()
    respuesta = generar_respuesta_ia(usuario, texto, contexto, telefono)
    panel.registrar_conversacion(
        supabase_client, telefono, usuario, texto, respuesta, canal="whatsapp",
        idioma="es" if es_numero_dominicano(telefono) else "en",
    )
    await enviar_whatsapp(telefono, respuesta)
    return {"status": "sent"}


# Panel de administración y analítica (/admin y alias /dashboard) protegido con clave
panel.configurar(lambda: supabase_client, APP_VERSION)
app.include_router(panel.router)


@app.get("/dashboard", include_in_schema=False)
@app.get("/dashboard/", include_in_schema=False)
async def dashboard_alias() -> RedirectResponse:
    """Alias amigable /dashboard que dirige al panel de administración y analítica."""
    return RedirectResponse(url="/admin", status_code=302)
