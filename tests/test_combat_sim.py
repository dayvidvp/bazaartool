"""Deterministic tests for backend.combat_sim (handmade combatants, no game install needed)."""

from __future__ import annotations

import random
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend import combat_sim as cs  # noqa: E402
from backend.gamedata import CardItem  # noqa: E402


def weapon(title: str, cd_ms: int, dmg: float, pos: int = 0, **kw) -> cs.ItemSpec:
    return cs.ItemSpec(title=title, cooldown_ms=cd_ms, position=pos, on_use=[cs.Effect("damage", dmg)], **kw)


def card(cid: str, title: str, tooltips: list[str], attrs: dict, tags=(), slots=1) -> CardItem:
    return CardItem(
        id=cid,
        title=title,
        internal_name=title,
        size="Small",
        slots=slots,
        starting_tier="Bronze",
        heroes=["Common"],
        tags=list(tags),
        hidden_tags=[],
        cooldown_ms=int(attrs.get("CooldownMax") or 0),
        tier_attributes={"Bronze": dict(attrs), "Silver": {**attrs, "DamageAmount": attrs.get("DamageAmount", 0) * 2}},
        tooltips=tooltips,
    )


def tiered_card(cid: str, title: str, tooltips: list[str], tiers: dict[str, dict], *, starting="Bronze", tags=(), slots=1) -> CardItem:
    """Card with explicit per-tier attributes (tier values are not doubled)."""
    return CardItem(
        id=cid,
        title=title,
        internal_name=title,
        size="Small",
        slots=slots,
        starting_tier=starting,
        heroes=["Common"],
        tags=list(tags),
        hidden_tags=[],
        cooldown_ms=int(tiers[starting].get("CooldownMax") or 0),
        tier_attributes=tiers,
        tooltips=tooltips,
    )


class FakeGameData:
    def __init__(self, items: list[CardItem], skills: list = ()) -> None:
        self.items = {c.id: c for c in items}
        self.skills = {s.id: s for s in skills}
        self.playable_items = items

    def get_effective_item(self, tid, enchantment=None):
        return self.items.get(tid)

    def get_skill(self, tid):
        return self.skills.get(tid)


class TestParsing(unittest.TestCase):
    def test_actions_use_tier_attributes(self):
        eff = cs.parse_action("Deal 10 Damage", {"DamageAmount": 25})
        self.assertEqual((eff.kind, eff.amount), ("damage", 25.0))
        eff = cs.parse_action("Shield 20", {})
        self.assertEqual((eff.kind, eff.amount), ("shield", 20.0))
        eff = cs.parse_action("Haste adjacent items 2s seconds", {"HasteAmount": 2000, "HasteTargets": 2})
        self.assertEqual((eff.kind, eff.amount, eff.target), ("haste", 2000.0, "adjacent"))
        eff = cs.parse_action("Slow an item 1s second(s)", {"SlowAmount": 1000, "SlowTargets": 1})
        self.assertEqual((eff.kind, eff.target, eff.count), ("slow", "random", 1))
        eff = cs.parse_action("Haste another item 1s second", {"HasteAmount": 1000})
        self.assertTrue(eff.exclude_self)
        self.assertEqual(cs.parse_action("Charge this 2s second(s)", {}).target, "self")

    def test_unsupported_lines_return_none(self):
        self.assertIsNone(cs.parse_action("Burn equal to this item's value", {}))
        self.assertIsNone(cs.parse_action("This has +1 Multicast for each adjacent Food", {}))
        self.assertIsNone(cs.parse_trigger("When you sell a Property, this gains 6 value", {}))

    def test_triggers(self):
        t = cs.parse_trigger("When you use an adjacent item, Charge this 1s second(s)", {"ChargeAmount": 1000})
        self.assertEqual((t.event, t.scope, t.effect.kind, t.effect.target), ("use", "adjacent", "charge", "self"))
        t = cs.parse_trigger("When you Shield or Regen, Burn 6", {"BurnApplyAmount": 6})
        self.assertEqual(t.event, "shield|regen")
        t = cs.parse_trigger("When you Crit, Burn 3", {"BurnApplyAmount": 3})
        self.assertEqual((t.event, t.effect.amount), ("crit", 3.0))
        t = cs.parse_trigger("At the start of each fight, Shield 50", {})
        self.assertEqual(t.event, "fight_start")

    def test_item_spec_from_card_reports_unsupported_and_slot_conditions(self):
        c = card(
            "x",
            "Burrito",
            ["Shield 20", "Burn 3", "Heated: Deal 5 Damage", "Gain 25 Max Health"],
            {"CooldownMax": 3000, "ShieldApplyAmount": 20, "BurnApplyAmount": 3, "DamageAmount": 5},
        )
        unsup: dict[str, int] = {}
        spec = cs.item_spec_from_card(c, "Bronze", 0, "", unsup)
        self.assertEqual([e.kind for e in spec.on_use if not e.condition], ["shield", "burn"])
        self.assertEqual(list(unsup), ["Burrito: Gain 25 Max Health"])
        heated = cs.item_spec_from_card(c, "Bronze", 0, "Heated", {})
        self.assertEqual([e.kind for e in heated.on_use], ["shield", "burn", "damage"])
        silver = cs.item_spec_from_card(c, "Silver", 0, "Heated", {})
        self.assertEqual(silver.on_use[2].amount, 10.0)


class TestSimulation(unittest.TestCase):
    def test_stronger_weapon_wins_deterministically(self):
        p = cs.CombatantSpec("P", 100, items=[weapon("Sword", 1000, 20)])
        m = cs.CombatantSpec("M", 100, items=[weapon("Claw", 1000, 10)])
        r = cs.simulate(p, m, runs=200, seed=1, time_budget_ms=None)
        self.assertTrue(r.deterministic)
        self.assertEqual((r.runs, r.win_rate, r.ci_low, r.ci_high), (1, 1.0, 1.0, 1.0))
        # P hits at 1..5s (dead at 5s), M dealt 4x10 before -> 60 hp left (same-tick: P fires first)
        self.assertAlmostEqual(r.avg_duration, 5.0, places=6)
        self.assertAlmostEqual(r.avg_hp_left, 60.0, places=6)

    def test_shield_absorbs_damage(self):
        p = cs.CombatantSpec("P", 100, items=[weapon("Sword", 1000, 20)])
        m = cs.CombatantSpec("M", 100, shield=40, items=[weapon("Claw", 1000, 10)])
        r = cs.simulate(p, m, seed=1, time_budget_ms=None)
        self.assertAlmostEqual(r.avg_duration, 7.0, places=6)

    def test_poison_burn_regen_and_sandstorm(self):
        # Nothing but a poison item: 5 poison/s accumulates every 2s.
        p = cs.CombatantSpec("P", 200, items=[cs.ItemSpec("Vial", 2000, on_use=[cs.Effect("poison", 5)])])
        m = cs.CombatantSpec("M", 200, regen=1)
        r = cs.simulate(p, m, seed=1, time_budget_ms=None)
        self.assertEqual(r.win_rate, 1.0)
        # Burn decays: a single 4-burn deals 4+3+2+1 = 10.
        f = cs._Fight(cs.CombatantSpec("P", 50), cs.CombatantSpec("M", 50), cs.random.Random(0))
        f.sides[1].burn = 4
        for n in range(1, 6):
            f.pulse(n)
        self.assertEqual(f.sides[1].hp, 40)
        # Two empty boards: sandstorm kills both at the same time -> draw.
        r = cs.simulate(cs.CombatantSpec("P", 100), cs.CombatantSpec("M", 100), seed=1, time_budget_ms=None)
        self.assertEqual((r.win_rate, r.draws), (0.0, 1))
        self.assertGreater(r.avg_duration, cs.SANDSTORM_START_S)

    def test_haste_slow_freeze_charge(self):
        # Charge from an adjacent trigger speeds the weapon up enough to win the race.
        fast = weapon("Sword", 2000, 20, pos=0)
        helper = cs.ItemSpec(
            "Whetstone", 1000, position=1, on_use=[cs.Effect("charge", 1000, target="adjacent")]
        )
        p = cs.CombatantSpec("P", 100, items=[fast, helper])
        m = cs.CombatantSpec("M", 100, items=[weapon("Claw", 1000, 15)])
        self.assertEqual(cs.simulate(p, m, seed=1, time_budget_ms=None).win_rate, 1.0)
        p2 = cs.CombatantSpec("P", 100, items=[weapon("Sword", 2000, 20)])
        self.assertEqual(cs.simulate(p2, m, seed=1, time_budget_ms=None).win_rate, 0.0)
        # Freezing the enemy weapon flips a lost fight.
        freezer = cs.ItemSpec("Ice", 1000, position=1, on_use=[cs.Effect("freeze", 1000, target="random")])
        p3 = cs.CombatantSpec("P", 100, items=[weapon("Sword", 2000, 20), freezer])
        self.assertEqual(cs.simulate(p3, m, seed=1, time_budget_ms=None).win_rate, 1.0)

    def test_ammo_multicast_lifesteal(self):
        it = weapon("Gun", 1000, 10, ammo_max=2, multicast=2)
        f = cs._Fight(cs.CombatantSpec("P", 100, items=[it]), cs.CombatantSpec("M", 1000), cs.random.Random(0))
        f.use_item(f.sides[0].items[0])
        f.use_item(f.sides[0].items[0])
        self.assertEqual(f.sides[1].hp, 980)  # 2 ammo -> only 2 shots
        ls = weapon("Leech", 1000, 10, lifesteal=True)
        f = cs._Fight(cs.CombatantSpec("P", 100, items=[ls]), cs.CombatantSpec("M", 100), cs.random.Random(0))
        f.sides[0].hp = 50
        f.use_item(f.sides[0].items[0])
        self.assertEqual(f.sides[0].hp, 60)

    def test_monte_carlo_with_crit_is_seed_deterministic(self):
        p = cs.CombatantSpec("P", 100, items=[weapon("Dagger", 1000, 10, crit_chance=0.5)])
        m = cs.CombatantSpec("M", 100, items=[weapon("Claw", 1000, 15)])
        a = cs.simulate(p, m, runs=200, seed=42, time_budget_ms=None)
        b = cs.simulate(p, m, runs=200, seed=42, time_budget_ms=None)
        self.assertFalse(a.deterministic)
        self.assertEqual(a.to_dict() | {"elapsed_ms": 0}, b.to_dict() | {"elapsed_ms": 0})
        self.assertTrue(0.0 < a.win_rate < 1.0)
        self.assertLessEqual(a.ci_low, a.win_rate)
        self.assertGreaterEqual(a.ci_high, a.win_rate)
        self.assertEqual(a.runs, 200)

    def test_early_stop_on_one_sided_fight(self):
        p = cs.CombatantSpec("P", 100, items=[weapon("Dagger", 1000, 50, crit_chance=0.1)])
        m = cs.CombatantSpec("M", 100, items=[weapon("Claw", 1000, 1)])
        r = cs.simulate(p, m, runs=200, seed=1, time_budget_ms=None)
        self.assertEqual(r.win_rate, 1.0)
        self.assertLess(r.runs, 200)

    def test_fight_start_and_use_triggers(self):
        armor = cs.ItemSpec(
            "Armor", 0, triggers=[cs.Trigger("fight_start", cs.Effect("shield", 50))]
        )
        p = cs.CombatantSpec("P", 100, items=[weapon("Sword", 1000, 20, pos=1), armor])
        m = cs.CombatantSpec("M", 130, items=[weapon("Claw", 1000, 20)])
        # Without armor P dies at 5s; with 50 shield P (150 eff. HP) outlives M (dead at 7s).
        self.assertEqual(cs.simulate(p, m, seed=1, time_budget_ms=None).win_rate, 1.0)
        bare = cs.CombatantSpec("P", 100, items=[weapon("Sword", 1000, 20, pos=1)])
        self.assertEqual(cs.simulate(bare, m, seed=1, time_budget_ms=None).win_rate, 0.0)


