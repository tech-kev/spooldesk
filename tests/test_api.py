import json

import httpx
import pytest

from app import importer, logic
from app.main import build_context, create_app
from app.spoolman import SpoolmanClient
from tests.fakes import FakeSpoolman


@pytest.fixture
async def app_env(tmp_path):
    fake = FakeSpoolman()
    holder = {}

    async def factory():
        client = SpoolmanClient(lambda: "http://spoolman.test", transport=fake.transport())
        ctx = await build_context(tmp_path / "app.db", start_services=False, spoolman=client)
        await client.ensure_verpackt_field()
        holder["ctx"] = ctx
        return ctx

    app = create_app(factory)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
            yield http, fake, holder["ctx"]


async def setup_login(http):
    r = await http.post("/setup", data={"password": "geheim123", "password2": "geheim123"})
    assert r.status_code == 303
    return r


async def test_setup_then_login_flow(app_env):
    http, fake, ctx = app_env
    r = await http.get("/")
    assert r.status_code == 303 and r.headers["location"] == "/setup"
    assert (await http.get("/api/spools")).status_code == 401

    r = await http.post("/setup", data={"password": "kurz", "password2": "kurz"})
    assert "mindestens 8" in r.text
    r = await setup_login(http)
    cookie = r.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie and "max-age=" in cookie
    assert ctx.settings.password_hash.startswith("$argon2")

    assert (await http.get("/")).status_code == 200
    # Setup ist danach gesperrt
    r = await http.post("/setup", data={"password": "andersalt1", "password2": "andersalt1"})
    assert r.headers["location"] == "/login"

    await http.post("/logout")
    http.cookies.clear()
    assert (await http.get("/api/status")).status_code == 401
    r = await http.post("/login", data={"password": "falsch!!"})
    assert "Falsches Passwort" in r.text
    r = await http.post("/login", data={"password": "geheim123"})
    assert r.status_code == 303
    assert (await http.get("/api/status")).status_code == 200


async def test_all_pages_and_api_protected(app_env):
    http, _, _ = app_env
    await setup_login(http)
    http.cookies.clear()
    for path in ("/", "/spulen", "/beschriften", "/import", "/verlauf", "/einstellungen"):
        r = await http.get(path)
        assert r.status_code == 303 and r.headers["location"] == "/login", path
    assert (await http.get("/inventur")).status_code == 303
    for path in ("/api/spools", "/api/settings", "/api/history", "/api/events", "/api/inventory"):
        assert (await http.get(path)).status_code == 401, path
    assert (await http.get("/healthz")).status_code == 200
    assert (await http.get("/static/favicon.svg")).status_code == 200


async def test_pages_render(app_env):
    http, _, _ = app_env
    await setup_login(http)
    for path in ("/", "/spulen", "/beschriften", "/import", "/verlauf", "/einstellungen", "/inventur"):
        r = await http.get(path)
        assert r.status_code == 200 and "SpoolDesk" in r.text, path


async def test_secrets_never_returned(app_env):
    http, _, ctx = app_env
    await setup_login(http)
    r = await http.post("/api/settings/secret", json={"key": "openrouter_api_key", "value": "sk-or-supersecret"})
    assert r.status_code == 200
    assert "supersecret" not in r.text
    assert r.json()["secrets"]["openrouter_api_key"] is True
    r = await http.get("/api/settings")
    assert "supersecret" not in r.text and "password_hash" not in r.text and "argon2" not in r.text
    assert ctx.settings.get("openrouter_api_key") == "sk-or-supersecret"
    r = await http.post("/api/settings/secret", json={"key": "openrouter_api_key", "value": None})
    assert r.json()["secrets"]["openrouter_api_key"] is False
    assert (await http.post("/api/settings/secret", json={"key": "password_hash", "value": "x"})).status_code == 400


