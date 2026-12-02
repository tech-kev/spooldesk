"""HTTP-Client für Spoolman 0.22.1.

Fallstricke (verifiziert im Code von Tag v0.22.1):
- PATCH /spool/{id} mit ``extra``: Die API-Doku sagt "ersetzt alle Extra-Felder"; im Code
  (database/spool.py:update) werden nur die übergebenen Keys ersetzt. Andere Clients (FilaMan)
  verhalten sich je nach Version unterschiedlich – deshalb liest das Tool immer zuerst die Spule,
  führt ``extra`` zusammen und schreibt das komplette Dict.
- Extra-Werte sind JSON-kodierte Strings; unbekannte Keys lehnt Spoolman mit 400 ab.
- Nach Extra-Feldern lässt sich nicht filtern → alle Spulen holen und clientseitig filtern.
"""

from __future__ import annotations

import logging
import time
from typing import Any, Callable

import httpx

from . import logic

log = logging.getLogger(__name__)


class SpoolmanError(Exception):
    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


class SpoolmanClient:
    def __init__(self, get_url: Callable[[], str], tracker: logic.SourceTracker | None = None,
                 transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._get_url = get_url
        self.tracker = tracker
        self._transport = transport
        self._client: httpx.AsyncClient | None = None
        self._fields_cache: dict[str, tuple[float, list[dict]]] = {}
        self._external_cache: tuple[float, list[dict]] | None = None
        self._materials_cache: tuple[float, list[dict]] | None = None

    @property
    def base_url(self) -> str:
        return self._get_url()

    def _http(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=httpx.Timeout(15.0, connect=5.0), transport=self._transport)
        return self._client

    async def close(self) -> None:
        if self._client:
            await self._client.aclose()
            self._client = None

    def invalidate_caches(self) -> None:
        self._fields_cache.clear()
        self._external_cache = None
        self._materials_cache = None

    async def request(self, method: str, path: str, *, base_url: str | None = None, **kwargs) -> Any:
        base = base_url or self.base_url
        if not base:
            raise SpoolmanError("Keine Spoolman-URL konfiguriert (Einstellungen).")
        url = f"{base}/api/v1{path}"
        try:
            response = await self._http().request(method, url, **kwargs)
        except httpx.HTTPError as exc:
            raise SpoolmanError(f"Spoolman nicht erreichbar: {exc.__class__.__name__}") from exc
        if response.status_code >= 400:
            try:
                detail = response.json().get("message") or response.text
            except ValueError:
                detail = response.text
            raise SpoolmanError(f"Spoolman meldet {response.status_code}: {detail}", response.status_code)
        if response.status_code == 204 or not response.content:
            return None
        return response.json()

    # --- Info / Felder -------------------------------------------------------
    async def info(self, base_url: str | None = None) -> dict:
        return await self.request("GET", "/info", base_url=base_url)

    async def fields(self, entity: str = "spool", *, fresh: bool = False) -> list[dict]:
        cached = self._fields_cache.get(entity)
        if cached and not fresh and time.monotonic() - cached[0] < 300:
            return cached[1]
        data = await self.request("GET", f"/field/{entity}")
        self._fields_cache[entity] = (time.monotonic(), data)
        return data

    async def ensure_verpackt_field(self) -> bool:
        """Legt das Spool-Extra-Feld ``verpackt`` (boolean) an, falls es fehlt. True = neu angelegt."""
        return await self.ensure_bool_field(logic.VERPACKT_KEY, "Verpackt")

    async def ensure_bool_field(self, key: str, name: str) -> bool:
        """Legt ein boolesches Spool-Extra-Feld an, falls es fehlt. True = neu angelegt."""
        fields = await self.fields("spool", fresh=True)
        if any(f.get("key") == key for f in fields):
            return False
        await self.request("POST", f"/field/spool/{key}", json={"name": name, "field_type": "boolean", "order": 0})
        self._fields_cache.pop("spool", None)
        log.info("Extra-Feld '%s' in Spoolman angelegt", key)
        return True

    # --- Spulen ----------------------------------------------------------------
    async def list_spools(self, allow_archived: bool = True) -> list[dict]:
        params = {"allow_archived": "true"} if allow_archived else {}
        return await self.request("GET", "/spool", params=params)

    async def get_spool(self, spool_id: int) -> dict:
        return await self.request("GET", f"/spool/{int(spool_id)}")

    def _mark(self, spool_id: int) -> None:
        if self.tracker:
            self.tracker.mark_tool(spool_id)

    async def patch_spool(self, spool_id: int, data: dict) -> dict:
        self._mark(spool_id)
        return await self.request("PATCH", f"/spool/{int(spool_id)}", json=data)

    async def known_extra_keys(self) -> set[str]:
        return {f["key"] for f in await self.fields("spool")}

    async def update_spool(self, spool_id: int, *, extra: dict[str, Any] | None = None,
                           raw_extra: dict[str, str] | None = None, fallback_extra: dict[str, str] | None = None,
                           fields: dict | None = None, current: dict | None = None) -> dict:
        """Aktualisiert eine Spule; ``extra`` wird immer mit dem aktuellen Stand zusammengeführt.

        ``current`` darf übergeben werden, wenn die Spule gerade frisch gelesen wurde.
        ``fallback_extra`` stellt Keys wieder her, die ein anderer Client gelöscht hat.
        """
        data = dict(fields or {})
        if extra or raw_extra or fallback_extra:
            spool = current if current is not None else await self.get_spool(spool_id)
            merged = logic.merge_extra(spool.get("extra") or {}, extra, raw_updates=raw_extra,
                                       fallback=fallback_extra)
            known = await self.known_extra_keys()
            if logic.VERPACKT_KEY in merged and logic.VERPACKT_KEY not in known:
                await self.ensure_verpackt_field()
                known = await self.known_extra_keys()
            dropped = set(merged) - known
            if dropped:
                log.warning("Spule %s: unbekannte Extra-Felder %s werden nicht mitgeschrieben", spool_id, sorted(dropped))
            data["extra"] = {k: v for k, v in merged.items() if k in known}
        return await self.patch_spool(spool_id, data)

    async def archive_spool(self, spool_id: int) -> dict:
        """Archiviert eine Spule und leert ihre nfc_id (Tag wird wiederverwendet)."""
        spool = await self.get_spool(spool_id)
        extra = {logic.NFC_KEY: ""} if logic.NFC_KEY in (spool.get("extra") or {}) else None
        return await self.update_spool(spool_id, extra=extra, fields={"archived": True}, current=spool)

    async def create_spool(self, data: dict) -> dict:
        if self.tracker:
            self.tracker.begin_create()
        try:
            return await self.request("POST", "/spool", json=data)
        finally:
            if self.tracker:
                self.tracker.end_create()

    # --- Filamente / Hersteller ----------------------------------------------
    async def list_filaments(self) -> list[dict]:
        return await self.request("GET", "/filament")

    async def list_vendors(self) -> list[dict]:
        return await self.request("GET", "/vendor")

    async def create_vendor(self, data: dict) -> dict:
        return await self.request("POST", "/vendor", json=data)

    async def create_filament(self, data: dict) -> dict:
        return await self.request("POST", "/filament", json=data)

    async def update_filament(self, filament_id: int, data: dict) -> dict:
        return await self.request("PATCH", f"/filament/{int(filament_id)}", json=data)

    async def external_filaments(self) -> list[dict]:
        if self._external_cache and time.monotonic() - self._external_cache[0] < 3600:
            return self._external_cache[1]
        data = await self.request("GET", "/external/filament")
        self._external_cache = (time.monotonic(), data)
        return data

    async def external_materials(self) -> list[dict]:
        if self._materials_cache and time.monotonic() - self._materials_cache[0] < 3600:
            return self._materials_cache[1]
        data = await self.request("GET", "/external/material")
        self._materials_cache = (time.monotonic(), data)
        return data
