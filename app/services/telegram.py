"""Telegram-Bot: fragt nach, ob eine fast leere Spule nach dem Wiegen archiviert werden soll (Leer-Frage), ob eine
als verpackt markierte, gewogene Spule ausgepackt ist (Auspack-Frage), und verschickt Nachkauf-Meldungen
(Logik in services/reorder.py).

- Long Polling über getUpdates (nur callback_query), kein Webhook, kein offener Port. Offset in den Settings.
- Läuft wie Waage und Spoolman mit Backoff (5 s → max. 60 s, ohne Log-Spam); Neustart bei Änderung von
  Token, Chat-ID oder Aktiv-Schalter, ohne Token oder bei "aus" gestoppt.
- HTTP 409 bei getUpdates = Webhook aktiv oder ein anderer Poller mit demselben Token → klare Statusmeldung.
- Auslöser ist ausschließlich eine Waagen-Messung (Hook im SpoolmanWatcher). callback_data enthält nur ein
  zufälliges Token + Aktionskürzel; die Zuordnung steht in der Tabelle telegram_prompt (Spalte ``kind``:
  empty = Leer-Frage, unpack = Auspack-Frage) bzw. für Nachkauf-Meldungen in der Tabelle reorder.
- Der Bot-Token steht in der Request-URL. Er wird nie geloggt (TokenMaskFilter, Fehlermeldungen ohne URL)
  und nie an den Browser gegeben.
"""

from __future__ import annotations

import asyncio
import logging
import secrets
import time
from typing import Any, Callable

import httpx

from .. import logic, stock
from ..db import Database
from ..events import EventBus
from ..logging_setup import install_token_filter, mask_secrets
from ..settings import Settings
from ..spoolman import SpoolmanClient, SpoolmanError
from .backoff import Backoff

log = logging.getLogger(__name__)

API_BASE = "https://api.telegram.org"
POLL_TIMEOUT_S = 50
PROMPT_TTL_S = 7 * 24 * 3600
SETTING_OFFSET = "telegram_offset"
RESTART_KEYS = {"telegram_bot_token", "telegram_chat_id", "telegram_enabled"}

ACTION_KEEP = "keep_reel"
ACTION_GONE = "gone"
ACTION_NOT_EMPTY = "not_empty"
ACTION_CODES = {"k": ACTION_KEEP, "w": ACTION_GONE, "n": ACTION_NOT_EMPTY}
ACTION_LABELS = {ACTION_KEEP: "Leer – Leerspule behalten", ACTION_GONE: "Leer – Spule weg",
                 ACTION_NOT_EMPTY: "Noch nicht leer"}

KIND_EMPTY = "empty"
KIND_UNPACK = "unpack"
UNPACK_YES = "unpacked"
UNPACK_NO = "not_unpacked"
UNPACK_CODES = {"y": UNPACK_YES, "n": UNPACK_NO}
UNPACK_LABELS = {UNPACK_YES: "Ja, ausgepackt", UNPACK_NO: "Nein"}


class TelegramError(Exception):
    def __init__(self, status: int | None, description: str) -> None:
        super().__init__(description)
        self.status = status
        self.description = description


def fmt_g(value: float | None) -> str:
    return "?" if value is None else f"{value:.0f}"


def prompt_text(spool: dict, threshold: float) -> str:
    number = logic.parse_number(spool.get("location"))
    head = f"Spule #{number}" if number is not None else f"Spule ohne Nummer (ID {spool.get('id')})"
    return (f"{head} · {logic.label_of(spool)} · noch {fmt_g(spool.get('remaining_weight'))} g "
            f"(Schwelle {threshold:g} g). Komplett leer?")


def spool_head(spool: dict) -> str:
    number = logic.parse_number(spool.get("location"))
    return f"Spule #{number}" if number is not None else f"Spule ohne Nummer (ID {spool.get('id')})"


