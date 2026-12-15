"""Tests voor HOME-208: shopkeuzes, aankoopplan en bordvolgorde op gesimuleerde winstkans."""

from __future__ import annotations

import os
import unittest
from unittest import mock

os.environ["BAZAAR_NO_MONO"] = "1"

import isolate_settings  # noqa: F401
from backend import sim_eval
from backend.config import GAME_DATA_DB
from backend.gamedata import GameData
from backend.log_watcher import OwnedItem
from backend.optimizer import (
    build_purchase_plan,
    optimize_placement,
    recommend_offers,
)


def _board_eval(win_chance: float, day: int = 1, unsupported: dict[str, int] | None = None):
    return sim_eval.BoardEval(
        win_chance=win_chance,
        ci_low=win_chance,
        ci_high=win_chance,
        day=day,
        unsupported_effects=dict(unsupported or {}),
        runs=1,
    )


def _owned(gd: GameData, iid: str, title: str, socket: int = 0, tier: str = "Bronze") -> OwnedItem:
    card = gd.get_item_by_title(title)
    assert card is not None, title
    return OwnedItem(iid, card.id, card.title, card.size, card.slots, tier, socket, "Player")


def _offer(card, price: int | None = None) -> dict:
    out = {"template_id": card.id, "title": card.title, "source": "manual"}
    if price is not None:
        out["price"] = price
    return out


