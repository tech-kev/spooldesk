"""Einzelnutzer-Login: argon2-Hash, serverseitige Sessions, HttpOnly-Cookie.

Passwort-Login: SameSite=Strict (wie bisher). OIDC-Login: SameSite=Lax, weil der Browser nach dem Rücksprung von
Authentik (Cross-Site-Redirect) ein Strict-Cookie nicht mitschicken würde; Secure, wenn APP_BASE_URL https ist.
"""

from __future__ import annotations

import asyncio
import hashlib
import secrets

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from fastapi import Request, Response

from . import config
from .db import Database

_hasher = PasswordHasher()
MIN_PASSWORD_LENGTH = 8


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password_hash: str, password: str) -> bool:
    if not password_hash:
        return False
    try:
        return _hasher.verify(password_hash, password)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


async def create_session(db: Database, response: Response, *, method: str = "password", id_token: str | None = None,
                         samesite: str = "strict", secure: bool = False) -> str:
    """Neue Session mit frischem Zufallstoken (Session-ID wird bei jedem Login neu vergeben)."""
    token = secrets.token_urlsafe(32)
    await db.add_session(token_hash(token), method, id_token)
    set_cookie(response, token, samesite=samesite, secure=secure)
    return token


def set_cookie(response: Response, token: str, *, samesite: str = "strict", secure: bool = False) -> None:
    response.set_cookie(
        config.SESSION_COOKIE, token, max_age=config.SESSION_MAX_AGE, httponly=True, samesite=samesite,
        secure=secure,  # Passwort-Login: aus, weil im LAN über http zugegriffen wird
        path="/",
    )


def clear_cookie(response: Response) -> None:
    response.delete_cookie(config.SESSION_COOKIE, path="/", httponly=True, samesite="strict")


async def current_session(db: Database, request: Request) -> str | None:
    token = request.cookies.get(config.SESSION_COOKIE)
    if not token:
        return None
    hashed = token_hash(token)
    session = await db.get_session(hashed)
    if not session:
        return None
    return hashed


async def failed_login_delay() -> None:
    await asyncio.sleep(1.0)
