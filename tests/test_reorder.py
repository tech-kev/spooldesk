"""Nachkauf: Statusübergänge ok/low/ordered, Telegram-Meldungen und -Antworten, Inventur, Start ohne Spam, API."""

import pytest

from app import logic, stock
from app.services.reorder import ReorderError, ReorderService
from tests.test_telegram import CHAT, FakeInventory, FakeTelegram, callback, make_tg

TRUE = "true"


@pytest.fixture
def tg():
    return FakeTelegram()


class R:
    """Verdrahtet Telegram- und Nachkauf-Service mit dem Test-Watcher."""

    def __init__(self, env, svc, reorder):
        self.env, self.svc, self.reorder = env, svc, reorder

    async def settle(self):
        for _ in range(4):
            await self.env.settle()
            await self.svc.drain()
            await self.reorder.drain()

    async def weigh(self, spool_id, remaining):
        self.env.tracker.note_scale_read(spool_id)
        s = self.env.fake.spools[spool_id]
        self.env.fake.patch(spool_id, {"remaining_weight": remaining, "used_weight": s["initial_weight"] - remaining,
                                       "last_used": f"2026-12-02T10:{int(remaining) % 60:02d}:00Z"})
        await self.settle()

    async def row(self, fid):
        return await self.env.db.fetchone("SELECT * FROM reorder WHERE filament_id = ?", (fid,))


async def make(env, tg, *, inventory=None, clock=None, reorder_enabled="1"):
    svc = await make_tg(env, tg, inventory=inventory, clock=clock)
    await svc.settings.update({"telegram_reorder_enabled": reorder_enabled})
    env.watcher.add_scale_listener(svc.on_scale_touch)
    env.watcher.add_listener(svc.on_spool_event)
    kwargs = {"clock": clock} if clock else {}
    reorder = ReorderService(svc.settings, env.db, env.bus, env.client, svc, inventory, **kwargs)
    svc.reorder = reorder
    env.watcher.add_listener(reorder.on_spool_event)
    env.watcher.add_scale_listener(reorder.on_scale_touch)
    await env.client.ensure_filament_fields()
    await env.client.ensure_bool_field("leerspule", "Leerspule")
    return R(env, svc, reorder)


def core_filament(env, *, min_g="1500", weight=1000.0, **extra):
    ext = {"stammsortiment": TRUE, **extra}
    if min_g is not None:
        ext["mindestbestand_g"] = min_g
    return env.fake.add_filament("PLA Basic Jade White", "PLA", weight=weight, article_number="10100", extra=ext)


def open_spool(env, f, remaining, number):
    return env.fake.add_spool(f["id"], location=str(number), extra={"nfc_id": '"uid"', "verpackt": "false"},
                              remaining=remaining)


def reorder_messages(tg):
    return [m for m in tg.sent("sendMessage") if m["text"].startswith("Nachkaufen?")]


async def history(env, kind=None):
    return await env.db.query_history(kind=kind)


# ---------------------------------------------------------------------------
# Start, ok → low, wieder ok
# ---------------------------------------------------------------------------

async def test_start_sets_status_without_telegram(env, tg):
    f = core_filament(env)
    open_spool(env, f, 230.0, 11)
    await env.watcher.resync()
    r = await make(env, tg)
    await r.reorder.recompute(notify=False)          # Start/Wiederverbinden
    assert (await r.row(f["id"]))["status"] == "low"
    assert tg.sent("sendMessage") == []
    assert [h["action"] for h in await history(env, "reorder")] == ["low"]
    await r.reorder.recompute()                      # erneut: schon low → keine Meldung
    assert tg.sent("sendMessage") == []
    assert r.reorder.counts == {"low": 1, "ordered": 0}


async def test_never_notified_low_is_reported_on_next_weigh(env, tg):
    f = core_filament(env)
    s = open_spool(env, f, 230.0, 11)
    await env.watcher.resync()
    r = await make(env, tg)
    await r.reorder.recompute(notify=False)
    await r.weigh(s["id"], 220.0)
    assert len(reorder_messages(tg)) == 1


