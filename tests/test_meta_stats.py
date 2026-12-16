"""MetaStatsStore en de meta-stats-koppeling in de payload (HOME-245)."""

from __future__ import annotations

try:
    import _tmpdir  # noqa: F401
except ModuleNotFoundError:
    from tests import _tmpdir  # noqa: F401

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

from backend.meta_stats import MetaStatsError, MetaStatsStore

FIXTURE = Path(__file__).parent / "fixtures" / "meta_stats_small.json"
CARD_A = "a5fda359-ceb0-4b00-bcac-810c9cecef8e"
CARD_B = "f0608f5b-5c6a-4c71-8cc4-f8abbdd951c9"


class TestMetaStats(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = Path(self._tmp.name) / "meta_stats.json"

    def _store(self) -> MetaStatsStore:
        return MetaStatsStore(self.path)

    def _loaded(self) -> MetaStatsStore:
        s = self._store()
        s.import_json(FIXTURE.read_bytes())
        return s

    def test_missing_file_is_empty(self) -> None:
        s = self._store()
        self.assertFalse(s.load())
        self.assertFalse(s.info()["loaded"])
        self.assertIsNone(s.card_stat("Dooley", CARD_A))
        self.assertEqual(s.archetypes("Dooley"), [])
        self.assertEqual(s.fingerprint, "")

    def test_invalid_file_is_empty(self) -> None:
        for content in (b"", b"{kapot", b"[]", b'{"updatedAt": "x"}'):
            self.path.write_bytes(content)
            s = self._store()
            self.assertFalse(s.load())
            self.assertFalse(s.loaded)

    def test_import_validates_and_persists_atomically(self) -> None:
        s = self._store()
        with self.assertRaises(MetaStatsError):
            s.import_json(b'{"updatedAt": "2026-01-01T00:00:00+00:00"}')
        self.assertFalse(self.path.exists())
        info = s.import_json(FIXTURE.read_bytes())
        self.assertTrue(info["loaded"])
        self.assertTrue(self.path.exists())
        self.assertFalse(self.path.with_name(self.path.name + ".tmp").exists())
        again = self._store()
        self.assertTrue(again.load())
        self.assertEqual(again.fingerprint, s.fingerprint)

    def test_import_accepts_dict_and_changes_fingerprint(self) -> None:
        s = self._loaded()
        before = s.fingerprint
        data = json.loads(FIXTURE.read_text(encoding="utf-8"))
        data["updatedAt"] = "2026-12-17T09:00:00+00:00"
        s.import_json(data)
        self.assertNotEqual(s.fingerprint, before)
        self.assertEqual(s.info()["updated_at"], "2026-12-17T09:00:00+00:00")

    def test_info(self) -> None:
        info = self._loaded().info()
        self.assertTrue(info["loaded"])
        self.assertGreater(info["total_runs"], 500_000)
        self.assertGreater(info["age_hours"], 0)

    def test_card_stat_and_delta(self) -> None:
        st = self._loaded().card_stat("Dooley", CARD_A)
        self.assertEqual(st["runs"], 5769)
        self.assertAlmostEqual(st["wins_avg"], 8.31)
        self.assertAlmostEqual(st["delta"], 8.31 - 7.98, places=3)
        self.assertAlmostEqual(st["ten_win_rate"], 3284 / 5769)
        self.assertAlmostEqual(st["perfect_rate"], 490 / 5769)
        self.assertIsNone(self._loaded().card_stat("Dooley", "bestaat-niet"))

    def test_card_stat_global_fallback(self) -> None:
        s = self._loaded()
        data = json.loads(FIXTURE.read_text(encoding="utf-8"))
        gid = data["items"][0]["card_id"]
        st = s.card_stat("Onbekende held", gid)
        self.assertIsNotNone(st)
        self.assertAlmostEqual(st["delta"], data["items"][0]["wins_avg"] - data["avgWins"], places=3)

    def test_pair_stat_is_order_independent(self) -> None:
        s = self._loaded()
        ab = s.pair_stat("Dooley", CARD_A, CARD_B)
        self.assertIsNotNone(ab)
        self.assertEqual(ab, s.pair_stat("Dooley", CARD_B, CARD_A))
        self.assertEqual(ab["boards"], 2951)
        self.assertAlmostEqual(ab["winrate"], 1782 / 2951)
        self.assertAlmostEqual(ab["adjacent_share"], 606 / 2951)

    def test_day_node_opponent_archetypes(self) -> None:
        s = self._loaded()
        dw = s.card_day_winrate("Dooley", "f07fc136-5917-4915-a9d5-2246cb290b0d", 1)
        self.assertEqual(dw["boards"], 5200)
        self.assertAlmostEqual(dw["winrate"], 2816 / 5200)
        self.assertIsNone(s.card_day_winrate("Dooley", CARD_A, 99))
        node = s.node_stat("Dooley", "002d8f6d-0e36-4921-89ed-3f0f28682d7b", 0)  # '*' als terugval
        self.assertEqual(node["pick_pct"], 59.5)
        opp = s.opponent_winrate("Vanessa", "Vanessa", 1)
        self.assertGreater(opp["n"], 0)
        arch = s.archetypes("Dooley")
        self.assertTrue(arch)
        self.assertTrue(arch[0]["core"])
        self.assertTrue(any(a["ten_win_rate"] for a in s.archetypes("Vanessa")))

    def test_card_meta_contract(self) -> None:
        s = self._loaded()
        self.assertEqual(set(s.card_meta("Dooley", CARD_A)), {"runs", "wins_avg", "delta", "ten_win_rate"})
        self.assertIsNone(s.card_meta("Dooley", "bestaat-niet"))
        self.assertIsNone(self._store().card_meta("Dooley", CARD_A))


class TestMetaStatsPayload(unittest.TestCase):
    """Payload-koppeling: ``meta_stats``, ``meta`` per aanbod en de cachesleutel."""

    def test_payload_and_cache_key(self) -> None:
        from backend.main import AppContext

        with tempfile.TemporaryDirectory() as tmp:
            c = AppContext()
            c.meta_stats = MetaStatsStore(Path(tmp) / "m.json")
            key_empty = c._recommendation_inputs()["key"]
            payload = c._build_payload(c._recommendations(c._recommendation_inputs()))
            self.assertFalse(payload["meta_stats"]["loaded"])

            c.meta_stats.import_json(FIXTURE.read_bytes())
            self.assertNotEqual(c._recommendation_inputs()["key"], key_empty)

            c.state.hero = "Dooley"
            c.state.offered_items = [
                {"template_id": CARD_A, "title": "x"},
                {"template_id": "onbekend", "title": "y"},
            ]
            out = c._with_meta(c.state.offered_items)
            self.assertEqual(out[0]["meta"]["runs"], 5769)
            self.assertIsNone(out[1]["meta"])
            self.assertNotIn("meta", c.state.offered_items[0])  # state niet vervuild
            self.assertTrue(c._build_payload(c._recommendations(c._recommendation_inputs()))["meta_stats"]["loaded"])


if __name__ == "__main__":
    unittest.main()
