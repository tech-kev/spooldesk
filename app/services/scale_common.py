"""Gemeinsames der beiden Waagen-Dienste (FilaMan: scale.py, SpoolDesk-Waage: scale_device.py)."""

from __future__ import annotations

import logging
from typing import Callable

from .. import logic
from ..db import Database
from ..events import EventBus
from ..spoolman import SpoolmanClient, SpoolmanError

log = logging.getLogger(__name__)


class ScaleError(Exception):
    pass


class ScaleBase:
    def __init__(self, db: Database, bus: EventBus, tracker: logic.SourceTracker, spoolman: SpoolmanClient,
                 watcher=None) -> None:
        self.db = db
        self.bus = bus
        self.tracker = tracker
        self.spoolman = spoolman
        self.watcher = watcher
        self.online = False
        self.last_error = ""
        self.tag: dict = {"state": "none"}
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

    def status(self) -> dict:
        raise NotImplementedError

    def _publish_status(self) -> None:
        self.bus.publish("scale_status", self.status())

    async def _history(self, action: str, message: str, *, spool_id: int | None = None,
                       number: str | None = None, label: str | None = None) -> None:
        entry = await self.db.add_history(kind="scale", action=action, source=logic.SOURCE_SCALE
                                          if action.startswith("tag_") else logic.SOURCE_SYSTEM,
                                          spool_id=spool_id, number=number, label=label, message=message)
        self.bus.publish("history", entry)

    def _spool_meta(self, spool_id: int) -> tuple[str | None, str | None]:
        if self.watcher is not None:
            spool = self.watcher.snapshots.get(spool_id)
            if spool:
                return (spool.get("location") or None), logic.label_of(spool)
        return None, None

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
                    await self._history("tag_released", "Tag gehört jetzt zu einer anderen Spule – "
                                        "diese Spule hat keinen Tag mehr", spool_id=other["id"],
                                        number=other.get("location") or None, label=logic.label_of(other))
        return released
