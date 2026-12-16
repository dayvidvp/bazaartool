"""Bordevaluatie via de gevechtssimulator (HOME-207).

Geeft bij een bord (``CombatantSpec``) een gewogen winstkans tegen tegenstanders die
representatief zijn voor de huidige dag, met spreiding en de lijst unsupported effecten.
Resultaten worden gecached op (bordsignatuur, dag, tegenstanders); seeds zijn vast, zodat
dezelfde invoer altijd hetzelfde antwoord geeft en kandidaten onderling vergelijkbaar zijn
(zelfde seed per tegenstander). Het tijdsbudget is per aanroep instelbaar.

Pure logica bovenop ``combat_sim``; raakt ``optimizer.py`` niet.
"""

from __future__ import annotations

import hashlib
import statistics
import threading
import time
import weakref
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any, Iterable, Sequence

from .combat_sim import CombatantSpec, from_monster, simulate

DEFAULT_BUDGET_MS = 250.0
DEFAULT_RUNS = 100  # maximaal aantal runs per tegenstander (simulate stopt eerder bij smalle CI)
DEFAULT_MAX_OPPONENTS = 6
BASE_SEED = 1
_CACHE_MAX = 256

_cancel_local = threading.local()


class Cancelled(BaseException):
    """Verouderde berekening afgebroken (HOME-237).

    Bewust geen ``Exception``: de brede ``except Exception`` rond sims mag dit niet opslokken.
    """


def set_cancel_check(check: Any | None) -> None:
    """Registreer (per thread) een callable die True geeft als het lopende werk verouderd is."""
    _cancel_local.check = check


def raise_if_cancelled() -> None:
    check = getattr(_cancel_local, "check", None)
    if check is not None and check():
        raise Cancelled()


def set_skip_sim(skip: bool) -> None:
    """Snelle fase (HOME-241): ``evaluate_board`` simuleert niet en geeft ``win_chance=None``.

    Per thread; gecachete volledige resultaten worden nog wel gebruikt.
    """
    _cancel_local.skip = bool(skip)


def skip_sim() -> bool:
    return bool(getattr(_cancel_local, "skip", False))


_CACHE: "OrderedDict[tuple, BoardEval]" = OrderedDict()
_OPPONENT_CACHE: "weakref.WeakKeyDictionary[Any, dict[str, CombatantSpec]]" = weakref.WeakKeyDictionary()


@dataclass
class OpponentResult:
    name: str
    win_rate: float
    ci_low: float
    ci_high: float
    runs: int
    avg_duration: float = 0.0


@dataclass
class BoardEval:
    win_chance: float | None  # gewogen gemiddelde (0..1); None als er geen tegenstander gesimuleerd is
    ci_low: float | None = None
    ci_high: float | None = None
    spread: float = 0.0  # standaarddeviatie van de winstkans over de tegenstanders
    day: int = 0
    opponents: list[OpponentResult] = field(default_factory=list)
    unsupported_effects: dict[str, int] = field(default_factory=dict)
    runs: int = 0
    elapsed_ms: float = 0.0
    truncated: bool = False  # budget raakte op voordat alle tegenstanders klaar waren
    cached: bool = False

    def to_dict(self) -> dict[str, Any]:
        r = lambda v, n=4: None if v is None else round(v, n)  # noqa: E731
        return {
            "win_chance": r(self.win_chance),
            "ci_low": r(self.ci_low),
            "ci_high": r(self.ci_high),
            "spread": r(self.spread),
            "day": self.day,
            "opponents": [
                {"name": o.name, "win_rate": r(o.win_rate), "runs": o.runs} for o in self.opponents
            ],
            "unsupported_effects": dict(self.unsupported_effects),
            "runs": self.runs,
            "elapsed_ms": round(self.elapsed_ms, 1),
            "truncated": self.truncated,
            "cached": self.cached,
        }


# ---------------------------------------------------------------------------
# Tegenstanders van de dag
# ---------------------------------------------------------------------------


def _pick_evenly(items: Sequence[Any], n: int) -> list[Any]:
    if n <= 0 or len(items) <= n:
        return list(items)
    step = len(items) / n
    return [items[int(i * step)] for i in range(n)]


def monsters_for_day(gamedata: Any, day: int, max_opponents: int = DEFAULT_MAX_OPPONENTS) -> list[Any]:
    """Monsters met items waarvan het niveau het dichtst bij ``day`` ligt (niveau ≈ dag).

    Voorkeur voor monsters die gewoon spawnen (``Always``); deterministische volgorde en selectie.
    """
    all_m = [m for m in getattr(gamedata, "monsters_by_encounter_id", {}).values() if getattr(m, "items", None)]
    if not all_m:
        return []
    always = [m for m in all_m if getattr(m, "spawning_eligibility", "") == "Always"]
    pool = always or all_m
    day = max(1, int(day or 1))
    best = min(abs(int(m.level) - day) for m in pool)
    chosen = sorted((m for m in pool if abs(int(m.level) - day) == best), key=lambda m: m.encounter_id)
    return _pick_evenly(chosen, max_opponents)


def opponents_for_day(gamedata: Any, day: int, max_opponents: int = DEFAULT_MAX_OPPONENTS) -> list[CombatantSpec]:
    cache = _OPPONENT_CACHE.setdefault(gamedata, {}) if _weakrefable(gamedata) else {}
    out: list[CombatantSpec] = []
    for m in monsters_for_day(gamedata, day, max_opponents):
        spec = cache.get(m.encounter_id)
        if spec is None:
            spec = from_monster(m, gamedata)
            cache[m.encounter_id] = spec
        out.append(spec)
    return out


