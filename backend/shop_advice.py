"""Reroll-, verkoop- en enchantmentadvies voor de winkel (HOME-212).

Waardeert items met de gevechtssimulator via ``sim_eval``: de waarde van een item is het
verschil in winstkans tussen het bord met en zonder dat item (zelfde tegenstanders en seeds).
Pure logica; raakt ``optimizer.py`` en ``main.py`` niet. De aansluiting op de payload
gebeurt in het stappenplan-issue (HOME-214).

Aanpak geïnspireerd op bazaar-companion (MIT, Egecan33/bazaar-companion, ``src/model.mjs``:
``rerollAdvice``, ``rankSell``, ``sellPlays``, ``rankEnchant``); de implementatie is eigen
werk bovenop ``sim_eval``.
"""

from __future__ import annotations

import copy
import json
import math
import sqlite3
import statistics
from pathlib import Path
from typing import Any, Iterable, Sequence

from . import combat_sim, sim_eval
from .gamedata import SIZE_TO_SLOTS, normalize_enchantment
from .i18n import get_language

DEFAULT_BUY_PRICES: dict[str, dict[str, dict[str, int]]] = {
    "Small": {"Bronze": 2, "Silver": 4, "Gold": 8, "Diamond": 16, "Legendary": 24},
    "Medium": {"Bronze": 4, "Silver": 8, "Gold": 16, "Diamond": 32, "Legendary": 48},
    "Large": {"Bronze": 6, "Silver": 12, "Gold": 24, "Diamond": 48, "Legendary": 64},
}
DEFAULT_SELL_PRICES: dict[str, dict[str, dict[str, int]]] = {
    "Small": {"Bronze": 1, "Silver": 2, "Gold": 4, "Diamond": 8, "Legendary": 12},
    "Medium": {"Bronze": 2, "Silver": 4, "Gold": 8, "Diamond": 16, "Legendary": 24},
    "Large": {"Bronze": 3, "Silver": 6, "Gold": 12, "Diamond": 24, "Legendary": 32},
}
_TIER_ORDER = ("Bronze", "Silver", "Gold", "Diamond", "Legendary")
_PRICE_CACHE: dict[str, tuple[dict, dict]] = {}

# Budget voor één adviesaanroep (base + alle kandidaten samen). De evaluatie-cache van
# sim_eval zorgt dat herhaalde borden (bv. het huidige bord) niets meer kosten.
DEFAULT_BUDGET_MS = 250.0
DEFAULT_RUNS = sim_eval.DEFAULT_RUNS
DEFAULT_MAX_POOL = 40
_GAIN_EPS = 1e-9

# --- Teksten (NL/EN) --------------------------------------------------------
# Eigen dict in deze module, zodat er geen botsing ontstaat met sleutels uit i18n.py.
_TEXTS: dict[str, dict[str, str]] = {
    "nl": {
        "reroll.no_offers": "Geen aanbod om te rerollen.",
        "reroll.no_rerolls": "Geen rerolls meer over in deze winkel.",
        "reroll.cannot_afford": "Rerollen kan niet: kost {cost} goud, je hebt {gold}.",
        "reroll.unknown_cost": "Rerolprijs onbekend; winst {gain} is te klein om zonder prijs te adviseren.",
        "reroll.keep": "Niet rerollen: {reason}",
        "reroll.reroll": "Wel rerollen: {reason}",
        "reroll.reason": "beste aanbod nu {best_now}, verwacht beste na reroll {expected_best} (winst {gain}, kans op beter {chance_better}); kost {cost}, goud over {gold_left}; winst ≈ {gain_gold} goud",
        "reroll.reason_no_gold": "beste aanbod nu {best_now}, verwacht beste na reroll {expected_best} (winst {gain}, kans op beter {chance_better})",
        "reroll.pool": "aanname pool: {pool_desc} ({pool_size} items)",
        "reroll.hero_all": "alle helden",
        "reroll.hero": "held {hero}",
        "reroll.no_tag": "geen gedeelde tag",
        "reroll.no_size": "geen gedeelde grootte",
        "reroll.tiers": "tiers {tiers}",
        "reroll.sample": "items gelijkmatig bemonsterd uit {total}",
        "reroll.unavailable": "Reroll-advies niet beschikbaar.",
        "sell.keep": "Behouden: bijdrage aan bord {contribution}; geen reden om te verkopen.",
        "sell.reason_keep": "geen reden om te verkopen",
        "sell.reason_space": "maakt plaats voor een sterker item ({item})",
        "sell.reason_purchase": "goud nodig voor aankoop ({cost} goud)",
        "sell.reason_extra": "extra betaling bij verkoop: {detail}",
        "sell.reason_weak": "zwakste bijdrage aan het bord",
        "sell.price": "verkoopprijs {price} goud",
        "sell.on_sell": "bij verkoop: {detail}",
        "sell.bonus_gold": "+{value} goud",
        "sell.bonus_xp": "+{value} XP",
        "sell.bonus_health": "+{value} max health",
        "sell.bonus_win": "+{value}% winstkans op het bord",
        "sell.contribution": "bijdrage aan bord {value}",
        "sell.verdict_sell": "Verkopen",
        "sell.verdict_keep": "Behouden",
        "sell.prepare": "Bereid voor en verkoop",
        "sell.no_reason": "geen reden om te verkopen",
        "enchant.reason": "{enchant} op {title}: winst {gain} in winstkans",
        "enchant.reason_unknown": "{enchant} op {title}: simulatie gaf geen winstkans",
        "enchant.no_targets": "Geen geschikte items voor {enchant}.",
        "enchant.verdict_enchant": "Betover {title}",
        "enchant.verdict_keep": "Niet betoveren",
        "enchant.best": "beste doelwit voor {enchant}: {title} ({gain})",
    },
    "en": {
        "reroll.no_offers": "No offers to reroll.",
        "reroll.no_rerolls": "No rerolls left in this shop.",
        "reroll.cannot_afford": "Cannot reroll: costs {cost} gold, you have {gold}.",
        "reroll.unknown_cost": "Reroll price unknown; gain {gain} is too small to advise without a price.",
        "reroll.keep": "Do not reroll: {reason}",
        "reroll.reroll": "Reroll: {reason}",
        "reroll.reason": "best offer now {best_now}, expected best after reroll {expected_best} (gain {gain}, chance of something better {chance_better}); costs {cost}, gold left {gold_left}; gain ≈ {gain_gold} gold",
        "reroll.reason_no_gold": "best offer now {best_now}, expected best after reroll {expected_best} (gain {gain}, chance of something better {chance_better})",
        "reroll.pool": "pool assumption: {pool_desc} ({pool_size} items)",
        "reroll.hero_all": "all heroes",
        "reroll.hero": "hero {hero}",
        "reroll.no_tag": "no shared tag",
        "reroll.no_size": "no shared size",
        "reroll.tiers": "tiers {tiers}",
        "reroll.sample": "items evenly sampled from {total}",
        "reroll.unavailable": "Reroll advice unavailable.",
        "sell.keep": "Keep: board contribution {contribution}; no reason to sell.",
        "sell.reason_keep": "no reason to sell",
        "sell.reason_space": "makes room for a stronger item ({item})",
        "sell.reason_purchase": "gold needed for a purchase ({cost} gold)",
        "sell.reason_extra": "extra payment on sale: {detail}",
        "sell.reason_weak": "weakest board contribution",
        "sell.price": "sell price {price} gold",
        "sell.on_sell": "on sale: {detail}",
        "sell.bonus_gold": "+{value} gold",
        "sell.bonus_xp": "+{value} XP",
        "sell.bonus_health": "+{value} max health",
        "sell.bonus_win": "+{value}% win chance on the board",
        "sell.contribution": "board contribution {value}",
        "sell.verdict_sell": "Sell",
        "sell.verdict_keep": "Keep",
        "sell.prepare": "Prepare and sell",
        "sell.no_reason": "no reason to sell",
        "enchant.reason": "{enchant} on {title}: gain {gain} win chance",
        "enchant.reason_unknown": "{enchant} on {title}: simulation gave no win chance",
        "enchant.no_targets": "No suitable items for {enchant}.",
        "enchant.verdict_enchant": "Enchant {title}",
        "enchant.verdict_keep": "Do not enchant",
        "enchant.best": "best target for {enchant}: {title} ({gain})",
    },
}


def _t(key: str, lang: str | None = None, **params: Any) -> str:
    code = (lang or get_language() or "nl").lower()
    table = _TEXTS.get(code) or _TEXTS["en"]
    template = table.get(key) or _TEXTS["nl"].get(key, key)
    if params:
        try:
            return template.format(**params)
        except (KeyError, ValueError):
            return template
    return template


def _pct(value: float | None, signed: bool = True) -> str:
    if value is None:
        return "?"
    if signed:
        return f"{value * 100:+.1f}%"
    return f"{value * 100:.1f}%"


def _round(value: float | None, digits: int = 4) -> float | None:
    return None if value is None else round(float(value), digits)


# --- Prijzen uit de speldata ------------------------------------------------


def _normalize_prices(raw: Any) -> tuple[dict, dict] | None:
    if not isinstance(raw, dict):
        return None
    buy = raw.get("ItemBuyPrices") or raw.get("buy")
    sell = raw.get("ItemSellPrices") or raw.get("sell")
    if isinstance(buy, dict) and isinstance(sell, dict):
        return buy, sell
    return None


def _load_prices(gamedata: Any, prices: Any = None) -> tuple[dict, dict]:
    """Standaard koop-/verkoopprijzen uit GameData.db (``game_modes``), met fallback."""
    parsed = _normalize_prices(prices)
    if parsed is not None:
        return parsed
    for attr in ("standard_prices", "prices"):
        parsed = _normalize_prices(getattr(gamedata, attr, None))
        if parsed is not None:
            return parsed
    db_path = getattr(gamedata, "db_path", None)
    if db_path is None:
        return DEFAULT_BUY_PRICES, DEFAULT_SELL_PRICES
    key = str(db_path)
    cached = _PRICE_CACHE.get(key)
    if cached is not None:
        return cached
    try:
        path = Path(db_path)
        if not path.exists():
            raise FileNotFoundError(str(path))
        conn = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
        try:
            row = conn.execute("select Data from game_modes limit 1").fetchone()
        finally:
            conn.close()
        data = json.loads(row[0]) if row else {}
        parsed = _normalize_prices(data.get("StandardPrices"))
        if parsed is not None:
            _PRICE_CACHE[key] = parsed
            return parsed
    except Exception:
        pass
    return DEFAULT_BUY_PRICES, DEFAULT_SELL_PRICES


