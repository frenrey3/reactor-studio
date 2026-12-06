"""Centralized configuration, model rack, cost guardrails, and runtime limits."""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from pathlib import Path


PACKAGE_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = PACKAGE_DIR.parent.parent
DATA_DIR = PROJECT_ROOT / "data"
STATE_PATH = DATA_DIR / "project.json"
REFERENCES_DIR = DATA_DIR / "references"
SCHEMAS_DIR = DATA_DIR / "schemas"
OUTPUTS_DIR = PROJECT_ROOT / "outputs"
WEB_DIR = PROJECT_ROOT / "web"

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8766

# ── Reactor ────────────────────────────────────────────────────────────────
REACTOR_API_URL = "https://api.reactor.inc"
REACTOR_TOKENS_URL = f"{REACTOR_API_URL}/tokens"
REACTOR_PRICING_URL = f"{REACTOR_API_URL}/pricing"
REACTOR_CREDITS_PER_DOLLAR = 10_000
# Cupo concurrente documentado por cuenta; las sesiones en connecting/waiting cuentan.
REACTOR_CONCURRENT_SESSION_LIMIT = 5

# ── Meta Model API (dirección creativa) ────────────────────────────────────
META_API_URL = "https://api.meta.ai/v1/chat/completions"
DEFAULT_META_MODEL = "muse-spark-1.3"

# ── Guardarraíles de coste ─────────────────────────────────────────────────
# Reactor factura por segundo de pared desde que la sesión llega a READY,
# incluidos los segundos ociosos, y solo `disconnect()` del creador detiene el
# contador: un corte de red NO lo detiene. Estos topes existen para que un
# fallo del estudio nunca pueda dejar una GPU facturando indefinidamente.
TOKEN_TTL_SECONDS = 900
TOKEN_MAX_SESSIONS = 1
MAX_SESSION_DURATION_SECONDS = 600
SESSION_BUDGET_CEILING_USD = 5.00
IDLE_DISCONNECT_SECONDS = 30
COST_REFRESH_SECONDS = 3_600
CLIP_RETENTION_HOURS = 24

# ── Límites de contenido ───────────────────────────────────────────────────
MAX_PROMPT_CHARS = 5_000
MAX_BIBLE_CHARS = 8_000
MAX_QUESTION_CHARS = 3_000
MAX_TITLE_CHARS = 160
MAX_SCRIPT_CHARS = 150_000
MAX_REFERENCE_BYTES = 6 * 1024 * 1024
MAX_VISION_REFERENCES = 6

DEFAULT_FPS = 24

# ── Rack de motores Reactor ────────────────────────────────────────────────
# Las tarifas son el respaldo local; en cada arranque se refrescan desde
# REACTOR_PRICING_URL y mandan las del endpoint.
STUDIO_MODELS: tuple[dict[str, object], ...] = (
    {
        "id": "reactor/longlive-v2",
        "slug": "longlive-v2",
        "label": "LongLive 2 · Blocking",
        "tier": "PREVIEW",
        "description": (
            "Multi-shot económico para blocking y previsualización. Generación "
            "continua solo desde texto, con cortes blandos (set_shot) y duros (scene_cut)."
        ),
        "vendor": "NVIDIA",
        "resolutions": ("1280x704",),
        "default_resolution": "1280x704",
        # Este modelo no expone set_canvas: la resolución es fija.
        "supports_canvas": False,
        "fps": 24,
        # Geometría real del run, medida con request_schema + generation_started:
        # 48 chunks de 29 frames = 1392 frames = 58 s por cada `start`.
        "chunk_frames": 29,
        "chunk_seconds": 29 / 24,
        "run_chunks": 48,
        "run_frames": 1392,
        "run_seconds": 58.0,
        # La duración de escena es la ventana de stream que dejamos correr antes
        # de cortar; se redondea a chunks enteros (1 chunk ≈ 1.208 s).
        "durations": (6, 8, 10, 15, 20, 30, 45, 58),
        "default_duration": 8,
        "duration_semantics": "stream_window",
        "supports_audio": False,
        "supports_references": False,
        "supports_keyframes": False,
        "supports_continuation": False,
        "supports_queue": False,
        "max_references": 0,
        "max_audio_references": 0,
        "commands": (
            "set_shot",
            "scene_cut",
            "schedule_shot",
            "schedule_scene_cut",
            "set_seed",
            "start",
            "pause",
            "resume",
            "reset",
        ),
        "video_track": "main_video",
        "audio_track": None,
        "credits_per_sec": 17,
        "usd_per_sec": 0.0017,
    },
    {
        "id": "reactor/fast-h3-omni",
        "slug": "fast-h3-omni",
        "label": "FastH3-Omni · Toma final",
        "tier": "FINAL",
        "description": (
            "Clips de 5 a 15 s con audio nativo sincronizado, referencias de "
            "imagen y audio, y keyframes de primer y último frame."
        ),
        "vendor": "MiniMax + Hao AI Lab",
        "resolutions": ("1344x768", "768x768", "768x1344", "1024x768"),
        "default_resolution": "1344x768",
        # set_canvas solo se acepta con ambas colas y la reproducción vacías.
        "supports_canvas": True,
        "aspects": ("16:9", "1:1", "9:16", "4:3"),
        "default_aspect": "16:9",
        "fps": 24,
        # Enum cerrado del parámetro `seconds` de enqueue: son las únicas duraciones
        # cuyo audio mide exactamente lo mismo que el vídeo. El resto se rechaza.
        "durations": (5.875, 8.0, 10.125, 12.25, 14.375),
        "default_duration": 8.0,
        "model_default_clip_seconds": 14.375,
        "duration_semantics": "clip_seconds",
        "supports_audio": True,
        "supports_references": True,
        "supports_keyframes": True,
        "supports_continuation": True,
        "supports_queue": True,
        "max_references": 9,
        "max_audio_references": 3,
        "audio_reference_seconds": (2.0, 15.0),
        "reference_formats": ("image/jpeg", "image/png", "image/webp"),
        "audio_formats": ("wav", "mp3", "aac", "m4a", "ogg", "opus", "flac", "webm"),
        "continuations": ("latent", "frame"),
        "default_continuation": "latent",
        "retained_clips": 8,
        "max_metadata_chars": 2000,
        "commands": (
            "enqueue",
            "play",
            "pop",
            "move",
            "stop",
            "reset",
            "get_queue",
            "get_state",
            "set_autoplay",
            "set_canvas",
            "set_clip_seconds",
            "set_flush_on_clip_end",
            "set_seed",
        ),
        "video_track": "main_video",
        "audio_track": "main_audio",
        "credits_per_sec": 250,
        "usd_per_sec": 0.025,
    },
)

