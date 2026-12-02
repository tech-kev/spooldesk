"""Leerspulen: Nummernvergabe mit Spulentyp-Prüfung, leer gekaufte Spulen anlegen, Leerspulen auflösen.

Den Zustand speichert ausschließlich Spoolman (Extra-Felder ``leerspule`` und ``spulentyp`` an archivierten Spulen).
Für leer gekaufte Spulen legt SpoolDesk einmalig ein Platzhalter-Filament an, weil Spoolman für jede Spule eine
``filament_id`` verlangt; dessen ID steht in den Settings (``leerspule_filament_id``).
"""

from __future__ import annotations

import logging
from typing import Any

from .. import logic
from ..db import Database
from ..settings import Settings
from ..spoolman import SpoolmanClient, SpoolmanError

log = logging.getLogger(__name__)

SETTING_PLACEHOLDER = "leerspule_filament_id"


class ReelError(Exception):
    """Fachlicher Fehler mit HTTP-Status und optionalen Zusatzdaten für die UI."""

    def __init__(self, status: int, detail: str, **payload: Any) -> None:
        super().__init__(detail)
        self.status = status
        self.detail = detail
        self.payload = payload


def reel_view(reel: dict, number: int) -> dict:
    reel_type = logic.reel_type_of(reel)
    return {"number": number, "reel_type": reel_type, "reel_type_label": logic.REEL_TYPE_LABELS[reel_type],
            "spool_id": reel.get("id")}


