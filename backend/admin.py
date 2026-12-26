"""Registro analítico de conversaciones y API protegida del panel /admin de Sanctuary Spa."""

import contextvars
import hashlib
import hmac
import random
import re
import time
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

import httpx
from fastapi import APIRouter, Header, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel

TZ_RD = timezone(timedelta(hours=-4))  # República Dominicana no usa horario de verano
DIAS_ES = ["Lun", "Mar", "Mié", "Jue", "Vie", "Sáb", "Dom"]

# ---------------------------------------------------------------------------
# Medición por petición (herramientas usadas, errores y tiempo de respuesta)
# ---------------------------------------------------------------------------
_herramientas: contextvars.ContextVar = contextvars.ContextVar("panel_herramientas", default=None)
_error: contextvars.ContextVar = contextvars.ContextVar("panel_error", default="")
_inicio: contextvars.ContextVar = contextvars.ContextVar("panel_inicio", default=0.0)


def iniciar_medicion() -> None:
    _herramientas.set([])
    _error.set("")
    _inicio.set(time.perf_counter())


def marcar_herramienta(nombre: str) -> None:
    lista = _herramientas.get()
    if lista is not None and nombre not in lista:
        lista.append(nombre)


def marcar_error(texto: str) -> None:
    _error.set((texto or "error")[:160])


ETIQUETA_HERRAMIENTA = {
    "consultar_disponibilidad_spatime": "SpaTime (disponibilidad)",
    "crear_reserva_spa": "SpaTime (reserva)",
    "consultar_reservas_spa": "SQL (reservas)",
    "actualizar_estado_reserva_spa": "SQL (reservas)",
}

PATRON_VACIO = re.compile(
    r"no lo tengo anotado|todav[ií]a no (?:lo )?tengo|a[uú]n no (?:lo )?tengo|no tengo (?:esa|ese|la|el) "
    r"|no cuento con|verificarlo con g[eé]nesis|confirmarlo con g[eé]nesis|confirmar(?:lo)? con g[eé]nesis o helen"
    r"|no encontr[eé] un servicio|i don'?t have (?:that|this)|not in our records|brief pause|breve pausa",
    re.IGNORECASE,
)

REGLAS_CATEGORIA: list[tuple[str, str]] = [
    ("Reservas SpaTime", r"reserv|agend|cita\b|disponibilidad|spatime|confirmaci[oó]n|cancel"),
    ("Precios/Menú", r"precio|cu[aá]nto (?:cuesta|vale)|tarifa|usd|d[oó]lar|men[uú]|duraci[oó]n|cost|price"),
    ("Hidroterapia/Salón", r"hidroterapia|jacuzzi|sauna|vapor|poza|sal[oó]n|manicur|pedicur|novia|bridal|peluquer|u[ñn]as|facial"),
    ("Protocolos/SOP", r"protocolo|sop\b|cabina|babor|checklist|apertura|cierre|shiatsu|procedimiento"),
    ("Inventario/Productos", r"stock|inventario|producto|insumo|almac[eé]n|sku|crema|aceite"),
    ("Perfiles de Equipo", r"perfil|terapeuta|gerente|asistente|qui[eé]n es|equipo|horario del personal|turno"),
    ("Gimnasio/Bienestar", r"gimnasio|fitness|yoga|pilates|sound healing|clase"),
]

TEMAS_CLAVE: list[tuple[str, str]] = [
    ("begin balance", "Begin Balance"),
    ("bikini balance", "Begin Balance"),
    ("truly peaceful", "Truly Peaceful (piedras calientes)"),
    ("piedras calientes", "Truly Peaceful (piedras calientes)"),
    ("signature", "Sanctuary Signature"),
    ("love cabin", "Love Cabin (parejas)"),
    ("pareja", "Love Cabin (parejas)"),
    ("hidroterapia", "Circuito de hidroterapia"),
    ("babor", "Faciales BABOR"),
    ("facial", "Faciales"),
    ("after sun", "SOS After Sun"),
    ("manicur", "Manicura y pedicura"),
    ("pedicur", "Manicura y pedicura"),
    ("novia", "Preparación nupcial"),
    ("gimnasio", "Fitness Center"),
    ("yoga", "Yoga y clases"),
    ("inventario", "Inventario e insumos"),
    ("cancel", "Política de cancelación"),
    ("precio", "Precios del menú"),
    ("griseida", "Perfil: Griseida Reyes"),
    ("yanet", "Perfil: Yanet Hernández"),
    ("leidy", "Perfil: Leidy De Oleo"),
    ("mireya", "Perfil: Mireya Pérez"),
    ("sofía", "Perfil: Sofía Monegro"),
    ("sofia", "Perfil: Sofía Monegro"),
    ("adriana", "Perfil: Adriana Cruz"),
    ("helen", "Perfil: Helen Beltré"),
    ("génesis", "Perfil: Génesis Revilla"),
    ("genesis", "Perfil: Génesis Revilla"),
    ("omar", "Perfil: Omar Alcena"),
    ("horario", "Horarios"),
]


