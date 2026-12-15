"""Tests voor het genummerde stappenplan (HOME-214)."""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend import choice_value, i18n, optimizer, plan  # noqa: E402
from backend.i18n import NL, EN  # noqa: E402


class FakeGD:
    def __init__(self, cards=None, encounters=None):
        self.cards = cards or {}
        self.encounters = encounters or {}

    def get_item(self, tid):
        return self.cards.get(tid)

    def get_effective_item(self, tid, enchant=""):
        return self.cards.get(tid)

    def get_encounter(self, tid):
        return self.encounters.get(tid)


def _card(cid: str, title: str, slots: int = 1) -> SimpleNamespace:
    return SimpleNamespace(id=cid, title=title, slots=slots)


def _item(iid: str, tid: str, title: str, socket: int, section: str = "Player", slots: int = 1) -> dict:
    return {
        "instance_id": iid,
        "template_id": tid,
        "title": title,
        "socket": socket,
        "slots": slots,
        "tier": "Bronze",
        "enchantment": "",
        "section": section,
    }


class TestPlanTranslationTables(unittest.TestCase):
    def test_new_keys_present_in_both_languages(self):
        for key in (
            "plan.step.buy_slot",
            "plan.step.sell",
            "plan.step.to_stash",
            "plan.step.enchant",
            "plan.step.reroll_yes",
            "plan.step.reroll_no",
            "plan.step.leave",
            "plan.step.choose",
            "plan.reason.no_reroll",
            "enc.choice_value",
        ):
            self.assertIn(key, NL)
            self.assertIn(key, EN)