class TestHome199Mechanics(unittest.TestCase):
    """HOME-199: self-destroying bombs, Spiked Buckler, Shoe Blade and Cooler."""

    def test_destroy_trigger_and_action_parse(self):
        eff = cs.parse_action("Destroy this")
        self.assertEqual((eff.kind, eff.target), ("destroy", "self"))
        self.assertIsNone(cs.parse_action("Destroy an enemy item"))
        trig = cs.parse_trigger("When this is destroyed, Burn 6", {"BurnApplyAmount": 6})
        self.assertEqual(
            (trig.event, trig.scope, trig.effect.kind, trig.effect.amount),
            ("destroyed", "self", "burn", 6.0),
        )

    def test_fire_bomb_and_firecrackers_destroy_themselves_and_fire_once(self):
        bomb = tiered_card(
            "fire-bomb",
            "Fire Bomb",
            ["When this is destroyed, Burn 6", "Destroy this"],
            {
                "Bronze": {"CooldownMax": 4000, "BurnApplyAmount": 6, "DisableTargets": 1},
                "Silver": {"CooldownMax": 4000, "BurnApplyAmount": 9, "DisableTargets": 1},
            },
        )
        uns: dict[str, int] = {}
        spec = cs.item_spec_from_card(bomb, "Bronze", 0, "", uns)
        self.assertEqual(uns, {})
        self.assertEqual([e.kind for e in spec.on_use], ["destroy"])
        fight = cs._Fight(cs.CombatantSpec("P", 100, items=[spec]), cs.CombatantSpec("M", 100), random.Random(0))
        item = fight.sides[0].items[0]
        fight.use_item(item)
        self.assertTrue(item.destroyed)
        self.assertFalse(item.active())
        self.assertEqual(fight.sides[1].burn, 6.0)
        fight.use_item(item)  # destroyed items cannot be used again
        self.assertEqual(fight.sides[1].burn, 6.0)
        silver = cs.item_spec_from_card(bomb, "Silver", 0, "", {})
        self.assertEqual(silver.triggers[0].effect.amount, 9.0)

        cracker = tiered_card(
            "firecrackers",
            "Firecrackers",
            ["When this is destroyed, deal 25 Damage", "Destroy this"],
            {
                "Bronze": {"CooldownMax": 4000, "DamageAmount": 25, "DisableTargets": 1},
                "Silver": {"CooldownMax": 4000, "DamageAmount": 50, "DisableTargets": 1},
            },
        )
        uns2: dict[str, int] = {}
        cspec = cs.item_spec_from_card(cracker, "Silver", 0, "", uns2)
        self.assertEqual(uns2, {})
        fight = cs._Fight(cs.CombatantSpec("P", 100, items=[cspec]), cs.CombatantSpec("M", 100), random.Random(0))
        item = fight.sides[0].items[0]
        fight.use_item(item)
        self.assertEqual(fight.sides[1].hp, 50.0)  # 50 damage, once
        self.assertTrue(item.destroyed)
        self.assertFalse(item.active())

    def test_flashbang_and_ice_bomb_on_destroyed_effects(self):
        flash = tiered_card(
            "flashbang",
            "Flashbang",
            ["When this is destroyed, Slow all enemy items 1s second(s)", "Destroy this"],
            {
                "Silver": {"CooldownMax": 6000, "SlowAmount": 1000, "DisableTargets": 1},
                "Gold": {"CooldownMax": 6000, "SlowAmount": 2000, "DisableTargets": 1},
            },
            starting="Silver",
        )
        uns: dict[str, int] = {}
        spec = cs.item_spec_from_card(flash, "Silver", 0, "", uns)
        self.assertEqual(uns, {})
        self.assertEqual(
            (spec.triggers[0].effect.kind, spec.triggers[0].effect.target, spec.triggers[0].effect.amount),
            ("slow", "all", 1000.0),
        )
        enemy = [cs.ItemSpec(f"E{i}", 1000, position=i, on_use=[cs.Effect("damage", 1)]) for i in range(2)]
        fight = cs._Fight(cs.CombatantSpec("P", 100, items=[spec]), cs.CombatantSpec("M", 100, items=enemy), random.Random(0))
        item = fight.sides[0].items[0]
        fight.use_item(item)
        self.assertTrue(item.destroyed)
        self.assertEqual([e.slow for e in fight.sides[1].items], [1.0, 1.0])

        ice = tiered_card(
            "ice-bomb",
            "Ice Bomb",
            ["When this is destroyed, Freeze 1s item(s) 1s second(s)", "Destroy this"],
            {
                "Gold": {"CooldownMax": 4000, "FreezeAmount": 1000, "FreezeTargets": 1, "DisableTargets": 1},
                "Diamond": {"CooldownMax": 4000, "FreezeAmount": 1000, "FreezeTargets": 2, "DisableTargets": 1},
            },
            starting="Gold",
        )
        uns3: dict[str, int] = {}
        gold = cs.item_spec_from_card(ice, "Gold", 0, "", uns3)
        self.assertEqual(uns3, {})
        self.assertEqual((gold.triggers[0].effect.kind, gold.triggers[0].effect.count), ("freeze", 1))
        diamond = cs.item_spec_from_card(ice, "Diamond", 0, "", {})
        self.assertEqual(diamond.triggers[0].effect.count, 2)
        enemy = [cs.ItemSpec(f"E{i}", 1000, position=i, on_use=[cs.Effect("damage", 1)]) for i in range(3)]
        fight = cs._Fight(cs.CombatantSpec("P", 100, items=[diamond]), cs.CombatantSpec("M", 100, items=enemy), random.Random(0))
        item = fight.sides[0].items[0]
        fight.use_item(item)
        self.assertTrue(item.destroyed)
        self.assertEqual(sum(1 for e in fight.sides[1].items if e.freeze == 1.0), 2)

    def test_spiked_buckler_damage_equals_its_shield(self):
        buckler = tiered_card(
            "spiked-buckler",
            "Spiked Buckler",
            [
                "Deal Damage equal to this item's Shield",
                "Shield 25",
                "When you sell this, your items gain +5 Damage and +5 Shield for the rest of the day",
            ],
            {
                "Bronze": {"CooldownMax": 5000, "DamageAmount": 0, "ShieldApplyAmount": 25, "Custom_0": 5},
                "Silver": {"CooldownMax": 5000, "DamageAmount": 0, "ShieldApplyAmount": 50, "Custom_0": 10},
            },
            tags=["Weapon"],
            slots=2,
        )
        uns: dict[str, int] = {}
        bronze = cs.item_spec_from_card(buckler, "Bronze", 0, "", uns)
        self.assertEqual([(e.kind, e.amount) for e in bronze.on_use], [("damage", 25.0), ("shield", 25.0)])
        self.assertNotIn("Spiked Buckler: Deal Damage equal to this item's Shield", uns)
        self.assertNotIn("Spiked Buckler: Shield 25", uns)
        self.assertIn(
            "Spiked Buckler: When you sell this, your items gain +5 Damage and +5 Shield for the rest of the day",
            uns,
        )
        silver = cs.item_spec_from_card(buckler, "Silver", 0, "", {})
        self.assertEqual([e.amount for e in silver.on_use], [50.0, 50.0])
        fight = cs._Fight(cs.CombatantSpec("P", 100, items=[bronze]), cs.CombatantSpec("M", 100), random.Random(0))
        fight.use_item(fight.sides[0].items[0])
        self.assertEqual(fight.sides[1].hp, 75.0)
        self.assertEqual(fight.sides[0].shield, 25.0)

    def test_shoe_blade_guaranteed_crit_for_first_uses(self):
        blade = tiered_card(
            "shoe-blade",
            "Shoe Blade",
            ["Deal 25 Damage", "This has +100% Crit Chance for its first 1 use(s) each fight"],
            {
                "Bronze": {"CooldownMax": 5000, "DamageAmount": 25, "Custom_0": 0, "Custom_1": 1},
                "Silver": {"CooldownMax": 5000, "DamageAmount": 25, "Custom_0": 0, "Custom_1": 2},
                "Gold": {"CooldownMax": 5000, "DamageAmount": 25, "Custom_0": 0, "Custom_1": 3},
            },
            tags=["Weapon", "Apparel"],
        )
        uns: dict[str, int] = {}
        bronze = cs.item_spec_from_card(blade, "Bronze", 0, "", uns)
        silver = cs.item_spec_from_card(blade, "Silver", 0, "", {})
        gold = cs.item_spec_from_card(blade, "Gold", 0, "", {})
        self.assertEqual(uns, {})
        self.assertEqual((bronze.cooldown_ms, bronze.on_use[0].amount), (5000, 25.0))
        self.assertEqual((bronze.first_uses_crit_chance, bronze.first_uses_crit_count), (1.0, 1))
        self.assertEqual((silver.first_uses_crit_count, gold.first_uses_crit_count), (2, 3))
        self.assertTrue(cs._is_deterministic(cs.CombatantSpec("P", 100, items=[silver])))
        fight = cs._Fight(cs.CombatantSpec("P", 100, items=[silver]), cs.CombatantSpec("M", 500), random.Random(0))
        item = fight.sides[0].items[0]
        fight.use_item(item)
        self.assertEqual(fight.sides[1].hp, 450.0)  # crit: 50
        fight.use_item(item)
        self.assertEqual(fight.sides[1].hp, 400.0)  # crit: 50
        fight.use_item(item)
        self.assertEqual(fight.sides[1].hp, 375.0)  # no crit left: 25

    def test_cooler_shield_per_chilled_item_and_chills_another(self):
        cooler_card = tiered_card(
            "cooler",
            "Cooler",
            ["Shield 30 for each Chilled item you have", "Chilled: Chill another item"],
            {
                "Silver": {"CooldownMax": 4000, "Multicast": 1, "ShieldApplyAmount": 0, "Custom_0": 30},
                "Gold": {"CooldownMax": 4000, "Multicast": 1, "ShieldApplyAmount": 0, "Custom_0": 60},
            },
            starting="Silver",
            tags=["Tool"],
            slots=2,
        )
        uns: dict[str, int] = {}
        silver = cs.item_spec_from_card(cooler_card, "Silver", 1, "Chilled", uns)
        self.assertEqual(uns, {})
        self.assertEqual([(e.kind, e.per_item_attr) for e in silver.on_use], [("shield", "chilled"), ("chill", "")])
        self.assertEqual(silver.on_use[0].amount, 30.0)
        gold = cs.item_spec_from_card(cooler_card, "Gold", 1, "Chilled", {})
        self.assertEqual(gold.on_use[0].amount, 60.0)
        plain = cs.item_spec_from_card(cooler_card, "Silver", 1, "", {})
        self.assertEqual([e.kind for e in plain.on_use if not e.condition], ["shield"])

        chilled_weapon = cs.ItemSpec("A", 2000, position=0, slot_effect="Chilled", on_use=[cs.Effect("damage", 1)])
        plain_weapon = cs.ItemSpec("B", 2000, position=2, on_use=[cs.Effect("damage", 1)])
        fight = cs._Fight(
            cs.CombatantSpec("P", 100, items=[chilled_weapon, silver, plain_weapon]),
            cs.CombatantSpec("M", 500),
            random.Random(0),
        )
        cooler = fight.sides[0].items[1]
        fight.use_item(cooler)
        self.assertEqual(fight.sides[0].shield, 60.0)  # 30 x (chilled A + chilled Cooler)
        self.assertTrue(fight.sides[0].items[2].chilled)  # "Chill another item"
        fight.use_item(cooler)
        self.assertEqual(fight.sides[0].shield, 150.0)  # + 30 x 3 chilled items


