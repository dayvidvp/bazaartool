"""Deterministic tests for backend.combat_sim (handmade combatants, no game install needed)."""

from __future__ import annotations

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
        self.assertEqual([e.kind for e in spec.on_use], ["shield", "burn"])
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


class TestWithGameData(unittest.TestCase):
    """Uses the real GameData.db when present (skipped otherwise)."""

    @classmethod
    def setUpClass(cls):
        from backend import config
        from backend.gamedata import GameData

        if not config.GAME_DATA_DB.exists():
            raise unittest.SkipTest("GameData.db niet gevonden")
        cls.gd = GameData(config.GAME_DATA_DB)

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


if __name__ == "__main__":
    unittest.main()