def clasificar_consulta(mensaje: str, respuesta: str) -> tuple[str, str]:
    """Clasifica categoría y tema; prioriza lo que escribió el usuario y usa la respuesta como apoyo."""
    msg = (mensaje or "").lower()
    resp = (respuesta or "").lower()
    es_voz = msg.startswith("[nota de voz")
    for texto in ([resp] if es_voz else [msg, resp]):
        categoria = next((c for c, pat in REGLAS_CATEGORIA if re.search(pat, texto)), None)
        if categoria:
            break
    else:
        categoria = "Otro"
    tema = "Consulta general"
    for texto in ([resp] if es_voz else [msg, resp]):
        hallado = next((t for k, t in TEMAS_CLAVE if k in texto), None)
        if hallado:
            tema = hallado
            break
    return categoria, tema


def detectar_dispositivo(user_agent: str, canal: str = "") -> str:
    if canal == "whatsapp":
        return "WhatsApp"
    ua = (user_agent or "").lower()
    if re.search(r"iphone|ipad|ipod|\bios\b", ua):
        return "iOS"
    if "android" in ua:
        return "Android"
    if re.search(r"windows|macintosh|mac os|linux|x11|cros", ua):
        return "Web/Desktop"
    return "Desconocido"


def registrar_conversacion(
    sb: Any,
    telefono: str,
    usuario: dict[str, Any],
    mensaje: str,
    respuesta: str,
    user_agent: str = "",
    canal: str = "web_texto",
    idioma: str = "es",
) -> None:
    """Guarda la interacción en conversaciones_log. Nunca interrumpe la respuesta al usuario."""
    if sb is None:
        return
    try:
        inicio = _inicio.get()
        ms = int((time.perf_counter() - inicio) * 1000) if inicio else 0
        usadas = _herramientas.get() or []
        error = _error.get()
        categoria, tema = clasificar_consulta(mensaje, respuesta)
        if error:
            herramienta = f"ERROR: {error}"[:80]
        elif usadas:
            herramienta = " + ".join(dict.fromkeys(ETIQUETA_HERRAMIENTA.get(h, h) for h in usadas))[:80]
        else:
            herramienta = "Conocimiento (Supabase)"
        sb.table("conversaciones_log").insert(
            {
                "telefono": re.sub(r"\D", "", telefono or "") or None,
                "usuario_nombre": usuario.get("nombre") or "Desconocido",
                "puesto": usuario.get("puesto") or "Colaborador",
                "rol": usuario.get("rol") or "staff",
                "mensaje_usuario": (mensaje or "[vacío]")[:4000],
                "respuesta_agente": (respuesta or "")[:8000],
                "categoria_consulta": categoria,
                "servicio_o_tema": tema[:140],
                "dispositivo_cliente": detectar_dispositivo(user_agent, canal),
                "canal_entrada": canal[:30],
                "idioma": idioma[:10],
                "herramienta_usada": herramienta,
                "tiempo_respuesta_ms": max(0, ms),
                "satisfaccion_o_fallback": bool(error or PATRON_VACIO.search(respuesta or "")),
            }
        ).execute()
    except Exception as exc:  # noqa: BLE001 - el registro jamás debe romper el chat
        print(f"[panel] No se pudo registrar la conversación: {exc}")


# ---------------------------------------------------------------------------
# Autenticación del panel (clave con hash PBKDF2 guardada en Supabase)
# ---------------------------------------------------------------------------
_ctx: dict[str, Any] = {"get_sb": lambda: None, "version": ""}
_intentos: dict[str, list[float]] = {}


def configurar(get_sb: Callable[[], Any], version: str) -> None:
    _ctx["get_sb"] = get_sb
    _ctx["version"] = version


def _sb() -> Any:
    sb = _ctx["get_sb"]()
    if sb is None:
        raise HTTPException(status_code=503, detail="Base de datos no disponible")
    return sb


def _secreto() -> bytes:
    import os

    base = os.getenv("SUPABASE_KEY", "") or "sin-llave-local"
    return hashlib.sha256(("spa-admin|" + base).encode()).digest()


