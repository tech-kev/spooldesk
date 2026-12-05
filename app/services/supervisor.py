"""Wächter für Hintergrundschleifen (WebSocket-Verbindungen zu Waage und Spoolman).

Eine Verbindungsschleife darf nie still sterben: Endet ihr Task unerwartet (unbehandelte Ausnahme, verirrtes
``CancelledError`` aus einem Timeout-Wettlauf) oder hängt sie, startet der Wächter sie neu. Ohne ihn blieb die
Waage nach einem solchen Ende dauerhaft getrennt, bis der Container neu gestartet wurde.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Callable, Coroutine

log = logging.getLogger(__name__)


class LoopGuard:
    def __init__(self, name: str, label: str, factory: Callable[[], Coroutine], *, interval: float = 15.0,
                 stall_after: float | None = None, on_restart: Callable[[], None] | None = None) -> None:
        """factory() liefert die Schleife (Coroutine). stall_after: Sekunden ohne touch(), nach denen die Schleife
        als hängend gilt (None = keine Hänger-Erkennung, nur Neustart nach unerwartetem Ende)."""
        self.name = name
        self.label = label
        self._factory = factory
        self.interval = interval
        self.stall_after = stall_after
        self._on_restart = on_restart
        self.task: asyncio.Task | None = None
        self._watchdog: asyncio.Task | None = None
        self._progress = time.monotonic()
        self._stopping = False
        self.restarts = 0

    def start(self) -> None:
        self._stopping = False
        self._spawn()
        self._watchdog = asyncio.create_task(self._watch(), name=f"{self.name}-watchdog")

    async def stop(self) -> None:
        self._stopping = True
        for task in (self._watchdog, self.task):
            if task is None:
                continue
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass

    def touch(self) -> None:
        """Lebenszeichen der Schleife (je Durchlauf bzw. empfangener Nachricht)."""
        self._progress = time.monotonic()

    @property
    def running(self) -> bool:
        return self.task is not None and not self.task.done()

    def ensure(self) -> bool:
        """Startet die Schleife neu, wenn sie beendet ist oder hängt. True = neu gestartet."""
        if self._stopping or self.task is None:
            return False
        if not self.task.done():
            if self.stall_after is None:
                return False
            idle = time.monotonic() - self._progress
            if idle < self.stall_after:
                return False
            log.warning("%s: Verbindungsschleife hängt seit %.0f s – starte sie neu", self.label, idle)
            self.task.cancel()
        else:
            exc = None if self.task.cancelled() else self.task.exception()
            reason = "abgebrochen" if self.task.cancelled() else (
                f"{exc.__class__.__name__}: {exc}" if exc else "ohne Fehler beendet")
            log.warning("%s: Verbindungsschleife war beendet (%s) – starte sie neu", self.label, reason,
                        exc_info=exc)
        self.restarts += 1
        if self._on_restart is not None:
            self._on_restart()
        self._spawn()
        return True

    def _spawn(self) -> None:
        self._progress = time.monotonic()
        self.task = asyncio.create_task(self._factory(), name=self.name)

    async def _watch(self) -> None:
        while not self._stopping:
            await asyncio.sleep(self.interval)
            try:
                self.ensure()
            except Exception:  # noqa: BLE001 – der Wächter selbst darf auch nicht sterben
                log.exception("%s: Wächter fehlgeschlagen", self.label)
