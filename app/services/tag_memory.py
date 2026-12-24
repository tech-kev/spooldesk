"""Tag-Gedächtnis: Zu welcher Spule gehörte eine Tag-UID zuletzt?

FilaMan schrieb die Spoolman-ID auf den Tag. Die SpoolDesk-Waage liest nur die UID, und die steht in Spoolman nur an
aktiven Spulen (beim Archivieren wird ``nfc_id`` geleert). Damit Leerspulen und Tags archivierter Spulen weiter erkannt
werden, merkt sich SpoolDesk die letzte Zuordnung.
"""

from __future__ import annotations

import json
import time

from .. import logic
from ..db import Database


def normalize_uid(uid: str | None) -> str:
    """``04:A9:0E`` / ``4:a9:e`` → ``4:a9:e`` (Schreibweise aus FilaMan-Zeiten, so steht sie in Spoolman)."""
    parts = [p for p in (uid or "").strip().lower().split(":") if p]
    return ":".join(p.lstrip("0") or "0" for p in parts)


class TagMemory:
    def __init__(self, db: Database, watcher=None) -> None:
        self.db = db
        self.watcher = watcher

    async def set(self, uid: str, spool_id: int) -> None:
        uid = normalize_uid(uid)
        if uid:
            await self.db.execute(
                "INSERT INTO scale_tag(uid, spool_id, updated) VALUES(?, ?, ?) "
                "ON CONFLICT(uid) DO UPDATE SET spool_id = excluded.spool_id, updated = excluded.updated",
                (uid, int(spool_id), time.time()))

    async def add_missing(self, uid: str, spool_id: int) -> None:
        uid = normalize_uid(uid)
        if uid:
            await self.db.execute("INSERT OR IGNORE INTO scale_tag(uid, spool_id, updated) VALUES(?, ?, ?)",
                                  (uid, int(spool_id), time.time()))

    async def get(self, uid: str) -> int | None:
        row = await self.db.fetchone("SELECT spool_id FROM scale_tag WHERE uid = ?", (normalize_uid(uid),))
        return row["spool_id"] if row else None

    async def seed(self) -> None:
        """Beim ersten Start aus dem Verlauf füllen, danach nur noch den aktuellen Stand nachziehen."""
        if await self.db.fetchone("SELECT 1 FROM scale_tag LIMIT 1") is None:
            known: dict[str, int] = {}
            for row in await self.db.fetchall("SELECT spool_id, diff FROM history WHERE kind = 'spool' "
                                              "AND diff LIKE '%\"nfc_id\"%' ORDER BY ts, id"):
                try:
                    old, new = json.loads(row["diff"])["fields"]["nfc_id"]
                except (KeyError, TypeError, ValueError):
                    continue
                if normalize_uid(old):
                    known.setdefault(normalize_uid(old), row["spool_id"])
                if normalize_uid(new):
                    known[normalize_uid(new)] = row["spool_id"]
            now = time.time()
            await self.db.executemany("INSERT OR IGNORE INTO scale_tag(uid, spool_id, updated) VALUES(?, ?, ?)",
                                      [(uid, sid, now) for uid, sid in known.items()])
        await self.sync()

    async def sync(self) -> None:
        """Alle Zuordnungen aus Spoolman übernehmen; aktive Spulen gewinnen gegen archivierte."""
        if self.watcher is None:
            return
        rows = {}
        for spool in sorted(self.watcher.snapshots.values(), key=lambda s: not s.get("archived")):
            uid = normalize_uid(logic.nfc_id(spool))
            if uid:
                rows[uid] = spool["id"]
        now = time.time()
        await self.db.executemany(
            "INSERT INTO scale_tag(uid, spool_id, updated) VALUES(?, ?, ?) ON CONFLICT(uid) DO UPDATE SET "
            "spool_id = excluded.spool_id, updated = excluded.updated WHERE spool_id != excluded.spool_id",
            [(uid, sid, now) for uid, sid in rows.items()])

    async def on_spool_event(self, etype: str, spool_id: int, before: dict | None, after: dict | None,
                             source: str) -> None:
        old, new = logic.nfc_id(before or {}), logic.nfc_id(after or {})
        if new and new != old:
            await self.set(new, spool_id)
        elif old and not new:
            # Nur ergänzen: Der Tag kann schon einer neuen Spule gehören
            await self.add_missing(old, spool_id)
