"""JSON-API für das Frontend (alle Routen geschützt, siehe Middleware)."""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from pydantic import BaseModel, Field

from .. import auth, importer, logic, scale_firmware
from ..services.reels import ReelError
from ..services.scale import ScaleError
from ..services.scale_plug import PlugError
from ..settings import SECRET_KEYS, normalize_host, normalize_url, valid_plug_entity
from ..spoolman import SpoolmanError

log = logging.getLogger(__name__)
router = APIRouter(prefix="/api")


def ctx_of(request: Request):
    return request.app.state.ctx


def spoolman_error(exc: SpoolmanError) -> HTTPException:
    if exc.status == 404:
        return HTTPException(status_code=404, detail="Spule nicht in Spoolman gefunden")
    return HTTPException(status_code=502, detail=str(exc))


async def _run(coro):
    try:
        return await coro
    except SpoolmanError as exc:
        raise spoolman_error(exc) from exc


def reel_error(exc: ReelError) -> JSONResponse:
    return JSONResponse(status_code=exc.status, content={"detail": exc.detail, **exc.payload})


def _summaries(ctx, spools: list[dict]) -> tuple[list[dict], dict[int, dict]]:
    reels = logic.free_empty_reels(spools)
    free_ids = {r["id"] for r in reels.values()}
    pid = ctx.reels.placeholder_id
    return [logic.summarize(s, free_reel_ids=free_ids, placeholder_id=pid) for s in spools], reels


# ---------------------------------------------------------------------------
# Status & Live-Events
# ---------------------------------------------------------------------------

@router.get("/status")
async def status(request: Request):
    ctx = ctx_of(request)
    return {"scale": ctx.scale.status(), "spoolman": ctx.watcher.status(), "telegram": ctx.telegram.status(),
            "plug": ctx.plug.status(), "reorder": ctx.reorder.counts}


@router.get("/events")
async def events(request: Request):
    ctx = ctx_of(request)
    queue = ctx.bus.subscribe()
    ctx.plug.wake()

    async def stream():
        try:
            yield "retry: 3000\n\n"
            yield f"event: scale_status\ndata: {json.dumps(ctx.scale.status(), default=str)}\n\n"
            yield f"event: spoolman_status\ndata: {json.dumps(ctx.watcher.status(), default=str)}\n\n"
            yield f"event: telegram_status\ndata: {json.dumps(ctx.telegram.status(), default=str)}\n\n"
            yield f"event: plug_status\ndata: {json.dumps(ctx.plug.status())}\n\n"
            yield f"event: reorder\ndata: {json.dumps(ctx.reorder.counts)}\n\n"
            while True:
                if await request.is_disconnected():
                    break
                try:
                    message = await asyncio.wait_for(queue.get(), timeout=15)
                    yield message
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
        finally:
            ctx.bus.unsubscribe(queue)

    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


# ---------------------------------------------------------------------------
# Spulen
# ---------------------------------------------------------------------------

def _matches_query(summary: dict, query: str) -> bool:
    query = query.strip().lower()
    if not query:
        return True
    if query.isdigit():
        return str(summary["number"] or "") == query or str(summary["id"]) == query
    haystack = " ".join(str(summary.get(k) or "") for k in ("vendor", "material", "name", "location", "color_hex"))
    return all(part in haystack.lower() for part in query.split())


STATE_EMPTY_REEL = "leerspule"  # Pseudo-Zustand für den Filter "Leerspulen" (freie Leerspulen)


def _filter_key(summary: dict) -> str | None:
    if summary["is_empty_reel_free"]:
        return STATE_EMPTY_REEL
    if summary["placeholder"]:
        return None  # aufgelöste/übernommene Platzhalter-Spule: kein echter Bestand, zählt nirgends
    return summary["state"]


