"""Tests voor backend.shop_advice (reroll-, verkoop- en enchantmentadvies)."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend import i18n, shop_advice as sa  # noqa: E402
from backend.gamedata import SIZE_TO_SLOTS  # noqa: E402
from backend.log_watcher import OwnedItem  # noqa: E402


def make_card(
    cid: str,
    title: str,
    damage: float,
    *,
    size: str = "Small",
    tags: tuple[str, ...] = (),
    heroes: tuple[str, ...] = ("Vanessa",),
    cooldown: int = 2000,
    structure: list | None = None,
    tooltips: list[str] | None = None,
    enchantments: dict | None = None,
):
    attrs = {"CooldownMax": cooldown, "DamageAmount": damage, "Multicast": 1}
    tiers = {
        "Bronze": dict(attrs),
        "Silver": {**attrs, "DamageAmount": damage * 2},
        "Gold": {**attrs, "DamageAmount": damage * 4},
    }
    return SimpleNamespace(
        id=cid,
        title=title,
        internal_name=title,
        size=size,
        slots=SIZE_TO_SLOTS[size],
        starting_tier="Bronze",
        heroes=list(heroes),
        tags=list(tags),
        hidden_tags=[],
        cooldown_ms=cooldown,
        tier_attributes=tiers,
        tooltips=list(tooltips if tooltips is not None else [f"Deal {damage:g} Damage"]),
        positional_rules=[],
        produces=set(),
        references=set(),
        is_playable=True,
        is_combat_item=True,
        has_self_charge_trigger=False,
        has_scaling=False,
        enchantments=enchantments or {},
        active_enchantment="",
        wants_heated=False,
        wants_chilled=False,
        structure=list(structure or []),
    )


def make_monster(eid: str, hp: int, damage: float = 50, cooldown: int = 3000):
    card = make_card(f"mob_{eid}", f"Monster {eid}", damage, heroes=(), cooldown=cooldown)
    monster = SimpleNamespace(
        encounter_id=eid,
        title=eid,
        level=1,
        health_max=hp,
        spawning_eligibility="Always",
        items=[SimpleNamespace(template_id=card.id, tier="Bronze", enchantment="", socket=0)],
        skills=[],
        slot_effects={},
    )
    return card, monster


class FakeGD:
    def __init__(self, cards, monsters, enchant_effects=None):
        self.items_by_id = {c.id: c for c in cards}
        self.playable_items = list(cards)
        self.monsters_by_encounter_id = {m.encounter_id: m for m in monsters}
        self.enchant_effects = enchant_effects or {}

    def get_effective_item(self, tid, enchant=None):
        card = self.items_by_id.get(tid)
        if card is None:
            return None
        if enchant and (tid, enchant) in self.enchant_effects:
            return self.enchant_effects[(tid, enchant)]
        return card

    def get_item(self, tid):
        return self.items_by_id.get(tid)

    def get_skill(self, tid):
        return None


def owned(iid: str, card, *, section: str = "Player", tier: str = "Bronze", enchantment: str = "", socket: int = 0):
    return OwnedItem(
        instance_id=iid,
        template_id=card.id,
        title=card.title,
        size=card.size,
        slots=card.slots,
        tier=tier,
        socket=socket,
        section=section,
        enchantment=enchantment,
    )


def make_fixture():
    cards = []
    monsters = []
    for eid, hp in (("m1", 100), ("m2", 300)):
        mcard, monster = make_monster(eid, hp)
        cards.append(mcard)
        monsters.append(monster)
    cards += [
        make_card("weak1", "Weak1", 1, tags=("Weapon",)),
        make_card("weak2", "Weak2", 2, tags=("Weapon",)),
        make_card("weak3", "Weak3", 3, tags=("Weapon",)),
        make_card("mid", "Mid", 20, tags=("Weapon",)),
        make_card("strong1", "Strong1", 40, tags=("Weapon",)),
        make_card("strong2", "Strong2", 60, tags=("Weapon",)),
        make_card("strong3", "Strong3", 80, tags=("Weapon",)),
    ]
    gd = FakeGD(cards, monsters)
    by_id = {c.id: c for c in cards}
    return gd, by_id


class TestRerollAdvice(unittest.TestCase):
    def setUp(self):
        self.gd, self.cards = make_fixture()
        self.board = [owned("o1", self.cards["weak1"], socket=0)]
        self.weak_offers = [
            {"template_id": "weak1"},
            {"template_id": "weak2"},
            {"template_id": "weak3"},
        ]

    def test_advises_reroll_when_offers_are_weak(self):
        res = sa.reroll_advice(
            self.weak_offers,
            self.gd,
            owned_items=self.board,
            hero="Vanessa",
            day=1,
            gold=10,
            reroll_cost=1,
        )
        self.assertTrue(res["possible"])
        self.assertTrue(res["should_reroll"])
        self.assertEqual(res["verdict"], "reroll")
        self.assertGreater(res["expected_best"], res["best_now"])
        self.assertGreater(res["gain"], 0)
        self.assertGreater(res["gain_gold"], res["cost"])
        self.assertEqual(res["gold_left"], 9)
        self.assertEqual(res["pool_size"], 7)
        self.assertIn("verdict", res)
        self.assertTrue(res["reason"])
        # Pool-aanname: held, gedeelde tag/grootte en aangeboden tier.
        ass = res["assumption"]
        self.assertEqual(ass["shared_tag"], "Weapon")
        self.assertEqual(ass["shared_size"], "Small")
        self.assertEqual(ass["tiers"], ["Bronze"])
        self.assertEqual(ass["hero"], "Vanessa")
        self.assertTrue(any("pool" in a.lower() for a in res["assumptions"]))

    def test_advises_keep_when_current_offer_is_best_of_pool(self):
        offers = [
            {"template_id": "strong3"},
            {"template_id": "weak2"},
            {"template_id": "weak3"},
        ]
        res = sa.reroll_advice(
            offers,
            self.gd,
            owned_items=self.board,
            hero="Vanessa",
            day=1,
            gold=10,
            reroll_cost=1,
        )
        self.assertTrue(res["possible"])
        self.assertFalse(res["should_reroll"])
        self.assertEqual(res["verdict"], "keep")
        self.assertLessEqual(res["gain"], 0.0)
        self.assertLess(res["expected_best"], res["best_now"])

    def test_cannot_afford_reroll(self):
        res = sa.reroll_advice(
            self.weak_offers,
            self.gd,
            owned_items=self.board,
            hero="Vanessa",
            day=1,
            gold=0,
            reroll_cost=1,
        )
        self.assertFalse(res["should_reroll"])
        self.assertEqual(res["verdict"], "cannot_afford")
        self.assertIn("1", res["reason"])

    def test_cannot_afford_skips_simulation(self):
        with patch.object(sa, "_compare_values", side_effect=AssertionError("geen simulatie verwacht")):
            res = sa.reroll_advice(
                self.weak_offers,
                self.gd,
                owned_items=self.board,
                hero="Vanessa",
                day=1,
                gold=0,
                reroll_cost=1,
            )
        self.assertFalse(res["should_reroll"])
        self.assertEqual(res["verdict"], "cannot_afford")
        self.assertEqual(res["pool_size"], 0)
        self.assertEqual(res["pool"], [])

    def test_negative_offers_are_clamped(self):
        def fake_compare(base_spec, candidate_specs, gamedata, day, **kwargs):
            return [-0.10 for _ in candidate_specs], [None for _ in candidate_specs], {}

        with patch.object(sa, "_compare_values", side_effect=fake_compare):
            res = sa.reroll_advice(
                self.weak_offers,
                self.gd,
                owned_items=self.board,
                hero="Vanessa",
                day=1,
                gold=10,
                reroll_cost=1,
            )
        self.assertEqual(res["best_now"], 0.0)
        self.assertEqual(res["expected_best"], 0.0)
        self.assertTrue(all(p["effective_value"] >= 0.0 for p in res["pool"]))
        self.assertLessEqual(res["gain"], 0.0)
        self.assertFalse(res["should_reroll"])
        self.assertEqual(res["verdict"], "keep")

    def test_no_offers_or_no_rerolls_left(self):
        empty = sa.reroll_advice(
            [],
            self.gd,
            owned_items=self.board,
            gold=5,
            reroll_cost=1,
        )
        self.assertFalse(empty["possible"])
        self.assertEqual(empty["verdict"], "unavailable")
        none_left = sa.reroll_advice(
            self.weak_offers,
            self.gd,
            owned_items=self.board,
            gold=5,
            reroll_cost=1,
            rerolls_remaining=0,
        )
        self.assertFalse(none_left["possible"])
        self.assertFalse(none_left["should_reroll"])

    def test_accepts_run_state(self):
        state = SimpleNamespace(
            hero="Vanessa",
            day=1,
            gold=10,
            reroll_cost=1,
            rerolls_remaining=2,
            board=self.board,
            stash=[],
            skills=[],
            slot_effects={},
            max_board_slots=4,
            health_max=300,
            offered_items=self.weak_offers,
        )
        res = sa.reroll_advice(state, self.gd)
        self.assertTrue(res["should_reroll"])
        full = sa.shop_advice(state, self.gd)
        self.assertIn("reroll", full)
        self.assertIn("sell", full)
        self.assertIn("sell_plays", full)
        self.assertIn("enchant", full)
        self.assertTrue(full["reroll"]["should_reroll"])

    def test_pool_requires_hero_and_shared_tag(self):
        other = make_card("other_hero", "OtherHero", 50, tags=("Weapon",), heroes=("Dooley",))
        other_tag = make_card("other_tag", "OtherTag", 50, tags=("Shield",), heroes=("Vanessa",))
        other_size = make_card("other_size", "OtherSize", 50, size="Large", tags=("Weapon",), heroes=("Vanessa",))
        gd = FakeGD(list(self.gd.playable_items) + [other, other_tag, other_size], list(self.gd.monsters_by_encounter_id.values()))
        res = sa.reroll_advice(
            self.weak_offers,
            gd,
            owned_items=self.board,
            hero="Vanessa",
            day=1,
            gold=10,
            reroll_cost=1,
        )
        pool_ids = {p["template_id"] for p in res["pool"]}
        self.assertNotIn("other_hero", pool_ids)
        self.assertNotIn("other_tag", pool_ids)
        self.assertNotIn("other_size", pool_ids)


class TestSellAdvice(unittest.TestCase):
    def setUp(self):
        self.gd, self.cards = make_fixture()

    def test_no_sell_without_reason(self):
        board = [owned("o1", self.cards["weak1"], socket=0)]
        res = sa.rank_sell(board, self.gd, hero="Vanessa", day=1, gold=0)
        self.assertEqual(len(res), 1)
        self.assertEqual(res[0]["verdict"], "keep")
        self.assertFalse(res[0]["should_sell"])
        self.assertEqual(res[0]["reasons"], [])
        self.assertEqual(res[0]["sell_price"], 1)
        self.assertIn("Behouden", res[0]["reason"])

    def test_sell_for_space_when_board_is_full(self):
        board = [owned("o1", self.cards["mid"], socket=0)]
        stash = [owned("o2", self.cards["strong1"], section="Storage", socket=1)]
        res = sa.rank_sell(
            board + stash,
            self.gd,
            hero="Vanessa",
            day=1,
            gold=0,
            max_slots=1,
        )
        by_title = {r["title"]: r for r in res}
        mid = by_title["Mid"]
        self.assertTrue(mid["should_sell"])
        self.assertIn("space", mid["reasons"])
        self.assertIn("Strong1", mid["reason"])
        self.assertFalse(by_title["Strong1"]["should_sell"])

    def test_sell_for_purchase_gold(self):
        stash = [owned("o1", self.cards["weak1"], section="Storage", socket=1)]
        res = sa.rank_sell(
            stash,
            self.gd,
            hero="Vanessa",
            day=1,
            gold=1,
            offered_items=[{"template_id": "strong1"}],
            max_slots=1,
        )
        self.assertEqual(res[0]["verdict"], "sell")
        self.assertIn("purchase", res[0]["reasons"])
        self.assertIn("2", res[0]["reason"])

    def test_on_sell_gold_is_extra_payment(self):
        entry = {
            "Trigger": {"$type": "TTriggerOnCardSold"},
            "Action": {
                "$type": "TActionPlayerModifyAttribute",
                "AttributeType": "Gold",
                "Operation": "Add",
                "Value": {"$type": "TFixedValue", "Value": 2.0},
            },
        }
        package = make_card(
            "package",
            "Package",
            0,
            tooltips=["When you sell this, gain 2 Gold"],
            structure=[SimpleNamespace(abilities={"0": entry}, auras={})],
        )
        gd = FakeGD(list(self.gd.playable_items) + [package], list(self.gd.monsters_by_encounter_id.values()))
        res = sa.rank_sell(
            [owned("p1", package, section="Storage", socket=1)],
            gd,
            hero="Vanessa",
            day=1,
            gold=0,
        )
        self.assertEqual(res[0]["verdict"], "sell")
        self.assertIn("extra", res[0]["reasons"])
        self.assertEqual(res[0]["on_sell"]["bonus_gold"], 2.0)
        self.assertTrue(res[0]["on_sell"]["has_effect"])
        self.assertIn("Package", res[0]["title"])

    def test_on_sell_board_buff_weighs_in(self):
        entry = {
            "Trigger": {"$type": "TTriggerOnCardSold"},
            "Action": {
                "$type": "TActionCardModifyAttribute",
                "AttributeType": "DamageAmount",
                "Operation": "Add",
                "Value": {"$type": "TFixedValue", "Value": 50.0},
                "Target": {
                    "$type": "TTargetCardXMost",
                    "TargetMode": "LeftMostCard",
                    "Conditions": {
                        "$type": "TCardConditionalTag",
                        "Tags": ["Weapon"],
                        "Operator": "Any",
                        "IsNot": False,
                    },
                },
            },
        }
        eagle = make_card(
            "eagle",
            "Eagle",
            0,
            tooltips=["When you sell this, your leftmost Weapon gains 50 Damage"],
            structure=[SimpleNamespace(abilities={"0": entry}, auras={})],
        )
        gd = FakeGD(list(self.gd.playable_items) + [eagle], list(self.gd.monsters_by_encounter_id.values()))
        board = [owned("o1", self.cards["weak1"], socket=0)]
        stash = [owned("e1", eagle, section="Storage", socket=1)]
        res = sa.rank_sell(board + stash, gd, hero="Vanessa", day=1, gold=0)
        eagle_row = next(r for r in res if r["title"] == "Eagle")
        self.assertEqual(eagle_row["verdict"], "sell")
        self.assertIn("extra", eagle_row["reasons"])
        self.assertGreater(eagle_row["on_sell"]["bonus_win_chance"], 0.0)
        self.assertEqual(eagle_row["on_sell"]["targets"][0]["title"], "Weak1")
        plays = sa.sell_plays(board + stash, gd, hero="Vanessa", day=1)
        self.assertEqual(len(plays), 1)
        self.assertEqual(plays[0]["title"], "Eagle")
        self.assertGreater(plays[0]["gain"], 0.0)
        self.assertEqual(plays[0]["targets"][0]["title"], "Weak1")

    def test_ranked_weak_to_strong(self):
        board = [
            owned("o1", self.cards["weak1"], socket=0),
            owned("o2", self.cards["strong1"], socket=1),
        ]
        res = sa.rank_sell(board, self.gd, hero="Vanessa", day=1, gold=0)
        values = [r["contribution"] for r in res]
        self.assertEqual([r["title"] for r in res], ["Weak1", "Strong1"])
        self.assertLess(values[0], values[1])
        self.assertEqual([r["rank"] for r in res], [1, 2])


class TestEnchantAdvice(unittest.TestCase):
    def setUp(self):
        cards = []
        monsters = []
        for eid, hp in (("m1", 100), ("m2", 300)):
            mcard, monster = make_monster(eid, hp)
            cards.append(mcard)
            monsters.append(monster)
        ench = {"Fiery": SimpleNamespace(tooltips=["+40 Damage"], attributes={"DamageAmount": 40})}
        self.sword = make_card("sword", "Sword", 10, tags=("Weapon",), enchantments=ench)
        self.shield = make_card("shield", "Shield", 5, tags=("Shield",), enchantments=ench)
        self.sword_e = make_card("sword", "Sword", 50, tags=("Weapon",), enchantments=ench)
        self.shield_e = make_card("shield", "Shield", 10, tags=("Shield",), enchantments=ench)
        self.gd = FakeGD(
            cards + [self.sword, self.shield],
            monsters,
            {("sword", "Fiery"): self.sword_e, ("shield", "Fiery"): self.shield_e},
        )
        self.board = [
            owned("s1", self.sword, socket=0),
            owned("s2", self.shield, socket=1),
        ]

    def test_best_target_has_largest_gain(self):
        res = sa.rank_enchant("Fiery", self.board, self.gd, hero="Vanessa", day=1)
        self.assertEqual(len(res), 2)
        self.assertEqual(res[0]["title"], "Sword")
        self.assertTrue(res[0]["is_best"])
        self.assertEqual(res[0]["rank"], 1)
        self.assertGreater(res[0]["gain"], res[1]["gain"])
        self.assertGreater(res[0]["gain"], 0.0)
        self.assertIn("Fiery", res[0]["reason"])

    def test_enchant_advice_points_to_best_target(self):
        out = sa.enchant_advice("Fiery", self.board, self.gd, hero="Vanessa", day=1)
        self.assertEqual(out["verdict"], "enchant")
        self.assertEqual(out["best_instance_id"], "s1")
        self.assertEqual(out["best_title"], "Sword")
        self.assertGreater(out["best_gain"], 0.0)
        self.assertEqual(out["targets"][0]["instance_id"], "s1")

    def test_skips_items_that_cannot_take_enchantment(self):
        plain = make_card(
            "plain",
            "Plain",
            10,
            enchantments={"Heavy": SimpleNamespace(tooltips=["+1"], attributes={})},
        )
        gd = FakeGD([plain], [], {})
        res = sa.rank_enchant("Fiery", [owned("p1", plain)], gd)
        self.assertEqual(res, [])
        out = sa.enchant_advice("Fiery", [owned("p1", plain)], gd)
        self.assertEqual(out["verdict"], "keep")
        self.assertIsNone(out["best"])

    def test_skips_already_enchanted_items(self):
        board = [
            owned("s1", self.sword, socket=0, enchantment="Icy"),
            owned("s2", self.shield, socket=1),
        ]
        res = sa.rank_enchant("Fiery", board, self.gd, hero="Vanessa", day=1)
        self.assertEqual([r["instance_id"] for r in res], ["s2"])

    def test_stash_gain_is_enchantment_only(self):
        ench = {"Fiery": SimpleNamespace(tooltips=["+40 Damage"], attributes={"DamageAmount": 40})}
        hammer = make_card("hammer", "Hammer", 80, tags=("Weapon",), enchantments=ench)
        hammer_e = make_card("hammer", "Hammer", 80, tags=("Weapon",), enchantments=ench)
        gd = FakeGD(
            list(self.gd.playable_items) + [hammer],
            list(self.gd.monsters_by_encounter_id.values()),
            {("sword", "Fiery"): self.sword_e, ("hammer", "Fiery"): hammer_e},
        )
        board = [owned("s1", self.sword, socket=0)]
        stash = [owned("h1", hammer, section="Storage", socket=1)]
        res = sa.rank_enchant("Fiery", board + stash, gd, hero="Vanessa", day=1)
        by_title = {r["title"]: r for r in res}
        self.assertEqual(by_title["Hammer"]["gain"], 0.0)
        self.assertGreater(by_title["Sword"]["gain"], by_title["Hammer"]["gain"])
        self.assertEqual(res[0]["title"], "Sword")
        self.assertTrue(res[0]["is_best"])


class TestLocalization(unittest.TestCase):
    def tearDown(self):
        i18n.set_language("nl")

    def test_english_texts(self):
        i18n.set_language("en")
        gd, cards = make_fixture()
        board = [owned("o1", cards["weak1"], socket=0)]
        res = sa.reroll_advice(
            [{"template_id": "strong3"}, {"template_id": "weak2"}, {"template_id": "weak3"}],
            gd,
            owned_items=board,
            hero="Vanessa",
            day=1,
            gold=10,
            reroll_cost=1,
        )
        self.assertTrue(res["reason"].startswith("Do not reroll:"))
        self.assertIn("pool assumption", res["assumptions"][0])

        board = [owned("o1", cards["weak1"], socket=0)]
        sell = sa.rank_sell(board, gd, hero="Vanessa", day=1, gold=0)
        self.assertIn("Keep:", sell[0]["reason"])
        self.assertEqual(sell[0]["verdict_text"], "Keep")


if __name__ == "__main__":
    unittest.main()
