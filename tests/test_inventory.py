import asyncio
import json

import pytest

from app import inventory as inv
from app import logic
from app.services.inventory import InventoryError, InventoryService

# ---------------------------------------------------------------------------
# Reine Logik
# ---------------------------------------------------------------------------

BEFORE = {"initial_weight": 1000.0, "used_weight": 200.0, "remaining_weight": 800.0, "spool_weight": 250.0,
          "filament_weight": 1000.0, "first_used": "2026-01-01T10:00:00Z", "last_used": "2026-02-01T10:00:00Z",
          "location": "12", "number": 12, "verpackt": False, "label": "Bambu Lab PLA Jade White"}


def test_minus_bag_raw_before():
    assert inv.result_remaining(BEFORE, 790.0, inv.CHOICE_MINUS_BAG, 15) == 775.0
    assert inv.result_remaining(BEFORE, 790.0, inv.CHOICE_RAW, 15) == 790.0
    assert inv.result_remaining(BEFORE, 790.0, inv.CHOICE_BEFORE, 15) == 800.0


def test_clamp_between_zero_and_start_weight():
    assert inv.result_remaining(BEFORE, 10.0, inv.CHOICE_MINUS_BAG, 15) == 0.0
    assert inv.result_remaining(BEFORE, 1100.0, inv.CHOICE_RAW, 15) == 1000.0
    assert inv.heavier_than_start(BEFORE, 1100.0, inv.CHOICE_RAW, 15)
    assert not inv.heavier_than_start(BEFORE, 990.0, inv.CHOICE_MINUS_BAG, 15)


def test_reset_initial_weight_case():
    # Volle, verpackte Spule im Beutel: Brutto 1265 > 1000 + 250 → Spoolman setzt initial=1015, used=0
    before = dict(BEFORE, used_weight=0.0, remaining_weight=1000.0)
    measured = 1015.0  # remaining nach reset_initial_weight
    assert inv.initial_was_reset(before, {"initial_weight": 1015.0})
    assert inv.result_remaining(before, measured, inv.CHOICE_MINUS_BAG, 15) == 1000.0
    payload = inv.patch_payload(before, measured, inv.CHOICE_MINUS_BAG, 15)
    assert payload == {"initial_weight": 1000.0, "first_used": before["first_used"],
                       "last_used": before["last_used"], "used_weight": 0.0}
    assert inv.heavier_than_start(before, 1030.0, inv.CHOICE_MINUS_BAG, 15)


def test_patch_payloads_are_absolute():
    p = inv.patch_payload(BEFORE, 790.0, inv.CHOICE_MINUS_BAG, 15)
    assert p == {"initial_weight": 1000.0, "first_used": "2026-01-01T10:00:00Z",
                 "last_used": "2026-02-01T10:00:00Z", "used_weight": 225.0}
    assert inv.patch_payload(BEFORE, 790.0, inv.CHOICE_RAW, 15)["used_weight"] == 210.0
    assert inv.patch_payload(BEFORE, 790.0, inv.CHOICE_BEFORE, 15)["used_weight"] == 200.0
    assert "remaining_weight" not in p


def test_start_weight_falls_back_to_filament_weight():
    before = dict(BEFORE, initial_weight=None, first_used=None, last_used=None)
    p = inv.patch_payload(before, 500.0, inv.CHOICE_MINUS_BAG, 0)
    assert p["initial_weight"] is None and p["first_used"] is None and p["last_used"] is None
    assert p["used_weight"] == 500.0  # 1000 (Filament) − 500


def test_default_choice_packed_uses_before():
    assert inv.default_choice(dict(BEFORE, verpackt=True)) == inv.CHOICE_BEFORE
    assert inv.default_choice(BEFORE) == inv.CHOICE_MINUS_BAG
    assert inv.effective_choice({"before": BEFORE, "choice": inv.CHOICE_RAW}) == inv.CHOICE_RAW
    assert inv.effective_choice({"before": dict(BEFORE, verpackt=True), "choice": None}) == inv.CHOICE_BEFORE


def test_is_measurement():
    a = {"remaining_weight": 800.0, "used_weight": 200.0, "initial_weight": 1000.0, "last_used": "x"}
    assert not inv.is_measurement(a, dict(a))
    assert inv.is_measurement(a, dict(a, remaining_weight=790.0))
    assert inv.is_measurement(a, dict(a, initial_weight=1015.0))
    assert inv.is_measurement(a, dict(a, last_used="y"))  # gleiches Gewicht erneut gemessen
    assert not inv.weight_changed(a, dict(a, last_used="y"))


