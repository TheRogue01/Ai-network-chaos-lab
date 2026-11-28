"""AI settings: which AI to use (free local Ollama by default, free online Gemini, or Claude),
model choice, costs.

Settings are read from the environment or from the .env file in the project folder.
An API key (only needed for Claude) is never stored in code.
"""

import os
import socket
from urllib.parse import urlparse

from dotenv import load_dotenv

import config

load_dotenv(config.BASE_DIR / ".env")

DEFAULT_MODEL = "claude-sonnet-5-5"
PRICING_URL = "https://platform.claude.com/docs/en/about-claude/pricing"

# Reported prices in USD per million tokens (input prompts under 100,000 tokens).
# These are ESTIMATES for display. Check PRICING_URL for the official numbers.
KNOWN_MODELS = {
    "claude-haiku-5-5": {"label": "Claude Haiku 5.5 (cheapest)", "input_per_mtok": 0.10, "output_per_mtok": 0.50},
    "claude-sonnet-5-5": {"label": "Claude Sonnet 5.5 (balanced)", "input_per_mtok": 2.00, "output_per_mtok": 10.00},
    "claude-opus-5-5": {"label": "Claude Opus 5.5 (most capable)", "input_per_mtok": 4.00, "output_per_mtok": 20.00},
}


def get_api_key():
    key = os.environ.get("ANTHROPIC_API_KEY", "").strip()
    if not key or key.lower().startswith("your-"):
        return None
    return key


def has_api_key():
    return get_api_key() is not None


def mask_key(key):
    if not key:
        return ""
    return f"{key[:7]}...{key[-4:]}" if len(key) > 14 else "***"


def get_model():
    return os.environ.get("CHAOS_LAB_MODEL", "").strip() or DEFAULT_MODEL


def estimate_cost(model, input_tokens, output_tokens):
    """Estimated cost in USD, or None for a model we have no price for."""
    info = KNOWN_MODELS.get(model)
    if info is None:
        return None
    return (input_tokens * info["input_per_mtok"] + output_tokens * info["output_per_mtok"]) / 1_000_000


# =====================================================================
# Which AI? Free local model (Ollama, the default) or Claude (paid API)
# =====================================================================

PROVIDERS = ("ollama", "gemini", "anthropic")
DEFAULT_PROVIDER = "ollama"
DEFAULT_OLLAMA_URL = "http://localhost:11434"
DEFAULT_OLLAMA_MODEL = "qwen3:8b"
DEFAULT_OLLAMA_CTX = 16384

# Local models that support tool calling (needed by the Doctor). Free: they run on your computer.
OLLAMA_MODELS = {
    "qwen3:8b": "Qwen3 8B (recommended, needs roughly 6 to 8 GB of free memory)",
    "qwen3:4b": "Qwen3 4B (smaller and faster, weaker diagnoses)",
    "llama3.1:8b": "Llama 3.1 8B (alternative, similar size)",
}


# Free online models from Google (Gemini API free tier: no credit card, limited requests per
# minute and per day). They support tool calling through Google's OpenAI-compatible endpoint.
GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/openai"
GEMINI_KEY_PAGE = "https://aistudio.google.com/apikey"
DEFAULT_GEMINI_MODEL = "gemini-3.8-flash"
GEMINI_FALLBACK_MODEL = "gemini-3.5-flash-lite"     # used automatically when the chosen model is overloaded
GEMINI_MODELS = {
    "gemini-3.8-flash": "Gemini 3.8 Flash (recommended)",
    "gemini-3.5-flash-lite": "Gemini 3.5 Flash-Lite (faster, more requests per day, a little weaker)",
}


def get_gemini_key():
    key = (os.environ.get("GEMINI_API_KEY", "") or os.environ.get("GOOGLE_API_KEY", "")).strip()
    if not key or key.lower().startswith("your-"):
        return None
    return key


def has_gemini_key():
    return get_gemini_key() is not None


def get_gemini_model():
    return os.environ.get("CHAOS_LAB_GEMINI_MODEL", "").strip() or DEFAULT_GEMINI_MODEL


def get_provider():
    value = os.environ.get("CHAOS_LAB_PROVIDER", "").strip().lower()
    return value if value in PROVIDERS else DEFAULT_PROVIDER


def get_ollama_url():
    return os.environ.get("CHAOS_LAB_OLLAMA_URL", "").strip().rstrip("/") or DEFAULT_OLLAMA_URL


def get_ollama_model():
    return os.environ.get("CHAOS_LAB_OLLAMA_MODEL", "").strip() or DEFAULT_OLLAMA_MODEL


def get_ollama_think():
    """Whether a local model may 'think' (hidden reasoning) before answering.

    Off by default: thinking can make each answer several times slower on a laptop CPU,
    and the Doctor's instructions already make it reason step by step in the open.
    Set CHAOS_LAB_OLLAMA_THINK=true in .env to turn it back on.
    """
    return os.environ.get("CHAOS_LAB_OLLAMA_THINK", "").strip().lower() in ("1", "true", "yes", "on")


def get_ollama_ctx():
    try:
        return int(os.environ.get("CHAOS_LAB_OLLAMA_CTX", "").strip() or DEFAULT_OLLAMA_CTX)
    except ValueError:
        return DEFAULT_OLLAMA_CTX


def active_model():
    """The model name for the selected provider."""
    provider = get_provider()
    if provider == "ollama":
        return get_ollama_model()
    if provider == "gemini":
        return get_gemini_model()
    return get_model()


def ollama_running(timeout_s=0.25):
    """True if something answers at the Ollama address (a quick connection check, no data sent)."""
    parsed = urlparse(get_ollama_url())
    host = parsed.hostname or "localhost"
    port = parsed.port or (443 if parsed.scheme == "https" else 11434)
    try:
        with socket.create_connection((host, port), timeout=timeout_s):
            return True
    except OSError:
        return False


def ai_ready():
    """Can the Doctor probably run? (Claude or Gemini: a key exists. Ollama: the program is running.)"""
    provider = get_provider()
    if provider == "anthropic":
        return has_api_key()
    if provider == "gemini":
        return has_gemini_key()
    return ollama_running()


def ai_status():
    """(text, kind) for the status bar."""
    if get_provider() == "anthropic":
        return ("AI ready (Claude)", "info") if has_api_key() else ("AI: no API key", "neutral")
    if get_provider() == "gemini":
        return ("AI ready (Gemini, online)", "info") if has_gemini_key() else ("AI: no Gemini key", "warn")
    return (("AI ready (local model)", "info") if ollama_running()
            else ("AI: Ollama is not running", "warn"))
