"""Pre-extractie van iconen (HOME-185), zonder game-install of UnityPy."""

from __future__ import annotations

try:
    import _tmpdir  # noqa: F401
except ModuleNotFoundError:
    from tests import _tmpdir  # noqa: F401

import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from backend.icon_extractor import IconExtractor

COMMON = "card_common_assets_all.bundle"
VANESSA = "card_vanessa_assets_all.bundle"


def _card(card_id: str, hero: str) -> SimpleNamespace:
    return SimpleNamespace(id=card_id, title=card_id, heroes=[hero], art_key="")


class TestIconPrefetch(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.aa = root / "game" / "StreamingAssets" / "aa" / "StandaloneWindows64"
        self.aa.mkdir(parents=True)
        for name in (COMMON, VANESSA):
            (self.aa / name).write_bytes(b"x")
        gamedata = SimpleNamespace(
            items_by_id={c.id: c for c in (_card("both", "Vanessa"), _card("none", "Common"))},
            skills_by_id={},
        )
        self.extractor = IconExtractor(gamedata, root / "game", root / "icons")
        # "both" zit in beide bundles, "none" nergens
        self.broken: set[str] = set()
        patches = (
            patch.object(self.extractor, "_load_bundle_index", self._load),
            patch.object(
                self.extractor,
                "_match_card_in_indices",
                lambda card, bundle, _: bundle if card.id == "both" else None,
            ),
            patch.object(self.extractor, "_item_webp", lambda obj: obj.encode()),
        )
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def _load(self, bpath: Path):
        if bpath.name in self.broken:
            raise OSError("vergrendeld")
        return bpath.name, None

    def _pending(self) -> list[str]:
        return [c.id for c in self.extractor.pending_prefetch()[0]]

    def test_prefers_hero_bundle_and_remembers_missing_until_game_update(self) -> None:
        self.extractor.prefetch_icons()
        self.assertEqual((self.extractor.icons_dir / "both.webp").read_text(), VANESSA)
        self.assertEqual(self._pending(), [])

        (self.aa / VANESSA).write_bytes(b"nieuwe versie")
        self.assertEqual(self._pending(), ["none"])

    def test_failed_bundle_does_not_mark_cards_as_missing(self) -> None:
        self.broken.add(COMMON)
        with self.assertLogs("backend.icon_extractor", "WARNING"):
            self.extractor.prefetch_icons()
        self.assertEqual(self._pending(), ["none"])

    def test_backend_mode_never_loads_unitypy(self) -> None:
        self.extractor.extract_in_process = False
        with patch.dict(sys.modules, {"UnityPy": None}):
            card = self.extractor.gamedata.items_by_id["both"]
            self.assertIsNone(self.extractor.get_or_extract_icon(card))
            skill = SimpleNamespace(id="s")
            self.assertIsNone(self.extractor.get_or_extract_skill_icon(skill))


if __name__ == "__main__":
    unittest.main()