def test_evaluate_lists_sums_and_marks():
    items = [
        {"spool_id": 1, "before": BEFORE, "state": "weighed", "measured_remaining": 790.0, "choice": None},
        {"spool_id": 2, "before": dict(BEFORE, number=13, verpackt=True, remaining_weight=1000.0, used_weight=0.0),
         "state": "weighed", "measured_remaining": 1015.0, "choice": None, "initial_was_reset": True},
        {"spool_id": 3, "before": dict(BEFORE, number=14), "state": "confirmed"},
        {"spool_id": 4, "before": dict(BEFORE, number=15), "state": "open", "archive": True},
        {"spool_id": 5, "before": dict(BEFORE, number=16), "state": "open", "archive": False},
    ]
    events = [{"kind": "archived_spool", "sm_id": "9", "ts": 1}, {"kind": "archived_spool", "sm_id": "9", "ts": 2},
              {"kind": "empty_tag", "sm_id": None, "ts": 3}]
    current = {1: {"remaining_weight": 790.0}, 2: {"remaining_weight": 900.0}}
    ev = inv.evaluate(items, events, 15, 20, current)
    r1, r2 = ev["rows"]
    assert r1["choice"] == "minus_bag" and r1["result"] == 775.0 and r1["delta"] == -25.0 and r1["deviates"]
    assert r2["choice"] == "before" and r2["result"] == 1000.0 and r2["initial_was_reset"]
    assert not r1["changed_elsewhere"] and r2["changed_elsewhere"]  # 900 ≠ gemessen 1015
    assert [c["spool_id"] for c in ev["confirmed"]] == [3]
    assert [m["spool_id"] for m in ev["missing"]] == [4, 5]
    assert ev["archive_count"] == 1
    assert len(ev["archived_found"]) == 1 and len(ev["unknown_tags"]) == 1
    assert ev["sum_before"] == 800 + 1000 + 800 + 800 + 800
    assert ev["sum_after"] == 775 + 1000 + 800 + 0 + 800
    assert ev["counts"] == {"minus_bag": 1, "raw": 0, "before": 1}
    assert "1 Messung − Beutel, 1 vor Inventur, 0 ohne Abzug, 1 archivieren" == inv.summary_text(ev)
    report = inv.build_report({"id": 1, "started": 0, "finished": 0}, ev)
    assert "#12" in report and "Fehlend" in report


# ---------------------------------------------------------------------------
# Service (mit Fake-Spoolman und Watcher-Hook)
# ---------------------------------------------------------------------------

class FakeSettings:
    def __init__(self):
        self.values = {}

    def get(self, key, default=""):
        return self.values.get(key, default)

    async def update(self, values):
        self.values.update({k: v for k, v in values.items() if v is not None})


async def make_service(env, read_timeout=0.3):
    svc = InventoryService(env.db, FakeSettings(), env.bus, env.client, env.watcher, read_timeout=read_timeout)
    await svc.load()
    env.watcher.add_listener(svc.on_spool_event)
    return svc


def seed(fake):
    f = fake.add_filament()
    a = fake.add_spool(f["id"], location="1", extra={"nfc_id": '"a"', "verpackt": "false"}, remaining=800.0)
    b = fake.add_spool(f["id"], location="2", extra={"nfc_id": '"b"', "verpackt": "true"}, remaining=1000.0)
    c = fake.add_spool(f["id"], location="3", extra={"nfc_id": '"c"'}, remaining=500.0)
    d = fake.add_spool(f["id"], location=None, extra={"verpackt": "true"}, remaining=1000.0)
    old = fake.add_spool(f["id"], location="4", archived=True, remaining=0.0)
    for s in (a, b, c, d, old):
        s["first_used"] = "2026-01-01T10:00:00Z" if s is a else None
        s["last_used"] = "2026-02-01T10:00:00Z" if s is a else None
    return a, b, c, d, old


async def measure(env, spool_id, remaining, *, from_scale=True, **extra):
    if from_scale:
        env.tracker.note_scale_read(spool_id)
    s = env.fake.spools[spool_id]
    env.fake.patch(spool_id, {"remaining_weight": remaining, "used_weight": s["initial_weight"] - remaining,
                              "last_used": "2026-12-02T12:00:00Z", **extra})
    await env.settle()