class TestHome200Mechanics(unittest.TestCase):
    """HOME-200: Refractor scaling and Rage/Enraged effects."""

    def test_parse_refractor_scaling_and_rage_actions(self):
        refractor = tiered_card(
            "refractor",
            "Refractor",
            ["Deal 30 Damage", "When you Haste, Slow, Freeze, Burn or Poison, this gains 8"],
            {
                "Bronze": {"CooldownMax": 6000, "DamageAmount": 30, "Custom_0": 8},
                "Silver": {"CooldownMax": 6000, "DamageAmount": 30, "Custom_0": 16},
            },
            tags=["Weapon"],
        )
        uns: dict[str, int] = {}
        bronze = cs.item_spec_from_card(refractor, "Bronze", 0, "", uns)
        self.assertEqual(uns, {})
        trg = bronze.triggers[0]
        self.assertEqual(
            (trg.event, trg.effect.kind, trg.effect.attr, trg.effect.mode, trg.effect.amount),
            ("haste|slow|freeze|burn|poison", "buff", "damage", "add", 8.0),
        )
        silver = cs.item_spec_from_card(refractor, "Silver", 0, "", {})
        self.assertEqual(silver.triggers[0].effect.amount, 16.0)

        eff = cs.parse_action("Gain 20 Rage", {})
        self.assertEqual((eff.kind, eff.amount), ("rage", 20.0))
        eff = cs.parse_action("Gain {ability.0} Rage", {"RageApplyAmount": 15})
        self.assertEqual((eff.kind, eff.amount), ("rage", 15.0))
        self.assertIsNone(cs.parse_action("Gain 25 Max Health", {}))

        t = cs.parse_trigger("When you use a Small item, gain 3 Rage", {"RageApplyAmount": 3})
        self.assertEqual((t.event, t.size, t.effect.kind, t.effect.amount), ("use", "Small", "rage", 3.0))
        t = cs.parse_trigger("When you gain Rage, Charge this 1s second(s)", {"ChargeAmount": 1000})
        self.assertEqual((t.event, t.effect.kind, t.effect.target, t.effect.amount), ("rage", "charge", "self", 1000.0))
        t = cs.parse_trigger("When you stop being Enraged, Heal for 15% of your Max Health", {})
        self.assertEqual((t.event, t.effect.kind, t.effect.per, t.effect.amount), ("enrage_end", "heal", "max_hp_pct", 15.0))
        t = cs.parse_trigger(
            "When you Enrage, Haste your Friends 2s seconds",
            {"HasteAmount": 2000, "HasteTargets": 10},
            ["Friend", "Weapon"],
        )
        self.assertEqual((t.event, t.effect.kind, t.effect.target, t.effect.tag, t.effect.amount), ("enrage", "haste", "all", "Friend", 2000.0))
        t = cs.parse_trigger(
            "When you use a Friend or non-Weapon item, gain 6 Rage and Shield 15",
            {"RageApplyAmount": 6, "ShieldApplyAmount": 15},
            ["Friend", "Weapon"],
        )
        self.assertEqual((t.tags_any, t.exclude_tag, t.effect.kind, t.effect.amount), (("Friend",), "Weapon", "rage", 6.0))
        self.assertEqual((t.extra_effects[0].kind, t.extra_effects[0].amount), ("shield", 15.0))

    def test_refractor_scales_on_each_event_and_use(self):
        refractor = tiered_card(
            "refractor",
            "Refractor",
            ["Deal 30 Damage", "When you Haste, Slow, Freeze, Burn or Poison, this gains 8"],
            {"Bronze": {"CooldownMax": 6000, "DamageAmount": 30, "Custom_0": 8}},
            tags=["Weapon"],
        )
        spec = cs.item_spec_from_card(refractor, "Bronze", 0, "", {})
        for event in ("haste", "slow", "freeze", "burn", "poison"):
            fight = cs._Fight(
                cs.CombatantSpec("P", 1000, items=[spec]),
                cs.CombatantSpec("M", 1000),
                random.Random(0),
            )
            fight._fire_event(0, event, None, 0)
            item = fight.sides[0].items[0]
            fight.use_item(item)
            self.assertEqual(1000 - fight.sides[1].hp, 38.0, event)
        fight = cs._Fight(
            cs.CombatantSpec("P", 1000, items=[spec]),
            cs.CombatantSpec("M", 1000),
            random.Random(0),
        )
        fight.apply(None, 0, cs.Effect("burn", 5), False, 0)
        fight.apply(None, 0, cs.Effect("burn", 5), False, 0)
        item = fight.sides[0].items[0]
        fight.use_item(item)
        self.assertEqual(1000 - fight.sides[1].hp, 46.0)
        self.assertEqual(item.add["damage"], 16.0)

    def test_rage_threshold_enrage_cleanses_and_fires_triggers(self):
        sword = cs.ItemSpec("Sword", 10000, position=0, on_use=[cs.Effect("damage", 10)])
        p = cs.CombatantSpec(
            "P",
            1000,
            items=[sword],
            triggers=[
                cs.Trigger("enrage", cs.Effect("buff", amount=60, target="self", attr="damage")),
                cs.Trigger("enrage_end", cs.Effect("shield", 30)),
            ],
        )
        fight = cs._Fight(p, cs.CombatantSpec("M", 1000), random.Random(0))
        item = fight.sides[0].items[0]
        fight.apply(None, 0, cs.Effect("rage", 50), False, 0)
        self.assertEqual((fight.sides[0].rage, fight.sides[0].enraged_remaining), (50.0, 0.0))
        item.slow = 2.0
        item.freeze = 1.0
        fight.apply(None, 0, cs.Effect("rage", 60), False, 0)
        self.assertEqual((fight.sides[0].rage, fight.sides[0].enraged_remaining), (10.0, 5.0))
        self.assertEqual((item.slow, item.freeze), (0.0, 0.0))
        self.assertEqual(item.add["damage"], 60.0)
        fight.use_item(item)
        self.assertEqual(fight.sides[1].hp, 930.0)
        fight._end_enrage(0)
        self.assertEqual((fight.sides[0].enraged_remaining, fight.sides[0].shield), (0.0, 30.0))

    def test_enrage_expires_after_duration_and_fires_end_trigger(self):
        p = cs.CombatantSpec(
            "P",
            1_000_000,
            items=[cs.ItemSpec("Sword", 1300, position=0, on_use=[cs.Effect("damage", 1)])],
            triggers=[
                cs.Trigger("fight_start", cs.Effect("rage", 100)),
                cs.Trigger("enrage_end", cs.Effect("buff", amount=100, target="self", attr="damage")),
            ],
        )
        out, duration, _hp = cs._Fight(p, cs.CombatantSpec("M", 1000), random.Random(0)).run()
        self.assertEqual(out, 1)
        self.assertAlmostEqual(duration, 16.9, places=6)

    def test_rage_threshold_duration_and_gain_modifiers(self):
        p = cs.CombatantSpec(
            "P",
            1000,
            items=[cs.ItemSpec("Sword", 10000, position=0, on_use=[cs.Effect("damage", 1)])],
            mods=[
                cs.Modifier("rage_max", "add", 25.0, "player"),
                cs.Modifier("enraged_duration", "add", 1.0, "player"),
                cs.Modifier("rage_mult", "multiply", 2.0, "player"),
            ],
        )
        fight = cs._Fight(p, cs.CombatantSpec("M", 1000), random.Random(0))
        self.assertEqual(fight._rage_max(fight.sides[0]), 125.0)
        self.assertEqual(fight._enraged_duration(fight.sides[0]), 6.0)
        fight.apply(None, 0, cs.Effect("rage", 10), False, 0)
        self.assertEqual(fight.sides[0].rage, 20.0)
        fight.apply(None, 0, cs.Effect("rage", 105), False, 0)
        self.assertEqual(fight.sides[0].enraged_remaining, 6.0)

        half = cs.CombatantSpec(
            "P",
            1000,
            mods=[cs.Modifier("enraged_duration", "multiply", 0.5, "player")],
        )
        fight = cs._Fight(half, cs.CombatantSpec("M", 1000), random.Random(0))
        self.assertEqual(fight._enraged_duration(fight.sides[0]), 2.5)

    def test_rage_gain_triggers_and_once_per_fight(self):
        badger = cs.ItemSpec(
            "Badger",
            6000,
            position=0,
            on_use=[cs.Effect("damage", 5)],
            triggers=[cs.Trigger("rage", cs.Effect("charge", 1000, target="self"))],
        )
        fight = cs._Fight(cs.CombatantSpec("P", 1000, items=[badger]), cs.CombatantSpec("M", 1000), random.Random(0))
        item = fight.sides[0].items[0]
        fight.apply(None, 0, cs.Effect("rage", 10), False, 0)
        self.assertEqual((fight.sides[0].rage, item.remaining), (10.0, 5.0))

        mask = cs.ItemSpec(
            "Mask",
            0,
            position=1,
            triggers=[cs.Trigger("use", cs.Effect("rage", 30), once=True)],
        )
        a = weapon("A", 1000, 1, pos=0)
        b = weapon("B", 1000, 1, pos=2)
        fight = cs._Fight(cs.CombatantSpec("P", 1000, items=[a, mask, b]), cs.CombatantSpec("M", 1000), random.Random(0))
        fight.use_item(fight.sides[0].items[0])
        self.assertEqual(fight.sides[0].rage, 30.0)
        fight.use_item(fight.sides[0].items[2])
        self.assertEqual(fight.sides[0].rage, 30.0)

    def test_while_enraged_modifiers_cdr_damage_rage_scaling(self):
        sling = cs.ItemSpec(
            "Sling",
            3000,
            position=0,
            on_use=[cs.Effect("damage", 40)],
            mods=[cs.Modifier("damage", "multiply", 5.0, "self", "enraged")],
        )
        fight = cs._Fight(cs.CombatantSpec("P", 1000, items=[sling]), cs.CombatantSpec("M", 1000), random.Random(0))
        fight.use_item(fight.sides[0].items[0])
        self.assertEqual(fight.sides[1].hp, 960.0)
        fight = cs._Fight(cs.CombatantSpec("P", 1000, items=[sling]), cs.CombatantSpec("M", 1000), random.Random(0))
        fight._start_enrage(0, 0)
        fight.use_item(fight.sides[0].items[0])
        self.assertEqual(fight.sides[1].hp, 800.0)

        cloak = cs.CombatantSpec(
            "P",
            1000,
            mods=[cs.Modifier("damage_taken_pct", "add", 50.0, "player", "enraged")],
        )
        fight = cs._Fight(cloak, cs.CombatantSpec("M", 1000), random.Random(0))
        fight._damage(fight.sides[0], 10)
        self.assertEqual(fight.sides[0].hp, 990.0)
        fight._start_enrage(0, 0)
        fight._damage(fight.sides[0], 10)
        self.assertEqual(fight.sides[0].hp, 985.0)

        saw = cs.ItemSpec("Saw", 4000, position=0, on_use=[cs.Effect("damage", 2.0, per="rage_gained")])
        fight = cs._Fight(cs.CombatantSpec("P", 1000, items=[saw]), cs.CombatantSpec("M", 1000), random.Random(0))
        fight.apply(None, 0, cs.Effect("rage", 60), False, 0)
        fight.use_item(fight.sides[0].items[0])
        self.assertEqual(1000 - fight.sides[1].hp, 120.0)

        sword = cs.ItemSpec("Sword", 10000, position=0, on_use=[cs.Effect("damage", 1)])
        cdr = cs.CombatantSpec("P", 1000, items=[sword], mods=[cs.Modifier("cooldown_pct", "add", 10.0, "all", "enraged")])
        fight = cs._Fight(cdr, cs.CombatantSpec("M", 1000), random.Random(0))
        item = fight.sides[0].items[0]
        self.assertAlmostEqual(fight._item_rate(fight.sides[0], item), 1.0)
        fight._start_enrage(0, 0)
        self.assertAlmostEqual(fight._item_rate(fight.sides[0], item), 1.0 / 0.9)


