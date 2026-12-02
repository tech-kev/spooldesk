"""API für den Inventurmodus (/api/inventory/*)."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from ..services.inventory import InventoryError, item_view
from ..spoolman import SpoolmanError

router = APIRouter(prefix="/api/inventory")


def svc(request: Request):
    return request.app.state.ctx.inventory


async def _run(coro):
    try:
        return await coro
    except InventoryError as exc:
        raise HTTPException(409, str(exc)) from exc
    except SpoolmanError as exc:
        raise HTTPException(502, str(exc)) from exc


@router.get("")
async def get_state(request: Request):
    s = svc(request)
    state = await s.state()
    if s.active:
        state["items"] = [item_view(i) for i in await s.items()]
        state["events"] = await s.events()
    state["last_report"] = await s.last_report()
    return state


@router.post("/start")
async def start(request: Request):
    await _run(svc(request).start())
    return await get_state(request)


@router.get("/lookup")
async def lookup(request: Request, number: int):
    return {"items": await _run(svc(request).lookup(number))}


@router.post("/items/{spool_id}/confirm")
async def confirm(request: Request, spool_id: int):
    return {"item": await _run(svc(request).confirm(spool_id))}


class ArchiveNowBody(BaseModel):
    confirm: bool = False
    keep_reel: bool = False


@router.post("/items/{spool_id}/archive-now")
async def archive_now(request: Request, spool_id: int, body: ArchiveNowBody):
    if not body.confirm:
        raise HTTPException(400, "Archivieren muss bestätigt werden.")
    return {"item": await _run(svc(request).archive_now(spool_id, keep_reel=body.keep_reel))}


@router.post("/items/{spool_id}/undo")
async def undo(request: Request, spool_id: int):
    return {"item": await _run(svc(request).undo(spool_id))}


class PhaseBody(BaseModel):
    phase: Literal["capture", "evaluate"]


@router.post("/phase")
async def phase(request: Request, body: PhaseBody):
    await _run(svc(request).set_phase(body.phase))
    return await svc(request).state()


@router.get("/evaluation")
async def evaluation(request: Request):
    return await _run(svc(request).evaluation())


class ParamsBody(BaseModel):
    bag_weight: float | None = Field(default=None, ge=0, le=1000)
    threshold: float | None = Field(default=None, ge=0, le=1000)


@router.post("/params")
async def params(request: Request, body: ParamsBody):
    return await _run(svc(request).set_params(body.bag_weight, body.threshold))


class ChoiceBody(BaseModel):
    choice: Literal["minus_bag", "raw", "before"] | None = None  # None = Default
    spool_ids: list[int] | None = None  # None = alle gewogenen


@router.post("/choice")
async def choice(request: Request, body: ChoiceBody):
    await _run(svc(request).set_choice(body.choice, body.spool_ids))
    return {"ok": True}


class ArchiveBody(BaseModel):
    archive: bool


@router.post("/items/{spool_id}/archive")
async def archive(request: Request, spool_id: int, body: ArchiveBody):
    await _run(svc(request).set_archive(spool_id, body.archive))
    return {"ok": True}


class ConfirmBody(BaseModel):
    confirm: bool = False


@router.post("/apply")
async def apply(request: Request, body: ConfirmBody):
    if not body.confirm:
        raise HTTPException(400, "Übernehmen muss bestätigt werden.")
    return await _run(svc(request).apply())


@router.post("/apply/retry")
async def apply_retry(request: Request):
    return await _run(svc(request).apply(retry=True))


@router.post("/close")
async def close(request: Request):
    await _run(svc(request).close())
    return {"ok": True}


class AbortBody(BaseModel):
    confirm: bool = False
    reset: bool = True


@router.post("/abort")
async def abort(request: Request, body: AbortBody):
    if not body.confirm:
        raise HTTPException(400, "Abbrechen muss bestätigt werden.")
    return await _run(svc(request).abort(reset=body.reset))
