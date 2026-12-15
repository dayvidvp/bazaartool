"""Tests voor backend.sim_validation (kalibratie tegen echte gevechten, HOME-211)."""

from __future__ import annotations

try:
    import _tmpdir  # noqa: F401
except ModuleNotFoundError:
    from tests import _tmpdir  # noqa: F401

import io
import itertools
import json
import os
import shutil
import sys
import unittest
from contextlib import contextmanager, redirect_stdout
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend import sim_validation as sv  # noqa: E402
from backend.gamedata import CardItem  # noqa: E402

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "combat_fights.json"
_TMP_ROOT = _tmpdir.TMP_DIR
_TMP_COUNTER = itertools.count()


@contextmanager
def temp_dir():
    """Tijdelijke map binnen ``.tmp``, met overgeërfde rechten (geen tempfile-ACL)."""
    _TMP_ROOT.mkdir(exist_ok=True)
    path = _TMP_ROOT / f"simval-{os.getpid()}-{next(_TMP_COUNTER)}"
    path.mkdir()
    try:
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=True)


def card(cid: str, title: str, tooltips: list[str], attrs: dict, *, tags=(), slots=1) -> CardItem:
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
        tier_attributes={"Bronze": dict(attrs)},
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


def fake_gamedata() -> FakeGameData:
    sword = card("sword", "Sword", ["Deal 20 Damage"], {"CooldownMax": 1000, "DamageAmount": 20}, tags=["Weapon"])
    claw = card("claw", "Claw", ["Deal 10 Damage", "Gain 5 gold"], {"CooldownMax": 1000, "DamageAmount": 10})
    return FakeGameData([sword, claw])


def fight_record(
    fid: str,
    *,
    player: list[str],
    opponent: list[str],
    won: bool | None,
    duration: float | None = 10.0,
    hp: tuple[int, int] = (100, 100),
    timeline: list | None = None,
    totals: dict | None = None,
    skip_won_key: bool = False,
) -> dict:
    record = {
        "id": fid,
        "day": 2,
        "hour": 1,
        "combat_type": "PVE",
        "player_hero": "Vanessa",
        "opponent_name": "Oefenpop",
        "player_health_max": hp[0],
        "opponent_health_max": hp[1],
        "duration_s": duration,
        "player_totals": totals if totals is not None else {"damage": 100, "total_damage": 100},
        "opponent_totals": {"damage": 50, "total_damage": 50},
        "player_cards": [{"template_id": t, "card_type": "Item", "tier": "Bronze"} for t in player],
        "opponent_cards": [{"template_id": t, "card_type": "Item", "tier": "Bronze"} for t in opponent],
    }
    if not skip_won_key:
        record["won"] = won
        record["winner"] = "Player" if won else "Opponent"
    if timeline is not None:
        record["timeline"] = timeline
    return record


