"""Login über Authentik (OIDC) gegen einen gemockten IdP (Discovery, JWKS, Token-Endpunkt mit Test-Schlüssel)."""

import asyncio
import base64
import hashlib
import sqlite3
import time
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from joserfc import jwt
from joserfc.jwk import KeySet, RSAKey

from app import tools
from app.db import Database
from app.main import build_context, create_app
from app.oidc import LOCAL_USER, OIDCConfig
from app.spoolman import SpoolmanClient
from tests.fakes import FakeSpoolman

ISSUER = "https://auth.test/application/o/spooldesk/"
CLIENT_ID = "spooldesk-test"
CLIENT_SECRET = "s3cret"
SUB = "a" * 64
PASSWORD = "geheim123"


class MockIdP:
    """Minimaler Authentik-Ersatz als httpx-Transport."""

    def __init__(self):
        self.key = RSAKey.generate_key(2048, parameters={"kid": "k1", "use": "sig"})
        self.reachable = True
        self.codes: dict[str, dict] = {}
        self.overrides: dict = {}
        self.metadata_hits = 0
        self.jwks_hits = 0

    def handler(self, request: httpx.Request) -> httpx.Response:
        if not self.reachable:
            raise httpx.ConnectError("Authentik down", request=request)
        path = request.url.path
        if path == "/application/o/spooldesk/.well-known/openid-configuration":
            self.metadata_hits += 1
            return httpx.Response(200, json={
                "issuer": ISSUER,
                "authorization_endpoint": "https://auth.test/application/o/authorize/",
                "token_endpoint": "https://auth.test/application/o/token/",
                "jwks_uri": "https://auth.test/application/o/spooldesk/jwks/",
                "end_session_endpoint": "https://auth.test/application/o/spooldesk/end-session/",
                "id_token_signing_alg_values_supported": ["RS256"],
                "code_challenge_methods_supported": ["S256"],
            })
        if path == "/application/o/spooldesk/jwks/":
            self.jwks_hits += 1
            return httpx.Response(200, json=KeySet([self.key]).as_dict(private=False))
        if path == "/application/o/token/":
            form = parse_qs(request.content.decode())
            code = form.get("code", [""])[0]
            grant = self.codes.pop(code, None)
            auth = request.headers.get("authorization", "")
            expected = "Basic " + base64.b64encode(f"{CLIENT_ID}:{CLIENT_SECRET}".encode()).decode()
            if grant is None or auth != expected:
                return httpx.Response(400, json={"error": "invalid_grant"})
            verifier = form.get("code_verifier", [""])[0]
            challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
            if challenge != grant["code_challenge"] or form.get("redirect_uri", [""])[0] != grant["redirect_uri"]:
                return httpx.Response(400, json={"error": "invalid_grant"})
            return httpx.Response(200, json={"access_token": "at", "token_type": "Bearer", "expires_in": 300,
                                             "id_token": self.id_token(grant)})
        return httpx.Response(404)

    def id_token(self, grant: dict) -> str:
        now = int(time.time())
        claims = {"iss": ISSUER, "sub": grant["sub"], "aud": CLIENT_ID, "iat": now, "exp": now + 300,
                  "nonce": grant["nonce"], "email": "spooldesk@example.test", "groups": ["Admins", "Familie"]}
        claims.update(self.overrides)
        claims = {k: v for k, v in claims.items() if v is not None}
        return jwt.encode({"alg": "RS256", "kid": self.key.kid}, claims, self.key)

    def authorize(self, location: str, sub: str = SUB) -> dict:
        """Simuliert Login + Zustimmung bei Authentik → Query für den Callback."""
        url = urlparse(location)
        assert url.netloc == "auth.test" and url.path == "/application/o/authorize/"
        q = {k: v[0] for k, v in parse_qs(url.query).items()}
        assert q["response_type"] == "code" and q["code_challenge_method"] == "S256"
        assert q["client_id"] == CLIENT_ID and "openid" in q["scope"].split()
        assert q["state"] and q["nonce"] and q["code_challenge"]
        code = f"code-{len(self.codes)}-{time.time()}"
        self.codes[code] = {"sub": sub, "nonce": q["nonce"], "code_challenge": q["code_challenge"],
                            "redirect_uri": q["redirect_uri"]}
        return {"code": code, "state": q["state"], "redirect_uri": q["redirect_uri"]}


