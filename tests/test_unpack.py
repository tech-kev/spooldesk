"""Auspack-Frage: Auslösung richtungsunabhängig (sinkend/steigend/nur last_used), nicht bei unverpackten Spulen,
Ersetzen, Ja/Nein, schon ausgepackt, Schließen bei Auspacken in der UI, keine Leer-Frage solange verpackt."""

import pytest

from app import logic
from tests.test_telegram import FakeInventory, FakeTelegram, callback, make_tg

TRUE = "true"


@pytest.fixture
def tg():
    return FakeTelegram()


async def make(env, tg, **kw):
    svc = await make_tg(env, tg, **kw)
    env.watcher.add_scale_listener(svc.on_scale_touch)
    env.watcher.add_listener(svc.on_spool_event)
    await env.client.ensure_bool_field("refill", "Refill")
    await env.watcher.resync()
    return svc


async def settle(env, svc):
    for _ in range(4):
        await env.settle()
        await svc.drain()


def packed_spool(env, remaining=1000.0, number="49", **extra):
    f = env.fake.add_filament("PLA Basic Jade White", "PLA")
    return env.fake.add_spool(f["id"], location=number,
                              extra={"nfc_id": '"uid"', "verpackt": TRUE, "refill": TRUE, **extra},
                              remaining=remaining)


async def weigh(env, svc, spool_id, remaining=None, *, last_used="2026-12-02T10:00:00Z", scale=True):
    if scale:
        env.tracker.note_scale_read(spool_id)
    data = {"last_used": last_used}
    if remaining is not None:
        s = env.fake.spools[spool_id]
        data.update(remaining_weight=remaining, used_weight=s["initial_weight"] - remaining)
    env.fake.patch(spool_id, data)
    await settle(env, svc)


async def prompts(env, kind=None, status=None):
    sql, params = "SELECT * FROM telegram_prompt WHERE 1=1", []
    if kind:
        sql += " AND kind = ?"
        params.append(kind)
    if status:
        sql += " AND status = ?"
        params.append(status)
    return await env.db.fetchall(sql + " ORDER BY created, rowid", params)


def unpack_messages(tg):
    return [m for m in tg.sent("sendMessage") if m["text"].endswith("Ausgepackt?")]


# ---------------------------------------------------------------------------
# Auslösung
# ---------------------------------------------------------------------------

async def test_falling_weight_asks(env, tg):
    s = packed_spool(env)
    svc = await make(env, tg)
    await weigh(env, svc, s["id"], 985.0)
    sent = unpack_messages(tg)
    assert len(sent) == 1
    assert sent[0]["text"] == ("Spule #49 · Bambu Lab PLA Basic Jade White ist als verpackt markiert, "
                               "gewogen: 985 g (vorher 1.000 g). Ausgepackt?")
    labels = [b["text"] for row in sent[0]["reply_markup"]["inline_keyboard"] for b in row]
    assert labels == ["Ja, ausgepackt", "Nein"]
    row = (await prompts(env, "unpack", "open"))[0]
    assert row["spool_id"] == s["id"] and row["weight"] == 985.0 and row["weight_before"] == 1000.0
    assert [h["action"] for h in await env.db.query_history(kind="unpack")] == ["prompt_sent"]


async def test_rising_weight_asks_too(env, tg):
    """Refill schwerer als erwartet: Spoolman setzt initial_weight hoch – die Richtung ist kein Kriterium."""
    s = packed_spool(env)
    svc = await make(env, tg)
    env.tracker.note_scale_read(s["id"])
    env.fake.patch(s["id"], {"initial_weight": 1020.0, "used_weight": 0.0, "remaining_weight": 1020.0,
                             "last_used": "2026-12-02T10:00:00Z"})
    await settle(env, svc)
    assert "gewogen: 1.020 g (vorher 1.000 g)" in unpack_messages(tg)[0]["text"]


async def test_last_used_only_asks(env, tg):
    s = packed_spool(env)
    svc = await make(env, tg)
    await weigh(env, svc, s["id"], None)
    assert len(unpack_messages(tg)) == 1
    assert "gewogen: 1.000 g (vorher 1.000 g)" in unpack_messages(tg)[0]["text"]


async def test_late_claimed_last_used_only_asks_once(env, tg):
    s = packed_spool(env)
    svc = await make(env, tg)
    await weigh(env, svc, s["id"], None, scale=False)    # Messung kommt vor der Tag-Meldung → erst "Andere"
    assert unpack_messages(tg) == []
    assert await env.watcher.claim_for_scale(s["id"]) is True
    await settle(env, svc)
    assert len(unpack_messages(tg)) == 1
    assert await env.watcher.claim_for_scale(s["id"]) is False


