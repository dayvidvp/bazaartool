"""Waardering van event- en padopties in één munteenheid (HOME-213).

Alle uitkomsten van een optie (goud, inkomen, max health, XP, items en
"je items krijgen X") worden omgerekend naar **winstkanspunten**: het verschil
in gesimuleerde winstkans (via ``sim_eval``) in procentpunten. Daardoor zijn
opties van verschillend type direct vergelijkbaar.

Aannames worden expliciet in het resultaat teruggegeven, zodat de UI ze kan
tonen. De module raakt ``optimizer.py`` en ``main.py`` niet; ``recommend_encounters``
kan later ``rate_options``/``value_option`` aanroepen.

Uitkomst-dicts (``outcomes``)::

    {"type": "gold", "amount": 10}                 # negatief = kost
    {"type": "income", "amount": 1}                # goud per dag
    {"type": "max_health", "amount": 50}           # of "percent": 10
    {"type": "xp", "amount": 2}
    {"type": "item_buff", "attribute": "DamageAmount", "value": 5,
     "op": "Add", "tags": ["Weapon"]}              # bord met - zonder via sim_eval
    {"type": "item", "count": 2}                   # willekeurig item / items
    {"type": "item", "count": 1, "item_ids": ["..."]}
"""
from __future__ import annotations

import copy
import json
import random
import re
import sqlite3
import statistics
from collections import OrderedDict
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Iterable, Sequence

from . import sim_eval
from .combat_sim import CombatantSpec, item_spec_from_card

VALUE_SCALE = 100.0  # 1 winstkanspunt = 1 procentpunt winstkans

DEFAULT_DAYS = 10
DEFAULT_XP_PER_LEVEL = 8
POWER_SPIKE_LEVELS: tuple[int, ...] = (4, 7, 10, 13)
SPIKE_MULTIPLIER = 1.5
FALLBACK_HP_PER_GOLD = 25.0  # Personal Trainer in de speldata: 25 Max Health per goud
DEFAULT_COMBAT_DURATION_S = 10.0
FALLBACK_GOLD_VALUE = 1.0
DEFAULT_SAMPLE_ITEMS = 6
DEFAULT_BUDGET_MS = 250.0
_CACHE_MAX = 64

DEFAULT_BUY_PRICES: dict[str, dict[str, float]] = {
    "Small": {"Bronze": 2, "Silver": 4, "Gold": 8, "Diamond": 16, "Legendary": 24},
    "Medium": {"Bronze": 4, "Silver": 8, "Gold": 16, "Diamond": 32, "Legendary": 48},
    "Large": {"Bronze": 6, "Silver": 12, "Gold": 24, "Diamond": 48, "Legendary": 64},
}

_TAG_ALIASES = {
    "weapons": "Weapon",
    "weapon": "Weapon",
    "shields": "Shield",
    "shield": "Shield",
    "heals": "Heal",
    "heal": "Heal",
    "burns": "Burn",
    "burn": "Burn",
    "poisons": "Poison",
    "poison": "Poison",
    "regens": "Regen",
    "regen": "Regen",
    "freezes": "Freeze",
    "freeze": "Freeze",
    "haste": "Haste",
    "slows": "Slow",
    "slow": "Slow",
    "ammo": "Ammo",
    "crit": "Crit",
    "crits": "Crit",
    "vehicles": "Vehicle",
    "vehicle": "Vehicle",
    "foods": "Food",
    "food": "Food",
    "relics": "Relic",
    "relic": "Relic",
    "toys": "Toy",
    "toy": "Toy",
    "apparel": "Apparel",
    "dragons": "Dragon",
    "dragon": "Dragon",
    "flying": "Flying",
    "aquatic": "Aquatic",
    "tech": "Tech",
    "tools": "Tool",
    "tool": "Tool",
    "properties": "Property",
    "property": "Property",
    "friends": "Friend",
    "friend": "Friend",
    "potions": "Potion",
    "potion": "Potion",
    "instruments": "Instrument",
    "instrument": "Instrument",
    "loot": "Loot",
    "core": "Core",
    "cores": "Core",
    "reagent": "Reagent",
    "reagents": "Reagent",
}

_ATTR_WORDS: tuple[tuple[str, str], ...] = (
    ("max health", "HealthMax"),
    ("crit chance", "CritChance"),
    ("cooldowns", "CooldownMax"),
    ("cooldown", "CooldownMax"),
    ("damage", "DamageAmount"),
    ("shield", "ShieldApplyAmount"),
    ("healing", "HealAmount"),
    ("heal", "HealAmount"),
    ("burn", "BurnApplyAmount"),
    ("poison", "PoisonApplyAmount"),
    ("regeneration", "RegenApplyAmount"),
    ("regen", "RegenApplyAmount"),
    ("multicast", "Multicast"),
    ("ammo", "AmmoMax"),
    ("haste", "HasteAmount"),
    ("slow", "SlowAmount"),
    ("freeze", "FreezeAmount"),
)

_FACTORS_CACHE: "OrderedDict[tuple, Factors]" = OrderedDict()
_MODE_CACHE: dict[str, dict[str, Any]] = {}


@dataclass
class Factors:
    """Afgeleide waarderingsfactoren voor een bord op een dag."""

    gold_value: float  # winstkanspunten per goud
    average_item_value: float  # gemiddelde winstkanswinst van een willekeurig item
    hp_point_rate: float  # winstkanspunten per max health
    assumed_combat_duration_s: float
    days_total: int
    xp_per_level: int
    level_health_increases: dict[int, float] = field(default_factory=dict)
    base_win_chance: float | None = None
    opponents: list[Any] = field(default_factory=list)
    sample_items: int = 0
    sample_deltas: list[float] = field(default_factory=list)
    estimated_gold: bool = False
    estimated_item: bool = False
    hp_source: str = "fallback"
    assumptions: dict[str, Any] = field(default_factory=dict)


