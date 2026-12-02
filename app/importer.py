"""KI-Import: Rechnung/Foto/Text → Vorschlagsliste → (nach Bestätigung) Filamente & Spulen in Spoolman."""

from __future__ import annotations

import base64
import difflib
import json
import logging
import re
from typing import Any, Literal

import httpx
from pydantic import BaseModel, Field, ValidationError, field_validator

from . import config, logic
from .spoolman import SpoolmanClient

log = logging.getLogger(__name__)

MAX_FILE_BYTES = 20 * 1024 * 1024
IMAGE_TYPES = {"image/jpeg", "image/png", "image/webp", "image/gif", "image/heic", "image/heif"}

SYSTEM_PROMPT = """Du extrahierst 3D-Druck-Filament-Positionen aus Rechnungen, Bestellbestätigungen, \
Fotos von Etiketten/Kartons, Screenshots oder Freitext.

Regeln:
- Nur Filament-Positionen (keine Versandkosten, Zubehör, Rabatt-Zeilen, Druckerteile).
- vendor: Hersteller, z. B. "Bambu Lab".
- material: Grundmaterial in Großbuchstaben, z. B. "PLA", "PETG", "ABS", "TPU", "PLA-CF", "PETG-CF", "ASA".
- product_line: Produktlinie/Variante ohne Material, z. B. "Basic", "Matte", "Silk+", "Translucent", \
"Sparkle", "Galaxy", "HF", "Tough+" – leer, wenn keine.
- color_name: Farbname exakt wie im Dokument (z. B. "Jade-Weiß", "Schwarz"). Keinen Farbcode erfinden.
- color_name_en: offizieller englischer Farbname des Herstellers, falls bekannt – bei Bambu Lab z. B.
  10100 → "Jade White", 10101 → "Black", 10103 → "Gray", Matte 11101 → "Charcoal"; ohne Produktlinie im Namen;
  sonst null.
- quantity: Anzahl Spulen/Refills dieser Position (ganze Zahl ≥ 1).
- weight_g: Nettogewicht Filament pro Spule in Gramm (z. B. 1000), sonst null.
- unit_price: Einzelpreis pro Stück, wie im Dokument angegeben (brutto), sonst null. NICHT den Zeilenbetrag.
- line_total: Gesamtbetrag dieser Position (Menge × Einzelpreis, nach einem Rabatt, der genau dieser Zeile
  zugeordnet ist), brutto, sonst null.
- price: leer lassen (null) – wird aus unit_price/line_total berechnet.
- article_number: Artikelnummer/SKU falls vorhanden, sonst null.
- is_refill: true bei Refill/Nachfüllpack ohne Spule ("Refill", "Nachfüllung", "ohne Spule", "without spool");
  false bei Filament MIT Spule ("Filament mit Spule", "with spool", "Spool"); null, wenn es nicht erkennbar ist.
  Gilt pro Position – eine Rechnung kann beides enthalten.
- Farbwerte (Hex) NIEMALS schätzen oder ausgeben.
- order_discount: Summe aller Rabatte/Gutscheine der Bestellung, die KEINER einzelnen Position zugeordnet sind,
  als positiver Betrag (brutto); sonst null. Versandkosten zählen nicht dazu.
Antworte ausschließlich mit JSON nach dem Schema."""

ITEM_SCHEMA = {
    "type": "object",
    "properties": {
        "vendor": {"type": "string"},
        "material": {"type": "string"},
        "product_line": {"type": ["string", "null"]},
        "color_name": {"type": "string"},
        "color_name_en": {"type": ["string", "null"]},
        "quantity": {"type": "integer"},
        "weight_g": {"type": ["number", "null"]},
        "unit_price": {"type": ["number", "null"]},
        "line_total": {"type": ["number", "null"]},
        "price": {"type": ["number", "null"]},
        "article_number": {"type": ["string", "null"]},
        "is_refill": {"type": ["boolean", "null"]},
    },
    "required": ["vendor", "material", "product_line", "color_name", "color_name_en", "quantity", "weight_g", "unit_price",
                 "line_total", "price", "article_number", "is_refill"],
    "additionalProperties": False,
}
RESPONSE_SCHEMA = {
    "type": "object",
    "properties": {
        "items": {"type": "array", "items": ITEM_SCHEMA},
        "currency": {"type": ["string", "null"]},
        "order_discount": {"type": ["number", "null"]},
        "notes": {"type": ["string", "null"]},
    },
    "required": ["items", "currency", "order_discount", "notes"],
    "additionalProperties": False,
}


