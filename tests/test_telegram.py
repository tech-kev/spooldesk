"""Telegram: Fragen nur bei Waagen-Messungen, Schwelle, Inventur, Ersetzen, Antworten, Sicherheit, 409."""

import asyncio
import json
import logging

import httpx
import pytest

from app import logic
from app.services.backoff import Backoff
from app.services.telegram import PROMPT_TTL_S, TelegramService
from app.settings import Settings

TOKEN = "123456789:AAEsecretTOKENvalue_abc-xyz0123456789"
CHAT = "4711"


class FakeTelegram:
    """Bot-API mit httpx.MockTransport. getUpdates wartet kurz auf eingereihte Updates (Long Polling)."""

    def __init__(self, token: str = TOKEN) -> None:
        self.token = token
        self.calls: list[tuple[str, dict]] = []
        self.updates: asyncio.Queue = asyncio.Queue()
        self.message_id = 100
        self.get_updates_status = 200

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle)

    def sent(self, method: str) -> list[dict]:
        return [p for m, p in self.calls if m == method]

    async def handle(self, request: httpx.Request) -> httpx.Response:
        _, bot, method = request.url.path.split("/")
        if bot != f"bot{self.token}":
            return httpx.Response(401, json={"ok": False, "error_code": 401, "description": "Unauthorized"})
        payload = json.loads(request.content or b"{}")
        self.calls.append((method, payload))

        def ok(result):
            return httpx.Response(200, json={"ok": True, "result": result})

        if method == "getMe":
            return ok({"id": 1, "is_bot": True, "username": "spool_test_bot"})
        if method == "sendMessage":
            self.message_id += 1
            return ok({"message_id": self.message_id, "chat": {"id": int(payload["chat_id"])}, "text": payload["text"]})
        if method == "editMessageText":
            return ok({"message_id": payload["message_id"], "text": payload["text"]})
        if method == "answerCallbackQuery":
            return ok(True)
        if method == "getUpdates":
            if self.get_updates_status == 409:
                return httpx.Response(409, json={"ok": False, "error_code": 409, "description": (
                    "Conflict: terminated by other getUpdates request; make sure that only one bot instance is running")})
            try:
                update = await asyncio.wait_for(self.updates.get(), 0.05)
            except asyncio.TimeoutError:
                return ok([])
            return ok([update])
        return httpx.Response(404, json={"ok": False, "description": "Not Found"})


class FakeInventory:
    def __init__(self, active=None):
        self.active = active


@pytest.fixture
def tg():
    return FakeTelegram()


async def make_tg(env, tg, *, inventory=None, clock=None, threshold="10"):
    settings = Settings(env.db)
    await settings.load()
    await settings.update({"telegram_bot_token": tg.token, "telegram_chat_id": CHAT, "telegram_enabled": "1",
                           "empty_threshold_g": threshold})
    kwargs = {"clock": clock} if clock else {}
    svc = TelegramService(settings, env.db, env.bus, env.client, inventory, transport=tg.transport(),
                          backoff=Backoff(initial=0.05, maximum=0.1), poll_timeout=0, **kwargs)
    env.watcher.add_measurement_listener(svc.on_measurement)
    return svc


async def weigh(env, svc, spool_id, remaining, *, scale=True):
    if scale:
        env.tracker.note_scale_read(spool_id)
    s = env.fake.spools[spool_id]
    env.fake.patch(spool_id, {"remaining_weight": remaining, "used_weight": s["initial_weight"] - remaining})
    await env.settle()
    await svc.drain()


def seed(env, **kw):
    f = env.fake.add_filament("PLA Basic Jade White", "PLA")
    s = env.fake.add_spool(f["id"], location="12", extra={"nfc_id": '"uid"'}, remaining=300.0, **kw)
    return s


async def prompts(env, status=None):
    sql = "SELECT * FROM telegram_prompt" + (" WHERE status = ?" if status else "") + " ORDER BY created, rowid"
    return await env.db.fetchall(sql, (status,) if status else ())


