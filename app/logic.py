"""Reine Logik ohne I/O: Extra-Felder, Status, Nummernvergabe, Diffs, Quellen-Heuristik."""

from __future__ import annotations

import json
import time
from typing import Any

VERPACKT_KEY = "verpackt"
NFC_KEY = "nfc_id"
REFILL_KEY = "refill"
LEERSPULE_KEY = "leerspule"
SPULENTYP_KEY = "spulentyp"

# Spulentyp einer (Leer-)Spule: ABS/ASA-Spulen dürfen nur für ABS/ASA-Refills verwendet werden
REEL_STANDARD = "standard"
REEL_ABS_ASA = "abs_asa"
REEL_TYPES = (REEL_STANDARD, REEL_ABS_ASA)
REEL_TYPE_LABELS = {REEL_STANDARD: "Standard", REEL_ABS_ASA: "ABS/ASA"}
REEL_MATERIAL_PREFIXES = ("ABS", "ASA")

# Platzhalter-Filament für leer gekaufte Spulen (Spoolman verlangt eine filament_id)
PLACEHOLDER_FILAMENT_NAME = "Leerspule (SpoolDesk)"

STATE_UNLABELED = "unbeschriftet"
STATE_PACKED = "verpackt"
STATE_IN_USE = "im_einsatz"
STATE_EMPTY = "leer"

STATE_LABELS = {
    STATE_UNLABELED: "Unbeschriftet",
    STATE_PACKED: "Verpackt",
    STATE_IN_USE: "Im Einsatz",
    STATE_EMPTY: "Leer",
}

SOURCE_SCALE = "scale"
SOURCE_TOOL = "tool"
SOURCE_OTHER = "other"
SOURCE_SYSTEM = "system"
SOURCE_TELEGRAM = "telegram"

# Fenster, in dem eine Spoolman-Änderung der Waage zugeordnet wird, nachdem sie die Spule gelesen hat
SCALE_WINDOW_S = 30.0
# FilaMan 2.0.10 schickt das Gewicht oft VOR der Tag-Meldung: Nach dem Lesen wartet die RFID-Task 3 s
# (vTaskDelay in scanRfidTask), bevor sie nfcData sendet, die Hauptschleife misst aber sofort. Eine
# Gewichtsänderung ohne vorherigen Tag gilt deshalb nachträglich als Waage, wenn der Tag binnen dieser Zeit folgt.
LATE_READ_WINDOW_S = 20.0
# Fenster, in dem eine Spoolman-Änderung einer eigenen Tool-Aktion zugeordnet wird
TOOL_WINDOW_S = 10.0


# ---------------------------------------------------------------------------
# Extra-Felder (Spoolman speichert jeden Wert als JSON-kodierten String)
# ---------------------------------------------------------------------------

def encode_extra(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False)


def decode_extra(raw: str | None) -> Any:
    if raw is None:
        return None
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return raw


def merge_extra(current: dict[str, str] | None, updates: dict[str, Any] | None = None,
                *, raw_updates: dict[str, str] | None = None,
                fallback: dict[str, str] | None = None) -> dict[str, str]:
    """Führt Extra-Felder zusammen und liefert das komplette, zu schreibende Dict.

    - ``current``: aktueller Stand aus Spoolman (bereits JSON-kodierte Strings)
    - ``fallback``: früherer Stand; Keys, die in ``current`` fehlen (z. B. weil ein anderer
      Client sie per PATCH gelöscht hat), werden daraus wiederhergestellt
    - ``updates``: neue Werte als Python-Objekte (werden JSON-kodiert)
    - ``raw_updates``: neue Werte, die bereits JSON-kodiert sind
    """
    merged: dict[str, str] = dict(fallback or {})
    merged.update(current or {})
    if raw_updates:
        merged.update(raw_updates)
    if updates:
        merged.update({k: encode_extra(v) for k, v in updates.items()})
    return merged


def is_packed(spool: dict) -> bool:
    return decode_extra((spool.get("extra") or {}).get(VERPACKT_KEY)) is True


def has_packed_flag(spool: dict) -> bool:
    return VERPACKT_KEY in (spool.get("extra") or {})