class ImportItem(BaseModel):
    vendor: str = Field(min_length=1, max_length=64)
    material: str = Field(min_length=1, max_length=64)
    product_line: str | None = None
    color_name: str = Field(min_length=1, max_length=128)
    color_name_en: str | None = Field(default=None, max_length=128)
    color_name_doc: str | None = None  # Farbname wie im Dokument, falls color_name auf Englisch umgestellt wurde
    quantity: int = Field(ge=1, le=200)
    weight_g: float | None = Field(default=None, gt=0, le=20000)
    unit_price: float | None = Field(default=None, ge=0)
    line_total: float | None = Field(default=None, ge=0)
    price: float | None = Field(default=None, ge=0)  # Preis pro Spule (berechnet, in der UI editierbar)
    price_note: str | None = None
    article_number: str | None = None
    is_refill: bool | None = None

    @field_validator("vendor", "material", "color_name", "color_name_en", "product_line", "article_number",
                     mode="before")
    @classmethod
    def _strip(cls, value: Any) -> Any:
        if isinstance(value, str):
            value = value.strip()
            return value or None
        if isinstance(value, (int, float)):
            return str(value)
        return value


class ImportResult(BaseModel):
    items: list[ImportItem]
    currency: str | None = None
    order_discount: float | None = Field(default=None, ge=0)
    notes: str | None = None


def compute_unit_prices(result: ImportResult) -> ImportResult:
    """Berechnet den Preis pro Spule je Position.

    - Zeilenbetrag ÷ Menge hat Vorrang (enthält Zeilenrabatte); ohne Zeilenbetrag gilt der Einzelpreis.
    - Hat die KI den Zeilenbetrag als Einzelpreis eingetragen (Einzelpreis == Zeilenbetrag bei Menge > 1),
      wird durch die Menge geteilt.
    - Ein Bestellrabatt ohne Zeilenbezug wird anteilig nach Positionswert auf alle Positionen verteilt.
    """
    totals: list[float | None] = []
    for item in result.items:
        qty = item.quantity
        unit, line = item.unit_price, item.line_total
        note = None
        if line is not None and line > 0:
            total = line
            if unit is not None and qty > 1 and abs(unit - line) < 0.01:
                note = f"Zeilenbetrag {line:.2f} ÷ {qty}"
            elif unit is not None and abs(unit * qty - line) > max(0.02, 0.005 * line):
                note = f"Zeilenbetrag {line:.2f} ÷ {qty} (Einzelpreis {unit:.2f} abweichend, z. B. Rabatt)"
        elif unit is not None:
            total = unit * qty
        elif item.price is not None:  # Fallback: alte Antwortform "price" = Stückpreis
            total = item.price * qty
        else:
            total = None
        totals.append(total)
        item.price_note = note

    known = sum(t for t in totals if t)
    discount = result.order_discount or 0.0
    if discount and known > 0:
        discount = min(discount, known)
    for item, total in zip(result.items, totals):
        if total is None:
            item.price = None
            continue
        share = discount * total / known if discount and known > 0 else 0.0
        item.price = round(max(total - share, 0.0) / item.quantity, 2)
        if share:
            extra = f"Bestellrabatt anteilig −{share:.2f}"
            item.price_note = f"{item.price_note} · {extra}" if item.price_note else extra
    return result


class ImportError_(Exception):
    pass


# ---------------------------------------------------------------------------
# OpenRouter
# ---------------------------------------------------------------------------

