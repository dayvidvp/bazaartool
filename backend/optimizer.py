"""Board placement optimizer, meta build matcher, and shop offer advisor."""

from __future__ import annotations

import os
import heapq
import itertools
import random
import re
import time
from collections import Counter, OrderedDict
from dataclasses import dataclass, field
from functools import cmp_to_key
from typing import Any

from . import choice_value, sim_eval
from .combat_sim import DEFAULT_PLAYER_HP, CombatantSpec, from_monster, from_run_state, simulate
from .config import MAX_BOARD_SLOTS, board_offset
from .gamedata import (
    CardItem,
    GameData,
    PositionalRule,
    SLOT_EFFECT_LABELS,
    SimpleCard,
    SkillCard,
    normalize_enchantment,
)
from .i18n import tr
from .log_watcher import OwnedItem

TIER_BONUS = {
    "Bronze": 2.0,
    "Silver": 6.0,
    "Gold": 11.0,
    "Diamond": 17.0,
    "Legendary": 22.0,
}

NEXT_TIER_MAP = {
    "Bronze": "Silver",
    "Silver": "Gold",
    "Gold": "Diamond",
}

TIER_ORDER = ("Bronze", "Silver", "Gold", "Diamond", "Legendary")

# Hysteresis thresholds for optimize_placement: keep the previous proposal
# unless a new board beats it by more than max(min_delta, rel_delta * prev_score).
HYSTERESIS_MIN_DELTA: float = 2.0
HYSTERESIS_REL_DELTA: float = 0.03

# Simulatie (HOME-208): de bordvolgorde, offers en het aankoopplan worden op
# gesimuleerde winstkans gerangschikt. De heuristiek blijft de kandidaatgenerator,
# tiebreaker en terugval wanneer de dekking te laag is of het budget op is.
def _env_topn(default: int = 3) -> int:
    """``BAZAAR_SIM_TOPN``: ongeldig of ``<= 0`` valt terug op de standaard (HOME-242)."""
    try:
        return max(1, int(os.environ.get("BAZAAR_SIM_TOPN", str(default))))
    except ValueError:
        return default


SIM_ORDER_CANDIDATES = _env_topn()  # top-N heuristische bordvolgordes die opnieuw gerangschikt worden (HOME-241: configureerbaar)
SIM_ORDER_MARGIN = 0.02  # minimale winstkanswinst om van de heuristiek-beste volgorde af te wijken
SIM_MIN_COVERAGE = 0.5  # minimaal aandeel gesimuleerde effecten voor een sim-score
SIM_BOARD_BUDGET_MS = 180.0  # totaal per optimize_placement (kandidaten + huidig bord)
SIM_ORDER_RUNS = 60  # runs per tegenstander bij bordvolgorde
SIM_OFFER_TOTAL_BUDGET_MS = 600.0  # totaal voor alle offers van één aanbeveling
SIM_OFFER_RUNS = 60
PLAN_SIM_BUDGET_MS = 450.0  # totaal voor het aankoopplan (combinaties)
PLAN_MAX_COMBOS = 31  # bovengrens aan combinaties dat doorgerekend wordt

# Vaste punten die de simulator nu zelf meerekent (HOME-208): verlaagd, zodat de
# heuristische score alleen nog als fallback/tiebreaker dient.
SCALING_POWER_BONUS = 3.0  # was 8.0
SELF_CHARGE_POWER_BONUS = 3.0  # was 9.0
OFFER_UPGRADE_BONUS = 12.0  # was 28.0
OFFER_UPGRADE_DELTA_FLOOR = 4.0  # was 10.0

# Fase- en economie-bewustzijn (HOME-210): vroeg in de run telt het bord van
# vandaag (tempo en inkomsten), laat tellen scaling en de eindbuild. Meta-builds
# wegen minder zwaar naarmate het bord verder van die build af staat of de build
# niet meer haalbaar is; de gesimuleerde winstkans blijft leidend.
# --- Meta-weging (HOME-246): alle gewichten hier, zodat ze makkelijk te tunen zijn ---
META_CONFIDENCE_RUNS = 500.0  # K in runs / (runs + K): weinig runs -> zwakke bonus
META_DELTA_POINTS = 6.0  # scorepunten per gemiddelde win boven het heldgemiddelde
META_TENWIN_POINTS = 10.0  # scorepunten per 10 procentpunt 10-win-rate boven META_TENWIN_BASE
META_TENWIN_BASE = 0.45
META_DAY_POINTS = 6.0  # dagspecifieke winrate van de kaart t.o.v. 50%
META_DAY_CONFIDENCE_BOARDS = 300.0
META_CARD_MAX_POINTS = 8.0  # harde grens op de totale bonus (scorepunten, 0..100-schaal)
META_SIM_WEIGHT = 0.4  # gewicht als de sim de volgorde bepaalt (de sim blijft leidend)
META_DECAY_PER_DAY = 0.04  # het gewicht neemt af naarmate de run vordert
META_MIN_WEIGHT = 0.4
META_PAIR_MIN_BOARDS = 200
META_PAIR_ADJACENT_POINTS = 6.0  # per paar: adjacent_share * (winrate - 0.5) * dit
META_PAIR_MAX_POINTS = 1.5  # per paar
META_PAIR_TOTAL_CAP = 4.0  # totaal per bord: tie-breaker, positionele regels gaan voor
META_ARCHETYPE_LIMIT = 4  # aantal bazaardb-archetypes dat als extra build meedoet
META_CORE_WEIGHT = 2  # kern-items wegen zwaarder dan supporting items
META_ENC_WINS_POINTS = 25.0  # per verwachte extra win (winsRest)
META_ENC_PICK_POINTS = 3.0  # (pickPct - 50) / 50 * dit
META_ENC_MAX_POINTS = 6.0
META_ENC_CONFIDENCE_SEEN = 200.0

PHASE_EARLY_MAX_DAY = 4
PHASE_LATE_MIN_DAY = 8
LEVEL_LATE = 10  # power spike op level 10; level 13 is de laatste
LEVEL_MID = 7  # power spike op level 4 en 7
EARLY_TEMPO_BONUS = 5.0
LATE_SCALING_BONUS = 5.0
ECONOMY_EARLY_BONUS = 8.0
ECONOMY_MID_BONUS = 4.0
ECONOMY_LATE_PENALTY = 2.0
GOLD_TIER_UNAVAILABLE_PENALTY = 8.0
SLOW_BOARD_AFTER_DAY = 6  # na dag 6 is een traag bord een echt probleem
SLOW_BOARD_FIRST_FIRE_MS = 5000.0  # eerste item vuurt pas na 5 seconden

# Aangenomen winkelprijzen per tier (x het aantal slots: Small=1, Medium=2, Large=3).
_TIER_PRICE_MULTIPLIER: dict[str, int] = {
    "Bronze": 1,
    "Silver": 2,
    "Gold": 4,
    "Diamond": 8,
    "Legendary": 16,
}

_UPGRADE_TAG_KEYWORDS: tuple[tuple[str, str], ...] = (
    ("weapon", "Weapon"),
    ("burn", "Burn"),
    ("poison", "Poison"),
    ("shield", "Shield"),
    ("heal", "Heal"),
    ("regen", "Regen"),
    ("ammo", "Ammo"),
    ("flying", "Flying"),
    ("food", "Food"),
    ("friend", "Friend"),
    ("instrument", "Instrument"),
    ("property", "Property"),
    ("relic", "Relic"),
    ("tech", "Tech"),
    ("tool", "Tool"),
    ("aquatic", "Aquatic"),
    ("potion", "Potion"),
    ("dragon", "Dragon"),
    ("core", "Core"),
    ("loot", "Loot"),
    ("apparel", "Apparel"),
    ("toy", "Toy"),
)

PRODUCER_PAIRS = [
    ("Burn", "Burn"),
    ("Poison", "Poison"),
    ("Haste", "Haste"),
    ("Crit", "Crit"),
    ("Slow", "Slow"),
    ("Freeze", "Freeze"),
    ("Shield", "Shield"),
    ("Heal", "Heal"),
    ("Regen", "Regen"),
    ("Flying", "Flying"),
    ("Rage", "Rage"),
    ("Ammo", "Ammo"),
]

_POSITION_MODES = (
    "Neighbor",
    "LeftCard",
    "RightCard",
    "AllLeftCards",
    "AllRightCards",
    "LeftMostCard",
    "RightMostCard",
)


def _mode_label(mode: str, default: str | None = None) -> str:
    """Taalafhankelijke omschrijving van een positionele target-mode."""
    if mode in _POSITION_MODES:
        return tr(f"pos.{mode}")
    return default if default is not None else tr("pos.default")


def _set_verdict(rec: dict[str, Any], key: str, level: str) -> None:
    """Zet het vertaalde verdict plus een taalonafhankelijk niveau (best/strong/situational/skip)."""
    rec["verdict"] = tr(key)
    rec["verdict_level"] = level


def card_matches_condition(
    card: CardItem, cond: dict[str, Any] | None, tier: str | None = None
) -> bool:
    if not cond:
        return True
    ctype = cond.get("$type", "")

    if ctype == "TCardConditionalAnd":
        subs = cond.get("Conditions") or []
        return all(card_matches_condition(card, s, tier) for s in subs)

    if ctype == "TCardConditionalOr":
        subs = cond.get("Conditions") or []
        return any(card_matches_condition(card, s, tier) for s in subs) if subs else True

    if ctype == "TCardConditionalNot":
        return not card_matches_condition(card, cond.get("Condition"), tier)

    if ctype == "TCardConditionalTag":
        req_tags = set(cond.get("Tags") or [])
        op = cond.get("Operator", "Any")
        card_tags = set(card.tags)
        if op == "All":
            res = req_tags.issubset(card_tags)
        elif op == "None":
            res = not bool(req_tags & card_tags)
        else:
            res = bool(req_tags & card_tags)
        return (not res) if cond.get("IsNot") else res

    if ctype == "TCardConditionalHiddenTag":
        req = set(cond.get("Tags") or [])
        op = cond.get("Operator", "Any")
        ht = set(card.hidden_tags)
        if op == "All":
            res = req.issubset(ht)
        elif op == "None":
            res = not bool(req & ht)
        else:
            res = bool(req & ht)
        return (not res) if cond.get("IsNot") else res

    if ctype == "TCardConditionalSize":
        sizes = set(cond.get("Sizes") or [])
        res = card.size in sizes
        return (not res) if cond.get("IsNot") else res

    if ctype == "TCardConditionalCanCrit":
        has_crit = (
            card.cooldown_ms > 0
            or "Damage" in card.produces
            or "Burn" in card.produces
            or "Poison" in card.produces
            or "Shield" in card.produces
            or "Heal" in card.produces
            or "Crit" in card.hidden_tags
        )
        return (not has_crit) if cond.get("IsNot") else has_crit

    if ctype == "TCardConditionalAttribute":
        attr = cond.get("Attribute", "")
        op = cond.get("ComparisonOperator", "GreaterThan")
        val = cond.get("ComparisonValue")
        if isinstance(val, dict):
            val = val.get("Value", 0)
        val = float(val or 0)
        attrs = card.tier_attributes.get(tier or card.starting_tier, {})
        if attr == "CooldownMax":
            cur = float(attrs.get("CooldownMax", card.cooldown_ms))
        elif attr in attrs:
            cur = float(attrs[attr] or 0)
        elif attr in card.hidden_tags or attr in card.produces:
            cur = 1.0
        else:
            cur = 0.0
        if op == "GreaterThan":
            res = cur > val
        elif op == "GreaterThanOrEqual":
            res = cur >= val
        elif op == "LessThan":
            res = cur < val
        elif op == "LessThanOrEqual":
            res = cur <= val
        elif op == "NotEqual":
            res = cur != val
        else:
            res = cur == val
        return (not res) if cond.get("IsNot") else res

    return True


def _build_meta_counts(builds: list[dict[str, Any]] | None) -> dict[str, int]:
    counts: dict[str, int] = {}
    if not builds:
        return counts
    for b in builds:
        for tid in b.get("item_ids") or []:
            counts[tid] = counts.get(tid, 0) + 1
    return counts


def _meta_day_weight(day: int) -> float:
    return max(META_MIN_WEIGHT, 1.0 - META_DECAY_PER_DAY * (max(1, int(day or 1)) - 1))


def _meta_card_bonus(
    meta_stats: Any, hero: str, card_id: str, day: int
) -> tuple[float, dict[str, Any] | None]:
    """Begrensde scorebonus (punten) uit de meta-statistiek van een kaart; alleen lookups.

    Geeft ``(0.0, None)`` zonder store of zonder gegevens voor de kaart.
    """
    if meta_stats is None or not getattr(meta_stats, "loaded", False) or not card_id:
        return 0.0, None
    stat = meta_stats.card_stat(hero, card_id)
    if not stat:
        return 0.0, None
    runs = float(stat.get("runs") or 0)
    conf = runs / (runs + META_CONFIDENCE_RUNS) if runs > 0 else 0.0
    pts = float(stat.get("delta") or 0.0) * META_DELTA_POINTS
    tw = stat.get("ten_win_rate")
    if tw is not None:
        pts += (float(tw) - META_TENWIN_BASE) * 10.0 * META_TENWIN_POINTS
    pts *= conf
    dw = meta_stats.card_day_winrate(hero, card_id, day)
    if dw:
        boards = float(dw["boards"])
        pts += (float(dw["winrate"]) - 0.5) * META_DAY_POINTS * boards / (boards + META_DAY_CONFIDENCE_BOARDS)
    pts = max(-META_CARD_MAX_POINTS, min(META_CARD_MAX_POINTS, pts))
    return pts, stat


def _meta_card_reason(key: str, stat: dict[str, Any]) -> str:
    runs = int(stat.get("runs") or 0)
    runs_txt = f"{runs / 1000:.0f}k" if runs >= 1000 else str(runs)
    return tr(key, delta=f"{float(stat.get('delta') or 0.0):+.1f}", runs=runs_txt)


def _meta_pair_bonus(order: list[tuple[OwnedItem, CardItem]], ctx: Any) -> float:
    """Kleine bonus voor buurparen die volgens bazaardb vaak naast elkaar staan en winnen."""
    meta = getattr(ctx, "meta_stats", None)
    if meta is None or len(order) < 2:
        return 0.0
    hero = ctx.meta_hero
    total = 0.0
    for i in range(len(order) - 1):
        st = meta.pair_stat(hero, order[i][0].template_id, order[i + 1][0].template_id)
        if not st or st["boards"] < META_PAIR_MIN_BOARDS or st["winrate"] is None:
            continue
        share = st["adjacent_share"] or 0.0
        pts = share * (st["winrate"] - 0.5) * META_PAIR_ADJACENT_POINTS
        total += max(-META_PAIR_MAX_POINTS, min(META_PAIR_MAX_POINTS, pts))
    return max(-META_PAIR_TOTAL_CAP, min(META_PAIR_TOTAL_CAP, total))


def run_phase(day: int = 1, level: int | None = None) -> str:
    """Runfase: ``early`` (dagen 1-4), ``mid`` (5-7) of ``late`` (vanaf dag 8 / level 10)."""
    d = max(1, int(day or 1))
    lv = int(level) if level is not None else None
    if d >= PHASE_LATE_MIN_DAY or (lv is not None and lv >= LEVEL_LATE):
        return "late"
    if d <= PHASE_EARLY_MAX_DAY and (lv is None or lv < LEVEL_MID):
        return "early"
    return "mid"


def _is_income_card(card: CardItem) -> bool:
    """Inkomsten-/economie-item (goud, Income, Spare Change, Value-handel) uit de speldata."""
    tags = set(card.tags) | set(card.hidden_tags)
    text = " ".join(card.tooltips).lower()
    if "Income" in tags or "Gold" in tags:
        return True
    if any(k in text for k in ("income", "spare change", "sells for gold")):
        return True
    # Niet-gevechtsitems met een economische waarde (goud/Value/sell) tellen als
    # inkomsten-item; gevechtsitems met EconomyReference (bv. Value-scaling) niet.
    if card.is_combat_item:
        return False
    return bool(tags & {"EconomyReference", "Value"}) or "value" in text or "sell" in text


def _economy_points(card: CardItem, day: int = 1, level: int | None = None) -> float:
    """Heuristische waarde van een inkomsten-item in deze runfase."""
    if not _is_income_card(card):
        return 0.0
    phase = run_phase(day, level)
    if phase == "early":
        return ECONOMY_EARLY_BONUS
    if phase == "mid":
        return ECONOMY_MID_BONUS
    return 0.0


def _shop_tier_chance(gamedata: GameData | None, day: int, tier: str) -> float | None:
    if gamedata is None:
        return None
    getter = getattr(gamedata, "shop_tier_chance", None)
    if getter is None:
        return None
    try:
        return getter(day, tier)
    except Exception:  # noqa: BLE001 - speldata-tabel mag ontbreken
        return None


def _build_weight(
    build: dict[str, Any],
    owned_items: list[OwnedItem],
    gamedata: GameData | None,
    day: int,
    phase: str,
) -> float:
    """Gewicht (0..1) van een meta-build voor deze run-state.

    * een build die nog niet begonnen is (geen enkel item in bezit) weegt licht:
      eerst de carry vinden, de build niet forceren;
    * naarmate het bord minder van de build heeft, daalt het gewicht;
    * ontbrekende items waarvan de shop-tierkans vandaag nul is (bv. Gold vóór
      dag 6) maken de build minder haalbaar; laat in de run zakt het gewicht dan
      extra weg.
    """
    item_ids = [tid for tid in (build.get("item_ids") or []) if tid]
    if not item_ids:
        return 0.0
    owned_ids = {o.template_id for o in owned_items}
    owned_hits = [tid for tid in item_ids if tid in owned_ids]
    missing = [tid for tid in item_ids if tid not in owned_ids]
    owned_frac = len(owned_hits) / len(item_ids)

    reach_scores: list[float] = []
    for tid in missing:
        card = gamedata.get_item(tid) if gamedata is not None else None
        tier = card.starting_tier if card is not None else "Bronze"
        chance = _shop_tier_chance(gamedata, day, tier)
        if chance is None:
            reach_scores.append(0.6 if phase != "late" else 0.3)
        elif chance <= 0.0:
            reach_scores.append(0.0)
        else:
            reach_scores.append(min(1.0, 0.4 + chance))
    reach = (sum(reach_scores) / len(reach_scores)) if reach_scores else 1.0
    coverage = (len(owned_hits) + sum(reach_scores)) / len(item_ids)

    if not owned_hits:
        base = {"early": 0.25, "mid": 0.15, "late": 0.0}[phase]
        return round(max(0.0, min(1.0, base * coverage)), 3)

    # Vroeg: alleen een build die al (bijna) compleet is telt vol; een half
    # opgebouwde build mag het bord van vandaag niet domineren. Later telt de
    # eindbuild zwaarder, zolang de ontbrekende items nog haalbaar zijn.
    if phase == "early":
        base = owned_frac ** 2
    elif phase == "mid":
        base = 0.5 + 0.5 * owned_frac
    else:
        base = 0.4 + 0.6 * owned_frac
    weight = base * (0.5 + 0.5 * coverage)
    if phase == "late" and coverage < 0.5:
        weight *= 0.5
    return round(max(0.0, min(1.0, weight)), 3)


def _weighted_meta_counts(
    builds: list[dict[str, Any]] | None,
    owned_items: list[OwnedItem],
    gamedata: GameData | None,
    day: int = 1,
    level: int | None = None,
) -> dict[str, float]:
    """Meta-tellingen gewogen per build op basis van huidig bord, dag en haalbaarheid."""
    counts: dict[str, float] = {}
    if not builds:
        return counts
    phase = run_phase(day, level)
    for b in builds:
        weight = _build_weight(b, owned_items, gamedata, day, phase)
        if weight <= 0.0:
            continue
        for tid in b.get("item_ids") or []:
            counts[tid] = counts.get(tid, 0.0) + weight
    return counts


def _card_first_fire_ms(owned: OwnedItem, card: CardItem) -> float | None:
    if not card.is_combat_item:
        return None
    attrs = (
        card.tier_attributes.get(owned.tier)
        or card.tier_attributes.get(card.starting_tier)
        or {}
    )
    cooldown = attrs.get("CooldownMax")
    try:
        ms = float(cooldown) if cooldown is not None else 0.0
    except (TypeError, ValueError):
        ms = 0.0
    if ms <= 0.0:
        ms = float(card.cooldown_ms or 0)
    return ms if ms > 0.0 else None


def first_fire_ms(order: list[tuple[OwnedItem, CardItem]]) -> float | None:
    """Geschatte tijd tot het eerste combat-item vuurt (laagste cooldown op het bord)."""
    times = [ms for o, c in order if (ms := _card_first_fire_ms(o, c)) is not None]
    return min(times) if times else None


def slow_board_ms(order: list[tuple[OwnedItem, CardItem]], day: int) -> float | None:
    """Geeft de eerste-vertrektijd als het bord na dag 6 te traag is (>= 5 s), anders None."""
    if int(day or 1) <= SLOW_BOARD_AFTER_DAY:
        return None
    ms = first_fire_ms(order)
    if ms is not None and ms >= SLOW_BOARD_FIRST_FIRE_MS:
        return ms
    return None


