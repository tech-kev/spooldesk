"""SpoolDesk-Waage: echter HTTP-/WebSocket-Server, nachgebildete Waage nach docs/PROTOKOLL.md (Firmware-Repo)."""

import asyncio
import hashlib
import json
from dataclasses import replace

import httpx
import pytest
import uvicorn
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed, InvalidStatus

from app import logic
from app.main import build_context, create_app
from app.scale_firmware import Firmware, bundled, is_newer
from app.services.scale_device import DeviceTimeouts, hash_token
from app.services.tag_memory import TagMemory, normalize_uid
from app.spoolman import SpoolmanClient
from tests.fakes import FakeSpoolman

TOKEN = "ab" * 32
UID = "4:a9:9e:3d:c7:2a:81"
UID2 = "4:11:22:33:44:55:66"
FAST = DeviceTimeouts(hello=1.0, silence=10.0, command=0.6, assign=0.8, update=1.0, update_restart=0.5, stable=0.3,
                      retry_tag=0.1, http=1.0)


class FakeDevice:
    """Hält sich an das Protokoll: hello zuerst, erst nach welcome weiter, Befehle beantworten."""

    def __init__(self, port: int) -> None:
        self.url = f"ws://127.0.0.1:{port}/device/ws"
        self.ws = None
        self.received: list[dict] = []
        self.answers: dict[str, object] = {}
        self.place = 0
        self.n = 0
        self._reader = None

    async def connect(self, token=TOKEN, **hello):
        self.ws = await connect(self.url, additional_headers={"Authorization": f"Bearer {token}"})
        await self.send(t="hello", **{"v": 1, "id": "dev1", "fw": "1.0.0", "boot": 7, "reset": "Strom an",
                                      "ip": "192.0.2.7", "rssi": -50, "nfc": True, "scale": True, "cal": True,
                                      "auto_zero": True, "ota": "", **hello})
        self._reader = asyncio.create_task(self._read())
        await self.expect("welcome")

    async def _read(self):
        while True:
            try:
                msg = json.loads(await self.ws.recv())
            except ConnectionClosed:
                return
            self.received.append(msg)
            if msg["t"] == "cmd":
                answer = self.answers.get(msg["name"], True)
                if answer is True:
                    await self.send(t="result", id=msg["id"], ok=True)
                elif answer is not None:
                    await self.send(t="result", id=msg["id"], ok=False, err=answer)

    async def send(self, **msg):
        await self.ws.send(json.dumps(msg))

    async def expect(self, t, /, timeout=2.0, **fields):
        end = asyncio.get_running_loop().time() + timeout
        while True:
            for msg in self.received:
                if msg["t"] == t and all(msg.get(k) == v for k, v in fields.items()):
                    return msg
            if asyncio.get_running_loop().time() > end:
                raise AssertionError(f"{t} {fields} fehlt in {self.received}")
            await asyncio.sleep(0.01)

    async def put(self, uid):
        self.place += 1
        await self.send(t="tag", uid=uid, place=self.place)

    async def take(self):
        await self.send(t="tag_gone", place=self.place)

    async def measure(self, uid, grams, mid=None):
        self.n += 1
        mid = mid or f"7-{self.n}"
        await self.send(t="measure", id=mid, place=self.place, uid=uid, g=grams, age=0)
        return mid

    async def close(self):
        if self.ws:
            await self.ws.close()


class Rig:
    def __init__(self, fake, ctx, http, port):
        self.fake, self.ctx, self.http, self.port = fake, ctx, http, port
        self.device = ctx.scale.device
        self.scale = FakeDevice(port)

    async def wait(self, condition, timeout=2.0):
        end = asyncio.get_running_loop().time() + timeout
        while not condition():
            assert asyncio.get_running_loop().time() < end, "Zeit abgelaufen"
            await asyncio.sleep(0.01)

    def measures(self):
        return [(p, b) for m, p, b in self.fake.requests if m == "PUT" and p.endswith("/measure")]

    def spool(self, number, uid=None, **kw):
        return self.fake.add_spool(location=str(number), extra={"nfc_id": json.dumps(uid)} if uid else {}, **kw)

    async def sync(self):
        self.ctx.watcher.online = True
        await self.ctx.watcher.resync()
        await self.device.memory.sync()


