"""FastAPI backend, WebSocket hub, and lifecycle orchestration for Bazaar Helper."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import threading
import time
from contextlib import asynccontextmanager, contextmanager
from dataclasses import replace
from typing import Any, Callable

from fastapi import FastAPI, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from .best_choice import best_marks
from .builds_store import BuildsStore
from .combat_sim import CombatantSpec, from_run_state
from .config import (
    board_offset,
    BAZAAR_DATA_DIR,
    DATA_DIR,
    GAME_DATA_DB,
    HEALTH_LOG,
    ICONS_DIR,
    LAST_CAPTURE_PNG,
    PLAYER_LOG,
    PLAYER_PREV_LOG,
    STATIC_DIR,
    load_settings,
    save_settings,
)
from .diagnostics import HealthLog, HealthMonitor
from .gamedata import GameData
from .hotkeys import HotkeyListener
from .i18n import SUPPORTED_LANGUAGES, set_language, t, tr
from .icon_extractor import IconExtractor
from .meta_stats import MetaStatsError, MetaStatsStore
from .icon_worker import prefetch_in_subprocess
from .log_watcher import LogWatcher, RunState, min_slots_for_socket_span
from .mono_manager import MonoCaptureManager, is_frida_available, status_label
from .ocr_scanner import HoverScanController, OcrScanner, OcrWorker, list_monitors
from .plan import build_plan
from . import sim_eval
from .optimizer import (
    baseline_placement,
    build_purchase_plan,
    build_upgrade_advice,
    match_meta_builds,
    optimization_state_key,
    optimize_placement,
    recommend_encounters,
    recommend_offers,
    recommend_skills,
)
from .version import __version__, version_info
from .visual_matcher import VisualCardMatcher

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("bazaar_helper")


class OfferAddRequest(BaseModel):
    template_id: str | None = None
    title: str | None = None
    replace: bool = False
    offers: list[str] | None = None
    enchantment: str | None = None


class OwnedAddRequest(BaseModel):
    template_id: str
    section: str = "Player"
    tier: str | None = None
    enchantment: str | None = None


class OwnedPatchRequest(BaseModel):
    section: str | None = None
    tier: str | None = None
    enchantment: str | None = None


class HeroRequest(BaseModel):
    hero: str


class CaptureTargetRequest(BaseModel):
    target: str


class BoardSizeRequest(BaseModel):
    max_slots: int | None = None


class SlotEffectRequest(BaseModel):
    slot: int
    effect: str = ""


class StashViewRequest(BaseModel):
    open: bool


class SkillAddRequest(BaseModel):
    template_id: str | None = None
    title: str | None = None
    replace: bool = False


class EncounterAddRequest(BaseModel):
    template_id: str | None = None
    title: str | None = None
    replace: bool = False


class AutoScanRequest(BaseModel):
    enabled: bool


class MonoCaptureRequest(BaseModel):
    enabled: bool


class HideCombatResultRequest(BaseModel):
    enabled: bool


class LanguageRequest(BaseModel):
    language: str


_shutdown_callback: Callable[[], None] | None = None


def set_shutdown_callback(cb: Callable[[], None] | None) -> None:
    """Register an optional server shutdown hook (used by backend.overlay)."""
    global _shutdown_callback
    _shutdown_callback = cb


MAX_CANCEL_STREAK = 5  # daarna laat de herberekening zich niet meer cancelen (HOME-243)


class AppContext:
    def __init__(self) -> None:
        self.settings = load_settings()
        self.gamedata = GameData(GAME_DATA_DB)
        self.hide_combat_result: bool = bool(self.settings.get("hide_combat_result", True))
        self.state = RunState(self.gamedata, hide_combat_result=self.hide_combat_result)
        self.builds_store = BuildsStore(self.gamedata)
        self.meta_stats = MetaStatsStore()
        self.icon_extractor = IconExtractor(
            self.gamedata, BAZAAR_DATA_DIR, ICONS_DIR, extract_in_process=False
        )
        self.visual_matcher = VisualCardMatcher(
            self.gamedata,
            self.icon_extractor,
            DATA_DIR / "art_fingerprints_v3.json.gz",
        )
        self.ocr_worker = OcrWorker()
        self.scanner = OcrScanner(
            self.gamedata,
            self.ocr_worker,
            capture_target=str(self.settings.get("capture_target") or "primary"),
            visual_matcher=self.visual_matcher,
        )
        self.ws_clients: set[WebSocket] = set()
        self.log_watcher: LogWatcher | None = None
        self.mono_manager: MonoCaptureManager | None = None
        self.hover_ctrl: HoverScanController | None = None
        self.hotkeys: HotkeyListener | None = None
        self.auto_scan_choices: bool = bool(self.settings.get("auto_scan_choices", True))
        self.mono_capture_enabled: bool = bool(self.settings.get("mono_capture_enabled", True))
        self.markers_enabled: bool = bool(self.settings.get("markers_enabled", True))
        self.language: str = set_language(self.settings.get("language"))
        self._last_choice_seq: int = 0
        self._auto_scan_task: asyncio.Task[Any] | None = None
        self._broadcast_task: asyncio.Task[Any] | None = None
        self._broadcast_dirty: bool = False
        self._last_broadcast_ts: float = 0.0
        self._combat_reveal_timer: asyncio.TimerHandle | None = None
        self._bg_tasks: list[asyncio.Task[Any]] = []
        # Freeze-diagnose (HOME-174)
        self.health_log = HealthLog(HEALTH_LOG)
        self.health: HealthMonitor | None = None
        self._broadcasts_since_sample: int = 0
        self.last_payload_ms: float = 0.0
        self.last_payload_bytes: int = 0
        self._last_optimization: tuple[tuple[Any, ...], list[tuple[str, int]]] | None = None
        # Aanbevelingencache (HOME-186): ``_core`` = optimizer-werk, ``_recs`` = volledig blok.
        self._core: tuple[str, dict[str, Any]] | None = None
        self._recs: tuple[str, dict[str, Any]] | None = None
        # Snelle fase (HOME-241): heuristische recs zonder sim, tot de volledige klaar zijn.
        self._fast_recs: tuple[str, dict[str, Any]] | None = None
        self._recs_lock = threading.Lock()
        self._send_lock = asyncio.Lock()
        self._refresh_task: asyncio.Task[Any] | None = None
        self.last_fast_ms = 0.0
        # Timing per onderdeel van de laatste herberekening (HOME-242): alleen tijden en tellingen.
        self._parts: dict[str, float] = {}
        self.last_parts_ms: dict[str, dict[str, float]] = {"fast": {}, "full": {}}
        self.last_recompute_counts: dict[str, int] = {}
        self._wanted_key: str | None = None  # cachesleutel van de actuele state (HOME-237)
        self._cancel_streak = 0  # opeenvolgende cancels zonder afgeronde berekening (HOME-243)
        self._force_finish = False  # vangnet: berekening laten afmaken i.p.v. cancelen
        self.last_recompute_ms: float = 0.0

    def _player_combatant(self) -> CombatantSpec | None:
        """Player side for the win-chance sim; only built when a monster fight is offered."""
        if not self.state.board or not any(
            self.gamedata.get_monster(o.get("template_id", "")) for o in self.state.offered_encounters
        ):
            return None
        try:
            return from_run_state(self.state, self.gamedata)
        except Exception:  # noqa: BLE001 - de sim mag de payload nooit breken
            logger.exception("Kon speler-combatant niet opbouwen")
            return None

    def _recommendation_inputs(self) -> dict[str, Any]:
        """Kopie van alles waar de aanbevelingen van afhangen, met cachesleutels.

        De berekening draait in een thread en leest alleen deze kopie, zodat een
        snapshot die intussen binnenkomt het resultaat onder de sleutel niet vervuilt.
        """
        st = self.state
        st.refresh_combat_visibility()
        builds = self.builds_store.builds
        inp: dict[str, Any] = {
            "language": self.language,
            "hero": st.hero,
            "owned": [replace(o) for o in st.all_owned_items()],
            "max_slots": st.effective_max_slots(),
            "skills": st.active_skill_cards(),
            "slot_effects": dict(st.slot_effects),
            "offered_items": [dict(o) for o in st.offered_items],
            "offered_skills": [dict(o) for o in st.offered_skills],
            "offered_encounters": [dict(o) for o in st.offered_encounters],
            "day": st.day,
            "level": st.level,
            "gold": st.gold,
            "health": st.health_max or st.health,
            "phase": st.phase,
            "current_encounter": dict(st.current_encounter) if st.current_encounter else None,
            "choice_context": dict(st.choice_context),
            "reroll_cost": st.reroll_cost,
            "rerolls_remaining": st.rerolls_remaining,
            "stash_open": st.stash_open,
            "player": self._player_combatant(),
            "builds": builds,
            "combat_hidden": st.combat_hidden_ids(),
        }
        inp["core_key"] = repr(
            (
                inp["language"],
                inp["hero"],
                inp["owned"],
                inp["max_slots"],
                [sk.id for sk in inp["skills"]],
                sorted(inp["slot_effects"].items()),
                inp["offered_items"],
                inp["offered_skills"],
                (id(builds), len(builds), self.builds_store.fetched_at),
                self.meta_stats.fingerprint,  # een import geeft een herberekening (HOME-245)
                inp["day"],
                inp["health"],
            )
        )
        inp["key"] = repr(
            (
                inp["core_key"],
                inp["offered_encounters"],
                inp["day"],
                inp["phase"],
                inp["current_encounter"],
                # stabiele samenvatting; de CombatantSpec zelf bevatte functie-adressen (HOME-243)
                sim_eval.board_signature(inp["player"]) if inp["player"] is not None else None,
                inp["gold"],
                inp["level"],
                inp["choice_context"].get("kind"),
                inp["reroll_cost"],
                inp["rerolls_remaining"],
                inp["stash_open"],
                inp["combat_hidden"],
            )
        )
        return inp

    @contextmanager
    def _part(self, name: str):
        t0 = time.perf_counter()
        try:
            yield
        finally:
            self._parts[name] = self._parts.get(name, 0.0) + (time.perf_counter() - t0) * 1000.0

    def _compute_core(self, inp: dict[str, Any]) -> dict[str, Any]:
        """Het dure deel (``optimize_placement``): alleen bij gewijzigde items/skills/offers."""
        hero, owned, builds = inp["hero"], inp["owned"], inp["builds"]
        max_slots, skills, slot_effects = inp["max_slots"], inp["skills"], inp["slot_effects"]
        opt_key = optimization_state_key(
            owned, max_slots=max_slots, skills=skills, slot_effects=slot_effects
        )
        last_opt = self._last_optimization
        prev_proposal = (
            last_opt[1] if (last_opt is not None and last_opt[0] == opt_key) else None
        )
        with self._part("optimize_placement"):
            optimization = optimize_placement(
                owned,
                self.gamedata,
                builds=builds,
                max_slots=max_slots,
                skills=skills,
                slot_effects=slot_effects,
                previous_proposal=prev_proposal,
                day=inp["day"],
                health=inp["health"],
                hero=hero,
                meta_stats=self.meta_stats,
            )
        self._last_optimization = (
            opt_key,
            [
                (str(it["instance_id"]), int(it["slot_start"]))
                for it in optimization["recommended_board"]
                if it.get("instance_id")
            ],
        )
        with self._part("baseline"):
            baseline = (
                baseline_placement(
                    hero,
                    owned,
                    builds,
                    self.gamedata,
                    max_slots,
                    skills,
                    slot_effects,
                    day=inp["day"],
                    health=inp["health"],
                    meta_stats=self.meta_stats,
                )
                if inp["offered_items"] or inp["offered_skills"]
                else None
            )
        with self._part("matched_builds"):
            matched_builds = match_meta_builds(
                hero, owned, builds, limit=8, gamedata=self.gamedata, meta_stats=self.meta_stats
            )
        with self._part("offers"):
            offer_recs = recommend_offers(
                hero,
                owned,
                inp["offered_items"],
                builds,
                self.gamedata,
                max_slots=max_slots,
                skills=skills,
                slot_effects=slot_effects,
                baseline=baseline,
                day=inp["day"],
                health=inp["health"],
                meta_stats=self.meta_stats,
            )
        with self._part("skills"):
            skill_recs = recommend_skills(
                hero,
                owned,
                inp["offered_skills"],
                builds,
                self.gamedata,
                max_slots=max_slots,
                current_skills=skills,
                slot_effects=slot_effects,
                baseline=baseline,
                day=inp["day"],
                health=inp["health"],
                meta_stats=self.meta_stats,
            )
        return {
            "optimization": optimization,
            "matched_builds": matched_builds,
            "recommendations": offer_recs,
            "skill_recommendations": skill_recs,
            "_baseline": baseline,
        }

    def _fast_recommendations(self, inp: dict[str, Any]) -> None:
        """Snelle fase (HOME-241): recs zonder simulatie, cancelbaar; resultaat in ``_fast_recs``."""
        with self._recs_lock:
            if self._recs is not None and self._recs[0] == inp["key"]:
                return
            if self._fast_recs is not None and self._fast_recs[0] == inp["key"]:
                return
            key = inp["key"]
            sim_eval.set_cancel_check(lambda: not self._force_finish and self._wanted_key != key)
            sim_eval.set_skip_sim(True)
            try:
                sim_eval.raise_if_cancelled()
                self._recommendations_locked(inp, fast=True)
            finally:
                sim_eval.set_skip_sim(False)
                sim_eval.set_cancel_check(None)

    def _recommendations(self, inp: dict[str, Any], cancellable: bool = False) -> dict[str, Any]:
        """Aanbevelingen voor ``inp``, uit de cache als de invoer niet veranderd is.

        Met ``cancellable`` breekt de berekening af (``sim_eval.Cancelled``) zodra de state
        intussen een andere sleutel heeft (``_wanted_key``), zodat er meteen opnieuw begonnen
        kan worden i.p.v. een verouderd resultaat af te maken (HOME-237).
        """
        with self._recs_lock:
            cached = self._recs
            if cached is not None and cached[0] == inp["key"]:
                return cached[1]
            if cancellable:
                key = inp["key"]
                sim_eval.set_cancel_check(lambda: not self._force_finish and self._wanted_key != key)
                try:
                    sim_eval.raise_if_cancelled()
                    return self._recommendations_locked(inp)
                finally:
                    sim_eval.set_cancel_check(None)
            return self._recommendations_locked(inp)

    def _recommendations_locked(self, inp: dict[str, Any], fast: bool = False) -> dict[str, Any]:
        t0 = time.perf_counter()
        self._parts = {}
        set_language(inp["language"])
        if self._core is not None and self._core[0] == inp["core_key"]:
            core = self._core[1]
        elif fast:
            core = self._compute_core(inp)  # zonder sim: niet als volledige core bewaren
        else:
            self._core = (inp["core_key"], self._compute_core(inp))
            core = self._core[1]
        sim_eval.raise_if_cancelled()
        with self._part("encounters"):
            encounter_recommendations = recommend_encounters(
                inp["hero"],
                inp["owned"],
                inp["offered_encounters"],
                inp["builds"],
                self.gamedata,
                max_slots=inp["max_slots"],
                active_skills=inp["skills"],
                day=inp["day"],
                player=inp["player"],
                meta_stats=self.meta_stats,
            )
        sim_eval.raise_if_cancelled()
        empty = self._empty_recommendations() if fast else None
        # Snelle fase: aankoopplan en stappenplan (duur) volgen pas in de volledige pass.
        if fast:
            purchase_plan = empty["purchase_plan"]
        else:
            with self._part("purchase_plan"):
                purchase_plan = build_purchase_plan(
                    inp["hero"],
                    inp["owned"],
                    inp["offered_items"],
                    inp["builds"],
                    self.gamedata,
                    max_slots=inp["max_slots"],
                    skills=inp["skills"],
                    slot_effects=inp["slot_effects"],
                    baseline=core.get("_baseline"),
                    recommendations=core.get("recommendations") or [],
                    day=inp["day"],
                    gold=inp["gold"],
                    health=inp["health"],
                    meta_stats=self.meta_stats,
                )
        with self._part("upgrade_advice"):
            upgrade_advice = build_upgrade_advice(
                inp["hero"],
                inp["owned"],
                inp["builds"],
                self.gamedata,
                phase=inp["phase"],
                current_encounter=inp["current_encounter"],
                encounter_recommendations=encounter_recommendations,
                max_slots=inp["max_slots"],
                skills=inp["skills"],
                slot_effects=inp["slot_effects"],
            )
        recs = {
            **{k: v for k, v in core.items() if not k.startswith("_")},
            "encounter_recommendations": encounter_recommendations,
            "upgrade_advice": upgrade_advice,
            "purchase_plan": purchase_plan,
        }
        sim_eval.raise_if_cancelled()
        if fast:
            recs["plan"] = []
            self._fast_recs = (inp["key"], recs)
            self.last_fast_ms = (time.perf_counter() - t0) * 1000.0
            self._record_parts("fast", inp)
            return recs
        try:
            plan_state = {
                "hero": inp["hero"],
                "day": inp["day"],
                "level": inp["level"],
                "gold": inp["gold"],
                "health": inp["health"],
                "health_max": inp["health"],
                "max_board_slots": inp["max_slots"],
                "phase": inp["phase"],
                "board": [o for o in inp["owned"] if o.section == "Player"],
                "stash": [o for o in inp["owned"] if o.section != "Player"],
                "skills": inp["skills"],
                "slot_effects": inp["slot_effects"],
                "offered_items": inp["offered_items"],
                "offered_skills": inp["offered_skills"],
                "offered_encounters": inp["offered_encounters"],
                "current_encounter": inp["current_encounter"],
                "choice_context": inp["choice_context"],
                "reroll_cost": inp["reroll_cost"],
                "rerolls_remaining": inp["rerolls_remaining"],
                "stash_open": inp["stash_open"],
            }
            with self._part("plan"):
                recs["plan"] = build_plan(
                    plan_state, self.gamedata, recs, lang=inp["language"]
                )
        except Exception:  # noqa: BLE001 - het plan mag de payload nooit breken
            logger.exception("Kon stappenplan niet opbouwen")
            recs["plan"] = []
        self._recs = (inp["key"], recs)
        self._fast_recs = None
        self.last_recompute_ms = (time.perf_counter() - t0) * 1000.0
        self._record_parts("full", inp)
        return recs

    def _record_parts(self, phase: str, inp: dict[str, Any]) -> None:
        """Bewaar tijden per onderdeel (ms) en aantallen voor ``diag_counters`` (HOME-242)."""
        self.last_parts_ms[phase] = {k: round(v, 1) for k, v in self._parts.items()}
        owned = inp["owned"]
        self.last_recompute_counts = {
            "board": sum(1 for o in owned if o.section == "Player"),
            "stash": sum(1 for o in owned if o.section != "Player"),
            "offers": len(inp["offered_items"]),
            "offered_skills": len(inp["offered_skills"]),
            "day": int(inp["day"] or 0),
        }

    def _empty_recommendations(self) -> dict[str, Any]:
        """Plaatshouder zolang er nog niets berekend is (zelfde vorm)."""
        return {
            "optimization": optimize_placement(
                [], self.gamedata, max_slots=self.state.effective_max_slots()
            ),
            "matched_builds": [],
            "recommendations": [],
            "skill_recommendations": [],
            "encounter_recommendations": [],
            "upgrade_advice": {"active": False, "recommendations": []},
            "purchase_plan": {
                "gold": None,
                "steps": [],
                "total_cost": 0,
                "total_win_chance_delta": None,
                "final_win_chance": None,
                "sim_coverage": None,
                "basis": "sim",
                "reasons": [],
            },
            "plan": [],
        }

    def compute_payload(self) -> dict[str, Any]:
        """Volledige, actuele payload (blokkeert tot de aanbevelingen berekend zijn)."""
        return self._build_payload(self._recommendations(self._recommendation_inputs()))

    async def full_payload(self) -> dict[str, Any]:
        """Als ``compute_payload``, maar zonder de event loop te blokkeren."""
        recs = await asyncio.to_thread(self._recommendations, self._recommendation_inputs())
        return self._build_payload(recs)

    def _with_meta(self, entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Kopie van aangeboden items/skills met ``meta`` (bazaardb-statistiek) of ``None``."""
        hero = self.state.hero
        out: list[dict[str, Any]] = []
        for e in entries or []:
            tid = e.get("template_id") if isinstance(e, dict) else None
            out.append({**e, "meta": self.meta_stats.card_meta(hero, tid) if tid else None})
        return out

    def _build_payload(self, recs: dict[str, Any], sim_pending: bool = False) -> dict[str, Any]:
        set_language(self.language)
        self.state.refresh_combat_visibility()
        state_dict = self.state.to_dict()
        for key in ("offered_items", "offered_skills"):
            if isinstance(state_dict.get(key), list):
                state_dict[key] = self._with_meta(state_dict[key])
        return {
            "sim_pending": sim_pending,
            "language": self.language,
            "state": state_dict,
            "optimization": recs["optimization"],
            "recommendations": self._with_meta(recs["recommendations"]),
            "skill_recommendations": self._with_meta(recs["skill_recommendations"]),
            "encounter_recommendations": recs["encounter_recommendations"],
            "purchase_plan": recs.get("purchase_plan", {}),
            "plan": recs.get("plan", []),
            "upgrade_advice": recs["upgrade_advice"],
            "matched_builds": recs["matched_builds"],
            "combat": self.state.combat_summary(),
            "settings": {
                "hide_combat_result": self.hide_combat_result,
            },
            "hover_scan_active": bool(self.hover_ctrl and self.hover_ctrl.active),
            "builds_meta": self.builds_store.meta_info(),
            "meta_stats": self.meta_stats.info(),
            "ocr_debug": {
                "last_scan_info": self.scanner.last_scan_info,
                "raw_lines": self.scanner.last_raw_lines,
                "has_capture": LAST_CAPTURE_PNG.exists(),
            },
            "system": {
                "gamedata_loaded": self.gamedata.loaded,
                "items_count": len(self.gamedata.playable_items),
                "skills_count": len(self.gamedata.skills_by_id),
                "db_path": str(GAME_DATA_DB),
                "player_log_path": str(PLAYER_LOG),
                "prev_log_exists": PLAYER_PREV_LOG.exists(),
                "game_data_dir": str(BAZAAR_DATA_DIR) if BAZAAR_DATA_DIR else "",
                "capture_target": self.scanner.capture_target,
                "auto_scan_choices": self.auto_scan_choices,
                "mono_capture_enabled": self.mono_capture_enabled,
                "markers_enabled": self.markers_enabled,
                "hide_combat_result": self.hide_combat_result,
                "language": self.language,
                "mono": (
                    self.mono_manager.get_status()
                    if self.mono_manager is not None
                    else {
                        "enabled": False,
                        "frida_available": is_frida_available(),
                        "state": "disabled",
                        "level": "info",
                        "label": status_label("disabled")[1],
                        "detail": "",
                        "hooked_count": 0,
                        "snapshots_received": 0,
                        "last_snapshot_at": 0.0,
                        "updated_at": 0.0,
                        "is_live": False,
                    }
                ),
                "monitors": list_monitors(),
                "hotkeys": self.hotkeys.registered if self.hotkeys else {},
            },
        }

    def diag_counters(self) -> dict[str, Any]:
        """App-tellers voor de health-sample; reset de broadcast-teller."""
        n, self._broadcasts_since_sample = self._broadcasts_since_sample, 0
        mm = self.mono_manager
        return {
            "ws_clients": len(self.ws_clients),
            "combat_history": len(self.state.combat_history),
            "broadcasts": n,
            "payload_ms": round(self.last_payload_ms, 1),
            "payload_bytes": self.last_payload_bytes,
            "recompute_ms": round(self.last_recompute_ms, 1),
            "fast_ms": round(self.last_fast_ms, 1),
            "recompute_parts_ms": self.last_parts_ms,
            "recompute_counts": self.last_recompute_counts,
            "mono_state": mm.state if mm else "disabled",
            "mono_hooked": mm.hooked_count if mm else 0,
            "mono_live": bool(mm and mm.is_live()),
            "snapshots": mm.snapshots_received if mm else 0,
        }

    def is_mono_live(self) -> bool:
        return bool(self.mono_manager is not None and self.mono_manager.is_live())

    def schedule_broadcast(self, min_interval: float = 0.12) -> None:
        """Coalesce rapid snapshot bursts so WebSocket clients get the latest state."""
        if not self.ws_clients:
            return
        self._broadcast_dirty = True
        if self._broadcast_task is None or self._broadcast_task.done():
            self._broadcast_task = asyncio.create_task(
                self._run_coalesced_broadcast(min_interval)
            )

    async def _run_coalesced_broadcast(self, min_interval: float) -> None:
        try:
            while self._broadcast_dirty:
                elapsed = time.monotonic() - self._last_broadcast_ts
                if elapsed < min_interval:
                    await asyncio.sleep(min_interval - elapsed)
                self._broadcast_dirty = False
                await self.broadcast_state()
                self._last_broadcast_ts = time.monotonic()
        except asyncio.CancelledError:
            pass

    def _combat_reveal_timer_callback(self) -> None:
        self._combat_reveal_timer = None
        if self.state.refresh_combat_visibility():
            self.schedule_broadcast()
        self._schedule_combat_reveal_timer()

    def _schedule_combat_reveal_timer(self) -> None:
        """Lichte timer voor de tijd-fallback van verborgen gevechten (HOME-250)."""
        if self._combat_reveal_timer is not None:
            self._combat_reveal_timer.cancel()
            self._combat_reveal_timer = None
        deadline = self.state.next_combat_reveal_deadline()
        if deadline is None:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        delay = max(0.01, deadline - self.state.monotonic_now())
        self._combat_reveal_timer = loop.call_later(delay, self._combat_reveal_timer_callback)

    async def on_mono_snapshot(self, snap: dict[str, Any]) -> None:
        if self.state.apply_mono_snapshot(snap):
            if self._auto_scan_task and not self._auto_scan_task.done():
                self._auto_scan_task.cancel()
                self._auto_scan_task = None
            self._schedule_combat_reveal_timer()
            self.schedule_broadcast()

    async def on_mono_combat_sim(self, data: dict[str, Any]) -> None:
        if self.state.apply_combat_sim(data):
            self._schedule_combat_reveal_timer()
            self.schedule_broadcast()

    async def on_mono_status_change(self) -> None:
        if not self.is_mono_live():
            self.state.mono_active = False
        # Coalesced: never run several full optimizer passes in parallel.
        self.schedule_broadcast()

    async def on_log_change(self) -> None:
        self._schedule_combat_reveal_timer()
        self.schedule_broadcast()
        if not self.auto_scan_choices or self.state.source == "prev" or self.is_mono_live():
            return
        ctx_info = self.state.choice_context
        kind = str(ctx_info.get("kind") or "none")
        seq = int(ctx_info.get("seq") or 0)
        if kind == "none":
            if self._auto_scan_task and not self._auto_scan_task.done():
                self._auto_scan_task.cancel()
                self._auto_scan_task = None
            return
        if seq != self._last_choice_seq:
            self._last_choice_seq = seq
            if self._auto_scan_task and not self._auto_scan_task.done():
                self._auto_scan_task.cancel()
            self._auto_scan_task = asyncio.create_task(
                self._debounced_auto_scan(seq, kind)
            )

    async def _debounced_auto_scan(self, seq: int, kind: str) -> None:
        try:
            await asyncio.sleep(1.1)
            if not self.auto_scan_choices or self.state.source == "prev" or self.is_mono_live():
                return
            cur_ctx = self.state.choice_context
            if int(cur_ctx.get("seq") or 0) != seq or str(cur_ctx.get("kind") or "none") == "none":
                return
            await self.trigger_screen_scan(auto=True)
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            logger.debug("Auto-scan fout (%s): %s", kind, exc)

    async def broadcast_state(self) -> None:
        """Fase 1: push meteen de verse state met de laatst bekende aanbevelingen.

        Zijn die verouderd, dan rekent een achtergrondtaak ze opnieuw uit en volgt
        er een tweede push (fase 2).
        """
        if not self.ws_clients:
            return
        async with self._send_lock:
            t0 = time.perf_counter()
            inp = self._recommendation_inputs()
            self._wanted_key = inp["key"]
            cached = self._recs
            fast = self._fast_recs
            if cached is not None and cached[0] == inp["key"]:
                recs = cached[1]
            elif fast is not None and fast[0] == inp["key"]:
                recs = fast[1]  # snelle fase: opties zonder winstkansen
            else:
                recs = cached[1] if cached else self._empty_recommendations()
            pending = not (cached is not None and cached[0] == inp["key"])
            payload = await asyncio.to_thread(self._build_payload, recs, pending)
            self.last_payload_ms = (time.perf_counter() - t0) * 1000.0
            # Eén keer serialiseren (zelfde formaat als WebSocket.send_json) i.p.v. per client.
            text = json.dumps(payload, separators=(",", ":"), ensure_ascii=False)
            self.last_payload_bytes = len(text.encode("utf-8"))
            self._broadcasts_since_sample += 1
            dead: list[WebSocket] = []
            for ws in list(self.ws_clients):
                try:
                    await ws.send_text(text)
                except Exception:
                    dead.append(ws)
            for ws in dead:
                self.ws_clients.discard(ws)
        if cached is None or cached[0] != inp["key"]:
            self._start_refresh()

    def _start_refresh(self) -> None:
        # Hooguit één berekening tegelijk; de push erna ziet of de state alweer verder is.
        if self._refresh_task is None or self._refresh_task.done():
            self._refresh_task = asyncio.create_task(self._refresh_recommendations())

    async def _refresh_recommendations(self) -> None:
        inp = self._recommendation_inputs()
        self._wanted_key = inp["key"]
        if self._cancel_streak >= MAX_CANCEL_STREAK and not self._force_finish:
            self._force_finish = True
            logger.warning("Herberekening %d keer achter elkaar gecanceld; laat deze afmaken", self._cancel_streak)
            self.health_log.write(
                {"type": "warn", "code": "recompute_livelock", "cancels": self._cancel_streak}
            )
        try:
            if self._recs is None or self._recs[0] != inp["key"]:
                await asyncio.to_thread(self._fast_recommendations, inp)
                if self._fast_recs is not None and self._fast_recs[0] == inp["key"]:
                    await self.broadcast_state()  # opties meteen tonen; winstkansen volgen
            await asyncio.to_thread(self._recommendations, inp, True)
            self._cancel_streak = 0
        except sim_eval.Cancelled:
            self._cancel_streak += 1  # state is intussen veranderd: direct opnieuw met de actuele state
        except Exception:  # noqa: BLE001 - niet opnieuw pushen, anders blijft dit herhalen
            logger.exception("Kon aanbevelingen niet berekenen")
            return
        finally:
            self._force_finish = False
        self._refresh_task = None
        self.schedule_broadcast()

    async def trigger_screen_scan(self, auto: bool = False) -> list[dict[str, Any]]:
        owned_ids = set(self.state.owned_template_ids())
        choice_kind = str(self.state.choice_context.get("kind") or "auto")
        found = await asyncio.to_thread(
            self.scanner.scan_choices, self.state.hero, owned_ids, choice_kind
        )
        if found.get("mode") == "stash":
            was_open = self.state.stash_open
            self.state.stash_open = True
            stash_matches = list(found.get("stash_items") or [])
            self.state.detected_stash_items = stash_matches
            self.state.sync_stash_from_scan(stash_matches, replace=False)
            if not auto or not was_open:
                self.state.add_event(
                    tr("event.stash_open", count=len(stash_matches))
                )
            await self.broadcast_state()
            return []

        self.state.stash_open = False
        new_items = [
            {
                "template_id": m["template_id"],
                "title": m["title"],
                "enchantment": m.get("enchantment", ""),
                "source": m.get("source", "ocr"),
                "confidence": m["confidence"],
            }
            for m in found.get("items") or []
        ]
        new_skills = [
            {
                "template_id": m["template_id"],
                "title": m["title"],
                "source": m.get("source", "ocr_skill"),
                "confidence": m["confidence"],
            }
            for m in found.get("skills") or []
        ]
        new_encs = [
            {
                "template_id": m["template_id"],
                "title": m["title"],
                "source": m.get("source", "ocr_shop"),
                "confidence": m["confidence"],
            }
            for m in found.get("encounters") or []
        ]

        has_any = bool(new_items or new_skills or new_encs)
        if auto and not has_any:
            await self.broadcast_state()
            return []

        if has_any:
            self.state.set_offers(new_items)
            self.state.set_offered_skills(new_skills)
            self.state.set_offered_encounters(new_encs)
            parts = []
            if new_items:
                parts.append("Items: " + ", ".join(o["title"] for o in new_items))
            if new_skills:
                parts.append("Skills: " + ", ".join(s["title"] for s in new_skills))
            if new_encs:
                parts.append("Shops: " + ", ".join(e["title"] for e in new_encs))
            prefix = "[Auto-Scan]" if auto else "[Scan]"
            self.state.add_event(f"{prefix} {' | '.join(parts)}")
        else:
            self.state.add_event(tr("event.scan_none"))
        await self.broadcast_state()
        return new_items

    async def stash_watch_loop(self) -> None:
        non_stash_phases = {
            "PVPCombatState",
            "CombatState",
            "ReplayState",
            "EndRunDefeatState",
            "EndRunVictoryState",
        }
        try:
            while True:
                await asyncio.sleep(1.5)
                if (
                    not self.auto_scan_choices
                    or not self.state.log_active
                    or self.state.source == "prev"
                    or self.is_mono_live()
                    or self.state.phase in non_stash_phases
                ):
                    continue
                try:
                    opened = await asyncio.to_thread(self.scanner.check_stash_open_fast)
                except Exception:
                    continue
                if opened and not self.state.stash_open:
                    self.state.stash_open = True
                    owned_ids = set(self.state.owned_template_ids())
                    try:
                        stash_matches = await asyncio.to_thread(
                            self.scanner.scan_stash, self.state.hero, owned_ids
                        )
                    except Exception:
                        stash_matches = []
                    self.state.detected_stash_items = stash_matches
                    self.state.sync_stash_from_scan(stash_matches, replace=False)
                    self.state.add_event(
                        tr("event.auto_stash_opened", count=len(stash_matches))
                    )
                    await self.broadcast_state()
                elif not opened and self.state.stash_open:
                    self.state.stash_open = False
                    await self.broadcast_state()
                    ck = str(self.state.choice_context.get("kind") or "none")
                    has_cur = bool(
                        self.state.offered_items
                        or self.state.offered_skills
                        or self.state.offered_encounters
                    )
                    if ck not in ("", "none") and not has_cur:
                        await self.trigger_screen_scan(auto=True)
        except asyncio.CancelledError:
            pass

    async def _hover_tick(self) -> None:
        owned_ids = set(self.state.owned_template_ids())
        found = await asyncio.to_thread(
            self.scanner.scan_cursor_choices, self.state.hero, owned_ids
        )
        added = False
        for m in found.get("items") or []:
            if len(self.state.offered_items) >= 6:
                break
            if self.state.add_offer(
                m["template_id"],
                source="hover",
                confidence=m["confidence"],
                enchantment=m.get("enchantment", ""),
            ):
                self.state.add_event(f"[Hover-OCR] + {m['title']}")
                added = True
        for m in found.get("skills") or []:
            if len(self.state.offered_skills) >= 6:
                break
            if self.state.add_offered_skill(
                m["template_id"], source="hover_skill", confidence=m["confidence"]
            ):
                self.state.add_event(f"[Hover-Skill] + {m['title']}")
                added = True
        for m in found.get("encounters") or []:
            if len(self.state.offered_encounters) >= 6:
                break
            if self.state.add_offered_encounter(
                m["template_id"], source="hover_shop", confidence=m["confidence"]
            ):
                self.state.add_event(f"[Hover-Shop] + {m['title']}")
                added = True
        if added:
            await self.broadcast_state()

    async def toggle_hover_scan(self) -> bool:
        assert self.hover_ctrl is not None
        return await self.hover_ctrl.toggle()

    async def clear_offers(self) -> None:
        self.state.clear_offers()
        await self.broadcast_state()