def make_config(**kw) -> OIDCConfig:
    base = dict(enabled=True, issuer=ISSUER, client_id=CLIENT_ID, client_secret=CLIENT_SECRET, base_url="http://test")
    base.update(kw)
    return OIDCConfig(**base)


@pytest.fixture
def idp():
    return MockIdP()


@pytest.fixture
async def make_env(tmp_path, idp):
    """Baut App + HTTP-Client mit wählbarer OIDC-Konfiguration."""
    stack = []

    async def _make(cfg: OIDCConfig | None = None, db_name: str = "app.db"):
        fake = FakeSpoolman()
        holder = {}

        async def factory():
            client = SpoolmanClient(lambda: "http://spoolman.test", transport=fake.transport())
            ctx = await build_context(tmp_path / db_name, start_services=False, spoolman=client)
            holder["ctx"] = ctx
            return ctx

        app = create_app(factory, oidc_config=cfg if cfg is not None else make_config(),
                         oidc_transport=httpx.MockTransport(idp.handler))
        lifespan = app.router.lifespan_context(app)
        await lifespan.__aenter__()
        http = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
        stack.append((lifespan, http))
        await http.post("/setup", data={"password": PASSWORD, "password2": PASSWORD})
        http.cookies.clear()
        return app, http, holder["ctx"]

    yield _make
    for lifespan, http in reversed(stack):
        await http.aclose()
        await lifespan.__aexit__(None, None, None)


@pytest.fixture
async def env(make_env):
    return await make_env()


async def oidc_login(http, idp, sub=SUB, tamper=None):
    r = await http.get("/auth/oidc/login")
    assert r.status_code == 302, r.text
    q = idp.authorize(r.headers["location"], sub=sub)
    if tamper:
        tamper(q)
    return await http.get("/auth/oidc/callback", params={"code": q["code"], "state": q["state"]})


async def link(ctx, sub=SUB):
    assert await ctx.db.add_oidc_identity(LOCAL_USER, ISSUER, sub)


def session_cookie(r) -> str:
    return next(v for v in r.headers.get_list("set-cookie") if v.startswith("spooldesk_session="))


# --- Login -----------------------------------------------------------------------------------------------------

async def test_linked_sub_logs_in(env, idp):
    app, http, ctx = env
    await link(ctx)
    r = await oidc_login(http, idp)
    assert r.status_code == 303 and r.headers["location"] == "/"
    cookie = session_cookie(r).lower()
    assert "httponly" in cookie and "samesite=lax" in cookie
    assert (await http.get("/api/status")).status_code == 200
    assert (await http.get("/")).status_code == 200
    sessions = await ctx.db.fetchall("SELECT method, id_token FROM sessions WHERE method = 'oidc'")
    assert sessions == [{"method": "oidc", "id_token": None}]  # Tokens werden ohne RP-Logout nicht gespeichert
    # state-Daten sind nach dem Callback verbraucht
    assert "spooldesk_oidc" not in http.cookies or not http.cookies.get("spooldesk_oidc")


async def test_redirect_uri_uses_app_base_url(make_env, idp):
    app, http, ctx = await make_env(make_config(base_url="https://spooldesk.techkev.de"))
    r = await http.get("/auth/oidc/login")
    q = parse_qs(urlparse(r.headers["location"]).query)
    assert q["redirect_uri"] == ["https://spooldesk.techkev.de/auth/oidc/callback"]
    state_cookie = next(v for v in r.headers.get_list("set-cookie") if v.startswith("spooldesk_oidc="))
    assert "secure" in state_cookie.lower() and "samesite=lax" in state_cookie.lower()


async def test_secure_session_cookie_behind_https(make_env, idp):
    app, http, ctx = await make_env(make_config(base_url="https://test"))
    http.base_url = "https://test"
    await link(ctx)
    r = await oidc_login(http, idp)
    assert r.status_code == 303
    assert "secure" in session_cookie(r).lower()