def _emitir_token(horas: int = 12) -> str:
    exp = str(int(time.time() + horas * 3600))
    firma = hmac.new(_secreto(), exp.encode(), hashlib.sha256).hexdigest()
    return f"{exp}.{firma}"


def _token_valido(token: str) -> bool:
    try:
        exp, firma = token.split(".", 1)
        esperado = hmac.new(_secreto(), exp.encode(), hashlib.sha256).hexdigest()
        return hmac.compare_digest(firma, esperado) and int(exp) > time.time()
    except Exception:  # noqa: BLE001
        return False


def _exigir(authorization: str | None) -> None:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="Inicia sesión en el panel")
    if not _token_valido(authorization[7:].strip()):
        raise HTTPException(status_code=401, detail="Sesión vencida, vuelve a entrar")


def _hash_clave(clave: str, sal_hex: str) -> str:
    return hashlib.pbkdf2_hmac("sha256", clave.encode(), bytes.fromhex(sal_hex), 200000).hex()


def _verificar_clave(clave: str) -> bool:
    fila = _sb().table("admin_acceso").select("sal,hash_clave").eq("id", 1).limit(1).execute().data
    if not fila:
        raise HTTPException(status_code=503, detail="El panel aún no tiene clave configurada")
    return hmac.compare_digest(_hash_clave(clave, fila[0]["sal"]), fila[0]["hash_clave"])


# ---------------------------------------------------------------------------
# Agregación de métricas (sirve igual para datos reales y de ejemplo)
# ---------------------------------------------------------------------------
def _dt(valor: str) -> datetime:
    return datetime.fromisoformat(str(valor).replace("Z", "+00:00"))


def resumir(filas: list[dict[str, Any]], dias: int) -> dict[str, Any]:
    total = len(filas)
    usuarios: set[str] = set()
    temas: Counter = Counter()
    tema_cat: dict[str, str] = {}
    tema_fb: Counter = Counter()
    categorias: Counter = Counter()
    dispositivos: Counter = Counter()
    herramientas: Counter = Counter()
    puestos: Counter = Counter()
    idiomas: Counter = Counter()
    horas = [0] * 24
    mapa = [[0] * 24 for _ in range(7)]
    por_dia: Counter = Counter()
    vacios: dict[tuple[str, str], dict[str, Any]] = {}
    latencias: list[int] = []
    fallbacks = 0

    for f in filas:
        local = _dt(f["created_at"]).astimezone(TZ_RD)
        horas[local.hour] += 1
        mapa[local.weekday()][local.hour] += 1
        por_dia[local.strftime("%Y-%m-%d")] += 1
        usuarios.add(f.get("telefono") or f.get("usuario_nombre") or "?")
        tema = f.get("servicio_o_tema") or "Consulta general"
        cat = f.get("categoria_consulta") or "Otro"
        temas[tema] += 1
        tema_cat.setdefault(tema, cat)
        categorias[cat] += 1
        dispositivos[f.get("dispositivo_cliente") or "Desconocido"] += 1
        herramientas[f.get("herramienta_usada") or "—"] += 1
        puestos[f.get("puesto") or "—"] += 1
        idiomas[(f.get("idioma") or "es").lower()] += 1
        if f.get("tiempo_respuesta_ms"):
            latencias.append(int(f["tiempo_respuesta_ms"]))
        if f.get("satisfaccion_o_fallback"):
            fallbacks += 1
            tema_fb[tema] += 1
            v = vacios.setdefault((cat, tema), {"rep": 0, "ejemplos": [], "ultima": f["created_at"]})
            v["rep"] += 1
            msg = (f.get("mensaje_usuario") or "").strip()
            if msg and msg not in v["ejemplos"] and len(v["ejemplos"]) < 3:
                v["ejemplos"].append(msg[:220])
            if f["created_at"] > v["ultima"]:
                v["ultima"] = f["created_at"]

    hoy = datetime.now(TZ_RD).date()
    serie = []
    for i in range(min(max(dias, 7), 30) - 1, -1, -1):
        d = (hoy - timedelta(days=i)).strftime("%Y-%m-%d")
        serie.append({"fecha": d, "total": por_dia.get(d, 0)})

    lat_orden = sorted(latencias)
    p95 = lat_orden[int(len(lat_orden) * 0.95) - 1] if len(lat_orden) >= 20 else (lat_orden[-1] if lat_orden else 0)
    top = temas.most_common(1)
    return {
        "kpis": {
            "total": total,
            "usuarios_unicos": len(usuarios),
            "tema_top": top[0][0] if top else "Sin datos",
            "tema_top_total": top[0][1] if top else 0,
            "fallbacks": fallbacks,
            "tasa_fallback": round(100 * fallbacks / total, 1) if total else 0.0,
            "latencia_prom_ms": round(sum(latencias) / len(latencias)) if latencias else 0,
            "latencia_p95_ms": p95,
        },
        "top_temas": [
            {"tema": t, "categoria": tema_cat.get(t, "Otro"), "total": n, "fallbacks": tema_fb.get(t, 0)}
            for t, n in temas.most_common(12)
        ],
        "categorias": [{"categoria": c, "total": n} for c, n in categorias.most_common()],
        "dispositivos": [{"dispositivo": d, "total": n} for d, n in dispositivos.most_common()],
        "herramientas": [{"herramienta": h, "total": n} for h, n in herramientas.most_common(8)],
        "puestos": [{"puesto": p, "total": n} for p, n in puestos.most_common(8)],
        "idiomas": [{"idioma": i, "total": n} for i, n in idiomas.most_common()],
        "horas": horas,
        "mapa_calor": {"dias": DIAS_ES, "valores": mapa},
        "serie_diaria": serie,
        "vacios": [
            {"categoria": c, "tema": t, "repeticiones": v["rep"], "ejemplos": v["ejemplos"], "ultima": v["ultima"]}
            for (c, t), v in sorted(vacios.items(), key=lambda kv: kv[1]["rep"], reverse=True)[:15]
        ],
    }


