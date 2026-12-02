"""Logging: rotierende Datei unter LOG_DIR plus stdout."""

import logging
import re
import sys
from logging.handlers import RotatingFileHandler

from . import config

# Telegram-Bot-Token stehen in der Request-URL (https://api.telegram.org/bot<token>/getUpdates) – httpx loggt diese URL
_BOT_TOKEN = re.compile(r"bot\d+:[A-Za-z0-9_-]+")
# Nackter Token (z. B. in SQL-Parametern, die aiosqlite auf DEBUG loggt): <bot-id>:<35 Zeichen>
_BARE_TOKEN = re.compile(r"\b\d{5,}:[A-Za-z0-9_-]{30,}")


def mask_secrets(text: str) -> str:
    return _BARE_TOKEN.sub("<token>", _BOT_TOKEN.sub("bot<token>", text))


class TokenMaskFilter(logging.Filter):
    """Maskiert Bot-Token in Log-Meldungen (Nachricht, Argumente und Exception-Text)."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:  # noqa: BLE001
            return True
        masked = mask_secrets(message)
        if masked != message:
            record.msg, record.args = masked, ()
        if record.exc_info and not record.exc_text:
            record.exc_text = logging.Formatter().formatException(record.exc_info)
        if record.exc_text:
            record.exc_text = mask_secrets(record.exc_text)
        return True


_FILTER = TokenMaskFilter()


def install_token_filter() -> None:
    """Filter an die Logger von httpx/httpcore (dort entstehen die URL-Meldungen) und an alle Root-Handler hängen."""
    for name in ("httpx", "httpcore", "aiosqlite", "app.services.telegram"):
        logger = logging.getLogger(name)
        if _FILTER not in logger.filters:
            logger.addFilter(_FILTER)
    for handler in logging.getLogger().handlers:
        if _FILTER not in handler.filters:
            handler.addFilter(_FILTER)


def setup_logging(level: int = logging.INFO) -> None:
    fmt = logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s")
    root = logging.getLogger()
    root.setLevel(level)
    for handler in list(root.handlers):
        root.removeHandler(handler)

    stream = logging.StreamHandler(sys.stdout)
    stream.setFormatter(fmt)
    root.addHandler(stream)

    try:
        config.LOG_DIR.mkdir(parents=True, exist_ok=True)
        file_handler = RotatingFileHandler(
            config.LOG_DIR / "spooldesk.log", maxBytes=5 * 1024 * 1024, backupCount=5, encoding="utf-8"
        )
        file_handler.setFormatter(fmt)
        root.addHandler(file_handler)
    except OSError as exc:  # z. B. fehlende Schreibrechte – dann nur stdout
        root.warning("Log-Datei nicht beschreibbar (%s), logge nur nach stdout", exc)

    for noisy in ("httpx", "httpcore", "websockets", "uvicorn.access", "aiosqlite"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    install_token_filter()
