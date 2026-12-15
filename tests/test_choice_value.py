"""Tests voor backend.choice_value (HOME-213)."""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend import choice_value as cv  # noqa: E402
from backend import combat_sim as cs  # noqa: E402
from backend import sim_eval  # noqa: E402


def make_card(
    cid: str,
    title: str,
    damage: float,
    cooldown_ms: int,
    *,
    size: str = "Small",
    slots: int = 1,
    tier: str = "Bronze",
    tags: tuple[str, ...] = (),
    hidden_tags: tuple[str, ...] = (),
    crit: float = 0.0,
    buy_price: float | None = None,
) -> SimpleNamespace:
    attrs: dict = {"CooldownMax": cooldown_ms, "DamageAmount": damage}
    if crit:
        attrs["CritChance"] = crit
    if buy_price is not None:
        attrs["BuyPrice"] = buy_price
    return SimpleNamespace(
        id=cid,
        title=title,
        internal_name=title,
        size=size,
        slots=slots,
        starting_tier=tier,
        heroes=[],
        tags=list(tags),
        hidden_tags=list(hidden_tags),
        cooldown_ms=cooldown_ms,
        tier_attributes={tier: attrs},
        tooltips=[f"Deal {damage:g} Damage"],
        positional_rules=[],
        produces=set(),
        references=set(),
        is_playable=True,
        art_key="",
        is_combat_item=True,
        has_self_charge_trigger=False,
        has_scaling=False,
        enchantments={},
        active_enchantment="",
        wants_heated=False,
        wants_chilled=False,
        structure=[],
    )


def make_monster(eid: str, level: int, hp: int, item_id: str = "m") -> SimpleNamespace:
    return SimpleNamespace(
        encounter_id=eid,
        title=eid,
        level=level,
        health_max=hp,
        spawning_eligibility="Always",
        items=[SimpleNamespace(template_id=item_id, tier="Bronze", enchantment="", socket=0)],
        skills=[],
        slot_effects={},
    )


class FakeGD:
    def __init__(self, cards, monsters):
        self.cards = {c.id: c for c in cards}
        self.playable_items = list(cards)
        self.monsters_by_encounter_id = {m.encounter_id: m for m in monsters}
        self.db_path = None

    def get_effective_item(self, tid, enchantment=None):
        return self.cards.get(tid)

    def get_item(self, tid):
        return self.cards.get(tid)

    def get_skill(self, tid):
        return None


def fake_gd() -> FakeGD:
    player_weapon = make_card("p", "Sword", 20, 2000, tags=("Weapon",), buy_price=2)
    monster_weapon = make_card("m", "Club", 15, 1000, buy_price=2)
    strong = make_card("s", "Big Axe", 80, 2000, tags=("Weapon",), buy_price=4)
    weak = make_card("w", "Dagger", 5, 2000, tags=("Weapon",), buy_price=2)
    return FakeGD(
        [player_weapon, monster_weapon, strong, weak],
        [make_monster("m1", 3, 400, "m"), make_monster("m2", 3, 400, "m")],
    )