async def test_start_freezes_active_spools(env, fake):
    a, b, c, d, old = seed(fake)
    await env.watcher.resync()
    svc = await make_service(env)
    await svc.start()
    items = {i["spool_id"]: i for i in await svc.items()}
    assert set(items) == {a["id"], b["id"], c["id"], d["id"]}
    assert items[a["id"]]["before"]["remaining_weight"] == 800.0
    assert items[b["id"]]["before"]["verpackt"] is True
    assert items[a["id"]]["before"]["spool_weight"] == 250.0
    with pytest.raises(InventoryError):
        await svc.start()
    assert (await svc.counts())["open"] == 4


async def test_measurement_only_from_scale_and_only_while_active(env, fake):
    a, b, c, d, old = seed(fake)
    await env.watcher.resync()
    svc = await make_service(env)
    await measure(env, a["id"], 700.0)  # keine Inventur aktiv
    await svc.start()
    assert (await svc.item(a["id"]))["state"] == "open"
    env.tracker._scale_reads.clear()  # Waagen-Fenster der Messung von vorhin ist vorbei
    await measure(env, a["id"], 690.0, from_scale=False)  # Spoolman-UI o. Ä.
    assert (await svc.item(a["id"]))["state"] == "open"
    await measure(env, a["id"], 680.0)
    item = await svc.item(a["id"])
    assert item["state"] == "weighed" and item["measured_remaining"] == 680.0 and item["method"] == "scale"
    assert svc.card["phase"] == "measured"


async def test_last_measurement_counts_and_reset_flag(env, fake):
    a, b, c, d, old = seed(fake)
    await env.watcher.resync()
    svc = await make_service(env)
    await svc.start()
    await measure(env, a["id"], 700.0)
    await measure(env, a["id"], 690.0)
    assert (await svc.item(a["id"]))["measured_remaining"] == 690.0
    assert svc.card.get("overwritten") is True
    await measure(env, b["id"], 1015.0, initial_weight=1015.0)  # reset_initial_weight
    assert (await svc.item(b["id"]))["initial_was_reset"] is True


async def test_undo_and_manual_confirm(env, fake):
    a, b, c, d, old = seed(fake)
    await env.watcher.resync()
    svc = await make_service(env)
    await svc.start()
    await measure(env, a["id"], 700.0)
    await svc.undo(a["id"])
    item = await svc.item(a["id"])
    assert item["state"] == "open" and item["measured_remaining"] is None
    assert [i["spool_id"] for i in await svc.lookup(3)] == [c["id"]]
    view = await svc.confirm(c["id"])
    assert view["state"] == "confirmed" and view["measured_remaining"] is None
    await measure(env, a["id"], 710.0)
    with pytest.raises(InventoryError):
        await svc.confirm(a["id"])  # bereits gewogen
    assert [r["spool_id"] for r in await svc.recent()][:2] == [a["id"], c["id"]]


async def test_resume_after_restart(env, fake):
    a, b, c, d, old = seed(fake)
    await env.watcher.resync()
    svc = await make_service(env)
    await svc.start()
    await measure(env, a["id"], 700.0)
    svc2 = InventoryService(env.db, FakeSettings(), env.bus, env.client, env.watcher)
    await svc2.load()
    assert svc2.active["id"] == svc.active["id"]
    assert (await svc2.item(a["id"]))["measured_remaining"] == 700.0


async def test_tags_archived_unknown_and_empty_are_problems(env, fake):
    a, b, c, d, old = seed(fake)
    await env.watcher.resync()
    svc = await make_service(env, read_timeout=0.1)
    await svc.start()
    await svc.on_tag({"state": "spool", "spool_id": old["id"]})
    assert svc.card["phase"] == "error"
    await svc.on_tag({"state": "spool", "spool_id": 999})
    await svc.on_tag({"state": "empty"})
    kinds = [e["kind"] for e in await svc.events()]
    assert kinds == ["archived_spool", "unknown_spool", "empty_tag"]
    await svc.on_tag({"state": "spool", "spool_id": a["id"]})
    assert svc.card["phase"] == "reading"
    await asyncio.sleep(0.2)
    assert svc.card["phase"] == "timeout"
    await measure(env, a["id"], 700.0)
    await svc.on_tag({"state": "spool", "spool_id": a["id"]})
    assert svc.card["phase"] == "again"
    assert (await svc.counts())["problems"] == 3


