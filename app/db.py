"""SQLite-Speicher: Settings, Sessions, OIDC-Verknüpfungen, Verlauf und letzter bekannter Spulenstand."""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
import aiosqlite

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT
);
CREATE TABLE IF NOT EXISTS sessions (
    token_hash TEXT PRIMARY KEY,
    created    REAL NOT NULL,
    last_seen  REAL NOT NULL,
    method     TEXT NOT NULL DEFAULT 'password',  -- password | oidc
    id_token   TEXT                               -- nur bei OIDC_RP_LOGOUT (id_token_hint)
);
CREATE TABLE IF NOT EXISTS oidc_identities (
    user_id    TEXT NOT NULL,          -- lokales Konto (SpoolDesk hat nur eins: "admin")
    issuer     TEXT NOT NULL,          -- immer mit abschließendem Slash
    subject    TEXT NOT NULL,          -- "sub" aus dem ID-Token (Authentik: gehashte User-ID)
    created_at REAL NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_oidc_identity ON oidc_identities(issuer, subject);
CREATE TABLE IF NOT EXISTS history (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    ts        REAL NOT NULL,
    kind      TEXT NOT NULL,          -- spool | scale | spoolman | telegram | inventory | stock | reorder | unpack
    action    TEXT NOT NULL,          -- added | updated | deleted | resync | tag_read | tag_write_ok | ...
    spool_id  INTEGER,
    number    TEXT,
    label     TEXT,
    source    TEXT NOT NULL,          -- scale | tool | other | system
    diff      TEXT,
    message   TEXT,
    filament_id INTEGER                -- Sorte bei Bestand/Nachkauf-Ereignissen
);
CREATE INDEX IF NOT EXISTS idx_history_ts ON history(ts);
CREATE INDEX IF NOT EXISTS idx_history_spool ON history(spool_id, ts);
CREATE TABLE IF NOT EXISTS spool_snapshot (
    spool_id INTEGER PRIMARY KEY,
    data     TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS inventory (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    started    REAL NOT NULL,
    finished   REAL,
    status     TEXT NOT NULL,              -- active | applied | aborted
    phase      TEXT NOT NULL DEFAULT 'capture',  -- capture | evaluate | result
    bag_weight REAL,
    threshold  REAL,
    report     TEXT
);
CREATE TABLE IF NOT EXISTS inventory_item (
    inventory_id       INTEGER NOT NULL,
    spool_id           INTEGER NOT NULL,
    before             TEXT NOT NULL,      -- JSON, eingefrorener Stand bei Start
    state              TEXT NOT NULL DEFAULT 'open',  -- open | weighed | confirmed
    measured_remaining REAL,               -- Rohwert nach FilaMan/Spoolman measure
    measured_at        REAL,
    method             TEXT,               -- scale | direct | manual
    choice             TEXT,               -- minus_bag | raw | before (NULL = Default)
    initial_was_reset  INTEGER NOT NULL DEFAULT 0,
    changed_elsewhere  INTEGER NOT NULL DEFAULT 0,
    archive            INTEGER NOT NULL DEFAULT 1,  -- fehlende Spule beim Übernehmen archivieren
    updated            REAL,
    apply_status       TEXT,               -- ok | error
    apply_error        TEXT,
    PRIMARY KEY (inventory_id, spool_id)
);
CREATE TABLE IF NOT EXISTS inventory_event (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    inventory_id INTEGER NOT NULL,
    ts           REAL NOT NULL,
    kind         TEXT NOT NULL,            -- empty_tag | unknown_tag | archived_spool | unknown_spool
    sm_id        TEXT,
    label        TEXT
);
CREATE TABLE IF NOT EXISTS telegram_prompt (
    token      TEXT PRIMARY KEY,          -- zufälliges Token in callback_data
    spool_id   INTEGER NOT NULL,
    chat_id    TEXT NOT NULL,
    message_id INTEGER,
    weight     REAL,                      -- Restgewicht bei der Messung
    text       TEXT,                      -- gesendeter Fragetext (für editMessageText)
    created    REAL NOT NULL,
    status     TEXT NOT NULL DEFAULT 'open',  -- open | done | expired | replaced
    result     TEXT,                      -- keep_reel | gone | not_empty | unpacked | not_unpacked | skipped:<grund>
    updated    REAL,
    kind       TEXT NOT NULL DEFAULT 'empty',  -- empty (Leer-Frage) | unpack (Auspack-Frage)
    weight_before REAL                    -- Restgewicht vor der Messung (Auspack-Frage)
);
CREATE INDEX IF NOT EXISTS idx_telegram_prompt_spool ON telegram_prompt(spool_id, status);
CREATE TABLE IF NOT EXISTS reorder (
    filament_id    INTEGER PRIMARY KEY,
    status         TEXT NOT NULL DEFAULT 'ok',  -- ok | low | ordered
    notified_at    REAL,                  -- letzte Nachkauf-Meldung per Telegram
    ordered_at     REAL,
    telegram_token TEXT,                  -- Token der offenen Nachkauf-Meldung (NULL = keine offen)
    chat_id        TEXT,
    message_id     INTEGER,
    text           TEXT,
    prompt_created REAL,
    snoozed        INTEGER NOT NULL DEFAULT 0,  -- "Später": beim nächsten Wiegen erneut melden
    updated        REAL
);
CREATE TABLE IF NOT EXISTS scale_tag (
    uid      TEXT PRIMARY KEY,            -- Tag-UID wie in Spoolman (extra.nfc_id)
    spool_id INTEGER NOT NULL,            -- Spule, zu der der Tag zuletzt gehörte (auch archiviert)
    updated  REAL NOT NULL
);
"""

# Spalten, die nach der ersten Version dazugekommen sind: (Tabelle, Spalte, Definition)
MIGRATIONS = (
    ("telegram_prompt", "kind", "TEXT NOT NULL DEFAULT 'empty'"),
    ("telegram_prompt", "weight_before", "REAL"),
    ("history", "filament_id", "INTEGER"),
    ("sessions", "method", "TEXT NOT NULL DEFAULT 'password'"),
    ("sessions", "id_token", "TEXT"),
)


class Database:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._conn: aiosqlite.Connection | None = None
        self._lock = asyncio.Lock()

    async def connect(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = await aiosqlite.connect(self.path)
        self._conn.row_factory = aiosqlite.Row
        await self._conn.execute("PRAGMA journal_mode=WAL")
        # Im WAL-Modus ist NORMAL sicher gegen Korruption; ohne fsync pro Commit (auf mergerfs/HDD sonst ~1 s je Commit)
        await self._conn.execute("PRAGMA synchronous=NORMAL")
        await self._conn.executescript(SCHEMA)
        await self._migrate()
        await self._conn.commit()

    async def _migrate(self) -> None:
        """Fehlende Spalten in bestehenden Datenbanken ergänzen (SQLite: ALTER TABLE … ADD COLUMN)."""
        for table, column, definition in MIGRATIONS:
            async with self._conn.execute(f"PRAGMA table_info({table})") as cur:
                columns = {row[1] for row in await cur.fetchall()}
            if column not in columns:
                await self._conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
        await self._conn.execute("CREATE INDEX IF NOT EXISTS idx_history_filament ON history(filament_id, ts)")

    async def close(self) -> None:
        if self._conn:
            await self._conn.close()
            self._conn = None

    @property
    def conn(self) -> aiosqlite.Connection:
        assert self._conn is not None, "Datenbank nicht verbunden"
        return self._conn

    async def execute(self, sql: str, params: tuple | list = ()) -> int:
        async with self._lock:
            cur = await self.conn.execute(sql, params)
            await self.conn.commit()
            return cur.lastrowid or cur.rowcount

    async def executemany(self, sql: str, rows: list[tuple]) -> None:
        async with self._lock:
            await self.conn.executemany(sql, rows)
            await self.conn.commit()

    async def fetchall(self, sql: str, params: tuple | list = ()) -> list[dict]:
        async with self.conn.execute(sql, params) as cur:
            return [dict(row) for row in await cur.fetchall()]

    async def fetchone(self, sql: str, params: tuple | list = ()) -> dict | None:
        async with self.conn.execute(sql, params) as cur:
            row = await cur.fetchone()
            return dict(row) if row else None

    # --- Settings ---------------------------------------------------------
    async def all_settings(self) -> dict[str, str]:
        rows = await self.fetchall("SELECT key, value FROM settings")
        return {r["key"]: r["value"] for r in rows if r["value"] is not None}

    async def set_setting(self, key: str, value: str | None) -> None:
        if value is None:
            await self.execute("DELETE FROM settings WHERE key = ?", (key,))
        else:
            await self.execute(
                "INSERT INTO settings(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, value),
            )

    # --- Sessions ---------------------------------------------------------
    async def add_session(self, token_hash: str, method: str = "password", id_token: str | None = None) -> None:
        now = time.time()
        await self.execute("INSERT INTO sessions(token_hash, created, last_seen, method, id_token) VALUES(?, ?, ?, ?, ?)",
                           (token_hash, now, now, method, id_token))

    async def get_session(self, token_hash: str) -> dict | None:
        return await self.fetchone("SELECT * FROM sessions WHERE token_hash = ?", (token_hash,))

    async def touch_session(self, token_hash: str) -> None:
        await self.execute("UPDATE sessions SET last_seen = ? WHERE token_hash = ?", (time.time(), token_hash))

    async def delete_session(self, token_hash: str) -> None:
        await self.execute("DELETE FROM sessions WHERE token_hash = ?", (token_hash,))

    async def delete_sessions_except(self, token_hash: str | None) -> None:
        await self.execute("DELETE FROM sessions WHERE token_hash != ?", (token_hash or "",))

    async def prune_sessions(self, max_age: float) -> None:
        await self.execute("DELETE FROM sessions WHERE last_seen < ?", (time.time() - max_age,))

    # --- OIDC-Verknüpfungen ---------------------------------------------------
    async def get_oidc_identity(self, issuer: str, subject: str) -> dict | None:
        return await self.fetchone("SELECT * FROM oidc_identities WHERE issuer = ? AND subject = ?", (issuer, subject))

    async def list_oidc_identities(self, user_id: str | None = None) -> list[dict]:
        if user_id is None:
            return await self.fetchall("SELECT * FROM oidc_identities ORDER BY created_at")
        return await self.fetchall("SELECT * FROM oidc_identities WHERE user_id = ? ORDER BY created_at", (user_id,))

    async def add_oidc_identity(self, user_id: str, issuer: str, subject: str) -> bool:
        """False, wenn (issuer, subject) schon verknüpft ist."""
        async with self._lock:
            cur = await self.conn.execute(
                "INSERT OR IGNORE INTO oidc_identities(user_id, issuer, subject, created_at) VALUES(?, ?, ?, ?)",
                (user_id, issuer, subject, time.time()))
            await self.conn.commit()
            return cur.rowcount == 1

    async def delete_oidc_identity(self, user_id: str, issuer: str, subject: str) -> bool:
        async with self._lock:
            cur = await self.conn.execute(
                "DELETE FROM oidc_identities WHERE user_id = ? AND issuer = ? AND subject = ?", (user_id, issuer, subject))
            await self.conn.commit()
            return cur.rowcount > 0

    # --- Snapshots ----------------------------------------------------------
    async def load_snapshots(self) -> dict[int, dict]:
        rows = await self.fetchall("SELECT spool_id, data FROM spool_snapshot")
        return {r["spool_id"]: json.loads(r["data"]) for r in rows}

    async def save_snapshot(self, spool_id: int, data: dict | None) -> None:
        if data is None:
            await self.execute("DELETE FROM spool_snapshot WHERE spool_id = ?", (spool_id,))
        else:
            await self.execute(
                "INSERT INTO spool_snapshot(spool_id, data) VALUES(?, ?) "
                "ON CONFLICT(spool_id) DO UPDATE SET data = excluded.data",
                (spool_id, json.dumps(data)),
            )

    async def replace_snapshots(self, spools: dict[int, dict]) -> None:
        async with self._lock:
            await self.conn.execute("DELETE FROM spool_snapshot")
            await self.conn.executemany(
                "INSERT INTO spool_snapshot(spool_id, data) VALUES(?, ?)",
                [(sid, json.dumps(data)) for sid, data in spools.items()],
            )
            await self.conn.commit()

    # --- History ------------------------------------------------------------
    async def add_history(self, *, kind: str, action: str, source: str, spool_id: int | None = None,
                          number: str | None = None, label: str | None = None, diff: dict | None = None,
                          message: str | None = None, ts: float | None = None,
                          filament_id: int | None = None) -> dict:
        entry = {
            "ts": ts or time.time(),
            "kind": kind,
            "action": action,
            "spool_id": spool_id,
            "number": number,
            "label": label,
            "source": source,
            "diff": diff,
            "message": message,
            "filament_id": filament_id,
        }
        entry["id"] = await self.execute(
            "INSERT INTO history(ts, kind, action, spool_id, number, label, source, diff, message, filament_id) "
            "VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (entry["ts"], kind, action, spool_id, number, label, source,
             json.dumps(diff) if diff is not None else None, message, filament_id),
        )
        return entry

    async def query_history(self, *, spool_id: int | None = None, source: str | None = None,
                            kind: str | None = None, since: float | None = None, until: float | None = None,
                            number: str | None = None, limit: int = 100, offset: int = 0,
                            filament_id: int | None = None) -> list[dict]:
        where, params = [], []
        if filament_id is not None:
            where.append("filament_id = ?")
            params.append(filament_id)
        if spool_id is not None:
            where.append("spool_id = ?")
            params.append(spool_id)
        if number:
            where.append("number = ?")
            params.append(number)
        if source:
            where.append("source = ?")
            params.append(source)
        if kind:
            where.append("kind = ?")
            params.append(kind)
        if since is not None:
            where.append("ts >= ?")
            params.append(since)
        if until is not None:
            where.append("ts <= ?")
            params.append(until)
        sql = "SELECT * FROM history"
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY ts DESC, id DESC LIMIT ? OFFSET ?"
        params += [max(1, min(limit, 500)), max(0, offset)]
        rows = await self.fetchall(sql, params)
        for row in rows:
            row["diff"] = json.loads(row["diff"]) if row["diff"] else None
        return rows

    async def archived_since(self, spool_ids: list[int]) -> dict[int, float]:
        """Zeitpunkt der letzten Archivierung je Spule laut Verlauf (fehlt, wenn nichts protokolliert ist)."""
        if not spool_ids:
            return {}
        marks = ",".join("?" * len(spool_ids))
        rows = await self.fetchall(
            f"SELECT spool_id, ts, diff FROM history WHERE kind = 'spool' AND spool_id IN ({marks}) "
            "AND diff LIKE '%\"archived\"%' ORDER BY ts", list(spool_ids))
        since: dict[int, float] = {}
        for row in rows:
            try:
                change = (json.loads(row["diff"]).get("fields") or {}).get("archived")
            except (TypeError, ValueError):
                continue
            if isinstance(change, list) and len(change) == 2 and change[1] is True:
                since[row["spool_id"]] = row["ts"]
        return since

    async def clear_history(self) -> None:
        await self.execute("DELETE FROM history")