def build_content(files: list[tuple[str, str, bytes]], text: str) -> list[dict]:
    """files: (dateiname, content_type, bytes)."""
    parts: list[dict] = []
    intro = "Extrahiere alle Filament-Positionen aus den folgenden Unterlagen."
    if text.strip():
        intro += "\n\nFreitext des Nutzers:\n" + text.strip()
    parts.append({"type": "text", "text": intro})
    for name, ctype, data in files:
        if len(data) > MAX_FILE_BYTES:
            raise ImportError_(f"Datei {name} ist größer als 20 MB")
        b64 = base64.b64encode(data).decode()
        if ctype == "application/pdf" or name.lower().endswith(".pdf"):
            parts.append({"type": "file", "file": {"filename": name or "dokument.pdf",
                                                   "file_data": f"data:application/pdf;base64,{b64}"}})
        elif ctype in IMAGE_TYPES or ctype.startswith("image/"):
            parts.append({"type": "image_url", "image_url": {"url": f"data:{ctype};base64,{b64}"}})
        elif ctype.startswith("text/"):
            parts.append({"type": "text", "text": f"Inhalt von {name}:\n" + data.decode("utf-8", "replace")})
        else:
            raise ImportError_(f"Dateityp von {name} wird nicht unterstützt ({ctype or 'unbekannt'})")
    return parts


def _extract_json(content: str) -> Any:
    content = content.strip()
    fence = re.search(r"```(?:json)?\s*(.*?)```", content, re.S)
    if fence:
        content = fence.group(1).strip()
    start, end = content.find("{"), content.rfind("}")
    if start != -1 and end != -1:
        content = content[start:end + 1]
    return json.loads(content)


async def analyze(*, api_key: str, model: str, files: list[tuple[str, str, bytes]], text: str,
                  transport: httpx.AsyncBaseTransport | None = None) -> ImportResult:
    if not api_key:
        raise ImportError_("Kein OpenRouter-API-Key gesetzt (Einstellungen).")
    if not files and not text.strip():
        raise ImportError_("Bitte Bild, PDF oder Text angeben.")
    messages: list[dict] = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": build_content(files, text)},
    ]
    headers = {"Authorization": f"Bearer {api_key}", "X-Title": "SpoolDesk",
               "HTTP-Referer": "https://github.com/tech-kev/spooldesk"}
    last_error = ""
    async with httpx.AsyncClient(timeout=httpx.Timeout(180.0, connect=10.0), transport=transport) as client:
        for attempt in range(2):
            body = {
                "model": model,
                "messages": messages,
                "temperature": 0,
                "response_format": {"type": "json_schema",
                                    "json_schema": {"name": "filament_import", "strict": True,
                                                    "schema": RESPONSE_SCHEMA}},
            }
            try:
                response = await client.post(config.OPENROUTER_URL, json=body, headers=headers)
            except httpx.HTTPError as exc:
                raise ImportError_(f"OpenRouter nicht erreichbar: {exc.__class__.__name__}") from exc
            if response.status_code >= 400:
                try:
                    detail = response.json().get("error", {}).get("message") or response.text
                except ValueError:
                    detail = response.text
                raise ImportError_(f"OpenRouter-Fehler {response.status_code}: {detail[:300]}")
            data = response.json()
            try:
                content = data["choices"][0]["message"]["content"] or ""
            except (KeyError, IndexError, TypeError):
                content = ""
            try:
                result = english_colors(compute_unit_prices(ImportResult.model_validate(_extract_json(content))))
                if not result.items:
                    log.info("KI-Import: keine Positionen erkannt")
                return result
            except (ValueError, ValidationError) as exc:
                last_error = str(exc)[:500]
                log.warning("KI-Antwort ungültig (Versuch %s): %s", attempt + 1, last_error)
                messages = messages + [
                    {"role": "assistant", "content": content[:4000]},
                    {"role": "user", "content": "Die Antwort war ungültig: " + last_error +
                     "\nAntworte erneut, ausschließlich mit gültigem JSON nach dem Schema."},
                ]
    raise ImportError_(f"KI-Antwort auch nach erneutem Versuch ungültig: {last_error}")


# ---------------------------------------------------------------------------
# Zuordnung
# ---------------------------------------------------------------------------

