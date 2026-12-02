"""Bestand & Nachkauf: reine Funktionen ohne I/O (Bestand je Sorte, Mindestbestand, Bestellvorschlag, Texte,
Extra-Feld-Filter und -Werte).

- Sorte = Spoolman-Filament. Das Platzhalter-Filament "Leerspule (SpoolDesk)" zählt nie.
- Bestand = Summe ``remaining_weight`` aller nicht archivierten Spulen der Sorte (offen, verpackt, unbeschriftet).
  Fehlendes Restgewicht zählt als 0 und wird markiert.
- Umrechnung in Spulen über das Filament-Feld ``weight`` (Nettogewicht einer vollen Spule), nicht über
  ``spool_weight`` (Leergewicht). Ohne ``weight`` wird nur in Gramm gerechnet.
"""

from __future__ import annotations

import json
import math
from datetime import datetime
from typing import Any

from . import logic

STAMMSORTIMENT_KEY = "stammsortiment"
MINDESTBESTAND_KEY = "mindestbestand_g"
FILAMENT_INTERNAL_KEYS = (STAMMSORTIMENT_KEY, MINDESTBESTAND_KEY)

DEFAULT_MIN_SPOOLS = 1.0
FALLBACK_SPOOL_G = 1000.0  # Standard-Mindestbestand ohne ``weight``: 1000 g pro Spule

# Gespeicherter Nachkauf-Status (Tabelle reorder)
STATUS_OK = "ok"
STATUS_LOW = "low"
STATUS_ORDERED = "ordered"
# Nur Anzeige: Sorte ist nicht im Stammsortiment
STATUS_INACTIVE = "inactive"
STATUS_LABELS = {STATUS_OK: "ok", STATUS_LOW: "knapp", STATUS_ORDERED: "bestellt",
                 STATUS_INACTIVE: "nicht im Stammsortiment"}

CAT_OPEN = "open"
CAT_PACKED = "packed"
CAT_UNLABELED = "unlabeled"
CATEGORY_LABELS = {CAT_OPEN: "offen", CAT_PACKED: "verpackt", CAT_UNLABELED: "unbeschriftet"}


# ---------------------------------------------------------------------------
# Zahlen & Texte (deutsches Format)
# ---------------------------------------------------------------------------

def de_number(value: float, decimals: int = 0) -> str:
    """1500 → "1.500", 1.86 (1 Stelle) → "1,9"."""
    text = f"{value:,.{decimals}f}"
    return text.replace(",", "\0").replace(".", ",").replace("\0", ".")


def fmt_g(grams: float | None) -> str:
    return "? g" if grams is None else f"{de_number(round(grams))} g"


def spool_net_weight(filament: dict | None) -> float | None:
    """Nettogewicht einer vollen Spule (Filament-Feld ``weight``); None, wenn leer oder 0."""
    value = (filament or {}).get("weight")
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0 else None


def fmt_spools(grams: float, weight: float | None) -> str | None:
    """Gramm → "1,9 Spulen" (eine Nachkommastelle); ohne ``weight`` None."""
    if not weight:
        return None
    return f"{de_number(grams / weight, 1)} Spulen"


def fmt_stock(grams: float, weight: float | None) -> str:
    """"1.870 g (1,9 Spulen)" bzw. nur "1.870 g"."""
    spools = fmt_spools(grams, weight)
    return f"{fmt_g(grams)} ({spools})" if spools else fmt_g(grams)


def fmt_min(min_g: float, weight: float | None) -> str:
    """Mindestbestand immer als "1,5 Spulen (1.500 g)", ohne ``weight`` nur "1.500 g"."""
    spools = fmt_spools(min_g, weight)
    return f"{spools} ({fmt_g(min_g)})" if spools else fmt_g(min_g)


def fmt_count(n: int) -> str:
    return f"{n} Spule" if n == 1 else f"{n} Spulen"


# ---------------------------------------------------------------------------
# Filament-Extras: Stammsortiment & Mindestbestand
# ---------------------------------------------------------------------------

def decoded_extra(entity: dict | None) -> dict[str, Any]:
    return {k: logic.decode_extra(v) for k, v in ((entity or {}).get("extra") or {}).items()}


