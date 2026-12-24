"""Inventur-Service: Zustand in SQLite, Erkennung von Messungen über den Spoolman-Watcher und Tags über die Waage.

Die Rechenlogik liegt in app/inventory.py (reine Funktionen). Während des Erfassens wird in Spoolman nichts
korrigiert – erst beim Übernehmen (bzw. Abbrechen mit Zurücksetzen).
"""

from __future__ import annotations

import asyncio
import json
import logging
import time

from .. import inventory as inv
from .. import logic
from ..db import Database
from ..events import EventBus
from ..settings import Settings
from ..spoolman import SpoolmanClient, SpoolmanError

log = logging.getLogger(__name__)

READ_TIMEOUT_S = 15.0
SETTING_BAG = "inventory_bag_weight"
SETTING_THRESHOLD = "inventory_threshold"


class InventoryError(Exception):
    pass


def _parse_item(row: dict) -> dict:
    row = dict(row)
    row["before"] = json.loads(row["before"])
    for key in ("initial_was_reset", "changed_elsewhere", "archive"):
        row[key] = bool(row.get(key))
    return row


def item_view(item: dict) -> dict:
    """Kompakte Sicht für UI/SSE."""
    b = item["before"]
    return {
        "spool_id": item["spool_id"], "state": item["state"], "number": b.get("number"),
        "label": b.get("label"), "vendor": b.get("vendor"), "material": b.get("material"), "name": b.get("name"),
        "color_hex": b.get("color_hex"), "color_hexes": b.get("color_hexes") or [], "verpackt": b.get("verpackt"),
        "location": b.get("location"), "before_remaining": inv.before_remaining(b),
        "measured_remaining": item.get("measured_remaining"), "method": item.get("method"),
        "updated": item.get("updated"), "initial_was_reset": item.get("initial_was_reset", False),
    }