class TestHome201Mechanics(unittest.TestCase):
    """HOME-201: Flying, Heat/Heated and the Burn interactions."""

    def _fight(self, items, triggers=(), mhp=1000):
        p = cs.CombatantSpec("P", 1000, items=list(items), triggers=list(triggers))
        return cs._Fight(p, cs.CombatantSpec("M", mhp, items=[cs.ItemSpec("Claw", 99000, on_use=[cs.Effect("damage", 1)])]), random.Random(0))

    def test_parse_fly_heat_and_state_actions(self):
        self.assertEqual(cs.parse_action("This starts Flying").target, "self")
        left = cs.parse_action("The item to the left starts Flying")
        self.assertEqual((left.kind, left.target, left.nearest), ("fly", "left", True))
        two = cs.parse_action("{ability.0.targets} items start Flying", {"FlyingTargets": 2})
        self.assertEqual((two.kind, two.target, two.count), ("fly", "random", 2))
        self.assertEqual(cs.parse_action("Adjacent items start Flying").target, "adjacent")
        self.assertEqual(cs.parse_action("Heat adjacent items").kind, "heat")
        charge = cs.parse_action("Charge adjacent Heated items 1s second(s)", {"ChargeAmount": 1000, "ChargeTargets": 2})
        self.assertEqual((charge.kind, charge.state), ("charge", "heated"))
        trg = cs.parse_trigger("When your items start Flying, Burn 3", {"BurnApplyAmount": 3})
        self.assertEqual((trg.event, trg.effect.kind), ("fly_start", "burn"))
        use = cs.parse_trigger("When you use a Flying item, Shield 5", {"ShieldApplyAmount": 5})
        self.assertEqual((use.event, use.tags_any), ("use", ("@Flying",)))

    def test_levitation_pad_hastes_and_flies_nearest_left_item_only(self):
        a = weapon("A", 50000, 1, pos=0)
        b = weapon("B", 50000, 1, pos=1)
        pad = cs.ItemSpec("Pad", 50000, position=2, on_use=[
            cs.Effect("haste", 3000, "left", nearest=True), cs.Effect("fly", 0, "left", nearest=True)])
        f = self._fight([a, b, pad])
        ia, ib, ipad = f.sides[0].items
        f.use_item(ipad)
        self.assertEqual((ia.haste, ib.haste), (0.0, 3.0))
        self.assertEqual((ia.flying, ib.flying, ipad.flying), (False, True, False))

    def test_fly_start_fires_only_for_new_flyers_and_triggers_burn_and_freeze(self):
        trig = [
            cs.Trigger("fly_start", cs.Effect("burn", 3)),
            cs.Trigger("fly_start", cs.Effect("freeze", 500, "random")),
        ]
        sampler = cs.ItemSpec("Sampler", 50000, position=0, on_use=[
            cs.Effect("fly", 0, "random", count=2), cs.Effect("haste", 1000, "all", count=10, exclude_self=True, state="flying")],
            triggers=trig)
        x, y = weapon("X", 50000, 1, pos=1), weapon("Y", 50000, 1, pos=2)
        f = self._fight([sampler, x, y])
        isam, ix, iy = f.sides[0].items
        f.use_item(isam)
        self.assertEqual(sum(i.flying for i in (isam, ix, iy)), 2)
        self.assertEqual(f.sides[1].burn, 6.0)
        self.assertEqual(f.sides[1].items[0].freeze, 1.0)
        # haste only hits flying items other than the sampler
        for it in (ix, iy):
            self.assertEqual(it.haste, 1.0 if it.flying else 0.0)
        f.use_item(isam)  # third item flies now, already-flying ones don't re-trigger
        self.assertEqual(sum(i.flying for i in (isam, ix, iy)), 3)
        self.assertEqual(f.sides[1].burn, 9.0)

    def test_use_flying_item_trigger_and_enraged_instead(self):
        eagle_trg = cs.Trigger("use", cs.Effect("heal", 50, condition="not_enraged"),
                               tags_any=("@Flying",), extra_effects=[cs.Effect("damage", 50, condition="enraged")])
        eagle = cs.ItemSpec("Eagle", 50000, position=0, triggers=[eagle_trg],
                            on_use=[cs.Effect("fly", 0, "random", count=2), cs.Effect("rage", 4, per="flying_items")])
        wing = weapon("Wing", 50000, 1, pos=1)
        f = self._fight([eagle, wing])
        f.sides[0].hp = 500.0
        ie, iw = f.sides[0].items
        f.use_item(iw)  # not flying yet: nothing
        self.assertEqual((f.sides[0].hp, f.sides[1].hp), (500.0, 999.0))
        f.use_item(ie)  # both fly, rage 4*2, eagle (flying) heals
        self.assertEqual(f.sides[0].rage, 8.0)
        self.assertEqual(f.sides[0].hp, 550.0)
        f.sides[0].enraged_remaining = 5.0
        f.use_item(iw)  # flying + enraged: damage instead of heal
        self.assertEqual((f.sides[0].hp, f.sides[1].hp), (550.0, 948.0))

    def test_microwave_heats_adjacent_charges_heated_and_shields_on_heated_use(self):
        a, c = weapon("A", 10000, 1, pos=0), weapon("C", 10000, 1, pos=2)
        far = weapon("Far", 10000, 1, pos=5)
        mw = cs.ItemSpec("Microwave", 3000, position=1, on_use=[
            cs.Effect("charge", 1000, "adjacent", count=2, state="heated"), cs.Effect("heat", 0, "adjacent", count=2)],
            triggers=[cs.Trigger("use", cs.Effect("shield", 20), tags_any=("@Heated",))])
        f = self._fight([a, mw, c, far])
        ia, imw, ic, ifar = f.sides[0].items
        f.use_item(imw)  # nothing heated yet when charging, then adjacent items get heated
        self.assertEqual((ia.heated, ic.heated, ifar.heated, imw.heated), (True, True, False, False))
        self.assertEqual((ia.remaining, ic.remaining), (10.0, 10.0))
        self.assertEqual(f.sides[0].shield, 0.0)
        f.use_item(imw)  # now the heated neighbours are charged
        self.assertEqual((ia.remaining, ic.remaining, ifar.remaining), (9.0, 9.0, 10.0))
        f.use_item(ia)
        self.assertEqual(f.sides[0].shield, 20.0)
        f.use_item(ifar)  # not heated: no shield
        self.assertEqual(f.sides[0].shield, 20.0)

    def test_heated_conditional_line_switches_on_when_item_gets_heated(self):
        burner = tiered_card("b", "Burner", ["Deal 5 Damage", "Heated: Burn 3"], {"Bronze": {"CooldownMax": 4000, "DamageAmount": 5, "BurnApplyAmount": 3}})
        spec = cs.item_spec_from_card(burner, "Bronze", 0, "")
        f = self._fight([spec])
        it = f.sides[0].items[0]
        f.use_item(it)
        self.assertEqual(f.sides[1].burn, 0.0)
        it.heated = True
        f.use_item(it)
        self.assertEqual(f.sides[1].burn, 3.0)
        # statically heated slot: unconditional as before
        spec2 = cs.item_spec_from_card(burner, "Bronze", 0, "Heated")
        g = self._fight([spec2])
        g.use_item(g.sides[0].items[0])
        self.assertEqual(g.sides[1].burn, 3.0)


