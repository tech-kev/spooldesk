import asyncio
import json

import pytest

from app import logic
from app.services.scale import ScaleError
from tests.fakes import FakeFilaMan


@pytest.fixture
async def online(env, filaman):
    env.ip = filaman.address
    await env.scale.start()
    await env.wait_scale_online()
    return env


@pytest.mark.parametrize("mode", ["merge", "replace"])
async def test_write_restores_verpackt_and_other_extras(env, filaman, mode):
    env.fake.extra_mode = mode  # "replace": FilaMan löscht beim nfc_id-PATCH alle anderen Extras
    env.fake.fields.append({"key": "refill", "field_type": "boolean"})
    spool = env.fake.add_spool(location="12", extra={"verpackt": "true", "refill": "true"})
    env.ip = filaman.address
    await env.scale.start()
    await env.wait_scale_online()

    result = await env.scale.write_tag(spool["id"])
    await env.settle()

    stored = env.fake.spools[spool["id"]]
    assert result["ok"] is True
    assert result["nfc_id"] == filaman.uid
    assert stored["extra"]["verpackt"] == "true"
    assert stored["extra"]["refill"] == "true"
    assert logic.nfc_id(stored) == filaman.uid
    assert stored["location"] == "12"

    # Gesendete Nachricht entspricht html/rfid.js
    sent = [m for m in filaman.received if m["type"] == "writeNfcTag"][0]
    assert sent["tagType"] == "spool"
    assert set(sent["payload"]) == {"color_hex", "type", "min_temp", "max_temp", "brand", "sm_id"}
    assert sent["payload"]["sm_id"] == str(spool["id"])

    rows = await env.db.query_history(kind="scale")
    assert any(r["action"] == "tag_write_ok" for r in rows)


async def test_write_with_packed_override(online):
    spool = online.fake.add_spool(location="3", extra={})
    result = await online.scale.write_tag(spool["id"], {"verpackt": True})
    assert result["spool"]["packed"] is True
    assert online.fake.spools[spool["id"]]["extra"]["verpackt"] == "true"


async def test_history_sources_during_write(online):
    spool = online.fake.add_spool(location="4", extra={"verpackt": "true"})
    await online.watcher.resync()
    await online.scale.write_tag(spool["id"])
    await online.settle()
    rows = await online.db.query_history(spool_id=spool["id"], kind="spool")
    by_field = {tuple(sorted(r["diff"]["fields"])): r["source"] for r in rows}
    assert by_field.get(("nfc_id",)) == logic.SOURCE_SCALE


async def test_busy_scale_times_out_with_message(env, filaman):
    filaman.busy = True
    spool = env.fake.add_spool(location="5")
    env.ip = filaman.address
    await env.scale.start()
    await env.wait_scale_online()
    with pytest.raises(ScaleError, match="beschäftigt"):
        await env.scale.write_tag(spool["id"])
    assert env.scale.job is None


async def test_no_tag_reports_failure(env, filaman):
    filaman.tag_present = False
    spool = env.fake.add_spool(location="6", extra={"verpackt": "true"})
    env.ip = filaman.address
    await env.scale.start()
    await env.wait_scale_online()
    with pytest.raises(ScaleError, match="Kein Tag"):
        await env.scale.write_tag(spool["id"])
    assert env.fake.spools[spool["id"]]["extra"] == {"verpackt": "true"}
    rows = await env.db.query_history(kind="scale")
    assert any(r["action"] == "tag_write_failed" for r in rows)


async def test_connect_artifact_does_not_complete_write(env, filaman):
    """Ein anderer Client verbindet sich während des Schreibens → Pseudo-success:1 darf nicht zählen."""
    filaman.write_delay = 0.3
    spool = env.fake.add_spool(location="8", extra={"verpackt": "true"})
    env.ip = filaman.address
    await env.scale.start()
    await env.wait_scale_online()

    task = asyncio.create_task(env.scale.write_tag(spool["id"]))
    await asyncio.sleep(0.1)
    assert env.scale.job is not None and env.scale.job.acked.is_set()
    await filaman.broadcast({"type": "writeNfcTag", "success": 1})  # Artefakt
    await asyncio.sleep(0.05)
    assert not task.done()
    result = await task
    assert result["ok"] and logic.nfc_id(env.fake.spools[spool["id"]]) == filaman.uid


async def test_write_requires_online(env):
    spool = env.fake.add_spool(location="9")
    with pytest.raises(ScaleError, match="offline"):
        await env.scale.write_tag(spool["id"])