async def test_ok_to_low_notifies_once_and_refill_closes(env, tg):
    f = core_filament(env)
    s = open_spool(env, f, 1600.0, 11)
    await env.watcher.resync()
    r = await make(env, tg)
    await r.reorder.recompute(notify=False)
    assert await r.row(f["id"]) is None                # ok, nichts gespeichert

    await r.weigh(s["id"], 230.0)
    sent = reorder_messages(tg)
    assert len(sent) == 1
    assert sent[0]["chat_id"] == CHAT
    assert sent[0]["text"] == ("Nachkaufen? Bambu Lab PLA Basic Jade White (10100): noch 230 g (0,2 Spulen), "
                               "nichts verpackt. Mindestbestand 1,5 Spulen (1.500 g). Vorschlag: 2 Spulen.")
    labels = [b["text"] for row in sent[0]["reply_markup"]["inline_keyboard"] for b in row]
    assert labels == ["Bestellt", "Später", "Nicht mehr nachkaufen"]
    row = await r.row(f["id"])
    assert row["status"] == "low" and row["telegram_token"] and row["notified_at"]
    for b in (b for line in sent[0]["reply_markup"]["inline_keyboard"] for b in line):
        assert b["callback_data"].startswith(row["telegram_token"] + ":") and len(b["callback_data"]) <= 64

    await r.weigh(s["id"], 220.0)                    # weiter knapp → kein Spam
    assert len(reorder_messages(tg)) == 1

    # neue Spule angelegt → Bestand reicht wieder → ok, Meldung wird bearbeitet
    await env.client.create_spool({"filament_id": f["id"], "initial_weight": 1300.0})
    await r.settle()
    row = await r.row(f["id"])
    assert row["status"] == "ok" and row["telegram_token"] is None
    edit = tg.sent("editMessageText")[-1]
    assert edit["text"].endswith("✓ Erledigt – Bestand wieder 1.520 g (1,5 Spulen).") and "reply_markup" not in edit
    assert [h["action"] for h in await history(env, "reorder")][:1] == ["done"]


async def test_not_core_is_never_low(env, tg):
    f = env.fake.add_filament("PETG Black", "PETG", extra={"mindestbestand_g": "1500"})
    s = open_spool(env, f, 1600.0, 3)
    await env.watcher.resync()
    r = await make(env, tg)
    await r.weigh(s["id"], 10.0)
    assert reorder_messages(tg) == [] and await r.row(f["id"]) is None


async def test_disabled_reorder_messages_still_track_status(env, tg):
    f = core_filament(env)
    s = open_spool(env, f, 1600.0, 11)
    await env.watcher.resync()
    r = await make(env, tg, reorder_enabled="0")
    await r.weigh(s["id"], 230.0)
    assert reorder_messages(tg) == []
    assert (await r.row(f["id"]))["status"] == "low"
    assert [h["action"] for h in await history(env, "reorder")] == ["low"]


async def test_archive_and_filament_change_trigger_recompute(env, tg):
    f = core_filament(env, min_g="1000")
    a = open_spool(env, f, 800.0, 11)
    b = open_spool(env, f, 800.0, 12)
    other = env.fake.add_filament("PETG Black", "PETG")
    await env.watcher.resync()
    r = await make(env, tg)
    await r.reorder.recompute(notify=False)
    await env.client.archive_spool(a["id"])          # Bestand 800 < 1000 → low
    await r.settle()
    assert (await r.row(f["id"]))["status"] == "low" and len(reorder_messages(tg)) == 1
    await env.client.update_spool(a["id"], fields={"archived": False})   # dearchiviert → ok
    await r.settle()
    assert (await r.row(f["id"]))["status"] == "ok"
    env.fake.patch(b["id"], {"filament": env.fake.filaments[other["id"]]})  # Filament-Wechsel → 800 g → low
    await r.settle()
    assert (await r.row(f["id"]))["status"] == "low" and len(reorder_messages(tg)) == 2


# ---------------------------------------------------------------------------
# Antworten
# ---------------------------------------------------------------------------