@pytest.fixture
async def rig(tmp_path):
    fake = FakeSpoolman()
    fake.add_filament(name="Jade White", material="PLA")
    holder = {}
    firmware = tmp_path / "spooldesk-scale-1.1.0.bin"
    firmware.write_bytes(b"firmware" * 100)
    fw = Firmware("1.1.0", firmware.name, 800, hashlib.sha256(firmware.read_bytes()).hexdigest(), firmware)

    async def factory():
        client = SpoolmanClient(lambda: "http://spoolman.test", transport=fake.transport())
        ctx = await build_context(tmp_path / "app.db", start_services=False, spoolman=client,
                                  device_kwargs={"timeouts": FAST, "firmware_source": lambda: fw})
        await client.ensure_verpackt_field()
        await ctx.settings.update({"scale_token_hash": hash_token(TOKEN)})
        tasks = set()

        def deliver(event):
            task = asyncio.get_running_loop().create_task(ctx.watcher.handle_message(json.dumps(event)))
            tasks.add(task)
            task.add_done_callback(tasks.discard)

        fake.listeners.append(deliver)
        holder["ctx"] = ctx
        return ctx

    server = uvicorn.Server(uvicorn.Config(create_app(factory), port=0, log_level="error", timeout_graceful_shutdown=1))
    task = asyncio.create_task(server.serve())
    while not server.started:
        await asyncio.sleep(0.01)
    port = server.servers[0].sockets[0].getsockname()[1]
    async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", timeout=5) as http:
        await http.post("/setup", data={"password": "geheim123", "password2": "geheim123"})
        r = Rig(fake, holder["ctx"], http, port)
        yield r
        await r.scale.close()
    server.should_exit = True
    await task


# --- Verbindung ------------------------------------------------------------------------------

async def test_firmware_download_is_accepted_by_filaman_upgrade_page(rig):
    """FilaMan prüft den Dateinamen: fester Anfang, und „website“ würde als Dateisystem geflasht."""
    r = await rig.http.get("/api/scale/firmware")
    assert r.status_code == 200 and r.content[:1] == b"\xe9"
    name = r.headers["content-disposition"].split('filename="')[1].rstrip('"')
    assert name.startswith("upgrade_filaman_firmware_") and name.endswith(".bin") and "website" not in name


async def test_wrong_token_is_rejected(rig):
    for header in ({}, {"Authorization": "Bearer falsch"}):
        with pytest.raises(InvalidStatus) as exc:
            await connect(rig.scale.url, additional_headers=header)
        assert exc.value.response.status_code == 403
    assert not rig.device.online


async def test_connects_and_learns_address(rig):
    await rig.scale.connect()
    await rig.wait(lambda: rig.device.online)
    status = (await rig.http.get("/api/status")).json()["scale"]
    assert status["mode"] == "device" and status["ip"] == "192.0.2.7"
    assert status["firmware"] == {"installed": "1.0.0", "bundled": "1.1.0", "newer": True}
    assert rig.ctx.settings.scale_ip == "192.0.2.7"


async def test_silent_scale_counts_as_offline(rig):
    rig.device.t = replace(FAST, silence=0.3)
    await rig.scale.connect()
    await rig.wait(lambda: not rig.device.online, timeout=3)
    assert "antwortet nicht" in rig.device.last_error


async def test_new_connection_replaces_old(rig):
    await rig.scale.connect()
    second = FakeDevice(rig.port)
    await second.connect(fw="1.0.1")
    await rig.scale.ws.wait_closed()
    await asyncio.sleep(0.05)
    assert rig.device.online and rig.device.info["fw"] == "1.0.1"
    await second.close()


async def test_garbage_does_not_break_the_connection(rig):
    await rig.scale.connect()
    await rig.scale.ws.send("kein json")
    await rig.scale.ws.send("[1]")
    await rig.scale.send(t="unbekannt")
    await rig.scale.send(t="measure")
    await rig.scale.send(t="weight", g=12, stable=True)
    await rig.wait(lambda: rig.device.weight == {"g": 12, "stable": True})