def tooltip_parser(fn):
    """Draai een test met de tooltip-parser (terugval) in plaats van de gestructureerde Abilities/Auras (HOME-206).

    Deze HOME-199..201-tests controleren de interne weergave van de tooltip-parser; die blijft de terugval voor
    kaarten zonder volledig vertaalbare structuur. Het gedrag van de gestructureerde route staat in
    ``TestStructuredEffects``.
    """
    import functools

    @functools.wraps(fn)
    def wrapper(self, *a, **kw):
        prev = cs.USE_STRUCTURED
        cs.USE_STRUCTURED = False
        try:
            return fn(self, *a, **kw)
        finally:
            cs.USE_STRUCTURED = prev

    return wrapper


class TestWithGameData(unittest.TestCase):
    """Uses the real GameData.db when present (skipped otherwise)."""

    @classmethod
    def setUpClass(cls):
        from backend import config
        from backend.gamedata import GameData

        if not config.GAME_DATA_DB.exists():
            raise unittest.SkipTest("GameData.db niet gevonden")
        cls.gd = GameData(config.GAME_DATA_DB)
        cls.tags = cs._all_tags(cls.gd)

    def test_full_board_within_200ms(self):
        import random

        pool = [c for c in self.gd.playable_items if c.cooldown_ms > 0 and not c.title.startswith("[")]
        rng = random.Random(7)
        for _ in range(5):
            pick = rng.sample(pool, 16)
            p = cs._build_combatant("P", 500, self.gd, [(c.id, c.starting_tier, "", None) for c in pick[:10]], [])
            m = cs._build_combatant("M", 500, self.gd, [(c.id, c.starting_tier, "", None) for c in pick[10:]], [])
            r = cs.simulate(p, m, runs=200, seed=1)
            self.assertLess(r.elapsed_ms, 250)
            self.assertTrue(0.0 <= r.ci_low <= r.win_rate <= r.ci_high <= 1.0)

    @tooltip_parser
    def test_home199_items_use_gamedata_values_without_unsupported_combat_lines(self):
        by_title = {c.title: c for c in self.gd.playable_items}

        def spec(title: str, tier: str = "", slot: str = ""):
            c = by_title[title]
            uns: dict[str, int] = {}
            sp = cs.item_spec_from_card(c, tier or c.starting_tier, 0, slot, uns)
            return sp, uns

        fb, uns = spec("Fire Bomb", "Bronze")
        self.assertEqual(uns, {})
        self.assertEqual((fb.cooldown_ms, fb.triggers[0].effect.amount), (4000, 6.0))
        self.assertEqual(fb.on_use[0].kind, "destroy")
        self.assertEqual(spec("Fire Bomb", "Diamond")[0].triggers[0].effect.amount, 15.0)

        fc, uns = spec("Firecrackers", "Gold")
        self.assertEqual(uns, {})
        self.assertEqual(fc.triggers[0].effect.amount, 100.0)
        self.assertEqual(fc.on_use[0].kind, "destroy")

        fl, uns = spec("Flashbang", "Silver")
        self.assertEqual(uns, {})
        self.assertEqual(
            (fl.triggers[0].effect.kind, fl.triggers[0].effect.target, fl.triggers[0].effect.amount),
            ("slow", "all", 1000.0),
        )
        self.assertEqual(spec("Flashbang", "Diamond")[0].triggers[0].effect.amount, 3000.0)

        ib, uns = spec("Ice Bomb", "Gold")
        self.assertEqual(uns, {})
        self.assertEqual((ib.triggers[0].effect.count, ib.triggers[0].effect.amount), (1, 1000.0))
        self.assertEqual(spec("Ice Bomb", "Diamond")[0].triggers[0].effect.count, 2)

        sb, uns = spec("Spiked Buckler", "Bronze")
        self.assertEqual([(e.kind, e.amount) for e in sb.on_use], [("damage", 25.0), ("shield", 25.0)])
        self.assertTrue(uns)
        self.assertTrue(all("When you sell" in k for k in uns))
        self.assertEqual([e.amount for e in spec("Spiked Buckler", "Gold")[0].on_use], [100.0, 100.0])

        blade, uns = spec("Shoe Blade", "Bronze")
        self.assertEqual(uns, {})
        self.assertEqual((blade.cooldown_ms, blade.on_use[0].amount), (5000, 25.0))
        self.assertEqual((blade.first_uses_crit_chance, blade.first_uses_crit_count), (1.0, 1))
        self.assertEqual(spec("Shoe Blade", "Silver")[0].first_uses_crit_count, 2)
        self.assertEqual(spec("Shoe Blade", "Diamond")[0].first_uses_crit_count, 4)

        cooler, uns = spec("Cooler", "Silver", "Chilled")
        self.assertEqual(uns, {})
        self.assertEqual((cooler.on_use[0].kind, cooler.on_use[0].per_item_attr), ("shield", "chilled"))
        self.assertEqual(cooler.on_use[0].amount, 30.0)
        self.assertEqual(cooler.on_use[1].kind, "chill")
        self.assertEqual(spec("Cooler", "Gold", "Chilled")[0].on_use[0].amount, 60.0)
        self.assertEqual(spec("Cooler", "Diamond", "Chilled")[0].on_use[0].amount, 120.0)
        self.assertEqual(spec("Cooler", "Silver", "")[1], {})
        self.assertEqual([e.kind for e in spec("Cooler", "Silver", "")[0].on_use if not e.condition], ["shield"])

    @tooltip_parser
    def test_home199_board_simulates_without_unsupported_effects(self):
        by_title = {c.title: c for c in self.gd.playable_items}
        board = [
            (by_title["Firecrackers"].id, "Gold", "", 0),
            (by_title["Shoe Blade"].id, "Silver", "", 1),
            (by_title["Fire Bomb"].id, "Silver", "", 2),
            (by_title["Cooler"].id, "Gold", "", 3),
        ]
        p = cs._build_combatant("P", 300, self.gd, board, [], {3: "Chilled"})
        m = cs.CombatantSpec("M", 200, items=[cs.ItemSpec("Claw", 1000, on_use=[cs.Effect("damage", 5)])])
        r = cs.simulate(p, m, seed=1, time_budget_ms=None)
        self.assertEqual(r.unsupported_effects, {})
        self.assertEqual(r.win_rate, 1.0)

        board.append((by_title["Spiked Buckler"].id, "Silver", "", 4))
        p2 = cs._build_combatant("P", 300, self.gd, board, [], {3: "Chilled"})
        r2 = cs.simulate(p2, m, seed=1, time_budget_ms=None)
        self.assertTrue(r2.unsupported_effects)
        self.assertTrue(all("When you sell this" in k for k in r2.unsupported_effects))
        self.assertEqual(r2.win_rate, 1.0)


    @tooltip_parser
    def test_home200_refractor_and_enraged_gamedata_values(self):
        by_title = {c.title: c for c in self.gd.playable_items}

        def spec(title: str, tier: str = "", slot: str = ""):
            c = by_title[title]
            uns: dict[str, int] = {}
            sp = cs.item_spec_from_card(c, tier or c.starting_tier, 0, slot, uns)
            return sp, uns

        ref, uns = spec("Refractor", "Bronze")
        self.assertEqual(uns, {})
        self.assertEqual((ref.cooldown_ms, ref.on_use[0].amount), (6000, 30.0))
        trg = ref.triggers[0]
        self.assertEqual(
            (trg.event, trg.effect.kind, trg.effect.attr, trg.effect.mode, trg.effect.amount),
            ("haste|slow|freeze|burn|poison", "buff", "damage", "add", 8.0),
        )
        for tier, val in (("Silver", 16.0), ("Gold", 32.0), ("Diamond", 64.0)):
            self.assertEqual(spec("Refractor", tier)[0].triggers[0].effect.amount, val)
        fight = cs._Fight(
            cs.CombatantSpec("P", 1000, items=[ref]),
            cs.CombatantSpec("M", 1000),
            random.Random(0),
        )
        fight.apply(None, 0, cs.Effect("burn", 5), False, 0)
        fight.use_item(fight.sides[0].items[0])
        self.assertEqual(fight.sides[1].hp, 962.0)

        sling, uns = spec("Giant Sling", "Silver")
        self.assertEqual(uns, {})
        self.assertTrue(
            any(m.attr == "damage" and m.mode == "multiply" and m.amount == 5.0 and m.condition == "enraged" for m in sling.mods)
        )
        fight = cs._Fight(cs.CombatantSpec("P", 1000, items=[sling]), cs.CombatantSpec("M", 1000), random.Random(0))
        fight._start_enrage(0, 0)
        fight.use_item(fight.sides[0].items[0])
        self.assertEqual(fight.sides[1].hp, 800.0)

        wb, uns = spec("Wrist Blade", "Bronze")
        self.assertEqual(uns, {})
        self.assertEqual(
            [(t.event, t.effect.kind, t.effect.amount) for t in wb.triggers],
            [("crit", "rage", 20.0), ("rage", "buff", 20.0)],
        )
        torch, uns = spec("Torch", "Bronze")
        self.assertEqual(uns, {})
        et = torch.triggers[0]
        self.assertEqual(
            (et.event, et.effect.kind, et.effect.attr, et.effect.mode, et.effect.amount),
            ("enrage", "buff", "burn", "multiply", 2.0),
        )
        rifle, uns = spec("Hunting Rifle", "Silver")
        self.assertEqual(uns, {})
        rt = rifle.triggers[0]
        self.assertEqual(
            (rt.event, rt.effect.kind, rt.effect.per, rt.effect.amount),
            ("enrage", "damage", "self_damage", 2.0),
        )
        karst, uns = spec("Karst", "Silver")
        self.assertEqual(uns, {})
        self.assertTrue(
            any(m.attr == "enraged_duration" and m.mode == "multiply" and m.amount == 0.5 for m in karst.mods)
        )
        kt = karst.triggers[0]
        self.assertEqual(
            (kt.event, kt.tags_any, kt.exclude_tag, kt.effect.kind, kt.effect.amount),
            ("use", ("Friend",), "Weapon", "rage", 6.0),
        )
        self.assertEqual((kt.extra_effects[0].kind, kt.extra_effects[0].amount), ("shield", 15.0))
        hydra, uns = spec("Hydra Tree", "Diamond")
        self.assertEqual(uns, {})
        self.assertTrue(any(m.attr == "rage_max" and m.amount == -25.0 and m.target == "player" for m in hydra.mods))
        self.assertTrue(
            any(m.attr == "multicast" and m.condition == "enraged" and m.target == "all" and m.amount == 1.0 for m in hydra.mods)
        )
        cloak, uns = spec("Forest Cloak", "Silver")
        self.assertEqual(uns, {})
        self.assertTrue(any(m.attr == "max_hp_pct" and m.amount == 20.0 and m.target == "player" for m in cloak.mods))
        self.assertTrue(
            any(m.attr == "damage_taken_pct" and m.amount == 50.0 and m.condition == "enraged" for m in cloak.mods)
        )
        boar, uns = spec("Wild Boar", "Silver")
        self.assertEqual(uns, {})
        self.assertEqual([(e.kind, e.per) for e in boar.on_use], [("shield", ""), ("damage", "own_shield")])
        knife, uns = spec("Double-Bladed Knife", "Bronze")
        self.assertEqual(uns, {})
        self.assertTrue(any(m.attr == "crit" and m.amount == 100.0 and m.condition == "not_enraged" for m in knife.mods))

    @tooltip_parser
    def test_home200_rage_skills_cdr_from_data(self):
        by_skill = {s.title: s for s in self.gd.playable_skills}

        def skill(title: str):
            uns: dict[str, int] = {}
            mods: list = []
            trs = cs._skill_triggers(by_skill[title], uns, self.tags, mods)
            return trs, mods, uns

        for title, pct, amounts in (
            ("Inspired Rage", 5.0, (3.0, 6.0, 9.0)),
            ("Karnok's Rage", 10.0, (4.0, 8.0, 12.0)),
        ):
            trs, mods, uns = skill(title)
            self.assertEqual(uns, {})
            self.assertTrue(
                any(m.attr == "cooldown_pct" and m.mode == "add" and m.amount == pct and m.condition == "enraged" and m.target == "all" for m in mods)
            )
            self.assertEqual(
                [(t.event, t.size, t.effect.kind, t.effect.amount) for t in trs],
                [
                    ("use", "Small", "rage", amounts[0]),
                    ("use", "Medium", "rage", amounts[1]),
                    ("use", "Large", "rage", amounts[2]),
                ],
            )
        trs, mods, uns = skill("Blind Fury")
        self.assertEqual(uns, {})
        self.assertTrue(any(m.attr == "rage_max" and m.amount == 25.0 and m.target == "player" for m in mods))
        self.assertEqual(
            [(t.event, t.effect.kind, t.effect.amount) for t in trs],
            [("fight_start", "rage", 25.0)],
        )
        trs, mods, uns = skill("Extended Rage")
        self.assertEqual(uns, {})
        self.assertEqual([(m.attr, m.mode, m.amount) for m in mods], [("enraged_duration", "add", 1.0)])
        trs, mods, uns = skill("Rage Extender")
        self.assertEqual(uns, {})
        self.assertEqual([(m.attr, m.mode, m.amount) for m in mods], [("enraged_duration", "add", 5.0)])
        trs, mods, uns = skill("Shortened Rage")
        self.assertEqual(uns, {})
        self.assertEqual([(m.attr, m.mode, m.amount) for m in mods], [("enraged_duration", "add", -1.0)])
        for title, attr, amount in (
            ("Peak Rage", "crit", 10.0),
            ("Piercing Temper", "damage", 20.0),
            ("Blight Temper", "poison", 5.0),
            ("Burning Temper", "burn", 5.0),
        ):
            trs, mods, uns = skill(title)
            self.assertEqual(uns, {}, title)
            self.assertTrue(
                any(m.attr == attr and m.amount == amount and m.target == "all" and m.condition == "enraged" for m in mods),
                title,
            )
        trs, mods, uns = skill("Calming Vitality")
        self.assertEqual(uns, {})
        self.assertEqual(
            [(t.event, t.effect.kind, t.effect.per, t.effect.amount) for t in trs],
            [("enrage_end", "heal", "max_hp_pct", 15.0)],
        )
        trs, mods, uns = skill("Adrenaline Rush")
        self.assertEqual(uns, {})
        self.assertEqual(
            (trs[0].event, trs[0].effect.kind, trs[0].effect.target, trs[0].effect.tag, trs[0].effect.amount),
            ("enrage", "charge", "all", "Weapon", 1000.0),
        )
        trs, mods, uns = skill("Feral Alliance")
        self.assertEqual(uns, {})
        self.assertEqual((trs[0].event, trs[0].effect.target, trs[0].effect.tag), ("enrage", "all", "Friend"))
        trs, mods, uns = skill("Tranquil Purge")
        self.assertEqual(uns, {})
        self.assertEqual((trs[0].event, trs[0].effect.kind, trs[0].effect.amount), ("enrage_end", "cleanse", 0.5))
        _, mods, uns = skill("Final Rage")
        self.assertEqual(uns, {})
        self.assertEqual([(m.attr, m.amount, m.target, m.condition) for m in mods], [("cooldown_flat", 2.0, "rightmost", "enraged")])
        _, mods, uns = skill("Initial Rage")
        self.assertEqual(uns, {})
        self.assertEqual([(m.attr, m.amount, m.target, m.condition) for m in mods], [("cooldown_flat", 2.0, "leftmost", "enraged")])

    def test_home200_enraged_cooldown_reduction_comes_only_from_skills(self):
        by_skill = {s.title: s for s in self.gd.playable_skills}
        sword = cs.ItemSpec("Sword", 10000, position=0, on_use=[cs.Effect("damage", 1)])
        for title, pct in (("Inspired Rage", 5.0), ("Karnok's Rage", 10.0)):
            uns: dict[str, int] = {}
            mods: list = []
            trs = cs._skill_triggers(by_skill[title], uns, self.tags, mods)
            p = cs.CombatantSpec("P", 1000, items=[sword], triggers=trs, mods=mods)
            fight = cs._Fight(p, cs.CombatantSpec("M", 1000), random.Random(0))
            item = fight.sides[0].items[0]
            self.assertAlmostEqual(fight._item_rate(fight.sides[0], item), 1.0)
            fight._start_enrage(0, 0)
            self.assertAlmostEqual(fight._item_rate(fight.sides[0], item), 1.0 / (1.0 - pct / 100.0))
        # Patch 20.3 removed the base cooldown reduction while Enraged.
        p = cs.CombatantSpec("P", 1000, items=[sword])
        fight = cs._Fight(p, cs.CombatantSpec("M", 1000), random.Random(0))
        fight._start_enrage(0, 0)
        self.assertAlmostEqual(fight._item_rate(fight.sides[0], fight.sides[0].items[0]), 1.0)

    @tooltip_parser
    def test_home201_flying_and_heat_items_use_gamedata_values(self):
        by_title = {c.title: c for c in self.gd.playable_items}

        def spec(title: str, tier: str):
            uns: dict[str, int] = {}
            return cs.item_spec_from_card(by_title[title], tier, 0, "", uns, self.tags), uns

        eagle, uns = spec("Great Eagle", "Gold")
        self.assertEqual(uns, {})
        self.assertEqual([e.kind for e in eagle.on_use], ["fly", "rage"])
        self.assertEqual(eagle.on_use[0].count, 2)
        self.assertEqual((eagle.on_use[1].amount, eagle.on_use[1].per), (4.0, "flying_items"))  # {aura.3.mod}
        heal, dmg = eagle.triggers[0].effect, eagle.triggers[0].extra_effects[0]
        self.assertEqual((heal.kind, heal.amount, heal.condition), ("heal", 100.0, "not_enraged"))
        self.assertEqual((dmg.kind, dmg.amount, dmg.condition), ("damage", 100.0, "enraged"))

        sampler, uns = spec("Atmospheric Sampler", "Diamond")
        self.assertEqual(uns, {})
        self.assertEqual([e.kind for e in sampler.on_use], ["fly", "haste"])
        self.assertEqual((sampler.on_use[1].amount, sampler.on_use[1].state), (2000.0, "flying"))
        self.assertEqual((sampler.triggers[0].event, sampler.triggers[0].effect.amount), ("fly_start", 500.0))

        pad, uns = spec("Levitation Pad", "Gold")
        self.assertEqual(uns, {})
        self.assertEqual((pad.on_use[0].amount, pad.on_use[0].nearest), (3000.0, True))
        self.assertEqual(pad.on_use[1].kind, "fly")

        mw, uns = spec("Microwave", "Gold")
        self.assertEqual(uns, {})
        self.assertEqual([(e.kind, e.state) for e in mw.on_use], [("charge", "heated"), ("heat", "")])
        self.assertEqual((mw.triggers[0].effect.amount, mw.triggers[0].tags_any), (40.0, ("@Heated",)))

    def test_home201_real_board_simulates_without_unsupported_effects(self):
        by_title = {c.title: c for c in self.gd.playable_items}
        board = [
            (by_title["Great Eagle"].id, "Gold", "", 0),
            (by_title["Balloon Engine"].id, "Bronze", "", 1),
            (by_title["Levitation Pad"].id, "Gold", "", 2),
            (by_title["Atmospheric Sampler"].id, "Gold", "", 3),
            (by_title["Microwave"].id, "Gold", "", 4),
        ]
        p = cs._build_combatant("P", 300, self.gd, board, [])
        m = cs.CombatantSpec("M", 150, items=[cs.ItemSpec("Claw", 1000, on_use=[cs.Effect("damage", 5)])])
        r = cs.simulate(p, m, seed=1, time_budget_ms=None)
        self.assertEqual(r.unsupported_effects, {})
        self.assertGreater(r.win_rate, 0.0)

    def test_home200_real_board_simulates_without_unsupported_effects(self):
        by_title = {c.title: c for c in self.gd.playable_items}
        by_skill = {s.title: s for s in self.gd.playable_skills}
        board = [
            (by_title["Refractor"].id, "Bronze", "", 0),
            (by_title["Pickled Peppers"].id, "Silver", "", 1),
            (by_title["Torch"].id, "Bronze", "", 2),
            (by_title["Giant Sling"].id, "Silver", "", 3),
        ]
        p = cs._build_combatant("P", 300, self.gd, board, [by_skill["Inspired Rage"].id])
        m = cs.CombatantSpec("M", 150, items=[cs.ItemSpec("Claw", 1000, on_use=[cs.Effect("damage", 5)])])
        r = cs.simulate(p, m, seed=1, time_budget_ms=None)
        self.assertEqual(r.unsupported_effects, {})
        self.assertEqual(r.win_rate, 1.0)
        hydra = by_title["Hydra Tree"]
        p2 = cs._build_combatant(
            "P",
            500,
            self.gd,
            [(hydra.id, "Diamond", "", 0)],
            [by_skill["Blind Fury"].id, by_skill["Extended Rage"].id],
        )
        fight = cs._Fight(p2, cs.CombatantSpec("M", 500), random.Random(0))
        self.assertEqual(fight._rage_max(fight.sides[0]), 100.0)  # 100 + 25 - 25
        self.assertEqual(fight._enraged_duration(fight.sides[0]), 6.0)
        fight._fire_event(0, "fight_start", None, 0)
        self.assertEqual(fight.sides[0].rage, 25.0)


