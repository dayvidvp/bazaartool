"""Tests voor versie, buildnummer, changelog-parsing en GET /api/version (HOME-170)."""

from __future__ import annotations

import re
import subprocess
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend import version
from backend.version import __version__, get_build, load_changelog, parse_changelog

SAMPLE = """# Changelog

Intro-tekst die genegeerd wordt.

## [Unreleased]

### Toegevoegd
- Nog niet uitgebracht.

## [1.2.0] - 2026-12-06

### Toegevoegd
- Nieuw ding met `code`.
- Lang item
  dat doorloopt.

### Opgelost
- Bug weg.

## [1.1.0] - 2026-11-01

- Item zonder sectie.
"""


class TestVersion(unittest.TestCase):
    def test_version_is_semver(self) -> None:
        self.assertRegex(__version__, r"^\d+\.\d+\.\d+$")

    def test_parse_changelog(self) -> None:
        rel = parse_changelog(SAMPLE)
        self.assertEqual([r["version"] for r in rel], ["1.2.0", "1.1.0"])
        self.assertEqual(rel[0]["date"], "2026-12-06")
        self.assertEqual([s["title"] for s in rel[0]["sections"]], ["Toegevoegd", "Opgelost"])
        self.assertEqual(
            rel[0]["sections"][0]["items"],
            ["Nieuw ding met `code`.", "Lang item dat doorloopt."],
        )
        self.assertEqual(rel[1]["sections"], [{"title": "", "items": ["Item zonder sectie."]}])

    def test_version_info_skips_unreleased(self) -> None:
        with patch.object(version, "load_changelog", return_value=parse_changelog(SAMPLE)):
            info = version.version_info(limit=1)
        self.assertEqual(info["version"], __version__)
        self.assertEqual([r["version"] for r in info["changelog"]], ["1.2.0"])

    def test_real_changelogs_start_with_current_version(self) -> None:
        for lang in ("nl", "en"):
            rel = load_changelog(lang)
            self.assertTrue(rel, lang)
            self.assertEqual(rel[0]["version"], __version__, lang)
            self.assertNotIn("Unreleased", [r["version"] for r in rel], lang)
            self.assertTrue(all(s["items"] for r in rel for s in r["sections"]), lang)
        # NL en EN beschrijven dezelfde versies.
        self.assertEqual(
            [r["version"] for r in load_changelog("nl")],
            [r["version"] for r in load_changelog("en")],
        )

    def test_build_fallback_without_git(self) -> None:
        get_build.cache_clear()
        try:
            with patch.object(version.subprocess, "run", side_effect=FileNotFoundError):
                self.assertEqual(get_build(), "onbekend")
        finally:
            get_build.cache_clear()

    def test_build_from_git(self) -> None:
        get_build.cache_clear()
        fake = subprocess.CompletedProcess(args=[], returncode=0, stdout="abc1234\n", stderr="")
        try:
            with patch.object(version.subprocess, "run", return_value=fake):
                self.assertEqual(get_build(), "abc1234")
        finally:
            get_build.cache_clear()

    def test_api_version_endpoint(self) -> None:
        from backend.main import app

        # Endpoint hangt niet af van de app-lifespan (game data e.d.).
        client = TestClient(app)
        r = client.get("/api/version", params={"lang": "en", "limit": 1})
        self.assertEqual(r.status_code, 200)
        data = r.json()
        self.assertEqual(data["version"], __version__)
        self.assertTrue(re.fullmatch(r"[0-9a-f]{4,}|onbekend", data["build"]))
        self.assertEqual(len(data["changelog"]), 1)
        first_en = load_changelog("en")[0]["sections"][0]["title"]
        self.assertTrue(first_en)
        self.assertEqual(data["changelog"][0]["sections"][0]["title"], first_en)

        r_nl = client.get("/api/version", params={"lang": "xx"})
        self.assertEqual(r_nl.status_code, 200)
        first_nl = load_changelog("nl")[0]["sections"][0]["title"]
        self.assertTrue(first_nl)
        self.assertEqual(r_nl.json()["changelog"][0]["sections"][0]["title"], first_nl)


if __name__ == "__main__":
    unittest.main()