# --- Wiegen -----------------------------------------------------------------------------------

async def test_weighing_books_once_and_shows_rest(rig):
    spool = rig.spool(42, UID, remaining=700.0)
    await rig.sync()
    await rig.scale.connect()
    await rig.scale.put(UID)
    await rig.scale.expect("show", kind="spool", title="#42", l1="PLA Jade White")
    mid = await rig.scale.measure(UID, 862)
    await rig.scale.expect("ack", id=mid)
    await rig.scale.expect("show", l2="Rest 612 g")
    # Wiederholung derselben Messung (ack ging verloren): nur quittieren
    rig.scale.received.clear()
    await rig.scale.measure(UID, 862, mid)
    await rig.scale.expect("ack", id=mid)
    assert rig.measures() == [(f"/spool/{spool['id']}/measure", {"weight": 862.0})]
    rows = await rig.ctx.db.query_history(kind="spool", spool_id=spool["id"])
    assert rows[0]["source"] == logic.SOURCE_SCALE


async def test_measure_waits_for_spoolman(rig, monkeypatch):
    rig.spool(42, UID)
    await rig.sync()
    await rig.scale.connect()
    await rig.scale.put(UID)
    handle, down = rig.fake.handle, True

    def flaky(request):
        if down:
            raise httpx.ConnectError("weg")
        return handle(request)

    monkeypatch.setattr(rig.ctx.spoolman._client, "_transport", httpx.MockTransport(flaky))
    mid = await rig.scale.measure(UID, 900)
    await rig.scale.expect("show", kind="error", title="Spoolman")
    assert not [m for m in rig.scale.received if m["t"] == "ack"]
    down = False
    await rig.scale.measure(UID, 900, mid)  # die Waage wiederholt alle 3 s
    await rig.scale.expect("ack", id=mid)
    assert len(rig.measures()) == 1


async def test_buffered_measure_after_reconnect(rig):
    rig.spool(42, UID)
    await rig.sync()
    await rig.scale.connect()
    await rig.scale.send(t="measure", id="7-9", place=3, uid=UID, g=800, age=600)  # Tag liegt längst nicht mehr auf
    await rig.scale.expect("ack", id="7-9")
    assert len(rig.measures()) == 1


async def test_unknown_and_empty_reel_are_recognized(rig):
    rig.spool(7, UID, archived=False)
    await rig.sync()
    await rig.ctx.spoolman.archive_spool(1, keep_reel=True)  # leert nfc_id – das Gedächtnis kennt den Tag weiter
    await asyncio.sleep(0.05)
    await rig.scale.connect()
    await rig.scale.put(UID)
    await rig.scale.expect("show", title="Leerspule", l1="#7")
    assert rig.device.tag["spool_id"] == 1
    await rig.scale.take()
    await rig.scale.put(UID2)
    await rig.scale.expect("show", kind="unknown", title="Neuer Tag")
    mid = await rig.scale.measure(UID2, 900)
    await rig.scale.expect("ack", id=mid)
    assert rig.measures() == []


async def test_measure_without_tag(rig):
    spool = rig.spool(5)
    other = rig.spool(6, UID)
    await rig.sync()
    await rig.scale.connect()
    await rig.scale.send(t="weight", g=700, stable=True)
    await rig.wait(lambda: rig.device.weight)
    r = await rig.http.post("/api/scale/measure", json={"spool_id": spool["id"]})
    assert r.status_code == 200 and r.json()["spool"]["remaining_weight"] == 450
    await rig.scale.put(UID)
    await rig.scale.expect("show", title="#6")
    r = await rig.http.post("/api/scale/measure", json={"spool_id": spool["id"]})
    assert r.status_code == 409 and "#6" in r.json()["detail"]
    assert len(rig.measures()) == 1 and other["remaining_weight"] == 1000


# --- Zuordnen -----------------------------------------------------------------------------------

