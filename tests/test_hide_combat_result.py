"""Uitslag van een gevecht verbergen tot het gevecht afgelopen is (HOME-250)."""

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
from unittest.mock import patch

import isolate_settings  # noqa: F401
from backend.config import GAME_DATA_DB
from backend.gamedata import GameData
from backend.log_watcher import (
    COMBAT_REVEAL_MARGIN_S,
    RunState,
)


def _combat_raw(message_id: str, *, day: int, hour: int, duration_s: float = 10.0) -> dict:
    return {
        "message_id": message_id,
        "day": day,
        "hour": hour,
        "combat_type": "PVE",
        "winner": "Player",
        "frames": int(duration_s * 20),
        "duration_s": duration_s,
        "player_health_max": 500,
        "opponent_health_max": 350,
        "player_totals": {
            "damage": 300,
            "burn": 0,
            "poison": 0,
            "sandstorm": 0,
            "heal": 0,
            "regen": 0,
            "shield": 40,
            "joy": 0,
            "shield_absorbed": 10,
            "crits": 1,
        },
        "opponent_totals": {
            "damage": 120,
            "burn": 0,
            "poison": 0,
            "sandstorm": 0,
            "heal": 0,
            "regen": 0,
            "shield": 0,
            "joy": 0,
            "shield_absorbed": 0,
            "crits": 0,
        },
        "card_stats": {"itm_x": {"DamageDone": 300, "UseCount": 3}},
        "opponent_cards": [],
        "player_cards": [],
        "timeline": [
            {"t": 0.0, "p_hp": 500, "p_sh": 0, "o_hp": 350, "o_sh": 0},
            {"t": duration_s, "p_hp": 380, "p_sh": 0, "o_hp": 0, "o_sh": 0},
        ],
    }


def _snapshot(
    *,
    phase: str,
    day: int = 2,
    hour: int = 2,
    health: int = 500,
    victories: int = 0,
    defeats: int = 0,
    prestige: int = 10,
) -> dict:
    return {
        "id": 1,
        "run": {"day": day, "hour": hour, "victories": victories, "defeats": defeats},
        "state": {"state": phase},
        "player": {
            "hero": "Pygmalien",
            "Health": health,
            "HealthMax": 500,
            "Prestige": prestige,
        },
        "player_board": [],
        "player_stash": [],
        "player_skills": [],
        "offered": [],
    }


