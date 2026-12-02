"""Leerspulen: Spulentyp, Nummernvergabe, set_number-Prüfung, Archivieren mit zwei Wegen, Leerspule anlegen,
Tag schreiben auf die archivierte Dummy-Spule, Inventur."""

import json

import httpx
import pytest

from app import importer, logic
from app.main import build_context, create_app
from app.services.reels import ReelService
from app.spoolman import SpoolmanClient
from tests.fakes import FakeSpoolman
from tests.test_inventory import FakeSettings, make_service, measure

TRUE, FALSE = "true", "false"
STD, ABS = '"standard"', '"abs_asa"'


def spool(sid, location=None, *, archived=False, material="PLA", refill=None, leerspule=None, spulentyp=None):
    extra = {}
    if refill is not None:
        extra["refill"] = TRUE if refill else FALSE
    if leerspule is not None:
        extra["leerspule"] = TRUE if leerspule else FALSE
    if spulentyp is not None:
        extra["spulentyp"] = json.dumps(spulentyp)
    s = {"id": sid, "archived": archived, "extra": extra, "filament": {"material": material}}
    if location is not None:
        s["location"] = location
    return s


# ---------------------------------------------------------------------------
# Logik
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("material,expected", [
    ("ABS", "abs_asa"), ("ABS-GF", "abs_asa"), ("asa aero", "abs_asa"), (" ASA ", "abs_asa"),
    ("PLA", "standard"), ("PETG", "standard"), ("PLA-CF", "standard"), ("", "standard"), (None, "standard"),
])
def test_reel_type_for_material(material, expected):
    assert logic.reel_type_for_material(material) == expected


def test_reel_type_falls_back_to_material():
    assert logic.reel_type_of(spool(1, material="ABS")) == "abs_asa"
    assert logic.reel_type_of(spool(1, material="ABS", spulentyp="standard")) == "standard"
    assert logic.reel_type_of(spool(1, material="PLA", spulentyp="quatsch")) == "standard"


def test_free_empty_reels_and_next_normal_number():
    spools = [
        spool(1, "1"), spool(2, "2", archived=True, leerspule=True),          # freie Leerspule 2
        spool(3, "3", archived=True),                                         # archiviert ohne Flag → frei
        spool(4, "4", archived=True, leerspule=True), spool(5, "4"),          # Nummer 4 aktiv belegt → nicht frei
        spool(6, "x", archived=True, leerspule=True),                         # keine gültige Nummer
    ]
    assert set(logic.free_empty_reels(spools)) == {2}
    assert logic.next_free_number(spools) == 3
    spools.append(spool(7, "3", archived=True, leerspule=True))
    assert logic.next_free_number(spools) == 5


def test_duplicate_archived_numbers_highest_id_wins():
    spools = [spool(10, "7", archived=True, leerspule=True, material="ABS"),
              spool(12, "7", archived=True, leerspule=True, material="PLA"),
              spool(11, "7", archived=True, leerspule=False, material="ASA")]
    reel = logic.free_empty_reels(spools)[7]
    assert reel["id"] == 12 and logic.reel_type_of(reel) == "standard"


def test_suggest_number_refill_gets_matching_reel():
    spools = [spool(1, "1"), spool(2, "4", archived=True, leerspule=True, spulentyp="standard"),
              spool(3, "2", archived=True, leerspule=True, spulentyp="abs_asa"),
              spool(4, "3", archived=True, leerspule=True, material="PETG"),   # Typ aus Material → standard
              spool(20, refill=True, material="PLA"), spool(21, refill=True, material="ABS-GF"),
              spool(22, refill=False, material="PLA"), spool(23, material="PLA")]
    pla = logic.suggest_number(spools, spools[4])
    assert pla["number"] == 3 and pla["empty_reel"] and pla["warning"] is None
    abs_ = logic.suggest_number(spools, spools[5])
    assert abs_["number"] == 2 and abs_["empty_reel"] and abs_["reel_type"] == "abs_asa"
    with_reel = logic.suggest_number(spools, spools[6])
    assert with_reel["number"] == 5 and not with_reel["empty_reel"]       # mit Spule: nie eine Leerspule
    legacy = logic.suggest_number(spools, spools[7])
    assert legacy["refill_unknown"] and legacy["number"] == 5