# Punten per enchantment; Shiny en Radiant hangen van de kaart af en staan in
# _enchantment_points. Module-niveau zodat de dict niet per aanroep wordt opgebouwd.
_ENCHANT_POINTS: dict[str, float] = {
    "Obsidian": 10.0,
    "Icy": 10.0,
    "Turbo": 8.5,
    "Heavy": 7.5,
    "Deadly": 7.5,
    "Fiery": 6.5,
    "Toxic": 6.5,
    "Shielded": 6.5,
    "Restorative": 6.5,
    "Mossy": 6.5,
    "Golden": 4.5,
}
_ENCHANT_DEFAULT_POINTS = 5.0


def _enchantment_points(ench: str, card: CardItem) -> float:
    """Punten voor één enchantment op deze kaart."""
    if ench == "Shiny":
        return 11.0 if card.cooldown_ms > 0 else 3.0
    if ench == "Radiant":
        if card.has_scaling or card.slots >= 2 or card.has_self_charge_trigger:
            return 8.0
        return 4.0
    return _ENCHANT_POINTS.get(ench, _ENCHANT_DEFAULT_POINTS)


def compute_item_combat_power(
    owned: OwnedItem,
    card: CardItem,
    meta_counts: dict[str, int] | None = None,
) -> float:
    if not card.is_combat_item:
        return -30.0

    attrs = (
        card.tier_attributes.get(owned.tier)
        or card.tier_attributes.get(card.starting_tier)
        or {}
    )
    sec = max(1.5, float(attrs.get("CooldownMax") or card.cooldown_ms or 5000) / 1000.0)
    multicast = max(1, int(attrs.get("Multicast") or 1))

    dmg = float(attrs.get("DamageAmount") or 0)
    burn = float(attrs.get("BurnApplyAmount") or 0) * 3.2
    poison = float(attrs.get("PoisonApplyAmount") or 0) * 3.8
    shield = float(attrs.get("ShieldApplyAmount") or 0) * 0.9
    heal = float(attrs.get("HealAmount") or 0) * 0.8 + float(
        attrs.get("RegenApplyAmount") or 0
    ) * 2.5

    dps_val = ((dmg + burn + poison + shield + heal) * multicast) / sec
    score = min(26.0, dps_val * 0.65)
    score += TIER_BONUS.get(owned.tier, 2.0)

    if card.has_scaling:
        score += SCALING_POWER_BONUS
    if card.has_self_charge_trigger:
        score += SELF_CHARGE_POWER_BONUS
    if "Slow" in card.produces or "Freeze" in card.produces:
        score += 5.0
    if meta_counts:
        score += min(8.0, meta_counts.get(card.id, 0) * 1.5)

    ench = owned.enchantment or card.active_enchantment
    if ench:
        score += _enchantment_points(ench, card)
    return score


def _has_neighbor_self_charge(card: CardItem) -> bool:
    if not card.has_self_charge_trigger:
        return False
    return any(
        r.is_combat and r.role == "trigger" and r.target_mode == "Neighbor"
        for r in card.positional_rules
    )


def _rule_weight(
    rule: PositionalRule,
    target_owned: OwnedItem,
    target_card: CardItem,
) -> float:
    if not rule.is_combat:
        return 0.0

    if rule.role == "trigger":
        if target_card.cooldown_ms <= 0:
            return 0.0
        speed = min(2.2, 5000.0 / max(1500, target_card.cooldown_ms))
        mult = 1.0
        if target_card.has_self_charge_trigger:
            mult *= 1.6
        t_attrs = target_card.tier_attributes.get(target_owned.tier) or {}
        if int(t_attrs.get("Multicast") or 1) > 1 or target_owned.enchantment == "Shiny":
            mult *= 1.25
        return 10.0 * speed * mult * rule.polarity

    at = rule.action_type
    if at in ("TActionCardCharge", "TActionCardHaste", "TActionCardReload", "TActionCardFlyingStart"):
        if target_card.cooldown_ms <= 0:
            return 0.0
        base = {"TActionCardCharge": 14.0, "TActionCardHaste": 12.0, "TActionCardReload": 10.0, "TActionCardFlyingStart": 8.0}[at]
        if target_card.has_self_charge_trigger or target_card.has_scaling:
            base *= 1.45
        return base * rule.polarity

    if at in ("TAuraActionCardModifyAttribute", "TActionCardModifyAttribute"):
        if rule.attribute in ("CooldownMax", "Multicast"):
            if target_card.cooldown_ms <= 0:
                return 0.0
            base = 13.0
            if target_card.has_self_charge_trigger or target_card.has_scaling:
                base *= 1.45
            return base * rule.polarity
        return 9.0 * rule.polarity

    return 7.0 * rule.polarity


@dataclass
class _RuleEntry:
    """Eén combat-positionele regel met een cache van gewicht per doelwit-item."""

    rule: PositionalRule
    mode: int
    weights: dict[int, float] = field(default_factory=dict)


# Doelwit-modes als int, zodat de score-lus geen strings hoeft te vergelijken.
_MODE_NEIGHBOR = 0
_MODE_LEFT_CARD = 1
_MODE_RIGHT_CARD = 2
_MODE_ALL_LEFT = 3
_MODE_ALL_RIGHT = 4
_MODE_LEFT_MOST = 5
_MODE_RIGHT_MOST = 6
_MODE_UNKNOWN = -1
_MODE_CODES = {
    "Neighbor": _MODE_NEIGHBOR,
    "LeftCard": _MODE_LEFT_CARD,
    "RightCard": _MODE_RIGHT_CARD,
    "AllLeftCards": _MODE_ALL_LEFT,
    "AllRightCards": _MODE_ALL_RIGHT,
    "LeftMostCard": _MODE_LEFT_MOST,
    "RightMostCard": _MODE_RIGHT_MOST,
}


@dataclass
class _ItemInfo:
    """Kaartgebonden gegevens die binnen één optimalisatie niet veranderen.

    ``card`` houdt de kaart vast zolang de cache bestaat, zodat de op ``id()``
    gebaseerde sleutels niet hergebruikt kunnen worden.
    """

    card: CardItem
    tags: tuple[str, ...]
    produces: frozenset[str]
    references: frozenset[str]
    neighbor_charge: bool
    rules: tuple[_RuleEntry, ...]
    refs_heated: bool
    refs_chilled: bool


# Bovengrens aan het scoregeheugen per optimalisatie; daarna alleen nog caches.
_SCORE_MEMO_LIMIT = 30000


class _BoardScoring:
    """Caches voor één ``optimize_placement``-aanroep.

    ``compute_item_combat_power`` is per item constant en ``card_matches_condition``
    per kaart/conditie-paar, maar ``score_board_order`` wordt tienduizenden keren
    met dezelfde items aangeroepen. Deze klasse berekent die waarden één keer en
    laat het scoren daarna alleen nog dict-lookups doen. De waarden komen uit
    dezelfde functies met dezelfde invoer, dus de scores blijven bit-identiek.
    """

    __slots__ = (
        "meta_counts",
        "_info",
        "_power",
        "_matches",
        "_skill_values",
        "_fully_primed",
        "memo",
        "order_cache",
        "_meta_sig",
        "meta_stats",
        "meta_hero",
    )

    def __init__(
        self,
        meta_counts: dict[str, int] | None = None,
        pairs: list[tuple[OwnedItem, CardItem]] | None = None,
        skills: list[SkillCard] | None = None,
    ) -> None:
        self.meta_counts = meta_counts
        self._info: dict[int, _ItemInfo] = {}
        self._power: dict[int, float] = {}
        self._matches: dict[tuple[int, str | None, int], bool] = {}
        self._skill_values: dict[tuple[int, int, str, str], float] = {}
        self._fully_primed = False
        self.memo: dict[tuple[Any, ...], tuple[float, float, float, float]] = {}
        # Door de aanroeper gedeelde cache van ``find_top_orders``-resultaten (HOME-242).
        self.order_cache: dict[tuple[Any, ...], Any] | None = None
        self._meta_sig: tuple[Any, ...] | None = None
        self.meta_stats: Any = None  # HOME-246: optionele MetaStatsStore voor de paar-bonus
        self.meta_hero = ""
        if pairs:
            self.prime(pairs, skills)
            self._fully_primed = True

    def meta_signature(self) -> tuple[Any, ...]:
        if self._meta_sig is None:
            self._meta_sig = tuple(sorted((self.meta_counts or {}).items()))
        return self._meta_sig

    def prime(
        self,
        pairs: list[tuple[OwnedItem, CardItem]],
        skills: list[SkillCard] | None = None,
    ) -> None:
        """Vult de power- en match-tabellen één keer voor de hele optimalisatie."""
        conds: dict[int, dict[str, Any] | None] = {}
        for _owned, card in pairs:
            info = self.info(card)
            for entry in info.rules:
                conds.setdefault(id(entry.rule.condition), entry.rule.condition)
        for sk in skills or []:
            for rule in sk.positional_rules:
                conds.setdefault(id(rule.condition), rule.condition)
            for srule in sk.section_rules:
                conds.setdefault(id(srule.condition), srule.condition)

        for owned, card in pairs:
            self.power(owned, card)
            for cond in conds.values():
                self.matches(card, cond, owned.tier)
        for _src_owned, src_card in pairs:
            for entry in self.info(src_card).rules:
                for tgt_owned, tgt_card in pairs:
                    self.rule_weight(entry, tgt_owned, tgt_card)

    def ensure(
        self,
        order: list[tuple[OwnedItem, CardItem]],
        skills: list[SkillCard] | None = None,
        owned_ids: list[int] | None = None,
    ) -> None:
        """Zorgt dat alle paren van deze volgorde in de tabellen staan."""
        if self._fully_primed:
            power = self._power
            ids = owned_ids if owned_ids is not None else [id(o) for o, _ in order]
            for oid in ids:
                if oid not in power:
                    self.prime(order, skills)
                    return
            return
        self.prime(order, skills)

    def info(self, card: CardItem) -> _ItemInfo:
        key = id(card)
        info = self._info.get(key)
        if info is None:
            info = _ItemInfo(
                card=card,
                tags=tuple(t for t in card.tags if t != "Loot"),
                produces=frozenset(card.produces),
                references=frozenset(card.references),
                neighbor_charge=_has_neighbor_self_charge(card),
                rules=tuple(
                    _RuleEntry(
                        rule=rule,
                        mode=_MODE_CODES.get(rule.target_mode, _MODE_UNKNOWN),
                    )
                    for rule in card.positional_rules
                    if rule.is_combat
                ),
                refs_heated="Heated" in card.references
                or "HeatedReference" in card.hidden_tags,
                refs_chilled="Chilled" in card.references
                or "ChilledReference" in card.hidden_tags,
            )
            self._info[key] = info
        return info

    def power(self, owned: OwnedItem, card: CardItem) -> float:
        key = id(owned)
        val = self._power.get(key)
        if val is None:
            val = compute_item_combat_power(owned, card, self.meta_counts)
            self._power[key] = val
        return val

    def matches(
        self, card: CardItem, cond: dict[str, Any] | None, tier: str | None
    ) -> bool:
        key = (id(card), tier, 0 if cond is None else id(cond))
        val = self._matches.get(key)
        if val is None:
            val = card_matches_condition(card, cond, tier)
            self._matches[key] = val
        return val

    def rule_weight(
        self, entry: _RuleEntry, owned: OwnedItem, card: CardItem
    ) -> float:
        key = id(owned)
        val = entry.weights.get(key)
        if val is None:
            if self.matches(card, entry.rule.condition, owned.tier):
                val = _rule_weight(entry.rule, owned, card)
            else:
                val = 0.0
            entry.weights[key] = val
        return val

    def skill_value(
        self, rule: PositionalRule, owned: OwnedItem, card: CardItem
    ) -> float:
        """Positiebijdrage van een skill-regel voor dit doelwit-item."""
        key = (id(rule), id(card), owned.tier, owned.enchantment)
        val = self._skill_values.get(key)
        if val is None:
            ench_q = (
                0.35
                if owned.enchantment in ("Shiny", "Obsidian", "Deadly", "Radiant")
                else (0.20 if owned.enchantment else 0.0)
            )
            q = (
                1.0
                + (0.45 if card.has_self_charge_trigger else 0.0)
                + (0.35 if card.has_scaling else 0.0)
                + ench_q
                + min(0.5, 2500.0 / max(1500, card.cooldown_ms or 5000))
            )
            val = (14.0 * q) * rule.polarity
            self._skill_values[key] = val
        return val


def _card_matches_note(card: CardItem, note_key: str) -> bool:
    if note_key == "Note_A":
        return "Weapon" in card.tags
    if note_key == "Note_B":
        return "Burn" in card.hidden_tags or "Burn" in card.produces
    if note_key == "Note_C":
        return "Slow" in card.hidden_tags or "Slow" in card.produces
    if note_key == "Note_D":
        return (
            "Shield" in card.hidden_tags
            or "ShieldReference" in card.hidden_tags
            or "Shield" in card.produces
        )
    if note_key == "Note_E":
        return bool({"Heal", "Regen"} & (set(card.hidden_tags) | set(card.produces)))
    if note_key == "Note_F":
        return "Haste" in card.hidden_tags or "Haste" in card.produces
    if note_key == "Note_G":
        return (
            "Tempo" in card.tags
            or "Tempo" in card.hidden_tags
            or "TempoReference" in card.hidden_tags
        )
    return False


def _targets_for_rule(
    idx: int,
    n: int,
    rule: PositionalRule,
    slot_starts: list[int] | None = None,
    order: list[tuple[OwnedItem, CardItem]] | None = None,
) -> list[int]:
    mode = rule.target_mode
    left_adj = idx - 1 >= 0
    right_adj = idx + 1 < n
    if slot_starts is not None and order is not None:
        if left_adj:
            left_adj = slot_starts[idx - 1] + order[idx - 1][1].slots == slot_starts[idx]
        if right_adj:
            right_adj = slot_starts[idx] + order[idx][1].slots == slot_starts[idx + 1]

    out: list[int] = []
    if mode == "Neighbor":
        if left_adj:
            out.append(idx - 1)
        if right_adj:
            out.append(idx + 1)
        if rule.include_origin:
            out.append(idx)
    elif mode == "LeftCard":
        if left_adj:
            out.append(idx - 1)
    elif mode == "RightCard":
        if right_adj:
            out.append(idx + 1)
    elif mode == "AllLeftCards":
        out.extend(range(0, idx))
        if rule.include_origin:
            out.append(idx)
    elif mode == "AllRightCards":
        if rule.include_origin:
            out.append(idx)
        out.extend(range(idx + 1, n))
    elif mode == "LeftMostCard":
        if n > 0:
            out.append(0)
    elif mode == "RightMostCard":
        if n > 0:
            out.append(n - 1)
    return out


def _describe_rule_effect(rule: PositionalRule) -> str:
    if rule.role == "trigger":
        return tr("effect.trigger")
    at = rule.action_type
    if at == "TActionCardCharge":
        return "Charge"
    if at == "TActionCardHaste":
        return "Haste"
    if at == "TActionCardReload":
        return "Reload"
    if at == "TActionCardFlyingStart":
        return "Flying"
    if rule.attribute == "CooldownMax":
        return tr("effect.cooldown_reduction") if rule.polarity > 0 else tr("effect.cooldown_increase")
    if rule.attribute:
        return f"{rule.attribute} {'buff' if rule.polarity > 0 else 'debuff'}"
    return tr("effect.synergy")


def _skill_target_index(
    order: list[tuple[OwnedItem, CardItem]],
    rule: PositionalRule,
    ctx: _BoardScoring | None = None,
) -> int | None:
    indices = range(len(order)) if rule.target_mode == "LeftMostCard" else range(len(order) - 1, -1, -1)
    needs_active = rule.role == "trigger" or rule.attribute in (
        "CooldownMax",
        "PercentCooldownReduction",
        "FlatCooldownReduction",
        "PercentFreezeReduction",
        "CritChance",
        "DamageAmount",
        "BurnApplyAmount",
        "PoisonApplyAmount",
        "ShieldApplyAmount",
    )
    for idx in indices:
        owned, card = order[idx]
        if needs_active and card.cooldown_ms <= 0:
            continue
        if ctx is not None:
            if ctx.matches(card, rule.condition, owned.tier):
                return idx
        elif card_matches_condition(card, rule.condition, owned.tier):
            return idx
    return None


_SECTION_EXTRA_ATTRIBUTES = frozenset(
    {
        "CooldownMax",
        "PercentCooldownReduction",
        "FlatCooldownReduction",
        "DamageAmount",
        "BurnApplyAmount",
        "PoisonApplyAmount",
        "Lifesteal",
        "CritChance",
    }
)


def _board_synergy_power(
    order: list[tuple[OwnedItem, CardItem]],
    ctx: _BoardScoring,
    info_in_order: list[_ItemInfo],
    owned_ids: list[int],
    skills: list[SkillCard] | None,
) -> tuple[float, float]:
    """Board-brede synergy en combat power; hangt niet van de bordvolgorde af.

    Apart gehouden zodat de subset-selectie alleen dit deel hoeft te berekenen;
    de optelsom en dus de score blijven identiek aan ``score_board_order``.
    """
    # Onafhankelijk van de volgorde: de local search scoort dezelfde set telkens opnieuw.
    # Met ``order_cache`` (HOME-242) deelt recommend_offers dit over previews heen; de sleutel
    # gebruikt instance-gegevens i.p.v. ``id()``, want de preview-objecten leven maar kort.
    if ctx.order_cache is not None:
        store: dict[tuple[Any, ...], Any] = ctx.order_cache
        sp_key: tuple[Any, ...] = (
            "sp",
            ctx.meta_signature(),
            tuple(sk.id for sk in skills or []),
            frozenset((o.instance_id, o.template_id, o.tier, o.enchantment) for o, _ in order),
        )
    else:
        store = ctx.memo
        sp_key = ("sp", frozenset(owned_ids))
    sp_hit = store.get(sp_key)
    if sp_hit is not None:
        return sp_hit  # type: ignore[no-any-return]
    syn_score = 0.0
    if skills:
        matches = ctx._matches
        card_ids = [id(c) for _, c in order]
        for sk in skills:
            for srule in sk.section_rules:
                if not srule.is_combat:
                    continue
                cond_key = 0 if srule.condition is None else id(srule.condition)
                matched_cnt = 0
                for (o, c), cid in zip(order, card_ids):
                    key = (cid, o.tier, cond_key)
                    hit = matches.get(key)
                    if hit is None:
                        hit = ctx.matches(c, srule.condition, o.tier)
                    if hit:
                        matched_cnt += 1
                if matched_cnt > 0:
                    extra = 1.5 if srule.attribute in _SECTION_EXTRA_ATTRIBUTES else 0.0
                    syn_score += min(36.0, matched_cnt * (7.5 + extra)) * srule.polarity

    tag_counts: dict[str, int] = {}
    all_produces: set[str] = set()
    all_references: set[str] = set()
    power_score = 0.0
    power_by_owned = ctx._power

    for info, oid in zip(info_in_order, owned_ids):
        power_score += power_by_owned[oid]
        for t in info.tags:
            tag_counts[t] = tag_counts.get(t, 0) + 1
        all_produces.update(info.produces)
        all_references.update(info.references)

    for t, cnt in tag_counts.items():
        if cnt >= 2:
            syn_score += (cnt - 1) * 3.2
        if t in all_references:
            syn_score += cnt * 2.5

    for prod, ref in PRODUCER_PAIRS:
        if prod in all_produces and ref in all_references:
            syn_score += 5.5

    if len(store) < _SCORE_MEMO_LIMIT:
        store[sp_key] = (syn_score, power_score)
    return syn_score, power_score


