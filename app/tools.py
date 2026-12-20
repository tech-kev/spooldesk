"""Admin-Befehle für die Kommandozeile (im Container: ``docker exec -u 1000 spooldesk python -m app.tools …``).

    python -m app.tools link-oidc admin <sub>      Konto mit einem Authentik-Login verknüpfen
    python -m app.tools unlink-oidc admin <sub>    Verknüpfung trennen
    python -m app.tools list-oidc                  Verknüpfungen anzeigen

Der Issuer kommt aus ``OIDC_ISSUER`` (oder ``--issuer``). SpoolDesk hat genau ein Konto: ``admin``.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import re
import sys
from datetime import datetime
from pathlib import Path

from . import config
from .db import Database
from .oidc import LOCAL_USER, canonical_issuer

AUTHENTIK_SUB = re.compile(r"^[0-9a-f]{64}$")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m app.tools", description="SpoolDesk-Admin-Befehle")
    sub = parser.add_subparsers(dest="command", required=True)
    for name, text in (("link-oidc", "Konto mit einem Authentik-Login verknüpfen"),
                       ("unlink-oidc", "Verknüpfung mit einem Authentik-Login trennen")):
        cmd = sub.add_parser(name, help=text, description=text)
        cmd.add_argument("user", help=f"SpoolDesk-Benutzername (es gibt nur „{LOCAL_USER}“)")
        cmd.add_argument("sub", help="„sub“ aus Authentik (64 Hex-Zeichen)")
        cmd.add_argument("--issuer", default=None, help="Standard: OIDC_ISSUER")
    sub.add_parser("list-oidc", help="Verknüpfungen anzeigen")
    return parser


async def _run(args: argparse.Namespace, db_path: Path) -> int:
    db = Database(db_path)
    await db.connect()
    try:
        if args.command == "list-oidc":
            rows = await db.list_oidc_identities()
            if not rows:
                print("Keine Verknüpfungen.")
            for row in rows:
                created = datetime.fromtimestamp(row["created_at"]).strftime("%d.%m.%Y %H:%M")
                print(f"{row['user_id']}\t{row['subject']}\t{row['issuer']}\t{created}")
            return 0

        if args.user != LOCAL_USER:
            print(f"Fehler: Unbekannter Benutzer „{args.user}“. SpoolDesk hat nur das Konto „{LOCAL_USER}“.",
                  file=sys.stderr)
            return 1
        issuer = canonical_issuer(args.issuer or os.environ.get("OIDC_ISSUER", ""))
        if not issuer:
            print("Fehler: Kein Issuer. OIDC_ISSUER setzen oder --issuer angeben.", file=sys.stderr)
            return 1
        subject = args.sub.strip()
        if not subject:
            print("Fehler: <sub> ist leer.", file=sys.stderr)
            return 1

        if args.command == "link-oidc":
            if not AUTHENTIK_SUB.match(subject):
                print("Hinweis: <sub> sieht nicht wie eine Authentik-ID aus (64 Hex-Zeichen). Trotzdem gespeichert.",
                      file=sys.stderr)
            existing = await db.get_oidc_identity(issuer, subject)
            if existing:
                print(f"Schon verknüpft: {existing['user_id']} ↔ {subject}")
                return 0
            await db.add_oidc_identity(LOCAL_USER, issuer, subject)
            print(f"Verknüpft: {LOCAL_USER} ↔ {subject} ({issuer})")
            return 0

        if await db.delete_oidc_identity(LOCAL_USER, issuer, subject):
            print(f"Getrennt: {LOCAL_USER} ↔ {subject}")
            return 0
        print(f"Keine Verknüpfung {LOCAL_USER} ↔ {subject} ({issuer}) gefunden.", file=sys.stderr)
        return 1
    finally:
        await db.close()


def main(argv: list[str] | None = None, db_path: Path | None = None) -> int:
    args = _parser().parse_args(argv)
    return asyncio.run(_run(args, db_path or config.DB_PATH))


if __name__ == "__main__":
    sys.exit(main())