async def low_with_message(env, tg, **kw):
    f = core_filament(env, **kw)
    s = open_spool(env, f, 1600.0, 11)
    await env.watcher.resync()
    r = await make(env, tg)
    await r.weigh(s["id"], 230.0)
    row = await r.row(f["id"])
    assert row["status"] == "low" and row["telegram_token"]
    return r, f, s, row


async def test_ordered_then_new_spool_insufficient_reports_again_then_sufficient_ok(env, tg):
    r, f, s, row = await low_with_message(env, tg)
    await r.svc.handle_update(callback(f"{row['telegram_token']}:o"))
    row2 = await r.row(f["id"])
    assert row2["status"] == "ordered" and row2["ordered_at"] and row2["telegram_token"] is None
    assert "Als bestellt markiert" in tg.sent("editMessageText")[-1]["text"]
    assert tg.sent("answerCallbackQuery")[-1] == {"callback_query_id": "cb1", "text": "Bestellt"}
    ordered = [h for h in await history(env, "reorder") if h["action"] == "ordered"][0]
    assert ordered["source"] == logic.SOURCE_TELEGRAM and ordered["filament_id"] == f["id"]

    await r.weigh(s["id"], 200.0)                    # bestellt → keine Meldung
    assert len(reorder_messages(tg)) == 1

    await env.client.create_spool({"filament_id": f["id"], "initial_weight": 100.0})   # reicht nicht
    await r.settle()
    assert (await r.row(f["id"]))["status"] == "low"
    msgs = reorder_messages(tg)
    assert len(msgs) == 2 and "noch 300 g (0,3 Spulen)" in msgs[-1]["text"]   # aktuelle Zahlen

    token = (await r.row(f["id"]))["telegram_token"]
    await r.svc.handle_update(callback(f"{token}:o", update_id=2))
    await env.client.create_spool({"filament_id": f["id"], "initial_weight": 1300.0})  # 1.600 g – reicht
    await r.settle()
    assert (await r.row(f["id"]))["status"] == "ok"
    assert len(reorder_messages(tg)) == 2


async def test_later_keeps_low_and_reports_again_on_next_weigh(env, tg):
    r, f, s, row = await low_with_message(env, tg)
    await r.svc.handle_update(callback(f"{row['telegram_token']}:l"))
    row2 = await r.row(f["id"])
    assert row2["status"] == "low" and row2["snoozed"] == 1 and row2["telegram_token"] is None
    assert "beim nächsten Wiegen" in tg.sent("editMessageText")[-1]["text"]
    other = open_spool(env, f, 100.0, 12)
    await env.watcher.resync()
    await r.reorder.recompute()                       # ohne Wiegen → keine neue Meldung
    assert len(reorder_messages(tg)) == 1
    await r.weigh(other["id"], 90.0)                  # Wiegen einer Spule dieser Sorte → neu melden
    msgs = reorder_messages(tg)
    assert len(msgs) == 2 and "noch 320 g" in msgs[-1]["text"]
    assert (await r.row(f["id"]))["snoozed"] == 0


async def test_new_report_replaces_open_message(env, tg):
    r, f, s, row = await low_with_message(env, tg)
    await env.db.execute("UPDATE reorder SET snoozed = 1 WHERE filament_id = ?", (f["id"],))
    await r.weigh(s["id"], 210.0)
    edits = [e for e in tg.sent("editMessageText") if e["message_id"] == row["message_id"]]
    assert edits and edits[-1]["text"].endswith("↻ Ersetzt durch neue Meldung.")
    assert len(reorder_messages(tg)) == 2


async def test_stop_reordering_sets_core_false_and_keeps_extras(env, tg):
    env.fake.filament_fields.append({"key": "shop", "field_type": "text"})
    r, f, s, row = await low_with_message(env, tg, shop='"Amazon"')
    await r.svc.handle_update(callback(f"{row['telegram_token']}:x"))
    extra = env.fake.filaments[f["id"]]["extra"]
    assert extra["stammsortiment"] == "false" and extra["shop"] == '"Amazon"' and extra["mindestbestand_g"] == "1500"
    assert (await r.row(f["id"]))["status"] == "ok"
    assert "Nicht mehr im Stammsortiment" in tg.sent("editMessageText")[-1]["text"]
    core_off = [h for h in await history(env, "stock") if h["action"] == "core_off"]
    assert core_off and core_off[0]["source"] == logic.SOURCE_TELEGRAM
    await r.weigh(s["id"], 100.0)
    assert len(reorder_messages(tg)) == 1


