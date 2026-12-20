"""Login über Authentik (OpenID Connect) mit Authlib.

- Authorization Code Flow mit PKCE (S256), ``state`` und ``nonce`` (erzeugt Authlib).
- Discovery und JWKS werden erst beim ersten Login geladen (kein Zwang beim Start), 24 h gecacht und bei Fehlern
  beim nächsten Versuch erneut geladen. Unbekannte ``kid`` → JWKS neu laden (Schlüssel-Rotation).
- ID-Token: Signatur über JWKS, ``iss`` = konfigurierter Issuer, ``aud`` = Client-ID, ``exp``/``iat`` mit 60 s
  Toleranz, ``nonce``.
- Konten werden über ``(issuer, sub)`` zugeordnet, nie über die E-Mail. SpoolDesk hat genau ein Konto
  (``LOCAL_USER``); ein OIDC-Login legt nie ein Konto an.
"""

from __future__ import annotations

import logging
import os
import time
from dataclasses import dataclass, field
from pathlib import Path

import httpx
from authlib.integrations.starlette_client import OAuth
from fastapi import Request

log = logging.getLogger("spooldesk.oidc")

# SpoolDesk ist eine Einzelnutzer-App: Das lokale (Passwort-)Konto heißt für Verknüpfungen fest so.
LOCAL_USER = "admin"
LOGIN_PATH = "/auth/oidc/login"
CALLBACK_PATH = "/auth/oidc/callback"
STATE_COOKIE = "spooldesk_oidc"
STATE_MAX_AGE = 600          # so lange darf der Umweg über Authentik dauern
METADATA_TTL = 24 * 3600     # Discovery-Dokument danach neu laden
LEEWAY = 60                  # Toleranz für exp/iat in Sekunden

_TRUE = {"1", "true", "yes", "on", "ja"}


def _flag(env, name: str, default: bool = False) -> bool:
    value = (env.get(name) or "").strip().lower()
    return value in _TRUE if value else default


def canonical_issuer(issuer: str) -> str:
    """Issuer immer mit abschließendem Slash speichern/vergleichen (Authentik liefert ihn so)."""
    issuer = (issuer or "").strip()
    return issuer.rstrip("/") + "/" if issuer else ""


@dataclass(frozen=True)
class OIDCConfig:
    enabled: bool = False
    issuer: str = ""
    client_id: str = ""
    client_secret: str = ""
    scopes: str = "openid profile email"
    button_label: str = "Mit Authentik anmelden"
    allowed_groups: tuple[str, ...] = field(default_factory=tuple)
    only: bool = False
    rp_logout: bool = False
    base_url: str = ""
    auto_create: bool = False  # wird nicht unterstützt (siehe README), nur für die Warnung

    @classmethod
    def from_env(cls, env=None) -> "OIDCConfig":
        env = os.environ if env is None else env
        secret = (env.get("OIDC_CLIENT_SECRET") or "").strip()
        secret_file = (env.get("OIDC_CLIENT_SECRET_FILE") or "").strip()
        if secret_file:
            try:
                secret = Path(secret_file).read_text(encoding="utf-8").strip()
            except OSError as exc:
                log.error("OIDC_CLIENT_SECRET_FILE nicht lesbar (%s): %s", secret_file, exc)
        scopes = " ".join((env.get("OIDC_SCOPES") or "openid profile email").split())
        if "openid" not in scopes.split():
            scopes = "openid " + scopes
        cfg = cls(
            enabled=_flag(env, "OIDC_ENABLED"),
            issuer=canonical_issuer(env.get("OIDC_ISSUER", "")),
            client_id=(env.get("OIDC_CLIENT_ID") or "").strip(),
            client_secret=secret,
            scopes=scopes,
            button_label=(env.get("OIDC_BUTTON_LABEL") or "").strip() or "Mit Authentik anmelden",
            allowed_groups=tuple(g.strip() for g in (env.get("OIDC_ALLOWED_GROUPS") or "").split(",") if g.strip()),
            only=_flag(env, "OIDC_ONLY"),
            rp_logout=_flag(env, "OIDC_RP_LOGOUT"),
            base_url=(env.get("APP_BASE_URL") or "").strip().rstrip("/"),
            auto_create=_flag(env, "OIDC_AUTO_CREATE"),
        )
        return cfg.checked()

    def checked(self) -> "OIDCConfig":
        """Unvollständige Konfiguration abschalten statt beim Login mit 500 zu scheitern."""
        if not self.enabled:
            return self
        missing = [name for name, value in (("OIDC_ISSUER", self.issuer), ("OIDC_CLIENT_ID", self.client_id)) if not value]
        if missing:
            log.error("OIDC_ENABLED=true, aber %s fehlt – Login über Authentik bleibt aus.", ", ".join(missing))
            return OIDCConfig()
        if self.auto_create:
            log.warning("OIDC_AUTO_CREATE wird ignoriert: SpoolDesk hat nur ein (Admin-)Konto, "
                        "Konten werden nie automatisch angelegt oder verknüpft.")
        if not self.base_url:
            log.warning("APP_BASE_URL fehlt – die redirect_uri wird aus der Anfrage abgeleitet "
                        "(hinter einem Reverse Proxy meist falsch).")
        return self

    @property
    def secure_cookies(self) -> bool:
        return self.base_url.startswith("https://")

    @property
    def metadata_url(self) -> str:
        return self.issuer + ".well-known/openid-configuration"

    def redirect_uri(self, request: Request) -> str:
        if self.base_url:
            return self.base_url + CALLBACK_PATH
        return str(request.base_url).rstrip("/") + CALLBACK_PATH

    def post_logout_uri(self, request: Request) -> str:
        return (self.base_url or str(request.base_url).rstrip("/")) + "/login"