class TestShopPlan(unittest.TestCase):
    def setUp(self):
        i18n.set_language("nl")
        self.gd = FakeGD(
            {
                "anchor": _card("anchor", "Anchor"),
                "weak": _card("weak", "Weak"),
                "junk": _card("junk", "Junk"),
                "piranha": _card("piranha", "Piranha", slots=1),
            }
        )
        self.state = {
            "hero": "Vanessa",
            "day": 2,
            "level": 3,
            "gold": 6,
            "health_max": 300,
            "phase": "EncounterState",
            "board": [
                _item("a", "anchor", "Anchor", 3),
                _item("w", "weak", "Weak", 5),
                _item("j", "junk", "Junk", 6),
            ],
            "stash": [],
            "offered_items": [
                {"template_id": "piranha", "title": "Piranha", "socket": 1, "tier": "Bronze"}
            ],
            "offered_skills": [],
            "offered_encounters": [],
            "current_encounter": {"title": "Aila", "type": "TCardEncounterShop"},
            "choice_context": {"kind": "item_shop"},
            "reroll_cost": 3,
            "rerolls_remaining": 1,
            "max_board_slots": 4,
        }
        self.recs = {
            "optimization": {
                "recommended_board": [
                    {"instance_id": "a", "template_id": "anchor", "title": "Anchor", "slot_start": 0, "slots": 1}
                ],
                "recommended_stash": [],
                "score_delta": 1.0,
            },
            "purchase_plan": {
                "gold": 6,
                "steps": [
                    {
                        "order": 1,
                        "template_id": "piranha",
                        "title": "Piranha",
                        "price": 6,
                        "position": 2,
                        "slot_start": 1,
                        "to_stash": ["Weak"],
                        "win_chance": 0.55,
                        "win_chance_delta": 0.07,
                        "win_chance_step_delta": 0.07,
                        "sim_used": True,
                        "sim_coverage": 0.9,
                        "reasons": ["Koop Piranha (6 goud)"],
                    }
                ],
                "total_cost": 6,
                "total_win_chance_delta": 0.07,
                "final_win_chance": 0.55,
                "sim_coverage": 0.9,
                "basis": "sim",
                "reasons": [],
            },
            "encounter_recommendations": [],
        }
        self.shop = {
            "sell": [
                {
                    "should_sell": True,
                    "title": "Junk",
                    "template_id": "junk",
                    "instance_id": "j",
                    "on_board": True,
                    "win_chance_delta": 0.02,
                    "reason": "maakt plaats voor een sterker item (Strong1) · verkoopprijs 1 goud",
                }
            ],
            "reroll": {
                "possible": True,
                "should_reroll": False,
                "verdict": "keep",
                "cost": 3,
                "gold": 6,
                "gain": 0.0,
                "reason": "Niet rerollen: beste aanbod nu ...",
            },
            "enchant": {
                "verdict": "enchant",
                "enchant": "Fiery",
                "best_title": "Anchor",
                "best_instance_id": "a",
                "best_gain": 0.04,
                "best": {"template_id": "anchor", "title": "Anchor", "instance_id": "a"},
            },
        }

    def tearDown(self):
        i18n.set_language("nl")

    def test_shop_plan_has_numbered_full_sentences_and_targets(self):
        steps = plan.build_plan(self.state, self.gd, self.recs, shop=self.shop, lang="nl")
        self.assertEqual(
            [s["type"] for s in steps],
            ["sell", "buy", "to_stash", "enchant", "reroll", "leave"],
        )
        self.assertEqual([s["order"] for s in steps], [1, 2, 3, 4, 5, 6])
        self.assertTrue(all(s["screen"] == "shop" for s in steps))
        self.assertTrue(all(s["text"].endswith(".") for s in steps))
        self.assertTrue(all(s["reason"] for s in steps))

        sell, buy, stash, ench, reroll, leave = steps
        self.assertEqual(
            sell["text"],
            "Verkoop Junk: maakt plaats voor een sterker item (Strong1) · verkoopprijs 1 goud.",
        )
        self.assertEqual(sell["targets"][0]["instance_id"], "j")
        self.assertEqual(sell["positions"][0], {"row": "board", "socket": 6, "slots": 1, "grid": 10})
        self.assertAlmostEqual(sell["win_chance_delta"], -0.02)

        self.assertEqual(buy["text"], "Koop Piranha (plek 2, 6 goud).")
        self.assertEqual(buy["reason"], "winstkans +7.0% (55% totaal)")
        self.assertAlmostEqual(buy["win_chance_delta"], 0.07)
        self.assertEqual(buy["targets"][0]["template_id"], "piranha")
        self.assertEqual(buy["targets"][0]["slot"], 2)
        self.assertIn({"row": "shop", "socket": 1, "slots": 1, "grid": 10}, buy["positions"])
        self.assertIn({"row": "plan", "socket": 4, "slots": 1, "grid": 10}, buy["positions"])

        self.assertEqual(stash["text"], "Zet Weak in de stash.")
        # Junk wordt verkocht en mag niet ook nog eens naar de stash.
        self.assertNotIn("Junk", stash["text"])
        self.assertEqual(len([s for s in steps if s["type"] == "to_stash"]), 1)

        self.assertEqual(ench["text"], "Betover Anchor met Fiery.")
        self.assertEqual(ench["reason"], "grootste winst in winstkans")
        self.assertAlmostEqual(ench["win_chance_delta"], 0.04)
        self.assertEqual(ench["targets"][0]["instance_id"], "a")

        self.assertEqual(reroll["text"], "Niet rerollen.")
        self.assertEqual(reroll["reason"], "verwachte winst te klein voor 3 goud")
        self.assertEqual(leave["text"], "Vertrek.")
        json.dumps(steps)  # payload moet JSON-serialiseerbaar zijn

    def test_shop_plan_in_english(self):
        steps = plan.build_plan(self.state, self.gd, self.recs, shop=self.shop, lang="en")
        buy = next(s for s in steps if s["type"] == "buy")
        self.assertEqual(buy["text"], "Buy Piranha (slot 2, 6 gold).")
        self.assertEqual(buy["reason"], "win chance +7.0% (55% total)")
        reroll = next(s for s in steps if s["type"] == "reroll")
        self.assertEqual(reroll["text"], "Do not reroll.")
        self.assertEqual(reroll["reason"], "expected gain too small for 3 gold")
        self.assertEqual(steps[-1]["text"], "Leave.")

    def test_reroll_advice_for_reroll_skips_leave(self):
        shop = {
            **self.shop,
            "reroll": {
                "possible": True,
                "should_reroll": True,
                "verdict": "reroll",
                "cost": 3,
                "gold": 6,
                "gain": 0.12,
                "reason": "Wel rerollen: ...",
            },
        }
        steps = plan.build_plan(self.state, self.gd, self.recs, shop=shop, lang="nl")
        reroll = next(s for s in steps if s["type"] == "reroll")
        self.assertEqual(reroll["text"], "Rerollen (kost 3 goud).")
        self.assertIn("12", reroll["reason"])
        self.assertAlmostEqual(reroll["win_chance_delta"], 0.12)
        self.assertFalse(any(s["type"] == "leave" for s in steps))

    def test_cannot_afford_reroll_explains_gold(self):
        shop = {
            **self.shop,
            "reroll": {
                "possible": True,
                "should_reroll": False,
                "verdict": "cannot_afford",
                "cost": 3,
                "gold": 1,
                "reason": "Rerollen kan niet: kost 3 goud, je hebt 1.",
            },
        }
        steps = plan.build_plan(self.state, self.gd, self.recs, shop=shop, lang="nl")
        reroll = next(s for s in steps if s["type"] == "reroll")
        self.assertEqual(reroll["text"], "Niet rerollen.")
        self.assertEqual(reroll["reason"], "kost 3 goud, je hebt 1")


