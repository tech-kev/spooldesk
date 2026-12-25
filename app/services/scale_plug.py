"""Steckdose der Waage über die REST-API von Home Assistant schalten.

- ``GET /api/states/<entity>`` liefert den Zustand, ``POST /api/services/<domain>/turn_on|turn_off`` schaltet.
  Home Assistant antwortet auch dann mit 200, wenn das Gerät nicht erreichbar ist. Erfolg wird deshalb erst gemeldet,
  wenn die Entität den gewünschten Zustand zeigt.
- Abgefragt wird nur, solange SpoolDesk irgendwo offen ist (offene SSE-Verbindung). So fällt auch auf, wenn die
  Steckdose in Home Assistant oder am Gerät geschaltet wurde.
- Das Token steht nur im Authorization-Header und verlässt den Server sonst nie.
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass
from typing import Callable

import httpx

from .. import logic
from ..db import Database
from ..events import EventBus
from ..settings import Settings, valid_plug_entity

log = logging.getLogger(__name__)

SETTING_KEYS = {"ha_url", "ha_token", "scale_plug_entity"}


class PlugError(Exception):
    pass


@dataclass
class PlugTimeouts:
    http: float = 5.0
    poll: float = 10.0          # Zustand abfragen, solange SpoolDesk offen ist
    confirm: float = 6.0        # so lange auf den neuen Zustand warten
    confirm_step: float = 0.3


class ScalePlug:
    def __init__(self, settings: Settings, db: Database, bus: EventBus, *, timeouts: PlugTimeouts | None = None,
                 transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.settings = settings
        self.db = db
        self.bus = bus
        self.t = timeouts or PlugTimeouts()
        self._http = httpx.AsyncClient(timeout=self.t.http, transport=transport)
        self._lock = asyncio.Lock()   # Abfrage und Schalten nie gleichzeitig, sonst überholt ein alter Zustand den neuen
        self._wake = asyncio.Event()
        self._task: asyncio.Task | None = None
        self.on: bool | None = None   # None = unbekannt
        self.name = ""
        self.error = ""
        self._published: dict | None = None
        self.blocked: Callable[[], str] = lambda: ""            # Grund, warum gerade nicht ausgeschaltet werden darf
        self.on_power: Callable[[bool], None] = lambda on: None  # Steckdose hat gewechselt

    # --- Lebenszyklus --------------------------------------------------------
    async def start(self) -> None:
        self._task = asyncio.create_task(self._run(), name="scale-plug")

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None
        await self._http.aclose()

    def wake(self) -> None:
        """Gleich abfragen, z. B. weil gerade eine Seite geöffnet wurde."""
        self._wake.set()

    def on_settings_change(self, keys: set[str]) -> None:
        if keys & SETTING_KEYS:
            self.on, self.name, self.error = None, "", ""
            self._publish()
            self.wake()

    async def _run(self) -> None:
        while True:
            self._wake.clear()
            if self.configured and self.bus.active:
                try:
                    await self.refresh()
                except Exception:  # noqa: BLE001 – ein Fehler hier darf die Abfrage nie beenden
                    log.exception("Steckdose: unerwarteter Fehler bei der Abfrage")
            try:
                await asyncio.wait_for(self._wake.wait(), self.t.poll)
            except asyncio.TimeoutError:
                pass

    # --- Status ----------------------------------------------------------------
    @property
    def entity(self) -> str:
        return self.settings.get("scale_plug_entity")

    @property
    def configured(self) -> bool:
        return bool(self.settings.get("ha_url") and self.settings.get("ha_token") and self.entity)

    def status(self) -> dict:
        return {"configured": self.configured, "on": self.on, "name": self.name, "error": self.error}

    def _publish(self) -> None:
        self._published = self.status()
        self.bus.publish("plug_status", self._published)

    def _apply(self, on: bool | None, error: str = "") -> None:
        switched = self.on is not None and on is not None and on != self.on
        if error and error != self.error:
            log.warning("Steckdose der Waage: %s", error)
        self.on, self.error = on, error
        if self.status() != self._published:
            self._publish()
        if switched:
            self.on_power(bool(on))

    # --- Home Assistant ----------------------------------------------------------
    async def _request(self, method: str, path: str, body: dict | None = None):
        if not self.configured:
            raise PlugError("Keine Steckdose eingerichtet (Einstellungen → Steckdose der Waage)")
        try:
            res = await self._http.request(method, f"{self.settings.get('ha_url')}/api/{path}", json=body,
                                           headers={"Authorization": f"Bearer {self.settings.get('ha_token')}"})
        except httpx.TimeoutException as exc:
            raise PlugError("Home Assistant antwortet nicht") from exc
        except (httpx.HTTPError, httpx.InvalidURL, UnicodeError) as exc:
            raise PlugError(f"Home Assistant ist nicht erreichbar ({exc.__class__.__name__})") from exc
        if res.status_code in (401, 403):
            raise PlugError("Home Assistant lehnt das Token ab")
        if res.status_code == 404 and path.startswith("states/"):
            raise PlugError(f"{self.entity} gibt es in Home Assistant nicht")
        if res.is_redirect:
            raise PlugError("Home Assistant leitet auf eine andere Adresse um, bitte diese direkt eintragen")
        if not res.is_success:
            raise PlugError(f"Home Assistant meldet Fehler {res.status_code}")
        try:
            return res.json()
        except ValueError as exc:
            raise PlugError("Unter dieser Adresse antwortet kein Home Assistant") from exc

    async def _read(self) -> bool:
        if not valid_plug_entity(self.entity):
            raise PlugError("Die Entität muss mit switch. oder input_boolean. beginnen")
        data = await self._request("GET", f"states/{self.entity}")
        if not isinstance(data, dict) or "state" not in data:
            raise PlugError("Unter dieser Adresse antwortet kein Home Assistant")
        self.name = str((data.get("attributes") or {}).get("friendly_name") or self.entity)
        if data["state"] not in ("on", "off"):
            raise PlugError("Die Steckdose ist in Home Assistant nicht verfügbar")
        return data["state"] == "on"

    async def refresh(self) -> dict:
        async with self._lock:
            try:
                self._apply(await self._read())
            except PlugError as exc:
                self._apply(None, str(exc))
        return self.status()

    async def switch(self, on: bool) -> dict:
        """Schaltet und wartet, bis Home Assistant den neuen Zustand meldet."""
        async with self._lock:
            if not on and (reason := self.blocked()):
                raise PlugError(reason)
            try:
                before = now = await self._read()
                self._apply(before)
                if before != on:
                    domain = self.entity.split(".", 1)[0]
                    await self._request("POST", f"services/{domain}/{'turn_on' if on else 'turn_off'}",
                                        {"entity_id": self.entity})
                    now = await self._await_state(on)
            except PlugError as exc:
                self._apply(None, str(exc))
                raise
            self._apply(now)
            if now != on:
                raise PlugError("Die Steckdose hat nicht reagiert")
        if before != on:
            word = "eingeschaltet" if on else "ausgeschaltet"
            log.info("Steckdose der Waage %s", word)
            entry = await self.db.add_history(kind="scale", action="plug_on" if on else "plug_off",
                                              source=logic.SOURCE_TOOL, message=f"Steckdose der Waage {word}")
            self.bus.publish("history", entry)
        return self.status()

    async def _await_state(self, on: bool) -> bool:
        """Wartet auf den gewünschten Zustand und liefert den zuletzt gemeldeten."""
        end = time.monotonic() + self.t.confirm
        while (now := await self._read()) != on and time.monotonic() < end:
            await asyncio.sleep(self.t.confirm_step)
        return now
