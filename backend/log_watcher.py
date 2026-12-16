"""Live Player.log tailer, Player-prev.log replayer, and run state manager."""

from __future__ import annotations

import asyncio
import logging
import re
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Coroutine

from .config import MAX_BOARD_SLOTS
from .gamedata import (
    CardItem,
    GameData,
    SkillCard,
    normalize_enchantment,
    normalize_slot_effect,
)
from .i18n import tr

logger = logging.getLogger(__name__)

RE_TIMESTAMP = re.compile(r"^\[(\d{2}:\d{2}:\d{2}\.\d{3})\]")
RE_HERO = re.compile(r"Changing EHero to (\w+)")
RE_STATE = re.compile(r"State changed from \[([^\]]*)\] to \[(\w+)\]")
RE_CARD_PURCHASED = re.compile(
    r"Card Purchased:\s*InstanceId:\s*([^\s]+)\s*-\s*TemplateId[:\s]*([0-9a-fA-F-]{36})\s*-\s*Target:([^\s]+)\s*-\s*(Section\w+)"
)
RE_SOLD_CARD = re.compile(r"Sold Card ([^\s]+) for (\d+) gold")
RE_UPGRADED_CARD = re.compile(
    r"Upgraded Card ([^\s]+) Tier from:\s*(\w+)\s*to:\s*(\w+)"
)
RE_SELECTED_SKILL = re.compile(r"Selected skill ([^\s]+) to socket ([^\s]+)")
RE_MOVE_CMD = re.compile(r"Command completed: type=MoveItemCommand")
RE_GAMESIM_CARDS = re.compile(
    r"GameSim cards:\s*id=([^\s,]+),\s*dealt=(\d+),\s*spawned=(\d+),\s*disposed=(\d+)"
)
RE_REROLL_CMD = re.compile(r"Command completed:\s*type=RerollCommand.*result=success")
RE_SOCKET_NUM = re.compile(r"(\d+)$")

_MONO_STATE_ALIASES: dict[str, str] = {
    "Choice": "ChoiceState",
    "Encounter": "EncounterState",
    "Combat": "CombatState",
    "PVPCombat": "PVPCombatState",
    "Replay": "ReplayState",
    "Loot": "LootState",
    "LevelUp": "LevelUpState",
    "Pedestal": "PedestalState",
    "EndRunDefeat": "EndRunDefeatState",
    "EndRunVictory": "EndRunVictoryState",
    "NewRun": "StartRunAppState",
}
_VALID_TIERS = {"Bronze", "Silver", "Gold", "Diamond", "Legendary"}
_NON_CHOICE_STATES = {
    "CombatState",
    "PVPCombatState",
    "ReplayState",
    "EndRunDefeatState",
    "EndRunVictoryState",
}
_COMBAT_PHASES = frozenset({"CombatState", "PVPCombatState"})
_COMBAT_ENDED_PHASES = frozenset(
    {
        "ChoiceState",
        "EncounterState",
        "LevelUpState",
        "LootState",
        "PedestalState",
        "ReplayState",
        "EndRunDefeatState",
        "EndRunVictoryState",
    }
)
# Marge na de gesimuleerde gevechtsduur voordat de tijd-fallback onthult (HOME-250).
COMBAT_REVEAL_MARGIN_S = 3.0


@dataclass
class OwnedItem:
    instance_id: str
    template_id: str
    title: str
    size: str
    slots: int
    tier: str
    socket: int
    section: str  # "Player" | "Storage"
    enchantment: str = ""

    def to_dict(self, card: CardItem | None = None) -> dict[str, Any]:
        return {
            "instance_id": self.instance_id,
            "template_id": self.template_id,
            "title": self.title,
            "size": self.size,
            "slots": self.slots,
            "tier": self.tier,
            "socket": self.socket,
            "section": self.section,
            "enchantment": self.enchantment,
            "heroes": card.heroes if card else [],
            "tags": card.tags if card else [],
            "hidden_tags": card.hidden_tags if card else [],
            "cooldown_ms": card.cooldown_ms if card else 0,
            "tooltips": card.tooltips if card else [],
            "available_enchantments": {
                name: "; ".join(spec.tooltips) if spec.tooltips else name
                for name, spec in (card.enchantments.items() if card and card.enchantments else ())
            },
            "icon_url": f"/api/icons/{self.template_id}",
            "is_combat_item": card.is_combat_item if card else True,
        }


def slots_for_level(level: int) -> int:
    if level <= 1:
        return 4
    if level == 2:
        return 6
    if level == 3:
        return 8
    return 10


def min_slots_for_socket_span(socket_start: int, item_slots: int = 1) -> int:
    """Infer minimum unlocked board capacity (4/6/8/10) from symmetric socket index."""
    socket_end = socket_start + max(1, item_slots) - 1
    if socket_start <= 0 or socket_end >= 9:
        return 10
    if socket_start <= 1 or socket_end >= 8:
        return 8
    if socket_start <= 2 or socket_end >= 7:
        return 6
    return 4


