"""Tests for bilingual (NL/EN) backend texts (HOME-163)."""

from __future__ import annotations

import string
import unittest

from backend.config import GAME_DATA_DB
from backend.gamedata import GameData
from backend.i18n import EN, NL, get_language, set_language, t
from backend.log_watcher import OwnedItem, RunState
from backend.mono_manager import MonoCaptureManager
from backend.optimizer import recommend_offers

NL_VERDICTS = {"Beste keuze", "Sterke optie", "Situationeel", "Overslaan"}
EN_VERDICTS = {"Best pick", "Strong option", "Situational", "Skip"}


def _placeholders(template: str) -> set[str]:
    return {name for _, name, _, _ in string.Formatter().parse(template) if name}


class TestBackendI18n(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.gamedata = GameData(GAME_DATA_DB)

    def setUp(self) -> None:
        set_language("nl")

    def tearDown(self) -> None:
        set_language("nl")

    def test_01_translation_tables_are_complete(self) -> None:
        self.assertEqual(set(NL), set(EN), "NL en EN moeten dezelfde keys hebben")
        for key in NL:
            self.assertEqual(
                _placeholders(NL[key]), _placeholders(EN[key]), f"Placeholders verschillen voor {key}"
            )

    def test_02_set_language_normalizes(self) -> None:
        self.assertEqual(set_language("EN"), "en")
        self.assertEqual(get_language(), "en")
        self.assertEqual(set_language("xx"), "nl")

    def _offer_scenario(self) -> tuple[list[OwnedItem], list[dict[str, str]]]:
        vat = self.gamedata.get_item_by_title("Vat of Acid")
        self.assertIsNotNone(vat)
        off_hero = next(
            c
            for c in self.gamedata.playable_items
            if "Pygmalien" in c.heroes and "Mak" not in c.heroes and c.id != vat.id
        )
        owned = [
            OwnedItem(
                instance_id="itm_vat",
                template_id=vat.id,
                title=vat.title,
                size=vat.size,
                slots=vat.slots,
                tier=vat.starting_tier,
                socket=0,
                section="Player",
            )
        ]
        offers = [
            {"template_id": off_hero.id, "title": off_hero.title, "source": "manual"},
            {"template_id": vat.id, "title": vat.title, "source": "manual"},
        ]
        return owned, offers

    def test_03_recommend_offers_in_both_languages(self) -> None:
        owned, offers = self._offer_scenario()

        set_language("nl")
        recs_nl = recommend_offers("Mak", owned, offers, [], self.gamedata)
        set_language("en")
        recs_en = recommend_offers("Mak", owned, offers, [], self.gamedata)

        self.assertEqual(len(recs_nl), 2)
        self.assertEqual(
            [(r["template_id"], r["score"], r["verdict_level"]) for r in recs_nl],
            [(r["template_id"], r["score"], r["verdict_level"]) for r in recs_en],
            "Taal mag de ranking niet beïnvloeden",
        )

        upgrade_nl, upgrade_en = recs_nl[0], recs_en[0]
        self.assertTrue(upgrade_nl["is_upgrade"])
        self.assertIn(NL["offer.upgrade_owned"], upgrade_nl["reasons"])
        self.assertIn(EN["offer.upgrade_owned"], upgrade_en["reasons"])
        self.assertNotIn(NL["offer.upgrade_owned"], upgrade_en["reasons"])

        for r in recs_nl:
            self.assertIn(r["verdict"], NL_VERDICTS)
            self.assertIn(r["verdict_level"], {"best", "strong", "situational", "skip"})
        for r in recs_en:
            self.assertIn(r["verdict"], EN_VERDICTS)

    def test_04_mono_status_label_follows_language(self) -> None:
        mgr = MonoCaptureManager(None, None, None, enabled=False)  # type: ignore[arg-type]
        mgr._set_state("not_running", "Gestopt", detail_key="mono.detail.stopped")
        set_language("nl")
        st_nl = mgr.get_status()
        set_language("en")
        st_en = mgr.get_status()
        self.assertEqual(st_nl["label"], "Capture gestopt")
        self.assertEqual(st_nl["detail"], "Gestopt")
        self.assertEqual(st_en["label"], "Capture stopped")
        self.assertEqual(st_en["detail"], "Stopped")

        line = (
            '{"kind": "status", "state": "waiting_for_game", "detail": "TheBazaar.exe draait niet", '
            '"detail_key": "mono.detail.process_not_running", "detail_params": {"process": "TheBazaar.exe"}}'
        )
        mgr.on_status_change = _noop  # type: ignore[assignment]
        mgr.handle_ndjson_line(line)
        self.assertEqual(mgr.get_status()["detail"], "TheBazaar.exe is not running")

    def test_05_choice_label_switches_without_new_event(self) -> None:
        state = RunState(self.gamedata)
        state._set_choice_context("item_shop", "choice.item_shop", label_params={"title": "Aila"})
        set_language("nl")
        self.assertEqual(state.to_dict()["choice_context"]["label"], "Winkel: Aila")
        set_language("en")
        self.assertEqual(state.to_dict()["choice_context"]["label"], "Shop: Aila")
        self.assertEqual(t("choice.item_shop", "nl", title="X"), "Winkel: X")


async def _noop() -> None:
    return None


if __name__ == "__main__":
    unittest.main()