def _price_for(
    prices_table: dict,
    size: str,
    tier: str,
) -> int | float | None:
    if not isinstance(prices_table, dict):
        return None
    by_size = prices_table.get(size) or prices_table.get(str(size).strip())
    if not isinstance(by_size, dict):
        return None
    if tier in by_size:
        return by_size[tier]
    # Onbekende tier valt terug op de eerst beschikbare (vaak Bronze).
    for t in _TIER_ORDER:
        if t in by_size:
            return by_size[t]
    try:
        return next(iter(by_size.values()))
    except StopIteration:
        return None


def _item_price(
    kind: str,
    card: Any,
    tier: str,
    gamedata: Any,
    prices: Any = None,
) -> int | float | None:
    buy, sell = _load_prices(gamedata, prices)
    size = str(getattr(card, "size", "") or "")
    tier_name = tier or str(getattr(card, "starting_tier", "") or "Bronze")
    return _price_for(buy if kind == "buy" else sell, size, tier_name)


# --- Item-normalisatie en bordopbouw ---------------------------------------


def _is_state(obj: Any) -> bool:
    return obj is not None and not isinstance(obj, (list, tuple, dict, str)) and (
        hasattr(obj, "board") or hasattr(obj, "all_owned_items") or hasattr(obj, "offered_items")
    )


def _get(obj: Any, key: str, default: Any = None) -> Any:
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


def _norm_enchant(value: Any) -> str:
    if not value:
        return ""
    raw = str(value).strip()
    if not raw:
        return ""
    return normalize_enchantment(raw) or raw


def _norm_section(value: Any) -> str:
    if value is None:
        return "Player"
    text = str(value).strip().lower()
    if text in ("storage", "stash"):
        return "Storage"
    if text in ("player", "board", ""):
        return "Player"
    return "Storage" if "stash" in text or "storage" in text else "Player"


def _item_dict(item: Any, *, default_section: str | None = None) -> dict[str, Any]:
    if isinstance(item, dict):
        tid = item.get("template_id") or item.get("id") or item.get("templateId") or ""
        section = item.get("section")
        if section is None and item.get("where") is not None:
            section = "Player" if str(item.get("where")).lower() in ("board", "player") else "Storage"
        if section is None:
            section = default_section or "Player"
        return {
            "instance_id": item.get("instance_id") or item.get("id") or f"item_{tid}",
            "template_id": str(tid),
            "title": item.get("title") or "",
            "size": item.get("size") or "",
            "tier": item.get("tier") or "",
            "slot": item.get("socket") if item.get("socket") is not None else item.get("slot"),
            "socket": item.get("socket") if item.get("socket") is not None else item.get("slot"),
            "section": _norm_section(section),
            "enchantment": _norm_enchant(item.get("enchantment")),
        }
    tid = getattr(item, "template_id", None) or getattr(item, "id", None) or ""
    section = getattr(item, "section", None)
    if section is None and hasattr(item, "where"):
        section = "Player" if str(getattr(item, "where")).lower() in ("board", "player") else "Storage"
    if section is None:
        section = default_section or "Player"
    socket = getattr(item, "socket", None)
    return {
        "instance_id": getattr(item, "instance_id", None) or f"item_{tid}",
        "template_id": str(tid),
        "title": getattr(item, "title", "") or "",
        "size": getattr(item, "size", "") or "",
        "tier": getattr(item, "tier", "") or "",
        "slot": socket,
        "socket": socket,
        "section": _norm_section(section),
        "enchantment": _norm_enchant(getattr(item, "enchantment", "")),
    }


def _split_owned(owned_items: Sequence[Any] | None) -> tuple[list[dict], list[dict]]:
    board: list[dict] = []
    stash: list[dict] = []
    for idx, it in enumerate(owned_items or ()):
        d = _item_dict(it, default_section="Player")
        # Zonder expliciete section/where: eerste groep = bord (compatibel met losse lijst).
        if not isinstance(it, dict) and not hasattr(it, "section") and not hasattr(it, "where"):
            d["section"] = "Player"
        d["instance_id"] = d.get("instance_id") or f"item_{idx}"
        (stash if d["section"] == "Storage" else board).append(d)
    return board, stash


def _state_owned(state: Any) -> list[Any]:
    """Alle eigen items van een RunState-achtig object, bord en stash met juiste sectie."""
    board = getattr(state, "board", None)
    stash = getattr(state, "stash", None)
    if board is not None or stash is not None:
        out: list[dict] = []
        for it in list(board or []):
            d = _item_dict(it, default_section="Player")
            d["section"] = "Player"
            out.append(d)
        for it in list(stash or []):
            d = _item_dict(it, default_section="Storage")
            d["section"] = "Storage"
            out.append(d)
        if out:
            return out
    fn = getattr(state, "all_owned_items", None)
    if callable(fn):
        try:
            items = fn()
            if items is not None:
                return list(items)
        except Exception:
            pass
    return []


def _state_skills(state: Any) -> list[Any]:
    return list(getattr(state, "skills", None) or [])


def _state_slot_effects(state: Any) -> dict[Any, str]:
    return dict(getattr(state, "slot_effects", None) or {})


def _state_max_slots(state: Any, default: int = 10) -> int:
    fn = getattr(state, "effective_max_slots", None)
    if callable(fn):
        try:
            return int(fn())
        except Exception:
            pass
    value = getattr(state, "max_board_slots", None)
    try:
        return int(value) if value else default
    except Exception:
        return default


def _card(
    item: Any,
    gamedata: Any,
    *,
    enchant_override: str | None = None,
) -> Any:
    d = item if isinstance(item, dict) else _item_dict(item)
    tid = str(d.get("template_id") or "")
    if not tid:
        return None
    ench = _norm_enchant(enchant_override) if enchant_override is not None else _norm_enchant(d.get("enchantment"))
    get_eff = getattr(gamedata, "get_effective_item", None)
    if callable(get_eff):
        try:
            card = get_eff(tid, ench or None)
        except TypeError:
            card = get_eff(tid)
        except Exception:
            card = None
        if card is not None:
            return card
    get_item = getattr(gamedata, "get_item", None)
    if callable(get_item):
        try:
            card = get_item(tid)
        except Exception:
            card = None
        if card is not None:
            return card
    items_by_id = getattr(gamedata, "items_by_id", None) or {}
    return items_by_id.get(tid) or items_by_id.get(tid.lower())


def _item_tier(item: Any, card: Any = None) -> str:
    d = item if isinstance(item, dict) else _item_dict(item)
    tier = str(d.get("tier") or "").strip()
    if tier:
        return tier
    return str(getattr(card, "starting_tier", "") or "Bronze")


def _item_size(item: Any, card: Any = None) -> str:
    d = item if isinstance(item, dict) else _item_dict(item)
    size = str(d.get("size") or "").strip()
    if size:
        return size
    return str(getattr(card, "size", "") or "Small")


def _item_slots(item: Any, card: Any = None) -> int:
    size = _item_size(item, card)
    try:
        return int(SIZE_TO_SLOTS.get(size, getattr(card, "slots", 1) or 1))
    except Exception:
        return 1


def _build_spec(
    items: Sequence[Any],
    gamedata: Any,
    *,
    skills: Sequence[Any] | None = None,
    slot_effects: dict[Any, str] | None = None,
    hero: str = "",
    health_max: int | None = None,
    card_overrides: dict[int, Any] | None = None,
) -> combat_sim.CombatantSpec:
    """Bouwt een ``CombatantSpec`` voor het bord, inclusief skills en optionele kaart-overrides."""
    unsupported: dict[str, int] = {}
    try:
        tags = combat_sim._all_tags(gamedata)
    except Exception:
        tags = []
    normalized = [_item_dict(it, default_section="Player") for it in items]
    specs: list[combat_sim.ItemSpec] = []
    next_pos = 0
    for idx, d in enumerate(normalized):
        card = (card_overrides or {}).get(idx)
        if card is None:
            card = _card(d, gamedata)
        if card is None:
            continue
        sock = d.get("socket")
        if sock is not None:
            try:
                pos = int(sock)
            except (TypeError, ValueError):
                pos = next_pos
        else:
            pos = next_pos
        next_pos = pos + int(getattr(card, "slots", 1) or 1)
        tier = _item_tier(d, card)
        effect = (slot_effects or {}).get(pos, "")
        try:
            specs.append(combat_sim.item_spec_from_card(card, tier, pos, effect, unsupported, tags))
        except Exception:
            continue
    specs.sort(key=lambda s: s.position)

    triggers: list[Any] = []
    mods: list[Any] = []
    titles: list[str] = []
    for raw_skill in skills or ():
        if isinstance(raw_skill, dict):
            skill_id = str(raw_skill.get("template_id") or raw_skill.get("id") or "")
        elif isinstance(raw_skill, str):
            skill_id = raw_skill
        else:
            skill_id = str(getattr(raw_skill, "template_id", "") or getattr(raw_skill, "id", "") or "")
        if not skill_id:
            continue
        get_skill = getattr(gamedata, "get_skill", None)
        sk = None
        if callable(get_skill):
            try:
                sk = get_skill(skill_id) or get_skill(skill_id.lower())
            except Exception:
                sk = None
        if sk is None:
            continue
        titles.append(str(getattr(sk, "title", skill_id)))
        try:
            triggers.extend(combat_sim._skill_triggers(sk, unsupported, tags, mods))
        except Exception:
            pass

    hp = health_max if health_max else getattr(combat_sim, "DEFAULT_PLAYER_HP", 300)
    return combat_sim.CombatantSpec(
        name=hero or "Speler",
        max_hp=max(1, int(hp)),
        items=specs,
        triggers=triggers,
        skills=titles,
        hero=hero or "",
        mods=mods,
        unsupported=unsupported,
    )


def _fallback_opponent() -> combat_sim.CombatantSpec:
    """Oefentegenstander als de speldata (bv. in tests) geen monsters heeft."""
    return combat_sim.CombatantSpec(
        name="Oefenmonster",
        max_hp=300,
        items=[
            combat_sim.ItemSpec(
                title="Oefenaanval",
                cooldown_ms=3000,
                position=0,
                on_use=[combat_sim.Effect("damage", 20)],
            )
        ],
    )


def _resolve_opponents(
    gamedata: Any,
    day: int,
    opponents: Iterable[Any] | None,
    max_opponents: int | None,
) -> list[Any] | None:
    if opponents is not None:
        return list(opponents)
    max_opp = int(max_opponents or sim_eval.DEFAULT_MAX_OPPONENTS)
    try:
        opps = sim_eval.opponents_for_day(gamedata, int(day or 1), max_opp)
    except Exception:
        opps = []
    if not opps:
        return [_fallback_opponent()]
    return None  # sim_eval kiest zelf de tegenstanders van de dag