class TestValuationPure(unittest.TestCase):
    def setUp(self):
        cv.clear_cache()
        sim_eval.clear_cache()

    def ctx(self, **kw):
        base = dict(
            gamedata=None,
            player=None,
            day=1,
            days_total=10,
            level=1,
            xp_into_level=0,
            xp_per_level=8,
            gold_value=2.0,
            average_item_value=12.0,
            hp_point_rate=0.05,
            assumed_combat_duration_s=8.0,
            level_health_increase=100.0,
            spike_multiplier=1.5,
        )
        base.update(kw)
        return cv.ValuationContext(**base)

    def test_income_early_beats_one_time_gold(self):
        ctx = self.ctx(day=1)
        opts = [
            {"id": "gold", "title": "Bag of Gold", "outcomes": [{"type": "gold", "amount": 10}]},
            {"id": "income", "title": "Sponsored", "outcomes": [{"type": "income", "amount": 2}]},
        ]
        ranked = cv.rate_options(opts, ctx)
        # 2 inkomen/dag × 9 resterende dagen × 2 punt/goud = 36 > 10 goud × 2 = 20
        self.assertEqual([o.option_id for o in ranked], ["income", "gold"])
        self.assertAlmostEqual(ranked[0].value, 36.0)
        self.assertAlmostEqual(ranked[1].value, 20.0)
        self.assertEqual(ranked[0].rank, 1)

    def test_income_late_is_worth_less_than_one_time_gold(self):
        ctx = self.ctx(day=9)
        gold = cv.value_option({"outcomes": [{"type": "gold", "amount": 10}]}, ctx)
        income = cv.value_option({"outcomes": [{"type": "income", "amount": 1}]}, ctx)
        # op dag 9 is er nog 1 dag: 1 × 1 × 2 = 2 < 20
        self.assertAlmostEqual(income.value, 2.0)
        self.assertGreater(gold.value, income.value)

    def test_mixed_types_add_up_and_win(self):
        ctx = self.ctx(day=1)
        plain = cv.value_option({"outcomes": [{"type": "gold", "amount": 8}]}, ctx)
        mixed = cv.value_option(
            {
                "outcomes": [
                    {"type": "gold", "amount": 8},
                    {"type": "max_health", "amount": 20},
                    {"type": "xp", "amount": 1},
                ]
            },
            ctx,
        )
        xp_value = (100.0 * 0.05 + 12.0) / 8.0
        self.assertAlmostEqual(mixed.value, plain.value + 20 * 0.05 + xp_value)
        self.assertGreater(mixed.value, plain.value)
        self.assertEqual(len(mixed.parts), 3)

    def test_xp_values_next_level_and_power_spikes(self):
        # 1 XP voorbij level 3 (bijna level 4, een power spike) is veel waard
        near_spike = self.ctx(level=3, xp_into_level=7, level_health_increase=250.0)
        v_near = cv.value_option({"outcomes": [{"type": "xp", "amount": 1}]}, near_spike).value
        # verwacht: level 4 = 250 HP × 0.05 + 12 × 1.5 = 12.5 + 18 = 30.5
        self.assertAlmostEqual(v_near, 30.5)

        # zelfde level maar 0/8 richting level 4: 1 XP is 1/8 van 30.5
        far_spike = self.ctx(level=3, xp_into_level=0, level_health_increase=250.0)
        v_far = cv.value_option({"outcomes": [{"type": "xp", "amount": 1}]}, far_spike).value
        self.assertAlmostEqual(v_far, 30.5 / 8.0)

        # level 5 is geen spike: 12.5 + 12 = 24.5 per level, 1 XP = 24.5/8
        normal = self.ctx(level=4, xp_into_level=7, level_health_increase=250.0)
        v_normal = cv.value_option({"outcomes": [{"type": "xp", "amount": 1}]}, normal).value
        self.assertAlmostEqual(v_normal, 250.0 * 0.05 + 12.0)
        self.assertGreater(v_near, v_normal)

    def test_max_health_percent_and_fallback_duration(self):
        ctx = self.ctx(max_hp=400, hp_point_rate=0.05)
        val = cv.value_option("Gain 10% of your Max Health for the rest of the day", ctx)
        self.assertAlmostEqual(val.value, 40 * 0.05)
        self.assertTrue(val.parts[0]["temporary"])
        self.assertIn("8.0s", val.parts[0]["formula"])
        self.assertEqual(val.assumptions["assumed_combat_duration_s"], 8.0)

    def test_cost_and_affordability(self):
        ctx = self.ctx(day=1, gold_balance=6)
        make_wish = cv.value_option({"title": "Make a Wish", "text": "(Cost 10 Gold) Get 3 random items"}, ctx)
        self.assertEqual([p["type"] for p in make_wish.parts], ["gold", "items"])
        self.assertFalse(make_wish.affordable)
        self.assertEqual(make_wish.cost_gold, 10.0)
        self.assertLess(make_wish.parts[0]["value"], 0)
        # niet-betaalbare optie zakt onder een betaalbare met lagere waarde
        ranked = cv.rate_options(
            [
                {"id": "wish", "text": "(Cost 10 Gold) Get 3 random items"},
                {"id": "small", "outcomes": [{"type": "gold", "amount": 1}]},
            ],
            ctx,
        )
        self.assertEqual([o.option_id for o in ranked], ["small", "wish"])

    def test_unknown_outcome_is_unscored_and_not_scored(self):
        ctx = self.ctx()
        val = cv.value_option({"outcomes": [{"type": "gold", "amount": 5}, {"type": "skill"}]}, ctx)
        self.assertAlmostEqual(val.value, 10.0)
        self.assertEqual(len(val.unscored), 1)

    def test_assumptions_are_returned_and_serializable(self):
        ctx = self.ctx(day=4)
        val = cv.value_option({"title": "Bag", "outcomes": [{"type": "gold", "amount": 5}]}, ctx)
        assumptions = val.assumptions
        for key in (
            "unit",
            "gold_value",
            "days_remaining",
            "hp_point_rate",
            "assumed_combat_duration_s",
            "xp_per_level",
            "spike_levels",
            "level",
            "xp_into_level",
            "average_item_value",
        ):
            self.assertIn(key, assumptions)
        self.assertEqual(assumptions["days_remaining"], 6)
        json.dumps(val.to_dict())  # moet JSON-serialiseerbaar zijn


