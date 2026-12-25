"""Eine Oberfläche für beide Waagen: solange nichts gekoppelt ist FilaMan, danach die SpoolDesk-Waage."""

from __future__ import annotations

import asyncio
from typing import Callable

from .scale import ScaleService
from .scale_common import ScaleError
from .scale_device import DeviceScale


class ScaleHub:
    def __init__(self, legacy: ScaleService, device: DeviceScale) -> None:
        self.legacy = legacy
        self.device = device
        self._started = False
        self._tasks: set[asyncio.Task] = set()

    @property
    def active(self) -> ScaleService | DeviceScale:
        return self.device if self.device.paired else self.legacy

    def require_device(self) -> DeviceScale:
        if not self.device.paired:
            raise ScaleError("Das geht nur mit der SpoolDesk-Firmware auf der Waage (Einstellungen → Waage).")
        return self.device

    # --- Lebenszyklus ---------------------------------------------------------
    async def start(self) -> None:
        self._started = True
        await self.device.start()
        if not self.device.paired:
            await self.legacy.start()

    async def stop(self) -> None:
        self._started = False
        await self.legacy.stop()
        await self.device.stop()

    async def pair(self, ip: str, code: str, url: str) -> dict:
        await self.device.pair(ip, code, url)
        await self.legacy.stop()
        self.active._publish_status()
        return self.status()

    async def unpair(self) -> dict:
        await self.device.unpair()
        if self._started:
            await self.legacy.start()
        self.active._publish_status()
        return self.status()

    def restart(self) -> None:
        """Nach Änderung der IP. Die SpoolDesk-Waage verbindet sich selbst, ihr ist die IP egal."""
        if not self.device.paired:
            self.legacy.restart()

    def reconnect_now(self) -> None:
        if not self.device.paired:
            self.legacy.reconnect_now()

    # --- Steckdose ---------------------------------------------------------------
    def power_off_blocked(self) -> str:
        """Grund, warum der Waage gerade nicht der Strom genommen werden darf (leer = darf)."""
        update = self.device.update
        if self.device.paired and update and update["state"] in ("running", "restarting"):
            return "Die Waage wird gerade aktualisiert, bitte jetzt nicht ausschalten"
        if self.job:
            return "Gerade wird ein Tag zugeordnet, bitte danach ausschalten"
        return ""

    def on_power(self, on: bool) -> None:
        """Steckdose geschaltet: mit Strom gleich verbinden, ohne Strom nicht erst auf die Zeitüberschreitung warten."""
        if on:
            self.reconnect_now()
        elif self.online:
            task = asyncio.create_task(self.active.disconnect())
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)

    def add_tag_listener(self, callback: Callable) -> None:
        self.legacy.add_tag_listener(callback)
        self.device.add_tag_listener(callback)

    # --- Durchgereicht ---------------------------------------------------------
    @property
    def online(self) -> bool:
        return self.active.online

    @property
    def tag(self) -> dict:
        return self.active.tag

    @property
    def job(self):
        return self.active.job

    def status(self) -> dict:
        return self.active.status()

    async def write_tag(self, spool_id: int, extra_updates: dict | None = None) -> dict:
        return await self.active.write_tag(spool_id, extra_updates)

    async def tare(self) -> dict:
        return await self.active.tare()

    async def test(self, ip: str) -> dict:
        return await self.active.test(ip)
