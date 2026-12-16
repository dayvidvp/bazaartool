"""Aanbevelingencache en twee-fasen-broadcast (HOME-186)."""

from __future__ import annotations

try:
    import _tmpdir  # noqa: F401
except ModuleNotFoundError:
    from tests import _tmpdir  # noqa: F401

import asyncio
import json
import os
import threading
import unittest
from unittest import mock

os.environ["BAZAAR_NO_MONO"] = "1"

import isolate_settings  # noqa: F401
from backend import main as main_mod
from backend import optimizer as opt_mod
from backend.log_watcher import OwnedItem
from backend.main import AppContext
from backend.optimizer import (
    baseline_placement,
    build_upgrade_advice,
    match_meta_builds,
    optimize_placement,
    recommend_encounters,
    recommend_offers,
    recommend_skills,
)

REC_KEYS = (
    "optimization",
    "matched_builds",
    "recommendations",
    "skill_recommendations",
    "encounter_recommendations",
    "upgrade_advice",
)


class _FakeWs:
    def __init__(self) -> None:
        self.sent: list[dict] = []

    async def send_text(self, text: str) -> None:
        self.sent.append(json.loads(text))


def _make_ctx() -> AppContext:
    """Vaste state: board, stash, een skill en offers van elk type."""
    ctx = AppContext()
    gd = ctx.gamedata
    st = ctx.state
    st.reset_run(source="manual", keep_hero=False)
    st.hero = "Dooley"
    st.set_manual_max_slots(4)

    def owned(iid: str, title: str, socket: int, section: str) -> OwnedItem:
        c = gd.get_item_by_title(title)
        return OwnedItem(iid, c.id, c.title, c.size, c.slots, "Bronze", socket, section)

    st.board = [owned("yo", "Yo-Yo", 0, "Player"), owned("bb", "Badblocker", 1, "Player")]
    st.stash = [owned("mb", "Marbles", 0, "Storage")]
    st.add_manual_skill(gd.get_skill_by_title("Right-Handed").id)
    st.add_offer(gd.get_item_by_title("Slingshot").id, source="manual", confidence=100.0)
    skill = next(s for s in gd.skills_by_id.values() if s.title != "Right-Handed")
    st.add_offered_skill(skill.id, source="manual", confidence=100.0)
    enc = gd.search_encounters("", limit=1)[0]
    st.add_offered_encounter(enc["id"], source="manual", confidence=100.0)
    ctx.builds_store.builds = [
        {"id": "a", "hero": "Dooley", "item_ids": [st.board[0].template_id], "item_titles": ["Yo-Yo"]},
        {"id": "b", "hero": "Vanessa", "item_ids": [st.stash[0].template_id], "item_titles": ["Marbles"]},
    ]
    return ctx