async def test_settings_are_normalized(app_env):
    http, _, ctx = app_env
    await setup_login(http)
    r = await http.put("/api/settings", json={"spoolman_url": "192.168.0.198:7912/api/v1/", "scale_ip": "http://10.0.0.5/"})
    data = r.json()
    assert data["spoolman_url"] == "http://192.168.0.198:7912"
    assert data["scale_ip"] == "10.0.0.5"


async def test_spools_list_and_number_flow(app_env):
    http, fake, _ = app_env
    await setup_login(http)
    a = fake.add_spool(location="1", extra={"verpackt": "false", "nfc_id": json.dumps("4:a")})
    b = fake.add_spool(location="3", extra={"verpackt": "true", "nfc_id": json.dumps("4:old")})
    new = fake.add_spool(extra={"verpackt": "true"})
    r = (await http.get("/api/spools")).json()
    assert r["next_number"] == 2
    assert r["counts"] == {"unbeschriftet": 1, "verpackt": 1, "im_einsatz": 1, "leer": 0, "leerspule": 0}
    assert [s["id"] for s in (await http.get("/api/spools?state=unbeschriftet")).json()["spools"]] == [new["id"]]

    # Konflikt: Nummer 3 ist belegt
    r = await http.post(f"/api/spools/{new['id']}/number", json={"number": 3, "packed": True})
    assert r.status_code == 409 and r.json()["conflict"]["id"] == b["id"]
    assert "location" not in fake.spools[new["id"]]

    # Mit Bestätigung: alte Spule archivieren, nfc_id leeren, Nummer übernehmen
    r = await http.post(f"/api/spools/{new['id']}/number", json={"number": 3, "packed": True, "archive_conflict": True})
    assert r.status_code == 200
    assert fake.spools[b["id"]]["archived"] is True
    assert logic.nfc_id(fake.spools[b["id"]]) == ""
    assert fake.spools[new["id"]]["location"] == "3"
    assert fake.spools[new["id"]]["extra"]["verpackt"] == "true"
    assert (await http.get("/api/next-number")).json()["next_number"] == 2

    # Nummer ohne Tag → bleibt "Unbeschriftet" (Tag fehlt), nie "Im Einsatz"
    s = (await http.get(f"/api/spools/{new['id']}")).json()["spool"]
    assert s["state"] == "unbeschriftet" and s["needs_tag"] and s["state_label"] == "Tag fehlt"
    assert new["id"] in [x["id"] for x in (await http.get("/api/spools?state=unbeschriftet")).json()["spools"]]

    # Auspacken
    r = await http.post(f"/api/spools/{new['id']}/unpack")
    assert r.json()["spool"]["packed"] is False
    assert r.json()["spool"]["state"] == "unbeschriftet"

    # Archivieren nur mit Bestätigung
    assert (await http.post(f"/api/spools/{a['id']}/archive", json={})).status_code == 400
    r = await http.post(f"/api/spools/{a['id']}/archive", json={"confirm": True})
    assert r.json()["spool"]["state"] == "leer"
    assert (await http.get("/api/next-number")).json()["next_number"] == 1

    # Suche
    found = (await http.get("/api/spools?q=3")).json()["spools"]
    assert [s["id"] for s in found] == [new["id"]]


async def test_write_tag_offline_returns_409(app_env):
    http, fake, _ = app_env
    await setup_login(http)
    s = fake.add_spool(location="1")
    r = await http.post(f"/api/spools/{s['id']}/write-tag", json={})
    assert r.status_code == 409 and "offline" in r.json()["detail"]


async def test_legacy_migration(app_env):
    http, fake, _ = app_env
    await setup_login(http)
    s = fake.add_spool(location="Verpackt")
    assert len((await http.get("/api/legacy")).json()["spools"]) == 1
    assert (await http.post("/api/legacy/migrate", json={})).status_code == 400
    r = await http.post("/api/legacy/migrate", json={"confirm": True})
    assert r.json()["migrated"] == [s["id"]]
    assert fake.spools[s["id"]]["location"] == ""
    assert fake.spools[s["id"]]["extra"]["verpackt"] == "true"