def score_board_order(
    order: list[tuple[OwnedItem, CardItem]],
    meta_counts: dict[str, int] | None = None,
    skills: list[SkillCard] | None = None,
    slot_effects: dict[int, str] | None = None,
    slot_starts: list[int] | None = None,
    ctx: _BoardScoring | None = None,
) -> tuple[float, float, float, float]:
    """Scoort een bordvolgorde; ``ctx`` hergebruikt de voorberekende tabellen."""
    n = len(order)
    if n == 0:
        return (0.0, 0.0, 0.0, 0.0)

    if ctx is None:
        ctx = _BoardScoring(meta_counts)

    if slot_starts is not None and len(slot_starts) == n:
        starts = list(slot_starts)
    else:
        starts = []
        cur_s = 0
        for _, c in order:
            starts.append(cur_s)
            cur_s += max(1, c.slots)

    owned_ids = [id(o) for o, _ in order]

    # Dezelfde volgorde + starts binnen één optimalisatie geeft altijd dezelfde
    # score; de local search vraagt die vaak opnieuw op.
    memo_key = (
        tuple(owned_ids),
        tuple(starts),
        id(skills),
        id(slot_effects),
    )
    cached = ctx.memo.get(memo_key)
    if cached is not None:
        return cached

    ctx.ensure(order, skills, owned_ids)
    infos = ctx._info
    power_by_owned = ctx._power
    info_in_order: list[_ItemInfo] = []
    for _, card in order:
        info = infos.get(id(card))
        info_in_order.append(info if info is not None else ctx.info(card))

    pos_score = 0.0
    for i in range(n):
        card_i = order[i][1]
        left_adj = i > 0 and starts[i - 1] + order[i - 1][1].slots == starts[i]
        right_adj = i + 1 < n and starts[i] + card_i.slots == starts[i + 1]
        iid = owned_ids[i]
        # Dezelfde volgorde van doelwitten als _targets_for_rule, maar zonder
        # lijstopbouw: de gewichten staan al in de tabel.
        for entry in info_in_order[i].rules:
            weights = entry.weights
            mode = entry.mode
            if mode == _MODE_NEIGHBOR:
                if left_adj:
                    pos_score += weights[owned_ids[i - 1]]
                if right_adj:
                    pos_score += weights[owned_ids[i + 1]]
                if entry.rule.include_origin:
                    pos_score += weights[iid]
            elif mode == _MODE_LEFT_CARD:
                if left_adj:
                    pos_score += weights[owned_ids[i - 1]]
            elif mode == _MODE_RIGHT_CARD:
                if right_adj:
                    pos_score += weights[owned_ids[i + 1]]
            elif mode == _MODE_ALL_LEFT:
                for j in range(i):
                    pos_score += weights[owned_ids[j]]
                if entry.rule.include_origin:
                    pos_score += weights[iid]
            elif mode == _MODE_ALL_RIGHT:
                if entry.rule.include_origin:
                    pos_score += weights[iid]
                for j in range(i + 1, n):
                    pos_score += weights[owned_ids[j]]
            elif mode == _MODE_LEFT_MOST:
                if i != 0 or entry.rule.include_origin:
                    pos_score += weights[owned_ids[0]]
            elif mode == _MODE_RIGHT_MOST:
                if i != n - 1 or entry.rule.include_origin:
                    pos_score += weights[owned_ids[n - 1]]

    # Explicit Mutual Charge Loop bonus for adjacent Neighbor charge engines (e.g. Marbles <-> Yo-Yo)
    for i in range(n - 1):
        if (
            starts[i] + order[i][1].slots == starts[i + 1]
            and info_in_order[i].neighbor_charge
            and info_in_order[i + 1].neighbor_charge
        ):
            pos_score += 28.0

    # Board socket effects (Jules Stoves/Coolers, Music Notes A-G)
    if slot_effects:
        board_refs_heated = any(info.refs_heated for info in info_in_order)
        board_refs_chilled = any(info.refs_chilled for info in info_in_order)
        for i, (owned_i, card_i) in enumerate(order):
            s0 = starts[i]
            occ = {
                slot_effects[s]
                for s in range(s0, s0 + max(1, card_i.slots))
                if slot_effects.get(s)
            }
            if not occ:
                continue
            if "Heated" in occ:
                if card_i.wants_heated:
                    pos_score += 24.0
                elif board_refs_heated and card_i.is_combat_item and card_i.cooldown_ms > 0:
                    pos_score += 9.0
                elif card_i.wants_chilled and not card_i.wants_heated:
                    pos_score -= 2.0
            if "Chilled" in occ:
                if card_i.wants_chilled:
                    pos_score += 24.0
                elif board_refs_chilled and card_i.is_combat_item and card_i.cooldown_ms > 0:
                    pos_score += 9.0
                elif card_i.wants_heated and not card_i.wants_chilled:
                    pos_score -= 2.0
            for eff in occ:
                if eff.startswith("Note_") and card_i.cooldown_ms > 0 and _card_matches_note(card_i, eff):
                    pos_score += 18.0 + min(
                        8.0, power_by_owned[id(owned_i)] * 0.12
                    )

    # Active Skill positional rules
    if skills:
        for sk in skills:
            for rule in sk.positional_rules:
                if not rule.is_combat or rule.target_mode not in ("LeftMostCard", "RightMostCard"):
                    continue
                idx = _skill_target_index(order, rule, ctx)
                if idx is None:
                    continue
                _owned_t, card_t = order[idx]
                pos_score += ctx.skill_value(rule, _owned_t, card_t)
                edge_bonus = 5.0 if rule.condition is None else 1.5
                if (rule.target_mode == "LeftMostCard" and idx == 0) or (
                    rule.target_mode == "RightMostCard" and idx == n - 1
                ):
                    pos_score += edge_bonus * rule.polarity

    # Non-positional board-wide tag & producer<->reference synergy + real combat power
    syn_score, power_score = _board_synergy_power(
        order, ctx, info_in_order, owned_ids, skills
    )

    total = pos_score + syn_score + power_score
    if ctx.meta_stats is not None:
        total += _meta_pair_bonus(order, ctx)
    result = (total, pos_score, syn_score, power_score)
    if len(ctx.memo) < _SCORE_MEMO_LIMIT:
        ctx.memo[memo_key] = result
    return result


def _best_starts_for_order(
    order: list[tuple[OwnedItem, CardItem]],
    max_slots: int,
    meta_counts: dict[str, int] | None = None,
    skills: list[SkillCard] | None = None,
    slot_effects: dict[int, str] | None = None,
    ctx: _BoardScoring | None = None,
) -> tuple[list[int], tuple[float, float, float, float]]:
    n = len(order)
    if n == 0:
        return [], (0.0, 0.0, 0.0, 0.0)

    base_starts: list[int] = []
    cur = 0
    for _, c in order:
        base_starts.append(cur)
        cur += max(1, c.slots)

    active_slots = {
        s for s, eff in (slot_effects or {}).items() if eff and 0 <= s < max_slots
    }
    total_slots = cur
    free = max_slots - total_slots
    if not active_slots or free <= 0:
        return base_starts, score_board_order(
            order,
            meta_counts,
            skills=skills,
            slot_effects=slot_effects,
            slot_starts=base_starts,
            ctx=ctx,
        )

    suffix_slots = [0] * (n + 1)
    for i in range(n - 1, -1, -1):
        suffix_slots[i] = suffix_slots[i + 1] + max(1, order[i][1].slots)

    seen_starts: set[tuple[int, ...]] = set()
    candidates: list[list[int]] = []

    def _add_cand(st: list[int]) -> None:
        if len(candidates) >= 120:
            return
        key = tuple(st)
        if key not in seen_starts:
            seen_starts.add(key)
            candidates.append(st)

    for offset in range(0, free + 1):
        _add_cand([s + offset for s in base_starts])

    def _bt(idx: int, min_s: int, cur_st: list[int]) -> None:
        if len(candidates) >= 120:
            return
        if idx == n:
            _add_cand(list(cur_st))
            return
        sl_i = max(1, order[idx][1].slots)
        max_s = max_slots - suffix_slots[idx]
        if min_s > max_s:
            return
        opts = [min_s]
        for s in range(min_s + 1, max_s + 1):
            if any(slot in active_slots for slot in range(s, s + sl_i)):
                opts.append(s)
        for s in opts[:5]:
            cur_st.append(s)
            _bt(idx + 1, s + sl_i, cur_st)
            cur_st.pop()

    _bt(0, 0, [])

    best_starts = base_starts
    best_sc = score_board_order(
        order,
        meta_counts,
        skills=skills,
        slot_effects=slot_effects,
        slot_starts=best_starts,
        ctx=ctx,
    )
    best_key = (best_sc[0], 0, 0)
    for cand in candidates:
        sc = score_board_order(
            order,
            meta_counts,
            skills=skills,
            slot_effects=slot_effects,
            slot_starts=cand,
            ctx=ctx,
        )
        gaps = (cand[-1] + max(1, order[-1][1].slots) - cand[0]) - total_slots
        key = (round(sc[0], 5), -gaps, -cand[0])
        if key > best_key:
            best_key = key
            best_sc = sc
            best_starts = cand
    return best_starts, best_sc


def _explain_order(
    order: list[tuple[OwnedItem, CardItem]],
    non_combat_stash: list[tuple[OwnedItem, CardItem]],
    skills: list[SkillCard] | None = None,
    slot_effects: dict[int, str] | None = None,
    slot_starts: list[int] | None = None,
) -> list[str]:
    n = len(order)
    notes: list[str] = []
    seen: set[str] = set()

    def _disp(o: OwnedItem) -> str:
        return f"{o.enchantment} {o.title}" if o.enchantment else o.title

    # Highlight mutual charge loops first
    for i in range(n - 1):
        o1, c1 = order[i]
        o2, c2 = order[i + 1]
        if _has_neighbor_self_charge(c1) and _has_neighbor_self_charge(c2):
            msg = tr("explain.charge_loop", a=_disp(o1), b=_disp(o2))
            if msg not in seen:
                seen.add(msg)
                notes.append(msg)

    # Highlight active skill effects on board
    if skills:
        for sk in skills:
            for rule in sk.positional_rules:
                if not rule.is_combat or rule.polarity < 0:
                    continue
                if rule.target_mode not in ("LeftMostCard", "RightMostCard"):
                    continue
                idx = _skill_target_index(order, rule)
                if idx is None:
                    continue
                side_key = "explain.skill_leftmost" if rule.target_mode == "LeftMostCard" else "explain.skill_rightmost"
                effect = _describe_rule_effect(rule)
                msg = tr(side_key, skill=sk.title, item=_disp(order[idx][0]), effect=effect)
                if msg not in seen:
                    seen.add(msg)
                    notes.append(msg)
            for srule in sk.section_rules:
                if not srule.is_combat or srule.polarity < 0:
                    continue
                cnt = sum(
                    1
                    for o, c in order
                    if card_matches_condition(c, srule.condition, o.tier)
                )
                if cnt > 0:
                    msg = tr("explain.skill_section", skill=sk.title, count=cnt)
                    if msg not in seen:
                        seen.add(msg)
                        notes.append(msg)
                    break

    for i, (owned_i, card_i) in enumerate(order):
        for rule in card_i.positional_rules:
            if not rule.is_combat or rule.polarity < 0:
                continue
            matched_names: list[str] = []
            for j in _targets_for_rule(i, n, rule):
                if j == i and not rule.include_origin:
                    continue
                owned_j, card_j = order[j]
                if rule.role == "trigger" and card_j.cooldown_ms <= 0:
                    continue
                if rule.action_type in ("TActionCardHaste", "TActionCardCharge", "TActionCardReload", "TActionCardFlyingStart") and card_j.cooldown_ms <= 0:
                    continue
                if card_matches_condition(card_j, rule.condition, owned_j.tier):
                    matched_names.append(_disp(owned_j))
            if not matched_names:
                continue
            effect = _describe_rule_effect(rule)
            if rule.target_mode == "LeftMostCard":
                msg = tr("explain.activates_leftmost", item=_disp(owned_i), target=matched_names[0], effect=effect)
            elif rule.target_mode == "RightMostCard":
                msg = tr("explain.activates_rightmost", item=_disp(owned_i), target=matched_names[0], effect=effect)
            else:
                rel = _mode_label(rule.target_mode)
                targets_str = " & ".join(dict.fromkeys(matched_names))
                msg = tr("explain.place_relative", item=_disp(owned_i), relation=rel, targets=targets_str, effect=effect)
            if msg not in seen:
                seen.add(msg)
                notes.append(msg)

    for o_e, c_e in order:
        if not o_e.enchantment:
            continue
        spec = c_e.enchantments.get(o_e.enchantment)
        if spec and spec.tags:
            detail = tr("explain.ench_gives_tag", tags=", ".join(spec.tags))
        elif spec and spec.produces:
            detail = tr("explain.ench_gives_synergy", produces=", ".join(sorted(spec.produces)))
        elif spec and spec.adds_multicast > 0:
            detail = "+1 Multicast"
        elif spec and spec.tooltips:
            detail = spec.tooltips[0]
        else:
            detail = tr("explain.ench_active")
        msg = tr("explain.enchantment", enchantment=o_e.enchantment, item=o_e.title, detail=detail)
        if msg not in seen:
            seen.add(msg)
            notes.append(msg)

    if slot_effects:
        eff_starts = (
            list(slot_starts)
            if slot_starts is not None and len(slot_starts) == n
            else [
                sum(max(1, order[j][1].slots) for j in range(i)) for i in range(n)
            ]
        )
        for i, (o_s, c_s) in enumerate(order):
            s0 = eff_starts[i]
            for slot_idx in range(s0, s0 + max(1, c_s.slots)):
                eff = slot_effects.get(slot_idx)
                if not eff:
                    continue
                lbl = SLOT_EFFECT_LABELS.get(eff, eff)
                if eff == "Heated" and (
                    c_s.wants_heated
                    or ("Heated" in c_s.references or "HeatedReference" in c_s.hidden_tags)
                ):
                    msg = tr("explain.slot_heated", label=lbl, slot=slot_idx + 1, item=o_s.title)
                elif eff == "Chilled" and (
                    c_s.wants_chilled
                    or ("Chilled" in c_s.references or "ChilledReference" in c_s.hidden_tags)
                ):
                    msg = tr("explain.slot_chilled", label=lbl, slot=slot_idx + 1, item=o_s.title)
                elif eff.startswith("Note_") and c_s.cooldown_ms > 0 and _card_matches_note(c_s, eff):
                    msg = tr("explain.slot_note", label=lbl, slot=slot_idx + 1, item=o_s.title)
                else:
                    continue
                if msg not in seen:
                    seen.add(msg)
                    notes.append(msg)

    if non_combat_stash:
        econ_names = ", ".join(dict.fromkeys(o.title for o, _ in non_combat_stash))
        notes.append(tr("explain.economy_stash", items=econ_names))
    return notes[:12]


def find_top_orders(
    items: list[tuple[OwnedItem, CardItem]],
    meta_counts: dict[str, int] | None = None,
    skills: list[SkillCard] | None = None,
    fast: bool = False,
    max_slots: int = MAX_BOARD_SLOTS,
    slot_effects: dict[int, str] | None = None,
    ctx: _BoardScoring | None = None,
    top_n: int = 1,
) -> list[tuple[list[tuple[OwnedItem, CardItem]], tuple[float, float, float, float]]]:
    """Beste ``top_n`` verschillende bordvolgordes volgens de heuristiek, aflopend gescoord.

    De zoektocht is identiek aan de vroegere ``find_best_order``; ``top_n=1`` geeft exact
    hetzelfde resultaat als voorheen.
    """
    k = len(items)
    has_slot_eff = bool(slot_effects and any(v for v in slot_effects.values()))

    if ctx is None:
        ctx = _BoardScoring(meta_counts)

    def _eval(cand: list[tuple[OwnedItem, CardItem]]) -> tuple[float, float, float, float]:
        if has_slot_eff:
            return _best_starts_for_order(
                cand,
                max_slots,
                meta_counts,
                skills=skills,
                slot_effects=slot_effects,
                ctx=ctx,
            )[1]
        return score_board_order(cand, meta_counts, skills=skills, ctx=ctx)

    if k <= 1:
        return [(list(items), _eval(items))]

    # Hergebruik tussen optimize_placement-aanroepen (HOME-242): dezelfde itemreeks met
    # dezelfde meta-gewichten, skills en slot-effecten geeft dezelfde uitkomst.
    cache_key: tuple[Any, ...] | None = None
    if ctx.order_cache is not None:
        cache_key = (
            tuple((o.instance_id, o.template_id, o.tier, o.enchantment, o.slots) for o, _ in items),
            fast, max_slots, top_n, ctx.meta_signature(),
            tuple(sk.id for sk in skills or []),
            tuple(sorted((slot_effects or {}).items())),
        )
        hit = ctx.order_cache.get(cache_key)
        if hit is not None:
            by_id = {o.instance_id: (o, c) for o, c in items}
            return [([by_id[iid] for iid in ids], sc) for ids, sc in hit]

    top: list[tuple[float, int, list[tuple[OwnedItem, CardItem]], tuple[float, float, float, float]]] = []
    seen: set[tuple[str, ...]] = set()
    seq = 0

    def _offer(cand: list[tuple[OwnedItem, CardItem]]) -> None:
        nonlocal seq
        order = list(cand)
        key = tuple(o.instance_id for o, _ in order)
        if key in seen:
            return
        seen.add(key)
        sc = _eval(order)
        seq += 1
        entry = (sc[0], -seq, order, sc)
        if len(top) < top_n:
            top.append(entry)
            top.sort(key=lambda e: (e[0], e[1]), reverse=True)
        elif (entry[0], entry[1]) > (top[-1][0], top[-1][1]):
            top[-1] = entry
            top.sort(key=lambda e: (e[0], e[1]), reverse=True)

    def _finish() -> list[tuple[list[tuple[OwnedItem, CardItem]], tuple[float, float, float, float]]]:
        res = [(entry[2], entry[3]) for entry in top]
        if cache_key is not None and ctx.order_cache is not None:
            ctx.order_cache[cache_key] = [([o.instance_id for o, _ in order], sc) for order, sc in res]
        return res

    if k <= 6 or (k <= 7 and not fast and not has_slot_eff):
        for perm in itertools.permutations(items):
            _offer(list(perm))
        return _finish()

    rng = random.Random(42)

    def _base_key(pair: tuple[OwnedItem, CardItem]) -> tuple[int, int, float]:
        owned, card = pair
        return (
            1 if ctx.info(card).neighbor_charge else 0,
            len([r for r in card.positional_rules if r.is_combat]),
            ctx.power(owned, card),
        )

    base = sorted(items, key=_base_key, reverse=True)
    n_shuffles = 2 if (fast and has_slot_eff) else (3 if fast else (4 if has_slot_eff else 8))
    candidates = [list(items), base]
    for _ in range(n_shuffles):
        shuffled = list(items)
        rng.shuffle(shuffled)
        candidates.append(shuffled)

    started: set[tuple[str, ...]] = set()
    for cand in candidates:
        start_key = tuple(o.instance_id for o, _ in cand)
        if start_key in started:
            continue  # zelfde startpunt geeft deterministisch hetzelfde eindpunt (HOME-242)
        started.add(start_key)
        cur = list(cand)
        cur_sc = _eval(cur)
        improved = True
        while improved:
            improved = False
            for i in range(k):
                for j in range(i + 1, k):
                    cur[i], cur[j] = cur[j], cur[i]
                    sc = _eval(cur)
                    if sc[0] > cur_sc[0] + 1e-6:
                        cur_sc = sc
                        improved = True
                    else:
                        cur[i], cur[j] = cur[j], cur[i]
            for i in range(k):
                el = cur.pop(i)
                best_pos = i
                for pos in range(k):
                    cur.insert(pos, el)
                    sc = _eval(cur)
                    if sc[0] > cur_sc[0] + 1e-6:
                        cur_sc = sc
                        best_pos = pos
                        improved = True
                    cur.pop(pos)
                cur.insert(best_pos, el)
        _offer(cur)

    return _finish()


def find_best_order(
    items: list[tuple[OwnedItem, CardItem]],
    meta_counts: dict[str, int] | None = None,
    skills: list[SkillCard] | None = None,
    fast: bool = False,
    max_slots: int = MAX_BOARD_SLOTS,
    slot_effects: dict[int, str] | None = None,
    ctx: _BoardScoring | None = None,
) -> tuple[list[tuple[OwnedItem, CardItem]], tuple[float, float, float, float]]:
    return find_top_orders(
        items,
        meta_counts=meta_counts,
        skills=skills,
        fast=fast,
        max_slots=max_slots,
        slot_effects=slot_effects,
        ctx=ctx,
        top_n=1,
    )[0]


class _BoardView:
    """Minimale RunState-achtige view voor ``combat_sim.from_run_state``."""

    def __init__(
        self,
        board: list[OwnedItem],
        skills: list[SkillCard] | None,
        hero: str,
        health: int | None,
        slot_effects: dict[int, str] | None,
    ) -> None:
        self.board = board
        self.skills = [{"template_id": sk.id} for sk in (skills or [])]
        self.hero = hero or ""
        self.health_max = health
        self.health = health
        self.slot_effects = dict(slot_effects or {})


def _board_combatant(
    order: list[tuple[OwnedItem, CardItem]],
    starts: list[int],
    gamedata: GameData,
    skills: list[SkillCard] | None,
    hero: str,
    health: int | None,
    slot_effects: dict[int, str] | None,
) -> CombatantSpec | None:
    """Bouwt de ``CombatantSpec`` van een bordvolgorde (voor de simulator)."""
    board: list[OwnedItem] = []
    for idx, ((owned, _card), start) in enumerate(zip(order, starts)):
        board.append(
            OwnedItem(
                instance_id=owned.instance_id or f"sim_{idx}",
                template_id=owned.template_id,
                title=owned.title,
                size=owned.size,
                slots=owned.slots,
                tier=owned.tier,
                socket=int(start),
                section="Player",
                enchantment=owned.enchantment,
            )
        )
    try:
        return from_run_state(_BoardView(board, skills, hero, health, slot_effects), gamedata)
    except Exception:  # noqa: BLE001 - de sim mag de payload nooit breken
        return None


def _sim_coverage(spec: CombatantSpec | None, ev: Any | None = None) -> float | None:
    """Aandeel gesimuleerde effecten van het bord (en het gevecht) (0..1).

    Gebruikt de effecten op de ``CombatantSpec`` (ondersteund vs. gerapporteerd
    unsupported). Meldt de evaluatie meer unsupported effecten (bijv. van de
    tegenstanders), dan verlaagt dat de dekking eveneens.
    """
    if spec is None:
        return None
    supported = len(spec.triggers) + len(spec.mods)
    for item in spec.items:
        supported += len(item.on_use) + len(item.triggers) + len(item.mods)
    unsupported = sum(int(v) for v in (spec.unsupported or {}).values())
    ev_unsupported = 0
    if ev is not None:
        raw = getattr(ev, "unsupported_effects", None)
        if isinstance(raw, dict):
            ev_unsupported = sum(int(v) for v in raw.values())
    total = supported + max(unsupported, ev_unsupported)
    if total <= 0:
        return 1.0
    return round(max(0.0, min(1.0, supported / total)), 4)