async def test_action_rechecks_state_first(env, tg):
    r, f, s, row = await low_with_message(env, tg)
    env.fake.spools[s["id"]]["remaining_weight"] = 1700.0   # inzwischen aufgefüllt, ohne Event
    await r.svc.handle_update(callback(f"{row['telegram_token']}:o"))
    assert (await r.row(f["id"]))["status"] == "low"
    assert "Inzwischen 1.700 g (1,7 Spulen) – Mindestbestand erreicht, nichts geändert." in \
        tg.sent("editMessageText")[-1]["text"]
    assert tg.sent("answerCallbackQuery")[-1]["text"] == "Nicht mehr knapp"
    # schon erledigt → zweites Tippen
    await r.svc.handle_update(callback(f"{row['telegram_token']}:o", update_id=2))
    assert tg.sent("answerCallbackQuery")[-1]["text"] == "Unbekannte Frage"


async def test_action_when_no_longer_core(env, tg):
    r, f, s, row = await low_with_message(env, tg)
    env.fake.filaments[f["id"]]["extra"]["stammsortiment"] = "false"
    await r.svc.handle_update(callback(f"{row['telegram_token']}:l"))
    assert "nicht (mehr) im Stammsortiment" in tg.sent("editMessageText")[-1]["text"]
    assert (await r.row(f["id"]))["snoozed"] == 0


async def test_foreign_chat_and_expired_reorder_message(env, tg):
    now = [1_000_000.0]
    f = core_filament(env)
    s = open_spool(env, f, 1600.0, 11)
    await env.watcher.resync()
    r = await make(env, tg, clock=lambda: now[0])
    await r.weigh(s["id"], 230.0)
    row = await r.row(f["id"])
    await r.svc.handle_update(callback(f"{row['telegram_token']}:o", chat="999"))
    assert (await r.row(f["id"]))["status"] == "low"
    now[0] += 8 * 24 * 3600
    await r.svc.handle_update(callback(f"{row['telegram_token']}:o", update_id=2))
    assert (await r.row(f["id"]))["status"] == "low"
    assert "abgelaufen" in tg.sent("editMessageText")[-1]["text"]
    assert tg.sent("answerCallbackQuery")[-1]["text"] == "Meldung abgelaufen"


# ---------------------------------------------------------------------------
# Inventur
# ---------------------------------------------------------------------------

async def test_no_reports_or_status_changes_during_inventory(env, tg):
    f = core_filament(env)
    s = open_spool(env, f, 1600.0, 11)
    await env.watcher.resync()
    inventory = FakeInventory(active={"id": 1})
    r = await make(env, tg, inventory=inventory)
    await r.weigh(s["id"], 230.0)
    assert reorder_messages(tg) == [] and await r.row(f["id"]) is None
    inventory.active = None
    await r.reorder.on_inventory_finished()           # nach Übernehmen/Abbrechen einmal alles neu
    await r.settle()
    assert (await r.row(f["id"]))["status"] == "low" and len(reorder_messages(tg)) == 1


async def test_inventory_finish_triggers_listener(env):
    from tests.test_inventory import FakeSettings
    from app.services.inventory import InventoryService
    svc = InventoryService(env.db, FakeSettings(), env.bus, env.client, env.watcher)
    called = []

    async def listener():
        called.append(True)
    svc.add_finish_listener(listener)
    await svc.start()
    await svc.abort(reset=False)
    assert called == [True]


# ---------------------------------------------------------------------------
# UI-Aktionen und Einstellungen am Filament
# ---------------------------------------------------------------------------