@dataclass
class ValuationContext:
    """Invoer voor de waardering: bord, dag en optionele overschrijvingen."""

    gamedata: Any = None
    player: CombatantSpec | None = None
    day: int = 1
    level: int = 1
    xp_into_level: int = 0
    days_total: int | None = None
    xp_per_level: int | None = None
    gold_balance: int | None = None
    max_hp: int | None = None
    budget_ms: float = DEFAULT_BUDGET_MS
    max_sample_items: int = DEFAULT_SAMPLE_ITEMS
    runs: int | None = None
    max_opponents: int | None = None
    seed: int = 7
    # expliciete overschrijvingen (bv. voor tests of goedkope UI-updates)
    gold_value: float | None = None
    average_item_value: float | None = None
    hp_point_rate: float | None = None
    assumed_combat_duration_s: float | None = None
    level_health_increase: float | None = None
    spike_levels: tuple[int, ...] = POWER_SPIKE_LEVELS
    spike_multiplier: float = SPIKE_MULTIPLIER
    fallback_hp_per_gold: float = FALLBACK_HP_PER_GOLD
    sample_item_ids: Sequence[str] | None = None

    @property
    def effective_max_hp(self) -> int | None:
        if self.max_hp:
            return int(self.max_hp)
        if self.player is not None:
            return int(self.player.max_hp)
        return None

    def _resolved_days(self, info: dict[str, Any]) -> int:
        return int(self.days_total if self.days_total is not None else info.get("days_total", DEFAULT_DAYS))

    def _resolved_xp_per_level(self, info: dict[str, Any]) -> int:
        return max(
            1,
            int(self.xp_per_level if self.xp_per_level is not None else info.get("xp_per_level", DEFAULT_XP_PER_LEVEL)),
        )


@dataclass
class OptionValue:
    option_id: str
    title: str
    value: float
    parts: list[dict[str, Any]] = field(default_factory=list)
    unscored: list[str] = field(default_factory=list)
    assumptions: dict[str, Any] = field(default_factory=dict)
    conditional: str | None = None
    cost_gold: float = 0.0
    affordable: bool = True
    rank: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "option_id": self.option_id,
            "title": self.title,
            "value": round(self.value, 2),
            "parts": [
                {**p, "value": None if p.get("value") is None else round(float(p["value"]), 2)}
                for p in self.parts
            ],
            "unscored": list(self.unscored),
            "assumptions": dict(self.assumptions),
            "conditional": self.conditional,
            "cost_gold": round(self.cost_gold, 2),
            "affordable": self.affordable,
            "rank": self.rank,
        }


# ---------------------------------------------------------------------------
# Speldata: dagen, XP per level, prijzen en HealthIncrease per level
# ---------------------------------------------------------------------------


def _game_mode_info(gamedata: Any) -> dict[str, Any]:
    path = getattr(gamedata, "db_path", None) if gamedata is not None else None
    key = str(path) if path else ""
    if key in _MODE_CACHE:
        return _MODE_CACHE[key]
    info: dict[str, Any] = {
        "buy_prices": DEFAULT_BUY_PRICES,
        "days_total": DEFAULT_DAYS,
        "xp_per_level": DEFAULT_XP_PER_LEVEL,
        "level_health_increase": {},
    }
    if path and Path(str(path)).exists():
        try:
            conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
            try:
                row = conn.execute("SELECT Data FROM game_modes LIMIT 1").fetchone()
                if row:
                    mode = json.loads(row[0].decode("utf-8") if isinstance(row[0], bytes) else row[0])
                    info["days_total"] = int(mode.get("NumberOfDays") or DEFAULT_DAYS)
                    info["xp_per_level"] = int(mode.get("ExperiencePerLevel") or DEFAULT_XP_PER_LEVEL)
                    prices = ((mode.get("StandardPrices") or {}).get("ItemBuyPrices")) or {}
                    if prices:
                        info["buy_prices"] = {
                            str(size): {str(t): float(v) for t, v in (tiers or {}).items()}
                            for size, tiers in prices.items()
                        }
                has_levels = conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='level_ups'"
                ).fetchone()
                if has_levels:
                    for _lid, blob in conn.execute("SELECT Id, Data FROM level_ups"):
                        data = json.loads(blob.decode("utf-8") if isinstance(blob, bytes) else blob)
                        lvl = int(data.get("Level") or 0)
                        if lvl > 0 and data.get("HealthIncrease") is not None:
                            info["level_health_increase"][lvl] = float(data["HealthIncrease"])
            finally:
                conn.close()
        except Exception:
            pass
    _MODE_CACHE[key] = info
    return info


def item_buy_price(card: Any, gamedata: Any = None) -> float:
    """Prijs van een item in goud: BuyPrice uit de kaart, anders de standaardtabel."""
    info = _game_mode_info(gamedata)
    tier = str(getattr(card, "starting_tier", "") or "Bronze")
    attrs = ((getattr(card, "tier_attributes", {}) or {}).get(tier) or {})
    raw = attrs.get("BuyPrice")
    if isinstance(raw, (int, float)) and raw > 0:
        return float(raw)
    size = str(getattr(card, "size", "") or "Small")
    table = info.get("buy_prices") or DEFAULT_BUY_PRICES
    price = ((table.get(size) or {}).get(tier))
    if price is None:
        price = ((table.get("Small") or {}).get("Bronze"))
    return float(price or 2.0)


# ---------------------------------------------------------------------------
# Factoren berekenen
# ---------------------------------------------------------------------------


def clear_cache() -> None:
    _FACTORS_CACHE.clear()
    _MODE_CACHE.clear()


def _run_count(ctx: ValuationContext) -> int:
    if ctx.runs is not None:
        return int(ctx.runs)
    return sim_eval.DEFAULT_RUNS


def _max_opponents(ctx: ValuationContext) -> int:
    if ctx.max_opponents is not None:
        return int(ctx.max_opponents)
    return sim_eval.DEFAULT_MAX_OPPONENTS


def _known_tags(gamedata: Any) -> Any:
    try:
        from .combat_sim import _all_tags

        return _all_tags(gamedata)
    except Exception:
        return ()


def _sample_cards(ctx: ValuationContext, info: dict[str, Any]) -> list[Any]:
    gd = ctx.gamedata
    if gd is None:
        return []
    if ctx.sample_item_ids is not None:
        cards: list[Any] = []
        for tid in ctx.sample_item_ids:
            card = None
            try:
                card = gd.get_effective_item(tid, None)
                if card is None and hasattr(gd, "get_item"):
                    card = gd.get_item(tid)
            except Exception:
                card = None
            if card is not None:
                cards.append(card)
        return cards[: ctx.max_sample_items] if ctx.max_sample_items else cards
    pool = [
        c
        for c in (getattr(gd, "playable_items", []) or [])
        if getattr(c, "is_combat_item", True)
        and int(getattr(c, "cooldown_ms", 0) or 0) > 0
        and not str(getattr(c, "title", "")).startswith("[")
        and item_buy_price(c, gd) > 0
    ]
    owned = {it.template_id for it in (ctx.player.items if ctx.player else []) if it.template_id}
    filtered = [c for c in pool if getattr(c, "id", "") not in owned]
    if filtered:
        pool = filtered
    pool.sort(key=lambda c: str(getattr(c, "id", "")))
    limit = int(ctx.max_sample_items or 0)
    if limit and len(pool) > limit:
        pool = random.Random(ctx.seed).sample(pool, limit)
        pool.sort(key=lambda c: str(getattr(c, "id", "")))
    return pool