def norm(text: str | None) -> str:
    text = (text or "").lower().replace("+", "plus")
    return re.sub(r"[^a-z0-9äöüß]", "", text)


# Produktlinien, die manchmal im Material-Feld landen ("PLA Basic" → "PLA")
LINE_SUFFIXES = ("silkplus", "toughplus", "basic", "matte", "silk", "hf", "translucent", "sparkle", "galaxy",
                 "marble", "metal", "glow", "tough", "gradient", "dual")


def norm_material(material: str | None) -> str:
    m = norm(material)
    for suffix in LINE_SUFFIXES:
        if m.endswith(suffix) and len(m) > len(suffix):
            return m[: -len(suffix)]
    return m


# Deutsche Farbwörter → englische Herstellernamen (Spoolman/SpoolmanDB führen Bambu-Farben englisch)
COLOR_WORDS_DE_EN = {
    "schwarz": "Black", "weiß": "White", "weiss": "White", "grau": "Gray", "silber": "Silver", "gold": "Gold",
    "rot": "Red", "blau": "Blue", "grün": "Green", "gruen": "Green", "gelb": "Yellow", "orange": "Orange",
    "braun": "Brown", "beige": "Beige", "lila": "Purple", "violett": "Purple", "rosa": "Pink", "pink": "Pink",
    "türkis": "Turquoise", "tuerkis": "Turquoise", "magenta": "Magenta", "cyan": "Cyan", "bronze": "Bronze",
    "kupfer": "Copper", "kupferbraun": "Copper Brown", "jade": "Jade", "elfenbein": "Ivory", "elfenbeinweiß": "Ivory White",
    "dunkelgrau": "Dark Gray", "hellgrau": "Light Gray", "dunkelblau": "Dark Blue", "hellblau": "Light Blue",
    "dunkelrot": "Dark Red", "dunkelgrün": "Dark Green", "hellgrün": "Light Green", "dunkelbraun": "Dark Brown",
    "hellbraun": "Light Brown", "marineblau": "Marine Blue", "kürbisorange": "Pumpkin Orange",
    "sonnenblumengelb": "Sunflower Yellow", "durchsichtig": "Translucent", "durchsichtiges": "Translucent",
    "transparent": "Clear", "klar": "Clear", "metallic": "Metallic", "eisengrau": "Iron Gray",
}


def translate_color(name: str | None) -> str | None:
    """Übersetzt einen deutschen Farbnamen wortweise ("Jade-Weiß" → "Jade White"); None, wenn nichts übersetzt wurde."""
    if not name:
        return None
    words = re.split(r"[\s\-_/]+", name.strip())
    out, changed = [], False
    for word in words:
        if not word:
            continue
        en = COLOR_WORDS_DE_EN.get(word.lower())
        if en:
            changed = changed or en.lower() != word.lower()
            out.append(en)
        else:
            out.append(word[:1].upper() + word[1:])
    return " ".join(out) if changed else None


def is_bambu(vendor: str | None) -> bool:
    return "bambu" in norm(vendor)


def english_colors(result: "ImportResult") -> "ImportResult":
    """Bambu Lab: Farbname auf den englischen Herstellernamen umstellen (Original bleibt in color_name_doc)."""
    for item in result.items:
        if not is_bambu(item.vendor):
            continue
        en = item.color_name_en or translate_color(item.color_name)
        if en and norm(en) != norm(item.color_name):
            item.color_name_doc = item.color_name
            item.color_name = en
    return result


def color_variants(item: dict) -> list[str]:
    """Farbnamen, mit denen gesucht wird – englischer Herstellername zuerst."""
    seen, out = set(), []
    names = [item.get("color_name_en"), item.get("color_name")]
    if is_bambu(item.get("vendor")):
        names.insert(1, translate_color(item.get("color_name")))
    names.append(item.get("color_name_doc"))
    for name in names:
        if name and norm(name) not in seen:
            seen.add(norm(name))
            out.append(name.strip())
    return out


def _line(item: dict) -> str:
    line = (item.get("product_line") or "").strip()
    return "" if norm(line) in ("", "basic", "standard", "refill") else line


