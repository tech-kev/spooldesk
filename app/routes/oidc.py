"""Routen für den Login über Authentik (nur registriert, wenn OIDC_ENABLED=true).

/auth/oidc/login     öffentlich: Login starten
/auth/oidc/callback  öffentlich: Rücksprung von Authentik
/auth/oidc/link      geschützt (POST): aktuelles Konto mit dem Authentik-Login verbinden
/auth/oidc/unlink    geschützt (POST): Verknüpfung trennen
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from .. import auth
from ..oidc import CALLBACK_PATH, LOCAL_USER, LOGIN_PATH, OIDCProvider, OIDCRejected, OIDCUnavailable, canonical_issuer
from .pages import login_context, render, templates

log = logging.getLogger("spooldesk.oidc")
router = APIRouter()

MSG_UNAVAILABLE = ("Anmeldung über Authentik ist gerade nicht möglich (Authentik nicht erreichbar). "
                   "Bitte später erneut versuchen oder mit Passwort anmelden.")
MSG_REJECTED = "Die Anmeldung über Authentik ist fehlgeschlagen. Bitte erneut versuchen."
MSG_UNKNOWN = "Kein Konto mit diesem Authentik-Login verknüpft. Bitte an den Admin wenden."
MSG_GROUP = "Dein Authentik-Konto ist für SpoolDesk nicht freigeschaltet. Bitte an den Admin wenden."


def _provider(request: Request) -> OIDCProvider:
    return request.app.state.oidc


def _login_error(request: Request, message: str, status: int = 200, subject: str | None = None) -> HTMLResponse:
    response = render(request, "login.html", "login", "Anmelden", error=message, oidc_subject=subject,
                      status_code=status, **login_context(request))
    return response


def _bounce(request: Request, target: str) -> HTMLResponse:
    """Weiterleitung per Meta-Refresh statt 303: Nach dem Cross-Site-Rücksprung von Authentik würde der Browser das
    SameSite=Strict-Cookie des Passwort-Logins sonst nicht mitschicken."""
    return templates.TemplateResponse(request, "oidc_redirect.html", {"target": target})


@router.get(LOGIN_PATH)
async def oidc_login(request: Request):
    request.session.pop("oidc_link", None)
    try:
        return await _provider(request).start(request)
    except OIDCUnavailable:
        return _login_error(request, MSG_UNAVAILABLE)


@router.post("/auth/oidc/link")
async def oidc_link(request: Request):
    # Middleware hat geprüft, dass eine gültige Session besteht; den Hash merken wir im signierten State-Cookie.
    try:
        response = await _provider(request).start(request)
    except OIDCUnavailable:
        return RedirectResponse("/einstellungen?oidc=nicht-erreichbar", status_code=303)
    request.session["oidc_link"] = request.state.session
    return response


@router.post("/auth/oidc/unlink")
async def oidc_unlink(request: Request, issuer: str = Form(...), subject: str = Form(...)):
    ctx = request.app.state.ctx
    removed = await ctx.db.delete_oidc_identity(LOCAL_USER, canonical_issuer(issuer), subject.strip())
    if removed:
        log.info("OIDC-Verknüpfung getrennt: %s %s", issuer, subject)
    return RedirectResponse("/einstellungen?oidc=" + ("getrennt" if removed else "unbekannt"), status_code=303)


@router.get(CALLBACK_PATH)
async def oidc_callback(request: Request):
    provider = _provider(request)
    ctx = request.app.state.ctx
    link_session = request.session.pop("oidc_link", None)
    try:
        claims, token = await provider.finish(request)
    except OIDCUnavailable:
        request.session.clear()
        if link_session:
            return _bounce(request, "/einstellungen?oidc=nicht-erreichbar")
        return _login_error(request, MSG_UNAVAILABLE)
    except OIDCRejected:
        request.session.clear()
        if link_session:
            return _bounce(request, "/einstellungen?oidc=fehler")
        return _login_error(request, MSG_REJECTED, status=400)
    request.session.clear()

    issuer = canonical_issuer(claims["iss"])
    subject = str(claims["sub"])
    if not provider.groups_ok(claims):
        log.warning("OIDC-Login abgelehnt (Gruppe fehlt): sub=%s groups=%s", subject, claims.get("groups"))
        if link_session:
            return _bounce(request, "/einstellungen?oidc=gruppe")
        return _login_error(request, MSG_GROUP, status=403)

    if link_session:
        # Selbst verknüpfen: nur, wenn die Session, die den Vorgang gestartet hat, noch gültig ist
        if not await ctx.db.get_session(link_session):
            return _login_error(request, "Deine Sitzung ist abgelaufen. Bitte erneut anmelden.", status=403)
        existing = await ctx.db.get_oidc_identity(issuer, subject)
        if existing:
            return _bounce(request, "/einstellungen?oidc=schon-verbunden")
        await ctx.db.add_oidc_identity(LOCAL_USER, issuer, subject)
        log.info("OIDC-Verknüpfung angelegt (Einstellungen): %s ↔ sub=%s", LOCAL_USER, subject)
        return _bounce(request, "/einstellungen?oidc=verbunden")

    identity = await ctx.db.get_oidc_identity(issuer, subject)
    if not identity or identity["user_id"] != LOCAL_USER:
        log.warning("OIDC-Login ohne Verknüpfung abgelehnt: sub=%s", subject)
        return _login_error(request, MSG_UNKNOWN, status=403, subject=subject)

    response = RedirectResponse("/", status_code=303)
    await auth.create_session(
        ctx.db, response, method="oidc",
        id_token=token.get("id_token") if provider.cfg.rp_logout else None,
        samesite="lax", secure=provider.cfg.secure_cookies,
    )
    log.info("Anmeldung über Authentik: sub=%s", subject)
    return response