def _next_position(items: Sequence[Any]) -> int:
    return max((int(it.position) + max(1, int(it.slots or 1)) for it in items), default=0)


def _with_added_card(
    base: CombatantSpec,
    card: Any,
    gamedata: Any,
    tier: str = "",
    enchantment: str = "",
) -> CombatantSpec:
    pos = _next_position(base.items)
    unsupported = dict(base.unsupported or {})
    item = item_spec_from_card(
        card,
        tier or str(getattr(card, "starting_tier", "") or "Bronze"),
        pos,
        "",
        unsupported,
        _known_tags(gamedata),
    )
    items = sorted(list(base.items) + [item], key=lambda s: s.position)
    return replace(base, items=items, unsupported=unsupported)


def _cache_key(ctx: ValuationContext, info: dict[str, Any]) -> tuple:
    board_sig = sim_eval.board_signature(ctx.player) if ctx.player is not None else ""
    try:
        sample_sig = tuple(ctx.sample_item_ids) if ctx.sample_item_ids is not None else None
    except TypeError:
        sample_sig = tuple(str(x) for x in ctx.sample_item_ids) if ctx.sample_item_ids is not None else None
    return (
        board_sig,
        int(ctx.day),
        str(getattr(ctx.gamedata, "db_path", "") if ctx.gamedata is not None else ""),
        sample_sig,
        int(ctx.max_sample_items),
        int(ctx.seed),
        round(float(ctx.budget_ms), 1),
        ctx.runs,
        ctx.max_opponents,
        ctx.gold_value,
        ctx.average_item_value,
        ctx.hp_point_rate,
        ctx.assumed_combat_duration_s,
        ctx.level_health_increase,
        tuple(ctx.spike_levels),
        float(ctx.spike_multiplier),
        float(ctx.fallback_hp_per_gold),
        round(float(info.get("xp_per_level", DEFAULT_XP_PER_LEVEL)), 3),
        ctx.days_total,
        ctx.xp_per_level,
    )


def _compute_factors(ctx: ValuationContext) -> Factors:
    info = _game_mode_info(ctx.gamedata)
    days_total = ctx._resolved_days(info)
    xp_per_level = ctx._resolved_xp_per_level(info)
    level_increases = dict(info.get("level_health_increase") or {})

    opps: list[Any] = []
    base_eval = None
    if ctx.gamedata is not None and ctx.player is not None and ctx.player.items:
        try:
            opps = list(sim_eval.opponents_for_day(ctx.gamedata, ctx.day, _max_opponents(ctx)))
        except Exception:
            opps = []
    budget = max(1.0, float(ctx.budget_ms))
    runs = _run_count(ctx)
    max_opps = _max_opponents(ctx)

    base_wc: float | None = None
    base_duration = 0.0
    if opps and ctx.player is not None and ctx.player.items:
        try:
            base_eval = sim_eval.evaluate_board(
                ctx.player,
                ctx.gamedata,
                ctx.day,
                budget_ms=max(5.0, budget * 0.25),
                runs=runs,
                max_opponents=max_opps,
                opponents=opps,
            )
            base_wc = base_eval.win_chance
            total_runs = sum(o.runs for o in base_eval.opponents) or 0
            if total_runs:
                base_duration = sum(o.avg_duration * o.runs for o in base_eval.opponents) / total_runs
        except Exception:
            base_wc = None

    # --- items + goudwaarde (mediaan van winstkans per goud) -----------------
    cards = _sample_cards(ctx, info)
    sample_deltas: list[float] = []
    per_gold: list[float] = []
    prices: list[float] = []
    if cards and base_wc is not None and ctx.player is not None and ctx.gamedata is not None:
        sample_budget = max(5.0, budget * 0.6) / max(1, len(cards))
        for card in cards:
            price = item_buy_price(card, ctx.gamedata)
            if price > 0:
                prices.append(price)
            try:
                spec = _with_added_card(ctx.player, card, ctx.gamedata)
                ev = sim_eval.evaluate_board(
                    spec,
                    ctx.gamedata,
                    ctx.day,
                    budget_ms=sample_budget,
                    runs=runs,
                    max_opponents=max_opps,
                    opponents=opps,
                )
            except Exception:
                continue
            if ev.win_chance is None:
                continue
            delta = (ev.win_chance - base_wc) * VALUE_SCALE
            sample_deltas.append(delta)
            if price > 0 and delta > 0:
                per_gold.append(delta / price)

    estimated_gold = False
    if ctx.gold_value is not None:
        gold_value = float(ctx.gold_value)
    elif per_gold:
        gold_value = float(statistics.median(per_gold))
    else:
        gold_value = FALLBACK_GOLD_VALUE
        estimated_gold = True

    avg_price = statistics.fmean(prices) if prices else 4.0
    estimated_item = False
    if ctx.average_item_value is not None:
        average_item_value = float(ctx.average_item_value)
    elif sample_deltas:
        average_item_value = max(0.0, statistics.fmean(sample_deltas))
        if average_item_value <= 0.0:
            # bord is verzadigd (altijd winst/verlies): val terug op de goudwaarde
            average_item_value = gold_value * avg_price
            estimated_item = True
    else:
        average_item_value = gold_value * avg_price
        estimated_item = True

    # --- max health: eenmalig schild over de gesimuleerde gevechtsduur -------
    hp_source = "fallback"
    hp_rate: float | None = None
    if ctx.hp_point_rate is not None:
        hp_rate = float(ctx.hp_point_rate)
        hp_source = "override"
    elif (
        ctx.player is not None
        and ctx.gamedata is not None
        and base_wc is not None
        and opps
    ):
        probe = max(10, min(200, int(round(ctx.player.max_hp * 0.1))))
        try:
            hp_spec = replace(ctx.player, max_hp=int(ctx.player.max_hp + probe))
            ev = sim_eval.evaluate_board(
                hp_spec,
                ctx.gamedata,
                ctx.day,
                budget_ms=max(5.0, budget * 0.15),
                runs=runs,
                max_opponents=max_opps,
                opponents=opps,
            )
            if ev.win_chance is not None:
                delta = (ev.win_chance - base_wc) * VALUE_SCALE
                if delta > 0:
                    hp_rate = delta / probe
                    hp_source = "sim_eval"
        except Exception:
            hp_rate = None
    if hp_rate is None:
        hp_rate = gold_value / max(1e-9, float(ctx.fallback_hp_per_gold))
        hp_source = "fallback"

    if ctx.assumed_combat_duration_s is not None:
        duration = float(ctx.assumed_combat_duration_s)
    elif base_duration > 0:
        duration = base_duration
    else:
        duration = DEFAULT_COMBAT_DURATION_S

    days_remaining = max(1, days_total - max(1, int(ctx.day)))
    return Factors(
        gold_value=gold_value,
        average_item_value=average_item_value,
        hp_point_rate=hp_rate,
        assumed_combat_duration_s=duration,
        days_total=days_total,
        xp_per_level=xp_per_level,
        level_health_increases=level_increases,
        base_win_chance=base_wc,
        opponents=opps,
        sample_items=len(cards),
        sample_deltas=sample_deltas,
        estimated_gold=estimated_gold,
        estimated_item=estimated_item,
        hp_source=hp_source,
        assumptions={
            "days_remaining": days_remaining,
            "avg_sample_price": avg_price,
            "base_opponents": len(opps),
        },
    )