ctx: AppContext | None = None


def get_ctx() -> AppContext:
    assert ctx is not None
    return ctx


@asynccontextmanager
async def lifespan(app: FastAPI):
    global ctx
    ctx = AppContext()
    ctx.builds_store.load_cache()
    ctx.meta_stats.load()
    ctx.ocr_worker.start()

    ctx.log_watcher = LogWatcher(
        PLAYER_LOG, ctx.state, on_change=ctx.on_log_change
    )
    ctx.hover_ctrl = HoverScanController(
        ctx.scanner,
        on_tick=ctx._hover_tick,
        on_status_change=ctx.broadcast_state,
    )

    loop = asyncio.get_running_loop()
    no_mono = os.environ.get("BAZAAR_NO_MONO", "").strip().lower() in ("1", "true", "yes")
    ctx.mono_manager = MonoCaptureManager(
        loop=loop,
        on_snapshot=ctx.on_mono_snapshot,
        on_status_change=ctx.on_mono_status_change,
        enabled=(ctx.mono_capture_enabled and not no_mono),
        on_combat_sim=ctx.on_mono_combat_sim,
        on_diag_event=ctx.health_log.event,
    )
    ctx.health = HealthMonitor(
        ctx.health_log,
        app_counters=ctx.diag_counters,
        worker_pid=lambda: ctx.mono_manager.worker_pid if ctx.mono_manager else None,
    )
    ctx.health.start(version=__version__)
    if not no_mono:
        await ctx.mono_manager.start()

    ctx.hotkeys = HotkeyListener(
        loop,
        {
            "scan": ctx.trigger_screen_scan,
            "hover_toggle": ctx.toggle_hover_scan,
            "clear_offers": ctx.clear_offers,
        },
    )
    ctx.hotkeys.start()

    ctx._bg_tasks.append(asyncio.create_task(ctx.log_watcher.watch_loop()))
    ctx._bg_tasks.append(asyncio.create_task(ctx.stash_watch_loop()))
    art_task = asyncio.create_task(
        prefetch_in_subprocess(ctx.icon_extractor, ctx.visual_matcher)
    )
    if ctx.builds_store.is_cache_stale():

        async def _refresh_and_push() -> None:
            await ctx.builds_store.refresh()
            await ctx.broadcast_state()

        ctx._bg_tasks.append(asyncio.create_task(_refresh_and_push()))

    yield

    if ctx.health:
        await ctx.health.stop()
    if ctx.mono_manager:
        await ctx.mono_manager.stop()
    if ctx.log_watcher:
        ctx.log_watcher.stop()
    if ctx.hover_ctrl:
        await ctx.hover_ctrl.stop()
    if ctx.hotkeys:
        ctx.hotkeys.stop()
    if ctx._broadcast_task and not ctx._broadcast_task.done():
        ctx._broadcast_task.cancel()
    if ctx._combat_reveal_timer is not None:
        ctx._combat_reveal_timer.cancel()
        ctx._combat_reveal_timer = None
    if ctx._refresh_task and not ctx._refresh_task.done():
        ctx._refresh_task.cancel()
    for t in ctx._bg_tasks:
        t.cancel()
    # Wachten, zodat de icoon-worker echt gestopt is voor de loop sluit
    art_task.cancel()
    await asyncio.gather(art_task, return_exceptions=True)
    ctx.ocr_worker.stop()