@router.get("/spools")
async def list_spools(request: Request, state: str = "", q: str = ""):
    ctx = ctx_of(request)
    spools = await _run(ctx.spoolman.list_spools(allow_archived=True))
    summaries, reels = _summaries(ctx, spools)
    counts = {key: 0 for key in (*logic.STATE_LABELS, STATE_EMPTY_REEL)}
    for s in summaries:
        key = _filter_key(s)
        if key:
            counts[key] += 1
    states = {s for s in state.split(",") if s} or {logic.STATE_UNLABELED, logic.STATE_PACKED, logic.STATE_IN_USE}
    result = [s for s in summaries if _filter_key(s) in states and _matches_query(s, q)]
    if STATE_EMPTY_REEL in states:
        details = {d["spool_id"]: d for d in await ctx.reels.describe(spools)}
        for s in result:
            if s["id"] in details:
                s["reel"] = details[s["id"]]
    result.sort(key=lambda s: (s["number"] is None, s["number"] or 0, -(s["id"] or 0)))
    return {"spools": result, "counts": counts, "next_number": logic.next_free_number(spools),
            "free_empty_reels": logic.empty_reel_list(spools, reels),
            "state_labels": {**logic.STATE_LABELS, STATE_EMPTY_REEL: "Leerspulen"}}


@router.get("/spools/{spool_id}")
async def get_spool(request: Request, spool_id: int):
    ctx = ctx_of(request)
    spool = await _run(ctx.spoolman.get_spool(spool_id))
    if spool.get("archived") and logic.has_empty_reel_flag(spool):
        spools = await _run(ctx.spoolman.list_spools(allow_archived=True))
        summaries, _ = _summaries(ctx, spools)
        summary = next((s for s in summaries if s["id"] == spool_id), None) or logic.summarize(spool)
    else:
        summary = logic.summarize(spool, placeholder_id=ctx.reels.placeholder_id)
    history = await ctx.db.query_history(spool_id=spool_id, limit=200)
    return {"spool": summary, "history": history}


@router.get("/next-number")
async def next_number(request: Request, spool_id: int | None = None):
    """Nächste normale Nummer, freie Leerspulen und – mit ``spool_id`` – der Vorschlag für diese Spule."""
    ctx = ctx_of(request)
    spools = await _run(ctx.spoolman.list_spools(allow_archived=True))
    result = {"next_number": logic.next_free_number(spools), "free_empty_reels": logic.empty_reel_list(spools),
              "suggestion": None}
    if spool_id is not None:
        target = next((s for s in spools if s["id"] == spool_id), None)
        if target is None:
            raise HTTPException(404, "Spule nicht gefunden")
        result["suggestion"] = logic.suggest_number(spools, target)
    return result


class ConfirmBody(BaseModel):
    confirm: bool = False


class ArchiveBody(BaseModel):
    confirm: bool = False
    keep_reel: bool = False


@router.post("/spools/{spool_id}/unpack")
async def unpack(request: Request, spool_id: int):
    ctx = ctx_of(request)
    spool = await _run(ctx.spoolman.update_spool(spool_id, extra={logic.VERPACKT_KEY: False}))
    return {"spool": logic.summarize(spool)}


@router.post("/spools/{spool_id}/archive")
async def archive(request: Request, spool_id: int, body: ArchiveBody):
    """``keep_reel``: Leerspule behalten (Nummer nur noch für ein passendes Refill) statt Nummer freigeben."""
    if not body.confirm:
        raise HTTPException(400, "Archivieren muss bestätigt werden.")
    ctx = ctx_of(request)
    spool = await _run(ctx.spoolman.archive_spool(spool_id, keep_reel=body.keep_reel))
    spools = await _run(ctx.spoolman.list_spools(allow_archived=True))
    summaries, _ = _summaries(ctx, spools)
    summary = next((s for s in summaries if s["id"] == spool_id), None) or logic.summarize(spool)
    return {"spool": summary}


class NumberBody(BaseModel):
    number: int = Field(ge=1, le=99999)
    packed: bool | None = None
    archive_conflict: bool = False
    dissolve_empty_reel: bool = False  # bewusste Ausnahme: Leerspule auflösen & Nummer übernehmen
    refill: bool | None = None         # Altbestand: vorher gefragtes "Refill oder mit Spule?" mitschreiben


