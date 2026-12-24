"""Mitgelieferte Firmware der SpoolDesk-Waage (app/firmware/, erzeugt von scripts/release.py im Firmware-Repo)."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

FIRMWARE_DIR = Path(__file__).resolve().parent / "firmware"
URL_PREFIX = "/device/firmware/"


@dataclass(frozen=True)
class Firmware:
    version: str
    file: str
    size: int
    sha256: str
    path: Path

    @property
    def url_path(self) -> str:
        return URL_PREFIX + self.file


def bundled(directory: Path | None = None) -> Firmware | None:
    """Die mitgelieferte Firmware oder None, wenn keine (vollständige) dabei ist."""
    directory = directory or FIRMWARE_DIR
    try:
        data = json.loads((directory / "manifest.json").read_text())
        fw = Firmware(str(data["version"]), Path(str(data["file"])).name, int(data["size"]), str(data["sha256"]),
                      directory / Path(str(data["file"])).name)
        return fw if fw.path.stat().st_size == fw.size else None
    except (OSError, KeyError, TypeError, ValueError):
        return None


def version_key(version: str) -> tuple[int, ...]:
    return tuple(int(n) for n in re.findall(r"\d+", version or "")[:4])


def is_newer(candidate: str, installed: str) -> bool:
    return version_key(candidate) > version_key(installed)
