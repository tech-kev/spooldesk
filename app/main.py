"""SpoolDesk – FastAPI-App."""

from __future__ import annotations

import logging
import secrets
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.sessions import SessionMiddleware

from . import auth, config, logic
from .db import Database
from .events import EventBus
from .logging_setup import setup_logging
from .oidc import CALLBACK_PATH, LOGIN_PATH, STATE_COOKIE, STATE_MAX_AGE, OIDCConfig, OIDCProvider
from .services.filament_ws import FilamentWatcher
from .services.inventory import InventoryService
from .services.reels import ReelService
from .services.reorder import ReorderService
from .services.scale import ScaleService
from .services.scale_device import DeviceScale
from .services.scale_hub import ScaleHub
from .services.scale_plug import ScalePlug
from .services.spoolman_ws import SpoolmanWatcher
from .services.telegram import TelegramService
from .settings import Settings
from .spoolman import SpoolmanClient

log = logging.getLogger("spooldesk")

PUBLIC_PREFIXES = ("/static/", "/login", "/setup", "/healthz", "/favicon.ico", "/manifest.webmanifest",
                   "/device/",  # Waage: eigene Token-Prüfung in routes/device.py
                   LOGIN_PATH, CALLBACK_PATH)


@dataclass
class Context:
    db: Database
    settings: Settings
    bus: EventBus
    tracker: logic.SourceTracker
    spoolman: SpoolmanClient
    watcher: SpoolmanWatcher
    scale: ScaleHub
    plug: ScalePlug
    inventory: InventoryService
    reels: ReelService
    telegram: TelegramService
    reorder: ReorderService
    filaments: FilamentWatcher


async def build_context(db_path=None, *, start_services: bool = True, **overrides) -> Context:
    db = Database(db_path or config.DB_PATH)
    await db.connect()
    settings = Settings(db)
    await settings.load()
    bus = EventBus()
    tracker = logic.SourceTracker()
    spoolman = overrides.get("spoolman") or SpoolmanClient(lambda: settings.spoolman_url, tracker)
    spoolman.tracker = tracker
    watcher = SpoolmanWatcher(spoolman, db, bus, tracker, **overrides.get("watcher_kwargs", {}))
    device = DeviceScale(settings, db, bus, tracker, spoolman, watcher=watcher, **overrides.get("device_kwargs", {}))
    scale = ScaleHub(ScaleService(lambda: settings.scale_ip, db, bus, tracker, spoolman, watcher=watcher,
                                  **overrides.get("scale_kwargs", {})), device)

    plug = ScalePlug(settings, db, bus, **overrides.get("plug_kwargs", {}))
    plug.blocked = scale.power_off_blocked
    plug.on_power = scale.on_power
    settings.on_change(plug.on_settings_change)

    def on_settings_change(keys: set[str]) -> None:
        if "spoolman_url" in keys:
            spoolman.invalidate_caches()
            watcher.reconnect_now()
        if "scale_ip" in keys:
            scale.restart()

    settings.on_change(on_settings_change)
    inventory = InventoryService(db, settings, bus, spoolman, watcher)
    await inventory.load()
    watcher.add_listener(inventory.on_spool_event)
    scale.add_tag_listener(inventory.on_tag)
    device.inventory = inventory
    watcher.add_listener(device.memory.on_spool_event)
    watcher.add_connect_listener(device.memory.sync)
    reels = ReelService(spoolman, settings, db)
    telegram = TelegramService(settings, db, bus, spoolman, inventory, **overrides.get("telegram_kwargs", {}))
    watcher.add_measurement_listener(telegram.on_measurement)
    watcher.add_scale_listener(telegram.on_scale_touch)
    watcher.add_listener(telegram.on_spool_event)
    settings.on_change(telegram.on_settings_change)
    reorder = ReorderService(settings, db, bus, spoolman, telegram, inventory,
                             placeholder_id=lambda: reels.placeholder_id)
    telegram.reorder = reorder
    watcher.add_listener(reorder.on_spool_event)
    watcher.add_scale_listener(reorder.on_scale_touch)
    watcher.add_connect_listener(reorder.on_connect)
    inventory.add_finish_listener(reorder.on_inventory_finished)
    settings.on_change(reorder.on_settings_change)
    filaments = FilamentWatcher(spoolman, **overrides.get("filament_watcher_kwargs", {}))
    filaments.add_listener(reorder.on_filament_event)
    settings.on_change(lambda keys: filaments.reconnect_now() if "spoolman_url" in keys else None)
    ctx = Context(db, settings, bus, tracker, spoolman, watcher, scale, plug, inventory, reels, telegram, reorder,
                  filaments)
    if start_services:
        await watcher.start()
        await filaments.start()
        await scale.start()
        await plug.start()
        await telegram.start()
    return ctx