class TestAdapters(unittest.TestCase):
    def setUp(self):
        self.sword = card("sword", "Sword", ["Deal 20 Damage"], {"CooldownMax": 1000, "DamageAmount": 20}, tags=["Weapon"])
        self.claw = card("claw", "Claw", ["Deal 10 Damage", "Gain 5 gold"], {"CooldownMax": 1000, "DamageAmount": 10})
        skill = SimpleNamespace(id="sk", title="Fortify", tooltips=["At the start of each fight, Shield 30", "Your items are cool"])
        self.gd = FakeGameData([self.sword, self.claw], [skill])

    def test_from_run_state(self):
        rs = SimpleNamespace(
            hero="Vanessa",
            health=80,
            health_max=150,
            board=[SimpleNamespace(template_id="sword", tier="Silver", enchantment="", socket=3)],
            skills=[{"template_id": "sk"}],
            slot_effects={},
        )
        spec = cs.from_run_state(rs, self.gd)
        self.assertEqual((spec.max_hp, spec.items[0].position, spec.items[0].on_use[0].amount), (150, 3, 40.0))
        self.assertEqual(spec.skills, ["Fortify"])
        self.assertEqual(spec.triggers[0].event, "fight_start")
        self.assertIn("Fortify: Your items are cool", spec.unsupported)

    def test_from_monster_accepts_spec_and_dict(self):
        ms = cs.MonsterSpec("enc", "Wolf", 120, items=[cs.MonsterItemSpec("claw", "Bronze")])
        spec = cs.from_monster(ms, self.gd)
        self.assertEqual((spec.name, spec.max_hp, len(spec.items)), ("Wolf", 120, 1))
        spec2 = cs.from_monster({"name": "Wolf", "hp": 120, "items": [{"template_id": "claw"}]}, self.gd)
        self.assertEqual(spec2.max_hp, 120)
        res = cs.simulate(cs.from_run_state(SimpleNamespace(
            hero="", health=None, health_max=100,
            board=[SimpleNamespace(template_id="sword", tier="Bronze", enchantment="", socket=0)],
            skills=[], slot_effects={}), self.gd), spec, seed=1, time_budget_ms=None)
        self.assertEqual(res.win_rate, 1.0)
        self.assertIn("Claw: Gain 5 gold", res.unsupported_effects)

    def test_calibrate_against_combat_history(self):
        history = [
            {
                "combat_type": "PVE", "won": True, "day": 1, "opponent_name": "Wolf",
                "player_health_max": 100, "opponent_health_max": 100, "duration_s": 5.0,
                "player_cards": [{"template_id": "sword", "card_type": "Item", "tier": "Bronze"}],
                "opponent_cards": [{"template_id": "claw", "card_type": "Item", "tier": "Bronze"}],
            },
            {"combat_type": "PVP", "won": False, "player_cards": [], "opponent_cards": []},
        ]
        rep = cs.calibrate(history, self.gd, runs=50)
        self.assertEqual(rep["fights"], 1)
        self.assertEqual(rep["accuracy"], 1.0)
        self.assertEqual(rep["brier"], 0.0)