class TestParsing(unittest.TestCase):
    def test_parse_common_descriptions(self):
        self.assertEqual(cv.parse_outcomes("Gain 10 Gold"), [{"type": "gold", "amount": 10.0}])
        outcomes = cv.parse_outcomes("Lose 1 Income and gain 9 Gold")
        self.assertIn({"type": "income", "amount": -1.0}, outcomes)
        self.assertIn({"type": "gold", "amount": 9.0}, outcomes)
        self.assertIn({"type": "xp", "amount": 2.0}, cv.parse_outcomes("Gain 2 XP and +10% Max Health"))
        self.assertIn({"type": "max_health", "percent": 10.0}, cv.parse_outcomes("Gain 2 XP and +10% Max Health"))
        wish = cv.parse_outcomes("(Cost 14 Gold) Get 5 random items")
        self.assertIn({"type": "gold", "amount": -14.0, "cost": True}, wish)
        self.assertIn({"type": "item", "count": 5.0}, wish)
        buff = cv.parse_outcomes("A Weapon gains 5 Damage")
        self.assertEqual(buff[0]["type"], "item_buff")
        self.assertEqual(buff[0]["attribute"], "DamageAmount")
        self.assertEqual(buff[0]["value"], 5.0)
        self.assertEqual(buff[0]["tags"], ["Weapon"])
        cd = cv.parse_outcomes("Reduce your Foods' Cooldowns by 5%")
        self.assertEqual(cd[0]["op"], "PercentSubtract")
        self.assertEqual(cd[0]["attribute"], "CooldownMax")
        self.assertEqual(cd[0]["tags"], ["Food"])

    def test_parse_unknown_buff_is_unscored(self):
        outs = cv.parse_outcomes("Your items permanently gain 4")
        self.assertEqual(outs[0]["type"], "unknown")

    def test_outcomes_from_step_structured_and_fallback(self):
        raw_gold = {
            "Localization": {"Description": {"Text": "Gain {ability.0} Gold"}},
            "Abilities": {
                "0": {
                    "Action": {
                        "$type": "TActionPlayerModifyAttribute",
                        "AttributeType": "Gold",
                        "Operation": "Add",
                        "Value": {"$type": "TFixedValue", "Value": 12.0},
                    }
                }
            },
        }
        self.assertEqual(cv.outcomes_from_step(raw_gold), [{"type": "gold", "amount": 12.0}])

        raw_buff = {
            "Localization": {"Description": {"Text": "Your Poison items gain 3"}},
            "Abilities": {
                "0": {
                    "Action": {
                        "$type": "TActionCardModifyAttribute",
                        "AttributeType": "PoisonApplyAmount",
                        "Operation": "Add",
                        "Value": {"$type": "TFixedValue", "Value": 3.0},
                        "Target": {
                            "Conditions": {
                                "$type": "TCardConditionalHiddenTag",
                                "Tags": ["Poison"],
                            }
                        },
                    }
                }
            },
        }
        out = cv.outcomes_from_step(raw_buff)
        self.assertEqual(out[0]["type"], "item_buff")
        self.assertEqual(out[0]["attribute"], "PoisonApplyAmount")
        self.assertEqual(out[0]["tags"], ["Poison"])

        raw_text = {"Localization": {"Description": {"Text": "Gain 4 Gold"}}, "Abilities": {}}
        self.assertEqual(cv.outcomes_from_step(raw_text), [{"type": "gold", "amount": 4.0}])


