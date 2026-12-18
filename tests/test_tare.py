import asyncio

import pytest

from app.services.scale import ScaleError


@pytest.fixture
async def online(env, filaman):
    env.ip = filaman.address
    await env.scale.start()
    await env.wait_scale_online()
    return env


async def test_tare_sends_firmware_command(online, filaman):
    result = await online.scale.tare()

    assert result == {"ok": True}
    assert {"type": "scale", "payload": "tare"} in filaman.received
    assert filaman.tares == 1
    rows = await online.db.query_history()
    assert any(r["kind"] == "scale" and r["action"] == "tare" for r in rows)


async def test_tare_offline_raises(env):
    with pytest.raises(ScaleError, match="offline"):
        await env.scale.tare()


async def test_tare_without_answer_times_out(online, filaman):
    filaman.respond_scale = False
    with pytest.raises(ScaleError, match="nicht geantwortet"):
        await online.scale.tare()
    # danach ist ein neuer Versuch möglich
    filaman.respond_scale = True
    assert (await online.scale.tare())["ok"] is True


async def test_tare_error_from_scale(online, filaman):
    async def answer_error():
        await asyncio.sleep(0.05)
        await filaman.broadcast({"type": "scale", "payload": "error"})

    filaman.respond_scale = False
    asyncio.create_task(answer_error())
    with pytest.raises(ScaleError, match="Fehler beim Tarieren"):
        await online.scale.tare()


async def test_scale_answer_without_request_is_ignored(online, filaman):
    await filaman.broadcast({"type": "scale", "payload": "success"})
    await asyncio.sleep(0.05)
    assert online.scale.online