def test_suggest_number_without_matching_reel_warns():
    spools = [spool(1, "1"), spool(2, "2", archived=True, leerspule=True, spulentyp="standard"),
              spool(20, refill=True, material="ASA")]
    s = logic.suggest_number(spools, spools[2])
    assert s["number"] == 3 and not s["empty_reel"]
    assert s["warning"] == "Keine freie Leerspule (Typ ABS/ASA) – Nummer 3 ist neu"
    # Umgekehrt: Standard-Refill bekommt nie eine ABS/ASA-Leerspule
    spools = [spool(2, "2", archived=True, leerspule=True, spulentyp="abs_asa"), spool(20, refill=True)]
    s = logic.suggest_number(spools, spools[1])
    assert s["number"] == 1 and "Typ Standard" in s["warning"]


def test_summarize_reel_fields():
    reel = spool(2, "2", archived=True, leerspule=True, material="ABS")
    s = logic.summarize(reel, free_reel_ids={2})
    assert s["state"] == "leer" and s["state_label"] == "Leerspule" and s["is_empty_reel_free"]
    assert s["leerspule"] and s["spulentyp"] == "abs_asa" and s["refill"] is None
    assert logic.summarize(reel)["state_label"] == "Leer"


def test_placeholder_filament_never_matches_import():
    placeholder = {"id": 9, "name": logic.PLACEHOLDER_FILAMENT_NAME, "vendor": None, "material": None}
    other = {"id": 1, "name": "Jade White", "vendor": {"name": "Bambu Lab"}, "material": "PLA"}
    assert importer.usable_filaments([placeholder, other]) == [other]


# ---------------------------------------------------------------------------
# API
# ---------------------------------------------------------------------------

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
            r = await http.post("/setup", data={"password": "geheim123", "password2": "geheim123"})
            assert r.status_code == 303
            yield http, fake, holder["ctx"]


def reel_fields(fake):
    for key, ftype in (("refill", "boolean"), ("leerspule", "boolean"), ("spulentyp", "text")):
        if not any(f["key"] == key for f in fake.fields):
            fake.fields.append({"key": key, "field_type": ftype})


async def test_set_number_checks_empty_reel_type(app_env):
    http, fake, ctx = app_env
    reel_fields(fake)
    pla = fake.add_filament("Jade White", "PLA")
    abs_ = fake.add_filament("Black", "ABS")
    fake.add_spool(pla["id"], location="12", archived=True, extra={"leerspule": TRUE, "spulentyp": ABS})
    fake.add_spool(pla["id"], location="4", archived=True, extra={"leerspule": TRUE, "spulentyp": STD})
    old_dup = fake.add_spool(pla["id"], location="4", archived=True, extra={"leerspule": TRUE})
    pla_refill = fake.add_spool(pla["id"], extra={"refill": TRUE, "verpackt": TRUE})
    pla_reel = fake.add_spool(pla["id"], extra={"refill": FALSE, "verpackt": TRUE})
    abs_refill = fake.add_spool(abs_["id"], extra={"refill": TRUE, "verpackt": TRUE})

    r = await http.post(f"/api/spools/{pla_refill['id']}/number", json={"number": 12})
    assert r.status_code == 409
    assert r.json()["detail"] == "Nr. 12 ist eine ABS/ASA-Leerspule, nur für ABS/ASA-Refills"
    assert r.json()["reason"] == "wrong_type" and r.json()["empty_reel"]["number"] == 12

    r = await http.post(f"/api/spools/{pla_reel['id']}/number", json={"number": 4})
    assert r.status_code == 409 and r.json()["reason"] == "not_refill"
    assert "kein Refill" in r.json()["detail"]

    r = await http.post(f"/api/spools/{abs_refill['id']}/number", json={"number": 4})
    assert r.status_code == 409 and r.json()["reason"] == "wrong_type"

    # Passend: Standard-Refill übernimmt Leerspule 4 → leerspule=false an ALLEN archivierten Spulen mit Nr. 4
    r = await http.post(f"/api/spools/{pla_refill['id']}/number", json={"number": 4})
    assert r.status_code == 200, r.text
    assert r.json()["took_empty_reel"]["number"] == 4
    assert fake.spools[pla_refill["id"]]["location"] == "4"
    for s in fake.spools.values():
        if s["archived"] and s.get("location") == "4":
            assert s["extra"]["leerspule"] == FALSE
    assert fake.spools[old_dup["id"]]["extra"]["leerspule"] == FALSE

    # Ausnahme: Leerspule auflösen & Nummer übernehmen
    r = await http.post(f"/api/spools/{pla_reel['id']}/number", json={"number": 12, "dissolve_empty_reel": True})
    assert r.status_code == 200 and r.json()["took_empty_reel"]["number"] == 12
    assert all(s["extra"].get("leerspule") != TRUE for s in fake.spools.values() if s.get("location") == "12")