class TestEventAndPathPlan(unittest.TestCase):
    def setUp(self):
        i18n.set_language("nl")
        self.encounters = {
            "step_gold": SimpleNamespace(card_type="TCardEncounterStep", title="Wish for Wealth"),
            "step_xp": SimpleNamespace(card_type="TCardEncounterStep", title="Meditation"),
            "mob": SimpleNamespace(card_type="TCardEncounterCombat", title="Boar"),
            "event": SimpleNamespace(card_type="TCardEncounterEvent", title="Gambler"),
        }
        self.gd = FakeGD(encounters=self.encounters)

    def tearDown(self):
        i18n.set_language("nl")

    def test_event_plan_picks_highest_valued_option(self):
        state = {
            "hero": "Vanessa",
            "day": 2,
            "level": 2,
            "gold": 5,
            "health_max": 300,
            "phase": "EncounterState",
            "current_encounter": {"title": "Gambler", "description": "Choose a reward"},
            "offered_encounters": [
                {"template_id": "step_gold", "title": "Wish for Wealth", "description": "Gain 10 Gold"},
                {"template_id": "step_xp", "title": "Meditation", "description": "Gain 1 XP"},
            ],
            "choice_context": {"kind": "event"},
            "board": [],
            "stash": [],
        }
        choice = [
            {
                "option_id": "step_gold",
                "title": "Wish for Wealth",
                "value": 20.0,
                "parts": [{"type": "gold", "amount": 10, "value": 20.0}],
                "affordable": True,
                "rank": 1,
            },
            {
                "option_id": "step_xp",
                "title": "Meditation",
                "value": 3.5,
                "parts": [{"type": "xp", "amount": 1, "value": 3.5}],
                "affordable": True,
                "rank": 2,
            },
        ]
        steps = plan.build_plan(state, self.gd, {}, choice=choice, lang="nl")
        self.assertEqual(len(steps), 1)
        step = steps[0]
        self.assertEqual(step["order"], 1)
        self.assertEqual(step["screen"], "event")
        self.assertEqual(step["type"], "choice")
        self.assertEqual(step["text"], "Kies Wish for Wealth.")
        self.assertIn("+10 goud", step["reason"])
        self.assertIn("+20.0 winstkanspunten", step["reason"])
        self.assertAlmostEqual(step["win_chance_delta"], 0.20)
        self.assertEqual(step["targets"][0], {
            "kind": "choice",
            "title": "Wish for Wealth",
            "template_id": "step_gold",
            "instance_id": None,
            "slot": None,
        })

        steps_en = plan.build_plan(state, self.gd, {}, choice=choice, lang="en")
        self.assertEqual(steps_en[0]["text"], "Choose Wish for Wealth.")
        self.assertIn("+10 gold", steps_en[0]["reason"])
        self.assertIn("+20.0 win-chance points", steps_en[0]["reason"])

    def test_event_plan_uses_choice_value_rate_options(self):
        state = {
            "hero": "Vanessa",
            "day": 2,
            "level": 2,
            "gold": 5,
            "health_max": 300,
            "phase": "EncounterState",
            "current_encounter": {"title": "Gambler", "description": "Choose a reward"},
            "offered_encounters": [
                {"template_id": "step_gold", "title": "Wish for Wealth", "description": "Gain 10 Gold"},
                {"template_id": "step_xp", "title": "Meditation", "description": "Gain 1 XP"},
            ],
            "choice_context": {"kind": "event"},
            "board": [],
            "stash": [],
        }
        rendered = choice_value.OptionValue(
            option_id="step_gold",
            title="Wish for Wealth",
            value=20.0,
            parts=[{"type": "gold", "amount": 10, "value": 20.0}],
            rank=1,
        )
        with patch.object(plan, "_player_spec", return_value=None), patch.object(
            plan.choice_value, "rate_options", return_value=[rendered]
        ) as mocked:
            steps = plan.build_plan(state, self.gd, {}, lang="nl")
        self.assertEqual(mocked.call_count, 1)
        options_arg, ctx = mocked.call_args.args
        self.assertEqual(
            [o["id"] for o in options_arg],
            ["step_gold", "step_xp"],
        )
        self.assertEqual(ctx.day, 2)
        self.assertEqual(ctx.level, 2)
        self.assertEqual(ctx.gold_balance, 5)
        self.assertEqual(steps[0]["targets"][0]["template_id"], "step_gold")
        self.assertAlmostEqual(steps[0]["win_chance_delta"], 0.20)

    def test_path_plan_uses_top_encounter_recommendation(self):
        state = {
            "hero": "Vanessa",
            "day": 3,
            "level": 3,
            "gold": 4,
            "health_max": 300,
            "phase": "ChoiceState",
            "current_encounter": None,
            "offered_encounters": [
                {"template_id": "mob", "title": "Boar"},
                {"template_id": "event", "title": "Gambler"},
            ],
            "choice_context": {"kind": "shop_choice"},
            "board": [],
            "stash": [],
        }
        recs = {
            "encounter_recommendations": [
                {
                    "template_id": "mob",
                    "title": "Boar",
                    "card_type": "TCardEncounterCombat",
                    "score": 80,
                    "reasons": ["Hoge slaagkans (82%) tegen Boar"],
                    "choice_value": {"value": 5.5, "parts": [{"type": "gold", "amount": 1}]},
                },
                {
                    "template_id": "event",
                    "title": "Gambler",
                    "card_type": "TCardEncounterEvent",
                    "score": 40,
                    "reasons": ["Algemene shop / encounter keuze"],
                    "choice_value": None,
                },
            ]
        }
        steps = plan.build_plan(state, self.gd, recs, lang="nl")
        self.assertEqual(len(steps), 1)
        step = steps[0]
        self.assertEqual(step["screen"], "path")
        self.assertEqual(step["type"], "choice")
        self.assertEqual(step["text"], "Kies Boar.")
        self.assertEqual(step["reason"], "Hoge slaagkans (82%) tegen Boar")
        self.assertAlmostEqual(step["win_chance_delta"], 0.055)
        self.assertEqual(step["targets"][0]["template_id"], "mob")

        steps_en = plan.build_plan(state, self.gd, recs, lang="en")
        self.assertEqual(steps_en[0]["text"], "Choose Boar.")

    def test_detect_screen_and_empty_plan(self):
        self.assertEqual(
            plan.detect_screen(
                {
                    "offered_items": [{"template_id": "piranha"}],
                    "offered_encounters": [],
                    "choice_context": {"kind": "item_shop"},
                },
                self.gd,
            ),
            "shop",
        )
        self.assertEqual(
            plan.detect_screen(
                {
                    "offered_encounters": [{"template_id": "step_gold"}],
                    "current_encounter": {"title": "Gambler"},
                    "choice_context": {"kind": "event"},
                },
                self.gd,
            ),
            "event",
        )
        self.assertEqual(
            plan.detect_screen(
                {
                    "offered_encounters": [{"template_id": "mob"}],
                    "current_encounter": None,
                    "choice_context": {"kind": "shop_choice"},
                },
                self.gd,
            ),
            "path",
        )
        self.assertEqual(
            plan.build_plan(
                {"phase": "CombatState", "board": [], "offered_items": [], "offered_encounters": []},
                self.gd,
                {},
            ),
            [],
        )


