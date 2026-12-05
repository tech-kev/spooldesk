import asyncio
import json

from websockets.asyncio.server import serve

from app import logic
from app.services.backoff import Backoff
from app.services.spoolman_ws import SpoolmanWatcher, ws_url
from app.spoolman import SpoolmanClient
from tests.fakes import FakeFilaMan


def test_backoff_sequence():
    b = Backoff()
    assert [b.next() for _ in range(6)] == [5, 10, 20, 40, 60, 60]
    b.reset()
    assert b.next() == 5


def test_ws_url():
    assert ws_url("http://1.2.3.4:7912") == "ws://1.2.3.4:7912/api/v1/spool"
    assert ws_url("https://sm.example") == "wss://sm.example/api/v1/spool"


async def wait_for(cond, timeout=3.0):
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while not cond():
        if loop.time() > end:
            raise AssertionError("Bedingung nicht erfüllt")
        await asyncio.sleep(0.02)


async def test_scale_reconnects_after_power_cycle(env, fake):
    server = FakeFilaMan(fake)
    await server.start()
    port = server.port
    env.ip = server.address
    await env.scale.start()
    await env.wait_scale_online()

    await server.stop()  # Waage aus
    await wait_for(lambda: not env.scale.online)
    assert env.scale.status()["retry_in"] is not None

    server2 = FakeFilaMan(fake)
    await server2.start(port)  # Waage wieder an
    try:
        await wait_for(lambda: env.scale.online)
        rows = await env.db.query_history(kind="scale")
        actions = [r["action"] for r in rows]
        assert "disconnected" in actions and actions.count("connected") >= 2
    finally:
        await server2.stop()


async def test_scale_offline_no_log_spam(env, caplog):
    env.ip = "127.0.0.1:1"  # nichts erreichbar
    with caplog.at_level("INFO"):
        await env.scale.start()
        await asyncio.sleep(0.6)
    infos = [r for r in caplog.records if r.levelname in ("INFO", "WARNING") and "Waage" in r.getMessage()]
    assert len(infos) == 1
    assert env.scale.backoff.failures >= 2


async def test_manual_reconnect_skips_backoff(env, fake):
    env.scale.backoff = Backoff(initial=30, maximum=60)
    server = FakeFilaMan(fake)
    await server.start()
    port = server.port
    await server.stop()
    env.ip = f"127.0.0.1:{port}"
    await env.scale.start()
    await wait_for(lambda: env.scale.backoff.failures >= 1)
    server2 = FakeFilaMan(fake)
    await server2.start(port)
    try:
        await asyncio.sleep(0.2)
        assert not env.scale.online  # würde sonst 30 s warten
        env.scale.reconnect_now()
        await wait_for(lambda: env.scale.online, timeout=2)
    finally:
        await server2.stop()


async def test_heartbeat_timeout_triggers_reconnect(env, fake):
    server = FakeFilaMan(fake, respond_heartbeat=False)
    await server.start()
    try:
        env.ip = server.address
        await env.scale.start()
        await env.wait_scale_online()
        await wait_for(lambda: server.connections >= 2, timeout=4)
    finally:
        await server.stop()