async def test_password_change(app_env):
    http, _, _ = app_env
    await setup_login(http)
    r = await http.post("/api/settings/password", json={"current": "falsch", "new": "neuespasswort"})
    assert r.status_code == 400
    r = await http.post("/api/settings/password", json={"current": "geheim123", "new": "neuespasswort"})
    assert r.status_code == 200
    assert (await http.get("/api/status")).status_code == 200  # aktuelle Session bleibt


async def test_history_clear_requires_confirm(app_env):
    http, _, ctx = app_env
    await setup_login(http)
    await ctx.db.add_history(kind="scale", action="connected", source="system")
    assert (await http.post("/api/history/clear", json={})).status_code == 400
    assert len((await http.get("/api/history")).json()["entries"]) == 1
    await http.post("/api/history/clear", json={"confirm": True})
    assert (await http.get("/api/history")).json()["entries"] == []


# --- KI-Import -------------------------------------------------------------------

BAMBU_EXT = [
    {"id": "bambulab_pla_jadewhite_1000_175_n", "manufacturer": "Bambu Lab", "name": "Jade White", "material": "PLA",
     "density": 1.26, "weight": 1000.0, "spool_weight": 250.0, "diameter": 1.75, "color_hex": "FFFFFF",
     "extruder_temp": 220, "bed_temp": 35},
    {"id": "bambulab_pla_matteivorywhite_1000_175_n", "manufacturer": "Bambu Lab", "name": "Matte Ivory White",
     "material": "PLA", "density": 1.32, "weight": 1000.0, "spool_weight": 250.0, "diameter": 1.75,
     "color_hex": "FFFFF6", "extruder_temp": 220, "bed_temp": 35},
    {"id": "bambulab_petg_hfblack_1000_175_n", "manufacturer": "Bambu Lab", "name": "HF Black", "material": "PETG",
     "density": 1.25, "weight": 1000.0, "spool_weight": 250.0, "diameter": 1.75, "color_hex": "000000"},
]


def test_matching_order_existing_then_db_then_new():
    filaments = [{"id": 7, "name": "Jade White", "material": "PLA", "vendor": {"name": "Bambu Lab"},
                  "external_id": "bambulab_pla_jadewhite_1000_175_n", "weight": 1000, "color_hex": "FFFFFF"}]
    item = {"vendor": "Bambu Lab", "material": "PLA", "product_line": "Basic", "color_name": "Jade White",
            "quantity": 2, "weight_g": 1000}
    c = importer.match_item(item, filaments, BAMBU_EXT)["choice"]
    assert c["kind"] == "existing" and c["filament_id"] == 7  # nicht erneut aus SpoolmanDB
    matte = {"vendor": "Bambu Lab", "material": "PLA Matte", "product_line": "Matte", "color_name": "Ivory White",
             "quantity": 1, "weight_g": 1000}
    m = importer.match_item(matte, filaments, BAMBU_EXT)["choice"]
    assert m["kind"] == "spoolmandb" and m["external_id"] == "bambulab_pla_matteivorywhite_1000_175_n"
    assert m["color_hex"] == "FFFFF6"
    unknown = {"vendor": "Bambu Lab", "material": "PLA", "product_line": "Galaxy", "color_name": "Purple Haze",
               "quantity": 1, "weight_g": 1000}
    n = importer.match_item(unknown, filaments, BAMBU_EXT)["choice"]
    assert n["kind"] == "new" and n["color_hex"] is None and n["name"] == "Galaxy Purple Haze"