async def test_set_number_legacy_refill_unknown(app_env):
    http, fake, ctx = app_env
    reel_fields(fake)
    f = fake.add_filament()
    fake.add_spool(f["id"], location="3", archived=True, extra={"leerspule": TRUE})
    legacy = fake.add_spool(f["id"], extra={"verpackt": TRUE})

    r = await http.get(f"/api/next-number?spool_id={legacy['id']}")
    body = r.json()
    assert body["suggestion"]["refill_unknown"] is True and body["next_number"] == 1
    assert body["free_empty_reels"] == [{"number": 3, "reel_type": "standard", "reel_type_label": "Standard",
                                         "spool_id": 1}]

    r = await http.post(f"/api/spools/{legacy['id']}/number", json={"number": 3})
    assert r.status_code == 409 and r.json()["reason"] == "refill_unknown"
    # UI fragt "Refill oder mit Spule?" und schickt die Antwort mit
    r = await http.post(f"/api/spools/{legacy['id']}/refill", json={"refill": True})
    assert r.json()["spool"]["refill"] is True
    r = await http.get(f"/api/next-number?spool_id={legacy['id']}")
    assert r.json()["suggestion"]["number"] == 3 and r.json()["suggestion"]["empty_reel"]
    r = await http.post(f"/api/spools/{legacy['id']}/number", json={"number": 3, "refill": True})
    assert r.status_code == 200 and r.json()["spool"]["number"] == 3


async def test_takeover_of_active_number_stays_normal_archive(app_env):
    http, fake, ctx = app_env
    reel_fields(fake)
    f = fake.add_filament()
    old = fake.add_spool(f["id"], location="5", extra={"nfc_id": '"x"'})
    new = fake.add_spool(f["id"], extra={"verpackt": TRUE, "refill": TRUE})
    r = await http.post(f"/api/spools/{new['id']}/number", json={"number": 5, "archive_conflict": True})
    assert r.status_code == 200 and r.json()["archived_conflict"] == old["id"]
    assert fake.spools[old["id"]]["archived"] is True
    assert fake.spools[old["id"]]["extra"].get("leerspule") != TRUE


async def test_archive_keep_reel_and_gone(app_env):
    http, fake, ctx = app_env
    abs_ = fake.add_filament("Black", "ABS-GF")
    a = fake.add_spool(abs_["id"], location="7", extra={"nfc_id": '"uid-a"', "verpackt": FALSE})
    b = fake.add_spool(abs_["id"], location="8", extra={"nfc_id": '"uid-b"'})

    r = await http.post(f"/api/spools/{a['id']}/archive", json={"confirm": True, "keep_reel": True})
    assert r.status_code == 200
    s = fake.spools[a["id"]]
    assert s["archived"] is True and s["location"] == "7"
    assert s["extra"]["leerspule"] == TRUE and s["extra"]["spulentyp"] == ABS and logic.nfc_id(s) == ""
    assert s["extra"]["verpackt"] == FALSE  # andere Extras bleiben erhalten
    assert r.json()["spool"]["is_empty_reel_free"] and r.json()["spool"]["state_label"] == "Leerspule"
    assert {f["key"] for f in fake.fields} >= {"leerspule", "spulentyp"}  # bei Bedarf angelegt

    r = await http.post(f"/api/spools/{b['id']}/archive", json={"confirm": True, "keep_reel": False})
    s = fake.spools[b["id"]]
    assert s["archived"] is True and s["extra"].get("leerspule") != TRUE and logic.nfc_id(s) == ""

    # Archivierdatum kommt aus dem Verlauf (hier ohne Watcher → Eintrag wie vom Watcher nachbilden)
    lst = (await http.get("/api/spools?state=leerspule")).json()
    assert lst["spools"][0]["reel"]["since"] is None
    await ctx.db.add_history(kind="spool", action="updated", source="tool", spool_id=a["id"], ts=1234.0,
                             diff={"fields": {"archived": [False, True]}, "other": []})
    lst = (await http.get("/api/spools?state=leerspule")).json()
    assert [x["number"] for x in lst["spools"]] == [7]
    assert lst["spools"][0]["reel"]["origin"] == "Bambu Lab ABS-GF Black"
    assert lst["spools"][0]["reel"]["since"] == 1234.0
    assert lst["counts"]["leerspule"] == 1 and lst["counts"]["leer"] == 1
    assert lst["free_empty_reels"][0]["reel_type"] == "abs_asa"
    # nächste normale Nummer überspringt die Leerspule 7 (8 ist frei geworden)
    assert lst["next_number"] == 1

    r = await http.post(f"/api/empty-reels/{a['id']}/dissolve", json={"confirm": True})
    assert r.status_code == 200 and r.json()["number"] == 7
    assert fake.spools[a["id"]]["extra"]["leerspule"] == FALSE
    assert (await http.post(f"/api/empty-reels/{a['id']}/dissolve", json={"confirm": True})).status_code == 409