MODEL_IDS: frozenset[str] = frozenset(str(spec["id"]) for spec in STUDIO_MODELS)
MODEL_BY_ID: dict[str, dict[str, object]] = {str(spec["id"]): spec for spec in STUDIO_MODELS}

# El modelo por defecto es Toma final: soporta referencias, audio, keyframes y 9:16/16:9/1:1/4:3.
DEFAULT_MODEL = "reactor/fast-h3-omni"
DEFAULT_RESOLUTION = str(MODEL_BY_ID[DEFAULT_MODEL]["default_resolution"])
DEFAULT_DURATION = float(MODEL_BY_ID[DEFAULT_MODEL]["default_duration"])  # type: ignore[arg-type]

MODEL_DURATIONS: dict[str, tuple[float, ...]] = {
    str(spec["id"]): tuple(float(value) for value in spec["durations"])  # type: ignore[union-attr]
    for spec in STUDIO_MODELS
}

MODEL_RESOLUTIONS: dict[str, frozenset[str]] = {
    str(spec["id"]): frozenset(spec["resolutions"])  # type: ignore[arg-type]
    for spec in STUDIO_MODELS
}

ASPECT_BY_RESOLUTION: dict[str, str] = {
    "1344x768": "16:9",
    "768x768": "1:1",
    "768x1344": "9:16",
    "1024x768": "4:3",
    "1280x704": "16:9",
}

RESOLUTION_BY_ASPECT: dict[str, str] = {
    "16:9": "1344x768",
    "1:1": "768x768",
    "9:16": "768x1344",
    "4:3": "1024x768",
}

RESOLUTION_LABELS: dict[str, str] = {
    "1280x704": "16:9 · 1280×704 (fija)",
    "1344x768": "16:9 · 1344×768",
    "1024x768": "4:3 · 1024×768",
    "768x768": "1:1 · 768×768",
    "768x1344": "9:16 · 768×1344",
}


@dataclass(frozen=True)
class RuntimeSettings:
    """Resolved runtime directories and server parameters (never stores secrets on disk)."""

    project_root: Path = PROJECT_ROOT
    state_path: Path = STATE_PATH
    references_dir: Path = REFERENCES_DIR
    schemas_dir: Path = SCHEMAS_DIR
    outputs_dir: Path = OUTPUTS_DIR
    web_dir: Path = WEB_DIR
    host: str = DEFAULT_HOST
    port: int = DEFAULT_PORT
    idle_disconnect_seconds: int = IDLE_DISCONNECT_SECONDS
    session_budget_ceiling_usd: float = SESSION_BUDGET_CEILING_USD
    max_session_duration_seconds: int = MAX_SESSION_DURATION_SECONDS

    @staticmethod
    def _read_windows_user_env(name: str) -> str | None:
        if sys.platform != "win32":
            return None
        try:
            import winreg

            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as key:
                value, _reg_type = winreg.QueryValueEx(key, name)
                if isinstance(value, str):
                    cleaned = value.strip()
                    return cleaned or None
        except OSError:
            return None
        return None

    @classmethod
    def read_env_var(cls, name: str) -> str | None:
        """Read from process env first; if unset on Windows, fall back to User registry env."""
        if name in os.environ:
            value = os.environ.get(name, "").strip()
            return value or None
        return cls._read_windows_user_env(name)

    @classmethod
    def read_reactor_api_key(cls) -> str | None:
        return cls.read_env_var("REACTOR_API_KEY")

    @classmethod
    def read_meta_api_key(cls) -> str | None:
        return cls.read_env_var("MODEL_API_KEY")

    @classmethod
    def read_meta_model(cls) -> str:
        return cls.read_env_var("META_MODEL") or DEFAULT_META_MODEL