class RunState:
    def __init__(
        self,
        gamedata: GameData,
        *,
        hide_combat_result: bool = True,
        now: Callable[[], float] | None = None,
    ) -> None:
        self.gamedata = gamedata
        # Instelling "Uitslag verbergen tot het gevecht afgelopen is" (HOME-250).
        self.hide_combat_result = bool(hide_combat_result)
        self._now: Callable[[], float] = now or time.monotonic
        self._pending_held_snapshot: dict[str, Any] = {}
        self.source: str = "live"
        self.log_active: bool = False
        self.mono_active: bool = False
        self.last_mono_snapshot_at: float = 0.0
        self.last_event_time: str = ""
        self.hero: str = ""
        self._last_mono_hero: str = ""
        self.phase: str = "Idle"
        self.day: int = 1
        self.hour: int = 0
        self.level: int = 1
        self.gold: int | None = None
        self.health: int | None = None
        self.health_max: int | None = None
        self.prestige: int | None = None
        self.victories: int = 0
        self.defeats: int = 0
        self.reroll_cost: int | None = None
        self.rerolls_remaining: int | None = None
        self.max_board_slots: int = 4
        self.manual_max_slots: int | None = None
        self.current_encounter: dict[str, Any] | None = None
        self.board: list[OwnedItem] = []
        self.stash: list[OwnedItem] = []
        self.slot_effects: dict[int, str] = {}
        self.stash_open: bool = False
        self.detected_stash_items: list[dict[str, Any]] = []
        self.skills: list[dict[str, str]] = []
        self.offered_items: list[dict[str, Any]] = []
        self.offered_skills: list[dict[str, Any]] = []
        self.offered_encounters: list[dict[str, Any]] = []
        self.choice_context: dict[str, Any] = {
            "kind": "none",
            "label": "",
            "dealt_count": 0,
            "seq": 0,
            "encounter_title": "",
            "encounter_desc": "",
        }
        self._choice_label_key: str = ""
        self._choice_label_params: dict[str, Any] = {}
        self.positions_dirty: bool = False
        self.recent_events: deque[str] = deque(maxlen=25)
        self.combat_history: list[dict[str, Any]] = []
        self._seen_combat_ids: set[str] = set()
        self._combat_version: int = 0
        self._combat_summary_cache: tuple[Any, dict[str, Any]] | None = None
        self._manual_seq: int = 0

    def monotonic_now(self) -> float:
        """Injecteerbare monotone klok (tests hoeven niet te slapen)."""
        return self._now()

    def effective_max_slots(self) -> int:
        if self.manual_max_slots in (4, 6, 8, 10):
            return self.manual_max_slots
        return self.max_board_slots

    def set_manual_max_slots(self, slots: int | None) -> None:
        self.manual_max_slots = slots if slots in (4, 6, 8, 10) else None

    def set_slot_effect(self, slot: int, effect: str) -> bool:
        if not 0 <= slot < MAX_BOARD_SLOTS:
            return False
        norm = normalize_slot_effect(effect)
        if norm:
            self.slot_effects[slot] = norm
        else:
            self.slot_effects.pop(slot, None)
        self.add_event(tr("event.manual_slot", slot=slot + 1, effect=norm or tr("word.none")))
        return True

    def reset_run(self, source: str = "live", keep_hero: bool = True) -> None:
        hero = self.hero if keep_hero else ""
        self.source = source
        self.hero = hero
        if not keep_hero:
            self._last_mono_hero = ""
        self.phase = "StartRunAppState" if source != "manual" else "Handmatig"
        self.day = 1
        self.hour = 0
        self.level = 1
        self.gold = None
        self.health = None
        self.health_max = None
        self.prestige = None
        self.victories = 0
        self.defeats = 0
        self.reroll_cost = None
        self.rerolls_remaining = None
        self.max_board_slots = 4
        self.manual_max_slots = None
        self.current_encounter = None
        self.board.clear()
        self.stash.clear()
        self.slot_effects.clear()
        self.stash_open = False
        self.detected_stash_items.clear()
        self.skills.clear()
        self.offered_items.clear()
        self.offered_skills.clear()
        self.offered_encounters.clear()
        self.choice_context = {
            "kind": "none",
            "label": "",
            "dealt_count": 0,
            "seq": 0,
            "encounter_title": "",
            "encounter_desc": "",
        }
        self._choice_label_key = ""
        self._choice_label_params = {}
        self.positions_dirty = False
        self.recent_events.clear()
        self.combat_history.clear()
        self._seen_combat_ids.clear()
        self._pending_held_snapshot.clear()
        self._combat_version += 1
        self._combat_summary_cache = None

    def _set_choice_context(
        self,
        kind: str,
        label_key: str,
        dealt_count: int | None = None,
        bump_seq: bool = True,
        encounter_title: str | None = None,
        encounter_desc: str | None = None,
        label_params: dict[str, Any] | None = None,
    ) -> None:
        """``label_key`` is een i18n-key; het label wordt in ``to_dict`` opnieuw
        vertaald zodat een taalwissel direct zichtbaar is."""
        self.choice_context["kind"] = kind
        self._choice_label_key = label_key
        self._choice_label_params = dict(label_params or {})
        self.choice_context["label"] = tr(label_key, **self._choice_label_params) if label_key else ""
        if dealt_count is not None:
            self.choice_context["dealt_count"] = dealt_count
        if encounter_title is not None:
            self.choice_context["encounter_title"] = encounter_title
        if encounter_desc is not None:
            self.choice_context["encounter_desc"] = encounter_desc
        if bump_seq:
            self.choice_context["seq"] = int(self.choice_context.get("seq", 0)) + 1

    def _choice_context_out(self) -> dict[str, Any]:
        out = dict(self.choice_context)
        if self._choice_label_key:
            out["label"] = tr(self._choice_label_key, **self._choice_label_params)
        return out

    def _find_owned(self, instance_id: str) -> tuple[list[OwnedItem], int] | None:
        for lst in (self.board, self.stash):
            for idx, item in enumerate(lst):
                if item.instance_id == instance_id:
                    return lst, idx
        return None

    def owned_template_ids(self) -> list[str]:
        return [it.template_id for it in self.board + self.stash]

    def all_owned_items(self) -> list[OwnedItem]:
        return list(self.board) + list(self.stash)

    def add_event(self, text: str) -> None:
        self.recent_events.appendleft(text)

    def process_line(self, line: str) -> bool:
        changed = False
        ts_m = RE_TIMESTAMP.match(line)
        ts = ts_m.group(1) if ts_m else ""
        if ts:
            self.last_event_time = ts

        m_hero = RE_HERO.search(line)
        if m_hero:
            new_hero = m_hero.group(1)
            ignore_midrun_cache_hero = self.mono_active and self.phase not in (
                "Idle",
                "StartRunAppState",
                "EndRunVictoryState",
                "EndRunDefeatState",
            )
            if not ignore_midrun_cache_hero and new_hero != self.hero:
                self.hero = new_hero
                changed = True

        m_state = RE_STATE.search(line)
        if m_state:
            prev_state, new_state = m_state.group(1), m_state.group(2)
            if new_state == "StartRunAppState":
                if self.phase != "StartRunAppState" or self.board or self.stash:
                    self.reset_run(source=self.source, keep_hero=True)
                    self.add_event(tr("event.run_started", ts=ts, hero=self.hero or tr("word.unknown")))
                    return True
                return False
            if prev_state == "PVPCombatState" and new_state in ("ReplayState", "ChoiceState", "EncounterState"):
                self.day += 1
            if new_state == "LevelUpState" and prev_state not in ("StartRunAppState", "LevelUpState", "null", ""):
                self.level += 1
                self.max_board_slots = max(self.max_board_slots, slots_for_level(self.level))
                self.add_event(f"[{ts}] Level {self.level} ({self.max_board_slots} slots)")
            if new_state != self.phase:
                self.phase = new_state
                changed = True
            if new_state == "ChoiceState":
                self.current_encounter = None
                self._set_choice_context(
                    "shop_choice",
                    "choice.shop_choice",
                    encounter_title="",
                    encounter_desc="",
                )
            elif new_state == "LevelUpState":
                self._set_choice_context("level_up", "choice.level_up")
            elif new_state == "LootState":
                self._set_choice_context("loot", "choice.loot")
            elif new_state == "PedestalState":
                self._set_choice_context("pedestal", "choice.pedestal_generic")
            elif new_state == "EncounterState":
                self._set_choice_context("encounter", "choice.encounter_active", bump_seq=False)
            elif new_state in (
                "PVPCombatState",
                "CombatState",
                "ReplayState",
                "EndRunDefeatState",
                "EndRunVictoryState",
            ):
                self._set_choice_context(
                    "none", "", dealt_count=0, bump_seq=False, encounter_title="", encounter_desc=""
                )
                self.stash_open = False
                self.offered_items.clear()
                self.offered_skills.clear()
                self.offered_encounters.clear()

        # Faseovergang kan een verborgen gevecht onthullen (HOME-250).
        if self.refresh_combat_visibility():
            changed = True

        m_purch = RE_CARD_PURCHASED.search(line)
        if m_purch:
            inst_id, tpl_id, target, section = m_purch.groups()
            sock_m = RE_SOCKET_NUM.search(target)
            socket_idx = int(sock_m.group(1)) if sock_m else 0

            if inst_id.startswith("itm_") or section in ("SectionPlayer", "SectionStorage"):
                card = self.gamedata.get_item(tpl_id)
                title = card.title if card else tpl_id[:8]
                size = card.size if card else "Small"
                slots = card.slots if card else 1
                tier = card.starting_tier if card else "Bronze"
                dest_section = "Player" if section == "SectionPlayer" else "Storage"
                if dest_section == "Player":
                    inferred = min_slots_for_socket_span(socket_idx, slots)
                    self.max_board_slots = max(self.max_board_slots, inferred)

                found = self._find_owned(inst_id)
                if found:
                    lst, idx = found
                    existing = lst[idx]
                    existing.socket = socket_idx
                    if existing.section != dest_section:
                        lst.pop(idx)
                        existing.section = dest_section
                        (self.board if dest_section == "Player" else self.stash).append(existing)
                else:
                    owned = OwnedItem(
                        instance_id=inst_id,
                        template_id=tpl_id,
                        title=title,
                        size=size,
                        slots=slots,
                        tier=tier,
                        socket=socket_idx,
                        section=dest_section,
                    )
                    (self.board if dest_section == "Player" else self.stash).append(owned)
                    self.add_event(
                        tr(
                            "event.item_added",
                            ts=ts,
                            title=title,
                            section=tr("word.board") if dest_section == "Player" else tr("word.stash"),
                        )
                    )
                self.board.sort(key=lambda x: x.socket)
                self.stash.sort(key=lambda x: x.socket)
                return True

            if inst_id.startswith(("enc_", "ped_", "com_", "ste_", "pvp_")):
                enc = self.gamedata.encounters_by_id.get(tpl_id)
                enc_title = enc.title if enc else tpl_id[:8]
                enc_desc = enc.description if enc else ""
                is_shop = bool(enc and enc.is_shop)
                is_skill_vendor = bool(enc and enc.is_skill_vendor)
                is_upg = bool(enc and enc.is_upgrade_or_enchant)
                self.current_encounter = {
                    "id": tpl_id,
                    "title": enc_title,
                    "type": enc.card_type if enc else "Encounter",
                    "description": enc_desc,
                    "is_shop": is_shop,
                    "is_skill_vendor": is_skill_vendor,
                    "is_upgrade_or_enchant": is_upg,
                }
                if not inst_id.startswith(("com_", "pvp_")):
                    if is_skill_vendor:
                        self._set_choice_context(
                            "skill_shop",
                            "choice.skill_shop",
                            label_params={"title": enc_title},
                            encounter_title=enc_title,
                            encounter_desc=enc_desc,
                        )
                    elif is_shop:
                        self._set_choice_context(
                            "item_shop",
                            "choice.item_shop",
                            label_params={"title": enc_title},
                            encounter_title=enc_title,
                            encounter_desc=enc_desc,
                        )
                    elif is_upg or inst_id.startswith("ped_"):
                        self._set_choice_context(
                            "pedestal",
                            "choice.pedestal",
                            label_params={"title": enc_title},
                            encounter_title=enc_title,
                            encounter_desc=enc_desc,
                        )
                    else:
                        self._set_choice_context(
                            "event",
                            "choice.event",
                            label_params={"title": enc_title},
                            encounter_title=enc_title,
                            encounter_desc=enc_desc,
                        )
                return True

            if inst_id.startswith("skl_"):
                sk = self.gamedata.skills_by_id.get(tpl_id)
                if not any(s["instance_id"] == inst_id for s in self.skills):
                    self.skills.append(
                        {
                            "instance_id": inst_id,
                            "template_id": tpl_id,
                            "title": sk.title if sk else inst_id,
                        }
                    )
                    self.add_event(f"[{ts}] Skill: {sk.title if sk else inst_id}")
                return True

        m_sold = RE_SOLD_CARD.search(line)
        if m_sold:
            inst_id, gold = m_sold.groups()
            found = self._find_owned(inst_id)
            if found:
                lst, idx = found
                removed = lst.pop(idx)
                self.add_event(tr("event.sold", ts=ts, title=removed.title, gold=gold))
                return True

        m_upg = RE_UPGRADED_CARD.search(line)
        if m_upg:
            inst_id, _old_t, new_t = m_upg.groups()
            found = self._find_owned(inst_id)
            if found:
                lst, idx = found
                lst[idx].tier = new_t
                self.add_event(f"[{ts}] Upgrade: {lst[idx].title} -> {new_t}")
                return True

        m_skl = RE_SELECTED_SKILL.search(line)
        if m_skl:
            inst_id = m_skl.group(1)
            if not any(s["instance_id"] == inst_id for s in self.skills):
                self.skills.append({"instance_id": inst_id, "template_id": "", "title": inst_id})
                changed = True

        if RE_MOVE_CMD.search(line):
            self.positions_dirty = True
            changed = True

        m_gs = RE_GAMESIM_CARDS.search(line)
        if m_gs:
            dealt = int(m_gs.group(2))
            if dealt >= 2 and self.phase in (
                "ChoiceState",
                "EncounterState",
                "LevelUpState",
                "LootState",
                "PedestalState",
            ):
                if self.choice_context.get("kind") == "none":
                    self._set_choice_context("encounter", "choice.choice_active", dealt_count=dealt, bump_seq=True)
                else:
                    self.choice_context["dealt_count"] = dealt
                    self.choice_context["seq"] = int(self.choice_context.get("seq", 0)) + 1
                changed = True

        if RE_REROLL_CMD.search(line):
            if self.choice_context.get("kind") != "none":
                self.choice_context["seq"] = int(self.choice_context.get("seq", 0)) + 1
                self.add_event(tr("event.shop_rerolled", ts=ts))
                changed = True

        return changed

    # --- Manual mutations for UI / OCR / corrections ---

    def add_manual_item(
        self,
        template_id: str,
        section: str = "Player",
        tier: str | None = None,
        enchantment: str = "",
    ) -> OwnedItem | None:
        card = self.gamedata.get_item(template_id)
        if not card:
            return None
        self._manual_seq += 1
        inst_id = f"manual_{self._manual_seq}_{template_id[:6]}"
        target_list = self.board if section == "Player" else self.stash
        next_sock = (max((x.socket for x in target_list), default=-1) + 1)
        ench = normalize_enchantment(enchantment)
        item = OwnedItem(
            instance_id=inst_id,
            template_id=card.id,
            title=card.title,
            size=card.size,
            slots=card.slots,
            tier=tier or card.starting_tier,
            socket=next_sock,
            section=section,
            enchantment=ench,
        )
        target_list.append(item)
        prefix = f"{ench} " if ench else ""
        self.add_event(tr("event.manual_add", title=f"{prefix}{card.title}"))
        return item

    def remove_owned_item(self, instance_id: str) -> bool:
        found = self._find_owned(instance_id)
        if not found:
            return False
        lst, idx = found
        removed = lst.pop(idx)
        self.add_event(tr("event.manual_removed", title=removed.title))
        return True

    def update_owned_item(
        self,
        instance_id: str,
        section: str | None = None,
        tier: str | None = None,
        enchantment: str | None = None,
    ) -> bool:
        found = self._find_owned(instance_id)
        if not found:
            return False
        lst, idx = found
        item = lst[idx]
        if tier:
            item.tier = tier
        if enchantment is not None:
            item.enchantment = normalize_enchantment(enchantment)
            self.add_event(
                tr("event.manual_enchant", title=item.title, enchantment=item.enchantment or tr("word.none"))
            )
        if section and section in ("Player", "Storage") and section != item.section:
            lst.pop(idx)
            item.section = section
            target = self.board if section == "Player" else self.stash
            item.socket = max((x.socket for x in target), default=-1) + 1
            target.append(item)
        return True

    def apply_recommended_layout(
        self,
        board_ids: list[str],
        stash_ids: list[str],
        board_slots: list[int] | None = None,
    ) -> bool:
        pool = {it.instance_id: it for it in (self.board + self.stash)}
        if not pool:
            return False

        use_explicit_slots = bool(board_slots) and len(board_slots) == len(board_ids)
        placed: set[str] = set()
        new_board: list[OwnedItem] = []
        cursor = 0
        for idx, iid in enumerate(board_ids):
            it = pool.get(iid)
            if it and iid not in placed:
                it.section = "Player"
                it.socket = int(board_slots[idx]) if use_explicit_slots else cursor  # type: ignore[index]
                cursor = max(cursor, it.socket) + max(1, it.slots)
                new_board.append(it)
                placed.add(iid)

        new_stash: list[OwnedItem] = []
        stash_sock = 0
        for iid in stash_ids:
            it = pool.get(iid)
            if it and iid not in placed:
                it.section = "Storage"
                it.socket = stash_sock
                stash_sock += 1
                new_stash.append(it)
                placed.add(iid)

        for iid, it in pool.items():
            if iid not in placed:
                it.section = "Storage"
                it.socket = stash_sock
                stash_sock += 1
                new_stash.append(it)

        self.board = new_board
        self.stash = new_stash
        self.positions_dirty = False
        self.add_event(
            tr("event.optimizer_applied", board=len(new_board), stash=len(new_stash))
        )
        return True

    def sync_stash_from_scan(
        self, matches: list[dict[str, Any]], replace: bool = False
    ) -> int:
        if not matches:
            return 0
        if not replace:
            known_tids = {it.template_id for it in (self.board + self.stash)}
            added = 0
            for m in matches:
                tid = str(m.get("template_id") or "")
                if not tid or tid in known_tids:
                    continue
                if self.add_manual_item(tid, section="Storage") is not None:
                    known_tids.add(tid)
                    added += 1
            return added

        pool_by_tid: dict[str, list[OwnedItem]] = {}
        for item in self.stash:
            pool_by_tid.setdefault(item.template_id, []).append(item)

        new_stash: list[OwnedItem] = []
        for idx, m in enumerate(matches):
            tid = str(m.get("template_id") or "")
            if not tid:
                continue
            existing = pool_by_tid.get(tid) or []
            if existing:
                owned = existing.pop(0)
                owned.section = "Storage"
                owned.socket = idx
                new_stash.append(owned)
            else:
                card = self.gamedata.get_item(tid)
                if card:
                    self._manual_seq += 1
                    new_stash.append(
                        OwnedItem(
                            instance_id=f"manual_{self._manual_seq}_{card.id[:6]}",
                            template_id=card.id,
                            title=card.title,
                            size=card.size,
                            slots=card.slots,
                            tier=card.starting_tier,
                            socket=idx,
                            section="Storage",
                        )
                    )
        self.stash = new_stash
        self.add_event(tr("event.stash_synced", count=len(new_stash)))
        return len(new_stash)

    def set_offers(self, offers: list[dict[str, Any]]) -> None:
        seen: set[str] = set()
        deduped: list[dict[str, Any]] = []
        for o in offers:
            tid = o["template_id"]
            if tid not in seen:
                seen.add(tid)
                item = dict(o)
                item["enchantment"] = normalize_enchantment(item.get("enchantment"))
                deduped.append(item)
        self.offered_items = deduped

    def add_offer(
        self,
        template_id: str,
        source: str = "manual",
        confidence: float = 100.0,
        enchantment: str = "",
    ) -> bool:
        card = self.gamedata.get_item(template_id)
        if not card:
            return False
        if any(o["template_id"] == template_id for o in self.offered_items):
            return False
        self.offered_items.append(
            {
                "template_id": card.id,
                "title": card.title,
                "enchantment": normalize_enchantment(enchantment),
                "source": source,
                "confidence": round(confidence, 1),
            }
        )
        return True

    def remove_offer(self, template_id: str) -> bool:
        before = len(self.offered_items)
        self.offered_items = [
            o for o in self.offered_items if o["template_id"] != template_id
        ]
        return len(self.offered_items) != before

    def _dedupe_set(self, lst_attr: str, entries: list[dict[str, Any]]) -> None:
        seen: set[str] = set()
        deduped: list[dict[str, Any]] = []
        for e in entries:
            tid = e["template_id"]
            if tid not in seen:
                seen.add(tid)
                deduped.append(e)
        setattr(self, lst_attr, deduped)

    def set_offered_skills(self, skills: list[dict[str, Any]]) -> None:
        self._dedupe_set("offered_skills", skills)

    def add_offered_skill(
        self, template_id: str, source: str = "manual", confidence: float = 100.0
    ) -> bool:
        sk = self.gamedata.get_skill(template_id)
        if not sk:
            return False
        if any(s["template_id"] == template_id for s in self.offered_skills):
            return False
        self.offered_skills.append(
            {
                "template_id": sk.id,
                "title": sk.title,
                "source": source,
                "confidence": round(confidence, 1),
            }
        )
        return True

    def remove_offered_skill(self, template_id: str) -> bool:
        before = len(self.offered_skills)
        self.offered_skills = [
            s for s in self.offered_skills if s["template_id"] != template_id
        ]
        return len(self.offered_skills) != before

    def clear_offered_skills(self) -> None:
        self.offered_skills.clear()

    def set_offered_encounters(self, encounters: list[dict[str, Any]]) -> None:
        self._dedupe_set("offered_encounters", encounters)

    def add_offered_encounter(
        self, template_id: str, source: str = "manual", confidence: float = 100.0
    ) -> bool:
        enc = self.gamedata.get_encounter(template_id)
        if not enc:
            return False
        if any(e["template_id"] == template_id for e in self.offered_encounters):
            return False
        self.offered_encounters.append(
            {
                "template_id": enc.id,
                "title": enc.title,
                "source": source,
                "confidence": round(confidence, 1),
            }
        )
        return True

    def remove_offered_encounter(self, template_id: str) -> bool:
        before = len(self.offered_encounters)
        self.offered_encounters = [
            e for e in self.offered_encounters if e["template_id"] != template_id
        ]
        return len(self.offered_encounters) != before

    def clear_offered_encounters(self) -> None:
        self.offered_encounters.clear()

    def clear_offers(self) -> None:
        self.offered_items.clear()
        self.offered_skills.clear()
        self.offered_encounters.clear()

    def add_manual_skill(self, template_id: str) -> dict[str, Any] | None:
        sk = self.gamedata.get_skill(template_id)
        if not sk:
            return None
        for existing in self.skills:
            if existing.get("template_id") == sk.id:
                return existing
        self._manual_seq += 1
        entry = {
            "instance_id": f"manual_skl_{self._manual_seq}",
            "template_id": sk.id,
            "title": sk.title,
        }
        self.skills.append(entry)
        self.add_event(tr("event.manual_add_skill", title=sk.title))
        return entry

    def remove_skill(self, identifier: str) -> bool:
        before = len(self.skills)
        self.skills = [
            s
            for s in self.skills
            if s.get("instance_id") != identifier and s.get("template_id") != identifier
        ]
        return len(self.skills) != before

    def active_skill_cards(self) -> list[SkillCard]:
        out: list[SkillCard] = []
        seen: set[str] = set()
        for s in self.skills:
            tid = s.get("template_id") or ""
            if tid and tid not in seen:
                sk = self.gamedata.get_skill(tid)
                if sk:
                    seen.add(tid)
                    out.append(sk)
        return out

    def apply_mono_snapshot(self, snap: dict[str, Any]) -> bool:
        """Apply a merged Mono memory snapshot as authoritative live game state."""
        if not isinstance(snap, dict):
            return False

        def _resolve_item(tid: str) -> CardItem | None:
            return self.gamedata.get_item(tid) or self.gamedata.get_item(tid.lower())

        def _resolve_skill(tid: str) -> SkillCard | None:
            return self.gamedata.get_skill(tid) or self.gamedata.get_skill(tid.lower())

        def _resolve_encounter(eid: str) -> Any:
            return (
                self.gamedata.get_encounter(eid)
                or self.gamedata.get_encounter(eid.lower())
                or self.gamedata.get_encounter_by_title(eid)
            )

        def _build_owned_list(
            entries: list[dict[str, Any]],
            section: str,
            existing_ench: dict[str, str],
        ) -> list[OwnedItem]:
            built: list[OwnedItem] = []
            for idx, entry in enumerate(entries):
                if not isinstance(entry, dict):
                    continue
                tid = str(entry.get("template_id") or "").strip()
                inst_id = str(entry.get("instance_id") or "").strip() or f"mono_{section}_{idx}_{tid[:6]}"
                if not tid or tid.lower() == "00000000-0000-0000-0000-000000000000":
                    continue
                card = _resolve_item(tid)
                canon_tid = card.id if card else tid.lower()
                raw_tier = str(entry.get("tier") or "")
                tier = raw_tier if raw_tier in _VALID_TIERS else (card.starting_tier if card else "Bronze")
                raw_sock = entry.get("socket")
                try:
                    sock = int(raw_sock) if raw_sock is not None else idx
                except (TypeError, ValueError):
                    sock = idx
                mem_ench = normalize_enchantment(entry.get("enchantment"))
                built.append(
                    OwnedItem(
                        instance_id=inst_id,
                        template_id=canon_tid,
                        title=card.title if card else tid[:8],
                        size=card.size if card else str(entry.get("size") or "Small"),
                        slots=card.slots if card else 1,
                        tier=tier,
                        socket=sock,
                        section=section,
                        enchantment=mem_ench or existing_ench.get(inst_id, ""),
                    )
                )
            built.sort(key=lambda it: it.socket)
            return built

        def _resolve_skill_list(raw_list: list[dict[str, Any]]) -> list[dict[str, str]]:
            resolved_out: list[dict[str, str]] = []
            seen_ids: set[str] = set()
            for idx, entry in enumerate(raw_list):
                if not isinstance(entry, dict):
                    continue
                tid = str(entry.get("template_id") or "").strip()
                inst_id = str(entry.get("instance_id") or "").strip() or f"mono_skl_{idx}_{tid[:6]}"
                if not tid or inst_id in seen_ids:
                    continue
                seen_ids.add(inst_id)
                sk = _resolve_skill(tid)
                resolved_out.append(
                    {
                        "instance_id": inst_id,
                        "template_id": sk.id if sk else tid.lower(),
                        "title": sk.title if sk else inst_id,
                    }
                )
            return resolved_out

        hook_src = snap.get("hook_source")
        if hook_src in ("live-data-skills", "live-data-inventory"):
            changed_live = False
            if hook_src == "live-data-inventory":
                existing_ench = {
                    it.instance_id: it.enchantment
                    for it in (self.board + self.stash)
                    if it.instance_id and it.enchantment
                }
                unlocked_live = (snap.get("player") or {}).get("unlocked_slots")
                if isinstance(unlocked_live, (int, float)) and 4 <= int(unlocked_live) <= MAX_BOARD_SLOTS:
                    self.max_board_slots = int(unlocked_live)
                self.board = _build_owned_list(snap.get("player_board") or [], "Player", existing_ench)
                self.stash = _build_owned_list(snap.get("player_stash") or [], "Storage", existing_ench)
                self.positions_dirty = False
                for it in self.board:
                    self.max_board_slots = max(
                        self.max_board_slots,
                        min_slots_for_socket_span(it.socket, it.slots),
                    )
                changed_live = True
            resolved_live = _resolve_skill_list(snap.get("player_skills") or [])
            if resolved_live:
                self.skills = resolved_live
                changed_live = True
            return changed_live

        run_info = snap.get("run") or {}
        state_info = snap.get("state") or {}
        player_info = snap.get("player") or {}

        raw_state = str(state_info.get("state") or "")
        mapped_state = _MONO_STATE_ALIASES.get(raw_state, raw_state or self.phase or "Idle")

        new_day_raw = run_info.get("day")
        new_day = int(new_day_raw) if isinstance(new_day_raw, (int, float)) and new_day_raw >= 1 else self.day
        new_victories = int(run_info.get("victories") or 0) if run_info.get("victories") is not None else self.victories
        new_defeats = int(run_info.get("defeats") or 0) if run_info.get("defeats") is not None else self.defeats

        raw_hero = str(player_info.get("hero") or "").strip()
        has_valid_hero = bool(
            raw_hero and raw_hero != "Common" and not raw_hero.startswith("Unknown")
        )

        is_new_run = False
        if mapped_state == "StartRunAppState" and (
            self.phase != "StartRunAppState" or bool(self.board) or bool(self.stash) or self.day > 1
        ):
            is_new_run = True
        elif new_day == 1 and self.day > 1:
            is_new_run = True
        elif new_victories == 0 and new_defeats == 0 and (self.victories > 0 or self.defeats > 0):
            is_new_run = True
        elif has_valid_hero and self._last_mono_hero and raw_hero != self._last_mono_hero:
            is_new_run = True

        if is_new_run:
            self.reset_run(source="mono", keep_hero=True)
            if has_valid_hero:
                self.hero = raw_hero
                self._last_mono_hero = raw_hero
            self.add_event(tr("event.mono_new_run", hero=self.hero or tr("word.unknown")))
        elif has_valid_hero:
            self.hero = raw_hero
            self._last_mono_hero = raw_hero

        self.phase = mapped_state
        if isinstance(new_day_raw, (int, float)) and new_day_raw >= 1:
            self.day = int(new_day_raw)
        if run_info.get("hour") is not None:
            try:
                self.hour = int(run_info["hour"])
            except (TypeError, ValueError):
                pass
        # Faseovergang kan een verborgen gevecht direct onthullen (HOME-250).
        self.refresh_combat_visibility()
        # Zolang er een gevecht verborgen is, mogen deze velden de uitslag niet
        # verraden. De nieuwste snapshotwaarden blijven pending tot de onthulling.
        # Andere snapshotvelden (health_max, level, gold, bord) coderen de uitslag
        # niet; offers/encounter zijn tijdens CombatState al leeggemaakt en de fase
        # zelf onthult pas bij de overgang.
        holding_combat = self._has_hidden_fights()

        def _set_or_hold(field: str, value: int) -> None:
            if holding_combat:
                self._pending_held_snapshot[field] = value
            else:
                setattr(self, field, value)

        if run_info.get("victories") is not None:
            try:
                _set_or_hold("victories", int(run_info["victories"]))
            except (TypeError, ValueError):
                pass
        if run_info.get("defeats") is not None:
            try:
                _set_or_hold("defeats", int(run_info["defeats"]))
            except (TypeError, ValueError):
                pass

        if player_info.get("Level") is not None:
            try:
                self.level = max(1, int(player_info["Level"]))
            except (TypeError, ValueError):
                pass
        if player_info.get("Gold") is not None:
            try:
                self.gold = int(player_info["Gold"])
            except (TypeError, ValueError):
                pass
        if player_info.get("Health") is not None:
            try:
                _set_or_hold("health", int(player_info["Health"]))
            except (TypeError, ValueError):
                pass
        if player_info.get("HealthMax") is not None:
            try:
                self.health_max = int(player_info["HealthMax"])
            except (TypeError, ValueError):
                pass
        if player_info.get("Prestige") is not None:
            try:
                _set_or_hold("prestige", int(player_info["Prestige"]))
            except (TypeError, ValueError):
                pass

        if state_info.get("reroll_cost") is not None:
            try:
                self.reroll_cost = int(state_info["reroll_cost"])
            except (TypeError, ValueError):
                self.reroll_cost = None
        else:
            self.reroll_cost = None

        if state_info.get("rerolls_remaining") is not None:
            try:
                self.rerolls_remaining = int(state_info["rerolls_remaining"])
            except (TypeError, ValueError):
                self.rerolls_remaining = None
        else:
            self.rerolls_remaining = None

        unlocked = player_info.get("unlocked_slots")
        if isinstance(unlocked, (int, float)) and 4 <= int(unlocked) <= MAX_BOARD_SLOTS:
            self.max_board_slots = int(unlocked)
        else:
            self.max_board_slots = max(self.max_board_slots, slots_for_level(self.level))

        existing_ench_by_iid = {
            it.instance_id: it.enchantment
            for it in (self.board + self.stash)
            if it.instance_id and it.enchantment
        }

        raw_board = snap.get("player_board") or []
        raw_stash = snap.get("player_stash") or []
        if raw_board or raw_stash or snap.get("_live_inventory_authoritative"):
            self.board = _build_owned_list(raw_board, "Player", existing_ench_by_iid)
            self.stash = _build_owned_list(raw_stash, "Storage", existing_ench_by_iid)
            self.positions_dirty = False
            for it in self.board:
                self.max_board_slots = max(
                    self.max_board_slots,
                    min_slots_for_socket_span(it.socket, it.slots),
                )

        has_sel_key = "selection_set" in state_info and isinstance(
            state_info.get("selection_set"), list
        )
        sel_set = [str(x) for x in (state_info.get("selection_set") or []) if x]
        sel_set_ids = set(sel_set)

        raw_skills = snap.get("player_skills") or []
        offered_skills_from_pool: list[dict[str, Any]] = []
        if raw_skills:
            is_delta_only = all(
                isinstance(e, dict) and e.get("_synthetic_from_event") == "skill_equipped"
                for e in raw_skills
            )
            new_skills: list[dict[str, str]] = []
            seen_skill_insts: set[str] = set()
            for idx, entry in enumerate(raw_skills):
                if not isinstance(entry, dict):
                    continue
                tid = str(entry.get("template_id") or "").strip()
                inst_id = str(entry.get("instance_id") or "").strip() or f"mono_skl_{idx}_{tid[:6]}"
                if not tid or inst_id in seen_skill_insts:
                    continue
                seen_skill_insts.add(inst_id)
                if inst_id in sel_set_ids:
                    offered_skills_from_pool.append(
                        {**entry, "instance_id": inst_id, "type": entry.get("type") or "Skill"}
                    )
                    continue
                sk = _resolve_skill(tid)
                new_skills.append(
                    {
                        "instance_id": inst_id,
                        "template_id": sk.id if sk else tid.lower(),
                        "title": sk.title if sk else inst_id,
                    }
                )
            if new_skills:
                if is_delta_only:
                    by_iid = {
                        s.get("instance_id"): i
                        for i, s in enumerate(self.skills)
                        if s.get("instance_id")
                    }
                    for ns in new_skills:
                        existing_idx = by_iid.get(ns["instance_id"])
                        if existing_idx is not None:
                            self.skills[existing_idx] = ns
                        else:
                            by_iid[ns["instance_id"]] = len(self.skills)
                            self.skills.append(ns)
                else:
                    self.skills = new_skills

        # Update current encounter metadata
        enc_id = str(state_info.get("current_encounter_id") or "").strip()
        enc_tpl_id = str(state_info.get("current_encounter_template_id") or "").strip()
        if mapped_state in ("ChoiceState", *_NON_CHOICE_STATES, "StartRunAppState"):
            self.current_encounter = None
        elif enc_tpl_id or enc_id:
            enc = (
                (_resolve_encounter(enc_tpl_id) if enc_tpl_id else None)
                or (_resolve_encounter(enc_id) if enc_id else None)
            )
            if enc:
                self.current_encounter = {
                    "id": enc.id,
                    "title": enc.title,
                    "type": enc.card_type,
                    "description": enc.description,
                    "is_shop": bool(enc.is_shop),
                    "is_skill_vendor": bool(enc.is_skill_vendor),
                    "is_upgrade_or_enchant": bool(enc.is_upgrade_or_enchant),
                }
            else:
                self.current_encounter = {
                    "id": enc_id,
                    "title": enc_id[:8],
                    "type": "Encounter",
                    "description": "",
                    "is_shop": False,
                    "is_skill_vendor": False,
                    "is_upgrade_or_enchant": False,
                }

        # Offered items / skills / encounters
        if mapped_state in (*_NON_CHOICE_STATES, "StartRunAppState"):
            self.clear_offers()
            self._set_choice_context(
                "none", "", dealt_count=0, bump_seq=False, encounter_title="", encounter_desc=""
            )
        else:
            owned_inst_ids = {it.instance_id for it in (self.board + self.stash)} | {
                str(s.get("instance_id") or "") for s in self.skills if s.get("instance_id")
            }
            raw_offered: list[dict[str, Any]] = []
            seen_offer_iids: set[str] = set()
            for c in [*(snap.get("offered") or []), *offered_skills_from_pool]:
                if not isinstance(c, dict):
                    continue
                iid = str(c.get("instance_id") or "")
                if iid and (iid in owned_inst_ids or iid in seen_offer_iids):
                    continue
                if iid:
                    seen_offer_iids.add(iid)
                raw_offered.append(c)

            if has_sel_key:
                if not sel_set:
                    raw_offered = []
                else:
                    by_iid = {
                        str(c.get("instance_id")): c
                        for c in raw_offered
                        if c.get("instance_id")
                    }
                    raw_offered = [by_iid[iid] for iid in sel_set if iid in by_iid]

            new_items: list[dict[str, Any]] = []
            new_offered_skills: list[dict[str, Any]] = []
            new_offered_encounters: list[dict[str, Any]] = []

            for c in raw_offered:
                tid = str(c.get("template_id") or "").strip()
                if not tid or tid.lower() == "00000000-0000-0000-0000-000000000000":
                    continue
                hint = str(c.get("type") or "")
                raw_tier = str(c.get("tier") or "")
                mem_ench = normalize_enchantment(c.get("enchantment"))

                if hint == "Skill":
                    sk = _resolve_skill(tid)
                    card = None if sk else _resolve_item(tid)
                    enc = None if (sk or card) else _resolve_encounter(tid)
                elif hint in (
                    "Encounter",
                    "CombatEncounter",
                    "EncounterStep",
                    "EventEncounter",
                    "PedestalEncounter",
                    "PvpEncounter",
                ):
                    enc = _resolve_encounter(tid)
                    card = None if enc else _resolve_item(tid)
                    sk = None if (enc or card) else _resolve_skill(tid)
                else:
                    card = _resolve_item(tid)
                    sk = None if card else _resolve_skill(tid)
                    enc = None if (card or sk) else _resolve_encounter(tid)

                if card is not None:
                    new_items.append(
                        {
                            "template_id": card.id,
                            "title": card.title,
                            "enchantment": mem_ench,
                            "tier": raw_tier if raw_tier in _VALID_TIERS else card.starting_tier,
                            "source": "mono",
                            "confidence": 100.0,
                            "socket": c["socket"] if isinstance(c.get("socket"), int) else None,
                        }
                    )
                elif sk is not None:
                    new_offered_skills.append(
                        {
                            "template_id": sk.id,
                            "title": sk.title,
                            "source": "mono_skill",
                            "confidence": 100.0,
                        }
                    )
                elif enc is not None:
                    new_offered_encounters.append(
                        {
                            "template_id": enc.id,
                            "title": enc.title,
                            "source": "mono_shop",
                            "confidence": 100.0,
                        }
                    )

            self.set_offers(new_items)
            self.set_offered_skills(new_offered_skills)
            self.set_offered_encounters(new_offered_encounters)

            enc_title = str((self.current_encounter or {}).get("title") or "")
            enc_desc = str((self.current_encounter or {}).get("description") or "")
            dealt_cnt = len(raw_offered)
            if mapped_state == "ChoiceState":
                self._set_choice_context(
                    "shop_choice",
                    "choice.shop_choice",
                    dealt_count=dealt_cnt,
                    bump_seq=False,
                    encounter_title="",
                    encounter_desc="",
                )
            elif mapped_state == "LevelUpState":
                self._set_choice_context(
                    "level_up",
                    "choice.level_up",
                    dealt_count=dealt_cnt,
                    bump_seq=False,
                    encounter_title=enc_title,
                    encounter_desc=enc_desc,
                )
            elif mapped_state == "LootState":
                self._set_choice_context(
                    "loot",
                    "choice.loot",
                    dealt_count=dealt_cnt,
                    bump_seq=False,
                    encounter_title=enc_title,
                    encounter_desc=enc_desc,
                )
            elif mapped_state == "PedestalState":
                self._set_choice_context(
                    "pedestal",
                    "choice.pedestal" if enc_title else "choice.pedestal_generic",
                    label_params={"title": enc_title},
                    dealt_count=dealt_cnt,
                    bump_seq=False,
                    encounter_title=enc_title,
                    encounter_desc=enc_desc,
                )
            elif mapped_state == "EncounterState":
                cur_enc = self.current_encounter or {}
                if new_offered_skills and not new_items:
                    ckind = "skill_shop"
                    clabel = "choice.skill_shop" if enc_title else "choice.skill_shop_generic"
                elif new_items:
                    ckind = "item_shop"
                    clabel = "choice.item_shop" if enc_title else "choice.item_shop_generic"
                elif new_offered_encounters:
                    ckind = "event"
                    clabel = "choice.event" if enc_title else "choice.event_generic"
                elif cur_enc.get("is_skill_vendor"):
                    ckind = "skill_shop"
                    clabel = "choice.skill_shop" if enc_title else "choice.skill_shop_generic"
                elif cur_enc.get("is_shop"):
                    ckind = "item_shop"
                    clabel = "choice.item_shop" if enc_title else "choice.item_shop_generic"
                elif cur_enc.get("is_upgrade_or_enchant"):
                    ckind = "pedestal"
                    clabel = "choice.pedestal" if enc_title else "choice.pedestal_generic"
                else:
                    ckind = "encounter"
                    clabel = "choice.event" if enc_title else "choice.encounter_active"
                self._set_choice_context(
                    ckind,
                    clabel,
                    label_params={"title": enc_title},
                    dealt_count=dealt_cnt,
                    bump_seq=False,
                    encounter_title=enc_title,
                    encounter_desc=enc_desc,
                )
            else:
                self._set_choice_context("none", "", dealt_count=0, bump_seq=False)

        self.source = "mono"
        self.mono_active = True
        self.last_mono_snapshot_at = time.time()
        self.last_event_time = time.strftime("%H:%M:%S")
        return True

    @staticmethod
    def _empty_combat_totals() -> dict[str, int]:
        return {
            "damage": 0,
            "burn": 0,
            "poison": 0,
            "sandstorm": 0,
            "heal": 0,
            "regen": 0,
            "shield": 0,
            "joy": 0,
            "shield_absorbed": 0,
            "crits": 0,
            "haste": 0,
            "slow": 0,
            "freeze": 0,
            "rage": 0,
            "uses": 0,
            "total_damage": 0,
            "total_heal": 0,
        }

    def _build_combat_card_row(
        self,
        iid: str,
        stats: dict[str, Any],
        meta: dict[str, Any] | None,
    ) -> dict[str, Any]:
        meta = meta or {}
        tid = str(meta.get("template_id") or "").strip().lower()
        card_type = str(meta.get("type") or ("Skill" if iid.startswith("skl_") else "Item"))
        title = str(meta.get("title") or "")
        if not title and tid:
            if card_type == "Skill" or iid.startswith("skl_"):
                sk = self.gamedata.get_skill(tid)
                if sk:
                    title = sk.title
                    card_type = "Skill"
            if not title:
                it = self.gamedata.get_item(tid)
                if it:
                    title = it.title
                else:
                    sk = self.gamedata.get_skill(tid)
                    if sk:
                        title = sk.title
                        card_type = "Skill"
        dmg = int(stats.get("DamageDone") or 0)
        burn = int(stats.get("BurnAdded") or 0)
        poison = int(stats.get("PoisonAdded") or 0)
        heal = int(stats.get("HealAdded") or 0)
        regen = int(stats.get("RegenAdded") or 0)
        shield = int(stats.get("ShieldAdded") or 0)
        joy = int(stats.get("JoyAdded") or 0)
        haste = int(stats.get("HastedCardsCount") or 0)
        slow = int(stats.get("SlowedCardsCount") or 0)
        freeze = int(stats.get("FrozenCardsCount") or 0)
        rage = int(stats.get("RageAdded") or 0)
        uses = int(stats.get("UseCount") or 0)
        impact = dmg + burn + poison + heal + regen + shield + joy
        return {
            "instance_id": iid,
            "template_id": tid,
            "title": title or iid,
            "card_type": card_type,
            "tier": str(meta.get("tier") or ""),
            "enchantment": meta.get("enchantment") or "",
            "damage": dmg,
            "burn": burn,
            "poison": poison,
            "heal": heal,
            "regen": regen,
            "shield": shield,
            "joy": joy,
            "haste": haste,
            "slow": slow,
            "freeze": freeze,
            "rage": rage,
            "uses": uses,
            "impact": impact,
            "share_pct": 0.0,
        }

    def _apply_combat_context_update(self, raw: dict[str, Any]) -> bool:
        if not self.combat_history:
            return False
        msg_id = str(raw.get("message_id") or "").strip()
        target: dict[str, Any] | None = None
        if msg_id:
            for f in reversed(self.combat_history):
                if str(f.get("id") or "") == msg_id:
                    target = f
                    break
        if target is None:
            target = self.combat_history[-1]

        meta_by_iid: dict[str, dict[str, Any]] = {}
        for c in (raw.get("opponent_cards") or []) + (raw.get("player_cards") or []):
            if not isinstance(c, dict):
                continue
            iid = str(c.get("instance_id") or "")
            tid = str(c.get("template_id") or "").strip().lower()
            if iid and tid:
                meta_by_iid[iid] = {
                    "template_id": tid,
                    "type": str(c.get("type") or ("Skill" if iid.startswith("skl_") else "Item")),
                    "tier": str(c.get("tier") or ""),
                    "enchantment": c.get("enchantment") or "",
                }

        changed = False
        opp_hero = str(raw.get("opponent_hero") or "").strip()
        if opp_hero and not target.get("opponent_hero"):
            target["opponent_hero"] = opp_hero
            if target.get("combat_type") == "PVP":
                target["opponent_name"] = f"PvP · {opp_hero}"
            changed = True

        for list_key in ("opponent_cards", "player_cards"):
            for entry in target.get(list_key) or []:
                iid = str(entry.get("instance_id") or "")
                meta = meta_by_iid.get(iid)
                if not meta:
                    continue
                if entry.get("template_id") and entry.get("title") != iid:
                    continue
                tid = meta["template_id"]
                resolved_title = ""
                resolved_type = meta["type"]
                if resolved_type == "Skill" or iid.startswith("skl_"):
                    sk = self.gamedata.get_skill(tid)
                    if sk:
                        resolved_title = sk.title
                        resolved_type = "Skill"
                if not resolved_title:
                    it = self.gamedata.get_item(tid)
                    if it:
                        resolved_title = it.title
                    else:
                        sk = self.gamedata.get_skill(tid)
                        if sk:
                            resolved_title = sk.title
                            resolved_type = "Skill"
                entry["template_id"] = tid
                entry["card_type"] = resolved_type
                if resolved_title:
                    entry["title"] = resolved_title
                if meta["tier"]:
                    entry["tier"] = meta["tier"]
                if meta["enchantment"]:
                    entry["enchantment"] = meta["enchantment"]
                changed = True
        if changed:
            self._combat_version += 1
            self._combat_summary_cache = None
        return changed

    def apply_combat_sim(self, raw: dict[str, Any]) -> bool:
        """Record a finished/captured CombatSim simulation into combat_history."""
        if not isinstance(raw, dict):
            return False

        if raw.get("_context_update"):
            return self._apply_combat_context_update(raw)

        msg_id = str(raw.get("message_id") or "").strip()
        day = int(raw.get("day") or self.day or 1)
        hour = int(raw.get("hour") if raw.get("hour") is not None else (self.hour or 0))
        frames = int(raw.get("frames") or 0)
        dedupe_id = msg_id or f"combat:{day}:{hour}:{frames}:{raw.get('winner') or ''}:{len(raw.get('card_stats') or {})}"
        if dedupe_id in self._seen_combat_ids:
            return False
        self._seen_combat_ids.add(dedupe_id)

        player_meta: dict[str, dict[str, Any]] = {}
        for it in self.board + self.stash:
            if it.instance_id:
                card = self.gamedata.get_item(it.template_id)
                player_meta[it.instance_id] = {
                    "template_id": it.template_id,
                    "title": card.title if card else it.title,
                    "type": "Item",
                    "tier": it.tier,
                    "enchantment": it.enchantment,
                }
        for s in self.skills:
            iid = str(s.get("instance_id") or "")
            if iid:
                tid = str(s.get("template_id") or "")
                sk = self.gamedata.get_skill(tid) if tid else None
                player_meta[iid] = {
                    "template_id": tid,
                    "title": sk.title if sk else s.get("title", ""),
                    "type": "Skill",
                }
        for c in raw.get("player_cards") or []:
            if not isinstance(c, dict):
                continue
            iid = str(c.get("instance_id") or "")
            if iid:
                prev = player_meta.get(iid, {})
                player_meta[iid] = {
                    "template_id": c.get("template_id") or prev.get("template_id") or "",
                    "title": prev.get("title") or "",
                    "type": c.get("type") or prev.get("type") or "Item",
                    "tier": c.get("tier") or prev.get("tier") or "",
                    "enchantment": c.get("enchantment") or prev.get("enchantment") or "",
                }

        opp_meta: dict[str, dict[str, Any]] = {}
        for c in raw.get("opponent_cards") or []:
            if not isinstance(c, dict):
                continue
            iid = str(c.get("instance_id") or "")
            if iid:
                opp_meta[iid] = {
                    "template_id": c.get("template_id") or "",
                    "type": c.get("type") or "Item",
                    "tier": c.get("tier") or "",
                    "enchantment": c.get("enchantment") or "",
                }

        player_cards: list[dict[str, Any]] = []
        opponent_cards: list[dict[str, Any]] = []
        raw_card_stats = raw.get("card_stats") or {}
        for iid, stats in raw_card_stats.items():
            if not isinstance(stats, dict):
                continue
            iid_str = str(iid)
            is_player = iid_str in player_meta or (iid_str not in opp_meta and iid_str.startswith("skl_"))
            # Note: opponent skills also start with skl_; only default to player when in player_meta.
            if iid_str in opp_meta:
                row = self._build_combat_card_row(iid_str, stats, opp_meta.get(iid_str))
                opponent_cards.append(row)
            elif iid_str in player_meta:
                row = self._build_combat_card_row(iid_str, stats, player_meta.get(iid_str))
                player_cards.append(row)
            elif is_player:
                row = self._build_combat_card_row(iid_str, stats, None)
                player_cards.append(row)
            else:
                row = self._build_combat_card_row(iid_str, stats, None)
                opponent_cards.append(row)

        def _finalize_side(
            raw_tot: dict[str, Any], cards: list[dict[str, Any]]
        ) -> dict[str, int]:
            tot = self._empty_combat_totals()
            for k in ("damage", "burn", "poison", "sandstorm", "heal", "regen", "shield", "joy", "shield_absorbed", "crits"):
                tot[k] = int(raw_tot.get(k) or 0)
            if (tot["damage"] + tot["burn"] + tot["poison"] + tot["heal"] + tot["regen"] + tot["shield"]) == 0 and cards:
                tot["damage"] = sum(c["damage"] for c in cards)
                tot["burn"] = sum(c["burn"] for c in cards)
                tot["poison"] = sum(c["poison"] for c in cards)
                tot["heal"] = sum(c["heal"] for c in cards)
                tot["regen"] = sum(c["regen"] for c in cards)
                tot["shield"] = sum(c["shield"] for c in cards)
                tot["joy"] = sum(c["joy"] for c in cards)
            tot["haste"] = sum(c["haste"] for c in cards)
            tot["slow"] = sum(c["slow"] for c in cards)
            tot["freeze"] = sum(c["freeze"] for c in cards)
            tot["rage"] = sum(c["rage"] for c in cards)
            tot["uses"] = sum(c["uses"] for c in cards)
            tot["total_damage"] = tot["damage"] + tot["burn"] + tot["poison"] + tot["sandstorm"]
            tot["total_heal"] = tot["heal"] + tot["regen"]
            denom = max(1, sum(c["impact"] for c in cards))
            for c in cards:
                c["share_pct"] = round(100.0 * c["impact"] / denom, 1) if c["impact"] > 0 else 0.0
            cards.sort(key=lambda c: (-c["impact"], -c["uses"], c["title"]))
            return tot

        p_totals = _finalize_side(raw.get("player_totals") or {}, player_cards)
        o_totals = _finalize_side(raw.get("opponent_totals") or {}, opponent_cards)

        duration_s = float(raw.get("duration_s") or (round(frames / 20.0, 1) if frames else 0.0))
        eff_dur = max(0.5, duration_s)
        p_totals["dps"] = round(p_totals["total_damage"] / eff_dur, 1)
        o_totals["dps"] = round(o_totals["total_damage"] / eff_dur, 1)

        raw_type = str(raw.get("combat_type") or "").upper()
        if raw_type not in ("PVP", "PVE"):
            raw_type = "PVP" if self.phase == "PVPCombatState" else "PVE"

        opp_hero = str(raw.get("opponent_hero") or "").strip()
        enc_id = str(raw.get("encounter_id") or "").strip()
        enc_obj = self.gamedata.get_encounter(enc_id) if enc_id else None
        if raw_type == "PVP":
            opp_name = f"PvP · {opp_hero}" if opp_hero else "PvP Tegenstander"
        else:
            if enc_obj:
                opp_name = enc_obj.title
            elif self.current_encounter and self.current_encounter.get("title"):
                opp_name = str(self.current_encounter["title"])
            else:
                opp_name = "Monster-gevecht"

        winner = str(raw.get("winner") or "")
        won = winner == "Player"
        fight_index = len(self.combat_history) + 1
        captured_at = self._now()
        fight = {
            "id": dedupe_id,
            "index": fight_index,
            "day": day,
            "hour": hour,
            "combat_type": raw_type,
            "opponent_name": opp_name,
            "opponent_hero": opp_hero,
            "player_hero": str(raw.get("player_hero") or self.hero or ""),
            "winner": winner or ("Player" if won else "Opponent"),
            "won": won,
            "duration_s": round(duration_s, 1),
            "frames": frames,
            "sandstorm_s": raw.get("sandstorm_s"),
            "player_health_max": raw.get("player_health_max"),
            "opponent_health_max": raw.get("opponent_health_max"),
            "timestamp": str(raw.get("timestamp") or time.strftime("%H:%M:%S")),
            "player_totals": p_totals,
            "opponent_totals": o_totals,
            "player_cards": player_cards,
            "opponent_cards": opponent_cards,
            "timeline": list(raw.get("timeline") or []),
            # HOME-250: monotone capturetijd voor de tijd-fallback; interne velden
            # worden niet in de publieke payload gezet.
            "captured_at": captured_at,
            "_id_from_message": bool(msg_id),
            "_revealed": False,
            "_event_emitted": False,
        }
        self.combat_history.append(fight)
        if len(self.combat_history) > 50:
            self.combat_history = self.combat_history[-50:]

        if not self._should_hide_fight(fight, captured_at):
            fight["_revealed"] = True
            fight["_event_emitted"] = True
            self.add_event(self._combat_event_text(fight))
        self._combat_version += 1
        self._combat_summary_cache = None
        return True

    # --- HOME-250: uitslag verbergen tot het gevecht afgelopen is ---

    def _fight_deadline(self, fight: dict[str, Any]) -> float:
        captured_at = float(fight.get("captured_at") or 0.0)
        duration_s = float(fight.get("duration_s") or 0.0)
        return captured_at + duration_s + COMBAT_REVEAL_MARGIN_S

    def _state_day_hour_matches(self, fight: dict[str, Any]) -> bool:
        try:
            fight_day = int(fight["day"]) if fight.get("day") is not None else int(self.day)
            fight_hour = int(fight["hour"]) if fight.get("hour") is not None else int(self.hour)
            return fight_day == int(self.day) and fight_hour == int(self.hour)
        except (TypeError, ValueError):
            return False

    def _should_hide_fight(self, fight: dict[str, Any], now: float) -> bool:
        if not self.hide_combat_result:
            return False
        phase = self.phase or ""
        if phase in _COMBAT_PHASES:
            # Nog in hetzelfde gevecht (zelfde dag/uur).
            return self._state_day_hour_matches(fight)
        if phase in _COMBAT_ENDED_PHASES:
            # Fase is voorbij: gevecht is afgelopen.
            return False
        # Geen bruikbare fase-info (bv. alleen Player.log): tijd-fallback.
        return now < self._fight_deadline(fight)

    def _has_hidden_fights(self) -> bool:
        return any(not f.get("_revealed", True) for f in self.combat_history)

    def combat_hidden_ids(self) -> tuple[str, ...]:
        return tuple(
            str(f.get("id") or "")
            for f in self.combat_history
            if not f.get("_revealed", True)
        )

    def next_combat_reveal_deadline(self, now: float | None = None) -> float | None:
        """Vroegste tijd-fallback-deadline van verborgen gevechten, of ``None``."""
        if not self._has_hidden_fights():
            return None
        phase = self.phase or ""
        if phase in _COMBAT_PHASES or phase in _COMBAT_ENDED_PHASES:
            return None
        deadlines = [
            self._fight_deadline(f)
            for f in self.combat_history
            if not f.get("_revealed", True)
        ]
        return min(deadlines) if deadlines else None

    @staticmethod
    def _combat_event_text(fight: dict[str, Any]) -> str:
        totals = fight.get("player_totals") or {}
        res_lbl = tr("word.win") if fight.get("won") else tr("word.loss")
        return tr(
            "event.combat",
            day=fight.get("day"),
            opponent=fight.get("opponent_name"),
            result=res_lbl,
            damage=totals.get("total_damage", 0),
            dps=totals.get("dps", 0),
        )

    def _apply_pending_held_fields(self) -> None:
        if not self._pending_held_snapshot:
            return
        for field, value in self._pending_held_snapshot.items():
            setattr(self, field, value)
        self._pending_held_snapshot.clear()

    def refresh_combat_visibility(self, now: float | None = None) -> bool:
        """Onthul gevechten die afgelopen zijn; geeft ``True`` als er iets veranderde."""
        if not self._has_hidden_fights():
            return False
        now = self._now() if now is None else now
        changed = False
        for fight in self.combat_history:
            if fight.get("_revealed", True):
                continue
            if self._should_hide_fight(fight, now):
                continue
            fight["_revealed"] = True
            changed = True
            if not fight.get("_event_emitted", False):
                fight["_event_emitted"] = True
                self.add_event(self._combat_event_text(fight))
        if changed:
            if not self._has_hidden_fights():
                self._apply_pending_held_fields()
            self._combat_version += 1
            self._combat_summary_cache = None
        return changed

    def set_hide_combat_result(self, enabled: bool) -> bool:
        """Schakel de instelling om; uitzetten onthult verborgen gevechten meteen."""
        enabled = bool(enabled)
        if self.hide_combat_result == enabled:
            return False
        self.hide_combat_result = enabled
        if enabled:
            return False
        return self.refresh_combat_visibility()

    @staticmethod
    def _public_fight(fight: dict[str, Any]) -> dict[str, Any]:
        return {
            k: v
            for k, v in fight.items()
            if not k.startswith("_") and k != "captured_at"
        }

    @staticmethod
    def _hidden_fight_placeholder(fight: dict[str, Any]) -> dict[str, Any]:
        opponent = fight.get("opponent_name")
        fight_id = fight.get("id")
        if not fight.get("_id_from_message", True):
            # De fallback-id kan de winnaar bevatten; verberg die in de placeholder.
            fight_id = f"combat-hidden-{fight.get('index', 0)}"
        return {
            "id": fight_id,
            "day": fight.get("day"),
            "hour": fight.get("hour"),
            "opponent": opponent,
            "opponent_name": opponent,
            "combat_type": fight.get("combat_type"),
            "result_hidden": True,
        }

    def combat_summary(self) -> dict[str, Any]:
        self.refresh_combat_visibility()
        cache_key = (self._combat_version, self.combat_hidden_ids())
        if (
            self._combat_summary_cache is not None
            and self._combat_summary_cache[0] == cache_key
        ):
            return self._combat_summary_cache[1]

        public_history: list[dict[str, Any]] = []
        history: list[dict[str, Any]] = []
        for fight in self.combat_history:
            if fight.get("_revealed", True):
                public_history.append(self._public_fight(fight))
                history.append(fight)
            else:
                public_history.append(self._hidden_fight_placeholder(fight))
        latest = public_history[-1] if public_history else None
        fights = len(history)
        wins = sum(1 for f in history if f.get("won"))
        losses = fights - wins
        pvp_wins = sum(1 for f in history if f.get("combat_type") == "PVP" and f.get("won"))
        pvp_losses = sum(1 for f in history if f.get("combat_type") == "PVP" and not f.get("won"))
        pve_wins = sum(1 for f in history if f.get("combat_type") == "PVE" and f.get("won"))
        pve_losses = sum(1 for f in history if f.get("combat_type") == "PVE" and not f.get("won"))

        stat_keys = (
            "damage",
            "burn",
            "poison",
            "sandstorm",
            "heal",
            "regen",
            "shield",
            "joy",
            "shield_absorbed",
            "crits",
            "haste",
            "slow",
            "freeze",
            "rage",
            "uses",
            "total_damage",
            "total_heal",
        )
        agg = {k: sum(int((f.get("player_totals") or {}).get(k) or 0) for f in history) for k in stat_keys}
        total_dur = round(sum(float(f.get("duration_s") or 0.0) for f in history), 1)
        avg_dur = round(total_dur / fights, 1) if fights else 0.0
        avg_dps = round(agg["total_damage"] / max(0.5, total_dur), 1) if fights else 0.0
        best_dps = round(max((float((f.get("player_totals") or {}).get("dps") or 0.0) for f in history), default=0.0), 1)
        win_rate = round(100.0 * wins / fights, 1) if fights else 0.0

        card_agg: dict[str, dict[str, Any]] = {}
        for f in history:
            for c in f.get("player_cards") or []:
                key = str(c.get("template_id") or c.get("title") or c.get("instance_id"))
                entry = card_agg.get(key)
                if entry is None:
                    entry = {
                        "template_id": c.get("template_id") or "",
                        "title": c.get("title") or "",
                        "card_type": c.get("card_type") or "Item",
                        "fights": 0,
                        "damage": 0,
                        "burn": 0,
                        "poison": 0,
                        "heal": 0,
                        "regen": 0,
                        "shield": 0,
                        "uses": 0,
                        "impact": 0,
                    }
                    card_agg[key] = entry
                entry["fights"] += 1
                for ck in ("damage", "burn", "poison", "heal", "regen", "shield", "uses", "impact"):
                    entry[ck] += int(c.get(ck) or 0)
        top_cards = sorted(
            card_agg.values(),
            key=lambda x: (-x["impact"], -x["uses"], x["title"]),
        )[:10]

        match_stats = {
            "fights": fights,
            "wins": wins,
            "losses": losses,
            "pvp_wins": pvp_wins,
            "pvp_losses": pvp_losses,
            "pve_wins": pve_wins,
            "pve_losses": pve_losses,
            "win_rate_pct": win_rate,
            "total_duration_s": total_dur,
            "avg_duration_s": avg_dur,
            "avg_dps": avg_dps,
            "best_dps": best_dps,
            "top_cards": top_cards,
            **agg,
        }
        summary = {
            "version": self._combat_version,
            "latest": latest,
            "history": public_history,
            "match_stats": match_stats,
        }
        self._combat_summary_cache = (cache_key, summary)
        return summary

    def to_dict(self) -> dict[str, Any]:
        self.refresh_combat_visibility()
        skills_out: list[dict[str, Any]] = []
        for s in self.skills:
            tid = s.get("template_id") or ""
            sk = self.gamedata.get_skill(tid) if tid else None
            skills_out.append(
                {
                    "instance_id": s.get("instance_id", ""),
                    "template_id": tid,
                    "title": sk.title if sk else s.get("title", ""),
                    "tooltips": sk.tooltips if sk else [],
                    "resolved": sk is not None,
                }
            )
        return {
            "source": self.source,
            "log_active": self.log_active,
            "mono_active": self.mono_active,
            "last_mono_snapshot_at": self.last_mono_snapshot_at,
            "last_event_time": self.last_event_time,
            "hero": self.hero,
            "phase": self.phase,
            "day": self.day,
            "hour": self.hour,
            "level": self.level,
            "gold": self.gold,
            "health": self.health,
            "health_max": self.health_max,
            "prestige": self.prestige,
            "victories": self.victories,
            "defeats": self.defeats,
            "reroll_cost": self.reroll_cost,
            "rerolls_remaining": self.rerolls_remaining,
            "max_board_slots": self.effective_max_slots(),
            "manual_max_slots": self.manual_max_slots,
            "current_encounter": self.current_encounter,
            "positions_dirty": self.positions_dirty,
            "stash_open": self.stash_open,
            "detected_stash_items": list(self.detected_stash_items),
            "slot_effects": {str(k): v for k, v in sorted(self.slot_effects.items())},
            "board": [
                it.to_dict(self.gamedata.get_effective_item(it.template_id, it.enchantment))
                for it in self.board
            ],
            "stash": [
                it.to_dict(self.gamedata.get_effective_item(it.template_id, it.enchantment))
                for it in self.stash
            ],
            "skills": skills_out,
            "offered_items": list(self.offered_items),
            "offered_skills": list(self.offered_skills),
            "offered_encounters": list(self.offered_encounters),
            "choice_context": self._choice_context_out(),
            "recent_events": list(self.recent_events),
        }


