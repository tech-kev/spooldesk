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


def render(request: Request, template: str, page: str, title: str, **ctx) -> HTMLResponse:
    return templates.TemplateResponse(request, template, {"page": page, "title": title, "nav": NAV, **ctx})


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
    return render(request, "login.html", "login", "Anmelden")


@router.post("/login")
async def login_submit(request: Request, password: str = Form(...)):
    ctx = request.app.state.ctx
    if not auth.verify_password(ctx.settings.password_hash, password):
        await auth.failed_login_delay()
        return render(request, "login.html", "login", "Anmelden", error="Falsches Passwort.")
    response = RedirectResponse("/", status_code=303)
    await auth.create_session(ctx.db, response)
    return response


@router.post("/logout")
async def logout(request: Request):
    ctx = request.app.state.ctx
    if request.state.session:
        await ctx.db.delete_session(request.state.session)
    response = RedirectResponse("/login", status_code=303)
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


@router.get("/einstellungen", response_class=HTMLResponse)
async def settings_page(request: Request):
    return render(request, "settings.html", "einstellungen", "Einstellungen",
                  welcome=request.query_params.get("willkommen") == "1")