async def test_session_id_is_new_on_each_login(env, idp):
    app, http, ctx = env
    await link(ctx)
    first = session_cookie(await oidc_login(http, idp))
    http.cookies.clear()
    second = session_cookie(await oidc_login(http, idp))
    assert first.split(";")[0] != second.split(";")[0]


async def test_unknown_sub_rejected(env, idp):
    app, http, ctx = env
    r = await oidc_login(http, idp, sub="b" * 64)
    assert r.status_code == 403
    assert "Kein Konto mit diesem Authentik-Login verknüpft. Bitte an den Admin wenden." in r.text
    assert "b" * 64 in r.text  # zum Verknüpfen per CLI
    assert not any(v.startswith("spooldesk_session=") for v in r.headers.get_list("set-cookie"))
    assert (await http.get("/api/status")).status_code == 401


async def test_email_is_never_used_for_matching(env, idp):
    app, http, ctx = env
    await link(ctx, sub="c" * 64)
    idp.overrides = {"email": "spooldesk@example.test"}
    r = await oidc_login(http, idp, sub="d" * 64)
    assert r.status_code == 403


async def test_wrong_state_rejected(env, idp):
    app, http, ctx = env
    await link(ctx)

    def tamper(q):
        q["state"] = "falsch"

    r = await oidc_login(http, idp, tamper=tamper)
    assert r.status_code == 400 and "fehlgeschlagen" in r.text
    assert (await http.get("/api/status")).status_code == 401


async def test_state_from_other_browser_rejected(env, idp):
    app, http, ctx = env
    await link(ctx)
    r = await http.get("/auth/oidc/login")
    q = idp.authorize(r.headers["location"])
    http.cookies.clear()  # Callback kommt in einem Browser ohne passendes state-Cookie an
    r = await http.get("/auth/oidc/callback", params={"code": q["code"], "state": q["state"]})
    assert r.status_code == 400


@pytest.mark.parametrize("override", [
    {"nonce": "falsch"},
    {"nonce": None},
    {"aud": "andere-app"},
    {"aud": "andere-app", "azp": CLIENT_ID},  # nur die aud-Prüfung fängt das
    {"iss": "https://auth.test/application/o/andere-app/"},
    {"exp": int(time.time()) - 120, "iat": int(time.time()) - 600},
    {"iat": int(time.time()) + 600},
])
async def test_invalid_id_token_rejected(env, idp, override):
    app, http, ctx = env
    await link(ctx)
    idp.overrides = override
    r = await oidc_login(http, idp)
    assert r.status_code == 400, override
    assert (await http.get("/api/status")).status_code == 401


async def test_expiry_leeway_60s(env, idp):
    app, http, ctx = env
    await link(ctx)
    idp.overrides = {"exp": int(time.time()) - 30}
    assert (await oidc_login(http, idp)).status_code == 303


async def test_bad_signature_rejected(env, idp):
    app, http, ctx = env
    await link(ctx)
    good_key = idp.key
    await oidc_login(http, idp)  # JWKS mit k1 im Cache
    http.cookies.clear()
    idp.key = RSAKey.generate_key(2048, parameters={"kid": "k1"})
    real_handler = idp.handler

    def handler(request):  # JWKS liefert weiter den alten Schlüssel, Token ist mit fremdem Schlüssel signiert
        if request.url.path.endswith("/jwks/"):
            return httpx.Response(200, json=KeySet([good_key]).as_dict(private=False))
        return real_handler(request)

    idp.handler = handler
    app.state.oidc.client.client_kwargs["transport"] = httpx.MockTransport(handler)
    r = await oidc_login(http, idp)
    assert r.status_code == 400


async def test_key_rotation_refetches_jwks(env, idp):
    app, http, ctx = env
    await link(ctx)
    assert (await oidc_login(http, idp)).status_code == 303
    hits = idp.jwks_hits
    http.cookies.clear()
    idp.key = RSAKey.generate_key(2048, parameters={"kid": "k2", "use": "sig"})
    assert (await oidc_login(http, idp)).status_code == 303
    assert idp.jwks_hits == hits + 1