class LogWatcher:
    """Watches Player.log asynchronously and replays Player-prev.log on demand."""

    def __init__(
        self,
        log_path: Path,
        state: RunState,
        on_change: Callable[[], Coroutine[Any, Any, None]] | None = None,
    ) -> None:
        self.log_path = log_path
        self.state = state
        self.on_change = on_change
        self._offset = 0
        self._running = False

    def load_file_snapshot(self, path: Path, source: str = "prev") -> int:
        if not path.exists():
            return 0
        text = path.read_text(encoding="utf-8", errors="ignore")
        lines = text.splitlines()
        self.state.reset_run(source=source, keep_hero=False)
        parsed = 0
        for line in lines:
            if self.state.process_line(line):
                parsed += 1
        return parsed

    def _poll_once(self) -> bool:
        if not self.log_path.exists():
            self.state.log_active = False
            return False
        size = self.log_path.stat().st_size
        self.state.log_active = size > 0
        if size == 0:
            self._offset = 0
            return False
        if size < self._offset:
            # File truncated/restarted by game launch
            self._offset = 0
            self.state.reset_run(source="live", keep_hero=False)

        if size == self._offset:
            return False

        # Coexistence guard: while Direct Memory capture is actively delivering
        # snapshots, keep our file offset up to date without letting Player.log
        # overwrite Mono's authoritative board/offers/sockets.
        if (
            self.state.mono_active
            and self.state.last_mono_snapshot_at > 0
            and (time.time() - self.state.last_mono_snapshot_at) < 15.0
        ):
            self._offset = size
            return False

        changed = False
        # Read bytes and only consume complete lines: the game may still be
        # writing the last line, which must be parsed whole on the next poll.
        with self.log_path.open("rb") as f:
            f.seek(self._offset)
            data = f.read()
        end = data.rfind(b"\n")
        if end < 0:
            return False
        complete = data[: end + 1]
        self._offset += len(complete)
        chunk = complete.decode("utf-8", errors="ignore")

        for line in chunk.splitlines():
            if self.state.process_line(line):
                changed = True
        if changed:
            self.state.source = "live"
        return changed

    async def watch_loop(self) -> None:
        self._running = True
        # Initial read if Player.log already has an active run
        if self.log_path.exists() and self.log_path.stat().st_size > 0:
            self._poll_once()
        while self._running:
            try:
                if self._poll_once() and self.on_change:
                    await self.on_change()
            except Exception as exc:
                logger.exception("LogWatcher poll error: %s", exc)
            await asyncio.sleep(0.4)

    def stop(self) -> None:
        self._running = False