async def test_ui_ordered_closes_message_and_reopen(env, tg):
    r, f, s, row = await low_with_message(env, tg)
    item = await r.reorder.mark_ordered(f["id"])
    assert item["status"] == "ordered"
    assert tg.sent("editMessageText")[-1]["text"].endswith("✓ In SpoolDesk als bestellt markiert.")
    assert [h["source"] for h in await history(env, "reorder") if h["action"] == "ordered"] == [logic.SOURCE_TOOL]
    item = await r.reorder.reopen(f["id"])
    assert item["status"] == "low" and (await r.row(f["id"]))["status"] == "low"
    assert any(h["action"] == "reopened" for h in await history(env, "reorder"))
    with pytest.raises(ReorderError):
        await r.reorder.reopen(f["id"])


async def test_ui_ordered_requires_low(env, tg):
    f = core_filament(env)
    open_spool(env, f, 1600.0, 11)
    await env.watcher.resync()
    r = await make(env, tg)
    with pytest.raises(ReorderError) as exc:
        await r.reorder.mark_ordered(f["id"])
    assert exc.value.status == 409


async def test_update_filament_settings_history_and_notify(env, tg):
    env.fake.filament_fields.append({"key": "shop", "name": "Shop", "field_type": "text"})
    f = env.fake.add_filament("PLA Basic Jade White", "PLA", extra={"shop": '"Amazon"'})
    open_spool(env, f, 230.0, 11)
    await env.watcher.resync()
    r = await make(env, tg)
    await r.reorder.update_filament_settings(f["id"], core=True, min_g=1500.0, extras={"shop": "Bambu Store"})
    extra = env.fake.filaments[f["id"]]["extra"]
    assert extra == {"shop": '"Bambu Store"', "stammsortiment": "true", "mindestbestand_g": "1500.0"}
    actions = {h["action"]: h for h in await history(env, "stock")}
    assert actions["core_on"]["message"] == "Stammsortiment an" and actions["core_on"]["source"] == logic.SOURCE_TOOL
    assert actions["min_changed"]["message"] == "Mindestbestand Standard 1,0 Spulen (1.000 g) → 1,5 Spulen (1.500 g)"
    assert actions["extra_changed"]["message"] == "Extrafelder geändert: shop"
    assert len(reorder_messages(tg)) == 1           # sofort knapp → gemeldet
    await r.reorder.update_filament_settings(f["id"], min_g=None)
    assert "mindestbestand_g" not in env.fake.filaments[f["id"]]["extra"]
    assert env.fake.filaments[f["id"]]["extra"]["shop"] == '"Bambu Store"'
    with pytest.raises(ReorderError):
        await r.reorder.update_filament_settings(f["id"], extras={"unbekannt": "x"})
    with pytest.raises(ReorderError):
        await r.reorder.update_filament_settings(f["id"], min_g=-5)


async def test_filament_changed_in_spoolman_ui_is_logged_and_recomputed(env, tg):
    f = env.fake.add_filament("PLA Basic Jade White", "PLA")
    open_spool(env, f, 230.0, 11)
    await env.watcher.resync()
    r = await make(env, tg)
    await r.reorder.recompute(notify=False)
    env.fake.patch_filament(f["id"], {"extra": {"stammsortiment": "true"}})   # Spoolman-UI
    await r.reorder.on_filament_event("updated", env.fake.filaments[f["id"]])
    await r.settle()
    rows = [h for h in await history(env, "stock") if h["action"] == "core_on"]
    assert rows and rows[0]["source"] == logic.SOURCE_OTHER and "in Spoolman geändert" in rows[0]["message"]
    assert (await r.row(f["id"]))["status"] == "low" and len(reorder_messages(tg)) == 1


# ---------------------------------------------------------------------------
# API
# ---------------------------------------------------------------------------

from tests.test_reels import app_env  # noqa: E402,F401  (Fixture)