def is_core(filament: dict | None) -> bool:
    """Stammsortiment: nur ``true`` zählt; fehlt das Feld, ist die Sorte nicht im Stammsortiment."""
    return logic.decode_extra(((filament or {}).get("extra") or {}).get(STAMMSORTIMENT_KEY)) is True


def explicit_min_g(filament: dict | None) -> float | None:
    value = logic.decode_extra(((filament or {}).get("extra") or {}).get(MINDESTBESTAND_KEY))
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
        return None
    return float(value)


def default_min_g(filament: dict | None, default_spools: float) -> float:
    return default_spools * (spool_net_weight(filament) or FALLBACK_SPOOL_G)


def min_stock(filament: dict | None, default_spools: float) -> tuple[float, bool]:
    """(Mindestbestand in g, ist Standardwert). Leer = Standard-Mindestbestand aus den Settings."""
    explicit = explicit_min_g(filament)
    if explicit is not None:
        return explicit, False
    return default_min_g(filament, default_spools), True


def suggestion(stock_g: float, min_g: float, weight: float | None) -> tuple[int | None, float]:
    """Bestellvorschlag: (kleinste ganze Anzahl Spulen, mit der der Bestand wieder ≥ Mindestbestand ist – mindestens 1;
    0 wenn nichts fehlt; None ohne ``weight``) und Fehlmenge in g."""
    shortfall = max(0.0, min_g - stock_g)
    if shortfall <= 0:
        return 0, 0.0
    if not weight:
        return None, shortfall
    return max(1, math.ceil(shortfall / weight - 1e-9)), shortfall


def fmt_suggestion(spools: int | None, shortfall_g: float) -> str:
    if spools is None:
        return f"{fmt_g(shortfall_g)} nachkaufen"
    return fmt_count(spools)


# ---------------------------------------------------------------------------
# Bestand je Sorte
# ---------------------------------------------------------------------------

def category(spool: dict) -> str:
    state = logic.spool_state(spool)
    if state == logic.STATE_PACKED:
        return CAT_PACKED
    if state == logic.STATE_IN_USE:
        return CAT_OPEN
    return CAT_UNLABELED


def filament_label(filament: dict) -> str:
    """"Bambu Lab PLA Basic Jade White" – Material nicht doppelt, wenn der Name damit beginnt."""
    vendor = (filament.get("vendor") or {}).get("name") or ""
    material, name = filament.get("material") or "", filament.get("name") or ""
    if material and name.lower().startswith(material.lower()):
        material = ""
    return " ".join(p for p in (vendor, material, name) if p).strip() or f"Filament {filament.get('id')}"


def _chip(spool: dict) -> dict:
    remaining = spool.get("remaining_weight")
    return {
        "id": spool.get("id"),
        "number": logic.parse_number(spool.get("location")),
        "remaining_weight": remaining if isinstance(remaining, (int, float)) else None,
        "category": category(spool),
        "category_label": CATEGORY_LABELS[category(spool)],
        "needs_tag": logic.needs_tag(spool),
        "refill": logic.refill_of(spool),
    }


def entry_for(filament: dict, spools: list[dict], default_spools: float) -> dict:
    """Bestand einer Sorte aus ihren (nicht archivierten) Spulen."""
    weight = spool_net_weight(filament)
    color, colors = logic.color_of(filament)
    counts = {c: {"n": 0, "g": 0.0} for c in CATEGORY_LABELS}
    stock_g = 0.0
    missing = 0
    chips = []
    for spool in spools:
        remaining = spool.get("remaining_weight")
        grams = float(remaining) if isinstance(remaining, (int, float)) and not isinstance(remaining, bool) else 0.0
        if not isinstance(remaining, (int, float)):
            missing += 1
        cat = category(spool)
        counts[cat]["n"] += 1
        counts[cat]["g"] += grams
        stock_g += grams
        chips.append(_chip(spool))
    chips.sort(key=lambda c: (c["number"] is None, c["number"] or 0, c["id"] or 0))
    core = is_core(filament)
    min_g, min_default = min_stock(filament, default_spools)
    low = core and stock_g < min_g
    spools_needed, shortfall = suggestion(stock_g, min_g, weight)
    return {
        "filament_id": filament.get("id"),
        "name": filament.get("name") or "",
        "vendor": (filament.get("vendor") or {}).get("name") or "",
        "material": filament.get("material") or "",
        "label": filament_label(filament),
        "color_hex": color,
        "color_hexes": colors,
        "article_number": filament.get("article_number") or "",
        "weight": weight,
        "spool_weight": filament.get("spool_weight"),
        "price": filament.get("price"),
        "extra": decoded_extra(filament),
        "core": core,
        "min_g": min_g,
        "min_is_default": min_default,
        "min_label": fmt_min(min_g, weight),
        "stock_g": stock_g,
        "stock_label": fmt_stock(stock_g, weight),
        "stock_spools": round(stock_g / weight, 1) if weight else None,
        "missing_weight": missing,
        "counts": counts,
        "spools": chips,
        "spool_count": len(chips),
        "live_low": low,
        "shortfall_g": shortfall if core else 0.0,
        "suggestion": spools_needed if low else 0,
        "suggestion_label": fmt_suggestion(spools_needed, shortfall) if low else "",
    }