def nfc_id(spool: dict) -> str:
    value = decode_extra((spool.get("extra") or {}).get(NFC_KEY))
    return value if isinstance(value, str) else ""


def refill_of(spool: dict) -> bool | None:
    """True = Refill, False = mit Spule, None = unbekannt (Altbestand ohne Feld)."""
    value = decode_extra((spool.get("extra") or {}).get(REFILL_KEY))
    return value if isinstance(value, bool) else None


def has_empty_reel_flag(spool: dict) -> bool:
    return decode_extra((spool.get("extra") or {}).get(LEERSPULE_KEY)) is True


def reel_type_for_material(material: str | None) -> str:
    """ABS, ABS-GF, ASA Aero … → "abs_asa", alles andere "standard"."""
    text = (material or "").strip().upper()
    return REEL_ABS_ASA if text.startswith(REEL_MATERIAL_PREFIXES) else REEL_STANDARD


def reel_type_of(spool: dict) -> str:
    """Spulentyp aus extra.spulentyp, sonst aus dem Material des Filaments abgeleitet."""
    value = decode_extra((spool.get("extra") or {}).get(SPULENTYP_KEY))
    if value in REEL_TYPES:
        return value
    return reel_type_for_material((spool.get("filament") or {}).get("material"))


def is_placeholder_filament(filament: dict | None, placeholder_id: int | None = None) -> bool:
    if not filament:
        return False
    if placeholder_id is not None and filament.get("id") == placeholder_id:
        return True
    return filament.get("name") == PLACEHOLDER_FILAMENT_NAME and not filament.get("vendor")


# ---------------------------------------------------------------------------
# Nummern & Zustand
# ---------------------------------------------------------------------------

def parse_number(location: str | None) -> int | None:
    """Gibt die Spulennummer zurück, wenn location eine positive Ganzzahl ist."""
    if location is None:
        return None
    text = str(location).strip()
    if not text.isdigit():
        return None
    number = int(text)
    return number if number > 0 else None


def spool_state(spool: dict) -> str:
    """Beschriftet ist eine Spule erst mit Nummer UND NFC-Tag – vorher bleibt sie "Unbeschriftet"."""
    if spool.get("archived"):
        return STATE_EMPTY
    if parse_number(spool.get("location")) is None or not nfc_id(spool):
        return STATE_UNLABELED
    return STATE_PACKED if is_packed(spool) else STATE_IN_USE


def needs_tag(spool: dict) -> bool:
    """Nummer vergeben, aber (noch) kein Tag geschrieben."""
    return (not spool.get("archived") and parse_number(spool.get("location")) is not None
            and not nfc_id(spool))


def used_numbers(spools: list[dict], exclude_id: int | None = None) -> set[int]:
    numbers = set()
    for spool in spools:
        if spool.get("archived") or spool.get("id") == exclude_id:
            continue
        number = parse_number(spool.get("location"))
        if number is not None:
            numbers.add(number)
    return numbers


def free_empty_reels(spools: list[dict]) -> dict[int, dict]:
    """Freie Leerspulen je Nummer: archiviert, leerspule=true, gültige Nummer und keine aktive Spule mit dieser
    Nummer. Haben mehrere archivierte Spulen dieselbe Nummer, zählt die mit der höchsten ID."""
    used = used_numbers(spools)
    reels: dict[int, dict] = {}
    for spool in spools:
        if not spool.get("archived") or not has_empty_reel_flag(spool):
            continue
        number = parse_number(spool.get("location"))
        if number is None or number in used:
            continue
        if number not in reels or (spool.get("id") or 0) > (reels[number].get("id") or 0):
            reels[number] = spool
    return reels


def empty_reel_list(spools: list[dict], reels: dict[int, dict] | None = None) -> list[dict]:
    """Freie Leerspulen kompakt für API/UI, nach Nummer sortiert."""
    reels = free_empty_reels(spools) if reels is None else reels
    out = []
    for number in sorted(reels):
        reel_type = reel_type_of(reels[number])
        out.append({"number": number, "reel_type": reel_type, "reel_type_label": REEL_TYPE_LABELS[reel_type],
                    "spool_id": reels[number].get("id")})
    return out


