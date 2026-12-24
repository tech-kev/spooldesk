"""Inventur – reine Logik ohne I/O: eingefrorener Vorher-Stand, Messungserkennung, Berechnung der drei
Optionen, Markierungen, PATCH-Payloads, Auswertung und Bericht.

Verhalten von Spoolman 0.22.1 (database/spool.py), auf dem die Rechnung aufbaut:
- measure: Restgewicht = Brutto − Leergewicht (spool.spool_weight, sonst filament.spool_weight).
  Ist Brutto > Startgewicht + Leergewicht, setzt reset_initial_weight initial_weight = Brutto − Leergewicht
  und used_weight = 0 (ohne last_used zu ändern); sonst setzt use_weight last_used (und ggf. first_used).
- PATCH /spool/{id}: initial_weight, first_used und last_used dürfen null sein (nullable, setattr);
  used_weight ist NOT NULL. used_weight und initial_weight werden direkt gesetzt → reihenfolgeunabhängig.
"""

from __future__ import annotations

import time
from datetime import datetime
from typing import Any

from . import logic

CHOICE_MINUS_BAG = "minus_bag"
CHOICE_RAW = "raw"
CHOICE_BEFORE = "before"
CHOICES = (CHOICE_MINUS_BAG, CHOICE_RAW, CHOICE_BEFORE)
CHOICE_LABELS = {
    CHOICE_MINUS_BAG: "Messung − Beutel",
    CHOICE_RAW: "Messung ohne Abzug",
    CHOICE_BEFORE: "Wert vor Inventur",
}

# Messung der SpoolDesk-Waage: steht nur in der Inventur, Spoolman wurde nicht verändert
METHOD_DIRECT = "direct"

STATE_OPEN = "open"
STATE_WEIGHED = "weighed"
STATE_CONFIRMED = "confirmed"
STATE_ARCHIVED = "archived"  # während des Erfassens per Button archiviert (sofort in Spoolman)

EVENT_EMPTY_TAG = "empty_tag"
EVENT_UNKNOWN_TAG = "unknown_tag"
EVENT_ARCHIVED_SPOOL = "archived_spool"
EVENT_UNKNOWN_SPOOL = "unknown_spool"
EVENT_LABELS = {
    EVENT_EMPTY_TAG: "Leerer/unlesbarer Tag",
    EVENT_UNKNOWN_TAG: "Unbekannter Tag (keiner Spule zugeordnet)",
    EVENT_ARCHIVED_SPOOL: "Tag einer archivierten Spule",
    EVENT_UNKNOWN_SPOOL: "Tag einer nicht existierenden Spule",
}

DEFAULT_THRESHOLD = 20.0
WEIGHT_FIELDS = ("remaining_weight", "used_weight", "initial_weight")


def _num(value: Any) -> float | None:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


# ---------------------------------------------------------------------------
# Vorher-Stand
# ---------------------------------------------------------------------------

def effective_spool_weight(spool: dict) -> float | None:
    """Leergewicht wie Spoolman measure: spool.spool_weight, sonst filament.spool_weight (0 zählt als leer)."""
    own = _num(spool.get("spool_weight"))
    if own:
        return own
    return _num((spool.get("filament") or {}).get("spool_weight"))


def snapshot_before(spool: dict) -> dict:
    """Friert den für die Inventur relevanten Stand einer Spule ein."""
    summary = logic.summarize(spool)
    filament = spool.get("filament") or {}
    return {
        "initial_weight": _num(spool.get("initial_weight")),
        "used_weight": _num(spool.get("used_weight")) or 0.0,
        "remaining_weight": _num(spool.get("remaining_weight")),
        "spool_weight": effective_spool_weight(spool),
        "filament_weight": _num(filament.get("weight")),
        "first_used": spool.get("first_used"),
        "last_used": spool.get("last_used"),
        "location": spool.get("location") or "",
        "number": summary["number"],
        "verpackt": summary["packed"],
        "label": logic.label_of(spool),
        "vendor": summary["vendor"],
        "material": summary["material"],
        "name": summary["name"],
        "color_hex": summary["color_hex"],
        "color_hexes": summary["color_hexes"],
    }