class TestPayloadCache(unittest.TestCase):
    def test_recommendations_identical_to_uncached_calls(self) -> None:
        """Gedeelde baseline en cache geven hetzelfde als losse optimizer-aanroepen."""
        ctx = _make_ctx()
        st, gd, builds = ctx.state, ctx.gamedata, ctx.builds_store.builds
        payload = ctx.compute_payload()

        owned = st.all_owned_items()
        common = {"max_slots": 4, "slot_effects": st.slot_effects}
        sim_ctx = {"day": st.day, "health": st.health_max or st.health, "hero": st.hero}
        skills = st.active_skill_cards()
        encounters = recommend_encounters(
            st.hero, owned, st.offered_encounters, builds, gd,
            max_slots=4, active_skills=skills, day=st.day, player=ctx._player_combatant(),
        )
        baseline = baseline_placement(
            st.hero, owned, builds, gd, max_slots=4, skills=skills,
            slot_effects=st.slot_effects, day=st.day, health=st.health_max or st.health,
        )
        expected = {
            "optimization": optimize_placement(
                owned, gd, builds=builds, skills=skills, **common, **sim_ctx
            ),
            "matched_builds": match_meta_builds(st.hero, owned, builds, limit=8, gamedata=gd),
            "recommendations": recommend_offers(
                st.hero, owned, st.offered_items, builds, gd, skills=skills, **common,
                baseline=baseline, day=st.day, health=st.health_max or st.health,
            ),
            "skill_recommendations": recommend_skills(
                st.hero, owned, st.offered_skills, builds, gd, current_skills=skills, **common,
                baseline=baseline, day=st.day, health=st.health_max or st.health,
            ),
            "encounter_recommendations": encounters,
            "upgrade_advice": build_upgrade_advice(
                st.hero, owned, builds, gd, phase=st.phase,
                current_encounter=st.current_encounter,
                encounter_recommendations=encounters, skills=skills, **common
            ),
        }
        self.assertTrue(payload["recommendations"] and payload["skill_recommendations"])
        for key in REC_KEYS:
            got = payload[key]
            if key in ("recommendations", "skill_recommendations"):
                # ``meta`` (bazaardb-statistiek, HOME-245) komt er alleen in de payload bij
                got = [{k: v for k, v in r.items() if k != "meta"} for r in got]
            self.assertEqual(got, expected[key], key)
        # Nieuwe payloadvelden voor HOME-209/214.
        for key in ("win_chance", "win_chance_delta", "sim_coverage"):
            self.assertIn(key, payload["optimization"])
            self.assertIn(key, payload["recommendations"][0])
        self.assertIn("purchase_plan", payload)
        self.assertIn("steps", payload["purchase_plan"])
        self.assertIn("plan", payload)
        self.assertIsInstance(payload["plan"], list)

    def test_optimizer_only_reruns_when_relevant_input_changes(self) -> None:
        ctx = _make_ctx()
        with mock.patch.object(
            opt_mod, "optimize_placement", wraps=opt_mod.optimize_placement
        ) as inner, mock.patch.object(main_mod, "optimize_placement", inner):
            ctx.compute_payload()
            # 1x huidig bord, 1x baseline, 1x per offer en per skill-offer.
            self.assertEqual(inner.call_count, 4)

            # Alleen goud verandert: de kern (bord/offers) blijft gecachet, het aankoopplan
            # wordt wel opnieuw bepaald.
            ctx.state.gold = 42
            p_gold = ctx.compute_payload()
            self.assertEqual(inner.call_count, 4)
            self.assertEqual(p_gold["state"]["gold"], 42)

            # Dag verandert: de simulator rekent tegen de tegenstanders van die dag,
            # dus de kern wordt opnieuw berekend.
            ctx.state.hour = 3
            ctx.state.day = 5
            ctx.state.add_event("x")
            p = ctx.compute_payload()
            self.assertEqual(inner.call_count, 8)
            self.assertEqual(p["state"]["gold"], 42)

            ctx.state.board[0].tier = "Gold"
            ctx.compute_payload()
            self.assertEqual(inner.call_count, 12)

            ctx.language = "en"
            ctx.compute_payload()
            self.assertEqual(inner.call_count, 16)

            ctx.builds_store.builds = list(ctx.builds_store.builds[:1])
            ctx.compute_payload()
            self.assertEqual(inner.call_count, 20)

    def test_broadcast_pushes_state_before_recompute_is_done(self) -> None:
        ctx = _make_ctx()
        release = threading.Event()
        real = ctx._compute_core

        def slow_core(inp):
            release.wait(10)
            return real(inp)

        async def scenario() -> _FakeWs:
            ws = _FakeWs()
            ctx.ws_clients.add(ws)
            with mock.patch.object(ctx, "_compute_core", side_effect=slow_core):
                await ctx.broadcast_state()
                self.assertEqual(len(ws.sent), 1)
                self.assertEqual(ws.sent[0]["recommendations"], [])

                # Nieuwe snapshot terwijl de berekening loopt: state gaat meteen door.
                ctx.state.gold = 7
                await ctx.broadcast_state()
                self.assertEqual(ws.sent[-1]["state"]["gold"], 7)

                release.set()
                await ctx._refresh_task
                await ctx._broadcast_task
            return ws

        ws = asyncio.run(scenario())
        # begin, nieuwe snapshot, snelle fase (opties zonder winstkansen), volledige fase
        self.assertGreaterEqual(len(ws.sent), 3)
        self.assertFalse(ws.sent[-1]["sim_pending"])
        self.assertEqual(set(ws.sent[0]), set(ws.sent[-1]))
        self.assertTrue(ws.sent[-1]["recommendations"])
        self.assertIsNone(ctx._refresh_task)



