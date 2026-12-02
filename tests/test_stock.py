"""Bestand: Summe je Sorte, Umrechnung g ↔ Spulen, Mindestbestand, Bestellvorschlag, Texte, Extra-Feld-Filter,
Filament-Extra-Merge und Anlegen der Filament-Felder."""

import json

import pytest

from app import logic, stock
from app.settings import Settings
from app.spoolman import SpoolmanClient
from tests.fakes import FakeSpoolman

TRUE = "true"


def filament(fid=1, name="PLA Basic Jade White", material="PLA", weight=1000.0, extra=None, **kw):
    return {"id": fid, "name": name, "material": material, "weight": weight, "spool_weight": 250.0,
            "vendor": {"id": 1, "name": "Bambu"}, "color_hex": "FFFFFF", "extra": dict(extra or {}), **kw}


def spool(sid, f, remaining, *, location=None, packed=None, nfc=True, archived=False, extra=None):
    e = dict(extra or {})
    if packed is not None:
        e["verpackt"] = TRUE if packed else "false"
    if nfc:
        e["nfc_id"] = '"uid"'
    s = {"id": sid, "filament": f, "remaining_weight": remaining, "archived": archived, "extra": e}
    if location is not None:
        s["location"] = location
    return s


# ---------------------------------------------------------------------------
# Bestandssumme
# ---------------------------------------------------------------------------

def test_stock_sum_includes_open_packed_unlabeled_and_excludes_archived_and_placeholder():
    f = filament(1, extra={"stammsortiment": TRUE})
    other = filament(2, name="PETG Black", material="PETG")
    placeholder = {"id": 9, "name": logic.PLACEHOLDER_FILAMENT_NAME, "vendor": None, "extra": {}}
    spools = [
        spool(1, f, 230.0, location="11", packed=False),           # offen
        spool(2, f, 120.0, location="12", packed=False),           # zweite offene Spule
        spool(3, f, 1000.0, location="49", packed=True),           # verpackt
        spool(4, f, 1000.0, nfc=False, packed=True),               # unbeschriftet (ohne Nummer)
        spool(5, f, 500.0, location="13", nfc=False),              # Nummer, aber Tag fehlt → unbeschriftet
        spool(6, f, 999.0, location="14", archived=True),          # archiviert → zählt nicht
        spool(7, placeholder, 0.0, location="4", archived=True, extra={"leerspule": TRUE}),
        spool(8, placeholder, 50.0, location="5"),                 # Platzhalter-Filament zählt nie
        spool(9, f, None, location="15", packed=False),            # fehlendes Restgewicht = 0, markiert
    ]
    entries = stock.aggregate(spools, [f, other, placeholder], placeholder_id=9)
    assert set(entries) == {1, 2}                                   # Platzhalter fehlt, Sorte ohne Spulen da
    e = entries[1]
    assert e["stock_g"] == 230 + 120 + 1000 + 1000 + 500
    assert e["counts"]["open"] == {"n": 3, "g": 350.0}
    assert e["counts"]["packed"] == {"n": 1, "g": 1000.0}
    assert e["counts"]["unlabeled"] == {"n": 2, "g": 1500.0}
    assert e["missing_weight"] == 1 and e["spool_count"] == 6
    assert [c["id"] for c in e["spools"]] == [1, 2, 5, 9, 3, 4]    # nach Nummer, ohne Nummer zuletzt
    assert entries[2]["stock_g"] == 0 and entries[2]["spool_count"] == 0


def test_placeholder_detected_by_name_without_id():
    placeholder = {"id": 5, "name": logic.PLACEHOLDER_FILAMENT_NAME, "vendor": None, "extra": {}}
    assert stock.aggregate([spool(1, placeholder, 10.0, location="2")], [placeholder]) == {}


# ---------------------------------------------------------------------------
# Umrechnung & Mindestbestand
# ---------------------------------------------------------------------------

def test_conversion_and_german_format():
    assert stock.de_number(1500) == "1.500" and stock.de_number(1.86, 1) == "1,9"
    assert stock.fmt_spools(1870, 1000) == "1,9 Spulen"
    assert stock.fmt_stock(1870, 1000) == "1.870 g (1,9 Spulen)"
    assert stock.fmt_min(1500, 1000) == "1,5 Spulen (1.500 g)"
    assert stock.fmt_spools(1870, None) is None and stock.fmt_stock(1870, None) == "1.870 g"
    assert stock.fmt_min(1500, None) == "1.500 g"