async def test_stock_and_reorder_api(app_env):
    http, fake, ctx = app_env
    await ctx.spoolman.ensure_filament_fields()
    fake.filament_fields.append({"key": "shop", "name": "Shop", "field_type": "text", "order": 1})
    jade = fake.add_filament("PLA Basic Jade White", "PLA", article_number="10100", price=19.99,
                             extra={"stammsortiment": TRUE, "mindestbestand_g": "1500"})
    black = fake.add_filament("PLA Basic Black", "PLA", weight=None, extra={"stammsortiment": TRUE})
    fake.add_filament("PETG Black", "PETG")
    fake.add_spool(jade["id"], location="11", extra={"nfc_id": '"a"', "verpackt": "false"}, remaining=230.0)
    fake.add_spool(black["id"], location="12", extra={"nfc_id": '"b"', "verpackt": "false"}, remaining=300.0)

    r = await http.get("/api/stock")
    assert r.status_code == 200
    body = r.json()
    items = {i["filament_id"]: i for i in body["items"]}
    assert items[jade["id"]]["status"] == "low" and items[jade["id"]]["stock_label"] == "230 g (0,2 Spulen)"
    assert items[black["id"]]["min_label"] == "1.000 g" and items[black["id"]]["min_is_default"]
    assert {f["key"]: f["filter"] for f in body["fields"]}["shop"] == "text"
    assert body["counts"] == {"low": 2, "ordered": 0}

    r = await http.get("/api/reorder")
    data = r.json()
    assert [i["filament_id"] for i in data["low"]] == [jade["id"], black["id"]]   # nach Fehlmenge
    assert data["summary"]["sorts"] == 2 and data["summary"]["spools"] == 2 and data["summary"]["grams_only"] == 1
    assert data["summary"]["price"] == 39.98

    r = await http.post(f"/api/reorder/{jade['id']}/ordered")
    assert r.json()["item"]["status"] == "ordered"
    data = (await http.get("/api/reorder")).json()
    assert [i["filament_id"] for i in data["ordered"]] == [jade["id"]]
    assert (await http.post(f"/api/reorder/{jade['id']}/reopen")).json()["item"]["status"] == "low"
    assert (await http.post(f"/api/reorder/{jade['id']}/reopen")).status_code == 409

    r = await http.patch(f"/api/filaments/{jade['id']}/settings",
                         json={"mindestbestand_g": None, "extras": {"shop": "Amazon"}})
    assert r.status_code == 200
    detail = r.json()
    assert detail["item"]["min_is_default"] and detail["item"]["min_label"] == "1,0 Spulen (1.000 g)"
    assert fake.filaments[jade["id"]]["extra"]["shop"] == '"Amazon"'
    assert [s["number"] for s in detail["spools"]] == [11]
    assert any(c["key"] == "article_number" and c["value"] == "10100" for c in detail["core"])
    assert detail["history"] and detail["history"][0]["filament_id"] == jade["id"]
    r = await http.patch(f"/api/filaments/{jade['id']}/settings", json={"extras": {"shop": 5}})
    assert r.status_code == 200
    r = await http.patch(f"/api/filaments/{jade['id']}/settings", json={"extras": {"nope": 1}})
    assert r.status_code == 400 and "Unbekanntes Extrafeld" in r.json()["detail"]

    assert (await http.get(f"/api/stock/{jade['id']}?brief=1")).json()["item"]["filament_id"] == jade["id"]
    assert (await http.get("/api/stock/9999")).status_code == 404
    fields = (await http.get("/api/fields/spool")).json()["fields"]
    assert {f["key"] for f in fields} >= {"nfc_id", "verpackt"}
    assert (await http.get("/api/fields/vendor")).status_code == 404


async def test_new_routes_are_protected(app_env):
    http, fake, ctx = app_env
    http.cookies.clear()
    for method, url in (("GET", "/api/stock"), ("GET", "/api/stock/1"), ("GET", "/api/reorder"),
                        ("POST", "/api/reorder/1/ordered"), ("POST", "/api/reorder/1/reopen"),
                        ("PATCH", "/api/filaments/1/settings"), ("GET", "/api/fields/spool")):
        r = await http.request(method, url, json={} if method != "GET" else None)
        assert r.status_code == 401, url
    for url in ("/bestand", "/bestand/1", "/bestellung"):
        assert (await http.get(url)).status_code == 303