async def test_no_question_for_unpacked_other_source_or_archived(env, tg):
    f = env.fake.add_filament()
    open_ = env.fake.add_spool(f["id"], location="3", extra={"nfc_id": '"x"', "verpackt": "false"})
    legacy = env.fake.add_spool(f["id"], location="4", extra={"nfc_id": '"y"'})        # ohne Feld = nicht verpackt
    other = packed_spool(env, number="50")
    archived = packed_spool(env, number="51")
    env.fake.spools[archived["id"]]["archived"] = True
    svc = await make(env, tg)
    await weigh(env, svc, open_["id"], 900.0)
    await weigh(env, svc, legacy["id"], 900.0)
    await weigh(env, svc, other["id"], 900.0, scale=False)      # z. B. Drucker/Spoolman-UI
    await weigh(env, svc, archived["id"], 900.0)
    assert unpack_messages(tg) == []


async def test_disabled_setting_and_inventory(env, tg):
    s = packed_spool(env)
    inventory = FakeInventory(active={"id": 1})
    svc = await make(env, tg, inventory=inventory)
    await weigh(env, svc, s["id"], 990.0)
    assert unpack_messages(tg) == []                     # Inventur: verpackte Spulen werden im Karton gewogen
    inventory.active = None
    await svc.settings.update({"telegram_unpack_enabled": "0"})
    await weigh(env, svc, s["id"], 980.0, last_used="2026-12-02T10:01:00Z")
    assert unpack_messages(tg) == []
    await svc.settings.update({"telegram_unpack_enabled": "1"})
    await weigh(env, svc, s["id"], 970.0, last_used="2026-12-02T10:02:00Z")
    assert len(unpack_messages(tg)) == 1


async def test_new_measurement_replaces_open_question(env, tg):
    s = packed_spool(env)
    svc = await make(env, tg)
    await weigh(env, svc, s["id"], 985.0)
    first = (await prompts(env, "unpack"))[0]
    await weigh(env, svc, s["id"], 984.0, last_used="2026-12-02T10:05:00Z")
    rows = await prompts(env, "unpack")
    assert [r["status"] for r in rows] == ["replaced", "open"]
    edit = [e for e in tg.sent("editMessageText") if e["message_id"] == first["message_id"]][-1]
    assert "Ersetzt durch neue Messung (984 g)" in edit["text"] and "reply_markup" not in edit


# ---------------------------------------------------------------------------
# Antworten
# ---------------------------------------------------------------------------

async def test_yes_unpacks_with_merge_and_telegram_source(env, tg):
    s = packed_spool(env, lot="x")
    env.fake.fields.append({"key": "lot", "field_type": "text"})
    svc = await make(env, tg)
    await weigh(env, svc, s["id"], 985.0)
    row = (await prompts(env, "unpack", "open"))[0]
    await svc.handle_update(callback(f"{row['token']}:y"))
    await settle(env, svc)
    extra = env.fake.spools[s["id"]]["extra"]
    assert extra["verpackt"] == "false"
    assert extra["refill"] == TRUE and extra["nfc_id"] == '"uid"' and extra["lot"] == "x"   # Extras bleiben
    assert tg.sent("editMessageText")[-1]["text"].endswith("✓ #49 als ausgepackt markiert")
    assert tg.sent("answerCallbackQuery")[-1] == {"callback_query_id": "cb1", "text": "Ausgepackt"}
    assert (await prompts(env, "unpack"))[0]["result"] == "unpacked"
    spool_rows = await env.db.query_history(spool_id=s["id"], kind="spool")
    changed = next(r for r in spool_rows if "verpackt" in (r["diff"] or {}).get("fields", {}))
    assert changed["source"] == logic.SOURCE_TELEGRAM
    assert {r["action"] for r in await env.db.query_history(kind="unpack")} == {"prompt_sent", "answered"}
    assert not any(m["text"].endswith("Komplett leer?") for m in tg.sent("sendMessage"))   # 985 g: nicht leer


async def test_no_empty_question_while_packed_then_after_yes(env, tg):
    s = packed_spool(env, remaining=300.0)
    svc = await make(env, tg)
    await weigh(env, svc, s["id"], 5.0)                  # unter Schwelle, aber verpackt → nur Auspack-Frage
    assert not any(m["text"].endswith("Komplett leer?") for m in tg.sent("sendMessage"))
    assert len(unpack_messages(tg)) == 1
    row = (await prompts(env, "unpack", "open"))[0]
    await svc.handle_update(callback(f"{row['token']}:y"))
    await settle(env, svc)
    empty = [m for m in tg.sent("sendMessage") if m["text"].endswith("Komplett leer?")]
    assert len(empty) == 1 and "noch 5 g" in empty[0]["text"]
    assert len(await prompts(env, "empty", "open")) == 1


