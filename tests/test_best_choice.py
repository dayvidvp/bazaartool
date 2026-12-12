"""Tests voor de markeringen op het spelscherm (HOME-195)."""

import unittest

from backend.best_choice import best_marks, mark_rect
from backend.i18n import set_language

SHOP_RECS = [
    {"template_id": "gone", "title": "Weg", "slots": 1, "verdict_level": "best"},
    {"template_id": "knife", "title": "Knife", "slots": 2, "verdict_level": "best"},
]


class TestBestChoice(unittest.TestCase):
    def setUp(self) -> None:
        set_language("nl")

    def test_shop_item_with_socket_gets_frame(self) -> None:
        state = {"offered_items": [{"template_id": "knife", "socket": 5}]}
        marks = best_marks(state, {"recommendations": SHOP_RECS})
        self.assertEqual(marks["banner"], [])
        self.assertEqual(
            marks["frames"],
            [{"row": "shop", "socket": 5, "slots": 2, "text": "BESTE ITEM", "tone": "best"}],
        )

    def test_without_socket_or_with_open_stash_only_banner(self) -> None:
        for state in (
            {"offered_items": [{"template_id": "knife", "socket": None}]},
            {"offered_items": [{"template_id": "knife", "socket": 5}], "stash_open": True},
        ):
            marks = best_marks(state, {"recommendations": SHOP_RECS})
            self.assertEqual(marks["frames"], [])
            self.assertEqual(marks["banner"][0]["text"], "BESTE ITEM: Knife")

    def test_opponent_skill_and_upgrade_target(self) -> None:
        state = {
            "offered_skills": [{"template_id": "sk"}],
            "offered_encounters": [{"template_id": "mob"}],
            "board": [{"instance_id": "itm_1", "socket": 0, "slots": 3}],
        }
        recs = {
            "skill_recommendations": [{"template_id": "sk", "title": "Rage", "verdict_level": "best"}],
            "encounter_recommendations": [
                {"template_id": "mob", "title": "Boar", "card_type": "CombatEncounter",
                 "win_rate": 0.82, "verdict_level": "best"}
            ],
            "upgrade_advice": {
                "active": True,
                "recommendations": [{"instance_id": "itm_1", "verdict_level": "strong"}],
            },
        }
        marks = best_marks(state, recs)
        self.assertEqual(
            [line["text"] for line in marks["banner"]],
            ["BESTE SKILL: Rage", "BESTE TEGENSTANDER: Boar · 82% winkans"],
        )
        self.assertEqual(marks["frames"][0]["row"], "board")

    def test_nothing_offered_gives_nothing(self) -> None:
        self.assertEqual(
            best_marks({}, {"recommendations": SHOP_RECS}), {"frames": [], "banner": []}
        )

    def test_mark_rect_matches_measured_layout_1440p(self) -> None:
        # Gemeten op een 2560x1440-capture: socket 3 in de winkel begint op x≈1003.
        x1, y1, x2, y2 = mark_rect({"row": "shop", "socket": 3, "slots": 1}, 2560, 1440)
        self.assertAlmostEqual(x1, 1003, delta=6)
        self.assertAlmostEqual(x2 - x1, 141, delta=3)
        self.assertAlmostEqual(y1, 445, delta=6)
        self.assertAlmostEqual(y2, 720, delta=6)


if __name__ == "__main__":
    unittest.main()
