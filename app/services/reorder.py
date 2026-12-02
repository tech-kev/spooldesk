"""Nachkauf: Status je Sorte (Tabelle reorder), Telegram-Meldungen und Aktionen aus UI und Bot.

Statusmodell (gespeichert in SQLite, Bestand selbst kommt immer live aus Spoolman):
- ok → low: Bestand < Mindestbestand bei einer Sorte im Stammsortiment → Telegram-Meldung (wenn aktiv).
- low → ordered: "Bestellt" (Bot oder UI). Danach keine weiteren Meldungen.
- ordered + neue Spule dieser Sorte → neu berechnen: reicht es nicht → wieder low und neu melden, sonst ok.
- low/ordered → ok: Bestand wieder ≥ Mindestbestand oder Sorte nicht mehr im Stammsortiment; eine offene
  Telegram-Meldung wird bearbeitet ("erledigt – Bestand wieder X"), Buttons weg.
- "Später": bleibt low; beim nächsten Wiegen einer Spule dieser Sorte wird neu gemeldet (alte Nachricht ersetzt).
- Während einer aktiven Inventur: keine Meldungen und keine Statuswechsel; danach einmal alles neu berechnen.
- Beim Start (Verbinden mit Spoolman) nur Status setzen, nicht melden.
"""

from __future__ import annotations

import asyncio
import logging
import secrets
import time
from typing import Any, Callable

from .. import logic, stock
from ..db import Database
from ..events import EventBus
from ..settings import Settings
from ..spoolman import SpoolmanClient, SpoolmanError
from .telegram import PROMPT_TTL_S, TelegramError, TelegramService, describe_error

log = logging.getLogger(__name__)

ACTION_ORDERED = "ordered"
ACTION_LATER = "later"
ACTION_STOP = "stop"
ACTION_CODES = {"o": ACTION_ORDERED, "l": ACTION_LATER, "x": ACTION_STOP}
ACTION_LABELS = {ACTION_ORDERED: "Bestellt", ACTION_LATER: "Später", ACTION_STOP: "Nicht mehr nachkaufen"}

UNSET: Any = object()


class ReorderError(Exception):
    def __init__(self, status: int, detail: str) -> None:
        super().__init__(detail)
        self.status = status
        self.detail = detail


