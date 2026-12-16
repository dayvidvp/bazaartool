"""Snelle fase (zonder sim) en top-N-sim (HOME-241)."""

from __future__ import annotations

try:
    import _tmpdir  # noqa: F401
except ModuleNotFoundError:
    from tests import _tmpdir  # noqa: F401

import asyncio
import json
import os
import time
import unittest
from unittest import mock

os.environ["BAZAAR_NO_MONO"] = "1"

import isolate_settings  # noqa: F401
from backend import optimizer as opt_mod, sim_eval

try:
    from _late_run import make_late_ctx
except ModuleNotFoundError:
    from tests._late_run import make_late_ctx


class _FakeWs:
    def __init__(self) -> None:
        self.sent: list[dict] = []

    async def send_text(self, text: str) -> None:
        self.sent.append(json.loads(text))


class TestFastPhase(unittest.TestCase):
    def setUp(self) -> None:
        sim_eval.clear_cache()
        self.ctx = make_late_ctx(n_board=8, n_stash=2)

    def test_fast_phase_does_not_simulate(self) -> None:
        inp = self.ctx._recommendation_inputs()
        self.ctx._wanted_key = inp["key"]
        with mock.patch.object(sim_eval, "simulate", side_effect=AssertionError("sim in snelle fase")), \
                mock.patch.object(opt_mod, "simulate", side_effect=AssertionError("sim in snelle fase")):
            t0 = time.perf_counter()
            self.ctx._fast_recommendations(inp)
            elapsed = time.perf_counter() - t0
        key, recs = self.ctx._fast_recs
        self.assertEqual(key, inp["key"])
        self.assertIsNone(self.ctx._recs)  # geen volledig resultaat
        self.assertTrue(recs["recommendations"])
        self.assertTrue(all(r.get("win_chance") is None for r in recs["recommendations"]))
        self.assertEqual(recs["plan"], [])
        self.assertLess(elapsed, 10.0)  # royale grens

    def test_two_pushes_fast_then_full(self) -> None:
        async def run() -> list[dict]:
            ws = _FakeWs()
            self.ctx.ws_clients.add(ws)
            await self.ctx.broadcast_state()
            await self.ctx._refresh_task
            await asyncio.sleep(0.05)
            return ws.sent

        sent = asyncio.run(run())
        pending = [p["sim_pending"] for p in sent]
        self.assertIn(True, pending)
        self.assertFalse(pending[-1])
        # Eerste push met opties (snelle fase) staat vóór de volledige.
        first_with_recs = next(i for i, p in enumerate(sent) if p["recommendations"])
        self.assertTrue(sent[first_with_recs]["sim_pending"])
        self.assertTrue(sent[-1]["recommendations"])

    def test_top_n_keeps_best_choice(self) -> None:
        """Top-N (standaard 3) kiest dezelfde beste offer/skill als een ruimere N."""
        def best(n: int) -> tuple:
            sim_eval.clear_cache()
            ctx = make_late_ctx(n_board=8, n_stash=2)
            with mock.patch.object(opt_mod, "SIM_ORDER_CANDIDATES", n):
                recs = ctx.compute_payload()
            return (
                recs["recommendations"][0]["title"],
                recs["skill_recommendations"][0]["title"],
                [it["instance_id"] for it in recs["optimization"]["recommended_board"]],
            )

        self.assertEqual(best(opt_mod.SIM_ORDER_CANDIDATES), best(8))

    def test_parts_timing_in_diag_counters(self) -> None:
        inp = self.ctx._recommendation_inputs()
        self.ctx._wanted_key = inp["key"]
        self.ctx._fast_recommendations(inp)
        diag = self.ctx.diag_counters()
        fast = diag["recompute_parts_ms"]["fast"]
        for name in ("optimize_placement", "offers", "skills", "encounters", "upgrade_advice"):
            self.assertIn(name, fast)
        self.assertEqual(diag["recompute_counts"]["board"], 8)
        self.assertEqual(diag["recompute_counts"]["stash"], 2)
        json.dumps(diag)  # moet in health.log passen

    def test_sim_topn_env_invalid(self) -> None:
        for raw, want in (("abc", 3), ("0", 1), ("-2", 1), ("5", 5)):
            with mock.patch.dict(os.environ, {"BAZAAR_SIM_TOPN": raw}):
                self.assertEqual(opt_mod._env_topn(), want)


if __name__ == "__main__":
    unittest.main()