def aggregate(spools: list[dict], filaments: list[dict], *, placeholder_id: int | None = None,
              default_spools: float = DEFAULT_MIN_SPOOLS) -> dict[int, dict]:
    """Bestand aller Sorten (auch ohne aktive Spulen). Archivierte Spulen und das Platzhalter-Filament zählen nie."""
    by_filament: dict[int, list[dict]] = {}
    known: dict[int, dict] = {}
    for filament in filaments:
        if filament.get("id") is None or logic.is_placeholder_filament(filament, placeholder_id):
            continue
        known[filament["id"]] = filament
    for spool in spools:
        if spool.get("archived"):
            continue
        filament = spool.get("filament") or {}
        fid = filament.get("id")
        if fid is None or logic.is_placeholder_filament(filament, placeholder_id):
            continue
        known.setdefault(fid, filament)
        by_filament.setdefault(fid, []).append(spool)
    return {fid: entry_for(f, by_filament.get(fid, []), default_spools) for fid, f in known.items()}


def display_status(entry: dict, stored: str | None) -> str:
    """Status für die UI: live berechnet, "bestellt" aus der Tabelle reorder."""
    if not entry["core"]:
        return STATUS_INACTIVE
    if entry["live_low"]:
        return STATUS_ORDERED if stored == STATUS_ORDERED else STATUS_LOW
    return STATUS_OK


def breakdown_text(entry: dict) -> str:
    """"nichts verpackt" oder die Aufteilung, z. B. "1 offen, 1 verpackt"."""
    c = entry["counts"]
    if not c[CAT_PACKED]["n"] and not c[CAT_UNLABELED]["n"]:
        return "nichts verpackt"
    return ", ".join(f"{c[k]['n']} {CATEGORY_LABELS[k]}" for k in (CAT_OPEN, CAT_PACKED, CAT_UNLABELED) if c[k]["n"])


def reorder_text(entry: dict) -> str:
    """Text der Nachkauf-Meldung."""
    article = f" ({entry['article_number']})" if entry["article_number"] else ""
    spools_needed, shortfall = suggestion(entry["stock_g"], entry["min_g"], entry["weight"])
    return (f"Nachkaufen? {entry['label']}{article}: noch {entry['stock_label']}, {breakdown_text(entry)}. "
            f"Mindestbestand {entry['min_label']}. Vorschlag: {fmt_suggestion(spools_needed, shortfall)}.")


# ---------------------------------------------------------------------------
# Extra-Felder: Filter und Werte
# ---------------------------------------------------------------------------

# Feldtyp (Spoolman 0.22.1, extra_fields.ExtraFieldType) → Filterart in der UI
FILTER_KINDS = {
    "boolean": "bool",
    "choice": "choice",
    "integer": "number",
    "float": "number",
    "integer_range": "range",
    "float_range": "range",
    "text": "text",
    "datetime": "date",
}
SPOOL_FIELD_LABELS = {logic.VERPACKT_KEY: "Verpackt", logic.REFILL_KEY: "Refill", logic.LEERSPULE_KEY: "Leerspule",
                      logic.SPULENTYP_KEY: "Spulentyp", logic.NFC_KEY: "NFC-Tag"}