class TestStableKeyWithMonster(unittest.TestCase):
    """Cachesleutel stabiel bij aangeboden monster; geen cancel-livelock (HOME-243)."""

    @staticmethod
    def _ctx_with_monster() -> AppContext:
        ctx = _make_ctx()
        gd, st = ctx.gamedata, ctx.state
        c = gd.get_item_by_title("28 Hour Fitness")
        st.board.append(OwnedItem("fit", c.id, c.title, c.size, c.slots, "Bronze", 2, "Player"))
        monster = gd.get_monster_by_title("Chilly Charles")
        st.add_offered_encounter(monster.encounter_id, source="manual", confidence=100.0)
        return ctx

    def test_key_stable_with_monster_offered(self) -> None:
        ctx = self._ctx_with_monster()
        a, b = ctx._recommendation_inputs(), ctx._recommendation_inputs()
        self.assertIsNotNone(a["player"])
        self.assertEqual(a["key"], b["key"])
        self.assertEqual(a["core_key"], b["core_key"])

    def test_repr_item_spec_has_no_function_address(self) -> None:
        from backend import combat_sim as cs

        gd = AppContext().gamedata
        bad = [
            c.title for c in gd.items_by_id.values()
            if " at 0x" in repr(cs.item_spec_from_card(c))
        ]
        self.assertEqual(bad, [])

    def test_refresh_completes_with_monster_offered(self) -> None:
        ctx = self._ctx_with_monster()
        ws = _FakeWs()
        ctx.ws_clients.add(ws)

        async def run() -> None:
            await ctx.broadcast_state()
            for _ in range(600):
                t = ctx._refresh_task
                if t is None:
                    break
                await asyncio.sleep(0.05)
            await asyncio.sleep(0.3)

        asyncio.run(run())
        self.assertIsNotNone(ctx._recs)
        self.assertEqual(ctx._recs[0], ctx._recommendation_inputs()["key"])

    def test_livelock_safety_net_forces_finish(self) -> None:
        ctx = _make_ctx()
        ctx._cancel_streak = main_mod.MAX_CANCEL_STREAK
        seen: list[bool] = []
        orig = ctx._recommendations

        def spy(inp, cancellable=False):
            seen.append(ctx._force_finish)
            ctx._wanted_key = "ander"  # zou normaal cancelen
            return orig(inp, cancellable)

        async def run() -> None:
            with mock.patch.object(ctx, "_recommendations", spy):
                await ctx._refresh_recommendations()

        asyncio.run(run())
        self.assertEqual(seen, [True])
        self.assertIsNotNone(ctx._recs)
        self.assertEqual(ctx._cancel_streak, 0)
        self.assertFalse(ctx._force_finish)

if __name__ == "__main__":
    unittest.main()


class TestRecomputeCancel(unittest.TestCase):
    """Verouderde berekening afbreken en timing (HOME-237)."""

    def test_stale_recompute_is_cancelled(self) -> None:
        from backend import sim_eval

        ctx = _make_ctx()
        inp = ctx._recommendation_inputs()
        ctx._wanted_key = "ander"  # state is intussen veranderd
        with self.assertRaises(sim_eval.Cancelled):
            ctx._recommendations(inp, True)
        self.assertIsNone(ctx._recs)  # niets verouderds gecachet
        ctx._wanted_key = inp["key"]
        recs = ctx._recommendations(inp, True)
        self.assertEqual(ctx._recs[0], inp["key"])
        self.assertTrue(recs["recommendations"])

    def test_recompute_timing_generous_bound(self) -> None:
        import time

        ctx = _make_ctx()
        t0 = time.perf_counter()
        ctx.compute_payload()
        self.assertLess(time.perf_counter() - t0, 8.0)