class ReorderService:
    def __init__(self, settings: Settings, db: Database, bus: EventBus, spoolman: SpoolmanClient,
                 telegram: TelegramService | None, inventory=None, *,
                 placeholder_id: Callable[[], int | None] = lambda: None,
                 clock: Callable[[], float] = time.time) -> None:
        self.settings = settings
        self.db = db
        self.bus = bus
        self.spoolman = spoolman
        self.telegram = telegram
        self.inventory = inventory
        self._placeholder_id = placeholder_id
        self._clock = clock
        self.counts = {"low": 0, "ordered": 0}
        self._lock = asyncio.Lock()
        self._background: set[asyncio.Task] = set()
        self._known: dict[int, tuple[bool, float | None]] = {}  # fid → (Stammsortiment, eigener Mindestbestand)

    # --- Daten -------------------------------------------------------------------------------
    def _inventory_active(self) -> bool:
        return self.inventory is not None and bool(self.inventory.active)

    async def entries(self) -> dict[int, dict]:
        """Bestand aller Sorten, live aus Spoolman."""
        spools = await self.spoolman.list_spools(allow_archived=False)
        filaments = await self.spoolman.list_filaments()
        entries = stock.aggregate(spools, filaments, placeholder_id=self._placeholder_id(),
                                  default_spools=self.settings.default_min_spools)
        for fid, filament in ((f.get("id"), f) for f in filaments):
            if fid is not None:
                self._known[fid] = (stock.is_core(filament), stock.explicit_min_g(filament))
        return entries

    async def rows(self) -> dict[int, dict]:
        return {r["filament_id"]: r for r in await self.db.fetchall("SELECT * FROM reorder")}

    async def _row(self, fid: int) -> dict:
        return await self.db.fetchone("SELECT * FROM reorder WHERE filament_id = ?", (fid,)) or {
            "filament_id": fid, "status": stock.STATUS_OK, "telegram_token": None, "snoozed": 0, "notified_at": None,
            "ordered_at": None, "message_id": None, "chat_id": None, "text": None, "prompt_created": None}

    async def _save(self, fid: int, **fields) -> None:
        fields["updated"] = self._clock()
        cols = ", ".join(fields)
        marks = ", ".join("?" * len(fields))
        updates = ", ".join(f"{c} = excluded.{c}" for c in fields)
        await self.db.execute(f"INSERT INTO reorder(filament_id, {cols}) VALUES(?, {marks}) "
                              f"ON CONFLICT(filament_id) DO UPDATE SET {updates}", (fid, *fields.values()))

    def decorate(self, entries: dict[int, dict], rows: dict[int, dict]) -> list[dict]:
        """Anzeige-Status je Sorte und Zähler (knapp/bestellt) für das Badge."""
        out = []
        for fid, entry in entries.items():
            row = rows.get(fid) or {}
            status = stock.display_status(entry, row.get("status"))
            out.append({**entry, "status": status, "status_label": stock.STATUS_LABELS[status],
                        "ordered_at": row.get("ordered_at") if status == stock.STATUS_ORDERED else None,
                        "notified_at": row.get("notified_at")})
        counts = {"low": sum(1 for e in out if e["status"] == stock.STATUS_LOW),
                  "ordered": sum(1 for e in out if e["status"] == stock.STATUS_ORDERED)}
        if counts != self.counts:
            self.counts = counts
        self.bus.publish("reorder", self.counts)
        return out

    async def overview(self) -> list[dict]:
        return self.decorate(await self.entries(), await self.rows())

    async def _history(self, kind: str, action: str, message: str, *, fid: int, label: str | None,
                       source: str) -> None:
        entry = await self.db.add_history(kind=kind, action=action, source=source, filament_id=fid, label=label,
                                          message=message)
        self.bus.publish("history", entry)

    # --- Neu berechnen -------------------------------------------------------------------------
    async def recompute(self, filament_ids=None, *, notify: bool = True, touched=(), new_spool=()) -> None:
        """Status neu berechnen (``filament_ids`` None = alle). ``touched``: Sorten, von denen gerade eine Spule
        gewogen wurde ("Später" → neu melden); ``new_spool``: Sorten mit neu angelegter Spule (bestellt → prüfen)."""
        async with self._lock:
            if self._inventory_active():
                log.debug("Nachkauf: Inventur aktiv – keine Statuswechsel")
                return
            entries = await self.entries()
            rows = await self.rows()
            scope = (set(entries) | set(rows)) if filament_ids is None else {f for f in filament_ids if f is not None}
            for fid in sorted(scope):
                await self._apply_state(fid, entries.get(fid), rows.get(fid), notify=notify,
                                        touched=fid in set(touched), new_spool=fid in set(new_spool))
            self.decorate(entries, await self.rows())

    async def _apply_state(self, fid: int, entry: dict | None, row: dict | None, *, notify: bool, touched: bool,
                           new_spool: bool) -> None:
        row = row or await self._row(fid)
        status = row["status"]
        if entry is not None and entry["live_low"]:
            if status == stock.STATUS_OK:
                await self._become_low(entry, row, notify=notify)
            elif status == stock.STATUS_ORDERED and new_spool:
                await self._history("reorder", "reopened",
                                    f"Neue Spule angelegt, reicht aber nicht: noch {entry['stock_label']}",
                                    fid=fid, label=entry["label"], source=logic.SOURCE_SYSTEM)
                await self._become_low(entry, row, notify=notify)
            elif status == stock.STATUS_LOW and touched and notify and (row["snoozed"] or not row["notified_at"]):
                await self._notify(entry, row)
            return
        if status in (stock.STATUS_LOW, stock.STATUS_ORDERED):
            if entry is None:
                reason = "Sorte gibt es in Spoolman nicht mehr"
            elif not entry["core"]:
                reason = "nicht mehr im Stammsortiment"
            else:
                reason = f"Bestand wieder {entry['stock_label']}"
            await self._close_message(row, f"✓ Erledigt – {reason}.")
            await self._save(fid, status=stock.STATUS_OK, telegram_token=None, snoozed=0, ordered_at=None)
            await self._history("reorder", "done", f"Nachkauf erledigt – {reason}", fid=fid,
                                label=entry["label"] if entry else None, source=logic.SOURCE_SYSTEM)

    async def _become_low(self, entry: dict, row: dict, *, notify: bool) -> None:
        fid = entry["filament_id"]
        await self._save(fid, status=stock.STATUS_LOW, ordered_at=None, snoozed=0, notified_at=None)
        sent = await self._notify(entry, {**row, "status": stock.STATUS_LOW}) if notify else False
        if not sent:
            await self._history("reorder", "low", f"Unter Mindestbestand: noch {entry['stock_label']}, "
                                f"Mindestbestand {entry['min_label']}", fid=fid, label=entry["label"],
                                source=logic.SOURCE_SYSTEM)

    async def _notify(self, entry: dict, row: dict) -> bool:
        """Nachkauf-Meldung senden (alte offene Meldung wird ersetzt). True = gesendet."""
        tg = self.telegram
        if tg is None or not tg.reorder_active:
            return False
        fid = entry["filament_id"]
        await self._close_message(row, "↻ Ersetzt durch neue Meldung.")
        token = secrets.token_urlsafe(16)
        text = stock.reorder_text(entry)
        buttons = [[{"text": ACTION_LABELS[ACTION_ORDERED], "callback_data": f"{token}:o"},
                    {"text": ACTION_LABELS[ACTION_LATER], "callback_data": f"{token}:l"}],
                   [{"text": ACTION_LABELS[ACTION_STOP], "callback_data": f"{token}:x"}]]
        try:
            message = await tg.send_message(text, {"inline_keyboard": buttons})
        except TelegramError as exc:
            log.warning("Telegram: Nachkauf-Meldung zu Filament %s nicht gesendet: %s", fid, describe_error(exc))
            await self._save(fid, telegram_token=None)
            return False
        now = self._clock()
        await self._save(fid, status=stock.STATUS_LOW, notified_at=now, telegram_token=token, chat_id=tg.chat_id,
                         message_id=(message or {}).get("message_id"), text=text, prompt_created=now, snoozed=0)
        await self._history("reorder", "notified", f"Nachkauf gemeldet: noch {entry['stock_label']}, "
                            f"Vorschlag {entry['suggestion_label']}", fid=fid, label=entry["label"],
                            source=logic.SOURCE_TELEGRAM)
        return True

    async def _close_message(self, row: dict, note: str) -> None:
        """Offene Telegram-Meldung mit Ergebnis bearbeiten (Buttons weg)."""
        if not row.get("telegram_token"):
            return
        await self._save(row["filament_id"], telegram_token=None)
        if self.telegram is not None and row.get("message_id") is not None:
            await self.telegram.edit_message(row["chat_id"], row["message_id"], f"{row['text']}\n\n{note}")

    # --- Hooks ---------------------------------------------------------------------------------
    def _schedule(self, filament_ids=None, **kwargs) -> None:
        async def run():
            try:
                await self.recompute(filament_ids, **kwargs)
            except SpoolmanError as exc:
                log.info("Nachkauf: Neuberechnung fehlgeschlagen: %s", exc)
        task = asyncio.create_task(run())
        self._background.add(task)
        task.add_done_callback(self._background.discard)

    async def drain(self) -> None:
        """Wartet auf laufende Hintergrund-Aufgaben (für Tests)."""
        while self._background:
            await asyncio.gather(*list(self._background), return_exceptions=True)

    @staticmethod
    def _fid(spool: dict | None) -> int | None:
        return ((spool or {}).get("filament") or {}).get("id")

    async def on_spool_event(self, etype: str, spool_id: int, before: dict | None, after: dict | None,
                             source: str) -> None:
        """Spule angelegt/gelöscht, (de)archiviert oder Filament gewechselt → betroffene Sorten neu berechnen."""
        fb, fa = self._fid(before), self._fid(after)
        if etype == "added" and fa is not None:
            self._schedule({fa}, new_spool={fa})
        elif etype == "deleted" and fb is not None:
            self._schedule({fb})
        elif etype == "updated" and before is not None and after is not None:
            if fb != fa:
                self._schedule({fb, fa})
            elif bool(before.get("archived")) != bool(after.get("archived")):
                self._schedule({fa})

    async def on_scale_touch(self, spool_id: int, before: dict | None, after: dict | None) -> None:
        """Waagen-Messung → Sorte neu berechnen; bei "Später" erneut melden."""
        fid = self._fid(after)
        if fid is not None:
            self._schedule({fid}, touched={fid})

    async def on_connect(self) -> None:
        """Start/Wiederverbinden: Abgleich ohne Telegram-Meldungen."""
        self._schedule(None, notify=False)

    async def on_inventory_finished(self) -> None:
        self._schedule(None)

    def on_settings_change(self, keys: set[str]) -> None:
        if "default_min_spools" in keys:
            self._schedule(None)

    async def on_filament_event(self, etype: str, filament: dict) -> None:
        """Filament in Spoolman geändert (auch in der Spoolman-UI) → Verlauf für Stammsortiment/Mindestbestand,
        Sorte neu berechnen."""
        fid = filament.get("id")
        if fid is None:
            return
        new = (stock.is_core(filament), stock.explicit_min_g(filament))
        old = self._known.get(fid)
        own = self.spoolman.consume_filament_mark(fid)
        if etype == "updated" and old is not None and old != new and own is None:
            label = stock.filament_label(filament)
            weight = stock.spool_net_weight(filament)
            if old[0] != new[0]:
                await self._history("stock", "core_on" if new[0] else "core_off",
                                    f"Stammsortiment {'an' if new[0] else 'aus'} (in Spoolman geändert)",
                                    fid=fid, label=label, source=logic.SOURCE_OTHER)
            if old[1] != new[1]:
                await self._history("stock", "min_changed",
                                    f"Mindestbestand {self._min_text(old[1], weight)} → "
                                    f"{self._min_text(new[1], weight)} (in Spoolman geändert)",
                                    fid=fid, label=label, source=logic.SOURCE_OTHER)
        self._known[fid] = new
        self.bus.publish("filament_changed", {"id": fid, "type": etype})
        self._schedule({fid})

    def _min_text(self, min_g: float | None, weight: float | None) -> str:
        if min_g is None:
            return f"Standard {stock.fmt_min(stock.default_min_g({'weight': weight}, self.settings.default_min_spools), weight)}"
        return stock.fmt_min(min_g, weight)

    # --- Aktionen aus der UI -------------------------------------------------------------------
    async def _entry(self, fid: int) -> dict | None:
        return (await self.entries()).get(fid)

    async def mark_ordered(self, fid: int, *, source: str = logic.SOURCE_TOOL) -> dict:
        async with self._lock:
            entry = await self._entry(fid)
            if entry is None:
                raise ReorderError(404, "Sorte nicht gefunden")
            row = await self._row(fid)
            if row["status"] != stock.STATUS_ORDERED:
                if not entry["live_low"]:
                    raise ReorderError(409, f"{entry['label']} ist nicht knapp (Bestand {entry['stock_label']}).")
                await self._close_message(row, "✓ In SpoolDesk als bestellt markiert.")
                await self._save(fid, status=stock.STATUS_ORDERED, ordered_at=self._clock(), snoozed=0)
                await self._history("reorder", "ordered", f"Als bestellt markiert ({entry['suggestion_label']})",
                                    fid=fid, label=entry["label"], source=source)
        return await self.status_of(fid)

    async def reopen(self, fid: int, *, source: str = logic.SOURCE_TOOL) -> dict:
        async with self._lock:
            row = await self._row(fid)
            if row["status"] != stock.STATUS_ORDERED:
                raise ReorderError(409, "Diese Sorte ist nicht als bestellt markiert.")
            entry = await self._entry(fid)
            low = entry is not None and entry["live_low"]
            await self._save(fid, status=stock.STATUS_LOW if low else stock.STATUS_OK, ordered_at=None, snoozed=0)
            await self._history("reorder", "reopened", "Bestellung zurückgenommen", fid=fid,
                                label=entry["label"] if entry else None, source=source)
        return await self.status_of(fid)

    async def status_of(self, fid: int) -> dict:
        items = await self.overview()
        return next((e for e in items if e["filament_id"] == fid), {})

    async def update_filament_settings(self, fid: int, *, core: Any = UNSET, min_g: Any = UNSET,
                                       extras: dict[str, Any] | None = None,
                                       source: str = logic.SOURCE_TOOL) -> dict:
        """Stammsortiment, Mindestbestand (g, None = Standard) und Filament-Extrafelder ändern (Merge)."""
        if fid == self._placeholder_id():
            raise ReorderError(400, "Das Platzhalter-Filament für Leerspulen hat keinen Bestand.")
        try:
            filament = await self.spoolman.get_filament(fid)
        except SpoolmanError as exc:
            if exc.status == 404:
                raise ReorderError(404, "Filament nicht in Spoolman gefunden") from None
            raise
        if logic.is_placeholder_filament(filament, self._placeholder_id()):
            raise ReorderError(400, "Das Platzhalter-Filament für Leerspulen hat keinen Bestand.")
        changes: dict[str, str | None] = {}
        if core is not UNSET:
            changes[stock.STAMMSORTIMENT_KEY] = logic.encode_extra(bool(core))
        if min_g is not UNSET:
            if min_g is not None and (not isinstance(min_g, (int, float)) or min_g < 0):
                raise ReorderError(400, "Mindestbestand muss eine Zahl ≥ 0 sein.")
            changes[stock.MINDESTBESTAND_KEY] = None if min_g is None else logic.encode_extra(float(min_g))
        if extras:
            fields = {f["key"]: f for f in await self.spoolman.fields("filament", fresh=True)}
            for key, value in extras.items():
                if key in stock.FILAMENT_INTERNAL_KEYS:
                    continue
                if key not in fields:
                    raise ReorderError(400, f"Unbekanntes Extrafeld: {key}")
                try:
                    changes[key] = stock.encode_field_value(fields[key], value)
                except stock.FieldValueError as exc:
                    raise ReorderError(400, str(exc)) from None
        before_extra = dict(filament.get("extra") or {})
        with self.spoolman.acting_as(source):
            updated = await self.spoolman.update_filament_extra(fid, raw_extra=changes, current=filament)
        after_extra = updated.get("extra") or {}
        label = stock.filament_label(updated)
        weight = stock.spool_net_weight(updated)
        if stock.is_core(filament) != stock.is_core(updated):
            on = stock.is_core(updated)
            await self._history("stock", "core_on" if on else "core_off", f"Stammsortiment {'an' if on else 'aus'}",
                                fid=fid, label=label, source=source)
        old_min, new_min = stock.explicit_min_g(filament), stock.explicit_min_g(updated)
        if old_min != new_min:
            await self._history("stock", "min_changed", f"Mindestbestand {self._min_text(old_min, weight)} → "
                                f"{self._min_text(new_min, weight)}", fid=fid, label=label, source=source)
        changed_extras = sorted(k for k in set(before_extra) | set(after_extra)
                                if k not in stock.FILAMENT_INTERNAL_KEYS and before_extra.get(k) != after_extra.get(k))
        if changed_extras:
            await self._history("stock", "extra_changed", "Extrafelder geändert: " + ", ".join(changed_extras),
                                fid=fid, label=label, source=source)
        self._known[fid] = (stock.is_core(updated), new_min)
        await self.recompute({fid})
        return updated

    # --- Antworten im Telegram-Bot -------------------------------------------------------------
    async def handle_callback(self, callback_id: str, token: str, code: str) -> bool:
        """Tipp auf eine Nachkauf-Meldung (Chat-ID ist schon geprüft). False = Token gehört nicht hierher."""
        tg = self.telegram
        row = await self.db.fetchone("SELECT * FROM reorder WHERE telegram_token = ?", (token,))
        if row is None or tg is None:
            return False
        action = ACTION_CODES.get(code)
        if action is None:
            await tg.answer_callback(callback_id, "Unbekannte Frage")
            return True
        if self._clock() - (row["prompt_created"] or 0) > PROMPT_TTL_S:
            await self._close_message(row, "⌛ Meldung abgelaufen (älter als 7 Tage) – beim nächsten Wiegen melde "
                                           "ich mich wieder.")
            await self._save(row["filament_id"], snoozed=1)
            await tg.answer_callback(callback_id, "Meldung abgelaufen")
            return True
        fid = row["filament_id"]
        async with self._lock:
            row = await self.db.fetchone("SELECT * FROM reorder WHERE filament_id = ?", (fid,))
            if row is None or row["telegram_token"] != token:
                await tg.answer_callback(callback_id, "Diese Meldung ist schon erledigt")
                return True
            try:
                text, short = await self._apply(row, action)
            except SpoolmanError as exc:
                log.warning("Telegram: Spoolman-Fehler bei Nachkauf-Antwort zu Filament %s: %s", fid, exc)
                await tg.answer_callback(callback_id, "Spoolman nicht erreichbar – später nochmal tippen")
                return True
            await self._save(fid, telegram_token=None)
        await tg.edit_message(row["chat_id"], row["message_id"], f"{row['text']}\n\n{text}")
        await tg.answer_callback(callback_id, short)
        self.decorate(await self.entries(), await self.rows())
        return True

    async def _apply(self, row: dict, action: str) -> tuple[str, str]:
        fid = row["filament_id"]
        entry = await self._entry(fid)
        if entry is None:
            return "Sorte gibt es in Spoolman nicht mehr – nichts geändert.", "Sorte fehlt"
        if not entry["core"]:
            return "Sorte ist nicht (mehr) im Stammsortiment – nichts geändert.", "Nicht im Stammsortiment"
        if not entry["live_low"]:
            return (f"Inzwischen {entry['stock_label']} – Mindestbestand erreicht, nichts geändert.",
                    "Nicht mehr knapp")
        source = logic.SOURCE_TELEGRAM
        if action == ACTION_ORDERED:
            if row["status"] == stock.STATUS_ORDERED:
                return "Ist bereits als bestellt markiert.", "Schon bestellt"
            await self._save(fid, status=stock.STATUS_ORDERED, ordered_at=self._clock(), snoozed=0)
            await self._history("reorder", "ordered", f"Als bestellt markiert ({entry['suggestion_label']})",
                                fid=fid, label=entry["label"], source=source)
            return "✓ Als bestellt markiert – keine weiteren Meldungen, bis eine neue Spule angelegt ist.", "Bestellt"
        if action == ACTION_LATER:
            await self._save(fid, snoozed=1)
            await self._history("reorder", "later", "Nachkauf: später erinnern", fid=fid, label=entry["label"],
                                source=source)
            return "Okay, später – ich melde mich beim nächsten Wiegen einer Spule dieser Sorte wieder.", "Später"
        with self.spoolman.acting_as(source):
            await self.spoolman.update_filament_extra(fid, {stock.STAMMSORTIMENT_KEY: False})
        self._known[fid] = (False, self._known.get(fid, (True, None))[1])
        await self._save(fid, status=stock.STATUS_OK, snoozed=0, ordered_at=None)
        await self._history("stock", "core_off", "Stammsortiment aus (Nicht mehr nachkaufen)", fid=fid,
                            label=entry["label"], source=source)
        return "✓ Nicht mehr im Stammsortiment – keine Nachkauf-Meldungen mehr für diese Sorte.", "Nicht mehr nachkaufen"