async def test_spoolman_watcher_reconnects(db, fake):
    """Echter WebSocket-Server als Spoolman-Ersatz: Verbindung weg → Reconnect → Resync."""
    connections = []

    async def handler(ws):
        connections.append(ws)
        try:
            async for _ in ws:
                pass
        except Exception:
            pass

    server = await serve(handler, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    from app.events import EventBus
    tracker = logic.SourceTracker()

    class Client(SpoolmanClient):
        @property
        def base_url(self):
            return f"http://127.0.0.1:{port}"

    client = Client(lambda: "", tracker, transport=fake.transport())
    watcher = SpoolmanWatcher(client, db, EventBus(), tracker, backoff=Backoff(initial=0.05, maximum=0.2))
    fake.add_spool(location="1")
    await watcher.start()
    try:
        await wait_for(lambda: watcher.online)
        assert any(f["key"] == "verpackt" for f in fake.fields)  # beim Verbinden angelegt
        await connections[0].close()
        await wait_for(lambda: len(connections) >= 2)
        await wait_for(lambda: watcher.online)
        # Event über den echten WS
        spool = dict(fake.spools[1], location="2")
        await connections[-1].send(json.dumps({"type": "updated", "resource": "spool", "date": "x", "payload": spool}))
        await wait_for(lambda: watcher.snapshots[1].get("location") == "2")
        actions = [r["action"] for r in await db.query_history(kind="spoolman")]
        assert "disconnected" in actions and actions.count("connected") == 2
    finally:
        await watcher.stop()
        server.close()
        await server.wait_closed()
        await client.close()


# --- Wächter: die Verbindungsschleife darf nie still sterben (SOF-94) ------------------------------------------

async def test_scale_loop_restarts_after_unexpected_end(env, fake):
    """Endet die Schleife durch eine unbehandelte Ausnahme, startet der Wächter sie neu und sie verbindet wieder."""
    server = FakeFilaMan(fake)
    await server.start()
    port = server.port
    await server.stop()
    env.ip = f"127.0.0.1:{port}"

    original_wait = env.scale._wait
    calls = {"n": 0}

    async def broken_wait(timeout):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("kaputt")
        await original_wait(timeout)

    env.scale._wait = broken_wait
    await env.scale.start()
    first = env.scale._guard.task
    await wait_for(lambda: first.done())
    server2 = FakeFilaMan(fake)
    await server2.start(port)
    try:
        await wait_for(lambda: env.scale.online)
        assert env.scale._guard.restarts >= 1
        assert env.scale._guard.task is not first
    finally:
        await server2.stop()


async def test_scale_loop_restarts_after_stray_cancel(env, fake):
    """Ein verirrtes CancelledError (Wettlauf eines Timeouts) beendet den Task – der Wächter belebt ihn wieder."""
    server = FakeFilaMan(fake)
    await server.start()
    try:
        env.ip = server.address
        await env.scale.start()
        await env.wait_scale_online()
        first = env.scale._guard.task
        first.cancel()
        await wait_for(lambda: env.scale._guard.task is not first)
        await wait_for(lambda: server.connections >= 2)
        await env.wait_scale_online()
    finally:
        await server.stop()


async def test_scale_loop_restarts_when_stalled(db, fake):
    """Hängt der Verbindungsaufbau ohne Timeout, erkennt der Wächter das am fehlenden Lebenszeichen."""
    from app.events import EventBus
    from app.services.scale import ScaleService
    from tests.conftest import FAST
    from dataclasses import replace

    server = FakeFilaMan(fake)
    await server.start()
    hung = asyncio.Event()

    class Hanging:
        async def __aenter__(self):
            hung.set()
            await asyncio.Event().wait()  # kommt nie zurück

        async def __aexit__(self, *exc):
            return False

    calls = {"n": 0}

    def connect_fn(uri, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            return Hanging()
        from websockets.asyncio.client import connect
        return connect(uri, **kwargs)

    tracker = logic.SourceTracker()
    client = SpoolmanClient(lambda: "http://spoolman.test", tracker, transport=fake.transport())
    scale = ScaleService(lambda: server.address, db, EventBus(), tracker, client, connect_fn=connect_fn,
                         backoff=Backoff(initial=0.05, maximum=0.2), timeouts=replace(FAST, stall_after=0.5))
    await scale.start()
    try:
        await asyncio.wait_for(hung.wait(), 2)
        assert not scale.online
        await wait_for(lambda: scale.online, timeout=4)
        assert scale._guard.restarts == 1
    finally:
        await scale.stop()
        await server.stop()
        await client.close()


async def test_manual_reconnect_revives_dead_loop(env, fake):
    """Tipp auf den Status-Punkt (reconnect_now) startet eine tote Schleife sofort neu, ohne auf den Wächter zu warten."""
    env.scale._guard.interval = 60  # Wächter würde zu spät kommen
    server = FakeFilaMan(fake)
    await server.start()
    try:
        env.ip = server.address
        await env.scale.start()
        await env.wait_scale_online()
        first = env.scale._guard.task
        first.cancel()
        await wait_for(lambda: first.done())
        env.scale.reconnect_now()
        assert env.scale._guard.task is not first
        await wait_for(lambda: server.connections >= 2)
        await env.wait_scale_online()
    finally:
        await server.stop()


async def test_scale_offline_logs_sign_of_life(env, caplog):
    """Nach der ersten Meldung bleibt das Log ruhig, meldet sich aber periodisch mit „weiterhin nicht erreichbar“."""
    env.scale.t.offline_log_every = 0.3
    env.ip = "127.0.0.1:1"
    with caplog.at_level("INFO"):
        await env.scale.start()
        await asyncio.sleep(0.8)
    messages = [r.getMessage() for r in caplog.records if r.levelname == "INFO" and "Waage" in r.getMessage()]
    assert sum("weiterhin nicht erreichbar" in m for m in messages) >= 1
    assert len(messages) < env.scale.backoff.failures  # nicht jeder Fehlversuch landet auf INFO


async def test_spoolman_watcher_loop_restarts(db, fake):
    from app.events import EventBus

    async def handler(ws):
        try:
            async for _ in ws:
                pass
        except Exception:
            pass

    server = await serve(handler, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    tracker = logic.SourceTracker()

    class Client(SpoolmanClient):
        @property
        def base_url(self):
            return f"http://127.0.0.1:{port}"

    client = Client(lambda: "", tracker, transport=fake.transport())
    watcher = SpoolmanWatcher(client, db, EventBus(), tracker, backoff=Backoff(initial=0.05, maximum=0.2))
    watcher._guard.interval = 0.1
    await watcher.start()
    try:
        await wait_for(lambda: watcher.online)
        first = watcher._guard.task
        first.cancel()
        await wait_for(lambda: watcher._guard.task is not first)
        await wait_for(lambda: watcher.online)
        assert watcher._guard.restarts == 1
    finally:
        await watcher.stop()
        server.close()
        await server.wait_closed()
        await client.close()