def offer_price(offer: dict[str, Any], card: CardItem) -> int:
    """Prijs van een shop-offer: expliciet veld ``price``/``cost`` of tier x slots."""
    for key in ("price", "cost", "buy_price"):
        val = offer.get(key)
        if val is not None:
            try:
                return max(0, int(val))
            except (TypeError, ValueError):
                pass
    tier = str(offer.get("tier") or card.starting_tier or "Bronze")
    return max(1, int(card.slots or 1)) * _TIER_PRICE_MULTIPLIER.get(tier, 1)


class _SimBoardEvaluator:
    """Deelt één tijdsbudget en cache over de simulaties van één ``optimize_placement``."""

    def __init__(
        self,
        gamedata: GameData,
        day: int,
        skills: list[SkillCard] | None,
        hero: str,
        health: int | None,
        slot_effects: dict[int, str] | None,
        budget_ms: float,
        runs: int = SIM_ORDER_RUNS,
    ) -> None:
        self.gamedata = gamedata
        self.day = int(day or 1)
        self.skills = skills
        self.hero = hero
        self.health = health
        self.slot_effects = slot_effects
        self.budget_ms = max(1.0, float(budget_ms))
        self.runs = int(runs)
        self.t0 = time.perf_counter()
        self.evals: dict[str, tuple[Any, float | None]] = {}

    def remaining_ms(self) -> float:
        return self.budget_ms - (time.perf_counter() - self.t0) * 1000.0

    def evaluate(
        self,
        order: list[tuple[OwnedItem, CardItem]],
        starts: list[int],
        max_budget_ms: float | None = None,
    ) -> tuple[Any, float | None]:
        spec = _board_combatant(
            order, starts, self.gamedata, self.skills, self.hero, self.health, self.slot_effects
        )
        if spec is None:
            return None, None
        sig = sim_eval.board_signature(spec)
        hit = self.evals.get(sig)
        if hit is not None:
            return hit
        remaining = self.remaining_ms()
        if remaining <= 0:
            return None, None
        budget = remaining if max_budget_ms is None else min(remaining, max(1.0, max_budget_ms))
        try:
            ev = sim_eval.evaluate_board(
                spec, self.gamedata, self.day, budget_ms=budget, runs=self.runs
            )
        except Exception:  # noqa: BLE001 - de sim mag de payload nooit breken
            ev = None
        cov = _sim_coverage(spec, ev) if ev is not None else None
        result = (ev, cov)
        self.evals[sig] = result
        return result


def _sim_fields(
    ev: Any | None,
    cov: float | None,
    current_wc: float | None,
) -> dict[str, Any]:
    wc = getattr(ev, "win_chance", None) if ev is not None else None
    delta = None
    if wc is not None and current_wc is not None:
        delta = round(wc - current_wc, 4)
    return {
        "win_chance": None if wc is None else round(wc, 4),
        "win_chance_delta": delta,
        "sim_coverage": None if cov is None else round(cov, 4),
    }


def _select_board_subset(
    items: list[tuple[OwnedItem, CardItem]],
    meta_counts: dict[str, int] | None = None,
    max_slots: int = MAX_BOARD_SLOTS,
    skills: list[SkillCard] | None = None,
    slot_effects: dict[int, str] | None = None,
    ctx: _BoardScoring | None = None,
) -> tuple[
    list[tuple[OwnedItem, CardItem]],
    list[tuple[OwnedItem, CardItem]],
    list[tuple[OwnedItem, CardItem]],
]:
    if ctx is None:
        ctx = _BoardScoring(meta_counts)

    combat_pairs = [(o, c) for o, c in items if c.is_combat_item]
    non_combat_stash = [(o, c) for o, c in items if not c.is_combat_item]

    total_combat_slots = sum(c.slots for _, c in combat_pairs)
    if total_combat_slots <= max_slots:
        return combat_pairs, non_combat_stash, non_combat_stash

    n = len(combat_pairs)
    tag_freq: dict[str, int] = {}
    for _, c in combat_pairs:
        for t in c.tags:
            tag_freq[t] = tag_freq.get(t, 0) + 1

    def _approx_val(pair: tuple[OwnedItem, CardItem]) -> float:
        o, c = pair
        base = ctx.power(o, c)
        base += len([r for r in c.positional_rules if r.is_combat]) * 4.5
        base += sum(tag_freq.get(t, 1) - 1 for t in c.tags) * 1.5
        if o.section == "Player":
            base += 0.5
        return base / max(1, c.slots)

    pool = sorted(combat_pairs, key=_approx_val, reverse=True)
    if n > 13:
        top_pool = pool[:13]
        always_stash = pool[13:]
    else:
        top_pool = pool
        always_stash = []

    m = len(top_pool)
    top_candidates: list[tuple[float, int, list[tuple[OwnedItem, CardItem]]]] = []

    for mask in range(1, 1 << m):
        slots = 0
        sub: list[tuple[OwnedItem, CardItem]] = []
        for idx in range(m):
            if mask & (1 << idx):
                slots += top_pool[idx][1].slots
                if slots > max_slots:
                    break
                sub.append(top_pool[idx])
        else:
            sub_ids = [id(o) for o, _ in sub]
            ctx.ensure(sub, skills, sub_ids)
            infos = ctx._info
            sub_infos: list[_ItemInfo] = []
            for _, c in sub:
                info = infos.get(id(c))
                sub_infos.append(info if info is not None else ctx.info(c))
            # Alleen synergy en power: de positie-ordering volgt later in
            # find_best_order en telt hier toch niet mee.
            syn, pwr = _board_synergy_power(sub, ctx, sub_infos, sub_ids, skills)
            pos_pot = sum(
                len([r for r in c.positional_rules if r.is_combat]) * 5.0
                for _, c in sub
            )
            charge_cnt = sum(1 for _, c in sub if ctx.info(c).neighbor_charge)
            loop_pot = max(0, charge_cnt - 1) * 26.0
            slot_hint = 0.0
            if slot_effects:
                active_vals = set(v for v in slot_effects.values() if v)
                for _, c in sub:
                    if "Heated" in active_vals and c.wants_heated:
                        slot_hint += 14.0
                    if "Chilled" in active_vals and c.wants_chilled:
                        slot_hint += 14.0
                    if any(v.startswith("Note_") and _card_matches_note(c, v) for v in active_vals):
                        slot_hint += 10.0
            est = syn + pwr + pos_pot + loop_pot + slot_hint + slots * 0.25
            entry = (est, mask, sub)
            if len(top_candidates) < 8:
                heapq.heappush(top_candidates, entry)
            elif est > top_candidates[0][0]:
                heapq.heapreplace(top_candidates, entry)

    best_mask = 0
    best_final_rank = -1e9
    for _, mask, sub in top_candidates:
        _, (real_total, _, _, _) = find_best_order(
            sub,
            meta_counts,
            skills=skills,
            fast=(len(sub) >= 7),
            max_slots=max_slots,
            slot_effects=slot_effects,
            ctx=ctx,
        )
        final_rank = (
            real_total
            + sum(c.slots for _, c in sub) * 0.1
            + sum(0.05 for o, _ in sub if o.section == "Player")
        )
        if final_rank > best_final_rank:
            best_final_rank = final_rank
            best_mask = mask

    chosen = [top_pool[i] for i in range(m) if best_mask & (1 << i)]
    combat_stashed = [top_pool[i] for i in range(m) if not (best_mask & (1 << i))] + always_stash
    return chosen, combat_stashed + non_combat_stash, non_combat_stash


def optimization_state_key(
    owned_items: list[OwnedItem],
    max_slots: int = MAX_BOARD_SLOTS,
    skills: list[SkillCard] | None = None,
    slot_effects: dict[int, str] | None = None,
) -> tuple[Any, ...]:
    """Canonical key for hysteresis reset; ignores section, socket and input order."""
    items_key = tuple(
        sorted(
            (o.instance_id, o.template_id, o.tier, o.enchantment)
            for o in owned_items
        )
    )
    skills_key = tuple(sorted(sk.id for sk in (skills or [])))
    effects_key = tuple(
        sorted((int(s), str(eff)) for s, eff in (slot_effects or {}).items() if eff)
    )
    return (items_key, skills_key, int(max_slots), effects_key)


def _resolve_previous_proposal(
    previous_proposal: list[tuple[str, int]],
    pairs: list[tuple[OwnedItem, CardItem]],
    max_slots: int,
) -> tuple[list[tuple[OwnedItem, CardItem]], list[int]] | None:
    if not previous_proposal:
        return None
    by_iid = {o.instance_id: (o, c) for o, c in pairs}
    resolved: list[tuple[int, OwnedItem, CardItem]] = []
    seen_ids: set[str] = set()
    used_sockets: set[int] = set()
    for iid, raw_start in previous_proposal:
        if iid in seen_ids or iid not in by_iid:
            return None
        o, c = by_iid[iid]
        s0 = int(raw_start)
        width = max(1, c.slots)
        if s0 < 0 or s0 + width > max_slots:
            return None
        span = range(s0, s0 + width)
        if any(s in used_sockets for s in span):
            return None
        used_sockets.update(span)
        seen_ids.add(iid)
        resolved.append((s0, o, c))
    resolved.sort(key=lambda item: item[0])
    return [(o, c) for _, o, c in resolved], [s0 for s0, _, _ in resolved]


def optimize_placement(
    owned_items: list[OwnedItem],
    gamedata: GameData,
    builds: list[dict[str, Any]] | None = None,
    max_slots: int = MAX_BOARD_SLOTS,
    skills: list[SkillCard] | None = None,
    slot_effects: dict[int, str] | None = None,
    previous_proposal: list[tuple[str, int]] | None = None,
    day: int = 1,
    health: int | None = None,
    hero: str = "",
    sim_budget_ms: float = SIM_BOARD_BUDGET_MS,
    use_sim: bool = True,
    sim_meta: dict[str, Any] | None = None,
    level: int | None = None,
    order_cache: dict[tuple[Any, ...], Any] | None = None,
    meta_stats: Any = None,
) -> dict[str, Any]:
    """``order_cache``: optioneel gedeeld tussen aanroepen met dezelfde hero/skills/slot-effecten."""
    if sim_meta is not None:
        sim_meta.clear()
    phase = run_phase(day, level)
    pairs: list[tuple[OwnedItem, CardItem]] = []
    for o in owned_items:
        card = gamedata.get_effective_item(o.template_id, o.enchantment)
        if card:
            pairs.append((o, card))

    if not pairs:
        return {
            "score": 0.0,
            "current_score": 0.0,
            "score_delta": 0.0,
            "positional_score": 0.0,
            "synergy_score": 0.0,
            "used_slots": 0,
            "max_slots": max_slots,
            "recommended_board": [],
            "recommended_stash": [],
            "from_stash_ids": [],
            "has_changes": False,
            "board_pool_count": 0,
            "stash_pool_count": 0,
            "explanations": [],
            "swap_suggestions": [],
            "win_chance": None,
            "win_chance_delta": None,
            "sim_coverage": None,
            "phase": phase,
            "first_fire_ms": None,
            "slow_board": False,
        }

    meta_counts = _weighted_meta_counts(builds, owned_items, gamedata, day, level)
    ctx = _BoardScoring(meta_counts, pairs, skills)
    ctx.order_cache = order_cache
    if meta_stats is not None and getattr(meta_stats, "loaded", False):
        ctx.meta_stats = meta_stats
        ctx.meta_hero = (hero or "").strip()
    current_board_pairs = sorted(
        [(o, c) for o, c in pairs if o.section == "Player"],
        key=lambda p: p[0].socket,
    )
    cur_starts: list[int] = []
    used_sockets: set[int] = set()
    valid_sockets = True
    # Sockets uit het spel zijn absoluut (10-raster); de optimizer rekent relatief (HOME-226).
    offset = board_offset(max_slots)
    for o, c in current_board_pairs:
        s0 = int(o.socket) - offset
        span = range(s0, s0 + max(1, c.slots))
        if s0 < 0 or s0 + max(1, c.slots) > max_slots or any(s in used_sockets for s in span):
            valid_sockets = False
            break
        used_sockets.update(span)
        cur_starts.append(s0)
    if not valid_sockets:
        cur_starts = []
        cc = 0
        for _, c in current_board_pairs:
            cur_starts.append(cc)
            cc += max(1, c.slots)

    current_score = (
        round(
            score_board_order(
                current_board_pairs,
                meta_counts,
                skills=skills,
                slot_effects=slot_effects,
                slot_starts=cur_starts,
                ctx=ctx,
            )[0],
            1,
        )
        if current_board_pairs
        else 0.0
    )

    chosen, stashed, non_combat_stash = _select_board_subset(
        pairs,
        meta_counts=meta_counts,
        max_slots=max_slots,
        skills=skills,
        slot_effects=slot_effects,
        ctx=ctx,
    )
    order_candidates = find_top_orders(
        chosen,
        meta_counts,
        skills=skills,
        max_slots=max_slots,
        slot_effects=slot_effects,
        ctx=ctx,
        top_n=SIM_ORDER_CANDIDATES if (use_sim and chosen) else 1,
    )
    if not order_candidates:
        order_candidates = [(list(chosen), (0.0, 0.0, 0.0, 0.0))]
    cand_starts: list[list[int]] = [
        _best_starts_for_order(
            order,
            max_slots,
            meta_counts,
            skills=skills,
            slot_effects=slot_effects,
            ctx=ctx,
        )[0]
        for order, _ in order_candidates
    ]
    best_order = order_candidates[0][0]
    best_starts = cand_starts[0]
    total, pos_s, syn_s, _pwr_s = order_candidates[0][1]
    locked_previous = False

    if previous_proposal:
        resolved_prev = _resolve_previous_proposal(previous_proposal, pairs, max_slots)
        if resolved_prev is not None:
            prev_order, prev_starts = resolved_prev
            prev_scores = score_board_order(
                prev_order,
                meta_counts,
                skills=skills,
                slot_effects=slot_effects,
                slot_starts=prev_starts,
                ctx=ctx,
            )
            prev_total = prev_scores[0]
            margin = max(HYSTERESIS_MIN_DELTA, prev_total * HYSTERESIS_REL_DELTA)
            if total <= prev_total + margin:
                best_order = prev_order
                best_starts = prev_starts
                total, pos_s, syn_s, _pwr_s = prev_scores
                locked_previous = True
                prev_ids = {o.instance_id for o, _ in prev_order}
                stashed = [(o, c) for o, c in pairs if o.instance_id not in prev_ids]
                non_combat_stash = [(o, c) for o, c in stashed if not c.is_combat_item]

    sim_fields: dict[str, Any] = {
        "win_chance": None,
        "win_chance_delta": None,
        "sim_coverage": None,
    }
    if use_sim and chosen and gamedata is not None:
        evaluator = _SimBoardEvaluator(
            gamedata, day, skills, hero, health, slot_effects, sim_budget_ms, SIM_ORDER_RUNS
        )
        if not locked_previous and len(order_candidates) > 1:
            rank_budget = evaluator.budget_ms * 0.65 / len(order_candidates)
            cand_evals = [
                evaluator.evaluate(order, cand_starts[i], max_budget_ms=rank_budget)
                for i, (order, _) in enumerate(order_candidates)
            ]
            base_ev, base_cov = cand_evals[0]
            base_wc = getattr(base_ev, "win_chance", None) if base_ev is not None else None
            if base_wc is not None and (base_cov or 0.0) >= SIM_MIN_COVERAGE:
                chosen_idx = 0
                chosen_wc = base_wc
                for i in range(1, len(order_candidates)):
                    ev_i, cov_i = cand_evals[i]
                    wc_i = getattr(ev_i, "win_chance", None) if ev_i is not None else None
                    if (
                        wc_i is not None
                        and (cov_i or 0.0) >= SIM_MIN_COVERAGE
                        and wc_i > chosen_wc + SIM_ORDER_MARGIN
                    ):
                        chosen_idx = i
                        chosen_wc = wc_i
                if chosen_idx != 0:
                    best_order, best_scores = order_candidates[chosen_idx]
                    best_starts = cand_starts[chosen_idx]
                    total, pos_s, syn_s, _pwr_s = best_scores
        best_ev, best_cov = evaluator.evaluate(
            best_order, best_starts, max_budget_ms=max(10.0, evaluator.budget_ms * 0.15)
        )
        current_ev = None
        if current_board_pairs:
            current_ev, _current_cov = evaluator.evaluate(
                current_board_pairs,
                cur_starts,
                max_budget_ms=max(10.0, evaluator.remaining_ms()),
            )
        current_wc = getattr(current_ev, "win_chance", None) if current_ev is not None else None
        sim_fields = _sim_fields(best_ev, best_cov, current_wc)
        if sim_meta is not None:
            sim_meta.update(
                {
                    "win_chance": getattr(best_ev, "win_chance", None) if best_ev is not None else None,
                    "ci_low": getattr(best_ev, "ci_low", None) if best_ev is not None else None,
                    "ci_high": getattr(best_ev, "ci_high", None) if best_ev is not None else None,
                    "runs": getattr(best_ev, "runs", None) if best_ev is not None else None,
                }
            )

    board_out: list[dict[str, Any]] = []
    used_slots = 0
    for idx, (o, c) in enumerate(best_order):
        s0 = best_starts[idx]
        d = o.to_dict(c)
        d["slot_start"] = s0
        d["slot_end"] = s0 + c.slots - 1
        d["active_slot_effects"] = [
            slot_effects[s]
            for s in range(s0, s0 + max(1, c.slots))
            if slot_effects and slot_effects.get(s)
        ]
        used_slots += c.slots
        board_out.append(d)

    stash_out = [o.to_dict(c) for o, c in stashed]

    score_val = round(total, 1)
    score_delta = round(score_val - current_score, 1)
    from_stash_ids = [o.instance_id for o, _ in best_order if o.section == "Storage"]
    has_changes = [(o.instance_id, s) for (o, _), s in zip(best_order, best_starts)] != [
        (o.instance_id, s) for (o, _), s in zip(current_board_pairs, cur_starts)
    ]

    swap_suggestions: list[str] = []
    moved_to_board = [o.title for o, _ in best_order if o.section == "Storage"]
    moved_to_stash = [o.title for o, _ in stashed if o.section == "Player"]
    if moved_to_board and moved_to_stash:
        swap_suggestions.append(
            tr("swap.both", to_board=", ".join(moved_to_board), to_stash=", ".join(moved_to_stash))
        )
    elif moved_to_board:
        swap_suggestions.append(
            tr("swap.to_board", to_board=", ".join(moved_to_board))
        )
    elif moved_to_stash:
        swap_suggestions.append(
            tr("swap.to_stash", to_stash=", ".join(moved_to_stash))
        )

    explanations = _explain_order(
        best_order,
        non_combat_stash,
        skills=skills,
        slot_effects=slot_effects,
        slot_starts=best_starts,
    )
    first_ms = first_fire_ms(best_order)
    slow_ms = slow_board_ms(best_order, day)
    if slow_ms is not None:
        explanations.append(tr("explain.slow_board", seconds=f"{slow_ms / 1000:.1f}"))

    return {
        "score": score_val,
        "current_score": current_score,
        "score_delta": score_delta,
        "positional_score": round(pos_s, 1),
        "synergy_score": round(syn_s, 1),
        "used_slots": used_slots,
        "max_slots": max_slots,
        "recommended_board": board_out,
        "recommended_stash": stash_out,
        "from_stash_ids": from_stash_ids,
        "has_changes": has_changes,
        "board_pool_count": sum(1 for o, _ in pairs if o.section == "Player"),
        "stash_pool_count": sum(1 for o, _ in pairs if o.section == "Storage"),
        "explanations": explanations,
        "swap_suggestions": swap_suggestions,
        "phase": phase,
        "first_fire_ms": None if first_ms is None else round(first_ms),
        "slow_board": slow_ms is not None,
        **sim_fields,
    }


def _bazaardb_builds(
    hero: str, meta_stats: Any, gamedata: GameData | None
) -> list[dict[str, Any]]:
    """Archetypes uit de meta-stats als extra builds (bron ``bazaardb``)."""
    if meta_stats is None or not getattr(meta_stats, "loaded", False) or not hero:
        return []
    archs = sorted(meta_stats.archetypes(hero), key=lambda a: -int(a.get("count") or 0))
    out: list[dict[str, Any]] = []
    for a in archs[:META_ARCHETYPE_LIMIT]:
        ids = list(dict.fromkeys([*a["core"], *a["supporting"]]))
        if not ids:
            continue
        titles = []
        for tid in ids:
            c = gamedata.get_item(tid) if gamedata is not None else None
            titles.append(c.title if c else tid)
        out.append(
            {
                "id": f"bazaardb:{a['key']}",
                "hero": hero,
                "title": tr("build.bazaardb_title", hero=hero, count=a["count"]),
                "archetype": None,
                "author": "bazaardb.gg",
                "source": "bazaardb",
                "item_ids": ids,
                "item_titles": titles,
                "core_ids": list(a["core"]),
                "ten_win_rate": a.get("ten_win_rate"),
                "count": a["count"],
            }
        )
    return out


