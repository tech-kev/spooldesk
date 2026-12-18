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
from .supervisor import LoopGuard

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
    idle_wait: float = 60.0          # ohne IP: so lange schlafen (Wecken per restart())
    watchdog_interval: float = 15.0
    stall_after: float = 180.0       # Verbindungsschleife so lange ohne Lebenszeichen → hängt, Neustart
    offline_log_every: float = 3600.0  # "weiterhin nicht erreichbar" höchstens so oft auf INFO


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
        self._stopping = False
        self._last_message = 0.0
        self._offline_logged = 0.0
        self._tag_listeners: list[Callable] = []
        self._tare: asyncio.Future | None = None
        self._guard = LoopGuard("scale-ws", "Waage", self.run, interval=self.t.watchdog_interval,
                                stall_after=self.t.stall_after, on_restart=self._on_loop_restart)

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
        self.tag = {"state": "none"}
        self._publish_status()

    def reconnect_now(self) -> None:
        self.backoff.reset()
        if self._guard.ensure():
            return  # Schleife war tot oder hing – der Neustart verbindet sofort
        if not self.online:
            self._skip_wait = True
        self._wake.set()

    def restart(self) -> None:
        """Nach Änderung der IP: bestehende Verbindung schließen und neu verbinden."""
        self.backoff.reset()
        if self._guard.ensure():
            return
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
        """Verbindungsschleife; läuft unter dem LoopGuard, der sie neu startet, falls sie endet oder hängt."""
        while not self._stopping:
            self._guard.touch()
            try:
                if not await self._connect_once():
                    await self._wait(self.t.idle_wait)
                    continue
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 – ein Fehler hier darf die Schleife nie beenden
                log.exception("Waage: unerwarteter Fehler in der Verbindungsschleife")
            if self._stopping:
                break
            await self._wait(self.backoff.next())

    async def _connect_once(self) -> bool:
        """Ein Verbindungsversuch samt Sitzung. False, wenn keine IP konfiguriert ist."""
        ip = self.ip
        if not ip:
            self.last_error = "Keine Waagen-IP konfiguriert"
            self._publish_status()
            return False
        conn = None
        try:
            async with self._connect(f"ws://{ip}/ws", open_timeout=5, ping_interval=None,
                                     close_timeout=2, max_size=2 ** 20) as ws:
                conn = self._ws = ws
                await self._on_connected()
                await self._session(ws)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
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
        self.online = True
        self.last_error = ""
        self.backoff.reset()
        self._last_message = time.monotonic()
        log.info("Waage verbunden (%s)", self.ip)
        await self._history("connected", "Waage verbunden")
        self._publish_status()

    async def _on_disconnected(self, exc: Exception) -> None:
        message = str(exc) or exc.__class__.__name__
        now = time.monotonic()
        if self.online:
            log.warning("Waagen-Verbindung verloren: %s", message)
            self._offline_logged = now
            await self._history("disconnected", "Waagen-Verbindung verloren")
        elif self.backoff.failures == 0:
            log.info("Waage nicht erreichbar (%s) – vermutlich aus; versuche es im Hintergrund weiter", message)
            self._offline_logged = now
        elif now - self._offline_logged >= self.t.offline_log_every:
            # Lebenszeichen im Log: zeigt, dass die Schleife noch versucht (sonst wäre Stille nicht von Stillstand
            # zu unterscheiden)
            log.info("Waage weiterhin nicht erreichbar (%s) – versuche es weiter", message)
            self._offline_logged = now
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
                self._guard.touch()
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
        elif mtype == "scale":
            # Antwort auf tare/calibrate/setAutoTare (an alle Clients, auch wenn ein anderer gefragt hat)
            if self._tare is not None and not self._tare.done():
                self._tare.set_result(msg.get("payload") == "success")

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
        """Schreibt den Tag für eine Spule, stellt danach die Extra-Felder in Spoolman wieder her und gleicht das
        Ergebnis mit Spoolman ab. Erfolg wird nur gemeldet, wenn die NFC-ID wirklich in Spoolman steht."""
        if not self.online:
            raise ScaleError("Waage ist offline – bitte einschalten und verbinden")
        if self._write_lock.locked():
            raise ScaleError("Es läuft bereits ein Schreibvorgang")
        async with self._write_lock:
            spool = await self.spoolman.get_spool(spool_id)
            before_extra = dict(spool.get("extra") or {})
            old_nfc = logic.nfc_id(spool)
            payload = logic.filaman_payload(spool)
            job = WriteJob(spool_id=spool_id)
            job.result = asyncio.get_running_loop().create_future()
            self.job = job
            self.tracker.begin_write(spool_id)
            waiter = None
            if self.watcher is not None and self.watcher.online:
                # Nur eine echte (neue) NFC-ID zählt – nicht irgendein Event wie das eigene Nummern-PATCH.
                # Gleiche UID wie vorher (Tag neu beschrieben) zählt erst, nachdem FilaMan "geschrieben" gemeldet hat.
                def got_nfc(s: dict) -> bool:
                    nfc = logic.nfc_id(s)
                    return bool(nfc) and (nfc != old_nfc or job.written.is_set())
                waiter = self.watcher.expect_update(spool_id, got_nfc)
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
                self._set_phase(job, "syncing", "Spoolman wird geprüft …")
                try:
                    restored, uid = await self._restore_extra(spool_id, before_extra, extra_updates or {}, waiter,
                                                              old_nfc)
                    expected = await self._expected_extra(before_extra, extra_updates or {})
                    verified = await self._verify(spool_id, expected, uid)
                except ScaleError as exc:
                    await self._history("tag_write_failed", str(exc), spool_id=spool_id, number=number, label=label)
                    self._set_phase(job, "error", str(exc))
                    raise
                new_nfc = logic.nfc_id(verified)
                released = await self._release_duplicate_nfc(spool_id, new_nfc)
                await self._history("tag_write_ok", f"Tag geschrieben und in Spoolman geprüft (UID {new_nfc})",
                                    spool_id=spool_id, number=number, label=label)
                self._set_phase(job, "done", "Tag erfolgreich geschrieben")
                return {"ok": True, "nfc_id": new_nfc, "spool": logic.summarize(verified), "note": message,
                        "verified": True, "released": released}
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
                             waiter: asyncio.Future | None, old_nfc: str) -> tuple[dict, str]:
        """Wartet auf FilaMans nfc_id-PATCH und stellt dann alle vorherigen Extra-Felder wieder her.
        Liefert (Spule nach dem Wiederherstellen, gesehene neue UID oder "")."""
        current = None
        if waiter is not None:
            try:
                current = await asyncio.wait_for(waiter, self.t.spoolman_sync)
            except asyncio.TimeoutError:
                current = None
        if current is None:
            # Fallback ohne (bzw. nach verpasstem) WebSocket-Event: pollen, bis eine NFC-ID da ist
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
        uid = logic.nfc_id(current)
        fallback = {k: v for k, v in before_extra.items() if k != logic.NFC_KEY}
        try:
            restored = await self.spoolman.update_spool(spool_id, extra=extra_updates, fallback_extra=fallback,
                                                        current=current)
        except SpoolmanError as exc:
            raise ScaleError(f"Tag geschrieben, aber Spoolman-Update fehlgeschlagen: {exc}. Bitte erneut versuchen.") from exc
        return restored, uid

    async def _expected_extra(self, before_extra: dict, extra_updates: dict) -> dict[str, str]:
        """Extra-Felder (JSON-kodiert), die nach dem Schreiben in Spoolman stehen müssen – ohne nfc_id."""
        expected = logic.merge_extra({k: v for k, v in before_extra.items() if k != logic.NFC_KEY}, extra_updates)
        try:
            known = await self.spoolman.known_extra_keys()
        except SpoolmanError:
            return expected
        return {k: v for k, v in expected.items() if k in known}

    async def _verify(self, spool_id: int, expected_extra: dict[str, str], uid: str) -> dict:
        """Abgleich mit Spoolman: NFC-ID gesetzt und Extra-Felder wie erwartet. Repariert einmal, was sich reparieren
        lässt; fehlt die NFC-ID danach immer noch, ist der Schreibvorgang fehlgeschlagen."""
        try:
            spool = await self.spoolman.get_spool(spool_id)
            raw_fix: dict[str, str] = {}
            if not logic.nfc_id(spool) and uid:
                raw_fix[logic.NFC_KEY] = logic.encode_extra(uid)  # eigenes PATCH hat FilaMans UID überschrieben
            extra = spool.get("extra") or {}
            for key, value in expected_extra.items():
                if extra.get(key) != value:
                    raw_fix[key] = value
            if raw_fix:
                log.warning("Spule %s nach dem Schreiben korrigiert: %s", spool_id, sorted(raw_fix))
                await self.spoolman.update_spool(spool_id, raw_extra=raw_fix, current=spool)
                spool = await self.spoolman.get_spool(spool_id)
        except SpoolmanError as exc:
            raise ScaleError(f"Tag geschrieben, aber Spoolman ließ sich nicht prüfen: {exc}. Bitte erneut versuchen.") from exc
        if not logic.nfc_id(spool):
            raise ScaleError("Die Waage meldet „geschrieben“, aber in Spoolman ist keine NFC-ID angekommen "
                             "(FilaMan hat Spoolman nicht aktualisiert). Tag auf der Waage lassen und erneut versuchen – "
                             "passiert das wiederholt, die Waage neu starten.")
        missing = [k for k, v in expected_extra.items() if (spool.get("extra") or {}).get(k) != v]
        if missing:
            raise ScaleError(f"Tag geschrieben, aber Spoolman hat die Felder {', '.join(missing)} nicht übernommen. "
                             "Bitte erneut versuchen.")
        return spool

    async def _release_duplicate_nfc(self, spool_id: int, uid: str) -> list[dict]:
        """Gleiche UID an einer anderen Spule (Tag wiederverwendet ohne Archivieren) → dort leeren.
        Liefert die betroffenen Spulen, damit die UI warnen kann (ein Tag wurde einer Spule weggenommen)."""
        if not uid:
            return []
        try:
            spools = await self.spoolman.list_spools(allow_archived=True)
        except SpoolmanError:
            return []
        released = []
        for other in spools:
            if other["id"] != spool_id and logic.nfc_id(other) == uid:
                log.info("nfc_id %s war noch an Spule %s – wird dort geleert", uid, other["id"])
                await self.spoolman.update_spool(other["id"], extra={logic.NFC_KEY: ""}, current=other)
                if not other.get("archived"):
                    released.append({"id": other["id"], "number": logic.parse_number(other.get("location")),
                                     "label": logic.label_of(other)})
                    await self._history("tag_released", "Tag wurde für eine andere Spule neu beschrieben – "
                                        "diese Spule hat jetzt keinen Tag mehr", spool_id=other["id"],
                                        number=other.get("location") or None, label=logic.label_of(other))
        return released

    # --- Tarieren ---------------------------------------------------------------
    async def tare(self) -> dict:
        """Waage auf 0 setzen. Firmware (website.cpp): ``{"type":"scale","payload":"tare"}`` setzt nur ein Flag,
        antwortet sofort mit ``{"type":"scale","payload":"success"}``; die Scale-Loop tariert dann innerhalb
        von ~2 s (Display „TARE Scale“)."""
        if not self.online:
            raise ScaleError("Waage ist offline – bitte einschalten und verbinden")
        if self._write_lock.locked():
            raise ScaleError("Gerade wird ein Tag geschrieben – bitte danach tarieren")
        if self._tare is not None and not self._tare.done():
            raise ScaleError("Tarieren läuft bereits")
        self._tare = asyncio.get_running_loop().create_future()
        try:
            await self.send({"type": "scale", "payload": "tare"})
            ok = await asyncio.wait_for(asyncio.shield(self._tare), self.t.ack)
        except asyncio.TimeoutError:
            raise ScaleError("Die Waage hat auf den Tarier-Befehl nicht geantwortet. Bitte erneut versuchen.") from None
        finally:
            self._tare = None
        if not ok:
            raise ScaleError("Die Waage meldet einen Fehler beim Tarieren")
        log.info("Waage tariert")
        await self._history("tare", "Waage tariert")
        return {"ok": True}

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