def start_weight(before: dict) -> float:
    """Startgewicht vor Inventur: initial_weight an der Spule, sonst Filamentgewicht."""
    return _num(before.get("initial_weight")) or _num(before.get("filament_weight")) or 0.0


def before_remaining(before: dict) -> float:
    remaining = _num(before.get("remaining_weight"))
    if remaining is not None:
        return remaining
    return max(start_weight(before) - (_num(before.get("used_weight")) or 0.0), 0.0)


# ---------------------------------------------------------------------------
# Messungserkennung
# ---------------------------------------------------------------------------

def is_measurement(before: dict | None, after: dict | None) -> bool:
    """Hat sich durch ein Spoolman-Event ein Gewicht geändert?

    Zusätzlich zu remaining/used/initial zählt eine Änderung von last_used: measure setzt sie immer
    (außer im reset_initial_weight-Fall, der dafür initial_weight ändert). So wird auch ein erneutes
    Auflegen mit exakt gleichem Gewicht erkannt.
    """
    if not before or not after:
        return False
    for key in WEIGHT_FIELDS:
        a, b = _num(before.get(key)), _num(after.get(key))
        if a is None and b is None:
            continue
        if a is None or b is None or abs(a - b) > 0.001:
            return True
    return before.get("last_used") != after.get("last_used") and after.get("last_used") is not None


def weight_changed(before: dict | None, after: dict | None) -> bool:
    if not before or not after:
        return False
    for key in WEIGHT_FIELDS:
        a, b = _num(before.get(key)), _num(after.get(key))
        if (a is None) != (b is None) or (a is not None and abs(a - b) > 0.001):
            return True
    return False


def initial_was_reset(before: dict, after: dict) -> bool:
    """reset_initial_weight hat initial_weight verändert (Brutto > Startgewicht + Leergewicht)."""
    a, b = _num(before.get("initial_weight")), _num(after.get("initial_weight"))
    return b is not None and (a is None or abs(a - b) > 0.001)


# ---------------------------------------------------------------------------
# Berechnung
# ---------------------------------------------------------------------------

def default_choice(before: dict) -> str:
    """Verpackte Spulen: gewogen wurde der Karton → Wert vor Inventur; sonst Messung − Beutel."""
    return CHOICE_BEFORE if before.get("verpackt") else CHOICE_MINUS_BAG


def effective_choice(item: dict) -> str:
    choice = item.get("choice")
    return choice if choice in CHOICES else default_choice(item["before"])


def _clamp(value: float, upper: float) -> float:
    return max(0.0, min(value, upper))


def unclamped_result(before: dict, measured: float | None, choice: str, bag: float) -> float:
    if choice == CHOICE_BEFORE or measured is None:
        return before_remaining(before)
    if choice == CHOICE_RAW:
        return measured
    return measured - (bag or 0.0)


def result_remaining(before: dict, measured: float | None, choice: str, bag: float) -> float:
    """Restgewicht nach Übernahme. Messwerte werden auf [0, Startgewicht vorher] begrenzt."""
    value = unclamped_result(before, measured, choice, bag)
    if choice == CHOICE_BEFORE or measured is None:
        return value
    return _clamp(value, start_weight(before))


def heavier_than_start(before: dict, measured: float | None, choice: str, bag: float) -> bool:
    if choice == CHOICE_BEFORE or measured is None:
        return False
    return unclamped_result(before, measured, choice, bag) > start_weight(before) + 0.001


def patch_payload(before: dict, measured: float | None, choice: str, bag: float) -> dict:
    """Absolute Werte für PATCH /spool/{id} (kein remaining_weight → reihenfolgeunabhängig)."""
    payload = {
        "initial_weight": before.get("initial_weight"),
        "first_used": before.get("first_used"),
        "last_used": before.get("last_used"),
    }
    if choice == CHOICE_BEFORE or measured is None:
        payload["used_weight"] = round(_num(before.get("used_weight")) or 0.0, 2)
    else:
        rest = result_remaining(before, measured, choice, bag)
        payload["used_weight"] = round(max(start_weight(before) - rest, 0.0), 2)
    return payload


