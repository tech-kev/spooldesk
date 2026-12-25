"""Steckdose der Waage: Home Assistant als Nachbau hinter einem httpx-MockTransport."""

import asyncio
import json

import httpx
import pytest

from app.main import build_context, create_app
from app.services.scale_plug import PlugError, PlugTimeouts, ScalePlug
from app.settings import Settings, normalize_origin, valid_plug_entity
from app.spoolman import SpoolmanClient
from tests.fakes import FakeSpoolman

TOKEN = "ha-geheimes-token"
ENTITY = "switch.waage"
FAST = PlugTimeouts(http=1.0, poll=0.05, confirm=0.3, confirm_step=0.01)


class FakeHA:
    """Verhält sich wie die REST-API: 401 ohne Token, 404 ohne Entität, 200 auch bei Geräten, die nicht reagieren."""

    def __init__(self):
        self.state = "off"
        self.delay = 0          # so viele Abfragen dauert es, bis der neue Zustand sichtbar ist
        self.reacts = True
        self.down = False
        self.override = None
        self.calls: list[tuple[str, dict]] = []
        self.reads = 0
        self._pending = None

    def handle(self, request: httpx.Request) -> httpx.Response:
        if self.down:
            raise httpx.ConnectError("aus")
        if self.override is not None:
            return self.override
        assert request.url.host == "ha.test"
        if request.headers.get("authorization") != f"Bearer {TOKEN}":
            return httpx.Response(401, text="401: Unauthorized")
        path = request.url.path
        if request.method == "GET" and path == f"/api/states/{ENTITY}":
            self.reads += 1
            if self._pending:
                target, left = self._pending
                self._pending = (target, left - 1) if left else None
                if not left:
                    self.state = target
            return httpx.Response(200, json={"entity_id": ENTITY, "state": self.state,
                                             "attributes": {"friendly_name": "Filaman Waage"}})
        if request.method == "POST" and path.startswith("/api/services/"):
            self.calls.append((path, json.loads(request.content)))
            if self.reacts:
                self._pending = ("on" if path.endswith("turn_on") else "off", self.delay)
            return httpx.Response(200, json=[])
        return httpx.Response(404, json={"message": "Entity not found."})


@pytest.fixture
def ha():
    return FakeHA()


@pytest.fixture
async def plug(env, ha):
    settings = Settings(env.db)
    await settings.load()
    await settings.update({"ha_url": "http://ha.test:8123", "scale_plug_entity": ENTITY, "ha_token": TOKEN})
    p = ScalePlug(settings, env.db, env.bus, timeouts=FAST, transport=httpx.MockTransport(ha.handle))
    settings.on_change(p.on_settings_change)
    p.power = []
    p.on_power = p.power.append
    yield p
    await p.stop()


async def until(check, timeout=2.0):
    end = asyncio.get_running_loop().time() + timeout
    while not check():
        assert asyncio.get_running_loop().time() < end, "Bedingung nicht erreicht"
        await asyncio.sleep(0.01)


async def test_switch_waits_for_real_state(plug, ha, env):
    ha.delay = 3
    assert await plug.switch(True) == {"configured": True, "on": True, "name": "Filaman Waage", "error": ""}
    assert ha.calls == [("/api/services/switch/turn_on", {"entity_id": ENTITY})]
    assert ha.reads >= 4 and plug.power == [True]
    await plug.switch(False)
    assert ha.calls[-1][0] == "/api/services/switch/turn_off" and plug.power == [True, False]
    rows = await env.db.query_history()
    assert [r["action"] for r in rows if r["action"].startswith("plug_")] == ["plug_off", "plug_on"]


async def test_switch_to_current_state_does_nothing(plug, ha, env):
    await plug.switch(False)
    assert ha.calls == [] and plug.power == []
    assert not any(r["action"].startswith("plug_") for r in await env.db.query_history())


async def test_plug_that_does_not_react_is_an_error(plug, ha):
    ha.reacts = False
    with pytest.raises(PlugError, match="nicht reagiert"):
        await plug.switch(True)
    assert plug.on is False and plug.power == []


async def test_blocked_only_when_switching_off(plug, ha):
    ha.state = "on"
    plug.blocked = lambda: "Update läuft"
    with pytest.raises(PlugError, match="Update läuft"):
        await plug.switch(False)
    assert ha.calls == [] and ha.state == "on"
    assert (await plug.switch(True))["on"] is True


@pytest.mark.parametrize("change, text", [
    (lambda ha: setattr(ha, "down", True), "nicht erreichbar"),
    (lambda ha: setattr(ha, "state", "unavailable"), "nicht verfügbar"),
    (lambda ha: setattr(ha, "override", httpx.Response(500)), "Fehler 500"),
    (lambda ha: setattr(ha, "override", httpx.Response(301, headers={"location": "https://ha.test"})), "leitet"),
    (lambda ha: setattr(ha, "override", httpx.Response(200, text="<html>")), "kein Home Assistant"),
    (lambda ha: setattr(ha, "override", httpx.Response(200, json=[])), "kein Home Assistant"),
])
async def test_errors_are_readable_and_recover(plug, ha, change, text):
    change(ha)
    status = await plug.refresh()
    assert status["on"] is None and text in status["error"]
    with pytest.raises(PlugError, match=text):
        await plug.switch(True)
    ha.down, ha.state, ha.override = False, "off", None
    assert (await plug.refresh())["error"] == ""


async def test_wrong_token_and_unknown_entity(plug):
    await plug.settings.update({"ha_token": "falsch"})
    assert "Token" in (await plug.refresh())["error"]
    await plug.settings.update({"ha_token": TOKEN, "scale_plug_entity": "switch.andere"})
    assert "switch.andere gibt es" in (await plug.refresh())["error"]