def match_meta_builds(
    hero: str,
    owned_items: list[OwnedItem],
    builds: list[dict[str, Any]],
    limit: int = 8,
    gamedata: GameData | None = None,
    meta_stats: Any = None,
) -> list[dict[str, Any]]:
    owned_ids = {o.template_id for o in owned_items}
    board_ids = {o.template_id for o in owned_items if o.section == "Player"}
    hero_clean = (hero or "").strip()
    hero_lower = hero_clean.lower()

    owned_tags: Counter[str] = Counter()
    if gamedata is not None:
        for o in owned_items:
            c = gamedata.get_effective_item(o.template_id, o.enchantment)
            if not c:
                continue
            weight = 2 if o.section == "Player" else 1
            for tg in set(c.tags) | set(c.hidden_tags) | set(c.produces):
                if tg and tg != "Loot":
                    owned_tags[tg] += weight

    builds = list(builds) + _bazaardb_builds(hero_clean, meta_stats, gamedata)
    filtered = [
        b
        for b in builds
        if (not hero_clean or b.get("hero", "").lower() == hero_lower)
        or sum(1 for tid in (b.get("item_ids") or []) if tid in owned_ids) >= 2
    ]
    if not filtered:
        filtered = list(builds)

    ranked: list[dict[str, Any]] = []
    for b in filtered:
        item_ids = b.get("item_ids") or []
        item_titles = b.get("item_titles") or []
        if not item_ids:
            continue
        matched: list[dict[str, str]] = []
        missing: list[dict[str, str]] = []
        board_match_count = 0
        build_tags: set[str] = set()
        for tid, tname in zip(item_ids, item_titles):
            entry = {"template_id": tid, "title": tname}
            if tid in owned_ids:
                matched.append(entry)
                if tid in board_ids:
                    board_match_count += 1
            else:
                missing.append(entry)
            if gamedata is not None and owned_tags:
                c = gamedata.get_item(tid)
                if c:
                    for tg in set(c.tags) | set(c.hidden_tags) | set(c.produces):
                        if tg and tg != "Loot":
                            build_tags.add(tg)

        tag_overlap = (
            sum(min(3, owned_tags[tg]) for tg in build_tags if tg in owned_tags)
            if owned_tags
            else 0
        )
        is_same_hero = (not hero_clean) or (b.get("hero", "").lower() == hero_lower)
        pct = round(100.0 * len(matched) / len(item_ids), 1)
        core_ids = set(b.get("core_ids") or ())
        match_weight = sum(META_CORE_WEIGHT if m["template_id"] in core_ids else 1 for m in matched)
        ranked.append(
            {
                "match_weight": match_weight,
                "source": b.get("source"),
                "ten_win_rate": b.get("ten_win_rate"),
                "run_count": b.get("count"),
                "id": b.get("id"),
                "hero": b.get("hero"),
                "title": b.get("title"),
                "archetype": b.get("archetype"),
                "author": b.get("author"),
                "date": b.get("date"),
                "url": b.get("url"),
                "image_url": b.get("image_url"),
                "quote": b.get("quote"),
                "matched": matched,
                "missing": missing,
                "match_pct": pct,
                "match_count": len(matched),
                "board_match_count": board_match_count,
                "tag_overlap": tag_overlap,
                "is_same_hero": is_same_hero,
                "total_items": len(item_ids),
            }
        )

    ranked.sort(
        key=lambda x: (
            x["match_weight"],  # = match_count voor gescrapete builds
            x["board_match_count"],
            1 if x["is_same_hero"] else 0,
            x["match_pct"],
            x.get("ten_win_rate") or 0.0,
            x["tag_overlap"],
            x.get("date") or "",
        ),
        reverse=True,
    )
    return ranked[:limit]


def baseline_placement(
    hero: str,
    owned_items: list[OwnedItem],
    builds: list[dict[str, Any]],
    gamedata: GameData,
    max_slots: int = MAX_BOARD_SLOTS,
    skills: list[SkillCard] | None = None,
    slot_effects: dict[int, str] | None = None,
    day: int = 1,
    health: int | None = None,
    sim_budget_ms: float = SIM_BOARD_BUDGET_MS,
    use_sim: bool = True,
    level: int | None = None,
    meta_stats: Any = None,
) -> dict[str, Any]:
    """Referentiebord voor ``recommend_offers``/``recommend_skills``: alleen builds van de hero."""
    hero_lower = (hero or "").strip().lower()
    sim_meta: dict[str, Any] = {}
    result = optimize_placement(
        owned_items,
        gamedata,
        builds=[b for b in builds if not hero_lower or b.get("hero", "").lower() == hero_lower],
        max_slots=max_slots,
        skills=skills,
        slot_effects=slot_effects,
        day=day,
        health=health,
        hero=hero,
        sim_budget_ms=sim_budget_ms,
        use_sim=use_sim,
        sim_meta=sim_meta,
        level=level,
        meta_stats=meta_stats,
    )
    result["_win_ci_low"] = sim_meta.get("ci_low")
    result["_win_ci_high"] = sim_meta.get("ci_high")
    return result


def _next_tier(tier: str | None) -> str | None:
    """Volgende tier volgens dezelfde volgorde als ``recommend_upgrades``."""
    if not tier:
        return None
    if tier in NEXT_TIER_MAP:
        return NEXT_TIER_MAP[tier]
    if tier in TIER_ORDER:
        idx = TIER_ORDER.index(tier)
        if idx + 1 < len(TIER_ORDER):
            return TIER_ORDER[idx + 1]
    return None


def _offer_sim_item(
    offer_idx: int, card: CardItem, sim_ench: str, tier: str | None = None
) -> OwnedItem:
    return OwnedItem(
        instance_id=f"sim_{offer_idx}_{card.id[:6]}",
        template_id=card.id,
        title=card.title,
        size=card.size,
        slots=card.slots,
        tier=tier or card.starting_tier,
        socket=99,
        section="Storage",
        enchantment=sim_ench,
    )


def _apply_offer_to_items(
    items: list[OwnedItem],
    offer_idx: int,
    card: CardItem,
    sim_ench: str,
    offer_tier: str | None = None,
) -> tuple[list[OwnedItem], str, bool]:
    """Past één offer toe op een kopie van ``items``.

    Een duplicaat van een eigen item wordt samengevoegd tot een tier-upgrade van het
    bestaande item (zelfde plek, zelfde enchantment), niet als extra exemplaar naast het
    bord gezet. Geeft de nieuwe itemlijst, het betrokken ``instance_id`` en ``is_upgrade``.
    """
    for i, existing in enumerate(items):
        if existing.template_id != card.id:
            continue
        nxt = _next_tier(existing.tier)
        upgraded = OwnedItem(
            instance_id=existing.instance_id,
            template_id=existing.template_id,
            title=existing.title,
            size=existing.size,
            slots=existing.slots,
            tier=nxt or existing.tier,
            socket=existing.socket,
            section=existing.section,
            enchantment=existing.enchantment,
        )
        new_items = list(items)
        new_items[i] = upgraded
        return new_items, existing.instance_id, True
    sim_item = _offer_sim_item(offer_idx, card, sim_ench, offer_tier)
    return [*items, sim_item], sim_item.instance_id, False


def _sim_outcomes_close(
    wc_a: float | None,
    ci_a: tuple[float | None, float | None],
    wc_b: float | None,
    ci_b: tuple[float | None, float | None],
) -> bool:
    """True als twee offer-winstkansen in elkaars ruis vallen (Wilson-interval van ``sim_eval``).

    Bij verzadiging (bijna 0 of 1) of overlappende intervallen zegt het verschil niets;
    dan beslist de heuristische score als tiebreaker.
    """
    if wc_a is None or wc_b is None:
        return True
    if abs(wc_a - wc_b) < 1e-9:
        return True
    if (wc_a <= 0.05 and wc_b <= 0.05) or (wc_a >= 0.95 and wc_b >= 0.95):
        return True
    a_lo, a_hi = ci_a
    b_lo, b_hi = ci_b
    if None not in (a_lo, a_hi, b_lo, b_hi):
        return not (a_hi < b_lo or b_hi < a_lo)
    return False


def recommend_offers(
    hero: str,
    owned_items: list[OwnedItem],
    offered_items: list[dict[str, Any]],
    builds: list[dict[str, Any]],
    gamedata: GameData,
    max_slots: int = MAX_BOARD_SLOTS,
    skills: list[SkillCard] | None = None,
    slot_effects: dict[int, str] | None = None,
    baseline: dict[str, Any] | None = None,
    day: int = 1,
    health: int | None = None,
    sim_budget_ms: float | None = None,
    use_sim: bool = True,
    level: int | None = None,
    gold: int | None = None,
    meta_stats: Any = None,
) -> list[dict[str, Any]]:
    if not offered_items:
        return []
    phase = run_phase(day, level)

    per_offer_budget = SIM_BOARD_BUDGET_MS
    if sim_budget_ms is not None:
        per_offer_budget = max(
            20.0, min(SIM_BOARD_BUDGET_MS, float(sim_budget_ms) / max(1, len(offered_items)))
        )
    else:
        per_offer_budget = max(
            40.0, min(SIM_BOARD_BUDGET_MS, SIM_OFFER_TOTAL_BUDGET_MS / max(1, len(offered_items)))
        )

    hero_clean = (hero or "").strip()
    hero_builds = [
        b for b in builds if not hero_clean or b.get("hero", "").lower() == hero_clean.lower()
    ]
    if baseline is None:
        baseline = baseline_placement(
            hero,
            owned_items,
            builds,
            gamedata,
            max_slots,
            skills,
            slot_effects,
            day=day,
            health=health,
            sim_budget_ms=per_offer_budget,
            use_sim=use_sim,
            level=level,
            meta_stats=meta_stats,
        )
    base_score = baseline["score"]
    base_wc = baseline.get("win_chance")
    base_ci_low = baseline.get("_win_ci_low")
    base_ci_high = baseline.get("_win_ci_high")
    if use_sim and base_wc is None and not sim_eval.skip_sim():  # snelle fase: geen tweede baseline (HOME-242)
        fresh_base = baseline_placement(
            hero,
            owned_items,
            builds,
            gamedata,
            max_slots,
            skills,
            slot_effects,
            day=day,
            health=health,
            sim_budget_ms=per_offer_budget,
            use_sim=True,
            level=level,
            meta_stats=meta_stats,
        )
        base_wc = fresh_base.get("win_chance")
        base_ci_low = fresh_base.get("_win_ci_low")
        base_ci_high = fresh_base.get("_win_ci_high")
    owned_ids = {o.template_id for o in owned_items}

    build_weights = [
        _build_weight(b, owned_items, gamedata, day, phase) for b in hero_builds
    ]
    in_progress_builds = [
        (b, w)
        for b, w in zip(hero_builds, build_weights)
        if any(tid in owned_ids for tid in (b.get("item_ids") or []))
    ]

    results: list[dict[str, Any]] = []
    order_cache: dict[tuple[Any, ...], Any] = {}  # gedeelde bordzoektocht tussen offers (HOME-242)
    for idx, offer in enumerate(offered_items):
        tid = offer.get("template_id", "")
        sim_ench = normalize_enchantment(offer.get("enchantment"))
        card = gamedata.get_effective_item(tid, sim_ench)
        if not card:
            continue

        reasons: list[str] = []
        raw_points = 0.0
        if sim_ench:
            reasons.append(tr("offer.with_enchant", enchantment=sim_ench))
        income_item = _is_income_card(card)
        price = offer_price(offer, card)

        offer_tier = str(offer.get("tier") or card.starting_tier)
        tier_chance = _shop_tier_chance(gamedata, day, offer_tier)
        if offer_tier not in ("Bronze", "Silver") and tier_chance is not None and tier_chance <= 0.0:
            # De shop-tiertabel uit de speldata: bv. Gold is vóór dag 6 niet te koop.
            raw_points -= GOLD_TIER_UNAVAILABLE_PENALTY
            reasons.append(tr("offer.tier_unavailable", tier=offer_tier, day=int(day or 1)))
        if gold is not None and price > int(gold):
            raw_points -= 12.0
            reasons.append(tr("offer.unaffordable", price=price, gold=int(gold)))

        preview_items, sim_id, is_upgrade = _apply_offer_to_items(
            owned_items, idx, card, sim_ench, offer_tier
        )
        if is_upgrade:
            raw_points += OFFER_UPGRADE_BONUS
            reasons.append(tr("offer.upgrade_owned"))

        sim_meta: dict[str, Any] = {}
        with_offer = optimize_placement(
            preview_items,
            gamedata,
            builds=hero_builds,
            max_slots=max_slots,
            skills=skills,
            slot_effects=slot_effects,
            day=day,
            health=health,
            hero=hero,
            sim_budget_ms=per_offer_budget,
            use_sim=use_sim,
            sim_meta=sim_meta,
            level=level,
            order_cache=order_cache,
            meta_stats=meta_stats,
        )
        delta = with_offer["score"] - base_score

        if is_upgrade:
            delta = max(delta, OFFER_UPGRADE_DELTA_FLOOR)

        raw_points += max(-10.0, delta) * 1.15
        wc = with_offer.get("win_chance")
        cov = with_offer.get("sim_coverage")
        win_delta = (
            round(wc - base_wc, 4)
            if (wc is not None and base_wc is not None)
            else None
        )
        sim_used = bool(
            use_sim
            and win_delta is not None
            and cov is not None
            and cov >= SIM_MIN_COVERAGE
        )
        sim_tied = bool(
            sim_used
            and _sim_outcomes_close(
                base_wc,
                (base_ci_low, base_ci_high),
                wc,
                (sim_meta.get("ci_low"), sim_meta.get("ci_high")),
            )
        )
        if not sim_used:
            if delta >= 12.0 and not is_upgrade:
                reasons.append(tr("offer.strong_synergy", delta=f"{delta:.0f}"))
            elif delta >= 5.0 and not is_upgrade:
                reasons.append(tr("offer.fits_board", delta=f"{delta:.0f}"))

        in_prog_hits = [
            (b, w)
            for b, w in in_progress_builds
            if tid in (b.get("item_ids") or [])
        ]
        meta_hits = [
            (b, w)
            for b, w in zip(hero_builds, build_weights)
            if tid in (b.get("item_ids") or [])
        ]

        if in_prog_hits:
            base_bonus = min(24.0, 12.0 + len(in_prog_hits) * 4.0)
            meta_weight = sum(w for _, w in in_prog_hits) / len(in_prog_hits)
            raw_points += base_bonus * meta_weight
            b_names = ", ".join(
                (b.get("archetype") or b.get("title") or "Meta Build")
                for b, _ in in_prog_hits[:2]
            )
            reasons.append(tr("offer.meta_in_progress", builds=b_names))
            if meta_weight < 0.6:
                reasons.append(tr("offer.meta_weaker", pct=f"{meta_weight * 100:.0f}"))
        elif meta_hits:
            base_bonus = min(12.0, len(meta_hits) * 2.5)
            meta_weight = sum(w for _, w in meta_hits) / len(meta_hits)
            raw_points += base_bonus * meta_weight
            reasons.append(tr("offer.meta_common", count=len(meta_hits)))
            if meta_weight < 0.6:
                reasons.append(tr("offer.meta_weaker", pct=f"{meta_weight * 100:.0f}"))

        if hero_clean and card.heroes and hero_clean not in card.heroes and "Common" not in card.heroes:
            raw_points -= 8.0
            reasons.append(tr("offer.off_hero", heroes=", ".join(card.heroes)))
        elif hero_clean and hero_clean in card.heroes:
            raw_points += 4.0

        if skills:
            matched_skills: list[str] = []
            for sk in skills:
                if any(
                    r.is_combat and r.polarity > 0 and card_matches_condition(card, r.condition, card.starting_tier)
                    for r in sk.positional_rules
                ) or any(
                    sr.is_combat and sr.polarity > 0 and card_matches_condition(card, sr.condition, card.starting_tier)
                    for sr in sk.section_rules
                ):
                    matched_skills.append(sk.title)
            if matched_skills:
                reasons.append(
                    tr("offer.boosted_by_skill", skills=", ".join(dict.fromkeys(matched_skills[:3])))
                )

        on_new_board = any(
            it["instance_id"] == sim_id
            for it in with_offer["recommended_board"]
        )
        swapped_out = [
            it["title"]
            for it in with_offer["recommended_stash"]
            if it["instance_id"] != sim_id
            and any(b["instance_id"] == it["instance_id"] for b in baseline["recommended_board"])
        ]
        if on_new_board and swapped_out:
            reasons.append(tr("offer.replaces", items=", ".join(swapped_out)))
        elif not on_new_board and not is_upgrade:
            if income_item:
                # Inkomsten-items horen vaak in de stash, maar worden hieronder op
                # hun economische waarde beoordeeld i.p.v. standaard afgewezen.
                pass
            elif not card.is_combat_item:
                reasons.append(tr("offer.economy_stash"))
            else:
                raw_points -= 6.0
                reasons.append(tr("offer.to_stash"))

        if phase == "early":
            if card.is_combat_item and on_new_board:
                raw_points += EARLY_TEMPO_BONUS
                reasons.append(tr("offer.early_tempo"))
            if income_item:
                raw_points += _economy_points(card, day, level)
                reasons.append(tr("offer.income_early"))
        elif phase == "mid":
            if income_item:
                raw_points += _economy_points(card, day, level)
                reasons.append(tr("offer.income_mid"))
        else:
            if card.has_scaling:
                raw_points += LATE_SCALING_BONUS
                reasons.append(tr("offer.late_scaling"))
            if income_item:
                raw_points -= ECONOMY_LATE_PENALTY
                reasons.append(tr("offer.income_late"))

        if with_offer.get("slow_board"):
            first_ms = with_offer.get("first_fire_ms") or 0
            reasons.append(tr("offer.slow_board", seconds=f"{first_ms / 1000:.1f}"))

        meta_pts, meta_stat = _meta_card_bonus(meta_stats, hero_clean, card.id, day)
        meta_pts *= _meta_day_weight(day)
        heuristic_norm = max(0, min(100, round(32 + raw_points * 1.15 + meta_pts)))
        if meta_stat is not None and abs(meta_pts) >= 0.5:
            reasons.append(_meta_card_reason("offer.meta_stats", meta_stat))
        if sim_used:
            reasons.append(tr("offer.win_delta", delta=f"{win_delta * 100:+.1f}"))
            if sim_tied:
                # De sim kan dit offer niet van het huidige bord onderscheiden
                # (verzadigd of binnen de Wilson-ruis): de heuristische score is dan
                # de score; de sorteerfunctie gebruikt die ook als tiebreaker.
                norm_score = heuristic_norm
            else:
                # Winstkans is leidend; ``score`` blijft een geheel getal 0..100.
                # De meta-bonus stuurt hier slechts begrensd bij (sim blijft leidend).
                norm_score = max(
                    0, min(100, round(50.0 + win_delta * 250.0 + meta_pts * META_SIM_WEIGHT))
                )
        else:
            norm_score = heuristic_norm
            if wc is not None and cov is not None and cov < SIM_MIN_COVERAGE:
                reasons.append(tr("offer.sim_low_coverage", pct=f"{cov * 100:.0f}"))

        if not reasons:
            reasons.append(tr("offer.neutral"))

        results.append(
            {
                "template_id": card.id,
                "title": card.title,
                "enchantment": sim_ench,
                "size": card.size,
                "slots": card.slots,
                "tier": offer_tier,
                "starting_tier": card.starting_tier,
                "heroes": card.heroes,
                "tags": card.tags,
                "tooltips": card.tooltips,
                "source": offer.get("source", "manual"),
                "confidence": offer.get("confidence", 100.0),
                "price": price,
                "score": norm_score,
                "synergy_delta": round(delta, 1),
                "is_upgrade": is_upgrade,
                "phase": phase,
                "income_item": income_item,
                "affordable": None if gold is None else price <= int(gold),
                "meta_build_count": len(meta_hits),
                "in_progress_build_count": len(in_prog_hits),
                "reasons": reasons,
                "preview_board": with_offer,
                "win_chance": None if wc is None else round(wc, 4),
                "win_chance_delta": win_delta,
                "sim_coverage": None if cov is None else round(cov, 4),
                "sim_used": sim_used,
                "_heuristic_score": heuristic_norm,
                "_win_ci_low": sim_meta.get("ci_low"),
                "_win_ci_high": sim_meta.get("ci_high"),
            }
        )

    def _offer_cmp(a: dict[str, Any], b: dict[str, Any]) -> int:
        """Gesimuleerde winstkans leidend; heuristische score als tiebreaker.

        Vallen twee offers binnen de ruis van hun Wilson-intervallen (of zijn beide
        verzadigd), dan beslist de heuristische score; anders de winstkansdelta.
        """
        a_sim = bool(a.get("sim_used"))
        b_sim = bool(b.get("sim_used"))
        if a_sim and b_sim:
            close = _sim_outcomes_close(
                a.get("win_chance"),
                (a.get("_win_ci_low"), a.get("_win_ci_high")),
                b.get("win_chance"),
                (b.get("_win_ci_low"), b.get("_win_ci_high")),
            )
            if close:
                ka: tuple[Any, ...] = (
                    a["_heuristic_score"],
                    a["win_chance_delta"],
                    a["synergy_delta"],
                )
                kb: tuple[Any, ...] = (
                    b["_heuristic_score"],
                    b["win_chance_delta"],
                    b["synergy_delta"],
                )
            else:
                ka = (a["win_chance_delta"], a["_heuristic_score"], a["synergy_delta"])
                kb = (b["win_chance_delta"], b["_heuristic_score"], b["synergy_delta"])
            return (ka > kb) - (ka < kb)
        # Niet (beide) gesimuleerd: de integer-score eerst, dan heuristiek en delta.
        ka = (
            a["score"],
            1 if a_sim else 0,
            a["_heuristic_score"],
            a["win_chance_delta"] if a["win_chance_delta"] is not None else -2.0,
            a["synergy_delta"],
        )
        kb = (
            b["score"],
            1 if b_sim else 0,
            b["_heuristic_score"],
            b["win_chance_delta"] if b["win_chance_delta"] is not None else -2.0,
            b["synergy_delta"],
        )
        return (ka > kb) - (ka < kb)

    results.sort(key=cmp_to_key(_offer_cmp), reverse=True)
    for rank, r in enumerate(results, start=1):
        r["rank"] = rank
        if rank == 1 and r["score"] >= 55:
            _set_verdict(r, "verdict.best", "best")
        elif r["score"] >= 60:
            _set_verdict(r, "verdict.strong", "strong")
        elif r["score"] >= 40:
            _set_verdict(r, "verdict.situational", "situational")
        else:
            _set_verdict(r, "verdict.skip", "skip")
        r.pop("_heuristic_score", None)
        r.pop("_win_ci_low", None)
        r.pop("_win_ci_high", None)
    return results