class InventoryService:
    def __init__(self, db: Database, settings: Settings, bus: EventBus, spoolman: SpoolmanClient, watcher=None,
                 *, read_timeout: float = READ_TIMEOUT_S) -> None:
        self.db = db
        self.settings = settings
        self.bus = bus
        self.spoolman = spoolman
        self.watcher = watcher
        self.read_timeout = read_timeout
        self.active: dict | None = None
        self.card: dict = {"phase": "idle", "ts": time.time()}
        self._timeout_task: asyncio.Task | None = None
        self._applying = False
        self._lock = asyncio.Lock()
        # Messungen, die vor der Tag-Meldung ankamen (FilaMan sendet nfcData erst ~3 s nach dem Lesen)
        self._pending: dict[int, tuple[float, dict]] = {}
        self._clock = time.monotonic
        self._finish_listeners: list = []

    def add_finish_listener(self, callback) -> None:
        """callback() – async; nach dem Übernehmen/Abschließen oder Abbrechen einer Inventur."""
        self._finish_listeners.append(callback)

    # --- Laden / Zustand ---------------------------------------------------------
    async def load(self) -> None:
        """Setzt eine aktive Inventur nach Neustart fort."""
        self.active = await self.db.fetchone("SELECT * FROM inventory WHERE status = 'active' ORDER BY id DESC LIMIT 1")
        if self.active:
            log.info("Aktive Inventur #%s wird fortgesetzt", self.active["id"])

    def _require_active(self) -> dict:
        if not self.active:
            raise InventoryError("Es läuft keine Inventur.")
        return self.active

    async def _reload_active(self) -> None:
        if self.active:
            self.active = await self.db.fetchone("SELECT * FROM inventory WHERE id = ?", (self.active["id"],))

    async def items(self, inventory_id: int | None = None) -> list[dict]:
        inventory_id = inventory_id or self._require_active()["id"]
        rows = await self.db.fetchall("SELECT * FROM inventory_item WHERE inventory_id = ?", (inventory_id,))
        return [_parse_item(r) for r in rows]

    async def item(self, spool_id: int) -> dict | None:
        if not self.active:
            return None
        row = await self.db.fetchone("SELECT * FROM inventory_item WHERE inventory_id = ? AND spool_id = ?",
                                     (self.active["id"], int(spool_id)))
        return _parse_item(row) if row else None

    async def events(self, inventory_id: int | None = None) -> list[dict]:
        inventory_id = inventory_id or self._require_active()["id"]
        return await self.db.fetchall("SELECT * FROM inventory_event WHERE inventory_id = ? ORDER BY ts",
                                      (inventory_id,))

    async def counts(self) -> dict:
        if not self.active:
            return {}
        rows = await self.db.fetchall("SELECT state, COUNT(*) AS n FROM inventory_item WHERE inventory_id = ? "
                                      "GROUP BY state", (self.active["id"],))
        counts = {inv.STATE_OPEN: 0, inv.STATE_WEIGHED: 0, inv.STATE_CONFIRMED: 0, inv.STATE_ARCHIVED: 0}
        counts.update({r["state"]: r["n"] for r in rows})
        problems = await self.db.fetchone("SELECT COUNT(*) AS n FROM inventory_event WHERE inventory_id = ?",
                                          (self.active["id"],))
        counts["problems"] = problems["n"] if problems else 0
        counts["total"] = sum(counts[s] for s in (inv.STATE_OPEN, inv.STATE_WEIGHED, inv.STATE_CONFIRMED,
                                                  inv.STATE_ARCHIVED))
        return counts

    async def recent(self, limit: int = 3) -> list[dict]:
        if not self.active:
            return []
        rows = await self.db.fetchall("SELECT * FROM inventory_item WHERE inventory_id = ? "
                                      "AND state IN ('weighed', 'confirmed') ORDER BY updated DESC LIMIT ?",
                                      (self.active["id"], limit))
        return [item_view(_parse_item(r)) for r in rows]

    def params(self) -> dict:
        def _float(value, default):
            try:
                return float(value)
            except (TypeError, ValueError):
                return default
        a = self.active or {}
        return {
            "bag_weight": _float(a.get("bag_weight"), _float(self.settings.get(SETTING_BAG), 0.0)),
            "threshold": _float(a.get("threshold"), _float(self.settings.get(SETTING_THRESHOLD), inv.DEFAULT_THRESHOLD)),
        }

    async def state(self) -> dict:
        return {"active": self.active, "counts": await self.counts(), "card": self.card,
                "recent": await self.recent(), "params": self.params()}

    async def publish(self) -> None:
        self.bus.publish("inventory", await self.state())

    # --- Start ---------------------------------------------------------------------
    async def start(self) -> dict:
        async with self._lock:
            if self.active:
                raise InventoryError("Es läuft bereits eine Inventur.")
            spools = await self.spoolman.list_spools(allow_archived=False)
            now = time.time()
            p = self.params()
            inventory_id = await self.db.execute(
                "INSERT INTO inventory(started, status, phase, bag_weight, threshold) VALUES(?, 'active', 'capture', ?, ?)",
                (now, p["bag_weight"], p["threshold"]))
            await self.db.executemany(
                "INSERT INTO inventory_item(inventory_id, spool_id, before, state, updated) VALUES(?, ?, ?, 'open', ?)",
                [(inventory_id, s["id"], json.dumps(inv.snapshot_before(s)), None) for s in spools if not s.get("archived")])
            self.active = await self.db.fetchone("SELECT * FROM inventory WHERE id = ?", (inventory_id,))
            self.card = {"phase": "idle", "ts": now}
        await self._history("started", f"Inventur gestartet ({len(spools)} Spulen)")
        log.info("Inventur #%s gestartet (%s Spulen)", inventory_id, len(spools))
        await self.publish()
        return self.active

    async def _history(self, action: str, message: str, *, spool_id: int | None = None, number: str | None = None,
                       label: str | None = None, diff: dict | None = None) -> None:
        entry = await self.db.add_history(kind="inventory", action=action, source=logic.SOURCE_TOOL,
                                          spool_id=spool_id, number=number, label=label, diff=diff, message=message)
        self.bus.publish("history", entry)

    # --- Erfassen: Waage ------------------------------------------------------------
    async def on_spool_event(self, etype: str, spool_id: int, before: dict | None, after: dict | None,
                             source: str) -> None:
        """Hook aus dem SpoolmanWatcher. Messung = updated-Event von der Waage mit Gewichtsänderung."""
        if not self.active or self._applying or etype != "updated" or after is None:
            return
        item = await self.item(spool_id)
        if item is None or item["state"] == inv.STATE_ARCHIVED:
            return
        if source == logic.SOURCE_SCALE and inv.is_measurement(before, after):
            self._pending.pop(spool_id, None)
            await self._record_measurement(item, after)
            return
        if inv.is_measurement(before, after):
            # Evtl. FilaMan, dessen Tag-Meldung noch unterwegs ist → beim Tag-Lesen nachträglich übernehmen
            self._pending[spool_id] = (self._clock(), after)
        if item["state"] == inv.STATE_WEIGHED and inv.weight_changed(before, after):
            await self.db.execute("UPDATE inventory_item SET changed_elsewhere = 1 WHERE inventory_id = ? AND spool_id = ?",
                                  (self.active["id"], spool_id))
            await self.publish()

    async def _record_measurement(self, item: dict, after: dict) -> None:
        measured = after.get("remaining_weight")
        if not isinstance(measured, (int, float)):
            return
        spool_id = item["spool_id"]
        again = item["state"] != inv.STATE_OPEN
        now = time.time()
        await self.db.execute(
            "UPDATE inventory_item SET state = 'weighed', measured_remaining = ?, measured_at = ?, method = 'scale', "
            "initial_was_reset = ?, changed_elsewhere = 0, updated = ? WHERE inventory_id = ? AND spool_id = ?",
            (float(measured), now, int(inv.initial_was_reset(item["before"], after)), now,
             self.active["id"], spool_id))
        await self._show_measured(spool_id, again, now)

    async def record_direct(self, spool: dict, gross: float) -> bool:
        """Messung der SpoolDesk-Waage: landet nur in der Inventur, Spoolman bleibt bis zum Übernehmen unverändert.
        False = hier nicht zuständig (keine Inventur, schon ausgewertet oder Spule archiviert)."""
        if not self.active or self._applying or self.active.get("phase") == "result" or spool.get("archived"):
            return False
        spool_id = int(spool["id"])
        item = await self.item(spool_id) or await self._add_item(spool)
        if item["state"] == inv.STATE_ARCHIVED:
            return False
        again = item["state"] != inv.STATE_OPEN
        now = time.time()
        net = max(0.0, float(gross) - (inv.effective_spool_weight(spool) or 0.0))
        await self.db.execute(
            "UPDATE inventory_item SET state = 'weighed', measured_remaining = ?, measured_at = ?, method = ?, "
            "initial_was_reset = 0, changed_elsewhere = 0, updated = ? WHERE inventory_id = ? AND spool_id = ?",
            (net, now, inv.METHOD_DIRECT, now, self.active["id"], spool_id))
        await self._show_measured(spool_id, again, now)
        return True

    async def _add_item(self, spool: dict) -> dict:
        """Seit dem Start neu angelegte Spule mit aufnehmen."""
        await self.db.execute(
            "INSERT OR IGNORE INTO inventory_item(inventory_id, spool_id, before, state) VALUES(?, ?, ?, 'open')",
            (self.active["id"], int(spool["id"]), json.dumps(inv.snapshot_before(spool))))
        return await self.item(int(spool["id"]))

    async def _show_measured(self, spool_id: int, again: bool, now: float) -> None:
        item = await self.item(spool_id)
        self._cancel_timeout()
        self.card = {"phase": "measured", "spool": item_view(item), "ts": now, "overwritten": again,
                     "message": "Neue Messung hat die alte überschrieben" if again else "Messung angekommen"}
        await self.publish()

    async def on_tag(self, tag: dict) -> None:
        """Hook aus dem ScaleService: Tag gelesen."""
        if not self.active or self.active.get("phase") != "capture":
            return
        state = tag.get("state")
        now = time.time()
        if state == "spool":
            spool_id = int(tag["spool_id"])
            item = await self.item(spool_id)
            if item is None:
                spool = await self._lookup_spool(spool_id)
                if spool is None:
                    await self._problem(inv.EVENT_UNKNOWN_SPOOL, str(spool_id), None)
                    return
                if spool.get("archived"):
                    if await self._is_free_reel(spool):
                        await self._empty_reel_card(spool)
                        return
                    await self._problem(inv.EVENT_ARCHIVED_SPOOL, str(spool_id), logic.label_of(spool),
                                        number=spool.get("location"))
                    return
                item = await self._add_item(spool)
            if item["state"] == inv.STATE_ARCHIVED:
                await self._problem(inv.EVENT_ARCHIVED_SPOOL, str(spool_id), item["before"].get("label"),
                                    number=item["before"].get("location"))
                return
            pending = self._pending.pop(spool_id, None)
            if pending is not None and self._clock() - pending[0] <= logic.LATE_READ_WINDOW_S:
                # Gewicht kam schon vor der Tag-Meldung → direkt grün
                await self._record_measurement(item, pending[1])
                return
            again = item["state"] != inv.STATE_OPEN
            self.card = {"phase": "again" if again else "reading", "spool": item_view(item), "ts": now,
                         "message": "Neue Messung überschreibt die alte" if again else "Tag gelesen – wiegt …"}
            self._start_timeout(now)
            await self.publish()
        elif state in ("unknown", "empty"):
            kind = inv.EVENT_EMPTY_TAG if state == "empty" else inv.EVENT_UNKNOWN_TAG
            sm_id = str(((tag.get("payload") or {}).get("sm_id")) or "") or None
            await self._problem(kind, sm_id, None)

    async def _is_free_reel(self, spool: dict) -> bool:
        """Tag einer freien Leerspule (archiviert + leerspule + Nummer frei)? Gehört nicht zur Inventur."""
        if not logic.has_empty_reel_flag(spool):
            return False
        spools = list((await self._current_spools()).values())
        reel = logic.free_empty_reels(spools).get(logic.parse_number(spool.get("location")) or -1)
        return reel is not None and reel.get("id") == spool.get("id")

    async def _empty_reel_card(self, spool: dict) -> None:
        """Neutral anzeigen, nicht unter "Probleme" sammeln."""
        self._cancel_timeout()
        number = logic.parse_number(spool.get("location"))
        reel_type = logic.REEL_TYPE_LABELS[logic.reel_type_of(spool)]
        self.card = {"phase": "reel", "ts": time.time(), "number": number, "reel_type": reel_type,
                     "message": f"Leerspule #{number} ({reel_type}) – nicht Teil der Inventur"}
        await self.publish()

    async def _lookup_spool(self, spool_id: int) -> dict | None:
        if self.watcher is not None and spool_id in self.watcher.snapshots:
            return self.watcher.snapshots[spool_id]
        try:
            return await self.spoolman.get_spool(spool_id)
        except SpoolmanError as exc:
            if exc.status == 404:
                return None
            raise

    async def _problem(self, kind: str, sm_id: str | None, label: str | None, *, number: str | None = None) -> None:
        now = time.time()
        await self.db.execute("INSERT INTO inventory_event(inventory_id, ts, kind, sm_id, label) VALUES(?, ?, ?, ?, ?)",
                              (self.active["id"], now, kind, sm_id, label))
        self._cancel_timeout()
        self.card = {"phase": "error", "ts": now, "kind": kind, "sm_id": sm_id, "label": label, "number": number,
                     "message": inv.EVENT_LABELS[kind]}
        await self.publish()

    def _start_timeout(self, ts: float) -> None:
        self._cancel_timeout()

        async def _expire():
            await asyncio.sleep(self.read_timeout)
            if self.card.get("ts") == ts and self.card.get("phase") in ("reading", "again"):
                self.card = {**self.card, "phase": "timeout",
                             "message": f"Tag gelesen, aber nach {self.read_timeout:.0f} s keine Messung"}
                await self.publish()

        self._timeout_task = asyncio.create_task(_expire())

    def _cancel_timeout(self) -> None:
        if self._timeout_task and not self._timeout_task.done():
            self._timeout_task.cancel()
        self._timeout_task = None

    # --- Erfassen: manuell -------------------------------------------------------
    async def lookup(self, number: int) -> list[dict]:
        return [item_view(i) for i in await self.items() if i["before"].get("number") == number]

    async def confirm(self, spool_id: int) -> dict:
        item = await self.item(spool_id)
        if item is None:
            raise InventoryError("Spule gehört nicht zu dieser Inventur.")
        if item["state"] == inv.STATE_WEIGHED:
            raise InventoryError("Spule ist bereits gewogen.")
        if item["state"] == inv.STATE_ARCHIVED:
            raise InventoryError("Spule ist bereits archiviert.")
        await self.db.execute("UPDATE inventory_item SET state = 'confirmed', method = 'manual', updated = ? "
                              "WHERE inventory_id = ? AND spool_id = ?", (time.time(), self.active["id"], spool_id))
        await self.publish()
        return item_view(await self.item(spool_id))

    async def archive_now(self, spool_id: int, keep_reel: bool = False) -> dict:
        """Spule sofort in Spoolman archivieren (nfc_id wird geleert; ``keep_reel``: Leerspule behalten)."""
        item = await self.item(spool_id)
        if item is None:
            raise InventoryError("Spule gehört nicht zu dieser Inventur.")
        if item["state"] == inv.STATE_ARCHIVED:
            raise InventoryError("Spule ist bereits archiviert.")
        if item["state"] == inv.STATE_WEIGHED:
            raise InventoryError("Spule ist gewogen – erst „Rückgängig“, dann archivieren.")
        await self.spoolman.archive_spool(spool_id, keep_reel=keep_reel)
        await self.db.execute("UPDATE inventory_item SET state = 'archived', method = 'manual', updated = ? "
                              "WHERE inventory_id = ? AND spool_id = ?", (time.time(), self.active["id"], spool_id))
        self._pending.pop(spool_id, None)
        before = item["before"]
        await self._history("archived", "Inventur: während des Erfassens archiviert"
                            + (" – Leerspule behalten" if keep_reel else " – Spule weg, Nummer frei"), spool_id=spool_id,
                            number=before.get("location") or None, label=before.get("label"))
        await self.publish()
        return item_view(await self.item(spool_id))

    async def undo(self, spool_id: int) -> dict:
        item = await self.item(spool_id)
        if item is None:
            raise InventoryError("Spule gehört nicht zu dieser Inventur.")
        if item["state"] == inv.STATE_ARCHIVED:
            raise InventoryError("Archivierte Spulen bitte in Spoolman wiederherstellen.")
        await self.db.execute(
            "UPDATE inventory_item SET state = 'open', measured_remaining = NULL, measured_at = NULL, method = NULL, "
            "choice = NULL, initial_was_reset = 0, changed_elsewhere = 0, updated = NULL "
            "WHERE inventory_id = ? AND spool_id = ?", (self.active["id"], spool_id))
        if (self.card.get("spool") or {}).get("spool_id") == spool_id:
            self.card = {"phase": "idle", "ts": time.time()}
        await self.publish()
        return item_view(await self.item(spool_id))

    async def set_phase(self, phase: str) -> None:
        if phase not in ("capture", "evaluate"):
            raise InventoryError("Ungültige Phase")
        active = self._require_active()
        await self.db.execute("UPDATE inventory SET phase = ? WHERE id = ?", (phase, active["id"]))
        await self._reload_active()
        await self.publish()

    # --- Auswerten ------------------------------------------------------------------
    async def set_params(self, bag_weight: float | None, threshold: float | None) -> dict:
        active = self._require_active()
        if bag_weight is not None:
            await self.db.execute("UPDATE inventory SET bag_weight = ? WHERE id = ?", (max(0.0, bag_weight), active["id"]))
            await self.settings.update({SETTING_BAG: str(max(0.0, bag_weight))})
        if threshold is not None:
            await self.db.execute("UPDATE inventory SET threshold = ? WHERE id = ?", (max(0.0, threshold), active["id"]))
            await self.settings.update({SETTING_THRESHOLD: str(max(0.0, threshold))})
        await self._reload_active()
        return self.params()

    async def set_choice(self, choice: str | None, spool_ids: list[int] | None = None) -> None:
        if choice is not None and choice not in inv.CHOICES:
            raise InventoryError("Ungültige Option")
        active = self._require_active()
        if spool_ids is None:
            await self.db.execute("UPDATE inventory_item SET choice = ? WHERE inventory_id = ? AND state = 'weighed'",
                                  (choice, active["id"]))
        else:
            await self.db.executemany("UPDATE inventory_item SET choice = ? WHERE inventory_id = ? AND spool_id = ?",
                                      [(choice, active["id"], int(sid)) for sid in spool_ids])

    async def set_archive(self, spool_id: int, archive: bool) -> None:
        active = self._require_active()
        await self.db.execute("UPDATE inventory_item SET archive = ? WHERE inventory_id = ? AND spool_id = ?",
                              (int(archive), active["id"], spool_id))

    async def _current_spools(self) -> dict[int, dict]:
        try:
            spools = await self.spoolman.list_spools(allow_archived=True)
            return {s["id"]: s for s in spools}
        except SpoolmanError:
            return dict(self.watcher.snapshots) if self.watcher is not None else {}

    async def evaluation(self, *, live: bool | None = None) -> dict:
        """Auswertung der aktiven Inventur. ``live``: mit aktuellem Spoolman-Stand auf "anderweitig geändert"
        prüfen – nur vor dem Übernehmen sinnvoll (danach stehen die korrigierten Werte in Spoolman)."""
        active = self._require_active()
        if live is None:
            live = active.get("phase") != "result"
        p = self.params()
        current = await self._current_spools() if live else {}
        return inv.evaluate(await self.items(), await self.events(), p["bag_weight"], p["threshold"], current)

    # --- Übernehmen ---------------------------------------------------------------------
    async def apply(self, *, retry: bool = False) -> dict:
        active = self._require_active()
        async with self._lock:
            evaluation = await self.evaluation(live=not retry)
            bag = evaluation["bag_weight"]
            # Markierung "anderweitig geändert" festschreiben, bevor Spoolman die korrigierten Werte bekommt
            await self.db.executemany(
                "UPDATE inventory_item SET changed_elsewhere = 1 WHERE inventory_id = ? AND spool_id = ?",
                [(active["id"], r["spool_id"]) for r in evaluation["rows"] if r["changed_elsewhere"]])
            items = {i["spool_id"]: i for i in await self.items()}
            errors = 0
            self._applying = True
            try:
                for row in evaluation["rows"]:
                    item = items[row["spool_id"]]
                    if retry and item.get("apply_status") == "ok":
                        continue
                    payload = inv.patch_payload(item["before"], item["measured_remaining"], row["choice"], bag)
                    try:
                        await self.spoolman.patch_spool(row["spool_id"], payload)
                    except SpoolmanError as exc:
                        errors += 1
                        await self._set_apply(row["spool_id"], "error", str(exc))
                        continue
                    await self._set_apply(row["spool_id"], "ok", None)
                    await self._history(
                        "corrected",
                        f"Inventur: {inv.CHOICE_LABELS[row['choice']]} – Restgewicht "
                        f"{row['before_remaining']:.0f} g → {row['result']:.0f} g",
                        spool_id=row["spool_id"], number=item["before"].get("location") or None,
                        label=item["before"].get("label"),
                        diff={"fields": {"remaining_weight": [round(row["before_remaining"], 1),
                                                              round(row["result"], 1)]}, "other": []})
                for row in evaluation["missing"]:
                    item = items[row["spool_id"]]
                    if not row["archive"] or (retry and item.get("apply_status") == "ok"):
                        continue
                    try:
                        # Nicht gefunden = Spule ist weg → Nummer wird frei (keine Leerspule)
                        await self.spoolman.archive_spool(row["spool_id"], keep_reel=False)
                    except SpoolmanError as exc:
                        errors += 1
                        await self._set_apply(row["spool_id"], "error", str(exc))
                        continue
                    await self._set_apply(row["spool_id"], "ok", None)
                    await self._history("archived", "Inventur: nicht gefunden → archiviert", spool_id=row["spool_id"],
                                        number=item["before"].get("location") or None, label=item["before"].get("label"))
            finally:
                self._applying = False
            await self.db.execute("UPDATE inventory SET finished = ?, phase = 'result' WHERE id = ?",
                                  (time.time(), active["id"]))
            await self._reload_active()
            report = inv.build_report(self.active, await self.evaluation(live=False))
            await self.db.execute("UPDATE inventory SET report = ? WHERE id = ?", (report, active["id"]))
            if errors == 0:
                await self._finish("applied", f"Inventur übernommen ({inv.summary_text(evaluation)})")
            else:
                await self._reload_active()
                await self.publish()
            return {"ok": errors == 0, "errors": errors, "report": report, "inventory_id": active["id"]}

    async def _set_apply(self, spool_id: int, status: str, error: str | None) -> None:
        await self.db.execute("UPDATE inventory_item SET apply_status = ?, apply_error = ? "
                              "WHERE inventory_id = ? AND spool_id = ?", (status, error, self.active["id"], spool_id))

    async def close(self) -> None:
        """Abschließen trotz Fehlern beim Übernehmen."""
        active = self._require_active()
        if active.get("phase") != "result":
            raise InventoryError("Erst übernehmen, dann abschließen.")
        report = inv.build_report(active, await self.evaluation(live=False))
        await self.db.execute("UPDATE inventory SET report = ? WHERE id = ?", (report, active["id"]))
        await self._finish("applied", "Inventur abgeschlossen (mit Fehlern beim Übernehmen)")

    async def _finish(self, status: str, message: str) -> None:
        active = self._require_active()
        await self.db.execute("UPDATE inventory SET status = ?, finished = COALESCE(finished, ?) WHERE id = ?",
                              (status, time.time(), active["id"]))
        await self._history("finished" if status == "applied" else "aborted", message)
        log.info("Inventur #%s: %s", active["id"], message)
        self.active = None
        self._cancel_timeout()
        self.card = {"phase": "idle", "ts": time.time()}
        await self.publish()
        for callback in list(self._finish_listeners):
            try:
                await callback()
            except Exception:  # noqa: BLE001
                log.exception("Listener nach Inventur-Ende fehlgeschlagen")

    # --- Abbrechen ------------------------------------------------------------------------
    async def abort(self, *, reset: bool) -> dict:
        self._require_active()
        errors = []
        async with self._lock:
            if reset:
                self._applying = True
                try:
                    for item in await self.items():
                        if item["state"] != inv.STATE_WEIGHED or item["method"] == inv.METHOD_DIRECT:
                            continue
                        try:
                            await self.spoolman.patch_spool(item["spool_id"], inv.reset_payload(item["before"]))
                        except SpoolmanError as exc:
                            errors.append({"spool_id": item["spool_id"], "error": str(exc)})
                finally:
                    self._applying = False
            await self._finish("aborted", "Inventur abgebrochen" + (" – gewogene Spulen zurückgesetzt" if reset
                                                                   else " – ohne Änderungen verworfen"))
        return {"ok": not errors, "errors": errors}

    # --- Bericht --------------------------------------------------------------------------
    async def last_report(self) -> dict | None:
        return await self.db.fetchone("SELECT id, started, finished, report FROM inventory "
                                      "WHERE status = 'applied' ORDER BY id DESC LIMIT 1")