@pytest.mark.parametrize("weight,expected", [(1000.0, 1000.0), (0, None), (None, None), ("x", None), (750, 750.0)])
def test_spool_net_weight_uses_weight_not_spool_weight(weight, expected):
    assert stock.spool_net_weight({"weight": weight, "spool_weight": 250.0}) == expected


def test_default_min_stock_from_settings():
    core = filament(extra={"stammsortiment": TRUE}, weight=750.0)
    assert stock.min_stock(core, 2.0) == (1500.0, True)
    assert stock.min_stock(filament(extra={"stammsortiment": TRUE}, weight=None), 1.0) == (1000.0, True)
    assert stock.min_stock(filament(extra={"stammsortiment": TRUE, "mindestbestand_g": "1500.0"}), 1.0) == (1500.0, False)
    # eigener Mindestbestand 0 ist gültig, Unsinn gilt als leer
    assert stock.min_stock(filament(extra={"mindestbestand_g": "0"}), 1.0) == (0.0, False)
    assert stock.min_stock(filament(extra={"mindestbestand_g": '"x"'}), 1.0) == (1000.0, True)


async def test_default_min_spools_setting(db):
    settings = Settings(db)
    await settings.load()
    assert settings.default_min_spools == 1.0
    assert settings.telegram_reorder_enabled and settings.telegram_unpack_enabled   # Default an
    await settings.update({"default_min_spools": "1.5", "telegram_unpack_enabled": "0"})
    assert settings.default_min_spools == 1.5 and not settings.telegram_unpack_enabled


def test_core_flag_only_true_counts():
    assert stock.is_core(filament(extra={"stammsortiment": TRUE}))
    assert not stock.is_core(filament(extra={"stammsortiment": "false"}))
    assert not stock.is_core(filament())


# ---------------------------------------------------------------------------
# Bestellvorschlag
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("stock_g,min_g,weight,expected", [
    (0, 1500, 750, 2),          # weight 750, Mindestbestand 1500 g → 2 Spulen
    (230, 1500, 1000, 2),       # weight 1000, Mindestbestand 1500 g, Bestand 230 g → 2 Spulen
    (600, 1500, 1000, 1),       # fehlen 900 g → 1 Spule
    (499.9, 1500, 1000, 2),     # fehlen 1000,1 g → 2 Spulen
    (500, 1500, 1000, 1),       # fehlen genau 1000 g → 1 Spule
    (1499, 1500, 1000, 1),      # mindestens 1
    (1500, 1500, 1000, 0),      # nichts fehlt
])
def test_suggestion_rounding(stock_g, min_g, weight, expected):
    assert stock.suggestion(stock_g, min_g, weight)[0] == expected


def test_suggestion_without_weight_is_shortfall_in_grams():
    assert stock.suggestion(230, 1500, None) == (None, 1270)
    assert stock.fmt_suggestion(None, 1270) == "1.270 g nachkaufen"
    assert stock.fmt_suggestion(2, 0) == "2 Spulen" and stock.fmt_suggestion(1, 0) == "1 Spule"


def test_entry_status_and_texts():
    f = filament(1, extra={"stammsortiment": TRUE, "mindestbestand_g": "1500"}, article_number="10100")
    e = stock.aggregate([spool(1, f, 230.0, location="11", packed=False)], [f])[1]
    assert e["live_low"] and e["suggestion"] == 2 and e["suggestion_label"] == "2 Spulen"
    assert stock.reorder_text(e) == ("Nachkaufen? Bambu PLA Basic Jade White (10100): noch 230 g (0,2 Spulen), "
                                     "nichts verpackt. Mindestbestand 1,5 Spulen (1.500 g). Vorschlag: 2 Spulen.")
    e2 = stock.aggregate([spool(1, f, 230.0, location="11", packed=False),
                          spool(2, f, 1000.0, location="12", packed=True)], [{**f, "article_number": ""}])[1]
    assert stock.breakdown_text(e2) == "1 offen, 1 verpackt"
    assert "Jade White: noch" in stock.reorder_text(e2)          # ohne Artikelnummer keine Klammer
    assert stock.display_status(e, None) == "low" and stock.display_status(e, "ordered") == "ordered"
    assert stock.display_status(e2, "ordered") == "ordered"                  # 1.230 g < 1.500 g
    full = stock.aggregate([spool(1, f, 1600.0, location="11", packed=False)], [f])[1]
    assert stock.display_status(full, "ordered") == "ok" and full["suggestion"] == 0
    assert stock.display_status(stock.aggregate([], [filament(3)])[3], None) == "inactive"
    no_weight = filament(4, weight=None, extra={"stammsortiment": TRUE, "mindestbestand_g": "1500"})
    e3 = stock.aggregate([spool(5, no_weight, 230.0, location="2", packed=False)], [no_weight])[4]
    assert e3["stock_label"] == "230 g" and e3["min_label"] == "1.500 g"
    assert stock.reorder_text(e3).endswith("Vorschlag: 1.270 g nachkaufen.")


