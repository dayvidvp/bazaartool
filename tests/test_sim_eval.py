"""Tests voor backend.sim_eval (handgemaakte borden, geen game-install nodig behalve de meting)."""

from __future__ import annotations

import sys
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend import combat_sim as cs  # noqa: E402
from backend import sim_eval  # noqa: E402


def board(name: str, dmg: float, n: int = 1, hp: int = 300) -> cs.CombatantSpec:
    items = [
        cs.ItemSpec(title=f"{name}{i}", cooldown_ms=2000, position=i, on_use=[cs.Effect("damage", dmg)])
        for i in range(n)
    ]
    return cs.CombatantSpec(name=name, max_hp=hp, items=items)


def monster(eid: str, level: int, hp: int = 600, elig: str = "Always") -> SimpleNamespace:
    return SimpleNamespace(
        encounter_id=eid, title=eid, level=level, health_max=hp, spawning_eligibility=elig,
        items=[SimpleNamespace(template_id="m", tier="Bronze", enchantment="", socket=0)],
        skills=[], slot_effects={},
    )


class FakeGD:
    def __init__(self, monsters):
        self.monsters_by_encounter_id = {m.encounter_id: m for m in monsters}
        self.playable_items = []
        self.sword = SimpleNamespace(
            id="m", title="MonsterSword", internal_name="MonsterSword", size="Small", slots=1,
            starting_tier="Bronze", heroes=[], tags=[], hidden_tags=[], cooldown_ms=3000,
            tier_attributes={"Bronze": {"CooldownMax": 3000, "DamageAmount": 40}},
            tooltips=["Deal 40 Damage"],
        )

    def get_effective_item(self, tid, enchantment=None):
        return self.sword if tid == "m" else None

    def get_skill(self, tid):
        return None


class TestSimEval(unittest.TestCase):
    def setUp(self):
        sim_eval.clear_cache()
        self.gd = FakeGD([monster("a", 3), monster("b", 3), monster("c", 3), monster("d", 5), monster("e", 3, elig="Never")])

    def test_monsters_for_day_picks_level_and_eligibility(self):
        ids = [m.encounter_id for m in sim_eval.monsters_for_day(self.gd, 3)]
        self.assertEqual(ids, ["a", "b", "c"])
        # dichtstbijzijnde niveau als de dag geen exacte match heeft
        self.assertEqual([m.encounter_id for m in sim_eval.monsters_for_day(self.gd, 9)], ["d"])
        self.assertEqual(len(sim_eval.monsters_for_day(self.gd, 3, max_opponents=2)), 2)

    def test_stronger_board_has_higher_win_chance(self):
        strong = sim_eval.evaluate_board(board("s", 60, 3), self.gd, 3)
        weak = sim_eval.evaluate_board(board("w", 3, 1), self.gd, 3)
        self.assertGreater(strong.win_chance, weak.win_chance)
        self.assertEqual(len(strong.opponents), 3)
        self.assertLessEqual(strong.ci_low, strong.win_chance)
        self.assertGreaterEqual(strong.ci_high, strong.win_chance)

    def test_cache_hit_and_seed_reproducible(self):
        b = board("s", 25, 2)
        first = sim_eval.evaluate_board(b, self.gd, 3)
        second = sim_eval.evaluate_board(b, self.gd, 3)
        self.assertFalse(first.cached)
        self.assertTrue(second.cached)
        self.assertEqual(first.win_chance, second.win_chance)
        sim_eval.clear_cache()
        self.assertEqual(sim_eval.evaluate_board(b, self.gd, 3).win_chance, first.win_chance)
        # andere dag = andere cache-entry
        self.assertFalse(sim_eval.evaluate_board(b, self.gd, 5).cached)

    def test_order_changes_signature(self):
        a = board("x", 10, 2)
        b = board("x", 10, 2)
        b.items[0].position, b.items[1].position = 1, 0
        self.assertNotEqual(sim_eval.board_signature(a), sim_eval.board_signature(b))

    def test_budget_is_respected(self):
        heavy = board("h", 1, 6, hp=100000)
        mons = [monster(f"m{i}", 3, hp=100000) for i in range(6)]
        gd = FakeGD(mons)
        t0 = time.perf_counter()
        ev = sim_eval.evaluate_board(heavy, gd, 3, budget_ms=5.0, runs=100000)
        elapsed = (time.perf_counter() - t0) * 1000
        self.assertTrue(ev.truncated)
        self.assertLess(elapsed, 500)
        self.assertGreaterEqual(len(ev.opponents), 1)
        self.assertFalse(sim_eval.evaluate_board(heavy, gd, 3, budget_ms=5.0, runs=100000).cached)  # niet gecached

    def test_compare_boards_delta(self):
        base = board("base", 10, 1)
        res = sim_eval.compare_boards(base, [board("up", 60, 3), board("down", 1, 1)], self.gd, 3)
        up, down = res["candidates"]
        self.assertGreater(up["delta"], 0)
        self.assertLessEqual(down["delta"], 0)
        self.assertAlmostEqual(up["delta"], up["eval"].win_chance - res["base"].win_chance)

    def test_custom_opponents_and_unsupported(self):
        opp = board("opp", 5, 1)
        opp.unsupported = {"foo": 2}
        p = board("p", 30, 2)
        p.unsupported = {"bar": 1}
        ev = sim_eval.evaluate_board(p, self.gd, 3, opponents=[opp])
        self.assertEqual(ev.unsupported_effects, {"bar": 1, "foo": 2})
        self.assertEqual(len(ev.opponents), 1)

    def test_empty_board_or_no_opponents(self):
        self.assertIsNone(sim_eval.evaluate_board(cs.CombatantSpec("e", 100), self.gd, 3).win_chance)
        self.assertIsNone(sim_eval.evaluate_board(board("p", 5), FakeGD([]), 3).win_chance)


class TestSimEvalRealData(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from backend import config
        from backend.gamedata import GameData

        if not config.GAME_DATA_DB.exists():
            raise unittest.SkipTest("GameData.db niet gevonden")
        cls.gd = GameData(config.GAME_DATA_DB)

    def test_real_monsters_per_day(self):
        for day in (2, 6, 10):
            self.assertTrue(sim_eval.opponents_for_day(self.gd, day))

    def test_timing_real_board(self):
        import random

        pool = [c for c in self.gd.playable_items if c.cooldown_ms > 0 and not c.title.startswith("[")]
        items = [(c.id, c.starting_tier, "", None) for c in random.Random(3).sample(pool, 6)]
        spec = cs._build_combatant("T", 400, self.gd, items, [])
        sim_eval.clear_cache()
        ev = sim_eval.evaluate_board(spec, self.gd, 6, budget_ms=1000.0)
        print(f"\n[sim_eval] 1 evaluatie dag 6: {ev.elapsed_ms:.0f} ms, {len(ev.opponents)} tegenstanders, {ev.runs} runs, wc={ev.win_chance}")
        self.assertIsNotNone(ev.win_chance)


if __name__ == "__main__":
    unittest.main()
