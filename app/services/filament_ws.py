"""Abonniert den Spoolman-WebSocket /api/v1/filament.

Spoolman 0.22.1 schickt Filament-Änderungen (z. B. Stammsortiment/Mindestbestand in der Spoolman-UI geändert)
nur an Abonnenten von ``("filament",)`` – nicht über /api/v1/spool. Status und Verbindungsmeldungen zeigt
weiterhin der SpoolmanWatcher; dieser Watcher verbindet sich still mit Backoff neu.
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Callable

from websockets.asyncio.client import connect

from ..spoolman import SpoolmanClient
from .backoff import Backoff

log = logging.getLogger(__name__)


def filament_ws_url(base_url: str) -> str:
    for scheme, ws in (("https://", "wss://"), ("http://", "ws://")):
        if base_url.startswith(scheme):
            return ws + base_url[len(scheme):] + "/api/v1/filament"
    return "ws://" + base_url + "/api/v1/filament"


class FilamentWatcher:
    def __init__(self, client: SpoolmanClient, *, connect_fn: Callable = connect,
                 backoff: Backoff | None = None) -> None:
        self.client = client
        self._connect = connect_fn
        self.backoff = backoff or Backoff()
        self.online = False
        self._listeners: list[Callable] = []
        self._task: asyncio.Task | None = None
        self._ws = None
        self._wake = asyncio.Event()
        self._stopping = False

    def add_listener(self, callback: Callable) -> None:
        """callback(etype, filament) – async; für jedes Filament-Event."""
        self._listeners.append(callback)

    async def start(self) -> None:
        self._task = asyncio.create_task(self.run(), name="spoolman-filament-ws")

    async def stop(self) -> None:
        self._stopping = True
        self._wake.set()
        if self._ws is not None:
            await self._ws.close()
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):
                pass

    def reconnect_now(self) -> None:
        self.backoff.reset()
        self._wake.set()
        if self._ws is not None:
            asyncio.create_task(self._ws.close())

    async def run(self) -> None:
        while not self._stopping:
            url = self.client.base_url
            if url:
                try:
                    async with self._connect(filament_ws_url(url), open_timeout=8, ping_interval=20, ping_timeout=20,
                                             close_timeout=3, max_size=None) as ws:
                        self._ws = ws
                        self.online = True
                        self.backoff.reset()
                        async for raw in ws:
                            await self.handle_message(raw)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001 – Reconnect, Meldungen macht der SpoolmanWatcher
                    log.debug("Filament-WebSocket getrennt: %s", exc)
                finally:
                    self._ws = None
                    self.online = False
            if self._stopping:
                break
            self._wake.clear()
            try:
                await asyncio.wait_for(self._wake.wait(), self.backoff.next())
            except asyncio.TimeoutError:
                pass

    async def handle_message(self, raw: str | bytes) -> None:
        try:
            event = json.loads(raw)
        except ValueError:
            return
        if not isinstance(event, dict) or event.get("resource") != "filament" or not isinstance(event.get("payload"),
                                                                                                 dict):
            return
        for callback in list(self._listeners):
            try:
                await callback(event.get("type", "updated"), event["payload"])
            except Exception:  # noqa: BLE001
                log.exception("Listener für Filament-Events fehlgeschlagen")
