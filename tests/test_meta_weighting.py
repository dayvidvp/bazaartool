"""Meta-weging in de optimizer (HOME-246): zonder store ongewijzigd, met store begrensd bijgestuurd."""

from __future__ import annotations

try:
    import _tmpdir  # noqa: F401
except ModuleNotFoundError:
    from tests import _tmpdir  # noqa: F401

import copy
import json
import os
import tempfile
import unittest
from pathlib import Path

os.environ["BAZAAR_NO_MONO"] = "1"
try:
    import isolate_settings  # noqa: F401
except ModuleNotFoundError:
    from tests import isolate_settings  # noqa: F401

from backend import optimizer
from backend.config import GAME_DATA_DB
from backend.gamedata import GameData
from backend.log_watcher import OwnedItem
from backend.meta_stats import MetaStatsStore

FIXTURE = Path(__file__).parent / "fixtures" / "meta_stats_small.json"
CARD_A = "a5fda359-ceb0-4b00-bcac-810c9cecef8e"
CARD_B = "f0608f5b-5c6a-4c71-8cc4-f8abbdd951c9"
HERO = "Dooley"


class TestMetaWeighting(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.gd = GameData(GAME_DATA_DB)
        assert cls.gd.loaded, "GameData.db is required for tests"
        cls.raw = json.loads(FIXTURE.read_text(encoding="utf-8"))

    def _store(self, mutate=None) -> MetaStatsStore:
        data = copy.deepcopy(self.raw)
        if mutate:
            mutate(data)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        s = MetaStatsStore(Path(tmp.name) / "m.json")
        s.import_json(data)
        return s

    def _owned(self, tid: str, iid: str, socket: int, section: str = "Player") -> OwnedItem:
        c = self.gd.get_item(tid)
        self.assertIsNotNone(c)
        return OwnedItem(
            instance_id=iid, template_id=tid, title=c.title, size=c.size, slots=c.slots,
            tier=c.starting_tier or "Bronze", socket=socket, section=section,
        )

    def _score_a(self, store, delta_wins: float = 0.0) -> float:
        offers = [{"template_id": CARD_A}]
        recs = optimizer.recommend_offers(
            HERO, [], offers, [], self.gd, day=3, use_sim=False, meta_stats=store
        )
        return recs[0]

    def test_without_store_identical(self) -> None:
        offers = [{"template_id": CARD_A}, {"template_id": CARD_B}]
        a = optimizer.recommend_offers(HERO, [], offers, [], self.gd, day=3, use_sim=False)
        b = optimizer.recommend_offers(HERO, [], offers, [], self.gd, day=3, use_sim=False, meta_stats=None)
        strip = lambda rs: [{k: v for k, v in r.items() if k != "preview_board"} for r in rs]
        self.assertEqual(strip(a), strip(b))
        empty = MetaStatsStore(Path(tempfile.gettempdir()) / "bestaat_niet_246.json")
        c = optimizer.recommend_offers(HERO, [], offers, [], self.gd, day=3, use_sim=False, meta_stats=empty)
        self.assertEqual(strip(a), strip(c))

    def test_high_delta_raises_offer_score_bounded(self) -> None:
        base = self._score_a(None)

        def boost(d):
            for c in d["heroDetails"]["cardStats"]:
                if c["cardId"] == CARD_A:
                    c["winsAvg"] = 12.0
                    c["runs"] = 20000
                    c["tenWin"] = 18000

        hi = self._score_a(self._store(boost))
        self.assertGreater(hi["score"], base["score"])
        self.assertLessEqual(hi["score"] - base["score"], optimizer.META_CARD_MAX_POINTS + 1)
        self.assertTrue(any(r.startswith("Meta:") or "Meta:" in r for r in hi["reasons"]))

        def drop(d):
            for c in d["heroDetails"]["cardStats"]:
                if c["cardId"] == CARD_A:
                    c["winsAvg"] = 4.0
                    c["runs"] = 20000
                    c["tenWin"] = 100

        lo = self._score_a(self._store(drop))
        self.assertLess(lo["score"], base["score"])

    def test_few_runs_weaker(self) -> None:
        def mk(runs):
            def f(d):
                for c in d["heroDetails"]["cardStats"]:
                    if c["cardId"] == CARD_A:
                        c["winsAvg"] = 12.0
                        c["runs"] = runs
                        c["tenWin"] = int(runs * 0.9)
            return f

        many = self._score_a(self._store(mk(20000)))["score"]
        few = self._score_a(self._store(mk(20)))["score"]
        base = self._score_a(None)["score"]
        self.assertLessEqual(few - base, many - base)

    def test_skill_bonus(self) -> None:
        sk = next(iter(self.gd.skills_by_id.values()), None)
        if sk is None:
            self.skipTest("geen skills")

        def boost(d):
            d["heroDetails"]["cardStats"].append(
                {"hero": HERO, "kind": "skill", "runs": 20000, "cardId": sk.id,
                 "tenWin": 18000, "perfect": 0, "winsAvg": 12.0}
            )

        offers = [{"template_id": sk.id}]
        a = optimizer.recommend_skills(HERO, [], offers, [], self.gd, day=3, use_sim=False)[0]
        b = optimizer.recommend_skills(
            HERO, [], offers, [], self.gd, day=3, use_sim=False, meta_stats=self._store(boost)
        )[0]
        self.assertGreaterEqual(b["score"], a["score"])
        self.assertLessEqual(b["score"] - a["score"], optimizer.META_CARD_MAX_POINTS + 1)

    def test_pair_bonus_bounded_and_off_without_store(self) -> None:
        items = [self._owned(CARD_A, "i1", 0), self._owned(CARD_B, "i2", 1)]
        pairs = [(o, self.gd.get_item(o.template_id)) for o in items]
        ctx0 = optimizer._BoardScoring(None, pairs)
        s0 = optimizer.score_board_order(pairs, ctx=ctx0)[0]
        ctx1 = optimizer._BoardScoring(None, pairs)
        ctx1.meta_stats = self._store()
        ctx1.meta_hero = HERO
        s1 = optimizer.score_board_order(pairs, ctx=ctx1)[0]
        self.assertGreater(s1, s0)  # CARD_A/B: veel naast elkaar, hoge winrate
        self.assertLessEqual(s1 - s0, optimizer.META_PAIR_TOTAL_CAP)
        r = optimizer.optimize_placement(items, self.gd, hero=HERO, use_sim=False, meta_stats=self._store())
        self.assertIn("recommended_board", r)

    def test_archetypes_in_matched_builds(self) -> None:
        store = self._store()
        arch = store.archetypes(HERO)[0]
        owned = [self._owned(tid, f"o{i}", i) for i, tid in enumerate(arch["core"][:2])]
        res = optimizer.match_meta_builds(HERO, owned, [], gamedata=self.gd, meta_stats=store)
        self.assertTrue(res)
        self.assertEqual(res[0]["source"], "bazaardb")
        self.assertTrue(all(r["source"] == "bazaardb" for r in res))
        self.assertLessEqual(len(res), optimizer.META_ARCHETYPE_LIMIT)
        self.assertGreaterEqual(res[0]["match_weight"], 2 * META_CORE_MIN)
        # zonder store: geen archetypes
        self.assertEqual(optimizer.match_meta_builds(HERO, owned, [], gamedata=self.gd), [])

    def test_encounter_bonus(self) -> None:
        store = self._store()
        row = next(r for r in self.raw["nodeSummary"]["rows"] if self.gd.get_encounter(r["tid"]))
        offers = [{"template_id": row["tid"]}]
        a = optimizer.recommend_encounters(HERO, [], offers, [], self.gd, day=int(row["day"]) or 1)
        b = optimizer.recommend_encounters(
            HERO, [], offers, [], self.gd, day=int(row["day"]) or 1, meta_stats=store
        )
        self.assertLessEqual(abs(b[0]["score"] - a[0]["score"]), optimizer.META_ENC_MAX_POINTS + 1)


META_CORE_MIN = 1

if __name__ == "__main__":
    unittest.main()