def next_free_number(spools: list[dict]) -> int:
    """Nächste normale Nummer: kleinste positive Ganzzahl, die weder eine nicht-archivierte Spule noch eine
    freie Leerspule hat.

    Gibt es keine Lücke, ergibt das automatisch "höchste belegte Nummer + 1".
    Verpackte Spulen zählen als belegt, archivierte nur, wenn sie eine freie Leerspule sind.
    """
    used = used_numbers(spools) | set(free_empty_reels(spools))
    candidate = 1
    while candidate in used:
        candidate += 1
    return candidate


def suggest_number(spools: list[dict], spool: dict) -> dict:
    """Nummernvorschlag für eine Spule.

    - Refill: kleinste freie Leerspule mit passendem Spulentyp, sonst nächste normale Nummer + Warnung
    - mit Spule: nächste normale Nummer
    - refill unbekannt: nächste normale Nummer, ``refill_unknown`` → die UI fragt vorher nach
    """
    normal = next_free_number(spools)
    refill = refill_of(spool)
    reel_type = reel_type_of(spool)
    result = {"number": normal, "empty_reel": False, "warning": None, "refill": refill,
              "refill_unknown": refill is None, "reel_type": reel_type,
              "reel_type_label": REEL_TYPE_LABELS[reel_type]}
    if refill is not True:
        return result
    matching = sorted(n for n, reel in free_empty_reels(spools).items() if reel_type_of(reel) == reel_type)
    if matching:
        result.update(number=matching[0], empty_reel=True)
    else:
        result["warning"] = f"Keine freie Leerspule (Typ {REEL_TYPE_LABELS[reel_type]}) – Nummer {normal} ist neu"
    return result


def empty_reel_mismatch(reel: dict, number: int, spool: dict) -> str | None:
    """Darf ``spool`` die Nummer der freien Leerspule ``reel`` bekommen? None = ja, sonst die Fehlermeldung."""
    reel_type = reel_type_of(reel)
    label = REEL_TYPE_LABELS[reel_type]
    only = "nur für ABS/ASA-Refills" if reel_type == REEL_ABS_ASA else "nur für Refills (kein ABS/ASA)"
    refill = refill_of(spool)
    if refill is None:
        return f"Nr. {number} ist eine {label}-Leerspule – bitte erst angeben: Refill oder mit Spule?"
    if refill is False:
        return f"Nr. {number} ist eine {label}-Leerspule, {only} – diese Spule ist kein Refill"
    if reel_type_of(spool) != reel_type:
        return f"Nr. {number} ist eine {label}-Leerspule, {only}"
    return None


def find_number_conflict(spools: list[dict], number: int, exclude_id: int | None = None) -> dict | None:
    for spool in spools:
        if spool.get("archived") or spool.get("id") == exclude_id:
            continue
        if parse_number(spool.get("location")) == number:
            return spool
    return None


def color_of(filament: dict) -> tuple[str | None, list[str]]:
    single = filament.get("color_hex")
    multi = [c.strip() for c in (filament.get("multi_color_hexes") or "").split(",") if c.strip()]
    if not single and multi:
        single = multi[0]
    return (single.lstrip("#").upper() if single else None), [c.lstrip("#").upper() for c in multi]