def callback(data, *, chat=CHAT, message_id=101, update_id=1):
    return {"update_id": update_id, "callback_query": {"id": f"cb{update_id}", "from": {"id": 9},
                                                        "message": {"message_id": message_id, "chat": {"id": int(chat)}},
                                                        "data": data}}


async def prepare(env):
    await env.client.ensure_bool_field("leerspule", "Leerspule")
    await env.watcher.resync()


# ---------------------------------------------------------------------------
# Wann eine Frage kommt
# ---------------------------------------------------------------------------

async def test_only_scale_measurements_below_threshold_ask(env, tg):
    s = seed(env)
    other = env.fake.add_spool(s["filament"]["id"], location="13", remaining=300.0)
    await prepare(env)
    svc = await make_tg(env, tg)

    await weigh(env, svc, other["id"], 5.0, scale=False)              # Andere (z. B. Drucker) → keine Frage
    await env.client.update_spool(s["id"], fields={"remaining_weight": 4.0})  # Tool → keine Frage
    await env.settle()
    await svc.drain()
    assert tg.sent("sendMessage") == []

    await weigh(env, svc, s["id"], 15.0)                               # Waage, aber über der Schwelle
    assert tg.sent("sendMessage") == []
    await weigh(env, svc, s["id"], 7.0)                                # Waage, unter der Schwelle
    sent = tg.sent("sendMessage")
    assert len(sent) == 1
    assert sent[0]["chat_id"] == CHAT
    assert sent[0]["text"] == "Spule #12 · Bambu Lab PLA Basic Jade White · noch 7 g (Schwelle 10 g). Komplett leer?"
    buttons = [b[0] for b in sent[0]["reply_markup"]["inline_keyboard"]]
    assert [b["text"] for b in buttons] == ["Leer – Leerspule behalten", "Leer – Spule weg", "Noch nicht leer"]
    for b in buttons:
        assert len(b["callback_data"].encode()) <= 64 and str(s["id"]) not in b["callback_data"].split(":")[1]
    rows = await prompts(env, "open")
    assert len(rows) == 1 and rows[0]["spool_id"] == s["id"] and rows[0]["message_id"] == 101
    assert rows[0]["weight"] == 7.0
    assert buttons[0]["callback_data"] == f"{rows[0]['token']}:k"


async def test_late_claimed_scale_measurement_asks_once(env, tg):
    s = seed(env)
    await prepare(env)
    svc = await make_tg(env, tg)
    await weigh(env, svc, s["id"], 6.0, scale=False)    # Gewicht kommt vor der Tag-Meldung → erst "Andere"
    assert tg.sent("sendMessage") == []
    assert await env.watcher.claim_for_scale(s["id"]) is True
    await svc.drain()
    assert len(tg.sent("sendMessage")) == 1
    assert await env.watcher.claim_for_scale(s["id"]) is False   # nicht doppelt
    env.tracker.note_scale_read(s["id"])
    await svc.drain()
    assert len(tg.sent("sendMessage")) == 1


async def test_threshold_setting_and_disabled(env, tg):
    s = seed(env)
    await prepare(env)
    svc = await make_tg(env, tg, threshold="20")
    await weigh(env, svc, s["id"], 15.0)
    assert len(tg.sent("sendMessage")) == 1 and "(Schwelle 20 g)" in tg.sent("sendMessage")[0]["text"]
    await svc.settings.update({"telegram_enabled": "0"})
    await weigh(env, svc, s["id"], 14.0)
    assert len(tg.sent("sendMessage")) == 1


async def test_no_question_during_inventory(env, tg):
    s = seed(env)
    await prepare(env)
    inventory = FakeInventory(active={"id": 1})
    svc = await make_tg(env, tg, inventory=inventory)
    await weigh(env, svc, s["id"], 5.0)
    assert tg.sent("sendMessage") == []
    inventory.active = None
    await weigh(env, svc, s["id"], 4.0)
    assert len(tg.sent("sendMessage")) == 1