class TestHideCombatResult(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.gamedata = GameData(GAME_DATA_DB)

    def test_combat_hidden_during_combat_phase_and_revealed_on_phase_change(self) -> None:
        clock = [100.0]
        state = RunState(self.gamedata, hide_combat_result=True, now=lambda: clock[0])
        state.apply_mono_snapshot(
            _snapshot(phase="Combat", day=2, hour=2, health=500, prestige=10)
        )
        self.assertTrue(
            state.apply_combat_sim(_combat_raw("fight_hidden", day=2, hour=2))
        )

        summary = state.combat_summary()
        latest = summary["latest"]
        self.assertTrue(latest["result_hidden"])
        self.assertEqual(latest["id"], "fight_hidden")
        self.assertEqual(latest["day"], 2)
        self.assertEqual(latest["hour"], 2)
        self.assertEqual(latest["combat_type"], "PVE")
        self.assertTrue(latest["opponent"])
        for forbidden in (
            "won",
            "winner",
            "player_totals",
            "opponent_totals",
            "player_cards",
            "opponent_cards",
            "timeline",
            "player_health_max",
            "opponent_health_max",
        ):
            self.assertNotIn(forbidden, latest)
        self.assertTrue(summary["history"][0]["result_hidden"])
        self.assertNotIn("won", summary["history"][0])

        # Tellers en totalen tellen het verborgen gevecht nog niet mee.
        ms = summary["match_stats"]
        self.assertEqual(ms["fights"], 0)
        self.assertEqual(ms["wins"], 0)
        self.assertEqual(ms["losses"], 0)
        self.assertEqual(ms["total_damage"], 0)

        # De [Combat]-regel staat nog niet in het eventlog.
        self.assertFalse(any("[Combat]" in e for e in state.to_dict()["recent_events"]))

        # Ook ruim na de gesimuleerde duur blijft het verborgen zolang de fase
        # CombatState is voor dezelfde dag/uur.
        clock[0] += 1000.0
        self.assertTrue(state.combat_summary()["latest"]["result_hidden"])
        self.assertFalse(state.refresh_combat_visibility())

        # Snapshot tijdens gevecht met post-fight waarden lekt niets: health,
        # prestige, victories en defeats worden vastgehouden.
        state.apply_mono_snapshot(
            _snapshot(
                phase="Combat",
                day=2,
                hour=2,
                health=0,
                victories=1,
                prestige=1,
            )
        )
        held = state.to_dict()
        self.assertEqual(held["health"], 500)
        self.assertEqual(held["prestige"], 10)
        self.assertEqual(held["victories"], 0)
        self.assertEqual(held["defeats"], 0)
        self.assertTrue(state.combat_summary()["latest"]["result_hidden"])

        # Faseovergang onthult meteen; de nieuwste snapshotwaarden worden dan
        # toegepast en de teller/eventlogregel verschijnen.
        state.apply_mono_snapshot(
            _snapshot(phase="Choice", day=2, hour=2, health=120, victories=1, prestige=1)
        )
        summary = state.combat_summary()
        self.assertNotIn("result_hidden", summary["latest"])
        self.assertTrue(summary["latest"]["won"])
        self.assertEqual(summary["latest"]["id"], "fight_hidden")
        ms = summary["match_stats"]
        self.assertEqual(ms["fights"], 1)
        self.assertEqual(ms["wins"], 1)
        self.assertEqual(ms["losses"], 0)
        self.assertGreater(ms["total_damage"], 0)
        self.assertTrue(any("[Combat]" in e for e in state.to_dict()["recent_events"]))
        revealed_state = state.to_dict()
        self.assertEqual(revealed_state["health"], 120)
        self.assertEqual(revealed_state["prestige"], 1)
        self.assertEqual(revealed_state["victories"], 1)

    def test_time_fallback_reveals_without_sleep(self) -> None:
        clock = [50.0]
        state = RunState(self.gamedata, hide_combat_result=True, now=lambda: clock[0])
        state.phase = "Idle"  # geen fase-info
        self.assertTrue(
            state.apply_combat_sim(_combat_raw("fight_timer", day=3, hour=1, duration_s=5.0))
        )
        deadline = 50.0 + 5.0 + COMBAT_REVEAL_MARGIN_S
        self.assertEqual(state.next_combat_reveal_deadline(), deadline)

        self.assertTrue(state.combat_summary()["latest"]["result_hidden"])
        self.assertEqual(state.combat_summary()["match_stats"]["fights"], 0)
        self.assertFalse(any("[Combat]" in e for e in state.to_dict()["recent_events"]))

        clock[0] = deadline - 0.1
        self.assertTrue(state.combat_summary()["latest"]["result_hidden"])

        clock[0] = deadline
        self.assertTrue(state.refresh_combat_visibility())
        summary = state.combat_summary()
        self.assertNotIn("result_hidden", summary["latest"])
        self.assertTrue(summary["latest"]["won"])
        self.assertEqual(summary["match_stats"]["fights"], 1)
        self.assertTrue(any("[Combat]" in e for e in state.to_dict()["recent_events"]))
        self.assertIsNone(state.next_combat_reveal_deadline())

    def test_setting_off_keeps_current_behaviour(self) -> None:
        clock = [10.0]
        state = RunState(self.gamedata, hide_combat_result=False, now=lambda: clock[0])
        state.apply_mono_snapshot(_snapshot(phase="Combat", day=2, hour=2))
        self.assertTrue(
            state.apply_combat_sim(_combat_raw("fight_visible", day=2, hour=2))
        )
        summary = state.combat_summary()
        latest = summary["latest"]
        self.assertNotIn("result_hidden", latest)
        self.assertTrue(latest["won"])
        self.assertEqual(latest["winner"], "Player")
        self.assertNotIn("captured_at", latest)
        self.assertIn("timeline", latest)
        self.assertEqual(summary["match_stats"]["fights"], 1)
        self.assertEqual(summary["match_stats"]["wins"], 1)
        self.assertTrue(any("[Combat]" in e for e in state.to_dict()["recent_events"]))
        self.assertIsNone(state.next_combat_reveal_deadline())

    def test_turning_setting_off_reveals_pending_fight(self) -> None:
        clock = [20.0]
        state = RunState(self.gamedata, hide_combat_result=True, now=lambda: clock[0])
        state.apply_mono_snapshot(_snapshot(phase="Combat", day=2, hour=2))
        state.apply_combat_sim(_combat_raw("fight_toggle", day=2, hour=2))
        state.apply_mono_snapshot(
            _snapshot(phase="Combat", day=2, hour=2, health=90, victories=1)
        )
        self.assertEqual(state.to_dict()["health"], 500)
        self.assertTrue(state.set_hide_combat_result(False))
        summary = state.combat_summary()
        self.assertTrue(summary["latest"]["won"])
        self.assertEqual(summary["match_stats"]["fights"], 1)
        self.assertEqual(state.to_dict()["health"], 90)
        self.assertTrue(any("[Combat]" in e for e in state.to_dict()["recent_events"]))

    def test_placeholder_id_without_message_id_does_not_leak_winner(self) -> None:
        clock = [5.0]
        state = RunState(self.gamedata, hide_combat_result=True, now=lambda: clock[0])
        state.phase = "Idle"
        self.assertTrue(
            state.apply_combat_sim(_combat_raw("", day=1, hour=1, duration_s=5.0))
        )
        latest = state.combat_summary()["latest"]
        self.assertTrue(latest["result_hidden"])
        self.assertNotIn("Player", str(latest["id"]))
        self.assertNotIn("Opponent", str(latest["id"]))

    def test_endpoint_and_payload_contract(self) -> None:
        import backend.config as config_mod
        from fastapi.testclient import TestClient
        from backend.main import app

        with tempfile.TemporaryDirectory() as td:
            settings_path = Path(td) / "settings.json"
            with patch.dict(os.environ, {"BAZAAR_NO_MONO": "1"}), patch.object(
                config_mod, "SETTINGS_FILE", settings_path
            ):
                with TestClient(app) as client:
                    payload = client.get("/api/state").json()
                    self.assertIs(payload["settings"]["hide_combat_result"], True)
                    self.assertIs(payload["system"]["hide_combat_result"], True)

                    r_off = client.post(
                        "/api/settings/hide-combat-result", json={"enabled": False}
                    )
                    self.assertEqual(r_off.status_code, 200)
                    body_off = r_off.json()
                    self.assertIs(body_off["settings"]["hide_combat_result"], False)
                    self.assertIs(body_off["system"]["hide_combat_result"], False)
                    saved = json.loads(settings_path.read_text(encoding="utf-8"))
                    self.assertIs(saved["hide_combat_result"], False)

                    r_on = client.post(
                        "/api/settings/hide-combat-result", json={"enabled": True}
                    )
                    self.assertEqual(r_on.status_code, 200)
                    self.assertIs(r_on.json()["settings"]["hide_combat_result"], True)


if __name__ == "__main__":
    unittest.main()