async def test_assign_waits_for_tag_and_books_weight(rig):
    spool = rig.spool(42)
    await rig.sync()
    await rig.scale.connect()
    task = asyncio.create_task(rig.http.post(f"/api/spools/{spool['id']}/write-tag", json={"packed": False}))
    await rig.scale.expect("prompt", title="Tag auflegen", l1="für #42")
    await rig.scale.put(UID)
    mid = await rig.scale.measure(UID, 1100)
    r = await task
    assert r.status_code == 200 and r.json()["nfc_id"] == UID and r.json()["verified"]
    await rig.scale.expect("ack", id=mid)
    await rig.scale.expect("prompt", ttl=0)
    await rig.scale.expect("show", title="#42", l2="Rest 850 g")
    assert len(rig.measures()) == 1
    assert json.loads(rig.fake.spools[spool["id"]]["extra"]["nfc_id"]) == UID


async def test_assign_uses_tag_already_on_scale(rig):
    spool = rig.spool(42)
    await rig.sync()
    await rig.scale.connect()
    await rig.scale.put(UID)
    await rig.scale.expect("show", title="Neuer Tag")
    r = await rig.http.post(f"/api/spools/{spool['id']}/write-tag", json={})
    assert r.status_code == 200 and r.json()["nfc_id"] == UID


async def test_assign_does_not_steal_a_tag(rig):
    old, new = rig.spool(12, UID), rig.spool(42)
    await rig.sync()
    await rig.scale.connect()
    await rig.scale.put(UID)
    await rig.scale.expect("show", title="#12")
    r = await rig.http.post(f"/api/spools/{new['id']}/write-tag", json={})
    assert r.status_code == 409
    assert json.loads(old["extra"]["nfc_id"]) == UID and "nfc_id" not in new["extra"]

    # mit ausdrücklicher Bestätigung
    task = asyncio.create_task(rig.http.post(f"/api/spools/{new['id']}/write-tag", json={}))
    await rig.wait(lambda: rig.device.job and rig.device.job.conflict)
    assert rig.device.job.conflict["number"] == 12
    assert (await rig.http.post("/api/scale/assign/force", json={"uid": UID2})).status_code == 409
    assert (await rig.http.post("/api/scale/assign/force", json={"uid": UID})).status_code == 200
    r = await task
    assert r.status_code == 200 and [x["number"] for x in r.json()["released"]] == [12]
    assert json.loads(old["extra"]["nfc_id"]) == ""
    # Ab jetzt zählt die neue Spule
    await rig.scale.measure(UID, 900)
    await rig.wait(lambda: rig.measures())
    assert rig.measures()[0][0] == f"/spool/{new['id']}/measure"


async def test_cancelled_assign_still_books_held_weight(rig):
    old, new = rig.spool(12, UID), rig.spool(42)
    await rig.sync()
    await rig.scale.connect()
    task = asyncio.create_task(rig.http.post(f"/api/spools/{new['id']}/write-tag", json={}))
    await rig.scale.expect("prompt", title="Tag auflegen")
    await rig.scale.put(UID)
    mid = await rig.scale.measure(UID, 900)
    await rig.scale.expect("ack", id=mid)
    await rig.http.post("/api/scale/assign/cancel")
    assert (await task).status_code == 409
    await rig.wait(lambda: rig.measures())
    assert rig.measures()[0][0] == f"/spool/{old['id']}/measure"


async def test_assign_fails_when_scale_disappears(rig):
    spool = rig.spool(42)
    await rig.sync()
    await rig.scale.connect()
    task = asyncio.create_task(rig.http.post(f"/api/spools/{spool['id']}/write-tag", json={}))
    await rig.scale.expect("prompt", title="Tag auflegen")
    await rig.scale.close()
    r = await task
    assert r.status_code == 409 and "Verbindung" in r.json()["detail"]
    assert rig.device.job is None


# --- Inventur -------------------------------------------------------------------------------------