def generar_demo(dias: int = 30) -> list[dict[str, Any]]:
    """Datos de ejemplo de Sanctuary Spa para previsualizar el panel sin información real."""
    rng = random.Random(42)
    equipo = [
        ("Génesis Revilla", "Gerente de Spa", "manager", "Android", "8295550101"),
        ("Helen Beltré", "Asistente de Gerencia", "manager", "iOS", "8495550102"),
        ("Omar Alcena", "Vendedor de Spa", "admin", "Android", "8295550103"),
        ("Roselina del Rosario", "Recepción", "staff", "Android", "8095550104"),
        ("Paula Jiménez", "Recepción", "staff", "iOS", "8295550105"),
        ("Griseida Reyes", "Terapeuta Senior", "staff", "Android", "8295550106"),
        ("Yanet Hernández", "Terapeuta", "staff", "Android", "8295550107"),
        ("Víctor Moisés Félix", "Valet", "staff", "Android", "8295550108"),
        ("Miguel Sanfleur", "Encargado de Gimnasio", "staff", "Web/Desktop", "8095550109"),
        ("Leidy De Oleo", "Terapeuta Senior", "staff", "iOS", "8095550110"),
    ]
    plantillas = [
        ("Precios/Menú", "Begin Balance", ["¿Cuánto cuesta el Begin Balance?", "Precio del masaje de 50 min"], 14, 0.02, "El Begin Balance de 50 minutos cuesta $195 USD con impuestos."),
        ("Precios/Menú", "Truly Peaceful (piedras calientes)", ["¿Qué incluye el masaje de piedras calientes?", "Dame el precio del Truly Peaceful"], 9, 0.02, "El Truly Peaceful dura 80 minutos e incluye piedras calientes."),
        ("Reservas SpaTime", "Begin Balance", ["Reserva un Begin Balance mañana a las 3", "¿Hay espacio hoy para un masaje?"], 12, 0.05, "Reserva confirmada en SpaTime con el número oficial."),
        ("Hidroterapia/Salón", "Circuito de hidroterapia", ["¿Qué incluye la hidroterapia?", "¿Con cuánta anticipación deben llegar?"], 10, 0.03, "Incluye sauna, vapor, jacuzzi y poza fría; llegar 1 hora antes."),
        ("Hidroterapia/Salón", "Preparación nupcial", ["¿Qué paquetes de novia tenemos?", "Precio de maquillaje y peinado de novia"], 6, 0.22, "Contamos con Bridal Hairstyle, Air Brush Make-up y The Big Day."),
        ("Protocolos/SOP", "Protocolo de cabina", ["¿Cuál es el protocolo de apertura de cabina?", "Checklist diario de áreas húmedas"], 9, 0.12, "El checklist incluye temperatura de duchas y estado del jacuzzi."),
        ("Perfiles de Equipo", "Perfil: Griseida Reyes", ["¿Quién es Griseida?", "Cuéntame del perfil de Griseida Reyes"], 6, 0.03, "Griseida es terapeuta senior, estilista y barbera."),
        ("Perfiles de Equipo", "Horarios", ["¿Qué turno tiene Melania esta semana?", "Horario del personal del sábado"], 5, 0.30, "Ese detalle todavía no lo tengo anotado por aquí; lo confirmo con Génesis o Helen."),
        ("Inventario/Productos", "Inventario e insumos", ["¿Cuánto stock hay de aceite de lavanda?", "Productos Babor disponibles"], 7, 0.18, "Tenemos disponible el producto; el stock actual figura en el inventario."),
        ("Gimnasio/Bienestar", "Fitness Center", ["¿A qué hora abre el gimnasio?", "¿Hay clases de yoga hoy?"], 6, 0.05, "El gimnasio abre todos los días de 6:00 a. m. a 11:00 p. m."),
        ("Precios/Menú", "Descuentos Bonvoy", ["¿Hay descuento para socios Bonvoy?", "¿Aplica descuento a residentes de Cap Cana?"], 4, 0.60, "Ese dato todavía no lo tengo anotado; conviene confirmarlo con Génesis."),
        ("Otro", "Transporte y logística", ["¿A qué hora sale el transporte del staff?", "¿Dónde se parquea el personal?"], 3, 0.85, "No cuento con esa información; lo confirmo con gerencia."),
    ]
    pesos = [p[3] for p in plantillas]
    horas_peso = [0, 0, 0, 0, 0, 0, 1, 3, 6, 9, 10, 8, 5, 5, 8, 9, 7, 5, 3, 3, 2, 2, 1, 0]
    ahora = datetime.now(timezone.utc)
    filas: list[dict[str, Any]] = []
    for i in range(650):
        cat, tema, preguntas, _, p_fb, resp = rng.choices(plantillas, weights=pesos, k=1)[0]
        u = rng.choices(equipo, weights=[10, 6, 7, 8, 7, 5, 4, 3, 3, 4], k=1)[0]
        dias_atras = int((rng.random() ** 1.4) * dias)
        hora = rng.choices(range(24), weights=horas_peso, k=1)[0]
        base = (ahora.astimezone(TZ_RD) - timedelta(days=dias_atras)).replace(
            hour=hora, minute=rng.randint(0, 59), second=rng.randint(0, 59), microsecond=0
        )
        if base.astimezone(timezone.utc) > ahora:
            base -= timedelta(days=1)
        fb = rng.random() < p_fb
        herr = "SpaTime (reserva)" if cat == "Reservas SpaTime" else ("Conocimiento (Supabase)" if rng.random() < 0.85 else "SQL (reservas)")
        filas.append(
            {
                "id": 100000 - i,
                "created_at": base.astimezone(timezone.utc).isoformat(),
                "telefono": u[4],
                "usuario_nombre": u[0],
                "puesto": u[1],
                "rol": u[2],
                "mensaje_usuario": rng.choice(preguntas),
                "respuesta_agente": resp,
                "categoria_consulta": cat,
                "servicio_o_tema": tema,
                "dispositivo_cliente": u[3] if rng.random() < 0.9 else "Web/Desktop",
                "canal_entrada": "web_texto" if rng.random() < 0.75 else "web_voz",
                "idioma": "es" if rng.random() < 0.94 else "en",
                "herramienta_usada": herr,
                "tiempo_respuesta_ms": int(rng.gauss(2600, 900)) + (2500 if herr.startswith("SpaTime") else 0),
                "satisfaccion_o_fallback": fb,
            }
        )
    filas.sort(key=lambda r: r["created_at"], reverse=True)
    return filas