@router.post("/spools/{spool_id}/number")
async def set_number(request: Request, spool_id: int, body: NumberBody):
    ctx = ctx_of(request)
    try:
        result = await _run(ctx.reels.assign_number(
            spool_id, body.number, packed=body.packed, archive_conflict=body.archive_conflict,
            dissolve_empty_reel=body.dissolve_empty_reel, refill=body.refill))
    except ReelError as exc:
        return reel_error(exc)
    return {**result, "spool": logic.summarize(result["spool"])}


class RefillBody(BaseModel):
    refill: bool


@router.post("/spools/{spool_id}/refill")
async def set_refill(request: Request, spool_id: int, body: RefillBody):
    ctx = ctx_of(request)
    spool = await _run(ctx.reels.set_refill(spool_id, body.refill))
    return {"spool": logic.summarize(spool)}


# ---------------------------------------------------------------------------
# Leerspulen
# ---------------------------------------------------------------------------

class EmptyReelBody(BaseModel):
    number: int = Field(ge=1, le=99999)
    reel_type: str = logic.REEL_STANDARD
    confirm: bool = False


@router.post("/empty-reels")
async def create_empty_reel(request: Request, body: EmptyReelBody):
    if not body.confirm:
        raise HTTPException(400, "Anlegen muss bestätigt werden.")
    ctx = ctx_of(request)
    try:
        spool = await _run(ctx.reels.create_empty_reel(body.number, body.reel_type))
    except ReelError as exc:
        return reel_error(exc)
    return {"spool": logic.summarize(spool, free_reel_ids={spool["id"]}, placeholder_id=ctx.reels.placeholder_id)}


@router.post("/empty-reels/{spool_id}/dissolve")
async def dissolve_empty_reel(request: Request, spool_id: int, body: ConfirmBody):
    if not body.confirm:
        raise HTTPException(400, "Auflösen muss bestätigt werden.")
    ctx = ctx_of(request)
    try:
        return await _run(ctx.reels.dissolve(spool_id))
    except ReelError as exc:
        return reel_error(exc)


class WriteBody(BaseModel):
    packed: bool | None = None


@router.post("/spools/{spool_id}/write-tag")
async def write_tag(request: Request, spool_id: int, body: WriteBody | None = None):
    ctx = ctx_of(request)
    updates = {logic.VERPACKT_KEY: body.packed} if body and body.packed is not None else None
    try:
        return await ctx.scale.write_tag(spool_id, updates)
    except ScaleError as exc:
        raise HTTPException(409, str(exc)) from exc
    except SpoolmanError as exc:
        raise spoolman_error(exc) from exc


# ---------------------------------------------------------------------------
# Verlauf
# ---------------------------------------------------------------------------

def _parse_ts(value: str | None, end: bool = False) -> float | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value)
    except ValueError:
        raise HTTPException(400, f"Ungültiges Datum: {value}") from None
    if len(value) == 10 and end:
        dt = dt.replace(hour=23, minute=59, second=59)
    return dt.timestamp()


@router.get("/history")
async def history(request: Request, spool_id: int | None = None, number: str | None = None,
                  source: str | None = None, kind: str | None = None, since: str | None = None,
                  until: str | None = None, limit: int = 100, offset: int = 0):
    ctx = ctx_of(request)
    rows = await ctx.db.query_history(spool_id=spool_id, number=number, source=source or None, kind=kind or None,
                                      since=_parse_ts(since), until=_parse_ts(until, end=True),
                                      limit=limit, offset=offset)
    return {"entries": rows}


@router.post("/history/clear")
async def clear_history(request: Request, body: ConfirmBody):
    if not body.confirm:
        raise HTTPException(400, "Löschen muss bestätigt werden.")
    await ctx_of(request).db.clear_history()
    log.info("Verlauf gelöscht")
    return {"ok": True}


# ---------------------------------------------------------------------------
# Verbindungen
# ---------------------------------------------------------------------------

@router.post("/scale/connect")
async def scale_connect(request: Request):
    ctx = ctx_of(request)
    if not ctx.scale.device.paired and not ctx.settings.scale_ip:
        raise HTTPException(400, "Keine Waagen-IP gesetzt (Einstellungen).")
    ctx.scale.reconnect_now()
    for _ in range(30):
        await asyncio.sleep(0.25)
        if ctx.scale.online:
            break
    return ctx.scale.status()


