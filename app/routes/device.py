"""Schnittstelle der SpoolDesk-Waage. Ohne Login, dafür mit dem Token aus dem Koppeln."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request, WebSocket
from fastapi.responses import FileResponse

from .. import scale_firmware

router = APIRouter(prefix="/device")


@router.websocket("/ws")
async def scale_socket(ws: WebSocket):
    device = ws.app.state.ctx.scale.device
    if not device.authorized(ws.headers.get("authorization")):
        await ws.close(code=1008)  # vor accept: Die Waage sieht 403
        return
    await ws.accept()
    await device.handle(ws)


@router.get("/firmware/{name}")
async def firmware_file(request: Request, name: str):
    device = request.app.state.ctx.scale.device
    if not device.authorized(request.headers.get("authorization")):
        raise HTTPException(401, "Nicht gekoppelt")
    fw = scale_firmware.bundled()
    if fw is None or fw.file != name:
        raise HTTPException(404, "Diese Firmware gibt es hier nicht")
    return FileResponse(fw.path, media_type="application/octet-stream")