async def test_polls_only_while_a_page_is_open(plug, ha, env):
    env.bus.unsubscribe(env.events)
    await plug.start()
    await asyncio.sleep(0.2)
    assert ha.reads == 0
    queue = env.bus.subscribe()
    plug.wake()
    await until(lambda: plug.on is False)
    ha.state = "on"  # in Home Assistant geschaltet
    await until(lambda: plug.on is True)
    assert plug.power == [True]
    messages = [queue.get_nowait() for _ in range(queue.qsize())]
    assert len([m for m in messages if m.startswith("event: plug_status")]) == 2  # nur Änderungen


async def test_unconfigured_never_asks(plug, ha):
    await plug.settings.update({"ha_token": None})
    assert plug.status()["configured"] is False
    with pytest.raises(PlugError, match="Keine Steckdose"):
        await plug.switch(True)
    assert ha.reads == 0


def test_normalizing():
    assert normalize_origin("ha.local:8123/lovelace/0") == "http://ha.local:8123"
    assert normalize_origin("https://ha.example.de/") == "https://ha.example.de"
    assert normalize_origin("http://[") == "" and normalize_origin("") == ""
    assert valid_plug_entity("switch.arbeitszimmer_filaman_waage") and valid_plug_entity("input_boolean.x")
    for bad in ("light.x", "switch.", "switch.a/../../config", "switch.a\n", "Switch.a"):
        assert not valid_plug_entity(bad), bad


# --- API und Zusammenspiel mit der Waage --------------------------------------------

@pytest.fixture
async def web(tmp_path, ha):
    holder = {}

    async def factory():
        client = SpoolmanClient(lambda: "http://spoolman.test", transport=FakeSpoolman().transport())
        holder["ctx"] = await build_context(tmp_path / "app.db", start_services=False, spoolman=client,
                                            plug_kwargs={"timeouts": FAST, "transport": httpx.MockTransport(ha.handle)})
        return holder["ctx"]

    app = create_app(factory)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as http:
            assert (await http.post("/api/scale/plug", json={"on": True})).status_code == 401
            await http.post("/setup", data={"password": "geheim123", "password2": "geheim123"})
            yield http, holder["ctx"]


async def configure(http):
    r = await http.put("/api/settings", json={"ha_url": "ha.test:8123/lovelace", "scale_plug_entity": f" {ENTITY} "})
    assert r.status_code == 200 and r.json()["ha_url"] == "http://ha.test:8123"
    assert r.json()["scale_plug_entity"] == ENTITY
    r = await http.post("/api/settings/secret", json={"key": "ha_token", "value": TOKEN})
    assert r.json()["secrets"]["ha_token"] is True and TOKEN not in r.text


async def test_api(web, ha):
    http, _ = web
    assert (await http.get("/api/status")).json()["plug"]["configured"] is False
    assert (await http.post("/api/scale/plug/test")).status_code == 400
    assert (await http.put("/api/settings", json={"scale_plug_entity": "light.x"})).status_code == 400
    await configure(http)
    r = await http.post("/api/scale/plug/test")
    assert r.json() == {"ok": True, "configured": True, "on": False, "name": "Filaman Waage", "error": ""}
    assert ha.calls == []  # Testen schaltet nicht
    assert (await http.post("/api/scale/plug", json={"on": True})).json()["on"] is True
    for path in ("/api/status", "/api/settings"):
        assert TOKEN not in (await http.get(path)).text
    ha.down = True
    r = await http.post("/api/scale/plug", json={"on": False})
    assert r.status_code == 409 and "nicht erreichbar" in r.json()["detail"]


async def test_no_power_off_during_firmware_update(web, ha):
    http, ctx = web
    await configure(http)
    await http.post("/api/scale/plug", json={"on": True})
    await ctx.settings.update({"scale_token_hash": "x"})
    for state in ("running", "restarting"):
        ctx.scale.device.update = {"state": state, "pct": 40}
        r = await http.post("/api/scale/plug", json={"on": False})
        assert r.status_code == 409 and "aktualisiert" in r.json()["detail"]
    assert ha.state == "on"
    ctx.scale.device.update = {"state": "done", "pct": 100}
    assert (await http.post("/api/scale/plug", json={"on": False})).json()["on"] is False


async def test_scale_follows_the_plug(web, ha, filaman):
    """Einschalten verbindet sofort, Ausschalten trennt sofort statt nach der Zeitüberschreitung."""
    http, ctx = web
    await configure(http)
    port = filaman.port
    await filaman.stop()  # ohne Strom
    await ctx.settings.update({"scale_ip": f"127.0.0.1:{port}"})
    await ctx.scale.start()
    await until(lambda: ctx.scale.legacy.backoff.failures > 0)  # nächster Versuch erst in 5 s
    await filaman.start(port)
    await http.post("/api/scale/plug", json={"on": True})
    await until(lambda: ctx.scale.online)
    events = ctx.bus.subscribe()
    await http.post("/api/scale/plug", json={"on": False})
    # Der Nachbau läuft ohne Strom weiter und wird gleich wieder verbunden, deshalb zählt das Ereignis
    async with asyncio.timeout(2):
        while '"online": false' not in (message := await events.get()) or "event: scale_status" not in message:
            pass


async def test_reconnect_request_skips_only_one_wait(env):
    """Nach dem Einschalten zählt genau ein Sofortversuch, danach gilt wieder die normale Wartezeit."""
    waiting = asyncio.create_task(env.scale._wait(5))
    await asyncio.sleep(0.02)
    env.scale.reconnect_now()
    await asyncio.wait_for(waiting, 1)
    with pytest.raises(asyncio.TimeoutError):
        await asyncio.wait_for(env.scale._wait(5), 0.1)