class TestSimBased(unittest.TestCase):
    def setUp(self):
        cv.clear_cache()
        sim_eval.clear_cache()
        self.gd = fake_gd()
        self.player = cs._build_combatant("Speler", 300, self.gd, [("p", "Bronze", "", None)], [])

    def test_factors_from_game_board(self):
        ctx = cv.ValuationContext(
            gamedata=self.gd,
            player=self.player,
            day=3,
            gold_value=None,
            average_item_value=None,
            hp_point_rate=None,
            budget_ms=400.0,
            max_sample_items=4,
            runs=60,
        )
        factors = cv.get_factors(ctx)
        self.assertGreater(factors.gold_value, 0)
        self.assertGreater(factors.average_item_value, 0)
        self.assertGreater(factors.hp_point_rate, 0)
        self.assertGreater(factors.assumed_combat_duration_s, 0)
        self.assertGreaterEqual(factors.sample_items, 1)

    def test_item_buff_values_board_with_minus_without(self):
        ctx = cv.ValuationContext(
            gamedata=self.gd,
            player=self.player,
            day=3,
            budget_ms=600.0,
            max_sample_items=2,
            runs=60,
        )
        # basisbord verliest van het monster; +20 schade laat het winnen
        base = cv.value_option({"outcomes": []}, ctx)
        self.assertAlmostEqual(base.value, 0.0)
        buff = cv.value_option(
            {
                "outcomes": [
                    {
                        "type": "item_buff",
                        "attribute": "DamageAmount",
                        "value": 20,
                        "op": "Add",
                        "tags": ["Weapon"],
                    }
                ]
            },
            ctx,
        )
        self.assertGreater(buff.value, 0)
        self.assertEqual(buff.parts[0]["type"], "item_buff")
        self.assertIn("bord met buff - bord zonder via sim_eval", buff.parts[0]["formula"])
        json.dumps(buff.to_dict())

    def test_explicit_item_value_against_current_board(self):
        ctx = cv.ValuationContext(
            gamedata=self.gd,
            player=self.player,
            day=3,
            budget_ms=600.0,
            max_sample_items=2,
            runs=60,
        )
        strong = cv.value_option({"outcomes": [{"type": "item", "count": 1, "item_ids": ["s"]}]}, ctx)
        weak = cv.value_option({"outcomes": [{"type": "item", "count": 1, "item_ids": ["w"]}]}, ctx)
        self.assertGreater(strong.value, weak.value)
        self.assertGreater(strong.value, 0)


class TestRealData(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from backend import config
        from backend.gamedata import GameData

        if not config.GAME_DATA_DB.exists():
            raise unittest.SkipTest("GameData.db niet gevonden")
        cls.gd = GameData(config.GAME_DATA_DB)

    def setUp(self):
        cv.clear_cache()
        sim_eval.clear_cache()

    def test_game_mode_values_from_data(self):
        info = cv._game_mode_info(self.gd)
        self.assertEqual(info["days_total"], 10)
        self.assertEqual(info["xp_per_level"], 8)
        self.assertGreater(info["level_health_increase"].get(4, 0), 0)
        self.assertIn("Small", info["buy_prices"])

    def test_real_steps_parse(self):
        steps = [e for e in self.gd.encounters_by_id.values() if e.card_type == "TCardEncounterStep"]
        by_title = {e.title: e for e in steps}
        if "Wish for Wealth" in by_title:
            outs = cv.parse_outcomes(by_title["Wish for Wealth"].description)
            self.assertIn({"type": "gold", "amount": 10.0}, outs)
        buffs = [cv.parse_outcomes(e.description) for e in steps if "gains 5 Damage" in e.description]
        self.assertTrue(any(o and o[0]["type"] == "item_buff" for o in buffs))

    def test_real_board_factors(self):
        pool = [
            c
            for c in self.gd.playable_items
            if c.is_combat_item and c.cooldown_ms > 0 and not c.title.startswith("[")
        ]
        chosen = [pool[0], pool[len(pool) // 2]]
        spec = cs._build_combatant(
            "T", 300, self.gd, [(c.id, c.starting_tier, "", None) for c in chosen], []
        )
        ctx = cv.ValuationContext(
            gamedata=self.gd,
            player=spec,
            day=4,
            budget_ms=500.0,
            max_sample_items=2,
            runs=40,
        )
        factors = cv.get_factors(ctx)
        self.assertGreater(factors.gold_value, 0)
        self.assertGreater(factors.average_item_value, 0)
        self.assertGreater(factors.hp_point_rate, 0)


if __name__ == "__main__":
    unittest.main()