class TestHome202Recommendations(unittest.TestCase):
    """Encounter-aanbevelingen waarschuwen bij niet-gesimuleerde effecten."""

    @classmethod
    def setUpClass(cls):
        from backend import config
        from backend.gamedata import GameData

        if not config.GAME_DATA_DB.exists():
            raise unittest.SkipTest("GameData.db niet gevonden")
        cls.gd = GameData(config.GAME_DATA_DB)

    def test_unsupported_effects_warn_in_encounter_reasons(self):
        from backend import optimizer
        from backend.i18n import tr
        from backend.optimizer import recommend_encounters

        monster = self.gd.get_monster_by_title("Chilly Charles")
        offers = [{"template_id": monster.encounter_id}]
        sword = cs.ItemSpec("Sword", 1000, on_use=[cs.Effect("damage", 50)])
        ok = cs.CombatantSpec("P", 300, items=[sword])
        bad = cs.CombatantSpec("P", 300, items=[sword], unsupported={"Odd: Gain 5 gold": 1})
        # Chilly Charles heeft zelf nog niet-gesimuleerde effecten: vergelijk relatief

        optimizer._WIN_CACHE.clear()
        r = recommend_encounters("Vanessa", [], offers, [], self.gd, day=3, player=ok)[0]
        base = r["win_unsupported"]
        self.assertEqual(r["win_sim"]["unsupported_effects"], base)
        self.assertEqual(bool(base), any(tr("enc.sim_unsupported", n=len(base)) == x for x in r["reasons"]))
        optimizer._WIN_CACHE.clear()
        r = recommend_encounters("Vanessa", [], offers, [], self.gd, day=3, player=bad)[0]
        self.assertEqual(r["win_unsupported"], {**base, "Odd: Gain 5 gold": 1})
        self.assertIn(tr("enc.sim_unsupported", n=len(base) + 1), r["reasons"])