# ---------------------------------------------------------------------------
# Dynamische Filter / Feldwerte
# ---------------------------------------------------------------------------

def test_field_specs_map_types_to_filters():
    fields = [
        {"key": "stammsortiment", "name": "Stammsortiment", "field_type": "boolean", "order": 0},
        {"key": "mindestbestand_g", "name": "Mindestbestand", "field_type": "float", "unit": "g", "order": 0},
        {"key": "shop", "name": "Shop", "field_type": "text", "order": 1},
        {"key": "stars", "name": "Sterne", "field_type": "integer", "order": 2},
        {"key": "dry_temp", "name": "Trocknen", "field_type": "float", "order": 3},
        {"key": "nozzle", "name": "Düse", "field_type": "integer_range", "order": 4},
        {"key": "flow", "name": "Flow", "field_type": "float_range", "order": 5},
        {"key": "bought", "name": "Gekauft", "field_type": "datetime", "order": 6},
        {"key": "finish", "name": "Oberfläche", "field_type": "choice", "choices": ["matt", "glanz"],
         "multi_choice": True, "order": 7},
        {"key": "dry", "name": "Getrocknet", "field_type": "boolean", "order": 8},
    ]
    specs = {s["key"]: s for s in stock.field_specs(fields, "filament")}
    assert {k: s["filter"] for k, s in specs.items()} == {
        "stammsortiment": "bool", "mindestbestand_g": "number", "shop": "text", "stars": "number",
        "dry_temp": "number", "nozzle": "range", "flow": "range", "bought": "date", "finish": "choice", "dry": "bool"}
    assert specs["stammsortiment"]["internal"] and specs["mindestbestand_g"]["internal"]
    assert not specs["shop"]["internal"]
    assert specs["finish"]["multi"] and specs["finish"]["choices"] == ["matt", "glanz"]
    assert specs["mindestbestand_g"]["unit"] == "g"


def test_field_specs_spool_internal_fields_get_german_labels():
    fields = [{"key": "verpackt", "name": "Verpackt", "field_type": "boolean"},
              {"key": "nfc_id", "name": "NFC ID", "field_type": "text"},
              {"key": "spulentyp", "name": "Spulentyp", "field_type": "text"}]
    specs = {s["key"]: s for s in stock.field_specs(fields, "spool")}
    assert specs["nfc_id"]["label"] == "NFC-Tag" and not specs["verpackt"]["internal"]
    assert specs["spulentyp"]["filter"] == "choice" and specs["spulentyp"]["choice_labels"]["abs_asa"] == "ABS/ASA"


@pytest.mark.parametrize("field,value,expected", [
    ({"field_type": "text"}, "Amazon", '"Amazon"'),
    ({"field_type": "text"}, "  ", None),
    ({"field_type": "integer"}, "5", "5"),
    ({"field_type": "float"}, "1,5", "1.5"),
    ({"field_type": "float"}, "", None),
    ({"field_type": "integer_range"}, [190, None], "[190, null]"),
    ({"field_type": "float_range"}, [None, None], None),
    ({"field_type": "boolean"}, False, "false"),
    ({"field_type": "datetime"}, "2026-12-02T10:00", '"2026-12-02T10:00"'),
    ({"field_type": "choice", "choices": ["matt", "glanz"], "multi_choice": False}, "matt", '"matt"'),
    ({"field_type": "choice", "choices": ["matt", "glanz"], "multi_choice": True}, ["glanz"], '["glanz"]'),
    ({"field_type": "text"}, None, None),
])
def test_encode_field_value(field, value, expected):
    assert stock.encode_field_value(field, value) == expected


