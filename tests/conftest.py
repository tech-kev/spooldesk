import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("DATA_DIR", str(ROOT / ".pytest-data"))
os.environ.setdefault("LOG_DIR", str(ROOT / ".pytest-data" / "logs"))

import asyncio
import json

import pytest

from app import logic
from app.db import Database
from app.events import EventBus
from app.services.backoff import Backoff
from app.services.scale import ScaleService, WriteTimeouts
from app.services.spoolman_ws import SpoolmanWatcher
from app.spoolman import SpoolmanClient
from tests.fakes import FakeFilaMan, FakeSpoolman

FAST = WriteTimeouts(ack=1.0, tag_search=0.5, tag_margin=0.5, final=1.0, spoolman_sync=1.0,
                     heartbeat_interval=0.2, heartbeat_timeout=0.8, idle_wait=0.5, watchdog_interval=0.1,
                     stall_after=30.0)


class Env:
    """Verdrahtet Fake-Spoolman, Watcher (ohne echten WS) und ScaleService."""

    def __init__(self, db, fake, scale_ip=""):
        self.db = db
        self.fake = fake
        self.bus = EventBus()
        self.events = self.bus.subscribe()
        self.tracker = logic.SourceTracker()
        self.client = SpoolmanClient(lambda: "http://spoolman.test", self.tracker, transport=fake.transport())
        self.watcher = SpoolmanWatcher(self.client, db, self.bus, self.tracker)
        self.ip = scale_ip
        self.scale = ScaleService(lambda: self.ip, db, self.bus, self.tracker, self.client, watcher=self.watcher,
                                  backoff=Backoff(initial=0.05, maximum=0.2), timeouts=FAST)
        self._tasks = set()
        # Spoolman-Events direkt an den Watcher liefern (simuliert den Spoolman-WebSocket)
        fake.listeners.append(self._deliver)

    def _deliver(self, event):
        task = asyncio.get_running_loop().create_task(self.watcher.handle_message(json.dumps(event)))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def settle(self):
        for _ in range(5):
            if self._tasks:
                await asyncio.gather(*list(self._tasks))
            await asyncio.sleep(0.01)

    async def wait_scale_online(self, timeout=3.0):
        loop = asyncio.get_running_loop()
        end = loop.time() + timeout
        while not self.scale.online:
            if loop.time() > end:
                raise AssertionError("Waage wurde nicht online")
            await asyncio.sleep(0.02)


@pytest.fixture
async def db(tmp_path):
    database = Database(tmp_path / "test.db")
    await database.connect()
    yield database
    await database.close()


@pytest.fixture
def fake():
    return FakeSpoolman()


@pytest.fixture
async def env(db, fake):
    e = Env(db, fake)
    await e.client.ensure_verpackt_field()
    e.watcher.online = True
    await e.watcher.resync()
    yield e
    await e.scale.stop()
    await e.client.close()


@pytest.fixture
async def filaman(fake):
    server = FakeFilaMan(fake)
    await server.start()
    yield server
    await server.stop()