async def test_new_measurement_replaces_open_question(env, tg):
    s = seed(env)
    await prepare(env)
    svc = await make_tg(env, tg)
    await weigh(env, svc, s["id"], 7.0)
    first = (await prompts(env, "open"))[0]
    await weigh(env, svc, s["id"], 6.0)
    rows = await prompts(env)
    assert [r["status"] for r in rows] == ["replaced", "open"]
    edit = tg.sent("editMessageText")[-1]
    assert edit["message_id"] == first["message_id"] and "Ersetzt durch neue Messung (6 g)" in edit["text"]
    assert "reply_markup" not in edit  # Buttons weg
    await weigh(env, svc, s["id"], 300.0)  # wieder schwer → alte Frage ersetzt, keine neue
    assert [r["status"] for r in await prompts(env)] == ["replaced", "replaced"]
    assert len(tg.sent("sendMessage")) == 2


# ---------------------------------------------------------------------------
# Antworten
# ---------------------------------------------------------------------------

async def test_keep_reel_answer_archives_with_telegram_source(env, tg):
    s = seed(env)
    await prepare(env)
    svc = await make_tg(env, tg)
    await weigh(env, svc, s["id"], 7.0)
    row = (await prompts(env, "open"))[0]

    await svc.handle_update(callback(f"{row['token']}:k"))
    await env.settle()
    stored = env.fake.spools[s["id"]]
    assert stored["archived"] is True and stored["extra"]["leerspule"] == "true" and logic.nfc_id(stored) == ""
    edit = tg.sent("editMessageText")[-1]
    assert edit["text"].endswith("✓ Archiviert – Nr. 12 ist jetzt Leerspule (Standard), nur für Refill")
    assert tg.sent("answerCallbackQuery")[-1] == {"callback_query_id": "cb1", "text": "Archiviert"}
    assert (await prompts(env))[0]["status"] == "done" and (await prompts(env))[0]["result"] == "keep_reel"
    spool_rows = await env.db.query_history(spool_id=s["id"], kind="spool")
    archived_row = next(r for r in spool_rows if "archived" in (r["diff"] or {}).get("fields", {}))
    assert archived_row["source"] == logic.SOURCE_TELEGRAM
    assert {r["action"] for r in await env.db.query_history(kind="telegram")} == {"prompt_sent", "answered"}

    # gleicher Button nochmal → schon erledigt, nichts passiert
    await svc.handle_update(callback(f"{row['token']}:w", update_id=2))
    assert tg.sent("answerCallbackQuery")[-1]["text"] == "Diese Frage ist schon erledigt"


async def test_gone_answer_frees_number(env, tg):
    s = seed(env)
    await prepare(env)
    svc = await make_tg(env, tg)
    await weigh(env, svc, s["id"], 3.0)
    row = (await prompts(env, "open"))[0]
    await svc.handle_update(callback(f"{row['token']}:w"))
    stored = env.fake.spools[s["id"]]
    assert stored["archived"] is True and stored["extra"].get("leerspule") != "true"
    assert tg.sent("editMessageText")[-1]["text"].endswith("✓ Archiviert – Nr. 12 ist frei")


async def test_not_empty_closes_and_asks_again_next_time(env, tg):
    s = seed(env)
    await prepare(env)
    svc = await make_tg(env, tg)
    await weigh(env, svc, s["id"], 8.0)
    row = (await prompts(env, "open"))[0]
    await svc.handle_update(callback(f"{row['token']}:n"))
    assert env.fake.spools[s["id"]]["archived"] is False
    assert (await prompts(env))[0]["result"] == "not_empty"
    assert "frage ich wieder" in tg.sent("editMessageText")[-1]["text"]
    await weigh(env, svc, s["id"], 7.5)
    assert len(tg.sent("sendMessage")) == 2