# ---------------------------------------------------------------------------
# Rutas
# ---------------------------------------------------------------------------
router = APIRouter(prefix="/admin")

CAMPOS_RESUMEN = (
    "id,created_at,telefono,usuario_nombre,puesto,categoria_consulta,servicio_o_tema,"
    "dispositivo_cliente,idioma,herramienta_usada,tiempo_respuesta_ms,satisfaccion_o_fallback,mensaje_usuario"
)
CAMPOS_LISTA = (
    "id,created_at,usuario_nombre,puesto,mensaje_usuario,respuesta_agente,categoria_consulta,servicio_o_tema,"
    "dispositivo_cliente,canal_entrada,idioma,herramienta_usada,tiempo_respuesta_ms,satisfaccion_o_fallback"
)


def _desde(dias: int) -> datetime:
    return datetime.now(timezone.utc) - timedelta(days=max(1, min(dias, 365)))


def _traer_logs(dias: int, maximo: int = 5000) -> list[dict[str, Any]]:
    sb = _sb()
    filas: list[dict[str, Any]] = []
    inicio = 0
    while len(filas) < maximo:
        datos = (
            sb.table("conversaciones_log")
            .select(CAMPOS_RESUMEN)
            .gte("created_at", _desde(dias).isoformat())
            .order("created_at", desc=True)
            .range(inicio, inicio + 999)
            .execute()
            .data
            or []
        )
        filas.extend(datos)
        if len(datos) < 1000:
            break
        inicio += 1000
    return filas


