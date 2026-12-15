"""Tests voor HOME-210: fase- en economie-bewust advies en lichtere meta-weging."""

from __future__ import annotations

import os
import unittest

os.environ["BAZAAR_NO_MONO"] = "1"

import isolate_settings  # noqa: F401
from backend.config import GAME_DATA_DB
from backend.gamedata import GameData
from backend.i18n import NL, set_language
from backend.log_watcher import OwnedItem
from backend.optimizer import (
    _build_weight,
    build_purchase_plan,
    optimize_placement,
    recommend_offers,
    run_phase,
)


def _owned(gd: GameData, iid: str, title: str, socket: int = 0, tier: str = "Bronze") -> OwnedItem:
    card = gd.get_item_by_title(title)
    assert card is not None, title
    return OwnedItem(iid, card.id, card.title, card.size, card.slots, tier, socket, "Player")


def _offer(card, **extra) -> dict:
    out = {"template_id": card.id, "title": card.title, "source": "manual"}
    out.update(extra)
    return out


class TestOptimizerPhase(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.gd = GameData(GAME_DATA_DB)
        assert cls.gd.loaded, "GameData.db is required for tests"
        cls.cash = cls.gd.get_item_by_title("Cash Register")
        cls.slingshot = cls.gd.get_item_by_title("Slingshot")
        cls.cutlass = cls.gd.get_item_by_title("Cutlass")
        cls.lighter = cls.gd.get_item_by_title("Lighter")
        cls.anchor = cls.gd.get_item_by_title("Anchor")
        cls.scaling = cls.gd.get_item_by_title("Ambergris")
        assert all(c is not None for c in (cls.cash, cls.slingshot, cls.cutlass, cls.lighter, cls.anchor, cls.scaling))

    def setUp(self) -> None:
        set_language("nl")

    def tearDown(self) -> None:
        set_language("nl")

    def test_01_phase_follows_day_and_level(self) -> None:
        self.assertEqual(run_phase(1), "early")
        self.assertEqual(run_phase(4), "early")
        self.assertEqual(run_phase(5), "mid")
        self.assertEqual(run_phase(7), "mid")
        self.assertEqual(run_phase(8), "late")
        self.assertEqual(run_phase(2, level=10), "late")
        self.assertEqual(run_phase(3, level=7), "mid")

    def test_02_income_offer_ranked_higher_early_than_late(self) -> None:
        owned = [_owned(self.gd, "o1", "Slingshot")]
        offers = [_offer(self.cash)]
        early = recommend_offers("Pygmalien", owned, offers, [], self.gd, day=2, use_sim=False)[0]
        late = recommend_offers("Pygmalien", owned, offers, [], self.gd, day=9, use_sim=False)[0]

        self.assertEqual(early["phase"], "early")
        self.assertEqual(late["phase"], "late")
        self.assertTrue(early["income_item"])
        self.assertGreater(early["score"], late["score"])
        self.assertIn(NL["offer.income_early"], early["reasons"])
        self.assertIn(NL["offer.income_late"], late["reasons"])
        # Inkomsten-items worden niet standaard als "stash, geen waarde" afgedaan.
        self.assertNotIn(NL["offer.economy_stash"], early["reasons"])

    def test_03_purchase_plan_buys_income_early_not_late_and_respects_gold(self) -> None:
        owned = [_owned(self.gd, "o1", "Slingshot")]
        offers = [_offer(self.cash)]
        early = build_purchase_plan(
            "Pygmalien", owned, offers, [], self.gd, day=2, gold=5, use_sim=False
        )
        self.assertEqual(len(early["steps"]), 1)
        self.assertEqual(early["steps"][0]["title"], "Cash Register")
        self.assertGreaterEqual(early["steps"][0]["gold_after"], 0)
        self.assertIn(NL["plan.economy_gain"], early["reasons"])
        self.assertIn(NL["plan.economy_gain"], early["steps"][0]["reasons"])

        late = build_purchase_plan(
            "Pygmalien", owned, offers, [], self.gd, day=9, gold=5, use_sim=False
        )
        self.assertEqual(late["steps"], [])
        self.assertIn(NL["plan.no_gain"], late["reasons"])

        too_cheap = build_purchase_plan(
            "Pygmalien", owned, offers, [], self.gd, day=2, gold=0, use_sim=False
        )
        self.assertEqual(too_cheap["steps"], [])
        self.assertIn(NL["plan.no_affordable"].format(gold=0), too_cheap["reasons"])

    def test_04_offer_affordability_is_explained(self) -> None:
        owned = [_owned(self.gd, "o1", "Slingshot")]
        offers = [_offer(self.cash)]
        poor = recommend_offers(
            "Pygmalien", owned, offers, [], self.gd, day=2, use_sim=False, gold=0
        )[0]
        rich = recommend_offers(
            "Pygmalien", owned, offers, [], self.gd, day=2, use_sim=False, gold=10
        )[0]
        self.assertFalse(poor["affordable"])
        self.assertTrue(rich["affordable"])
        self.assertIn(
            NL["offer.unaffordable"].format(price=poor["price"], gold=0), poor["reasons"]
        )
        self.assertGreater(rich["score"], poor["score"])

    def test_05_meta_bonus_drops_when_board_deviates_or_build_is_unreachable(self) -> None:
        owned = [
            _owned(self.gd, "o1", "Slingshot", socket=0),
            _owned(self.gd, "o2", "Cutlass", socket=1),
        ]
        offers = [_offer(self.lighter)]
        # Fit: de lopende build bevat het item dat al op het bord staat (Cutlass).
        fit_builds = [
            {
                "hero": "Vanessa",
                "title": "Blades",
                "archetype": "Weapons",
                "item_ids": [self.cutlass.id, self.lighter.id],
            }
        ]
        # Far: dezelfde aangeboden Lighter, maar de build wijkt volledig af van het bord.
        other = next(
            c
            for c in self.gd.playable_items
            if "Vanessa" in c.heroes
            and c.id not in {self.cutlass.id, self.slingshot.id, self.lighter.id}
        )
        far_builds = [
            {
                "hero": "Vanessa",
                "title": "Verre build",
                "archetype": "Anders",
                "item_ids": [self.lighter.id, other.id],
            }
        ]
        fit = recommend_offers(
            "Vanessa", owned, offers, fit_builds, self.gd, day=9, use_sim=False
        )[0]
        far = recommend_offers(
            "Vanessa", owned, offers, far_builds, self.gd, day=9, use_sim=False
        )[0]
        self.assertGreater(fit["score"], far["score"])
        self.assertIn(
            NL["offer.meta_in_progress"].format(builds="Weapons"), fit["reasons"]
        )
        self.assertIn(NL["offer.meta_weaker"].format(pct="0"), far["reasons"])

    def test_06_meta_build_weight_is_lighter_early_for_partial_build(self) -> None:
        owned = [
            _owned(self.gd, "o1", "Slingshot", socket=0),
            _owned(self.gd, "o2", "Cutlass", socket=1),
        ]
        build = {
            "hero": "Vanessa",
            "item_ids": [self.cutlass.id, self.lighter.id, self.anchor.id],
        }
        early = _build_weight(build, owned, self.gd, 2, run_phase(2))
        late = _build_weight(build, owned, self.gd, 9, run_phase(9))
        self.assertLess(early, late)
        # Volledige build op het bord houdt zijn volle gewicht (vroege run).
        full_owned = [
            _owned(self.gd, "c1", "Cutlass", socket=0),
            _owned(self.gd, "c2", "Lighter", socket=1),
            _owned(self.gd, "c3", "Anchor", socket=2),
        ]
        self.assertEqual(_build_weight(build, full_owned, self.gd, 2, "early"), 1.0)

    def test_07_gold_tier_odds_come_from_game_data_and_no_gold_chasing_before_day6(self) -> None:
        self.assertEqual(self.gd.shop_tier_chance(1, "Bronze"), 1.0)
        self.assertEqual(self.gd.shop_tier_chance(5, "Gold"), 0.0)
        self.assertAlmostEqual(self.gd.shop_tier_chance(6, "Gold"), 0.05, places=6)
        self.assertAlmostEqual(self.gd.shop_tier_chance(7, "Gold"), 0.2, places=6)
        self.assertAlmostEqual(self.gd.shop_tier_chance(8, "Gold"), 0.4, places=6)

        owned = [_owned(self.gd, "o1", "Slingshot")]
        offers = [_offer(self.anchor, tier="Gold")]
        early = recommend_offers(
            "Vanessa", owned, offers, [], self.gd, max_slots=6, day=2, use_sim=False
        )[0]
        day6 = recommend_offers(
            "Vanessa", owned, offers, [], self.gd, max_slots=6, day=6, use_sim=False
        )[0]
        late = recommend_offers(
            "Vanessa", owned, offers, [], self.gd, max_slots=6, day=8, use_sim=False
        )[0]
        self.assertIn(
            NL["offer.tier_unavailable"].format(tier="Gold", day=2), early["reasons"]
        )
        self.assertNotIn(
            NL["offer.tier_unavailable"].format(tier="Gold", day=6), day6["reasons"]
        )
        self.assertFalse(any("niet in de shop" in r for r in late["reasons"]))
        self.assertLess(early["score"], late["score"])

    def test_08_early_tempo_and_late_scaling_advice_differ(self) -> None:
        self.assertTrue(self.scaling.has_scaling)
        owned = [_owned(self.gd, "o1", "Slingshot")]
        offers = [_offer(self.scaling)]
        early = recommend_offers(
            "Vanessa", owned, offers, [], self.gd, max_slots=6, day=2, use_sim=False
        )[0]
        late = recommend_offers(
            "Vanessa", owned, offers, [], self.gd, max_slots=6, day=9, use_sim=False
        )[0]
        self.assertEqual(early["phase"], "early")
        self.assertEqual(late["phase"], "late")
        self.assertIn(NL["offer.early_tempo"], early["reasons"])
        self.assertNotIn(NL["offer.late_scaling"], early["reasons"])
        self.assertIn(NL["offer.late_scaling"], late["reasons"])
        self.assertNotIn(NL["offer.early_tempo"], late["reasons"])

    def test_09_slow_board_is_reported_after_day6(self) -> None:
        owned = [_owned(self.gd, "o1", "Anchor")]
        early = optimize_placement(owned, self.gd, max_slots=6, day=2, use_sim=False)
        late = optimize_placement(owned, self.gd, max_slots=6, day=8, use_sim=False)
        self.assertFalse(early["slow_board"])
        self.assertFalse(any("traag" in e for e in early["explanations"]))
        self.assertTrue(late["slow_board"])
        self.assertIsNotNone(late["first_fire_ms"])
        self.assertGreaterEqual(late["first_fire_ms"], 5000)
        self.assertTrue(any("traag" in e for e in late["explanations"]))

        offers = [_offer(self.anchor)]
        late_offer = recommend_offers(
            "Vanessa", owned, offers, [], self.gd, max_slots=6, day=8, use_sim=False
        )[0]
        early_offer = recommend_offers(
            "Vanessa", owned, offers, [], self.gd, max_slots=6, day=2, use_sim=False
        )[0]
        self.assertTrue(any("traag" in r for r in late_offer["reasons"]))
        self.assertFalse(any("traag" in r for r in early_offer["reasons"]))


if __name__ == "__main__":
    unittest.main()