async def test_duplicate_uid_is_released_from_other_spool(online):
    old = online.fake.add_spool(location="10", extra={"nfc_id": json.dumps("4:a1:b2:c3:d4:e5:f6")})
    new = online.fake.add_spool(location="11", extra={"verpackt": "true"})
    await online.scale.write_tag(new["id"])
    assert logic.nfc_id(online.fake.spools[old["id"]]) == ""
    assert logic.nfc_id(online.fake.spools[new["id"]]) == "4:a1:b2:c3:d4:e5:f6"


async def test_write_without_spoolman_websocket_uses_polling(env, filaman):
    env.fake.extra_mode = "replace"
    env.watcher.online = False  # kein Spoolman-WS → Fallback auf Polling
    spool = env.fake.add_spool(location="13", extra={"verpackt": "false"})
    env.ip = filaman.address
    await env.scale.start()
    await env.wait_scale_online()
    await env.scale.write_tag(spool["id"])
    assert env.fake.spools[spool["id"]]["extra"]["verpackt"] == "false"
    assert logic.nfc_id(env.fake.spools[spool["id"]]) == filaman.uid


async def test_read_tag_updates_live_state_and_history(online, filaman):
    spool = online.fake.add_spool(location="21")
    await online.watcher.resync()
    await filaman.read_tag(str(spool["id"]))
    await asyncio.sleep(0.1)
    assert online.scale.tag["state"] == "spool"
    assert online.scale.tag["spool_id"] == spool["id"]
    rows = await online.db.query_history(kind="scale", spool_id=spool["id"])
    assert rows[0]["action"] == "tag_read" and rows[0]["number"] == "21"
    await filaman.remove_tag()
    await asyncio.sleep(0.1)
    assert online.scale.tag["state"] == "none"


async def test_unknown_and_empty_tags(online, filaman):
    await filaman.read_tag("0")
    await asyncio.sleep(0.05)
    assert online.scale.tag["state"] == "unknown"
    await filaman.broadcast({"type": "nfcData", "payload": {"error": "Empty Tag or Data not readable"}})
    await asyncio.sleep(0.05)
    assert online.scale.tag["state"] == "empty"


async def test_tag_read_after_weight_claims_history_for_scale(online, filaman):
    """Ende-zu-Ende über den Waagen-WebSocket: erst Gewicht in Spoolman, dann nfcData."""
    spool = online.fake.add_spool(location="31", remaining=900.0)
    await online.watcher.resync()
    online.fake.patch(spool["id"], {"remaining_weight": 880.0})
    await online.settle()
    await filaman.read_tag(str(spool["id"]))
    await asyncio.sleep(0.1)
    rows = await online.db.query_history(spool_id=spool["id"], kind="spool")
    assert rows[0]["source"] == logic.SOURCE_SCALE


# ---------------------------------------------------------------------------
# Abgleich mit Spoolman am Ende
# ---------------------------------------------------------------------------


async def test_write_reports_failure_when_spoolman_has_no_nfc(online, filaman):
    filaman.patch_nfc = False   # Firmware meldet "geschrieben", schickt die nfc_id aber nicht an Spoolman
    spool = online.fake.add_spool(location="16", extra={"verpackt": "true"})
    with pytest.raises(ScaleError, match="keine NFC-ID"):
        await online.scale.write_tag(spool["id"])
    assert logic.nfc_id(online.fake.spools[spool["id"]]) == ""
    rows = await online.db.query_history(kind="scale")
    assert rows[0]["action"] == "tag_write_failed" and "keine NFC-ID" in rows[0]["message"]
    assert not any(r["action"] == "tag_write_ok" for r in rows)
    # erneut versuchen klappt, sobald FilaMan die ID schickt
    filaman.patch_nfc = True
    result = await online.scale.write_tag(spool["id"])
    assert result["ok"] and result["verified"] and logic.nfc_id(online.fake.spools[spool["id"]]) == filaman.uid





async def test_reused_tag_reports_released_spool(online, filaman):
    first = online.fake.add_spool(location="25", extra={"nfc_id": json.dumps(filaman.uid)})
    second = online.fake.add_spool(location="29", extra={})
    result = await online.scale.write_tag(second["id"])
    assert result["released"] == [{"id": first["id"], "number": 25, "label": logic.label_of(first)}]
    assert logic.nfc_id(online.fake.spools[first["id"]]) == ""
    rows = await online.db.query_history(spool_id=first["id"], kind="scale")
    assert rows[0]["action"] == "tag_released"


async def test_rewrite_same_tag_same_spool_is_quick(online, filaman):
    spool = online.fake.add_spool(location="5", extra={"nfc_id": json.dumps(filaman.uid)})
    loop = asyncio.get_running_loop()
    start = loop.time()
    result = await online.scale.write_tag(spool["id"])
    assert result["ok"] and result["nfc_id"] == filaman.uid and result["released"] == []
    assert loop.time() - start < 1.5   # kein Warten bis zum Timeout, obwohl die UID gleich bleibt