class TestNormalizationAndStorage(unittest.TestCase):
    def test_normalize_history_record(self):
        raw = {
            "id": "f-1",
            "day": 4,
            "hour": 2,
            "combat_type": "pve",
            "player_hero": "Vanessa",
            "opponent_name": "Wolf",
            "won": True,
            "winner": "Player",
            "duration_s": 12.34,
            "player_health_max": 300,
            "opponent_health_max": 250,
            "player_totals": {"damage": 100, "burn": 20, "heal": 5, "regen": 3, "onbekend": 9},
            "player_cards": [
                {"template_id": "a", "title": "Alpha", "card_type": "Item", "tier": "Bronze", "enchantment": "", "damage": 99},
                {"title": "zonder id"},
                {"instance_id": "skl_1", "template_id": "s", "title": "Skill", "type": "Skill"},
            ],
            "opponent_cards": [{"template_id": "b", "type": "Item"}],
            "timeline": [
                {"t": 0, "p_hp": 300, "o_hp": 250},
                {"t": 12.3, "p_hp": 120, "o_hp": 0},
            ],
        }
        rec = sv.normalize_fight(raw)
        self.assertEqual(rec["id"], "f-1")
        self.assertEqual(rec["combat_type"], "PVE")
        self.assertTrue(rec["won"])
        self.assertEqual(rec["duration_s"], 12.34)
        self.assertEqual(rec["player_totals"], {"damage": 100, "burn": 20, "heal": 5, "regen": 3, "total_damage": 120, "total_heal": 8})
        self.assertEqual(rec["player_cards"], [
            {"template_id": "a", "title": "Alpha", "card_type": "Item", "tier": "Bronze", "enchantment": ""},
            {"template_id": "s", "title": "Skill", "card_type": "Skill", "tier": "", "enchantment": ""},
        ])
        self.assertEqual(rec["opponent_cards"][0]["card_type"], "Item")
        self.assertEqual(rec["player_end_hp"], 120.0)
        self.assertEqual(rec["opponent_end_hp"], 0.0)
        # normaliseren is idempotent
        self.assertEqual(sv.normalize_fight(rec), rec)

    def test_normalize_raw_capture_payload(self):
        raw = {
            "winner": "Player",
            "day": 3,
            "combat_type": "PVE",
            "duration_s": 4.5,
            "player_health_max": 200,
            "opponent_health_max": 150,
            "player_totals": {"damage": 150},
            "opponent_totals": {"burn": 25},
            "player_cards": [
                {"instance_id": "itm_1", "template_id": "SWORD", "type": "Item", "tier": "Silver"},
                {"instance_id": "skl_2", "template_id": "skill", "type": "Skill"},
            ],
            "opponent_cards": [{"instance_id": "itm_9", "template_id": "claw", "type": "Item"}],
        }
        rec = sv.normalize_fight(raw)
        self.assertTrue(rec["won"])
        self.assertEqual(rec["winner"], "Player")
        self.assertTrue(rec["id"].startswith("fp:"))
        self.assertEqual([c["template_id"] for c in rec["player_cards"]], ["sword", "skill"])
        self.assertEqual([c["card_type"] for c in rec["player_cards"]], ["Item", "Skill"])
        self.assertEqual(rec["opponent_totals"], {"burn": 25, "total_damage": 25})
        self.assertEqual(sv.normalize_fight(rec), rec)

    def test_normalize_handles_missing_outcome_and_context_updates(self):
        rec = sv.normalize_fight({"id": "x", "player_cards": [{"template_id": "a"}]})
        self.assertIsNone(rec["won"])
        self.assertIsNone(sv.normalize_fight({"player_cards": [], "_context_update": True}))
        self.assertIsNone(sv.normalize_fight("geen dict"))
        # zelfde inhoud zonder id levert dezelfde fingerprint
        a = sv.normalize_fight({"player_cards": [{"template_id": "a"}], "won": True, "day": 1})
        b = sv.normalize_fight({"player_cards": [{"template_id": "a"}], "won": True, "day": 1})
        self.assertEqual(a["id"], b["id"])

    def test_read_source_formats(self):
        with temp_dir() as root:
            history_file = root / "export.json"
            history_file.write_text(json.dumps({"history": [
                {"id": "h1", "won": True, "player_cards": [{"template_id": "a"}], "opponent_cards": [{"template_id": "b"}]},
                {"id": "h2", "_context_update": True},
            ]}), encoding="utf-8")
            self.assertEqual([r["id"] for r in sv.read_source(history_file)], ["h1"])

            list_file = root / "list.json"
            list_file.write_text(json.dumps([
                {"id": "l1", "won": False, "player_cards": [{"template_id": "a"}]},
            ]), encoding="utf-8")
            self.assertEqual([r["id"] for r in sv.read_source(list_file)], ["l1"])

            ndjson = root / "capture.ndjson"
            lines = [
                json.dumps({"kind": "status", "data": {"phase": "Combat"}}),
                json.dumps({"kind": "combat_sim", "data": {
                    "winner": "Player", "player_cards": [{"template_id": "a"}],
                    "opponent_cards": [{"template_id": "b"}],
                }}),
                json.dumps({"kind": "combat_sim", "data": {"_context_update": True, "opponent_cards": []}}),
            ]
            ndjson.write_text("\n".join(lines) + "\n", encoding="utf-8")
            frames = sv.read_source(ndjson)
            self.assertEqual(len(frames), 1)
            self.assertEqual(frames[0]["winner"], "Player")

            # map: alle capture-bestanden samen, gesorteerd
            self.assertEqual(len(sv.read_source(root)), 3)
            with self.assertRaises(FileNotFoundError):
                sv.read_source(root / "bestaat-niet.json")

    def test_collect_and_store_merge_dedupe(self):
        with temp_dir() as root:
            store = root / "data" / "combat_fights.json"
            src = root / "export.json"
            src.write_text(json.dumps({"history": [
                fight_record("f1", player=["sword"], opponent=["claw"], won=True),
                fight_record("f2", player=["sword"], opponent=["claw"], won=False),
            ]}), encoding="utf-8")

            first = sv.collect_sources([src], store)
            self.assertEqual((first["incoming"], first["added"], first["updated"], first["total"]), (2, 2, 0, 2))
            self.assertTrue(store.exists())
            stored = sv.load_fights(store)
            self.assertEqual([f["id"] for f in stored], ["f1", "f2"])
            self.assertEqual(stored[0]["player_cards"][0]["template_id"], "sword")

            # nogmaals dezelfde bron: niets nieuws, niets bijgewerkt
            second = sv.collect_sources([src], store)
            self.assertEqual((second["added"], second["updated"], second["unchanged"], second["total"]), (0, 0, 2, 2))

            # gewijzigd record (andere duur) wordt bijgewerkt
            src.write_text(json.dumps({"history": [
                fight_record("f2", player=["sword"], opponent=["claw"], won=False, duration=99.0),
                fight_record("f3", player=["claw"], opponent=["sword"], won=True),
            ]}), encoding="utf-8")
            third = sv.collect_sources([src], store)
            self.assertEqual((third["added"], third["updated"], third["total"]), (1, 1, 3))
            by_id = {f["id"]: f for f in sv.load_fights(store)}
            self.assertEqual(by_id["f2"]["duration_s"], 99.0)
            self.assertEqual(sorted(by_id), ["f1", "f2", "f3"])

    def test_missing_store_and_env_override(self):
        with temp_dir() as root:
            missing = root / "geen.json"
            self.assertEqual(sv.load_fights(missing), [])
            override = root / "eigen.json"
            with mock.patch.dict(os.environ, {sv.STORE_ENV: str(override)}):
                self.assertEqual(sv.default_store_path(), override)
                sv.save_fights([sv.normalize_fight(fight_record("x", player=["sword"], opponent=["claw"], won=True))])
                self.assertTrue(override.exists())
                self.assertEqual(sv.load_fights()[0]["id"], "x")

    def test_corrupt_store_is_empty(self):
        with temp_dir() as root:
            store = root / "stuk.json"
            store.write_text("{geen json", encoding="utf-8")
            self.assertEqual(sv.load_fights(store), [])