async def test_create_empty_reel_with_placeholder_filament(app_env):
    http, fake, ctx = app_env
    f = fake.add_filament()
    fake.add_spool(f["id"], location="1")
    fake.add_spool(f["id"], location="2", archived=True)                        # archiviert ohne Flag: ok
    fake.add_spool(f["id"], location="3", archived=True, extra={})

    assert (await http.post("/api/empty-reels", json={"number": 2, "reel_type": "abs_asa"})).status_code == 400
    r = await http.post("/api/empty-reels", json={"number": 2, "reel_type": "abs_asa", "confirm": True})
    assert r.status_code == 200, r.text
    created = fake.spools[r.json()["spool"]["id"]]
    assert created["archived"] is True and created["location"] == "2" and created["initial_weight"] == 0
    assert created["extra"]["leerspule"] == TRUE and created["extra"]["spulentyp"] == ABS
    placeholder_id = int(ctx.settings.get("leerspule_filament_id"))
    placeholder = fake.filaments[placeholder_id]
    assert placeholder["name"] == logic.PLACEHOLDER_FILAMENT_NAME and placeholder["vendor"] is None
    assert placeholder["density"] == 1.24 and placeholder["diameter"] == 1.75 and "material" not in placeholder
    assert r.json()["spool"]["placeholder"] and r.json()["spool"]["is_empty_reel_free"]

    # Nummer einer aktiven Spule bzw. einer freien Leerspule → Fehler
    r = await http.post("/api/empty-reels", json={"number": 1, "reel_type": "standard", "confirm": True})
    assert r.status_code == 409 and "aktive Spule" in r.json()["detail"]
    r = await http.post("/api/empty-reels", json={"number": 2, "reel_type": "standard", "confirm": True})
    assert r.status_code == 409 and "Leerspule" in r.json()["detail"]

    # Platzhalter nur einmal anlegen
    r = await http.post("/api/empty-reels", json={"number": 3, "reel_type": "standard", "confirm": True})
    assert r.status_code == 200
    assert sum(1 for x in fake.filaments.values() if x["name"] == logic.PLACEHOLDER_FILAMENT_NAME) == 1
    # Platzhalter in Spoolman gelöscht → neu anlegen
    del fake.filaments[placeholder_id]
    r = await http.post("/api/empty-reels", json={"number": 9, "reel_type": "standard", "confirm": True})
    assert r.status_code == 200
    assert int(ctx.settings.get("leerspule_filament_id")) != placeholder_id

    # Herkunft "leer gekauft"
    lst = (await http.get("/api/spools?state=leerspule")).json()
    assert {x["number"]: x["reel"]["origin"] for x in lst["spools"]} == {2: "leer gekauft", 3: "leer gekauft",
                                                                       9: "leer gekauft"}