def _limpiar_filtro(texto: str) -> str:
    return re.sub(r"[%,()*\\]", " ", texto or "").strip()[:60]


@router.get("", include_in_schema=False)
@router.get("/", include_in_schema=False)
async def pagina_admin() -> FileResponse:
    return FileResponse(Path(__file__).parent / "static" / "admin.html", headers={"Cache-Control": "no-store"})


class LoginBody(BaseModel):
    clave: str


@router.post("/api/login")
async def login(body: LoginBody, request: Request) -> dict[str, Any]:
    ip = (request.headers.get("x-forwarded-for", "") or (request.client.host if request.client else "?")).split(",")[0].strip()
    ahora = time.time()
    recientes = [t for t in _intentos.get(ip, []) if ahora - t < 600]
    if len(recientes) >= 5:
        raise HTTPException(status_code=429, detail="Demasiados intentos. Espera 10 minutos.")
    if not _verificar_clave((body.clave or "").strip()):
        recientes.append(ahora)
        _intentos[ip] = recientes
        raise HTTPException(status_code=401, detail="Clave incorrecta")
    _intentos.pop(ip, None)
    return {"token": _emitir_token(), "horas": 12}


class CambioClaveBody(BaseModel):
    actual: str
    nueva: str


@router.post("/api/cambiar_clave")
async def cambiar_clave(body: CambioClaveBody, authorization: str | None = Header(default=None)) -> dict[str, bool]:
    _exigir(authorization)
    if not _verificar_clave(body.actual.strip()):
        raise HTTPException(status_code=401, detail="La clave actual no coincide")
    nueva = body.nueva.strip()
    if len(nueva) < 8:
        raise HTTPException(status_code=400, detail="La nueva clave debe tener al menos 8 caracteres")
    import secrets

    sal = secrets.token_hex(16)
    _sb().table("admin_acceso").update(
        {"sal": sal, "hash_clave": _hash_clave(nueva, sal), "actualizado_en": datetime.now(timezone.utc).isoformat()}
    ).eq("id", 1).execute()
    return {"ok": True}


@router.get("/api/resumen")
async def resumen(dias: int = 30, demo: bool = False, authorization: str | None = Header(default=None)) -> dict[str, Any]:
    _exigir(authorization)
    dias = max(1, min(dias, 90))
    if demo:
        limite = _desde(dias)
        filas = [f for f in generar_demo(90) if _dt(f["created_at"]) >= limite]
    else:
        filas = _traer_logs(dias)
    datos = resumir(filas, dias)
    datos["demo"] = demo
    datos["dias"] = dias
    return datos


@router.get("/api/conversaciones")
async def conversaciones(
    dias: int = 30,
    limite: int = 100,
    categoria: str = "",
    dispositivo: str = "",
    usuario: str = "",
    desde: str = "",
    hasta: str = "",
    solo_vacios: bool = False,
    demo: bool = False,
    authorization: str | None = Header(default=None),
) -> dict[str, Any]:
    _exigir(authorization)
    limite = max(10, min(limite, 300))
    usuario = _limpiar_filtro(usuario)
    ini = fin = None
    try:
        if desde:
            ini = datetime.fromisoformat(desde).replace(tzinfo=TZ_RD).astimezone(timezone.utc)
        if hasta:
            fin = (datetime.fromisoformat(hasta).replace(tzinfo=TZ_RD) + timedelta(days=1)).astimezone(timezone.utc)
    except ValueError:
        raise HTTPException(status_code=400, detail="Fecha inválida (usa AAAA-MM-DD)")

    if demo:
        filas = generar_demo(90)
        res = []
        for f in filas:
            t = _dt(f["created_at"])
            if ini and t < ini or fin and t >= fin:
                continue
            if categoria and f["categoria_consulta"] != categoria:
                continue
            if dispositivo and f["dispositivo_cliente"] != dispositivo:
                continue
            if usuario and usuario.lower() not in (f["usuario_nombre"] + " " + f["puesto"]).lower():
                continue
            if solo_vacios and not f["satisfaccion_o_fallback"]:
                continue
            res.append(f)
        return {"filas": res[:limite], "demo": True}

    q = _sb().table("conversaciones_log").select(CAMPOS_LISTA)
    q = q.gte("created_at", (ini or _desde(dias)).isoformat())
    if fin:
        q = q.lt("created_at", fin.isoformat())
    if categoria:
        q = q.eq("categoria_consulta", categoria)
    if dispositivo:
        q = q.eq("dispositivo_cliente", dispositivo)
    if usuario:
        q = q.or_(f"usuario_nombre.ilike.%{usuario}%,puesto.ilike.%{usuario}%")
    if solo_vacios:
        q = q.eq("satisfaccion_o_fallback", True)
    datos = q.order("created_at", desc=True).limit(limite).execute().data or []
    return {"filas": datos, "demo": False}