class TestValidationWithFakeData(unittest.TestCase):
    def setUp(self):
        self.gd = fake_gamedata()
        self.fights = [
            fight_record("w1", player=["sword"], opponent=["claw"], won=True, duration=10.0,
                         timeline=[{"t": 0, "p_hp": 100}, {"t": 5, "p_hp": 60}]),
            fight_record("l1", player=["claw"], opponent=["sword"], won=False, duration=8.0),
            # opzettelijke ommekeer: voorspeld verlies, maar toch gewonnen
            fight_record("upset", player=["claw"], opponent=["sword"], won=True, duration=6.0),
        ]

    def test_calibration_buckets_and_card_attribution(self):
        report = sv.validate_fights(self.fights, self.gd, runs=20, seed=1)
        self.assertEqual(report["stored"], 3)
        self.assertEqual(report["validated"], 3)
        self.assertEqual(report["skipped"], [])
        cal = report["calibration"]
        self.assertAlmostEqual(cal["brier"], 1.0 / 3.0, places=3)
        self.assertAlmostEqual(cal["accuracy"], 2.0 / 3.0, places=3)
        self.assertAlmostEqual(cal["mean_abs_error"], 1.0 / 3.0, places=3)
        self.assertEqual((cal["wins"], cal["losses"]), (2, 1))
        self.assertGreater(cal["log_loss"], 0.0)

        buckets = {b["label"]: b for b in report["buckets"]}
        self.assertEqual(len(report["buckets"]), 10)
        self.assertEqual(buckets["0-10%"]["count"], 2)
        self.assertEqual(buckets["0-10%"]["avg_predicted"], 0.0)
        self.assertEqual(buckets["0-10%"]["actual_win_rate"], 0.5)
        self.assertEqual(buckets["90-100%"]["count"], 1)
        self.assertEqual(buckets["90-100%"]["avg_predicted"], 1.0)
        self.assertEqual(buckets["90-100%"]["actual_win_rate"], 1.0)
        self.assertEqual(buckets["50-60%"]["count"], 0)

        rows = {r["id"]: r for r in report["rows"]}
        self.assertEqual(rows["w1"]["win_chance"], 1.0)
        self.assertFalse(rows["w1"]["big_error"])
        self.assertEqual(rows["upset"]["win_chance"], 0.0)
        self.assertTrue(rows["upset"]["big_error"])
        self.assertEqual(rows["upset"]["abs_error"], 1.0)
        self.assertEqual(rows["w1"]["hp_left_real"], 60.0)
        self.assertIsNotNone(rows["w1"]["hp_left_sim"])
        self.assertEqual(rows["w1"]["duration_real_s"], 10.0)
        self.assertEqual(rows["w1"]["duration_diff_s"], round(rows["w1"]["duration_sim_s"] - 10.0, 2))
        self.assertEqual(rows["w1"]["player_total_damage"], 100)

        cards = {(c["side"], c["template_id"]): c for c in report["cards"]}
        self.assertEqual(cards[("player", "claw")]["fights"], 2)
        self.assertEqual(cards[("player", "claw")]["big_error_fights"], 1)
        self.assertEqual(cards[("player", "claw")]["big_error_rate"], 0.5)
        self.assertEqual(cards[("opponent", "sword")]["fights"], 2)
        self.assertEqual(cards[("opponent", "sword")]["big_error_fights"], 1)
        self.assertEqual(cards[("player", "sword")]["big_error_fights"], 0)
        # slechtste kaarten staan bovenaan
        self.assertGreaterEqual(report["cards"][0]["big_error_fights"], 1)

        unsup = report["unsupported"]
        self.assertEqual(unsup["fights_with_unsupported"], 3)
        self.assertEqual(unsup["effects"][0]["effect"], "Claw: Gain 5 gold")
        self.assertEqual((unsup["effects"][0]["fights"], unsup["effects"][0]["count"]), (3, 3))

        dur = report["duration"]
        self.assertEqual(dur["count"], 3)
        self.assertEqual(dur["mean_real_s"], 8.0)
        self.assertEqual(report["hp_left"]["count"], 1)
        self.assertEqual(report["damage"]["count"], 3)

    def test_reproducible_and_threshold_and_top(self):
        a = sv.validate_fights(self.fights, self.gd, runs=20, seed=1)
        b = sv.validate_fights(self.fights, self.gd, runs=20, seed=1)
        self.assertEqual(a, b)
        strict = sv.validate_fights(self.fights, self.gd, runs=20, seed=1, threshold=1.01)
        self.assertFalse(any(r["big_error"] for r in strict["rows"]))
        self.assertEqual(strict["cards"][0]["big_error_fights"], 0)
        limited = sv.validate_fights(self.fights, self.gd, runs=20, seed=1, top_n=1)
        self.assertEqual(len(limited["cards"]), 1)
        self.assertEqual(len(limited["unsupported"]["effects"]), 1)

    def test_unsupported_section_only_when_present(self):
        gd = FakeGameData([
            card("sword", "Sword", ["Deal 20 Damage"], {"CooldownMax": 1000, "DamageAmount": 20}, tags=["Weapon"]),
        ])
        fights = [fight_record("s1", player=["sword"], opponent=["sword"], won=True)]
        report = sv.validate_fights(fights, gd, runs=10, seed=1)
        self.assertEqual(report["unsupported"], {"fights_with_unsupported": 0, "effects": []})
        text = sv.report_text(report)
        self.assertIn("Kalibratie: Brier", text)
        self.assertNotIn("Niet-ondersteunde effecten", text)

    def test_unsupported_effects_from_simulation_are_aggregated(self):
        # Injecteer een niet-ondersteund effect in het simulatieresultaat zodat
        # de test niet afhangt van de actuele effectdekking van de speldata.
        gd = FakeGameData([
            card("sword", "Sword", ["Deal 20 Damage"], {"CooldownMax": 1000, "DamageAmount": 20}, tags=["Weapon"]),
        ])
        fights = [fight_record("s1", player=["sword"], opponent=["sword"], won=True)]
        real_simulate = sv.combat_sim.simulate

        def simulate_with_unsupported(*args, **kwargs):
            res = real_simulate(*args, **kwargs)
            res.unsupported_effects = {"Proefitem: Doe iets onbekends": 2}
            return res

        with mock.patch.object(sv.combat_sim, "simulate", side_effect=simulate_with_unsupported):
            report = sv.validate_fights(fights, gd, runs=10, seed=1)
        self.assertEqual(report["unsupported"], {
            "fights_with_unsupported": 1,
            "effects": [{"effect": "Proefitem: Doe iets onbekends", "fights": 1, "count": 2}],
        })
        text = sv.report_text(report)
        self.assertIn("Niet-ondersteunde effecten (in 1 van 1 gevechten):", text)
        self.assertIn("1x gevecht / 2x totaal  Proefitem: Doe iets onbekends", text)

    def test_skipped_fights_have_reasons(self):
        fights = self.fights + [
            fight_record("no-outcome", player=["sword"], opponent=["claw"], won=None, skip_won_key=True),
            fight_record("no-opp", player=["sword"], opponent=[], won=True),
            fight_record("unknown", player=["nope"], opponent=["claw"], won=True),
        ]
        report = sv.validate_fights(fights, self.gd, runs=10, seed=1)
        self.assertEqual(report["stored"], 6)
        self.assertEqual(report["validated"], 3)
        reasons = {s["id"]: s["reason"] for s in report["skipped"]}
        self.assertEqual(reasons, {
            "no-outcome": "no_outcome",
            "no-opp": "no_opponent_items",
            "unknown": "no_player_items",
        })

    def test_duplicate_input_ids_are_only_simulated_once(self):
        report = sv.validate_fights(self.fights + [dict(self.fights[0])], self.gd, runs=10, seed=1)
        self.assertEqual(report["stored"], 3)
        self.assertEqual(report["validated"], 3)

    def test_report_text_and_empty_report(self):
        report = sv.validate_fights(self.fights, self.gd, runs=20, seed=1)
        text = sv.report_text(report)
        self.assertIn("Kalibratie: Brier", text)
        self.assertIn("Per gevecht:", text)
        self.assertIn("grote afwijking", text)
        self.assertIn("Niet-ondersteunde effecten", text)
        self.assertIn("Claw: Gain 5 gold", text)
        self.assertIn("geen bekende tegenstander-items", sv.report_text(
            sv.validate_fights([fight_record("x", player=["sword"], opponent=[], won=True)], self.gd)
        ))
        empty = sv.validate_fights([], self.gd)
        self.assertEqual(empty["stored"], 0)
        self.assertIsNone(empty["calibration"]["brier"])
        self.assertIn("Geen gevechten om te simuleren", sv.report_text(empty))

    def test_report_text_flattens_multiline_effects(self):
        gd = FakeGameData([card("x", "X", ["Deal 10 Damage", "Gain 5 gold\nExtra regel"], {"CooldownMax": 1000, "DamageAmount": 10})])
        report = sv.validate_fights(
            [fight_record("m", player=["x"], opponent=["x"], won=True)], gd, runs=10, seed=1
        )
        text = sv.report_text(report)
        self.assertIn("X: Gain 5 gold Extra regel", text)
        self.assertNotIn("gold\nExtra", text)


