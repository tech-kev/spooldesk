"""Gegenstelle der SpoolDesk-Waage (eigene Firmware, Repo spooldesk-scale).

Protokoll Version 1, verbindlich beschrieben in docs/PROTOKOLL.md des Firmware-Repos. Kurz:
- Die Waage verbindet sich zu ``/device/ws`` (Token aus dem Koppeln) und meldet nur Tag-UID und Gewicht.
- Jede Messung wiederholt sie, bis ``ack`` kommt. Quittiert wird erst, wenn die Messung in Spoolman steht (oder
  endgültig nicht übernommen werden kann). Ein Ausfall von Spoolman oder SpoolDesk verliert so keine Messung.
- Jeder Befehl (``cmd``) wird mit genau einem ``result`` beantwortet.

Zuordnen heißt hier: Die Tag-UID wird als ``nfc_id`` an der Spule gespeichert. Der Tag selbst wird nie beschrieben.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import secrets
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Callable
from urllib.parse import urlsplit

import httpx

from .. import logic, scale_firmware
from ..settings import Settings, normalize_host
from ..spoolman import SpoolmanError
from .scale_common import ScaleBase, ScaleError
from .tag_memory import TagMemory, normalize_uid

log = logging.getLogger(__name__)

PROTOCOL = 1
MIN_GRAMS = 5
OFFLINE = "Waage ist offline – bitte einschalten"


@dataclass
class DeviceTimeouts:
    hello: float = 10.0
    silence: float = 40.0        # Waage meldet sich alle 15 s
    command: float = 20.0        # Tarieren/Kalibrieren wartet auf ein ruhiges Gewicht
    assign: float = 50.0         # Tag auflegen (unter den üblichen 60 s eines Reverse-Proxys)
    update: float = 300.0
    update_restart: float = 720.0  # Waage rollt nach 10 min ohne Verbindung selbst zurück
    stable: float = 5.0
    retry_tag: float = 5.0
    http: float = 6.0


@dataclass
class AssignJob:
    spool_id: int
    phase: str = "start"
    message: str = ""
    started: float = field(default_factory=time.time)
    deadline: float | None = None
    conflict: dict | None = None      # {id, number, label, uid}: aufliegender Tag gehört schon jemandem
    force_uid: str | None = None
    cancelled: bool = False
    changed: asyncio.Event = field(default_factory=asyncio.Event)

    def as_dict(self) -> dict:
        return {"spool_id": self.spool_id, "phase": self.phase, "message": self.message, "started": self.started,
                "deadline": self.deadline, "conflict": self.conflict, "cancellable": self.phase == "waiting_tag"}


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def short_label(spool: dict) -> str:
    """Material und Name ohne Hersteller – das Display hat nur 21 Zeichen."""
    filament = spool.get("filament") or {}
    material, name = filament.get("material") or "", filament.get("name") or ""
    if material and name.lower().startswith(material.lower()):
        material = ""
    return f"{material} {name}".strip() or f"Spule {spool.get('id')}"


def number_text(spool: dict) -> str:
    number = logic.parse_number(spool.get("location"))
    return f"#{number}" if number is not None else "Ohne Nr."


class DeviceScale(ScaleBase):
    def __init__(self, settings: Settings, db, bus, tracker, spoolman, *, watcher=None,
                 timeouts: DeviceTimeouts | None = None, http_transport=None,
                 firmware_source: Callable[[], scale_firmware.Firmware | None] = scale_firmware.bundled) -> None:
        super().__init__(db, bus, tracker, spoolman, watcher)
        self.settings = settings
        self.t = timeouts or DeviceTimeouts()
        self.memory = TagMemory(db, watcher)
        self.inventory = None  # InventoryService, wird nach dem Aufbau gesetzt
        self.info: dict = {}
        self.stats: dict = {}
        self.weight: dict | None = None
        self.job: AssignJob | None = None
        self.update: dict | None = None
        self._http_transport = http_transport
        self._firmware = firmware_source
        self._ws = None
        self._uid = ""
        self._place: int | None = None
        self._measure: dict | None = None    # letzte Messung des aktuellen Auflegens
        self._queue: asyncio.Queue = asyncio.Queue()
        self._queued: set[str] = set()
        self._seen: OrderedDict[str, None] = OrderedDict()
        self._failed_logged: set[str] = set()
        self._recent: dict[str, tuple[int, float]] = {}
        self._commands: dict[str, asyncio.Future] = {}
        self._worker: asyncio.Task | None = None
        self._update_task: asyncio.Task | None = None
        self._background: set[asyncio.Task] = set()

    # --- Lebenszyklus --------------------------------------------------------
    async def start(self) -> None:
        await self.memory.seed()
        self._ensure_worker()

    async def stop(self) -> None:
        await self.disconnect()
        tasks = [t for t in (self._worker, self._update_task, *self._background) if t is not None]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self._worker = self._update_task = None

    def _ensure_worker(self) -> None:
        if self._worker is None or self._worker.done():
            self._worker = asyncio.create_task(self._work())

    def _spawn(self, coro) -> None:
        task = asyncio.create_task(coro)
        self._background.add(task)
        task.add_done_callback(self._background.discard)

    async def disconnect(self) -> None:
        ws = self._ws
        if ws is not None:
            try:
                await asyncio.wait_for(ws.close(code=1001), 3)
            except Exception:  # noqa: BLE001
                pass

    # --- Status -----------------------------------------------------------------
    @property
    def paired(self) -> bool:
        return bool(self.settings.get("scale_token_hash"))

    def status(self) -> dict:
        fw = self._firmware()
        installed = self.info.get("fw") or ""
        return {
            "mode": "device",
            "online": self.online,
            "ip": self.info.get("ip") or self.settings.scale_ip,
            "error": self.last_error,
            "tag": self.tag,
            "weight": self.weight,
            "job": self.job.as_dict() if self.job else None,
            "retry_in": None,
            "compatible": self._compatible,
            "device": {**self.info, **self.stats},
            "update": self.update,
            "firmware": {"installed": installed, "bundled": fw.version if fw else None,
                         "newer": bool(fw and installed and scale_firmware.is_newer(fw.version, installed))},
        }

    def _publish_status(self) -> None:
        if self.paired:
            super()._publish_status()

    @property
    def _compatible(self) -> bool:
        return self.info.get("v", PROTOCOL) == PROTOCOL

    def authorized(self, header: str | None) -> bool:
        expected = self.settings.get("scale_token_hash")
        scheme, _, token = (header or "").partition(" ")
        return bool(expected) and scheme.lower() == "bearer" and hmac.compare_digest(hash_token(token.strip()), expected)

    # --- Verbindung ----------------------------------------------------------------
    async def handle(self, ws) -> None:
        """Eine angenommene Verbindung (Starlette-WebSocket) bis zum Ende bedienen."""
        old, self._ws = self._ws, ws
        if old is not None:
            log.info("Waage hat sich neu verbunden, alte Verbindung wird geschlossen")
            try:
                await asyncio.wait_for(old.close(code=4000), 2)
            except Exception:  # noqa: BLE001
                pass
        self._ensure_worker()
        reason = "Verbindung beendet"
        try:
            hello = await asyncio.wait_for(self._receive(ws), self.t.hello)
            if hello is None or hello.get("t") != "hello":
                reason = "Waage hat sich nicht vorgestellt"
                return
            await self._on_hello(hello)
            while True:
                msg = await asyncio.wait_for(self._receive(ws), self.t.silence)
                if msg is None:
                    break
                await self.on_message(msg)
        except asyncio.TimeoutError:
            reason = "Waage antwortet nicht mehr"
        except Exception as exc:  # noqa: BLE001 – jede Störung beendet nur diese Verbindung
            reason = str(exc) or exc.__class__.__name__
        finally:
            if self._ws is ws:
                self._ws = None
                await self._on_disconnected(reason)
            try:
                await ws.close()
            except Exception:  # noqa: BLE001 – schon geschlossen
                pass

    @staticmethod
    async def _receive(ws) -> dict | None:
        """Nächste Nachricht; None = Gegenseite weg, {} = unbrauchbar."""
        raw = await ws.receive()
        if raw.get("type") == "websocket.disconnect":
            return None
        try:
            msg = json.loads(raw.get("text") or "")
        except ValueError:
            return {}
        return msg if isinstance(msg, dict) else {}

    async def _send(self, data: dict) -> None:
        ws = self._ws
        if ws is None:
            raise ScaleError(OFFLINE)
        try:
            await asyncio.wait_for(ws.send_text(json.dumps(data, ensure_ascii=False)), 5)
        except Exception as exc:  # noqa: BLE001
            raise ScaleError("Verbindung zur Waage verloren") from exc

    async def _try_send(self, data: dict) -> None:
        try:
            await self._send(data)
        except ScaleError as exc:
            log.debug("Nachricht %s nicht zugestellt: %s", data.get("t"), exc)

    async def _on_hello(self, msg: dict) -> None:
        self.info = {k: msg.get(k) for k in ("v", "id", "fw", "boot", "reset", "ip", "rssi", "nfc", "scale", "cal",
                                             "auto_zero")}
        self.stats = {}
        self.weight = None
        self._clear_tag()
        self.online = True
        self.last_error = "" if self._compatible else "Die Firmware der Waage passt nicht zu SpoolDesk – bitte aktualisieren"
        await self._send({"t": "welcome", "v": PROTOCOL})
        log.info("Waage verbunden (%s, Firmware %s, letzter Start: %s)", msg.get("ip"), msg.get("fw"), msg.get("reset"))
        ip = normalize_host(str(msg.get("ip") or ""))
        if ip and ip != self.settings.scale_ip:
            await self.settings.update({"scale_ip": ip})
        await self._history("connected", "Waage verbunden")
        await self._check_update_result(str(msg.get("ota") or ""))
        self._publish_status()

    async def _on_disconnected(self, reason: str) -> None:
        was_online, self.online = self.online, False
        self.last_error = reason
        self.weight = None
        self._clear_tag()
        for future in self._commands.values():
            if not future.done():
                future.set_exception(ScaleError("Verbindung zur Waage verloren"))
        if self.job:
            self.job.changed.set()
        if was_online:
            log.warning("Waagen-Verbindung verloren: %s", reason)
            await self._history("disconnected", "Waagen-Verbindung verloren")
        self._publish_status()

    def _clear_tag(self) -> None:
        self._uid, self._place, self._measure = "", None, None
        self.tag = {"state": "none"}

    # --- Nachrichten ------------------------------------------------------------------
    async def on_message(self, msg: dict) -> None:
        kind = msg.get("t")
        if kind == "result":
            future = self._commands.get(str(msg.get("id")))
            if future and not future.done():
                if msg.get("ok"):
                    future.set_result(True)
                else:
                    future.set_exception(ScaleError(str(msg.get("err") or "Die Waage meldet einen Fehler.")))
        elif kind == "ota":
            if self.update and self.update["state"] == "running":
                self.update["pct"] = int(msg.get("pct") or 0)
                self._publish_status()
        elif kind == "status":
            self.stats = {k: msg.get(k) for k in ("up", "heap", "rssi", "nfc", "nfc_resets", "scale", "scale_errors",
                                                  "cal", "auto_zero")}
            self._publish_status()
        elif not self._compatible:
            return
        elif kind == "weight" and isinstance(msg.get("g"), (int, float)):
            self.weight = {"g": int(msg["g"]), "stable": bool(msg.get("stable"))}
            self.bus.publish("scale_weight", self.weight)
        elif kind == "tag" and msg.get("uid"):
            uid, place = normalize_uid(str(msg["uid"])), msg.get("place")
            if (uid, place) == (self._uid, self._place):
                return
            self._uid, self._place, self._measure = uid, place, None
            if self.job:
                self.job.changed.set()
            self._queue.put_nowait(("tag", {"uid": uid, "place": place}))
        elif kind == "tag_gone":
            if msg.get("place") == self._place:
                self._clear_tag()
                if self.job:
                    self.job.changed.set()
                self._publish_status()
        elif kind == "measure":
            await self._on_measure(msg)

    async def _on_measure(self, msg: dict) -> None:
        mid, grams = str(msg.get("id") or ""), msg.get("g")
        if not mid:
            return
        if mid in self._seen or not isinstance(grams, (int, float)):
            await self._try_send({"t": "ack", "id": mid})
            return
        if mid in self._queued:
            return
        self._queued.add(mid)
        self._queue.put_nowait(("measure", {"id": mid, "uid": normalize_uid(str(msg.get("uid") or "")),
                                            "place": msg.get("place"), "g": float(grams)}))

    async def _work(self) -> None:
        """Tags und Messungen streng nacheinander – so überholt keine Messung die vorige."""
        while True:
            kind, item = await self._queue.get()
            try:
                await (self._process_tag(item) if kind == "tag" else self._process_measure(item))
            except Exception:  # noqa: BLE001 – ein Fehler darf die Verarbeitung nie beenden
                log.exception("Waage: Verarbeitung von %s fehlgeschlagen", kind)
            finally:
                if kind == "measure":
                    self._queued.discard(item["id"])

    async def _ack(self, mid: str) -> None:
        if not mid:
            return
        self._seen[mid] = None
        while len(self._seen) > 200:
            self._seen.popitem(last=False)
        self._failed_logged.discard(mid)
        await self._try_send({"t": "ack", "id": mid})

    async def _show(self, place, kind: str, title: str, l1: str = "", l2: str = "") -> None:
        if place is not None and place == self._place:
            await self._try_send({"t": "show", "place": place, "kind": kind, "title": title, "l1": l1, "l2": l2})

    async def _show_spool(self, place, spool: dict, second: str | None = None) -> None:
        if second is None:
            rest = spool.get("remaining_weight")
            # Die Waage erkennt genau diesen Wortlaut und zeigt den Rest groß an (docs/PROTOKOLL.md im Firmware-Repo)
            second = f"Rest {round(rest)} g" if isinstance(rest, (int, float)) else ""
        await self._show(place, "spool", number_text(spool), short_label(spool), second)

    # --- Tag → Spule --------------------------------------------------------------------
    async def _spools(self, *, fresh: bool = False) -> tuple[list[dict], bool]:
        """(Spulen, frisch aus Spoolman?) – normalerweise reicht der laufend aktualisierte Stand des Watchers."""
        snapshots = list(self.watcher.snapshots.values()) if self.watcher is not None else []
        if snapshots and self.watcher.online and not fresh:
            return snapshots, False
        try:
            return await self.spoolman.list_spools(allow_archived=True), True
        except SpoolmanError:
            if snapshots:
                return snapshots, True
            raise

    async def resolve(self, uid: str) -> tuple[str, dict | None]:
        """("spool" | "archived" | "unknown", Spule)."""
        recent = self._recent.get(uid)
        if recent and time.monotonic() - recent[1] < 15:
            spool = await self.spoolman.get_spool(recent[0])
            if not spool.get("archived"):
                return "spool", spool
        spools: list[dict] = []
        for fresh in (False, True):
            spools, was_fresh = await self._spools(fresh=fresh)
            hits = [s for s in spools if normalize_uid(logic.nfc_id(s)) == uid]
            for spool in sorted(hits, key=lambda s: bool(s.get("archived"))):
                return ("archived" if spool.get("archived") else "spool"), spool
            if was_fresh:
                break
        last = await self.memory.get(uid)
        spool = next((s for s in spools if s["id"] == last), None)
        if spool is not None and spool.get("archived"):
            return "archived", spool
        return "unknown", None

    async def _process_tag(self, item: dict) -> None:
        uid, place = item["uid"], item["place"]
        if place != self._place or self.job:
            return  # schon wieder weg, oder das Zuordnen kümmert sich darum
        try:
            kind, spool = await self.resolve(uid)
        except SpoolmanError:
            self.tag = {"state": "error", "uid": uid, "message": "Spoolman ist nicht erreichbar", "ts": time.time()}
            self._publish_status()
            await self._show(place, "error", "Spoolman", "nicht erreichbar", "Neuer Versuch läuft")
            self._spawn(self._retry_tag(item))
            return
        if place != self._place or self.job:
            return
        if kind == "unknown":
            self.tag = {"state": "unknown", "uid": uid, "ts": time.time()}
            self._publish_status()
            await self._show(place, "unknown", "Neuer Tag", "Spule in SpoolDesk", "auswählen")
            await self._history("tag_read", "Neuer Tag gelesen (noch keiner Spule zugeordnet)")
        else:
            self.tracker.note_scale_read(spool["id"])
            self.tag = {"state": "spool", "spool_id": spool["id"], "uid": uid, "ts": time.time()}
            self._publish_status()
            if kind == "spool":
                await self._show_spool(place, spool, "wird gewogen")
            elif logic.has_empty_reel_flag(spool):
                await self._show(place, "unknown", "Leerspule", number_text(spool), "Refill in SpoolDesk")
            else:
                await self._show(place, "error", "Alter Tag", "Spule ist archiviert", "Neu zuordnen")
            await self._history("tag_read", "Tag gelesen", spool_id=spool["id"], number=spool.get("location") or None,
                                label=logic.label_of(spool))
        await self._notify_tag()

    async def _retry_tag(self, item: dict) -> None:
        await asyncio.sleep(self.t.retry_tag)
        if item["place"] == self._place:
            self._queue.put_nowait(("tag", item))

    # --- Messungen ---------------------------------------------------------------------------
    async def _process_measure(self, m: dict) -> None:
        if m["place"] == self._place:
            self._measure = m
        if self.job and m["place"] == self._place:
            await self._ack(m["id"])  # wird nach dem Zuordnen übernommen
            return
        try:
            kind, spool = await self.resolve(m["uid"])
            if kind != "spool":
                await self._ack(m["id"])
                return
            await self._apply(spool, m["g"], m["place"])
        except SpoolmanError as exc:
            if exc.status is not None and 400 <= exc.status < 500:
                await self._ack(m["id"])  # wird durch Wiederholen nicht besser
                await self._show(m["place"], "error", "Nicht gebucht", "Spoolman lehnt ab:", "siehe SpoolDesk")
                await self._history("measure_failed", f"Gewicht {m['g']:.0f} g nicht übernommen: {exc}")
                return
            # Kein ack: Die Waage schickt die Messung erneut, bis Spoolman wieder da ist
            await self._show(m["place"], "error", "Spoolman", "nicht erreichbar", "wird nachgeholt")
            if not m["id"]:
                self._spawn(self._retry_measure(m))
            elif m["id"] not in self._failed_logged:
                self._failed_logged.add(m["id"])
                log.warning("Messung %s wartet auf Spoolman: %s", m["id"], exc)
            return
        await self._ack(m["id"])

    async def _apply(self, spool: dict, grams: float, place=None) -> dict:
        """Bruttogewicht für eine Spule buchen – während einer Inventur nur dort, sonst in Spoolman."""
        if self.inventory is not None and await self.inventory.record_direct(spool, grams):
            await self._show_spool(place, spool, f"Inventur: {grams:.0f} g")
            return spool
        self.tracker.note_scale_read(spool["id"])
        updated = await self.spoolman.measure_spool(spool["id"], grams)
        await self._show_spool(place, updated)
        return updated

    async def measure_spool(self, spool_id: int) -> dict:
        """Aktuelles Gewicht ohne Tag für eine Spule übernehmen."""
        self._require_ready()
        end = time.monotonic() + self.t.stable
        while not (self.weight and self.weight["stable"]):
            if time.monotonic() >= end:
                raise ScaleError("Das Gewicht ist noch nicht ruhig. Bitte kurz warten und erneut versuchen.")
            await asyncio.sleep(0.1)
            self._require_ready()
        grams = self.weight["g"]
        if grams < MIN_GRAMS:
            raise ScaleError("Auf der Waage liegt nichts.")
        if self._uid:
            kind, other = await self.resolve(self._uid)
            if kind == "spool" and other["id"] != spool_id:
                raise ScaleError(f"Auf der Waage liegt der Tag von {number_text(other)} ({logic.label_of(other)}).")
        spool = await self.spoolman.get_spool(spool_id)
        if spool.get("archived"):
            raise ScaleError("Die Spule ist archiviert.")
        updated = await self._apply(spool, grams)
        return {"ok": True, "grams": grams, "spool": logic.summarize(updated)}

    # --- Zuordnen --------------------------------------------------------------------------------
    def _set_phase(self, job: AssignJob, phase: str, message: str, deadline: float | None = None,
                   conflict: dict | None = None) -> None:
        job.phase, job.message, job.deadline, job.conflict = phase, message, deadline, conflict
        self.bus.publish("write_progress", job.as_dict())

    async def write_tag(self, spool_id: int, extra_updates: dict | None = None) -> dict:
        """Ordnet den aufliegenden (oder gleich aufgelegten) Tag einer Spule zu. Name wie beim FilaMan-Dienst."""
        self._require_ready()
        if self.job:
            raise ScaleError("Es wird schon ein Tag zugeordnet")
        job = self.job = AssignJob(spool_id=spool_id)
        number = label = None
        try:
            self._set_phase(job, "start", "Spule wird geladen …")
            spool = await self.spoolman.get_spool(spool_id)
            number, label = spool.get("location") or None, logic.label_of(spool)
            uid = await self._await_uid(job, spool)
            self._set_phase(job, "syncing", "Wird in Spoolman gespeichert …")
            result = await self._assign(spool, uid, extra_updates or {})
        except (ScaleError, SpoolmanError) as exc:
            if not job.cancelled:
                await self._history("tag_write_failed", str(exc), spool_id=spool_id, number=number, label=label)
            self._set_phase(job, "error", str(exc))
            raise
        finally:
            self.job = None
            await self._try_send({"t": "prompt", "title": "", "l1": "", "l2": "", "ttl": 0})
            self._requeue_current()
            self._publish_status()
        self._set_phase(job, "done", "Tag zugeordnet")
        return result

    def _requeue_current(self) -> None:
        """Was während des Zuordnens liegen blieb, jetzt normal behandeln: Tag anzeigen, Gewicht buchen."""
        if not self._uid:
            return
        self._queue.put_nowait(("tag", {"uid": self._uid, "place": self._place}))
        if self._measure:
            # Für die Waage ist diese Messung schon quittiert, wiederholen muss sie SpoolDesk notfalls selbst
            self._queue.put_nowait(("measure", {**self._measure, "id": "", "until": time.monotonic() + 1800}))

    async def _retry_measure(self, m: dict) -> None:
        await asyncio.sleep(self.t.retry_tag)
        if time.monotonic() < m["until"]:
            self._queue.put_nowait(("measure", m))

    async def _await_uid(self, job: AssignJob, spool: dict) -> str:
        """Wartet auf einen Tag, der für diese Spule genommen werden darf."""
        deadline = time.time() + self.t.assign
        end = time.monotonic() + self.t.assign
        await self._try_send({"t": "prompt", "title": "Tag auflegen", "l1": f"für {number_text(spool)}",
                              "l2": short_label(spool), "ttl": int(self.t.assign)})
        while True:
            job.changed.clear()
            if job.cancelled:
                raise ScaleError("Abgebrochen")
            if not self.online:
                raise ScaleError("Verbindung zur Waage verloren")
            uid = self._uid
            if uid:
                owner = None if uid == job.force_uid else await self._other_owner(uid, spool)
                if uid != self._uid:
                    continue
                if owner is None:
                    return uid
                self._set_phase(job, "waiting_tag", f"Dieser Tag gehört schon zu {number_text(owner)} "
                                f"({logic.label_of(owner)}). Bitte einen anderen Tag auflegen.", deadline,
                                {"id": owner["id"], "number": logic.parse_number(owner.get("location")),
                                 "label": logic.label_of(owner), "uid": uid})
            else:
                self._set_phase(job, "waiting_tag", "Tag jetzt auf die Waage legen", deadline)
            remaining = end - time.monotonic()
            try:
                await asyncio.wait_for(job.changed.wait(), max(0.0, remaining))
            except asyncio.TimeoutError:
                raise ScaleError("Kein passender Tag erkannt (Zeit abgelaufen).") from None

    async def _other_owner(self, uid: str, spool: dict) -> dict | None:
        """Gehört der Tag einer anderen aktiven Spule oder einer freien Leerspule mit anderer Nummer?"""
        kind, owner = await self.resolve(uid)
        if owner is None or owner["id"] == spool["id"]:
            return None
        if kind == "spool":
            return owner
        number = logic.parse_number(owner.get("location"))
        if not logic.has_empty_reel_flag(owner) or number == logic.parse_number(spool.get("location")):
            return None
        spools, _ = await self._spools()
        reel = logic.free_empty_reels(spools).get(number or -1)
        return owner if reel is not None and reel.get("id") == owner["id"] else None

    async def _assign(self, spool: dict, uid: str, extra_updates: dict) -> dict:
        spool_id = spool["id"]
        await self.spoolman.ensure_text_field(logic.NFC_KEY, "NFC ID")
        self.tracker.begin_write(spool_id)
        try:
            wanted = {logic.NFC_KEY: uid, **extra_updates}
            await self.spoolman.update_spool(spool_id, extra=wanted)
            saved = await self.spoolman.get_spool(spool_id)
            missing = [k for k, v in wanted.items() if logic.decode_extra((saved.get("extra") or {}).get(k)) != v]
            if missing:
                raise ScaleError(f"Spoolman hat {', '.join(missing)} nicht gespeichert. Bitte erneut versuchen.")
            await self.memory.set(uid, spool_id)
            released = await self._release_duplicate_nfc(spool_id, uid)
        finally:
            self.tracker.end_write(spool_id)
        if not saved.get("archived"):
            self._recent[uid] = (spool_id, time.monotonic())
        await self._history("tag_write_ok", f"Tag zugeordnet und in Spoolman geprüft (UID {uid})", spool_id=spool_id,
                            number=saved.get("location") or None, label=logic.label_of(saved))
        return {"ok": True, "nfc_id": uid, "spool": logic.summarize(saved), "note": "Tag zugeordnet", "verified": True,
                "released": released}

    def cancel_assign(self) -> None:
        if self.job and self.job.phase in ("start", "waiting_tag"):
            self.job.cancelled = True
            self.job.changed.set()

    def force_assign(self, uid: str) -> None:
        """Den gemeldeten Tag trotz anderer Spule nehmen. Mit UID, damit kein inzwischen gewechselter Tag trifft."""
        if self.job and self.job.conflict and self.job.conflict["uid"] == uid == self._uid:
            self.job.force_uid = uid
            self.job.changed.set()
        else:
            raise ScaleError("Der Tag liegt nicht mehr auf der Waage.")

    # --- Befehle -------------------------------------------------------------------------------------
    def _require_ready(self) -> None:
        if not self.online:
            raise ScaleError(OFFLINE)
        if not self._compatible:
            raise ScaleError("Bitte zuerst die Firmware der Waage aktualisieren (Einstellungen → Waage).")
        if self.update and self.update["state"] in ("running", "restarting"):
            raise ScaleError("Die Waage wird gerade aktualisiert.")

    async def command(self, name: str, *, timeout: float | None = None, **fields) -> None:
        if not self.online:
            raise ScaleError(OFFLINE)
        cid = secrets.token_hex(6)
        future = self._commands[cid] = asyncio.get_running_loop().create_future()
        try:
            await self._send({"t": "cmd", "id": cid, "name": name, **fields})
            await asyncio.wait_for(future, timeout or self.t.command)
        except asyncio.TimeoutError:
            raise ScaleError("Die Waage hat nicht geantwortet. Bitte erneut versuchen.") from None
        finally:
            self._commands.pop(cid, None)

    async def tare(self) -> dict:
        self._require_ready()
        if self.job:
            raise ScaleError("Gerade wird ein Tag zugeordnet – bitte danach tarieren")
        await self.command("tare")
        log.info("Waage tariert")
        await self._history("tare", "Waage tariert")
        return {"ok": True}

    async def calibrate(self, step: str, grams: float | None = None) -> dict:
        self._require_ready()
        if step == "zero":
            await self.command("cal_zero")
        else:
            await self.command("cal_weight", g=grams)
            log.info("Waage kalibriert (%s g)", grams)
            await self._history("calibrated", f"Waage mit {grams:g} g kalibriert")
        return {"ok": True}

    async def set_auto_zero(self, on: bool) -> dict:
        self._require_ready()
        await self.command("auto_zero", on=on)
        self.stats["auto_zero"] = on
        self._publish_status()
        return {"ok": True}

    async def reboot(self) -> dict:
        await self.command("reboot")
        return {"ok": True}

    async def test(self, ip: str) -> dict:
        try:
            info = await self._device_request("GET", ip, "/info")
        except ScaleError as exc:
            return {"ok": False, "error": str(exc)}
        return {"ok": True, "info": info}

    # --- Firmware ----------------------------------------------------------------------------------------
    async def start_update(self) -> dict:
        fw = self._firmware()
        if fw is None:
            raise ScaleError("In diesem SpoolDesk ist keine Firmware enthalten.")
        if not self.online:
            raise ScaleError(OFFLINE)
        if self.job or (self.update and self.update["state"] in ("running", "restarting")):
            raise ScaleError("Die Waage ist gerade beschäftigt.")
        self.update = {"state": "running", "pct": 0, "version": fw.version, "from": self.info.get("fw"), "error": None}
        self._publish_status()
        self._update_task = asyncio.create_task(self._run_update(fw))
        return self.status()

    async def _run_update(self, fw: scale_firmware.Firmware) -> None:
        try:
            await self.command("ota", timeout=self.t.update, version=fw.version, path=fw.url_path, size=fw.size,
                               sha256=fw.sha256)
        except ScaleError as exc:
            await self._update_failed(str(exc))
            return
        if self.update and self.update["state"] == "running":
            self.update.update(state="restarting", pct=100)
            self._publish_status()
        await asyncio.sleep(self.t.update_restart)
        if self.update and self.update["state"] == "restarting":
            await self._update_failed("Die Waage hat sich nach dem Update nicht wieder gemeldet.")

    async def _update_failed(self, error: str) -> None:
        if self.update:
            self.update.update(state="error", error=error)
        log.warning("Update der Waage fehlgeschlagen: %s", error)
        await self._history("update_failed", f"Update der Waage fehlgeschlagen: {error}")
        self._publish_status()

    async def _check_update_result(self, ota: str) -> None:
        """Beim ersten hello nach einem Update: hat es geklappt?"""
        version = str(self.info.get("fw") or "")
        running = self.update and self.update["state"] in ("running", "restarting")
        if ota == "rolled_back":
            self.update = self.update or {"pct": 100, "version": None, "from": version}
            await self._update_failed(f"Die neue Firmware lief nicht, die Waage nutzt wieder {version}.")
        elif ota == "ok" or (running and self.update["version"] == version):
            await self._history("updated", f"Waage auf Firmware {version} aktualisiert")
            self.update = {"state": "done", "pct": 100, "version": version, "from": None, "error": None}
        elif running and self.update["state"] == "restarting":
            await self._update_failed(f"Die Waage läuft weiter mit {version}.")
        else:
            return
        if self._update_task is not None:
            self._update_task.cancel()

    # --- Koppeln ---------------------------------------------------------------------------------------------
    async def _device_request(self, method: str, ip: str, path: str, body: dict | None = None) -> dict:
        try:
            async with httpx.AsyncClient(timeout=self.t.http, transport=self._http_transport) as client:
                response = await client.request(method, f"http://{ip}{path}", json=body)
        except (httpx.HTTPError, httpx.InvalidURL) as exc:
            raise ScaleError("Unter dieser Adresse antwortet keine Waage. Ist sie eingeschaltet?") from exc
        try:
            data = response.json()
        except ValueError:
            data = None
        if not isinstance(data, dict) or "ok" not in data:
            raise ScaleError("Dort läuft nicht die SpoolDesk-Firmware. Bitte zuerst die Firmware einspielen.")
        if not data["ok"]:
            raise ScaleError(str(data.get("err") or "Die Waage hat abgelehnt."))
        return data

    async def prepare_pairing(self, ip: str) -> dict:
        """Waage prüfen und ihren Code auf das Display holen."""
        info = await self._device_request("GET", ip, "/info")
        await self._device_request("POST", ip, "/code")
        return {"ok": True, "fw": info.get("fw"), "id": info.get("id"), "paired": info.get("paired")}

    async def pair(self, ip: str, code: str, url: str) -> dict:
        parts = urlsplit(url)
        if parts.scheme != "http" or not parts.hostname:
            raise ScaleError("Die Waage braucht die Heimnetz-Adresse von SpoolDesk mit http://, z. B. http://192.168.x.x:8218")
        if parts.hostname in ("localhost", "::1") or parts.hostname.startswith("127."):
            raise ScaleError("Unter „localhost“ findet die Waage SpoolDesk nicht. Bitte die IP-Adresse im Heimnetz eintragen.")
        if parts.hostname == ip:
            raise ScaleError("Das ist die Adresse der Waage. Hier gehört die Adresse von SpoolDesk hin, z. B. http://192.168.x.x:8218")
        token = secrets.token_hex(32)
        data = await self._device_request("POST", ip, "/pair",
                                          {"code": code, "url": f"http://{parts.netloc}", "token": token})
        await self.disconnect()
        await self.settings.update({"scale_token_hash": hash_token(token), "scale_device_id": str(data.get("id") or ""),
                                    "scale_ip": ip, "scale_server_url": f"http://{parts.netloc}"})
        log.info("Waage %s gekoppelt", data.get("id"))
        await self._history("paired", "Waage gekoppelt")
        return {"ok": True}

    async def unpair(self) -> None:
        await self.settings.update({"scale_token_hash": None, "scale_device_id": None})
        await self.disconnect()
        self.info, self.stats, self.update = {}, {}, None
        await self._history("unpaired", "Kopplung mit der Waage aufgehoben")