def _compare_values(
    base_spec: combat_sim.CombatantSpec,
    candidate_specs: Sequence[combat_sim.CombatantSpec],
    gamedata: Any,
    day: int,
    *,
    budget_ms: float = DEFAULT_BUDGET_MS,
    runs: int = DEFAULT_RUNS,
    opponents: Sequence[Any] | None = None,
    max_opponents: int | None = None,
) -> tuple[list[float | None], list[Any], dict[str, Any]]:
    """Verschil in winstkans per kandidaat t.o.v. ``base_spec`` via ``sim_eval.compare_boards``."""
    if not candidate_specs:
        return [], [], {}
    kwargs: dict[str, Any] = {"budget_ms": budget_ms, "runs": runs}
    if opponents is not None:
        kwargs["opponents"] = list(opponents)
    elif max_opponents is not None:
        kwargs["max_opponents"] = int(max_opponents)
    res = sim_eval.compare_boards(base_spec, list(candidate_specs), gamedata, int(day or 1), **kwargs)
    base_ev = res["base"]
    base_wc = base_ev.win_chance
    if base_wc is None and not base_spec.items:
        base_wc = 0.0
    values: list[float | None] = []
    details: list[Any] = []
    for cand, row in zip(candidate_specs, res.get("candidates") or []):
        ev = row.get("eval")
        details.append(ev)
        wc = ev.win_chance if ev is not None else None
        if wc is None and not cand.items:
            wc = 0.0
        if base_wc is None or wc is None:
            values.append(None)
        else:
            values.append(wc - base_wc)
    return values, details, res


def _with_candidate_socket(
    board: Sequence[dict],
    card: Any,
    *,
    tier: str | None = None,
    enchantment: str | None = None,
    instance_id: str = "candidate",
) -> list[dict]:
    """Kopieert het bord en voegt een kandidaat-item achteraan toe."""
    items = [dict(x) for x in board]
    next_pos = 0
    for x in items:
        try:
            sock = int(x.get("socket")) if x.get("socket") is not None else None
            slots = int(SIZE_TO_SLOTS.get(str(x.get("size") or ""), 1) or 1)
            if sock is not None:
                next_pos = max(next_pos, sock + slots)
        except Exception:
            continue
    card_size = str(getattr(card, "size", "Small") or "Small")
    card_slots = int(getattr(card, "slots", 1) or SIZE_TO_SLOTS.get(card_size, 1))
    items.append(
        {
            "instance_id": instance_id,
            "template_id": str(getattr(card, "id", "") or ""),
            "title": str(getattr(card, "title", "") or ""),
            "size": card_size,
            "tier": tier or str(getattr(card, "starting_tier", "Bronze") or "Bronze"),
            "socket": next_pos,
            "section": "Player",
            "enchantment": _norm_enchant(enchantment),
        }
    )
    # Ruimte voor volgende items klopt zo ook voor de evaluatie.
    if card_slots <= 0:
        card_slots = 1
    return items


# --- On-sell-effecten -------------------------------------------------------


def _flatten_actions(action: Any) -> list[dict]:
    if not isinstance(action, dict):
        return []
    if action.get("$type") == "TActionAnd":
        out: list[dict] = []
        for sub in action.get("Actions") or []:
            out.extend(_flatten_actions(sub))
        return out
    return [action]


def _sell_entries(card: Any) -> list[dict]:
    entries: list[dict] = []
    for section in getattr(card, "structure", None) or []:
        for container_name in ("abilities", "auras"):
            container = getattr(section, container_name, None)
            if not isinstance(container, dict):
                continue
            for entry in container.values():
                if not isinstance(entry, dict):
                    continue
                trigger = entry.get("Trigger")
                if isinstance(trigger, dict) and trigger.get("$type") == "TTriggerOnCardSold":
                    entries.append(entry)
    return entries


def _is_sell_tooltip(line: Any) -> bool:
    text = line.get("text") if isinstance(line, dict) else str(line or "")
    low = str(text).lower()
    return "when you sell this" in low or "say you sell" in low


def _sell_tooltips(card: Any) -> list[str]:
    out: list[str] = []
    for tt in getattr(card, "tooltips", None) or []:
        if _is_sell_tooltip(tt):
            text = tt.get("text") if isinstance(tt, dict) else str(tt)
            if text and text not in out:
                out.append(text)
    return out


def _resolve_value(value: Any, attrs: dict[str, Any]) -> float | None:
    if isinstance(value, (int, float)):
        return float(value)
    if not isinstance(value, dict):
        return None
    vtype = value.get("$type", "")
    if vtype == "TFixedValue":
        try:
            return float(value.get("Value") or 0.0)
        except (TypeError, ValueError):
            return None
    if vtype == "TReferenceValueCardAttribute":
        attr = value.get("AttributeType")
        base = attrs.get(attr)
        if base is None:
            base = value.get("DefaultValue")
        try:
            base_f = float(base or 0.0)
        except (TypeError, ValueError):
            base_f = 0.0
        modifier = value.get("Modifier") or {}
        mod_value = _resolve_value(modifier.get("Value"), attrs) if isinstance(modifier, dict) else None
        mode = (modifier.get("ModifyMode") if isinstance(modifier, dict) else None) or "Add"
        if mod_value is None:
            return base_f
        if mode == "Multiply":
            return base_f * mod_value
        if mode == "Subtract":
            return base_f - mod_value
        return base_f + mod_value
    if "Value" in value:
        return _resolve_value(value.get("Value"), attrs)
    return None


def _condition_matches(card: Any, cond: Any, tier: str | None = None) -> bool:
    if not cond:
        return True
    try:
        from .optimizer import card_matches_condition

        return bool(card_matches_condition(card, cond, tier))
    except Exception:
        if not isinstance(cond, dict):
            return True
        ctype = cond.get("$type", "")
        req = set(cond.get("Tags") or [])
        if ctype == "TCardConditionalTag":
            tags = set(getattr(card, "tags", None) or [])
            if cond.get("Operator") == "All":
                res = req.issubset(tags)
            elif cond.get("Operator") == "None":
                res = not bool(req & tags)
            else:
                res = bool(req & tags)
            return (not res) if cond.get("IsNot") else res
        if ctype == "TCardConditionalHiddenTag":
            hidden = set(getattr(card, "hidden_tags", None) or [])
            res = bool(req & hidden) if cond.get("Operator") != "All" else req.issubset(hidden)
            return (not res) if cond.get("IsNot") else res
        return True


def _select_targets(
    action: dict,
    after_items: Sequence[dict],
    gamedata: Any,
) -> list[int]:
    target = action.get("Target") or {}
    ttype = target.get("$type", "")
    if ttype in ("TTargetCardSelf", ""):
        return []
    cond = target.get("Conditions")
    matches: list[int] = []
    for idx, d in enumerate(after_items):
        card = _card(d, gamedata)
        if card is None:
            continue
        if _condition_matches(card, cond, _item_tier(d, card)):
            matches.append(idx)
    if not matches:
        return []
    if ttype == "TTargetCardXMost":
        mode = target.get("TargetMode") or "LeftMostCard"
        if mode == "RightMostCard":
            return [matches[-1]]
        if mode in ("AllRightCards", "AllLeftCards", "Neighbor"):
            return matches
        return [matches[0]]
    if ttype == "TTargetCardSection":
        return matches
    if ttype == "TTargetCardRandom":
        return [matches[0]]
    return matches


def _clone_card_with_buffs(
    card: Any,
    tier: str,
    buffs: Sequence[tuple[str, str, float]],
) -> Any:
    clone = copy.copy(card)
    base_tiers = getattr(card, "tier_attributes", None) or {}
    tier_attrs = {str(k): dict(v) for k, v in base_tiers.items() if isinstance(v, dict)}
    start = str(getattr(card, "starting_tier", "") or "Bronze")
    effective_tier = tier or start
    attrs = dict(
        tier_attrs.get(effective_tier)
        or tier_attrs.get(start)
        or (next(iter(tier_attrs.values())) if tier_attrs else {})
    )
    for attr, op, value in buffs:
        try:
            val = float(value)
        except (TypeError, ValueError):
            continue
        if attr == "FlatCooldownReduction":
            cur = float(attrs.get("CooldownMax") or getattr(card, "cooldown_ms", 0) or 0)
            attrs["CooldownMax"] = max(1000.0, cur - val)
        elif attr == "PercentCooldownReduction":
            cur = float(attrs.get("CooldownMax") or getattr(card, "cooldown_ms", 0) or 0)
            attrs["CooldownMax"] = max(1000.0, cur * (1.0 - val / 100.0))
        else:
            cur = float(attrs.get(attr) or 0.0)
            if op == "Subtract":
                attrs[attr] = cur - val
            elif op == "Multiply":
                attrs[attr] = cur * val
            else:
                attrs[attr] = cur + val
    tier_attrs[effective_tier] = attrs
    try:
        clone.tier_attributes = tier_attrs
    except Exception:
        pass
    return clone


def _card_tier_attrs(card: Any, tier: str) -> dict[str, Any]:
    tiers = getattr(card, "tier_attributes", None) or {}
    if tier and tier in tiers and isinstance(tiers[tier], dict):
        return dict(tiers[tier])
    start = str(getattr(card, "starting_tier", "") or "")
    if start in tiers and isinstance(tiers[start], dict):
        return dict(tiers[start])
    for value in tiers.values():
        if isinstance(value, dict):
            return dict(value)
    return {}