app = FastAPI(title="Bazaar Helper", lifespan=lifespan)

if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/")
async def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html", headers={"Cache-Control": "no-store"})


@app.get("/overlay")
async def overlay_page() -> FileResponse:
    return FileResponse(STATIC_DIR / "overlay.html", headers={"Cache-Control": "no-store"})


@app.get("/api/state")
async def api_state() -> dict[str, Any]:
    return await get_ctx().full_payload()


@app.get("/api/version")
async def api_version(
    lang: str | None = Query(default=None),
    limit: int | None = Query(default=None, ge=1),
) -> dict[str, Any]:
    """Versie, buildnummer en changelog ("Wat is er nieuw")."""
    language = (lang or (ctx.language if ctx is not None else "") or "nl").strip().lower()
    if language not in SUPPORTED_LANGUAGES:
        language = "nl"
    return version_info(language, limit)


@app.get("/api/combat-log")
async def api_combat_log() -> dict[str, Any]:
    return get_ctx().state.combat_summary()


@app.get("/api/cards/search")
async def api_cards_search(
    q: str = Query(default=""),
    hero: str = Query(default=""),
    limit: int = Query(default=15, ge=1, le=50),
) -> list[dict[str, Any]]:
    return get_ctx().gamedata.search_items(q, hero=hero or None, limit=limit)


