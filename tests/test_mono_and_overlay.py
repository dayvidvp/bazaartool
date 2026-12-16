"""Tests for Direct Memory (Frida/Mono) integration and PyWebView overlay routes."""

from __future__ import annotations

try:
    import _tmpdir  # noqa: F401
except ModuleNotFoundError:
    from tests import _tmpdir  # noqa: F401

import contextlib
import io
import os
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

import isolate_settings  # noqa: F401
from backend.config import GAME_DATA_DB
from backend.gamedata import GameData
from backend.log_watcher import RunState
from backend.mono_capture_worker import SnapshotMerger, StopClock
from backend.mono_manager import MonoCaptureManager
from backend.optimizer import recommend_offers


class TestMonoAndOverlay(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.gamedata = GameData(GAME_DATA_DB)
        cls.sample_items = list(cls.gamedata.playable_items[:4])
        cls.sample_skill = next(iter(cls.gamedata.skills_by_id.values()))
        cls.sample_encounter = next(iter(cls.gamedata.encounters_by_id.values()))

    def test_01_apply_mono_snapshot_full_flow(self) -> None:
        state = RunState(self.gamedata)
        it_board = self.sample_items[0]
        it_stash = self.sample_items[1]
        it_offer_1 = self.sample_items[2]
        it_offer_2 = self.sample_items[3]

        snap = {
            "id": 1,
            "run": {"day": 4, "hour": 3, "victories": 2, "defeats": 1},
            "state": {
                "state": "Encounter",
                "current_encounter_id": self.sample_encounter.id,
                "reroll_cost": 4,
                "rerolls_remaining": 2,
                "selection_set": ["off_1", "skl_off_1"],
            },
            "player": {
                "hero": "Vanessa",
                "Level": 4,
                "Gold": 18,
                "Health": 720,
                "HealthMax": 850,
                "Prestige": 14,
                "unlocked_slots": 8,
            },
            "player_board": [
                {
                    "instance_id": "itm_board_1",
                    "template_id": it_board.id,
                    "tier": "Gold",
                    "socket": 3,
                    "section": "Hand",
                }
            ],
            "player_stash": [
                {
                    "instance_id": "itm_stash_1",
                    "template_id": it_stash.id,
                    "tier": "Silver",
                    "socket": 0,
                    "section": "Stash",
                }
            ],
            "player_skills": [
                {"instance_id": "skl_own_1", "template_id": self.sample_skill.id}
            ],
            "offered": [
                {
                    "instance_id": "off_1",
                    "template_id": it_offer_1.id,
                    "type": "Item",
                    "tier": "Silver",
                },
                {
                    "instance_id": "off_ignored",
                    "template_id": it_offer_2.id,
                    "type": "Item",
                    "tier": "Bronze",
                },
                {
                    "instance_id": "skl_off_1",
                    "template_id": self.sample_skill.id,
                    "type": "Skill",
                },
            ],
        }

        self.assertTrue(state.apply_mono_snapshot(snap))
        self.assertEqual(state.source, "mono")
        self.assertTrue(state.mono_active)
        self.assertEqual(state.hero, "Vanessa")
        self.assertEqual(state.phase, "EncounterState")
        self.assertEqual(state.day, 4)
        self.assertEqual(state.hour, 3)
        self.assertEqual(state.level, 4)
        self.assertEqual(state.gold, 18)
        self.assertEqual(state.health, 720)
        self.assertEqual(state.health_max, 850)
        self.assertEqual(state.prestige, 14)
        self.assertEqual(state.victories, 2)
        self.assertEqual(state.defeats, 1)
        self.assertEqual(state.reroll_cost, 4)
        self.assertEqual(state.rerolls_remaining, 2)
        self.assertEqual(state.effective_max_slots(), 8)
        self.assertFalse(state.positions_dirty)

        self.assertEqual(len(state.board), 1)
        self.assertEqual(state.board[0].socket, 3)
        self.assertEqual(state.board[0].tier, "Gold")
        self.assertEqual(len(state.stash), 1)
        self.assertEqual(state.stash[0].template_id, it_stash.id)
        self.assertEqual(len(state.skills), 1)

        # Filtered by selection_set (off_ignored excluded)
        self.assertEqual([o["template_id"] for o in state.offered_items], [it_offer_1.id])
        self.assertEqual([s["template_id"] for s in state.offered_skills], [self.sample_skill.id])

        # Manual enchantment preserved across subsequent snapshots
        self.assertTrue(state.update_owned_item("itm_board_1", enchantment="Fiery"))
        state.apply_mono_snapshot(snap)
        self.assertEqual(state.board[0].enchantment, "Fiery")

        # Combat clears offers and current_encounter
        combat_snap = {
            "id": 2,
            "run": {"day": 4, "hour": 4, "victories": 2, "defeats": 1},
            "state": {"state": "PVPCombat"},
            "player": {"hero": "Vanessa", "Gold": 18},
            "player_board": snap["player_board"],
            "player_stash": [],
            "offered": snap["offered"],
        }
        state.apply_mono_snapshot(combat_snap)
        self.assertEqual(state.phase, "PVPCombatState")
        self.assertEqual(state.offered_items, [])
        self.assertEqual(state.offered_skills, [])
        self.assertEqual(state.stash, [])
        self.assertIsNone(state.current_encounter)

        # NewRun resets run state while keeping hero
        new_run_snap = {
            "id": 3,
            "run": {"day": 1, "hour": 1, "victories": 0, "defeats": 0},
            "state": {"state": "NewRun"},
            "player": {"hero": "Vanessa", "Level": 1, "Gold": 0, "unlocked_slots": 4},
            "player_board": [],
            "player_stash": [],
            "offered": [],
        }
        state.apply_mono_snapshot(new_run_snap)
        self.assertEqual(state.phase, "StartRunAppState")
        self.assertEqual(state.day, 1)
        self.assertEqual(state.board, [])
        self.assertEqual(state.hero, "Vanessa")

    def test_02_snapshot_merger_carry_forward_and_deferred_backfill(self) -> None:
        merger = SnapshotMerger()
        base = {
            "id": 10,
            "hook_source": "gamesim-full",
            "timestamp": 1700000000000,
            "run": {"day": 5, "hour": 2},
            "state": {"state": "Encounter"},
            "player": {"hero": "Pygmalien", "Gold": 25, "Health": 900, "HealthMax": 1200},
            "player_board": [{"instance_id": "itm_1", "template_id": self.sample_items[0].id}],
            "player_stash": [],
            "player_skills": [],
            "offered": [{"instance_id": "itm_offer", "template_id": self.sample_items[1].id}],
            "opponent_board": [],
        }
        m1 = merger.merge_snapshot(base)
        self.assertEqual(len(m1["player_board"]), 1)
        self.assertIn("T", m1["timestamp"])

        # Dynamic delta: 300/300 HP regression guard + persistent board carry-forward + owner beats offered
        delta = {
            "id": 11,
            "hook_source": "dynamic-data",
            "run": {"day": 5, "hour": 3},
            "state": {"state": "Encounter"},
            "player": {"Gold": 20, "Health": 300, "HealthMax": 300},
            "player_board": [],
            "player_stash": [],
            "player_skills": [],
            "offered": [
                {"instance_id": "itm_1", "template_id": self.sample_items[0].id},
                {"instance_id": "itm_offer", "template_id": self.sample_items[1].id},
            ],
            "opponent_board": [],
        }
        m2 = merger.merge_snapshot(delta)
        self.assertEqual(m2["player"]["Health"], 900)
        self.assertEqual(m2["player"]["HealthMax"], 1200)
        self.assertEqual(m2["player"]["Gold"], 20)
        self.assertEqual(len(m2["player_board"]), 1)
        # itm_1 is owned so it must be evicted from offered
        self.assertEqual([c["instance_id"] for c in m2["offered"]], ["itm_offer"])

        # Late deferred_player_attrs enriches last merged snapshot
        enriched = merger.handle_deferred_attrs(
            {"snapshot_id": 11, "attrs": {"Prestige": 11, "Gold": 22}}
        )
        self.assertIsNotNone(enriched)
        self.assertEqual(enriched["player"]["Prestige"], 11)
        self.assertEqual(enriched["player"]["Gold"], 22)

        # Late deferred_cards backfill when snapshot_id < last_merged id and persistent list empty
        enriched_cards = merger.handle_deferred_cards(
            {
                "snapshot_id": 9,
                "cards": {
                    "player_stash": [
                        {"instance_id": "itm_late_stash", "template_id": self.sample_items[2].id}
                    ]
                },
            }
        )
        self.assertIsNotNone(enriched_cards)
        self.assertEqual(len(enriched_cards["player_stash"]), 1)

    def test_03_mono_manager_ndjson_parsing(self) -> None:
        async def _noop(*_args, **_kwargs) -> None:
            return None

        mgr = MonoCaptureManager(
            loop=None,
            on_snapshot=_noop,
            on_status_change=_noop,
            enabled=True,
        )
        self.assertFalse(mgr.is_live())

        self.assertEqual(
            mgr.handle_ndjson_line('{"kind":"status","state":"waiting_for_game","detail":""}'),
            "status",
        )
        self.assertEqual(mgr.state, "waiting_for_game")
        self.assertFalse(mgr.is_live())

        self.assertEqual(
            mgr.handle_ndjson_line('{"kind":"status","state":"attaching","detail":"PID 1234"}'),
            "status",
        )
        self.assertEqual(mgr.state, "attaching")

        self.assertEqual(
            mgr.handle_ndjson_line('{"kind":"status","state":"hooks_active","hooked_count":3}'),
            "status",
        )
        self.assertEqual(mgr.state, "hooks_active")
        self.assertEqual(mgr.hooked_count, 3)
        self.assertFalse(mgr.is_live())  # no snapshot yet

        self.assertEqual(
            mgr.handle_ndjson_line('{"kind":"snapshot","data":{"run":{"day":1}}}'),
            "snapshot",
        )
        self.assertEqual(mgr.snapshots_received, 1)
        self.assertTrue(mgr.is_live())

    def test_04_fastapi_routes_and_overlay(self) -> None:
        from backend.main import app

        with patch.dict(os.environ, {"BAZAAR_NO_MONO": "1"}), patch("backend.main.save_settings"):
            with TestClient(app) as client:
                r_index = client.get("/")
                self.assertEqual(r_index.status_code, 200)
                self.assertIn("Bazaar Helper", r_index.text)

                r_overlay = client.get("/overlay")
                self.assertEqual(r_overlay.status_code, 200)
                self.assertIn("Bazaar Helper Overlay", r_overlay.text)

                r_state = client.get("/api/state")
                self.assertEqual(r_state.status_code, 200)
                payload = r_state.json()
                self.assertIn("mono", payload["system"])
                for key in ("gold", "health", "health_max", "prestige", "victories", "defeats", "mono_active"):
                    self.assertIn(key, payload["state"])

                r_toggle = client.post("/api/settings/mono-capture", json={"enabled": False})
                self.assertEqual(r_toggle.status_code, 200)
                self.assertFalse(r_toggle.json()["system"]["mono_capture_enabled"])

    def test_overlay_focus_tracker(self) -> None:
        from backend.overlay import FocusTracker

        names = {10: "thebazaar.exe", 20: "explorer.exe"}
        tracker = FocusTracker(own_pid=1, exe_name_fn=lambda pid: names.get(pid, ""))

        self.assertTrue(tracker.update(20))  # game not seen yet
        self.assertTrue(tracker.update(10))  # game focused
        self.assertFalse(tracker.update(20))  # alt-tab
        self.assertFalse(tracker.update(0))  # focus in transit: unchanged
        self.assertTrue(tracker.update(1))  # overlay itself focused
        self.assertTrue(tracker.update(0))
        self.assertFalse(tracker.update(20))
        del names[10]  # game closed
        self.assertTrue(tracker.update(20))

    def test_05_overlay_api_exposes_no_public_non_callable_attrs(self) -> None:
        from backend.overlay import OverlayApi

        api = OverlayApi(
            host="127.0.0.1",
            port=8765,
            initial_geom={"x": 24, "y": 24, "width": 410, "height": 740},
            initial_collapsed=False,
        )
        api._window = object()
        public_non_callable = [
            name
            for name in dir(api)
            if not name.startswith("_") and not callable(getattr(api, name))
        ]
        self.assertEqual(public_non_callable, [])

    def test_06_stale_choices_cleared_strictly(self) -> None:
        state = RunState(self.gamedata)
        it_offer = self.sample_items[0]
        it_owned = self.sample_items[1]

        shop_snap = {
            "id": 100,
            "run": {"day": 3, "hour": 2, "victories": 1, "defeats": 0},
            "state": {
                "state": "Encounter",
                "current_encounter_id": self.sample_encounter.id,
                "selection_set": ["off_a", "skl_offer_pool"],
            },
            "player": {"hero": "Jules", "Level": 3, "Gold": 12, "unlocked_slots": 6},
            "player_board": [
                {"instance_id": "itm_owned_1", "template_id": it_owned.id, "socket": 0}
            ],
            "player_stash": [],
            "player_skills": [
                {"instance_id": "skl_offer_pool", "template_id": self.sample_skill.id}
            ],
            "offered": [
                {"instance_id": "off_a", "template_id": it_offer.id, "type": "Item"},
                # Already owned in board -> must be excluded even if present in offered
                {"instance_id": "itm_owned_1", "template_id": it_owned.id, "type": "Item"},
            ],
        }
        state.apply_mono_snapshot(shop_snap)
        self.assertEqual([o["template_id"] for o in state.offered_items], [it_offer.id])
        self.assertEqual([s["template_id"] for s in state.offered_skills], [self.sample_skill.id])
        self.assertEqual(state.skills, [])

        # SelectionSet becomes empty after buying/leaving -> offers must clear immediately
        empty_sel_snap = {
            **shop_snap,
            "id": 101,
            "state": {
                "state": "Encounter",
                "current_encounter_id": self.sample_encounter.id,
                "selection_set": [],
            },
        }
        state.apply_mono_snapshot(empty_sel_snap)
        self.assertEqual(state.offered_items, [])
        self.assertEqual(state.offered_skills, [])
        self.assertEqual(state.offered_encounters, [])

        # Re-populate shop, then change selection_set to unmatched IDs -> no fallback to stale offers
        state.apply_mono_snapshot(shop_snap)
        self.assertEqual(len(state.offered_items), 1)
        unmatched_sel_snap = {
            **shop_snap,
            "id": 102,
            "state": {
                "state": "Encounter",
                "current_encounter_id": self.sample_encounter.id,
                "selection_set": ["new_unseen_id"],
            },
        }
        state.apply_mono_snapshot(unmatched_sel_snap)
        self.assertEqual(state.offered_items, [])
        self.assertEqual(state.offered_skills, [])

    def test_07_snapshot_merger_clears_offered_across_boundaries(self) -> None:
        merger = SnapshotMerger()
        shop_snap = {
            "id": 200,
            "hook_source": "gamesim-full",
            "run": {"day": 4, "hour": 1},
            "state": {
                "state": "Encounter",
                "current_encounter_id": self.sample_encounter.id,
                "rerolls_remaining": 2,
                "selection_set": ["off_1"],
            },
            "player": {"hero": "Jules", "Gold": 15},
            "player_board": [{"instance_id": "itm_1", "template_id": self.sample_items[0].id}],
            "player_stash": [],
            "player_skills": [],
            "offered": [{"instance_id": "off_1", "template_id": self.sample_items[1].id}],
            "opponent_board": [],
        }
        m1 = merger.merge_snapshot(shop_snap)
        self.assertEqual(len(m1["offered"]), 1)

        # Boundary: hour changed (left shop) with dynamic-data and empty cards -> offered must NOT carry forward
        next_hour_delta = {
            "id": 201,
            "hook_source": "dynamic-data",
            "run": {"day": 4, "hour": 2},
            "state": {"state": "Choice"},
            "player": {"Gold": 15},
            "player_board": [],
            "player_stash": [],
            "player_skills": [],
            "offered": [],
            "opponent_board": [],
        }
        m2 = merger.merge_snapshot(next_hour_delta)
        self.assertEqual(m2["offered"], [])
        self.assertNotIn("selection_set", m2["state"])
        self.assertEqual(len(m2["player_board"]), 1)

        # Deferred cards arriving with offered=[] must clear previously held offered cards
        merger.merge_snapshot(shop_snap)
        cleared = merger.handle_deferred_cards(
            {
                "snapshot_id": 200,
                "cards": {
                    "player_board": [
                        {"instance_id": "itm_1", "template_id": self.sample_items[0].id}
                    ],
                    "offered": [],
                },
            }
        )
        self.assertIsNotNone(cleared)
        self.assertEqual(cleared["offered"], [])

    def test_08_mono_enchantments_owned_and_offered(self) -> None:
        state = RunState(self.gamedata)
        board_item = self.sample_items[0]
        stash_item = self.sample_items[1]
        offer_item = self.sample_items[2]

        snap = {
            "id": 300,
            "run": {"day": 5, "hour": 3, "victories": 3, "defeats": 1},
            "state": {"state": "Encounter", "selection_set": ["off_fiery"]},
            "player": {"hero": "Vanessa", "Level": 5, "Gold": 20, "unlocked_slots": 10},
            "player_board": [
                {
                    "instance_id": "itm_b1",
                    "template_id": board_item.id,
                    "tier": "Gold",
                    "socket": 0,
                    "enchantment": "Turbo",
                }
            ],
            "player_stash": [
                {
                    "instance_id": "itm_s1",
                    "template_id": stash_item.id,
                    "tier": "Silver",
                    "socket": 0,
                    "enchantment": "Ethereal",
                }
            ],
            "player_skills": [],
            "offered": [
                {
                    "instance_id": "off_fiery",
                    "template_id": offer_item.id,
                    "type": "Item",
                    "tier": "Gold",
                    "enchantment": "Fiery",
                }
            ],
        }
        self.assertTrue(state.apply_mono_snapshot(snap))
        self.assertEqual(state.board[0].enchantment, "Turbo")
        self.assertEqual(state.stash[0].enchantment, "Ethereal")
        self.assertEqual(state.offered_items[0]["enchantment"], "Fiery")

        recs = recommend_offers(
            "Vanessa",
            state.all_owned_items(),
            state.offered_items,
            [],
            self.gamedata,
            max_slots=10,
        )
        self.assertEqual(len(recs), 1)
        self.assertEqual(recs[0]["enchantment"], "Fiery")
        self.assertIn("Met Fiery-enchantment", recs[0]["reasons"])

    def test_09_capture_mono_agent_has_enchantment_support(self) -> None:
        js_path = Path(__file__).resolve().parent.parent / "backend" / "capture_mono_agent.js"
        js_src = js_path.read_text(encoding="utf-8")
        self.assertIn("const E_ENCHANTMENT", js_src)
        self.assertIn("c.enchantment=E_ENCHANTMENT[v]", js_src)
        self.assertGreaterEqual(js_src.count("E_ENCHANTMENT[v]"), 2)

    def test_10_snapshot_merger_carries_offered_across_deltas_with_board(self) -> None:
        merger = SnapshotMerger()
        base = {
            "id": 400,
            "hook_source": "dynamic-data",
            "run": {"day": 2, "hour": 1},
            "state": {
                "state": "Encounter",
                "current_encounter_id": "enc_1",
                "selection_set": ["ste_1", "ste_2"],
            },
            "player": {"hero": "Karnok", "Gold": 10},
            "player_board": [
                {"instance_id": "itm_owned_1", "template_id": self.sample_items[0].id}
            ],
            "player_stash": [],
            "player_skills": [],
            "offered": [
                {"instance_id": "ste_1", "template_id": self.sample_encounter.id, "type": "EncounterStep"},
                {"instance_id": "ste_2", "template_id": self.sample_encounter.id, "type": "EncounterStep"},
            ],
            "opponent_board": [],
        }
        m1 = merger.merge_snapshot(base)
        self.assertEqual(len(m1["offered"]), 2)

        # Follow-up dynamic-data delta in same encounter with player_board non-empty and offered=[]
        delta = {
            "id": 401,
            "hook_source": "dynamic-data",
            "run": {"day": 2, "hour": 1},
            "state": {
                "state": "Encounter",
                "current_encounter_id": "enc_1",
                "selection_set": ["ste_1", "ste_2"],
            },
            "player": {"Gold": 10},
            "player_board": [],
            "player_stash": [],
            "player_skills": [],
            "offered": [],
            "opponent_board": [],
        }
        m2 = merger.merge_snapshot(delta)
        self.assertEqual([c["instance_id"] for c in m2["offered"]], ["ste_1", "ste_2"])
        self.assertEqual(len(m2["player_board"]), 1)

    def test_11_snapshot_merger_event_step_transitions_and_disposal(self) -> None:
        steps = [
            e for e in self.gamedata.encounters_by_id.values()
            if e.card_type == "TCardEncounterStep"
        ]
        ev = next(
            e for e in self.gamedata.encounters_by_id.values()
            if e.card_type == "TCardEncounterEvent"
        )
        self.assertGreaterEqual(len(steps), 3)

        merger = SnapshotMerger()
        # Step 1: Enter event with 2 synchronous EncounterStep choices
        snap1 = {
            "id": 500,
            "hook_source": "dynamic-data(fast-gamesim)",
            "run": {"day": 1, "hour": 3},
            "state": {
                "state": "Encounter",
                "current_encounter_id": "enc_main",
                "selection_set": ["ste_a", "ste_b"],
            },
            "player": {"hero": "Karnok"},
            "player_board": [],
            "player_stash": [],
            "player_skills": [],
            "offered": [],
            "opponent_board": [],
            "card_template_events": [
                {"event_type": "card_dealt", "instance_id": "enc_main", "template_id": ev.id, "card_type": "EventEncounter"},
                {"event_type": "card_dealt", "instance_id": "ste_a", "template_id": steps[0].id, "card_type": "EncounterStep"},
                {"event_type": "card_dealt", "instance_id": "ste_b", "template_id": steps[1].id, "card_type": "EncounterStep"},
            ],
        }
        m1 = merger.merge_snapshot(snap1)
        self.assertEqual([c["instance_id"] for c in m1["offered"]], ["ste_a", "ste_b"])
        self.assertEqual(m1["state"].get("current_encounter_template_id"), ev.id)

        # Step 2: Sub-step inside same Encounter: ste_a purchased, ste_b disposed, ste_c dealt
        snap2 = {
            "id": 501,
            "hook_source": "dynamic-data(fast-gamesim)",
            "run": {"day": 1, "hour": 3},
            "state": {
                "state": "Encounter",
                "current_encounter_id": "enc_main",
                "selection_set": ["ste_c"],
            },
            "player": {"hero": "Karnok"},
            "player_board": [],
            "player_stash": [],
            "player_skills": [],
            "offered": [],
            "opponent_board": [],
            "card_template_events": [
                {"event_type": "card_purchased", "instance_id": "ste_a", "template_id": None, "card_type": "EncounterStep"},
                {"event_type": "card_disposed", "instance_id": "ste_b", "template_id": None, "card_type": "EncounterStep"},
                {"event_type": "card_dealt", "instance_id": "ste_c", "template_id": steps[2].id, "card_type": "EncounterStep"},
            ],
        }
        m2 = merger.merge_snapshot(snap2)
        self.assertEqual([c["instance_id"] for c in m2["offered"]], ["ste_c"])

        # Step 3: Empty selection_set clears offers immediately
        snap3 = {
            "id": 502,
            "hook_source": "dynamic-data(fast-gamesim)",
            "run": {"day": 1, "hour": 3},
            "state": {
                "state": "Encounter",
                "current_encounter_id": "enc_main",
                "selection_set": [],
            },
            "player": {"hero": "Karnok"},
            "player_board": [],
            "player_stash": [],
            "player_skills": [],
            "offered": [],
            "opponent_board": [],
        }
        m3 = merger.merge_snapshot(snap3)
        self.assertEqual(m3["offered"], [])

    def test_12_out_of_order_deferred_template_events_backfill_last_snapshot(self) -> None:
        step = next(
            e for e in self.gamedata.encounters_by_id.values()
            if e.card_type == "TCardEncounterStep"
        )
        ev = next(
            e for e in self.gamedata.encounters_by_id.values()
            if e.card_type == "TCardEncounterEvent"
        )
        merger = SnapshotMerger()
        merger.merge_snapshot(
            {
                "id": 600,
                "hook_source": "dynamic-data(fast-gamesim)",
                "run": {"day": 2, "hour": 2},
                "state": {
                    "state": "Encounter",
                    "current_encounter_id": "enc_late",
                    "selection_set": ["ste_late"],
                },
                "player": {"hero": "Vanessa"},
                "player_board": [],
                "player_stash": [],
                "player_skills": [],
                "offered": [],
                "opponent_board": [],
            }
        )
        # Newer snapshot arrives before snapshot 600's deferred events
        merger.merge_snapshot(
            {
                "id": 601,
                "hook_source": "dynamic-data(fast-gamesim)",
                "run": {"day": 2, "hour": 2},
                "state": {
                    "state": "Encounter",
                    "current_encounter_id": "enc_late",
                    "selection_set": ["ste_late"],
                },
                "player": {"hero": "Vanessa"},
                "player_board": [],
                "player_stash": [],
                "player_skills": [],
                "offered": [],
                "opponent_board": [],
            }
        )
        enriched = merger.handle_deferred_template_events(
            {
                "snapshot_id": 600,
                "card_template_events": [
                    {"event_type": "card_dealt", "instance_id": "enc_late", "template_id": ev.id, "card_type": "EventEncounter"},
                    {"event_type": "card_dealt", "instance_id": "ste_late", "template_id": step.id, "card_type": "EncounterStep"},
                ],
            }
        )
        self.assertIsNotNone(enriched)
        self.assertEqual([c["template_id"] for c in enriched["offered"]], [step.id])
        self.assertEqual(enriched["state"].get("current_encounter_template_id"), ev.id)

    def test_13_run_state_resolves_encounter_steps_and_template_id(self) -> None:
        steps = [
            e for e in self.gamedata.encounters_by_id.values()
            if e.card_type == "TCardEncounterStep"
        ][:2]
        ev = next(
            e for e in self.gamedata.encounters_by_id.values()
            if e.card_type == "TCardEncounterEvent"
        )
        state = RunState(self.gamedata)
        snap = {
            "id": 700,
            "run": {"day": 1, "hour": 2},
            "state": {
                "state": "Encounter",
                "current_encounter_id": "enc_inst_1",
                "current_encounter_template_id": ev.id,
                "selection_set": ["ste_1", "ste_2"],
            },
            "player": {"hero": "Karnok", "Level": 2, "Gold": 8, "unlocked_slots": 4},
            "player_board": [],
            "player_stash": [],
            "player_skills": [],
            "offered": [
                {"instance_id": "ste_1", "template_id": steps[0].id, "type": "EncounterStep"},
                {"instance_id": "ste_2", "template_id": steps[1].id, "type": "EncounterStep"},
            ],
        }
        self.assertTrue(state.apply_mono_snapshot(snap))
        self.assertIsNotNone(state.current_encounter)
        self.assertEqual(state.current_encounter["title"], ev.title)
        self.assertEqual([e["template_id"] for e in state.offered_encounters], [steps[0].id, steps[1].id])
        self.assertEqual(state.choice_context["kind"], "event")
        self.assertEqual(state.choice_context["label"], f"Event: {ev.title}")

    def test_14_gamedata_resolves_encounter_step_placeholders(self) -> None:
        meditation = self.gamedata.get_encounter_by_title("Meditation")
        self.assertIsNotNone(meditation)
        self.assertNotIn("{ability.", meditation.description)
        self.assertIn("1 XP", meditation.description)

    def test_15_capture_mono_agent_64bit_offsets_and_list_readers(self) -> None:
        js_path = Path(__file__).resolve().parent.parent / "backend" / "capture_mono_agent.js"
        js_src = js_path.read_text(encoding="utf-8")
        self.assertIn("const MONO_STRING_LENGTH_OFFSET = Process.pointerSize * 2;", js_src)
        self.assertIn("const MONO_ARRAY_LENGTH_OFFSET = Process.pointerSize * 3;", js_src)
        self.assertIn("const MONO_ARRAY_HEADER_64 = Process.pointerSize * 4;", js_src)
        self.assertIn('"EncounterStep"', js_src)
        self.assertIn("listFields['_items']", js_src)
        self.assertIn("itemsField=findNamedField(fields,['_items','items'])", js_src)
        self.assertIn("deferred_template_events", js_src)

    def test_16_overlay_backend_python_resolution_and_no_window(self) -> None:
        import subprocess
        import sys
        import tempfile
        from backend.overlay import _resolve_backend_python, _start_backend_subprocess

        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            pyw = td_path / "pythonw.exe"
            py = td_path / "python.exe"
            pyw.write_bytes(b"")
            py.write_bytes(b"")
            with patch.object(sys, "executable", str(pyw)):
                self.assertEqual(Path(_resolve_backend_python()), py)

        with patch("backend.overlay.subprocess.Popen") as popen_mock, patch(
            "backend.overlay._resolve_backend_python", return_value="C:\\venv\\python.exe"
        ):
            _start_backend_subprocess("127.0.0.1", 8765)
            popen_mock.assert_called_once()
            args, kwargs = popen_mock.call_args
            self.assertEqual(args[0][0], "C:\\venv\\python.exe")
            self.assertEqual(kwargs.get("stdin"), subprocess.DEVNULL)
            # Backend output goes to logs/backend.log (stderr merged into it),
            # or to DEVNULL if the log file could not be opened.
            stdout_target = kwargs.get("stdout")
            if stdout_target is subprocess.DEVNULL:
                self.assertEqual(kwargs.get("stderr"), subprocess.DEVNULL)
            else:
                self.assertTrue(str(getattr(stdout_target, "name", "")).endswith("backend.log"))
                self.assertEqual(kwargs.get("stderr"), subprocess.STDOUT)
            if sys.platform == "win32":
                self.assertEqual(kwargs.get("creationflags"), subprocess.CREATE_NO_WINDOW)

    def test_17_snapshot_merger_equips_skills_and_evicts_offered(self) -> None:
        skills_iter = iter(self.gamedata.skills_by_id.values())
        sk1 = next(skills_iter)
        sk2 = next(skills_iter)
        merger = SnapshotMerger()
        m1 = merger.merge_snapshot(
            {
                "id": 800,
                "hook_source": "dynamic-data(fast-gamesim)",
                "run": {"day": 1, "hour": 2},
                "state": {"state": "Encounter", "selection_set": ["skl_SaqmatS", "skl_QXiLQ_q"]},
                "player": {"hero": "Karnok"},
                "player_board": [],
                "player_stash": [],
                "player_skills": [],
                "offered": [],
                "opponent_board": [],
                "card_template_events": [
                    {"event_type": "card_dealt", "instance_id": "skl_SaqmatS", "template_id": sk1.id, "card_type": "Skill"},
                    {"event_type": "card_dealt", "instance_id": "skl_QXiLQ_q", "template_id": sk2.id, "card_type": "Skill"},
                ],
            }
        )
        self.assertEqual({c["instance_id"] for c in m1["offered"]}, {"skl_SaqmatS", "skl_QXiLQ_q"})

        # Pick skl_SaqmatS -> skill_equipped without template_id recovers template from cache & evicts from offered
        m2 = merger.merge_snapshot(
            {
                "id": 801,
                "hook_source": "dynamic-data(fast-gamesim)",
                "run": {"day": 1, "hour": 2},
                "state": {"state": "Encounter", "selection_set": ["skl_QXiLQ_q"]},
                "player": {"hero": "Karnok"},
                "player_board": [],
                "player_stash": [],
                "player_skills": [],
                "offered": [],
                "opponent_board": [],
                "card_template_events": [
                    {"event_type": "skill_equipped", "instance_id": "skl_SaqmatS", "template_id": None, "card_type": "Skill", "owner": "Player"},
                ],
            }
        )
        self.assertEqual([s["template_id"] for s in m2["player_skills"]], [sk1.id])
        self.assertEqual([c["instance_id"] for c in m2["offered"]], ["skl_QXiLQ_q"])

    def test_18_snapshot_merger_live_player_skills_before_and_after_snapshot(self) -> None:
        sk1 = next(iter(self.gamedata.skills_by_id.values()))
        merger = SnapshotMerger()

        # Before any merged snapshot arrives
        early = merger.handle_live_player_skills(
            {"player_skills": [{"instance_id": "skl_SaqmatS", "template_id": sk1.id, "type": "Skill"}]}
        )
        self.assertIsNotNone(early)
        self.assertEqual(early["hook_source"], "live-data-skills")
        self.assertEqual([s["template_id"] for s in early["player_skills"]], [sk1.id])
        self.assertIsNone(merger.last_snapshot)

        # After a merged snapshot exists
        merger.merge_snapshot(
            {
                "id": 900,
                "hook_source": "dynamic-data(fast-gamesim)",
                "run": {"day": 1, "hour": 3},
                "state": {"state": "Choice"},
                "player": {"hero": "Karnok"},
                "player_board": [],
                "player_stash": [],
                "player_skills": [],
                "offered": [],
                "opponent_board": [],
            }
        )
        enriched = merger.handle_live_player_skills(
            {"player_skills": [{"instance_id": "skl_SaqmatS", "template_id": sk1.id, "type": "Skill"}]}
        )
        self.assertIsNotNone(enriched)
        self.assertEqual(enriched["state"]["state"], "Choice")
        self.assertEqual([s["template_id"] for s in enriched["player_skills"]], [sk1.id])

    def test_19_run_state_replaces_unresolved_log_skills_via_live_and_delta(self) -> None:
        skills_iter = iter(self.gamedata.skills_by_id.values())
        sk1 = next(skills_iter)
        sk2 = next(skills_iter)
        state = RunState(self.gamedata)
        state.process_line("[21:24:41.915] [AppState] Selected skill skl_SaqmatS to socket SkillSocket_0")
        state.process_line("[21:24:44.932] [AppState] Selected skill skl_QXiLQ_q to socket SkillSocket_0")
        state.phase = "ChoiceState"
        state.add_offer(self.sample_items[0].id)
        self.assertEqual([s["title"] for s in state.skills], ["skl_SaqmatS", "skl_QXiLQ_q"])

        # 1) live-data-skills resolves both without touching phase or offered_items
        self.assertTrue(
            state.apply_mono_snapshot(
                {
                    "hook_source": "live-data-skills",
                    "player_skills": [
                        {"instance_id": "skl_SaqmatS", "template_id": sk1.id, "type": "Skill"},
                        {"instance_id": "skl_QXiLQ_q", "template_id": sk2.id, "type": "Skill"},
                    ],
                }
            )
        )
        self.assertEqual(state.phase, "ChoiceState")
        self.assertEqual(len(state.offered_items), 1)
        self.assertEqual([s["title"] for s in state.skills], [sk1.title, sk2.title])

        # 2) skill_equipped delta merges into existing skills instead of wiping others
        state2 = RunState(self.gamedata)
        state2.process_line("[21:24:41.915] [AppState] Selected skill skl_SaqmatS to socket SkillSocket_0")
        state2.process_line("[21:24:44.932] [AppState] Selected skill skl_QXiLQ_q to socket SkillSocket_0")
        state2.apply_mono_snapshot(
            {
                "id": 910,
                "run": {"day": 1, "hour": 2},
                "state": {"state": "Encounter"},
                "player": {"hero": "Karnok"},
                "player_board": [],
                "player_stash": [],
                "player_skills": [
                    {
                        "instance_id": "skl_SaqmatS",
                        "template_id": sk1.id,
                        "type": "Skill",
                        "_synthetic_from_event": "skill_equipped",
                    }
                ],
                "offered": [],
            }
        )
        self.assertEqual([s["title"] for s in state2.skills], [sk1.title, "skl_QXiLQ_q"])

    def test_20_capture_mono_agent_supports_live_skills_and_skill_equipped(self) -> None:
        js_path = Path(__file__).resolve().parent.parent / "backend" / "capture_mono_agent.js"
        js_src = js_path.read_text(encoding="utf-8")
        self.assertIn("mono_field_static_get_value", js_src)
        self.assertIn("GameSimEventPlayerSkillEquipped", js_src)
        # HOME-188: skills en events worden niet meer op de game-thread gelezen
        self.assertNotIn("readLivePlayerSkills", js_src)
        self.assertNotIn("r.card_template_events", js_src)
        self.assertNotIn("Process.findRangeByAddress(", js_src)
        self.assertIn("readLivePlayerInventory", js_src)
        self.assertIn("live_player_inventory", js_src)
        self.assertIn("scheduleLiveInventorySync", js_src)
        self.assertIn("<Hand>k__BackingField", js_src)
        self.assertIn("<Stash>k__BackingField", js_src)
        self.assertIn("<Template>k__BackingField", js_src)
        self.assertIn("<Container>k__BackingField", js_src)

    def test_21_stop_backend_subprocess_uses_taskkill_when_alive(self) -> None:
        import sys
        from unittest.mock import MagicMock
        from backend.overlay import _stop_backend_subprocess

        proc = MagicMock()
        proc.pid = 42424
        proc.poll.return_value = None
        proc.wait.side_effect = [TimeoutError(), None]

        with patch("backend.overlay.urllib.request.urlopen", side_effect=OSError("down")), patch(
            "backend.overlay.subprocess.run"
        ) as run_mock:
            _stop_backend_subprocess(proc, "127.0.0.1", 8765)
            if sys.platform == "win32":
                run_mock.assert_called_once()
                cmd = run_mock.call_args[0][0]
                self.assertEqual(cmd[:4], ["taskkill", "/F", "/T", "/PID"])
                self.assertEqual(cmd[4], "42424")

    def test_22_snapshot_merger_live_player_inventory_updates_board_stash_and_evicts_offered(self) -> None:
        it0, it1, it2 = self.sample_items[0], self.sample_items[1], self.sample_items[2]
        sk1 = self.sample_skill
        merger = SnapshotMerger()
        merger.merge_snapshot(
            {
                "id": 1000,
                "hook_source": "dynamic-data(fast-gamesim)",
                "run": {"day": 3, "hour": 1},
                "state": {"state": "Encounter", "selection_set": ["itm_new_stash"]},
                "player": {"hero": "Karnok"},
                "player_board": [{"instance_id": "itm_b1", "template_id": it0.id, "socket": 0}],
                "player_stash": [],
                "player_skills": [],
                "offered": [{"instance_id": "itm_new_stash", "template_id": it1.id, "type": "Item"}],
                "opponent_board": [],
            }
        )
        updated = merger.handle_live_player_inventory(
            {
                "player_board": [
                    {"instance_id": "itm_b1", "template_id": it0.id, "tier": "Gold", "socket": 0},
                    {"instance_id": "itm_b2", "template_id": it2.id, "tier": "Silver", "socket": 2},
                ],
                "player_stash": [
                    {"instance_id": "itm_new_stash", "template_id": it1.id, "tier": "Bronze", "socket": 0}
                ],
                "player_skills": [
                    {"instance_id": "skl_1", "template_id": sk1.id, "type": "Skill"}
                ],
                "unlocked_slots": 8,
            }
        )
        self.assertIsNotNone(updated)
        self.assertTrue(updated.get("_live_inventory_authoritative"))
        self.assertEqual([c["template_id"] for c in updated["player_board"]], [it0.id, it2.id])
        self.assertEqual([c["template_id"] for c in updated["player_stash"]], [it1.id])
        self.assertEqual([s["template_id"] for s in updated["player_skills"]], [sk1.id])
        self.assertEqual(updated["player"]["unlocked_slots"], 8)
        self.assertEqual(updated["offered"], [])

        # Emptying stash via live_player_inventory must clear stash too
        cleared_stash = merger.handle_live_player_inventory(
            {
                "player_board": [{"instance_id": "itm_b1", "template_id": it0.id, "tier": "Gold", "socket": 0}],
                "player_stash": [],
                "player_skills": [{"instance_id": "skl_1", "template_id": sk1.id, "type": "Skill"}],
            }
        )
        self.assertIsNotNone(cleared_stash)
        self.assertEqual(cleared_stash["player_stash"], [])

    def test_23_run_state_live_inventory_updates_builds_without_clearing_offers(self) -> None:
        from backend.optimizer import match_meta_builds

        it0, it1, it2 = self.sample_items[0], self.sample_items[1], self.sample_items[2]
        state = RunState(self.gamedata)
        state.hero = "Karnok"
        state.phase = "ChoiceState"
        state.add_offer(it2.id)

        self.assertTrue(
            state.apply_mono_snapshot(
                {
                    "hook_source": "live-data-inventory",
                    "player": {"unlocked_slots": 8},
                    "player_board": [
                        {"instance_id": "itm_b1", "template_id": it0.id, "tier": "Gold", "socket": 1}
                    ],
                    "player_stash": [
                        {"instance_id": "itm_s1", "template_id": it1.id, "tier": "Silver", "socket": 0}
                    ],
                    "player_skills": [
                        {"instance_id": "skl_1", "template_id": self.sample_skill.id}
                    ],
                }
            )
        )
        self.assertEqual(state.phase, "ChoiceState")
        self.assertEqual(len(state.offered_items), 1)
        self.assertEqual(state.effective_max_slots(), 8)
        self.assertEqual([i.template_id for i in state.board], [it0.id])
        self.assertEqual([i.template_id for i in state.stash], [it1.id])

        builds = [
            {
                "id": 1,
                "hero": "Karnok",
                "title": "Starter",
                "item_ids": [it0.id, it2.id],
                "item_titles": [it0.title, it2.title],
                "url": "https://bazaar-builds.net/starter/",
            },
            {
                "id": 2,
                "hero": "Karnok",
                "title": "Pivot",
                "item_ids": [it0.id, it1.id],
                "item_titles": [it0.title, it1.title],
                "url": "https://bazaar-builds.net/pivot/",
            },
        ]
        matched = match_meta_builds("Karnok", state.all_owned_items(), builds, gamedata=self.gamedata)
        self.assertEqual(matched[0]["title"], "Pivot")
        self.assertEqual(matched[0]["match_count"], 2)

    def test_24_match_meta_builds_prefers_board_tags_and_cross_hero_pivots(self) -> None:
        from backend.log_watcher import OwnedItem
        from backend.optimizer import match_meta_builds

        weapons = [c for c in self.gamedata.playable_items if "Weapon" in c.tags][:3]
        non_weapons = [c for c in self.gamedata.playable_items if "Weapon" not in c.tags][:2]
        self.assertEqual(len(weapons), 3)
        self.assertEqual(len(non_weapons), 2)

        owned = [
            OwnedItem("i1", weapons[0].id, weapons[0].title, weapons[0].size, weapons[0].slots, "Gold", 0, "Player"),
            OwnedItem("i2", weapons[1].id, weapons[1].title, weapons[1].size, weapons[1].slots, "Silver", 1, "Player"),
            OwnedItem("i3", non_weapons[0].id, non_weapons[0].title, non_weapons[0].size, non_weapons[0].slots, "Bronze", 0, "Storage"),
        ]
        builds = [
            {
                "id": 10,
                "hero": "Karnok",
                "title": "Stash Only Build",
                "date": "2026-12-01",
                "item_ids": [non_weapons[0].id, non_weapons[1].id],
                "item_titles": [non_weapons[0].title, non_weapons[1].title],
            },
            {
                "id": 11,
                "hero": "Karnok",
                "title": "Active Weapon Build",
                "date": "2026-11-01",
                "item_ids": [weapons[0].id, weapons[2].id],
                "item_titles": [weapons[0].title, weapons[2].title],
            },
            {
                "id": 12,
                "hero": "Vanessa",
                "title": "Cross Hero Two-Item Pivot",
                "date": "2026-12-02",
                "item_ids": [weapons[0].id, weapons[1].id, weapons[2].id],
                "item_titles": [weapons[0].title, weapons[1].title, weapons[2].title],
            },
        ]
        matched = match_meta_builds("Karnok", owned, builds, limit=5, gamedata=self.gamedata)
        # 2 exact matches from Cross Hero Pivot ranks first above 1-match builds,
        # and Active Weapon Build (on board + Weapon tag overlap) beats Stash Only Build.
        self.assertEqual([b["title"] for b in matched], [
            "Cross Hero Two-Item Pivot",
            "Active Weapon Build",
            "Stash Only Build",
        ])

    def test_25_overlay_api_open_url_validates_http_schemes(self) -> None:
        from backend.overlay import OverlayApi

        api = OverlayApi("127.0.0.1", 8765, {"x": 24, "y": 24, "width": 410, "height": 740}, False)
        with patch("backend.overlay.webbrowser.open") as wb_open:
            self.assertTrue(api.open_url("https://bazaar-builds.net/test/"))
            wb_open.assert_called_once_with("https://bazaar-builds.net/test/", new=2)
            wb_open.reset_mock()
            self.assertFalse(api.open_url("javascript:alert(1)"))
            self.assertFalse(api.open_url("file:///C:/Windows/win.ini"))
            wb_open.assert_not_called()

    def test_26_snapshot_merger_resets_stale_state_on_hero_switch_and_new_run(self) -> None:
        it0, it1 = self.sample_items[0], self.sample_items[1]
        sk1 = self.sample_skill
        merger = SnapshotMerger()
        merger.merge_snapshot(
            {
                "id": 1100,
                "hook_source": "dynamic-data(fast-gamesim)",
                "run": {"day": 5, "hour": 3, "victories": 2, "defeats": 1},
                "state": {"state": "Choice", "selection_set": ["itm_old_off"]},
                "player": {"hero": "Karnok", "Gold": 42, "Level": 5, "Health": 950, "HealthMax": 950},
                "player_board": [{"instance_id": "itm_old_b", "template_id": it0.id, "socket": 0}],
                "player_stash": [{"instance_id": "itm_old_s", "template_id": it1.id, "socket": 0}],
                "player_skills": [{"instance_id": "skl_old", "template_id": sk1.id, "type": "Skill"}],
                "offered": [{"instance_id": "itm_old_off", "template_id": it1.id, "type": "Item"}],
                "opponent_board": [],
            }
        )
        # Switch to Pygmalien on Day 1 with empty board/stash/skills
        new_run = merger.merge_snapshot(
            {
                "id": 1101,
                "hook_source": "dynamic-data(fast-gamesim)",
                "run": {"day": 1, "hour": 0, "victories": 0, "defeats": 0},
                "state": {"state": "Choice"},
                "player": {"hero": "Pygmalien", "Gold": 8, "Level": 1},
                "player_board": [],
                "player_stash": [],
                "player_skills": [],
                "offered": [],
                "opponent_board": [],
            }
        )
        self.assertEqual(new_run["player"]["hero"], "Pygmalien")
        self.assertEqual(new_run["player"]["Gold"], 8)
        self.assertNotIn("Health", new_run["player"])
        self.assertEqual(new_run["player_board"], [])
        self.assertEqual(new_run["player_stash"], [])
        self.assertEqual(new_run["player_skills"], [])
        self.assertEqual(new_run["offered"], [])

        # Also Day 1 -> Day 1 hero switch resets stale cards
        merger2 = SnapshotMerger()
        merger2.merge_snapshot(
            {
                "id": 1110,
                "hook_source": "dynamic-data(fast-gamesim)",
                "run": {"day": 1, "hour": 1},
                "state": {"state": "Choice"},
                "player": {"hero": "Karnok", "Gold": 10},
                "player_board": [{"instance_id": "itm_k1", "template_id": it0.id, "socket": 0}],
                "player_stash": [],
                "player_skills": [{"instance_id": "skl_k1", "template_id": sk1.id, "type": "Skill"}],
                "offered": [],
                "opponent_board": [],
            }
        )
        switched_d1 = merger2.merge_snapshot(
            {
                "id": 1111,
                "hook_source": "dynamic-data(fast-gamesim)",
                "run": {"day": 1, "hour": 0},
                "state": {"state": "Choice"},
                "player": {"hero": "Pygmalien", "Gold": 6},
                "player_board": [],
                "player_stash": [],
                "player_skills": [],
                "offered": [],
                "opponent_board": [],
            }
        )
        self.assertEqual(switched_d1["player"]["hero"], "Pygmalien")
        self.assertEqual(switched_d1["player_board"], [])
        self.assertEqual(switched_d1["player_skills"], [])

        # live_player_inventory carrying hero="Vanessa" clears previous hero's skills & offered
        merger2.merge_snapshot(
            {
                "id": 1112,
                "hook_source": "dynamic-data(fast-gamesim)",
                "run": {"day": 1, "hour": 1},
                "state": {"state": "Choice"},
                "player": {"hero": "Pygmalien"},
                "player_board": [],
                "player_stash": [],
                "player_skills": [{"instance_id": "skl_pyg", "template_id": sk1.id, "type": "Skill"}],
                "offered": [{"instance_id": "itm_pyg_off", "template_id": it0.id, "type": "Item"}],
                "opponent_board": [],
            }
        )
        inv_upd = merger2.handle_live_player_inventory(
            {
                "hero": "Vanessa",
                "player_board": [],
                "player_stash": [],
                "player_skills": [],
                "unlocked_slots": 4,
            }
        )
        self.assertIsNotNone(inv_upd)
        self.assertEqual(inv_upd["player"]["hero"], "Vanessa")
        self.assertEqual(inv_upd["player_skills"], [])
        self.assertEqual(inv_upd["offered"], [])

    def test_27_run_state_detects_hero_switch_and_ignores_midrun_log_hero(self) -> None:
        it0 = self.sample_items[0]
        sk1 = self.sample_skill
        state = RunState(self.gamedata)
        state.apply_mono_snapshot(
            {
                "id": 1200,
                "run": {"day": 1, "hour": 1},
                "state": {"state": "Choice"},
                "player": {"hero": "Karnok"},
                "player_board": [{"instance_id": "itm_k1", "template_id": it0.id, "socket": 3}],
                "player_stash": [],
                "player_skills": [{"instance_id": "skl_k1", "template_id": sk1.id, "type": "Skill"}],
                "offered": [],
            }
        )
        self.assertEqual(state.hero, "Karnok")
        self.assertEqual(len(state.board), 1)
        self.assertEqual(len(state.skills), 1)

        # Mid-run log line Changing EHero while Mono is active must not overwrite the live hero
        state.process_line("[22:30:00.000] [RunConfigurationCache] RunConfigurationCache: Changing EHero to Pygmalien")
        self.assertEqual(state.hero, "Karnok")

        # When Mono actually switches to Pygmalien on Day 1, state resets and logs Pygmalien
        state.apply_mono_snapshot(
            {
                "id": 1201,
                "run": {"day": 1, "hour": 0},
                "state": {"state": "Choice"},
                "player": {"hero": "Pygmalien"},
                "player_board": [],
                "player_stash": [],
                "player_skills": [],
                "offered": [],
                "_live_inventory_authoritative": True,
            }
        )
        self.assertEqual(state.hero, "Pygmalien")
        self.assertEqual(state.board, [])
        self.assertEqual(state.skills, [])
        self.assertIn("Pygmalien", state.recent_events[0])

    def test_28_capture_mono_agent_reads_live_hero_and_resets_attrs_on_hero_switch(self) -> None:
        js_path = Path(__file__).resolve().parent.parent / "backend" / "capture_mono_agent.js"
        js_src = js_path.read_text(encoding="utf-8")
        self.assertIn("_lastSeenHero", js_src)
        self.assertIn("'<Hero>k__BackingField'", js_src)
        self.assertIn("_lastGoodAttrs = null", js_src)

    def test_29_mono_manager_and_worker_combat_sim_pipeline(self) -> None:
        import asyncio
        from backend.mono_manager import MonoCaptureManager

        merger = SnapshotMerger()
        payload = {
            "message_id": "cbt_1",
            "frames": 120,
            "duration_s": 6.0,
            "winner": "Player",
            "card_stats": {"itm_1": {"DamageDone": 240, "UseCount": 3}},
            "timeline": [{"t": 0.0, "p_hp": 400, "o_hp": 300}],
        }
        accepted = merger.accept_combat_sim(payload)
        self.assertIsNotNone(accepted)
        self.assertEqual(accepted["message_id"], "cbt_1")
        # Duplicate message_id is ignored
        self.assertIsNone(merger.accept_combat_sim(payload))
        # Empty combat payloads are ignored
        self.assertIsNone(merger.accept_combat_sim({"message_id": "empty"}))

        loop = asyncio.new_event_loop()
        received: list[dict[str, Any]] = []

        async def on_snap(_s: dict[str, Any]) -> None:
            return None

        async def on_status() -> None:
            return None

        async def on_combat(d: dict[str, Any]) -> None:
            received.append(d)

        try:
            async def run_in_loop() -> None:
                mgr = MonoCaptureManager(
                    loop=asyncio.get_running_loop(),
                    on_snapshot=on_snap,
                    on_status_change=on_status,
                    on_combat_sim=on_combat,
                )
                r = mgr.handle_ndjson_line('{"kind":"combat_sim","data":{"message_id":"cbt_2","frames":90}}')
                self.assertEqual(r, "combat_sim")
                self.assertEqual(mgr.state, "hooks_active")
                await asyncio.sleep(0)

            loop.run_until_complete(run_in_loop())
            self.assertEqual(len(received), 1)
            self.assertEqual(received[0]["message_id"], "cbt_2")
        finally:
            loop.close()

    def test_30_run_state_apply_combat_sim_aggregates_fight_and_match_stats(self) -> None:
        it0, it1, it2 = self.sample_items[0], self.sample_items[1], self.sample_items[2]
        sk1 = self.sample_skill
        enc = next(iter(self.gamedata.encounters_by_id.values()))
        # HOME-250: dit test de aggregatie zonder de uitslag-maskering.
        state = RunState(self.gamedata, hide_combat_result=False)
        state.hero = "Pygmalien"
        state.apply_mono_snapshot(
            {
                "id": 1300,
                "run": {"day": 2, "hour": 2},
                "state": {"state": "Combat"},
                "player": {"hero": "Pygmalien"},
                "player_board": [{"instance_id": "itm_p1", "template_id": it0.id, "socket": 3}],
                "player_stash": [],
                "player_skills": [{"instance_id": "skl_p1", "template_id": sk1.id, "type": "Skill"}],
                "offered": [],
            }
        )

        added1 = state.apply_combat_sim(
            {
                "message_id": "fight_1",
                "day": 2,
                "hour": 2,
                "combat_type": "PVE",
                "encounter_id": enc.id,
                "winner": "Player",
                "loser": "Opponent",
                "frames": 200,
                "duration_s": 10.0,
                "player_hero": "Pygmalien",
                "player_health_max": 500,
                "opponent_health_max": 350,
                "player_totals": {
                    "damage": 300,
                    "burn": 80,
                    "poison": 20,
                    "sandstorm": 0,
                    "heal": 60,
                    "regen": 10,
                    "shield": 120,
                    "joy": 0,
                    "shield_absorbed": 40,
                    "crits": 2,
                },
                "opponent_totals": {
                    "damage": 180,
                    "burn": 10,
                    "poison": 0,
                    "sandstorm": 0,
                    "heal": 20,
                    "regen": 0,
                    "shield": 30,
                    "joy": 0,
                    "shield_absorbed": 50,
                    "crits": 0,
                },
                "card_stats": {
                    "itm_p1": {"DamageDone": 300, "BurnAdded": 80, "UseCount": 4, "HastedCardsCount": 2},
                    "skl_p1": {"ShieldAdded": 120, "HealAdded": 60, "RegenAdded": 10, "UseCount": 2},
                    "itm_o1": {"DamageDone": 180, "BurnAdded": 10, "UseCount": 3},
                },
                "player_cards": [{"instance_id": "itm_p1", "template_id": it0.id, "type": "Item"}],
                "opponent_cards": [{"instance_id": "itm_o1", "template_id": it2.id, "type": "Item"}],
                "timeline": [
                    {"t": 0.0, "p_hp": 500, "p_sh": 0, "o_hp": 350, "o_sh": 0},
                    {"t": 10.0, "p_hp": 360, "p_sh": 40, "o_hp": 0, "o_sh": 0},
                ],
            }
        )
        self.assertTrue(added1)
        # Duplicate message_id ignored
        self.assertFalse(state.apply_combat_sim({"message_id": "fight_1", "frames": 200}))

        # Fight 2: PvP loss
        added2 = state.apply_combat_sim(
            {
                "message_id": "fight_2",
                "day": 2,
                "hour": 5,
                "combat_type": "PVP",
                "opponent_hero": "Vanessa",
                "winner": "Opponent",
                "loser": "Player",
                "frames": 100,
                "duration_s": 5.0,
                "sandstorm_s": 4.0,
                "player_totals": {"damage": 200, "burn": 0, "poison": 0, "sandstorm": 50, "heal": 0, "regen": 0, "shield": 40, "joy": 0, "shield_absorbed": 20, "crits": 1},
                "opponent_totals": {"damage": 550, "burn": 0, "poison": 0, "sandstorm": 50, "heal": 0, "regen": 0, "shield": 100, "joy": 0, "shield_absorbed": 30, "crits": 3},
                "card_stats": {
                    "itm_p1": {"DamageDone": 200, "UseCount": 2},
                    "itm_o2": {"DamageDone": 550, "ShieldAdded": 100, "UseCount": 5},
                },
                "opponent_cards": [{"instance_id": "itm_o2", "template_id": it1.id, "type": "Item"}],
                "timeline": [{"t": 0.0, "p_hp": 500, "o_hp": 600}, {"t": 5.0, "p_hp": 0, "o_hp": 400}],
            }
        )
        self.assertTrue(added2)

        summary = state.combat_summary()
        self.assertEqual(summary["latest"]["id"], "fight_2")
        self.assertEqual(summary["latest"]["opponent_name"], "PvP · Vanessa")
        self.assertEqual(summary["history"][0]["opponent_name"], enc.title)
        self.assertEqual(summary["history"][0]["player_cards"][0]["title"], it0.title)
        self.assertEqual(summary["history"][0]["opponent_cards"][0]["title"], it2.title)

        ms = summary["match_stats"]
        self.assertEqual(ms["fights"], 2)
        self.assertEqual(ms["wins"], 1)
        self.assertEqual(ms["losses"], 1)
        self.assertEqual(ms["pve_wins"], 1)
        self.assertEqual(ms["pvp_losses"], 1)
        self.assertEqual(ms["win_rate_pct"], 50.0)
        self.assertEqual(ms["total_damage"], 650)
        self.assertEqual(ms["burn"], 80)
        self.assertEqual(ms["total_heal"], 70)
        self.assertEqual(ms["shield"], 160)
        self.assertEqual(ms["crits"], 3)
        self.assertEqual(ms["top_cards"][0]["title"], it0.title)
        self.assertEqual(ms["top_cards"][0]["fights"], 2)

        state.reset_run()
        self.assertEqual(state.combat_summary()["history"], [])
        self.assertIsNone(state.combat_summary()["latest"])

    def test_31_fastapi_combat_log_endpoint_and_payload(self) -> None:
        from backend.main import app

        with patch.dict(os.environ, {"BAZAAR_NO_MONO": "1"}), patch("backend.main.save_settings"):
            with TestClient(app) as client:
                r_state = client.get("/api/state")
                self.assertEqual(r_state.status_code, 200)
                self.assertIn("combat", r_state.json())

                r_log = client.get("/api/combat-log")
                self.assertEqual(r_log.status_code, 200)
                body = r_log.json()
                self.assertIn("latest", body)
                self.assertIn("history", body)
                self.assertIn("match_stats", body)

    def test_mono_stop_phases_logged_and_timeout_diagnosis(self) -> None:
        async def _noop(*_args):
            return None

        manager = MonoCaptureManager(loop=None, on_snapshot=_noop, on_status_change=_noop)
        self.assertIn("mogelijk nog geïnjecteerd", manager._stop_timeout_diagnosis())

        out = io.StringIO()
        clock = StopClock()
        with contextlib.redirect_stdout(out):
            for name in ("stop_requested", "unload_start", "unload_end", "detach_start"):
                clock.phase(name)
        with self.assertLogs("backend.mono_manager", level="INFO") as logs:
            for line in out.getvalue().splitlines():
                self.assertEqual(manager.handle_ndjson_line(line), "stop_phase")
        self.assertEqual(len(logs.output), 4)
        self.assertIn("mogelijk nog geïnjecteerd", manager._stop_timeout_diagnosis())
        self.assertIn("detach_start", manager._stop_timeout_diagnosis())

        manager.handle_ndjson_line('{"kind":"stop_phase","phase":"detach_end","t_ms":12}')
        self.assertIn("agent al ontladen", manager._stop_timeout_diagnosis())

    def test_32_capture_mono_agent_supports_combat_sim_extraction(self) -> None:
        js_path = Path(__file__).resolve().parent.parent / "backend" / "capture_mono_agent.js"
        js_src = js_path.read_text(encoding="utf-8")
        self.assertIn("E_CARD_STATS", js_src)
        self.assertIn("E_DAMAGE_TYPE", js_src)
        self.assertIn("readCombatSimPayload", js_src)
        self.assertIn("readManagedObjectListUnbounded", js_src)
        self.assertIn("type:'combat_sim'", js_src)

    def test_33_parse_upgrade_spec_and_recommend_upgrades(self) -> None:
        from backend.log_watcher import OwnedItem
        from backend.optimizer import parse_upgrade_spec, recommend_upgrades

        s_b1 = parse_upgrade_spec("B1&B2", "Upgrade a Bronze-tier item")
        self.assertIsNotNone(s_b1)
        self.assertEqual(s_b1["allowed_tiers"], ["Bronze"])
        self.assertFalse(s_b1["is_leftmost"])

        s_ster = parse_upgrade_spec("Sterling", "Upgrade a Silver or lower tier item")
        self.assertEqual(s_ster["allowed_tiers"], ["Bronze", "Silver"])

        s_left_w = parse_upgrade_spec("Enhance", "Upgrade your leftmost Weapon")
        self.assertTrue(s_left_w["is_leftmost"])
        self.assertEqual(s_left_w["required_tags"], ["Weapon"])

        s_hero = parse_upgrade_spec("Partner Portal", "Upgrade an item from Vanessa")
        self.assertEqual(s_hero["required_hero"], "Vanessa")

        self.assertIsNone(parse_upgrade_spec("Grandmaster", "Sells Skill upgrades"))
        self.assertIsNone(parse_upgrade_spec("No Upgrades Available", "Gain 1 XP"))
        self.assertIsNone(parse_upgrade_spec("Upgrade All Bronze", "Upgrade all your Bronze-tier items"))

        # Recommend upgrades on Bronze Cutlass (Weapon), Bronze Lighter (Burn), and Gold Regal Blade
        cutlass = self.gamedata.get_item_by_title("Cutlass")
        lighter = self.gamedata.get_item_by_title("Lighter")
        regal = self.gamedata.get_item_by_title("Regal Blade")
        self.assertIsNotNone(cutlass)
        self.assertIsNotNone(lighter)
        self.assertIsNotNone(regal)
        owned = [
            OwnedItem("itm_c", cutlass.id, cutlass.title, size=cutlass.size, slots=cutlass.slots, tier="Bronze", socket=4, section="Player"),
            OwnedItem("itm_l", lighter.id, lighter.title, size=lighter.size, slots=lighter.slots, tier="Bronze", socket=0, section="Storage"),
            OwnedItem("itm_r", regal.id, regal.title, size=regal.size, slots=regal.slots, tier="Gold", socket=2, section="Player"),
        ]
        # B1&B2 only returns Bronze items, ranking board Weapon ahead of stash item
        recs = recommend_upgrades("Vanessa", owned, [], self.gamedata, spec=s_b1)
        self.assertEqual([r["title"] for r in recs], [cutlass.title, lighter.title])
        self.assertEqual(recs[0]["current_tier"], "Bronze")
        self.assertEqual(recs[0]["next_tier"], "Silver")
        self.assertIn(recs[0]["verdict"], ("Beste upgrade", "Sterke upgrade"))
        self.assertTrue(any("Damage" in d for d in recs[0]["stat_changes"]))

        # With a matching meta build, Cutlass ranks even higher ("Beste upgrade")
        recs_meta = recommend_upgrades(
            "Vanessa",
            owned,
            [{"hero": "Vanessa", "title": "One Weapon", "archetype": "Weapons", "item_ids": [cutlass.id]}],
            self.gamedata,
            spec=s_b1,
        )
        self.assertEqual(recs_meta[0]["verdict"], "Beste upgrade")

        # Leftmost Weapon filter: Cutlass is at socket 4 while Regal Blade (not leftmost? wait Gold Regal is at 2 but check Cutlass vs Regal)
        recs_w = recommend_upgrades("Vanessa", owned, [], self.gamedata, spec=s_left_w)
        self.assertEqual({r["title"] for r in recs_w}, {cutlass.title, regal.title})
        # Cutlass is at socket 4 > Regal at socket 2 -> Cutlass has move_leftmost_hint=True
        cut_entry = next(r for r in recs_w if r["title"] == cutlass.title)
        reg_entry = next(r for r in recs_w if r["title"] == regal.title)
        self.assertTrue(cut_entry["move_leftmost_hint"])
        self.assertFalse(reg_entry["move_leftmost_hint"])

    def test_34_upgrade_advice_on_pedestal_and_encounter_offer(self) -> None:
        from backend.optimizer import build_upgrade_advice, recommend_encounters

        b1_enc = next(
            e for e in self.gamedata.encounters_by_id.values()
            if e.title == "B1&B2"
        )
        lighter = self.gamedata.get_item_by_title("Lighter")
        self.assertIsNotNone(lighter)
        state = RunState(self.gamedata)
        state.hero = "Vanessa"
        state.apply_mono_snapshot(
            {
                "id": 1400,
                "run": {"day": 3, "hour": 1},
                "state": {"state": "Choice"},
                "player": {"hero": "Vanessa"},
                "player_board": [{"instance_id": "itm_l1", "template_id": lighter.id, "tier": "Bronze", "socket": 3}],
                "player_stash": [],
                "player_skills": [],
                "offered": [{"instance_id": "ped_b1", "template_id": b1_enc.id, "type": "PedestalEncounter"}],
            }
        )
        owned = state.all_owned_items()
        enc_recs = recommend_encounters("Vanessa", owned, state.offered_encounters, [], self.gamedata, day=3)
        self.assertEqual(len(enc_recs), 1)
        self.assertIsNotNone(enc_recs[0]["best_upgrade"])
        self.assertEqual(enc_recs[0]["best_upgrade"]["title"], lighter.title)

        adv_offer = build_upgrade_advice(
            "Vanessa", owned, [], self.gamedata, phase=state.phase, encounter_recommendations=enc_recs
        )
        self.assertTrue(adv_offer["active"])
        self.assertEqual(adv_offer["trigger_source"], "offer")
        self.assertEqual(adv_offer["recommendations"][0]["title"], lighter.title)

        # Now test active PedestalState (entered B1&B2)
        adv_ped = build_upgrade_advice(
            "Vanessa",
            owned,
            [],
            self.gamedata,
            phase="PedestalState",
            current_encounter={"id": b1_enc.id, "title": b1_enc.title, "description": b1_enc.description, "type": b1_enc.card_type},
        )
        self.assertTrue(adv_ped["active"])
        self.assertEqual(adv_ped["trigger_source"], "pedestal")
        self.assertEqual(adv_ped["recommendations"][0]["next_tier"], "Silver")

    def test_35_opponent_combat_cards_resolved_from_spawn_cache_and_late_context(self) -> None:
        it0 = self.sample_items[0]
        sk1 = self.sample_skill

        # 1) Spawned events during Combat populate cache without leaking into offered
        merger = SnapshotMerger()
        snap = merger.merge_snapshot(
            {
                "id": 1500,
                "hook_source": "dynamic-data(fast-gamesim)",
                "run": {"day": 4, "hour": 2},
                "state": {"state": "Combat"},
                "player": {"hero": "Karnok"},
                "card_template_events": [
                    {
                        "event_type": "card_spawned",
                        "instance_id": "0bb_0U1",
                        "template_id": it0.id,
                        "card_type": "Item",
                        "owner": "Opponent",
                    },
                    {
                        "event_type": "card_spawned",
                        "instance_id": "eD2FisY",
                        "template_id": sk1.id,
                        "card_type": "Skill",
                        "owner": "Opponent",
                    },
                ],
                "offered": [],
                "player_board": [],
                "player_stash": [],
                "player_skills": [],
                "opponent_board": [],
            }
        )
        self.assertEqual(snap["offered"], [])

        enriched = merger.accept_combat_sim(
            {
                "message_id": "cbt_opp_1",
                "frames": 100,
                "duration_s": 5.0,
                "winner": "Player",
                "card_stats": {
                    "0bb_0U1": {"DamageDone": 120, "UseCount": 3},
                    "eD2FisY": {"BurnAdded": 15, "UseCount": 1},
                },
                "opponent_cards": [],
                "player_cards": [],
            }
        )
        self.assertIsNotNone(enriched)
        opp_by_id = {c["instance_id"]: c for c in enriched["opponent_cards"]}
        self.assertEqual(opp_by_id["0bb_0U1"]["template_id"], it0.id)
        self.assertEqual(opp_by_id["eD2FisY"]["template_id"], sk1.id)
        self.assertEqual(opp_by_id["eD2FisY"]["type"], "Skill")

        # 2) RunState resolves them or backfills them via _context_update
        state = RunState(self.gamedata)
        state.apply_combat_sim(
            {
                "message_id": "cbt_late_1",
                "day": 4,
                "combat_type": "PVE",
                "winner": "Player",
                "frames": 100,
                "card_stats": {
                    "0bb_0U1": {"DamageDone": 120, "UseCount": 3},
                    "eD2FisY": {"BurnAdded": 15, "UseCount": 1},
                },
                "opponent_cards": [],
                "player_cards": [],
            }
        )
        opp_before = {c["instance_id"]: c for c in state.combat_history[-1]["opponent_cards"]}
        self.assertEqual(opp_before["eD2FisY"]["title"], "eD2FisY")

        updated = state.apply_combat_sim(
            {
                "_context_update": True,
                "message_id": "cbt_late_1",
                "opponent_hero": "Vanessa",
                "opponent_cards": [
                    {"instance_id": "0bb_0U1", "template_id": it0.id, "type": "Item"},
                    {"instance_id": "eD2FisY", "template_id": sk1.id, "type": "Skill"},
                ],
                "player_cards": [],
            }
        )
        self.assertTrue(updated)
        opp_after = {c["instance_id"]: c for c in state.combat_history[-1]["opponent_cards"]}
        self.assertEqual(opp_after["0bb_0U1"]["title"], it0.title)
        self.assertEqual(opp_after["eD2FisY"]["title"], sk1.title)
        self.assertEqual(opp_after["eD2FisY"]["card_type"], "Skill")

        js_src = (Path(__file__).resolve().parent.parent / "backend" / "capture_mono_agent.js").read_text(encoding="utf-8")
        self.assertIn("Combat:true,PVPCombat:true", js_src)
        self.assertIn("combat_context_update", js_src)

    def test_36_combat_sim_is_cached_and_deferred_off_game_thread(self) -> None:
        js_src = (Path(__file__).resolve().parent.parent / "backend" / "capture_mono_agent.js").read_text(encoding="utf-8")
        self.assertIn("_combatDictLayoutCache", js_src)
        self.assertIn("_combatListLayoutCache", js_src)
        self.assertIn("_getCombatDictLayout", js_src)
        self.assertIn("_fastReadCombatObjectList", js_src)
        self.assertIn("combat-sim-deferred", js_src)
        # HandleMessage context update must be scheduled asynchronously so it doesn't stall the Unity thread
        handle_idx = js_src.index("method&&method.name==='HandleMessage'")
        ctx_idx = js_src.index("type:'combat_context_update'", handle_idx)
        between = js_src[handle_idx:ctx_idx]
        self.assertIn("setTimeout(function()", between)

    def test_36b_deferred_template_events_match_inline_result(self) -> None:
        # HOME-188: GameSim-events komen altijd uitgesteld binnen; het resultaat moet gelijk blijven
        from backend.mono_capture_worker import SnapshotMerger

        def snap() -> dict:
            return {
                "id": 1,
                "hook_source": "arg1:NetMessageGameSim -> dynamic-data(fast-gamesim)",
                "run": {"day": 2},
                "state": {"state": "Choice", "selection_set": ["itm_new"]},
                "player": {"hero": "Dooley"},
                "offered": [],
                "player_board": [],
                "player_stash": [],
                "player_skills": [],
                "opponent_board": [],
            }

        tid = "11111111-2222-3333-4444-555555555555"
        sid = "66666666-7777-8888-9999-aaaaaaaaaaaa"
        events = [
            {"event_type": "card_dealt", "instance_id": "itm_new", "template_id": tid, "card_type": "Item"},
            {"event_type": "skill_equipped", "instance_id": "skl_new", "template_id": sid, "owner": "Player"},
        ]
        inline = SnapshotMerger().merge_snapshot({**snap(), "card_template_events": events})

        merger = SnapshotMerger()
        merger.merge_snapshot(snap())
        deferred = merger.handle_deferred_template_events({"snapshot_id": 1, "card_template_events": events})

        for key in ("offered", "player_skills", "player_board", "player_stash"):
            self.assertEqual(deferred[key], inline[key], key)
        self.assertEqual([c["instance_id"] for c in deferred["offered"]], ["itm_new"])

    def test_37_web_combat_log_has_hover_preview_popover(self) -> None:
        root = Path(__file__).resolve().parent.parent / "static"
        html_src = (root / "index.html").read_text(encoding="utf-8")
        css_src = (root / "styles.css").read_text(encoding="utf-8")
        js_src = (root / "app.js").read_text(encoding="utf-8")

        self.assertIn('id="combat-card-preview"', html_src)
        self.assertIn('popover="hint"', html_src)
        self.assertRegex(html_src, r"styles\.css\?v=\d+")
        self.assertIn("app.js?v=", html_src)

        self.assertIn(".has-card-preview", css_src)
        self.assertIn(".combat-card-preview", css_src)
        self.assertIn("@starting-style", css_src)
        self.assertIn("transition-behavior: allow-discrete", css_src)

        self.assertIn("has-card-preview", js_src)
        self.assertIn("data-preview-img", js_src)
        self.assertIn("showCombatPreview", js_src)
        self.assertIn("combat-card-preview", js_src)

    def test_38_overlay_battle_tab_icon_tabs_and_collapsed_transparency(self) -> None:
        from unittest.mock import patch
        from backend import overlay as ov_mod

        class _DummyWin:
            def __init__(self) -> None:
                self.uid = "dummy"
                self.resizes: list[tuple[int, int]] = []

            def resize(self, w: int, h: int) -> None:
                self.resizes.append((w, h))

        api = ov_mod.OverlayApi(
            "127.0.0.1",
            8765,
            {"x": 24, "y": 24, "width": 410, "height": 740},
            False,
        )
        # Keep public API clean of non-callable attrs (test_05 invariant)
        public_non_callable = [
            name for name in dir(api) if not name.startswith("_") and not callable(getattr(api, name))
        ]
        self.assertEqual(public_non_callable, [])

        win = _DummyWin()
        api._window = win
        op_calls: list[float] = []
        with patch.object(ov_mod, "_set_window_opacity", side_effect=lambda _w, o: op_calls.append(o) or True):
            st_col = api.set_collapsed(True, 740, 58)
            self.assertTrue(st_col["collapsed"])
            self.assertEqual(st_col["height"], 58)
            self.assertEqual(win.resizes[-1], (410, 58))
            self.assertAlmostEqual(op_calls[-1], ov_mod.COLLAPSED_OPACITY)

            # Clamps excessively small/large collapsed heights
            self.assertTrue(api.sync_collapsed_height(12))
            self.assertEqual(win.resizes[-1], (410, ov_mod.MIN_HEIGHT))
            self.assertTrue(api.sync_collapsed_height(999))
            self.assertEqual(win.resizes[-1], (410, ov_mod.MAX_COLLAPSED_HEIGHT))

            self.assertTrue(api.set_opacity(0.94))
            self.assertAlmostEqual(op_calls[-1], 0.94)

            st_exp = api.set_collapsed(False)
            self.assertFalse(st_exp["collapsed"])
            self.assertEqual(win.resizes[-1], (410, 740))
            self.assertAlmostEqual(op_calls[-1], ov_mod.EXPANDED_OPACITY)

        root = Path(__file__).resolve().parent.parent / "static"
        html_src = (root / "overlay.html").read_text(encoding="utf-8")
        css_src = (root / "overlay.css").read_text(encoding="utf-8")
        js_src = (root / "overlay.js").read_text(encoding="utf-8")

        self.assertIn('data-tab="battle"', html_src)
        self.assertIn('id="pane-battle"', html_src)
        self.assertIn('role="tablist"', html_src)
        self.assertIn('focusgroup="tablist nomemory"', html_src)

        self.assertIn("grid-template-columns: repeat(5, 1fr)", css_src)
        self.assertIn("html.is-collapsed", css_src)

        self.assertIn("function renderBattle(", js_src)
        self.assertIn("measureCollapsedHeight", js_src)
        self.assertIn("sync_collapsed_height", js_src)
        self.assertIn("set_opacity", js_src)

    def test_39_combat_hardening_caches_and_render_memoization(self) -> None:
        from unittest.mock import MagicMock
        from backend import ocr_scanner

        root_dir = Path(__file__).resolve().parent.parent
        agent_js = (root_dir / "backend" / "capture_mono_agent.js").read_text(encoding="utf-8")
        self.assertIn("_ARG_CLASS_CACHE_MAX", agent_js)
        self.assertIn("_combatReadInFlight", agent_js)
        self.assertIn("_combatContextTimer", agent_js)
        self.assertIn("consecutiveInvalidFrames", agent_js)

        extract_start = agent_js.index("function extractObjectPtrsFromCollection")
        extract_end = agent_js.index("function readDynamicMaybeNullableI32Field", extract_start)
        self.assertNotIn("skillsPtr", agent_js[extract_start:extract_end])

        # RunState.combat_summary versioning & caching
        state = RunState(self.gamedata)
        s0 = state.combat_summary()
        self.assertEqual(s0["version"], 0)
        self.assertIs(state.combat_summary(), s0)

        it0 = self.sample_items[0]
        state.apply_combat_sim(
            {
                "message_id": "cbt_cache_1",
                "day": 2,
                "combat_type": "PVE",
                "winner": "Player",
                "frames": 60,
                "card_stats": {"itm_x": {"DamageDone": 50, "UseCount": 2}},
                "opponent_cards": [{"instance_id": "itm_x", "template_id": it0.id, "type": "Item"}],
                "player_cards": [],
            }
        )
        s1 = state.combat_summary()
        self.assertEqual(s1["version"], 1)
        self.assertIsNot(s1, s0)
        self.assertIs(state.combat_summary(), s1)

        state.apply_combat_sim(
            {
                "_context_update": True,
                "message_id": "cbt_cache_1",
                "opponent_hero": "Vanessa",
                "opponent_cards": [],
                "player_cards": [],
            }
        )
        s2 = state.combat_summary()
        self.assertEqual(s2["version"], 2)

        state.reset_run(source="mono")
        s3 = state.combat_summary()
        self.assertEqual(s3["version"], 3)
        self.assertEqual(s3["history"], [])

        # list_monitors TTL cache
        fake_sct = MagicMock()
        fake_sct.monitors = [
            {"left": 0, "top": 0, "width": 1920, "height": 1080},
            {"left": 0, "top": 0, "width": 1920, "height": 1080, "is_primary": True},
        ]
        fake_cm = MagicMock()
        fake_cm.__enter__.return_value = fake_sct
        fake_cm.__exit__.return_value = False

        with patch.object(ocr_scanner, "_monitors_cache", []), patch.object(
            ocr_scanner, "_monitors_cache_ts", 0.0
        ), patch("backend.ocr_scanner.mss.MSS", return_value=fake_cm) as mss_mock:
            m1 = ocr_scanner.list_monitors()
            m2 = ocr_scanner.list_monitors()
            self.assertEqual(len(m1), 1)
            self.assertEqual(m1, m2)
            self.assertEqual(mss_mock.call_count, 1)

            m3 = ocr_scanner.list_monitors(force_refresh=True)
            self.assertEqual(m3, m1)
            self.assertEqual(mss_mock.call_count, 2)

        overlay_js = (root_dir / "static" / "overlay.js").read_text(encoding="utf-8")
        app_js = (root_dir / "static" / "app.js").read_text(encoding="utf-8")
        self.assertIn("lastBattleRenderKey", overlay_js)
        self.assertIn("lastStatsRenderKey", overlay_js)
        self.assertIn("lastCombatLogRenderKey", app_js)

    def test_41_i18n_language_endpoint_persistence_and_frontend_foundation(self) -> None:
        import json
        import tempfile
        import backend.config as config_mod
        from backend.i18n import EN, NL, t
        from backend.main import app

        # Backend i18n helper: NL/EN, interpolation, fallback
        self.assertIn("language.nl", NL)
        self.assertIn("language.en", EN)
        self.assertEqual(t("status.ready", "nl"), "Klaar")
        self.assertEqual(t("status.ready", "en"), "Ready")
        self.assertEqual(t("status.ready", "unknown"), "Klaar")
        self.assertIn("fr", t("error.invalid_language", "en", language="fr"))
        self.assertEqual(t("nonexistent.key", "en"), "nonexistent.key")

        with tempfile.TemporaryDirectory() as td:
            settings_path = Path(td) / "settings.json"
            with patch.dict(os.environ, {"BAZAAR_NO_MONO": "1"}), patch.object(
                config_mod, "SETTINGS_FILE", settings_path
            ):
                # Default language is "nl"
                with TestClient(app) as client:
                    r_state = client.get("/api/state")
                    self.assertEqual(r_state.status_code, 200)
                    payload = r_state.json()
                    self.assertEqual(payload["language"], "nl")
                    self.assertEqual(payload["system"]["language"], "nl")

                    # Invalid language returns 400
                    r_bad = client.post("/api/settings/language", json={"language": "fr"})
                    self.assertEqual(r_bad.status_code, 400)

                    # Switch to English -> persisted & returned in payload
                    r_en = client.post("/api/settings/language", json={"language": "en"})
                    self.assertEqual(r_en.status_code, 200)
                    en_payload = r_en.json()
                    self.assertEqual(en_payload["language"], "en")
                    self.assertEqual(en_payload["system"]["language"], "en")

                    # WebSocket initial payload carries updated language
                    with client.websocket_connect("/ws") as ws:
                        ws_payload = ws.receive_json()
                        self.assertEqual(ws_payload["language"], "en")
                        self.assertEqual(ws_payload["system"]["language"], "en")

                    # Dashboard & overlay load i18n.js and render language switcher
                    r_index = client.get("/")
                    self.assertEqual(r_index.status_code, 200)
                    self.assertIn("/static/i18n.js", r_index.text)
                    self.assertIn('id="lang-switcher"', r_index.text)

                    r_overlay = client.get("/overlay")
                    self.assertEqual(r_overlay.status_code, 200)
                    self.assertIn("/static/i18n.js", r_overlay.text)
                    self.assertIn('id="btn-lang"', r_overlay.text)

                # Persisted on disk in settings.json
                saved = json.loads(settings_path.read_text(encoding="utf-8"))
                self.assertEqual(saved.get("language"), "en")

                # Simulated restart: new TestClient loads persisted "en"
                with TestClient(app) as client2:
                    r_state2 = client2.get("/api/state")
                    self.assertEqual(r_state2.status_code, 200)
                    payload2 = r_state2.json()
                    self.assertEqual(payload2["language"], "en")
                    self.assertEqual(payload2["system"]["language"], "en")

    def test_40b_enchant_pedestal_advice(self) -> None:
        from backend.log_watcher import OwnedItem
        from backend.optimizer import build_upgrade_advice, parse_enchant_spec

        bayou = next(e for e in self.gamedata.encounters_by_id.values() if e.title == "Murkwood Bayou")
        spec = parse_enchant_spec(bayou.title, bayou.description)
        self.assertEqual(spec["enchantment"], "Toxic")
        self.assertIsNone(parse_enchant_spec("Fate's Fortunes", "Transform all your items and Enchant them"))
        # elke enchant-pedestal in de data levert een spec op
        for e in self.gamedata.encounters_by_id.values():
            if e.card_type == "TCardEncounterPedestal" and "enchant" in e.description.lower():
                self.assertIsNotNone(parse_enchant_spec(e.title, e.description), e.title)

        cutlass = self.gamedata.get_item_by_title("Cutlass")
        owned = [OwnedItem("itm_c", cutlass.id, cutlass.title, size=cutlass.size, slots=cutlass.slots, tier="Bronze", socket=0, section="Player")]
        adv = build_upgrade_advice(
            "Vanessa", owned, [], self.gamedata,
            phase="PedestalState",
            current_encounter={"title": bayou.title, "description": bayou.description, "type": bayou.card_type},
        )
        self.assertTrue(adv["active"])
        self.assertEqual(adv["mode"], "enchant")
        self.assertTrue(adv["recommendations"])
        top = adv["recommendations"][0]
        self.assertEqual(top["template_id"], cutlass.id)
        self.assertEqual(top["new_enchantment"], "Toxic")

        artist = next(e for e in self.gamedata.encounters_by_id.values() if e.title == "The Artist")
        self.assertEqual(parse_enchant_spec(artist.title, artist.description)["enchantment"], "")
        adv2 = build_upgrade_advice(
            "Vanessa", owned, [], self.gamedata,
            phase="PedestalState",
            current_encounter={"title": artist.title, "description": artist.description, "type": artist.card_type},
        )
        self.assertEqual(adv2["mode"], "enchant")
        self.assertTrue(adv2["recommendations"])

        from backend.optimizer import recommend_encounters
        recs = recommend_encounters("Vanessa", owned, [{"template_id": bayou.id}], [], self.gamedata, day=3)
        bu = next(r for r in recs if r.get("title") == "Murkwood Bayou")["best_upgrade"]
        self.assertEqual(bu["mode"], "enchant")

    def test_40_mandala_transform_advice(self) -> None:
        from backend.log_watcher import OwnedItem
        from backend.optimizer import (
            build_upgrade_advice,
            parse_transform_spec,
            parse_upgrade_spec,
            recommend_encounters,
            recommend_transforms,
        )

        mandala = next(e for e in self.gamedata.encounters_by_id.values() if e.title == "Mandala")
        # Oorzaak: Mandala-tekst bevat geen "upgrade", dus parse_upgrade_spec herkent hem niet.
        self.assertIsNone(parse_upgrade_spec(mandala.title, mandala.description, mandala.card_type))
        s_event = parse_transform_spec(mandala.title, mandala.description)
        self.assertIsNotNone(s_event)
        self.assertEqual(s_event["mode"], "transform")
        self.assertTrue(s_event["is_leftmost"])
        self.assertEqual(s_event["required_size"], "")

        step_med = next(e for e in self.gamedata.encounters_by_id.values() if e.title == "Transform Medium")
        s_med = parse_transform_spec(step_med.title, step_med.description)
        self.assertEqual(s_med["required_size"], "Medium")
        self.assertIsNone(parse_transform_spec("Fate's Fortunes", "Transform all your items and Enchant them"))
        self.assertIsNone(
            parse_transform_spec("[DEBUG] Transform", "Transform your leftmost socket effect into another socket effect")
        )

        cutlass = self.gamedata.get_item_by_title("Cutlass")
        lighter = self.gamedata.get_item_by_title("Lighter")
        owned = [
            OwnedItem("itm_c", cutlass.id, cutlass.title, size=cutlass.size, slots=cutlass.slots, tier="Bronze", socket=0, section="Player"),
            OwnedItem("itm_l", lighter.id, lighter.title, size=lighter.size, slots=lighter.slots, tier="Bronze", socket=3, section="Player"),
        ]
        builds = [{"hero": "Vanessa", "title": "Blades", "archetype": "Weapons", "item_ids": [cutlass.id]}]
        recs = recommend_transforms("Vanessa", owned, builds, self.gamedata, spec=s_event)
        # Cutlass is een kern-item van de lopende build -> Lighter is het beste transform-doelwit
        self.assertEqual(recs[0]["title"], lighter.title)
        self.assertTrue(recs[0]["move_leftmost_hint"])
        self.assertEqual(recs[0]["next_tier"], recs[0]["current_tier"])
        self.assertEqual(recs[0]["mode"], "transform")
        # Size-filter van de Medium-variant
        self.assertTrue(all(r["size"] == "Medium" for r in recommend_transforms("Vanessa", owned, builds, self.gamedata, spec=s_med)))

        enc_recs = recommend_encounters(
            "Vanessa", owned, [{"template_id": mandala.id}], builds, self.gamedata, day=4
        )
        self.assertEqual(enc_recs[0]["best_upgrade"]["title"], lighter.title)
        self.assertIn("transformeren", enc_recs[0]["reasons"][0])

        adv = build_upgrade_advice(
            "Vanessa",
            owned,
            builds,
            self.gamedata,
            current_encounter={"title": mandala.title, "description": mandala.description, "type": mandala.card_type},
        )
        self.assertTrue(adv["active"])
        self.assertEqual(adv["mode"], "transform")
        self.assertEqual(adv["trigger_source"], "pedestal")
        self.assertEqual(adv["recommendations"][0]["title"], lighter.title)


    def test_42_overlay_request_shutdown_closes_window_first_and_is_idempotent(self) -> None:
        from backend.overlay import OverlayApi

        events: list[str] = []

        class _DummyWin:
            def destroy(self) -> None:
                events.append("destroy")

        api = OverlayApi(
            "127.0.0.1",
            8765,
            {"x": 24, "y": 24, "width": 410, "height": 740},
            False,
            shutdown_fn=lambda: events.append("shutdown"),
        )
        api._window = _DummyWin()

        self.assertTrue(api.request_shutdown())
        self.assertTrue(api.request_shutdown())
        self.assertEqual(events, ["destroy", "shutdown"])

        public_non_callable = [
            name for name in dir(api) if not name.startswith("_") and not callable(getattr(api, name))
        ]
        self.assertEqual(public_non_callable, [])

    def test_43_overlay_battle_end_shield_i18n_and_render(self) -> None:
        root_dir = Path(__file__).resolve().parent.parent
        i18n_js = (root_dir / "static" / "i18n.js").read_text(encoding="utf-8")
        overlay_js = (root_dir / "static" / "overlay.js").read_text(encoding="utf-8")

        self.assertIn('"ov.battle_end_shield": "🛡️ Eind-shield {shield}"', i18n_js)
        self.assertIn('"ov.battle_end_shield": "🛡️ End shield {shield}"', i18n_js)
        self.assertIn('t("ov.battle_end_shield", { shield: fmtNum(lastPt.p_sh ?? 0) })', overlay_js)
        self.assertIn('t("ov.battle_end_shield", { shield: fmtNum(lastPt.o_sh ?? 0) })', overlay_js)

    def test_44_overlay_autosize_height_fits_content_and_is_toggleable(self) -> None:
        from backend import overlay as ov_mod

        class _DummyWin:
            def __init__(self) -> None:
                self.uid = "dummy"
                self.resizes: list[tuple[int, int]] = []

            def resize(self, w: int, h: int) -> None:
                self.resizes.append((w, h))

        api = ov_mod.OverlayApi("127.0.0.1", 8765, {"x": 24, "y": 24, "width": 410, "height": 740}, False)
        self.assertTrue(api.get_window_state()["autosize"])
        self.assertEqual(api.autosize_height(500), 0)  # no window yet
        win = _DummyWin()
        api._window = win

        with patch.object(ov_mod, "_max_height_to_work_area", return_value=900), patch.object(
            ov_mod, "save_settings"
        ) as save_mock, patch.object(ov_mod, "load_settings", return_value={}):
            # Shrinks to content, only height changes
            self.assertEqual(api.autosize_height(480), 480)
            self.assertEqual(win.resizes[-1], (410, 480))
            self.assertEqual(api.get_window_state()["height"], 480)
            # Small differences are ignored (no jitter)
            self.assertEqual(api.autosize_height(483), 0)
            self.assertEqual(len(win.resizes), 1)
            # Never below the expanded minimum, never past the work area
            self.assertEqual(api.autosize_height(100), ov_mod.MIN_EXPANDED_HEIGHT)
            self.assertEqual(api.autosize_height(2400), 900)
            # Off: no resizing, setting persisted
            self.assertFalse(api.set_autosize(False))
            self.assertEqual(save_mock.call_args[0][0]["overlay_autosize"], False)
            self.assertEqual(api.autosize_height(500), 0)
            self.assertTrue(api.set_autosize(True))
            # Collapsed: no autosize
            api._collapsed = True
            self.assertEqual(api.autosize_height(500), 0)

        overlay_js = (Path(__file__).resolve().parent.parent / "static" / "overlay.js").read_text(encoding="utf-8")
        self.assertIn("autosize_height", overlay_js)
        self.assertIn("ResizeObserver", overlay_js)

    def test_45_combat_readers_check_roots_only(self) -> None:
        js_src = (Path(__file__).resolve().parent.parent / "backend" / "capture_mono_agent.js").read_text(encoding="utf-8")

        # HOME-190: the combat parse walks a pinned graph, so no per-element
        # pointer validation (~50 VirtualQuery calls per frame).
        def body(name: str) -> str:
            part = js_src[js_src.index(f"function {name}("):]
            return part[:part.index("\n}\n")]

        for name in ("readCombatEnumIntDict", "readCombatCardStatsDict",
                     "readCombatPlayerAttrUpdates", "_fastReadCombatObjectList"):
            self.assertNotIn("isReadableAddress(eb", body(name))
            self.assertNotIn("isReadableAddress(elemAddr", body(name))
            self.assertEqual(body(name).count("isReadablePointer(") + body(name).count("isReadableAddress("), 1, name)
            self.assertIn("catch (e)", body(name))
        parse = body("readCombatSimPayload")
        self.assertEqual(parse.count("isReadablePointer("), 1)
        self.assertIn("deferPinned([_combatDataPtr]", js_src)

    def test_46_known_bad_pointer_check_is_numeric(self) -> None:
        # HOME-193: no string allocations in the hottest pointer check
        js_src = (Path(__file__).resolve().parent.parent / "backend" / "capture_mono_agent.js").read_text(encoding="utf-8")

        start = js_src.index("function isKnownBadPointer(")
        body = js_src[start:js_src.index("\n}\n", start)]
        self.assertNotIn("toString(", body)
        self.assertIn("isNull()", body)
        self.assertIn("_BAD_POINTER_VALUES", body)
        self.assertIn(".equals(", body)

        sentinels = js_src[js_src.index("_BAD_POINTER_VALUES"):]
        sentinels = sentinels[:sentinels.index("];")]
        self.assertEqual(sentinels.count("ptr("), 5)
        for value in ("0xffffffffffffffff", "0xcccccccccccccccc",
                      "0xcdcdcdcdcdcdcdcd", "0xdddddddddddddddd",
                      "0xfeeefeeefeeefeee"):
            self.assertIn(f"ptr('{value}')", sentinels)


if __name__ == "__main__":
    unittest.main()
