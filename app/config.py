"""Pfade und Laufzeit-Konstanten (keine IPs oder Secrets im Code)."""

import os
from pathlib import Path

DATA_DIR = Path(os.environ.get("DATA_DIR", "/app/data"))
LOG_DIR = Path(os.environ.get("LOG_DIR", "/app/logs"))
DB_PATH = DATA_DIR / "spooldesk.db"

# Startwert, falls in den Settings noch keine Spoolman-URL gespeichert ist
SPOOLMAN_URL_DEFAULT = os.environ.get("SPOOLMAN_URL", "").strip()

DEFAULT_OPENROUTER_MODEL = "google/gemini-2.5-flash"
# Nur für Tests überschreibbar (z. B. lokaler Fake-Server)
OPENROUTER_URL = os.environ.get("OPENROUTER_URL", "https://openrouter.ai/api/v1/chat/completions")

SESSION_COOKIE = "spooldesk_session"
SESSION_MAX_AGE = 400 * 24 * 3600  # Browser deckeln Cookies auf 400 Tage

BASE_DIR = Path(__file__).resolve().parent
TEMPLATES_DIR = BASE_DIR / "templates"
STATIC_DIR = BASE_DIR / "static"
