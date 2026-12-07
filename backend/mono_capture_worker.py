"""Standalone Frida/Mono capture worker for The Bazaar.

Runs as a child process of Bazaar Helper, attaches to TheBazaar.exe via Frida,
loads ``capture_mono_agent.js``, merges partial/deferred snapshots off the Frida
message-pump thread, and writes NDJSON frames to stdout:

  {"kind": "status", "state": "...", "detail": "...", "hooked_count": 0}
  {"kind": "snapshot", "data": {...}}
  {"kind": "log", "level": "info|warn|error", "msg": "..."}
  {"kind": "stop_phase", "phase": "stop_requested|...|exit", "t_ms": 0, "ts": 0.0}

Snapshot merging & recovery logic adapted from hearn1/bazaar_coach (MIT).
"""

from __future__ import annotations

import argparse
import csv
import datetime
import hashlib
import io
import json
import queue
import re
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

AGENT_JS_PATH = Path(__file__).resolve().parent / "capture_mono_agent.js"

CARD_LIST_KEYS = (
    "offered",
    "player_board",
    "player_stash",
    "player_skills",
    "opponent_board",
)
PERSISTENT_CARD_KEYS = (
    "player_board",
    "player_stash",
    "player_skills",
    "opponent_board",
)
_NON_CHOICE_STATES = {
    "Combat",
    "PVPCombat",
    "Replay",
    "EndRunDefeat",
    "EndRunVictory",
    "NewRun",
}
_TRANSIENT_STATE_KEYS = (
    "selection_set",
    "current_encounter_id",
    "current_encounter_template_id",
    "reroll_cost",
    "rerolls_remaining",
)

_HOOK_COUNT_RE = re.compile(r"(\d+)\s+capture method")

_stdout_lock = threading.Lock()


def _configure_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
        except Exception:
            pass


def _emit(frame: dict[str, Any]) -> None:
    line = json.dumps(frame, ensure_ascii=False, separators=(",", ":"), default=str)
    with _stdout_lock:
        try:
            sys.stdout.write(line + "\n")
            sys.stdout.flush()
        except Exception:
            pass


def _emit_status(
    state: str,
    detail: str = "",
    hooked_count: int | None = None,
    detail_key: str = "",
    **detail_params: Any,
) -> None:
    """Emit a status frame. ``detail`` is NL fallback text; ``detail_key`` +
    ``detail_params`` laten de backend het detail in de actieve taal tonen."""
    frame: dict[str, Any] = {"kind": "status", "state": state, "detail": detail}
    if detail_key:
        frame["detail_key"] = detail_key
        if detail_params:
            frame["detail_params"] = {k: str(v) for k, v in detail_params.items()}
    if hooked_count is not None:
        frame["hooked_count"] = hooked_count
    _emit(frame)


def _emit_log(level: str, msg: str) -> None:
    _emit({"kind": "log", "level": level, "msg": msg})


class StopClock:
    """Meldt de fases van het stoppen, met de tijd sinds de stopvraag (HOME-192).

    Zo is in backend.log te zien waar de tijd heen gaat, en of de agent al
    ontladen was als de manager het proces toch moet beëindigen.
    """

    def __init__(self) -> None:
        self._t0: float | None = None

    def phase(self, name: str, error: str = "") -> None:
        now = time.monotonic()
        if self._t0 is None:
            self._t0 = now
        frame: dict[str, Any] = {
            "kind": "stop_phase",
            "phase": name,
            "t_ms": round((now - self._t0) * 1000),
            "ts": round(time.time(), 3),
        }
        if error:
            frame["error"] = error
        _emit(frame)


def is_suspicious_template_id(template_id: Any) -> bool:
    if not template_id:
        return False
    tid = str(template_id).lower()
    if tid == "00000000-0000-0000-0000-000000000000":
        return True
    return tid.endswith("-0000-0000-0000-000000000000")


def _infer_synthetic_event_category(gs: dict[str, Any]) -> str | None:
    state_name = (gs.get("state") or {}).get("state")
    if state_name in {
        "Choice",
        "ChoiceState",
        "Loot",
        "LootState",
        "LevelUp",
        "LevelUpState",
        "Pedestal",
        "PedestalState",
        "Encounter",
        "EncounterState",
        "EndRunVictory",
        "EndRunVictoryState",
        "EndRunDefeat",
        "EndRunDefeatState",
    }:
        return "offered"
    return None


def _normalize_timestamp(ts: Any) -> str:
    if isinstance(ts, (int, float)):
        return datetime.datetime.fromtimestamp(
            ts / 1000.0, tz=datetime.timezone.utc
        ).isoformat()
    return str(ts or "")


def _copy_snapshot(snap: dict[str, Any]) -> dict[str, Any]:
    copied = {
        **snap,
        "run": dict(snap.get("run") or {}),
        "state": dict(snap.get("state") or {}),
        "player": dict(snap.get("player") or {}),
    }
    for key in CARD_LIST_KEYS:
        copied[key] = [dict(card) for card in (snap.get(key) or [])]
    return copied


