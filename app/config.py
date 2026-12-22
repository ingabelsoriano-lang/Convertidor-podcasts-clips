"""Configuración global: rutas, ajustes persistentes (settings.json) y clave de API (.env)."""
from __future__ import annotations

import json
import os
import threading
from pathlib import Path

from dotenv import load_dotenv, set_key

APP_NAME = "ClipViral"  # Cambia aquí el nombre de la app

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
DOWNLOADS = DATA / "downloads"
UPLOADS = DATA / "uploads"
TEMP = DATA / "temp"
LIVE = DATA / "live"
MODELS = DATA / "models"
ASSETS = DATA / "assets"
DB_PATH = DATA / "app.db"
SETTINGS_PATH = DATA / "settings.json"
ENV_PATH = ROOT / ".env"
STATIC = ROOT / "static"

for _d in (DATA, DOWNLOADS, UPLOADS, TEMP, LIVE, MODELS, ASSETS):
    _d.mkdir(parents=True, exist_ok=True)

if not ENV_PATH.exists():
    ENV_PATH.write_text("# Claves privadas. Nunca compartas este archivo.\nANTHROPIC_API_KEY=\nGEMINI_API_KEY=\n", encoding="utf-8")
load_dotenv(ENV_PATH, override=True)

DEFAULT_PROMPT = """Eres editor de clips cortos de podcasts y streams en español. Busca momentos que capturen atención y se entiendan por sí solos; no llames viral a algo solo por ser intenso.

Evalúa cada candidato por: (1) gancho concreto en los primeros 1-3 segundos, (2) idea comprensible sin contexto externo, (3) emoción o sorpresa en las palabras, (4) desarrollo breve que llega a una conclusión, revelación o remate, y (5) potencial de provocar curiosidad, identificación o conversación. Prioriza historias con desenlace, opiniones defendidas con razones, confesiones, desacuerdos claros, humor con remate y consejos específicos.

Reglas:
- Usa únicamente momentos que existan literalmente en la transcripción. No inventes frases, reacciones ni contexto.
- Empieza cerca del gancho y termina justo después de que cierre la idea; evita saludos, preparación larga, silencios y frases cortadas.
- Descarta segmentos que dependan de ver algo fuera del audio o de conocer la conversación anterior, salvo que la propia frase dé el contexto mínimo.
- Puntúa de 0 a 10: 9-10 excepcional y autosuficiente; 7-8 buen gancho y payoff; 5-6 entendible pero común; 0-4 sin gancho, incompleto o dependiente de contexto. No infles las notas: la mayoría de momentos normales deben quedar por debajo de 7.
- El título debe ser fiel al contenido, corto, en MAYÚSCULAS (máximo 8 palabras), sin emojis ni afirmaciones que el clip no demuestre.
- "tema" es una etiqueta concreta de 2-4 palabras; "razon" indica el gancho y el payoff que justifican la nota.
- Devuelve hasta el número solicitado, ordenados por calidad. Si no hay suficientes momentos fuertes, devuelve menos; no rellenes con segmentos mediocres."""

DEFAULTS: dict = {
    "provider": "gemini",
    "model": "gemini-3.5-flash",
    "prompt": DEFAULT_PROMPT,
    "language": "es",
    "whisper_model": "large-v3-turbo",
    "output_dir": str(DATA / "clips"),
    "live_interval_min": 3,
    "min_score": 6.5,
}

PROVIDERS = {
    "claude": {
        "label": "Claude (Anthropic)",
        "env_key": "ANTHROPIC_API_KEY",
        "key_url": "https://console.anthropic.com/settings/keys",
        "models": [
            {"id": "claude-opus-5-5", "label": "Claude Opus 5.5 (el mejor)"},
            {"id": "claude-sonnet-5-5", "label": "Claude Sonnet 5.5 (rápido)"},
            {"id": "claude-haiku-5-5", "label": "Claude Haiku 5.5 (económico)"},
        ],
    },
    "gemini": {
        "label": "Gemini (Google) · plan gratis",
        "env_key": "GEMINI_API_KEY",
        "key_url": "https://aistudio.google.com/apikey",
        "models": [
            {"id": "gemini-3.5-flash", "label": "Gemini 3.5 Flash (recomendado)"},
            {"id": "gemini-3.5-flash-lite", "label": "Gemini 3.5 Flash-Lite (más rápido, más cuota)"},
            {"id": "gemini-3.8-flash", "label": "Gemini 3.8 Flash (el más nuevo, a veces saturado)"},
        ],
    },
    "local": {
        "label": "Sin IA (heurística local, gratis)",
        "env_key": None,
        "models": [{"id": "heuristica", "label": "Heurística por energía y palabras clave"}],
    },
}

_lock = threading.Lock()


def load_settings() -> dict:
    data = dict(DEFAULTS)
    if SETTINGS_PATH.exists():
        try:
            data.update(json.loads(SETTINGS_PATH.read_text(encoding="utf-8")))
        except Exception:
            pass
    return data


def save_settings(changes: dict) -> dict:
    with _lock:
        cur = load_settings()
        for k, v in changes.items():
            if k in DEFAULTS:
                cur[k] = v
        SETTINGS_PATH.write_text(json.dumps(cur, ensure_ascii=False, indent=2), encoding="utf-8")
        return cur


def output_dir() -> Path:
    p = Path(load_settings()["output_dir"]).expanduser()
    default = DATA / "clips"
    if p != default and p.name == "clips" and p.parent.name == "data" and p.parent.parent != ROOT:
        # es la carpeta por defecto de otra copia del proyecto (p. ej. se movió de C: a D:): si allí no quedan
        # clips, se usa la de esta copia; así no se guardan clips en una ubicación vieja sin que lo sepas
        try:
            has_clips = p.exists() and any(p.glob("*.mp4"))
        except OSError:
            has_clips = False
        if not has_clips:
            save_settings({"output_dir": str(default)})
            p = default
    p.mkdir(parents=True, exist_ok=True)
    return p


def get_api_key(provider: str) -> str:
    env_key = PROVIDERS.get(provider, {}).get("env_key")
    if not env_key:
        return ""
    return os.environ.get(env_key, "").strip()


def set_api_key(provider: str, value: str) -> None:
    env_key = PROVIDERS.get(provider, {}).get("env_key")
    if not env_key:
        return
    set_key(str(ENV_PATH), env_key, value.strip(), quote_mode="never")
    os.environ[env_key] = value.strip()