async def test_apply_payloads_and_archive_missing(env, fake):
    a, b, c, d, old = seed(fake)
    await env.watcher.resync()
    svc = await make_service(env)
    await svc.start()
    await svc.set_params(15, 20)
    await measure(env, a["id"], 790.0)                              # Messung − Beutel → 775
    await measure(env, b["id"], 1015.0, initial_weight=1015.0)      # verpackt → vor Inventur
    await measure(env, c["id"], 480.0)
    await svc.set_choice("raw", [c["id"]])                          # ohne Abzug → 480
    await svc.confirm(d["id"])
    fake.requests.clear()
    result = await svc.apply()
    assert result["ok"] and result["errors"] == 0
    patches = {int(p.split("/")[2]): b_ for m, p, b_ in fake.requests if m == "PATCH"}
    assert patches[a["id"]] == {"initial_weight": 1000.0, "first_used": "2026-01-01T10:00:00Z",
                                "last_used": "2026-02-01T10:00:00Z", "used_weight": 225.0}
    assert patches[b["id"]] == {"initial_weight": 1000.0, "first_used": None, "last_used": None, "used_weight": 0.0}
    assert patches[c["id"]]["used_weight"] == 520.0
    assert d["id"] not in patches  # nur bestätigt → unverändert
    assert fake.spools[a["id"]]["used_weight"] == 225.0 and fake.spools[b["id"]]["initial_weight"] == 1000.0
    assert svc.active is None
    last = await svc.last_report()
    assert "Messung − Beutel" in last["report"]
    rows = await env.db.query_history(kind="inventory")
    assert {"started", "corrected", "finished"} <= {r["action"] for r in rows}


async def test_missing_spools_are_archived_unless_unchecked(env, fake):
    a, b, c, d, old = seed(fake)
    await env.watcher.resync()
    svc = await make_service(env)
    await svc.start()
    await measure(env, a["id"], 790.0)
    await svc.set_archive(c["id"], False)
    await svc.apply()
    assert fake.spools[b["id"]]["archived"] is True and fake.spools[d["id"]]["archived"] is True
    assert logic.nfc_id(fake.spools[b["id"]]) == ""  # bestehende Archivierungslogik leert nfc_id
    assert fake.spools[c["id"]]["archived"] is False


async def test_apply_collects_errors_and_retry(env, fake):
    a, b, c, d, old = seed(fake)
    await env.watcher.resync()
    svc = await make_service(env)
    await svc.start()
    await measure(env, a["id"], 790.0)
    await measure(env, c["id"], 480.0)
    for s in (b, d):
        await svc.set_archive(s["id"], False)
    original = env.fake.patch
    failing = {a["id"]}

    def flaky(sid, data):
        if sid in failing and "used_weight" in data and "remaining_weight" not in data:
            raise ValueError("kaputt")
        return original(sid, data)
    env.fake.patch = flaky
    result = await svc.apply()
    assert not result["ok"] and result["errors"] == 1
    assert svc.active is not None and svc.active["phase"] == "result"
    assert fake.spools[c["id"]]["used_weight"] == 520.0 - 0  # c trotzdem übernommen
    failing.clear()
    fake.requests.clear()
    result = await svc.apply(retry=True)
    assert result["ok"]
    patched = [int(p.split("/")[2]) for m, p, _ in fake.requests if m == "PATCH"]
    assert patched == [a["id"]]  # nur der fehlgeschlagene
    assert svc.active is None


async def test_abort_with_and_without_reset(env, fake):
    a, b, c, d, old = seed(fake)
    await env.watcher.resync()
    svc = await make_service(env)
    await svc.start()
    await measure(env, a["id"], 700.0)
    await svc.abort(reset=True)
    assert fake.spools[a["id"]]["used_weight"] == 200.0 and fake.spools[a["id"]]["last_used"] == "2026-02-01T10:00:00Z"
    assert svc.active is None
    await svc.start()
    await measure(env, a["id"], 650.0)
    fake.requests.clear()
    await svc.abort(reset=False)
    assert not [r for r in fake.requests if r[0] == "PATCH"]
    assert fake.spools[a["id"]]["remaining_weight"] == 650.0
    row = await env.db.fetchone("SELECT status FROM inventory ORDER BY id DESC LIMIT 1")
    assert row["status"] == "aborted"