def test_matching_prefers_product_line_over_plain_color():
    ext = BAMBU_EXT + [
        {"id": "bambulab_pla_gold_1000_175_n", "manufacturer": "Bambu Lab", "name": "Gold", "material": "PLA",
         "density": 1.26, "weight": 1000.0, "diameter": 1.75, "color_hex": "E4BD68"},
        {"id": "bambulab_pla_silk+gold_1000_175_n", "manufacturer": "Bambu Lab", "name": "Silk+ Gold",
         "material": "PLA", "density": 1.32, "weight": 1000.0, "diameter": 1.75, "color_hex": "F4A925"},
    ]
    silk = {"vendor": "Bambu Lab", "material": "PLA", "product_line": "Silk+", "color_name": "Gold",
            "quantity": 1, "weight_g": 1000}
    assert importer.match_item(silk, [], ext)["choice"]["external_id"] == "bambulab_pla_silk+gold_1000_175_n"
    basic = dict(silk, product_line="Basic")
    assert importer.match_item(basic, [], ext)["choice"]["external_id"] == "bambulab_pla_gold_1000_175_n"


def test_matching_petg_hf():
    item = {"vendor": "Bambu Lab", "material": "PETG", "product_line": "HF", "color_name": "Black",
            "quantity": 1, "weight_g": 1000}
    c = importer.match_item(item, [], BAMBU_EXT)["choice"]
    assert c["kind"] == "spoolmandb" and c["external_id"] == "bambulab_petg_hfblack_1000_175_n"


async def test_commit_creates_no_duplicate_filaments(app_env):
    http, fake, _ = app_env
    await setup_login(http)
    fake.external = BAMBU_EXT
    ext_id = "bambulab_pla_matteivorywhite_1000_175_n"
    positions = [
        {"kind": "spoolmandb", "external_id": ext_id, "quantity": 2, "price": 13.74},
        {"kind": "spoolmandb", "external_id": ext_id, "quantity": 1, "price": 13.74},  # gleiche Farbe, 2. Zeile
        {"kind": "new", "vendor": "Bambu Lab", "material": "PLA", "name": "Galaxy Purple", "quantity": 1, "weight": 1000},
    ]
    assert (await http.post("/api/import/commit", json={"positions": positions})).status_code == 400
    r = await http.post("/api/import/commit", json={"confirm": True, "positions": positions})
    assert r.status_code == 200, r.text
    spools = r.json()["spools"]
    assert len(spools) == 4
    assert all(s["state"] == "unbeschriftet" and s["packed"] for s in spools)
    assert len(fake.filaments) == 2
    from_db = next(f for f in fake.filaments.values() if f.get("external_id") == ext_id)
    assert from_db["color_hex"] == "FFFFF6" and from_db["spool_weight"] == 250.0
    assert from_db["vendor"]["id"] == 1  # vorhandener Vendor wiederverwendet
    new_f = next(f for f in fake.filaments.values() if f["name"] == "Galaxy Purple")
    assert "color_hex" not in new_f  # Farbe nie geschätzt
    spool_posts = [b for m, p, b in fake.requests if m == "POST" and p == "/spool"]
    assert all("spool_weight" not in b and "location" not in b for b in spool_posts)
    assert spool_posts[0]["price"] == 13.74

    # Zweiter Import derselben Farbe nutzt das nun vorhandene Filament
    r = await http.post("/api/import/commit", json={"confirm": True, "positions": positions[:1]})
    assert len(fake.filaments) == 2


def _openrouter_transport(responses):
    calls = []

    def handler(request):
        calls.append(json.loads(request.content))
        content = responses[len(calls) - 1]
        return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})

    return httpx.MockTransport(handler), calls