def unpack_text(spool: dict, before: dict | None) -> str:
    """Text der Auspack-Frage, z. B. "Spule #49 · … ist als verpackt markiert, gewogen: 985 g (vorher 1.000 g)." """
    remaining = spool.get("remaining_weight")
    previous = (before or {}).get("remaining_weight")
    was = f" (vorher {stock.fmt_g(previous)})" if isinstance(previous, (int, float)) else ""
    return (f"{spool_head(spool)} · {logic.label_of(spool)} ist als verpackt markiert, gewogen: "
            f"{stock.fmt_g(remaining if isinstance(remaining, (int, float)) else None)}{was}. Ausgepackt?")


def describe_error(exc: TelegramError) -> str:
    if exc.status == 409:
        return "Anderer Poller oder Webhook aktiv (HTTP 409) – SpoolDesk bekommt keine Antworten"
    if exc.status in (401, 404):
        return f"Bot-Token ungültig (HTTP {exc.status})"
    return mask_secrets(exc.description)


class TelegramService:
    def __init__(self, settings: Settings, db: Database, bus: EventBus, spoolman: SpoolmanClient,
                 inventory=None, *, transport: httpx.AsyncBaseTransport | None = None,
                 backoff: Backoff | None = None, poll_timeout: int = POLL_TIMEOUT_S,
                 clock: Callable[[], float] = time.time) -> None:
        install_token_filter()
        self.settings = settings
        self.db = db
        self.bus = bus
        self.spoolman = spoolman
        self.inventory = inventory
        self._transport = transport
        self.backoff = backoff or Backoff()
        self.poll_timeout = poll_timeout
        self._clock = clock
        self.state = "off"          # off | connecting | online | error
        self.error = ""
        self.bot = ""
        self._client: httpx.AsyncClient | None = None
        self._task: asyncio.Task | None = None
        self._started = False
        self._lock = asyncio.Lock()
        self._background: set[asyncio.Task] = set()
        self.reorder = None  # ReorderService: beantwortet Tipps auf Nachkauf-Meldungen

    # --- Konfiguration & Status --------------------------------------------------------
    @property
    def token(self) -> str:
        return self.settings.get("telegram_bot_token")

    @property
    def chat_id(self) -> str:
        return self.settings.telegram_chat_id

    @property
    def threshold(self) -> float:
        return self.settings.empty_threshold_g

    @property
    def active(self) -> bool:
        """Fragen werden nur gestellt, wenn Telegram aktiv und vollständig konfiguriert ist."""
        return self.settings.telegram_enabled and bool(self.token) and bool(self.chat_id)

    @property
    def unpack_active(self) -> bool:
        return self.active and self.settings.telegram_unpack_enabled

    @property
    def reorder_active(self) -> bool:
        return self.active and self.settings.telegram_reorder_enabled

    def status(self) -> dict:
        return {"enabled": self.settings.telegram_enabled, "has_token": bool(self.token),
                "has_chat_id": bool(self.chat_id), "state": self.state, "error": self.error, "bot": self.bot,
                "retry_in": self.backoff.next_delay_hint if self.state == "error" else None}

    def _set_state(self, state: str, error: str = "") -> None:
        if (state, error) != (self.state, self.error):
            self.state, self.error = state, error
            self.bus.publish("telegram_status", self.status())

    # --- Lebenszyklus --------------------------------------------------------------------
    def _http(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=httpx.Timeout(20.0, connect=10.0), transport=self._transport)
        return self._client

    async def start(self) -> None:
        self._started = True
        self._task = asyncio.create_task(self.run(), name="telegram")

    async def stop(self) -> None:
        self._started = False
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):
                pass
            self._task = None
        for task in list(self._background):
            task.cancel()
        if self._client:
            await self._client.aclose()
            self._client = None

    def on_settings_change(self, keys: set[str]) -> None:
        if keys & RESTART_KEYS:
            self.restart(reset_offset="telegram_bot_token" in keys)

    def restart(self, *, reset_offset: bool = False) -> None:
        if self._task and not self._task.done():
            self._task.cancel()
        self.backoff.reset()
        self.bot = ""
        if not self._started:
            return
        self._task = asyncio.create_task(self.run(reset_offset=reset_offset), name="telegram")

    async def run(self, *, reset_offset: bool = False) -> None:
        if reset_offset:
            await self.settings.update({SETTING_OFFSET: None})
        if not self.settings.telegram_enabled:
            self._set_state("off")
            return
        if not self.token:
            self._set_state("off", "Kein Bot-Token gespeichert")
            return
        self._set_state("connecting")
        while True:
            try:
                if not self.bot:
                    me = await self.call("getMe")
                    self.bot = (me or {}).get("username") or ""
                updates = await self._get_updates()
                if self.state != "online":
                    log.info("Telegram verbunden (@%s, Long Polling)", self.bot or "?")
                    self.backoff.reset()
                    self._set_state("online")
                for update in updates or []:
                    await self.handle_update(update)
                    await self.settings.update({SETTING_OFFSET: str(int(update["update_id"]) + 1)})
            except asyncio.CancelledError:
                raise
            except TelegramError as exc:
                await self._on_error(describe_error(exc))
            except Exception as exc:  # noqa: BLE001
                await self._on_error(mask_secrets(f"{exc.__class__.__name__}: {exc}"))

    async def _on_error(self, message: str) -> None:
        if self.backoff.failures == 0:
            log.warning("Telegram: %s (versuche es weiter im Hintergrund)", message)
        else:
            log.debug("Telegram weiterhin gestört: %s", message)
        delay = self.backoff.next()
        self.state, self.error = "error", message
        self.bus.publish("telegram_status", self.status())
        await asyncio.sleep(delay)

    async def _get_updates(self) -> list[dict]:
        payload: dict[str, Any] = {"timeout": self.poll_timeout, "allowed_updates": ["callback_query"]}
        offset = self.settings.get(SETTING_OFFSET)
        if offset.isdigit():
            payload["offset"] = int(offset)
        return await self.call("getUpdates", payload, timeout=self.poll_timeout + 15)

    # --- Bot-API -------------------------------------------------------------------------
    async def call(self, method: str, payload: dict | None = None, *, timeout: float | None = None) -> Any:
        token = self.token
        if not token:
            raise TelegramError(None, "Kein Bot-Token gespeichert")
        kwargs: dict[str, Any] = {"json": payload or {}}
        if timeout is not None:
            kwargs["timeout"] = httpx.Timeout(timeout, connect=10.0)
        try:
            response = await self._http().post(f"{API_BASE}/bot{token}/{method}", **kwargs)
        except httpx.HTTPError as exc:
            # Nur der Klassenname – die Exception-Meldung kann die URL (mit Token) enthalten
            raise TelegramError(None, f"Telegram nicht erreichbar ({exc.__class__.__name__})") from None
        try:
            data = response.json()
        except ValueError:
            data = {}
        if response.status_code >= 400 or not data.get("ok"):
            raise TelegramError(response.status_code, mask_secrets(str(data.get("description")
                                                                       or f"HTTP {response.status_code}")))
        return data.get("result")

    def _spawn(self, coro) -> None:
        task = asyncio.create_task(coro)
        self._background.add(task)
        task.add_done_callback(self._background.discard)

    async def send_message(self, text: str, reply_markup: dict | None = None) -> dict:
        payload: dict[str, Any] = {"chat_id": self.chat_id, "text": text}
        if reply_markup:
            payload["reply_markup"] = reply_markup
        return await self.call("sendMessage", payload)

    async def edit_message(self, chat_id: str, message_id: int | None, text: str) -> None:
        """Ohne reply_markup entfernt Telegram die Buttons."""
        if message_id is None:
            return
        try:
            await self.call("editMessageText", {"chat_id": chat_id, "message_id": message_id, "text": text})
        except TelegramError as exc:
            log.info("Telegram: Nachricht %s nicht bearbeitbar: %s", message_id, describe_error(exc))

    async def answer_callback(self, callback_id: str, text: str = "") -> None:
        payload = {"callback_query_id": callback_id}
        if text:
            payload["text"] = text[:200]
        try:
            await self.call("answerCallbackQuery", payload)
        except TelegramError as exc:
            log.info("Telegram: answerCallbackQuery fehlgeschlagen: %s", describe_error(exc))

    async def send_test(self) -> dict:
        if not self.token:
            return {"ok": False, "error": "Kein Bot-Token gespeichert"}
        if not self.chat_id:
            return {"ok": False, "error": "Keine Chat-ID gespeichert"}
        try:
            me = await self.call("getMe")
            self.bot = (me or {}).get("username") or self.bot
            await self.send_message(f"✅ SpoolDesk ist verbunden (@{self.bot}). Hier kommen Fragen, wenn eine Spule "
                                    f"beim Wiegen unter {self.threshold:g} g liegt.")
        except TelegramError as exc:
            return {"ok": False, "error": describe_error(exc)}
        return {"ok": True, "bot": self.bot}

    # --- Waagen-Messung → Frage ------------------------------------------------------------
    async def on_measurement(self, spool_id: int, before: dict | None, after: dict | None) -> None:
        """Hook aus dem SpoolmanWatcher (genau einmal je Waagen-Messung). Telegram-Aufrufe laufen im Hintergrund,
        damit der Watcher nicht blockiert."""
        if not self.active or after is None:
            return
        self._spawn(self._measured(int(spool_id), after))

    async def drain(self) -> None:
        """Wartet auf laufende Hintergrund-Aufgaben (für Tests)."""
        while self._background:
            await asyncio.gather(*list(self._background), return_exceptions=True)

    async def _measured(self, spool_id: int, spool: dict) -> None:
        async with self._lock:
            # Neue Messung → alte Frage zu dieser Spule ist ungültig
            await self._replace_open(spool_id, KIND_EMPTY, spool)
            remaining = spool.get("remaining_weight")
            if spool.get("archived") or not isinstance(remaining, (int, float)) or remaining >= self.threshold:
                return
            if logic.is_packed(spool):
                # Verpackt + gewogen → erst die Auspack-Frage; die Leer-Frage kommt nach "Ja, ausgepackt"
                log.info("Telegram: Spule %s unter Schwelle, aber als verpackt markiert – keine Leer-Frage", spool_id)
                return
            if self.inventory is not None and self.inventory.active:
                log.info("Telegram: Spule %s unter Schwelle, aber Inventur aktiv – keine Frage", spool_id)
                return
            await self._send_prompt(spool_id, spool, float(remaining))

    async def _replace_open(self, spool_id: int, kind: str, spool: dict) -> None:
        """Neue Messung → offene Frage dieser Art zu dieser Spule ist ungültig (Nachricht bearbeiten, Buttons weg)."""
        for row in await self.db.fetchall("SELECT * FROM telegram_prompt WHERE spool_id = ? AND status = 'open' "
                                          "AND kind = ?", (spool_id, kind)):
            await self._close(row, "replaced", None)
            await self.edit_message(row["chat_id"], row["message_id"],
                                    f"{row['text']}\n\n↻ Ersetzt durch neue Messung "
                                    f"({fmt_g(spool.get('remaining_weight'))} g).")

    # --- Waagen-Messung an verpackter Spule → Auspack-Frage ------------------------------------
    async def on_scale_touch(self, spool_id: int, before: dict | None, after: dict | None) -> None:
        """Hook aus dem SpoolmanWatcher: Waagen-Messung (Gewicht ODER last_used geändert, auch nachträglich
        zugeordnet). Die Richtung ist egal – verpackte Spulen werden nie im Karton gewogen."""
        if after is None:
            return
        self._spawn(self._touched(int(spool_id), before, after))

    async def _touched(self, spool_id: int, before: dict | None, spool: dict) -> None:
        async with self._lock:
            await self._replace_open(spool_id, KIND_UNPACK, spool)
            if spool.get("archived") or not logic.is_packed(spool) or not self.unpack_active:
                return
            if self.inventory is not None and self.inventory.active:
                # In der Inventur werden verpackte Spulen im Karton gewogen – kein Hinweis aufs Auspacken
                log.info("Telegram: verpackte Spule %s gewogen, aber Inventur aktiv – keine Auspack-Frage", spool_id)
                return
            token = secrets.token_urlsafe(16)
            text = unpack_text(spool, before)
            buttons = [[{"text": UNPACK_LABELS[UNPACK_YES], "callback_data": f"{token}:y"},
                        {"text": UNPACK_LABELS[UNPACK_NO], "callback_data": f"{token}:n"}]]
            try:
                message = await self.send_message(text, {"inline_keyboard": buttons})
            except TelegramError as exc:
                log.warning("Telegram: Auspack-Frage zu Spule %s nicht gesendet: %s", spool_id, describe_error(exc))
                return
            now = self._clock()
            remaining = spool.get("remaining_weight")
            previous = (before or {}).get("remaining_weight")
            await self.db.execute(
                "INSERT INTO telegram_prompt(token, spool_id, chat_id, message_id, weight, weight_before, text, created, "
                "status, updated, kind) VALUES(?, ?, ?, ?, ?, ?, ?, ?, 'open', ?, ?)",
                (token, spool_id, self.chat_id, (message or {}).get("message_id"),
                 remaining if isinstance(remaining, (int, float)) else None,
                 previous if isinstance(previous, (int, float)) else None, text, now, now, KIND_UNPACK))
            await self._history(spool, "prompt_sent", f"Auspack-Frage gestellt (gewogen {stock.fmt_g(remaining)})",
                                kind="unpack")

    async def on_spool_event(self, etype: str, spool_id: int, before: dict | None, after: dict | None,
                             source: str) -> None:
        """Hook aus dem SpoolmanWatcher: Spule anderweitig ausgepackt (z. B. in der UI), archiviert oder gelöscht →
        offene Auspack-Frage schließen."""
        if before is None or not logic.is_packed(before):
            return
        if after is None:
            reason = "Spule gelöscht – Frage erledigt."
        elif after.get("archived"):
            reason = "Spule archiviert – Frage erledigt."
        elif not logic.is_packed(after):
            reason = "✓ Inzwischen ausgepackt – Frage erledigt."
        else:
            return
        self._spawn(self._close_unpack(int(spool_id), reason))

    async def _close_unpack(self, spool_id: int, reason: str) -> None:
        async with self._lock:
            for row in await self.db.fetchall("SELECT * FROM telegram_prompt WHERE spool_id = ? AND status = 'open' "
                                              "AND kind = ?", (spool_id, KIND_UNPACK)):
                await self._close(row, "done", "closed")
                await self.edit_message(row["chat_id"], row["message_id"], f"{row['text']}\n\n{reason}")

    async def _send_prompt(self, spool_id: int, spool: dict, remaining: float) -> None:
        token = secrets.token_urlsafe(16)
        text = prompt_text(spool, self.threshold)
        buttons = []
        if logic.parse_number(spool.get("location")) is not None:  # Leerspule geht nur mit Nummer
            buttons.append([{"text": ACTION_LABELS[ACTION_KEEP], "callback_data": f"{token}:k"}])
        buttons.append([{"text": ACTION_LABELS[ACTION_GONE], "callback_data": f"{token}:w"}])
        buttons.append([{"text": ACTION_LABELS[ACTION_NOT_EMPTY], "callback_data": f"{token}:n"}])
        try:
            message = await self.send_message(text, {"inline_keyboard": buttons})
        except TelegramError as exc:
            log.warning("Telegram: Frage zu Spule %s nicht gesendet: %s", spool_id, describe_error(exc))
            return
        now = self._clock()
        await self.db.execute(
            "INSERT INTO telegram_prompt(token, spool_id, chat_id, message_id, weight, text, created, status, updated, "
            "kind) VALUES(?, ?, ?, ?, ?, ?, ?, 'open', ?, ?)",
            (token, spool_id, self.chat_id, (message or {}).get("message_id"), remaining, text, now, now, KIND_EMPTY))
        await self._history(spool, "prompt_sent", f"Telegram: Frage „Komplett leer?“ gesendet ({fmt_g(remaining)} g)")

    async def _close(self, row: dict, status: str, result: str | None) -> None:
        await self.db.execute("UPDATE telegram_prompt SET status = ?, result = ?, updated = ? WHERE token = ?",
                              (status, result, self._clock(), row["token"]))

    async def _history(self, spool: dict, action: str, message: str, *, kind: str = "telegram") -> None:
        entry = await self.db.add_history(kind=kind, action=action, source=logic.SOURCE_TELEGRAM,
                                          spool_id=spool.get("id"), number=spool.get("location") or None,
                                          label=logic.label_of(spool), message=message)
        self.bus.publish("history", entry)

    # --- Antworten ---------------------------------------------------------------------------
    async def handle_update(self, update: dict) -> None:
        callback = update.get("callback_query")
        if not isinstance(callback, dict):
            return
        try:
            await self.handle_callback(callback)
        except Exception:  # noqa: BLE001
            log.exception("Telegram: Antwort konnte nicht verarbeitet werden")
            await self.answer_callback(callback.get("id", ""), "Fehler – bitte in SpoolDesk prüfen")

    async def handle_callback(self, callback: dict) -> None:
        callback_id = callback.get("id", "")
        message = callback.get("message") or {}
        chat_id = str((message.get("chat") or {}).get("id", ""))
        if not self.chat_id or chat_id != self.chat_id:
            log.warning("Telegram: Antwort aus fremdem Chat %s ignoriert", chat_id or "?")
            await self.answer_callback(callback_id)
            return
        token, _, code = str(callback.get("data") or "").rpartition(":")
        row = None
        if token:
            row = await self.db.fetchone("SELECT * FROM telegram_prompt WHERE token = ?", (token,))
        if row is None:
            if token and self.reorder is not None and await self.reorder.handle_callback(callback_id, token, code):
                return
            await self.answer_callback(callback_id, "Unbekannte Frage")
            return
        kind = row.get("kind") or KIND_EMPTY
        action = (UNPACK_CODES if kind == KIND_UNPACK else ACTION_CODES).get(code)
        if action is None:
            await self.answer_callback(callback_id, "Unbekannte Frage")
            return
        if row["status"] != "open":
            await self.answer_callback(callback_id, "Diese Frage ist schon erledigt")
            return
        if self._clock() - row["created"] > PROMPT_TTL_S:
            await self._close(row, "expired", None)
            hint = "bitte neu wiegen" if kind == KIND_EMPTY else "beim nächsten Wiegen frage ich wieder"
            await self.edit_message(row["chat_id"], row["message_id"],
                                    f"{row['text']}\n\n⌛ Frage abgelaufen (älter als 7 Tage) – {hint}.")
            await self.answer_callback(callback_id, "Frage abgelaufen")
            return
        unpacked = None
        async with self._lock:
            row = await self.db.fetchone("SELECT * FROM telegram_prompt WHERE token = ?", (token,))
            if row is None or row["status"] != "open":
                await self.answer_callback(callback_id, "Diese Frage ist schon erledigt")
                return
            try:
                if kind == KIND_UNPACK:
                    text, short, result, unpacked = await self._apply_unpack(row, action)
                else:
                    text, short, result = await self._apply(row, action)
            except SpoolmanError as exc:
                log.warning("Telegram: Spoolman-Fehler bei Antwort auf Spule %s: %s", row["spool_id"], exc)
                await self.answer_callback(callback_id, "Spoolman nicht erreichbar – später nochmal tippen")
                return
            await self._close(row, "done", result)
        await self.edit_message(row["chat_id"], row["message_id"], f"{row['text']}\n\n{text}")
        await self.answer_callback(callback_id, short)
        if unpacked is not None:
            await self._empty_check(unpacked)

    async def _apply_unpack(self, row: dict, action: str) -> tuple[str, str, str, dict | None]:
        """Antwort auf die Auspack-Frage. Liefert (Text, kurze Antwort, Ergebnis-Code, ausgepackte Spule)."""
        spool_id = row["spool_id"]
        if action == UNPACK_NO:
            try:
                spool = await self.spoolman.get_spool(spool_id)
                await self._history(spool, "answered", "Auspack-Frage: Nein – bleibt verpackt", kind="unpack")
            except SpoolmanError:
                pass
            return ("Okay, bleibt verpackt – bei der nächsten Messung frage ich wieder.", "Bleibt verpackt",
                    UNPACK_NO, None)
        try:
            spool = await self.spoolman.get_spool(spool_id)
        except SpoolmanError as exc:
            if exc.status == 404:
                return "Spule gibt es in Spoolman nicht mehr – nichts geändert.", "Spule fehlt", "skipped:deleted", None
            raise
        if spool.get("archived"):
            return "Spule ist archiviert – nichts geändert.", "Archiviert", "skipped:archived", None
        if not logic.is_packed(spool):
            return "Spule ist bereits ausgepackt – nichts geändert.", "Bereits ausgepackt", "skipped:unpacked", None
        with self.spoolman.acting_as(logic.SOURCE_TELEGRAM):
            updated = await self.spoolman.update_spool(spool_id, extra={logic.VERPACKT_KEY: False}, current=spool)
        await self._history(updated, "answered", "Auspack-Frage: ausgepackt → verpackt = nein", kind="unpack")
        number = logic.parse_number(updated.get("location"))
        name = f"#{number}" if number is not None else f"Spule {spool_id}"
        return f"✓ {name} als ausgepackt markiert", "Ausgepackt", UNPACK_YES, updated

    async def _empty_check(self, spool: dict) -> None:
        """Nach "Ja, ausgepackt": die bestehende Leer-Prüfung für diese Spule (Leer-Frage wie nach einer Messung)."""
        if not self.active:
            return
        await self._measured(int(spool["id"]), spool)

    async def _apply(self, row: dict, action: str) -> tuple[str, str, str]:
        """Führt die Aktion aus. Liefert (Text für die Nachricht, kurze Antwort, Ergebnis-Code)."""
        spool_id = row["spool_id"]
        if action == ACTION_NOT_EMPTY:
            try:
                spool = await self.spoolman.get_spool(spool_id)
                await self._history(spool, "answered", "Telegram: noch nicht leer")
            except SpoolmanError:
                pass
            return (f"Okay, noch nicht leer – beim nächsten Wiegen unter {self.threshold:g} g frage ich wieder.",
                    "Noch nicht leer", ACTION_NOT_EMPTY)
        # Zustand frisch aus Spoolman: noch aktiv und noch unter der Schwelle?
        try:
            spool = await self.spoolman.get_spool(spool_id)
        except SpoolmanError as exc:
            if exc.status == 404:
                return "Spule gibt es in Spoolman nicht mehr – nichts geändert.", "Spule fehlt", "skipped:deleted"
            raise
        if spool.get("archived"):
            return "Spule ist bereits archiviert – nichts geändert.", "Schon archiviert", "skipped:archived"
        remaining = spool.get("remaining_weight")
        if not isinstance(remaining, (int, float)) or remaining >= self.threshold:
            return f"Inzwischen {fmt_g(remaining)} g – nicht archiviert.", "Nicht archiviert", "skipped:weight"
        keep = action == ACTION_KEEP
        with self.spoolman.acting_as(logic.SOURCE_TELEGRAM):
            archived = await self.spoolman.archive_spool(spool_id, keep_reel=keep)
        number = logic.parse_number(archived.get("location"))
        if keep and logic.has_empty_reel_flag(archived):
            reel_type = logic.REEL_TYPE_LABELS[logic.reel_type_of(archived)]
            text = f"✓ Archiviert – Nr. {number} ist jetzt Leerspule ({reel_type}), nur für Refill"
        elif number is not None:
            text = f"✓ Archiviert – Nr. {number} ist frei"
        else:
            text = "✓ Archiviert"
        await self._history(archived, "answered", f"Telegram: {ACTION_LABELS[action]} → archiviert")
        return text, "Archiviert", action