def reset_payload(before: dict) -> dict:
    """Payload zum Zurücksetzen auf den Stand vor der Inventur."""
    return patch_payload(before, None, CHOICE_BEFORE, 0.0)


def is_changed_elsewhere(item: dict, current: dict | None) -> bool:
    """Wurde die Spule nach der Messung anderweitig (nicht von der Waage) verändert?"""
    if item.get("changed_elsewhere"):
        return True
    if item.get("state") != STATE_WEIGHED or current is None or item.get("measured_remaining") is None:
        return False
    now = _num(current.get("remaining_weight"))
    expected = before_remaining(item["before"]) if item.get("method") == METHOD_DIRECT else float(item["measured_remaining"])
    return now is not None and abs(now - expected) > 0.5


# ---------------------------------------------------------------------------
# Auswertung
# ---------------------------------------------------------------------------

def evaluate(items: list[dict], events: list[dict], bag: float, threshold: float,
             current: dict[int, dict | None] | None = None) -> dict:
    """Baut die komplette Auswertung. ``current``: aktueller Spoolman-Stand je spool_id (None = gelöscht)."""
    current = current or {}
    bag = float(bag or 0.0)
    threshold = float(threshold if threshold is not None else DEFAULT_THRESHOLD)
    rows, confirmed, missing, archived_now = [], [], [], []
    counts = {c: 0 for c in CHOICES}
    sum_before = sum_after = 0.0
    archive_count = 0

    for item in sorted(items, key=lambda i: (i["before"].get("number") is None, i["before"].get("number") or 0,
                                              i["spool_id"])):
        before = item["before"]
        prev = before_remaining(before)
        sum_before += prev
        base = {"spool_id": item["spool_id"], "number": before.get("number"), "label": before.get("label"),
                "vendor": before.get("vendor"), "material": before.get("material"), "name": before.get("name"),
                "color_hex": before.get("color_hex"), "color_hexes": before.get("color_hexes") or [],
                "verpackt": before.get("verpackt"), "before_remaining": prev, "start_weight": start_weight(before)}
        if item["state"] == STATE_WEIGHED:
            measured = float(item["measured_remaining"])
            choice = effective_choice(item)
            result = result_remaining(before, measured, choice, bag)
            minus_bag = measured - bag
            counts[choice] += 1
            sum_after += result
            rows.append({
                **base, "measured": measured, "minus_bag": minus_bag, "delta": minus_bag - prev,
                "choice": choice, "default_choice": default_choice(before), "result": result,
                "heavier_than_start": heavier_than_start(before, measured, choice, bag),
                "changed_elsewhere": is_changed_elsewhere(item, current.get(item["spool_id"])),
                "initial_was_reset": bool(item.get("initial_was_reset")),
                "deviates": abs(minus_bag - prev) > threshold,
                "apply_status": item.get("apply_status"), "apply_error": item.get("apply_error"),
            })
        elif item["state"] == STATE_CONFIRMED:
            confirmed.append(base)
            sum_after += prev
        elif item["state"] == STATE_ARCHIVED:
            archived_now.append(base)  # bereits archiviert → nachher 0 g, beim Übernehmen nicht mehr angefasst
        else:
            archive = bool(item.get("archive", True))
            missing.append({**base, "archive": archive, "apply_status": item.get("apply_status"),
                            "apply_error": item.get("apply_error")})
            if archive:
                archive_count += 1
            else:
                sum_after += prev

    unknown = [e for e in events if e["kind"] in (EVENT_EMPTY_TAG, EVENT_UNKNOWN_TAG, EVENT_UNKNOWN_SPOOL)]
    archived_found = [e for e in events if e["kind"] == EVENT_ARCHIVED_SPOOL]
    return {
        "bag_weight": bag, "threshold": threshold, "rows": rows, "confirmed": confirmed, "missing": missing,
        "archived_now": archived_now,
        "unknown_tags": unknown, "archived_found": _dedupe_events(archived_found),
        "counts": counts, "archive_count": archive_count,
        "sum_before": round(sum_before, 1), "sum_after": round(sum_after, 1),
    }