async def test_analyze_retries_once_on_invalid_json():
    valid = json.dumps({"items": [{"vendor": "Bambu Lab", "material": "PLA", "product_line": "Basic",
                                   "color_name": "Jade White", "quantity": 2, "weight_g": 1000, "price": 13.74,
                                   "article_number": "10100", "is_refill": True}], "currency": "EUR", "notes": None})
    transport, calls = _openrouter_transport(["das ist kein json", valid])
    result = await importer.analyze(api_key="k", model="m", files=[("r.pdf", "application/pdf", b"%PDF-1.4")],
                                    text="", transport=transport)
    assert len(calls) == 2
    assert result.items[0].quantity == 2
    first = calls[0]
    parts = first["messages"][1]["content"]
    assert parts[1]["type"] == "file" and parts[1]["file"]["file_data"].startswith("data:application/pdf;base64,")
    assert first["response_format"]["type"] == "json_schema"
    assert "ungültig" in calls[1]["messages"][-1]["content"]


async def test_analyze_fails_after_second_invalid():
    transport, calls = _openrouter_transport(['{"items": [{"vendor": ""}]}', "nope"])
    with pytest.raises(importer.ImportError_):
        await importer.analyze(api_key="k", model="m", files=[], text="3x PLA", transport=transport)
    assert len(calls) == 2


def test_build_content_image_and_text():
    parts = importer.build_content([("a.jpg", "image/jpeg", b"\xff\xd8")], "Hallo")
    assert parts[0]["type"] == "text" and "Hallo" in parts[0]["text"]
    assert parts[1]["image_url"]["url"].startswith("data:image/jpeg;base64,")
    with pytest.raises(importer.ImportError_):
        importer.build_content([("x.zip", "application/zip", b"PK")], "")


async def test_missing_spool_returns_404(app_env):
    http, _, _ = app_env
    await setup_login(http)
    r = await http.get("/api/spools/999")
    assert r.status_code == 404


async def test_inventory_api_flow(app_env):
    http, fake, ctx = app_env
    await setup_login(http)
    a = fake.add_spool(location="1", extra={"nfc_id": json.dumps("4:a")})
    b = fake.add_spool(location="2", extra={"nfc_id": json.dumps("4:b")})
    state = (await http.get("/api/inventory")).json()
    assert state["active"] is None and state["last_report"] is None
    r = await http.post("/api/inventory/start")
    assert r.status_code == 200 and len(r.json()["items"]) == 2
    assert (await http.post("/api/inventory/start")).status_code == 409
    found = (await http.get("/api/inventory/lookup?number=2")).json()["items"]
    assert [i["spool_id"] for i in found] == [b["id"]]
    assert (await http.post(f"/api/inventory/items/{b['id']}/confirm")).json()["item"]["state"] == "confirmed"
    assert (await http.post("/api/inventory/phase", json={"phase": "evaluate"})).json()["active"]["phase"] == "evaluate"
    p = (await http.post("/api/inventory/params", json={"bag_weight": 12, "threshold": 25})).json()
    assert p == {"bag_weight": 12.0, "threshold": 25.0}
    assert ctx.settings.get("inventory_bag_weight") == "12.0"
    ev = (await http.get("/api/inventory/evaluation")).json()
    assert [m["spool_id"] for m in ev["missing"]] == [a["id"]] and ev["archive_count"] == 1
    await http.post(f"/api/inventory/items/{a['id']}/archive", json={"archive": False})
    assert (await http.post("/api/inventory/apply", json={})).status_code == 400
    r = await http.post("/api/inventory/apply", json={"confirm": True})
    assert r.json()["ok"] and fake.spools[a["id"]]["archived"] is False
    state = (await http.get("/api/inventory")).json()
    assert state["active"] is None and "Inventur #" in state["last_report"]["report"]
    # Neue Inventur mit Vorschlag aus den Settings, dann abbrechen
    r = await http.post("/api/inventory/start")
    assert r.json()["params"]["bag_weight"] == 12.0
    assert (await http.post("/api/inventory/abort", json={"reset": True})).status_code == 400
    assert (await http.post("/api/inventory/abort", json={"confirm": True, "reset": False})).json()["ok"]