def summarize(spool: dict, *, free_reel_ids: set[int] | None = None, placeholder_id: int | None = None) -> dict:
    """Kompakte, UI-taugliche Sicht auf eine Spoolman-Spule.

    ``free_reel_ids``: IDs der freien Leerspulen (siehe free_empty_reels) – ohne Angabe gilt keine als frei.
    """
    filament = spool.get("filament") or {}
    vendor = filament.get("vendor") or {}
    color, colors = color_of(filament)
    state = spool_state(spool)
    missing_tag = needs_tag(spool)
    location = spool.get("location") or ""
    reel_free = bool(free_reel_ids) and spool.get("id") in free_reel_ids
    reel_type = reel_type_of(spool)
    if reel_free:
        state_label = "Leerspule"
    elif missing_tag:
        state_label = "Tag fehlt"
    else:
        state_label = STATE_LABELS[state]
    return {
        "id": spool.get("id"),
        "number": parse_number(location),
        "location": location,
        "location_invalid": bool(location.strip()) and parse_number(location) is None,
        "state": state,
        "state_label": state_label,
        "refill": refill_of(spool),
        "leerspule": has_empty_reel_flag(spool),
        "spulentyp": reel_type,
        "spulentyp_label": REEL_TYPE_LABELS[reel_type],
        "is_empty_reel_free": reel_free,
        "placeholder": is_placeholder_filament(filament, placeholder_id),
        "needs_tag": missing_tag,
        "packed": is_packed(spool),
        "has_packed_flag": has_packed_flag(spool),
        "archived": bool(spool.get("archived")),
        "vendor": vendor.get("name") or "",
        "material": filament.get("material") or "",
        "name": filament.get("name") or "",
        "filament_id": filament.get("id"),
        "color_hex": color,
        "color_hexes": colors,
        "remaining_weight": spool.get("remaining_weight"),
        "initial_weight": spool.get("initial_weight"),
        "used_weight": spool.get("used_weight"),
        "nfc_id": nfc_id(spool),
        "price": spool.get("price"),
        "registered": spool.get("registered"),
        "first_used": spool.get("first_used"),
        "last_used": spool.get("last_used"),
        "comment": spool.get("comment") or "",
        "lot_nr": spool.get("lot_nr") or "",
        "extra": {k: decode_extra(v) for k, v in (spool.get("extra") or {}).items()},
    }


def label_of(spool: dict) -> str:
    s = summarize(spool)
    material, name = s["material"], s["name"]
    if material and name.lower().startswith(material.lower()):
        material = ""
    parts = [s["vendor"], material, name]
    return " ".join(p for p in parts if p).strip() or f"Spule {s['id']}"


# ---------------------------------------------------------------------------
# History-Diff
# ---------------------------------------------------------------------------

TRACKED_FIELDS = ("remaining_weight", "location", "verpackt", "archived", "nfc_id", "leerspule")
# Felder, deren Änderung als "sonstige Änderung" vermerkt wird (abgeleitete Werte wie used_length nicht)
OTHER_FIELDS = ("comment", "price", "lot_nr", "initial_weight", "spool_weight", "filament")


def _tracked_values(spool: dict | None) -> dict[str, Any]:
    if not spool:
        return {}
    remaining = spool.get("remaining_weight")
    return {
        "remaining_weight": round(remaining, 1) if isinstance(remaining, (int, float)) else None,
        "location": spool.get("location") or "",
        "verpackt": is_packed(spool),
        "archived": bool(spool.get("archived")),
        "nfc_id": nfc_id(spool),
        "leerspule": has_empty_reel_flag(spool),
    }


def diff_spools(before: dict | None, after: dict | None) -> dict:
    """Vergleicht zwei Spulenstände.

    Ergebnis: {"fields": {feld: [vorher, nachher]}, "other": [sonstige geänderte Felder]}
    Bei unbekanntem Vorher-Stand ist "vorher" jeweils None.
    """
    old = _tracked_values(before)
    new = _tracked_values(after)
    fields: dict[str, list] = {}
    for key in TRACKED_FIELDS:
        a = old.get(key)
        b = new.get(key)
        if before is None:
            if after is not None:
                fields[key] = [None, b]
        elif after is None:
            fields[key] = [a, None]
        elif a != b:
            fields[key] = [a, b]
    other = []
    if before is not None and after is not None:
        for key in OTHER_FIELDS:
            va, vb = before.get(key), after.get(key)
            if key == "filament":
                va, vb = (va or {}).get("id"), (vb or {}).get("id")
            if va != vb:
                other.append(key)
    return {"fields": fields, "other": other}


def diff_is_empty(diff: dict) -> bool:
    return not diff["fields"] and not diff["other"]


# ---------------------------------------------------------------------------
# Quellen-Heuristik
# ---------------------------------------------------------------------------