async def test_inventory_leaves_spoolman_untouched_until_applied(rig):
    spool = rig.spool(42, UID, remaining=700.0)
    await rig.sync()
    await rig.scale.connect()
    await rig.ctx.inventory.start()
    await rig.ctx.inventory.set_params(12, 20)
    await rig.scale.put(UID)
    mid = await rig.scale.measure(UID, 862)
    await rig.scale.expect("ack", id=mid)
    assert rig.measures() == [] and spool["remaining_weight"] == 700
    item = await rig.ctx.inventory.item(spool["id"])
    assert item["state"] == "weighed" and item["measured_remaining"] == 612 and item["method"] == "direct"
    assert rig.ctx.inventory.card["phase"] == "measured"
    row = (await rig.ctx.inventory.evaluation())["rows"][0]
    assert row["result"] == 600 and row["changed_elsewhere"] is False
    await rig.ctx.inventory.apply()
    assert spool["used_weight"] == 400


async def test_aborted_inventory_needs_no_reset(rig):
    rig.spool(42, UID)
    await rig.sync()
    await rig.scale.connect()
    await rig.ctx.inventory.start()
    await rig.scale.put(UID)
    await rig.scale.expect("ack", id=await rig.scale.measure(UID, 862))
    before = len([r for r in rig.fake.requests if r[0] == "PATCH"])
    await rig.ctx.inventory.abort(reset=True)
    assert len([r for r in rig.fake.requests if r[0] == "PATCH"]) == before


# --- Befehle und Update -------------------------------------------------------------------------------

async def test_commands_report_the_real_result(rig):
    await rig.scale.connect()
    assert (await rig.http.post("/api/scale/tare")).json() == {"ok": True}
    rig.scale.answers["tare"] = "Das Gewicht wurde nicht ruhig."
    r = await rig.http.post("/api/scale/tare")
    assert r.status_code == 409 and r.json()["detail"] == "Das Gewicht wurde nicht ruhig."
    rig.scale.answers["tare"] = None
    r = await rig.http.post("/api/scale/tare")
    assert r.status_code == 409 and "nicht geantwortet" in r.json()["detail"]
    assert (await rig.http.post("/api/scale/calibrate", json={"step": "weight"})).status_code == 400
    assert (await rig.http.post("/api/scale/calibrate", json={"step": "weight", "grams": 500})).status_code == 200
    assert (await rig.scale.expect("cmd", name="cal_weight"))["g"] == 500


async def test_update_success(rig):
    await rig.scale.connect()
    r = await rig.http.post("/api/scale/update")
    assert r.json()["update"]["state"] == "running"
    cmd = await rig.scale.expect("cmd", name="ota")
    assert cmd["version"] == "1.1.0" and cmd["path"] == "/device/firmware/spooldesk-scale-1.1.0.bin" and cmd["size"] == 800
    await rig.wait(lambda: rig.device.update["state"] == "restarting")
    await rig.scale.close()
    again = FakeDevice(rig.port)
    await again.connect(fw="1.1.0", ota="ok")
    await rig.wait(lambda: rig.device.update["state"] == "done")
    assert rig.device.status()["firmware"]["newer"] is False
    await again.close()


async def test_update_failures_are_reported(rig):
    rig.scale.answers["ota"] = "Die Prüfsumme stimmt nicht."
    await rig.scale.connect()
    await rig.http.post("/api/scale/update")
    await rig.wait(lambda: rig.device.update["state"] == "error")
    assert rig.device.update["error"] == "Die Prüfsumme stimmt nicht."
    await rig.scale.close()
    again = FakeDevice(rig.port)
    await again.connect(ota="rolled_back")
    await rig.wait(lambda: "wieder 1.0.0" in (rig.device.update["error"] or ""))
    await again.close()


async def test_other_protocol_version_can_only_update(rig):
    rig.spool(42, UID)
    await rig.sync()
    await rig.scale.connect(v=2)
    await rig.scale.put(UID)
    await rig.scale.measure(UID, 900)
    assert (await rig.http.post("/api/scale/tare")).status_code == 409
    assert (await rig.http.post("/api/scale/update")).status_code == 200
    assert rig.measures() == []


async def test_firmware_download_needs_token(rig):
    fw = bundled()
    assert fw is not None and hashlib.sha256(fw.path.read_bytes()).hexdigest() == fw.sha256
    assert f"SDSCALE1;fw={fw.version};".encode() in fw.path.read_bytes()
    path = fw.url_path
    assert (await rig.http.get(path)).status_code == 401
    auth = {"Authorization": f"Bearer {TOKEN}"}
    r = await rig.http.get(path, headers=auth)
    assert r.status_code == 200 and int(r.headers["content-length"]) == fw.size
    assert (await rig.http.get("/device/firmware/manifest.json", headers=auth)).status_code == 404


