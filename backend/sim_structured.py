"""Vertaalt de gestructureerde ``Abilities``/``Auras`` uit GameData.db naar sim-effecten.

De speldata beschrijft elk effect als boom: ``Trigger`` (``TTrigger…``), ``Prerequisites``,
``Action`` (``TAction…`` met Target/TargetMode/TargetSection/Value/Operation) en ``Auras``
(``TAuraAction…``). Deze module zet die generiek om naar de bestaande ``combat_sim``-types
(``Effect``/``Trigger``/``Modifier``/``Sel``), zodat nieuwe items zonder nieuwe code werken.
De tooltip-parser in ``combat_sim`` blijft alleen als terugval.

Idee van het platte effectmodel (trig/subj/pre/act/tgt/attr/op/val/n) is afgeleid van
Egecan33/bazaar-companion (MIT), zie THIRD_PARTY_NOTICES.md.

Een entry is óf vertaald, óf "niet relevant voor gevecht" (kopen, verkopen, XP, goud,
spawnen, upgraden, ...), óf ``unsupported`` met een reden; niets wordt stilzwijgend genegeerd.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable

from backend.combat_sim import Effect, Modifier, Sel, Trigger


class _Unsup(Exception):
    """Entry (of onderdeel ervan) kan niet gesimuleerd worden; de tekst is de reden."""


# ---------------------------------------------------------------------------
# Tabellen
# ---------------------------------------------------------------------------

_NON_COMBAT_TRIGGERS = {
    "TTriggerOnEncounterSelected", "TTriggerOnEncounterEntered", "TTriggerOnEncounterExited",
    "TTriggerOnEncounterCardsDealt", "TTriggerOnDayStarted", "TTriggerOnHourStarted",
    "TTriggerOnHourChanged", "TTriggerOnCardSold", "TTriggerOnCardPurchased",
    "TTriggerOnCardUpgraded", "TTriggerOnCardSelected", "TTriggerOnShopVisited",
    "TTriggerOnLevelUp", "TTriggerOnCombatEnded", "TTriggerOnFightEnded",
    "TTriggerOnCardTransformed", "TTriggerOnCardAfterTransform", "TTriggerOnCardEnchanted",
    "TTriggerOnCardQuestCompleted", "TTriggerOnCardRepaired",
}

_NON_COMBAT_ACTIONS = {
    "TActionGameSpawnCards", "TActionGameDealCards", "TActionGameReroll",
    "TActionGameAddToExclusionSet", "TActionGameRemoveFromExclusionSet",
    "TActionCardUpgrade", "TActionCardEnchant", "TActionCardEnchantRandom", "TActionCardEnchantRemove",
    "TActionCardTransform", "TActionCardTransformDestroyed", "TActionCardAddTagsRandom",
    "TActionCardAddTagsBySource", "TActionCardAddTagsList", "TActionCardRepair",
    "TActionCostPlayerAttribute",
}

_NON_COMBAT_PLAYER_ATTRS = {
    "Experience", "Gold", "Income", "Prestige", "RerollCostModifier", "Level", "ShopRerollCost",
}
_NON_COMBAT_CARD_ATTRS = {"SellPrice", "BuyPrice", "TempoCost", "Tiny", "Size"}
# Waarden die de speldata niet bevat (item-waarde hangt van de run af): nooit stilzwijgend raden
_UNKNOWN_VALUE_ATTRS = {"SellPrice", "BuyPrice"}

# kaartattribuut -> sim-attribuut voor buffs/modifiers
_CARD_ATTR = {
    "DamageAmount": "damage",
    "ShieldApplyAmount": "shield",
    "BurnApplyAmount": "burn",
    "PoisonApplyAmount": "poison",
    "HealAmount": "heal",
    "RegenApplyAmount": "regen",
    "CritChance": "crit",
    "Multicast": "multicast",
    "PercentCooldownReduction": "cooldown_pct",
    "Lifesteal": "lifesteal",
    "HasteAmount": "haste",
    "SlowAmount": "slow",
    "FreezeAmount": "freeze",
    "ChargeAmount": "charge",
    "SlowTargets": "slow_targets",
    "FreezeTargets": "freeze_targets",
    "PercentFreezeReduction": "freeze_reduction",
    "PercentSlowReduction": "slow_reduction",
    "AmmoMax": "ammo_max",
    "DamageCrit": "crit_damage",
}
_MS_ATTR = {  # ms in data, seconds in the engine
    "FlatCooldownReduction": "cooldown_flat",
    "CooldownMax": "cooldown_add",
}

_ACTION_PLAYER = {
    "TActionPlayerDamage": ("damage", "DamageAmount", "Opponent"),
    "TActionPlayerBurnApply": ("burn", "BurnApplyAmount", "Opponent"),
    "TActionPlayerPoisonApply": ("poison", "PoisonApplyAmount", "Opponent"),
    "TActionPlayerShieldApply": ("shield", "ShieldApplyAmount", "Self"),
    "TActionPlayerHeal": ("heal", "HealAmount", "Self"),
    "TActionPlayerRegenApply": ("regen", "RegenApplyAmount", "Self"),
    "TActionPlayerRageApply": ("rage", "RageApplyAmount", "Self"),
    "TActionPlayerBurnRemove": ("burn_remove", "BurnRemoveAmount", "Self"),
    "TActionPlayerPoisonRemove": ("poison_remove", "PoisonRemoveAmount", "Self"),
}
_ACTION_CARD = {
    "TActionCardCharge": ("charge", "ChargeAmount", "ChargeTargets"),
    "TActionCardHaste": ("haste", "HasteAmount", "HasteTargets"),
    "TActionCardSlow": ("slow", "SlowAmount", "SlowTargets"),
    "TActionCardFreeze": ("freeze", "FreezeAmount", "FreezeTargets"),
    "TActionCardReload": ("reload", "ReloadAmount", "ReloadTargets"),
}
_ACTION_CARD_STATE = {
    "TActionCardFlyingStart": "fly",
    "TActionCardFlyingStop": "fly_stop",
    "TActionCardFlyingToggle": "fly_toggle",
    "TActionCardDisable": "destroy_card",  # in gevecht: uitgeschakeld = vernietigd
    "TActionCardDestroy": "destroy_card",
    "TActionCardForceUse": "forceuse",
}

_PRIORITY = {"Immediate": 0, "Highest": 1, "High": 2, "Medium": 3, "Low": 4, "Lowest": 5}

# kaart-doelen waarop slow/freeze (tegenstander) of de eigen kant werken
_PERFORMED_EVENT = {
    "TTriggerOnCardPerformedBurn": "burn",
    "TTriggerOnCardPerformedPoison": "poison",
    "TTriggerOnCardPerformedHeal": "heal",
    "TTriggerOnCardPerformedShield": "shield",
    "TTriggerOnCardPerformedRegen": "regen",
    "TTriggerOnCardPerformedSlow": "slow",
    "TTriggerOnCardPerformedHaste": "haste",
    "TTriggerOnCardPerformedFreeze": "freeze",
    "TTriggerOnCardPerformedReload": "reload",
    "TTriggerOnCardPerformedDamage": "damage",
    "TTriggerOnCardPerformedDestruction": "destruction",
}

_CMP = {
    "Equal": lambda a, b: abs(a - b) < 1e-9,
    "NotEqual": lambda a, b: abs(a - b) >= 1e-9,
    "GreaterThan": lambda a, b: a > b,
    "GreaterThanOrEqual": lambda a, b: a >= b,
    "LessThan": lambda a, b: a < b,
    "LessThanOrEqual": lambda a, b: a <= b,
}


@dataclass
class Built:
    on_use: list[Effect] = field(default_factory=list)
    triggers: list[Trigger] = field(default_factory=list)
    mods: list[Modifier] = field(default_factory=list)
    unsupported: list[str] = field(default_factory=list)
    translated: int = 0
    noncombat: int = 0
    has_random: bool = False
    first_crit_chance: float = 0.0
    first_crit_uses: int = 0

    @property
    def ok(self) -> bool:
        return not self.unsupported


class _Ctx:
    def __init__(self, attrs: dict[str, Any], referenced: set[str], is_skill: bool) -> None:
        self.attrs = attrs
        self.referenced = referenced
        self.is_skill = is_skill
        self.random = False


# ---------------------------------------------------------------------------
# Hulp
# ---------------------------------------------------------------------------


def _walk(obj: Any, out: set[str]) -> None:
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k in ("AttributeType", "Attribute", "AttributeOther") and isinstance(v, str) and v.startswith("Custom_"):
                out.add(v)
            else:
                _walk(v, out)
    elif isinstance(obj, list):
        for v in obj:
            _walk(v, out)


def _referenced_customs(entries: Iterable[dict[str, Any]]) -> set[str]:
    """Custom_N-attributen die door een waarde/voorwaarde gelezen worden (de rest is alleen tooltip-weergave)."""
    out: set[str] = set()
    for e in entries:
        act = dict(e.get("Action") or {})
        top = act.get("AttributeType")  # het geschreven attribuut telt niet als lezing
        act.pop("AttributeType", None)
        _walk({"A": act, "T": e.get("Trigger"), "P": e.get("Prerequisites")}, out)
        del top
    return out


def _is_sel_random(sel: Sel) -> bool:
    return bool(sel.count or sel.count_val is not None)


def _round(x: float) -> float:
    return float(round(x))


# ---------------------------------------------------------------------------
# Voorwaarden op kaarten
# ---------------------------------------------------------------------------


def _tag_match(have: Iterable[str], tags: list[str], op: str) -> bool:
    hs = set(have)
    if op == "None":
        return not any(t in hs for t in tags)
    if op == "All":
        return all(t in hs for t in tags)
    return any(t in hs for t in tags)


def _cond(c: dict[str, Any] | None, ctx: _Ctx) -> Callable[..., bool] | None:
    """Kaartvoorwaarde -> pred(fight, owner, item)."""
    if not c:
        return None
    t = c.get("$type", "")
    if t == "TCardConditionalAnd":
        subs = [_cond(x, ctx) for x in c.get("Conditions") or []]
        subs = [x for x in subs if x]
        return (lambda f, o, i, subs=subs: all(p(f, o, i) for p in subs)) if subs else None
    if t == "TCardConditionalOr":
        raw = [_cond(x, ctx) for x in c.get("Conditions") or []]
        if any(x is None for x in raw):
            return None  # een lege voorwaarde is altijd waar
        return lambda f, o, i, subs=raw: any(p(f, o, i) for p in subs)
    if t == "TCardConditionalNot":
        sub = _cond(c.get("Condition"), ctx)
        if sub is None:
            return lambda f, o, i: False
        return lambda f, o, i: not sub(f, o, i)
    if t == "TCardConditionalTag":
        tags, op = list(c.get("Tags") or []), c.get("Operator") or "Any"
        return lambda f, o, i: _tag_match(f._tags(i), tags, op)
    if t == "TCardConditionalHiddenTag":
        tags, op = list(c.get("Tags") or []), c.get("Operator") or "Any"
        return lambda f, o, i: _tag_match(list(i.spec.hidden_tags) + list(f._tags(i)), tags, op)
    if t == "TCardConditionalSize":
        sizes, neg = list(c.get("Sizes") or []), bool(c.get("IsNot"))
        return lambda f, o, i: (i.spec.size in sizes) != neg
    if t == "TCardConditionalTier":
        tiers, neg = list(c.get("Tiers") or []), bool(c.get("IsNot"))
        return lambda f, o, i: (i.spec.tier in tiers) != neg
    if t == "TCardConditionalId":
        cid, neg = str(c.get("Id") or ""), bool(c.get("IsNot"))
        return lambda f, o, i: (i.spec.template_id == cid) != neg
    if t == "TCardConditionalType":
        ctype, neg = c.get("CardType"), bool(c.get("IsNot"))
        return lambda f, o, i: (ctype == "Item") != neg
    if t == "TCardConditionalPlayerHero":
        same = bool(c.get("IsSameAsPlayerHero"))
        return lambda f, o, i: bool(f.sides[i.side].spec.hero) and (f.sides[i.side].spec.hero in i.spec.heroes) == same
    if t == "TCardConditionalTriggerSource":
        neg = bool(c.get("IsNot"))
        return lambda f, o, i: ((f.tsrc is i) != neg)
    if t == "TCardConditionalHasEnchantment":
        ench, neg = c.get("Enchantment"), bool(c.get("IsNot"))
        return lambda f, o, i: ((bool(i.spec.enchantment) if not ench else i.spec.enchantment == ench) != neg)
    if t == "TCardConditionalCanCrit":
        neg = bool(c.get("IsNot"))
        return lambda f, o, i: (any(e.kind in ("damage", "shield", "heal", "burn", "poison", "regen") for e in i.spec.on_use) or bool(i.spec.attrs.get("DamageAmount"))) != neg
    if t in ("TCardConditionalAttributeHighest", "TCardConditionalAttributeLowest"):
        attr = c.get("AttributeType")
        if attr in _NON_COMBAT_CARD_ATTRS:
            raise _Unsup(f"kaartvoorwaarde {attr}")
        hi = t.endswith("Highest")

        def pred_ext(f, o, i, attr=attr, hi=hi):
            vals = [f._item_attr_named(x, attr) for x in f.sides[i.side].items if not x.destroyed and x.spec.cooldown_ms > 0]
            if not vals:
                return False
            mine = f._item_attr_named(i, attr)
            return mine >= max(vals) if hi else mine <= min(vals)

        return pred_ext
    if t == "TCardConditionalSizeLargest":
        order = {"Small": 1, "Medium": 2, "Large": 3}
        return lambda f, o, i: order.get(i.spec.size, 1) >= max(
            (order.get(x.spec.size, 1) for x in f.sides[i.side].items if not x.destroyed), default=1
        )
    if t == "TCardConditionalAttribute":
        attr = c.get("Attribute")
        op = _CMP.get(c.get("ComparisonOperator") or "")
        if op is None:
            raise _Unsup(f"vergelijking {c.get('ComparisonOperator')}")
        cmpv = _val(c.get("ComparisonValue"), ctx)
        if attr == "Tiny":
            return lambda f, o, i: op(0.0, _call(cmpv, f, i.side, o))
        return lambda f, o, i: op(f._item_attr_named(i, attr), _call(cmpv, f, i.side, o))
    raise _Unsup(f"kaartvoorwaarde {t}")


def _call(v: Any, f: Any, side_idx: int, src: Any, seen: set | None = None) -> float:
    if v is None:
        return 0.0
    if callable(v):
        return float(v(f, side_idx, src, seen if seen is not None else set()))
    return float(v)


# ---------------------------------------------------------------------------
# Doelselectie
# ---------------------------------------------------------------------------

_SECTION_SIDE = {
    "SelfHand": "own", "SelfBoard": "own", "SelfHandAndStash": "own", "AbsolutePlayerHand": "own",
    "AbsolutePlayerHandAndStash": "own", "OpponentHand": "enemy", "AllHands": "both", "AllBoards": "both",
}


def _count_of(action: dict[str, Any] | None, ctx: _Ctx, default_attr: str | None) -> tuple[int, Callable | None]:
    """Aantal doelen: ``TargetCount`` (waarde) of anders het attribuut ``<X>Targets``."""
    tc = (action or {}).get("TargetCount")
    if tc:
        v = _val(tc, ctx)
        if callable(v):
            return 0, v
        return int(v), None
    if default_attr and ctx.attrs.get(default_attr):
        return int(ctx.attrs[default_attr]), None
    return 0, None


def _sel(target: dict[str, Any] | None, ctx: _Ctx, action: dict[str, Any] | None = None, default_attr: str | None = None) -> Sel:
    if not target:
        raise _Unsup("geen doel")
    t = target.get("$type", "")
    pred = _cond(target.get("Conditions"), ctx)
    excl = bool(target.get("ExcludeSelf"))
    if t == "TTargetCardSelf":
        return Sel(rel="self", pred=pred)
    if t == "TTargetCardTriggerTarget":
        return Sel(rel="target", pred=pred)
    if t == "TTargetCardTriggerSource":
        return Sel(rel="source", pred=pred, exclude_self=excl)
    if t == "TTargetCardSection":
        sec = target.get("TargetSection")
        if sec == "SelfStash":
            return Sel(rel="section", pred=lambda f, o, i: False)
        if sec not in _SECTION_SIDE:
            raise _Unsup(f"sectie {sec}")
        n, nv = _count_of(action, ctx, default_attr) if action and action.get("TargetCount") else (0, None)
        if n or nv:
            ctx.random = True
        return Sel(rel="section", side=_SECTION_SIDE[sec], exclude_self=excl, pred=pred, count=n, count_val=nv, random=bool(n or nv))
    if t == "TTargetCardRandom":
        sec = target.get("TargetSection")
        n, nv = _count_of(action, ctx, default_attr)
        if not n and nv is None:
            n = 1
        ctx.random = True
        if sec == "SelfNeighbors":
            return Sel(rel="adjacent", pred=pred, exclude_self=True, count=n, count_val=nv, random=True)
        if sec not in _SECTION_SIDE:
            raise _Unsup(f"willekeurig uit {sec}")
        return Sel(rel="section", side=_SECTION_SIDE[sec], exclude_self=excl, pred=pred, count=n, count_val=nv, random=True)
    if t == "TTargetCardPositional":
        if target.get("Origin") != "Self":
            raise _Unsup("positioneel t.o.v. trigger-bron")
        mode = target.get("TargetMode")
        rel = {"Neighbor": "adjacent", "LeftCard": "left", "RightCard": "right",
               "AllLeftCards": "allleft", "AllRightCards": "allright"}.get(mode or "")
        if rel is None:
            raise _Unsup(f"positie {mode}")
        return Sel(rel=rel, pred=pred, include_self=bool(target.get("IncludeOrigin")))
    if t == "TTargetCardXMost":
        mode = target.get("TargetMode")
        rel = {"LeftMostCard": "leftmost", "RightMostCard": "rightmost"}.get(mode or "")
        if rel is None:
            raise _Unsup(f"positie {mode}")
        return Sel(rel=rel, exclude_self=excl, pred=pred)
    raise _Unsup(f"doel {t}")


# ---------------------------------------------------------------------------
# Waarden
# ---------------------------------------------------------------------------

_TYPE_TAGS = frozenset({
    "Apparel", "Aquatic", "Core", "Dinosaur", "Dragon", "Drone", "Food", "Friend", "Instrument", "Loot",
    "Potion", "Property", "Ray", "Reagent", "Relic", "Tech", "Tool", "Toy", "Trap", "Vehicle", "Weapon",
})


def _TYPE_TAGS_HINT(f: Any) -> frozenset[str]:  # noqa: N802 - kleine hulp, geen publieke API
    return _TYPE_TAGS


def _modify(base: Any, mod: dict[str, Any] | None, ctx: _Ctx) -> Any:
    if not mod:
        return base
    m = _val(mod.get("Value"), ctx)
    mode = mod.get("ModifyMode")
    rnd = bool(mod.get("ShouldRound"))
    if mode not in ("Multiply", "Add"):
        raise _Unsup(f"waarde-modifier {mode}")
    if not callable(base) and not callable(m):
        r = float(base) * float(m) if mode == "Multiply" else float(base) + float(m)
        return _round(r) if rnd else r

    def fn(f, si, src, seen, base=base, m=m, mode=mode, rnd=rnd):
        a, b = _call(base, f, si, src, seen), _call(m, f, si, src, seen)
        r = a * b if mode == "Multiply" else a + b
        return _round(r) if rnd else r

    return fn


def _val(v: dict[str, Any] | None, ctx: _Ctx) -> Any:
    """Waarde -> float (constant) of callable(fight, side_idx, src, seen)."""
    if v is None:
        return 0.0
    t = v.get("$type", "")
    if t == "TFixedValue":
        return float(v.get("Value") or 0.0)
    if t in ("TReferenceValueCardAttribute", "TReferenceValueCardAttributeUnscaled"):
        attr = v.get("AttributeType")
        target = v.get("Target")
        sel = _sel(target, ctx) if target else Sel(rel="self")
        if attr in _UNKNOWN_VALUE_ATTRS and not (sel.rel == "self" and attr in ctx.attrs):
            raise _Unsup(f"waarde {attr}")
        if sel.rel == "self" and sel.pred is None:
            def fn(f, si, src, seen, attr=attr):
                return f._item_attr_named(src, attr, seen) if src is not None else float(ctx.attrs.get(attr) or 0.0)
        else:
            def fn(f, si, src, seen, attr=attr, sel=sel):
                return sum(f._item_attr_named(i, attr, seen) for i in f._sel_items(sel, si, src, pick=False))
        return _modify(fn, v.get("Modifier"), ctx)
    if t == "TReferenceValueCardAttributeAggregate":
        attr = v.get("AttributeType")
        if attr in _UNKNOWN_VALUE_ATTRS:
            raise _Unsup(f"waarde {attr}")
        sel = _sel(v.get("Target"), ctx)
        attr_n = {"Ammo": "Ammo", "Freeze": "Freeze", "Slow": "Slow"}.get(attr, attr)

        def fn_a(f, si, src, seen, attr=attr_n, sel=sel):
            return sum(f._item_attr_named(i, attr, seen) for i in f._sel_items(sel, si, src, pick=False))

        return _modify(fn_a, v.get("Modifier"), ctx)
    if t == "TReferenceValueCardCount":
        sel = _sel(v.get("Target"), ctx)

        def fn_c(f, si, src, seen, sel=sel):
            return float(len(f._sel_items(sel, si, src, pick=False)))

        return _modify(fn_c, v.get("Modifier"), ctx)
    if t == "TReferenceValueCardTagCount":
        sel = _sel(v.get("Target"), ctx)

        def fn_t(f, si, src, seen, sel=sel):
            tags: set[str] = set()
            for i in f._sel_items(sel, si, src, pick=False):
                tags |= f._tags(i)
            return float(len(tags & _TYPE_TAGS_HINT(f)))

        return _modify(fn_t, v.get("Modifier"), ctx)
    if t in ("TReferenceValuePlayerAttribute", "TReferenceValuePlayerAttributeUnscaled"):
        attr = v.get("AttributeType")
        tgt = (v.get("Target") or {})
        mode = tgt.get("TargetMode")
        if tgt.get("$type") not in ("TTargetPlayerRelative", "TTargetPlayerAbsolute") or mode not in ("Self", "Opponent", "Player"):
            raise _Unsup("speler-doel")
        names = {"HealthMax": "max_hp", "Health": "hp", "Poison": "poison", "Burn": "burn", "Shield": "shield", "HealthRegen": "regen"}
        if attr not in names:
            raise _Unsup(f"spelerattribuut {attr}")
        field_ = names[attr]
        enemy = mode == "Opponent"

        def fn_p(f, si, src, seen, field_=field_, enemy=enemy):
            side = f.sides[1 - si] if enemy else f.sides[si]
            return float(getattr(side, field_))

        return _modify(fn_p, v.get("Modifier"), ctx)
    raise _Unsup(f"waarde {t}")


# ---------------------------------------------------------------------------
# Voorwaarden (prerequisites)
# ---------------------------------------------------------------------------


def _player_cond(c: dict[str, Any] | None, ctx: _Ctx) -> Callable[[Any, Any], bool] | None:
    """Spelervoorwaarde -> pred(fight, side) (side = het onderzochte _Side)."""
    if not c:
        return None
    t = c.get("$type", "")
    if t in ("TPlayerConditionalAnd", "TPlayerConditionalOr"):
        subs = [_player_cond(x, ctx) for x in c.get("Conditions") or []]
        subs = [x for x in subs if x]
        if t.endswith("And"):
            return lambda f, s, subs=subs: all(p(f, s) for p in subs)
        return lambda f, s, subs=subs: any(p(f, s) for p in subs)
    if t == "TPlayerConditionalAttribute":
        attr = c.get("Attribute")
        op = _CMP.get(c.get("ComparisonOperator") or "")
        if op is None:
            raise _Unsup("spelervergelijking")
        cmpv = _val(c.get("ComparisonValue"), ctx)
        names = {"Health": "hp", "HealthMax": "max_hp", "Poison": "poison", "Burn": "burn", "Shield": "shield"}
        if attr == "Enraged":
            return lambda f, s: op(1.0 if s.enraged_remaining > 0 else 0.0, _call(cmpv, f, 0 if s is f.sides[0] else 1, None))
        if attr == "Gold":
            return lambda f, s: op(0.0, _call(cmpv, f, 0 if s is f.sides[0] else 1, None))
        if attr not in names:
            raise _Unsup(f"spelerattribuut {attr}")
        nm = names[attr]
        return lambda f, s: op(float(getattr(s, nm)), _call(cmpv, f, 0 if s is f.sides[0] else 1, None))
    raise _Unsup(f"spelervoorwaarde {t}")


def _prereq(p: dict[str, Any], ctx: _Ctx) -> Callable[..., bool] | None:
    t = p.get("$type", "")
    if t == "TPrerequisiteRun":
        return None  # dag/encounter: tijdens het gevecht al vervuld
    if t == "TPrerequisiteCardCount":
        sel = _sel(p.get("Subject"), ctx)
        op = _CMP.get(p.get("Comparison") or "")
        if op is None:
            raise _Unsup(f"vergelijking {p.get('Comparison')}")
        amount = float(p.get("Amount") or 0)
        return lambda f, si, src, sel=sel, op=op, amount=amount: op(float(len(f._sel_items(sel, si, src, pick=False))), amount)
    if t == "TPrerequisitePlayer":
        subj = p.get("Subject") or {}
        pc = _player_cond(subj.get("Conditions"), ctx)
        if pc is None:
            return None
        enemy = subj.get("TargetMode") == "Opponent"
        if subj.get("$type") != "TTargetPlayerRelative":
            raise _Unsup("speler-voorwaarde doel")
        return lambda f, si, src, pc=pc, enemy=enemy: pc(f, f.sides[1 - si] if enemy else f.sides[si])
    raise _Unsup(f"voorwaarde {t}")


def _prereqs(entry: dict[str, Any], ctx: _Ctx) -> tuple:
    out = []
    for p in entry.get("Prerequisites") or []:
        fn = _prereq(p, ctx)
        if fn is not None:
            out.append(fn)
    return tuple(out)


# ---------------------------------------------------------------------------
# Acties
# ---------------------------------------------------------------------------

_NONCOMBAT = object()


def _player_on(action: dict[str, Any], want: str) -> str:
    """Spelerdoel -> ``Effect.on`` ("" = standaard voor de soort, anders self|foe|both)."""
    tgt = action.get("Target") or {}
    ty, mode = tgt.get("$type"), tgt.get("TargetMode")
    if ty == "TTargetPlayerRelative" and mode in ("Self", "Opponent"):
        got = "self" if mode == "Self" else "foe"
    elif ty == "TTargetPlayer" and mode == "Both":
        got = "both"
    elif ty == "TTargetPlayer" and mode == "Opponent":
        got = "foe"
    else:
        raise _Unsup(f"{action.get('$type')} op {mode or ty}")
    default = "foe" if want == "Opponent" else "self"
    return "" if got == default else got


def _cost(action: dict[str, Any], ctx: _Ctx) -> Any:
    c = action.get("Cost")
    if not c:
        return None
    if c.get("$type") == "TActionCostPlayerAttribute" and c.get("PlayerAttributeType") == "Tempo":
        return _val(c.get("Value"), ctx)
    raise _Unsup("kosten")


def _action(action: dict[str, Any], ctx: _Ctx) -> list[Effect] | object:
    t = action.get("$type", "")
    if t in _NON_COMBAT_ACTIONS:
        return _NONCOMBAT
    cost = _cost(action, ctx)
    if t == "TActionAnd":
        out: list[Effect] = []
        for sub in action.get("Actions") or []:
            r = _action(sub, ctx)
            if r is not _NONCOMBAT:
                out.extend(r)  # type: ignore[arg-type]
        return out if out else _NONCOMBAT
    if t in _ACTION_PLAYER:
        kind, attr, want = _ACTION_PLAYER[t]
        on = _player_on(action, want)
        if kind in ("rage", "burn_remove", "poison_remove") and on:
            raise _Unsup(f"{kind} op ander doel")
        rv = action.get("ReferenceValue")
        if rv:
            v = _val(rv, ctx)
            return [Effect(kind, float(v) if not callable(v) else 0.0, val=v if callable(v) else None, on=on, cost=cost)]
        if kind in ("rage",) and attr not in ctx.attrs:
            raise _Unsup("rage zonder waarde")
        return [Effect(kind, float(ctx.attrs.get(attr) or 0.0), on=on, cost=cost)]
    if t == "TActionPlayerTempoApply":
        rv = action.get("ReferenceValue")
        v = _val(rv, ctx) if rv else float(ctx.attrs.get("TempoApplyAmount") or 0.0)
        return [Effect("tempo", float(v) if not callable(v) else 0.0, val=v if callable(v) else None)]
    if t in _ACTION_CARD:
        kind, attr, targets_attr = _ACTION_CARD[t]
        sel = _sel(action.get("Target"), ctx, action, targets_attr)
        if kind in ("slow", "freeze") and sel.side == "own" and sel.rel != "self" and sel.rel != "source":
            pass
        v = action.get("Value")
        amt = ctx.attrs.get(attr)
        eff = Effect(kind, float(amt or 0.0), sel=sel, cost=cost)
        if v:
            vv = _val(v, ctx)
            if callable(vv):
                eff.val = vv
            else:
                eff.amount = float(vv)
        return [eff]
    if t in _ACTION_CARD_STATE:
        kind = _ACTION_CARD_STATE[t]
        sel = _sel(action.get("Target"), ctx, action, None)
        return [Effect(kind, 0.0, sel=sel, cost=cost)]
    if t == "TActionCardModifyAttribute":
        return _modify_attr_action(action, ctx)
    if t == "TActionPlayerModifyAttribute":
        attr = action.get("AttributeType")
        if attr in _NON_COMBAT_PLAYER_ATTRS:
            return _NONCOMBAT
        _player_target_ok_loose(action)
        v = _val(action.get("Value"), ctx)
        dur = (action.get("Duration") or {}).get("$type")
        if dur == "TCombatDuration":
            raise _Unsup("tijdelijke spelerbuff")
        sign = -1.0 if action.get("Operation") == "Subtract" else 1.0
        if attr == "HealthMax":
            return [Effect("player_attr", float(v) if not callable(v) else 0.0, attr="max_hp", sign=sign, val=v if callable(v) else None)]
        if attr == "HealthRegen":
            return [Effect("player_attr", float(v) if not callable(v) else 0.0, attr="regen_add", sign=sign, val=v if callable(v) else None)]
        if attr == "PercentDamageReduction":
            return [Effect("player_attr", float(v) if not callable(v) else 0.0, attr="damage_taken_pct", sign=sign, val=v if callable(v) else None)]
        raise _Unsup(f"spelerattribuut {attr}")
    raise _Unsup(f"actie {t}")


def _player_target_ok_loose(action: dict[str, Any]) -> None:
    tgt = action.get("Target") or {}
    if not (
        (tgt.get("$type") == "TTargetPlayerRelative" and tgt.get("TargetMode") == "Self")
        or tgt.get("$type") == "TTargetPlayerAbsolute"
    ):
        raise _Unsup("spelerdoel")


def _attr_to_sim(attr: str, ctx: _Ctx) -> tuple[str, float]:
    """Kaartattribuut -> (sim-attribuut, schaal). ``_Unsup`` als het niet in de sim zit."""
    if attr in _CARD_ATTR:
        return _CARD_ATTR[attr], 1.0
    if attr in _MS_ATTR:
        return _MS_ATTR[attr], 0.001
    if attr.startswith("Custom_"):
        return attr.lower(), 1.0
    raise _Unsup(f"kaartattribuut {attr}")


def _modify_attr_action(action: dict[str, Any], ctx: _Ctx) -> list[Effect] | object:
    attr = action.get("AttributeType") or ""
    if attr in _NON_COMBAT_CARD_ATTRS:
        return _NONCOMBAT
    if attr.startswith("Custom_") and attr not in ctx.referenced:
        return _NONCOMBAT  # alleen tooltip-weergave
    dur = (action.get("Duration") or {}).get("$type")
    if dur == "TCombatDuration":
        raise _Unsup("tijdelijke kaartbuff")
    if attr in ("Heated", "Chilled"):
        if (action.get("Operation") or "Add") != "Add":
            raise _Unsup(f"{attr} verwijderen")
        return [Effect("heat" if attr == "Heated" else "chill", 0.0, sel=_sel(action.get("Target"), ctx, action, None))]
    sim_attr, scale = _attr_to_sim(attr, ctx)
    op = action.get("Operation") or "Add"
    sel = _sel(action.get("Target"), ctx, action, None)
    v = _val(action.get("Value"), ctx)
    sign = -1.0 if op == "Subtract" else 1.0
    mode = "multiply" if op == "Multiply" else "add"
    if callable(v) or scale != 1.0:
        inner = v
        v = (lambda f, si, src, seen, inner=inner, scale=scale: _call(inner, f, si, src, seen) * scale)
    return [Effect("buff", float(v) if not callable(v) else 0.0, attr=sim_attr, mode=mode, sign=sign, sel=sel, val=v if callable(v) else None)]


# ---------------------------------------------------------------------------
# Triggers
# ---------------------------------------------------------------------------


def _subject_sel(trig: dict[str, Any], ctx: _Ctx) -> Sel | None:
    subj = trig.get("Subject")
    if not subj:
        return None
    if subj.get("$type") == "TTargetCardSelf" and not subj.get("Conditions"):
        return Sel(rel="self")
    return _sel(subj, ctx)


def _player_subject_self(trig: dict[str, Any]) -> bool:
    subj = trig.get("Subject") or {}
    return subj.get("$type") == "TTargetPlayerRelative" and subj.get("TargetMode") == "Self"


def _triggers(trig: dict[str, Any] | None, ctx: _Ctx) -> list[tuple[str, Sel | None, Sel | None]] | object:
    """Trigger -> lijst (event, subject-selectie, doel-selectie); eigen gebruik = ("fired", None, None)."""
    if not trig:
        raise _Unsup("ability zonder trigger")
    t = trig.get("$type", "")
    if t in _NON_COMBAT_TRIGGERS:
        return _NONCOMBAT
    if t == "TTriggerOr":
        out: list[tuple[str, Sel | None, Sel | None]] = []
        for sub in trig.get("Triggers") or []:
            r = _triggers(sub, ctx)
            if r is not _NONCOMBAT:
                out.extend(r)  # type: ignore[arg-type]
        return out if out else _NONCOMBAT
    if t == "TTriggerOnCardFired":
        return [("fired", None, None)]
    if t == "TTriggerOnFightStarted":
        return [("fight_start", None, None)]
    if t == "TTriggerOnItemUsed":
        return [("use", _subject_sel(trig, ctx), None)]
    if t == "TTriggerOnBeforeItemUsed":
        return [("before_use", _subject_sel(trig, ctx), None)]
    if t in _PERFORMED_EVENT:
        ev = _PERFORMED_EVENT[t]
        tgt = trig.get("Target")
        if tgt and tgt.get("$type") == "TTargetPlayerRelative":
            if tgt.get("TargetMode") != "Self":
                raise _Unsup("trigger op tegenstander")
            return [(ev + "_self", _subject_sel(trig, ctx), None)]
        return [(ev, _subject_sel(trig, ctx), _sel(tgt, ctx) if tgt else None)]
    if t == "TTriggerOnCardCritted":
        return [("crit", _subject_sel(trig, ctx), None)]
    if t == "TTriggerOnBeforeCardDestroyed":
        # Source (bv. "door zichzelf") wordt niet gefilterd: de sim kent alleen zelfvernietiging en vernietiging door effecten
        return [("destroyed", _subject_sel(trig, ctx), None)]
    if t == "TTriggerOnCardStartedFlying":
        return [("fly_start", _subject_sel(trig, ctx), None)]
    if t == "TTriggerOnCardStoppedFlying":
        return [("fly_stop", _subject_sel(trig, ctx), None)]
    if t == "TTriggerOnCardAttributeChanged":
        attr, change = trig.get("AttributeChanged"), trig.get("ChangeType")
        ev = {
            ("Flying", "Gain"): "fly_start", ("Flying", "Loss"): "fly_stop",
            ("Haste", "Gain"): "haste_gain", ("Slow", "Gain"): "slow_gain", ("Freeze", "Gain"): "freeze_gain",
            ("Ammo", "Loss"): "ammo_loss", ("Ammo", "Gain"): "ammo_gain",
        }.get((attr, change))
        if ev is None:
            if attr in _NON_COMBAT_CARD_ATTRS:
                return _NONCOMBAT
            raise _Unsup(f"kaartattribuut veranderd {attr} {change}")
        return [(ev, _subject_sel(trig, ctx), None)]
    if t == "TTriggerOnPlayerEnraged":
        if not _player_subject_self(trig):
            raise _Unsup("vijand enraged")
        return [("enrage", None, None)]
    if t == "TTriggerOnPlayerEnrageEnded":
        if not _player_subject_self(trig):
            raise _Unsup("vijand enrage voorbij")
        return [("enrage_end", None, None)]
    if t == "TTriggerOnPlayerAttributeChanged":
        attr, change = trig.get("AttributeType"), trig.get("ChangeType")
        subj = trig.get("Subject") or {}
        mode = subj.get("TargetMode")
        if attr in ("Gold", "Level", "Tempo"):
            return _NONCOMBAT
        if attr == "Health" and mode in ("Self", "Opponent"):
            ev = ("hp_loss" if change == "Loss" else "hp_gain") if mode == "Self" else ("foe_hp_loss" if change == "Loss" else "foe_hp_gain")
            return [(ev, None, None)]
        if attr == "Rage" and mode == "Self" and change == "Gain":
            return [("rage", None, None)]
        raise _Unsup(f"spelerattribuut {attr} {change}")
    raise _Unsup(f"trigger {t}")


# ---------------------------------------------------------------------------
# Hoofdfunctie
# ---------------------------------------------------------------------------


def _label(entry: dict[str, Any]) -> str:
    return str(entry.get("InternalName") or entry.get("Id") or "?")


def build(
    sections: Iterable[Any],
    tier: str,
    attrs: dict[str, Any],
    *,
    title: str = "",
    is_skill: bool = False,
    cooldown_ms: int = 0,
) -> Built:
    """Bouw sim-effecten uit de gestructureerde secties (kaart + eventuele enchantment) voor één tier."""
    built = Built()
    active: list[tuple[dict[str, Any], dict[str, Any], str]] = []  # (entry, attrs, "ability"|"aura")
    for sec in sections:
        sec_attrs = dict(attrs)
        if sec.tier_attrs:
            sec_attrs.update(sec.tier_attrs.get(tier) or {})
        ids = sec.tier_ids.get(tier)
        if ids is None:  # tier onbekend: alles gebruiken
            ab_ids, au_ids = list(sec.abilities), list(sec.auras)
        else:
            ab_ids, au_ids = ids
        for i in ab_ids:
            if i in sec.abilities:
                active.append((sec.abilities[i], sec_attrs, "ability"))
        for i in au_ids:
            if i in sec.auras:
                active.append((sec.auras[i], sec_attrs, "aura"))
    referenced = _referenced_customs(e for e, _, _ in active)
    abilities = sorted(
        (a for a in active if a[2] == "ability"),
        key=lambda a: _PRIORITY.get(str(a[0].get("Priority")), 3),
    )
    for entry, eattrs, kind in abilities + [a for a in active if a[2] == "aura"]:
        ctx = _Ctx(eattrs, referenced, is_skill)
        try:
            if kind == "ability":
                _build_ability(entry, ctx, built)
            else:
                _build_aura(entry, ctx, built)
            built.has_random = built.has_random or ctx.random
        except _Unsup as e:
            built.unsupported.append(f"{_label(entry)}: {e}")
    return built


def _build_ability(entry: dict[str, Any], ctx: _Ctx, built: Built) -> None:
    trig = _triggers(entry.get("Trigger"), ctx)
    if trig is _NONCOMBAT:
        built.noncombat += 1
        return
    eff = _action(entry.get("Action") or {}, ctx)
    if eff is _NONCOMBAT:
        built.noncombat += 1
        return
    effs: list[Effect] = eff  # type: ignore[assignment]
    pre = _prereqs(entry, ctx)
    for e in effs:
        e.prereqs = pre
    for event, sel, tsel in trig:  # type: ignore[union-attr]
        if event == "fired":
            built.on_use.extend(effs)
        else:
            if tsel is not None and sel is None:
                sel = Sel(rel="section")
            built.triggers.append(Trigger(event=event, effect=effs[0], extra_effects=list(effs[1:]), sel=sel, tsel=tsel))
    built.translated += 1


def _build_aura(entry: dict[str, Any], ctx: _Ctx, built: Built) -> None:
    action = entry.get("Action") or {}
    t = action.get("$type", "")
    pre = _prereqs(entry, ctx)
    if t == "TAuraActionCardAddTagsList":
        sel = _sel(action.get("Target"), ctx)
        built.mods.append(Modifier(attr="addtags", sel=sel, prereqs=pre, tags=tuple(action.get("Tags") or ())))
        built.translated += 1
        return
    if t == "TAuraActionCardAddTagsBySource":
        sel = _sel(action.get("Target"), ctx)
        src_sel = _sel(action.get("Source"), ctx)
        built.mods.append(Modifier(attr="addtags", sel=sel, prereqs=pre, tags_from=src_sel))
        built.translated += 1
        return
    if t == "TAuraActionCardModifyAttribute":
        attr = action.get("AttributeType") or ""
        if attr in _NON_COMBAT_CARD_ATTRS:
            built.noncombat += 1
            return
        if attr.startswith("Custom_") and attr not in ctx.referenced:
            built.noncombat += 1
            return
        sim_attr, scale = _attr_to_sim(attr, ctx)
        op = action.get("Operation") or "Add"
        sel = _sel(action.get("Target"), ctx)
        v = _val(action.get("Value"), ctx)
        sign = -1.0 if op == "Subtract" else 1.0
        mod = Modifier(attr=sim_attr, mode="multiply" if op == "Multiply" else "add", sel=sel, prereqs=pre)
        if callable(v):
            mod.val = lambda f, si, owner, item, seen, v=v, sign=sign, scale=scale: sign * scale * _call(v, f, si, owner, seen)
        else:
            mod.amount = sign * scale * float(v) if op != "Multiply" else float(v)
        built.mods.append(mod)
        built.translated += 1
        return
    if t == "TAuraActionPlayerModifyAttribute":
        attr = action.get("AttributeType") or ""
        if attr in _NON_COMBAT_PLAYER_ATTRS:
            built.noncombat += 1
            return
        names = {
            "HealthMax": ("max_hp", 1.0), "HealthRegen": ("regen_add", 1.0),
            "EnragedDurationMax": ("enraged_duration", 0.001), "RageMax": ("rage_max", 1.0),
            "PercentDamageReduction": ("damage_taken_pct", 1.0),
        }
        if attr not in names:
            raise _Unsup(f"spelerattribuut {attr}")
        op = action.get("Operation") or "Add"
        sim_attr, scale = names[attr]
        v = _val(action.get("Value"), ctx)
        sign = -1.0 if op == "Subtract" else 1.0
        if op == "AdditiveMultiply" and attr == "HealthMax":
            sim_attr, scale, op = "max_hp_pct", 100.0, "Add"  # waarde is een fractie (0.5 = +50% Max Health)
        elif op == "Multiply" and attr in ("EnragedDurationMax", "RageMax", "HealthRegen", "HealthMax"):
            scale = 1.0
        elif op not in ("Add", "Subtract"):
            raise _Unsup(f"spelerbewerking {op} op {attr}")
        mod = Modifier(attr=sim_attr, mode="multiply" if op == "Multiply" else "add", target="player", prereqs=pre)
        if callable(v):
            mod.val = lambda f, si, owner, item, seen, v=v, sign=sign, scale=scale: sign * scale * _call(v, f, si, owner, seen)
        else:
            mod.amount = float(v) if op == "Multiply" else sign * scale * float(v)
        built.mods.append(mod)
        built.translated += 1
        return
    raise _Unsup(f"aura {t}")


def dump_unsupported(items: Iterable[str]) -> str:  # voor het meetscript
    return json.dumps(sorted(set(items)), indent=1, ensure_ascii=False)