async def test_reel_service_without_settings_entry_reuses_placeholder(env, fake):
    existing = fake.add_filament(logic.PLACEHOLDER_FILAMENT_NAME, None)
    existing["vendor"] = None
    service = ReelService(env.client, FakeSettings(), env.db)
    assert await service.placeholder_filament_id() == existing["id"]


# ---------------------------------------------------------------------------
# Tag schreiben auf die archivierte Dummy-Spule (Fake-FilaMan)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("mode", ["merge", "replace"])
async def test_write_tag_on_archived_dummy_reel(env, filaman, mode):
    service = ReelService(env.client, FakeSettings(), env.db)
    created = await service.create_empty_reel(14, "abs_asa")
    env.fake.extra_mode = mode  # "replace": FilaMans nfc_id-PATCH löscht die anderen Extras
    env.ip = filaman.address
    await env.scale.start()
    await env.wait_scale_online()

    result = await env.scale.write_tag(created["id"])
    await env.settle()
    stored = env.fake.spools[created["id"]]
    assert result["ok"] and logic.nfc_id(stored) == filaman.uid
    assert stored["archived"] is True and stored["location"] == "14"
    assert stored["extra"]["leerspule"] == TRUE and stored["extra"]["spulentyp"] == ABS
    payload = [m for m in filaman.received if m["type"] == "writeNfcTag"][0]["payload"]
    assert payload == {"color_hex": "FFFFFF", "type": "", "min_temp": "175", "max_temp": "275", "brand": "",
                       "sm_id": str(created["id"])}

    # Refill übernimmt die Nummer → Tag neu schreiben → nfc_id an der Dummy-Spule wird geleert
    abs_ = env.fake.add_filament("Black", "ABS")
    refill = env.fake.add_spool(abs_["id"], extra={"refill": TRUE, "verpackt": TRUE})
    result = await service.assign_number(refill["id"], 14)
    assert result["took_empty_reel"]["number"] == 14
    assert env.fake.spools[created["id"]]["extra"]["leerspule"] == FALSE
    await env.scale.write_tag(refill["id"])
    await env.settle()
    assert logic.nfc_id(env.fake.spools[refill["id"]]) == filaman.uid
    assert logic.nfc_id(env.fake.spools[created["id"]]) == ""


# ---------------------------------------------------------------------------
# Inventur
# ---------------------------------------------------------------------------

async def test_inventory_reel_tag_is_neutral_and_missing_spools_lose_reel(env, fake):
    reel_fields(fake)
    f = fake.add_filament()
    a = fake.add_spool(f["id"], location="1", extra={"nfc_id": '"a"'})
    b = fake.add_spool(f["id"], location="2", extra={"nfc_id": '"b"', "leerspule": TRUE})  # verirrtes Flag
    reel = fake.add_spool(f["id"], location="5", archived=True, extra={"leerspule": TRUE})
    old = fake.add_spool(f["id"], location="6", archived=True)
    await env.watcher.resync()
    svc = await make_service(env)
    await svc.start()

    await svc.on_tag({"state": "spool", "spool_id": reel["id"]})
    assert svc.card["phase"] == "reel"
    assert svc.card["message"] == "Leerspule #5 (Standard) – nicht Teil der Inventur"
    assert await svc.events() == []
    await svc.on_tag({"state": "spool", "spool_id": old["id"]})
    assert svc.card["phase"] == "error"

    await measure(env, a["id"], 700.0)
    ev = await svc.evaluation()
    assert [e["sm_id"] for e in ev["archived_found"]] == [str(old["id"])] and ev["unknown_tags"] == []
    await svc.apply()
    assert fake.spools[b["id"]]["archived"] is True
    assert fake.spools[b["id"]]["extra"]["leerspule"] == FALSE  # fehlende Spule ist weg → Nummer frei


async def test_inventory_archive_now_keep_reel(env, fake):
    f = fake.add_filament("Grey", "ASA")
    a = fake.add_spool(f["id"], location="3", extra={"nfc_id": '"a"'})
    await env.watcher.resync()
    svc = await make_service(env)
    await svc.start()
    await svc.archive_now(a["id"], keep_reel=True)
    s = fake.spools[a["id"]]
    assert s["archived"] and s["extra"]["leerspule"] == TRUE and s["extra"]["spulentyp"] == ABS