def get_factors(ctx: ValuationContext) -> Factors:
    info = _game_mode_info(ctx.gamedata)
    key = _cache_key(ctx, info)
    hit = _FACTORS_CACHE.get(key)
    if hit is not None:
        _FACTORS_CACHE.move_to_end(key)
        return hit
    factors = _compute_factors(ctx)
    _FACTORS_CACHE[key] = factors
    if len(_FACTORS_CACHE) > _CACHE_MAX:
        _FACTORS_CACHE.popitem(last=False)
    return factors


# ---------------------------------------------------------------------------
# Waardering van uitkomsten
# ---------------------------------------------------------------------------


def _num(value: Any, default: float | None = None) -> float | None:
    if isinstance(value, bool):
        return default
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        m = re.search(r"-?\d+(?:\.\d+)?", value.replace(",", "."))
        if m:
            return float(m.group(0))
    return default


def _level_health_increase(level: int, ctx: ValuationContext, factors: Factors) -> float:
    if ctx.level_health_increase is not None:
        return float(ctx.level_health_increase)
    if level in factors.level_health_increases:
        return float(factors.level_health_increases[level])
    if factors.level_health_increases:
        return float(factors.level_health_increases[max(factors.level_health_increases)])
    return float(100 + 50 * max(0, level - 1))


def _level_value(level: int, ctx: ValuationContext, factors: Factors) -> float:
    """Waarde (in winstkanspunten) van het bereiken van ``level``."""
    hp_gain = _level_health_increase(level, ctx, factors)
    reward = factors.average_item_value
    if level in ctx.spike_levels:
        reward *= float(ctx.spike_multiplier)
    return hp_gain * factors.hp_point_rate + reward


def _xp_value(amount: float, ctx: ValuationContext, factors: Factors) -> float:
    if amount == 0:
        return 0.0
    sign = 1.0 if amount > 0 else -1.0
    left = abs(float(amount))
    xp_per_level = max(1, int(factors.xp_per_level))
    cur_level = max(1, int(ctx.level))
    cur_prog = max(0, int(ctx.xp_into_level)) % xp_per_level
    total = 0.0
    while left > 1e-9:
        need = xp_per_level - cur_prog
        if need <= 0:
            cur_level += 1
            cur_prog = 0
            continue
        take = min(left, need)
        total += _level_value(cur_level + 1, ctx, factors) * (take / need)
        cur_prog += take
        left -= take
        if cur_prog >= xp_per_level:
            cur_level += 1
            cur_prog = 0
    return sign * total


def _value_item_buff(
    outcome: dict[str, Any],
    ctx: ValuationContext,
    factors: Factors,
    sim_budget: float,
) -> tuple[float | None, str]:
    if ctx.player is None or ctx.gamedata is None or not ctx.player.items:
        return None, "geen bord om te simuleren"
    if factors.base_win_chance is None or not factors.opponents:
        return None, "geen gesimuleerde tegenstanders"
    attr = str(outcome.get("attribute") or outcome.get("attr") or "").strip()
    if not attr:
        return None, "attribuut onbekend"
    val = _num(outcome.get("value", outcome.get("amount")))
    if val is None:
        return None, "waarde onbekend"
    op = str(outcome.get("op") or outcome.get("operation") or "Add")
    op_l = op.strip().lower()
    tags = [str(t) for t in (outcome.get("tags") or [])]
    tags_l = {t.lower() for t in tags}

    new_items = []
    matched = 0
    for item in ctx.player.items:
        card = None
        if getattr(item, "template_id", ""):
            try:
                card = ctx.gamedata.get_effective_item(item.template_id, item.enchantment or None)
            except Exception:
                card = None
        if card is None:
            new_items.append(item)
            continue
        card_tags = {
            str(t).lower()
            for t in list(getattr(card, "tags", []) or []) + list(getattr(card, "hidden_tags", []) or [])
        }
        if tags_l and not (tags_l & card_tags):
            new_items.append(item)
            continue
        tier = str(getattr(item, "tier", "") or getattr(card, "starting_tier", "") or "Bronze")
        tiers = dict(getattr(card, "tier_attributes", {}) or {})
        attrs = dict(
            tiers.get(tier)
            or tiers.get(str(getattr(card, "starting_tier", "") or "Bronze"))
            or next(iter(tiers.values()), {})
            or {}
        )
        if not tags_l and attr not in attrs:
            new_items.append(item)
            continue
        old_raw = attrs.get(attr, 0)
        old = float(old_raw) if isinstance(old_raw, (int, float)) else 0.0
        if op_l in ("add", "+"):
            new = old + val
        elif op_l in ("subtract", "-"):
            new = old - val
        elif op_l in ("multiply", "*"):
            new = old * val
        elif op_l in ("percentsubtract", "percent-subtract", "subtractpercent"):
            new = old * (1.0 - val / 100.0)
        elif op_l in ("percentadd", "percent-add", "addpercent"):
            new = old * (1.0 + val / 100.0)
        else:
            return None, f"onbekende bewerking {op}"
        if attr == "CooldownMax":
            new = max(100.0, new)
        attrs[attr] = new
        tiers[tier] = {**(tiers.get(tier) or {}), attr: new}
        card2 = copy.copy(card)
        card2.tier_attributes = tiers
        try:
            new_item = item_spec_from_card(
                card2,
                tier,
                item.position,
                item.slot_effect or "",
                {},
                _known_tags(ctx.gamedata),
            )
        except Exception:
            new_items.append(item)
            continue
        new_items.append(new_item)
        matched += 1

    if matched == 0:
        return 0.0, "geen passende items op het bord"
    new_spec = replace(ctx.player, items=sorted(new_items, key=lambda s: s.position))
    try:
        ev = sim_eval.evaluate_board(
            new_spec,
            ctx.gamedata,
            ctx.day,
            budget_ms=max(5.0, sim_budget),
            runs=_run_count(ctx),
            max_opponents=_max_opponents(ctx),
            opponents=factors.opponents,
        )
    except Exception:
        return None, "simulatie mislukt"
    if ev.win_chance is None:
        return None, "geen winstkans"
    delta = (ev.win_chance - factors.base_win_chance) * VALUE_SCALE
    return delta, f"{matched} item(s) {op} {val:g} {attr}"