async def shutdown_context(ctx: Context) -> None:
    await ctx.telegram.stop()
    await ctx.plug.stop()
    await ctx.scale.stop()
    await ctx.filaments.stop()
    await ctx.watcher.stop()
    await ctx.reorder.drain()
    await ctx.spoolman.close()
    await ctx.db.close()


def create_app(ctx_factory=None, oidc_config: OIDCConfig | None = None, oidc_transport=None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if ctx_factory is None:
            setup_logging()
            log.info("SpoolDesk startet (Daten: %s, Logs: %s)", config.DATA_DIR, config.LOG_DIR)
            ctx = await build_context()
        else:
            ctx = await ctx_factory()
        app.state.ctx = ctx
        await ctx.db.prune_sessions(config.SESSION_MAX_AGE)
        try:
            yield
        finally:
            await shutdown_context(ctx)

    app = FastAPI(title="SpoolDesk", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.mount("/static", StaticFiles(directory=config.STATIC_DIR), name="static")

    oidc_cfg = oidc_config if oidc_config is not None else OIDCConfig.from_env()
    app.state.oidc = OIDCProvider(oidc_cfg, transport=oidc_transport) if oidc_cfg.enabled else None

    touched: dict[str, float] = {}

    @app.middleware("http")
    async def auth_middleware(request: Request, call_next):
        path = request.url.path
        ctx: Context = request.app.state.ctx
        is_api = path.startswith("/api/")
        request.state.session = None
        if not path.startswith(PUBLIC_PREFIXES):
            if not ctx.settings.password_hash:
                if is_api:
                    return JSONResponse({"detail": "Setup erforderlich"}, status_code=401)
                return RedirectResponse("/setup", status_code=303)
            session = await auth.current_session(ctx.db, request)
            if session is None:
                if is_api:
                    return JSONResponse({"detail": "Nicht angemeldet"}, status_code=401)
                return RedirectResponse("/login", status_code=303)
            request.state.session = session
            now = time.time()
            if now - touched.get(session, 0) > 3600:
                touched[session] = now
                await ctx.db.touch_session(session)
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "same-origin")
        response.headers.setdefault("X-Frame-Options", "DENY")
        return response

    from .routes import api, device, inventory_api, pages, stock_api

    app.include_router(pages.router)
    if app.state.oidc is not None:
        from .routes import oidc as oidc_routes

        app.include_router(oidc_routes.router)
        # Hält nur die signierte state-Markierung für den Umweg über Authentik (state/nonce/PKCE liegen im
        # Speicher). SameSite=Lax, damit das Cookie beim Rücksprung von Authentik mitkommt. Ein zufälliger Schlüssel
        # pro Prozess reicht: Nach einem Neustart muss man den Login höchstens einmal neu anstoßen.
        app.add_middleware(SessionMiddleware, secret_key=secrets.token_urlsafe(32), session_cookie=STATE_COOKIE,
                           max_age=STATE_MAX_AGE, same_site="lax", https_only=oidc_cfg.secure_cookies)
    app.include_router(api.router)
    app.include_router(device.router)
    app.include_router(inventory_api.router)
    app.include_router(stock_api.router)

    @app.get("/healthz", include_in_schema=False)
    async def healthz():
        return {"ok": True}

    @app.get("/manifest.webmanifest", include_in_schema=False)
    async def manifest():
        return FileResponse(config.STATIC_DIR / "manifest.webmanifest", media_type="application/manifest+json")

    @app.get("/favicon.ico", include_in_schema=False)
    async def favicon():
        return FileResponse(config.STATIC_DIR / "favicon.svg", media_type="image/svg+xml")

    return app


app = create_app()