def _enmascarar(tel: str) -> str:
    d = re.sub(r"\D", "", tel or "")
    return f"•••• {d[-4:]}" if len(d) >= 4 else "—"


@router.get("/api/en_linea")
async def en_linea(demo: bool = False, authorization: str | None = Header(default=None)) -> dict[str, Any]:
    _exigir(authorization)
    if demo:
        ahora = datetime.now(timezone.utc)
        ejemplo = [("Griseida Reyes", "Terapeuta Senior", "Android", 1), ("Roselina del Rosario", "Recepción", "Android", 2), ("Helen Beltré", "Asistente de Gerencia", "iOS", 4)]
        return {
            "en_linea": [
                {"usuario": u, "puesto": p, "dispositivo": d, "ultima": (ahora - timedelta(minutes=m)).isoformat()}
                for u, p, d, m in ejemplo
            ],
            "activos_hoy": 9,
            "demo": True,
        }
    sb = _sb()
    limite5 = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()
    medianoche = datetime.now(TZ_RD).replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc).isoformat()
    recientes = (
        sb.table("conversaciones_log")
        .select("created_at,usuario_nombre,puesto,dispositivo_cliente,telefono")
        .gte("created_at", limite5)
        .order("created_at", desc=True)
        .limit(200)
        .execute()
        .data
        or []
    )
    vistos: dict[str, dict[str, Any]] = {}
    for r in recientes:
        k = r.get("telefono") or r["usuario_nombre"]
        if k not in vistos:
            vistos[k] = {"usuario": r["usuario_nombre"], "puesto": r["puesto"], "dispositivo": r["dispositivo_cliente"], "ultima": r["created_at"]}
    hoy = (
        sb.table("conversaciones_log").select("telefono,usuario_nombre").gte("created_at", medianoche).limit(2000).execute().data or []
    )
    activos_hoy = len({h.get("telefono") or h["usuario_nombre"] for h in hoy})
    return {"en_linea": list(vistos.values()), "activos_hoy": activos_hoy, "demo": False}


@router.get("/api/reservas")
async def reservas(demo: bool = False, authorization: str | None = Header(default=None)) -> dict[str, Any]:
    _exigir(authorization)
    if demo:
        hoy = datetime.now(TZ_RD).date()
        ej = [
            ("164938005", "Omar Alcena", "50-min Begin Balance", hoy, "3:00 PM", "confirmada", "Omar Alcena"),
            ("164950112", "María Pérez", "80-min Truly Peaceful", hoy + timedelta(days=1), "11:00 AM", "confirmada", "Roselina del Rosario"),
            ("164951876", "John Smith", "50-min Healthy Glow", hoy + timedelta(days=1), "2:30 PM", "confirmada", "Paula Jiménez"),
            ("SPA-20261222-7254", "Cliente de prueba", "Begin Balance", hoy - timedelta(days=1), "4:00 PM", "pendiente_portal", "Agente"),
        ]
        filas = [
            {"codigo_reserva": c, "cliente": n, "servicio": s, "fecha_cita": str(f), "hora_cita": h, "estado": e, "creado_por": cp, "en_spatime": c.isdigit()}
            for c, n, s, f, h, e, cp in ej
        ]
        return {"filas": filas, "confirmadas_spatime": 3, "solo_internas": 1, "demo": True}
    datos = (
        _sb()
        .table("reservas_spa")
        .select("codigo_reserva,nombre_cliente,apellido_cliente,servicio,fecha_cita,hora_cita,estado,creado_por,creado_en,canal_origen")
        .order("creado_en", desc=True)
        .limit(60)
        .execute()
        .data
        or []
    )
    filas = []
    for r in datos:
        filas.append(
            {
                "codigo_reserva": r["codigo_reserva"],
                "cliente": f"{r['nombre_cliente']} {r.get('apellido_cliente') or ''}".strip(),
                "servicio": r["servicio"],
                "fecha_cita": r["fecha_cita"],
                "hora_cita": r["hora_cita"],
                "estado": r["estado"],
                "creado_por": r.get("creado_por"),
                "en_spatime": str(r["codigo_reserva"]).isdigit(),
            }
        )
    return {
        "filas": filas,
        "confirmadas_spatime": sum(1 for f in filas if f["en_spatime"]),
        "solo_internas": sum(1 for f in filas if not f["en_spatime"]),
        "demo": False,
    }