def _dedupe_events(events: list[dict]) -> list[dict]:
    seen, out = set(), []
    for e in events:
        key = e.get("sm_id")
        if key in seen:
            continue
        seen.add(key)
        out.append(e)
    return out


def summary_text(evaluation: dict) -> str:
    c = evaluation["counts"]
    parts = [f"{c[CHOICE_MINUS_BAG]} {CHOICE_LABELS[CHOICE_MINUS_BAG]}",
             f"{c[CHOICE_BEFORE]} vor Inventur",
             f"{c[CHOICE_RAW]} ohne Abzug",
             f"{evaluation['archive_count']} archivieren"]
    return ", ".join(parts)


def _fmt_g(value: float | None) -> str:
    return "–" if value is None else f"{value:.0f} g"


def _fmt_ts(ts: float | None) -> str:
    return datetime.fromtimestamp(ts).strftime("%d.%m.%Y %H:%M") if ts else "–"


def build_report(inventory: dict, evaluation: dict) -> str:
    """Kopierbarer Text-Bericht."""
    ev = evaluation
    lines = [
        f"Inventur #{inventory['id']} – {_fmt_ts(inventory.get('started'))} bis {_fmt_ts(inventory.get('finished') or time.time())}",
        f"Beutelgewicht: {ev['bag_weight']:.0f} g · Schwelle: {ev['threshold']:.0f} g",
        f"Gewogen: {len(ev['rows'])} · nur bestätigt: {len(ev['confirmed'])} · fehlend: {len(ev['missing'])}"
        f" · Probleme: {len(ev['unknown_tags']) + len(ev['archived_found'])}",
        f"Übernahme: {summary_text(ev)}",
        f"Restgewicht gesamt: {ev['sum_before']:.0f} g → {ev['sum_after']:.0f} g",
        "",
        "Gewogen (Nr | vorher | gemessen | Ergebnis | Option):",
    ]
    for r in ev["rows"]:
        flags = []
        if r["heavier_than_start"]:
            flags.append("schwerer als Startgewicht")
        if r["changed_elsewhere"]:
            flags.append("anderweitig geändert")
        if r["initial_was_reset"]:
            flags.append("Startgewicht von Spoolman zurückgesetzt")
        status = ""
        if r.get("apply_status") == "error":
            status = f" FEHLER: {r.get('apply_error')}"
        lines.append(f"  #{r['number'] or '–'} {r['label']} | {_fmt_g(r['before_remaining'])} | {_fmt_g(r['measured'])}"
                     f" | {_fmt_g(r['result'])} | {CHOICE_LABELS[r['choice']]}"
                     + (f" ({', '.join(flags)})" if flags else "") + status)
    if ev["confirmed"]:
        lines += ["", "Nur bestätigt (ohne Gewicht):"]
        lines += [f"  #{r['number'] or '–'} {r['label']}" for r in ev["confirmed"]]
    if ev.get("archived_now"):
        lines += ["", "Während der Inventur archiviert:"]
        lines += [f"  #{r['number'] or '–'} {r['label']} ({_fmt_g(r['before_remaining'])} vorher)"
                  for r in ev["archived_now"]]
    if ev["missing"]:
        lines += ["", "Fehlend:"]
        for r in ev["missing"]:
            action = "archiviert" if r["archive"] else "unverändert"
            if r.get("apply_status") == "error":
                action = f"FEHLER: {r.get('apply_error')}"
            lines.append(f"  #{r['number'] or '–'} {r['label']} – {action}")
    if ev["unknown_tags"] or ev["archived_found"]:
        lines += ["", "Probleme:"]
        for e in ev["unknown_tags"] + ev["archived_found"]:
            lines.append(f"  {_fmt_ts(e.get('ts'))} {EVENT_LABELS.get(e['kind'], e['kind'])}"
                         + (f" (sm_id {e['sm_id']})" if e.get("sm_id") else "")
                         + (f" – {e['label']}" if e.get("label") else ""))
    return "\n".join(lines)
