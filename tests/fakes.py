"""Test-Doubles: Fake-Spoolman (In-Memory, Verhalten wie 0.22.1) und Fake-FilaMan-WebSocket-Server."""

from __future__ import annotations

import asyncio
import copy
import json
from typing import Any

import httpx
from websockets.asyncio.server import serve


class FakeSpoolman:
    """In-Memory-Spoolman mit httpx-MockTransport.

    ``extra_mode``: "merge" (wie Code von 0.22.1) oder "replace" (wie die API-Doku behauptet).
    """

    def __init__(self, extra_mode: str = "merge") -> None:
        self.extra_mode = extra_mode
        self.fields = [{"key": "nfc_id", "name": "NFC ID", "field_type": "text", "entity_type": "spool", "order": 1}]
        self.filament_fields: list[dict] = []
        self.vendors: dict[int, dict] = {1: {"id": 1, "name": "Bambu Lab", "empty_spool_weight": 250.0,
                                             "external_id": "Bambu Lab", "extra": {}}}
        self.filaments: dict[int, dict] = {}
        self.spools: dict[int, dict] = {}
        self.external = []
        self.materials = [{"material": "PLA", "density": 1.24}, {"material": "PETG", "density": 1.27}]
        self.requests: list[tuple[str, str, Any]] = []
        self.listeners: list = []  # Callbacks für Events (simuliert den WebSocket)
        self.filament_listeners: list = []  # Callbacks für Filament-Events (WebSocket /api/v1/filament)
        self._next = {"spool": 1, "filament": 1, "vendor": 2}

    # --- Hilfen ------------------------------------------------------------
    def add_filament(self, name="Jade White", material="PLA", color_hex="FFFFFF", vendor_id=1, **kw) -> dict:
        fid = self._next["filament"]
        self._next["filament"] += 1
        f = {"id": fid, "name": name, "material": material, "color_hex": color_hex, "density": 1.24,
             "diameter": 1.75, "weight": 1000.0, "spool_weight": 250.0, "vendor": self.vendors[vendor_id],
             "extra": {}, **kw}
        self.filaments[fid] = f
        return f

    def add_spool(self, filament_id=None, location=None, extra=None, archived=False, remaining=1000.0) -> dict:
        if filament_id is None:
            filament_id = (next(iter(self.filaments.values())) if self.filaments else self.add_filament())["id"]
        sid = self._next["spool"]
        self._next["spool"] += 1
        s = {"id": sid, "registered": "2026-01-01T00:00:00Z", "filament": self.filaments[filament_id],
             "remaining_weight": remaining, "initial_weight": 1000.0, "used_weight": 1000.0 - remaining,
             "spool_weight": 250.0, "archived": archived, "extra": dict(extra or {})}
        if location is not None:
            s["location"] = location
        self.spools[sid] = s
        return s

    def measure(self, sid: int, gross: float) -> dict:
        """Wie Spoolman 0.22.1 measure (vereinfacht): Rest = Brutto − Leergewicht, nicht unter 0."""
        spool = self.spools[sid]
        net = max(0.0, gross - (spool.get("spool_weight") or 0.0))
        return self.patch(sid, {"remaining_weight": net, "used_weight": spool["initial_weight"] - net,
                                "last_used": "2026-12-02T14:52:14Z", "first_used": "2026-12-02T14:52:14Z"})

    def _emit(self, etype: str, spool: dict) -> None:
        event = {"type": etype, "resource": "spool", "date": "2026-01-01T00:00:00Z", "payload": copy.deepcopy(spool)}
        for cb in list(self.listeners):
            cb(event)

    def patch_filament(self, fid: int, data: dict) -> dict:
        """Wie Spoolman 0.22.1 (database/filament.py:update): ``extra`` ersetzt ALLE Extra-Felder."""
        filament = self.filaments[fid]
        if "extra" in data:
            keys = {f["key"] for f in self.filament_fields}
            unknown = set(data["extra"]) - keys
            if unknown:
                raise ValueError(f"Unknown extra field {sorted(unknown)[0]}.")
        filament.update(copy.deepcopy(data))
        for spool in self.spools.values():
            if spool["filament"]["id"] == fid:
                spool["filament"] = filament
        event = {"type": "updated", "resource": "filament", "date": "2026-01-01T00:00:00Z",
                 "payload": copy.deepcopy(filament)}
        for cb in list(self.filament_listeners):
            cb(event)
        return filament

    def patch(self, sid: int, data: dict) -> dict:
        spool = self.spools[sid]
        for k, v in data.items():
            if k == "extra":
                keys = {f["key"] for f in self.fields}
                unknown = set(v) - keys
                if unknown:
                    raise ValueError(f"Unknown extra field {sorted(unknown)[0]}.")
                if self.extra_mode == "replace":
                    spool["extra"] = dict(v)
                else:
                    spool["extra"] = {**spool["extra"], **v}
            elif k == "location" and v is None:
                spool.pop("location", None)
            else:
                spool[k] = v
        self._emit("updated", spool)
        return spool

    # --- HTTP ------------------------------------------------------------------
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle)

    def handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix("/api/v1")
        method = request.method
        body = json.loads(request.content) if request.content else None
        self.requests.append((method, path, body))

        def ok(data, status=200):
            return httpx.Response(status, json=data)

        try:
            if path == "/info":
                return ok({"version": "0.22.1"})
            if path == "/field/spool" and method == "GET":
                return ok(self.fields)
            if path.startswith("/field/spool/") and method == "POST":
                key = path.rsplit("/", 1)[1]
                self.fields.append({"key": key, "entity_type": "spool", **body})
                return ok(self.fields)
            if path == "/field/filament" and method == "GET":
                return ok(self.filament_fields)
            if path.startswith("/field/filament/") and method == "POST":
                key = path.rsplit("/", 1)[1]
                self.filament_fields = [f for f in self.filament_fields if f["key"] != key]
                self.filament_fields.append({"key": key, "entity_type": "filament", **body})
                return ok(self.filament_fields)
            if path == "/spool" and method == "GET":
                archived = request.url.params.get("allow_archived") == "true"
                return ok([copy.deepcopy(s) for s in self.spools.values() if archived or not s["archived"]])
            if path == "/spool" and method == "POST":
                sid = self._next["spool"]
                if body["filament_id"] not in self.filaments:
                    return httpx.Response(404, json={"message": "filament not found"})
                extra = body.get("extra") or {}
                unknown = set(extra) - {f["key"] for f in self.fields}
                if unknown:
                    raise ValueError(f"Unknown extra field {sorted(unknown)[0]}.")
                spool = self.add_spool(body["filament_id"], extra=extra, location=body.get("location"),
                                       archived=bool(body.get("archived", False)))
                if "initial_weight" in body:
                    spool.update(initial_weight=body["initial_weight"], used_weight=0.0,
                                 remaining_weight=body["initial_weight"])
                if "price" in body:
                    spool["price"] = body["price"]
                assert spool["id"] == sid
                self._emit("added", spool)
                return ok(copy.deepcopy(spool))
            if path.startswith("/spool/") and path.endswith("/measure"):
                sid = int(path.split("/")[2])
                return ok(copy.deepcopy(self.measure(sid, body["weight"])))
            if path.startswith("/spool/"):
                sid = int(path.split("/")[2])
                if sid not in self.spools:
                    return httpx.Response(404, json={"message": "not found"})
                if method == "GET":
                    return ok(copy.deepcopy(self.spools[sid]))
                if method == "PATCH":
                    return ok(copy.deepcopy(self.patch(sid, body)))
            if path == "/filament" and method == "GET":
                return ok([copy.deepcopy(f) for f in self.filaments.values()])
            if path.startswith("/filament/") and method == "GET":
                fid = int(path.split("/")[2])
                if fid not in self.filaments:
                    return httpx.Response(404, json={"message": "not found"})
                return ok(copy.deepcopy(self.filaments[fid]))
            if path.startswith("/filament/") and method == "PATCH":
                fid = int(path.split("/")[2])
                return ok(copy.deepcopy(self.patch_filament(fid, body)))
            if path == "/filament" and method == "POST":
                if not (body.get("density", 0) > 0 and body.get("diameter", 0) > 0):
                    return httpx.Response(422, json={"message": "density/diameter required"})
                vendor_id = body.pop("vendor_id", None)
                vendor = self.vendors[vendor_id] if vendor_id is not None else None
                fid = self._next["filament"]
                self._next["filament"] += 1
                f = {"id": fid, "vendor": vendor, "extra": {}, **body}
                self.filaments[fid] = f
                return ok(copy.deepcopy(f))
            if path == "/vendor" and method == "GET":
                return ok(list(self.vendors.values()))
            if path == "/vendor" and method == "POST":
                vid = self._next["vendor"]
                self._next["vendor"] += 1
                v = {"id": vid, "extra": {}, **body}
                self.vendors[vid] = v
                return ok(v)
            if path == "/external/filament":
                return ok(self.external)
            if path == "/external/material":
                return ok(self.materials)
        except ValueError as exc:
            return httpx.Response(400, json={"message": str(exc)})
        return httpx.Response(404, json={"message": f"no route {method} {path}"})