def _empty_purchase_plan(gold: int | None, use_sim: bool) -> dict[str, Any]:
    return {
        "gold": gold,
        "steps": [],
        "total_cost": 0,
        "total_win_chance_delta": None,
        "final_win_chance": None,
        "sim_coverage": None,
        "basis": "sim" if use_sim else "heuristic",
        "reasons": [],
    }


def build_purchase_plan(
    hero: str,
    owned_items: list[OwnedItem],
    offered_items: list[dict[str, Any]],
    builds: list[dict[str, Any]],
    gamedata: GameData,
    max_slots: int = MAX_BOARD_SLOTS,
    skills: list[SkillCard] | None = None,
    slot_effects: dict[int, str] | None = None,
    baseline: dict[str, Any] | None = None,
    recommendations: list[dict[str, Any]] | None = None,
    day: int = 1,
    gold: int | None = None,
    health: int | None = None,
    sim_budget_ms: float = PLAN_SIM_BUDGET_MS,
    use_sim: bool = True,
    level: int | None = None,
    meta_stats: Any = None,
) -> dict[str, Any]:
    """Beste aankoopcombinatie binnen het beschikbare goud, als geordend stappenplan.

    Elke combinatie van offers wordt op de beste bordplaatsing en gesimuleerde winstkans
    gewaardeerd; daarna worden de stappen zo geordend dat elke aankoop opnieuw gewaardeerd
    wordt. Zonder sim (of met te lage dekking) valt het plan terug op de heuristische score.
    Vroeg in de run krijgt een inkomsten-item binnen het goudbudget economische waarde;
    laat in de run verliest het die waarde en beslist de gesimuleerde winstkans.
    """
    if not offered_items:
        return _empty_purchase_plan(gold, use_sim)
    phase = run_phase(day, level)

    hero_clean = (hero or "").strip()
    hero_builds = [
        b for b in builds if not hero_clean or b.get("hero", "").lower() == hero_clean.lower()
    ]
    t0 = time.perf_counter()
    if baseline is None:
        baseline = baseline_placement(
            hero,
            owned_items,
            builds,
            gamedata,
            max_slots,
            skills,
            slot_effects,
            day=day,
            health=health,
            sim_budget_ms=min(SIM_BOARD_BUDGET_MS, max(20.0, sim_budget_ms * 0.4)),
            use_sim=use_sim,
            level=level,
            meta_stats=meta_stats,
        )
    base_score = float(baseline.get("score") or 0.0)
    base_wc = baseline.get("win_chance")
    if use_sim and base_wc is None:
        fresh_base = baseline_placement(
            hero,
            owned_items,
            builds,
            gamedata,
            max_slots,
            skills,
            slot_effects,
            day=day,
            health=health,
            sim_budget_ms=min(SIM_BOARD_BUDGET_MS, max(20.0, sim_budget_ms * 0.4)),
            use_sim=True,
            level=level,
            meta_stats=meta_stats,
        )
        base_wc = fresh_base.get("win_chance")
    rec_map = {
        (
            r.get("template_id"),
            normalize_enchantment(r.get("enchantment")),
            str(r.get("tier") or r.get("starting_tier") or ""),
        ): r
        for r in (recommendations or [])
        if r.get("template_id")
    }

    cands: list[dict[str, Any]] = []
    for idx, offer in enumerate(offered_items):
        tid = offer.get("template_id", "")
        sim_ench = normalize_enchantment(offer.get("enchantment"))
        card = gamedata.get_effective_item(tid, sim_ench)
        if not card:
            continue
        tier = str(offer.get("tier") or card.starting_tier)
        preview_items, item_id, is_upgrade = _apply_offer_to_items(
            owned_items, idx, card, sim_ench, tier
        )
        price = offer_price(offer, card)
        rec = rec_map.get((tid, sim_ench, tier))
        cands.append(
            {
                "idx": idx,
                "offer": offer,
                "card": card,
                "sim_ench": sim_ench,
                "tier": tier,
                "item_id": item_id,
                "is_upgrade": is_upgrade,
                "preview_items": preview_items,
                "price": price,
                "preview": rec.get("preview_board") if rec else None,
                "win_chance": rec.get("win_chance") if rec else None,
                "sim_coverage": rec.get("sim_coverage") if rec else None,
                "sim_used": bool(rec.get("sim_used")) if rec else False,
                "economy_points": _economy_points(card, day, level),
                "income_item": _is_income_card(card),
            }
        )
    if not cands:
        return _empty_purchase_plan(gold, use_sim)

    def _remaining_ms() -> float:
        return sim_budget_ms - (time.perf_counter() - t0) * 1000.0

    def _items_for(indices: list[int]) -> list[OwnedItem]:
        items = list(owned_items)
        for i in indices:
            c = cands[i]
            items, _item_id, _is_upgrade = _apply_offer_to_items(
                items, c["idx"], c["card"], c["sim_ench"], c["tier"]
            )
        return items

    def _ensure_single(c: dict[str, Any]) -> None:
        if c["preview"] is not None:
            return
        budget = min(SIM_BOARD_BUDGET_MS, max(10.0, _remaining_ms() / max(1, len(cands))))
        opt = optimize_placement(
            c["preview_items"],
            gamedata,
            builds=hero_builds,
            max_slots=max_slots,
            skills=skills,
            slot_effects=slot_effects,
            day=day,
            health=health,
            hero=hero,
            sim_budget_ms=budget,
            use_sim=use_sim,
            level=level,
            meta_stats=meta_stats,
        )
        c["preview"] = opt
        c["win_chance"] = opt.get("win_chance")
        c["sim_coverage"] = opt.get("sim_coverage")
        c["sim_used"] = bool(
            use_sim
            and c["win_chance"] is not None
            and base_wc is not None
            and c["sim_coverage"] is not None
            and c["sim_coverage"] >= SIM_MIN_COVERAGE
        )

    for c in cands:
        _ensure_single(c)

    n = len(cands)
    budget = None if gold is None else max(0, int(gold))
    feasible: list[tuple[float, int, int]] = []
    for mask in range(1, 1 << n):
        bidxs = [i for i in range(n) if mask & (1 << i)]
        cost = sum(cands[i]["price"] for i in bidxs)
        if budget is not None and cost > budget:
            continue
        h_est = 0.0
        for i in bidxs:
            prev = cands[i]["preview"] or {}
            h_est += float(prev.get("score") or 0.0) - base_score
        feasible.append((h_est, mask, cost))
    if not feasible:
        plan = _empty_purchase_plan(gold, use_sim)
        plan["reasons"] = [tr("plan.no_affordable", gold=gold if gold is not None else 0)]
        return plan

    singles = [e for e in feasible if e[1] and (e[1] & (e[1] - 1)) == 0]
    others = sorted(
        (e for e in feasible if e[1] and (e[1] & (e[1] - 1)) != 0),
        key=lambda e: (e[0], -e[2], e[1]),
        reverse=True,
    )
    kept = singles + others[: max(0, PLAN_MAX_COMBOS - len(singles))]

    subset_cache: dict[int, dict[str, Any]] = {}

    def _eval_subset(mask: int, combo_budget: float | None = None) -> dict[str, Any]:
        hit = subset_cache.get(mask)
        if hit is not None:
            return hit
        bidxs = [i for i in range(n) if mask & (1 << i)]
        cost = sum(cands[i]["price"] for i in bidxs)
        if len(bidxs) == 1:
            c = cands[bidxs[0]]
            opt = c["preview"]
            wc = c.get("win_chance")
            cov = c.get("sim_coverage")
            sim_ok = bool(c.get("sim_used"))
        else:
            if combo_budget is None:
                remaining = max(10.0, _remaining_ms())
                combo_budget = min(SIM_BOARD_BUDGET_MS, remaining)
            opt = optimize_placement(
                _items_for(bidxs),
                gamedata,
                builds=hero_builds,
                max_slots=max_slots,
                skills=skills,
                slot_effects=slot_effects,
                day=day,
                health=health,
                hero=hero,
                sim_budget_ms=max(10.0, combo_budget),
                use_sim=use_sim and combo_budget > 0,
                level=level,
                meta_stats=meta_stats,
            )
            wc = opt.get("win_chance")
            cov = opt.get("sim_coverage")
            sim_ok = bool(
                use_sim
                and wc is not None
                and base_wc is not None
                and cov is not None
                and cov >= SIM_MIN_COVERAGE
            )
        hdelta = round(float((opt or {}).get("score") or 0.0) - base_score, 4)
        econ_points = sum(float(cands[i].get("economy_points") or 0.0) for i in bidxs)
        total_delta = None
        if sim_ok and wc is not None and base_wc is not None:
            total_delta = round(wc - base_wc, 4)
        res = {
            "mask": mask,
            "indices": bidxs,
            "cost": cost,
            "opt": opt or {},
            "win_chance": wc,
            "sim_coverage": cov,
            "sim_used": sim_ok,
            "heuristic_delta": hdelta,
            "economy_points": round(econ_points, 2),
            "total_win_chance_delta": total_delta,
        }
        subset_cache[mask] = res
        return res

    # Singles gebruiken de al berekende previews; combinaties krijgen een eerlijk deel van het budget.
    multi_left = sum(1 for _, m, _ in kept if (m & (m - 1)) != 0)
    for _h, mask, _cost in kept:
        if (mask & (mask - 1)) == 0:
            _eval_subset(mask)
            continue
        share = max(10.0, _remaining_ms() / max(1, multi_left))
        multi_left -= 1
        _eval_subset(mask, combo_budget=min(SIM_BOARD_BUDGET_MS, share))

    def _rank_key(res: dict[str, Any]) -> tuple[Any, ...]:
        if res["sim_used"]:
            # Winstkans blijft leidend; economiewaarde telt pas mee bij gelijke
            # winstkans (bv. een inkomsten-item dat het bord niet sterker maakt).
            return (
                2,
                res["win_chance"] if res["win_chance"] is not None else -1.0,
                float(res.get("economy_points") or 0.0),
                res["heuristic_delta"],
                -res["cost"],
                -len(res["indices"]),
            )
        return (
            1,
            res["heuristic_delta"] + float(res.get("economy_points") or 0.0),
            float(res.get("economy_points") or 0.0),
            -res["cost"],
            -len(res["indices"]),
        )

    positive = []
    for res in subset_cache.values():
        econ_points = float(res.get("economy_points") or 0.0)
        if res["sim_used"]:
            wc = res["win_chance"]
            if wc is None or base_wc is None:
                continue
            if wc > base_wc + 1e-9:
                positive.append(res)
            elif econ_points > 0 and wc >= base_wc - 1e-9:
                # Vroeg in de run: inkomsten-item binnen budget en bord blijft gelijk.
                positive.append(res)
        elif res["heuristic_delta"] > 1e-9 or econ_points > 0:
            positive.append(res)
    if not positive:
        plan = _empty_purchase_plan(gold, use_sim)
        plan["reasons"] = [tr("plan.no_gain")]
        return plan

    best = max(positive, key=_rank_key)

    # Volgorde van de stappen: kies telkens de aankoop die het bord het sterkst maakt.
    ordered: list[int] = []
    remaining = set(best["indices"])
    cur_mask = 0
    while remaining:
        pick = None
        pick_key = None
        for i in sorted(remaining):
            nxt_mask = cur_mask | (1 << i)
            if nxt_mask not in subset_cache:
                _eval_subset(nxt_mask, combo_budget=min(40.0, max(10.0, _remaining_ms())))
            res_i = subset_cache[nxt_mask]
            key_i = _rank_key(res_i)
            if pick_key is None or key_i > pick_key:
                pick_key = key_i
                pick = i
        ordered.append(pick)
        remaining.remove(pick)
        cur_mask |= 1 << pick

    steps: list[dict[str, Any]] = []
    prev_board_ids = {
        str(it.get("instance_id"))
        for it in (baseline.get("recommended_board") or [])
        if it.get("instance_id")
    }
    prev_wc = base_wc
    prefix_mask = 0
    cumulative_cost = 0
    for step_no, i in enumerate(ordered, start=1):
        prefix_mask |= 1 << i
        res = subset_cache[prefix_mask]
        c = cands[i]
        opt = res["opt"]
        board_item = next(
            (
                it
                for it in (opt.get("recommended_board") or [])
                if it.get("instance_id") == c["item_id"]
            ),
            None,
        )
        slot_start = int(board_item.get("slot_start", 0)) if board_item else None
        slot_end = int(board_item.get("slot_end", slot_start)) if board_item else None
        to_stash = [
            it.get("title", "")
            for it in (opt.get("recommended_stash") or [])
            if str(it.get("instance_id")) in prev_board_ids
            and it.get("instance_id") != c["item_id"]
        ]
        cumulative_cost += c["price"]
        wc = res["win_chance"]
        total_delta = res["total_win_chance_delta"]
        step_delta = (
            round(wc - prev_wc, 4) if (wc is not None and prev_wc is not None) else None
        )
        reasons = [tr("plan.buy", item=c["card"].title, price=c["price"])]
        if slot_start is not None:
            reasons.append(tr("plan.place", item=c["card"].title, slot=slot_start + 1))
        if to_stash:
            reasons.append(tr("plan.replace", items=", ".join(to_stash)))
        if c.get("economy_points", 0) > 0:
            reasons.append(tr("plan.economy_gain"))
        if total_delta is not None and wc is not None:
            reasons.append(
                tr(
                    "plan.gain",
                    delta=f"{total_delta * 100:+.1f}",
                    win=f"{wc * 100:.0f}",
                )
            )
        elif res["heuristic_delta"] > 0:
            reasons.append(tr("plan.gain_score", delta=f"{res['heuristic_delta']:.1f}"))
        steps.append(
            {
                "order": step_no,
                "template_id": c["card"].id,
                "title": c["card"].title,
                "enchantment": c["sim_ench"],
                "price": c["price"],
                "gold_after": (int(gold) - cumulative_cost) if gold is not None else None,
                "slot_start": slot_start,
                "slot_end": slot_end,
                "position": (slot_start + 1) if slot_start is not None else None,
                "to_stash": to_stash,
                "replaces": list(to_stash),
                "win_chance": None if wc is None else round(wc, 4),
                "win_chance_delta": total_delta,
                "win_chance_step_delta": step_delta,
                "sim_coverage": res["sim_coverage"],
                "sim_used": res["sim_used"],
                "income_item": bool(c.get("income_item")),
                "economy_points": c.get("economy_points", 0.0),
                "reasons": reasons,
            }
        )
        prev_board_ids = {
            str(it.get("instance_id"))
            for it in (opt.get("recommended_board") or [])
            if it.get("instance_id")
        }
        prev_wc = wc

    final_wc = best["win_chance"]
    plan = {
        "gold": gold,
        "steps": steps,
        "total_cost": sum(cands[i]["price"] for i in best["indices"]),
        "total_win_chance_delta": best["total_win_chance_delta"],
        "final_win_chance": None if final_wc is None else round(final_wc, 4),
        "sim_coverage": best["sim_coverage"],
        "basis": "sim" if best["sim_used"] else "heuristic",
        "reasons": [],
    }
    if best["sim_used"] and best["total_win_chance_delta"] is not None:
        plan["reasons"] = [
            tr(
                "plan.summary",
                count=len(steps),
                cost=plan["total_cost"],
                delta=f"{best['total_win_chance_delta'] * 100:+.1f}",
            )
        ]
    elif best["heuristic_delta"] > 0 or best.get("economy_points", 0) > 0:
        plan["reasons"] = [
            tr("plan.summary_score", count=len(steps), cost=plan["total_cost"], delta=f"{best['heuristic_delta']:.1f}")
        ]
    if best.get("economy_points", 0) > 0:
        plan["reasons"].append(tr("plan.economy_gain"))
    if best["opt"].get("slow_board"):
        first_ms = best["opt"].get("first_fire_ms") or 0
        plan["reasons"].append(tr("explain.slow_board", seconds=f"{first_ms / 1000:.1f}"))
    return plan


def recommend_skills(
    hero: str,
    owned_items: list[OwnedItem],
    offered_skills: list[dict[str, Any]],
    builds: list[dict[str, Any]],
    gamedata: GameData,
    max_slots: int = MAX_BOARD_SLOTS,
    current_skills: list[SkillCard] | None = None,
    slot_effects: dict[int, str] | None = None,
    baseline: dict[str, Any] | None = None,
    day: int = 1,
    health: int | None = None,
    sim_budget_ms: float | None = None,
    use_sim: bool = True,
    meta_stats: Any = None,
) -> list[dict[str, Any]]:
    if not offered_skills:
        return []

    per_skill_budget = SIM_BOARD_BUDGET_MS
    if sim_budget_ms is not None:
        per_skill_budget = max(
            20.0, min(SIM_BOARD_BUDGET_MS, float(sim_budget_ms) / max(1, len(offered_skills)))
        )

    hero_clean = (hero or "").strip()
    hero_builds = [
        b for b in builds if not hero_clean or b.get("hero", "").lower() == hero_clean.lower()
    ]
    cur_sks = list(current_skills or [])
    cur_skill_ids = {s.id for s in cur_sks}

    if baseline is None:
        baseline = baseline_placement(
            hero,
            owned_items,
            builds,
            gamedata,
            max_slots,
            cur_sks,
            slot_effects,
            day=day,
            health=health,
            sim_budget_ms=per_skill_budget,
            use_sim=use_sim,
            meta_stats=meta_stats,
        )
    base_score = baseline["score"]
    board_cards: list[tuple[CardItem, str]] = []
    for it in baseline.get("recommended_board") or []:
        c = gamedata.get_effective_item(it.get("template_id", ""), it.get("enchantment"))
        if c:
            board_cards.append((c, it.get("tier") or c.starting_tier))

    skill_tier_pts = {"Bronze": 0.0, "Silver": 4.0, "Gold": 9.0, "Diamond": 14.0, "Legendary": 16.0}
    results: list[dict[str, Any]] = []

    for offer in offered_skills:
        tid = offer.get("template_id", "")
        sk = gamedata.get_skill(tid)
        if not sk:
            continue

        already_owned = sk.id in cur_skill_ids
        with_sk = optimize_placement(
            owned_items,
            gamedata,
            builds=hero_builds,
            max_slots=max_slots,
            skills=cur_sks if already_owned else cur_sks + [sk],
            slot_effects=slot_effects,
            day=day,
            health=health,
            hero=hero,
            sim_budget_ms=per_skill_budget,
            use_sim=use_sim,
            meta_stats=meta_stats,
        )
        board_delta = with_sk["score"] - base_score

        sec_matched_cards: set[str] = set()
        for sr in sk.section_rules:
            if not sr.is_combat or sr.polarity <= 0:
                continue
            for c, tier in board_cards:
                if card_matches_condition(c, sr.condition, tier):
                    sec_matched_cards.add(c.title)

        pos_matched_cards: set[str] = set()
        pos_modes: list[str] = []
        for pr in sk.positional_rules:
            if not pr.is_combat or pr.polarity <= 0:
                continue
            pos_modes.append(_mode_label(pr.target_mode, pr.target_mode))
            for c, tier in board_cards:
                if card_matches_condition(c, pr.condition, tier):
                    pos_matched_cards.add(c.title)

        raw = 35.0
        raw += max(-6.0, min(22.0, board_delta)) * 2.2
        raw += min(24.0, len(sec_matched_cards) * 6.0)
        if pos_matched_cards:
            raw += 10.0
        raw += skill_tier_pts.get(sk.starting_tier, 0.0)
        if hero_clean and (hero_clean in sk.heroes or "Common" in sk.heroes):
            raw += 6.0
        if already_owned:
            raw -= 30.0

        meta_pts, meta_stat = _meta_card_bonus(meta_stats, hero_clean, sk.id, day)
        meta_pts *= _meta_day_weight(day)
        raw += meta_pts
        norm_score = max(0, min(100, round(raw)))

        reasons: list[str] = []
        if meta_stat is not None and abs(meta_pts) >= 0.5:
            reasons.append(_meta_card_reason("skill.meta_stats", meta_stat))
        if already_owned:
            reasons.append(tr("skill.already_owned"))
        if board_delta >= 2.0:
            reasons.append(tr("skill.board_delta", delta=f"{board_delta:.1f}"))
        if sec_matched_cards:
            sample = ", ".join(sorted(sec_matched_cards)[:3])
            reasons.append(tr("skill.boosts_items", count=len(sec_matched_cards), sample=sample))
        if pos_matched_cards:
            reasons.append(
                tr(
                    "skill.positional",
                    modes=", ".join(dict.fromkeys(pos_modes[:2])),
                    items=", ".join(sorted(pos_matched_cards)[:2]),
                )
            )
        if sk.starting_tier in ("Gold", "Diamond", "Legendary"):
            reasons.append(tr("skill.strong_start_tier", tier=sk.starting_tier))
        if not reasons:
            reasons.append(tr("skill.generic"))

        results.append(
            {
                "template_id": sk.id,
                "title": sk.title,
                "starting_tier": sk.starting_tier,
                "heroes": sk.heroes,
                "tags": sk.tags,
                "tooltips": sk.tooltips,
                "icon_url": f"/api/skill-icons/{sk.id}",
                "source": offer.get("source", "manual"),
                "confidence": offer.get("confidence", 100.0),
                "score": norm_score,
                "synergy_delta": round(board_delta, 1),
                "reasons": reasons,
            }
        )

    results.sort(key=lambda r: (r["score"], r["synergy_delta"]), reverse=True)
    for rank, r in enumerate(results, start=1):
        r["rank"] = rank
        if r["score"] >= 74:
            _set_verdict(r, "verdict.best", "best")
        elif r["score"] >= 56:
            _set_verdict(r, "verdict.strong", "strong")
        elif r["score"] >= 38:
            _set_verdict(r, "verdict.situational", "situational")
        else:
            _set_verdict(r, "verdict.skip", "skip")
    return results