def _analyze_on_sell(
    item: dict,
    board_without: Sequence[dict],
    card: Any,
    gamedata: Any,
    day: int,
    *,
    hero: str = "",
    skills: Sequence[Any] | None = None,
    slot_effects: dict[Any, str] | None = None,
    health_max: int | None = None,
    budget_ms: float = DEFAULT_BUDGET_MS,
    runs: int = DEFAULT_RUNS,
    opponents: Sequence[Any] | None = None,
    max_opponents: int | None = None,
    lang: str | None = None,
) -> dict[str, Any]:
    """Weegt de "wanneer je dit verkoopt"-effecten van ``card`` voor het bord."""
    tier = _item_tier(item, card)
    attrs = _card_tier_attrs(card, tier)
    entries = _sell_entries(card)
    tooltip_lines = _sell_tooltips(card)
    actions: list[dict] = []
    for entry in entries:
        actions.extend(_flatten_actions(entry.get("Action")))

    bonus_gold = 0.0
    bonus_xp = 0.0
    bonus_health = 0.0
    bonus_income = 0.0
    other_benefit = False
    fallback_parts: list[str] = []
    buffs_by_idx: dict[int, list[tuple[str, str, float]]] = {}
    target_items: list[dict] = []

    for action in actions:
        atype = action.get("$type", "")
        if atype == "TActionPlayerModifyAttribute":
            attr = str(action.get("AttributeType") or "")
            op = str(action.get("Operation") or "Add")
            value = _resolve_value(action.get("Value"), attrs)
            if value is None:
                continue
            sign = -1.0 if op == "Subtract" else 1.0
            if attr == "Gold":
                bonus_gold += sign * value
            elif attr == "Experience":
                bonus_xp += sign * value
            elif attr == "HealthMax":
                bonus_health += sign * value
            elif attr == "Income":
                bonus_income += sign * value
            elif attr == "SellPrice":
                bonus_gold += max(0.0, value)
            else:
                other_benefit = True
            fallback_parts.append(f"{attr} {sign * value:+g}")
        elif atype == "TActionCardModifyAttribute":
            attr = str(action.get("AttributeType") or "")
            op = str(action.get("Operation") or "Add")
            value = _resolve_value(action.get("Value"), attrs)
            if value is None or not attr:
                continue
            targets = _select_targets(action, board_without, gamedata)
            if not targets:
                fallback_parts.append(f"{attr} {value:+g} (geen doelwit op bord)")
                continue
            for idx in targets:
                buffs_by_idx.setdefault(idx, []).append((attr, op, value))
                if board_without[idx] not in target_items:
                    target_items.append(board_without[idx])
            fallback_parts.append(f"{attr} {value:+g} op {len(targets)} item(s)")
            other_benefit = True
        elif atype in (
            "TActionGameSpawnCards",
            "TActionCardUpgrade",
            "TActionCardEnchant",
            "TActionCardEnchantRandom",
            "TActionCardTransform",
            "TActionCardTiny",
            "TActionCardAddTagsBySource",
            "TActionCardAddTagsRandom",
            "TActionCardAddTagsList",
        ):
            other_benefit = True
            fallback_parts.append("extra effect")
        elif atype in ("TActionGameReroll", "TActionGameDealCards"):
            other_benefit = True
            fallback_parts.append("extra effect")
        elif atype in ("TActionPlayerRegenApply", "TActionPlayerHeal", "TActionPlayerShieldApply"):
            other_benefit = True
            fallback_parts.append("blijvend effect")
        else:
            other_benefit = True
            fallback_parts.append("effect")

    description = "; ".join(tooltip_lines) if tooltip_lines else "; ".join(fallback_parts)
    if tooltip_lines and not actions:
        # Alleen tooltip-tekst beschikbaar: behandel het effect als voordelig, maar zonder getal.
        other_benefit = True

    bonus_win: float | None = None
    if buffs_by_idx or bonus_health:
        overrides: dict[int, Any] = {}
        for idx, buffs in buffs_by_idx.items():
            target_card = _card(board_without[idx], gamedata)
            if target_card is None:
                continue
            overrides[idx] = _clone_card_with_buffs(
                target_card, _item_tier(board_without[idx], target_card), buffs
            )
        base_hp = int(health_max) if health_max else int(getattr(combat_sim, "DEFAULT_PLAYER_HP", 300))
        after_spec = _build_spec(
            board_without,
            gamedata,
            skills=skills,
            slot_effects=slot_effects,
            hero=hero,
            health_max=base_hp,
        )
        buffed_spec = _build_spec(
            board_without,
            gamedata,
            skills=skills,
            slot_effects=slot_effects,
            hero=hero,
            health_max=max(1, base_hp + int(round(bonus_health))),
            card_overrides=overrides,
        )
        opp = _resolve_opponents(gamedata, day, opponents, max_opponents)
        vals, _evals, _res = _compare_values(
            after_spec,
            [buffed_spec],
            gamedata,
            day,
            budget_ms=budget_ms,
            runs=runs,
            opponents=opp,
            max_opponents=max_opponents,
        )
        if vals:
            bonus_win = vals[0]

    has_effect = bool(entries or tooltip_lines)
    has_benefit = has_effect and (
        bonus_gold > 0
        or bonus_xp > 0
        or bonus_health > 0
        or bonus_income > 0
        or other_benefit
        or (bonus_win is not None and bonus_win > _GAIN_EPS)
    )
    detail_parts: list[str] = []
    if bonus_gold > _GAIN_EPS:
        detail_parts.append(_t("sell.bonus_gold", lang=lang, value=f"{bonus_gold:g}"))
    if bonus_xp > _GAIN_EPS:
        detail_parts.append(_t("sell.bonus_xp", lang=lang, value=f"{bonus_xp:g}"))
    if bonus_health > _GAIN_EPS:
        detail_parts.append(_t("sell.bonus_health", lang=lang, value=f"{bonus_health:g}"))
    if bonus_win is not None and bonus_win > _GAIN_EPS:
        detail_parts.append(
            _t("sell.bonus_win", lang=lang, value=f"{bonus_win * 100:.1f}")
        )
    detail = description or "; ".join(detail_parts)
    return {
        "has_effect": has_effect,
        "has_benefit": has_benefit,
        "description": description,
        "detail": detail,
        "bonus_gold": _round(bonus_gold, 2),
        "bonus_xp": _round(bonus_xp, 2),
        "bonus_health": _round(bonus_health, 2),
        "bonus_income": _round(bonus_income, 2),
        "bonus_win_chance": _round(bonus_win, 4),
        "targets": [
            {
                "instance_id": t.get("instance_id"),
                "template_id": t.get("template_id"),
                "title": t.get("title"),
            }
            for t in target_items
        ],
    }


# --- Reroll-advies ----------------------------------------------------------


def _expected_max_of_draws(values: Sequence[float], draws: int) -> float:
    """E[max van ``draws`` onafhankelijke trekkingen] uit de empirische verdeling."""
    if not values or draws <= 0:
        return 0.0
    ordered = sorted(values)
    n = len(ordered)
    total = 0.0
    for i, value in enumerate(ordered):
        prob = ((i + 1) / n) ** draws - (i / n) ** draws
        total += value * prob
    return total


def _pick_pool_sample(cards: Sequence[Any], max_items: int) -> list[Any]:
    if max_items <= 0 or len(cards) <= max_items:
        return list(cards)
    step = len(cards) / max_items
    return [cards[int(i * step)] for i in range(max_items)]


def _pool_for_reroll(
    offered_cards: Sequence[Any],
    offered_tiers: set[str],
    gamedata: Any,
    *,
    hero: str,
    max_pool: int,
) -> tuple[list[Any], dict[str, Any]]:
    """Leidt de handelaarspool af uit wat nu te koop is (aanname, wordt teruggegeven)."""
    all_items = list(getattr(gamedata, "playable_items", None) or [])
    if not all_items:
        all_items = list((getattr(gamedata, "items_by_id", None) or {}).values())
    offered_cards = [c for c in offered_cards if c is not None]
    shared_tag = None
    if offered_cards:
        first_tags = list(getattr(offered_cards[0], "tags", None) or [])
        for tag in first_tags:
            if all(tag in (getattr(c, "tags", None) or []) for c in offered_cards):
                shared_tag = tag
                break
    shared_size = None
    if offered_cards:
        sizes = {str(getattr(c, "size", "") or "") for c in offered_cards}
        if len(sizes) == 1:
            shared_size = next(iter(sizes)) or None

    hero_l = (hero or "").strip().lower()
    tiers = {t for t in offered_tiers if t}
    pool: list[Any] = []
    seen: set[str] = set()
    for card in all_items:
        cid = str(getattr(card, "id", "") or "")
        if not cid or cid in seen:
            continue
        if not bool(getattr(card, "is_playable", True)):
            continue
        heroes = [str(h) for h in (getattr(card, "heroes", None) or [])]
        if hero_l:
            heroes_l = {h.lower() for h in heroes}
            if hero_l not in heroes_l and "common" not in heroes_l:
                continue
        if shared_tag and shared_tag not in (getattr(card, "tags", None) or []):
            continue
        if shared_size and str(getattr(card, "size", "") or "") != shared_size:
            continue
        if tiers:
            card_start = str(getattr(card, "starting_tier", "") or "")
            card_tiers = set((getattr(card, "tier_attributes", None) or {}).keys())
            if card_start not in tiers and not (card_tiers & tiers):
                continue
        seen.add(cid)
        pool.append(card)
    pool.sort(key=lambda c: (str(getattr(c, "title", "") or ""), str(getattr(c, "id", "") or "")))
    total = len(pool)
    sampled = _pick_pool_sample(pool, max_pool)
    assumption = {
        "hero": hero or None,
        "shared_tag": shared_tag,
        "shared_size": shared_size,
        "tiers": sorted(tiers),
        "pool_size": len(sampled),
        "pool_total": total,
        "sampled": len(sampled) < total,
    }
    return sampled, assumption


def _pool_description(assumption: dict[str, Any], lang: str | None = None) -> str:
    parts: list[str] = []
    hero = assumption.get("hero")
    parts.append(_t("reroll.hero", lang=lang, hero=hero) if hero else _t("reroll.hero_all", lang=lang))
    parts.append(
        assumption["shared_tag"] if assumption.get("shared_tag") else _t("reroll.no_tag", lang=lang)
    )
    parts.append(
        assumption["shared_size"] if assumption.get("shared_size") else _t("reroll.no_size", lang=lang)
    )
    tiers = assumption.get("tiers") or []
    parts.append(_t("reroll.tiers", lang=lang, tiers="/".join(tiers) if tiers else "?"))
    desc = ", ".join(parts)
    if assumption.get("sampled"):
        desc += "; " + _t("reroll.sample", lang=lang, total=assumption.get("pool_total", 0))
    return desc


def _pool_item_tier(card: Any, offered_tiers: set[str]) -> str:
    start = str(getattr(card, "starting_tier", "") or "Bronze")
    if not offered_tiers or start in offered_tiers:
        return start
    tiers = getattr(card, "tier_attributes", None) or {}
    for t in _TIER_ORDER:
        if t in offered_tiers and t in tiers:
            return t
    return start