class FakeFilaMan:
    """WebSocket-Server, der das Verhalten von FilaMan 2.0.10 nachbildet.

    - beim Connect: Pseudo ``writeNfcTag success:1`` an alle (sendWriteResult(client, 3))
    - heartbeat → Status-Antwort
    - writeNfcTag → "Schreibe Tag..." → (Tag gefunden) → "Tag erfolgreich geschrieben"
      → PATCH nfc_id (nur dieses Extra-Feld) → nach "Tag entfernt" ``writeNfcTag success:1``
    """

    def __init__(self, spoolman: FakeSpoolman | None = None, *, uid: str = "4:a1:b2:c3:d4:e5:f6",
                 tag_present: bool = True, busy: bool = False, write_delay: float = 0.05,
                 removal_delay: float = 0.05, respond_heartbeat: bool = True, patch_nfc: bool = True) -> None:
        self.spoolman = spoolman
        self.uid = uid
        self.tag_present = tag_present
        self.busy = busy
        self.write_delay = write_delay
        self.removal_delay = removal_delay
        self.respond_heartbeat = respond_heartbeat
        self.patch_nfc = patch_nfc            # False: "geschrieben" melden, aber nfc_id nie an Spoolman schicken
        self.respond_scale = True
        self.tares = 0
        self.clients: set = set()
        self.received: list[dict] = []
        self.server = None
        self.port = 0
        self.connections = 0

    async def start(self, port: int = 0) -> None:
        self.server = await serve(self._handler, "127.0.0.1", port)
        self.port = self.server.sockets[0].getsockname()[1]

    async def stop(self) -> None:
        if self.server:
            self.server.close()
            for ws in list(self.clients):
                await ws.close()
            await self.server.wait_closed()
            self.server = None

    @property
    def address(self) -> str:
        return f"127.0.0.1:{self.port}"

    async def broadcast(self, data: dict | str) -> None:
        text = data if isinstance(data, str) else json.dumps(data)
        for ws in list(self.clients):
            try:
                await ws.send(text)
            except Exception:  # noqa: BLE001
                pass

    async def read_tag(self, sm_id: str | None, extra: dict | None = None) -> None:
        payload = {"sm_id": sm_id} if sm_id is not None else {}
        payload.update(extra or {"color_hex": "FFFFFF", "type": "PLA", "brand": "Bambu Lab"})
        await self.broadcast({"type": "nfcData", "payload": payload})

    async def remove_tag(self) -> None:
        await self.broadcast({"type": "nfcTag", "payload": {"found": 0}})
        await self.broadcast({"type": "nfcData", "payload": {}})

    async def _handler(self, ws) -> None:
        self.clients.add(ws)
        self.connections += 1
        # Verbindungs-Artefakt der Firmware
        await self.broadcast({"type": "writeNfcTag", "success": 1})
        try:
            async for raw in ws:
                msg = json.loads(raw)
                self.received.append(msg)
                if msg.get("type") == "heartbeat" and self.respond_heartbeat:
                    await ws.send(json.dumps({"type": "heartbeat", "freeHeap": 120, "bambu_connected": 0,
                                              "spoolman_connected": 1}))
                elif msg.get("type") == "scale" and self.respond_scale:
                    # website.cpp: Antwort per ws.textAll an alle Clients
                    ok = msg.get("payload") == "tare"
                    if ok:
                        self.tares += 1
                    await self.broadcast({"type": "scale", "payload": "success" if ok else "error"})
                elif msg.get("type") == "writeNfcTag":
                    if self.busy:
                        continue  # Firmware: nur "NFC busy!" auf dem Display
                    asyncio.create_task(self._write(msg["payload"]))
        except Exception:  # noqa: BLE001
            pass
        finally:
            self.clients.discard(ws)

    async def _write(self, payload: dict) -> None:
        await self.broadcast({"type": "nfcData", "payload": {"info": "Schreibe Tag..."}})
        await asyncio.sleep(self.write_delay)
        if not self.tag_present:
            await self.broadcast({"type": "writeNfcTag", "success": 0})
            await self.broadcast({"type": "nfcData", "payload": {}})
            return
        await self.broadcast({"type": "nfcData", "payload": {"info": "Tag erfolgreich geschrieben"}})
        sid = int(payload["sm_id"])
        if self.spoolman is not None and self.patch_nfc:
            # FilaMan: PATCH {"extra":{"nfc_id":"\"<uid>\""}}
            self.spoolman.patch(sid, {"extra": {"nfc_id": json.dumps(self.uid)}})
        await asyncio.sleep(self.removal_delay)
        await self.broadcast({"type": "writeNfcTag", "success": 1})
