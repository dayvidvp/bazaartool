"""Unit tests for board optimizer hysteresis (HOME-183)."""

from __future__ import annotations

try:
    import _tmpdir  # noqa: F401
except ModuleNotFoundError:
    from tests import _tmpdir  # noqa: F401

import os
import unittest

os.environ["BAZAAR_NO_MONO"] = "1"

import isolate_settings  # noqa: F401
from backend.config import GAME_DATA_DB
from backend.gamedata import GameData
from backend.log_watcher import OwnedItem
from backend.main import AppContext
from backend.optimizer import (
    HYSTERESIS_MIN_DELTA,
    HYSTERESIS_REL_DELTA,
    optimization_state_key,
    optimize_placement,
)


def _proposal_of(opt: dict) -> list[tuple[str, int]]:
    return [
        (it["instance_id"], int(it["slot_start"]))
        for it in opt["recommended_board"]
    ]


class TestOptimizerHysteresis(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.gamedata = GameData(GAME_DATA_DB)
        assert cls.gamedata.loaded, "GameData.db is required for tests"

    def _owned(
        self,
        iid: str,
        title: str,
        *,
        tier: str = "Bronze",
        socket: int = 0,
        section: str = "Player",
        enchantment: str = "",
    ) -> OwnedItem:
        card = self.gamedata.get_item_by_title(title)
        self.assertIsNotNone(card, f"Item niet gevonden: {title}")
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

    def test_same_items_reordered_or_moved_board_stash_keeps_proposal(self) -> None:
        """Zelfde items in andere invoervolgorde of board/stash-verdeling houdt voorstel vast."""
        # Twee identieke 1-slot items + twee andere 1-slot items in 4-slot bord;
        # zonder hysterese kiest find_best_order / _select_board_subset op invoervolgorde en section.
        items_a = [
            self._owned("s1", "Slingshot", socket=0, section="Player"),
            self._owned("s2", "Slingshot", socket=1, section="Player"),
            self._owned("b1", "Badblocker", socket=2, section="Player"),
            self._owned("b2", "Badblocker", socket=3, section="Player"),
            self._owned("s3", "Slingshot", socket=0, section="Storage"),
        ]
        first = optimize_placement(items_a, self.gamedata, max_slots=4)
        prev = _proposal_of(first)

        # Zelfde items, maar omgekeerde invoervolgorde én board/stash-secties omgewisseld.
        items_b = [
            self._owned("s3", "Slingshot", socket=0, section="Player"),
            self._owned("b2", "Badblocker", socket=1, section="Player"),
            self._owned("b1", "Badblocker", socket=2, section="Player"),
            self._owned("s2", "Slingshot", socket=3, section="Player"),
            self._owned("s1", "Slingshot", socket=0, section="Storage"),
        ]
        # Zonder hysterese zou het voorstel wisselen door invoervolgorde/section tie-breaking.
        without_hyst = optimize_placement(items_b, self.gamedata, max_slots=4)
        self.assertNotEqual(_proposal_of(without_hyst), prev)

        # Met hysterese blijft het vorige voorstel exact staan.
        with_hyst = optimize_placement(
            items_b, self.gamedata, max_slots=4, previous_proposal=prev
        )
        self.assertEqual(_proposal_of(with_hyst), prev)

    def test_clearly_better_board_replaces_previous_proposal(self) -> None:
        """Een bord dat meer dan max(2.0, 3%) beter scoort vervangt het vorige voorstel."""
        # Yo-Yo + Marbles naast elkaar geeft een grote mutual-charge-loop bonus (+28),
        # veel groter dan de marge boven een suboptimaal voorstel waar ze gescheiden staan.
        items = [
            self._owned("yo", "Yo-Yo", tier="Silver", socket=0, section="Player"),
            self._owned("bb", "Badblocker", tier="Bronze", socket=1, section="Player"),
            self._owned("mb", "Marbles", tier="Silver", socket=2, section="Player"),
            self._owned("sl", "Slingshot", tier="Bronze", socket=3, section="Player"),
        ]
        suboptimal_prev = [("yo", 0), ("bb", 1), ("mb", 2), ("sl", 3)]
        res = optimize_placement(
            items, self.gamedata, max_slots=4, previous_proposal=suboptimal_prev
        )
        new_prop = _proposal_of(res)
        self.assertNotEqual(new_prop, suboptimal_prev)
        # Yo-Yo en Marbles moeten nu aangrenzend staan.
        pos = dict(new_prop)
        self.assertEqual(abs(pos["yo"] - pos["mb"]), 1)

    def test_small_gain_within_margin_keeps_previous_proposal(self) -> None:
        """Een kleine verbetering onder de marge (<= max(2.0, 3%)) houdt het voorstel vast."""
        # Zoek twee echte 1-slot combat-items met een klein positief scoreverschil (< 2.0).
        small_cards = [
            c for c in self.gamedata.playable_items
            if c.is_combat_item and c.slots == 1 and not c.positional_rules
        ]
        scored: list[tuple[float, object]] = []
        for c in small_cards[:80]:
            o = OwnedItem(f"id_{c.id}", c.id, c.title, c.size, c.slots, c.starting_tier, 0, "Player")
            sc = optimize_placement([o], self.gamedata, max_slots=1)["score"]
            scored.append((sc, c))
        scored.sort(key=lambda pair: pair[0])

        pair_found = None
        for i in range(len(scored) - 1):
            sc_lo, c_lo = scored[i]
            sc_hi, c_hi = scored[i + 1]
            diff = sc_hi - sc_lo
            if 0.2 <= diff < HYSTERESIS_MIN_DELTA - 0.1:
                pair_found = (c_lo, c_hi, diff)
                break
        self.assertIsNotNone(pair_found, "Geen itempaar met klein scoreverschil gevonden")
        c_lo, c_hi, _diff = pair_found

        o_lo = OwnedItem("lo", c_lo.id, c_lo.title, c_lo.size, c_lo.slots, c_lo.starting_tier, 0, "Player")
        o_hi = OwnedItem("hi", c_hi.id, c_hi.title, c_hi.size, c_hi.slots, c_hi.starting_tier, 0, "Storage")

        # Zonder hysterese wint het iets sterkere item 'hi'.
        free_res = optimize_placement([o_lo, o_hi], self.gamedata, max_slots=1)
        self.assertEqual(_proposal_of(free_res), [("hi", 0)])

        # Met hysterese en vorig voorstel 'lo' blijft 'lo' staan omdat winst <= max(2.0, 3%).
        kept_res = optimize_placement(
            [o_lo, o_hi], self.gamedata, max_slots=1, previous_proposal=[("lo", 0)]
        )
        self.assertEqual(_proposal_of(kept_res), [("lo", 0)])

        # Geef 'hi' genoeg meta-build bonus (+3.0 via 2 builds) zodat winst > max(2.0, 3%) wordt.
        boosted_builds = [{"hero": "", "item_ids": [c_hi.id]}] * 2
        switched_res = optimize_placement(
            [o_lo, o_hi],
            self.gamedata,
            builds=boosted_builds,
            max_slots=1,
            previous_proposal=[("lo", 0)],
        )
        self.assertEqual(_proposal_of(switched_res), [("hi", 0)])
        self.assertEqual(HYSTERESIS_MIN_DELTA, 2.0)
        self.assertEqual(HYSTERESIS_REL_DELTA, 0.03)

    def test_state_key_and_appcontext_reset_on_add_remove_upgrade(self) -> None:
        """Item erbij, weg of geüpgraded geeft een vrije herberekening in AppContext."""
        ctx = AppContext()
        ctx.state.reset_run(source="manual", keep_hero=True)
        ctx.state.set_manual_max_slots(4)

        s1 = self._owned("s1", "Slingshot", tier="Bronze", socket=0, section="Player")
        s2 = self._owned("s2", "Slingshot", tier="Bronze", socket=1, section="Player")
        b1 = self._owned("b1", "Badblocker", tier="Bronze", socket=2, section="Player")
        b2 = self._owned("b2", "Badblocker", tier="Bronze", socket=3, section="Player")
        s3 = self._owned("s3", "Slingshot", tier="Bronze", socket=0, section="Storage")

        ctx.state.board = [s1, s2, b1, b2]
        ctx.state.stash = [s3]

        p1 = ctx.compute_payload()
        prop1 = _proposal_of(p1["optimization"])

        # 1. Alleen sectie/socket/volgorde wisselen -> zelfde key -> zelfde voorstel.
        ctx.state.board = [
            self._owned("s3", "Slingshot", tier="Bronze", socket=0, section="Player"),
            self._owned("b2", "Badblocker", tier="Bronze", socket=1, section="Player"),
            self._owned("b1", "Badblocker", tier="Bronze", socket=2, section="Player"),
            self._owned("s2", "Slingshot", tier="Bronze", socket=3, section="Player"),
        ]
        ctx.state.stash = [
            self._owned("s1", "Slingshot", tier="Bronze", socket=0, section="Storage"),
        ]
        self.assertEqual(
            optimization_state_key([s1, s2, b1, b2, s3], max_slots=4),
            optimization_state_key(ctx.state.all_owned_items(), max_slots=4),
        )
        p2 = ctx.compute_payload()
        self.assertEqual(_proposal_of(p2["optimization"]), prop1)

        # 2. Item geüpgraded (tier Bronze -> Diamond) -> key verandert -> vrije herberekening.
        ctx.state.board[0].tier = "Diamond"
        key_upgraded = optimization_state_key(ctx.state.all_owned_items(), max_slots=4)
        self.assertNotEqual(
            key_upgraded,
            optimization_state_key([s1, s2, b1, b2, s3], max_slots=4),
        )
        p3 = ctx.compute_payload()
        prop3 = _proposal_of(p3["optimization"])
        # s3 is nu Diamond en moet op het bord gekozen worden (ook als hij eerder in stash stond).
        self.assertIn("s3", {iid for iid, _ in prop3})

        # 3. Item erbij (sterke Marbles + Yo-Yo niet nodig, gewoon extra item in stash) -> key verandert.
        marbles = self._owned("mb", "Marbles", tier="Gold", socket=1, section="Storage")
        ctx.state.stash.append(marbles)
        key_added = optimization_state_key(ctx.state.all_owned_items(), max_slots=4)
        self.assertNotEqual(key_added, key_upgraded)
        p4 = ctx.compute_payload()
        prop4 = _proposal_of(p4["optimization"])
        self.assertIn("mb", {iid for iid, _ in prop4})

        # 4. Item weg (verwijder mb) -> key verandert -> vrije herberekening zonder mb.
        ctx.state.stash = [it for it in ctx.state.stash if it.instance_id != "mb"]
        key_removed = optimization_state_key(ctx.state.all_owned_items(), max_slots=4)
        self.assertNotEqual(key_removed, key_added)
        p5 = ctx.compute_payload()
        prop5 = _proposal_of(p5["optimization"])
        self.assertNotIn("mb", {iid for iid, _ in prop5})

    def test_state_key_resets_on_enchantment_skills_slots_and_slot_effects(self) -> None:
        """Reset-sleutel reageert op enchantment, skills, max_slots en slot_effects."""
        s1 = self._owned("s1", "Slingshot", tier="Bronze", socket=0, section="Player")
        s1_ench = self._owned(
            "s1", "Slingshot", tier="Bronze", socket=0, section="Player", enchantment="Shiny"
        )
        sk = self.gamedata.get_skill_by_title("Right-Handed")
        self.assertIsNotNone(sk)

        base = optimization_state_key([s1], max_slots=4, skills=[], slot_effects={})
        self.assertNotEqual(
            base, optimization_state_key([s1_ench], max_slots=4, skills=[], slot_effects={})
        )
        self.assertNotEqual(
            base, optimization_state_key([s1], max_slots=6, skills=[], slot_effects={})
        )
        self.assertNotEqual(
            base, optimization_state_key([s1], max_slots=4, skills=[sk], slot_effects={})
        )
        self.assertNotEqual(
            base,
            optimization_state_key([s1], max_slots=4, skills=[], slot_effects={0: "Heated"}),
        )

    def test_api_optimize_board_and_apply_match_displayed_proposal(self) -> None:
        """/api/optimize-board en /api/apply-optimization gebruiken hetzelfde voorstel als /api/state."""
        from fastapi.testclient import TestClient
        from backend.config import board_offset
        from backend.main import app, get_ctx

        with TestClient(app) as client:
            self.assertEqual(client.post("/api/reset-run").status_code, 200)
            self.assertEqual(client.post("/api/board-size", json={"max_slots": 4}).status_code, 200)

            c = get_ctx()
            c.state.board = [
                self._owned("s1", "Slingshot", socket=3, section="Player"),
                self._owned("s2", "Slingshot", socket=4, section="Player"),
                self._owned("b1", "Badblocker", socket=5, section="Player"),
                self._owned("b2", "Badblocker", socket=6, section="Player"),
            ]
            c.state.stash = [
                self._owned("s3", "Slingshot", socket=0, section="Storage"),
            ]

            r_state = client.get("/api/state")
            self.assertEqual(r_state.status_code, 200)
            shown = _proposal_of(r_state.json()["optimization"])

            # Wissel bord/stash-indeling en volgorde; /api/optimize-board moet hetzelfde bord tonen.
            c.state.board = [
                self._owned("s3", "Slingshot", socket=3, section="Player"),
                self._owned("b2", "Badblocker", socket=4, section="Player"),
                self._owned("b1", "Badblocker", socket=5, section="Player"),
                self._owned("s2", "Slingshot", socket=6, section="Player"),
            ]
            c.state.stash = [
                self._owned("s1", "Slingshot", socket=0, section="Storage"),
            ]

            r_opt = client.post("/api/optimize-board")
            self.assertEqual(r_opt.status_code, 200)
            self.assertEqual(_proposal_of(r_opt.json()["optimization"]), shown)

            # /api/apply-optimization past exact datzelfde bord toe.
            r_apply = client.post("/api/apply-optimization")
            self.assertEqual(r_apply.status_code, 200)
            applied = r_apply.json()
            applied_board = [
                (it["instance_id"], int(it["socket"]))
                for it in applied["state"]["board"]
            ]
            self.assertEqual(applied_board, [(iid, board_offset(4) + s) for iid, s in shown])
            self.assertFalse(applied["optimization"]["has_changes"])


if __name__ == "__main__":
    unittest.main()
