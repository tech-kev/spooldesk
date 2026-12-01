"""Einzelnutzer-Login: argon2-Hash, serverseitige Sessions, HttpOnly/SameSite=Strict-Cookie."""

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


async def create_session(db: Database, response: Response) -> str:
    token = secrets.token_urlsafe(32)
    await db.add_session(token_hash(token))
    set_cookie(response, token)
    return token


def set_cookie(response: Response, token: str) -> None:
    response.set_cookie(
        config.SESSION_COOKIE, token, max_age=config.SESSION_MAX_AGE, httponly=True, samesite="strict",
        secure=False,  # LAN-Betrieb über http; hinter HTTPS-Proxy unkritisch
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