# --- Win chance against monster encounters (HOME-167) ---------------------------------
_WIN_CACHE: "OrderedDict[tuple[str, str], dict[str, Any]]" = OrderedDict()
_WIN_CACHE_MAX = 64
WIN_SIM_RUNS = 200
WIN_SIM_BUDGET_MS = 150.0  # total for all offered monsters, so the payload stays < ~200 ms
WIN_LOW = 0.4
WIN_HIGH = 0.8
# Uitkomsten die choice_value in winstkanspunten kan waarderen (HOME-213/214).
_CHOICE_SCORED_TYPES = {
    "gold",
    "goud",
    "cost_gold",
    "gold_cost",
    "income",
    "inkomen",
    "max_health",
    "health",
    "health_max",
    "hp",
    "xp",
    "experience",
    "item_buff",
    "buff",
    "items_get",
    "item",
    "items",
}
ENC_CHOICE_BUDGET_MS = 150.0
ENC_CHOICE_RUNS = 60


def _rate_encounter_choices(
    offers: list[dict[str, Any]],
    gamedata: GameData,
    *,
    day: int,
    player: CombatantSpec | None,
) -> dict[str, Any]:
    """Waardeer event-/padopties met choice_value (alleen opties met herkenbare uitkomsten)."""
    options: list[dict[str, Any]] = []
    for offer in offers:
        tid = offer.get("template_id", "")
        try:
            enc = gamedata.get_encounter(tid)
        except Exception:
            enc = None
        if enc is None or not enc.description:
            continue
        outcomes = choice_value.parse_outcomes(enc.description)
        if not any(
            isinstance(o, dict)
            and str(o.get("type") or o.get("kind") or "").lower() in _CHOICE_SCORED_TYPES
            for o in outcomes or []
        ):
            continue
        options.append({"id": enc.id, "title": enc.title, "description": enc.description})
    if not options:
        return {}
    try:
        ctx = choice_value.ValuationContext(
            gamedata=gamedata,
            player=player,
            day=int(day or 1),
            budget_ms=ENC_CHOICE_BUDGET_MS,
            runs=ENC_CHOICE_RUNS,
        )
        ranked = choice_value.rate_options(options, ctx)
    except Exception:
        return {}
    return {str(v.option_id): v for v in ranked}


def encounter_win_chance(
    player: CombatantSpec, encounter_id: str, gamedata: GameData, budget_ms: float = WIN_SIM_BUDGET_MS
) -> dict[str, Any] | None:
    """Simulated win chance of ``player`` against the monster of ``encounter_id``.

    Cached per (player board/HP/skills, encounter): a repeated payload for the same board costs nothing.
    Returns ``None`` when the encounter is not a known monster fight or the player has no board.
    """
    monster = gamedata.get_monster(encounter_id)
    if monster is None or not player.items:
        return None
    key = (repr(player), encounter_id)
    hit = _WIN_CACHE.get(key)
    if hit is not None:
        _WIN_CACHE.move_to_end(key)
        return hit
    if sim_eval.skip_sim():
        return None
    res = simulate(player, from_monster(monster, gamedata), runs=WIN_SIM_RUNS, seed=1, time_budget_ms=budget_ms)
    out = res.to_dict()
    out["monster"] = monster.title
    out["monster_hp"] = monster.health_max
    _WIN_CACHE[key] = out
    if len(_WIN_CACHE) > _WIN_CACHE_MAX:
        _WIN_CACHE.popitem(last=False)
    return out


def recommend_encounters(
    hero: str,
    owned_items: list[OwnedItem],
    offered_encounters: list[dict[str, Any]],
    builds: list[dict[str, Any]],
    gamedata: GameData,
    max_slots: int = MAX_BOARD_SLOTS,
    active_skills: list[SkillCard] | None = None,
    day: int = 1,
    player: CombatantSpec | None = None,
    meta_stats: Any = None,
) -> list[dict[str, Any]]:
    if not offered_encounters:
        return []
    n_fights = sum(1 for o in offered_encounters if gamedata.get_monster(o.get("template_id", "")))
    sim_budget = WIN_SIM_BUDGET_MS / max(1, n_fights)

    hero_clean = (hero or "").strip()
    board_items = [it for it in owned_items if it.section == "Player"]
    used_slots = sum(it.slots for it in board_items)
    free_slots = max(0, max_slots - used_slots)

    tag_counts: Counter[str] = Counter()
    low_tier_combat = 0
    for it in board_items:
        card = gamedata.get_effective_item(it.template_id, it.enchantment)
        if not card:
            continue
        for tg in set(card.tags) | set(card.hidden_tags) | set(card.produces):
            tag_counts[tg] += 1
        if card.is_combat_item and it.tier in ("Bronze", "Silver"):
            low_tier_combat += 1

    # Collect missing meta-build items for target tags/sizes
    matched_builds = match_meta_builds(hero_clean, owned_items, builds, limit=5)
    missing_meta_cards: list[CardItem] = []
    seen_missing: set[str] = set()
    for mb in matched_builds:
        for m in mb.get("missing") or []:
            tid = m.get("template_id", "")
            if tid and tid not in seen_missing:
                c = gamedata.get_item(tid)
                if c:
                    seen_missing.add(tid)
                    missing_meta_cards.append(c)

    # Check which tags active skills want on the board
    skill_wanted_tags: set[str] = set()
    for sk in active_skills or []:
        for cond_obj in [r.condition for r in sk.positional_rules] + [
            sr.condition for sr in sk.section_rules
        ]:
            if isinstance(cond_obj, dict):
                for t in cond_obj.get("Tags") or []:
                    skill_wanted_tags.add(t)

    choice_values = _rate_encounter_choices(
        offered_encounters, gamedata, day=day, player=player
    )
    results: list[dict[str, Any]] = []
    for offer in offered_encounters:
        tid = offer.get("template_id", "")
        enc = gamedata.get_encounter(tid)
        if not enc:
            continue

        score = 38.0
        reasons: list[str] = []

        # 1. Tag matches with current board & meta targets
        tag_pts = 0.0
        for tg in enc.focus_tags:
            board_cnt = tag_counts.get(tg, 0)
            if board_cnt > 0:
                add = min(14.0, board_cnt * 7.0)
                tag_pts += add
                reasons.append(tr("enc.matches_tag", count=board_cnt, tag=tg))
            if tg in skill_wanted_tags:
                tag_pts += 6.0
                reasons.append(tr("enc.supports_skill", tag=tg))
            meta_for_tag = [
                c.title
                for c in missing_meta_cards
                if tg in c.tags or tg in c.hidden_tags or tg in c.produces
            ]
            if meta_for_tag:
                tag_pts += min(12.0, len(meta_for_tag) * 6.0)
                reasons.append(tr("enc.meta_chance", items=", ".join(meta_for_tag[:2])))
        score += min(28.0, tag_pts)

        # 2. Size fit
        for sz in enc.focus_sizes:
            meta_for_size = [c.title for c in missing_meta_cards if c.size == sz]
            if meta_for_size:
                score += 8.0
                reasons.append(tr("enc.seeks_size", size=sz, items=", ".join(meta_for_size[:2])))
            if sz == "Large" and max_slots <= 4 and free_slots < 3:
                score -= 12.0
                reasons.append(tr("enc.small_board"))
            elif sz == "Small" and free_slots == 1:
                score += 6.0
                reasons.append(tr("enc.fits_last_slot"))

        # 3. Skill vendor
        if enc.is_skill_vendor:
            if len(active_skills or []) < 4:
                score += 16.0
                reasons.append(tr("enc.early_skill"))
            else:
                score += 8.0
                reasons.append(tr("enc.extra_skill"))
            if hero_clean and hero_clean.lower() in enc.description.lower():
                score += 10.0
                reasons.append(tr("enc.hero_skills", hero=hero_clean))

        # 4. Upgrade / Enchant pedestal
        upg_spec = parse_upgrade_spec(enc.title, enc.description, enc.card_type)
        upg_recs: list[dict[str, Any]] = []
        if upg_spec is not None:
            upg_recs = recommend_upgrades(
                hero_clean,
                owned_items,
                builds,
                gamedata,
                spec=upg_spec,
                max_slots=max_slots,
                skills=active_skills,
            )
            if upg_recs:
                top_u = upg_recs[0]
                diff_txt = f" ({top_u['stat_changes'][0]})" if top_u["stat_changes"] else ""
                reasons.insert(
                    0,
                    tr(
                        "enc.best_upgrade_target",
                        title=top_u["title"],
                        current=top_u["current_tier"],
                        next=top_u["next_tier"],
                        diff=diff_txt,
                    ),
                )
                score += 24.0 if (top_u["score"] >= 68 or day >= 4) else 18.0
                if top_u.get("move_leftmost_hint"):
                    reasons.append(tr("enc.put_leftmost", item=top_u["title"]))
            else:
                score -= 22.0
                reasons.insert(0, tr("enc.no_upgrade_target"))
        elif (tf_spec := parse_transform_spec(enc.title, enc.description)) is not None:
            upg_spec = tf_spec
            upg_recs = recommend_transforms(
                hero_clean, owned_items, builds, gamedata, spec=tf_spec, skills=active_skills
            )
            if upg_recs:
                top_t = upg_recs[0]
                reasons.insert(
                    0,
                    tr(
                        "enc.best_transform_target",
                        title=top_t["title"],
                        tier=top_t["current_tier"],
                        size=top_t["size"],
                    ),
                )
                score += 16.0 if top_t["score"] >= 55 else 0.0
                if top_t.get("move_leftmost_hint"):
                    reasons.append(tr("enc.put_leftmost", item=top_t["title"]))
            else:
                score -= 22.0
                reasons.insert(0, tr("enc.no_transform_target"))
        elif (en_spec := parse_enchant_spec(enc.title, enc.description)) is not None:
            upg_spec = en_spec
            upg_recs = recommend_enchants(
                hero_clean, owned_items, builds, gamedata, spec=en_spec, skills=active_skills
            )
            if upg_recs:
                top_e = upg_recs[0]
                reasons.insert(
                    0,
                    tr(
                        "enc.best_enchant_target",
                        title=top_e["title"],
                        enchantment=en_spec["enchantment"] or "?",
                    ),
                )
                score += 16.0 if top_e["score"] >= 55 else 4.0
            else:
                score -= 12.0
                reasons.insert(0, tr("enc.no_enchant_target"))
        elif enc.is_upgrade_or_enchant:
            if low_tier_combat >= 2:
                score += 24.0 if day >= 5 else 18.0
                reasons.append(tr("enc.low_tier_combat", count=low_tier_combat))
            else:
                score += 6.0
                reasons.append(tr("enc.upgrade_enchant"))

        # 5. Economy / XP / Max Health events
        econ_tags = {"Gold", "Income", "XP"}
        if any(t in enc.focus_tags for t in econ_tags):
            score += 14.0 if day <= 4 else 6.0
            reasons.append(tr("enc.economy_xp"))
        if "Max Health" in enc.focus_tags:
            score += 12.0 if day >= 5 else 6.0
            reasons.append(tr("enc.max_health"))

        # 6. Monster fight: simulated win chance weighs in (±20) and warns when low
        win = encounter_win_chance(player, enc.id, gamedata, sim_budget) if player is not None else None
        if win is not None:
            wr = float(win["win_rate"])
            score += (wr - 0.5) * 40.0
            pct = round(wr * 100)
            if wr < WIN_LOW:
                reasons.insert(0, tr("enc.win_low", pct=pct, monster=win["monster"]))
            elif wr >= WIN_HIGH:
                reasons.append(tr("enc.win_high", pct=pct, monster=win["monster"]))
            n_unsup = len(win.get("unsupported_effects") or {})
            if n_unsup:
                # Niet-gesimuleerde effecten onderschatten de speler: toon dat expliciet
                reasons.insert(0, tr("enc.sim_unsupported", n=n_unsup))

        cv_val = choice_values.get(str(enc.id))
        if cv_val is not None and cv_val.affordable and cv_val.parts:
            cv_reason = tr("enc.choice_value", value=f"{float(cv_val.value):+.1f}")
            if enc.card_type == "TCardEncounterStep":
                # Opties van een event/keuze: de waardering in winstkanspunten is leidend.
                score = 38.0 + max(-35.0, min(60.0, float(cv_val.value)))
                reasons.insert(0, cv_reason)
            else:
                score += max(-25.0, min(25.0, float(cv_val.value)))
                reasons.append(cv_reason)

        if meta_stats is not None and getattr(meta_stats, "loaded", False):
            ns = meta_stats.node_stat(hero_clean or "*", str(enc.id), day)
            if ns:
                seen = float(ns.get("n_seen") or 0)
                conf = seen / (seen + META_ENC_CONFIDENCE_SEEN) if seen > 0 else 0.0
                pts = float(ns.get("wins_rest") or 0.0) * META_ENC_WINS_POINTS
                if ns.get("pick_pct") is not None:
                    pts += (float(ns["pick_pct"]) - 50.0) / 50.0 * META_ENC_PICK_POINTS
                pts = max(-META_ENC_MAX_POINTS, min(META_ENC_MAX_POINTS, pts * conf))
                score += pts
                if abs(pts) >= 0.5:
                    reasons.append(
                        tr(
                            "enc.meta_node",
                            pick=f"{float(ns.get('pick_pct') or 0.0):.0f}",
                            wins=f"{float(ns.get('wins_rest') or 0.0):+.2f}",
                        )
                    )

        if not reasons:
            reasons.append(enc.description or tr("enc.generic"))

        norm_score = max(0, min(100, round(score)))
        results.append(
            {
                "template_id": enc.id,
                "title": enc.title,
                "card_type": enc.card_type,
                "description": enc.description,
                "is_shop": enc.is_shop,
                "is_skill_vendor": enc.is_skill_vendor,
                "is_upgrade_or_enchant": enc.is_upgrade_or_enchant,
                "focus_tags": enc.focus_tags,
                "focus_sizes": enc.focus_sizes,
                "upgrade_spec": upg_spec,
                "best_upgrade": upg_recs[0] if upg_recs else None,
                "source": offer.get("source", "manual"),
                "confidence": offer.get("confidence", 100.0),
                "score": norm_score,
                "reasons": list(dict.fromkeys(reasons))[:4],
                "choice_value": cv_val.to_dict() if cv_val is not None else None,
                "win_chance_delta": (
                    round(float(cv_val.value) / 100.0, 4)
                    if cv_val is not None and cv_val.parts
                    else None
                ),
                "win_rate": win["win_rate"] if win else None,
                "win_ci_low": win["ci_low"] if win else None,
                "win_ci_high": win["ci_high"] if win else None,
                "win_sim": win,
                "win_unsupported": dict(win.get("unsupported_effects") or {}) if win else {},
            }
        )

    results.sort(key=lambda r: r["score"], reverse=True)
    for rank, r in enumerate(results, start=1):
        r["rank"] = rank
        if r["score"] >= 72:
            _set_verdict(r, "verdict.best", "best")
        elif r["score"] >= 55:
            _set_verdict(r, "verdict.strong", "strong")
        elif r["score"] >= 40:
            _set_verdict(r, "verdict.situational", "situational")
        else:
            _set_verdict(r, "verdict.skip", "skip")
    return results


def parse_upgrade_spec(
    title: str, description: str, card_type: str = ""
) -> dict[str, Any] | None:
    """Parse an encounter/pedestal description into concrete item upgrade constraints."""
    text = f"{title or ''} {description or ''}".lower()
    if "upgrade" not in text:
        return None
    exclusions = (
        "no upgrades available",
        "skill upgrade",
        "sells skill",
        "upgrade all your",
        "upgrade all ",
        "transform and upgrade",
        "randomizes and upgrade",
    )
    if any(ex in text for ex in exclusions):
        return None

    is_leftmost = "leftmost" in text
    requires_no_cooldown = "without a cooldown" in text

    if (
        "bronze-tier or silver-tier" in text
        or "bronze and silver" in text
        or "silver or lower" in text
    ):
        allowed_tiers = ["Bronze", "Silver"]
    elif (
        "bronze-tier" in text
        or "bronze item" in text
        or re.search(r"\bupgrade bronze\b", text)
    ):
        allowed_tiers = ["Bronze"]
    elif (
        "silver-tier" in text
        or "silver item" in text
        or re.search(r"\bupgrade silver\b", text)
    ):
        allowed_tiers = ["Silver"]
    elif "gold-tier" in text or "gold item" in text:
        allowed_tiers = ["Gold"]
    else:
        allowed_tiers = ["Bronze", "Silver", "Gold"]

    required_tags: list[str] = []
    for kw, tag in _UPGRADE_TAG_KEYWORDS:
        if re.search(rf"\b{re.escape(kw)}s?\b", text) and tag not in required_tags:
            required_tags.append(tag)

    required_hero = ""
    m_hero = re.search(
        r"\bfrom\s+(vanessa|dooley|jules|karnok|mak|pygmalien|stelle)\b", text
    )
    if m_hero:
        required_hero = m_hero.group(1).capitalize()

    parts: list[str] = []
    if is_leftmost:
        parts.append(tr("spec.leftmost"))
    if len(allowed_tiers) == 1:
        parts.append(f"{allowed_tiers[0]}-")
    elif allowed_tiers == ["Bronze", "Silver"]:
        parts.append("Bronze/Silver-")
    if required_hero:
        parts.append(f"{required_hero}")
    if required_tags:
        parts.append("/".join(required_tags))
    if requires_no_cooldown:
        parts.append(tr("spec.passive"))
    scope = " ".join(p for p in parts if p).replace("- ", "-")
    label = tr("spec.upgrade_scoped", scope=scope).strip() if scope else tr("spec.upgrade_any")

    return {
        "allowed_tiers": allowed_tiers,
        "required_tags": required_tags,
        "required_hero": required_hero,
        "requires_no_cooldown": requires_no_cooldown,
        "is_leftmost": is_leftmost,
        "label": label,
    }


_TRANSFORM_LEFTMOST_RE = re.compile(
    r"\btransform your leftmost (?:(small|medium|large) )?item into another item\b"
)


def parse_transform_spec(title: str, description: str) -> dict[str, Any] | None:
    """Herken Mandala-achtige 'transform leftmost item'-keuzes (zelfde size en tier, willekeurig item)."""
    text = f"{title or ''} {description or ''}".lower()
    m = _TRANSFORM_LEFTMOST_RE.search(text)
    if m:
        size = (m.group(1) or "").capitalize()
    elif "transform your items into something new" in text:
        # Mandala-event zelf: de keuze daarbinnen transformeert het meest linkse item.
        size = ""
    else:
        return None
    label = tr("spec.transform", size=f"{size}-" if size else "")
    return {
        "mode": "transform",
        "allowed_tiers": ["Bronze", "Silver", "Gold", "Diamond"],
        "required_tags": [],
        "required_hero": "",
        "requires_no_cooldown": False,
        "required_size": size,
        "is_leftmost": True,
        "label": label,
    }


