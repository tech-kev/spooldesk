"""HTML-Seiten (serverseitige Jinja2-Templates) inkl. Setup und Login."""

from __future__ import annotations

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from .. import auth, config

router = APIRouter()
templates = Jinja2Templates(directory=config.TEMPLATES_DIR)



def _asset_version() -> str:
    mtimes = []
    for rel in ("css/app.css", "js/app.js", "js/inventory.js"):
        try:
            mtimes.append(int((config.STATIC_DIR / rel).stat().st_mtime))
        except OSError:
            pass
    return str(max(mtimes)) if mtimes else "dev"


templates.env.globals["asset_version"] = _asset_version()

NAV = [
    ("waage", "/", "Waage"),
    ("spulen", "/spulen", "Spulen"),
    ("beschriften", "/beschriften", "Beschriften"),
    ("import", "/import", "Import"),
    ("bestand", "/bestand", "Bestand"),
]


def render(request: Request, template: str, page: str, title: str, status_code: int = 200, **ctx) -> HTMLResponse:
    return templates.TemplateResponse(request, template, {"page": page, "title": title, "nav": NAV, **ctx},
                                      status_code=status_code)


def login_context(request: Request) -> dict:
    """Button „Mit Authentik anmelden“ und ob das Passwortfeld sichtbar ist (OIDC_ONLY: nur mit ?local=1)."""
    oidc = getattr(request.app.state, "oidc", None)
    if oidc is None:
        return {"oidc_enabled": False, "show_password": True}
    return {
        "oidc_enabled": True,
        "oidc_label": oidc.cfg.button_label,
        "show_password": not oidc.cfg.only or request.query_params.get("local") == "1",
    }


@router.get("/setup", response_class=HTMLResponse)
async def setup_page(request: Request):
    if request.app.state.ctx.settings.password_hash:
        return RedirectResponse("/login", status_code=303)
    return render(request, "setup.html", "setup", "Einrichtung")


@router.post("/setup")
async def setup_submit(request: Request, password: str = Form(...), password2: str = Form(...)):
    ctx = request.app.state.ctx
    if ctx.settings.password_hash:
        return RedirectResponse("/login", status_code=303)
    error = None
    if len(password) < auth.MIN_PASSWORD_LENGTH:
        error = f"Das Passwort muss mindestens {auth.MIN_PASSWORD_LENGTH} Zeichen haben."
    elif password != password2:
        error = "Die Passwörter stimmen nicht überein."
    if error:
        return render(request, "setup.html", "setup", "Einrichtung", error=error)
    await ctx.settings.update({"password_hash": auth.hash_password(password)})
    response = RedirectResponse("/einstellungen?willkommen=1", status_code=303)
    await auth.create_session(ctx.db, response)
    return response


@router.get("/login", response_class=HTMLResponse)
async def login_page(request: Request):
    ctx = request.app.state.ctx
    if not ctx.settings.password_hash:
        return RedirectResponse("/setup", status_code=303)
    if await auth.current_session(ctx.db, request):
        return RedirectResponse("/", status_code=303)
    return render(request, "login.html", "login", "Anmelden", **login_context(request))


@router.post("/login")
async def login_submit(request: Request, password: str = Form(...)):
    ctx = request.app.state.ctx
    if not auth.verify_password(ctx.settings.password_hash, password):
        await auth.failed_login_delay()
        return render(request, "login.html", "login", "Anmelden", error="Falsches Passwort.",
                      **{**login_context(request), "show_password": True})
    response = RedirectResponse("/", status_code=303)
    await auth.create_session(ctx.db, response)
    return response


@router.post("/logout")
async def logout(request: Request):
    ctx = request.app.state.ctx
    target = "/login"
    if request.state.session:
        session = await ctx.db.get_session(request.state.session)
        await ctx.db.delete_session(request.state.session)
        oidc = getattr(request.app.state, "oidc", None)
        # Optional (OIDC_RP_LOGOUT): auch bei Authentik abmelden. Ab Werk nur lokal, andere Apps bleiben angemeldet.
        if oidc and oidc.cfg.rp_logout and session and session.get("method") == "oidc" and session.get("id_token"):
            target = await oidc.logout_url(request, session["id_token"]) or target
    response = RedirectResponse(target, status_code=303)
    auth.clear_cookie(response)
    return response


@router.get("/", response_class=HTMLResponse)
async def scale_page(request: Request):
    return render(request, "scale.html", "waage", "Waage")


@router.get("/spulen", response_class=HTMLResponse)
async def spools_page(request: Request):
    return render(request, "spools.html", "spulen", "Spulen")


@router.get("/beschriften", response_class=HTMLResponse)
async def label_page(request: Request):
    return render(request, "label.html", "beschriften", "Beschriften")


@router.get("/leerspule", response_class=HTMLResponse)
async def empty_reel_page(request: Request):
    return render(request, "emptyreel.html", "leerspule", "Leerspule anlegen")


@router.get("/bestand", response_class=HTMLResponse)
async def stock_page(request: Request):
    return render(request, "stock.html", "bestand", "Bestand")


@router.get("/bestand/{filament_id}", response_class=HTMLResponse)
async def stock_detail_page(request: Request, filament_id: int):
    return render(request, "stock_detail.html", "bestand", "Sorte", filament_id=filament_id)


@router.get("/bestellung", response_class=HTMLResponse)
async def order_page(request: Request):
    return render(request, "order.html", "bestellung", "Bestellung")


@router.get("/import", response_class=HTMLResponse)
async def import_page(request: Request):
    return render(request, "import.html", "import", "Import")


@router.get("/verlauf", response_class=HTMLResponse)
async def history_page(request: Request):
    return render(request, "history.html", "verlauf", "Verlauf")


@router.get("/inventur", response_class=HTMLResponse)
async def inventory_page(request: Request):
    return render(request, "inventory.html", "inventur", "Inventur")


OIDC_MESSAGES = {
    "verbunden": (True, "Dein Konto ist jetzt mit Authentik verbunden."),
    "schon-verbunden": (True, "Dieser Authentik-Login ist bereits verbunden."),
    "getrennt": (True, "Verknüpfung getrennt."),
    "unbekannt": (False, "Diese Verknüpfung gibt es nicht (mehr)."),
    "nicht-erreichbar": (False, "Authentik ist gerade nicht erreichbar. Bitte später erneut versuchen."),
    "fehler": (False, "Die Verbindung mit Authentik ist fehlgeschlagen. Bitte erneut versuchen."),
    "gruppe": (False, "Dein Authentik-Konto ist für SpoolDesk nicht freigeschaltet."),
}


@router.get("/einstellungen", response_class=HTMLResponse)
async def settings_page(request: Request):
    oidc = getattr(request.app.state, "oidc", None)
    identities = await request.app.state.ctx.db.list_oidc_identities() if oidc else []
    return render(request, "settings.html", "einstellungen", "Einstellungen",
                  welcome=request.query_params.get("willkommen") == "1",
                  oidc_enabled=oidc is not None, oidc_identities=identities,
                  oidc_msg=OIDC_MESSAGES.get(request.query_params.get("oidc", "")))