def name_candidates(item: dict) -> list[str]:
    line = _line(item)
    cands = []
    for color in color_variants(item):
        cands += [f"{line} {color}", color] if line else [color]
    return [c for c in cands if c.strip()]


def name_score(item: dict, name: str) -> float:
    target = norm(name)
    if not target:
        return 0.0
    line = _line(item)
    best = 0.0
    for color in color_variants(item):
        # Hat die Position eine Produktlinie (Matte, Silk+ …), ist der reine Farbname nur ein schwacher
        # Treffer – sonst landet "Silk+ Gold" beim Basic-"Gold".
        options = [(f"{line} {color}", 1.0), (color, 0.8)] if line else [(color, 1.0)]
        for cand, weight in options:
            c = norm(cand)
            score = 1.0 if c == target else difflib.SequenceMatcher(None, c, target).ratio()
            best = max(best, score * weight)
    return best


def vendor_matches(a: str | None, b: str | None) -> bool:
    na, nb = norm(a), norm(b)
    return bool(na and nb) and (na == nb or na in nb or nb in na)


def material_matches(item_material: str, other: str | None) -> bool:
    return norm_material(item_material) == norm_material(other)


MATCH_THRESHOLD = 0.86


def find_existing(item: dict, filaments: list[dict]) -> list[tuple[float, dict]]:
    article = norm(item.get("article_number"))
    scored = []
    for f in filaments:
        vendor = (f.get("vendor") or {}).get("name")
        if not vendor_matches(item.get("vendor"), vendor):
            continue
        if article and norm(f.get("article_number")) == article:
            scored.append((1.01, f))
            continue
        if not material_matches(item.get("material", ""), f.get("material")):
            continue
        score = name_score(item, f.get("name") or "")
        weight = item.get("weight_g")
        if weight and f.get("weight") and abs(float(f["weight"]) - float(weight)) > 1:
            score -= 0.05
        if score >= 0.6:
            scored.append((score, f))
    scored.sort(key=lambda x: x[0], reverse=True)
    return scored


def find_external(item: dict, externals: list[dict]) -> list[tuple[float, dict]]:
    scored = []
    weight = item.get("weight_g") or 1000
    for f in externals:
        if not vendor_matches(item.get("vendor"), f.get("manufacturer")):
            continue
        if not material_matches(item.get("material", ""), f.get("material")):
            continue
        if abs(float(f.get("diameter") or 1.75) - 1.75) > 0.01:
            continue
        score = name_score(item, f.get("name") or "")
        if abs(float(f.get("weight") or 0) - float(weight)) > 1:
            score -= 0.1
        if score >= 0.6:
            scored.append((score, f))
    scored.sort(key=lambda x: x[0], reverse=True)
    return scored


def _existing_option(f: dict, score: float) -> dict:
    color, colors = logic.color_of(f)
    return {"kind": "existing", "filament_id": f["id"], "score": round(score, 3),
            "vendor": (f.get("vendor") or {}).get("name"), "material": f.get("material"),
            "name": f.get("name"), "color_hex": color, "color_hexes": colors, "weight": f.get("weight"),
            "external_id": f.get("external_id")}


def _external_option(f: dict, score: float) -> dict:
    return {"kind": "spoolmandb", "external_id": f["id"], "score": round(score, 3),
            "vendor": f.get("manufacturer"), "material": f.get("material"), "name": f.get("name"),
            "color_hex": (f.get("color_hex") or "").upper() or None,
            "color_hexes": [c.upper() for c in (f.get("color_hexes") or [])], "weight": f.get("weight")}