async def _scale(coro):
    try:
        return await coro
    except ScaleError as exc:
        raise HTTPException(409, str(exc)) from exc
    except SpoolmanError as exc:
        raise spoolman_error(exc) from exc


def _device(request: Request):
    try:
        return ctx_of(request).scale.require_device()
    except ScaleError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.post("/scale/tare")
async def scale_tare(request: Request):
    return await _scale(ctx_of(request).scale.tare())


class PlugBody(BaseModel):
    on: bool


@router.post("/scale/plug")
async def scale_plug(request: Request, body: PlugBody):
    """Steckdose der Waage über Home Assistant schalten."""
    try:
        return await ctx_of(request).plug.switch(body.on)
    except PlugError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.post("/scale/plug/test")
async def scale_plug_test(request: Request):
    """Gespeicherte Adresse, Token und Entität prüfen, ohne zu schalten."""
    plug = ctx_of(request).plug
    if not plug.configured:
        raise HTTPException(400, "Bitte zuerst Adresse, Entität und Token speichern.")
    status = await plug.refresh()
    return {"ok": not status["error"], **status}


class MeasureBody(BaseModel):
    spool_id: int


@router.post("/scale/measure")
async def scale_measure(request: Request, body: MeasureBody):
    """Aktuelles Gewicht für eine Spule übernehmen, auch ohne Tag."""
    return await _scale(_device(request).measure_spool(body.spool_id))


@router.post("/scale/assign/cancel")
async def scale_assign_cancel(request: Request):
    _device(request).cancel_assign()
    return {"ok": True}


class ForceBody(BaseModel):
    uid: str


@router.post("/scale/assign/force")
async def scale_assign_force(request: Request, body: ForceBody):
    """Aufliegenden Tag nehmen, obwohl er noch zu einer anderen Spule gehört."""
    try:
        _device(request).force_assign(body.uid)
    except ScaleError as exc:
        raise HTTPException(409, str(exc)) from exc
    return {"ok": True}


class CalibrateBody(BaseModel):
    step: Literal["zero", "weight"]
    grams: float | None = Field(default=None, ge=20, le=10000)


@router.post("/scale/calibrate")
async def scale_calibrate(request: Request, body: CalibrateBody):
    if body.step == "weight" and body.grams is None:
        raise HTTPException(400, "Bitte das Gewicht angeben (20 bis 10000 g).")
    return await _scale(_device(request).calibrate(body.step, body.grams))


class AutoZeroBody(BaseModel):
    on: bool


@router.post("/scale/auto-zero")
async def scale_auto_zero(request: Request, body: AutoZeroBody):
    return await _scale(_device(request).set_auto_zero(body.on))


@router.post("/scale/reboot")
async def scale_reboot(request: Request):
    return await _scale(_device(request).reboot())


@router.post("/scale/update")
async def scale_update(request: Request):
    return await _scale(_device(request).start_update())


class PairBody(BaseModel):
    ip: str
    code: str = ""
    url: str = ""


def _pair_ip(body: PairBody) -> str:
    ip = normalize_host(body.ip)
    if not ip:
        raise HTTPException(400, "Bitte die IP-Adresse eintragen, die auf dem Display steht.")
    return ip


@router.post("/scale/pair/start")
async def scale_pair_start(request: Request, body: PairBody):
    return await _scale(ctx_of(request).scale.device.prepare_pairing(_pair_ip(body)))


@router.post("/scale/pair")
async def scale_pair(request: Request, body: PairBody):
    return await _scale(ctx_of(request).scale.pair(_pair_ip(body), body.code.strip(), body.url.strip()))


@router.post("/scale/unpair")
async def scale_unpair(request: Request, body: ConfirmBody):
    if not body.confirm:
        raise HTTPException(400, "Aufheben muss bestätigt werden.")
    return await _scale(ctx_of(request).scale.unpair())