def reroll_advice(
    offered_items_or_state: Sequence[Any] | Any,
    gamedata: Any,
    *,
    owned_items: Sequence[Any] | None = None,
    hero: str = "",
    day: int = 1,
    gold: int | None = None,
    reroll_cost: int | None = None,
    rerolls_remaining: int | None = None,
    skills: Sequence[Any] | None = None,
    slot_effects: dict[Any, str] | None = None,
    health_max: int | None = None,
    prices: Any = None,
    budget_ms: float = DEFAULT_BUDGET_MS,
    runs: int = DEFAULT_RUNS,
    max_pool: int = DEFAULT_MAX_POOL,
    pool: Sequence[Any] | None = None,
    opponents: Sequence[Any] | None = None,
    max_opponents: int | None = None,
    lang: str | None = None,
) -> dict[str, Any]:
    """Adviseert of de winkel gererold moet worden.

    De pool is een aanname (items van de held, gedeelde tag/grootte en aangeboden tiers uit
    wat nu te koop is); die aanname staat in ``assumptions`` en in de reden. Winst is het
    verwachte beste item na reroll (E[max van N trekkingen] uit de pool) min het beste huidige
    aanbod, in winstkansverschil via de simulator, afgezet tegen de reroll-prijs en het goud.
    """
    state = None
    if _is_state(offered_items_or_state):
        state = offered_items_or_state
        offered_items = list(getattr(state, "offered_items", None) or [])
        owned_items = list(_state_owned(state)) if owned_items is None else owned_items
        hero = hero or str(getattr(state, "hero", "") or "")
        day = int(getattr(state, "day", day) or day)
        if gold is None:
            gold = getattr(state, "gold", None)
        if reroll_cost is None:
            reroll_cost = getattr(state, "reroll_cost", None)
        if rerolls_remaining is None:
            rerolls_remaining = getattr(state, "rerolls_remaining", None)
        if skills is None:
            skills = _state_skills(state)
        if slot_effects is None:
            slot_effects = _state_slot_effects(state)
        if health_max is None:
            health_max = getattr(state, "health_max", None) or getattr(state, "health", None)
    else:
        offered_items = list(offered_items_or_state or [])
    owned_list = list(owned_items or [])
    if gold is not None:
        try:
            gold = int(gold)
        except (TypeError, ValueError):
            gold = None
    if reroll_cost is not None:
        try:
            reroll_cost = int(reroll_cost)
        except (TypeError, ValueError):
            reroll_cost = None

    if not offered_items:
        return {
            "possible": False,
            "should_reroll": False,
            "verdict": "unavailable",
            "verdict_level": "unavailable",
            "reason": _t("reroll.no_offers", lang=lang),
            "cost": reroll_cost,
            "gold": gold,
            "gold_left": None,
            "pool_size": 0,
            "assumptions": [],
        }
    if rerolls_remaining is not None:
        try:
            if int(rerolls_remaining) <= 0:
                return {
                    "possible": False,
                    "should_reroll": False,
                    "verdict": "unavailable",
                    "verdict_level": "unavailable",
                    "reason": _t("reroll.no_rerolls", lang=lang),
                    "cost": reroll_cost,
                    "gold": gold,
                    "gold_left": None,
                    "pool_size": 0,
                    "assumptions": [],
                }
        except (TypeError, ValueError):
            pass

    board, _stash = _split_owned(owned_list)
    offer_entries: list[dict[str, Any]] = []
    offered_cards: list[Any] = []
    offered_tiers: set[str] = set()
    for raw in offered_items:
        d = _item_dict(raw, default_section="Player")
        card = _card(d, gamedata)
        if card is None:
            continue
        tier = str(d.get("tier") or getattr(card, "starting_tier", "") or "Bronze")
        offered_tiers.add(tier)
        offered_cards.append(card)
        price = _item_price("buy", card, tier, gamedata, prices)
        offer_entries.append(
            {
                "item": d,
                "card": card,
                "tier": tier,
                "price": price,
            }
        )
    if not offer_entries:
        return {
            "possible": False,
            "should_reroll": False,
            "verdict": "unavailable",
            "verdict_level": "unavailable",
            "reason": _t("reroll.no_offers", lang=lang),
            "cost": reroll_cost,
            "gold": gold,
            "gold_left": None,
            "pool_size": 0,
            "assumptions": [],
        }

    if gold is not None and reroll_cost is not None and gold < reroll_cost:
        return {
            "possible": True,
            "should_reroll": False,
            "verdict": "cannot_afford",
            "verdict_level": "cannot_afford",
            "reason": _t("reroll.cannot_afford", lang=lang, cost=reroll_cost, gold=gold),
            "cost": reroll_cost,
            "gold": gold,
            "gold_left": gold - reroll_cost,
            "best_now": 0.0,
            "best_offer": None,
            "expected_best": 0.0,
            "gain": 0.0,
            "gain_gold": 0.0,
            "gold_per_win_chance": None,
            "chance_better": 0.0,
            "chance_better_pct": 0.0,
            "pool_size": 0,
            "pool": [],
            "assumptions": [],
            "assumption": {},
            "unsupported_effects": {},
        }

    if pool is not None:
        pool_cards: list[Any] = []
        for raw in pool:
            if isinstance(raw, str):
                card = _card({"template_id": raw}, gamedata)
            else:
                card = raw if hasattr(raw, "tier_attributes") else _card(raw, gamedata)
            if card is not None:
                pool_cards.append(card)
        pool_cards = _pick_pool_sample(
            sorted(pool_cards, key=lambda c: (str(getattr(c, "title", "") or ""), str(getattr(c, "id", "") or ""))),
            max_pool,
        )
        shared_tag = next(
            (
                t
                for t in (getattr(offered_cards[0], "tags", None) or [])
                if all(t in (getattr(c, "tags", None) or []) for c in offered_cards)
            ),
            None,
        )
        sizes = {str(getattr(c, "size", "") or "") for c in offered_cards}
        assumption = {
            "hero": hero or None,
            "shared_tag": shared_tag,
            "shared_size": next(iter(sizes)) if len(sizes) == 1 else None,
            "tiers": sorted(offered_tiers),
            "pool_size": len(pool_cards),
            "pool_total": len(pool_cards),
            "sampled": False,
        }
    else:
        pool_cards, assumption = _pool_for_reroll(
            offered_cards, offered_tiers, gamedata, hero=hero, max_pool=max_pool
        )
    if not pool_cards:
        pool_cards = list(offered_cards)
        assumption["pool_size"] = len(pool_cards)
        assumption["pool_total"] = len(pool_cards)

    base_spec = _build_spec(
        board,
        gamedata,
        skills=skills,
        slot_effects=slot_effects,
        hero=hero,
        health_max=health_max,
    )
    candidate_specs: list[combat_sim.CombatantSpec] = []
    # Eerst huidige offers, daarna pool.
    for entry in offer_entries:
        items = _with_candidate_socket(
            board,
            entry["card"],
            tier=entry["tier"],
            enchantment=entry["item"].get("enchantment"),
            instance_id=f"offer_{entry['card'].id}",
        )
        candidate_specs.append(
            _build_spec(
                items,
                gamedata,
                skills=skills,
                slot_effects=slot_effects,
                hero=hero,
                health_max=health_max,
            )
        )
    pool_tiers: list[str] = []
    for card in pool_cards:
        tier = _pool_item_tier(card, offered_tiers)
        pool_tiers.append(tier)
        items = _with_candidate_socket(
            board,
            card,
            tier=tier,
            enchantment="",
            instance_id=f"pool_{card.id}",
        )
        candidate_specs.append(
            _build_spec(
                items,
                gamedata,
                skills=skills,
                slot_effects=slot_effects,
                hero=hero,
                health_max=health_max,
            )
        )

    opp = _resolve_opponents(gamedata, day, opponents, max_opponents)
    values, _evals, _res = _compare_values(
        base_spec,
        candidate_specs,
        gamedata,
        day,
        budget_ms=budget_ms,
        runs=runs,
        opponents=opp,
        max_opponents=max_opponents,
    )
    offer_values = values[: len(offer_entries)]
    pool_values = values[len(offer_entries) :]

    # Huidig beste aanbod (alleen betaalbaar met het huidige goud).
    best_now = 0.0
    best_offer: dict[str, Any] | None = None
    for entry, value in zip(offer_entries, offer_values):
        price = entry["price"]
        affordable = gold is None or price is None or price <= gold
        effective = max(0.0, value) if (value is not None and affordable) else 0.0
        if value is not None and affordable and (best_offer is None or effective > best_now):
            best_now = effective
            best_offer = {
                "template_id": entry["card"].id,
                "title": entry["card"].title,
                "win_chance_delta": _round(value, 4),
                "price": price,
            }
        elif best_offer is None:
            best_offer = {
                "template_id": entry["card"].id,
                "title": entry["card"].title,
                "win_chance_delta": _round(value, 4),
                "price": price,
            }
    if best_offer is None:
        best_now = 0.0

    gold_left = gold - reroll_cost if (gold is not None and reroll_cost is not None) else None
    pool_priced: list[dict[str, Any]] = []
    pool_numeric: list[float] = []
    for card, tier, value in zip(pool_cards, pool_tiers, pool_values):
        price = _item_price("buy", card, tier, gamedata, prices)
        effective = value if value is not None else 0.0
        if gold_left is not None and price is not None and price > gold_left:
            effective = 0.0
        effective = max(0.0, effective)
        pool_numeric.append(float(effective))
        pool_priced.append(
            {
                "template_id": card.id,
                "title": card.title,
                "tier": tier,
                "price": price,
                "win_chance_delta": _round(value, 4),
                "effective_value": _round(effective, 4),
            }
        )
    n_draws = max(1, len(offer_entries))
    expected_best = _expected_max_of_draws(pool_numeric, n_draws)
    gain = expected_best - best_now
    beats = sum(1 for v in pool_numeric if v > best_now + _GAIN_EPS) / max(1, len(pool_numeric))
    chance_better = 1.0 - (1.0 - beats) ** n_draws if pool_numeric else 0.0

    ratios: list[float] = []
    for p in pool_priced:
        val = p.get("effective_value")
        price = p.get("price")
        if val is not None and val > _GAIN_EPS and price and price > 0:
            ratios.append(float(price) / float(val))
    gold_per_gain = statistics.median(ratios) if ratios else None
    gain_gold = gain * gold_per_gain if (gold_per_gain is not None and gain > 0) else (0.0 if gain <= 0 else None)

    verdict = "keep"
    should_reroll = False
    if gold is not None and reroll_cost is not None and gold < reroll_cost:
        verdict = "cannot_afford"
        should_reroll = False
    elif gain <= _GAIN_EPS:
        verdict = "keep"
        should_reroll = False
    elif reroll_cost is None:
        verdict = "unknown_cost"
        should_reroll = False
    elif gain_gold is None:
        verdict = "reroll"
        should_reroll = True
    elif gain_gold > reroll_cost:
        verdict = "reroll"
        should_reroll = True
    else:
        verdict = "keep"
        should_reroll = False

    cost_txt = str(reroll_cost) if reroll_cost is not None else "?"
    gold_left_txt = str(gold_left) if gold_left is not None else "?"
    gain_gold_txt = f"{gain_gold:.1f}" if gain_gold is not None else "?"
    reason_params = {
        "best_now": _pct(best_now),
        "expected_best": _pct(expected_best),
        "gain": _pct(gain),
        "chance_better": _pct(chance_better, signed=False),
        "cost": cost_txt,
        "gold_left": gold_left_txt,
        "gain_gold": gain_gold_txt,
    }
    if reroll_cost is not None and gold is not None:
        reason_body = _t("reroll.reason", lang=lang, **reason_params)
    else:
        reason_body = _t("reroll.reason_no_gold", lang=lang, **reason_params)
    pool_desc = _pool_description(assumption, lang=lang)
    assumption_text = _t("reroll.pool", lang=lang, pool_desc=pool_desc, pool_size=len(pool_cards))

    if verdict == "cannot_afford":
        reason = _t("reroll.cannot_afford", lang=lang, cost=reroll_cost, gold=gold)
    elif verdict == "unknown_cost":
        reason = _t("reroll.unknown_cost", lang=lang, gain=_pct(gain)) + " · " + reason_body
    elif should_reroll:
        reason = _t("reroll.reroll", lang=lang, reason=reason_body + " · " + assumption_text)
    else:
        reason = _t("reroll.keep", lang=lang, reason=reason_body + " · " + assumption_text)

    return {
        "possible": True,
        "should_reroll": should_reroll,
        "verdict": verdict,
        "verdict_level": verdict,
        "reason": reason,
        "cost": reroll_cost,
        "gold": gold,
        "gold_left": gold_left,
        "best_now": _round(best_now, 4),
        "best_offer": best_offer,
        "expected_best": _round(expected_best, 4),
        "gain": _round(gain, 4),
        "gain_gold": _round(gain_gold, 2),
        "gold_per_win_chance": _round(gold_per_gain, 2),
        "chance_better": _round(chance_better, 4),
        "chance_better_pct": round(chance_better * 100.0, 1),
        "pool_size": len(pool_cards),
        "pool": pool_priced,
        "assumptions": [assumption_text],
        "assumption": assumption,
        "unsupported_effects": _collect_unsupported(_evals),
    }


