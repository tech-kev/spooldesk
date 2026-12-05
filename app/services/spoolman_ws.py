"""Abonniert den Spoolman-WebSocket /api/v1/spool und schreibt jede Änderung in den Verlauf."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Callable

from websockets.asyncio.client import connect

from .. import logic
from ..db import Database
from ..events import EventBus
from ..spoolman import SpoolmanClient, SpoolmanError
from .backoff import Backoff
from .supervisor import LoopGuard

log = logging.getLogger(__name__)


def ws_url(base_url: str) -> str:
    if base_url.startswith("https://"):
        return "wss://" + base_url[len("https://"):] + "/api/v1/spool"
    if base_url.startswith("http://"):
        return "ws://" + base_url[len("http://"):] + "/api/v1/spool"
    return "ws://" + base_url + "/api/v1/spool"


class SpoolmanWatcher:
    def __init__(self, client: SpoolmanClient, db: Database, bus: EventBus, tracker: logic.SourceTracker,
                 *, connect_fn: Callable = connect, backoff: Backoff | None = None) -> None:
        self.client = client
        self.db = db
        self.bus = bus
        self.tracker = tracker
        self._connect = connect_fn
        self.backoff = backoff or Backoff()
        self.online = False
        self.last_error = ""
        self.version = ""
        self.snapshots: dict[int, dict] = {}
        self._wake = asyncio.Event()
        self._skip_wait = False
        self._ws = None
        self._stopping = False
        self._guard = LoopGuard("spoolman-ws", "Spoolman", self.run, on_restart=self._on_loop_restart)
        self._waiters: list[tuple[int, Callable[[dict], bool], asyncio.Future]] = []
        self._listeners: list[Callable] = []
        self._measurement_listeners: list[Callable] = []
        self._scale_listeners: list[Callable] = []
        self._connect_listeners: list[Callable] = []
        # Messungen mit Quelle "Andere", die evtl. gleich noch der Waage zugeordnet werden:
        # spool_id → (Zeitpunkt, Verlaufs-ID oder None, vorher, nachher, Gewicht geändert)
        self._unclaimed: dict[int, tuple[float, int | None, dict | None, dict | None, bool]] = {}
        self._clock = time.monotonic

    def add_listener(self, callback: Callable) -> None:
        """callback(etype, spool_id, before, after, source) – async; wird für jedes Spool-Event aufgerufen,
        nachdem die Quelle bestimmt wurde (determine() wird nicht erneut aufgerufen)."""
        self._listeners.append(callback)

    def add_measurement_listener(self, callback: Callable) -> None:
        """callback(spool_id, before, after) – async; genau einmal je Waagen-Messung (geändertes Restgewicht mit
        Quelle "Waage"). Auch Messungen, die erst nachträglich per claim_for_scale der Waage zugeordnet werden."""
        self._measurement_listeners.append(callback)

    def add_scale_listener(self, callback: Callable) -> None:
        """callback(spool_id, before, after) – async; genau einmal je Waagen-Messung im weiteren Sinn: Quelle "Waage"
        und Restgewicht ODER ``last_used`` geändert (erneutes Auflegen mit gleichem Gewicht zählt mit).
        Auch nachträglich per claim_for_scale zugeordnete Messungen."""
        self._scale_listeners.append(callback)

    def add_connect_listener(self, callback: Callable) -> None:
        """callback() – async; nach jedem (Wieder-)Verbinden mit Spoolman und dem Abgleich."""
        self._connect_listeners.append(callback)

    async def _notify_measurement(self, spool_id: int, before: dict | None, after: dict | None,
                                  *, weight_changed: bool = True) -> None:
        listeners = (self._measurement_listeners if weight_changed else []) + self._scale_listeners
        for callback in list(listeners):
            try:
                await callback(spool_id, before, after)
            except Exception:  # noqa: BLE001
                log.exception("Listener für Waagen-Messungen fehlgeschlagen")

    async def _notify_listeners(self, etype: str, spool_id: int, before: dict | None, after: dict | None,
                                source: str) -> None:
        for callback in list(self._listeners):
            try:
                await callback(etype, spool_id, before, after, source)
            except Exception:  # noqa: BLE001
                log.exception("Listener für Spool-Events fehlgeschlagen")

    # --- Lebenszyklus --------------------------------------------------------
    async def start(self) -> None:
        self.snapshots = await self.db.load_snapshots()
        self._stopping = False
        self._guard.start()

    async def stop(self) -> None:
        self._stopping = True
        self._wake.set()
        if self._ws is not None:
            try:
                await asyncio.wait_for(self._ws.close(), 5)
            except (asyncio.TimeoutError, Exception):  # noqa: BLE001
                pass
        await self._guard.stop()

    def _on_loop_restart(self) -> None:
        self._ws = None
        self.online = False
        self._publish_status()

    def reconnect_now(self) -> None:
        """Sofort neu verbinden (z. B. nach URL-Änderung oder per Button)."""
        self.backoff.reset()
        if self._guard.ensure():
            return  # Schleife war beendet – der Neustart verbindet sofort
        self._skip_wait = True
        self._wake.set()
        if self._ws is not None:
            asyncio.create_task(self._ws.close())

    def status(self) -> dict:
        return {
            "online": self.online,
            "url": self.client.base_url,
            "version": self.version,
            "error": self.last_error,
            "retry_in": self.backoff.next_delay_hint if not self.online else None,
        }

    def _publish_status(self) -> None:
        self.bus.publish("spoolman_status", self.status())

    async def run(self) -> None:
        """Verbindungsschleife; läuft unter dem LoopGuard, der sie neu startet, falls sie unerwartet endet."""
        while not self._stopping:
            try:
                if not await self._connect_once():
                    await self._wait(None)
                    continue
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 – ein Fehler hier darf die Schleife nie beenden
                log.exception("Spoolman: unerwarteter Fehler in der Verbindungsschleife")
            if self._stopping:
                break
            await self._wait(self.backoff.next())

    async def _connect_once(self) -> bool:
        """Ein Verbindungsversuch samt Sitzung. False, wenn keine URL konfiguriert ist."""
        url = self.client.base_url
        if not url:
            self.last_error = "Keine Spoolman-URL konfiguriert"
            self._publish_status()
            return False
        conn = None
        try:
            async with self._connect(ws_url(url), open_timeout=8, ping_interval=20, ping_timeout=20,
                                     close_timeout=3, max_size=None) as ws:
                conn = self._ws = ws
                await self._on_connected()
                async for raw in ws:
                    await self.handle_message(raw)
                raise ConnectionError("Verbindung von Spoolman geschlossen")
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 – jede Störung führt zum Reconnect
            await self._on_disconnected(exc)
        finally:
            if self._ws is conn:  # nach einem Neustart durch den Wächter gehört _ws schon der neuen Schleife
                self._ws = None
        return True

    async def _wait(self, timeout: float | None) -> None:
        if self._skip_wait:
            self._skip_wait = False
            return
        self._wake.clear()
        try:
            await asyncio.wait_for(self._wake.wait(), timeout)
        except asyncio.TimeoutError:
            pass

    async def _on_connected(self) -> None:
        try:
            info = await self.client.info()
            self.version = info.get("version", "")
            self.client.invalidate_caches()
            created = await self.client.ensure_verpackt_field()
            if created:
                await self.db.add_history(kind="spoolman", action="field_created", source=logic.SOURCE_SYSTEM,
                                          message="Extra-Feld 'verpackt' in Spoolman angelegt")
            for key in await self.client.ensure_filament_fields():
                await self.db.add_history(kind="spoolman", action="field_created", source=logic.SOURCE_SYSTEM,
                                          message=f"Filament-Extra-Feld '{key}' in Spoolman angelegt")
            await self.resync()
        except SpoolmanError as exc:
            raise ConnectionError(str(exc)) from exc
        was_offline_logged = self.backoff.failures > 0
        self.online = True
        self.last_error = ""
        self.backoff.reset()
        log.info("Spoolman verbunden (%s, Version %s)", self.client.base_url, self.version)
        await self._history_status("connected", "Spoolman verbunden" + (" (wieder)" if was_offline_logged else ""))
        self._publish_status()
        for callback in list(self._connect_listeners):
            try:
                await callback()
            except Exception:  # noqa: BLE001
                log.exception("Listener für Spoolman-Verbindung fehlgeschlagen")

    async def _on_disconnected(self, exc: Exception) -> None:
        message = str(exc) or exc.__class__.__name__
        if self.online:
            log.warning("Spoolman-Verbindung verloren: %s", message)
            await self._history_status("disconnected", f"Spoolman-Verbindung verloren: {message}")
        elif self.backoff.failures == 0:
            log.warning("Spoolman nicht erreichbar: %s (versuche es weiter im Hintergrund)", message)
        else:
            log.debug("Spoolman weiterhin nicht erreichbar: %s", message)
        self.online = False
        self.last_error = message
        self._publish_status()

    async def _history_status(self, action: str, message: str) -> None:
        entry = await self.db.add_history(kind="spoolman", action=action, source=logic.SOURCE_SYSTEM, message=message)
        self.bus.publish("history", entry)

    # --- Abgleich & Events ------------------------------------------------------
    async def resync(self) -> None:
        """Gleicht den gespeicherten Stand mit Spoolman ab (Änderungen während einer Unterbrechung)."""
        spools = await self.client.list_spools(allow_archived=True)
        current = {s["id"]: s for s in spools}
        first_run = not self.snapshots
        if not first_run:
            for spool_id, spool in current.items():
                before = self.snapshots.get(spool_id)
                diff = logic.diff_spools(before, spool)
                if before is not None and logic.diff_is_empty(diff):
                    continue
                await self._record(spool_id, "added" if before is None else "updated", before, spool, diff,
                                   source=logic.SOURCE_OTHER, message="Während Verbindungsunterbrechung geändert")
            for spool_id, before in self.snapshots.items():
                if spool_id not in current:
                    await self._record(spool_id, "deleted", before, None, logic.diff_spools(before, None),
                                       source=logic.SOURCE_OTHER, message="Während Verbindungsunterbrechung gelöscht")
        self.snapshots = current
        await self.db.replace_snapshots(current)

    async def handle_message(self, raw: str | bytes) -> None:
        try:
            event = json.loads(raw)
        except ValueError:
            return
        if not isinstance(event, dict) or event.get("resource") != "spool" or "payload" not in event:
            return
        spool = event["payload"]
        spool_id = spool.get("id")
        if spool_id is None:
            return
        etype = event.get("type", "updated")
        before = self.snapshots.get(spool_id)
        after = None if etype == "deleted" else spool
        diff = logic.diff_spools(before, after)
        touched = etype == "updated" and before is not None and before.get("last_used") != spool.get("last_used")
        if etype == "updated" and before is not None and logic.diff_is_empty(diff):
            source = self.tracker.determine(spool_id, diff)  # Marker verbrauchen
            if touched and source == logic.SOURCE_OTHER:
                # Erneutes Auflegen mit gleichem Gewicht, Tag-Meldung evtl. noch unterwegs. Eine frische
                # Gewichtsänderung, die noch auf die Zuordnung wartet, bleibt stehen.
                pending = self._unclaimed.get(spool_id)
                if pending is None or not pending[4] or self._clock() - pending[0] > logic.LATE_READ_WINDOW_S:
                    self._unclaimed[spool_id] = (self._clock(), None, before, after, False)
            self._update_snapshot(spool_id, after)
            await self.db.save_snapshot(spool_id, after)
            self._notify_waiters(spool_id, spool)
            await self._notify_listeners(etype, spool_id, before, after, source)
            if touched and source == logic.SOURCE_SCALE:
                await self._notify_measurement(spool_id, before, after, weight_changed=False)
            self.bus.publish("spool_changed", {"id": spool_id, "type": etype})
            return
        source = self.tracker.determine(spool_id, diff, added=etype == "added")
        entry = await self._record(spool_id, etype, before, after, diff, source=source)
        weight_changed = etype == "updated" and "remaining_weight" in diff["fields"]
        if source == logic.SOURCE_OTHER and weight_changed:
            self._unclaimed[spool_id] = (self._clock(), entry["id"], before, after, True)
        elif source == logic.SOURCE_OTHER and touched and spool_id not in self._unclaimed:
            self._unclaimed[spool_id] = (self._clock(), None, before, after, False)
        elif weight_changed:
            self._unclaimed.pop(spool_id, None)
        self._update_snapshot(spool_id, after)
        await self.db.save_snapshot(spool_id, after)
        self._notify_waiters(spool_id, spool)
        await self._notify_listeners(etype, spool_id, before, after, source)
        if source == logic.SOURCE_SCALE and (weight_changed or touched):
            await self._notify_measurement(spool_id, before, after, weight_changed=weight_changed)
        self.bus.publish("spool_changed", {"id": spool_id, "type": etype})

    def _update_snapshot(self, spool_id: int, spool: dict | None) -> None:
        if spool is None:
            self.snapshots.pop(spool_id, None)
        else:
            self.snapshots[spool_id] = spool

    async def _record(self, spool_id: int, action: str, before: dict | None, after: dict | None, diff: dict,
                      *, source: str, message: str | None = None) -> dict:
        ref = after or before or {}
        number = (ref.get("location") or "") or None
        entry = await self.db.add_history(kind="spool", action=action, source=source, spool_id=spool_id,
                                          number=number, label=logic.label_of(ref) if ref else None,
                                          diff=diff, message=message)
        self.bus.publish("history", entry)
        return entry

    async def claim_for_scale(self, spool_id: int) -> bool:
        """Die Waage hat gerade diese Spule gelesen: eine kurz zuvor als "Andere" verbuchte Gewichtsänderung
        stammt dann von FilaMan (Gewicht kam vor der Tag-Meldung) → Quelle im Verlauf auf "Waage" korrigieren.
        Ein reines ``last_used``-Update (gleiches Gewicht) zählt als Messung, hat aber keinen Verlaufseintrag."""
        pending = self._unclaimed.pop(int(spool_id), None)
        if pending is None or self._clock() - pending[0] > logic.LATE_READ_WINDOW_S:
            return False
        if pending[1] is not None:
            await self.db.execute("UPDATE history SET source = ? WHERE id = ? AND source = ?",
                                  (logic.SOURCE_SCALE, pending[1], logic.SOURCE_OTHER))
            self.bus.publish("history_source", {"id": pending[1], "source": logic.SOURCE_SCALE})
        await self._notify_measurement(int(spool_id), pending[2], pending[3], weight_changed=pending[4])
        return True

    # --- Warten auf bestimmte Änderungen (Schreib-Flow) -------------------------
    def _notify_waiters(self, spool_id: int, spool: dict) -> None:
        for waiter in list(self._waiters):
            wid, predicate, future = waiter
            if wid == spool_id and not future.done():
                try:
                    matched = predicate(spool)
                except Exception:  # noqa: BLE001
                    matched = False
                if matched:
                    future.set_result(spool)

    def expect_update(self, spool_id: int, predicate: Callable[[dict], bool]) -> asyncio.Future:
        """Registriert einen Waiter, der mit der nächsten passenden Spulen-Änderung erfüllt wird."""
        future = asyncio.get_running_loop().create_future()
        entry = (int(spool_id), predicate, future)
        self._waiters.append(entry)
        future.add_done_callback(lambda _f: self._waiters.remove(entry) if entry in self._waiters else None)
        return future

    def cached_spools(self) -> list[dict]:
        return list(self.snapshots.values())