class SnapshotMerger:
    """Stateful merger/deduplicator for partial and deferred Mono snapshots."""

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self._last_merged_snapshot: dict[str, Any] | None = None
        self._seen_snapshot_keys: set[str] = set()
        self._seen_order: list[str] = []
        self._event_template_ids_by_instance: dict[str, str] = {}
        self._event_card_types_by_instance: dict[str, str] = {}
        self._event_owners_by_instance: dict[str, str] = {}
        self._deferred_cards_by_snapshot_id: dict[Any, dict[str, Any]] = {}
        self._deferred_template_events_by_snapshot_id: dict[Any, list[dict[str, Any]]] = {}
        self._deferred_attrs_by_snapshot_id: dict[Any, dict[str, Any]] = {}
        self._seen_combat_ids: set[str] = set()

    @property
    def last_snapshot(self) -> dict[str, Any] | None:
        return self._last_merged_snapshot

    @staticmethod
    def dedupe_key(gs: dict[str, Any]) -> str:
        message_id = gs.get("message_id")
        if message_id:
            return f"msg:{message_id}"
        canonical = {
            "run": gs.get("run") or {},
            "state": gs.get("state") or {},
            "player": gs.get("player") or {},
            "offered": gs.get("offered") or [],
            "player_board": gs.get("player_board") or [],
            "player_stash": gs.get("player_stash") or [],
            "player_skills": gs.get("player_skills") or [],
            "opponent_board": gs.get("opponent_board") or [],
        }
        digest = hashlib.sha1(
            json.dumps(canonical, sort_keys=True, separators=(",", ":"), default=str).encode(
                "utf-8"
            )
        ).hexdigest()
        return f"sha1:{digest}"

    def is_duplicate(self, gs: dict[str, Any]) -> bool:
        key = self.dedupe_key(gs)
        if key in self._seen_snapshot_keys:
            return True
        self._seen_snapshot_keys.add(key)
        self._seen_order.append(key)
        if len(self._seen_order) > 1024:
            oldest = self._seen_order.pop(0)
            self._seen_snapshot_keys.discard(oldest)
        return False

    def _update_event_template_cache(self, gs: dict[str, Any]) -> dict[str, str]:
        event_map: dict[str, str] = {}
        for event in gs.get("card_template_events") or []:
            if not isinstance(event, dict):
                continue
            instance_id = event.get("instance_id")
            template_id = event.get("template_id")
            if not instance_id or not template_id or is_suspicious_template_id(template_id):
                continue
            event_map[instance_id] = template_id
            self._event_template_ids_by_instance.pop(instance_id, None)
            self._event_template_ids_by_instance[instance_id] = template_id
            card_type = event.get("card_type")
            if card_type:
                self._event_card_types_by_instance[instance_id] = str(card_type)
            owner = event.get("owner")
            if owner in ("Player", "Opponent"):
                self._event_owners_by_instance[instance_id] = str(owner)

        while len(self._event_template_ids_by_instance) > 4096:
            oldest = next(iter(self._event_template_ids_by_instance))
            self._event_template_ids_by_instance.pop(oldest, None)
            self._event_card_types_by_instance.pop(oldest, None)
            self._event_owners_by_instance.pop(oldest, None)
        return event_map

    def _apply_event_template_recovery(self, gs: dict[str, Any]) -> bool:
        event_map = self._update_event_template_cache(gs)
        if not self._event_template_ids_by_instance and not event_map:
            return False

        template_lookup = dict(self._event_template_ids_by_instance)
        if event_map:
            template_lookup.update(event_map)

        changed = False
        for category in CARD_LIST_KEYS:
            for card in gs.get(category) or []:
                if not isinstance(card, dict):
                    continue
                instance_id = card.get("instance_id")
                if not instance_id:
                    continue
                recovered_template = template_lookup.get(instance_id)
                if not recovered_template:
                    continue
                current_template = card.get("template_id")
                if current_template == recovered_template:
                    continue
                if current_template and not is_suspicious_template_id(current_template):
                    continue
                card["template_id"] = recovered_template
                card["_template_recovered_from_event"] = "gamesim_event"
                changed = True
        return changed

    def _apply_skill_equipped_events(self, snap: dict[str, Any]) -> bool:
        events = snap.get("card_template_events") or []
        if not events:
            return False
        existing_iids = {
            str(card.get("instance_id") or "")
            for card in (snap.get("player_skills") or [])
            if isinstance(card, dict) and card.get("instance_id")
        }
        changed = False
        added_iids: set[str] = set()
        for event in events:
            if not isinstance(event, dict):
                continue
            ev_type = event.get("event_type")
            iid = str(event.get("instance_id") or "")
            if not iid or iid in existing_iids:
                continue
            is_skill_equip = ev_type == "skill_equipped" and event.get("owner") in (None, "", "Player")
            is_skill_purchase = ev_type == "card_purchased" and (
                event.get("card_type") == "Skill" or iid.startswith("skl_")
            )
            if not (is_skill_equip or is_skill_purchase):
                continue
            tid = str(event.get("template_id") or self._event_template_ids_by_instance.get(iid) or "")
            if not tid or is_suspicious_template_id(tid):
                continue
            snap.setdefault("player_skills", []).append(
                {
                    "instance_id": iid,
                    "template_id": tid,
                    "type": "Skill",
                    "_synthetic_from_event": "skill_equipped",
                }
            )
            existing_iids.add(iid)
            added_iids.add(iid)
            changed = True
        if added_iids and snap.get("offered"):
            snap["offered"] = [
                c
                for c in (snap.get("offered") or [])
                if str((c or {}).get("instance_id") or "") not in added_iids
            ]
        return changed

    @staticmethod
    def _remove_disposed_or_purchased_from_offered(snap: dict[str, Any]) -> None:
        events = snap.get("card_template_events") or []
        if not events or not snap.get("offered"):
            return
        dealt_iids = {
            str(e.get("instance_id"))
            for e in events
            if isinstance(e, dict) and e.get("event_type") == "card_dealt" and e.get("instance_id")
        }
        gone_iids = {
            str(e.get("instance_id"))
            for e in events
            if isinstance(e, dict)
            and e.get("event_type") in ("card_purchased", "card_disposed")
            and e.get("instance_id")
        } - dealt_iids
        if gone_iids:
            snap["offered"] = [
                card
                for card in (snap.get("offered") or [])
                if str((card or {}).get("instance_id") or "") not in gone_iids
            ]

    def _synthesize_snapshot_cards_from_events(self, gs: dict[str, Any]) -> None:
        has_sel = isinstance((gs.get("state") or {}).get("selection_set"), list)
        existing_by_instance: dict[str, dict[str, Any]] = {}
        for key in CARD_LIST_KEYS:
            for card in gs.get(key) or []:
                if not isinstance(card, dict):
                    continue
                instance_id = card.get("instance_id")
                if not instance_id:
                    continue
                existing = existing_by_instance.get(instance_id)
                if existing is None:
                    existing_by_instance[instance_id] = card
                    continue
                if is_suspicious_template_id(existing.get("template_id")) and not is_suspicious_template_id(
                    card.get("template_id")
                ):
                    existing_by_instance[instance_id] = card

        for event in gs.get("card_template_events") or []:
            if not isinstance(event, dict):
                continue
            if not has_sel and event.get("event_type") == "card_spawned":
                continue
            instance_id = event.get("instance_id")
            template_id = event.get("template_id")
            if not instance_id or not template_id or is_suspicious_template_id(template_id):
                continue
            existing = existing_by_instance.get(instance_id)
            if existing and existing.get("template_id") and not is_suspicious_template_id(
                existing.get("template_id")
            ):
                continue
            category = _infer_synthetic_event_category(gs)
            if not category:
                continue
            card = {
                "instance_id": instance_id,
                "template_id": template_id,
                "type": event.get("card_type"),
                "_synthetic_from_event": event.get("event_type") or "gamesim_event",
            }
            gs.setdefault(category, []).append(card)
            existing_by_instance[instance_id] = card

    def _backfill_offered_from_selection_set_cache(self, snap: dict[str, Any]) -> bool:
        sel_set = (snap.get("state") or {}).get("selection_set")
        if not isinstance(sel_set, list) or not sel_set:
            return False
        owned_iids = {
            str(card.get("instance_id") or "")
            for key in PERSISTENT_CARD_KEYS
            for card in (snap.get(key) or [])
            if isinstance(card, dict) and card.get("instance_id")
        }
        present_iids = {
            str(card.get("instance_id") or "")
            for card in (snap.get("offered") or [])
            if isinstance(card, dict)
            and card.get("instance_id")
            and card.get("template_id")
            and not is_suspicious_template_id(card.get("template_id"))
        }
        changed = False
        for raw_iid in sel_set:
            iid = str(raw_iid or "")
            if not iid or iid in owned_iids or iid in present_iids:
                continue
            tid = self._event_template_ids_by_instance.get(iid)
            if not tid or is_suspicious_template_id(tid):
                continue
            snap.setdefault("offered", []).append(
                {
                    "instance_id": iid,
                    "template_id": tid,
                    "type": self._event_card_types_by_instance.get(iid),
                    "_synthetic_from_event": "selection_set_cache",
                }
            )
            present_iids.add(iid)
            changed = True
        return changed

    def _apply_skill_equipped_events(self, snap: dict[str, Any]) -> bool:
        events = snap.get("card_template_events") or []
        if not events:
            return False
        existing_iids = {
            str(card.get("instance_id") or "")
            for card in (snap.get("player_skills") or [])
            if isinstance(card, dict) and card.get("instance_id")
        }
        changed = False
        added_iids: set[str] = set()
        for event in events:
            if not isinstance(event, dict):
                continue
            ev_type = event.get("event_type")
            iid = str(event.get("instance_id") or "")
            if not iid or iid in existing_iids:
                continue
            is_skill_equip = ev_type == "skill_equipped" and event.get("owner") in (None, "", "Player")
            is_skill_purchase = ev_type == "card_purchased" and (
                event.get("card_type") == "Skill" or iid.startswith("skl_")
            )
            if not (is_skill_equip or is_skill_purchase):
                continue
            tid = str(event.get("template_id") or self._event_template_ids_by_instance.get(iid) or "")
            if not tid or is_suspicious_template_id(tid):
                continue
            snap.setdefault("player_skills", []).append(
                {
                    "instance_id": iid,
                    "template_id": tid,
                    "type": "Skill",
                    "_synthetic_from_event": "skill_equipped",
                }
            )
            existing_iids.add(iid)
            added_iids.add(iid)
            changed = True
        if added_iids and snap.get("offered"):
            snap["offered"] = [
                c
                for c in (snap.get("offered") or [])
                if str((c or {}).get("instance_id") or "") not in added_iids
            ]
        return changed

    def _resolve_current_encounter_template(self, snap: dict[str, Any]) -> bool:
        state_obj = snap.get("state")
        if not isinstance(state_obj, dict):
            return False
        enc_id = str(state_obj.get("current_encounter_id") or "").strip()
        if not enc_id:
            return False
        tid = self._event_template_ids_by_instance.get(enc_id)
        if tid and state_obj.get("current_encounter_template_id") != tid:
            state_obj["current_encounter_template_id"] = tid
            return True
        return False

    @staticmethod
    def _prune_offered_by_selection_set(snap: dict[str, Any]) -> None:
        state_obj = snap.get("state") or {}
        if "selection_set" not in state_obj or not isinstance(state_obj.get("selection_set"), list):
            return
        sel_ids = {str(x) for x in state_obj["selection_set"] if x}
        if not sel_ids:
            snap["offered"] = []
            return
        offered = snap.get("offered") or []
        if offered:
            snap["offered"] = [
                card
                for card in offered
                if isinstance(card, dict) and str(card.get("instance_id") or "") in sel_ids
            ]

    def merge_snapshot(self, gs: dict[str, Any]) -> dict[str, Any]:
        """Overlay dynamic partial updates and reconcile moved cards/deferred data."""
        merged = _copy_snapshot(gs)
        prev = self._last_merged_snapshot

        if prev:
            prev_run = prev.get("run") or {}
            curr_run = gs.get("run") or {}
            prev_player = prev.get("player") or {}
            curr_player = gs.get("player") or {}
            prev_hero = str(prev_player.get("hero") or "").strip()
            curr_hero = str(curr_player.get("hero") or "").strip()
            curr_hero_valid = bool(
                curr_hero and curr_hero != "Common" and not curr_hero.startswith("Unknown")
            )
            prev_hero_valid = bool(
                prev_hero and prev_hero != "Common" and not prev_hero.startswith("Unknown")
            )
            prev_day = prev_run.get("day")
            curr_day = curr_run.get("day")
            prev_v = prev_run.get("victories")
            prev_d = prev_run.get("defeats")
            curr_v = curr_run.get("victories")
            curr_d = curr_run.get("defeats")
            curr_state_top = (gs.get("state") or {}).get("state")

            is_new_run_boundary = bool(
                curr_state_top == "NewRun"
                or (
                    isinstance(curr_day, (int, float))
                    and curr_day == 1
                    and isinstance(prev_day, (int, float))
                    and prev_day > 1
                )
                or (curr_hero_valid and prev_hero_valid and curr_hero != prev_hero)
                or (
                    curr_v == 0
                    and curr_d == 0
                    and (
                        (isinstance(prev_v, (int, float)) and prev_v > 0)
                        or (isinstance(prev_d, (int, float)) and prev_d > 0)
                    )
                )
            )
            if is_new_run_boundary:
                prev = None
                self._event_template_ids_by_instance.clear()
                self._event_card_types_by_instance.clear()
                self._event_owners_by_instance.clear()
                self._deferred_cards_by_snapshot_id.clear()
                self._deferred_template_events_by_snapshot_id.clear()
                self._deferred_attrs_by_snapshot_id.clear()

        prev_ench_by_iid: dict[str, Any] = {}
        if prev:
            for key in CARD_LIST_KEYS:
                for card in prev.get(key) or []:
                    if isinstance(card, dict) and card.get("instance_id") and card.get("enchantment"):
                        prev_ench_by_iid[str(card["instance_id"])] = card["enchantment"]

        if "dynamic-data" in str(merged.get("hook_source") or "") and prev:
            prev_run = prev.get("run") or {}
            prev_state_dict = dict(prev.get("state") or {})
            curr_run = gs.get("run") or {}
            curr_state_dict = gs.get("state") or {}

            prev_state_name = prev_state_dict.get("state")
            curr_state_name = curr_state_dict.get("state")
            prev_enc = prev_state_dict.get("current_encounter_id")
            curr_enc = curr_state_dict.get("current_encounter_id")
            prev_rerolls = prev_state_dict.get("rerolls_remaining")
            curr_rerolls = curr_state_dict.get("rerolls_remaining")

            choice_boundary = bool(
                (curr_state_name and curr_state_name != prev_state_name)
                or (curr_state_name in _NON_CHOICE_STATES)
                or (curr_enc and curr_enc != prev_enc)
                or (curr_run.get("day") is not None and curr_run.get("day") != prev_run.get("day"))
                or (curr_run.get("hour") is not None and curr_run.get("hour") != prev_run.get("hour"))
                or (curr_rerolls is not None and curr_rerolls != prev_rerolls)
            )

            if choice_boundary:
                for tkey in _TRANSIENT_STATE_KEYS:
                    prev_state_dict.pop(tkey, None)

            merged["run"] = {**prev_run, **merged["run"]}
            merged["state"] = {**prev_state_dict, **merged["state"]}
            merged["player"] = {**(prev.get("player") or {}), **merged["player"]}

            prev_hp = (prev.get("player") or {}).get("Health")
            prev_hp_max = (prev.get("player") or {}).get("HealthMax")
            curr_hp = (gs.get("player") or {}).get("Health")
            curr_hp_max = (gs.get("player") or {}).get("HealthMax")
            if (
                prev_hp_max not in (None, 0)
                and curr_hp == 300
                and curr_hp_max == 300
                and isinstance(prev_hp_max, (int, float))
                and prev_hp_max > 300
            ):
                merged["player"]["Health"] = prev_hp
                merged["player"]["HealthMax"] = prev_hp_max

            raw_has_offered = bool(gs.get("offered"))
            for key in PERSISTENT_CARD_KEYS:
                if not merged.get(key) and prev.get(key):
                    merged[key] = [dict(card) for card in (prev.get(key) or [])]

            explicit_empty_sel = (
                "selection_set" in curr_state_dict
                and isinstance(curr_state_dict.get("selection_set"), list)
                and len(curr_state_dict["selection_set"]) == 0
            )
            if (
                not choice_boundary
                and not explicit_empty_sel
                and not raw_has_offered
                and prev.get("offered")
            ):
                merged["offered"] = [dict(card) for card in (prev.get("offered") or [])]

        # Reconcile moved cards across categories when delta places an instance elsewhere.
        current_card_by_instance: dict[str, dict[str, Any]] = {}
        current_category_by_instance: dict[str, str] = {}
        for key in CARD_LIST_KEYS:
            for card in gs.get(key) or []:
                instance_id = (card or {}).get("instance_id")
                if instance_id:
                    current_card_by_instance[instance_id] = dict(card)
                    current_category_by_instance[instance_id] = key

        if current_category_by_instance:
            for key in CARD_LIST_KEYS:
                reconciled: list[dict[str, Any]] = []
                for card in merged.get(key) or []:
                    instance_id = (card or {}).get("instance_id")
                    if not instance_id:
                        reconciled.append(card)
                        continue
                    winning_category = current_category_by_instance.get(instance_id)
                    if winning_category and winning_category != key:
                        winning_card = current_card_by_instance.get(instance_id, {})
                        if (
                            winning_category == "offered"
                            and key in PERSISTENT_CARD_KEYS
                            and not winning_card.get("owner")
                            and winning_card.get("section") in (None, "", "None")
                            and winning_card.get("socket") in (None, "", "None")
                        ):
                            reconciled.append(card)
                            continue
                        continue
                    reconciled.append(card)
                merged[key] = reconciled

        # Player/opponent ownership beats "offered" if an instance leaks into both.
        owner_category_by_instance: dict[str, str] = {}
        for key in PERSISTENT_CARD_KEYS:
            for card in merged.get(key) or []:
                instance_id = (card or {}).get("instance_id")
                if instance_id:
                    owner_category_by_instance[instance_id] = key

        if owner_category_by_instance:
            merged["offered"] = [
                card
                for card in (merged.get("offered") or [])
                if (card or {}).get("instance_id") not in owner_category_by_instance
            ]

        snap_id = gs.get("id")
        if snap_id and snap_id in self._deferred_cards_by_snapshot_id:
            deferred = self._deferred_cards_by_snapshot_id.pop(snap_id)
            for key in CARD_LIST_KEYS:
                if deferred.get(key):
                    merged[key] = [dict(c) for c in deferred[key]]

        if snap_id and snap_id in self._deferred_template_events_by_snapshot_id:
            merged["card_template_events"] = list(
                self._deferred_template_events_by_snapshot_id.pop(snap_id)
            )

        if snap_id and snap_id in self._deferred_attrs_by_snapshot_id:
            deferred_attrs = self._deferred_attrs_by_snapshot_id.pop(snap_id)
            player_dict = merged.setdefault("player", {})
            for k, v in deferred_attrs.items():
                player_dict[k] = v

        self._apply_event_template_recovery(merged)
        self._apply_skill_equipped_events(merged)
        self._synthesize_snapshot_cards_from_events(merged)
        self._backfill_offered_from_selection_set_cache(merged)
        self._remove_disposed_or_purchased_from_offered(merged)
        self._resolve_current_encounter_template(merged)

        if prev_ench_by_iid:
            for key in CARD_LIST_KEYS:
                for card in merged.get(key) or []:
                    if not isinstance(card, dict):
                        continue
                    iid = str(card.get("instance_id") or "")
                    if iid and "enchantment" not in card and iid in prev_ench_by_iid:
                        card["enchantment"] = prev_ench_by_iid[iid]

        self._prune_offered_by_selection_set(merged)

        if "timestamp" in merged:
            merged["timestamp"] = _normalize_timestamp(merged.get("timestamp"))

        self._last_merged_snapshot = _copy_snapshot(merged)
        return merged

    def handle_deferred_cards(self, payload: dict[str, Any]) -> dict[str, Any] | None:
        snapshot_id = payload.get("snapshot_id")
        cards = payload.get("cards") or {}
        if not snapshot_id or not cards:
            return None

        self._deferred_cards_by_snapshot_id[snapshot_id] = cards
        if len(self._deferred_cards_by_snapshot_id) > 32:
            oldest = min(self._deferred_cards_by_snapshot_id.keys())
            del self._deferred_cards_by_snapshot_id[oldest]

        last = self._last_merged_snapshot
        if not last:
            return None
        lm_id = last.get("id")
        changed = False

        if lm_id == snapshot_id:
            for key in PERSISTENT_CARD_KEYS:
                if cards.get(key):
                    last[key] = [dict(c) for c in cards[key]]
                    changed = True
            if any(cards.get(k) for k in CARD_LIST_KEYS):
                last["offered"] = [dict(c) for c in (cards.get("offered") or [])]
                changed = True
        elif lm_id is not None and isinstance(snapshot_id, int) and isinstance(lm_id, int) and snapshot_id < lm_id:
            for key in PERSISTENT_CARD_KEYS:
                if cards.get(key) and not last.get(key):
                    last[key] = [dict(c) for c in cards[key]]
                    changed = True

        if not changed:
            return None

        owner_iids: set[str] = set()
        for key in PERSISTENT_CARD_KEYS:
            for card in last.get(key) or []:
                if isinstance(card, dict) and card.get("instance_id"):
                    owner_iids.add(str(card["instance_id"]))
        if owner_iids and last.get("offered"):
            last["offered"] = [
                c
                for c in last["offered"]
                if str((c or {}).get("instance_id") or "") not in owner_iids
            ]

        self._apply_event_template_recovery(last)
        self._prune_offered_by_selection_set(last)
        return _copy_snapshot(last)

    def handle_deferred_template_events(self, payload: dict[str, Any]) -> dict[str, Any] | None:
        snapshot_id = payload.get("snapshot_id")
        template_events = payload.get("card_template_events") or []
        if not snapshot_id or not template_events:
            return None

        self._update_event_template_cache({"card_template_events": template_events})
        self._deferred_template_events_by_snapshot_id[snapshot_id] = list(template_events)
        if len(self._deferred_template_events_by_snapshot_id) > 64:
            oldest = min(self._deferred_template_events_by_snapshot_id.keys())
            del self._deferred_template_events_by_snapshot_id[oldest]

        last = self._last_merged_snapshot
        if not last:
            return None

        lm_id = last.get("id")
        if lm_id == snapshot_id:
            last["card_template_events"] = list(template_events)
            self._apply_event_template_recovery(last)
            self._apply_skill_equipped_events(last)
            self._synthesize_snapshot_cards_from_events(last)
            self._backfill_offered_from_selection_set_cache(last)
            self._remove_disposed_or_purchased_from_offered(last)
            owner_iids = {
                str(card.get("instance_id") or "")
                for key in PERSISTENT_CARD_KEYS
                for card in (last.get(key) or [])
                if isinstance(card, dict) and card.get("instance_id")
            }
            if owner_iids and last.get("offered"):
                last["offered"] = [
                    c
                    for c in last["offered"]
                    if str((c or {}).get("instance_id") or "") not in owner_iids
                ]
            self._resolve_current_encounter_template(last)
            self._prune_offered_by_selection_set(last)
            return _copy_snapshot(last)

        if isinstance(snapshot_id, int) and isinstance(lm_id, int) and snapshot_id < lm_id:
            recovered = self._apply_event_template_recovery(last)
            equipped = self._apply_skill_equipped_events(last)
            added = self._backfill_offered_from_selection_set_cache(last)
            enc_updated = self._resolve_current_encounter_template(last)
            if recovered or equipped or added or enc_updated:
                owner_iids = {
                    str(card.get("instance_id") or "")
                    for key in PERSISTENT_CARD_KEYS
                    for card in (last.get(key) or [])
                    if isinstance(card, dict) and card.get("instance_id")
                }
                if owner_iids and last.get("offered"):
                    last["offered"] = [
                        c
                        for c in last["offered"]
                        if str((c or {}).get("instance_id") or "") not in owner_iids
                    ]
                self._prune_offered_by_selection_set(last)
                return _copy_snapshot(last)
        return None

    def handle_live_player_skills(self, payload: dict[str, Any]) -> dict[str, Any] | None:
        skills = [
            dict(c)
            for c in (payload.get("player_skills") or [])
            if isinstance(c, dict) and c.get("template_id")
        ]
        if not skills:
            return None
        last = self._last_merged_snapshot
        if last:
            last["player_skills"] = skills
            return _copy_snapshot(last)
        return {"hook_source": "live-data-skills", "player_skills": skills}

    def handle_live_player_inventory(self, payload: dict[str, Any]) -> dict[str, Any] | None:
        board = [
            dict(c)
            for c in (payload.get("player_board") or [])
            if isinstance(c, dict) and c.get("template_id")
        ]
        stash = [
            dict(c)
            for c in (payload.get("player_stash") or [])
            if isinstance(c, dict) and c.get("template_id")
        ]
        skills = [
            dict(c)
            for c in (payload.get("player_skills") or [])
            if isinstance(c, dict) and c.get("template_id")
        ]
        unlocked = payload.get("unlocked_slots")
        has_unlocked = isinstance(unlocked, (int, float)) and 4 <= int(unlocked) <= 10
        raw_hero = str(payload.get("hero") or "").strip()
        has_hero = bool(raw_hero and raw_hero != "Common" and not raw_hero.startswith("Unknown"))

        last = self._last_merged_snapshot
        if last:
            prev_hero = str((last.get("player") or {}).get("hero") or "").strip()
            hero_changed = bool(
                has_hero
                and prev_hero
                and prev_hero != "Common"
                and not prev_hero.startswith("Unknown")
                and raw_hero != prev_hero
            )
            last["player_board"] = board
            last["player_stash"] = stash
            if hero_changed:
                last["player_skills"] = skills
                last["offered"] = []
            elif skills or "player_skills" in payload:
                if skills:
                    last["player_skills"] = skills
            if has_hero:
                last.setdefault("player", {})["hero"] = raw_hero
            if has_unlocked:
                last.setdefault("player", {})["unlocked_slots"] = int(unlocked)
            last["_live_inventory_authoritative"] = True
            owned_iids = {
                str(card.get("instance_id") or "")
                for key in ("player_board", "player_stash", "player_skills")
                for card in (last.get(key) or [])
                if isinstance(card, dict) and card.get("instance_id")
            }
            if owned_iids and last.get("offered"):
                last["offered"] = [
                    c
                    for c in last["offered"]
                    if str((c or {}).get("instance_id") or "") not in owned_iids
                ]
            return _copy_snapshot(last)

        if not (board or stash or skills or has_hero):
            return None
        player_meta: dict[str, Any] = {}
        if has_hero:
            player_meta["hero"] = raw_hero
        if has_unlocked:
            player_meta["unlocked_slots"] = int(unlocked)
        return {
            "hook_source": "live-data-inventory",
            "player_board": board,
            "player_stash": stash,
            "player_skills": skills,
            "player": player_meta,
            "_live_inventory_authoritative": True,
        }

    def handle_deferred_attrs(self, payload: dict[str, Any]) -> dict[str, Any] | None:
        snapshot_id = payload.get("snapshot_id")
        attrs = payload.get("attrs") or {}
        if not snapshot_id or not attrs:
            return None

        self._deferred_attrs_by_snapshot_id[snapshot_id] = dict(attrs)
        if len(self._deferred_attrs_by_snapshot_id) > 128:
            oldest = min(self._deferred_attrs_by_snapshot_id.keys())
            del self._deferred_attrs_by_snapshot_id[oldest]

        last = self._last_merged_snapshot
        if last and last.get("id") == snapshot_id:
            player = last.setdefault("player", {})
            for k, v in attrs.items():
                player[k] = v
            return _copy_snapshot(last)
        return None

    def accept_combat_sim(self, payload: dict[str, Any]) -> dict[str, Any] | None:
        if not isinstance(payload, dict):
            return None
        has_content = bool(
            payload.get("frames")
            or payload.get("card_stats")
            or payload.get("timeline")
        )
        if not has_content:
            return None
        msg_id = str(payload.get("message_id") or "").strip()
        if msg_id:
            if msg_id in self._seen_combat_ids:
                return None
            self._seen_combat_ids.add(msg_id)
            if len(self._seen_combat_ids) > 256:
                self._seen_combat_ids.clear()
                self._seen_combat_ids.add(msg_id)
        copied = dict(payload)
        if "timestamp" in copied:
            copied["timestamp"] = _normalize_timestamp(copied.get("timestamp"))

        # Enrich player_cards and opponent_cards from GameSimEvent template cache
        # & last snapshot (GameSimEventCardSpawned arrives just before CombatSim).
        p_cards = [dict(c) for c in (copied.get("player_cards") or []) if isinstance(c, dict)]
        o_cards = [dict(c) for c in (copied.get("opponent_cards") or []) if isinstance(c, dict)]
        known_player_iids = {
            str(c.get("instance_id") or "")
            for c in p_cards
            if c.get("instance_id") and c.get("template_id") and not is_suspicious_template_id(c.get("template_id"))
        }
        known_opp_iids = {
            str(c.get("instance_id") or "")
            for c in o_cards
            if c.get("instance_id") and c.get("template_id") and not is_suspicious_template_id(c.get("template_id"))
        }
        snap_cards_by_iid: dict[str, tuple[str, dict[str, Any]]] = {}
        last = self._last_merged_snapshot
        if last:
            for key in ("player_board", "player_stash", "player_skills", "opponent_board"):
                for c in last.get(key) or []:
                    if isinstance(c, dict) and c.get("instance_id") and c.get("template_id"):
                        if not is_suspicious_template_id(c.get("template_id")):
                            snap_cards_by_iid[str(c["instance_id"])] = (key, c)

        for iid in (copied.get("card_stats") or {}):
            iid_str = str(iid or "")
            if not iid_str or iid_str in known_player_iids or iid_str in known_opp_iids:
                continue
            tid = self._event_template_ids_by_instance.get(iid_str)
            ctype = self._event_card_types_by_instance.get(iid_str)
            owner = self._event_owners_by_instance.get(iid_str)
            if (not tid or is_suspicious_template_id(tid)) and iid_str in snap_cards_by_iid:
                key, sc = snap_cards_by_iid[iid_str]
                tid = str(sc.get("template_id") or "")
                if not ctype:
                    ctype = str(sc.get("type") or ("Skill" if key == "player_skills" else "Item"))
                if not owner:
                    owner = "Opponent" if key == "opponent_board" else "Player"
            elif iid_str in snap_cards_by_iid and not owner:
                key, _ = snap_cards_by_iid[iid_str]
                owner = "Opponent" if key == "opponent_board" else "Player"
            if not tid or is_suspicious_template_id(tid):
                continue
            entry = {
                "instance_id": iid_str,
                "template_id": tid,
                "type": ctype or ("Skill" if iid_str.startswith("skl_") else "Item"),
                "owner": owner or "Opponent",
            }
            if entry["owner"] == "Player":
                p_cards.append(entry)
                known_player_iids.add(iid_str)
            else:
                o_cards.append(entry)
                known_opp_iids.add(iid_str)

        copied["player_cards"] = p_cards
        copied["opponent_cards"] = o_cards
        return copied