class TestEncounterChoiceValueIntegration(unittest.TestCase):
    """recommend_encounters gebruikt choice_value voor event-/padopties (HOME-214)."""

    @classmethod
    def setUpClass(cls):
        from backend import config
        from backend.gamedata import GameData

        if not config.GAME_DATA_DB.exists():
            raise unittest.SkipTest("GameData.db niet gevonden")
        cls.gd = GameData(config.GAME_DATA_DB)

    def setUp(self):
        i18n.set_language("nl")
        choice_value.clear_cache()

    def tearDown(self):
        i18n.set_language("nl")

    def test_event_steps_ranked_by_choice_value(self):
        step_by_title = {
            e.title: e
            for e in self.gd.encounters_by_id.values()
            if e.card_type == "TCardEncounterStep"
        }
        gold = step_by_title.get("Wish for Wealth")
        xp = step_by_title.get("Meditation")
        if gold is None or xp is None:
            self.skipTest("event-stappen niet gevonden in GameData")
        offers = [{"template_id": xp.id}, {"template_id": gold.id}]
        recs = optimizer.recommend_encounters("Vanessa", [], offers, [], self.gd, day=2)
        by_id = {r["template_id"]: r for r in recs}
        for rec in recs:
            self.assertIsNotNone(rec["choice_value"])
            self.assertIn("value", rec["choice_value"])
            self.assertIn("win_chance_delta", rec)
        # 10 goud is op dag 2 meer waard dan 1 XP; choice_value bepaalt de volgorde.
        self.assertGreater(
            by_id[gold.id]["choice_value"]["value"],
            by_id[xp.id]["choice_value"]["value"],
        )
        self.assertEqual(recs[0]["template_id"], gold.id)
        self.assertGreater(
            by_id[gold.id]["win_chance_delta"],
            by_id[xp.id]["win_chance_delta"],
        )
        self.assertTrue(
            any("winstkanspunten" in reason for reason in by_id[gold.id]["reasons"])
        )

    def test_options_without_outcomes_get_no_choice_value(self):
        def scored(enc):
            return any(
                isinstance(o, dict)
                and str(o.get("type") or o.get("kind") or "").lower()
                in optimizer._CHOICE_SCORED_TYPES
                for o in choice_value.parse_outcomes(enc.description)
            )

        other = next(
            e
            for e in self.gd.playable_encounters
            if e.card_type != "TCardEncounterStep" and not scored(e)
        )
        recs = optimizer.recommend_encounters(
            "Vanessa", [], [{"template_id": other.id}], [], self.gd, day=2
        )
        self.assertEqual(len(recs), 1)
        self.assertIsNone(recs[0]["choice_value"])
        self.assertIsNone(recs[0]["win_chance_delta"])


if __name__ == "__main__":
    unittest.main()