@app.post("/api/scan")
async def api_scan() -> dict[str, Any]:
    offers = await get_ctx().trigger_screen_scan()
    return {"offers": offers, "payload": await get_ctx().full_payload()}


@app.post("/api/hover-scan/toggle")
async def api_hover_toggle() -> dict[str, Any]:
    active = await get_ctx().toggle_hover_scan()
    return {"active": active}


@app.get("/api/last-capture.png")
async def api_last_capture():
    if not LAST_CAPTURE_PNG.exists():
        raise HTTPException(status_code=404, detail=tr("error.no_screenshot"))
    return FileResponse(
        LAST_CAPTURE_PNG,
        media_type="image/png",
        headers={"Cache-Control": "no-store"},
    )


def _fallback_cache_control(c: AppContext) -> str:
    # Tijdens de pre-extractie komt het echte icoon nog: niet laten cachen
    return "no-store" if c.icon_extractor.prefetching else "public, max-age=3600"


@app.get("/api/icons/{template_id}")
async def api_item_icon(template_id: str):
    c = get_ctx()
    card = c.gamedata.get_item(template_id)
    if not card:
        raise HTTPException(status_code=404, detail=tr("error.item_not_found"))
    icon_path = await asyncio.to_thread(c.icon_extractor.get_or_extract_icon, card)
    if icon_path and icon_path.exists():
        return FileResponse(
            icon_path,
            media_type="image/webp",
            headers={"Cache-Control": "public, max-age=604800"},
        )
    return Response(
        content=c.icon_extractor.fallback_svg(card),
        media_type="image/svg+xml",
        headers={"Cache-Control": _fallback_cache_control(c)},
    )