async def test_inventory_archive_now_requires_confirm(app_env):
    http, fake, _ = app_env
    await setup_login(http)
    s = fake.add_spool(location="5", remaining=0.0)
    await http.post("/api/inventory/start")
    assert (await http.post(f"/api/inventory/items/{s['id']}/archive-now", json={})).status_code == 400
    r = await http.post(f"/api/inventory/items/{s['id']}/archive-now", json={"confirm": True})
    assert r.json()["item"]["state"] == "archived" and fake.spools[s["id"]]["archived"] is True


def _result(items, discount=None):
    return importer.ImportResult.model_validate({"items": items, "currency": "EUR", "order_discount": discount})


def _it(qty, unit=None, line=None, price=None):
    return {"vendor": "Bambu Lab", "material": "PLA", "product_line": "Basic", "color_name": "Jade White",
            "quantity": qty, "weight_g": 1000, "unit_price": unit, "line_total": line, "price": price}


def test_unit_price_from_line_total_and_unit():
    r = importer.compute_unit_prices(_result([_it(3, unit=13.74, line=41.22)]))
    assert r.items[0].price == 13.74 and r.items[0].price_note is None
    r = importer.compute_unit_prices(_result([_it(3, unit=13.74)]))
    assert r.items[0].price == 13.74


def test_line_total_mistaken_as_unit_price_is_divided():
    r = importer.compute_unit_prices(_result([_it(3, unit=41.22, line=41.22)]))
    assert r.items[0].price == 13.74 and "÷ 3" in r.items[0].price_note


def test_line_discount_wins_over_unit_price():
    r = importer.compute_unit_prices(_result([_it(4, unit=15.99, line=54.37)]))  # 15 % Zeilenrabatt
    assert r.items[0].price == 13.59 and "abweichend" in r.items[0].price_note


def test_order_discount_distributed_proportionally():
    r = importer.compute_unit_prices(_result([_it(2, unit=10.0, line=20.0), _it(1, unit=20.0, line=20.0)], discount=4.0))
    assert [i.price for i in r.items] == [9.0, 18.0]  # je 2 € Anteil
    assert all("Bestellrabatt" in i.price_note for i in r.items)


def test_missing_prices_stay_empty_and_legacy_price_field():
    r = importer.compute_unit_prices(_result([_it(2), _it(2, price=12.5)]))
    assert r.items[0].price is None and r.items[1].price == 12.5


# --- Artikelnummer & englische Farbnamen ------------------------------------------

def test_translate_color():
    assert importer.translate_color("Jade-Weiß") == "Jade White"
    assert importer.translate_color("Schwarz") == "Black"
    assert importer.translate_color("Durchsichtiges Hellblau") == "Translucent Light Blue"
    assert importer.translate_color("Black") is None  # schon englisch


def _bambu(color, en=None, article=None, line="Basic", material="PLA"):
    return {"vendor": "Bambu Lab", "material": material, "product_line": line, "color_name": color,
            "color_name_en": en, "quantity": 1, "weight_g": 1000, "article_number": article}


BAMBU_FILAMENTS = [
    {"id": 13, "name": "Black", "material": "PLA", "vendor": {"name": "Bambu Lab"}, "weight": 1000, "article_number": "10101"},
    {"id": 7, "name": "Jade White", "material": "PLA", "vendor": {"name": "Bambu Lab"}, "weight": 1000},
    {"id": 8, "name": "Silber", "material": "PLA", "vendor": {"name": "Material4Print"}, "weight": 1000},
]


def test_article_number_match_wins_even_with_german_color():
    c = importer.match_item(_bambu("Schwarz", article="10101"), BAMBU_FILAMENTS, [])["choice"]
    assert c["kind"] == "existing" and c["filament_id"] == 13