async def test_changed_elsewhere(env, fake):
    a, b, c, d, old = seed(fake)
    await env.watcher.resync()
    svc = await make_service(env)
    await svc.start()
    await measure(env, a["id"], 700.0)
    env.tracker._scale_reads.clear()  # Waagen-Fenster vorbei
    await measure(env, a["id"], 650.0, from_scale=False)  # z. B. Druckauftrag über Spoolman
    item = await svc.item(a["id"])
    assert item["changed_elsewhere"] is True and item["measured_remaining"] == 700.0
    ev = await svc.evaluation()
    assert ev["rows"][0]["changed_elsewhere"]


async def test_measurement_before_tag_message_counts(env, fake):
    """FilaMan 2.0.10: measure kommt oft ~3 s VOR nfcData (vTaskDelay in scanRfidTask)."""
    a, b, c, d, old = seed(fake)
    await env.watcher.resync()
    svc = await make_service(env)
    await svc.start()
    await measure(env, a["id"], 700.0, from_scale=False)  # Quelle zunächst "Andere"
    assert (await svc.item(a["id"]))["state"] == "open"
    await svc.on_tag({"state": "spool", "spool_id": a["id"]})  # Tag-Meldung kommt hinterher
    item = await svc.item(a["id"])
    assert item["state"] == "weighed" and item["measured_remaining"] == 700.0
    assert svc.card["phase"] == "measured"
    # Erneut wiegen, wieder Messung vor Tag: kein "anderweitig geändert"
    await measure(env, a["id"], 690.0, from_scale=False)
    assert (await svc.item(a["id"]))["changed_elsewhere"] is True
    await svc.on_tag({"state": "spool", "spool_id": a["id"]})
    item = await svc.item(a["id"])
    assert item["measured_remaining"] == 690.0 and item["changed_elsewhere"] is False
    assert svc.card["overwritten"] is True


async def test_old_foreign_change_is_not_taken_as_measurement(env, fake):
    a, b, c, d, old = seed(fake)
    await env.watcher.resync()
    svc = await make_service(env)
    await svc.start()
    t = [1000.0]
    svc._clock = lambda: t[0]
    await measure(env, a["id"], 700.0, from_scale=False)
    t[0] += logic.LATE_READ_WINDOW_S + 1
    await svc.on_tag({"state": "spool", "spool_id": a["id"]})
    assert (await svc.item(a["id"]))["state"] == "open"
    assert svc.card["phase"] == "reading"


async def test_archive_now_during_capture(env, fake):
    a, b, c, d, old = seed(fake)
    await env.watcher.resync()
    svc = await make_service(env)
    await svc.start()
    view = await svc.archive_now(c["id"])
    assert view["state"] == "archived"
    assert fake.spools[c["id"]]["archived"] is True and logic.nfc_id(fake.spools[c["id"]]) == ""
    counts = await svc.counts()
    assert counts["archived"] == 1 and counts["open"] == 3 and counts["total"] == 4
    with pytest.raises(InventoryError):
        await svc.archive_now(c["id"])
    with pytest.raises(InventoryError):
        await svc.confirm(c["id"])
    assert c["id"] not in [r["spool_id"] for r in await svc.recent()]
    # Tag der archivierten Spule → Problem, keine Messung
    await svc.on_tag({"state": "spool", "spool_id": c["id"]})
    assert svc.card["phase"] == "error"
    await measure(env, a["id"], 790.0)
    with pytest.raises(InventoryError):
        await svc.archive_now(a["id"])  # gewogen → erst Rückgängig
    ev = await svc.evaluation()
    assert [x["spool_id"] for x in ev["archived_now"]] == [c["id"]]
    assert c["id"] not in [m["spool_id"] for m in ev["missing"]]
    fake.requests.clear()
    await svc.set_archive(b["id"], False)
    await svc.set_archive(d["id"], False)
    await svc.apply()
    touched = {int(p.split("/")[2]) for m, p, _ in fake.requests if m == "PATCH"}
    assert c["id"] not in touched
    assert "Während der Inventur archiviert" in (await svc.last_report())["report"]