def _collect_unsupported(evals: Sequence[Any]) -> dict[str, int]:
    out: dict[str, int] = {}
    for ev in evals or ():
        try:
            for k, v in (ev.unsupported_effects or {}).items():
                out[k] = out.get(k, 0) + int(v)
        except Exception:
            continue
    return out


# --- Verkoopadvies ----------------------------------------------------------


def _sell_reason_text(
    codes: Sequence[str],
    lang: str | None = None,
    **params: Any,
) -> str:
    parts: list[str] = []
    for code in codes:
        key = f"sell.reason_{code}"
        if code == "extra":
            parts.append(_t(key, lang=lang, **params))
        elif code == "space":
            parts.append(_t(key, lang=lang, **params))
        elif code == "purchase":
            parts.append(_t(key, lang=lang, **params))
        else:
            parts.append(_t(key, lang=lang, **params))
    return " · ".join(p for p in parts if p)


def rank_sell(
    owned_items_or_state: Sequence[Any] | Any,
    gamedata: Any,
    *,
    hero: str = "",
    day: int = 1,
    gold: int | None = None,
    offered_items: Sequence[Any] | None = None,
    pending_purchase_cost: int | None = None,
    skills: Sequence[Any] | None = None,
    slot_effects: dict[Any, str] | None = None,
    max_slots: int = 10,
    health_max: int | None = None,
    prices: Any = None,
    budget_ms: float = DEFAULT_BUDGET_MS,
    runs: int = DEFAULT_RUNS,
    include_stash: bool = True,
    opponents: Sequence[Any] | None = None,
    max_opponents: int | None = None,
    lang: str | None = None,
) -> list[dict[str, Any]]:
    """Eigen items van zwak naar sterk, met verkoopprijs en reden (alleen verkopen met reden).

    De bijdrage van een item is het verschil in winstkans van het bord met en zonder dat item
    (via ``sim_eval``). Effecten van "wanneer je dit verkoopt" worden voor het huidige bord
    meegewogen. Verkopen wordt alleen geadviseerd bij plaats maken, goud voor een aankoop of
    een extra betaling/effect bij verkoop.
    """
    state = None
    if _is_state(owned_items_or_state):
        state = owned_items_or_state
        owned_items = _state_owned(state)
        hero = hero or str(getattr(state, "hero", "") or "")
        day = int(getattr(state, "day", day) or day)
        if gold is None:
            gold = getattr(state, "gold", None)
        if offered_items is None:
            offered_items = list(getattr(state, "offered_items", None) or [])
        if skills is None:
            skills = _state_skills(state)
        if slot_effects is None:
            slot_effects = _state_slot_effects(state)
        if health_max is None:
            health_max = getattr(state, "health_max", None) or getattr(state, "health", None)
        if max_slots == 10:
            max_slots = _state_max_slots(state)
    else:
        owned_items = list(owned_items_or_state or [])
    if gold is not None:
        try:
            gold = int(gold)
        except (TypeError, ValueError):
            gold = None
    if pending_purchase_cost is not None:
        try:
            pending_purchase_cost = int(pending_purchase_cost)
        except (TypeError, ValueError):
            pending_purchase_cost = None

    board, stash = _split_owned(owned_items)
    all_items = list(board) + (list(stash) if include_stash else [])
    if not all_items:
        return []

    base_spec = _build_spec(
        board,
        gamedata,
        skills=skills,
        slot_effects=slot_effects,
        hero=hero,
        health_max=health_max,
    )
    # Kandidaten: bord zonder dit board-item, bord met dit stash-item, en offers erbij.
    candidate_specs: list[combat_sim.CombatantSpec] = []
    entries: list[dict[str, Any]] = []
    for idx, item in enumerate(board):
        without = board[:idx] + board[idx + 1 :]
        candidate_specs.append(
            _build_spec(
                without,
                gamedata,
                skills=skills,
                slot_effects=slot_effects,
                hero=hero,
                health_max=health_max,
            )
        )
        entries.append({"kind": "board_remove", "item": item, "board_without": without})
    evaluated_stash = stash if include_stash else []
    for item in evaluated_stash:
        card = _card(item, gamedata)
        if card is None:
            continue
        with_item = _with_candidate_socket(board, card, tier=_item_tier(item, card), enchantment=item.get("enchantment"))
        candidate_specs.append(
            _build_spec(
                with_item,
                gamedata,
                skills=skills,
                slot_effects=slot_effects,
                hero=hero,
                health_max=health_max,
            )
        )
        entries.append({"kind": "stash_add", "item": item, "card": card})
    offer_entries_sell: list[dict[str, Any]] = []
    for raw_offer in offered_items or ():
        od = _item_dict(raw_offer, default_section="Player")
        card = _card(od, gamedata)
        if card is None:
            continue
        tier = _item_tier(od, card)
        price = _item_price("buy", card, tier, gamedata, prices)
        with_offer = _with_candidate_socket(board, card, tier=tier, enchantment=od.get("enchantment"))
        candidate_specs.append(
            _build_spec(
                with_offer,
                gamedata,
                skills=skills,
                slot_effects=slot_effects,
                hero=hero,
                health_max=health_max,
            )
        )
        offer_entry = {
            "item": od,
            "card": card,
            "tier": tier,
            "price": price,
            "slots": _item_slots(od, card),
            "title": str(getattr(card, "title", "") or od.get("title") or ""),
        }
        offer_entries_sell.append(offer_entry)
        entries.append({"kind": "offer_add", "offer": offer_entry})

    opp = _resolve_opponents(gamedata, day, opponents, max_opponents)
    values, _evals, _res = _compare_values(
        base_spec,
        candidate_specs,
        gamedata,
        day,
        budget_ms=budget_ms,
        runs=runs,
        opponents=opp,
        max_opponents=max_opponents,
    )
    board_contrib: dict[int, float | None] = {}
    stash_contrib: dict[int, float | None] = {}
    offer_contrib: list[float | None] = []
    pos = 0
    for idx in range(len(board)):
        val = values[pos] if pos < len(values) else None
        board_contrib[id(board[idx])] = None if val is None else -val
        pos += 1
    for item in evaluated_stash:
        if _card(item, gamedata) is None:
            continue
        val = values[pos] if pos < len(values) else None
        stash_contrib[id(item)] = val
        pos += 1
    for _offer in offer_entries_sell:
        val = values[pos] if pos < len(values) else None
        offer_contrib.append(val)
        pos += 1

    used_slots = sum(_item_slots(x, _card(x, gamedata)) for x in board)
    free_slots = max(0, int(max_slots) - used_slots)

    # Offers met prijs en bijdrage, voor plaats-/aankoopredenen.
    offers_info: list[dict[str, Any]] = []
    for offer, val in zip(offer_entries_sell, offer_contrib):
        offers_info.append({**offer, "contribution": val})

    # Ruil-borden voor "plaats maken": een stash-item of offer dat alleen past als dit
    # board-item weg is. De ruil zelf wordt gesimuleerd (bord zonder item + kandidaat).
    space_swaps: list[dict[str, Any]] = []
    swap_candidates = stash if include_stash else []
    for idx, item in enumerate(board):
        item_slots = _item_slots(item, _card(item, gamedata))
        if item_slots <= 0:
            continue
        board_without = board[:idx] + board[idx + 1 :]
        for candidate in swap_candidates:
            card = _card(candidate, gamedata)
            if card is None:
                continue
            c_slots = _item_slots(candidate, card)
            if c_slots <= free_slots or c_slots > free_slots + item_slots:
                continue
            swap_items = _with_candidate_socket(
                board_without,
                card,
                tier=_item_tier(candidate, card),
                enchantment=candidate.get("enchantment"),
                instance_id=str(candidate.get("instance_id") or f"swap_{card.id}"),
            )
            space_swaps.append(
                {
                    "item": item,
                    "title": str(getattr(card, "title", "") or candidate.get("title") or ""),
                    "spec": _build_spec(
                        swap_items,
                        gamedata,
                        skills=skills,
                        slot_effects=slot_effects,
                        hero=hero,
                        health_max=health_max,
                    ),
                }
            )
        for info in offers_info:
            o_slots = info["slots"]
            if o_slots <= free_slots or o_slots > free_slots + item_slots:
                continue
            card = info["card"]
            swap_items = _with_candidate_socket(
                board_without,
                card,
                tier=info["tier"],
                enchantment=info["item"].get("enchantment"),
                instance_id=f"swap_offer_{card.id}",
            )
            space_swaps.append(
                {
                    "item": item,
                    "title": info["title"],
                    "spec": _build_spec(
                        swap_items,
                        gamedata,
                        skills=skills,
                        slot_effects=slot_effects,
                        hero=hero,
                        health_max=health_max,
                    ),
                }
            )
    space_swaps = space_swaps[:24]
    space_by_item: dict[int, tuple[float, str]] = {}
    if space_swaps:
        swap_values, _swap_evals, _swap_res = _compare_values(
            base_spec,
            [s["spec"] for s in space_swaps],
            gamedata,
            day,
            budget_ms=budget_ms,
            runs=runs,
            opponents=opp,
            max_opponents=max_opponents,
        )
        for swap, val in zip(space_swaps, swap_values):
            if val is None or val <= _GAIN_EPS:
                continue
            key = id(swap["item"])
            if key not in space_by_item or val > space_by_item[key][0] + _GAIN_EPS:
                space_by_item[key] = (val, swap["title"])

    results: list[dict[str, Any]] = []
    for item in all_items:
        card = _card(item, gamedata)
        if card is None:
            continue
        on_board = item.get("section") == "Player"
        contribution = board_contrib.get(id(item)) if on_board else stash_contrib.get(id(item))
        tier = _item_tier(item, card)
        sell_price = _item_price("sell", card, tier, gamedata, prices)
        if on_board:
            board_without = [x for x in board if x is not item]
        else:
            board_without = list(board)
        on_sell = _analyze_on_sell(
            item,
            board_without,
            card,
            gamedata,
            day,
            hero=hero,
            skills=skills,
            slot_effects=slot_effects,
            health_max=health_max,
            budget_ms=budget_ms,
            runs=runs,
            opponents=opp,
            max_opponents=max_opponents,
            lang=lang,
        )
        bonus_win = float(on_sell.get("bonus_win_chance") or 0.0)
        contrib_val = float(contribution) if contribution is not None else 0.0
        slots = _item_slots(item, card)

        reasons: list[str] = []
        reason_params: dict[str, Any] = {}
        sell_gold = float(sell_price) if sell_price is not None else 0.0

        # 1. Extra betaling / effect bij verkoop.
        if on_sell.get("has_benefit"):
            detail = on_sell.get("detail") or on_sell.get("description") or "effect"
            extra_value = bonus_win > _GAIN_EPS or (on_sell.get("bonus_gold") or 0) > 0 or (on_sell.get("bonus_xp") or 0) > 0
            if not on_board:
                reasons.append("extra")
                reason_params["detail"] = detail
            elif extra_value and (contrib_val <= 0.02 or bonus_win >= contrib_val - _GAIN_EPS):
                reasons.append("extra")
                reason_params["detail"] = detail
            elif not extra_value and contrib_val <= 0.02:
                reasons.append("extra")
                reason_params["detail"] = detail

        # 2. Plaats maken voor een sterker eigen item of offer.
        if on_board and not reasons:
            swap = space_by_item.get(id(item))
            if swap is not None:
                reasons.append("space")
                reason_params["item"] = swap[1]

        # 3. Goud nodig voor een aankoop.
        if gold is not None and not (on_board and contrib_val > 0.05 and bonus_win < contrib_val):
            needed_cost: int | None = None
            if pending_purchase_cost is not None and gold < pending_purchase_cost:
                if gold + sell_gold >= pending_purchase_cost:
                    needed_cost = pending_purchase_cost
            if needed_cost is None and offered_items is not None:
                for info in offers_info:
                    price = info.get("price")
                    if price is None:
                        continue
                    price_i = int(round(float(price)))
                    if gold < price_i <= gold + sell_gold:
                        o_val = info.get("contribution")
                        if o_val is not None and o_val <= _GAIN_EPS:
                            continue
                        if on_board and o_val is not None and o_val < contrib_val - _GAIN_EPS:
                            continue
                        needed_cost = price_i
                        break
            if needed_cost is not None and gold + sell_gold >= needed_cost:
                reasons.append("purchase")
                reason_params["cost"] = needed_cost

        if reasons:
            reason_text = _sell_reason_text(reasons, lang=lang, **reason_params)
            if sell_price is not None:
                reason_text += " · " + _t("sell.price", lang=lang, price=sell_price)
            if on_sell.get("has_effect") and "extra" not in reasons:
                detail = on_sell.get("detail") or on_sell.get("description") or ""
                if detail:
                    reason_text += " · " + _t("sell.on_sell", lang=lang, detail=detail)
            verdict = "sell"
            verdict_level = "sell"
            verdict_text = _t("sell.verdict_sell", lang=lang)
        else:
            reason_text = _t(
                "sell.keep",
                lang=lang,
                contribution=_pct(contribution, signed=True) if contribution is not None else "?",
            )
            if on_sell.get("has_effect"):
                detail = on_sell.get("detail") or on_sell.get("description") or ""
                if detail:
                    reason_text += " · " + _t("sell.on_sell", lang=lang, detail=detail)
            verdict = "keep"
            verdict_level = "keep"
            verdict_text = _t("sell.verdict_keep", lang=lang)

        sort_key = contrib_val - bonus_win
        results.append(
            {
                "instance_id": item.get("instance_id"),
                "template_id": item.get("template_id"),
                "title": str(getattr(card, "title", "") or item.get("title") or ""),
                "tier": tier,
                "size": _item_size(item, card),
                "slots": slots,
                "section": item.get("section"),
                "on_board": on_board,
                "sell_price": sell_price,
                "contribution": _round(contribution, 4),
                "win_chance_delta": _round(contribution, 4),
                "on_sell": on_sell,
                "reasons": reasons,
                "reason": reason_text,
                "verdict": verdict,
                "verdict_level": verdict_level,
                "verdict_text": verdict_text,
                "should_sell": verdict == "sell",
                "_sort_key": sort_key,
            }
        )

    results.sort(key=lambda r: (r["_sort_key"], r.get("title") or ""))
    for r in results:
        r.pop("_sort_key", None)
    for idx, r in enumerate(results, start=1):
        r["rank"] = idx
    return results


