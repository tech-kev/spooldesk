import json

from app import logic


def event(etype, spool):
    return json.dumps({"type": etype, "resource": "spool", "date": "2026-01-01T00:00:00Z", "payload": spool})


async def test_weight_change_after_scale_read_is_scale(env):
    spool = env.fake.add_spool(location="17", remaining=812.0)
    await env.watcher.resync()
    env.tracker.note_scale_read(spool["id"])
    updated = dict(env.fake.spools[spool["id"]], remaining_weight=790.0)
    await env.watcher.handle_message(event("updated", updated))
    rows = await env.db.query_history(spool_id=spool["id"])
    assert rows[0]["source"] == logic.SOURCE_SCALE
    assert rows[0]["diff"]["fields"] == {"remaining_weight": [812.0, 790.0]}
    assert rows[0]["number"] == "17"


async def test_tool_change_is_tool(env):
    spool = env.fake.add_spool(location="2", extra={"verpackt": "true"})
    await env.watcher.resync()
    await env.client.update_spool(spool["id"], extra={"verpackt": False})
    await env.settle()
    rows = await env.db.query_history(spool_id=spool["id"])
    assert rows[0]["source"] == logic.SOURCE_TOOL
    assert rows[0]["diff"]["fields"] == {"verpackt": [True, False]}


async def test_foreign_change_is_other(env):
    spool = env.fake.add_spool(location="2")
    await env.watcher.resync()
    env.fake.patch(spool["id"], {"location": "3"})  # z. B. Spoolman-UI
    await env.settle()
    rows = await env.db.query_history(spool_id=spool["id"])
    assert rows[0]["source"] == logic.SOURCE_OTHER
    assert rows[0]["diff"]["fields"] == {"location": ["2", "3"]}


async def test_before_comes_from_snapshot_and_noop_is_skipped(env):
    spool = env.fake.add_spool(location="2")
    await env.watcher.resync()
    await env.watcher.handle_message(event("updated", env.fake.spools[spool["id"]]))
    assert await env.db.query_history(spool_id=spool["id"]) == []


async def test_added_and_deleted(env):
    await env.watcher.resync()
    spool = env.fake.add_spool(location="30")
    await env.watcher.handle_message(event("added", spool))
    await env.watcher.handle_message(event("deleted", spool))
    rows = await env.db.query_history(spool_id=spool["id"])
    assert [r["action"] for r in rows] == ["deleted", "added"]
    assert spool["id"] not in env.watcher.snapshots


async def test_resync_records_changes_missed_while_offline(env):
    spool = env.fake.add_spool(location="5", remaining=500.0)
    await env.watcher.resync()
    env.fake.listeners.clear()  # "offline"
    env.fake.patch(spool["id"], {"remaining_weight": 450.0})
    await env.watcher.resync()
    rows = await env.db.query_history(spool_id=spool["id"])
    assert rows[0]["diff"]["fields"]["remaining_weight"] == [500.0, 450.0]
    assert rows[0]["source"] == logic.SOURCE_OTHER
    assert "Verbindungsunterbrechung" in rows[0]["message"]


async def test_snapshots_persist(env, db):
    spool = env.fake.add_spool(location="5")
    await env.watcher.resync()
    loaded = await db.load_snapshots()
    assert loaded[spool["id"]]["location"] == "5"


async def test_history_filters(env, db):
    await db.add_history(kind="spool", action="updated", source="scale", spool_id=1, number="1", ts=100)
    await db.add_history(kind="spool", action="updated", source="tool", spool_id=2, number="2", ts=200)
    await db.add_history(kind="scale", action="connected", source="system", ts=300)
    assert [r["spool_id"] for r in await db.query_history(source="scale")] == [1]
    assert [r["ts"] for r in await db.query_history(since=150, until=250)] == [200]
    assert len(await db.query_history(kind="scale")) == 1
    await db.clear_history()
    assert await db.query_history() == []


async def test_weight_before_tag_is_reattributed_to_scale(env):
    """Gewicht kommt vor der Tag-Meldung → nachträglich Quelle "Waage"."""
    spool = env.fake.add_spool(location="9", remaining=800.0)
    await env.watcher.resync()
    env.fake.patch(spool["id"], {"remaining_weight": 780.0})
    await env.settle()
    rows = await env.db.query_history(spool_id=spool["id"])
    assert rows[0]["source"] == logic.SOURCE_OTHER
    assert await env.watcher.claim_for_scale(spool["id"]) is True
    rows = await env.db.query_history(spool_id=spool["id"])
    assert rows[0]["source"] == logic.SOURCE_SCALE
    assert await env.watcher.claim_for_scale(spool["id"]) is False  # nur einmal


async def test_late_tag_outside_window_does_not_reattribute(env):
    spool = env.fake.add_spool(location="9", remaining=800.0)
    await env.watcher.resync()
    t = [500.0]
    env.watcher._clock = lambda: t[0]
    env.fake.patch(spool["id"], {"remaining_weight": 780.0})
    await env.settle()
    t[0] += logic.LATE_READ_WINDOW_S + 1
    assert await env.watcher.claim_for_scale(spool["id"]) is False
    assert (await env.db.query_history(spool_id=spool["id"]))[0]["source"] == logic.SOURCE_OTHER
