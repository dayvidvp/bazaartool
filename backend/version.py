"""Versie, buildnummer en changelog van Bazaar Helper.

``__version__`` is de enige bron van waarheid voor de versie (SemVer). Het
buildnummer is de korte git-commit-hash van de checkout; zonder git valt het
terug op ``onbekend``. De changelog staat in ``CHANGELOG.md`` (NL) en
``CHANGELOG.en.md`` (EN) in Keep a Changelog-stijl en wordt hier geparst.
"""

from __future__ import annotations

import re
import subprocess
import sys
from functools import lru_cache
from pathlib import Path
from typing import Any

__version__ = "0.11.1"

BASE_DIR = Path(__file__).resolve().parent.parent
UNKNOWN_BUILD = "onbekend"

_VERSION_RE = re.compile(r"^##\s*\[?([^\]\s]+)\]?\s*(?:[-–—]\s*(.+?))?\s*$")
_SECTION_RE = re.compile(r"^###\s+(.+?)\s*$")
_ITEM_RE = re.compile(r"^\s*[-*]\s+(.+?)\s*$")


@lru_cache(maxsize=1)
def get_build() -> str:
    """Korte git-commit-hash van de checkout, of ``onbekend``."""
    kwargs: dict[str, Any] = {}
    if sys.platform == "win32":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        out = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=str(BASE_DIR),
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
            **kwargs,
        )
    except (OSError, subprocess.SubprocessError):
        return UNKNOWN_BUILD
    build = out.stdout.strip()
    return build if out.returncode == 0 and build else UNKNOWN_BUILD


def parse_changelog(text: str) -> list[dict[str, Any]]:
    """Parse Keep a Changelog-markdown naar een lijst versies (nieuwste eerst).

    Elke versie: ``{"version", "date", "sections": [{"title", "items": [...]}]}``.
    Vervolgregels van een bullet (ingesprongen) worden aan dat item toegevoegd.
    Een ``## [Unreleased]``-sectie wordt overgeslagen.
    """
    releases: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    section: dict[str, Any] | None = None
    for raw in text.splitlines():
        line = raw.rstrip()
        if not line.strip():
            continue
        m = _VERSION_RE.match(line)
        if m and not line.startswith("###"):
            if m.group(1).lower() == "unreleased":
                current = None
                section = None
                continue
            current = {"version": m.group(1), "date": (m.group(2) or "").strip(), "sections": []}
            releases.append(current)
            section = None
            continue
        if current is None:
            continue
        m = _SECTION_RE.match(line)
        if m:
            section = {"title": m.group(1), "items": []}
            current["sections"].append(section)
            continue
        m = _ITEM_RE.match(line)
        if m and (raw.startswith("-") or raw.startswith("*")):
            if section is None:
                section = {"title": "", "items": []}
                current["sections"].append(section)
            section["items"].append(m.group(1))
        elif section is not None and section["items"] and raw[:1].isspace():
            section["items"][-1] += " " + line.strip()
    return releases


def changelog_path(lang: str = "nl") -> Path:
    if lang == "en":
        en = BASE_DIR / "CHANGELOG.en.md"
        if en.exists():
            return en
    return BASE_DIR / "CHANGELOG.md"


def load_changelog(lang: str = "nl") -> list[dict[str, Any]]:
    try:
        text = changelog_path(lang).read_text(encoding="utf-8")
    except OSError:
        return []
    return parse_changelog(text)


def version_info(lang: str = "nl", limit: int | None = None) -> dict[str, Any]:
    """Versie, build en (optioneel ingekorte) changelog voor de API."""
    releases = load_changelog(lang)
    if limit is not None and limit > 0:
        releases = releases[:limit]
    return {"version": __version__, "build": get_build(), "changelog": releases}