@router.get("/scale/firmware")
async def download_scale_firmware(request: Request):
    """Firmware-Datei für den Umstieg von FilaMan (Upload auf der Upgrade-Seite der Waage)."""
    fw = scale_firmware.bundled()
    if fw is None:
        raise HTTPException(404, "In diesem SpoolDesk ist keine Firmware enthalten.")
    # Die Upgrade-Seite von FilaMan nimmt nur Dateien an, die mit „upgrade_filaman_firmware_“ beginnen.
    name = f"upgrade_filaman_firmware_spooldesk-{fw.version}.bin"
    return FileResponse(fw.path, media_type="application/octet-stream", filename=name)


class TestBody(BaseModel):
    value: str | None = None


@router.post("/scale/test")
async def scale_test(request: Request, body: TestBody):
    ctx = ctx_of(request)
    ip = normalize_host(body.value or "") or ctx.settings.scale_ip
    if not ip:
        raise HTTPException(400, "Bitte eine IP-Adresse angeben.")
    return await ctx.scale.test(ip)


@router.post("/spoolman/test")
async def spoolman_test(request: Request, body: TestBody):
    ctx = ctx_of(request)
    url = normalize_url(body.value or "") or ctx.settings.spoolman_url
    if not url:
        raise HTTPException(400, "Bitte eine URL angeben.")
    try:
        info = await ctx.spoolman.info(base_url=url)
    except SpoolmanError as exc:
        return {"ok": False, "error": str(exc)}
    version = info.get("version", "?")
    warning = None if version == "0.22.1" else f"Getestet mit Spoolman 0.22.1, gefunden {version}."
    return {"ok": True, "version": version, "warning": warning}


@router.post("/telegram/test")
async def telegram_test(request: Request):
    """Testnachricht an die gespeicherte Chat-ID (Token und Chat-ID vorher speichern)."""
    ctx = ctx_of(request)
    result = await ctx.telegram.send_test()
    return {**result, "status": ctx.telegram.status()}


@router.post("/spoolman/reconnect")
async def spoolman_reconnect(request: Request):
    ctx = ctx_of(request)
    ctx.watcher.reconnect_now()
    for _ in range(40):
        await asyncio.sleep(0.25)
        if ctx.watcher.online:
            break
    return ctx.watcher.status()


# ---------------------------------------------------------------------------
# Einstellungen
# ---------------------------------------------------------------------------

@router.get("/settings")
async def get_settings(request: Request):
    return ctx_of(request).settings.public_view()


class SettingsBody(BaseModel):
    spoolman_url: str | None = None
    scale_ip: str | None = None
    openrouter_model: str | None = None
    telegram_chat_id: str | None = None
    telegram_enabled: bool | None = None
    empty_threshold_g: float | None = Field(default=None, ge=0, le=10000)
    telegram_reorder_enabled: bool | None = None
    telegram_unpack_enabled: bool | None = None
    default_min_spools: float | None = Field(default=None, ge=0, le=1000)
    ha_url: str | None = None
    scale_plug_entity: str | None = None


@router.put("/settings")
async def put_settings(request: Request, body: SettingsBody):
    ctx = ctx_of(request)
    values = {k: v for k, v in body.model_dump().items() if v is not None}
    entity = (values.get("scale_plug_entity") or "").strip()
    if entity and not valid_plug_entity(entity):
        raise HTTPException(400, "Die Entität muss mit switch. oder input_boolean. beginnen, z. B. switch.waage")
    for key in ("telegram_enabled", "telegram_reorder_enabled", "telegram_unpack_enabled"):
        if key in values:
            values[key] = "1" if values[key] else "0"
    for key in ("empty_threshold_g", "default_min_spools"):
        if key in values:
            values[key] = f"{values[key]:g}"
    await ctx.settings.update(values)
    return ctx.settings.public_view()


class SecretBody(BaseModel):
    key: str
    value: str | None = None  # None/leer = löschen


@router.post("/settings/secret")
async def set_secret(request: Request, body: SecretBody):
    if body.key not in SECRET_KEYS:
        raise HTTPException(400, "Unbekanntes Secret")
    ctx = ctx_of(request)
    await ctx.settings.update({body.key: (body.value or "").strip() or None})
    return ctx.settings.public_view()


class PasswordBody(BaseModel):
    current: str
    new: str