def _value_items(
    outcome: dict[str, Any],
    ctx: ValuationContext,
    factors: Factors,
    sim_budget: float,
) -> tuple[float | None, str]:
    count = _num(outcome.get("count", outcome.get("amount", 1)))
    count = 1.0 if count is None else max(0.0, count)
    entries: list[Any] = []
    if outcome.get("items"):
        entries = list(outcome.get("items") or [])
    elif outcome.get("item_ids"):
        entries = list(outcome.get("item_ids") or [])
    elif outcome.get("template_id"):
        entries = [outcome.get("template_id")]

    if entries:
        if ctx.player is None or ctx.gamedata is None or factors.base_win_chance is None or not factors.opponents:
            return None, "geen bord om itemwaarde te simuleren"
        deltas: list[float] = []
        for entry in entries:
            if isinstance(entry, dict):
                tid = str(entry.get("template_id") or entry.get("id") or "")
                tier = str(entry.get("tier") or "")
                ench = str(entry.get("enchantment") or "")
            else:
                tid, tier, ench = str(entry), "", ""
            card = None
            try:
                card = ctx.gamedata.get_effective_item(tid, ench or None)
            except Exception:
                card = None
            if card is None:
                continue
            try:
                spec = _with_added_card(ctx.player, card, ctx.gamedata, tier, ench)
                ev = sim_eval.evaluate_board(
                    spec,
                    ctx.gamedata,
                    ctx.day,
                    budget_ms=max(5.0, sim_budget / max(1, len(entries))),
                    runs=_run_count(ctx),
                    max_opponents=_max_opponents(ctx),
                    opponents=factors.opponents,
                )
            except Exception:
                continue
            if ev.win_chance is not None:
                deltas.append((ev.win_chance - factors.base_win_chance) * VALUE_SCALE)
        if deltas:
            avg = statistics.fmean(deltas)
            return avg * count, f"{count:g} item(s) gemiddeld {avg:+.2f} punt"
        return factors.average_item_value * count, f"{count:g} item(s) (schatting, simulatie niet gelukt)"

    return factors.average_item_value * count, f"{count:g} willekeurig item(s) × gemiddelde itemwaarde"


def _apply_outcome(
    outcome: dict[str, Any],
    ctx: ValuationContext,
    factors: Factors,
    sim_budget: float,
) -> tuple[str, float | None, dict[str, Any] | None, str | None]:
    otype = str(outcome.get("type") or outcome.get("kind") or "").strip().lower()
    days_remaining = max(1, factors.days_total - max(1, int(ctx.day)))

    if otype in ("gold", "goud"):
        amount = _num(outcome.get("amount", outcome.get("value")))
        if amount is None:
            return otype, None, None, "goudbedrag onbekend"
        value = amount * factors.gold_value
        part = {
            "type": "gold",
            "amount": amount,
            "value": value,
            "formula": f"{amount:+g} goud × {factors.gold_value:.2f} punt/goud",
            "text": f"{amount:+g} goud",
        }
        return otype, value, part, None

    if otype in ("income", "inkomen"):
        amount = _num(outcome.get("amount", outcome.get("per_day", outcome.get("value"))))
        if amount is None:
            return otype, None, None, "inkomenbedrag onbekend"
        value = amount * days_remaining * factors.gold_value
        part = {
            "type": "income",
            "amount": amount,
            "days": days_remaining,
            "value": value,
            "formula": f"{amount:+g}/dag × {days_remaining} resterende dagen × {factors.gold_value:.2f} punt/goud",
            "text": f"{amount:+g} inkomen/dag ({days_remaining} dagen)",
        }
        return otype, value, part, None

    if otype in ("max_health", "health", "health_max", "hp"):
        percent = _num(outcome.get("percent"))
        if percent is None and outcome.get("is_percent"):
            percent = _num(outcome.get("amount"))
        if percent is not None:
            max_hp = ctx.effective_max_hp
            if not max_hp:
                return otype, None, None, "max health onbekend voor percentage"
            hp_gain = max_hp * percent / 100.0
            amount = hp_gain
        else:
            amount = _num(outcome.get("amount", outcome.get("value")))
            if amount is None:
                return otype, None, None, "max health-bedrag onbekend"
            hp_gain = amount
        value = hp_gain * factors.hp_point_rate
        temp = bool(outcome.get("temporary"))
        part = {
            "type": "max_health",
            "amount": hp_gain,
            "value": value,
            "formula": (
                f"{hp_gain:+g} max health × {factors.hp_point_rate:.4f} punt/health "
                f"(eenmalig schild over {factors.assumed_combat_duration_s:.1f}s)"
            ),
            "text": f"{hp_gain:+g} max health{' (tijdelijk)' if temp else ''}",
            "temporary": temp,
        }
        return otype, value, part, None

    if otype in ("xp", "experience"):
        amount = _num(outcome.get("amount", outcome.get("value")))
        if amount is None:
            return otype, None, None, "XP-bedrag onbekend"
        value = _xp_value(amount, ctx, factors)
        part = {
            "type": "xp",
            "amount": amount,
            "value": value,
            "formula": (
                f"{amount:+g} XP richting level {max(1, int(ctx.level)) + 1} "
                f"(level {ctx.level}, {ctx.xp_into_level}/{factors.xp_per_level} XP)"
            ),
            "text": f"{amount:+g} XP",
        }
        return otype, value, part, None

    if otype in ("item_buff", "buff", "items_get"):
        value, detail = _value_item_buff(outcome, ctx, factors, sim_budget)
        if value is None:
            return otype, None, None, detail
        attr = str(outcome.get("attribute") or outcome.get("attr") or "")
        op = str(outcome.get("op") or outcome.get("operation") or "Add")
        val = _num(outcome.get("value", outcome.get("amount")), 0.0) or 0.0
        part = {
            "type": "item_buff",
            "attribute": attr,
            "value": value,
            "formula": f"bord met buff - bord zonder via sim_eval: {detail}",
            "text": f"items {op} {val:g} {attr}",
        }
        return otype, value, part, None

    if otype in ("item", "items"):
        value, detail = _value_items(outcome, ctx, factors, sim_budget)
        if value is None:
            return otype, None, None, detail
        count = _num(outcome.get("count", outcome.get("amount", 1)), 1.0) or 0.0
        part = {
            "type": "items",
            "count": count,
            "value": value,
            "formula": detail,
            "text": f"{count:g} item(s)",
        }
        return otype, value, part, None

    if otype in ("cost_gold", "gold_cost"):
        amount = _num(outcome.get("amount", outcome.get("value")))
        if amount is None:
            return otype, None, None, "kostenbedrag onbekend"
        value = -abs(amount) * factors.gold_value
        part = {
            "type": "gold",
            "amount": -abs(amount),
            "value": value,
            "formula": f"-{abs(amount):g} goud × {factors.gold_value:.2f} punt/goud",
            "text": f"-{abs(amount):g} goud (kosten)",
        }
        return "gold", value, part, None

    return otype or "unknown", None, None, str(outcome.get("text") or outcome.get("description") or otype or "onbekende uitkomst")


