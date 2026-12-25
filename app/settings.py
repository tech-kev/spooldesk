"""Settings aus SQLite mit Cache. Secrets verlassen den Server nie im Klartext."""

from __future__ import annotations

import re
from typing import Callable
from urllib.parse import urlsplit

from . import config
from .db import Database

PLAIN_KEYS = ("spoolman_url", "scale_ip", "scale_server_url", "openrouter_model", "telegram_chat_id", "telegram_enabled",
              "empty_threshold_g", "telegram_reorder_enabled", "telegram_unpack_enabled", "default_min_spools",
              "ha_url", "scale_plug_entity")
SECRET_KEYS = ("openrouter_api_key", "telegram_bot_token", "ha_token")
INTERNAL_KEYS = ("password_hash", "telegram_offset", "leerspule_filament_id", "scale_token_hash", "scale_device_id")
DEFAULT_EMPTY_THRESHOLD_G = 10.0
DEFAULT_MIN_SPOOLS = 1.0


def normalize_url(url: str) -> str:
    url = (url or "").strip().rstrip("/")
    if url and "://" not in url:
        url = "http://" + url
    if url.endswith("/api/v1"):
        url = url[: -len("/api/v1")]
    return url


def normalize_host(value: str) -> str:
    value = (value or "").strip()
    for prefix in ("http://", "https://", "ws://", "wss://"):
        if value.lower().startswith(prefix):
            value = value[len(prefix):]
    return value.split("/")[0].strip()


def normalize_origin(url: str) -> str:
    """Nur Schema, Host und Port, damit auch eine aus dem Browser kopierte Adresse mit Pfad passt."""
    try:
        parts = urlsplit(normalize_url(url))
    except ValueError:
        return ""
    return f"{parts.scheme}://{parts.netloc}" if parts.netloc else ""


def valid_plug_entity(entity: str) -> bool:
    """Nur schaltbare Entitäten; der Wert landet in der URL zu Home Assistant."""
    return re.fullmatch(r"(switch|input_boolean)\.[a-z0-9_]+", entity) is not None


class Settings:
    def __init__(self, db: Database) -> None:
        self.db = db
        self._values: dict[str, str] = {}
        self._listeners: list[Callable[[set[str]], None]] = []

    async def load(self) -> None:
        self._values = await self.db.all_settings()

    def on_change(self, callback: Callable[[set[str]], None]) -> None:
        self._listeners.append(callback)

    def get(self, key: str, default: str = "") -> str:
        return self._values.get(key, default)

    @property
    def spoolman_url(self) -> str:
        return normalize_url(self._values.get("spoolman_url") or config.SPOOLMAN_URL_DEFAULT)

    @property
    def scale_ip(self) -> str:
        return normalize_host(self._values.get("scale_ip", ""))

    @property
    def openrouter_model(self) -> str:
        return self._values.get("openrouter_model") or config.DEFAULT_OPENROUTER_MODEL

    @property
    def telegram_enabled(self) -> bool:
        return self._values.get("telegram_enabled") == "1"

    @property
    def telegram_chat_id(self) -> str:
        return (self._values.get("telegram_chat_id") or "").strip()

    @property
    def empty_threshold_g(self) -> float:
        try:
            return max(0.0, float(self._values.get("empty_threshold_g", DEFAULT_EMPTY_THRESHOLD_G)))
        except ValueError:
            return DEFAULT_EMPTY_THRESHOLD_G

    @property
    def telegram_reorder_enabled(self) -> bool:
        """Nachkauf-Meldungen (Default an; greift nur, wenn Telegram aktiv und konfiguriert ist)."""
        return self._values.get("telegram_reorder_enabled") != "0"

    @property
    def telegram_unpack_enabled(self) -> bool:
        """Auspack-Frage (Default an; greift nur, wenn Telegram aktiv und konfiguriert ist)."""
        return self._values.get("telegram_unpack_enabled") != "0"

    @property
    def default_min_spools(self) -> float:
        """Standard-Mindestbestand in Spulen für Sorten im Stammsortiment ohne eigenen Mindestbestand."""
        try:
            return max(0.0, float(self._values.get("default_min_spools", DEFAULT_MIN_SPOOLS)))
        except ValueError:
            return DEFAULT_MIN_SPOOLS

    @property
    def password_hash(self) -> str:
        return self._values.get("password_hash", "")

    async def update(self, values: dict[str, str | None]) -> set[str]:
        changed = set()
        for key, value in values.items():
            if key == "spoolman_url" and value is not None:
                value = normalize_url(value)
            if key == "scale_ip" and value is not None:
                value = normalize_host(value)
            if key == "ha_url" and value is not None:
                value = normalize_origin(value)
            if isinstance(value, str):
                value = value.strip()
            if value == "":
                value = None
            if self._values.get(key) == value:
                continue
            await self.db.set_setting(key, value)
            if value is None:
                self._values.pop(key, None)
            else:
                self._values[key] = value
            changed.add(key)
        if changed:
            for callback in self._listeners:
                callback(changed)
        return changed

    def public_view(self) -> dict:
        """Settings für den Browser – Secrets nur als gesetzt/nicht gesetzt."""
        return {
            "spoolman_url": self.spoolman_url,
            "spoolman_url_from_env": not self._values.get("spoolman_url") and bool(config.SPOOLMAN_URL_DEFAULT),
            "scale_ip": self.scale_ip,
            "scale_server_url": self.get("scale_server_url"),
            "scale_paired": bool(self.get("scale_token_hash")),
            "openrouter_model": self.openrouter_model,
            "openrouter_model_default": config.DEFAULT_OPENROUTER_MODEL,
            "telegram_chat_id": self.get("telegram_chat_id"),
            "telegram_enabled": self.telegram_enabled,
            "empty_threshold_g": self.empty_threshold_g,
            "telegram_reorder_enabled": self.telegram_reorder_enabled,
            "telegram_unpack_enabled": self.telegram_unpack_enabled,
            "default_min_spools": self.default_min_spools,
            "ha_url": self.get("ha_url"),
            "scale_plug_entity": self.get("scale_plug_entity"),
            "secrets": {key: bool(self._values.get(key)) for key in SECRET_KEYS},
        }