def test_german_bambu_color_matches_english_spoolman_name():
    c = importer.match_item(_bambu("Jade-Weiß", article="10100"), BAMBU_FILAMENTS, [])["choice"]
    assert c["kind"] == "existing" and c["filament_id"] == 7  # über Übersetzung, Nummer fehlt noch
    c = importer.match_item(_bambu("Weiß Jade", en="Jade White"), BAMBU_FILAMENTS, [])["choice"]
    assert c["filament_id"] == 7  # englischer KI-Name hat Vorrang


def test_other_vendors_keep_german_names():
    item = {"vendor": "Material4Print", "material": "PLA", "product_line": None, "color_name": "Silber",
            "color_name_en": "Silver", "quantity": 1, "weight_g": 1000}
    c = importer.match_item(item, BAMBU_FILAMENTS, [])["choice"]
    assert c["kind"] == "existing" and c["filament_id"] == 8


def test_english_colors_only_for_bambu():
    r = importer.ImportResult.model_validate({"items": [
        _bambu("Schwarz", en="Black"), _bambu("Grau"),
        {"vendor": "Material4Print", "material": "PLA", "color_name": "Silber", "color_name_en": "Silver", "quantity": 1},
    ]})
    importer.english_colors(r)
    assert [(i.color_name, i.color_name_doc) for i in r.items] == [("Black", "Schwarz"), ("Gray", "Grau"),
                                                                     ("Silber", None)]
    new = importer.match_item(r.items[1].model_dump(), [], [])["choice"]
    assert new["kind"] == "new" and new["name"] == "Gray"


async def test_commit_backfills_article_number_but_never_overwrites(app_env):
    http, fake, _ = app_env
    await setup_login(http)
    f1 = fake.add_filament("Jade White", "PLA")
    f2 = fake.add_filament("Black", "PLA", article_number="10101")
    positions = [
        {"kind": "existing", "filament_id": f1["id"], "quantity": 1, "article_number": "10100"},
        {"kind": "existing", "filament_id": f2["id"], "quantity": 1, "article_number": "99999"},
    ]
    r = await http.post("/api/import/commit", json={"confirm": True, "positions": positions})
    assert r.status_code == 200, r.text
    assert fake.filaments[f1["id"]]["article_number"] == "10100"
    assert fake.filaments[f2["id"]]["article_number"] == "10101"
    # Nächster Import findet das Filament jetzt direkt über die Nummer
    c = importer.match_item(_bambu("Jade-Weiß", article="10100"), list(fake.filaments.values()), [])["choice"]
    assert c["filament_id"] == f1["id"] and c["score"] > 1


async def test_commit_sets_refill_and_creates_field(app_env):
    http, fake, _ = app_env
    await setup_login(http)
    f = fake.add_filament("Brown", "PLA")
    assert not any(x["key"] == "refill" for x in fake.fields)
    positions = [
        {"kind": "existing", "filament_id": f["id"], "quantity": 2, "refill": True},
        {"kind": "existing", "filament_id": f["id"], "quantity": 1, "refill": False},
    ]
    r = await http.post("/api/import/commit", json={"confirm": True, "positions": positions})
    assert r.status_code == 200, r.text
    assert any(x["key"] == "refill" and x["field_type"] == "boolean" for x in fake.fields)
    extras = [b["extra"] for m, p, b in fake.requests if m == "POST" and p == "/spool"]
    assert [e.get("refill") for e in extras] == ["true", "true", "false"]
    assert all(e["verpackt"] == "true" for e in extras)
    # ohne Angabe wird nichts gesetzt
    fake.requests.clear()
    await http.post("/api/import/commit", json={"confirm": True,
                                                "positions": [{"kind": "existing", "filament_id": f["id"], "quantity": 1}]})
    extras = [b["extra"] for m, p, b in fake.requests if m == "POST" and p == "/spool"]
    assert "refill" not in extras[0]


def test_prompt_and_schema_cover_refill():
    assert "Nachfüllung" in importer.SYSTEM_PROMPT and "mit Spule" in importer.SYSTEM_PROMPT
    assert "is_refill" in importer.ITEM_SCHEMA["required"]