async def test_no_answer_changes_nothing_and_asks_again(env, tg):
    s = packed_spool(env)
    svc = await make(env, tg)
    await weigh(env, svc, s["id"], 985.0)
    row = (await prompts(env, "unpack", "open"))[0]
    await svc.handle_update(callback(f"{row['token']}:n"))
    assert env.fake.spools[s["id"]]["extra"]["verpackt"] == TRUE
    assert "bleibt verpackt" in tg.sent("editMessageText")[-1]["text"]
    assert (await prompts(env, "unpack"))[0]["status"] == "done"
    await weigh(env, svc, s["id"], 980.0, last_used="2026-12-02T11:00:00Z")
    assert len(unpack_messages(tg)) == 2


async def test_already_unpacked_in_ui_closes_question(env, tg):
    s = packed_spool(env)
    svc = await make(env, tg)
    await weigh(env, svc, s["id"], 985.0)
    row = (await prompts(env, "unpack", "open"))[0]
    await env.client.update_spool(s["id"], extra={logic.VERPACKT_KEY: False})       # Auspacken über die UI
    await settle(env, svc)
    assert (await prompts(env, "unpack"))[0]["status"] == "done"
    assert tg.sent("editMessageText")[-1]["text"].endswith("✓ Inzwischen ausgepackt – Frage erledigt.")
    await svc.handle_update(callback(f"{row['token']}:y"))
    assert tg.sent("answerCallbackQuery")[-1]["text"] == "Diese Frage ist schon erledigt"


async def test_yes_rechecks_state(env, tg):
    s = packed_spool(env)
    svc = await make(env, tg)
    await weigh(env, svc, s["id"], 985.0)
    row = (await prompts(env, "unpack", "open"))[0]
    env.fake.spools[s["id"]]["extra"]["verpackt"] = "false"      # ohne Event (z. B. verpasst)
    await svc.handle_update(callback(f"{row['token']}:y"))
    assert "bereits ausgepackt" in tg.sent("editMessageText")[-1]["text"]
    assert (await prompts(env, "unpack"))[0]["result"] == "skipped:unpacked"

    await weigh(env, svc, s["id"], 980.0, last_used="2026-12-02T12:00:00Z")   # nicht verpackt → keine Frage
    assert len(unpack_messages(tg)) == 1
    env.fake.spools[s["id"]]["extra"]["verpackt"] = TRUE
    await weigh(env, svc, s["id"], 970.0, last_used="2026-12-02T12:01:00Z")
    row = (await prompts(env, "unpack", "open"))[0]
    env.fake.spools[s["id"]]["archived"] = True
    await svc.handle_update(callback(f"{row['token']}:y", update_id=2))
    assert "archiviert – nichts geändert" in tg.sent("editMessageText")[-1]["text"]


async def test_unpack_codes_do_not_mix_with_empty_question(env, tg):
    s = packed_spool(env)
    svc = await make(env, tg)
    await weigh(env, svc, s["id"], 985.0)
    row = (await prompts(env, "unpack", "open"))[0]
    await svc.handle_update(callback(f"{row['token']}:w"))      # Code der Leer-Frage
    assert tg.sent("answerCallbackQuery")[-1]["text"] == "Unbekannte Frage"
    assert env.fake.spools[s["id"]]["archived"] is False


async def test_migration_adds_kind_column(tmp_path):
    """Bestehende DB (alte telegram_prompt ohne kind/weight_before, history ohne filament_id) wird ergänzt."""
    import aiosqlite
    from app.db import Database
    path = tmp_path / "old.db"
    async with aiosqlite.connect(path) as conn:
        await conn.executescript("""
            CREATE TABLE telegram_prompt (token TEXT PRIMARY KEY, spool_id INTEGER NOT NULL, chat_id TEXT NOT NULL,
              message_id INTEGER, weight REAL, text TEXT, created REAL NOT NULL, status TEXT NOT NULL DEFAULT 'open',
              result TEXT, updated REAL);
            INSERT INTO telegram_prompt(token, spool_id, chat_id, created) VALUES('t', 1, '4711', 1.0);
            CREATE TABLE history (id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL, kind TEXT NOT NULL,
              action TEXT NOT NULL, spool_id INTEGER, number TEXT, label TEXT, source TEXT NOT NULL, diff TEXT,
              message TEXT);
        """)
        await conn.commit()
    db = Database(path)
    await db.connect()
    try:
        row = await db.fetchone("SELECT * FROM telegram_prompt WHERE token = 't'")
        assert row["kind"] == "empty" and row["weight_before"] is None
        entry = await db.add_history(kind="reorder", action="low", source="system", filament_id=3)
        assert (await db.query_history(filament_id=3))[0]["id"] == entry["id"]
    finally:
        await db.close()