def recommend_transforms(
    hero: str,
    owned_items: list[OwnedItem],
    builds: list[dict[str, Any]],
    gamedata: GameData,
    *,
    spec: dict[str, Any],
    skills: list[SkillCard] | None = None,
) -> list[dict[str, Any]]:
    """Rangschik bezeten items als transform-doelwit: het zwakste/minst nodige item eerst.

    Transform houdt size en tier, maar het nieuwe item is willekeurig; de beste keuze
    is dus het item dat je build het minst mist.
    """
    req_size = str(spec.get("required_size") or "")
    hero_clean = (hero or "").strip()
    hero_builds = [
        b
        for b in builds
        if not hero_clean or b.get("hero", "").lower() == hero_clean.lower()
    ]
    meta_counts = _build_meta_counts(hero_builds)
    owned_ids = {it.template_id for it in owned_items}
    in_progress_builds = [
        b
        for b in hero_builds
        if any(tid in owned_ids for tid in (b.get("item_ids") or []))
    ]

    candidates: list[tuple[OwnedItem, CardItem]] = []
    for it in owned_items:
        if it.section not in ("Player", "Storage"):
            continue
        card = gamedata.get_effective_item(it.template_id, it.enchantment)
        if not card or it.tier == "Legendary":
            continue
        if req_size and card.size != req_size:
            continue
        candidates.append((it, card))
    if not candidates:
        return []

    board_cands = sorted(
        [(it, c) for it, c in candidates if it.section == "Player"],
        key=lambda p: p[0].socket,
    )
    current_leftmost_id = board_cands[0][0].instance_id if board_cands else ""

    results: list[dict[str, Any]] = []
    for it, card in candidates:
        keep = compute_item_combat_power(it, card, meta_counts)
        reasons: list[str] = []
        in_prog_hits = [
            b for b in in_progress_builds if it.template_id in (b.get("item_ids") or [])
        ]
        meta_hits = [b for b in hero_builds if it.template_id in (b.get("item_ids") or [])]
        if in_prog_hits:
            keep += min(24.0, 14.0 + len(in_prog_hits) * 3.5)
            b_name = in_prog_hits[0].get("archetype") or in_prog_hits[0].get("title") or "Meta Build"
            reasons.append(tr("transform.core_keep", build=b_name))
        elif meta_hits:
            keep += min(10.0, len(meta_hits) * 2.0)
            reasons.append(tr("transform.used_in", count=len(meta_hits)))
        else:
            reasons.append(tr("transform.not_in_meta"))

        if skills and any(
            r.is_combat and r.polarity > 0 and card_matches_condition(card, r.condition, it.tier)
            for sk in skills
            for r in sk.positional_rules
        ):
            keep += 6.0
            reasons.append(tr("transform.skill_synergy"))

        if not card.is_combat_item:
            reasons.append(tr("transform.economy"))
        if it.enchantment or card.active_enchantment:
            reasons.append(tr("transform.loses_enchant", enchantment=it.enchantment or card.active_enchantment))

        raw_points = 72.0 - keep * 1.2
        if it.section != "Player":
            raw_points -= 6.0

        move_leftmost_hint = False
        if it.section == "Player" and it.instance_id == current_leftmost_id:
            reasons.insert(0, tr("leftmost.already"))
        else:
            move_leftmost_hint = True
            reasons.insert(0, tr("leftmost.move_first"))

        norm_score = max(0, min(100, round(raw_points)))
        results.append(
            {
                "mode": "transform",
                "instance_id": it.instance_id,
                "template_id": it.template_id,
                "title": card.title,
                "size": card.size,
                "slots": card.slots,
                "section": it.section,
                "current_tier": it.tier,
                "next_tier": it.tier,
                "enchantment": it.enchantment,
                "stat_changes": [],
                "move_leftmost_hint": move_leftmost_hint,
                "score": norm_score,
                "reasons": list(dict.fromkeys(reasons))[:4],
            }
        )

    results.sort(
        key=lambda r: (-r["score"], 0 if r["section"] == "Player" else 1, r["title"])
    )
    for rank, r in enumerate(results, start=1):
        r["rank"] = rank
        if r["score"] >= 72:
            _set_verdict(r, "verdict.best_target", "best")
        elif r["score"] >= 55:
            _set_verdict(r, "verdict.good_target", "strong")
        elif r["score"] >= 40:
            _set_verdict(r, "verdict.doubtful_target", "situational")
        else:
            _set_verdict(r, "verdict.keep", "skip")
    return results


_ENCHANT_SPEC_RE = re.compile(r"\benchant\b[^.]*?\bwith\s+([a-z]+)\b")


def parse_enchant_spec(title: str, description: str) -> dict[str, Any] | None:
    """Herken enchant-pedestals ('Enchant an item with Toxic') en geef het gevraagde enchantment."""
    text = f"{title or ''} {description or ''}".lower()
    m = _ENCHANT_SPEC_RE.search(text)
    ench = normalize_enchantment(m.group(1)) if m else ""
    if not ench:
        # "Enchant an item" (bv. The Artist): willekeurige enchantment
        if not re.search(r"\benchant an? item\b", text):
            return None
    return {
        "mode": "enchant",
        "enchantment": ench,
        "allowed_tiers": ["Bronze", "Silver", "Gold", "Diamond", "Legendary"],
        "required_tags": [],
        "required_hero": "",
        "requires_no_cooldown": False,
        "is_leftmost": False,
        "label": tr("spec.enchant", enchantment=ench) if ench else tr("spec.enchant_random"),
    }


def recommend_enchants(
    hero: str,
    owned_items: list[OwnedItem],
    builds: list[dict[str, Any]],
    gamedata: GameData,
    *,
    spec: dict[str, Any],
    skills: list[SkillCard] | None = None,
) -> list[dict[str, Any]]:
    """Rangschik bezeten items als doelwit voor een enchantment (alleen items zonder enchantment die het kunnen krijgen)."""
    ench = str(spec.get("enchantment") or "")
    hero_clean = (hero or "").strip()
    hero_builds = [
        b
        for b in builds
        if not hero_clean or b.get("hero", "").lower() == hero_clean.lower()
    ]
    meta_counts = _build_meta_counts(hero_builds)
    owned_ids = {it.template_id for it in owned_items}
    in_progress_builds = [
        b for b in hero_builds if any(tid in owned_ids for tid in (b.get("item_ids") or []))
    ]

    results: list[dict[str, Any]] = []
    for it in owned_items:
        if it.section not in ("Player", "Storage") or it.enchantment:
            continue
        base = gamedata.get_effective_item(it.template_id, "")
        if not base or base.active_enchantment or not base.enchantments:
            continue
        if ench and ench not in base.enchantments:
            continue
        # willekeurig: gemiddelde over de enchantments die dit item kan krijgen
        options = [ench] if ench else sorted(base.enchantments)
        reasons: list[str] = []
        avg_pts = sum(_enchantment_points(e, base) for e in options) / len(options)
        raw = 20.0 + avg_pts * 2.5
        reasons.append(
            tr("enchant.gain", enchantment=ench) if ench else tr("enchant.gain_random")
        )

        if it.section == "Player":
            raw += 14.0
            reasons.append(tr("upgrade.on_board"))
        else:
            raw -= 4.0
            reasons.append(tr("upgrade.in_stash"))

        in_prog = [b for b in in_progress_builds if it.template_id in (b.get("item_ids") or [])]
        meta_hits = [b for b in hero_builds if it.template_id in (b.get("item_ids") or [])]
        if in_prog:
            raw += min(16.0, 8.0 + len(in_prog) * 3.0)
            b_name = in_prog[0].get("archetype") or in_prog[0].get("title") or "Meta Build"
            reasons.append(tr("upgrade.core", build=b_name))
        elif meta_hits:
            raw += min(8.0, len(meta_hits) * 2.0)
            reasons.append(tr("transform.used_in", count=len(meta_hits)))
        if not base.is_combat_item:
            raw -= 15.0
            reasons.append(tr("upgrade.economy"))

        results.append(
            {
                "mode": "enchant",
                "instance_id": it.instance_id,
                "template_id": it.template_id,
                "title": base.title,
                "size": base.size,
                "slots": base.slots,
                "section": it.section,
                "current_tier": it.tier,
                "next_tier": it.tier,
                "enchantment": it.enchantment,
                "new_enchantment": ench or "?",
                "stat_changes": [],
                "move_leftmost_hint": False,
                "score": max(0, min(100, round(raw))),
                "reasons": list(dict.fromkeys(reasons))[:4],
            }
        )

    results.sort(key=lambda r: (-r["score"], 0 if r["section"] == "Player" else 1, r["title"]))
    for rank, r in enumerate(results, start=1):
        r["rank"] = rank
        if r["score"] >= 72:
            _set_verdict(r, "verdict.best_target", "best")
        elif r["score"] >= 55:
            _set_verdict(r, "verdict.good_target", "strong")
        elif r["score"] >= 40:
            _set_verdict(r, "verdict.doubtful_target", "situational")
        else:
            _set_verdict(r, "verdict.low_priority", "skip")
    return results


def _compute_tier_stat_changes(
    card: CardItem, cur_tier: str, next_tier: str
) -> tuple[list[str], float]:
    cur_attrs = card.tier_attributes.get(cur_tier) or {}
    nxt_attrs = card.tier_attributes.get(next_tier) or {}
    if not cur_attrs or not nxt_attrs:
        return [], 0.0

    changes: list[str] = []
    gain_score = 0.0

    def _valid(v: Any) -> float | None:
        if v is None:
            return None
        try:
            fv = float(v)
        except (TypeError, ValueError):
            return None
        if abs(fv) >= 50000:
            return None
        return fv

    cur_cd = _valid(cur_attrs.get("CooldownMax"))
    nxt_cd = _valid(nxt_attrs.get("CooldownMax"))
    if cur_cd and nxt_cd and nxt_cd < cur_cd:
        changes.append(f"⏱️ {cur_cd / 1000:.1f}s → {nxt_cd / 1000:.1f}s")
        gain_score += min(14.0, (cur_cd - nxt_cd) / 250.0)

    cur_mc = _valid(cur_attrs.get("Multicast")) or 1.0
    nxt_mc = _valid(nxt_attrs.get("Multicast")) or 1.0
    if nxt_mc > cur_mc:
        changes.append(f"✨ {int(cur_mc)}x → {int(nxt_mc)}x")
        gain_score += 18.0 * (nxt_mc - cur_mc)

    numeric_fields: tuple[tuple[str, str, float], ...] = (
        ("DamageAmount", "⚔️ Damage", 0.35),
        ("BurnApplyAmount", "🔥 Burn", 1.8),
        ("PoisonApplyAmount", "☠️ Poison", 2.0),
        ("ShieldApplyAmount", "🛡️ Shield", 0.35),
        ("HealAmount", "💚 Heal", 0.35),
        ("RegenApplyAmount", "🌿 Regen", 1.5),
        ("JoyApplyAmount", "✨ Joy", 0.5),
        ("AmmoMax", "🔫 Ammo", 4.0),
        ("CritChance", "💥 Crit", 0.6),
    )
    for key, lbl, weight in numeric_fields:
        cv = _valid(cur_attrs.get(key))
        nv = _valid(nxt_attrs.get(key))
        if cv is None or nv is None or nv <= cv:
            continue
        ci, ni = int(round(cv)), int(round(nv))
        if ni > ci:
            suffix = "%" if key == "CritChance" else ""
            changes.append(f"{lbl} {ci}{suffix} → {ni}{suffix}")
            gain_score += min(14.0, (nv - cv) * weight)

    duration_fields: tuple[tuple[str, str, float], ...] = (
        ("HasteAmount", "⚡ Haste", 5.0),
        ("SlowAmount", "🕸️ Slow", 4.5),
        ("FreezeAmount", "❄️ Freeze", 7.0),
        ("ChargeAmount", "🔋 Charge", 6.5),
    )
    for key, lbl, weight in duration_fields:
        cv = _valid(cur_attrs.get(key))
        nv = _valid(nxt_attrs.get(key))
        if cv is not None and nv is not None and nv > cv:
            changes.append(f"{lbl} {cv / 1000:.1f}s → {nv / 1000:.1f}s")
            gain_score += min(12.0, ((nv - cv) / 1000.0) * weight)

    target_fields: tuple[tuple[str, str], ...] = (
        ("HasteTargets", tr("stat.haste_targets")),
        ("SlowTargets", tr("stat.slow_targets")),
        ("FreezeTargets", tr("stat.freeze_targets")),
    )
    for key, lbl in target_fields:
        cv = _valid(cur_attrs.get(key))
        nv = _valid(nxt_attrs.get(key))
        if cv is not None and nv is not None and nv > cv:
            changes.append(f"{lbl} {int(cv)} → {int(nv)}")
            gain_score += 8.0 * (nv - cv)

    if not changes:
        for key in ("Custom_0", "Custom_1"):
            cv = _valid(cur_attrs.get(key))
            nv = _valid(nxt_attrs.get(key))
            if cv is not None and nv is not None and nv > cv:
                changes.append(f"✨ Effect {int(cv)} → {int(nv)}")
                gain_score += 6.0
                break

    return changes[:4], gain_score


def recommend_upgrades(
    hero: str,
    owned_items: list[OwnedItem],
    builds: list[dict[str, Any]],
    gamedata: GameData,
    *,
    spec: dict[str, Any] | None = None,
    max_slots: int = MAX_BOARD_SLOTS,
    skills: list[SkillCard] | None = None,
    slot_effects: dict[int, str] | None = None,
) -> list[dict[str, Any]]:
    """Rank player-owned items by how valuable they are to upgrade right now."""
    if not owned_items:
        return []

    eff_spec = spec or {
        "allowed_tiers": ["Bronze", "Silver", "Gold"],
        "required_tags": [],
        "required_hero": "",
        "requires_no_cooldown": False,
        "is_leftmost": False,
        "label": tr("spec.upgrade_any"),
    }
    allowed_tiers = set(eff_spec.get("allowed_tiers") or ("Bronze", "Silver", "Gold"))
    req_tags = set(eff_spec.get("required_tags") or [])
    req_hero = str(eff_spec.get("required_hero") or "").strip()
    req_no_cd = bool(eff_spec.get("requires_no_cooldown"))
    is_leftmost = bool(eff_spec.get("is_leftmost"))

    hero_clean = (hero or "").strip()
    hero_builds = [
        b
        for b in builds
        if not hero_clean or b.get("hero", "").lower() == hero_clean.lower()
    ]
    meta_counts = _build_meta_counts(hero_builds)
    owned_ids = {it.template_id for it in owned_items}
    in_progress_builds = [
        b
        for b in hero_builds
        if any(tid in owned_ids for tid in (b.get("item_ids") or []))
    ]

    eligible: list[tuple[OwnedItem, CardItem, str]] = []
    for it in owned_items:
        nxt = NEXT_TIER_MAP.get(it.tier)
        if not nxt or it.tier not in allowed_tiers:
            continue
        card = gamedata.get_effective_item(it.template_id, it.enchantment)
        if not card:
            continue
        if req_hero and req_hero not in card.heroes:
            continue
        if req_tags:
            card_all_tags = set(card.tags) | set(card.hidden_tags) | set(card.produces)
            if not (req_tags & card_all_tags):
                continue
        if req_no_cd and card.cooldown_ms > 0:
            continue
        eligible.append((it, card, nxt))

    if not eligible:
        return []

    board_eligible = sorted(
        [(it, c) for it, c, _ in eligible if it.section == "Player"],
        key=lambda p: p[0].socket,
    )
    current_leftmost_id = board_eligible[0][0].instance_id if board_eligible else ""

    results: list[dict[str, Any]] = []
    for it, card, next_tier in eligible:
        upgraded = OwnedItem(
            instance_id=it.instance_id,
            template_id=it.template_id,
            title=it.title,
            size=it.size,
            slots=it.slots,
            tier=next_tier,
            socket=it.socket,
            section=it.section,
            enchantment=it.enchantment,
        )
        base_power = compute_item_combat_power(it, card, meta_counts)
        next_power = compute_item_combat_power(upgraded, card, meta_counts)
        power_delta = max(0.0, next_power - base_power)
        stat_changes, stat_gain = _compute_tier_stat_changes(card, it.tier, next_tier)

        raw_points = 28.0 + power_delta * 2.1 + stat_gain
        reasons: list[str] = []

        if stat_changes:
            reasons.append(tr("upgrade.growth", changes=" · ".join(stat_changes[:3])))

        if it.section == "Player":
            raw_points += 16.0
            reasons.append(tr("upgrade.on_board"))
        else:
            raw_points -= 4.0
            reasons.append(tr("upgrade.in_stash"))

        in_prog_hits = [
            b for b in in_progress_builds if it.template_id in (b.get("item_ids") or [])
        ]
        meta_hits = [
            b for b in hero_builds if it.template_id in (b.get("item_ids") or [])
        ]
        if in_prog_hits:
            raw_points += min(18.0, 9.0 + len(in_prog_hits) * 3.5)
            b_name = in_prog_hits[0].get("archetype") or in_prog_hits[0].get("title") or "Meta Build"
            reasons.append(tr("upgrade.core", build=b_name))
        elif meta_hits:
            raw_points += min(10.0, len(meta_hits) * 2.0)
            reasons.append(tr("transform.used_in", count=len(meta_hits)))

        if card.has_scaling or card.has_self_charge_trigger:
            raw_points += 10.0
            reasons.append(tr("upgrade.scales"))

        ench = it.enchantment or card.active_enchantment
        if ench:
            raw_points += 6.0
            reasons.append(tr("upgrade.has_enchant", enchantment=ench))

        if not card.is_combat_item:
            raw_points -= 18.0
            reasons.append(tr("upgrade.economy"))

        if skills:
            matched_sk = [
                sk.title
                for sk in skills
                if any(
                    r.is_combat and r.polarity > 0 and card_matches_condition(card, r.condition, next_tier)
                    for r in sk.positional_rules
                )
            ]
            if matched_sk:
                raw_points += 4.0
                reasons.append(tr("upgrade.skill_synergy", skill=matched_sk[0]))

        move_leftmost_hint = False
        if is_leftmost:
            if it.section == "Player" and it.instance_id == current_leftmost_id:
                reasons.append(tr("leftmost.already"))
            else:
                move_leftmost_hint = True
                reasons.append(tr("leftmost.move_first"))

        norm_score = max(0, min(100, round(raw_points)))
        results.append(
            {
                "instance_id": it.instance_id,
                "template_id": it.template_id,
                "title": card.title,
                "size": card.size,
                "slots": card.slots,
                "section": it.section,
                "current_tier": it.tier,
                "next_tier": next_tier,
                "enchantment": it.enchantment,
                "stat_changes": stat_changes,
                "move_leftmost_hint": move_leftmost_hint,
                "score": norm_score,
                "reasons": list(dict.fromkeys(reasons))[:4],
            }
        )

    results.sort(
        key=lambda r: (
            -r["score"],
            0 if r["section"] == "Player" else 1,
            r["title"],
        )
    )
    for rank, r in enumerate(results, start=1):
        r["rank"] = rank
        if r["score"] >= 72:
            _set_verdict(r, "verdict.best_upgrade", "best")
        elif r["score"] >= 55:
            _set_verdict(r, "verdict.strong_upgrade", "strong")
        elif r["score"] >= 40:
            _set_verdict(r, "verdict.good_option", "situational")
        else:
            _set_verdict(r, "verdict.low_priority", "skip")
    return results


def build_upgrade_advice(
    hero: str,
    owned_items: list[OwnedItem],
    builds: list[dict[str, Any]],
    gamedata: GameData,
    *,
    phase: str = "",
    current_encounter: dict[str, Any] | None = None,
    encounter_recommendations: list[dict[str, Any]] | None = None,
    max_slots: int = MAX_BOARD_SLOTS,
    skills: list[SkillCard] | None = None,
    slot_effects: dict[int, str] | None = None,
) -> dict[str, Any]:
    """Detect whether an upgrade opportunity is open and recommend which owned item to upgrade."""
    spec: dict[str, Any] | None = None
    trigger_source = ""
    trigger_title = ""
    trigger_desc = ""

    if current_encounter and current_encounter.get("title"):
        t = str(current_encounter.get("title") or "")
        d = str(current_encounter.get("description") or "")
        ct = str(current_encounter.get("type") or "")
        parsed = (
            parse_upgrade_spec(t, d, ct)
            or parse_transform_spec(t, d)
            or parse_enchant_spec(t, d)
        )
        if parsed is not None:
            spec = parsed
            trigger_source = "pedestal"
            trigger_title = t
            trigger_desc = d

    if spec is None and phase == "PedestalState":
        enc_title = str((current_encounter or {}).get("title") or "Upgrade Pedestal")
        enc_desc = str((current_encounter or {}).get("description") or "")
        spec = parse_enchant_spec(enc_title, enc_desc)
        if spec is None and "enchant" not in f"{enc_title} {enc_desc}".lower():
            spec = parse_upgrade_spec("Upgrade", "Upgrade an item")
        if spec is not None:
            trigger_source = "pedestal"
            trigger_title = enc_title
            trigger_desc = enc_desc

    if spec is None and encounter_recommendations:
        for enc_rec in encounter_recommendations:
            if enc_rec.get("upgrade_spec"):
                spec = enc_rec["upgrade_spec"]
                trigger_source = "offer"
                trigger_title = str(enc_rec.get("title") or "Upgrade")
                trigger_desc = str(enc_rec.get("description") or "")
                break

    if spec is None:
        return {"active": False, "recommendations": []}

    mode = str(spec.get("mode") or "upgrade")
    if mode == "transform":
        recs = recommend_transforms(
            hero, owned_items, builds, gamedata, spec=spec, skills=skills
        )
    elif mode == "enchant":
        recs = recommend_enchants(
            hero, owned_items, builds, gamedata, spec=spec, skills=skills
        )
    else:
        recs = recommend_upgrades(
            hero,
            owned_items,
            builds,
            gamedata,
            spec=spec,
            max_slots=max_slots,
            skills=skills,
            slot_effects=slot_effects,
        )
    return {
        "active": True,
        "mode": mode,
        "trigger_source": trigger_source,
        "trigger_title": trigger_title,
        "trigger_description": trigger_desc,
        "label": spec.get("label") or tr("spec.upgrade_any"),
        "is_leftmost": bool(spec.get("is_leftmost")),
        "recommendations": recs,
    }