FILAMENT_FIELD_LABELS = {STAMMSORTIMENT_KEY: "Stammsortiment", MINDESTBESTAND_KEY: "Mindestbestand"}


def field_specs(fields: list[dict], entity: str) -> list[dict]:
    """Extra-Felder aus GET /field/{entity} als Filter-/Eingabe-Beschreibung für die UI.

    Interne Filament-Felder (stammsortiment, mindestbestand_g) haben eigene Filter und sind als ``internal`` markiert.
    """
    labels = SPOOL_FIELD_LABELS if entity == "spool" else FILAMENT_FIELD_LABELS
    specs = []
    for field in sorted(fields, key=lambda f: (f.get("order") or 0, f.get("name") or f.get("key") or "")):
        key = field.get("key")
        if not key:
            continue
        ftype = field.get("field_type") or "text"
        spec = {
            "key": key,
            "label": labels.get(key) or field.get("name") or key,
            "field_type": ftype,
            "filter": FILTER_KINDS.get(ftype, "text"),
            "choices": list(field.get("choices") or []),
            "choice_labels": {},
            "multi": bool(field.get("multi_choice")),
            "unit": field.get("unit") or "",
            "internal": entity == "filament" and key in FILAMENT_INTERNAL_KEYS,
        }
        if entity == "spool" and key == logic.SPULENTYP_KEY and ftype == "text":
            spec.update(filter="choice", choices=list(logic.REEL_TYPES), choice_labels=dict(logic.REEL_TYPE_LABELS))
        specs.append(spec)
    return specs


class FieldValueError(ValueError):
    pass


def _number(value: Any, integer: bool, label: str) -> int | float | None:
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        raise FieldValueError(f"{label}: keine Zahl")
    try:
        number = float(str(value).replace(",", ".")) if not isinstance(value, (int, float)) else float(value)
    except ValueError:
        raise FieldValueError(f"{label}: keine Zahl") from None
    if not math.isfinite(number):
        raise FieldValueError(f"{label}: keine Zahl")
    if integer:
        if number != int(number):
            raise FieldValueError(f"{label}: nur ganze Zahlen")
        return int(number)
    return number


def encode_field_value(field: dict, value: Any) -> str | None:
    """Wert aus der UI → JSON-String für Spoolman (wie extra_fields.validate_extra_field_value in 0.22.1).

    None/leer = Feld entfernen. Wirft FieldValueError mit deutscher Meldung.
    """
    ftype = field.get("field_type") or "text"
    label = field.get("name") or field.get("key") or "Feld"
    if value is None:
        return None
    if ftype == "text":
        text = str(value)
        return json.dumps(text, ensure_ascii=False) if text.strip() else None
    if ftype in ("integer", "float"):
        number = _number(value, ftype == "integer", label)
        return None if number is None else json.dumps(number)
    if ftype in ("integer_range", "float_range"):
        if not isinstance(value, (list, tuple)) or len(value) != 2:
            raise FieldValueError(f"{label}: von/bis erwartet")
        pair = [_number(v, ftype == "integer_range", label) for v in value]
        return None if pair == [None, None] else json.dumps(pair)
    if ftype == "boolean":
        if not isinstance(value, bool):
            raise FieldValueError(f"{label}: ja/nein erwartet")
        return json.dumps(value)
    if ftype == "datetime":
        text = str(value).strip()
        if not text:
            return None
        try:
            datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            raise FieldValueError(f"{label}: ungültiges Datum") from None
        return json.dumps(text)
    if ftype == "choice":
        choices = field.get("choices") or []
        if field.get("multi_choice"):
            if not isinstance(value, (list, tuple)) or not all(isinstance(v, str) for v in value):
                raise FieldValueError(f"{label}: Liste erwartet")
            if any(v not in choices for v in value):
                raise FieldValueError(f"{label}: ungültige Auswahl")
            return json.dumps(list(value), ensure_ascii=False) if value else None
        if value == "":
            return None
        if not isinstance(value, str) or value not in choices:
            raise FieldValueError(f"{label}: ungültige Auswahl")
        return json.dumps(value, ensure_ascii=False)
    raise FieldValueError(f"{label}: unbekannter Feldtyp {ftype}")