class AccesoToggle(BaseModel):
    id: int
    activo: bool


class AccesoNuevo(BaseModel):
    nombre: str
    telefono: str
    puesto: str = "Equipo Sanctuary Spa"
    rol: str = "staff"


@router.get("/api/accesos")
async def accesos(authorization: str | None = Header(default=None)) -> dict[str, Any]:
    _exigir(authorization)
    datos = _sb().table("usuarios_autorizados").select("id,nombre,telefono,puesto,rol,activo").order("id").execute().data or []
    return {
        "filas": [
            {"id": u["id"], "nombre": u["nombre"], "telefono": _enmascarar(u.get("telefono")), "puesto": u["puesto"], "rol": u["rol"], "activo": u["activo"]}
            for u in datos
        ]
    }


@router.post("/api/accesos/toggle")
async def accesos_toggle(body: AccesoToggle, authorization: str | None = Header(default=None)) -> dict[str, bool]:
    _exigir(authorization)
    _sb().table("usuarios_autorizados").update({"activo": body.activo}).eq("id", body.id).execute()
    return {"ok": True}


@router.post("/api/accesos/nuevo")
async def accesos_nuevo(body: AccesoNuevo, authorization: str | None = Header(default=None)) -> dict[str, bool]:
    _exigir(authorization)
    digitos = re.sub(r"\D", "", body.telefono or "")
    if len(digitos) == 11 and digitos.startswith("1"):
        digitos = digitos[1:]
    if len(digitos) != 10:
        raise HTTPException(status_code=400, detail="El teléfono debe tener 10 dígitos (ej. 8295550000)")
    if not body.nombre.strip():
        raise HTTPException(status_code=400, detail="Falta el nombre")
    rol = body.rol if body.rol in {"staff", "manager", "admin"} else "staff"
    _sb().table("usuarios_autorizados").upsert(
        {"nombre": body.nombre.strip()[:120], "telefono": digitos, "puesto": body.puesto.strip()[:120] or "Equipo Sanctuary Spa", "rol": rol, "activo": True},
        on_conflict="telefono",
    ).execute()
    return {"ok": True}


@router.get("/api/salud")
async def salud(authorization: str | None = Header(default=None)) -> dict[str, Any]:
    _exigir(authorization)
    sb = _sb()
    t0 = time.perf_counter()
    try:
        sb.table("usuarios_autorizados").select("id").limit(1).execute()
        supabase_ok, supabase_ms = True, int((time.perf_counter() - t0) * 1000)
    except Exception:  # noqa: BLE001
        supabase_ok, supabase_ms = False, 0
    t1 = time.perf_counter()
    try:
        r = httpx.post(
            "https://naapi.spatime.com/api/Locations/createToken",
            headers={"accountName": "ys77710", "Accept": "application/json", "Origin": "https://na.spatime.com"},
            json={"locationId": "5292467"},
            timeout=7.0,
            verify=False,
        )
        spatime_ok, spatime_ms = r.status_code == 200 and "locationToken" in r.text, int((time.perf_counter() - t1) * 1000)
    except Exception:  # noqa: BLE001
        spatime_ok, spatime_ms = False, 0
    hace24 = (datetime.now(timezone.utc) - timedelta(hours=24)).isoformat()
    ultimos = (
        sb.table("conversaciones_log")
        .select("created_at,tiempo_respuesta_ms,herramienta_usada,satisfaccion_o_fallback")
        .gte("created_at", hace24)
        .order("created_at", desc=True)
        .limit(1000)
        .execute()
        .data
        or []
    )
    errores = [u for u in ultimos if str(u.get("herramienta_usada", "")).startswith("ERROR")]
    lat = [u["tiempo_respuesta_ms"] for u in ultimos if u.get("tiempo_respuesta_ms")]
    return {
        "version": _ctx["version"],
        "supabase": {"ok": supabase_ok, "ms": supabase_ms},
        "spatime": {"ok": spatime_ok, "ms": spatime_ms},
        "mensajes_24h": len(ultimos),
        "errores_24h": len(errores),
        "ultimo_error": errores[0]["created_at"] if errores else None,
        "latencia_prom_24h_ms": round(sum(lat) / len(lat)) if lat else 0,
        "hora_servidor_rd": datetime.now(TZ_RD).strftime("%Y-%m-%d %H:%M:%S"),
    }