def test_version_compare():
    assert is_newer("1.0.10", "1.0.9") and not is_newer("1.0.0", "1.0.0") and not is_newer("1.0.0", "1.1.0")


# --- Koppeln ---------------------------------------------------------------------------------------------

async def test_pairing_and_back(rig):
    seen = []

    def scale(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.content else {}
        seen.append((request.method, str(request.url), body))
        if request.url.host == "10.0.0.9":
            return httpx.Response(404, text="Not found")  # dort läuft noch FilaMan
        if request.url.path == "/pair" and body["code"] != "123456":
            return httpx.Response(403, json={"ok": False, "err": "Der Code stimmt nicht."})
        return httpx.Response(200, json={"ok": True, "id": "dev1", "fw": "1.0.0", "paired": False})

    await rig.http.post("/api/scale/unpair", json={"confirm": True})
    assert (await rig.http.get("/api/status")).json()["scale"]["mode"] == "filaman"
    assert (await rig.http.post("/api/scale/reboot")).status_code == 409
    rig.device._http_transport = httpx.MockTransport(scale)

    r = await rig.http.post("/api/scale/pair/start", json={"ip": "10.0.0.9"})
    assert r.status_code == 409 and "Firmware einspielen" in r.json()["detail"]
    assert (await rig.http.post("/api/scale/pair/start", json={"ip": "10.0.0.5"})).json()["fw"] == "1.0.0"
    for url in ("https://spooldesk.example", "http://localhost:8218", "192.168.0.2:8218"):
        assert (await rig.http.post("/api/scale/pair", json={"ip": "10.0.0.5", "code": "123456", "url": url})).status_code == 409
    before = len(seen)
    r = await rig.http.post("/api/scale/pair", json={"ip": "10.0.0.5", "code": "123456", "url": "http://10.0.0.5"})
    assert r.status_code == 409 and "Adresse der Waage" in r.json()["detail"]
    assert len(seen) == before and not rig.device.paired  # sonst wäre die Waage mit sich selbst gekoppelt
    url = f"http://192.168.0.2:{rig.port}"
    r = await rig.http.post("/api/scale/pair", json={"ip": "10.0.0.5", "code": "000000", "url": url})
    assert r.json()["detail"] == "Der Code stimmt nicht." and not rig.device.paired
    r = await rig.http.post("/api/scale/pair", json={"ip": "10.0.0.5", "code": "123456", "url": url + "/einstellungen"})
    assert r.status_code == 200 and r.json()["mode"] == "device"
    token = seen[-1][2]["token"]
    assert seen[-1][2]["url"] == url and len(token) == 64
    settings = (await rig.http.get("/api/settings")).text
    assert token not in settings and hash_token(token) not in settings
    await rig.scale.connect(token=token)


# --- Tag-Gedächtnis ---------------------------------------------------------------------------------------

async def test_memory_seeds_from_history(db):
    async def change(spool_id, old, new):
        await db.add_history(kind="spool", action="updated", source="other", spool_id=spool_id,
                             diff={"fields": {"nfc_id": [old, new]}, "other": []})

    await change(1, None, "04:A9:9E")
    await change(1, "04:A9:9E", "")
    await change(2, "", "5:1:2")
    await change(3, "", "5:1:2")
    memory = TagMemory(db)
    await memory.seed()
    assert await memory.get("4:a9:9e") == 1
    assert await memory.get("5:1:2") == 3
    assert normalize_uid("04:00:0F") == "4:0:f"


async def test_released_tag_does_not_win_back(db):
    memory = TagMemory(db)
    await memory.set(UID, 2)
    await memory.on_spool_event("updated", 1, {"extra": {"nfc_id": json.dumps(UID)}}, {"extra": {"nfc_id": '""'}}, "tool")
    assert await memory.get(UID) == 2