class ReelService:
    def __init__(self, spoolman: SpoolmanClient, settings: Settings, db: Database) -> None:
        self.spoolman = spoolman
        self.settings = settings
        self.db = db

    # --- Platzhalter-Filament ------------------------------------------------------
    @property
    def placeholder_id(self) -> int | None:
        raw = self.settings.get(SETTING_PLACEHOLDER)
        return int(raw) if raw.isdigit() else None

    async def placeholder_filament_id(self) -> int:
        """ID des Platzhalter-Filaments; legt es an, falls es (noch) nicht in Spoolman existiert."""
        known = self.placeholder_id
        if known is not None:
            try:
                await self.spoolman.get_filament(known)
                return known
            except SpoolmanError as exc:
                if exc.status != 404:
                    raise
                log.info("Platzhalter-Filament #%s fehlt in Spoolman – wird neu angelegt", known)
        for filament in await self.spoolman.list_filaments():
            if logic.is_placeholder_filament(filament):
                await self.settings.update({SETTING_PLACEHOLDER: str(filament["id"])})
                return filament["id"]
        # Spoolman verlangt density > 0 und diameter > 0; kein Hersteller, kein Material, keine Farbe
        filament = await self.spoolman.create_filament(
            {"name": logic.PLACEHOLDER_FILAMENT_NAME, "density": 1.24, "diameter": 1.75})
        await self.settings.update({SETTING_PLACEHOLDER: str(filament["id"])})
        log.info("Platzhalter-Filament für Leerspulen angelegt (#%s)", filament["id"])
        return filament["id"]

    # --- Leerspule anlegen -----------------------------------------------------------
    async def create_empty_reel(self, number: int, reel_type: str) -> dict:
        """Leer gekaufte Spule anlegen: direkt archiviert, mit Nummer, leerspule=true und Spulentyp."""
        if reel_type not in logic.REEL_TYPES:
            raise ReelError(400, "Unbekannter Spulentyp")
        spools = await self.spoolman.list_spools(allow_archived=True)
        conflict = logic.find_number_conflict(spools, number)
        if conflict is not None:
            raise ReelError(409, f"Nr. {number} ist an eine aktive Spule vergeben ({logic.label_of(conflict)}).",
                            conflict=logic.summarize(conflict))
        reel = logic.free_empty_reels(spools).get(number)
        if reel is not None:
            label = logic.REEL_TYPE_LABELS[logic.reel_type_of(reel)]
            raise ReelError(409, f"Nr. {number} ist schon eine freie {label}-Leerspule.",
                            empty_reel=reel_view(reel, number))
        filament_id = await self.placeholder_filament_id()
        await self.spoolman.ensure_auto_fields([logic.LEERSPULE_KEY, logic.SPULENTYP_KEY])
        spool = await self.spoolman.create_spool({
            "filament_id": filament_id,
            "location": str(number),
            "initial_weight": 0,
            "archived": True,
            "extra": {logic.LEERSPULE_KEY: logic.encode_extra(True),
                      logic.SPULENTYP_KEY: logic.encode_extra(reel_type)},
        })
        log.info("Leerspule #%s (%s) angelegt (Spule %s)", number, reel_type, spool.get("id"))
        return spool

    # --- Nummer vergeben ---------------------------------------------------------------
    async def assign_number(self, spool_id: int, number: int, *, packed: bool | None = None,
                            archive_conflict: bool = False, dissolve_empty_reel: bool = False,
                            refill: bool | None = None) -> dict:
        spools = await self.spoolman.list_spools(allow_archived=True)
        target = next((s for s in spools if s["id"] == spool_id), None)
        if target is None:
            raise ReelError(404, "Spule nicht gefunden")
        if target.get("archived"):
            raise ReelError(400, "Archivierte Spulen bekommen keine Nummer.")
        if refill is not None and logic.refill_of(target) is not refill:
            target = await self.spoolman.update_spool(spool_id, extra={logic.REFILL_KEY: refill}, current=target)
            spools = [target if s["id"] == spool_id else s for s in spools]

        conflict = logic.find_number_conflict(spools, number, exclude_id=spool_id)
        if conflict is not None and not archive_conflict:
            raise ReelError(409, f"Nummer {number} ist bereits vergeben.", conflict=logic.summarize(conflict))
        reel = None if conflict is not None else logic.free_empty_reels(spools).get(number)
        if reel is not None:
            mismatch = logic.empty_reel_mismatch(reel, number, target)
            if mismatch and not dissolve_empty_reel:
                reason = "refill_unknown" if logic.refill_of(target) is None else (
                    "not_refill" if logic.refill_of(target) is False else "wrong_type")
                raise ReelError(409, mismatch, empty_reel=reel_view(reel, number), reason=reason)

        if conflict is not None:
            await self.spoolman.archive_spool(conflict["id"])  # normales Archivieren, Nummer wird frei
        extra = {logic.VERPACKT_KEY: packed} if packed is not None else None
        spool = await self.spoolman.update_spool(spool_id, extra=extra, fields={"location": str(number)},
                                                 current=target)
        took = None
        if reel is not None:
            await self._clear_reel_flags(spools, number)
            took = reel_view(reel, number)
            log.info("Spule %s übernimmt Leerspule #%s (alte Spule %s)", spool_id, number, reel.get("id"))
        return {"spool": spool, "archived_conflict": conflict["id"] if conflict else None, "took_empty_reel": took}

    async def _clear_reel_flags(self, spools: list[dict], number: int) -> list[int]:
        """leerspule=false an allen archivierten Spulen mit dieser Nummer."""
        cleared = []
        for spool in spools:
            if (spool.get("archived") and logic.has_empty_reel_flag(spool)
                    and logic.parse_number(spool.get("location")) == number):
                await self.spoolman.update_spool(spool["id"], extra={logic.LEERSPULE_KEY: False}, current=spool)
                cleared.append(spool["id"])
        return cleared

    async def set_refill(self, spool_id: int, refill: bool) -> dict:
        return await self.spoolman.update_spool(spool_id, extra={logic.REFILL_KEY: refill})

    # --- Leerspule auflösen ------------------------------------------------------------
    async def dissolve(self, spool_id: int) -> dict:
        """Leerspule kaputt/verschenkt: leerspule=false, die Nummer ist danach frei."""
        spools = await self.spoolman.list_spools(allow_archived=True)
        spool = next((s for s in spools if s["id"] == spool_id), None)
        if spool is None:
            raise ReelError(404, "Spule nicht gefunden")
        number = logic.parse_number(spool.get("location"))
        reels = logic.free_empty_reels(spools)
        if number is None or reels.get(number, {}).get("id") != spool_id:
            raise ReelError(409, "Diese Spule ist keine freie Leerspule.")
        cleared = await self._clear_reel_flags(spools, number)
        log.info("Leerspule #%s aufgelöst (Spulen %s)", number, cleared)
        return {"number": number, "cleared": cleared}

    # --- Übersicht ---------------------------------------------------------------------
    async def describe(self, spools: list[dict]) -> list[dict]:
        """Freie Leerspulen mit Typ, Herkunft und Archivierdatum (aus dem Verlauf)."""
        reels = logic.free_empty_reels(spools)
        since = await self.db.archived_since([r["id"] for r in reels.values()])
        out = []
        for item in logic.empty_reel_list(spools, reels):
            reel = reels[item["number"]]
            bought_empty = logic.is_placeholder_filament(reel.get("filament"), self.placeholder_id)
            out.append({**item, "since": since.get(reel["id"]),
                        "origin": "leer gekauft" if bought_empty else logic.label_of(reel),
                        "bought_empty": bought_empty})
        return out