async def test_missing_id_token_rejected(env, idp):
    app, http, ctx = env
    await link(ctx)
    real = idp.handler

    def handler(request):
        response = real(request)
        if request.url.path == "/application/o/token/" and response.status_code == 200:
            return httpx.Response(200, json={"access_token": "at", "token_type": "Bearer"})
        return response

    app.state.oidc.client.client_kwargs["transport"] = httpx.MockTransport(handler)
    r = await oidc_login(http, idp)
    assert r.status_code == 400


async def test_error_from_authentik_rejected(env, idp):
    app, http, ctx = env
    r = await http.get("/auth/oidc/login")
    q = idp.authorize(r.headers["location"])
    r = await http.get("/auth/oidc/callback", params={"error": "access_denied", "state": q["state"]})
    assert r.status_code == 400


async def test_allowed_groups(make_env, idp):
    app, http, ctx = await make_env(make_config(allowed_groups=("Admins",)))
    await link(ctx)
    idp.overrides = {"groups": ["Familie"]}
    r = await oidc_login(http, idp)
    assert r.status_code == 403 and "nicht freigeschaltet" in r.text
    idp.overrides = {"groups": ["Familie", "Admins"]}
    assert (await oidc_login(http, idp)).status_code == 303


# --- Passwort-Login, Schalter, Ausfall ----------------------------------------------------------------------------

async def test_password_login_still_works_and_button_shown(env, idp):
    app, http, ctx = env
    r = await http.get("/login")
    assert r.status_code == 200
    assert 'href="/auth/oidc/login"' in r.text and "Mit Authentik anmelden" in r.text
    assert 'name="password"' in r.text
    r = await http.post("/login", data={"password": PASSWORD})
    assert r.status_code == 303
    assert "samesite=strict" in session_cookie(r).lower()
    assert (await http.get("/api/status")).status_code == 200


async def test_disabled_has_no_button_and_no_routes(make_env, idp):
    app, http, ctx = await make_env(OIDCConfig())
    r = await http.get("/login")
    assert "auth/oidc" not in r.text and "Authentik" not in r.text
    assert (await http.get("/auth/oidc/login")).status_code == 404
    assert (await http.get("/auth/oidc/callback", params={"code": "x", "state": "y"})).status_code == 404
    await http.post("/login", data={"password": PASSWORD})
    assert (await http.post("/auth/oidc/link")).status_code in (404, 405)
    r = await http.get("/einstellungen")
    assert "Mit Authentik verbinden" not in r.text
    assert idp.metadata_hits == 0


def test_incomplete_env_disables_oidc():
    cfg = OIDCConfig.from_env({"OIDC_ENABLED": "true", "OIDC_ISSUER": ISSUER})
    assert cfg.enabled is False
    cfg = OIDCConfig.from_env({"OIDC_ENABLED": "true", "OIDC_ISSUER": ISSUER.rstrip("/"), "OIDC_CLIENT_ID": "x",
                               "OIDC_SCOPES": "profile email", "OIDC_ALLOWED_GROUPS": "Admins, Familie"})
    assert cfg.enabled and cfg.issuer == ISSUER and cfg.scopes == "openid profile email"
    assert cfg.allowed_groups == ("Admins", "Familie")
    assert cfg.button_label == "Mit Authentik anmelden"
    assert not (cfg.only or cfg.rp_logout or cfg.auto_create)


def test_client_secret_file(tmp_path):
    secret = tmp_path / "secret"
    secret.write_text("aus-datei\n")
    cfg = OIDCConfig.from_env({"OIDC_ENABLED": "1", "OIDC_ISSUER": ISSUER, "OIDC_CLIENT_ID": "x",
                               "OIDC_CLIENT_SECRET": "aus-env", "OIDC_CLIENT_SECRET_FILE": str(secret)})
    assert cfg.client_secret == "aus-datei"