@router.post("/settings/password")
async def change_password(request: Request, body: PasswordBody):
    ctx = ctx_of(request)
    if not auth.verify_password(ctx.settings.password_hash, body.current):
        await auth.failed_login_delay()
        raise HTTPException(400, "Aktuelles Passwort ist falsch.")
    if len(body.new) < auth.MIN_PASSWORD_LENGTH:
        raise HTTPException(400, f"Das neue Passwort muss mindestens {auth.MIN_PASSWORD_LENGTH} Zeichen haben.")
    await ctx.settings.update({"password_hash": auth.hash_password(body.new)})
    await ctx.db.delete_sessions_except(request.state.session)
    return {"ok": True}


# ---------------------------------------------------------------------------
# Alt-Daten: location "Verpackt" → verpackt=true, ohne Nummer
# ---------------------------------------------------------------------------

def _legacy_candidates(spools: list[dict]) -> list[dict]:
    return [s for s in spools if not s.get("archived") and (s.get("location") or "").strip().lower() == "verpackt"]


@router.get("/legacy")
async def legacy_preview(request: Request):
    spools = await _run(ctx_of(request).spoolman.list_spools(allow_archived=True))
    return {"spools": [logic.summarize(s) for s in _legacy_candidates(spools)]}


@router.post("/legacy/migrate")
async def legacy_migrate(request: Request, body: ConfirmBody):
    if not body.confirm:
        raise HTTPException(400, "Übernahme muss bestätigt werden.")
    ctx = ctx_of(request)
    spools = await _run(ctx.spoolman.list_spools(allow_archived=True))
    done = []
    for spool in _legacy_candidates(spools):
        await _run(ctx.spoolman.update_spool(spool["id"], extra={logic.VERPACKT_KEY: True},
                                             fields={"location": ""}, current=spool))
        done.append(spool["id"])
    log.info("Alt-Daten übernommen: %s Spulen", len(done))
    return {"migrated": done}


# ---------------------------------------------------------------------------
# KI-Import
# ---------------------------------------------------------------------------

@router.post("/import/analyze")
async def import_analyze(request: Request, files: list[UploadFile] = File(default=[]), text: str = Form(default="")):
    ctx = ctx_of(request)
    if len(files) > 10:
        raise HTTPException(400, "Maximal 10 Dateien auf einmal.")
    payload = []
    for upload in files:
        data = await upload.read()
        if not data:
            continue
        payload.append((upload.filename or "datei", upload.content_type or "", data))
    try:
        result = await importer.analyze(api_key=ctx.settings.get("openrouter_api_key"),
                                        model=ctx.settings.openrouter_model, files=payload, text=text)
        proposals = await importer.propose(result, ctx.spoolman)
    except importer.ImportError_ as exc:
        raise HTTPException(400, str(exc)) from exc
    except SpoolmanError as exc:
        raise spoolman_error(exc) from exc
    return {"proposals": proposals, "currency": result.currency, "notes": result.notes,
            "order_discount": result.order_discount}


@router.post("/import/match")
async def import_match(request: Request, item: importer.ImportItem):
    ctx = ctx_of(request)
    filaments = importer.usable_filaments(await _run(ctx.spoolman.list_filaments()))
    try:
        externals = await ctx.spoolman.external_filaments()
    except SpoolmanError:
        externals = []
    data = item.model_dump()
    return {"item": data, **importer.match_item(data, filaments, externals)}


class CommitBody(BaseModel):
    confirm: bool = False
    positions: list[importer.CommitPosition]


@router.post("/import/commit")
async def import_commit(request: Request, body: CommitBody):
    if not body.confirm:
        raise HTTPException(400, "Anlegen muss bestätigt werden.")
    if not body.positions:
        raise HTTPException(400, "Keine Positionen ausgewählt.")
    ctx = ctx_of(request)
    try:
        spools = await importer.commit(body.positions, ctx.spoolman)
    except importer.ImportError_ as exc:
        raise HTTPException(400, str(exc)) from exc
    except SpoolmanError as exc:
        raise spoolman_error(exc) from exc
    log.info("KI-Import: %s Spulen angelegt", len(spools))
    return {"spools": [logic.summarize(s) for s in spools]}