class TestStructuredEffects(unittest.TestCase):
    """Gevechtseffecten uit de gestructureerde Abilities/Auras van GameData.db (HOME-206)."""

    @classmethod
    def setUpClass(cls):
        from backend import config
        from backend.gamedata import GameData

        if not config.GAME_DATA_DB.exists():
            raise unittest.SkipTest("GameData.db niet gevonden")
        cls.gd = GameData(config.GAME_DATA_DB)
        cls.tags = cs._all_tags(cls.gd)
        cls.by_title = {c.title: c for c in cls.gd.playable_items}

    def spec(self, title: str, tier: str = ""):
        c = self.by_title[title]
        uns: dict[str, int] = {}
        return cs.item_spec_from_card(c, tier or c.starting_tier, 0, "", uns, self.tags), uns

    def test_structured_route_is_used_and_covers_most_items(self):
        items = [c for c in self.gd.playable_items if c.is_combat_item]
        ok = 0
        for c in items:
            uns: dict[str, int] = {}
            cs.item_spec_from_card(c, "", 0, "", uns, self.tags)
            ok += 0 if uns else 1
        self.assertGreaterEqual(ok / len(items), 0.90)
        skills = list(self.gd.playable_skills)
        sk_ok = sum(0 if self._skill_unsupported(s) else 1 for s in skills)
        self.assertGreaterEqual(sk_ok / len(skills), 0.85)

    def _skill_unsupported(self, skill) -> dict:
        uns: dict[str, int] = {}
        cs._skill_triggers(skill, uns, self.tags)
        return uns

    def test_bomb_destroys_itself_and_triggers_on_destroyed(self):
        fb, uns = self.spec("Fire Bomb", "Bronze")
        self.assertEqual(uns, {})
        self.assertTrue(fb.structured)
        self.assertEqual([e.kind for e in fb.on_use], ["destroy_card"])
        self.assertEqual((fb.triggers[0].event, fb.triggers[0].effect.kind, fb.triggers[0].effect.amount), ("destroyed", "burn", 6.0))
        fight = cs._Fight(cs.CombatantSpec("P", 100, items=[fb]), cs.CombatantSpec("M", 100), random.Random(0))
        fight.use_item(fight.sides[0].items[0])
        self.assertTrue(fight.sides[0].items[0].destroyed)
        self.assertEqual(fight.sides[1].burn, 6.0)

    def test_refractor_behaves_like_before(self):
        ref, uns = self.spec("Refractor", "Bronze")
        self.assertEqual(uns, {})
        self.assertTrue(ref.structured)
        fight = cs._Fight(cs.CombatantSpec("P", 1000, items=[ref]), cs.CombatantSpec("M", 1000), random.Random(0))
        fight.apply(None, 0, cs.Effect("burn", 5), False, 0)
        fight.use_item(fight.sides[0].items[0])
        self.assertEqual(fight.sides[1].hp, 962.0)  # 30 + 8 (burn-trigger, Bronze)

    def test_sell_trigger_is_not_a_combat_effect(self):
        sb, uns = self.spec("Spiked Buckler", "Silver")
        self.assertEqual(uns, {})  # "When you sell this" is niet relevant voor gevecht

    def test_conditional_slow_reload_needs_a_different_potion(self):
        bb, uns = self.spec("Broken Bottle")
        self.assertEqual(uns, {})
        p = cs.CombatantSpec("P", 1000, items=[bb])
        m = cs.CombatantSpec("M", 100000, items=[cs.ItemSpec("Dummy", 60000)])
        prev = cs.MAX_FIGHT_S
        cs.MAX_FIGHT_S = 25.0  # vóór de sandstorm
        try:
            fight = cs._Fight(p, m, random.Random(0))
            fight.run()
        finally:
            cs.MAX_FIGHT_S = prev
        self.assertEqual(100000 - fight.sides[1].hp, 20.0)  # eenmalig schot (AmmoMax 1), geen herlaad door zichzelf

    def test_monsters_use_structured_effects(self):
        monsters = [m for m in self.gd.monsters_by_encounter_id.values() if m.items]
        ok = sum(0 if cs.from_monster(m, self.gd).unsupported else 1 for m in monsters)
        self.assertGreaterEqual(ok / len(monsters), 0.70)

    def test_tooltip_fallback_still_available(self):
        prev = cs.USE_STRUCTURED
        cs.USE_STRUCTURED = False
        try:
            fb, uns = self.spec("Fire Bomb", "Bronze")
            self.assertFalse(fb.structured)
            self.assertEqual(fb.on_use[0].kind, "destroy")
        finally:
            cs.USE_STRUCTURED = prev


if __name__ == "__main__":
    unittest.main()