class TestOfferRankingOnSim(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.gd = GameData(GAME_DATA_DB)
        assert cls.gd.loaded, "GameData.db is required for tests"
        cls.owned = [_owned(cls.gd, "base", "Slingshot")]
        cls.a = cls.gd.get_item_by_title("Cutlass")
        cls.b = cls.gd.get_item_by_title("Lighter")
        assert cls.a is not None and cls.b is not None

    def test_offer_with_higher_simulated_win_chance_beats_higher_heuristic(self) -> None:
        offers = [_offer(self.a), _offer(self.b)]
        # Bepaal eerst de zuiver heuristische ranking (zonder sim).
        heur = recommend_offers("Vanessa", self.owned, offers, [], self.gd, use_sim=False)
        heur_scores = {r["template_id"]: r["score"] for r in heur}
        high_heur = heur[0]["template_id"]
        low_heur = heur[-1]["template_id"]
        self.assertGreaterEqual(heur_scores[high_heur], heur_scores[low_heur])

        def fake_eval(player, gamedata, day, **kwargs):
            ids = {it.template_id for it in player.items}
            if low_heur in ids:
                return _board_eval(0.95, day)
            if high_heur in ids:
                return _board_eval(0.55, day)
            return _board_eval(0.50, day)

        with mock.patch.object(sim_eval, "evaluate_board", side_effect=fake_eval):
            recs = recommend_offers("Vanessa", self.owned, offers, [], self.gd, day=3)

        self.assertEqual(recs[0]["template_id"], low_heur)
        self.assertEqual(recs[1]["template_id"], high_heur)
        self.assertGreater(recs[0]["win_chance_delta"], recs[1]["win_chance_delta"])
        self.assertAlmostEqual(recs[0]["win_chance"], 0.95, places=3)
        self.assertAlmostEqual(recs[0]["win_chance_delta"], 0.45, places=3)
        for r in recs:
            self.assertTrue(r["sim_used"])
            self.assertIn("win_chance", r)
            self.assertIn("win_chance_delta", r)
            self.assertIn("sim_coverage", r)
            self.assertGreaterEqual(r["sim_coverage"], 0.5)
            self.assertLessEqual(r["sim_coverage"], 1.0)

    def test_duplicate_offer_simulates_existing_item_one_tier_higher(self) -> None:
        slingshot = self.gd.get_item_by_title("Slingshot")
        assert slingshot is not None
        owned = [_owned(self.gd, "base", "Slingshot", socket=2, tier="Bronze")]
        offers = [_offer(slingshot)]
        with mock.patch.object(
            sim_eval, "evaluate_board", side_effect=lambda p, g, d, **k: _board_eval(0.80, d)
        ):
            recs = recommend_offers("Vanessa", owned, offers, [], self.gd, max_slots=4, day=2)
        self.assertEqual(len(recs), 1)
        rec = recs[0]
        self.assertTrue(rec["is_upgrade"])
        self.assertIsInstance(rec["score"], int)
        board = rec["preview_board"]["recommended_board"]
        # Eén bestaand item op Silver op dezelfde plek, niet een extra Bronze kopie.
        self.assertEqual(len(board), 1)
        self.assertEqual(board[0]["instance_id"], "base")
        self.assertEqual(board[0]["tier"], "Silver")
        self.assertEqual(board[0]["socket"], 2)

    def test_tied_win_chances_use_heuristic_score_as_tiebreaker(self) -> None:
        offers = [_offer(self.a), _offer(self.b)]
        heuristic = recommend_offers("Vanessa", self.owned, offers, [], self.gd, use_sim=False)
        expected_order = [r["template_id"] for r in heuristic]
        expected_scores = {r["template_id"]: r["score"] for r in heuristic}

        def saturated(player, gamedata, day, **kwargs):
            # Beide offers verzadigd op 1.0 met overlappende Wilson-ruis.
            return sim_eval.BoardEval(
                win_chance=1.0,
                ci_low=0.94,
                ci_high=1.0,
                day=day,
                unsupported_effects={},
                runs=60,
            )

        with mock.patch.object(sim_eval, "evaluate_board", side_effect=saturated):
            recs = recommend_offers("Vanessa", self.owned, offers, [], self.gd, day=3)

        self.assertEqual([r["template_id"] for r in recs], expected_order)
        for rec in recs:
            self.assertTrue(rec["sim_used"])
            self.assertIsInstance(rec["score"], int)
            self.assertEqual(rec["score"], expected_scores[rec["template_id"]])

    def test_overlapping_wilson_intervals_use_heuristic_tiebreaker(self) -> None:
        offers = [_offer(self.a), _offer(self.b)]
        heuristic = recommend_offers("Vanessa", self.owned, offers, [], self.gd, use_sim=False)
        expected_order = [r["template_id"] for r in heuristic]

        def noisy(player, gamedata, day, **kwargs):
            # Niet-verzadigd, maar de Wilson-intervallen overlappen: het verschil is ruis.
            return sim_eval.BoardEval(
                win_chance=0.60,
                ci_low=0.50,
                ci_high=0.70,
                day=day,
                unsupported_effects={},
                runs=60,
            )

        with mock.patch.object(sim_eval, "evaluate_board", side_effect=noisy):
            recs = recommend_offers("Vanessa", self.owned, offers, [], self.gd, day=3)

        self.assertEqual([r["template_id"] for r in recs], expected_order)
        self.assertTrue(all(r["sim_used"] for r in recs))
        self.assertTrue(all(isinstance(r["score"], int) for r in recs))

    def test_falls_back_to_heuristic_when_coverage_is_too_low(self) -> None:
        offers = [_offer(self.a), _offer(self.b)]
        expected = recommend_offers("Vanessa", self.owned, offers, [], self.gd, use_sim=False)

        def low_cov(player, gamedata, day, **kwargs):
            # Sim meldt heel veel niet-gesimuleerde effecten.
            return _board_eval(0.99, day, unsupported={"Onbekend": 200})

        with mock.patch.object(sim_eval, "evaluate_board", side_effect=low_cov):
            recs = recommend_offers("Vanessa", self.owned, offers, [], self.gd, day=3)

        self.assertEqual(
            [r["template_id"] for r in recs],
            [r["template_id"] for r in expected],
        )
        self.assertEqual([r["score"] for r in recs], [r["score"] for r in expected])
        self.assertTrue(all(not r["sim_used"] for r in recs))
        self.assertTrue(all(r["sim_coverage"] < 0.5 for r in recs))
        self.assertTrue(all(any("Simulatiedekking laag" in x for x in r["reasons"]) for r in recs))

    def test_falls_back_to_heuristic_when_sim_unavailable(self) -> None:
        offers = [_offer(self.a), _offer(self.b)]
        expected = recommend_offers("Vanessa", self.owned, offers, [], self.gd, use_sim=False)

        def boom(*args, **kwargs):
            raise RuntimeError("sim kapot")

        with mock.patch.object(sim_eval, "evaluate_board", side_effect=boom):
            recs = recommend_offers("Vanessa", self.owned, offers, [], self.gd, day=3)

        self.assertEqual(
            [r["template_id"] for r in recs],
            [r["template_id"] for r in expected],
        )
        self.assertEqual([r["score"] for r in recs], [r["score"] for r in expected])
        self.assertTrue(all(not r["sim_used"] for r in recs))
        self.assertTrue(all(r["win_chance"] is None for r in recs))


class TestBoardOrderOnSim(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.gd = GameData(GAME_DATA_DB)
        cls.slingshot = cls.gd.get_item_by_title("Slingshot")
        cls.badblocker = cls.gd.get_item_by_title("Badblocker")
        assert cls.slingshot is not None and cls.badblocker is not None

    def _owned(self):
        return [
            _owned(self.gd, "o1", "Slingshot", socket=0),
            _owned(self.gd, "o2", "Badblocker", socket=1),
        ]

    def test_top_n_orders_reranked_by_simulated_win_chance(self) -> None:
        owned = self._owned()
        with mock.patch.object(
            sim_eval, "evaluate_board", side_effect=lambda p, g, d, **k: _board_eval(0.50, d)
        ):
            heuristic = optimize_placement(owned, self.gd, max_slots=4, use_sim=False)
        heur_ids = [it["instance_id"] for it in heuristic["recommended_board"]]
        target_ids = list(reversed(heur_ids))
        title_by_id = {o.instance_id: o.title for o in owned}
        target_titles = [title_by_id[iid] for iid in target_ids]

        def fake_eval(player, gamedata, day, **kwargs):
            titles = [it.title for it in sorted(player.items, key=lambda i: i.position)]
            if titles == target_titles:
                return _board_eval(0.92, day)
            return _board_eval(0.50, day)

        with mock.patch.object(sim_eval, "evaluate_board", side_effect=fake_eval):
            res = optimize_placement(owned, self.gd, max_slots=4, day=2)

        self.assertEqual([it["instance_id"] for it in res["recommended_board"]], target_ids)
        self.assertAlmostEqual(res["win_chance"], 0.92, places=3)
        self.assertIsNotNone(res["win_chance_delta"])
        self.assertGreaterEqual(res["sim_coverage"], 0.5)

    def test_payload_fields_present_on_best_board(self) -> None:
        owned = self._owned()
        with mock.patch.object(
            sim_eval, "evaluate_board", side_effect=lambda p, g, d, **k: _board_eval(0.6, d)
        ):
            res = optimize_placement(owned, self.gd, max_slots=4, day=4)
        for key in ("win_chance", "win_chance_delta", "sim_coverage"):
            self.assertIn(key, res)
        self.assertAlmostEqual(res["win_chance"], 0.6, places=3)
        self.assertAlmostEqual(res["win_chance_delta"], 0.0, places=3)


class TestPurchasePlan(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.gd = GameData(GAME_DATA_DB)
        cls.owned = [_owned(cls.gd, "base", "Slingshot")]
        cls.x = cls.gd.get_item_by_title("Cutlass")
        cls.y = cls.gd.get_item_by_title("Lighter")
        cls.z = cls.gd.get_item_by_title("Badblocker")
        assert cls.x and cls.y and cls.z

    def _mapping(self):
        xid, yid, zid = self.x.id, self.y.id, self.z.id

        def fake_eval(player, gamedata, day, **kwargs):
            ids = {it.template_id for it in player.items}
            if {yid, zid} <= ids:
                return _board_eval(0.80, day)
            if {xid, zid} <= ids:
                return _board_eval(0.62, day)
            if xid in ids:
                return _board_eval(0.60, day)
            if yid in ids:
                return _board_eval(0.50, day)
            if zid in ids:
                return _board_eval(0.45, day)
            return _board_eval(0.30, day)

        return fake_eval

    def test_limited_gold_picks_best_combination_not_highest_singles(self) -> None:
        offers = [
            _offer(self.x, price=2),
            _offer(self.y, price=2),
            _offer(self.z, price=1),
        ]
        with mock.patch.object(sim_eval, "evaluate_board", side_effect=self._mapping()):
            plan = build_purchase_plan(
                "Vanessa",
                self.owned,
                offers,
                [],
                self.gd,
                max_slots=4,
                day=3,
                gold=3,
            )
        # X+Y kost 4 (kan niet); X+Z is de som van de beste losse offers, maar
        # Y+Z heeft de hoogste gesimuleerde winstkans (0.80 vs 0.62).
        self.assertEqual(plan["basis"], "sim")
        self.assertEqual(plan["total_cost"], 3)
        self.assertEqual(len(plan["steps"]), 2)
        self.assertEqual({s["template_id"] for s in plan["steps"]}, {self.y.id, self.z.id})
        self.assertAlmostEqual(plan["final_win_chance"], 0.80, places=3)
        self.assertAlmostEqual(plan["total_win_chance_delta"], 0.50, places=3)
        for idx, step in enumerate(plan["steps"], start=1):
            self.assertEqual(step["order"], idx)
            self.assertEqual(step["price"], 2 if step["template_id"] == self.y.id else 1)
            self.assertIn("slot_start", step)
            self.assertIn("to_stash", step)
            self.assertIn("replaces", step)
            self.assertIsNotNone(step["win_chance"])
            self.assertTrue(step["reasons"])

    def test_same_template_with_other_enchantment_reuses_matching_preview(self) -> None:
        # Twee offers van hetzelfde item met verschillend enchantment: de preview van
        # de een mag die van de ander niet overschrijven.
        offers = [
            _offer(self.x, price=1),
            {**_offer(self.x, price=1), "enchantment": "Fiery"},
        ]

        def fake_eval(player, gamedata, day, **kwargs):
            enchanted = any(
                it.template_id == self.x.id and it.enchantment == "Fiery"
                for it in player.items
            )
            return _board_eval(0.75 if enchanted else 0.35, day)

        with mock.patch.object(sim_eval, "evaluate_board", side_effect=fake_eval):
            recs = recommend_offers(
                "Vanessa", self.owned, offers, [], self.gd, max_slots=4, day=3
            )
            plan = build_purchase_plan(
                "Vanessa",
                self.owned,
                offers,
                [],
                self.gd,
                max_slots=4,
                day=3,
                gold=1,
                recommendations=recs,
            )
        self.assertEqual(len(plan["steps"]), 1)
        self.assertEqual(plan["steps"][0]["template_id"], self.x.id)
        self.assertEqual(plan["steps"][0]["enchantment"], "Fiery")
        self.assertAlmostEqual(plan["final_win_chance"], 0.75, places=3)

    def test_no_gain_gives_empty_plan(self) -> None:
        offers = [_offer(self.x, price=1)]
        with mock.patch.object(
            sim_eval, "evaluate_board", side_effect=lambda p, g, d, **k: _board_eval(0.30, d)
        ):
            plan = build_purchase_plan(
                "Vanessa", self.owned, offers, [], self.gd, max_slots=4, day=3, gold=5
            )
        self.assertEqual(plan["steps"], [])
        self.assertEqual(plan["total_cost"], 0)
        self.assertTrue(plan["reasons"])

    def test_insufficient_gold_gives_empty_plan(self) -> None:
        offers = [_offer(self.x, price=4)]
        with mock.patch.object(
            sim_eval, "evaluate_board", side_effect=lambda p, g, d, **k: _board_eval(0.30, d)
        ):
            plan = build_purchase_plan(
                "Vanessa", self.owned, offers, [], self.gd, max_slots=4, day=3, gold=1
            )
        self.assertEqual(plan["steps"], [])
        self.assertTrue(plan["reasons"])


if __name__ == "__main__":
    unittest.main()