class OIDCUnavailable(Exception):
    """Authentik ist nicht erreichbar oder liefert keine brauchbare Discovery."""


class OIDCRejected(Exception):
    """Antwort von Authentik ungültig (state, Signatur, Claims …)."""


class _MemoryCache:
    """Serverseitiger Speicher für state/nonce/code_verifier; im Cookie liegt nur eine signierte Markierung."""

    def __init__(self) -> None:
        self._data: dict[str, tuple[float, str]] = {}

    async def get(self, key):
        item = self._data.get(key)
        if not item:
            return None
        expires, value = item
        if expires < time.time():
            self._data.pop(key, None)
            return None
        return value

    async def set(self, key, value, expires=None):
        now = time.time()
        for k in [k for k, (exp, _) in self._data.items() if exp < now]:
            self._data.pop(k, None)
        self._data[key] = (now + min(expires or STATE_MAX_AGE, STATE_MAX_AGE), value)

    async def delete(self, key):
        self._data.pop(key, None)


class OIDCProvider:
    def __init__(self, cfg: OIDCConfig, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.cfg = cfg
        client_kwargs: dict = {"scope": cfg.scopes, "code_challenge_method": "S256", "timeout": 10.0}
        if not cfg.client_secret:
            client_kwargs["token_endpoint_auth_method"] = "none"  # public Client
        if transport is not None:
            client_kwargs["transport"] = transport
        self._oauth = OAuth(cache=_MemoryCache())
        self.client = self._oauth.register(
            "authentik",
            client_id=cfg.client_id,
            client_secret=cfg.client_secret or None,
            server_metadata_url=cfg.metadata_url,
            client_kwargs=client_kwargs,
        )

    def _expire_metadata(self) -> None:
        loaded = self.client.server_metadata.get("_loaded_at")
        if loaded and time.time() - loaded > METADATA_TTL:
            self.client.server_metadata.clear()

    async def start(self, request: Request):
        """Redirect zu Authentik. Wirft OIDCUnavailable, wenn die Discovery nicht geladen werden kann."""
        self._expire_metadata()
        try:
            return await self.client.authorize_redirect(request, self.cfg.redirect_uri(request))
        except Exception as exc:  # Netzwerk, HTTP-Status, kaputtes JSON, fehlende Endpunkte
            self.client.server_metadata.clear()
            log.warning("Authentik nicht erreichbar (%s): %s", self.cfg.metadata_url, exc)
            raise OIDCUnavailable(str(exc)) from exc

    async def finish(self, request: Request) -> tuple[dict, dict]:
        """Callback auswerten → (geprüfte ID-Token-Claims, Token-Antwort)."""
        claims_options = {
            "iss": {"essential": True, "values": [self.cfg.issuer, self.cfg.issuer.rstrip("/")]},
            "aud": {"essential": True, "value": self.cfg.client_id},
            "sub": {"essential": True},
        }
        try:
            token = await self.client.authorize_access_token(request, claims_options=claims_options, leeway=LEEWAY)
        except httpx.HTTPError as exc:
            log.warning("Authentik beim Callback nicht erreichbar: %s", exc)
            raise OIDCUnavailable(str(exc)) from exc
        except Exception as exc:  # OAuthError (state, error=…), JoseError (Signatur, iss, aud, exp, nonce)
            log.warning("OIDC-Callback abgelehnt: %s: %s", type(exc).__name__, exc)
            raise OIDCRejected(str(exc)) from exc
        claims = token.get("userinfo")
        if not claims or not claims.get("sub"):
            log.warning("OIDC-Callback ohne geprüften ID-Token abgelehnt")
            raise OIDCRejected("Kein ID-Token")
        return dict(claims), token

    def groups_ok(self, claims: dict) -> bool:
        if not self.cfg.allowed_groups:
            return True
        groups = claims.get("groups") or []
        if isinstance(groups, str):
            groups = [groups]
        return any(g in self.cfg.allowed_groups for g in groups)

    async def logout_url(self, request: Request, id_token: str) -> str | None:
        """URL für RP-initiated Logout; None, wenn Authentik nicht erreichbar ist oder keinen Endpunkt hat."""
        self._expire_metadata()
        try:
            result = await self.client.create_logout_url(
                post_logout_redirect_uri=self.cfg.post_logout_uri(request), id_token_hint=id_token)
            return result["url"]
        except Exception as exc:
            log.warning("RP-Logout nicht möglich, nur lokal abgemeldet: %s", exc)
            return None