def _assumptions_dict(ctx: ValuationContext, factors: Factors) -> dict[str, Any]:
    days_remaining = max(1, factors.days_total - max(1, int(ctx.day)))
    return {
        "unit": "winstkanspunten (1 punt = 1% winstkans tegen de tegenstanders van de dag)",
        "gold_value": round(factors.gold_value, 4),
        "gold_value_estimated": factors.estimated_gold,
        "average_item_value": round(factors.average_item_value, 3),
        "average_item_value_estimated": factors.estimated_item,
        "hp_point_rate": round(factors.hp_point_rate, 5),
        "hp_source": factors.hp_source,
        "assumed_combat_duration_s": round(factors.assumed_combat_duration_s, 2),
        "days_total": factors.days_total,
        "days_remaining": days_remaining,
        "xp_per_level": factors.xp_per_level,
        "level": int(ctx.level),
        "xp_into_level": int(ctx.xp_into_level),
        "spike_levels": list(ctx.spike_levels),
        "spike_multiplier": float(ctx.spike_multiplier),
        "sample_items": factors.sample_items,
        "base_win_chance": round(factors.base_win_chance * 100, 1) if factors.base_win_chance is not None else None,
        "base_opponents": len(factors.opponents),
    }


def value_outcomes(outcomes: Iterable[dict[str, Any]], ctx: ValuationContext) -> dict[str, Any]:
    """Waardeer een lijst uitkomsten; geeft value, parts, unscored en assumptions."""
    factors = get_factors(ctx)
    outcome_list = list(outcomes or [])
    sim_count = sum(
        1
        for o in outcome_list
        if str(o.get("type") or o.get("kind") or "").lower() in ("item_buff", "buff", "items_get", "item", "items")
    )
    sim_budget = max(5.0, float(ctx.budget_ms) * 0.8 / max(1, sim_count))
    total = 0.0
    parts: list[dict[str, Any]] = []
    unscored: list[str] = []
    for outcome in outcome_list:
        if not isinstance(outcome, dict):
            unscored.append(str(outcome))
            continue
        _otype, value, part, note = _apply_outcome(outcome, ctx, factors, sim_budget)
        if value is None:
            if note:
                unscored.append(note)
            continue
        total += value
        if part is not None:
            parts.append(part)
    return {
        "value": total,
        "parts": parts,
        "unscored": unscored,
        "assumptions": _assumptions_dict(ctx, factors),
    }


# ---------------------------------------------------------------------------
# Tekst- en speldata-parsing van opties
# ---------------------------------------------------------------------------


def _tags_in_phrase(phrase: str) -> list[str]:
    tags: list[str] = []
    for word in re.findall(r"[A-Za-z]+", phrase or ""):
        tag = _TAG_ALIASES.get(word.lower())
        if tag and tag not in tags:
            tags.append(tag)
    return tags


def _attr_from_text(text: str) -> str | None:
    low = text.lower()
    for word, attr in _ATTR_WORDS:
        if re.search(rf"\b{re.escape(word)}\b", low):
            return attr
    return None