async def test_state_is_rechecked_before_archiving(env, tg):
    s = seed(env)
    await prepare(env)
    svc = await make_tg(env, tg)
    await weigh(env, svc, s["id"], 7.0)
    row = (await prompts(env, "open"))[0]
    env.fake.spools[s["id"]]["remaining_weight"] = 85.0   # inzwischen anders (z. B. Spoolman-UI), ohne Event
    await svc.handle_update(callback(f"{row['token']}:k"))
    assert env.fake.spools[s["id"]]["archived"] is False
    assert tg.sent("editMessageText")[-1]["text"].endswith("Inzwischen 85 g – nicht archiviert.")
    assert (await prompts(env))[0]["result"] == "skipped:weight"

    await weigh(env, svc, s["id"], 6.0)
    row = (await prompts(env, "open"))[0]
    env.fake.spools[s["id"]]["archived"] = True
    await svc.handle_update(callback(f"{row['token']}:w", update_id=3))
    assert "bereits archiviert" in tg.sent("editMessageText")[-1]["text"]


async def test_wrong_chat_unknown_and_expired_tokens(env, tg, caplog):
    s = seed(env)
    await prepare(env)
    now = [1_000_000.0]
    svc = await make_tg(env, tg, clock=lambda: now[0])
    await weigh(env, svc, s["id"], 7.0)
    row = (await prompts(env, "open"))[0]

    with caplog.at_level(logging.WARNING):
        await svc.handle_update(callback(f"{row['token']}:w", chat="999"))
    assert env.fake.spools[s["id"]]["archived"] is False
    assert "fremdem Chat 999" in caplog.text
    assert tg.sent("answerCallbackQuery")[-1] == {"callback_query_id": "cb1"}   # trotzdem beantwortet
    assert (await prompts(env))[0]["status"] == "open"

    await svc.handle_update(callback("unbekannt:w", update_id=2))
    await svc.handle_update(callback(f"{row['token']}:x", update_id=3))
    assert [a["text"] for a in tg.sent("answerCallbackQuery")[-2:]] == ["Unbekannte Frage", "Unbekannte Frage"]

    now[0] += PROMPT_TTL_S + 60
    await svc.handle_update(callback(f"{row['token']}:w", update_id=4))
    assert env.fake.spools[s["id"]]["archived"] is False
    assert (await prompts(env))[0]["status"] == "expired"
    assert "abgelaufen" in tg.sent("editMessageText")[-1]["text"]


async def test_spool_without_number_has_no_keep_button(env, tg):
    f = env.fake.add_filament()
    s = env.fake.add_spool(f["id"], remaining=300.0)
    await prepare(env)
    svc = await make_tg(env, tg)
    await weigh(env, svc, s["id"], 2.0)
    sent = tg.sent("sendMessage")[0]
    assert sent["text"].startswith(f"Spule ohne Nummer (ID {s['id']})")
    assert [b[0]["text"] for b in sent["reply_markup"]["inline_keyboard"]] == ["Leer – Spule weg", "Noch nicht leer"]


# ---------------------------------------------------------------------------
# Polling, Status, Sicherheit
# ---------------------------------------------------------------------------

async def wait_for(predicate, timeout=3.0):
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while not predicate():
        if loop.time() > end:
            raise AssertionError("Bedingung nicht erfüllt")
        await asyncio.sleep(0.02)


async def test_polling_processes_callbacks_and_stores_offset(env, tg):
    s = seed(env)
    await prepare(env)
    svc = await make_tg(env, tg)
    await weigh(env, svc, s["id"], 7.0)
    row = (await prompts(env, "open"))[0]
    await svc.start()
    try:
        await wait_for(lambda: svc.state == "online")
        assert svc.bot == "spool_test_bot"
        polls = tg.sent("getUpdates")
        assert polls[0]["allowed_updates"] == ["callback_query"] and "offset" not in polls[0]
        await tg.updates.put(callback(f"{row['token']}:w", update_id=41))
        await wait_for(lambda: env.fake.spools[s["id"]]["archived"] is True)
        await wait_for(lambda: svc.settings.get("telegram_offset") == "42")
        await wait_for(lambda: tg.sent("getUpdates")[-1].get("offset") == 42)
    finally:
        await svc.stop()