async def test_authentik_unreachable(make_env, idp):
    idp.reachable = False
    app, http, ctx = await make_env()  # App startet trotzdem
    await link(ctx)
    assert idp.metadata_hits == 0  # nichts beim Start geladen
    r = await http.get("/login")
    assert r.status_code == 200 and "Mit Authentik anmelden" in r.text
    r = await http.get("/auth/oidc/login")
    assert r.status_code == 200
    assert "Authentik nicht erreichbar" in r.text and 'name="password"' in r.text
    assert 'action="/login"' in r.text  # Passwortformular auf der Fehlerseite schickt an /login
    r = await http.post("/login", data={"password": PASSWORD})
    assert r.status_code == 303
    http.cookies.clear()
    # Authentik ist wieder da → nächster Versuch klappt ohne Neustart
    idp.reachable = True
    assert (await oidc_login(http, idp)).status_code == 303


async def test_oidc_only_hides_password_but_keeps_emergency_access(make_env, idp):
    app, http, ctx = await make_env(make_config(only=True))
    r = await http.get("/login")
    assert "Mit Authentik anmelden" in r.text and 'name="password"' not in r.text
    r = await http.get("/login?local=1")
    assert 'name="password"' in r.text
    r = await http.post("/login", data={"password": PASSWORD})
    assert r.status_code == 303


# --- Session gilt überall (Seiten, API, Live-Updates) ----------------------------------------------------------

async def _asgi_status(app, path: str, cookie: str) -> int:
    """Startet einen Streaming-Request direkt per ASGI und trennt nach dem ersten Datenblock."""
    messages = []
    first_body = asyncio.Event()

    async def receive():
        await first_body.wait()
        return {"type": "http.disconnect"}

    async def send(message):
        messages.append(message)
        if message["type"] in ("http.response.body",):
            first_body.set()

    scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "GET", "scheme": "http",
             "path": path, "raw_path": path.encode(), "query_string": b"", "root_path": "",
             "headers": [(b"host", b"test"), (b"cookie", cookie.encode())],
             "client": ("127.0.0.1", 1234), "server": ("test", 80), "state": {}}
    await asyncio.wait_for(app(scope, receive, send), 5)
    return next(m["status"] for m in messages if m["type"] == "http.response.start")


async def test_oidc_session_accepted_by_live_updates(env, idp):
    app, http, ctx = env
    await link(ctx)
    r = await oidc_login(http, idp)
    token = http.cookies.get("spooldesk_session")
    assert token
    assert await _asgi_status(app, "/api/events", f"spooldesk_session={token}") == 200
    assert await _asgi_status(app, "/api/events", "spooldesk_session=falsch") == 401


# --- Selbst verknüpfen, trennen, Logout ------------------------------------------------------------------------

async def test_self_link_from_settings(env, idp):
    app, http, ctx = env
    await http.post("/login", data={"password": PASSWORD})
    r = await http.get("/einstellungen")
    assert "Mit Authentik verbinden" in r.text
    r = await http.post("/auth/oidc/link")
    assert r.status_code == 302
    q = idp.authorize(r.headers["location"])
    r = await http.get("/auth/oidc/callback", params={"code": q["code"], "state": q["state"]})
    assert r.status_code == 200 and "/einstellungen?oidc=verbunden" in r.text  # Meta-Refresh-Weiterleitung
    assert [i["subject"] for i in await ctx.db.list_oidc_identities()] == [SUB]
    r = await http.get("/einstellungen?oidc=verbunden")
    assert "jetzt mit Authentik verbunden" in r.text and SUB[:12] in r.text
    # Danach klappt der Login über Authentik
    await http.post("/logout")
    http.cookies.clear()
    assert (await oidc_login(http, idp)).status_code == 303


async def test_self_link_requires_login(env, idp):
    app, http, ctx = env
    r = await http.post("/auth/oidc/link")
    assert r.status_code == 303 and r.headers["location"] == "/login"


async def test_self_link_with_expired_session_rejected(env, idp):
    app, http, ctx = env
    await http.post("/login", data={"password": PASSWORD})
    r = await http.post("/auth/oidc/link")
    q = idp.authorize(r.headers["location"])
    await ctx.db.delete_sessions_except(None)
    r = await http.get("/auth/oidc/callback", params={"code": q["code"], "state": q["state"]})
    assert r.status_code == 403
    assert await ctx.db.list_oidc_identities() == []