def parse_outcomes(text: str) -> list[dict[str, Any]]:
    """Zet een optietekst om in uitkomst-dicts (best effort, voor o.a. encounter steps)."""
    if not text:
        return []
    raw = re.sub(r"\s+", " ", text.replace("\n", " ")).strip()
    outcomes: list[dict[str, Any]] = []
    seen: set[tuple] = set()

    def add(item: dict[str, Any]) -> None:
        key = tuple(sorted((k, str(v)) for k, v in item.items()))
        if key not in seen:
            seen.add(key)
            outcomes.append(item)

    # kosten: "(Cost 10 Gold)" of "Cost 10 Gold"
    for m in re.finditer(r"\(?\s*cost\s+(\d+(?:\.\d+)?)\s+gold\s*\)?", raw, flags=re.IGNORECASE):
        add({"type": "gold", "amount": -float(m.group(1)), "cost": True})

    # goud: gain/lose + N gold
    for m in re.finditer(r"\b(gain|lose|pay|spend)\s+(\d+(?:\.\d+)?)\s+gold\b", raw, flags=re.IGNORECASE):
        amount = float(m.group(2))
        if m.group(1).lower() in ("lose", "pay", "spend"):
            amount = -amount
        add({"type": "gold", "amount": amount})

    # inkomen
    for m in re.finditer(r"\b(gain|lose)\s+(\d+(?:\.\d+)?)\s+income\b", raw, flags=re.IGNORECASE):
        amount = float(m.group(2))
        if m.group(1).lower() == "lose":
            amount = -amount
        add({"type": "income", "amount": amount})

    # XP
    for m in re.finditer(r"([+-]?\s*\d+(?:\.\d+)?)\s*xp\b", raw, flags=re.IGNORECASE):
        before = raw[max(0, m.start() - 18) : m.start()].lower()
        amount = _num(m.group(1)) or 0.0
        if "lose" in before or "lose" in raw[m.start() : m.end() + 10].lower():
            amount = -abs(amount)
        add({"type": "xp", "amount": amount})

    # max health (percentage eerst, daarna plat bedrag)
    percent_spans: list[tuple[int, int]] = []
    for m in re.finditer(
        r"([+-]?\d+(?:\.\d+)?)\s*%\s*(?:of your\s+)?max health", raw, flags=re.IGNORECASE
    ):
        percent_spans.append((m.start(), m.end()))
        pct = float(m.group(1))
        before = raw[max(0, m.start() - 16) : m.start()].lower()
        if "lose" in before:
            pct = -pct
        item: dict[str, Any] = {"type": "max_health", "percent": pct}
        if "rest of the day" in raw[m.end() : m.end() + 40].lower():
            item["temporary"] = True
        add(item)
    for m in re.finditer(r"([+-]?\d+(?:\.\d+)?)\s*max health\b", raw, flags=re.IGNORECASE):
        if any(a <= m.start() < b for a, b in percent_spans):
            continue
        prefix = raw[max(0, m.start() - 12) : m.start()].lower()
        if "%" in prefix:
            continue
        amount = float(m.group(1))
        if "lose" in prefix:
            amount = -abs(amount)
        add({"type": "max_health", "amount": amount})

    # items: "N random items", "a random item", "get a Friend item", "a Tool from any Hero"
    for m in re.finditer(r"(\d+(?:\.\d+)?)\s+(?:random\s+)?items?\b", raw, flags=re.IGNORECASE):
        add({"type": "item", "count": float(m.group(1))})
    for m in re.finditer(r"\b(?:get|gain|receive|obtain|choose|deal)\s+(?:a|an)\s+([^.;]{0,60})", raw, flags=re.IGNORECASE):
        phrase = m.group(1)
        low = phrase.lower()
        if re.search(r"\bitem\b", low):
            tags = _tags_in_phrase(phrase)
            item = {"type": "item", "count": 1.0}
            if tags:
                item["tags"] = tags
            add(item)
        elif re.search(r"\b(tool|weapon|shield|food|relic|toy|apparel|potion|friend|property|vehicle)\b", low) and "skill" not in low:
            tags = _tags_in_phrase(phrase)
            item = {"type": "item", "count": 1.0}
            if tags:
                item["tags"] = tags
            add(item)
    for m in re.finditer(r"\b(?:and\s+)?(?:a|an)\s+([^.;]{0,40}?)\s+item\b", raw, flags=re.IGNORECASE):
        phrase = m.group(1)
        tags = _tags_in_phrase(phrase)
        item = {"type": "item", "count": 1.0}
        if tags:
            item["tags"] = tags
        add(item)
    for m in re.finditer(r"\b(?:a|an)\s+([A-Z][a-zA-Z]+)\s+from any hero\b", raw, flags=re.IGNORECASE):
        tags = _tags_in_phrase(m.group(1))
        item = {"type": "item", "count": 1.0}
        if tags:
            item["tags"] = tags
        add(item)

    # items krijgen: "A Weapon gains 5 Damage", "your items permanently gain 4" (zonder attr = onbekend)
    buff_spans: list[tuple[int, int]] = []
    for m in re.finditer(
        r"\b(your\s+[^.;]{1,40}?|all your\s+[^.;]{1,40}?|a\s+[^.;]{1,30}?)\s+"
        r"(?:permanently\s+)?(?:gains?|get)\s+([+-]?\d+(?:\.\d+)?)(?:\s+([a-zA-Z ]{2,25}))?",
        raw,
        flags=re.IGNORECASE,
    ):
        phrase = m.group(1).strip()
        value = float(m.group(2))
        attr_text = (m.group(3) or "").strip()
        attr = _attr_from_text(attr_text) if attr_text else None
        if attr is None:
            # bv. "Your items permanently gain 4" zonder attribuut: niet te waarderen
            if "your items" in phrase.lower():
                add({"type": "unknown", "text": m.group(0).strip()})
            continue
        tags = _tags_in_phrase(phrase)
        if "your items" in phrase.lower():
            tags = []
        add({"type": "item_buff", "attribute": attr, "value": value, "op": "Add", "tags": tags})
        buff_spans.append((m.start(), m.end()))
    for m in re.finditer(
        r"\breduce\s+(your\s+[^.;]{1,40}?)\s+cooldowns?\s+by\s+(\d+(?:\.\d+)?)\s*%",
        raw,
        flags=re.IGNORECASE,
    ):
        tags = _tags_in_phrase(m.group(1))
        add({
            "type": "item_buff",
            "attribute": "CooldownMax",
            "value": float(m.group(2)),
            "op": "PercentSubtract",
            "tags": tags,
        })

    if not outcomes and re.search(r"\{ability\.|\{aura\.", raw):
        add({"type": "unknown", "text": raw})
    return outcomes


def _fixed_action_value(action: dict[str, Any]) -> float | None:
    val = action.get("Value")
    if not isinstance(val, dict):
        return None
    vtype = val.get("$type", "")
    if vtype == "TFixedValue" and val.get("Value") is not None:
        return float(val["Value"])
    if vtype == "TReferenceValuePlayerAttribute" and val.get("AttributeType") == "HealthMax":
        # bv. 10% Max Health: geef percentage door als negatief gemarkeerd? hier niet fixed
        return None
    return None


def _condition_tags(cond: Any) -> list[str]:
    tags: list[str] = []
    if not isinstance(cond, dict):
        return tags
    ctype = cond.get("$type", "")
    if ctype in ("TCardConditionalAnd", "TCardConditionalOr"):
        for sub in cond.get("Conditions") or []:
            for t in _condition_tags(sub):
                if t not in tags:
                    tags.append(t)
    elif ctype in ("TCardConditionalTag", "TCardConditionalHiddenTag"):
        for t in cond.get("Tags") or []:
            if str(t) not in tags:
                tags.append(str(t))
    return tags