class SourceTracker:
    """Ordnet Spoolman-Änderungen heuristisch einer Quelle zu.

    - "tool": das Tool hat die Änderung kurz vorher selbst ausgelöst
    - "telegram": wie "tool", aber über eine Antwort im Telegram-Bot ausgelöst (Marker mit eigener Quelle)
    - "scale": FilaMan hat dieselbe Spule in den letzten ~30 s gelesen bzw. schreibt gerade ihren Tag
    - "other": alles andere
    """

    def __init__(self, clock=time.monotonic) -> None:
        self._clock = clock
        self._scale_reads: dict[int, float] = {}
        self._tool_marks: dict[int, list[tuple[float, str]]] = {}
        self._write_jobs: set[int] = set()
        self._creates_pending = 0
        self._last_create = -1e9

    def begin_create(self) -> None:
        """Spoolman sendet das added-Event vor der HTTP-Antwort – die ID ist dann noch unbekannt."""
        self._creates_pending += 1
        self._last_create = self._clock()

    def end_create(self) -> None:
        self._creates_pending = max(0, self._creates_pending - 1)
        self._last_create = self._clock()

    def note_scale_read(self, spool_id: int) -> None:
        self._scale_reads[int(spool_id)] = self._clock()

    def mark_tool(self, spool_id: int, source: str = SOURCE_TOOL) -> None:
        self._tool_marks.setdefault(int(spool_id), []).append((self._clock(), source))

    def begin_write(self, spool_id: int) -> None:
        self._write_jobs.add(int(spool_id))

    def end_write(self, spool_id: int) -> None:
        self._write_jobs.discard(int(spool_id))
        # Gewicht, das FilaMan nach dem Schreiben sendet, soll ebenfalls als Waage gelten
        self._scale_reads[int(spool_id)] = self._clock()

    def determine(self, spool_id: int, diff: dict | None = None, *, added: bool = False) -> str:
        now = self._clock()
        spool_id = int(spool_id)
        if added and (self._creates_pending or now - self._last_create <= TOOL_WINDOW_S):
            return SOURCE_TOOL
        fields = (diff or {}).get("fields", {})
        # FilaMan setzt beim Schreiben selbst nfc_id
        if spool_id in self._write_jobs and "nfc_id" in fields:
            return SOURCE_SCALE
        marks = [m for m in self._tool_marks.get(spool_id, []) if now - m[0] <= TOOL_WINDOW_S]
        if marks:
            _, source = marks.pop(0)
            self._tool_marks[spool_id] = marks
            return source
        self._tool_marks.pop(spool_id, None)
        if spool_id in self._write_jobs:
            return SOURCE_SCALE
        read = self._scale_reads.get(spool_id)
        if read is not None and now - read <= SCALE_WINDOW_S:
            return SOURCE_SCALE
        return SOURCE_OTHER


# ---------------------------------------------------------------------------
# FilaMan-Payload
# ---------------------------------------------------------------------------

def nozzle_range(filament: dict) -> tuple[str, str]:
    """Temperaturbereich wie in FilaMans rfid.js (Default 175/275)."""
    raw = decode_extra((filament.get("extra") or {}).get("nozzle_temperature"))
    if isinstance(raw, list) and len(raw) >= 2 and all(isinstance(v, int) for v in raw[:2]):
        return str(raw[0]), str(raw[1])
    temp = filament.get("settings_extruder_temp")
    if isinstance(temp, int) and temp > 0:
        return str(temp - 10), str(temp + 10)
    return "175", "275"


def filaman_payload(spool: dict) -> dict:
    """Payload für {"type":"writeNfcTag","tagType":"spool",...} – identisch zu html/rfid.js."""
    filament = spool.get("filament") or {}
    color, _ = color_of(filament)
    min_temp, max_temp = nozzle_range(filament)
    return {
        "color_hex": color or "FFFFFF",
        "type": filament.get("material") or "",
        "min_temp": min_temp,
        "max_temp": max_temp,
        "brand": (filament.get("vendor") or {}).get("name") or "",
        "sm_id": str(spool["id"]),
    }