def sell_plays(
    owned_items_or_state: Sequence[Any] | Any,
    gamedata: Any,
    *,
    hero: str = "",
    day: int = 1,
    skills: Sequence[Any] | None = None,
    slot_effects: dict[Any, str] | None = None,
    health_max: int | None = None,
    budget_ms: float = DEFAULT_BUDGET_MS,
    runs: int = DEFAULT_RUNS,
    opponents: Sequence[Any] | None = None,
    max_opponents: int | None = None,
    lang: str | None = None,
) -> list[dict[str, Any]]:
    """Eigen items met een "wanneer je dit verkoopt"-effect en wat je ermee kunt doen."""
    if _is_state(owned_items_or_state):
        state = owned_items_or_state
        owned_items = _state_owned(state)
        hero = hero or str(getattr(state, "hero", "") or "")
        day = int(getattr(state, "day", day) or day)
        if skills is None:
            skills = _state_skills(state)
        if slot_effects is None:
            slot_effects = _state_slot_effects(state)
        if health_max is None:
            health_max = getattr(state, "health_max", None) or getattr(state, "health", None)
    else:
        owned_items = list(owned_items_or_state or [])
    board, stash = _split_owned(owned_items)
    all_items = list(board) + list(stash)
    results: list[dict[str, Any]] = []
    for item in all_items:
        card = _card(item, gamedata)
        if card is None:
            continue
        if not _sell_entries(card) and not _sell_tooltips(card):
            continue
        on_board = item.get("section") == "Player"
        board_without = [x for x in board if x is not item] if on_board else list(board)
        info = _analyze_on_sell(
            item,
            board_without,
            card,
            gamedata,
            day,
            hero=hero,
            skills=skills,
            slot_effects=slot_effects,
            health_max=health_max,
            budget_ms=budget_ms,
            runs=runs,
            opponents=opponents,
            max_opponents=max_opponents,
            lang=lang,
        )
        if not info.get("has_effect"):
            continue
        bonus_win = info.get("bonus_win_chance")
        verdict = "sell" if info.get("has_benefit") else "keep"
        detail = info.get("detail") or info.get("description") or ""
        reason = _t(
            "sell.reason_extra", lang=lang, detail=detail
        ) if verdict == "sell" else _t("sell.reason_keep", lang=lang)
        results.append(
            {
                "instance_id": item.get("instance_id"),
                "template_id": item.get("template_id"),
                "title": str(getattr(card, "title", "") or item.get("title") or ""),
                "tier": _item_tier(item, card),
                "section": item.get("section"),
                "where": "board" if on_board else "stash",
                "gain": bonus_win,
                "bonus_win_chance": bonus_win,
                "bonus_gold": info.get("bonus_gold"),
                "bonus_xp": info.get("bonus_xp"),
                "bonus_health": info.get("bonus_health"),
                "targets": info.get("targets") or [],
                "detail": detail,
                "verdict": verdict,
                "verdict_level": verdict,
                "verdict_text": _t("sell.verdict_sell", lang=lang) if verdict == "sell" else _t("sell.verdict_keep", lang=lang),
                "reason": reason,
            }
        )
    results.sort(key=lambda r: (r.get("gain") or 0.0, r.get("bonus_gold") or 0.0), reverse=True)
    return results


# --- Enchantments rangschikken ---------------------------------------------


def _enchant_eligible(card: Any, enchant: str) -> bool:
    enchants = getattr(card, "enchantments", None)
    if isinstance(enchants, dict) and enchants:
        return enchant in enchants
    return True


def _enchant_tooltip(card: Any, enchant: str) -> str:
    enchants = getattr(card, "enchantments", None)
    if isinstance(enchants, dict):
        spec = enchants.get(enchant)
        tips = getattr(spec, "tooltips", None) if spec is not None else None
        if tips:
            return str(tips[0])
        attrs = getattr(spec, "attributes", None) if spec is not None else None
        if isinstance(attrs, dict) and attrs:
            return ", ".join(f"{k} +{v}" for k, v in attrs.items())
    return ""