async def test_conflict_409_sets_status_without_log_spam(env, tg, caplog):
    svc = await make_tg(env, tg)
    tg.get_updates_status = 409
    with caplog.at_level(logging.DEBUG, logger="app.services.telegram"):
        await svc.start()
        try:
            await wait_for(lambda: len(tg.sent("getUpdates")) >= 4)
        finally:
            await svc.stop()
    assert svc.state == "error"
    assert svc.error.startswith("Anderer Poller oder Webhook aktiv (HTTP 409)")
    warnings = [r for r in caplog.records if r.levelno >= logging.WARNING and r.name == "app.services.telegram"]
    assert len(warnings) == 1
    assert svc.status()["retry_in"] is not None


async def test_disabled_or_without_token_stops(env, tg):
    svc = await make_tg(env, tg)
    await svc.settings.update({"telegram_enabled": "0"})
    await svc.run()
    assert svc.state == "off" and tg.calls == []
    await svc.settings.update({"telegram_enabled": "1", "telegram_bot_token": None})
    await svc.run()
    assert svc.state == "off" and svc.error == "Kein Bot-Token gespeichert"


async def test_token_never_logged_or_exposed(env, tg, caplog):
    svc = await make_tg(env, tg)
    with caplog.at_level(logging.DEBUG):
        logging.getLogger("httpx").setLevel(logging.DEBUG)
        logging.getLogger("httpcore").setLevel(logging.DEBUG)
        try:
            assert (await svc.send_test())["ok"] is True
            await svc.settings.update({"telegram_bot_token": TOKEN + "falsch"})
            result = await svc.send_test()
        finally:
            logging.getLogger("httpx").setLevel(logging.WARNING)
            logging.getLogger("httpcore").setLevel(logging.WARNING)
    assert result == {"ok": False, "error": "Bot-Token ungültig (HTTP 401)"}
    assert "api.telegram.org/bot<token>/getMe" in caplog.text   # httpx hat die URL geloggt – maskiert
    assert "AAEsecret" not in caplog.text and "123456789:" not in caplog.text
    assert "AAEsecret" not in json.dumps(svc.status()) and "AAEsecret" not in json.dumps(svc.settings.public_view())


async def test_network_error_message_has_no_token(env, tg):
    def boom(request):
        raise httpx.ConnectError(f"cannot connect to {request.url}")

    svc = await make_tg(env, tg)
    svc._transport = httpx.MockTransport(boom)
    result = await svc.send_test()
    assert result["ok"] is False and "AAEsecret" not in result["error"]
    assert result["error"] == "Telegram nicht erreichbar (ConnectError)"


def test_mask_secrets():
    from app.logging_setup import mask_secrets
    url = f"POST https://api.telegram.org/bot{TOKEN}/getUpdates"
    assert mask_secrets(url) == "POST https://api.telegram.org/bot<token>/getUpdates"
    assert mask_secrets(f"('telegram_bot_token', '{TOKEN}')") == "('telegram_bot_token', '<token>')"
    assert mask_secrets("Spule 12:30 Uhr, 1000 g") == "Spule 12:30 Uhr, 1000 g"


from tests.test_reels import app_env  # noqa: E402,F401  (Fixture)


async def test_settings_api_telegram_fields(app_env):
    http, fake, ctx = app_env
    r = await http.put("/api/settings", json={"telegram_enabled": True, "empty_threshold_g": 12.5,
                                             "telegram_chat_id": " 4711 "})
    body = r.json()
    assert body["telegram_enabled"] is True and body["empty_threshold_g"] == 12.5 and body["telegram_chat_id"] == "4711"
    assert (await http.put("/api/settings", json={"empty_threshold_g": -1})).status_code == 422
    r = await http.post("/api/settings/secret", json={"key": "telegram_bot_token", "value": TOKEN})
    assert r.json()["secrets"]["telegram_bot_token"] is True and TOKEN not in r.text
    assert TOKEN not in (await http.get("/api/settings")).text
    assert TOKEN not in (await http.get("/api/status")).text
    r = await http.put("/api/settings", json={"telegram_enabled": False})
    assert r.json()["telegram_enabled"] is False