def match_item(item: dict, filaments: list[dict], externals: list[dict]) -> dict:
    """Liefert Zuordnung + Alternativen. Reihenfolge: Spoolman → SpoolmanDB → neu anlegen."""
    existing = find_existing(item, filaments)
    external = find_external(item, externals)
    by_external_id = {f.get("external_id"): f for f in filaments if f.get("external_id")}

    options: list[dict] = [_existing_option(f, s) for s, f in existing[:5]]
    for score, ext in external[:5]:
        # SpoolmanDB-Treffer, der in Spoolman schon als Filament existiert → bestehendes Filament
        known = by_external_id.get(ext["id"])
        if known is not None:
            if not any(o["kind"] == "existing" and o["filament_id"] == known["id"] for o in options):
                options.append(_existing_option(known, score))
        else:
            options.append(_external_option(ext, score))
    options.sort(key=lambda o: (o["score"], o["kind"] == "existing"), reverse=True)

    choice = None
    best_existing = next((o for o in options if o["kind"] == "existing" and o["score"] >= MATCH_THRESHOLD), None)
    best_external = next((o for o in options if o["kind"] == "spoolmandb" and o["score"] >= MATCH_THRESHOLD), None)
    if best_existing:
        choice = best_existing
    elif best_external:
        choice = best_external
    if choice is None:
        choice = {"kind": "new", "vendor": item.get("vendor"), "material": item.get("material"),
                  "name": " ".join(name_candidates(item)[:1]) or item.get("color_name"), "color_hex": None,
                  "color_hexes": [], "weight": item.get("weight_g") or 1000, "score": 0}
    return {"choice": choice, "options": options[:8]}


def usable_filaments(filaments: list[dict]) -> list[dict]:
    """Ohne das Platzhalter-Filament für leer gekaufte Spulen – es darf nie als Treffer auftauchen."""
    return [f for f in filaments if not logic.is_placeholder_filament(f)]


async def propose(result: ImportResult, client: SpoolmanClient) -> list[dict]:
    filaments = usable_filaments(await client.list_filaments())
    try:
        externals = await client.external_filaments()
    except Exception as exc:  # noqa: BLE001
        log.warning("SpoolmanDB nicht abrufbar: %s", exc)
        externals = []
    proposals = []
    for item in result.items:
        data = item.model_dump()
        proposals.append({"item": data, **match_item(data, filaments, externals)})
    return proposals


# ---------------------------------------------------------------------------
# Anlegen (nur nach Bestätigung)
# ---------------------------------------------------------------------------

class CommitPosition(BaseModel):
    kind: Literal["existing", "spoolmandb", "new"]
    filament_id: int | None = None
    external_id: str | None = None
    vendor: str | None = None
    material: str | None = None
    name: str | None = None
    weight: float | None = None
    quantity: int = Field(ge=1, le=200)
    price: float | None = Field(default=None, ge=0)
    article_number: str | None = None
    refill: bool | None = None  # None = nicht setzen


async def _ensure_vendor(client: SpoolmanClient, name: str, external_id: str | None,
                         vendors: list[dict]) -> dict:
    for v in vendors:
        if external_id and v.get("external_id") == external_id:
            return v
    for v in vendors:
        if norm(v.get("name")) == norm(name):
            return v
    data = {"name": name}
    if external_id:
        data["external_id"] = external_id
    vendor = await client.create_vendor(data)
    vendors.append(vendor)
    log.info("Hersteller angelegt: %s (#%s)", name, vendor["id"])
    return vendor


async def _density_for(client: SpoolmanClient, material: str) -> float:
    try:
        for m in await client.external_materials():
            if norm_material(m.get("material")) == norm_material(material):
                return float(m["density"])
    except Exception:  # noqa: BLE001
        pass
    return 1.24


async def _backfill_article_number(client: SpoolmanClient, filament: dict, article_number: str | None) -> None:
    """Trägt die Artikelnummer aus dem Import am Filament nach, wenn dort noch keine steht (nie überschreiben)."""
    number = (article_number or "").strip()[:64]
    if not number or (filament.get("article_number") or "").strip():
        return
    try:
        updated = await client.update_filament(filament["id"], {"article_number": number})
        filament["article_number"] = updated.get("article_number", number)
        log.info("Artikelnummer %s an Filament #%s nachgetragen", number, filament["id"])
    except Exception as exc:  # noqa: BLE001 – Spulen trotzdem anlegen
        log.warning("Artikelnummer an Filament #%s nicht gesetzt: %s", filament["id"], exc)