def rank_enchant(
    enchant: str,
    owned_items_or_state: Sequence[Any] | Any,
    gamedata: Any,
    *,
    hero: str = "",
    day: int = 1,
    skills: Sequence[Any] | None = None,
    slot_effects: dict[Any, str] | None = None,
    health_max: int | None = None,
    budget_ms: float = DEFAULT_BUDGET_MS,
    runs: int = DEFAULT_RUNS,
    include_stash: bool = True,
    opponents: Sequence[Any] | None = None,
    max_opponents: int | None = None,
    lang: str | None = None,
) -> list[dict[str, Any]]:
    """Rangschikt eigen items voor één aangeboden enchantment op winst in winstkans.

    Beste doelwit staat vooraan (``is_best``). Gebruikt ``sim_eval`` voor het verschil tussen
    het bord met en zonder het enchantment op dat item.
    """
    if _is_state(owned_items_or_state):
        state = owned_items_or_state
        owned_items = _state_owned(state)
        hero = hero or str(getattr(state, "hero", "") or "")
        day = int(getattr(state, "day", day) or day)
        if skills is None:
            skills = _state_skills(state)
        if slot_effects is None:
            slot_effects = _state_slot_effects(state)
        if health_max is None:
            health_max = getattr(state, "health_max", None) or getattr(state, "health", None)
    else:
        owned_items = list(owned_items_or_state or [])
    enchant_clean = _norm_enchant(enchant)
    if not enchant_clean:
        return []
    board, stash = _split_owned(owned_items)
    candidates_items = list(board)
    stash_positions: list[dict] = []
    for item in stash:
        if include_stash:
            stash_positions.append(item)
    if not board and not stash_positions:
        return []

    base_spec = _build_spec(
        board,
        gamedata,
        skills=skills,
        slot_effects=slot_effects,
        hero=hero,
        health_max=health_max,
    )
    candidate_specs: list[combat_sim.CombatantSpec] = []
    meta: list[dict[str, Any]] = []
    for idx, item in enumerate(board):
        if item.get("enchantment"):
            continue
        card = _card(item, gamedata)
        if card is None or not _enchant_eligible(card, enchant_clean):
            continue
        enchanted = _card(item, gamedata, enchant_override=enchant_clean)
        if enchanted is None:
            continue
        candidate_specs.append(
            _build_spec(
                board,
                gamedata,
                skills=skills,
                slot_effects=slot_effects,
                hero=hero,
                health_max=health_max,
                card_overrides={idx: enchanted},
            )
        )
        meta.append(
            {"item": item, "card": card, "on_board": True, "index": len(candidate_specs) - 1}
        )
    for item in stash_positions:
        if item.get("enchantment"):
            continue
        card = _card(item, gamedata)
        if card is None or not _enchant_eligible(card, enchant_clean):
            continue
        enchanted = _card(item, gamedata, enchant_override=enchant_clean)
        if enchanted is None:
            continue
        tier = _item_tier(item, card)
        instance_id = str(item.get("instance_id") or f"stash_{card.id}")
        plain_items = _with_candidate_socket(
            board,
            card,
            tier=tier,
            enchantment="",
            instance_id=instance_id,
        )
        enchanted_items = _with_candidate_socket(
            board,
            enchanted,
            tier=tier,
            enchantment=enchant_clean,
            instance_id=instance_id,
        )
        plain_index = len(candidate_specs)
        candidate_specs.append(
            _build_spec(
                plain_items,
                gamedata,
                skills=skills,
                slot_effects=slot_effects,
                hero=hero,
                health_max=health_max,
            )
        )
        enchanted_index = len(candidate_specs)
        candidate_specs.append(
            _build_spec(
                enchanted_items,
                gamedata,
                skills=skills,
                slot_effects=slot_effects,
                hero=hero,
                health_max=health_max,
            )
        )
        meta.append(
            {
                "item": item,
                "card": card,
                "on_board": False,
                "index": (plain_index, enchanted_index),
            }
        )

    if not candidate_specs:
        return []
    opp = _resolve_opponents(gamedata, day, opponents, max_opponents)
    values, _evals, _res = _compare_values(
        base_spec,
        candidate_specs,
        gamedata,
        day,
        budget_ms=budget_ms,
        runs=runs,
        opponents=opp,
        max_opponents=max_opponents,
    )
    out: list[dict[str, Any]] = []
    for m in meta:
        index = m["index"]
        if isinstance(index, tuple):
            plain_index, enchanted_index = index
            plain_delta = values[plain_index] if plain_index < len(values) else None
            enchanted_delta = values[enchanted_index] if enchanted_index < len(values) else None
            if plain_delta is not None and enchanted_delta is not None:
                gain = enchanted_delta - plain_delta
            else:
                gain = None
        else:
            gain = values[index] if index < len(values) else None
        item = m["item"]
        card = m["card"]
        title = str(getattr(card, "title", "") or item.get("title") or "")
        if gain is None:
            reason = _t("enchant.reason_unknown", lang=lang, enchant=enchant_clean, title=title)
        else:
            reason = _t(
                "enchant.reason",
                lang=lang,
                enchant=enchant_clean,
                title=title,
                gain=_pct(gain),
            )
        tip = _enchant_tooltip(card, enchant_clean)
        if tip:
            reason += f" · {tip}"
        out.append(
            {
                "instance_id": item.get("instance_id"),
                "template_id": item.get("template_id"),
                "title": title,
                "tier": _item_tier(item, card),
                "size": _item_size(item, card),
                "section": item.get("section"),
                "on_board": m["on_board"],
                "enchant": enchant_clean,
                "gain": _round(gain, 4),
                "win_chance_delta": _round(gain, 4),
                "gain_pct": round(gain * 100.0, 1) if gain is not None else None,
                "reason": reason,
                "_sort": gain if gain is not None else -math.inf,
            }
        )
    out.sort(key=lambda r: (r["_sort"], r.get("title") or ""), reverse=True)
    for idx, r in enumerate(out, start=1):
        r["rank"] = idx
        r["is_best"] = idx == 1
        r.pop("_sort", None)
    return out


def enchant_advice(
    enchant: str,
    owned_items_or_state: Sequence[Any] | Any,
    gamedata: Any,
    **kwargs: Any,
) -> dict[str, Any]:
    """Wrapper rond ``rank_enchant`` die het beste doelwit expliciet aanwijst."""
    lang = kwargs.get("lang")
    enchant_clean = _norm_enchant(enchant)
    targets = rank_enchant(enchant, owned_items_or_state, gamedata, **kwargs)
    best = targets[0] if targets else None
    gain = best.get("win_chance_delta") if best else None
    if best is None:
        reason = _t("enchant.no_targets", lang=lang, enchant=enchant_clean or "?")
        verdict = "keep"
    elif gain is not None and gain > _GAIN_EPS:
        reason = _t(
            "enchant.best",
            lang=lang,
            enchant=enchant_clean,
            title=best["title"],
            gain=_pct(gain),
        )
        verdict = "enchant"
    else:
        reason = best.get("reason", "")
        verdict = "keep"
    return {
        "enchant": enchant_clean,
        "targets": targets,
        "best": best,
        "best_instance_id": best.get("instance_id") if best else None,
        "best_title": best.get("title") if best else None,
        "best_gain": gain,
        "verdict": verdict,
        "verdict_level": verdict,
        "verdict_text": (
            _t("enchant.verdict_enchant", lang=lang, title=best["title"])
            if best is not None and verdict == "enchant"
            else _t("enchant.verdict_keep", lang=lang)
        ),
        "reason": reason,
    }


# --- Gecombineerd winkeladvies ---------------------------------------------


def shop_advice(
    state: Any,
    gamedata: Any,
    *,
    enchantment: str | None = None,
    pending_purchase_cost: int | None = None,
    prices: Any = None,
    budget_ms: float = DEFAULT_BUDGET_MS,
    runs: int = DEFAULT_RUNS,
    max_pool: int = DEFAULT_MAX_POOL,
    include_stash: bool = True,
    opponents: Sequence[Any] | None = None,
    max_opponents: int | None = None,
    lang: str | None = None,
) -> dict[str, Any]:
    """Alle winkeladviezen voor de huidige run-state bij elkaar (voor het stappenplan)."""
    offered_items = list(getattr(state, "offered_items", None) or [])
    owned_items = _state_owned(state)
    hero = str(getattr(state, "hero", "") or "")
    day = int(getattr(state, "day", 1) or 1)
    gold = getattr(state, "gold", None)
    try:
        gold = int(gold) if gold is not None else None
    except (TypeError, ValueError):
        gold = None
    reroll_cost = getattr(state, "reroll_cost", None)
    try:
        reroll_cost = int(reroll_cost) if reroll_cost is not None else None
    except (TypeError, ValueError):
        reroll_cost = None
    rerolls_remaining = getattr(state, "rerolls_remaining", None)
    skills = _state_skills(state)
    slot_effects = _state_slot_effects(state)
    health_max = getattr(state, "health_max", None) or getattr(state, "health", None)
    max_slots = _state_max_slots(state)

    common = {
        "hero": hero,
        "day": day,
        "skills": skills,
        "slot_effects": slot_effects,
        "health_max": health_max,
        "budget_ms": budget_ms,
        "runs": runs,
        "opponents": opponents,
        "max_opponents": max_opponents,
        "lang": lang,
    }
    reroll = reroll_advice(
        offered_items,
        gamedata,
        owned_items=owned_items,
        gold=gold,
        reroll_cost=reroll_cost,
        rerolls_remaining=rerolls_remaining,
        prices=prices,
        max_pool=max_pool,
        **common,
    )
    sell = rank_sell(
        owned_items,
        gamedata,
        gold=gold,
        offered_items=offered_items,
        pending_purchase_cost=pending_purchase_cost,
        max_slots=max_slots,
        prices=prices,
        include_stash=include_stash,
        **common,
    )
    plays = sell_plays(owned_items, gamedata, **common)
    if enchantment:
        ench = enchant_advice(
            enchantment,
            owned_items,
            gamedata,
            include_stash=include_stash,
            lang=lang,
            **{k: v for k, v in common.items() if k != "lang"},
        )
    else:
        ench = {
            "enchant": "",
            "targets": [],
            "best": None,
            "best_instance_id": None,
            "best_title": None,
            "best_gain": None,
            "verdict": "unavailable",
            "verdict_level": "unavailable",
            "verdict_text": "",
            "reason": "",
        }
    return {
        "reroll": reroll,
        "sell": sell,
        "sell_plays": plays,
        "enchant": ench,
    }


sell_advice = rank_sell


__all__ = [
    "DEFAULT_BUDGET_MS",
    "DEFAULT_BUY_PRICES",
    "DEFAULT_SELL_PRICES",
    "enchant_advice",
    "rank_enchant",
    "rank_sell",
    "reroll_advice",
    "sell_advice",
    "sell_plays",
    "shop_advice",
]
