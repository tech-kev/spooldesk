"""WebSocket-Client für die FilaMan-Waage (Firmware 2.0.10).

Verhalten der Firmware (verifiziert in src/website.cpp, src/nfc.cpp, src/api.cpp, html/rfid.js):
- FilaMan sendet per ``ws.textAll`` an alle Clients. Wir sind ein zusätzlicher, passiver Client.
- Beim Verbindungsaufbau *irgendeines* Clients schickt FilaMan ``{"type":"writeNfcTag","success":1}``
  an alle (sendWriteResult(client, 3)). Ein ``success:1`` ist deshalb nur echt, wenn vorher in diesem
  Schreibvorgang ``nfcData.info == "Tag erfolgreich geschrieben"`` kam.
- Schreiben: ``{"type":"writeNfcTag","tagType":"spool","payload":{...}}``. Läuft der Auftrag an, kommt
  ``nfcData.info == "Schreibe Tag..."``. Ist die Waage beschäftigt, kommt nichts ("NFC busy!" nur auf dem
  Display) → Timeout. Danach sucht die Firmware 20 × 400 ms nach einem Tag. Nach erfolgreichem Schreiben
  setzt FilaMan nfc_id in Spoolman, wartet bis der Tag entfernt wird (max. ~10 s) und schickt erst dann
  ``writeNfcTag success``.
- Heartbeat ``{"type":"heartbeat"}`` wird mit Status beantwortet. Gewichte kommen nicht über den WebSocket.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from dataclasses import dataclass, field
from typing import Callable

from websockets.asyncio.client import connect

from .. import logic
from ..db import Database
from ..events import EventBus
from ..spoolman import SpoolmanClient, SpoolmanError
from .backoff import Backoff

log = logging.getLogger(__name__)

INFO_WRITING = "Schreibe Tag..."
INFO_WRITTEN = "Tag erfolgreich geschrieben"
ERROR_WRITE = "Error writing to Tag"
ERROR_EMPTY = "Empty Tag or Data not readable"


@dataclass
class WriteTimeouts:
    ack: float = 5.0          # bis "Schreibe Tag..." (sonst busy/keine Reaktion)
    tag_search: float = 8.0   # Firmware: 20 × 400 ms
    tag_margin: float = 6.0   # Puffer für Schreiben + Verifikation
    final: float = 20.0       # nach "geschrieben": Firmware wartet, bis der Tag entfernt wird
    spoolman_sync: float = 8.0
    heartbeat_interval: float = 10.0
    heartbeat_timeout: float = 25.0


class ScaleError(Exception):
    pass


@dataclass
class WriteJob:
    spool_id: int
    phase: str = "start"
    message: str = ""
    started: float = field(default_factory=time.time)
    deadline: float | None = None
    acked: asyncio.Event = field(default_factory=asyncio.Event)
    written: asyncio.Event = field(default_factory=asyncio.Event)
    result: asyncio.Future | None = None

    def as_dict(self) -> dict:
        return {"spool_id": self.spool_id, "phase": self.phase, "message": self.message,
                "started": self.started, "deadline": self.deadline}


class ScaleService:
    def __init__(self, get_ip: Callable[[], str], db: Database, bus: EventBus, tracker: logic.SourceTracker,
                 spoolman: SpoolmanClient, *, watcher=None, connect_fn: Callable = connect,
                 backoff: Backoff | None = None, timeouts: WriteTimeouts | None = None) -> None:
        self._get_ip = get_ip
        self.db = db
        self.bus = bus
        self.tracker = tracker
        self.spoolman = spoolman
        self.watcher = watcher
        self._connect = connect_fn
        self.backoff = backoff or Backoff()
        self.t = timeouts or WriteTimeouts()
        self.online = False
        self.last_error = ""
        self.heartbeat: dict = {}
        self.tag: dict = {"state": "none"}
        self.job: WriteJob | None = None
        self._write_lock = asyncio.Lock()
        self._wake = asyncio.Event()
        self._skip_wait = False
        self._ws = None
        self._task: asyncio.Task | None = None
        self._stopping = False
        self._last_message = 0.0
        self._tag_listeners: list[Callable] = []

    def add_tag_listener(self, callback: Callable) -> None:
        """callback(tag) – async; tag wie self.tag (state spool/unknown/empty/location)."""
        self._tag_listeners.append(callback)

    async def _notify_tag(self) -> None:
        for callback in list(self._tag_listeners):
            try:
                await callback(dict(self.tag))
            except Exception:  # noqa: BLE001
                log.exception("Tag-Listener fehlgeschlagen")

    # --- Lebenszyklus --------------------------------------------------------
    async def start(self) -> None:
        self._task = asyncio.create_task(self.run(), name="scale-ws")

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
        if not self.online:
            self._skip_wait = True
        self._wake.set()

    def restart(self) -> None:
        """Nach Änderung der IP: bestehende Verbindung schließen und neu verbinden."""
        self.backoff.reset()
        self._skip_wait = True
        self._wake.set()
        if self._ws is not None:
            asyncio.create_task(self._ws.close())

    @property
    def ip(self) -> str:
        return self._get_ip()

    def status(self) -> dict:
        return {
            "online": self.online,
            "ip": self.ip,
            "error": self.last_error,
            "heartbeat": self.heartbeat,
            "tag": self.tag,
            "job": self.job.as_dict() if self.job else None,
            "retry_in": self.backoff.next_delay_hint if not self.online else None,
        }

    def _publish_status(self) -> None:
        self.bus.publish("scale_status", self.status())

    async def run(self) -> None:
        while not self._stopping:
            ip = self.ip
            if not ip:
                self.last_error = "Keine Waagen-IP konfiguriert"
                self._publish_status()
                await self._wait(None)
                continue
            try:
                async with self._connect(f"ws://{ip}/ws", open_timeout=5, ping_interval=None,
                                         close_timeout=2, max_size=2 ** 20) as ws:
                    self._ws = ws
                    await self._on_connected()
                    await self._session(ws)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                await self._on_disconnected(exc)
            finally:
                self._ws = None
            if self._stopping:
                break
            await self._wait(self.backoff.next())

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
        self.online = True
        self.last_error = ""
        self.backoff.reset()
        self._last_message = time.monotonic()
        log.info("Waage verbunden (%s)", self.ip)
        await self._history("connected", "Waage verbunden")
        self._publish_status()

    async def _on_disconnected(self, exc: Exception) -> None:
        message = str(exc) or exc.__class__.__name__
        if self.online:
            log.warning("Waagen-Verbindung verloren: %s", message)
            await self._history("disconnected", "Waagen-Verbindung verloren")
        elif self.backoff.failures == 0:
            log.info("Waage nicht erreichbar (%s) – vermutlich aus; versuche es im Hintergrund weiter", message)
        else:
            log.debug("Waage weiterhin nicht erreichbar: %s", message)
        self.online = False
        self.last_error = "Waage nicht erreichbar" if not self.ip else f"Nicht erreichbar ({message})"
        self.tag = {"state": "none"}
        self._publish_status()

    async def _session(self, ws) -> None:
        heartbeat = asyncio.create_task(self._heartbeat_loop(ws))
        try:
            while True:
                remaining = self.t.heartbeat_timeout - (time.monotonic() - self._last_message)
                if remaining <= 0:
                    raise ConnectionError("Keine Antwort auf Heartbeat")
                try:
                    raw = await asyncio.wait_for(ws.recv(), timeout=remaining)
                except asyncio.TimeoutError:
                    continue
                self._last_message = time.monotonic()
                await self.handle_message(raw)
        finally:
            heartbeat.cancel()

    async def _heartbeat_loop(self, ws) -> None:
        while True:
            await ws.send(json.dumps({"type": "heartbeat"}))
            await asyncio.sleep(self.t.heartbeat_interval)

    async def _history(self, action: str, message: str, *, spool_id: int | None = None,
                       number: str | None = None, label: str | None = None) -> None:
        entry = await self.db.add_history(kind="scale", action=action, source=logic.SOURCE_SCALE
                                          if action.startswith("tag_") else logic.SOURCE_SYSTEM,
                                          spool_id=spool_id, number=number, label=label, message=message)
        self.bus.publish("history", entry)

    # --- Nachrichten ------------------------------------------------------------
    async def handle_message(self, raw: str | bytes) -> None:
        try:
            msg = json.loads(raw)
        except ValueError:
            log.debug("Waage: kein JSON: %r", raw[:200] if raw else raw)
            return
        if not isinstance(msg, dict):
            return
        mtype = msg.get("type")
        if mtype == "heartbeat":
            self.heartbeat = {k: v for k, v in msg.items() if k != "type"}
            self.heartbeat["ts"] = time.time()
            self._publish_status()
        elif mtype == "nfcData":
            await self._on_nfc_data(msg.get("payload"))
        elif mtype == "nfcTag":
            found = bool((msg.get("payload") or {}).get("found"))
            if not found and self.tag.get("state") != "none" and not self.job:
                self.tag = {"state": "none"}
                self._publish_status()
        elif mtype == "writeNfcTag":
            self._on_write_result(msg.get("success"))

    async def _on_nfc_data(self, payload) -> None:
        if not isinstance(payload, dict):
            return
        job = self.job
        info, error = payload.get("info"), payload.get("error")
        if info == INFO_WRITING:
            if job and not job.acked.is_set():
                job.acked.set()
                self._set_phase(job, "waiting_tag", "Tag jetzt auf die Waage legen",
                                deadline=time.time() + self.t.tag_search)
            return
        if info == INFO_WRITTEN:
            if job and job.acked.is_set():
                job.written.set()
                self._set_phase(job, "written", "Tag geschrieben – bitte Tag von der Waage nehmen",
                                deadline=time.time() + self.t.final)
            return
        if error == ERROR_WRITE:
            if job and job.acked.is_set():
                self._finish(job, False, "Fehler beim Beschreiben des Tags")
            return
        if error:
            self.tag = {"state": "empty", "message": "Leerer oder unlesbarer Tag", "ts": time.time()}
            self._publish_status()
            await self._history("tag_read", "Leerer oder unlesbarer Tag gelesen")
            await self._notify_tag()
            return
        if not payload:
            if self.tag.get("state") != "none":
                self.tag = {"state": "none"}
                self._publish_status()
            return
        sm_id = str(payload.get("sm_id") or "").strip()
        if sm_id and sm_id != "0" and sm_id.isdigit():
            spool_id = int(sm_id)
            self.tracker.note_scale_read(spool_id)
            if self.watcher is not None:
                await self.watcher.claim_for_scale(spool_id)
            self.tag = {"state": "spool", "spool_id": spool_id, "payload": payload, "ts": time.time()}
            self._publish_status()
            number, label = self._spool_meta(spool_id)
            await self._history("tag_read", "Tag gelesen", spool_id=spool_id, number=number, label=label)
            await self._notify_tag()
        elif payload.get("location"):
            self.tag = {"state": "location", "payload": payload, "ts": time.time()}
            self._publish_status()
        else:
            self.tag = {"state": "unknown", "payload": payload, "ts": time.time()}
            self._publish_status()
            await self._history("tag_read", "Unbekannter Tag gelesen (keine Spoolman-ID)")
            await self._notify_tag()

    def _spool_meta(self, spool_id: int) -> tuple[str | None, str | None]:
        if self.watcher is not None:
            spool = self.watcher.snapshots.get(spool_id)
            if spool:
                return (spool.get("location") or None), logic.label_of(spool)
        return None, None

    def _on_write_result(self, success) -> None:
        job = self.job
        if not job:
            return  # z. B. das Pseudo-success, das FilaMan bei jedem Verbindungsaufbau sendet
        ok = str(success) == "1"
        if ok and job.written.is_set():
            self._finish(job, True, "Tag geschrieben")
        elif not ok and job.acked.is_set():
            self._finish(job, False, "Kein Tag gefunden oder Schreibfehler")
        # success:1 ohne vorheriges "geschrieben" ist das Verbindungs-Artefakt → ignorieren

    def _set_phase(self, job: WriteJob, phase: str, message: str, deadline: float | None = None) -> None:
        job.phase, job.message, job.deadline = phase, message, deadline
        self.bus.publish("write_progress", job.as_dict())

    def _finish(self, job: WriteJob, ok: bool, message: str) -> None:
        if job.result and not job.result.done():
            job.result.set_result((ok, message))

    # --- Schreiben --------------------------------------------------------------
    async def send(self, data: dict) -> None:
        if not self.online or self._ws is None:
            raise ScaleError("Waage ist offline")
        await self._ws.send(json.dumps(data))

    async def write_tag(self, spool_id: int, extra_updates: dict | None = None) -> dict:
        """Schreibt den Tag für eine Spule und stellt danach die Extra-Felder in Spoolman wieder her."""
        if not self.online:
            raise ScaleError("Waage ist offline – bitte einschalten und verbinden")
        if self._write_lock.locked():
            raise ScaleError("Es läuft bereits ein Schreibvorgang")
        async with self._write_lock:
            spool = await self.spoolman.get_spool(spool_id)
            before_extra = dict(spool.get("extra") or {})
            payload = logic.filaman_payload(spool)
            job = WriteJob(spool_id=spool_id)
            job.result = asyncio.get_running_loop().create_future()
            self.job = job
            self.tracker.begin_write(spool_id)
            waiter = None
            if self.watcher is not None and self.watcher.online:
                waiter = self.watcher.expect_update(spool_id, lambda s: logic.NFC_KEY in (s.get("extra") or {}))
            number = spool.get("location") or None
            label = logic.label_of(spool)
            try:
                self._set_phase(job, "start", "Auftrag an Waage gesendet …")
                await self.send({"type": "writeNfcTag", "tagType": "spool", "payload": payload})
                ok, message = await self._await_write(job)
                if not ok:
                    await self._history("tag_write_failed", message, spool_id=spool_id, number=number, label=label)
                    self._set_phase(job, "error", message)
                    raise ScaleError(message)
                self._set_phase(job, "syncing", "Spoolman wird aktualisiert …")
                restored = await self._restore_extra(spool_id, before_extra, extra_updates or {}, waiter)
                new_nfc = logic.nfc_id(restored)
                await self._release_duplicate_nfc(spool_id, new_nfc)
                await self._history("tag_write_ok", f"Tag geschrieben (UID {new_nfc or 'unbekannt'})",
                                    spool_id=spool_id, number=number, label=label)
                self._set_phase(job, "done", "Tag erfolgreich geschrieben")
                return {"ok": True, "nfc_id": new_nfc, "spool": logic.summarize(restored), "note": message}
            finally:
                if waiter is not None and not waiter.done():
                    waiter.cancel()
                self.tracker.end_write(spool_id)
                self.job = None
                self._publish_status()

    async def _await_write(self, job: WriteJob) -> tuple[bool, str]:
        assert job.result is not None
        try:
            await asyncio.wait_for(job.acked.wait(), self.t.ack)
        except asyncio.TimeoutError:
            return False, ("Die Waage hat den Auftrag nicht angenommen – vermutlich beschäftigt "
                           "(Display: „NFC busy!“). Kurz warten und erneut versuchen.")
        try:
            return await asyncio.wait_for(asyncio.shield(job.result), self.t.tag_search + self.t.tag_margin)
        except asyncio.TimeoutError:
            if not job.written.is_set():
                return False, "Kein Tag erkannt (Zeit abgelaufen). Tag direkt auf den Leser legen."
        try:
            return await asyncio.wait_for(asyncio.shield(job.result), self.t.final)
        except asyncio.TimeoutError:
            # Tag wurde nachweislich geschrieben, nur die Schlussmeldung fehlt (Tag liegt noch auf?)
            return True, "Tag geschrieben (Schlussmeldung der Waage fehlt – Tag liegt evtl. noch auf)"

    async def _restore_extra(self, spool_id: int, before_extra: dict, extra_updates: dict,
                             waiter: asyncio.Future | None) -> dict:
        """Wartet auf FilaMans nfc_id-PATCH und stellt dann alle vorherigen Extra-Felder wieder her."""
        old_nfc = logic.decode_extra(before_extra.get(logic.NFC_KEY))
        current = None
        if waiter is not None:
            try:
                current = await asyncio.wait_for(waiter, self.t.spoolman_sync)
            except asyncio.TimeoutError:
                current = None
        if current is None:
            # Fallback ohne Spoolman-WebSocket: kurz pollen, bis nfc_id da ist bzw. sich geändert hat
            loop = asyncio.get_running_loop()
            end = loop.time() + self.t.spoolman_sync
            while True:
                current = await self.spoolman.get_spool(spool_id)
                nfc = logic.nfc_id(current)
                if nfc and (nfc != old_nfc or set(current.get("extra") or {}) != set(before_extra)):
                    break
                if loop.time() >= end:
                    break
                await asyncio.sleep(0.5)
        else:
            current = await self.spoolman.get_spool(spool_id)
        fallback = {k: v for k, v in before_extra.items() if k != logic.NFC_KEY}
        try:
            return await self.spoolman.update_spool(spool_id, extra=extra_updates, fallback_extra=fallback,
                                                    current=current)
        except SpoolmanError as exc:
            raise ScaleError(f"Tag geschrieben, aber Spoolman-Update fehlgeschlagen: {exc}") from exc

    async def _release_duplicate_nfc(self, spool_id: int, uid: str) -> None:
        """Gleiche UID an einer anderen Spule (Tag wiederverwendet ohne Archivieren) → dort leeren."""
        if not uid:
            return
        try:
            spools = await self.spoolman.list_spools(allow_archived=True)
        except SpoolmanError:
            return
        for other in spools:
            if other["id"] != spool_id and logic.nfc_id(other) == uid:
                log.info("nfc_id %s war noch an Spule %s – wird dort geleert", uid, other["id"])
                await self.spoolman.update_spool(other["id"], extra={logic.NFC_KEY: ""}, current=other)

    # --- Test -------------------------------------------------------------------
    async def test(self, ip: str) -> dict:
        """Verbindungstest. Nutzt die bestehende Verbindung, falls dieselbe IP bereits online ist,
        damit FilaMan nicht unnötig sein Verbindungs-Artefakt an alle sendet."""
        if self.online and ip == self.ip and self.heartbeat:
            return {"ok": True, "heartbeat": self.heartbeat, "reused": True}
        try:
            async with self._connect(f"ws://{ip}/ws", open_timeout=5, ping_interval=None, close_timeout=2) as ws:
                await ws.send(json.dumps({"type": "heartbeat"}))
                end = time.monotonic() + 5
                while time.monotonic() < end:
                    raw = await asyncio.wait_for(ws.recv(), timeout=max(0.1, end - time.monotonic()))
                    try:
                        msg = json.loads(raw)
                    except ValueError:
                        continue
                    if isinstance(msg, dict) and msg.get("type") == "heartbeat":
                        return {"ok": True, "heartbeat": {k: v for k, v in msg.items() if k != "type"}}
            return {"ok": False, "error": "Keine Heartbeat-Antwort – ist das wirklich eine FilaMan-Waage?"}
        except asyncio.TimeoutError:
            return {"ok": False, "error": "Zeitüberschreitung – Waage aus oder IP falsch?"}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": f"Verbindung fehlgeschlagen: {exc.__class__.__name__}: {exc}"}