class TestRealGameDataFixture(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from backend import config
        from backend.gamedata import GameData

        if not config.GAME_DATA_DB.exists():
            raise unittest.SkipTest("GameData.db niet gevonden")
        cls.gd = GameData(config.GAME_DATA_DB)

    def test_fixture_report(self):
        fights = sv.load_fights(FIXTURE)
        self.assertEqual(len(fights), 5)
        report = sv.validate_fights(fights, self.gd, runs=50, seed=1)
        self.assertEqual(report["stored"], 5)
        self.assertEqual(report["validated"], 3)
        reasons = {s["id"]: s["reason"] for s in report["skipped"]}
        self.assertEqual(reasons, {
            "home211-fixture-4": "no_opponent_items",
            "home211-fixture-5": "no_player_items",
        })
        cal = report["calibration"]
        self.assertIsNotNone(cal["brier"])
        self.assertGreaterEqual(cal["brier"], 0.0)
        self.assertLessEqual(cal["brier"], 1.0)
        rows = {r["id"]: r for r in report["rows"]}
        self.assertIn("home211-fixture-1", rows)
        self.assertTrue(rows["home211-fixture-1"]["won"])
        self.assertIsNotNone(rows["home211-fixture-1"]["win_chance"])
        self.assertEqual(rows["home211-fixture-1"]["duration_real_s"], 12.0)
        self.assertEqual(rows["home211-fixture-1"]["hp_left_real"], 210.0)
        self.assertEqual(rows["home211-fixture-1"]["player_total_damage"], 344)
        self.assertEqual(report["duration"]["count"], 3)
        self.assertEqual(report["hp_left"]["count"], 3)
        self.assertEqual(report["damage"]["count"], 3)
        # de opzettelijke ommekeer (zwak bord, toch gewonnen) valt op
        self.assertTrue(rows["home211-fixture-2"]["big_error"])
        cards = {(c["side"], c["template_id"]): c for c in report["cards"]}
        self.assertGreaterEqual(cards[("opponent", "e5af5b7c-2e8f-4135-8e14-8d1ea71908de")]["big_error_fights"], 1)
        # De fixture-items worden sinds HOME-206 volledig gesimuleerd: geen
        # niet-ondersteunde effecten, dus ook geen sectie in het tekstuele rapport.
        unsup = report["unsupported"]
        self.assertEqual(unsup["fights_with_unsupported"], 0)
        self.assertEqual(unsup["effects"], [])
        self.assertTrue(all(r["unsupported_count"] == 0 for r in report["rows"]))
        self.assertNotIn("Niet-ondersteunde effecten", sv.report_text(report))
        # vaste seed = reproduceerbaar rapport
        again = sv.validate_fights(fights, self.gd, runs=50, seed=1)
        self.assertEqual(report, again)

    def test_cli_collect_and_report(self):
        with temp_dir() as root:
            store = root / "combat_fights.json"
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = sv._main(["collect", "--source", str(FIXTURE), "--store", str(store), "--json"])
            self.assertEqual(rc, 0)
            collected = json.loads(buf.getvalue())
            self.assertEqual((collected["incoming"], collected["added"], collected["total"]), (5, 5, 5))
            self.assertTrue(store.exists())

            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = sv._main([
                    "report", "--store", str(store), "--runs", "50", "--seed", "1", "--json",
                ])
            self.assertEqual(rc, 0)
            report = json.loads(buf.getvalue())
            self.assertEqual(report["stored"], 5)
            self.assertEqual(report["validated"], 3)
            self.assertIn("calibration", report)

            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = sv._main(["report", "--store", str(store), "--runs", "50", "--seed", "1"])
            self.assertEqual(rc, 0)
            text = buf.getvalue()
            self.assertIn("Kalibratie: Brier", text)
            self.assertNotIn("Niet-ondersteunde effecten", text)
            self.assertIn("Overgeslagen:", text)

    def test_cli_report_without_store_is_friendly(self):
        with temp_dir() as root:
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = sv._main(["report", "--store", str(root / "leeg.json")])
            self.assertEqual(rc, 0)
            self.assertIn("Geen gevechten om te simuleren", buf.getvalue())


if __name__ == "__main__":
    unittest.main()