def find_game_pid(process_name: str = "TheBazaar.exe") -> int | None:
    """Locate running game PID via Frida device enumeration or Windows tasklist."""
    try:
        import frida

        target_lower = process_name.lower()
        target_stem = Path(process_name).stem.lower()
        for proc in frida.get_local_device().enumerate_processes():
            pname = str(proc.name or "").lower()
            if pname == target_lower or pname == target_stem:
                return int(proc.pid)
    except Exception:
        pass

    if sys.platform == "win32":
        try:
            res = subprocess.run(
                ["tasklist", "/FI", f"IMAGENAME eq {process_name}", "/FO", "CSV", "/NH"],
                capture_output=True,
                text=True,
                timeout=5,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            for row in csv.reader(io.StringIO(res.stdout)):
                if len(row) >= 2 and row[0].strip().lower() == process_name.lower():
                    return int(row[1].strip())
        except Exception:
            pass
    return None


def build_agent_script(
    full_delta_cards: bool = False,
    enable_probes: bool = False,
    enable_broad_hooks: bool = False,
    delta_player_attrs: bool = True,
    action_event_cards: bool = False,
    capture_opponent_board: bool = True,
    verbose_hooks: bool = False,
) -> str:
    raw = AGENT_JS_PATH.read_text(encoding="utf-8")
    replacements = {
        "__FULL_DELTA_CARDS__": "true" if full_delta_cards else "false",
        "__ENABLE_PROBES__": "true" if enable_probes else "false",
        "__ENABLE_BROAD_HOOKS__": "true" if enable_broad_hooks else "false",
        "__DELTA_PLAYER_ATTRS__": "true" if delta_player_attrs else "false",
        "__ACTION_EVENT_CARDS__": "true" if action_event_cards else "false",
        "__CAPTURE_OPPONENT_BOARD__": "true" if capture_opponent_board else "false",
        "__VERBOSE_HOOK_CALLS__": "true" if verbose_hooks else "false",
    }
    for key, val in replacements.items():
        raw = raw.replace(key, val)
    return raw


def _observe_agent_line(msg: str) -> None:
    if not msg:
        return
    if "Mono hooks active" in msg:
        m = _HOOK_COUNT_RE.search(msg)
        _emit_status("hooks_active", "", hooked_count=int(m.group(1)) if m else None)
        _emit_log("info", msg)
    elif "No capture hooks resolved at attach" in msg:
        _emit_status("hooks_unresolved", "Opnieuw proberen terwijl game laadt...", detail_key="mono.detail.retrying")
        _emit_log("warn", msg)
    elif "No preferred capture hooks resolved" in msg:
        _emit_status("hooks_unresolved", "Geen capture hooks gevonden", detail_key="mono.detail.no_hooks")
        _emit_log("warn", msg)
    elif "Frida Mono agent loaded" in msg:
        _emit_status("attaching", "Agent geladen", detail_key="mono.detail.agent_loaded")
        _emit_log("info", msg)
    elif msg.startswith("CombatSim parsed"):
        # Freeze-diagnose (HOME-174): parse-duur van gevechten naar health.log.
        _emit_log("info", msg)


MIN_GAME_AGE_S = 20.0
"""Do not inject into a game process younger than this: Mono and the game
assemblies are still loading, and early attaches failed and re-injected."""

MONO_NOT_READY_RETRY_S = 5.0
MAX_WORK_QUEUE = 2000


def _process_age_seconds(pid: int) -> float | None:
    """Seconds since the process started (Windows only); None if unknown."""
    if sys.platform != "win32":
        return None
    try:
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return None
        try:
            creation = wintypes.FILETIME()
            exit_t = wintypes.FILETIME()
            kernel_t = wintypes.FILETIME()
            user_t = wintypes.FILETIME()
            ok = kernel32.GetProcessTimes(
                handle,
                ctypes.byref(creation),
                ctypes.byref(exit_t),
                ctypes.byref(kernel_t),
                ctypes.byref(user_t),
            )
            if not ok:
                return None
            created_100ns = (creation.dwHighDateTime << 32) | creation.dwLowDateTime
            # FILETIME epoch is 1601-01-01; convert to Unix epoch seconds.
            created_unix = created_100ns / 10_000_000 - 11_644_473_600
            return max(0.0, time.time() - created_unix)
        finally:
            kernel32.CloseHandle(handle)
    except Exception:
        return None


def _start_stdin_watchdog(stop_event: threading.Event, clock: StopClock) -> None:
    def _stop() -> None:
        # Vóór set(), zodat deze fase altijd voor die van de hoofdthread komt.
        clock.phase("stop_requested")
        stop_event.set()

    def _watch() -> None:
        try:
            while not stop_event.is_set():
                chunk = sys.stdin.readline()
                if chunk == "":
                    _stop()
                    break
        except Exception:
            _stop()

    t = threading.Thread(target=_watch, daemon=True, name="mono-stdin-watchdog")
    t.start()


def run_worker(
    process_name: str = "TheBazaar.exe",
    wait: bool = True,
    exit_on_stdin_eof: bool = False,
) -> int:
    try:
        import frida
    except ImportError as exc:
        _emit_status("frida_missing", str(exc))
        _emit_log("error", f"frida niet geïnstalleerd: {exc}")
        return 1

    if not AGENT_JS_PATH.exists():
        _emit_status("not_running", "capture_mono_agent.js ontbreekt", detail_key="mono.detail.agent_missing")
        _emit_log("error", f"Ontbreekt: {AGENT_JS_PATH}")
        return 1

    stop_event = threading.Event()
    # Bounded: if the merger stalls, drop new agent messages instead of
    # growing without limit.
    work_queue: queue.Queue[tuple[str, Any]] = queue.Queue(maxsize=MAX_WORK_QUEUE)
    dropped_messages = [0]
    merger = SnapshotMerger()
    clock = StopClock()

    def _on_sig(_signum: int, _frame: Any) -> None:
        stop_event.set()

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(sig, _on_sig)
        except Exception:
            pass

    if exit_on_stdin_eof:
        _start_stdin_watchdog(stop_event, clock)

    def _dispatch_snapshot(gs: dict[str, Any]) -> None:
        merged = merger.merge_snapshot(gs)
        if not merger.is_duplicate(merged):
            _emit({"kind": "snapshot", "data": merged})

    def _worker_loop() -> None:
        while not stop_event.is_set():
            try:
                kind, item = work_queue.get(timeout=0.5)
            except queue.Empty:
                continue
            try:
                if kind == "reset":
                    merger.reset()
                    continue
                if kind != "message":
                    continue
                message = item
                if message.get("type") == "error":
                    _emit_log("error", str(message.get("description") or message))
                    continue
                if message.get("type") != "send":
                    continue
                payload = message.get("payload") or {}
                mtype = payload.get("type", "")
                if mtype in ("info", "ready"):
                    _observe_agent_line(str(payload.get("msg") or ""))
                elif mtype == "error":
                    _emit_log("error", str(payload.get("msg") or ""))
                elif mtype == "perf":
                    _emit({"kind": "perf", "data": {k: v for k, v in payload.items() if k != "type"}})
                elif mtype == "batch":
                    for sub in payload.get("items") or []:
                        if sub.get("type") == "game_state":
                            _dispatch_snapshot(sub.get("data") or {})
                elif mtype == "game_state":
                    _dispatch_snapshot(payload.get("data") or {})
                elif mtype == "deferred_cards":
                    enriched = merger.handle_deferred_cards(payload)
                    if enriched is not None:
                        _emit({"kind": "snapshot", "data": enriched})
                elif mtype == "deferred_template_events":
                    enriched = merger.handle_deferred_template_events(payload)
                    if enriched is not None:
                        _emit({"kind": "snapshot", "data": enriched})
                elif mtype == "deferred_player_attrs":
                    enriched = merger.handle_deferred_attrs(payload)
                    if enriched is not None:
                        _emit({"kind": "snapshot", "data": enriched})
                elif mtype == "live_player_skills":
                    enriched = merger.handle_live_player_skills(payload)
                    if enriched is not None:
                        _emit({"kind": "snapshot", "data": enriched})
                elif mtype == "live_player_inventory":
                    enriched = merger.handle_live_player_inventory(payload)
                    if enriched is not None:
                        _emit({"kind": "snapshot", "data": enriched})
                elif mtype == "combat_sim":
                    combat_data = merger.accept_combat_sim(payload.get("data") or {})
                    if combat_data is not None:
                        _emit({"kind": "combat_sim", "data": combat_data})
                elif mtype == "combat_context_update":
                    ctx_data = payload.get("data") or {}
                    if isinstance(ctx_data, dict):
                        _emit({"kind": "combat_sim", "data": {**ctx_data, "_context_update": True}})
            except Exception as exc:
                _emit_log("error", f"Worker fout: {exc}")

    worker_thread = threading.Thread(target=_worker_loop, daemon=True, name="mono-merger")
    worker_thread.start()

    script_source = build_agent_script()
    waiting_announced = False

    while not stop_event.is_set():
        pid = find_game_pid(process_name)
        if pid is None:
            if not wait:
                _emit_status(
                    "waiting_for_game",
                    f"{process_name} draait niet",
                    detail_key="mono.detail.process_not_running",
                    process=process_name,
                )
                return 0
            if not waiting_announced:
                _emit_status("waiting_for_game", "")
                waiting_announced = True
            stop_event.wait(2.0)
            continue

        age = _process_age_seconds(pid)
        if age is not None and age < MIN_GAME_AGE_S:
            if not waiting_announced:
                _emit_status("waiting_for_game", "Spel start op...", detail_key="mono.detail.game_starting")
                waiting_announced = True
            stop_event.wait(min(2.0, MIN_GAME_AGE_S - age + 0.1))
            continue

        waiting_announced = False
        _emit_status("attaching", f"PID {pid}")
        session = None
        script = None
        detached_event = threading.Event()

        def _on_detached(reason: Any, _crash: Any = None) -> None:
            _emit_log("info", f"Spel ontkoppeld ({reason})")
            detached_event.set()

        def _on_message(message: dict[str, Any], _data: Any) -> None:
            try:
                work_queue.put_nowait(("message", message))
            except queue.Full:
                dropped_messages[0] += 1
                if dropped_messages[0] in (1, 100) or dropped_messages[0] % 1000 == 0:
                    _emit_log("warn", f"Merger loopt achter; {dropped_messages[0]} berichten overgeslagen")

        try:
            session = frida.attach(pid)
            session.on("detached", _on_detached)
            script = session.create_script(script_source)
            script.on("message", _on_message)
            script.load()

            while not stop_event.is_set() and not detached_event.is_set():
                detached_event.wait(0.5)
        except Exception as exc:
            if "MONO_NOT_READY" in str(exc):
                # Agent refused to load before touching Mono: harmless, retry later.
                _emit_status("waiting_for_game", "Wacht tot het spel geladen is", detail_key="mono.detail.wait_loaded")
                _emit_log("info", f"Mono nog niet klaar in PID {pid}: {exc}")
                if not wait:
                    return 1
                stop_event.wait(MONO_NOT_READY_RETRY_S)
            else:
                _emit_status("not_running", f"Attach mislukt: {exc}", detail_key="mono.detail.attach_failed", error=exc)
                _emit_log("error", f"Attach op PID {pid} mislukt: {exc}")
                if not wait:
                    return 1
                stop_event.wait(10.0)
        finally:
            for name, close in (
                ("unload", script.unload if script is not None else None),
                ("detach", session.detach if session is not None else None),
            ):
                if close is None:
                    continue
                stopping = stop_event.is_set()
                if stopping:
                    clock.phase(f"{name}_start")
                error = ""
                try:
                    close()
                except Exception as exc:
                    error = str(exc)
                if stopping:
                    clock.phase(f"{name}_end", error=error)
            try:
                work_queue.put(("reset", None), timeout=1.0)
            except queue.Full:
                pass

        if not stop_event.is_set() and detached_event.is_set():
            _emit_status(
                "waiting_for_game",
                "Spel afgesloten; wachten op herstart",
                detail_key="mono.detail.game_closed",
            )
            waiting_announced = True
            stop_event.wait(2.0)

    clock.phase("exit")
    return 0


def main(argv: list[str] | None = None) -> int:
    _configure_stdio()
    parser = argparse.ArgumentParser(description="Bazaar Helper Frida/Mono capture worker")
    parser.add_argument("--process", default="TheBazaar.exe")
    parser.add_argument("--wait", action="store_true", default=True)
    parser.add_argument("--no-wait", action="store_false", dest="wait")
    parser.add_argument("--exit-on-stdin-eof", action="store_true", default=False)
    args = parser.parse_args(argv)
    return run_worker(
        process_name=args.process,
        wait=args.wait,
        exit_on_stdin_eof=args.exit_on_stdin_eof,
    )


if __name__ == "__main__":
    raise SystemExit(main())