def outcomes_from_step(raw_step: dict[str, Any]) -> list[dict[str, Any]]:
    """Zet ruwe speldata van een encounter-step om in uitkomst-dicts.

    Leest de gestructureerde ``Abilities`` (Gold/Income/HealthMax/Experience en
    kaartattributen) en valt anders terug op de beschrijvingstekst.
    """
    if not isinstance(raw_step, dict):
        return []
    loc = raw_step.get("Localization") or {}
    desc = ((loc.get("Description") or {}).get("Text") or "").strip()
    outcomes: list[dict[str, Any]] = []

    for entry in (raw_step.get("Abilities") or {}).values():
        if not isinstance(entry, dict):
            continue
        action = entry.get("Action") or {}
        atype = action.get("$type", "")
        if atype == "TActionPlayerModifyAttribute":
            attr = action.get("AttributeType")
            op = str(action.get("Operation") or "Add")
            sign = -1.0 if op.lower() == "subtract" else 1.0
            value = _fixed_action_value(action)
            if attr in ("Gold", "Income", "HealthMax", "Experience") and value is not None:
                if value != 0:
                    kind = {"Gold": "gold", "Income": "income", "HealthMax": "max_health", "Experience": "xp"}[attr]
                    outcomes.append({"type": kind, "amount": sign * value})
            elif attr == "Gold" and op == "Subtract" and desc.lower().startswith("spend all"):
                # "Spend all of your Gold": dynamisch, niet te waarderen
                outcomes.append({"type": "unknown", "text": desc})
            elif attr == "HealthMax":
                val = action.get("Value") or {}
                mod = (val.get("Modifier") or {}).get("Value") or {}
                if val.get("$type") == "TReferenceValuePlayerAttributeUnscaled":
                    pct = _fixed_action_value({"Value": mod})
                    if pct is not None:
                        item: dict[str, Any] = {"type": "max_health", "percent": sign * pct * 100.0}
                        if "rest of the day" in desc.lower():
                            item["temporary"] = True
                        outcomes.append(item)
        elif atype == "TActionCardModifyAttribute":
            attr = action.get("AttributeType")
            value = _fixed_action_value(action)
            if attr and value is not None:
                op = str(action.get("Operation") or "Add")
                target = action.get("Target") or {}
                tags = _condition_tags(target.get("Conditions"))
                outcomes.append({
                    "type": "item_buff",
                    "attribute": str(attr),
                    "value": value,
                    "op": op,
                    "tags": tags,
                })
        elif atype in ("TActionGameDealCards", "TActionGameSpawnCards"):
            counts = re.findall(r"(\d+)\s+(?:random\s+)?items?\b", desc, flags=re.IGNORECASE)
            outcomes.append({"type": "item", "count": float(counts[0]) if counts else 1.0})

    if not outcomes:
        outcomes = parse_outcomes(desc)
    else:
        # kosten en items uit de beschrijving aanvullen waar acties ze niet gaven
        parsed = parse_outcomes(desc)
        have_gold_cost = any(o.get("type") == "gold" and float(o.get("amount", 0) or 0) < 0 for o in outcomes)
        have_items = any(o.get("type") in ("item", "items") for o in outcomes)
        for o in parsed:
            if o.get("type") == "gold" and float(o.get("amount", 0) or 0) < 0 and not have_gold_cost:
                outcomes.append(o)
            elif o.get("type") in ("item", "items") and not have_items:
                outcomes.append(o)
                have_items = True
    return outcomes


# ---------------------------------------------------------------------------
# Opties waarderen en rangschikken
# ---------------------------------------------------------------------------


def _option_parts(option: Any) -> tuple[str, str, str, list[dict[str, Any]] | None]:
    if isinstance(option, str):
        return "", option, option, None
    if isinstance(option, dict):
        oid = str(option.get("id") or option.get("template_id") or option.get("option_id") or "")
        title = str(option.get("title") or option.get("name") or oid)
        text = str(option.get("description") or option.get("text") or "")
        outcomes = option.get("outcomes")
        if isinstance(outcomes, (list, tuple)):
            return oid, title, text, [dict(o) if isinstance(o, dict) else {"type": "unknown", "text": str(o)} for o in outcomes]
        return oid, title, text, None
    oid = str(getattr(option, "id", "") or getattr(option, "template_id", "") or "")
    title = str(getattr(option, "title", "") or oid)
    text = str(getattr(option, "description", "") or "")
    outcomes = getattr(option, "outcomes", None)
    if isinstance(outcomes, (list, tuple)):
        return oid, title, text, [dict(o) if isinstance(o, dict) else {"type": "unknown", "text": str(o)} for o in outcomes]
    return oid, title, text, None


def _conditional_from_text(text: str) -> str | None:
    m = re.search(r"\(if you (?:have|are)\s+([^)]+)\)", text or "", flags=re.IGNORECASE)
    return m.group(1).strip() if m else None


def value_option(option: Any, ctx: ValuationContext) -> OptionValue:
    """Waardeer één optie (dict, SimpleCard of object met description/outcomes)."""
    oid, title, text, outcomes = _option_parts(option)
    if outcomes is None:
        outcomes = parse_outcomes(text)
    outcome_list = list(outcomes or [])
    result = value_outcomes(outcome_list, ctx)
    unscored = list(result["unscored"])
    if not outcome_list and text:
        unscored.append(f"geen herkenbare uitkomst: {text}")
    cost_gold = 0.0
    for outcome in outcome_list:
        if not isinstance(outcome, dict):
            continue
        if str(outcome.get("type") or "").lower() in ("gold", "cost_gold", "gold_cost"):
            amount = _num(outcome.get("amount", outcome.get("value")), 0.0) or 0.0
            if amount < 0:
                cost_gold += abs(amount)
    affordable = True
    if ctx.gold_balance is not None and cost_gold > ctx.gold_balance:
        affordable = False
    return OptionValue(
        option_id=oid,
        title=title,
        value=result["value"],
        parts=result["parts"],
        unscored=unscored,
        assumptions=result["assumptions"],
        conditional=_conditional_from_text(text),
        cost_gold=cost_gold,
        affordable=affordable,
    )


def rate_options(options: Iterable[Any], ctx: ValuationContext) -> list[OptionValue]:
    """Waardeer en rangschik opties: hoogste gezamenlijke waarde eerst."""
    values = [value_option(opt, ctx) for opt in (options or [])]
    values.sort(key=lambda v: (0 if v.affordable else 1, -v.value))
    for rank, val in enumerate(values, start=1):
        val.rank = rank
    return values