@app.get("/api/skill-icons/{skill_id}")
async def api_skill_icon(skill_id: str):
    c = get_ctx()
    sk = c.gamedata.get_skill(skill_id)
    if not sk:
        raise HTTPException(status_code=404, detail=tr("error.skill_not_found"))
    icon_path = await asyncio.to_thread(c.icon_extractor.get_or_extract_skill_icon, sk)
    if icon_path and icon_path.exists():
        return FileResponse(
            icon_path,
            media_type="image/webp",
            headers={"Cache-Control": "public, max-age=604800"},
        )
    return Response(
        content=c.icon_extractor.fallback_skill_svg(sk),
        media_type="image/svg+xml",
        headers={"Cache-Control": _fallback_cache_control(c)},
    )


@app.get("/api/encounters/search")
async def api_encounters_search(
    q: str = Query(default=""),
    limit: int = Query(default=15, ge=1, le=50),
) -> list[dict[str, Any]]:
    return get_ctx().gamedata.search_encounters(q, limit=limit)


@app.get("/api/choices/search")
async def api_choices_search(
    q: str = Query(default=""),
    hero: str = Query(default=""),
    limit: int = Query(default=15, ge=1, le=50),
) -> list[dict[str, Any]]:
    c = get_ctx()
    per_kind = max(3, (limit + 2) // 3)
    items = [
        {"kind": "item", "subtitle": f"{it.get('size', '')} · {', '.join(it.get('tags') or [])}", **it}
        for it in c.gamedata.search_items(q, hero=hero or None, limit=per_kind)
    ]
    skills = [
        {"kind": "skill", "subtitle": f"Skill ({sk.get('starting_tier', 'Bronze')}) · {((sk.get('tooltips') or [''])[0])[:45]}", **sk}
        for sk in c.gamedata.search_skills(q, hero=hero or None, limit=per_kind)
    ]
    encs = [
        {"kind": "encounter", "subtitle": enc.get("description") or "Shop / Encounter", **enc}
        for enc in c.gamedata.search_encounters(q, limit=per_kind)
    ]
    merged: list[dict[str, Any]] = []
    ql = q.strip().lower()
    for row in items + skills + encs:
        tl = str(row.get("title") or "").lower()
        score = (100 if tl == ql else (60 if ql and tl.startswith(ql) else 30)) if ql else 10
        merged.append((score, row))
    merged.sort(key=lambda pair: (-pair[0], str(pair[1].get("title") or "")))
    return [pair[1] for pair in merged[:limit]]


@app.post("/api/settings/auto-scan")
async def api_set_auto_scan(body: AutoScanRequest) -> dict[str, Any]:
    c = get_ctx()
    c.auto_scan_choices = bool(body.enabled)
    c.settings["auto_scan_choices"] = c.auto_scan_choices
    save_settings(c.settings)
    await c.broadcast_state()
    return await c.full_payload()


@app.post("/api/settings/mono-capture")
async def api_set_mono_capture(body: MonoCaptureRequest) -> dict[str, Any]:
    c = get_ctx()
    c.mono_capture_enabled = bool(body.enabled)
    c.settings["mono_capture_enabled"] = c.mono_capture_enabled
    save_settings(c.settings)
    no_mono = os.environ.get("BAZAAR_NO_MONO", "").strip().lower() in ("1", "true", "yes")
    if c.mono_manager is not None:
        if no_mono:
            c.mono_manager.enabled = c.mono_capture_enabled
            if not c.mono_capture_enabled:
                c.state.mono_active = False
        else:
            await c.mono_manager.set_enabled(c.mono_capture_enabled)
    await c.broadcast_state()
    return await c.full_payload()


@app.post("/api/settings/markers")
async def api_set_markers(body: AutoScanRequest) -> dict[str, Any]:
    c = get_ctx()
    c.markers_enabled = bool(body.enabled)
    c.settings["markers_enabled"] = c.markers_enabled
    save_settings(c.settings)
    await c.broadcast_state()
    return await c.full_payload()


@app.post("/api/settings/hide-combat-result")
async def api_set_hide_combat_result(body: HideCombatResultRequest) -> dict[str, Any]:
    c = get_ctx()
    c.hide_combat_result = bool(body.enabled)
    c.settings["hide_combat_result"] = c.hide_combat_result
    save_settings(c.settings)
    c.state.set_hide_combat_result(c.hide_combat_result)
    c._schedule_combat_reveal_timer()
    await c.broadcast_state()
    return await c.full_payload()


@app.get("/api/best")
async def api_best() -> dict[str, Any]:
    """Markeringen voor de spellaag, op basis van de laatst berekende aanbevelingen."""
    c = get_ctx()
    cached = c._recs
    if not c.markers_enabled or cached is None:
        return {"frames": [], "banner": []}
    set_language(c.language)
    return best_marks(c.state.to_dict(), cached[1])


@app.post("/api/settings/language")
async def api_set_language(body: LanguageRequest) -> dict[str, Any]:
    c = get_ctx()
    lang = body.language.strip().lower()
    if lang not in SUPPORTED_LANGUAGES:
        raise HTTPException(
            status_code=400,
            detail=t("error.invalid_language", c.language, language=body.language),
        )
    c.language = set_language(lang)
    c.settings["language"] = lang
    save_settings(c.settings)
    await c.broadcast_state()
    return await c.full_payload()


@app.post("/api/control/shutdown")
async def api_control_shutdown() -> dict[str, Any]:
    if _shutdown_callback is not None:
        _shutdown_callback()
        return {"ok": True}

    async def _graceful_exit() -> None:
        await asyncio.sleep(0.15)
        try:
            c = ctx
            if c is not None:
                if c.mono_manager:
                    await c.mono_manager.stop()
                if c.log_watcher:
                    c.log_watcher.stop()
                if c.hover_ctrl:
                    await c.hover_ctrl.stop()
                if c.hotkeys:
                    c.hotkeys.stop()
                c.ocr_worker.stop()
        except Exception:
            pass
        os._exit(0)

    asyncio.create_task(_graceful_exit())
    return {"ok": True}


@app.post("/api/settings/capture-target")
async def api_set_capture_target(body: CaptureTargetRequest) -> dict[str, Any]:
    c = get_ctx()
    target = (body.target or "auto").strip()
    c.scanner.capture_target = target
    c.settings["capture_target"] = target
    save_settings(c.settings)
    await c.broadcast_state()
    return await c.full_payload()


@app.post("/api/offers")
async def api_add_offer(body: OfferAddRequest) -> dict[str, Any]:
    c = get_ctx()
    if body.offers is not None:
        new_list: list[dict[str, Any]] = []
        for tid in body.offers:
            card = c.gamedata.get_item(tid) or c.gamedata.get_item_by_title(tid)
            if card:
                new_list.append(
                    {
                        "template_id": card.id,
                        "title": card.title,
                        "source": "manual",
                        "confidence": 100.0,
                    }
                )
        c.state.set_offers(new_list)
    else:
        card = None
        if body.template_id:
            card = c.gamedata.get_item(body.template_id)
        elif body.title:
            card = c.gamedata.get_item_by_title(body.title)
        if not card:
            raise HTTPException(status_code=404, detail=tr("error.item_not_found"))
        if body.replace:
            c.state.clear_offers()
        c.state.add_offer(
            card.id,
            source="manual",
            confidence=100.0,
            enchantment=body.enchantment or "",
        )
    await c.broadcast_state()
    return await c.full_payload()


@app.delete("/api/offers")
async def api_clear_offers() -> dict[str, Any]:
    c = get_ctx()
    c.state.clear_offers()
    await c.broadcast_state()
    return await c.full_payload()


@app.delete("/api/offers/{template_id}")
async def api_remove_offer(template_id: str) -> dict[str, Any]:
    c = get_ctx()
    c.state.remove_offer(template_id)
    await c.broadcast_state()
    return await c.full_payload()


@app.post("/api/offers/{template_id}/buy")
async def api_buy_offer(template_id: str) -> dict[str, Any]:
    c = get_ctx()
    used_slots = sum(it.slots for it in c.state.board)
    card = c.gamedata.get_item(template_id)
    if not card:
        raise HTTPException(status_code=404, detail=tr("error.item_not_found"))
    section = "Player" if used_slots + card.slots <= c.state.effective_max_slots() else "Storage"
    offer_ench = ""
    for o in c.state.offered_items:
        if o.get("template_id") == template_id:
            offer_ench = o.get("enchantment") or ""
            break
    c.state.add_manual_item(template_id, section=section, enchantment=offer_ench)
    c.state.remove_offer(template_id)
    await c.broadcast_state()
    return await c.full_payload()


@app.post("/api/owned")
async def api_add_owned(body: OwnedAddRequest) -> dict[str, Any]:
    c = get_ctx()
    item = c.state.add_manual_item(
        body.template_id,
        section=body.section,
        tier=body.tier,
        enchantment=body.enchantment or "",
    )
    if not item:
        raise HTTPException(status_code=404, detail=tr("error.item_not_found"))
    await c.broadcast_state()
    return await c.full_payload()


@app.patch("/api/owned/{instance_id}")
async def api_patch_owned(instance_id: str, body: OwnedPatchRequest) -> dict[str, Any]:
    c = get_ctx()
    if not c.state.update_owned_item(
        instance_id,
        section=body.section,
        tier=body.tier,
        enchantment=body.enchantment,
    ):
        raise HTTPException(status_code=404, detail=tr("error.owned_item_not_found"))
    await c.broadcast_state()
    return await c.full_payload()


@app.delete("/api/owned/{instance_id}")
async def api_delete_owned(instance_id: str) -> dict[str, Any]:
    c = get_ctx()
    c.state.remove_owned_item(instance_id)
    await c.broadcast_state()
    return await c.full_payload()


@app.get("/api/skills/search")
async def api_skills_search(
    q: str = Query(default=""),
    hero: str = Query(default=""),
    limit: int = Query(default=15, ge=1, le=50),
) -> list[dict[str, Any]]:
    return get_ctx().gamedata.search_skills(q, hero=hero or None, limit=limit)


@app.post("/api/skills")
async def api_add_skill(body: SkillAddRequest) -> dict[str, Any]:
    c = get_ctx()
    sk = None
    if body.template_id:
        sk = c.gamedata.get_skill(body.template_id)
    elif body.title:
        sk = c.gamedata.get_skill_by_title(body.title)
    if not sk:
        raise HTTPException(status_code=404, detail=tr("error.skill_not_found"))
    c.state.add_manual_skill(sk.id)
    await c.broadcast_state()
    return await c.full_payload()


@app.delete("/api/skills/{skill_id}")
async def api_delete_skill(skill_id: str) -> dict[str, Any]:
    c = get_ctx()
    c.state.remove_skill(skill_id)
    await c.broadcast_state()
    return await c.full_payload()


@app.post("/api/offered-skills")
async def api_add_offered_skill(body: SkillAddRequest) -> dict[str, Any]:
    c = get_ctx()
    sk = None
    if body.template_id:
        sk = c.gamedata.get_skill(body.template_id)
    elif body.title:
        sk = c.gamedata.get_skill_by_title(body.title)
    if not sk:
        raise HTTPException(status_code=404, detail=tr("error.skill_not_found"))
    if body.replace:
        c.state.clear_offered_skills()
    c.state.add_offered_skill(sk.id, source="manual", confidence=100.0)
    await c.broadcast_state()
    return await c.full_payload()


@app.delete("/api/offered-skills/{skill_id}")
async def api_remove_offered_skill(skill_id: str) -> dict[str, Any]:
    c = get_ctx()
    c.state.remove_offered_skill(skill_id)
    await c.broadcast_state()
    return await c.full_payload()


@app.post("/api/offered-skills/{skill_id}/pick")
async def api_pick_offered_skill(skill_id: str) -> dict[str, Any]:
    c = get_ctx()
    sk = c.gamedata.get_skill(skill_id)
    if not sk:
        raise HTTPException(status_code=404, detail=tr("error.skill_not_found"))
    c.state.add_manual_skill(sk.id)
    c.state.remove_offered_skill(sk.id)
    await c.broadcast_state()
    return await c.full_payload()


@app.post("/api/offered-encounters")
async def api_add_offered_encounter(body: EncounterAddRequest) -> dict[str, Any]:
    c = get_ctx()
    enc = None
    if body.template_id:
        enc = c.gamedata.get_encounter(body.template_id)
    elif body.title:
        enc = c.gamedata.get_encounter_by_title(body.title)
    if not enc:
        raise HTTPException(status_code=404, detail=tr("error.encounter_not_found"))
    if body.replace:
        c.state.clear_offered_encounters()
    c.state.add_offered_encounter(enc.id, source="manual", confidence=100.0)
    await c.broadcast_state()
    return await c.full_payload()


@app.delete("/api/offered-encounters/{encounter_id}")
async def api_remove_offered_encounter(encounter_id: str) -> dict[str, Any]:
    c = get_ctx()
    c.state.remove_offered_encounter(encounter_id)
    await c.broadcast_state()
    return await c.full_payload()


@app.post("/api/hero")
async def api_set_hero(body: HeroRequest) -> dict[str, Any]:
    c = get_ctx()
    c.state.hero = body.hero.strip()
    await c.broadcast_state()
    return await c.full_payload()


@app.post("/api/load-prev-log")
async def api_load_prev_log() -> dict[str, Any]:
    c = get_ctx()
    if not PLAYER_PREV_LOG.exists():
        raise HTTPException(status_code=404, detail=tr("error.prev_log_not_found"))
    assert c.log_watcher is not None
    c.log_watcher.load_file_snapshot(PLAYER_PREV_LOG, source="prev")
    await c.broadcast_state()
    return await c.full_payload()


@app.post("/api/reset-run")
async def api_reset_run() -> dict[str, Any]:
    c = get_ctx()
    c.state.reset_run(source="manual", keep_hero=True)
    c.state.add_event(tr("event.manual_board_cleared"))
    await c.broadcast_state()
    return await c.full_payload()


@app.post("/api/optimize-board")
async def api_optimize_board() -> dict[str, Any]:
    c = get_ctx()
    payload = await c.full_payload()
    await c.broadcast_state()
    return payload


@app.post("/api/apply-optimization")
async def api_apply_optimization() -> dict[str, Any]:
    c = get_ctx()
    payload = await c.full_payload()
    opt = payload.get("optimization") or {}
    rec_board = opt.get("recommended_board") or []
    board_ids = [
        it["instance_id"]
        for it in rec_board
        if it.get("instance_id")
    ]
    # Optimizer-slots zijn relatief; het bord in RunState gebruikt absolute sockets (HOME-226).
    offset = board_offset(c.state.effective_max_slots())
    board_slots = [
        offset + int(it.get("slot_start", 0))
        for it in rec_board
        if it.get("instance_id")
    ]
    stash_ids = [
        it["instance_id"]
        for it in (opt.get("recommended_stash") or [])
        if it.get("instance_id")
    ]
    c.state.apply_recommended_layout(board_ids, stash_ids, board_slots=board_slots)
    await c.broadcast_state()
    return await c.full_payload()


@app.post("/api/slot-effects")
async def api_set_slot_effect(body: SlotEffectRequest) -> dict[str, Any]:
    c = get_ctx()
    if not c.state.set_slot_effect(body.slot, body.effect):
        raise HTTPException(status_code=400, detail=tr("error.invalid_slot"))
    await c.broadcast_state()
    return await c.full_payload()


@app.post("/api/stash-view")
async def api_stash_view(body: StashViewRequest) -> dict[str, Any]:
    c = get_ctx()
    c.state.stash_open = bool(body.open)
    await c.broadcast_state()
    return await c.full_payload()


@app.post("/api/sync-stash")
async def api_sync_stash() -> dict[str, Any]:
    c = get_ctx()
    owned_ids = set(c.state.owned_template_ids())
    matches = await asyncio.to_thread(
        c.scanner.scan_stash, c.state.hero, owned_ids
    )
    c.state.detected_stash_items = matches
    if matches:
        c.state.sync_stash_from_scan(matches, replace=True)
    else:
        c.state.add_event(tr("event.stash_sync_none"))
    await c.broadcast_state()
    return await c.full_payload()


@app.post("/api/sync-board")
async def api_sync_board() -> dict[str, Any]:
    c = get_ctx()
    owned_ids = set(c.state.owned_template_ids())
    matches = await asyncio.to_thread(c.scanner.scan_board, c.state.hero, owned_ids)
    if not matches:
        c.state.add_event(tr("event.board_sync_none"))
        await c.broadcast_state()
        return await c.full_payload()

    # Preserve existing instance IDs & tiers by template_id where owned
    pool_by_tid: dict[str, list[Any]] = {}
    for item in c.state.all_owned_items():
        pool_by_tid.setdefault(item.template_id, []).append(item)

    new_board = []
    used_ids: set[str] = set()
    for sock_idx, m in enumerate(matches):
        tid = m["template_id"]
        existing_list = pool_by_tid.get(tid) or []
        if existing_list:
            owned = existing_list.pop(0)
            owned.section = "Player"
            owned.socket = int(m.get("slot_start", sock_idx))
            new_board.append(owned)
            used_ids.add(owned.instance_id)
        else:
            card = c.gamedata.get_item(tid)
            if card:
                added = c.state.add_manual_item(tid, section="Player")
                if added:
                    c.state.board.remove(added)
                    added.socket = int(m.get("slot_start", sock_idx))
                    new_board.append(added)
                    used_ids.add(added.instance_id)

    new_stash = []
    for sock_idx, item in enumerate(c.state.all_owned_items()):
        if item.instance_id not in used_ids:
            item.section = "Storage"
            item.socket = sock_idx
            new_stash.append(item)

    inferred = max(
        (
            min_slots_for_socket_span(int(m.get("slot_start", 3)), int(m.get("slots", 1)))
            for m in matches
        ),
        default=4,
    )
    c.state.max_board_slots = max(c.state.max_board_slots, inferred)
    c.state.board = new_board
    c.state.stash = new_stash
    c.state.positions_dirty = False
    c.state.add_event(
        tr("event.board_synced", count=len(new_board), slots=c.state.effective_max_slots())
    )
    await c.broadcast_state()
    return await c.full_payload()


@app.post("/api/board-size")
async def api_set_board_size(body: BoardSizeRequest) -> dict[str, Any]:
    c = get_ctx()
    val = body.max_slots if body.max_slots in (4, 6, 8, 10) else None
    c.state.set_manual_max_slots(val)
    await c.broadcast_state()
    return await c.full_payload()


@app.post("/api/builds/refresh")
async def api_refresh_builds() -> JSONResponse:
    c = get_ctx()
    res = await c.builds_store.refresh()
    await c.broadcast_state()
    return JSONResponse(res)


META_STATS_MAX_BYTES = 64 * 1024 * 1024


def _extract_upload(body: bytes, content_type: str) -> bytes:
    """JSON-body zelf, of het eerste bestand uit een multipart-upload (zonder extra afhankelijkheid)."""
    if "multipart/form-data" not in content_type.lower():
        return body
    from email.parser import BytesParser
    from email.policy import HTTP

    msg = BytesParser(policy=HTTP).parsebytes(
        b"Content-Type: " + content_type.encode("latin-1") + b"\r\nMIME-Version: 1.0\r\n\r\n" + body
    )
    for part in msg.iter_parts():
        if part.get_filename() or part.get_content_type() == "application/json":
            payload = part.get_payload(decode=True)
            if payload:
                return payload
    raise MetaStatsError("geen bestand gevonden in de upload")


@app.get("/api/meta-stats")
async def api_meta_stats() -> dict[str, Any]:
    return get_ctx().meta_stats.info()


@app.post("/api/meta-stats/import")
async def api_meta_stats_import(request: Request) -> JSONResponse:
    """Importeert ``meta-stats.json`` (multipart-upload of JSON-body) en herberekent alles."""
    c = get_ctx()
    body = await request.body()
    if len(body) > META_STATS_MAX_BYTES:
        raise HTTPException(status_code=413, detail="Bestand is te groot")
    try:
        raw = _extract_upload(body, request.headers.get("content-type", ""))
        info = await asyncio.to_thread(c.meta_stats.import_json, raw)
    except MetaStatsError as exc:
        raise HTTPException(status_code=400, detail=f"Ongeldig meta-stats-bestand: {exc}") from exc
    c.schedule_broadcast()
    return JSONResponse(info)


DIAG_CLIENT_MAX_BYTES = 4096


@app.post("/api/diag/client")
async def api_diag_client(request: Request) -> dict[str, Any]:
    """Klein diag-object van overlay/dashboard als ``client``-regel in health.log."""
    body = await request.body()
    if len(body) > DIAG_CLIENT_MAX_BYTES:
        raise HTTPException(status_code=413, detail="diag-object te groot (max 4 KB)")
    try:
        data = json.loads(body or b"{}")
    except ValueError:
        raise HTTPException(status_code=400, detail="ongeldige JSON")
    if not isinstance(data, dict):
        raise HTTPException(status_code=400, detail="verwacht een JSON-object")
    written = await asyncio.to_thread(get_ctx().health_log.client, data)
    return {"ok": True, "written": written}


@app.websocket("/ws")
async def websocket_endpoint(ws: WebSocket) -> None:
    c = get_ctx()
    await ws.accept()
    c.ws_clients.add(ws)
    try:
        await c.broadcast_state()
        while True:
            await ws.receive_text()
    except WebSocketDisconnect:
        c.ws_clients.discard(ws)
    except Exception:
        c.ws_clients.discard(ws)