async def test_unlink_from_settings(env, idp):
    app, http, ctx = env
    await link(ctx)
    await http.post("/login", data={"password": PASSWORD})
    r = await http.post("/auth/oidc/unlink", data={"issuer": ISSUER, "subject": SUB})
    assert r.status_code == 303 and r.headers["location"] == "/einstellungen?oidc=getrennt"
    assert await ctx.db.list_oidc_identities() == []
    http.cookies.clear()
    assert (await oidc_login(http, idp)).status_code == 403


async def test_logout_is_local_by_default(env, idp):
    app, http, ctx = env
    await link(ctx)
    await oidc_login(http, idp)
    r = await http.post("/logout")
    assert r.status_code == 303 and r.headers["location"] == "/login"
    assert await ctx.db.fetchall("SELECT * FROM sessions WHERE method = 'oidc'") == []


async def test_rp_logout(make_env, idp):
    app, http, ctx = await make_env(make_config(rp_logout=True))
    await link(ctx)
    await oidc_login(http, idp)
    r = await http.post("/logout")
    assert r.status_code == 303
    url = urlparse(r.headers["location"])
    q = parse_qs(url.query)
    assert url.netloc == "auth.test" and url.path.endswith("/end-session/")
    assert q["post_logout_redirect_uri"] == ["http://test/login"] and q["id_token_hint"][0].count(".") == 2
    assert await ctx.db.fetchall("SELECT * FROM sessions WHERE method = 'oidc'") == []


# --- CLI und Migration ---------------------------------------------------------------------------------------------

def test_cli_link_and_unlink(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("OIDC_ISSUER", ISSUER.rstrip("/"))
    db_path = tmp_path / "cli.db"
    assert tools.main(["link-oidc", LOCAL_USER, SUB], db_path=db_path) == 0
    assert "Verknüpft" in capsys.readouterr().out
    assert tools.main(["link-oidc", LOCAL_USER, SUB], db_path=db_path) == 0
    assert "Schon verknüpft" in capsys.readouterr().out
    assert tools.main(["list-oidc"], db_path=db_path) == 0
    assert f"{LOCAL_USER}\t{SUB}\t{ISSUER}" in capsys.readouterr().out
    assert tools.main(["link-oidc", "kevin", SUB], db_path=db_path) == 1
    assert "nur das Konto" in capsys.readouterr().err
    assert tools.main(["unlink-oidc", LOCAL_USER, SUB], db_path=db_path) == 0
    assert tools.main(["unlink-oidc", LOCAL_USER, SUB], db_path=db_path) == 1
    assert tools.main(["list-oidc"], db_path=db_path) == 0
    assert "Keine Verknüpfungen" in capsys.readouterr().out


def test_cli_requires_issuer(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("OIDC_ISSUER", raising=False)
    assert tools.main(["link-oidc", LOCAL_USER, SUB], db_path=tmp_path / "cli.db") == 1
    assert tools.main(["link-oidc", LOCAL_USER, SUB, "--issuer", ISSUER], db_path=tmp_path / "cli.db") == 0


async def test_cli_link_enables_login(make_env, idp, tmp_path, monkeypatch):
    app, http, ctx = await make_env()
    monkeypatch.setenv("OIDC_ISSUER", ISSUER)
    rc = await asyncio.to_thread(tools.main, ["link-oidc", LOCAL_USER, SUB], tmp_path / "app.db")
    assert rc == 0
    assert (await oidc_login(http, idp)).status_code == 303


async def test_migration_adds_session_columns(tmp_path):
    path = tmp_path / "alt.db"
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE sessions (token_hash TEXT PRIMARY KEY, created REAL NOT NULL, last_seen REAL NOT NULL)")
    con.execute("INSERT INTO sessions VALUES ('alt', 1, 1)")
    con.commit()
    con.close()
    db = Database(path)
    await db.connect()
    try:
        row = await db.get_session("alt")
        assert row["method"] == "password" and row["id_token"] is None
        assert await db.add_oidc_identity(LOCAL_USER, ISSUER, SUB)
        assert not await db.add_oidc_identity(LOCAL_USER, ISSUER, SUB)  # Unique (issuer, subject)
    finally:
        await db.close()