def _weakrefable(obj: Any) -> bool:
    try:
        weakref.ref(obj)
        return True
    except TypeError:
        return False


# ---------------------------------------------------------------------------
# Evaluatie
# ---------------------------------------------------------------------------


def board_signature(spec: CombatantSpec) -> str:
    """Stabiele korte sleutel voor items (incl. volgorde/posities), skills en HP van een bord."""
    return hashlib.blake2b(repr(spec).encode("utf-8"), digest_size=12).hexdigest()


def _cache_get(key: tuple) -> BoardEval | None:
    hit = _CACHE.get(key)
    if hit is not None:
        _CACHE.move_to_end(key)
    return hit


def _cache_put(key: tuple, ev: BoardEval) -> None:
    _CACHE[key] = ev
    if len(_CACHE) > _CACHE_MAX:
        _CACHE.popitem(last=False)


def clear_cache() -> None:
    _CACHE.clear()


def evaluate_board(
    player: CombatantSpec,
    gamedata: Any,
    day: int,
    budget_ms: float = DEFAULT_BUDGET_MS,
    runs: int = DEFAULT_RUNS,
    max_opponents: int = DEFAULT_MAX_OPPONENTS,
    opponents: Iterable[CombatantSpec] | None = None,
) -> BoardEval:
    """Winstkans van ``player`` tegen de tegenstanders van ``day``.

    ``opponents`` overschrijft de monsters uit ``GameData`` (bv. specs uit gevechtslogs via
    ``from_combat_record``). Het budget wordt eerlijk over de resterende tegenstanders verdeeld;
    is het op, dan stopt de evaluatie (``truncated=True``). Alleen volledige resultaten worden gecached.
    """
    t0 = time.perf_counter()
    opps = list(opponents) if opponents is not None else opponents_for_day(gamedata, day, max_opponents)
    key = (board_signature(player), int(day), int(runs), tuple(board_signature(o) for o in opps))
    hit = _cache_get(key)
    if hit is not None:
        return BoardEval(**{**hit.__dict__, "cached": True, "elapsed_ms": 0.0})
    if skip_sim():
        return BoardEval(win_chance=None, day=int(day), unsupported_effects=dict(player.unsupported))

    results: list[OpponentResult] = []
    unsupported: dict[str, int] = dict(player.unsupported)
    seen_opp_unsupported: set[str] = set()
    truncated = False
    total_runs = 0
    if player.items:
        for i, opp in enumerate(opps):
            raise_if_cancelled()
            remaining = budget_ms - (time.perf_counter() - t0) * 1000.0
            if remaining <= 0 and results:
                truncated = True
                break
            share = max(1.0, remaining) / (len(opps) - i)
            res = simulate(player, opp, runs=runs, seed=BASE_SEED + i, time_budget_ms=share)
            results.append(
                OpponentResult(opp.name, res.win_rate, res.ci_low, res.ci_high, res.runs, res.avg_duration)
            )
            total_runs += res.runs
            if opp.name not in seen_opp_unsupported:
                seen_opp_unsupported.add(opp.name)
                for k, v in opp.unsupported.items():
                    unsupported[k] = unsupported.get(k, 0) + v

    if results:
        n = len(results)
        wc = sum(r.win_rate for r in results) / n
        lo = sum(r.ci_low for r in results) / n
        hi = sum(r.ci_high for r in results) / n
        spread = statistics.pstdev(r.win_rate for r in results) if n > 1 else 0.0
    else:
        wc = lo = hi = None
        spread = 0.0
    ev = BoardEval(
        win_chance=wc,
        ci_low=lo,
        ci_high=hi,
        spread=spread,
        day=int(day),
        opponents=results,
        unsupported_effects=unsupported,
        runs=total_runs,
        elapsed_ms=(time.perf_counter() - t0) * 1000.0,
        truncated=truncated,
    )
    if not truncated and results:
        _cache_put(key, ev)
    return ev


def compare_boards(
    base: CombatantSpec,
    candidates: Sequence[CombatantSpec],
    gamedata: Any,
    day: int,
    budget_ms: float = DEFAULT_BUDGET_MS,
    runs: int = DEFAULT_RUNS,
    max_opponents: int = DEFAULT_MAX_OPPONENTS,
    opponents: Iterable[CombatantSpec] | None = None,
) -> dict[str, Any]:
    """Evalueert ``base`` en elke kandidaat op dezelfde tegenstanders en seeds.

    Geeft ``{"base": BoardEval, "candidates": [{"index", "eval", "delta"}], "truncated", "elapsed_ms"}``.
    ``delta`` is het verschil in winstkans t.o.v. ``base`` (None als niet te bepalen); de lijst
    houdt de invoervolgorde aan. Het budget wordt verdeeld over base + resterende kandidaten.
    """
    t0 = time.perf_counter()
    opps = list(opponents) if opponents is not None else opponents_for_day(gamedata, day, max_opponents)
    boards = [base, *candidates]
    evals: list[BoardEval] = []
    for i, board in enumerate(boards):
        remaining = budget_ms - (time.perf_counter() - t0) * 1000.0
        share = max(1.0, remaining) / (len(boards) - i)
        evals.append(evaluate_board(board, gamedata, day, share, runs, max_opponents, opps))
    base_ev = evals[0]
    out = []
    for idx, ev in enumerate(evals[1:]):
        delta = None
        if ev.win_chance is not None and base_ev.win_chance is not None:
            delta = ev.win_chance - base_ev.win_chance
        out.append({"index": idx, "eval": ev, "delta": delta})
    return {
        "base": base_ev,
        "candidates": out,
        "truncated": any(e.truncated for e in evals),
        "elapsed_ms": (time.perf_counter() - t0) * 1000.0,
    }
