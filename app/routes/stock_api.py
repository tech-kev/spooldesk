"""JSON-API für Bestand, Nachkauf und Extra-Felder (geschützt wie alle /api-Routen, siehe Middleware)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from .. import logic, stock
from ..services.reorder import UNSET, ReorderError
from ..spoolman import SpoolmanError

router = APIRouter(prefix="/api")

# Kernfelder des Filaments: nur lesbar, Pflege in Spoolman
CORE_FIELDS = (
    ("vendor", "Hersteller"), ("name", "Name"), ("material", "Material"), ("color_hex", "Farbe"),
    ("article_number", "Artikelnummer"), ("weight", "Gewicht (voll, netto)"), ("spool_weight", "Leergewicht Spule"),
    ("price", "Preis"), ("density", "Dichte"), ("diameter", "Durchmesser"),
    ("settings_extruder_temp", "Düsentemperatur"), ("settings_bed_temp", "Betttemperatur"),
    ("external_id", "SpoolmanDB-ID"), ("comment", "Kommentar"),
)


def ctx_of(request: Request):
    return request.app.state.ctx


async def _run(coro):
    try:
        return await coro
    except ReorderError as exc:
        raise HTTPException(exc.status, exc.detail) from exc
    except SpoolmanError as exc:
        if exc.status == 404:
            raise HTTPException(404, "Nicht in Spoolman gefunden") from exc
        raise HTTPException(502, str(exc)) from exc


async def _fields(ctx, entity: str) -> list[dict]:
    return stock.field_specs(await ctx.spoolman.fields(entity), entity)


def _core_view(filament: dict) -> list[dict]:
    out = []
    for key, label in CORE_FIELDS:
        value = filament.get(key)
        if key == "vendor":
            value = (value or {}).get("name")
        if key == "color_hex":
            color, colors = logic.color_of(filament)
            value = ", ".join("#" + c for c in colors) if len(colors) > 1 else ("#" + color if color else None)
        out.append({"key": key, "label": label, "value": value})
    return out


@router.get("/fields/{entity}")
async def fields(request: Request, entity: str):
    """Extra-Felder einer Entität mit Filter-/Eingabeart je Feldtyp (dynamische Filter)."""
    if entity not in ("spool", "filament"):
        raise HTTPException(404, "Unbekannte Entität")
    return {"fields": await _run(_fields(ctx_of(request), entity))}


@router.get("/stock")
async def stock_list(request: Request):
    ctx = ctx_of(request)
    items = await _run(ctx.reorder.overview())
    items.sort(key=lambda e: (e["label"].lower(), e["filament_id"]))
    return {"items": items, "fields": await _run(_fields(ctx, "filament")), "counts": ctx.reorder.counts,
            "default_min_spools": ctx.settings.default_min_spools, "spoolman_url": ctx.settings.spoolman_url}


@router.get("/stock/{filament_id}")
async def stock_detail(request: Request, filament_id: int, brief: bool = False):
    """Eine Sorte: Bestand, Status, aktive Spulen, Extrafelder, Kernfelder (nur lesbar) und Verlauf.
    ``brief``: nur Bestand/Status (Startseite)."""
    ctx = ctx_of(request)
    item = next((e for e in await _run(ctx.reorder.overview()) if e["filament_id"] == filament_id), None)
    if item is None:
        raise HTTPException(404, "Sorte nicht gefunden")
    if brief:
        return {"item": item}
    filament = await _run(ctx.spoolman.get_filament(filament_id))
    spools = [s for s in await _run(ctx.spoolman.list_spools(allow_archived=False))
              if (s.get("filament") or {}).get("id") == filament_id]
    summaries = sorted((logic.summarize(s) for s in spools),
                       key=lambda s: (s["number"] is None, s["number"] or 0, s["id"] or 0))
    return {"item": item, "spools": summaries, "fields": await _run(_fields(ctx, "filament")),
            "core": _core_view(filament), "default_min_spools": ctx.settings.default_min_spools,
            "default_min_g": stock.default_min_g(filament, ctx.settings.default_min_spools),
            "spoolman_url": ctx.settings.spoolman_url,
            "history": await ctx.db.query_history(filament_id=filament_id, limit=50)}


class FilamentSettingsBody(BaseModel):
    stammsortiment: bool | None = None
    mindestbestand_g: float | None = None   # explizit null = Standard aus den Settings
    extras: dict[str, Any] | None = None    # key → Wert (null = Feld leeren)


@router.patch("/filaments/{filament_id}/settings")
async def filament_settings(request: Request, filament_id: int, body: FilamentSettingsBody):
    ctx = ctx_of(request)
    sent = body.model_fields_set
    core = body.stammsortiment if "stammsortiment" in sent and body.stammsortiment is not None else UNSET
    min_g = body.mindestbestand_g if "mindestbestand_g" in sent else UNSET
    await _run(ctx.reorder.update_filament_settings(filament_id, core=core, min_g=min_g, extras=body.extras))
    return await stock_detail(request, filament_id)


@router.get("/reorder")
async def reorder_list(request: Request):
    """Sorten mit Status knapp (nach Fehlmenge sortiert) und bestellt, dazu die Zusammenfassung."""
    ctx = ctx_of(request)
    items = await _run(ctx.reorder.overview())
    low = sorted((e for e in items if e["status"] == stock.STATUS_LOW),
                 key=lambda e: (-e["shortfall_g"], e["label"].lower()))
    ordered = sorted((e for e in items if e["status"] == stock.STATUS_ORDERED),
                     key=lambda e: (-e["shortfall_g"], e["label"].lower()))
    spools = sum(e["suggestion"] or 0 for e in low)
    priced = [e for e in low if e["suggestion"] and isinstance(e["price"], (int, float))]
    return {"low": low, "ordered": ordered, "counts": ctx.reorder.counts,
            "summary": {"sorts": len(low), "spools": spools,
                        "grams_only": sum(1 for e in low if e["suggestion"] is None),
                        "price": round(sum(e["suggestion"] * e["price"] for e in priced), 2) if priced else None,
                        "price_partial": bool(priced) and len(priced) < sum(1 for e in low if e["suggestion"])}}


@router.post("/reorder/{filament_id}/ordered")
async def reorder_ordered(request: Request, filament_id: int):
    return {"item": await _run(ctx_of(request).reorder.mark_ordered(filament_id))}


@router.post("/reorder/{filament_id}/reopen")
async def reorder_reopen(request: Request, filament_id: int):
    return {"item": await _run(ctx_of(request).reorder.reopen(filament_id))}