async def commit(positions: list[CommitPosition], client: SpoolmanClient) -> list[dict]:
    """Legt fehlende Hersteller/Filamente an (ohne Duplikate) und erzeugt je Stück eine Spule."""
    await client.ensure_verpackt_field()
    if any(p.refill is not None for p in positions):
        await client.ensure_bool_field(logic.REFILL_KEY, "Refill")
    filaments = usable_filaments(await client.list_filaments())
    vendors = await client.list_vendors()
    externals: dict[str, dict] = {}
    if any(p.kind == "spoolmandb" for p in positions):
        externals = {f["id"]: f for f in await client.external_filaments()}
    created_spools: list[dict] = []

    for pos in positions:
        filament: dict | None = None
        if pos.kind == "existing":
            filament = next((f for f in filaments if f["id"] == pos.filament_id), None)
            if filament is None:
                raise ImportError_(f"Filament #{pos.filament_id} existiert nicht mehr")
        elif pos.kind == "spoolmandb":
            filament = next((f for f in filaments if f.get("external_id") == pos.external_id), None)
            if filament is None:
                ext = externals.get(pos.external_id or "")
                if ext is None:
                    raise ImportError_(f"SpoolmanDB-Eintrag {pos.external_id} nicht gefunden")
                vendor = await _ensure_vendor(client, ext["manufacturer"], ext["manufacturer"], vendors)
                data = {
                    "name": ext["name"], "vendor_id": vendor["id"], "material": ext["material"],
                    "density": ext["density"], "diameter": ext["diameter"], "weight": ext["weight"],
                    "external_id": ext["id"],
                    # Leergewicht kommt aus Spoolman: Vendor-Leergewicht hat Vorrang vor dem DB-Wert
                    "spool_weight": vendor.get("empty_spool_weight") or ext.get("spool_weight"),
                    "settings_extruder_temp": ext.get("extruder_temp"),
                    "settings_bed_temp": ext.get("bed_temp"),
                }
                if ext.get("color_hexes"):
                    data["multi_color_hexes"] = ",".join(ext["color_hexes"])
                    if ext.get("multi_color_direction"):
                        data["multi_color_direction"] = ext["multi_color_direction"]
                elif ext.get("color_hex"):
                    data["color_hex"] = ext["color_hex"]
                if pos.article_number:
                    data["article_number"] = pos.article_number[:64]
                filament = await client.create_filament({k: v for k, v in data.items() if v is not None})
                filaments.append(filament)
                log.info("Filament aus SpoolmanDB angelegt: %s (#%s)", ext["id"], filament["id"])
        else:
            if not (pos.vendor and pos.material and pos.name):
                raise ImportError_("Für neue Filamente sind Hersteller, Material und Name nötig")
            filament = next((f for f in filaments
                             if vendor_matches((f.get("vendor") or {}).get("name"), pos.vendor)
                             and norm(f.get("material")) == norm(pos.material)
                             and norm(f.get("name")) == norm(pos.name)), None)
            if filament is None:
                vendor = await _ensure_vendor(client, pos.vendor, None, vendors)
                data = {
                    "name": pos.name, "vendor_id": vendor["id"], "material": pos.material,
                    "density": await _density_for(client, pos.material), "diameter": 1.75,
                    "weight": pos.weight or 1000,
                    "spool_weight": vendor.get("empty_spool_weight"),
                    "article_number": (pos.article_number or None) and pos.article_number[:64],
                }
                filament = await client.create_filament({k: v for k, v in data.items() if v is not None})
                filaments.append(filament)
                log.info("Filament neu angelegt: %s %s %s (#%s)", pos.vendor, pos.material, pos.name, filament["id"])

        await _backfill_article_number(client, filament, pos.article_number)

        for _ in range(pos.quantity):
            extra = {logic.VERPACKT_KEY: logic.encode_extra(True)}
            if pos.refill is not None:
                extra[logic.REFILL_KEY] = logic.encode_extra(pos.refill)
            spool_data: dict[str, Any] = {"filament_id": filament["id"], "extra": extra}
            if pos.price is not None:
                spool_data["price"] = round(pos.price, 2)
            created_spools.append(await client.create_spool(spool_data))
    return created_spools