@pytest.mark.parametrize("field,value", [
    ({"field_type": "integer"}, "1.5"), ({"field_type": "float"}, "abc"), ({"field_type": "boolean"}, "ja"),
    ({"field_type": "integer_range"}, [1]), ({"field_type": "datetime"}, "gestern"),
    ({"field_type": "choice", "choices": ["matt"], "multi_choice": False}, "glanz"),
    ({"field_type": "choice", "choices": ["matt"], "multi_choice": True}, ["glanz"]),
])
def test_encode_field_value_rejects(field, value):
    with pytest.raises(stock.FieldValueError):
        stock.encode_field_value(field, value)


# ---------------------------------------------------------------------------
# Spoolman-Client: Filament-Felder und Merge
# ---------------------------------------------------------------------------

@pytest.fixture
async def client():
    fake = FakeSpoolman()
    c = SpoolmanClient(lambda: "http://spoolman.test", transport=fake.transport())
    yield c, fake
    await c.close()


async def test_ensure_filament_fields_creates_both_once(client):
    c, fake = client
    assert await c.ensure_filament_fields() == ["stammsortiment", "mindestbestand_g"]
    fields = {f["key"]: f for f in fake.filament_fields}
    assert fields["stammsortiment"]["field_type"] == "boolean"
    assert fields["mindestbestand_g"]["field_type"] == "float" and fields["mindestbestand_g"]["unit"] == "g"
    assert await c.ensure_filament_fields() == []
    posts = [p for m, p, _ in fake.requests if m == "POST" and p.startswith("/field/")]
    assert posts == ["/field/filament/stammsortiment", "/field/filament/mindestbestand_g"]
    assert not any(f["key"] == "stammsortiment" for f in fake.fields)   # nicht an der Spule


async def test_ensure_field_entity_parameter(client):
    c, fake = client
    assert await c._ensure_field("shop", "Shop", "text", "filament") is True
    assert await c._ensure_field("shop", "Shop", "text", "spool") is True
    assert {f["key"] for f in fake.filament_fields} == {"shop"} and "shop" in {f["key"] for f in fake.fields}
    with pytest.raises(ValueError):
        await c._ensure_field("x", "X", "text", "vendor")


async def test_filament_extra_merge_keeps_other_fields(client):
    """Spoolman 0.22.1 ersetzt beim Filament-PATCH alle Extras → SpoolDesk muss das komplette Dict schicken."""
    c, fake = client
    fake.filament_fields.append({"key": "shop", "field_type": "text"})
    f = fake.add_filament(extra={"shop": '"Amazon"', "nozzle_temperature": "[190, 230]"})
    updated = await c.update_filament_extra(f["id"], {"stammsortiment": True, "mindestbestand_g": 1500.0})
    # Felder wurden bei Bedarf angelegt; unbekannte Keys (nozzle_temperature) werden nicht mitgeschickt
    assert updated["extra"] == {"shop": '"Amazon"', "stammsortiment": "true", "mindestbestand_g": "1500.0"}
    patch = [b for m, p, b in fake.requests if m == "PATCH" and p == f"/filament/{f['id']}"][-1]
    assert set(patch) == {"extra"} and patch["extra"]["shop"] == '"Amazon"'
    # None = Feld entfernen, Rest bleibt
    updated = await c.update_filament_extra(f["id"], {"mindestbestand_g": None})
    assert updated["extra"] == {"shop": '"Amazon"', "stammsortiment": "true"}
    # keine Änderung → kein PATCH
    before = len(fake.requests)
    await c.update_filament_extra(f["id"], {"stammsortiment": True})
    assert not any(m == "PATCH" for m, _, _ in fake.requests[before:])


async def test_raw_extra_and_own_change_marker(client):
    c, fake = client
    await c.ensure_filament_fields()
    f = fake.add_filament()
    with c.acting_as(logic.SOURCE_TELEGRAM):
        await c.update_filament_extra(f["id"], raw_extra={"stammsortiment": json.dumps(True)})
    assert fake.filaments[f["id"]]["extra"]["stammsortiment"] == "true"
    assert c.consume_filament_mark(f["id"]) == logic.SOURCE_TELEGRAM
    assert c.consume_filament_mark(f["id"]) is None
